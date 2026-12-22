import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Callable

from core.audio_cache import AUDIO_CACHE_DIR, get_cached_audio_path, invalidate_cached_audio
from core.catalog import (
    AUDIO_EXTENSIONS,
    CATALOG_CACHE_FILE,
    SUBPROCESS_NO_WINDOW_FLAGS,
    RcloneError,
    format_rclone_error,
    load_catalog_cache,
    save_catalog_cache,
    sort_key_alpha,
)
from core.covers import lookup_track_metadata
from core.downloader import (
    _build_silent_startupinfo,
    _sanitize_path_segment,
    aplicar_metadados_fallback,
    extrair_metadados_originais,
    run_streaming_subprocess,
)


def _clean_rel_path(rel_path: str) -> str:
    clean = str(rel_path or "").strip().replace("\\", "/").lstrip("/")
    if not clean:
        raise ValueError("Caminho relativo da faixa nao informado.")
    parts = [p for p in clean.split("/") if p]
    if any(p in {".", ".."} for p in parts):
        raise ValueError("Caminho relativo da faixa invalido.")
    ext = Path(clean).suffix.lower()
    if ext not in AUDIO_EXTENSIONS:
        raise ValueError(f"Extensao de audio nao suportada: {ext or '(vazia)'}.")
    return clean


def inspect_track_metadata(
    rel_path: str,
    cache_dir: Path = AUDIO_CACHE_DIR,
) -> dict:
    """Le metadados do arquivo em cache_audio/ (se disponivel) ou extrai do caminho relativo."""
    clean_rel = _clean_rel_path(rel_path)
    cached_file = get_cached_audio_path(clean_rel, cache_dir=cache_dir, touch=False)
    local_path = cached_file if cached_file is not None else Path(clean_rel)
    meta = extrair_metadados_originais(local_path, clean_rel)
    return {
        "path": clean_rel,
        "filename": Path(clean_rel).name,
        "ext": Path(clean_rel).suffix.lower(),
        "artist": meta.get("artist") or "",
        "album_artist": meta.get("album_artist") or meta.get("artist") or "",
        "album": meta.get("album") or "",
        "title": meta.get("title") or Path(clean_rel).stem,
        "year": meta.get("year") or "",
        "track": meta.get("track"),
        "has_cover": bool(meta.get("cover_bytes")),
        "from_audio_cache": cached_file is not None,
    }


def update_catalog_cache_track_move(
    old_rel: str,
    new_rel: str | None,
    cache_path: Path = CATALOG_CACHE_FILE,
) -> None:
    """Atualiza catalogo_cache.json localmente apos renomear/mover ou apagar uma faixa."""
    cache = load_catalog_cache(cache_path)
    if not cache:
        return

    tba: dict[str, list[str]] = cache.setdefault("tracks_by_artist", {})
    counts: dict[str, int] = cache.setdefault("counts", {})
    artists_set = set(cache.get("artists") or [])

    old_norm = old_rel.strip().replace("\\", "/").lstrip("/")
    old_key = old_norm.casefold()
    old_artist = old_norm.split("/", 1)[0] if "/" in old_norm else ""

    if old_artist and old_artist in tba:
        filtered = [p for p in tba[old_artist] if p.strip().replace("\\", "/").lstrip("/").casefold() != old_key]
        if filtered:
            tba[old_artist] = filtered
            counts[old_artist] = len(filtered)
        else:
            tba.pop(old_artist, None)
            counts.pop(old_artist, None)
            artists_set.discard(old_artist)

    if new_rel:
        new_norm = new_rel.strip().replace("\\", "/").lstrip("/")
        if "/" in new_norm:
            new_artist = new_norm.split("/", 1)[0]
            artists_set.add(new_artist)
            lst = tba.setdefault(new_artist, [])
            if all(p.casefold() != new_norm.casefold() for p in lst):
                lst.append(new_norm)
                lst.sort(key=lambda p: p.casefold())
            counts[new_artist] = len(lst)

    sorted_artists = sorted(artists_set, key=sort_key_alpha)
    cache["artists"] = sorted_artists
    cache["total_artists"] = len(sorted_artists)
    cache["total_tracks"] = sum(int(counts.get(a, 0)) for a in sorted_artists)
    save_catalog_cache(cache, cache_path)


