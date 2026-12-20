import importlib.util
import json
import os
import random
import re
import shutil
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import genre_lookup as gl
from core.catalog import (
    AUDIO_EXTENSIONS,
    BASE_DIR,
    BUNDLE_DIR,
    CATALOG_CACHE_FILE,
    RcloneError,
    SUBPROCESS_NO_WINDOW_FLAGS,
    build_artist_album_tree,
    fetch_tracks_for_artists,
    format_rclone_error,
    is_rclone_available,
    list_artist_tracks_live,
    load_catalog_cache,
    load_config,
    load_ignored_folders,
    load_remote,
    refresh_full_catalog,
    save_catalog_cache,
    sort_key_alpha,
)
from core.audio_cache import (
    AUDIO_CACHE_DIR,
    AUDIO_CACHE_MAX_BYTES,
    ensure_audio_cached,
    get_audio_cache_stats,
    get_cached_audio_path,
    invalidate_cached_audio,
)
from core.covers import COVERS_CACHE_DIR, get_or_fetch_cover
from core.downloader import (
    _build_silent_startupinfo,
    download_and_upload,
    replace_track_on_drive,
    resolve_spotdl_command,
)
from core.jobs import JobManager
from core.maintenance import (
    find_duplicate_artist_groups,
    merge_artist_folders,
    run_catalog_audit,
)
from core.playlists import (
    build_m3u8_content,
    build_playlist_mosaic_covers,
    extract_artist_from_track_line,
    filter_artist_tracks,
    format_artists_cola,
    list_remote_playlists,
    match_artists_by_names,
    normalize_rel_track_path,
    normalize_track_key,
    parse_existing_playlist,
    parse_playlist_track_item,
    parse_year_range_strict,
    read_remote_playlist,
    sanitize_playlist_filename,
    search_catalog_tracks,
    to_musicolet_rel_path,
    write_and_upload_playlist,
)

WEB_DIR = BUNDLE_DIR / "web" if (BUNDLE_DIR / "web").is_dir() else BASE_DIR / "web"
ASSETS_DIR = BUNDLE_DIR / "assets" if (BUNDLE_DIR / "assets").is_dir() else BASE_DIR / "assets"
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8000

AUDIO_CONTENT_TYPES = {
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".alac": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".wav": "audio/wav",
    ".aac": "audio/aac",
    ".wma": "audio/x-ms-wma",
}
STREAM_CHUNK_SIZE = 65536
RANGE_HEADER_RE = re.compile(r"^bytes=(\d*)-(\d*)$", re.IGNORECASE)
_DRIVE_CACHE_TTL = 3600.0  # 1 hora em memoria (invalidado ao atualizar Drive ou editar playlists)
_STREAM_SIZE_CACHE: dict[str, tuple[float, int]] = {}
_STREAM_SIZE_LOCK = threading.Lock()
_PLAYLIST_LIST_CACHE: dict[str, tuple[float, list[str]]] = {}
_PLAYLIST_CONTENT_CACHE: dict[str, tuple[float, str]] = {}
_PLAYLIST_CACHE_LOCK = threading.Lock()
_PREFETCH_IN_FLIGHT: set[str] = set()
_PREFETCH_LOCK = threading.Lock()
_ACTIVE_STREAM_PROCS: dict[str, set[subprocess.Popen]] = {}
_ACTIVE_STREAM_LOCK = threading.Lock()

job_manager = JobManager()
_shutdown_callback: Callable[[], None] | None = None


def invalidate_drive_read_caches() -> None:
    """Limpa caches em memoria de metadados lsjson e playlists .m3u8 lidas do Drive."""
    with _STREAM_SIZE_LOCK:
        _STREAM_SIZE_CACHE.clear()
    with _PLAYLIST_CACHE_LOCK:
        _PLAYLIST_LIST_CACHE.clear()
        _PLAYLIST_CONTENT_CACHE.clear()


def _get_cached_remote_playlists(remote: str, force_refresh: bool = False) -> list[str]:
    now = time.monotonic()
    if not force_refresh:
        with _PLAYLIST_CACHE_LOCK:
            cached = _PLAYLIST_LIST_CACHE.get(remote)
            if cached and (now - cached[0]) < _DRIVE_CACHE_TTL:
                return list(cached[1])
    playlists = list_remote_playlists(remote)
    with _PLAYLIST_CACHE_LOCK:
        _PLAYLIST_LIST_CACHE[remote] = (time.monotonic(), list(playlists))
    return playlists


def _get_cached_remote_playlist_content(
    remote: str,
    filename: str,
    force_refresh: bool = False,
) -> str:
    cache_key = f"{remote}/{filename}"
    now = time.monotonic()
    if not force_refresh:
        with _PLAYLIST_CACHE_LOCK:
            cached = _PLAYLIST_CONTENT_CACHE.get(cache_key)
            if cached and (now - cached[0]) < _DRIVE_CACHE_TTL:
                return cached[1]
    content = read_remote_playlist(remote, filename)
    with _PLAYLIST_CACHE_LOCK:
        _PLAYLIST_CONTENT_CACHE[cache_key] = (time.monotonic(), content)
    return content


def _update_cached_playlist_after_write(
    remote: str,
    old_filename: str | None,
    new_filename: str,
    new_content: str,
) -> None:
    now = time.monotonic()
    with _PLAYLIST_CACHE_LOCK:
        if old_filename and old_filename != new_filename:
            _PLAYLIST_CONTENT_CACHE.pop(f"{remote}/{old_filename}", None)
        _PLAYLIST_CONTENT_CACHE[f"{remote}/{new_filename}"] = (now, new_content)
        # Se a lista ja estava em cache, atualiza ou invalida para refletir nomes novos
        cached_list = _PLAYLIST_LIST_CACHE.get(remote)
        if cached_list is not None:
            names = list(cached_list[1])
            if new_filename not in names:
                names.append(new_filename)
                names.sort(key=sort_key_alpha)
                _PLAYLIST_LIST_CACHE[remote] = (now, names)


