"""
Script de correcao de pastas recentes mal organizadas no Google Drive
(ex: 'Pearl Jam/This Is Pearl Jam', 'The Strokes/This Is The Strokes',
'Rise Against/This Is Rise Against', '{Artista}/Singles', etc.).

Para cada faixa:
1. Baixa os arquivos da pasta incorreta em lote via rclone.
2. Consulta metadados oficiais (artista, album_artist, album, ano, faixa) e capa em alta
   resolucao na API publica do Deezer / iTunes Search API.
3. Grava todas as tags e a capa (covr / APIC) nos arquivos com mutagen.
4. Envia para gdrive:Músicas/{Artist}/{Album}/{Title}.{ext} (reaproveitando o nome canonico
   de artista/album ja existente no catalogo).
5. Remove os arquivos antigos e apaga a pasta incorreta quando ficar vazia.
6. Atualiza catalogo_cache.json ao final.
"""

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from core.catalog import (
    AUDIO_EXTENSIONS,
    CATALOG_CACHE_FILE,
    load_catalog_cache,
    load_config,
    load_ignored_folders,
    load_remote,
    normalize_artist_key,
    refresh_full_catalog,
    run_rclone,
)
from core.covers import (
    _download_image_bytes,
    _save_cover_to_cache_if_needed,
    clean_track_title_for_lookup,
    is_likely_playlist_name,
    lookup_track_metadata,
)
from core.downloader import (
    _sanitize_path_segment,
    aplicar_metadados_fallback,
    extrair_metadados_originais,
)

DEFAULT_RECENT_BAD_FOLDERS = [
    "Pearl Jam/This Is Pearl Jam",
    "The Strokes/This Is The Strokes",
    "Rise Against/This Is Rise Against",
    "Dire Straits/Singles",
    "Tom Petty and the Heartbreakers/Singles",
    "Stevie Nicks/Singles",
    "The Marshall Tucker Band/Singles",
    "Pennywise/Singles",
    "3 Doors Down/Singles",
]


def _configure_utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass


def detect_misorganized_folders(cache: dict | None) -> list[str]:
    """Detecta pastas 'This Is ...' na raiz ou sob artistas, alem dos Singles recentes."""
    found: list[str] = []
    seen: set[str] = set()

    def _add(folder: str) -> None:
        clean = folder.strip().strip("/")
        if clean and clean.casefold() not in seen:
            seen.add(clean.casefold())
            found.append(clean)

    for folder in DEFAULT_RECENT_BAD_FOLDERS:
        _add(folder)

    if cache:
        tba = cache.get("tracks_by_artist") or {}
        for artist, tracks in tba.items():
            if is_likely_playlist_name(artist):
                _add(artist)
            for rel in tracks:
                parts = [p for p in str(rel).replace("\\", "/").split("/") if p]
                if len(parts) >= 3 and is_likely_playlist_name(parts[1], artist_hint=parts[0]):
                    _add(f"{parts[0]}/{parts[1]}")

    return found


def build_canonical_maps(cache: dict | None) -> tuple[dict[str, str], dict[tuple[str, str], str]]:
    """Mapa de nomes canonicos ja existentes no Drive para evitar pastas duplicadas."""
    artist_map: dict[str, str] = {}
    album_map: dict[tuple[str, str], str] = {}
    if not cache:
        return artist_map, album_map

    for artist in cache.get("artists") or []:
        if is_likely_playlist_name(artist):
            continue
        k = normalize_artist_key(artist)
        if k and k not in artist_map:
            artist_map[k] = artist

    tba = cache.get("tracks_by_artist") or {}
    for artist, tracks in tba.items():
        if is_likely_playlist_name(artist):
            continue
        ak = normalize_artist_key(artist)
        for rel in tracks:
            parts = [p for p in str(rel).replace("\\", "/").split("/") if p]
            if len(parts) >= 3:
                alb = parts[1]
                if is_likely_playlist_name(alb) or alb.casefold() == "singles":
                    continue
                albk = normalize_artist_key(alb)
                if ak and albk and (ak, albk) not in album_map:
                    album_map[(ak, albk)] = alb
    return artist_map, album_map


def list_folder_audio_files(remote: str, folder: str) -> list[str]:
    try:
        out = run_rclone(
            ["lsf", f"{remote}/{folder}", "-R", "--files-only"],
            action=f"listar arquivos em '{folder}'",
            timeout=60.0,
        )
    except Exception:
        return []
    files = [
        line.strip().replace("\\", "/").lstrip("/")
        for line in out.splitlines()
        if line.strip().lower().endswith(AUDIO_EXTENSIONS)
    ]
    return sorted(files)


