import json
import re
import subprocess
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable

from mutagen import File as MutagenFile

from core.catalog import (
    AUDIO_EXTENSIONS,
    BASE_DIR,
    DEFAULT_IGNORED_FOLDERS,
    SUBPROCESS_NO_WINDOW_FLAGS,
    RcloneError,
    is_ignored_folder,
    normalize_artist_key,
    run_rclone,
    sort_key_alpha,
)
from core.downloader import safe_rmtree

RELATORIO_PATH = BASE_DIR / "auditoria_catalogo.txt"

PADROES_SUSPEITOS = re.compile(
    r"\b(official\s*video|music\s*video|videoclipe|lyric\s*video|visualizer|"
    r"live|ao\s*vivo|clip|clipe|full\s*album|teaser|trailer)\b",
    re.IGNORECASE,
)

TAMANHO_MIN_BYTES = 1_300_000
TAMANHO_MAX_LOSSY_BYTES = 14_500_000
DURACAO_MAX_SEGUNDOS = 450
BITRATE_MIN_KBPS = 128


def pontuar_grafia(nome: str) -> int:
    palavras = re.findall(r"[A-Za-zÀ-ÿ0-9]+", nome)
    return sum(1 for p in palavras if p[0].isupper())


def contar_arquivos_pasta_remota(remote: str, pasta: str) -> int:
    res = subprocess.run(
        ["rclone", "lsf", f"{remote}/{pasta}", "-R", "--files-only"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
    )
    if res.returncode != 0:
        return 0
    return sum(1 for l in res.stdout.splitlines() if l.strip())


def find_duplicate_artist_groups(
    remote: str,
    ignored: frozenset[str] = DEFAULT_IGNORED_FOLDERS,
    counts_hint: dict[str, int] | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> list[dict]:
    """Detecta grupos de pastas duplicadas na raiz (ex: 'Blink 182' e 'blink-182')."""
    if log_cb:
        log_cb(f"Listando pastas na raiz de '{remote}'...")
    stdout = run_rclone(["lsf", remote, "--dirs-only"], action=f"listar pastas em '{remote}'")
    pastas = [l.strip().rstrip("/") for l in stdout.splitlines() if l.strip()]

    grupos: dict[str, list[str]] = {}
    for p in pastas:
        if is_ignored_folder(p, ignored):
            continue
        chave = normalize_artist_key(p)
        if not chave:
            continue
        grupos.setdefault(chave, []).append(p)

    duplicados = {k: sorted(v, key=sort_key_alpha) for k, v in grupos.items() if len(v) > 1}
    if log_cb:
        log_cb(f"[OK] {len(duplicados)} grupo(s) de pastas duplicadas encontrado(s).")

    result: list[dict] = []
    for chave, opcoes in sorted(duplicados.items()):
        contagens = {}
        for p in opcoes:
            if counts_hint is not None and p in counts_hint:
                contagens[p] = counts_hint[p]
            else:
                contagens[p] = contar_arquivos_pasta_remota(remote, p)

        sugerida = max(opcoes, key=lambda p: (contagens[p], pontuar_grafia(p)))
        result.append(
            {
                "key": chave,
                "suggested": sugerida,
                "options": [
                    {
                        "name": p,
                        "count": contagens[p],
                        "suggested": p == sugerida,
                    }
                    for p in opcoes
                ],
            }
        )

    return result


def merge_artist_folders(
    remote: str,
    origins: list[str],
    destination: str,
    config: dict,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    """Mescla pastas de origem na pasta destino no Google Drive."""
    dest = destination.strip()
    orig_list = [o.strip() for o in origins if o.strip() and o.strip() != dest]
    if not dest or not orig_list:
        raise ValueError("Informe destino e pelo menos uma pasta de origem diferente.")

    merged: list[str] = []
    for origem in orig_list:
        if log_cb:
            log_cb(f"Mesclando '{origem}' --> '{dest}'...")
        run_rclone(
            [
                "move",
                f"{remote}/{origem}",
                f"{remote}/{dest}",
                "--delete-empty-src-dirs",
                "--ignore-existing",
                "--transfers",
                str(config.get("rclone_transfers", 3)),
                "--checkers",
                str(config.get("rclone_checkers", 4)),
                "--tpslimit",
                str(config.get("rclone_tpslimit", 2)),
                "--retries",
                str(config.get("rclone_retries", 5)),
                "--log-level",
                "ERROR",
            ],
            action=f"mesclar '{origem}' em '{dest}'",
            timeout=300.0,
        )
        subprocess.run(
            ["rclone", "rmdirs", f"{remote}/{origem}"],
            capture_output=True,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
        )
        subprocess.run(
            ["rclone", "rmdir", f"{remote}/{origem}"],
            capture_output=True,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
        )
        merged.append(origem)
        if log_cb:
            log_cb(f"[OK] '{origem}' unificada em '{dest}'.")

    return {"ok": True, "destination": dest, "merged": merged}


def formatar_duracao(segundos: float) -> str:
    m, s = divmod(int(segundos), 60)
    return f"{m}:{s:02d}"


def inspecionar_arquivo_local(remote_alvo: str, rel_path: str) -> tuple[float | None, int | None]:
    tmp_dir = BASE_DIR / f".tmp_audit_{uuid.uuid4().hex[:8]}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    local_file = tmp_dir / Path(rel_path).name
    try:
        res = subprocess.run(
            ["rclone", "copyto", f"{remote_alvo}/{rel_path}", str(local_file)],
            capture_output=True,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
        )
        if res.returncode != 0 or not local_file.is_file():
            return None, None

        duracao = None
        bitrate_kbps = None
        try:
            audio = MutagenFile(local_file)
            if audio and getattr(audio, "info", None):
                duracao = getattr(audio.info, "length", None)
                br = getattr(audio.info, "bitrate", None)
                if br:
                    bitrate_kbps = int(br // 1000)
        except Exception:
            pass
        return duracao, bitrate_kbps
    finally:
        safe_rmtree(tmp_dir)


def analyze_audit_items(
    itens: list[dict],
    remote_alvo: str,
    prefix_artist: str = "",
    inspect_tags: bool = False,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    """Analisa itens vindos do `rclone lsjson` e produz estrutura para tabela GUI e relatório TXT."""
    arquivos_audio = [
        it for it in itens if Path(str(it.get("Path", ""))).suffix.lower() in AUDIO_EXTENSIONS
    ]

    rows: list[dict] = []
    suspeitos_nome: list[str] = []
    suspeitos_bitrate: list[str] = []
    suspeitos_duracao: list[str] = []

    for it in sorted(arquivos_audio, key=lambda x: str(x.get("Path", ""))):
        rel = str(it.get("Path", "")).replace("\\", "/").lstrip("/")
        full_rel = f"{prefix_artist}/{rel}" if prefix_artist else rel
        size = int(it.get("Size") or 0)
        ext = Path(rel).suffix.lower()
        size_mb = round(size / (1024 * 1024), 2)

        m_termo = PADROES_SUSPEITOS.search(Path(rel).stem)
        flag_tamanho_baixo = size < TAMANHO_MIN_BYTES
        flag_tamanho_alto = ext in {".m4a", ".mp3", ".opus", ".ogg"} and size > TAMANHO_MAX_LOSSY_BYTES

        if not (m_termo or flag_tamanho_baixo or flag_tamanho_alto):
            continue

        duracao = None
        bitrate_kbps = None
        if inspect_tags:
            if log_cb:
                log_cb(f"  Inspecionando tags: {full_rel}")
            duracao, bitrate_kbps = inspecionar_arquivo_local(remote_alvo, rel)

        categories: list[str] = []
        reasons: list[str] = []

        if m_termo:
            categories.append("clip_live")
            detalhe = f" | duracao: {formatar_duracao(duracao)}" if duracao else ""
            reasons.append(f"Termo suspeito: '{m_termo.group(0)}'")
            suspeitos_nome.append(f"{full_rel} (termo: '{m_termo.group(0)}' | {size_mb:.2f} MB{detalhe})")

        if bitrate_kbps is not None:
            if bitrate_kbps < BITRATE_MIN_KBPS:
                categories.append("low_bitrate")
                reasons.append(f"Bitrate baixo: {bitrate_kbps} kbps")
                suspeitos_bitrate.append(f"{full_rel} ({bitrate_kbps} kbps | {size_mb:.2f} MB)")
        elif flag_tamanho_baixo:
            kbps_est = int((size * 8) / 180 / 1000)
            categories.append("low_bitrate")
            reasons.append(f"Arquivo pequeno ({size_mb:.2f} MB, ~{kbps_est} kbps est.)")
            suspeitos_bitrate.append(f"{full_rel} ({size_mb:.2f} MB | ~{kbps_est} kbps estimados p/ 3min)")

        if duracao is not None:
            if duracao > DURACAO_MAX_SEGUNDOS:
                categories.append("long_duration")
                reasons.append(f"Duracao longa: {formatar_duracao(duracao)}")
                suspeitos_duracao.append(f"{full_rel} (duracao: {formatar_duracao(duracao)} | {size_mb:.2f} MB)")
        elif flag_tamanho_alto:
            min_est = (size * 8) / (256_000 * 60)
            categories.append("long_duration")
            reasons.append(f"Arquivo grande ({size_mb:.2f} MB, ~{min_est:.1f} min est.)")
            suspeitos_duracao.append(f"{full_rel} ({size_mb:.2f} MB | ~{min_est:.1f} min estimados a 256 kbps)")

        if not categories:
            continue

        parts = full_rel.split("/")
        artist_name = parts[0] if len(parts) >= 2 else ""
        album_name = parts[1] if len(parts) >= 3 else "(Raiz)"
        rows.append(
            {
                "path": full_rel,
                "artist": artist_name,
                "album": album_name,
                "filename": parts[-1],
                "ext": ext.lstrip("."),
                "size_mb": size_mb,
                "duration": formatar_duracao(duracao) if duracao is not None else None,
                "bitrate_kbps": bitrate_kbps,
                "categories": categories,
                "primary_category": categories[0],
                "reason": " · ".join(reasons),
            }
        )

    return {
        "total_analyzed": len(arquivos_audio),
        "items": rows,
        "summary": {
            "clip_live": len(suspeitos_nome),
            "low_bitrate": len(suspeitos_bitrate),
            "long_duration": len(suspeitos_duracao),
            "total_issues": len(rows),
        },
        "suspeitos_nome": suspeitos_nome,
        "suspeitos_bitrate": suspeitos_bitrate,
        "suspeitos_duracao": suspeitos_duracao,
    }


def run_catalog_audit(
    remote_base: str,
    artist_filter: str | None = None,
    inspect_tags: bool = False,
    save_report: bool = True,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    artist_clean = (artist_filter or "").strip().strip("/")
    remote_alvo = f"{remote_base}/{artist_clean}" if artist_clean else remote_base
    titulo_escopo = f"Artista: {artist_clean}" if artist_clean else f"Catalogo completo ({remote_base})"

    if log_cb:
        log_cb(f"Escaneando metadados em '{remote_alvo}' via rclone lsjson...")

    stdout = run_rclone(
        ["lsjson", remote_alvo, "-R", "--files-only"],
        action=f"auditar '{remote_alvo}'",
        timeout=240.0,
    )
    try:
        itens = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RcloneError(f"Resposta JSON invalida do rclone lsjson: {exc}") from exc

    analyzed = analyze_audit_items(
        itens,
        remote_alvo=remote_alvo,
        prefix_artist=artist_clean,
        inspect_tags=inspect_tags,
        log_cb=log_cb,
    )

    linhas = [
        "============================================================",
        "           RELATÓRIO DE AUDITORIA DO CATÁLOGO",
        "============================================================",
        f"Data/Hora : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Escopo    : {titulo_escopo}",
        f"Total     : {analyzed['total_analyzed']} faixa(s) analisada(s)",
        "------------------------------------------------------------",
        f"\n[1] Nomes suspeitos de Clipe / Live ({len(analyzed['suspeitos_nome'])}):",
    ]
    linhas.extend(f"  - {s}" for s in analyzed["suspeitos_nome"]) if analyzed["suspeitos_nome"] else linhas.append("  Nenhum encontrado.")
    linhas.append(f"\n[2] Bitrate baixo (< 128 kbps) ou arquivo muito pequeno ({len(analyzed['suspeitos_bitrate'])}):")
    linhas.extend(f"  - {s}" for s in analyzed["suspeitos_bitrate"]) if analyzed["suspeitos_bitrate"] else linhas.append("  Nenhum encontrado.")
    linhas.append(f"\n[3] Duração atípica (> 7m30s) ou arquivo muito grande ({len(analyzed['suspeitos_duracao'])}):")
    linhas.extend(f"  - {s}" for s in analyzed["suspeitos_duracao"]) if analyzed["suspeitos_duracao"] else linhas.append("  Nenhum encontrado.")
    linhas.append("\n============================================================")
    report_text = "\n".join(linhas) + "\n"

    if save_report:
        RELATORIO_PATH.write_text(report_text, encoding="utf-8")

    if log_cb:
        log_cb(
            f"[OK] Auditoria concluida: {analyzed['total_analyzed']} faixa(s) analisadas, "
            f"{analyzed['summary']['total_issues']} alerta(s)."
        )

    return {
        "scope": titulo_escopo,
        "total_analyzed": analyzed["total_analyzed"],
        "summary": analyzed["summary"],
        "items": analyzed["items"],
        "report_text": report_text,
        "report_path": str(RELATORIO_PATH) if save_report else None,
    }


def list_artists_with_loose_tracks(catalog_cache_path: Path | None = None) -> list[dict]:
    """Lista artistas do catalogo local que possuem faixas soltas na raiz (sem pasta de album)."""
    from core.catalog import CATALOG_CACHE_FILE, load_catalog_cache

    cache = load_catalog_cache(catalog_cache_path or CATALOG_CACHE_FILE)
    if not cache:
        return []
    tba: dict[str, list[str]] = cache.get("tracks_by_artist") or {}
    results: list[dict] = []
    for artist in sorted(tba.keys(), key=sort_key_alpha):
        loose: list[str] = []
        for rel in tba.get(artist) or []:
            clean = str(rel or "").strip().replace("\\", "/").lstrip("/")
            if not clean or not clean.lower().endswith(AUDIO_EXTENSIONS):
                continue
            parts = [p for p in clean.split("/") if p]
            if len(parts) == 2:
                loose.append(clean)
        if loose:
            results.append({"artist": artist, "loose_count": len(loose), "tracks": sorted(loose, key=lambda s: s.casefold())})
    return results


def _list_loose_tracks_for_artist_live(remote: str, artist: str) -> list[str]:
    """Lista arquivos de audio soltos diretamente na raiz de gdrive:Musicas/{artist}."""
    stdout = run_rclone(
        ["lsf", f"{remote}/{artist}", "--files-only", "--max-depth", "1"],
        action=f"listar faixas soltas em '{remote}/{artist}'",
        timeout=60.0,
    )
    tracks: list[str] = []
    for line in stdout.splitlines():
        name = line.strip().strip("/")
        if not name or "/" in name:
            continue
        if Path(name).suffix.lower() in AUDIO_EXTENSIONS:
            tracks.append(f"{artist}/{name}")
    return sorted(tracks, key=lambda s: s.casefold())


def _is_usable_album_tag(album: str, artist: str) -> bool:
    from core.covers import LOOSE_ALBUM_MARKERS, is_likely_playlist_name

    clean = str(album or "").strip()
    if not clean:
        return False
    if clean.lower() in LOOSE_ALBUM_MARKERS:
        return False
    if is_likely_playlist_name(clean, artist_hint=artist):
        return False
    return True


def scan_loose_tracks_for_organization(
    remote: str,
    *,
    artist: str = "",
    all_with_loose: bool = False,
    read_tags: bool = True,
    audio_cache_dir: Path | None = None,
    catalog_cache_path: Path | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    """
    Escaneia faixas soltas na raiz de um artista (ou de todos com faixas soltas),
    le tags internas (mutagen) e consulta Deezer/iTunes para montar previa editavel antes de mover.
    """
    import tempfile
    from core.audio_cache import AUDIO_CACHE_DIR, get_cached_audio_path
    from core.catalog import CATALOG_CACHE_FILE
    from core.covers import (
        _download_track_head_for_cover,
        clean_track_title_for_lookup,
        extract_embedded_cover_from_file,
        lookup_track_metadata,
    )
    from core.downloader import extrair_metadados_originais

    a_cache = audio_cache_dir if audio_cache_dir is not None else AUDIO_CACHE_DIR
    c_cache = catalog_cache_path if catalog_cache_path is not None else CATALOG_CACHE_FILE
    target_artist = artist.strip().strip("/")

    targets: list[tuple[str, list[str]]] = []
    if target_artist and not all_with_loose:
        if log_cb:
            log_cb(f"Listando faixas soltas na raiz de '{remote}/{target_artist}'...")
        try:
            loose = _list_loose_tracks_for_artist_live(remote, target_artist)
        except RcloneError:
            # Fallback para cache local se rclone falhar ou em testes offline
            cached_artists = list_artists_with_loose_tracks(c_cache)
            matched = next(
                (a for a in cached_artists if a["artist"].casefold() == target_artist.casefold()),
                None,
            )
            loose = matched["tracks"] if matched else []
        if loose:
            targets.append((target_artist, loose))
    else:
        if log_cb:
            log_cb("Buscando artistas com faixas soltas no catálogo local...")
        for entry in list_artists_with_loose_tracks(c_cache):
            targets.append((entry["artist"], entry["tracks"]))

    total_files = sum(len(lst) for _, lst in targets)
    if log_cb:
        log_cb(f"Encontrada(s) {total_files} faixa(s) solta(s) em {len(targets)} artista(s).")

    preview_items: list[dict] = []
    idx_global = 0
    for art_name, rel_list in targets:
        for rel_path in rel_list:
            idx_global += 1
            filename = Path(rel_path).name
            stem_title = re.sub(r"^\s*\d{1,3}\s*[-._)]\s+", "", Path(filename).stem).strip() or Path(filename).stem
            if log_cb:
                log_cb(f"[{idx_global}/{total_files}] Analisando '{rel_path}'...")

            tag_meta: dict = {}
            has_embedded_cover = False

            # 1. Tenta ler tags internas do cache_audio ou dos primeiros 512 KB do Drive
            cached_file = get_cached_audio_path(rel_path, cache_dir=a_cache, touch=False)
            if cached_file is not None:
                tag_meta = extrair_metadados_originais(cached_file, rel_path)
                has_embedded_cover = bool(tag_meta.get("cover_bytes") or extract_embedded_cover_from_file(cached_file))
            elif read_tags:
                ext = Path(filename).suffix.lower() or ".m4a"
                tmp_head = Path(tempfile.gettempdir()) / f"mf_loose_{uuid.uuid4().hex[:8]}{ext}"
                try:
                    if _download_track_head_for_cover(remote, rel_path, tmp_head):
                        tag_meta = extrair_metadados_originais(tmp_head, rel_path)
                        has_embedded_cover = bool(
                            tag_meta.get("cover_bytes") or extract_embedded_cover_from_file(tmp_head)
                        )
                finally:
                    try:
                        if tmp_head.is_file():
                            tmp_head.unlink(missing_ok=True)
                    except OSError:
                        pass

            raw_title = (tag_meta.get("title") or stem_title).strip()
            search_title = clean_track_title_for_lookup(raw_title) or raw_title
            tag_album = str(tag_meta.get("album") or "").strip()
            tag_year = str(tag_meta.get("year") or "").strip()
            tag_track = tag_meta.get("track")

            # 2. Consulta Deezer / iTunes Search API para obter album oficial, ano, numero e capa
            api_meta = lookup_track_metadata(art_name, search_title, download_cover=False)

            suggested_album = ""
            year = tag_year
            track_num = tag_track
            cover_url = ""
            source = "none"

            if _is_usable_album_tag(tag_album, art_name):
                suggested_album = tag_album
                source = "tags"

            if api_meta:
                api_alb = str(api_meta.get("album") or "").strip()
                if not suggested_album and _is_usable_album_tag(api_alb, art_name):
                    suggested_album = api_alb
                    source = str(api_meta.get("source") or "api")
                elif suggested_album and api_alb:
                    source = f"tags+{api_meta.get('source') or 'api'}"
                if not year and api_meta.get("year"):
                    year = str(api_meta["year"])
                if not track_num and api_meta.get("track"):
                    track_num = api_meta["track"]
                if api_meta.get("cover_url"):
                    cover_url = str(api_meta["cover_url"])

            preview_items.append(
                {
                    "rel_path": rel_path,
                    "artist": art_name,
                    "filename": filename,
                    "title": raw_title,
                    "search_title": search_title,
                    "suggested_album": suggested_album,
                    "year": year,
                    "track": track_num,
                    "cover_url": cover_url,
                    "has_embedded_cover": has_embedded_cover,
                    "source": source,
                    "selected": bool(suggested_album),
                }
            )

    if log_cb:
        matched_cnt = sum(1 for it in preview_items if it["suggested_album"])
        log_cb(f"[OK] Pré-visualização pronta: {matched_cnt}/{len(preview_items)} faixa(s) com álbum identificado.")

    return {
        "total": len(preview_items),
        "matched": sum(1 for it in preview_items if it["suggested_album"]),
        "items": preview_items,
    }


def apply_loose_tracks_organization(
    remote: str,
    items: list[dict],
    config: dict,
    *,
    audio_cache_dir: Path | None = None,
    catalog_cache_path: Path | None = None,
    covers_cache_dir: Path | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    """
    Grava tags + capa (se faltando) via mutagen e move cada faixa selecionada para
    gdrive:Musicas/{Artista}/{Album}/{Arquivo} via rclone moveto, atualizando caches locais.
    """
    import os
    import shutil
    import tempfile
    from core.audio_cache import AUDIO_CACHE_DIR, get_cached_audio_path, invalidate_cached_audio
    from core.catalog import CATALOG_CACHE_FILE
    from core.covers import COVERS_CACHE_DIR, _download_image_bytes, invalidate_cover_cache
    from core.downloader import (
        _build_silent_startupinfo,
        _sanitize_path_segment,
        aplicar_metadados_fallback,
        extrair_metadados_originais,
        run_streaming_subprocess,
    )
    from core.track_ops import update_catalog_cache_track_move

    a_cache = audio_cache_dir if audio_cache_dir is not None else AUDIO_CACHE_DIR
    c_cache = catalog_cache_path if catalog_cache_path is not None else CATALOG_CACHE_FILE
    cov_cache = covers_cache_dir if covers_cache_dir is not None else COVERS_CACHE_DIR
    subprocess_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}

    valid_items = [it for it in (items or []) if str(it.get("rel_path") or "").strip() and str(it.get("album") or "").strip()]
    moved: list[dict] = []
    failed: list[dict] = []

    for i, item in enumerate(valid_items, start=1):
        old_rel = str(item["rel_path"]).strip().replace("\\", "/").lstrip("/")
        artist = str(item.get("artist") or (old_rel.split("/", 1)[0] if "/" in old_rel else "")).strip()
        album_raw = str(item.get("album") or "").strip()
        year = str(item.get("year") or "").strip()
        title = str(item.get("title") or Path(old_rel).stem).strip()
        track_num = item.get("track")
        try:
            track_int = int(track_num) if track_num is not None and str(track_num).strip() else None
        except (TypeError, ValueError):
            track_int = None
        cover_url = str(item.get("cover_url") or "").strip()

        if not artist or not album_raw:
            failed.append({"rel_path": old_rel, "error": "Artista ou álbum vazio."})
            continue

        filename = Path(old_rel).name
        art_seg = _sanitize_path_segment(artist, fallback=artist)
        alb_seg = _sanitize_path_segment(album_raw, fallback="Album")
        new_rel = f"{art_seg}/{alb_seg}/{filename}"

        if log_cb:
            log_cb(f"[{i}/{len(valid_items)}] Organizando '{old_rel}' -> '{new_rel}'...")

        tmp_dir = Path(tempfile.mkdtemp(prefix=f"mf_org_{uuid.uuid4().hex[:6]}_"))
        local_file = tmp_dir / filename
        try:
            cached = get_cached_audio_path(old_rel, cache_dir=a_cache, touch=False)
            if cached is not None:
                shutil.copy2(cached, local_file)
            else:
                rc_dl = run_streaming_subprocess(
                    ["rclone", "copyto", f"{remote}/{old_rel}", str(local_file)],
                    env=subprocess_env,
                    log_cb=log_cb,
                )
                if rc_dl != 0 or not local_file.is_file():
                    raise RuntimeError(f"Falha ao baixar '{old_rel}' (codigo {rc_dl}).")

            orig_meta = extrair_metadados_originais(local_file, old_rel)
            cover_bytes = orig_meta.get("cover_bytes")
            cover_is_png = bool(orig_meta.get("cover_is_png"))
            if not cover_bytes and cover_url:
                dl_img = _download_image_bytes(cover_url)
                if dl_img:
                    cover_bytes, mime = dl_img
                    cover_is_png = mime == "image/png"

            aplicar_metadados_fallback(
                local_file,
                {
                    "artist": artist,
                    "album_artist": artist,
                    "album": album_raw,
                    "title": title,
                    "year": year,
                    "track": track_int,
                    "cover_bytes": cover_bytes,
                    "cover_is_png": cover_is_png,
                },
                overwrite=True,
                fetch_cover_if_missing=not bool(cover_bytes),
            )

            # Envia o arquivo com tags atualizadas diretamente para o destino via rclone moveto
            rc_mv = run_streaming_subprocess(
                ["rclone", "moveto", str(local_file), f"{remote}/{new_rel}"],
                env=subprocess_env,
                log_cb=log_cb,
            )
            if rc_mv != 0:
                raise RuntimeError(f"Falha ao enviar/mover para '{new_rel}' (codigo {rc_mv}).")

            # Remove a faixa solta antiga na raiz do artista
            if new_rel.casefold() != old_rel.casefold():
                subprocess.run(
                    ["rclone", "deletefile", f"{remote}/{old_rel}"],
                    capture_output=True,
                    creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
                    startupinfo=_build_silent_startupinfo(),
                )

            invalidate_cached_audio(old_rel, cache_dir=a_cache)
            invalidate_cached_audio(new_rel, cache_dir=a_cache)
            invalidate_cover_cache(artist, album_raw, cache_dir=cov_cache)
            invalidate_cover_cache(artist, "", cache_dir=cov_cache)
            update_catalog_cache_track_move(old_rel, new_rel, cache_path=c_cache)

            moved.append({"old_path": old_rel, "new_path": new_rel, "artist": artist, "album": album_raw, "title": title})
            if log_cb:
                log_cb(f"  [OK] Movida para '{new_rel}'.")
        except Exception as exc:
            failed.append({"rel_path": old_rel, "error": str(exc)})
            if log_cb:
                log_cb(f"  [ERRO] Falha em '{old_rel}': {exc}")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    if log_cb:
        log_cb(f"[CONCLUIDO] {len(moved)} faixa(s) organizada(s), {len(failed)} erro(s).")

    return {
        "ok": len(failed) == 0,
        "moved_count": len(moved),
        "failed_count": len(failed),
        "moved": moved,
        "failed": failed,
    }