def _iter_local_file_range(file_path: Path, start: int, count: int):
    remaining = count
    with open(file_path, "rb") as f:
        if start > 0:
            f.seek(start)
        while remaining > 0:
            chunk = f.read(min(STREAM_CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def _build_local_audio_response(
    file_path: Path,
    content_type: str,
    range_header: str = "",
    method: str = "GET",
):
    total_size = file_path.stat().st_size
    headers: dict[str, str] = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=3600",
    }

    if method.upper() == "HEAD":
        headers["Content-Length"] = str(total_size)
        return Response(status_code=200, media_type=content_type, headers=headers)

    if range_header and total_size > 0:
        start, end = _parse_http_range(range_header, total_size)
        count = end - start + 1
        headers["Content-Range"] = f"bytes {start}-{end}/{total_size}"
        headers["Content-Length"] = str(count)
        return StreamingResponse(
            _iter_local_file_range(file_path, start, count),
            status_code=206,
            media_type=content_type,
            headers=headers,
        )

    headers["Content-Length"] = str(total_size)
    return StreamingResponse(
        _iter_local_file_range(file_path, 0, total_size),
        status_code=200,
        media_type=content_type,
        headers=headers,
    )


def _validate_stream_rel_path(raw_path: str) -> tuple[str, str]:
    clean = str(raw_path or "").strip().replace("\\", "/").lstrip("/")
    if not clean:
        raise HTTPException(status_code=400, detail="Parametro 'path' obrigatorio.")
    parts = [p for p in clean.split("/") if p]
    if any(p in {".", ".."} for p in parts):
        raise HTTPException(status_code=400, detail="Caminho de faixa invalido.")
    ext = Path(clean).suffix.lower()
    if ext not in AUDIO_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Formato de audio nao suportado: {ext or '(sem extensao)'}.")
    content_type = AUDIO_CONTENT_TYPES.get(ext, "application/octet-stream")
    return clean, content_type


def _get_remote_file_size(remote: str, clean_rel: str) -> int | None:
    """Retorna o tamanho exato (bytes) do arquivo no Drive com cache rapido em memoria."""
    cache_key = f"{remote}/{clean_rel}"
    now = time.monotonic()
    with _STREAM_SIZE_LOCK:
        cached = _STREAM_SIZE_CACHE.get(cache_key)
        if cached and (now - cached[0]) < _DRIVE_CACHE_TTL:
            return cached[1]

    commands = (
        ["rclone", "lsjson", "--stat", "--no-modtime", "--no-mimetype", cache_key],
        ["rclone", "lsjson", "--files-only", "--no-modtime", "--no-mimetype", cache_key],
    )
    last_stderr = ""
    last_rc = 0
    for cmd in commands:
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15.0,
                creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
                startupinfo=_build_silent_startupinfo(),
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail="Executavel 'rclone' nao encontrado no PATH.") from exc
        except Exception:
            continue

        last_rc = res.returncode
        last_stderr = (res.stderr or "").strip()
        if res.returncode != 0:
            err_low = last_stderr.lower()
            if "object not found" in err_low or "directory not found" in err_low:
                raise HTTPException(status_code=404, detail=f"Arquivo nao encontrado no Drive: '{clean_rel}'.")
            continue

        try:
            parsed = json.loads(res.stdout or "null")
        except json.JSONDecodeError:
            continue

        item = parsed[0] if isinstance(parsed, list) and parsed else (parsed if isinstance(parsed, dict) else None)
        if isinstance(item, dict) and item.get("Size") is not None:
            size = int(item["Size"])
            if size > 0:
                with _STREAM_SIZE_LOCK:
                    _STREAM_SIZE_CACHE[cache_key] = (now, size)
                return size

    if last_rc != 0 and last_stderr:
        err = format_rclone_error(last_stderr, last_rc, f"obter tamanho de '{clean_rel}'")
        if "nao encontrado" in err.message.lower():
            raise HTTPException(status_code=404, detail=err.message)
    return None


def _close_stream_process(proc: subprocess.Popen) -> None:
    try:
        if proc.stdout:
            proc.stdout.close()
    except Exception:
        pass
    try:
        if proc.stderr:
            proc.stderr.close()
    except Exception:
        pass
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
    except Exception:
        pass


def _register_stream_process(stream_key: str, proc: subprocess.Popen, cancel_previous: bool = True) -> None:
    """Registra processo rclone ativo e encerra processos antigos travados do mesmo cliente/faixa."""
    stale: list[subprocess.Popen] = []
    with _ACTIVE_STREAM_LOCK:
        bucket = _ACTIVE_STREAM_PROCS.setdefault(stream_key, set())
        if cancel_previous and bucket:
            stale = list(bucket)
            bucket.clear()
        bucket.add(proc)

    for old_proc in stale:
        _close_stream_process(old_proc)


def _unregister_stream_process(stream_key: str, proc: subprocess.Popen) -> None:
    with _ACTIVE_STREAM_LOCK:
        bucket = _ACTIVE_STREAM_PROCS.get(stream_key)
        if bucket:
            bucket.discard(proc)
            if not bucket:
                _ACTIVE_STREAM_PROCS.pop(stream_key, None)


def _iter_rclone_stream(
    proc: subprocess.Popen,
    first_chunk: bytes,
    stream_key: str | None = None,
):
    try:
        if first_chunk:
            yield first_chunk
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read(STREAM_CHUNK_SIZE)
            if not chunk:
                break
            yield chunk
    finally:
        if stream_key is not None:
            _unregister_stream_process(stream_key, proc)
        _close_stream_process(proc)