def _extract_hint_artist_and_title(folder: str, rel_inside: str, local_file: Path) -> tuple[str, str]:
    folder_parts = [p for p in folder.replace("\\", "/").split("/") if p]
    folder_artist = folder_parts[0] if folder_parts and not is_likely_playlist_name(folder_parts[0]) else ""
    if not folder_artist and folder_parts:
        m = re.match(r"^this\s+is\s+(.+)$", folder_parts[0], re.IGNORECASE)
        if m:
            folder_artist = m.group(1).strip()

    orig_meta = extrair_metadados_originais(local_file, f"{folder}/{rel_inside}")
    hint_artist = folder_artist or orig_meta.get("artist") or ""
    if is_likely_playlist_name(hint_artist):
        hint_artist = folder_artist

    raw_stem = Path(rel_inside).stem
    hint_title = clean_track_title_for_lookup(raw_stem) or orig_meta.get("title") or raw_stem
    return hint_artist.strip(), hint_title.strip()


def fix_folder_on_drive(
    remote: str,
    folder: str,
    config: dict,
    artist_map: dict[str, str],
    album_map: dict[tuple[str, str], str],
    dry_run: bool = False,
) -> dict:
    files = list_folder_audio_files(remote, folder)
    if not files:
        print(f"[SKIP] '{folder}' nao existe ou nao tem arquivos de audio.")
        return {"folder": folder, "found": 0, "moved": 0, "failed": 0, "purged": False}

    print(f"\n=== Corrigindo '{folder}' ({len(files)} faixa(s)) ===")
    tmp_root = Path(tempfile.mkdtemp(prefix="mf_fix_recent_"))
    src_dir = tmp_root / "src"
    out_dir = tmp_root / "out"
    src_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    cover_mem_cache: dict[tuple[str, str], tuple[bytes, bool] | None] = {}
    moved_sources: list[str] = []
    failed_count = 0

    try:
        if not dry_run:
            print(f"  [1/4] Baixando {len(files)} arquivo(s) de '{remote}/{folder}'...")
            res = subprocess.run(
                [
                    "rclone",
                    "copy",
                    f"{remote}/{folder}",
                    str(src_dir),
                    "--transfers",
                    str(config.get("rclone_transfers", 4)),
                    "--checkers",
                    str(config.get("rclone_checkers", 4)),
                    "--retries",
                    str(config.get("rclone_retries", 5)),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if res.returncode != 0:
                print(f"  [ERRO] Falha ao baixar '{folder}': {res.stderr.strip()}")
                return {"folder": folder, "found": len(files), "moved": 0, "failed": len(files), "purged": False}

        print("  [2/4] Consultando metadados oficiais + capa (Deezer/iTunes) e gravando tags...")
        for idx, rel_inside in enumerate(files, start=1):
            local_src = src_dir / rel_inside
            hint_artist, hint_title = _extract_hint_artist_and_title(folder, rel_inside, local_src)

            api_meta = lookup_track_metadata(hint_artist, hint_title, download_cover=False)
            time.sleep(0.08)

            final_artist = (api_meta or {}).get("artist") or hint_artist or "Desconhecido"
            ak = normalize_artist_key(final_artist)
            if ak in artist_map:
                final_artist = artist_map[ak]

            final_album = (api_meta or {}).get("album") or ""
            if is_likely_playlist_name(final_album, artist_hint=final_artist):
                final_album = ""
            albk = normalize_artist_key(final_album)
            if ak and albk and (ak, albk) in album_map:
                final_album = album_map[(ak, albk)]
            if not final_album:
                final_album = "Singles"

            final_title = (api_meta or {}).get("title") or hint_title or Path(rel_inside).stem
            final_year = (api_meta or {}).get("year") or ""
            final_track = (api_meta or {}).get("track")

            # Se o destino for exatamente o mesmo caminho atual e album ainda for Singles, ainda atualizamos tags/capa!
            artist_seg = _sanitize_path_segment(final_artist, fallback="Desconhecido")
            album_seg = _sanitize_path_segment(final_album, fallback="Singles")
            title_seg = _sanitize_path_segment(final_title, fallback=Path(rel_inside).stem)
            ext = Path(rel_inside).suffix.lower() or ".m4a"
            dest_rel = f"{artist_seg}/{album_seg}/{title_seg}{ext}"

            cover_bytes = None
            cover_is_png = False
            if not dry_run:
                cov_key = (ak, normalize_artist_key(final_album))
                if cov_key in cover_mem_cache:
                    cached_cov = cover_mem_cache[cov_key]
                    if cached_cov:
                        cover_bytes, cover_is_png = cached_cov
                else:
                    cov_url = (api_meta or {}).get("cover_url")
                    downloaded_cov = _download_image_bytes(cov_url) if cov_url else None
                    if downloaded_cov is not None and downloaded_cov[1] in {"image/jpeg", "image/png"}:
                        img_bytes, mime = downloaded_cov
                        cover_bytes = img_bytes
                        cover_is_png = mime == "image/png"
                        cover_mem_cache[cov_key] = (cover_bytes, cover_is_png)
                        _save_cover_to_cache_if_needed(final_artist, final_album, img_bytes, mime)
                    else:
                        cover_mem_cache[cov_key] = None

            cov_status = "capa OK" if cover_bytes else ("simulado" if dry_run else "sem capa")
            print(
                f"    [{idx}/{len(files)}] {rel_inside} -> {dest_rel}"
                f" | {final_year or '----'} | #{final_track or '?'} | {cov_status}"
            )

            if dry_run:
                moved_sources.append(rel_inside)
                continue

            if not local_src.is_file():
                failed_count += 1
                continue

            dest_local = out_dir / dest_rel
            dest_local.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(local_src, dest_local)

            aplicar_metadados_fallback(
                dest_local,
                {
                    "artist": final_artist,
                    "album_artist": final_artist,
                    "album": final_album,
                    "title": final_title,
                    "year": final_year,
                    "track": final_track,
                    "cover_bytes": cover_bytes,
                    "cover_is_png": cover_is_png,
                },
                overwrite=True,
                fetch_cover_if_missing=True,
            )

            # So marca a origem para apagar se o caminho mudou (para Singles que continuaram em Singles,
            # o copy acima ja sobrescreveu o arquivo atualizado com tags e capa)
            orig_rel_full = f"{folder}/{rel_inside}".replace("\\", "/")
            if dest_rel.casefold() != orig_rel_full.casefold():
                moved_sources.append(rel_inside)

        if dry_run:
            return {"folder": folder, "found": len(files), "moved": len(files), "failed": 0, "purged": False}

        print(f"  [3/4] Enviando arquivos corrigidos para '{remote}'...")
        up = subprocess.run(
            [
                "rclone",
                "copy",
                str(out_dir),
                remote,
                "--transfers",
                str(config.get("rclone_transfers", 3)),
                "--checkers",
                str(config.get("rclone_checkers", 4)),
                "--tpslimit",
                str(config.get("rclone_tpslimit", 2)),
                "--retries",
                str(config.get("rclone_retries", 5)),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if up.returncode != 0:
            print(f"  [ERRO] Falha ao subir corrigidos de '{folder}': {up.stderr.strip()}")
            return {"folder": folder, "found": len(files), "moved": 0, "failed": len(files), "purged": False}

        print(f"  [4/4] Removendo arquivos antigos de '{folder}'...")
        purged = False
        if failed_count == 0 and len(moved_sources) == len(files):
            # Todos os arquivos mudaram para pastas de albuns reais -> apaga a pasta incorreta inteira
            p_res = subprocess.run(
                ["rclone", "purge", f"{remote}/{folder}"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            purged = p_res.returncode == 0
            if purged:
                print(f"  [OK] Pasta incorreta removida do Drive: '{folder}'")
            else:
                print(f"  [AVISO] Nao foi possivel remover pasta '{folder}': {p_res.stderr.strip()}")
        else:
            for rel_inside in moved_sources:
                subprocess.run(
                    ["rclone", "deletefile", f"{remote}/{folder}/{rel_inside}"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
            subprocess.run(
                ["rclone", "rmdirs", f"{remote}/{folder}"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )

        return {
            "folder": folder,
            "found": len(files),
            "moved": len(files) - failed_count,
            "failed": failed_count,
            "purged": purged,
        }
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def main():
    _configure_utf8_console()
    parser = argparse.ArgumentParser(
        description="Corrige pastas recentes mal organizadas no Google Drive (tags, capa covr e Artista/Album)."
    )
    parser.add_argument(
        "--folders",
        nargs="*",
        help="Pastas relativas especificas dentro do remote (ex: 'Pearl Jam/This Is Pearl Jam')",
    )
    parser.add_argument("--dry-run", action="store_true", help="Apenas simula sem alterar o Google Drive")
    parser.add_argument("--no-refresh", action="store_true", help="Nao atualiza catalogo_cache.json ao final")
    args = parser.parse_args()

    config = load_config()
    remote = load_remote(config)
    cache = load_catalog_cache(CATALOG_CACHE_FILE)
    artist_map, album_map = build_canonical_maps(cache)

    folders = args.folders if args.folders else detect_misorganized_folders(cache)
    print(f"Remote: {remote}")
    print(f"Pastas alvo ({len(folders)}): {', '.join(folders)}")

    summary = []
    for folder in folders:
        st = fix_folder_on_drive(
            remote=remote,
            folder=folder,
            config=config,
            artist_map=artist_map,
            album_map=album_map,
            dry_run=args.dry_run,
        )
        summary.append(st)

    total_moved = sum(s["moved"] for s in summary)
    total_purged = sum(1 for s in summary if s["purged"])
    print("\n========================================")
    print(f"RESUMO: {total_moved} faixa(s) processada(s) | {total_purged} pasta(s) incorreta(s) removida(s)")
    print("========================================")

    if not args.dry_run and not args.no_refresh and total_moved > 0:
        print("\nAtualizando catalogo_cache.json direto do Google Drive...")
        refresh_full_catalog(
            remote=remote,
            ignored=load_ignored_folders(config),
            config=config,
            cache_path=CATALOG_CACHE_FILE,
            log_cb=print,
        )


if __name__ == "__main__":
    main()