def update_track_metadata_on_drive(
    rel_path: str,
    remote: str,
    config: dict,
    *,
    title: str = "",
    artist: str = "",
    album_artist: str = "",
    album: str = "",
    year: str = "",
    track: int | None = None,
    new_filename: str = "",
    auto_fix: bool = False,
    fetch_cover: bool = True,
    organize_folder: bool = False,
    audio_cache_dir: Path = AUDIO_CACHE_DIR,
    catalog_cache_path: Path = CATALOG_CACHE_FILE,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    """
    Edita metadados/capa de uma faixa no Drive (opcionalmente renomeando ou reorganizando em Artista/Album).
    Grava tags e capa (covr/APIC) com mutagen, envia ao Drive via rclone e atualiza os caches locais.
    """
    clean_rel = _clean_rel_path(rel_path)
    ext = Path(clean_rel).suffix.lower() or ".m4a"
    subprocess_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}

    tmp_dir = Path(tempfile.mkdtemp(prefix=f"mf_edit_{uuid.uuid4().hex[:6]}_"))
    local_file = tmp_dir / Path(clean_rel).name

    try:
        cached = get_cached_audio_path(clean_rel, cache_dir=audio_cache_dir, touch=False)
        if cached is not None:
            if log_cb:
                log_cb(f"[1/4] Usando copia local em cache de '{clean_rel}'...")
            shutil.copy2(cached, local_file)
        else:
            if log_cb:
                log_cb(f"[1/4] Baixando '{clean_rel}' do Google Drive...")
            rc_dl = run_streaming_subprocess(
                ["rclone", "copyto", f"{remote}/{clean_rel}", str(local_file)],
                env=subprocess_env,
                log_cb=log_cb,
            )
            if rc_dl != 0 or not local_file.is_file():
                raise RuntimeError(f"Falha ao baixar '{clean_rel}' do Google Drive (codigo {rc_dl}).")

        orig_meta = extrair_metadados_originais(local_file, clean_rel)

        final_artist = artist.strip() or orig_meta.get("artist") or ""
        final_album_artist = album_artist.strip() or final_artist
        final_album = album.strip() or orig_meta.get("album") or ""
        final_title = title.strip() or orig_meta.get("title") or Path(clean_rel).stem
        final_year = str(year or "").strip() or orig_meta.get("year") or ""
        final_track = track if (isinstance(track, int) and track > 0) else orig_meta.get("track")
        cover_bytes = orig_meta.get("cover_bytes")
        cover_is_png = bool(orig_meta.get("cover_is_png"))

        if auto_fix:
            if log_cb:
                log_cb(f"[2/4] Consultando metadados oficiais + capa (Deezer/iTunes) para '{final_artist} - {final_title}'...")
            api_meta = lookup_track_metadata(final_artist, final_title, download_cover=True)
            if api_meta:
                final_artist = api_meta.get("artist") or final_artist
                final_album_artist = api_meta.get("album_artist") or final_artist
                final_album = api_meta.get("album") or final_album
                final_title = api_meta.get("title") or final_title
                final_year = api_meta.get("year") or final_year
                final_track = api_meta.get("track") or final_track
                if api_meta.get("cover_bytes"):
                    cover_bytes = api_meta["cover_bytes"]
                    cover_is_png = bool(api_meta.get("cover_is_png"))
                if log_cb:
                    log_cb(
                        f"  Encontrado ({api_meta.get('source')}): {final_artist} / {final_album} / "
                        f"{final_title} ({final_year or '----'})"
                    )
            elif log_cb:
                log_cb("  [AVISO] Nenhum resultado oficial encontrado na API; aplicando tags informadas.")
        elif log_cb:
            log_cb(f"[2/4] Preparando tags: {final_artist} / {final_album} / {final_title}")

        if log_cb:
            log_cb("[3/4] Gravando metadados e capa no arquivo com mutagen...")
        aplicar_metadados_fallback(
            local_file,
            {
                "artist": final_artist,
                "album_artist": final_album_artist,
                "album": final_album,
                "title": final_title,
                "year": final_year,
                "track": final_track,
                "cover_bytes": cover_bytes,
                "cover_is_png": cover_is_png,
            },
            overwrite=True,
            fetch_cover_if_missing=bool(fetch_cover or auto_fix),
        )

        # Determina caminho final no Drive
        parts = clean_rel.split("/")
        cur_parent = "/".join(parts[:-1]) if len(parts) > 1 else ""
        desired_name = new_filename.strip()
        if desired_name:
            desired_stem = Path(desired_name).stem if desired_name.lower().endswith(ext) else desired_name
            safe_file = f"{_sanitize_path_segment(desired_stem, fallback=Path(clean_rel).stem)}{ext}"
        elif organize_folder:
            safe_file = f"{_sanitize_path_segment(final_title, fallback=Path(clean_rel).stem)}{ext}"
        else:
            safe_file = Path(clean_rel).name

        if organize_folder and final_artist:
            art_seg = _sanitize_path_segment(final_artist, fallback=parts[0] if parts else "Desconhecido")
            alb_seg = _sanitize_path_segment(final_album or "Singles", fallback="Singles")
            new_rel = f"{art_seg}/{alb_seg}/{safe_file}"
        else:
            new_rel = f"{cur_parent}/{safe_file}" if cur_parent else safe_file

        moved = new_rel.casefold() != clean_rel.casefold()
        if log_cb:
            if moved:
                log_cb(f"[4/4] Enviando para novo caminho no Drive: {remote}/{new_rel}...")
            else:
                log_cb(f"[4/4] Atualizando arquivo no Drive: {remote}/{new_rel}...")

        rc_up = run_streaming_subprocess(
            ["rclone", "copyto", str(local_file), f"{remote}/{new_rel}"],
            env=subprocess_env,
            log_cb=log_cb,
        )
        if rc_up != 0:
            raise RuntimeError(f"Falha ao enviar arquivo atualizado para o Drive (codigo {rc_up}).")

        if moved:
            if log_cb:
                log_cb(f"  Removendo caminho antigo: {remote}/{clean_rel}...")
            subprocess.run(
                ["rclone", "deletefile", f"{remote}/{clean_rel}"],
                capture_output=True,
                creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
                startupinfo=_build_silent_startupinfo(),
            )
            if cur_parent:
                subprocess.run(
                    ["rclone", "rmdirs", f"{remote}/{cur_parent}"],
                    capture_output=True,
                    creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
                    startupinfo=_build_silent_startupinfo(),
                )

        invalidate_cached_audio(clean_rel, cache_dir=audio_cache_dir)
        if moved:
            invalidate_cached_audio(new_rel, cache_dir=audio_cache_dir)
            update_catalog_cache_track_move(clean_rel, new_rel, cache_path=catalog_cache_path)

        if log_cb:
            log_cb(f"[SUCESSO] Metadados atualizados em '{new_rel}'!")
        return {
            "ok": True,
            "old_path": clean_rel,
            "new_path": new_rel,
            "moved": moved,
            "artist": final_artist,
            "album_artist": final_album_artist,
            "album": final_album,
            "title": final_title,
            "year": final_year,
            "track": final_track,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def delete_track_from_drive(
    rel_path: str,
    remote: str,
    *,
    audio_cache_dir: Path = AUDIO_CACHE_DIR,
    catalog_cache_path: Path = CATALOG_CACHE_FILE,
) -> dict:
    """Apaga permanentemente uma faixa do Google Drive e limpa caches locais."""
    clean_rel = _clean_rel_path(rel_path)
    remote_target = f"{remote}/{clean_rel}"
    try:
        res = subprocess.run(
            ["rclone", "deletefile", remote_target],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60.0,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
            startupinfo=_build_silent_startupinfo(),
        )
    except FileNotFoundError as exc:
        raise RcloneError("Executavel 'rclone' nao encontrado no PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(f"Tempo limite excedido ao apagar '{clean_rel}'.") from exc
    except OSError as exc:
        raise RcloneError(f"Falha ao executar rclone deletefile: {exc}") from exc

    if res.returncode != 0:
        err_low = (res.stderr or "").lower()
        if "object not found" not in err_low and "not found" not in err_low:
            raise format_rclone_error(res.stderr, res.returncode, f"apagar '{clean_rel}' no Drive")

    invalidate_cached_audio(clean_rel, cache_dir=audio_cache_dir)
    update_catalog_cache_track_move(clean_rel, None, cache_path=catalog_cache_path)

    artist = clean_rel.split("/", 1)[0] if "/" in clean_rel else ""
    return {
        "ok": True,
        "deleted_path": clean_rel,
        "artist": artist,
    }