def _parse_http_range(range_header: str, total_size: int) -> tuple[int, int]:
    """Interpreta cabecalho HTTP Range 'bytes=start-end' e valida contra total_size."""
    match = RANGE_HEADER_RE.match((range_header or "").strip())
    if not match:
        raise HTTPException(
            status_code=416,
            detail="Cabecalho Range invalido.",
            headers={"Content-Range": f"bytes */{total_size}"},
        )
    start_str, end_str = match.groups()
    if not start_str and not end_str:
        raise HTTPException(
            status_code=416,
            detail="Cabecalho Range vazio.",
            headers={"Content-Range": f"bytes */{total_size}"},
        )
    if start_str:
        start = int(start_str)
        end = int(end_str) if end_str else total_size - 1
    else:
        suffix_len = int(end_str)
        if suffix_len <= 0:
            raise HTTPException(
                status_code=416,
                detail="Intervalo Range invalido.",
                headers={"Content-Range": f"bytes */{total_size}"},
            )
        start = max(0, total_size - suffix_len)
        end = total_size - 1

    if start >= total_size or start > end:
        raise HTTPException(
            status_code=416,
            detail="Intervalo de bytes fora do tamanho do arquivo.",
            headers={"Content-Range": f"bytes */{total_size}"},
        )
    end = min(end, total_size - 1)
    return start, end


def set_shutdown_callback(cb: Callable[[], None] | None) -> None:
    global _shutdown_callback
    _shutdown_callback = cb


def get_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip:
            return ip
    except OSError:
        pass
    return "127.0.0.1"


# --- Pydantic Models ---


class ReplaceTrackRequest(BaseModel):
    rel_path: str
    source_mode: str = "auto"  # auto | spotify | youtube
    spotify_url: str = ""
    youtube_url: str = ""


class FilterGenresRequest(BaseModel):
    genres: str = ""
    origin_mode: str = "todos"  # todos | internacional | nacional


class MatchNamesRequest(BaseModel):
    names: str = ""
    candidates: list[str] | None = None


class PlaylistPreviewRequest(BaseModel):
    artists: list[str] = Field(default_factory=list)
    year_range: str = ""
    audio_format: str = ""


class PlaylistGenerateRequest(BaseModel):
    name: str
    artists: list[str] = Field(default_factory=list)
    year_range: str = ""
    audio_format: str = ""
    save_local: bool = False


class PlaylistCompleteRequest(BaseModel):
    add_artists: list[str] = Field(default_factory=list)
    convert_to_m3u8: bool = True
    save_local: bool = False


class PlaylistSaveTracksRequest(BaseModel):
    tracks: list[str] = Field(default_factory=list)
    convert_to_m3u8: bool = True
    save_local: bool = False


class DownloadRequest(BaseModel):
    query: str
    mode: str = "auto"  # auto | track | album | playlist
    engine: str = "auto"  # auto | spotdl | yt-dlp


class MergeDuplicatesRequest(BaseModel):
    origins: list[str] = Field(default_factory=list)
    destination: str


class AuditRequest(BaseModel):
    artist_filter: str = ""
    inspect_tags: bool = False


def create_app(port: int = DEFAULT_PORT) -> FastAPI:
    app = FastAPI(title="Music Fetcher Studio", version="2.0.0")

    if WEB_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def serve_index():
        index_path = WEB_DIR / "index.html"
        if not index_path.is_file():
            return JSONResponse({"error": "Frontend web/index.html nao encontrado."}, status_code=404)
        return FileResponse(str(index_path))

    @app.get("/favicon.ico", include_in_schema=False)
    def serve_favicon():
        ico_path = ASSETS_DIR / "app_icon.ico"
        if ico_path.is_file():
            return FileResponse(str(ico_path), media_type="image/x-icon")
        return JSONResponse({"error": "Icone nao encontrado."}, status_code=404)

    @app.get("/assets/app_icon.png", include_in_schema=False)
    def serve_icon_png():
        png_path = ASSETS_DIR / "app_icon.png"
        if png_path.is_file():
            return FileResponse(str(png_path), media_type="image/png")
        return JSONResponse({"error": "Icone PNG nao encontrado."}, status_code=404)

    @app.get("/api/status")
    def api_status():
        config = load_config()
        remote = load_remote(config)
        lan_ip = get_lan_ip()
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        genre_cache = gl.load_genre_cache(gl.GENRE_CACHE_FILE)
        return {
            "remote": remote,
            "local_url": f"http://127.0.0.1:{port}",
            "lan_ip": lan_ip,
            "lan_url": f"http://{lan_ip}:{port}",
            "port": port,
            "dependencies": {
                "rclone": is_rclone_available(),
                "spotdl": resolve_spotdl_command() is not None,
                "ffmpeg": shutil.which("ffmpeg") is not None,
                "pywebview": importlib.util.find_spec("webview") is not None,
            },
            "catalog_cache": {
                "available": cache is not None,
                "updated_at": cache.get("updated_at") if cache else None,
                "total_artists": len(cache.get("artists", [])) if cache else 0,
                "total_tracks": cache.get("total_tracks", 0) if cache else 0,
            },
            "genre_cache": {
                "mapped_artists": len(genre_cache),
                "file": gl.GENRE_CACHE_FILE.name,
            },
            "audio_cache": get_audio_cache_stats(AUDIO_CACHE_DIR),
        }

    @app.post("/api/shutdown")
    def api_shutdown():
        def _delayed_exit():
            time.sleep(0.35)
            if _shutdown_callback is not None:
                _shutdown_callback()
            else:
                os._exit(0)

        threading.Thread(target=_delayed_exit, daemon=True).start()
        return {"ok": True, "message": "Servidor encerrando..."}

    # --- Catalog & Drive ---

    @app.get("/api/catalog")
    def api_get_catalog():
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        genre_cache = gl.load_genre_cache(gl.GENRE_CACHE_FILE)

        if not cache:
            return {
                "cached": False,
                "updated_at": None,
                "remote": load_remote(),
                "total_artists": 0,
                "total_tracks": 0,
                "artists": [],
                "top_genres": [],
            }

        artists_list = cache.get("artists") or []
        counts = cache.get("counts") or {}
        enriched = []
        for idx, name in enumerate(artists_list, start=1):
            g = gl.get_cached_entry(name, genre_cache)
            enriched.append(
                {
                    "index": idx,
                    "name": name,
                    "track_count": int(counts.get(name, 0)),
                    "genres": g.get("genres") or [],
                    "country": g.get("country") or "",
                    "nacional": g.get("nacional"),
                }
            )

        top_genres = [
            {"genre": g, "count": c}
            for g, c in gl.summarize_top_genres(artists_list, genre_cache, top_n=24)
        ]

        return {
            "cached": True,
            "updated_at": cache.get("updated_at"),
            "remote": cache.get("remote") or load_remote(),
            "total_artists": len(artists_list),
            "total_tracks": int(cache.get("total_tracks") or sum(counts.values())),
            "artists": enriched,
            "top_genres": top_genres,
        }

    @app.post("/api/catalog/refresh")
    def api_refresh_catalog():
        config = load_config()
        remote = load_remote(config)
        ignored = load_ignored_folders(config)

        def _task(log_cb):
            data = refresh_full_catalog(
                remote=remote,
                ignored=ignored,
                config=config,
                cache_path=CATALOG_CACHE_FILE,
                log_cb=log_cb,
            )
            invalidate_drive_read_caches()
            return {
                "updated_at": data["updated_at"],
                "total_artists": data["total_artists"],
                "total_tracks": data["total_tracks"],
            }

        job_id = job_manager.start_job("catalog_refresh", _task)
        return {"job_id": job_id}

    @app.get("/api/catalog/tracks/search")
    def api_search_catalog_tracks(
        q: str = Query(default=""),
        limit: int = Query(default=40, ge=1, le=200),
    ):
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        tracks_by_artist = (cache or {}).get("tracks_by_artist") or {}
        if not tracks_by_artist:
            return {"query": q, "total": 0, "items": []}
        total, items = search_catalog_tracks(tracks_by_artist, query=q, limit=limit)
        return {"query": q, "total": total, "items": items}

    @app.get("/api/catalog/tracks/random")
    def api_random_catalog_tracks(
        limit: int = Query(default=40, ge=1, le=200),
        genre: str = Query(default=""),
    ):
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        tracks_by_artist = (cache or {}).get("tracks_by_artist") or {}
        if not tracks_by_artist:
            return {"genre": genre, "total": 0, "items": []}

        allowed_artists: list[str]
        clean_genre = genre.strip()
        if clean_genre:
            all_artists = (cache or {}).get("artists") or list(tracks_by_artist.keys())
            genre_cache = gl.load_genre_cache(gl.GENRE_CACHE_FILE)
            matches = gl.filter_artists_by_genres(all_artists, genre_cache, clean_genre)
            allowed_artists = [m["artist"] for m in matches]
        else:
            allowed_artists = list(tracks_by_artist.keys())

        pool: list[str] = []
        for artist in allowed_artists:
            for rel in tracks_by_artist.get(artist) or []:
                clean_rel = normalize_rel_track_path(rel)
                if clean_rel and clean_rel.lower().endswith(AUDIO_EXTENSIONS):
                    pool.append(clean_rel)

        if not pool:
            return {"genre": clean_genre, "total": 0, "items": []}

        sample_size = min(limit, len(pool))
        chosen = random.sample(pool, sample_size)
        items = [parse_playlist_track_item(p) for p in chosen]
        return {"genre": clean_genre, "total": len(pool), "items": items}

    @app.get("/api/catalog/artist/{artist_name:path}")
    def api_get_artist_details(artist_name: str, live: bool = Query(default=False)):
        clean_artist = artist_name.strip("/")
        if not clean_artist:
            raise HTTPException(status_code=400, detail="Nome do artista vazio.")

        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        tracks: list[str] | None = None

        if cache and not live:
            tmap = cache.get("tracks_by_artist") or {}
            if clean_artist in tmap:
                tracks = tmap[clean_artist]

        if tracks is None:
            config = load_config()
            remote = load_remote(config)
            try:
                tracks = list_artist_tracks_live(
                    remote, clean_artist, retries=int(config.get("rclone_retries", 5))
                )
            except RcloneError as err:
                raise HTTPException(status_code=502, detail=err.message)

            if cache is not None:
                cache.setdefault("tracks_by_artist", {})[clean_artist] = tracks
                cache.setdefault("counts", {})[clean_artist] = len(tracks)
                save_catalog_cache(cache, CATALOG_CACHE_FILE)

        tree = build_artist_album_tree(clean_artist, tracks)
        genre_cache = gl.load_genre_cache(gl.GENRE_CACHE_FILE)
        g_entry = gl.get_cached_entry(clean_artist, genre_cache)
        tree["genres"] = g_entry.get("genres") or []
        tree["country"] = g_entry.get("country") or ""
        tree["nacional"] = g_entry.get("nacional")
        return tree

    @app.post("/api/catalog/replace")
    def api_replace_track(req: ReplaceTrackRequest):
        config = load_config()
        remote = load_remote(config)

        def _task(log_cb):
            result = replace_track_on_drive(
                rel_path=req.rel_path,
                remote=remote,
                config=config,
                source_mode=req.source_mode,
                spotify_url=req.spotify_url,
                youtube_url=req.youtube_url,
                log_cb=log_cb,
            )
            clean_rel = req.rel_path.strip().replace("\\", "/").lstrip("/")
            invalidate_cached_audio(clean_rel, cache_dir=AUDIO_CACHE_DIR)
            with _STREAM_SIZE_LOCK:
                _STREAM_SIZE_CACHE.pop(f"{remote}/{clean_rel}", None)
            return result

        job_id = job_manager.start_job("replace_track", _task)
        return {"job_id": job_id}

    # --- Cover Art Cache & Audio Streaming ---

    @app.get("/api/cover")
    def api_get_cover(
        artist: str = Query(default=""),
        album: str = Query(default=""),
    ):
        clean_artist = artist.strip()
        if not clean_artist:
            raise HTTPException(status_code=404, detail="Artista nao informado.")
        found = get_or_fetch_cover(clean_artist, album.strip(), cache_dir=COVERS_CACHE_DIR)
        if not found:
            raise HTTPException(status_code=404, detail="Capa nao encontrada.")
        cover_path, mime = found
        return FileResponse(
            str(cover_path),
            media_type=mime,
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.api_route("/api/stream/prefetch", methods=["GET", "POST"])
    def api_prefetch_track(path: str = Query(..., min_length=1)):
        clean_rel, _ = _validate_stream_rel_path(path)
        remote = load_remote()

        cached = get_cached_audio_path(clean_rel, cache_dir=AUDIO_CACHE_DIR, touch=True)
        if cached is not None:
            try:
                size = cached.stat().st_size
                with _STREAM_SIZE_LOCK:
                    _STREAM_SIZE_CACHE[f"{remote}/{clean_rel}"] = (time.monotonic(), size)
            except OSError:
                pass
            return {"ok": True, "cached": True, "status": "hit", "path": clean_rel}

        flight_key = f"{remote}/{clean_rel}".casefold()
        with _PREFETCH_LOCK:
            if flight_key in _PREFETCH_IN_FLIGHT:
                return {"ok": True, "cached": False, "status": "already_prefetching", "path": clean_rel}
            _PREFETCH_IN_FLIGHT.add(flight_key)

        def _bg_prefetch():
            try:
                local_file = ensure_audio_cached(
                    remote=remote,
                    rel_path=clean_rel,
                    cache_dir=AUDIO_CACHE_DIR,
                    max_bytes=AUDIO_CACHE_MAX_BYTES,
                )
                try:
                    size = local_file.stat().st_size
                    with _STREAM_SIZE_LOCK:
                        _STREAM_SIZE_CACHE[f"{remote}/{clean_rel}"] = (time.monotonic(), size)
                except OSError:
                    pass
            except Exception:
                pass
            finally:
                with _PREFETCH_LOCK:
                    _PREFETCH_IN_FLIGHT.discard(flight_key)

        threading.Thread(target=_bg_prefetch, name="audio-prefetch", daemon=True).start()
        return {"ok": True, "cached": False, "status": "prefetching", "path": clean_rel}

    @app.api_route("/api/stream", methods=["GET", "HEAD"])
    def api_stream_track(
        request: Request,
        path: str = Query(..., min_length=1),
    ):
        clean_rel, content_type = _validate_stream_rel_path(path)
        remote = load_remote()
        method = str(getattr(request, "method", "GET") or "GET").upper()
        range_header = request.headers.get("range", "").strip() if request is not None else ""

        if method == "HEAD":
            cached = get_cached_audio_path(clean_rel, cache_dir=AUDIO_CACHE_DIR, touch=False)
            if cached is not None:
                return _build_local_audio_response(cached, content_type, method="HEAD")
            total_size = _get_remote_file_size(remote, clean_rel)
            headers: dict[str, str] = {
                "Accept-Ranges": "bytes",
                "Cache-Control": "private, max-age=3600",
            }
            if total_size is not None and total_size > 0:
                headers["Content-Length"] = str(total_size)
            return Response(status_code=200, media_type=content_type, headers=headers)

        try:
            local_file = ensure_audio_cached(
                remote=remote,
                rel_path=clean_rel,
                cache_dir=AUDIO_CACHE_DIR,
                max_bytes=AUDIO_CACHE_MAX_BYTES,
            )
        except RcloneError as err:
            msg_low = err.message.lower()
            det_low = (err.detail or "").lower()
            if "nao encontrado no path" in msg_low:
                raise HTTPException(status_code=503, detail=err.message)
            if "nao encontrado" in msg_low or "not found" in det_low:
                raise HTTPException(status_code=404, detail=err.message)
            raise HTTPException(status_code=502, detail=err.message)

        try:
            size = local_file.stat().st_size
            with _STREAM_SIZE_LOCK:
                _STREAM_SIZE_CACHE[f"{remote}/{clean_rel}"] = (time.monotonic(), size)
        except OSError:
            pass

        return _build_local_audio_response(
            local_file,
            content_type,
            range_header=range_header,
            method="GET",
        )

    # --- Genres & Playlists ---

    @app.post("/api/genres/sync")
    def api_sync_genres():
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        if not cache or not cache.get("artists"):
            raise HTTPException(
                status_code=400,
                detail="Atualize o catalogo do Drive antes de sincronizar os generos.",
            )
        artists = list(cache["artists"])

        def _task(log_cb):
            log_cb(f"Verificando generos de {len(artists)} artista(s) no cache local...")

            def _progress(idx: int, total: int, artist: str, entry: dict | None, net_fail: bool):
                if net_fail:
                    log_cb(f"  [{idx}/{total}] {artist} -> [AVISO] erro de rede")
                elif entry and entry.get("genres"):
                    tags = ", ".join(entry["genres"][:4])
                    country = f" [{entry['country']}]" if entry.get("country") else ""
                    log_cb(f"  [{idx}/{total}] {artist} -> {tags}{country}")
                else:
                    log_cb(f"  [{idx}/{total}] {artist} -> (sem generos encontrados)")

            _, stats = gl.ensure_artists_in_cache(
                artists,
                cache_path=gl.GENRE_CACHE_FILE,
                progress_cb=_progress,
            )
            log_cb(
                f"[SUCESSO] Sincronizacao concluida: {stats['already_cached']} ja no cache, "
                f"+{stats['fetched']} novos com generos, {stats['not_found']} sem tags."
            )
            return stats

        job_id = job_manager.start_job("sync_genres", _task)
        return {"job_id": job_id}

    @app.post("/api/playlists/filter-genres")
    def api_filter_genres(req: FilterGenresRequest):
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        if not cache or not cache.get("artists"):
            return {"matches": [], "artists": [], "cola": ""}

        artists = cache["artists"]
        genre_cache = gl.load_genre_cache(gl.GENRE_CACHE_FILE)
        matches = gl.filter_artists_by_genres(
            artists,
            genre_cache,
            req.genres,
            origin_mode=req.origin_mode,
        )
        matched_names = [m["artist"] for m in matches]
        return {
            "matches": matches,
            "artists": matched_names,
            "cola": format_artists_cola(matched_names),
        }

    @app.post("/api/playlists/match-names")
    def api_match_names(req: MatchNamesRequest):
        if req.candidates is not None:
            artists = list(req.candidates)
        else:
            cache = load_catalog_cache(CATALOG_CACHE_FILE)
            artists = (cache or {}).get("artists") or []
        selected, notes, unmatched = match_artists_by_names(req.names, artists)
        return {
            "selected": selected,
            "notes": [{"term": t, "matched": m} for t, m in notes],
            "unmatched": unmatched,
            "cola": format_artists_cola(selected),
        }

    @app.get("/api/playlists/recent-artists")
    def api_recent_artists(limit: int = Query(default=15, ge=1, le=100)):
        # 1. Verifica ultimo download concluido na sessao atual (JobManager)
        for j in job_manager.list_jobs():
            if j.get("kind") == "download" and j.get("status") == "done":
                full = job_manager.get_job(j["id"])
                res = (full or {}).get("result") or {}
                dl_artists = res.get("artists") or []
                if not dl_artists and res.get("files"):
                    dl_artists = sorted(
                        {f.split("/", 1)[0] for f in res["files"] if "/" in str(f)},
                        key=sort_key_alpha,
                    )
                if dl_artists:
                    return {
                        "source": "ultimo_download_sessao",
                        "source_label": "Último download (sessão atual)",
                        "artists": dl_artists,
                        "at": None,
                    }

        cache = load_catalog_cache(CATALOG_CACHE_FILE) or {}

        # 2. Verifica ultimo download persistido no catalogo_cache.json
        last_dl = cache.get("last_download")
        if isinstance(last_dl, dict) and last_dl.get("artists"):
            at_str = last_dl.get("at") or ""
            label = f"Último download ({at_str})" if at_str else "Último download"
            return {
                "source": "ultimo_download",
                "source_label": label,
                "artists": list(last_dl["artists"]),
                "query": last_dl.get("query") or "",
                "at": at_str,
            }

        # 3. Artistas recem-adicionados/atualizados na ultima atualizacao do Drive
        recent_added = cache.get("recent_added_artists")
        if isinstance(recent_added, list) and recent_added:
            return {
                "source": "atualizacao_catalogo",
                "source_label": "Novos artistas da última atualização do Drive",
                "artists": list(recent_added),
                "at": cache.get("updated_at"),
            }

        # 4. Pastas mais recentemente modificadas no Drive (modtime do rclone lsd)
        modtimes = cache.get("artist_modtimes")
        if isinstance(modtimes, dict) and modtimes:
            ordered = sorted(
                modtimes.items(),
                key=lambda kv: str(kv[1]),
                reverse=True,
            )[:limit]
            return {
                "source": "pastas_recentes",
                "source_label": f"Top {len(ordered)} pastas mais recentes no Drive",
                "artists": [art for art, _ in ordered],
                "at": cache.get("updated_at"),
            }

        return {
            "source": "none",
            "source_label": "Nenhum histórico recente encontrado",
            "artists": [],
            "at": cache.get("updated_at"),
        }

    @app.post("/api/playlists/preview")
    def api_preview_playlist(req: PlaylistPreviewRequest):
        selected = sorted(set(req.artists), key=sort_key_alpha)
        if not selected:
            return {
                "artists": [],
                "total_tracks": 0,
                "counts_by_artist": {},
                "tracks": [],
                "cola": "",
            }

        ano_inicio, ano_fim, valid_year = parse_year_range_strict(req.year_range)
        if not valid_year:
            raise HTTPException(
                status_code=400,
                detail="Intervalo de anos invalido. Use ex: 1990-1999 ou 2005.",
            )

        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        tracks_by_artist = (cache or {}).get("tracks_by_artist")

        if tracks_by_artist is None:
            config = load_config()
            remote = load_remote(config)
            try:
                tracks_by_artist = fetch_tracks_for_artists(remote, selected, None, config)
            except RcloneError as err:
                raise HTTPException(status_code=502, detail=err.message)

        faixas_rel, counts_by_artist = filter_artist_tracks(
            tracks_by_artist,
            selected,
            ano_inicio=ano_inicio,
            ano_fim=ano_fim,
            formato_input=req.audio_format,
        )
        return {
            "artists": selected,
            "total_tracks": len(faixas_rel),
            "counts_by_artist": counts_by_artist,
            "tracks": faixas_rel[:500],
            "truncated": len(faixas_rel) > 500,
            "cola": format_artists_cola(selected),
        }

    @app.post("/api/playlists/generate")
    def api_generate_playlist(req: PlaylistGenerateRequest):
        filename = sanitize_playlist_filename(req.name, force_m3u8=True)
        if not filename:
            raise HTTPException(status_code=400, detail="Nome da playlist invalido.")

        selected = sorted(set(req.artists), key=sort_key_alpha)
        if not selected:
            raise HTTPException(status_code=400, detail="Selecione ao menos um artista.")

        ano_inicio, ano_fim, valid_year = parse_year_range_strict(req.year_range)
        if not valid_year:
            raise HTTPException(status_code=400, detail="Intervalo de anos invalido.")

        config = load_config()
        remote = load_remote(config)
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        cached_tracks = (cache or {}).get("tracks_by_artist")

        try:
            tracks_by_artist = fetch_tracks_for_artists(remote, selected, cached_tracks, config)
            faixas_rel, _ = filter_artist_tracks(
                tracks_by_artist,
                selected,
                ano_inicio=ano_inicio,
                ano_fim=ano_fim,
                formato_input=req.audio_format,
            )
            if not faixas_rel:
                raise HTTPException(
                    status_code=400,
                    detail="Nenhuma faixa encontrada para os artistas e filtros informados.",
                )

            content = build_m3u8_content(selected, faixas_rel)
            saved = write_and_upload_playlist(
                filename=filename,
                content=content,
                remote=remote,
                config=config,
                save_local=req.save_local,
            )
            _update_cached_playlist_after_write(remote, None, filename, content)
        except RcloneError as err:
            raise HTTPException(status_code=502, detail=err.message)

        return {
            **saved,
            "total_tracks": len(faixas_rel),
            "artists": selected,
            "cola": format_artists_cola(selected),
        }

    @app.get("/api/playlists/remote")
    def api_list_remote_playlists(refresh: bool = Query(default=False)):
        remote = load_remote()
        try:
            playlists = _get_cached_remote_playlists(remote, force_refresh=refresh)
        except RcloneError as err:
            raise HTTPException(status_code=502, detail=err.message)
        return {"remote": f"{remote}/Playlists", "playlists": playlists}

    @app.get("/api/playlists/summary")
    def api_playlists_summary(refresh: bool = Query(default=False)):
        remote = load_remote()
        try:
            filenames = _get_cached_remote_playlists(remote, force_refresh=refresh)
        except RcloneError as err:
            raise HTTPException(status_code=502, detail=err.message)

        def _summarize_one(fname: str) -> dict:
            display = re.sub(r"\.m3u8?$", "", fname, flags=re.IGNORECASE).strip() or fname
            try:
                raw_content = _get_cached_remote_playlist_content(remote, fname, force_refresh=refresh)
                parsed = parse_existing_playlist(raw_content, [])
                track_items = [parse_playlist_track_item(l) for l in parsed["existing_track_lines"]]
                covers = build_playlist_mosaic_covers(track_items, limit=4)
                return {
                    "filename": fname,
                    "display_name": display,
                    "track_count": len(track_items),
                    "mosaic_covers": covers,
                }
            except Exception:
                return {
                    "filename": fname,
                    "display_name": display,
                    "track_count": 0,
                    "mosaic_covers": [],
                }

        if not filenames:
            return {"remote": f"{remote}/Playlists", "playlists": []}

        workers = min(6, len(filenames))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            summaries = list(pool.map(_summarize_one, filenames))
        return {"remote": f"{remote}/Playlists", "playlists": summaries}

    @app.get("/api/playlists/remote/{filename:path}")
    def api_read_remote_playlist(filename: str, refresh: bool = Query(default=False)):
        remote = load_remote()
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        catalog_artists = (cache or {}).get("artists") or []

        try:
            raw_content = _get_cached_remote_playlist_content(remote, filename, force_refresh=refresh)
            if not catalog_artists:
                from core.catalog import list_drive_artists

                catalog_artists = list_drive_artists(remote, load_ignored_folders())
        except RcloneError as err:
            raise HTTPException(status_code=502, detail=err.message)

        parsed = parse_existing_playlist(raw_content, catalog_artists)
        genre_cache = gl.load_genre_cache(gl.GENRE_CACHE_FILE)
        counts = (cache or {}).get("counts") or {}

        missing_enriched = []
        for art in parsed["missing_artists"]:
            g = gl.get_cached_entry(art, genre_cache)
            missing_enriched.append(
                {
                    "name": art,
                    "track_count": int(counts.get(art, 0)),
                    "genres": g.get("genres") or [],
                    "country": g.get("country") or "",
                    "nacional": g.get("nacional"),
                }
            )

        track_items = [
            parse_playlist_track_item(line)
            for line in parsed["existing_track_lines"]
        ]
        mosaic_covers = build_playlist_mosaic_covers(track_items, limit=4)
        display_name = re.sub(r"\.m3u8?$", "", filename, flags=re.IGNORECASE).strip() or filename

        return {
            "filename": filename,
            "display_name": display_name,
            "existing_track_count": len(track_items),
            "tracks": track_items,
            "mosaic_covers": mosaic_covers,
            "matched_artists": parsed["matched_artists"],
            "extra_artists": parsed["extra_artists"],
            "missing_artists": missing_enriched,
            "cola": format_artists_cola(parsed["matched_artists"] + parsed["extra_artists"]),
        }

    @app.put("/api/playlists/remote/{filename:path}/tracks")
    def api_save_remote_playlist_tracks(filename: str, req: PlaylistSaveTracksRequest):
        config = load_config()
        remote = load_remote(config)

        seen_keys: set[str] = set()
        normalized_lines: list[str] = []
        artists_set: set[str] = set()

        for raw in req.tracks:
            clean = normalize_rel_track_path(raw)
            if not clean:
                continue
            key = normalize_track_key(clean)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            m3u_line = to_musicolet_rel_path(clean)
            normalized_lines.append(m3u_line)
            art = extract_artist_from_track_line(m3u_line)
            if art:
                artists_set.add(art)

        all_artists = sorted(artists_set, key=sort_key_alpha)
        target_filename = filename
        if req.convert_to_m3u8 and filename.lower().endswith(".m3u") and not filename.lower().endswith(".m3u8"):
            target_filename = sanitize_playlist_filename(filename, force_m3u8=True)

        content = build_m3u8_content(all_artists, normalized_lines)
        try:
            saved = write_and_upload_playlist(
                filename=target_filename,
                content=content,
                remote=remote,
                config=config,
                save_local=req.save_local,
            )
            _update_cached_playlist_after_write(remote, filename, target_filename, content)
        except RcloneError as err:
            raise HTTPException(status_code=502, detail=err.message)

        track_items = [parse_playlist_track_item(line) for line in normalized_lines]
        return {
            **saved,
            "total_tracks": len(track_items),
            "tracks": track_items,
            "mosaic_covers": build_playlist_mosaic_covers(track_items, limit=4),
            "artists": all_artists,
            "cola": format_artists_cola(all_artists),
        }

    @app.post("/api/playlists/remote/{filename:path}/complete")
    def api_complete_remote_playlist(filename: str, req: PlaylistCompleteRequest):
        to_add = sorted(set(req.add_artists), key=sort_key_alpha)
        if not to_add:
            raise HTTPException(status_code=400, detail="Selecione ao menos um artista faltante.")

        config = load_config()
        remote = load_remote(config)
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        catalog_artists = (cache or {}).get("artists") or []
        cached_tracks = (cache or {}).get("tracks_by_artist")

        try:
            raw_content = _get_cached_remote_playlist_content(remote, filename, force_refresh=False)
            if not catalog_artists:
                from core.catalog import list_drive_artists

                catalog_artists = list_drive_artists(remote, load_ignored_folders(config))

            parsed = parse_existing_playlist(raw_content, catalog_artists)
            new_tracks_map = fetch_tracks_for_artists(remote, to_add, cached_tracks, config)
            new_faixas, _ = filter_artist_tracks(new_tracks_map, to_add)

            existing_keys = parsed["existing_track_keys"]
            truly_new = [t for t in new_faixas if normalize_track_key(t) not in existing_keys]

            all_artists = sorted(
                set(parsed["matched_artists"]) | set(parsed["extra_artists"]) | set(to_add),
                key=sort_key_alpha,
            )

            target_filename = filename
            if req.convert_to_m3u8 and filename.lower().endswith(".m3u") and not filename.lower().endswith(".m3u8"):
                target_filename = sanitize_playlist_filename(filename, force_m3u8=True)

            updated_content = build_m3u8_content(
                all_artists,
                truly_new,
                preserved_body_lines=parsed["preserved_body_lines"],
                existing_track_keys=existing_keys,
            )
            saved = write_and_upload_playlist(
                filename=target_filename,
                content=updated_content,
                remote=remote,
                config=config,
                save_local=req.save_local,
            )
            _update_cached_playlist_after_write(remote, filename, target_filename, updated_content)
        except RcloneError as err:
            raise HTTPException(status_code=502, detail=err.message)

        total_final = len(parsed["existing_track_lines"]) + len(truly_new)
        return {
            **saved,
            "added_artists": to_add,
            "added_tracks": len(truly_new),
            "total_tracks": total_final,
            "artists": all_artists,
            "cola": format_artists_cola(all_artists),
        }

    # --- Downloads ---

    @app.post("/api/downloads")
    def api_start_download(req: DownloadRequest):
        if not req.query.strip():
            raise HTTPException(status_code=400, detail="Informe um link ou termo de busca.")
        config = load_config()

        def _task(log_cb):
            return download_and_upload(
                query=req.query,
                config=config,
                mode=req.mode,
                engine=req.engine,
                log_cb=log_cb,
            )

        job_id = job_manager.start_job("download", _task)
        return {"job_id": job_id}

    # --- Maintenance & Audit ---

    @app.post("/api/maintenance/duplicates/scan")
    def api_scan_duplicates():
        config = load_config()
        remote = load_remote(config)
        ignored = load_ignored_folders(config)
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        counts_hint = (cache or {}).get("counts")

        def _task(log_cb):
            groups = find_duplicate_artist_groups(
                remote=remote,
                ignored=ignored,
                counts_hint=counts_hint,
                log_cb=log_cb,
            )
            return {"groups": groups}

        job_id = job_manager.start_job("scan_duplicates", _task)
        return {"job_id": job_id}

    @app.post("/api/maintenance/duplicates/merge")
    def api_merge_duplicates(req: MergeDuplicatesRequest):
        if not req.destination.strip() or not req.origins:
            raise HTTPException(status_code=400, detail="Destino e origens sao obrigatorios.")
        config = load_config()
        remote = load_remote(config)

        def _task(log_cb):
            res = merge_artist_folders(
                remote=remote,
                origins=req.origins,
                destination=req.destination,
                config=config,
                log_cb=log_cb,
            )
            invalidate_drive_read_caches()
            return res

        job_id = job_manager.start_job("merge_duplicates", _task)
        return {"job_id": job_id}

    @app.post("/api/maintenance/audit/run")
    def api_run_audit(req: AuditRequest):
        config = load_config()
        remote = load_remote(config)

        def _task(log_cb):
            return run_catalog_audit(
                remote_base=remote,
                artist_filter=req.artist_filter or None,
                inspect_tags=req.inspect_tags,
                save_report=True,
                log_cb=log_cb,
            )

        job_id = job_manager.start_job("catalog_audit", _task)
        return {"job_id": job_id}

    # --- Jobs ---

    @app.get("/api/jobs")
    def api_list_jobs():
        return {"jobs": job_manager.list_jobs()}

    @app.get("/api/jobs/{job_id}")
    def api_get_job(job_id: str, after: int = Query(default=0, ge=0)):
        data = job_manager.get_job(job_id, after=after)
        if data is None:
            raise HTTPException(status_code=404, detail="Tarefa nao encontrada.")
        return data

    return app


app = create_app()
