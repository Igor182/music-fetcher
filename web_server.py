import base64
import importlib.util
import json
import os
import random
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
import uuid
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
    DEFAULT_AUDIO_CACHE_MB,
    MAX_AUDIO_CACHE_MB,
    MIN_AUDIO_CACHE_MB,
    RCLONE_STREAM_FAST_FLAGS,
    clear_audio_cache,
    delete_cached_audio_filename,
    enforce_lru_limit,
    ensure_audio_cached,
    get_audio_cache_stats,
    get_cached_audio_path,
    invalidate_cached_audio,
    list_cached_audio_entries,
    make_audio_cache_path,
    touch_cache_file,
)
from core.covers import (
    ALBUM_YEARS_CACHE_FILE,
    COVERS_CACHE_DIR,
    clear_album_covers_cache,
    get_cached_album_year,
    get_or_fetch_album_year,
    get_or_fetch_cover,
    invalidate_cover_cache,
    load_album_years_cache,
    lookup_track_metadata,
    search_cover_candidates_online,
)
from core.lyrics import LYRICS_CACHE_DIR, get_or_fetch_lyrics
from core.downloader import (
    _build_silent_startupinfo,
    download_and_upload,
    replace_track_on_drive,
    resolve_spotdl_command,
)
from core.jobs import JobManager
from core.maintenance import (
    apply_loose_tracks_organization,
    find_duplicate_artist_groups,
    list_artists_with_loose_tracks,
    merge_artist_folders,
    run_catalog_audit,
    scan_loose_tracks_for_organization,
)
from core.track_ops import (
    delete_track_from_drive,
    inspect_track_metadata,
    update_album_on_drive,
    update_track_metadata_on_drive,
)
from core.playlists import (
    build_m3u8_content,
    build_playlist_mosaic_covers,
    build_smart_playlist_preview,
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
FAVORITES_FILE = BASE_DIR / "favoritas.json"
FAVORITES_PLAYLIST_FILENAME = "Favoritas.m3u8"
PLAYLISTS_SUMMARY_CACHE_FILE = BASE_DIR / "playlists_cache.json"
LAST_SESSION_FILE = BASE_DIR / "last_session.json"
UI_STATE_FILE = BASE_DIR / "ui_state.json"
DRIVE_CACHE_FILE = BASE_DIR / "drive_cache.json"
WEBVIEW_PROFILE_DIR = BASE_DIR / "webview_profile"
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
STREAM_CHUNK_SIZE = 131072  # 128 KB chunks para baixa latencia no streaming progressivo
RANGE_HEADER_RE = re.compile(r"^bytes=(\d*)-(\d*)$", re.IGNORECASE)
_DRIVE_CACHE_TTL = 86400.0  # 24 horas persistido em disco + memoria (invalidado ao atualizar Drive ou editar playlists)
_STREAM_SIZE_CACHE: dict[str, tuple[float, int]] = {}
_STREAM_SIZE_LOCK = threading.Lock()
_STREAM_DURATION_CACHE: dict[str, float] = {}
_STREAM_DURATION_LOCK = threading.Lock()
_PLAYLIST_LIST_CACHE: dict[str, tuple[float, list[str]]] = {}
_PLAYLIST_CONTENT_CACHE: dict[str, tuple[float, str]] = {}
_PLAYLIST_CACHE_LOCK = threading.Lock()
_DRIVE_DISK_LOCK = threading.Lock()
_DRIVE_CACHE_LOADED_PATH: Path | None = None
_PREFETCH_IN_FLIGHT: set[str] = set()
_PREFETCH_LOCK = threading.Lock()
_PREFETCH_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="audio-prefetch-low")
_FAVORITES_LOCK = threading.Lock()
_FAVORITES_SYNC_LOCK = threading.Lock()
_LAST_SESSION_LOCK = threading.Lock()
_UI_STATE_LOCK = threading.Lock()
_ACTIVE_STREAM_PROCS: dict[str, set[subprocess.Popen]] = {}
_ACTIVE_STREAM_LOCK = threading.Lock()
_ACTIVE_LIVE_STREAMS = 0

job_manager = JobManager()
_shutdown_callback: Callable[[], None] | None = None
_fullscreen_callback: Callable[[bool], bool] | None = None


def load_last_session_store(session_path: Path = LAST_SESSION_FILE) -> dict | None:
    """Carrega last_session.json (ultima musica, minutagem, volume, fila, shuffle/repeat)."""
    with _LAST_SESSION_LOCK:
        if not session_path.is_file():
            return None
        try:
            raw = json.loads(session_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(raw, dict):
            return None
        return raw


def _sanitize_session_queue(items: list) -> list[dict]:
    cleaned: list[dict] = []
    for entry in (items or [])[:500]:
        if not isinstance(entry, dict):
            continue
        raw_path = normalize_rel_track_path(str(entry.get("path") or ""))
        if not raw_path:
            continue
        parsed = parse_playlist_track_item(raw_path)
        dur = entry.get("duration")
        try:
            dur_val = float(dur) if dur is not None and float(dur) > 0 else None
        except (TypeError, ValueError):
            dur_val = None
        cleaned.append(
            {
                "path": parsed["path"],
                "title": str(entry.get("title") or parsed["title"]),
                "artist": str(entry.get("artist") or parsed["artist"]),
                "album": str(entry.get("album") if entry.get("album") is not None else parsed["album"]),
                "duration": dur_val,
            }
        )
    return cleaned


def save_last_session_store(payload: dict, session_path: Path = LAST_SESSION_FILE) -> dict:
    """Salva last_session.json de forma atomica."""
    clean_path = normalize_rel_track_path(str(payload.get("path") or ""))
    try:
        cur_time = max(0.0, float(payload.get("currentTime") or 0.0))
    except (TypeError, ValueError):
        cur_time = 0.0
    try:
        duration = max(0.0, float(payload.get("duration") or 0.0))
    except (TypeError, ValueError):
        duration = 0.0
    try:
        volume = min(1.0, max(0.0, float(payload.get("volume", 0.85))))
    except (TypeError, ValueError):
        volume = 0.85
    repeat_mode = str(payload.get("repeat") or "off").strip().lower()
    if repeat_mode not in {"off", "all", "one"}:
        repeat_mode = "off"

    queue_list = _sanitize_session_queue(payload.get("queue") or [])
    orig_queue_list = _sanitize_session_queue(payload.get("originalQueue") or [])
    try:
        queue_idx = int(payload.get("queueIndex", -1))
    except (TypeError, ValueError):
        queue_idx = -1
    if queue_list:
        queue_idx = max(0, min(queue_idx, len(queue_list) - 1))
    else:
        queue_idx = -1

    try:
        updated_at = int(payload.get("updatedAt") or int(time.time() * 1000))
    except (TypeError, ValueError):
        updated_at = int(time.time() * 1000)

    normalized = {
        "path": clean_path,
        "title": str(payload.get("title") or ""),
        "artist": str(payload.get("artist") or ""),
        "album": str(payload.get("album") or ""),
        "coverUrl": str(payload.get("coverUrl") or ""),
        "currentTime": round(cur_time, 3),
        "duration": round(duration, 3),
        "volume": round(volume, 4),
        "shuffle": bool(payload.get("shuffle", False)),
        "repeat": repeat_mode,
        "queue": queue_list,
        "originalQueue": orig_queue_list,
        "queueIndex": queue_idx,
        "queueLabel": str(payload.get("queueLabel") or ""),
        "updatedAt": updated_at,
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }

    with _LAST_SESSION_LOCK:
        session_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = session_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(normalized, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, session_path)
    return normalized


def _is_favorites_playlist_name(filename: str) -> bool:
    clean = str(filename or "").strip().lower()
    return clean in {"favoritas.m3u8", "favoritas.m3u", "favoritas"}


def load_favorites_store(fav_path: Path = FAVORITES_FILE) -> list[dict]:
    """Carrega a lista persistente de Musicas Curtidas a partir de favoritas.json."""
    with _FAVORITES_LOCK:
        if not fav_path.is_file():
            return []
        try:
            raw = json.loads(fav_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        items = raw.get("tracks") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return []
        normalized: list[dict] = []
        seen: set[str] = set()
        for entry in items:
            if isinstance(entry, str):
                parsed = parse_playlist_track_item(entry)
                path = parsed["path"]
                item = {**parsed, "added_at": 0}
            elif isinstance(entry, dict) and entry.get("path"):
                parsed = parse_playlist_track_item(str(entry["path"]))
                path = parsed["path"]
                item = {
                    **parsed,
                    "title": str(entry.get("title") or parsed["title"]),
                    "artist": str(entry.get("artist") or parsed["artist"]),
                    "album": str(entry.get("album") if entry.get("album") is not None else parsed["album"]),
                    "added_at": int(entry.get("added_at") or entry.get("addedAt") or 0),
                }
            else:
                continue
            key = normalize_track_key(path)
            if not path or key in seen:
                continue
            seen.add(key)
            normalized.append(item)
        return normalized


def save_favorites_store(tracks: list[dict], fav_path: Path = FAVORITES_FILE) -> list[dict]:
    """Salva favoritas.json de forma atomica."""
    cleaned: list[dict] = []
    seen: set[str] = set()
    for entry in tracks:
        raw_path = entry.get("path") if isinstance(entry, dict) else str(entry)
        parsed = parse_playlist_track_item(str(raw_path or ""))
        if not parsed["path"]:
            continue
        key = normalize_track_key(parsed["path"])
        if key in seen:
            continue
        seen.add(key)
        if isinstance(entry, dict):
            cleaned.append(
                {
                    "path": parsed["path"],
                    "m3u_line": parsed["m3u_line"],
                    "title": str(entry.get("title") or parsed["title"]),
                    "artist": str(entry.get("artist") or parsed["artist"]),
                    "album": str(entry.get("album") if entry.get("album") is not None else parsed["album"]),
                    "filename": parsed["filename"],
                    "ext": parsed["ext"],
                    "added_at": int(entry.get("added_at") or entry.get("addedAt") or int(time.time() * 1000)),
                }
            )
        else:
            cleaned.append({**parsed, "added_at": int(time.time() * 1000)})

    payload = {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(cleaned),
        "tracks": cleaned,
    }
    with _FAVORITES_LOCK:
        fav_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = fav_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, fav_path)
    return cleaned


def _build_favorites_m3u8(tracks: list[dict]) -> tuple[str, list[str]]:
    lines = [to_musicolet_rel_path(t["path"]) for t in tracks if t.get("path")]
    artists = sorted(
        {a for a in (extract_artist_from_track_line(l) for l in lines) if a},
        key=sort_key_alpha,
    )
    return build_m3u8_content(artists, lines), artists


def sync_favorites_m3u8_to_drive(
    tracks: list[dict],
    remote: str | None = None,
    config: dict | None = None,
    background: bool = True,
) -> None:
    """Sincroniza Favoritas.m3u8 com gdrive:Músicas/Playlists/ e atualiza o cache de playlists."""
    cfg = config if config is not None else load_config()
    rem = remote if remote is not None else load_remote(cfg)
    content, _ = _build_favorites_m3u8(tracks)
    _update_cached_playlist_after_write(rem, None, FAVORITES_PLAYLIST_FILENAME, content)

    def _do_upload() -> None:
        with _FAVORITES_SYNC_LOCK:
            try:
                write_and_upload_playlist(
                    filename=FAVORITES_PLAYLIST_FILENAME,
                    content=content,
                    remote=rem,
                    config=cfg,
                    save_local=False,
                )
            except Exception:
                pass

    if background:
        threading.Thread(target=_do_upload, name="sync-favorites-m3u8", daemon=True).start()
    else:
        _do_upload()


def _update_favorites_on_track_change(
    old_path: str,
    new_item: dict | None,
    fav_path: Path = FAVORITES_FILE,
) -> bool:
    """Atualiza ou remove uma faixa em favoritas.json quando ela e renomeada/editada/apagada."""
    tracks = load_favorites_store(fav_path)
    if not tracks:
        return False
    old_key = normalize_track_key(old_path)
    changed = False
    updated: list[dict] = []
    for t in tracks:
        if normalize_track_key(t["path"]) == old_key:
            changed = True
            if new_item is not None:
                updated.append({**t, **new_item})
        else:
            updated.append(t)
    if changed:
        saved = save_favorites_store(updated, fav_path)
        sync_favorites_m3u8_to_drive(saved, background=True)
    return changed


def load_playlists_summary_disk_cache(cache_path: Path = PLAYLISTS_SUMMARY_CACHE_FILE) -> dict | None:
    if not cache_path.is_file():
        return None
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("playlists"), list):
            return raw
    except (OSError, json.JSONDecodeError):
        pass
    return None


def save_playlists_summary_disk_cache(
    remote: str,
    summaries: list[dict],
    cache_path: Path = PLAYLISTS_SUMMARY_CACHE_FILE,
) -> None:
    payload = {
        "remote": f"{remote}/Playlists",
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "playlists": summaries,
    }
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, cache_path)
    except OSError:
        pass


_VALID_UI_THEMES = {"dark", "amoled", "light"}
_VALID_UI_ACCENTS = {"green", "blue", "purple", "amber", "coral"}
_VALID_CATALOG_VIEWS = {"lista", "grade"}


def _default_ui_state() -> dict:
    return {
        "theme": None,
        "accent": None,
        "catalog_view": None,
        "artist_albums_view": None,
        "nowplaying_open": None,
        "sidebar_collapsed": None,
        "recent_tracks": None,
        "track_durations": None,
        "audio_cache_max_mb": None,
        "updated_at": 0,
    }


def _sanitize_recent_tracks(items) -> list[dict]:
    if not isinstance(items, list):
        return []
    cleaned: list[dict] = []
    seen: set[str] = set()
    for raw in items[:40]:
        if not isinstance(raw, dict):
            continue
        clean_path = normalize_rel_track_path(str(raw.get("path") or ""))
        if not clean_path:
            continue
        k = clean_path.casefold()
        if k in seen:
            continue
        seen.add(k)
        parts = clean_path.split("/")
        artist = str(raw.get("artist") or "").strip() or (parts[0] if parts else "Desconhecido")
        album = str(raw.get("album") or "").strip() or (parts[1] if len(parts) >= 3 else "")
        title = str(raw.get("title") or "").strip() or Path(clean_path).stem
        try:
            played_at = int(raw.get("playedAt") or 0)
        except (TypeError, ValueError):
            played_at = 0
        cleaned.append(
            {
                "path": clean_path,
                "title": title,
                "artist": artist,
                "album": album,
                "coverUrl": str(raw.get("coverUrl") or "").strip(),
                "playedAt": played_at,
            }
        )
        if len(cleaned) >= 30:
            break
    return cleaned


def _sanitize_track_durations(raw_map) -> dict[str, int]:
    if not isinstance(raw_map, dict):
        return {}
    cleaned: dict[str, int] = {}
    for k, v in raw_map.items():
        clean_k = str(k or "").strip().lower()
        if not clean_k:
            continue
        try:
            dur = int(round(float(v)))
        except (TypeError, ValueError):
            continue
        if 1 <= dur <= 86400:
            cleaned[clean_k] = dur
    if len(cleaned) > 4000:
        items = list(cleaned.items())[-4000:]
        cleaned = dict(items)
    return cleaned


def load_ui_state_store(state_path: Path = UI_STATE_FILE) -> dict:
    """Carrega ui_state.json (tema, paleta, modos de grade, tocados recentemente, duracoes)."""
    with _UI_STATE_LOCK:
        base = _default_ui_state()
        if not state_path.is_file():
            return base
        try:
            raw = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return base
        if not isinstance(raw, dict):
            return base

        if raw.get("theme") in _VALID_UI_THEMES:
            base["theme"] = raw["theme"]
        if raw.get("accent") in _VALID_UI_ACCENTS:
            base["accent"] = raw["accent"]
        if raw.get("catalog_view") in _VALID_CATALOG_VIEWS:
            base["catalog_view"] = raw["catalog_view"]
        if raw.get("artist_albums_view") in _VALID_CATALOG_VIEWS:
            base["artist_albums_view"] = raw["artist_albums_view"]
        if isinstance(raw.get("nowplaying_open"), bool):
            base["nowplaying_open"] = raw["nowplaying_open"]
        if isinstance(raw.get("sidebar_collapsed"), bool):
            base["sidebar_collapsed"] = raw["sidebar_collapsed"]
        if isinstance(raw.get("recent_tracks"), list):
            base["recent_tracks"] = _sanitize_recent_tracks(raw["recent_tracks"])
        if isinstance(raw.get("track_durations"), dict):
            base["track_durations"] = _sanitize_track_durations(raw["track_durations"])
        try:
            mb = int(raw.get("audio_cache_max_mb") or 0)
            if MIN_AUDIO_CACHE_MB <= mb <= MAX_AUDIO_CACHE_MB:
                base["audio_cache_max_mb"] = mb
        except (TypeError, ValueError):
            pass
        try:
            base["updated_at"] = int(raw.get("updated_at") or 0)
        except (TypeError, ValueError):
            base["updated_at"] = 0
        return base


def save_ui_state_store(patch: dict, state_path: Path = UI_STATE_FILE) -> dict:
    """Faz merge parcial atomico em ui_state.json preservando campos nao enviados."""
    current = load_ui_state_store(state_path)
    if not isinstance(patch, dict):
        return current

    if patch.get("theme") in _VALID_UI_THEMES:
        current["theme"] = patch["theme"]
    if patch.get("accent") in _VALID_UI_ACCENTS:
        current["accent"] = patch["accent"]
    if patch.get("catalog_view") in _VALID_CATALOG_VIEWS:
        current["catalog_view"] = patch["catalog_view"]
    if patch.get("artist_albums_view") in _VALID_CATALOG_VIEWS:
        current["artist_albums_view"] = patch["artist_albums_view"]
    if isinstance(patch.get("nowplaying_open"), bool):
        current["nowplaying_open"] = patch["nowplaying_open"]
    if isinstance(patch.get("sidebar_collapsed"), bool):
        current["sidebar_collapsed"] = patch["sidebar_collapsed"]
    if "recent_tracks" in patch and isinstance(patch["recent_tracks"], list):
        current["recent_tracks"] = _sanitize_recent_tracks(patch["recent_tracks"])
    if "track_durations" in patch and isinstance(patch["track_durations"], dict):
        merged_durs = dict(current.get("track_durations") or {})
        merged_durs.update(_sanitize_track_durations(patch["track_durations"]))
        current["track_durations"] = _sanitize_track_durations(merged_durs)
    if "audio_cache_max_mb" in patch and patch["audio_cache_max_mb"] is not None:
        try:
            mb = int(patch["audio_cache_max_mb"])
            mb = max(MIN_AUDIO_CACHE_MB, min(MAX_AUDIO_CACHE_MB, mb))
            current["audio_cache_max_mb"] = mb
        except (TypeError, ValueError):
            pass

    current["updated_at"] = int(time.time() * 1000)

    with _UI_STATE_LOCK:
        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = state_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, state_path)
        except OSError:
            pass
    return current


def _ensure_drive_disk_cache_loaded() -> None:
    """Carrega drive_cache.json para memoria uma vez por processo/arquivo."""
    global _DRIVE_CACHE_LOADED_PATH
    target = DRIVE_CACHE_FILE
    with _DRIVE_DISK_LOCK:
        if _DRIVE_CACHE_LOADED_PATH == target:
            return
        _DRIVE_CACHE_LOADED_PATH = target
        if not target.is_file():
            return
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return

        now = time.time()
        sizes = raw.get("stream_sizes")
        if isinstance(sizes, dict):
            with _STREAM_SIZE_LOCK:
                for k, entry in sizes.items():
                    if isinstance(entry, dict) and entry.get("ts") and entry.get("size"):
                        ts = float(entry["ts"])
                        if (now - ts) < _DRIVE_CACHE_TTL:
                            _STREAM_SIZE_CACHE[str(k)] = (ts, int(entry["size"]))

        pl_lists = raw.get("playlist_lists")
        pl_contents = raw.get("playlist_contents")
        with _PLAYLIST_CACHE_LOCK:
            if isinstance(pl_lists, dict):
                for k, entry in pl_lists.items():
                    if isinstance(entry, dict) and entry.get("ts") and isinstance(entry.get("items"), list):
                        ts = float(entry["ts"])
                        if (now - ts) < _DRIVE_CACHE_TTL:
                            _PLAYLIST_LIST_CACHE[str(k)] = (ts, [str(x) for x in entry["items"]])
            if isinstance(pl_contents, dict):
                for k, entry in pl_contents.items():
                    if isinstance(entry, dict) and entry.get("ts") and isinstance(entry.get("content"), str):
                        ts = float(entry["ts"])
                        if (now - ts) < _DRIVE_CACHE_TTL:
                            _PLAYLIST_CONTENT_CACHE[str(k)] = (ts, entry["content"])


def _persist_drive_disk_cache() -> None:
    """Salva o estado atual dos caches de leitura do Drive em drive_cache.json."""
    target = DRIVE_CACHE_FILE
    now = time.time()
    with _STREAM_SIZE_LOCK:
        stream_sizes = {
            k: {"ts": ts, "size": sz}
            for k, (ts, sz) in _STREAM_SIZE_CACHE.items()
            if (now - ts) < _DRIVE_CACHE_TTL
        }
    with _PLAYLIST_CACHE_LOCK:
        playlist_lists = {
            k: {"ts": ts, "items": list(items)}
            for k, (ts, items) in _PLAYLIST_LIST_CACHE.items()
            if (now - ts) < _DRIVE_CACHE_TTL
        }
        playlist_contents = {
            k: {"ts": ts, "content": content}
            for k, (ts, content) in _PLAYLIST_CONTENT_CACHE.items()
            if (now - ts) < _DRIVE_CACHE_TTL
        }

    payload = {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "stream_sizes": stream_sizes,
        "playlist_lists": playlist_lists,
        "playlist_contents": playlist_contents,
    }
    with _DRIVE_DISK_LOCK:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, target)
        except OSError:
            pass


def invalidate_drive_read_caches() -> None:
    """Limpa caches em memoria e em disco (drive_cache.json) de metadados lsjson e playlists .m3u8."""
    global _DRIVE_CACHE_LOADED_PATH
    with _STREAM_SIZE_LOCK:
        _STREAM_SIZE_CACHE.clear()
    with _PLAYLIST_CACHE_LOCK:
        _PLAYLIST_LIST_CACHE.clear()
        _PLAYLIST_CONTENT_CACHE.clear()
    with _DRIVE_DISK_LOCK:
        _DRIVE_CACHE_LOADED_PATH = DRIVE_CACHE_FILE
        try:
            if DRIVE_CACHE_FILE.is_file():
                DRIVE_CACHE_FILE.unlink()
        except OSError:
            pass


def _get_cached_remote_playlists(remote: str, force_refresh: bool = False) -> list[str]:
    _ensure_drive_disk_cache_loaded()
    now = time.time()
    if not force_refresh:
        with _PLAYLIST_CACHE_LOCK:
            cached = _PLAYLIST_LIST_CACHE.get(remote)
            if cached and (now - cached[0]) < _DRIVE_CACHE_TTL:
                return list(cached[1])
    playlists = list_remote_playlists(remote)
    with _PLAYLIST_CACHE_LOCK:
        _PLAYLIST_LIST_CACHE[remote] = (time.time(), list(playlists))
    _persist_drive_disk_cache()
    return playlists


def _get_cached_remote_playlist_content(
    remote: str,
    filename: str,
    force_refresh: bool = False,
) -> str:
    _ensure_drive_disk_cache_loaded()
    cache_key = f"{remote}/{filename}"
    now = time.time()
    if not force_refresh:
        with _PLAYLIST_CACHE_LOCK:
            cached = _PLAYLIST_CONTENT_CACHE.get(cache_key)
            if cached and (now - cached[0]) < _DRIVE_CACHE_TTL:
                return cached[1]
    content = read_remote_playlist(remote, filename)
    with _PLAYLIST_CACHE_LOCK:
        _PLAYLIST_CONTENT_CACHE[cache_key] = (time.time(), content)
    _persist_drive_disk_cache()
    return content


def _update_cached_playlist_after_write(
    remote: str,
    old_filename: str | None,
    new_filename: str,
    new_content: str,
) -> None:
    _ensure_drive_disk_cache_loaded()
    now = time.time()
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
    _persist_drive_disk_cache()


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


def _get_cached_remote_file_size_only(remote: str, clean_rel: str) -> int | None:
    """Consulta apenas o cache em RAM/disco sem disparar rclone lsjson."""
    _ensure_drive_disk_cache_loaded()
    cache_key = f"{remote}/{clean_rel}"
    now = time.time()
    with _STREAM_SIZE_LOCK:
        cached = _STREAM_SIZE_CACHE.get(cache_key)
        if cached and (now - cached[0]) < _DRIVE_CACHE_TTL:
            return cached[1]
    return None


def _get_remote_file_size(remote: str, clean_rel: str) -> int | None:
    """Retorna o tamanho exato (bytes) do arquivo no Drive com cache persistente em disco + memoria."""
    cached_size = _get_cached_remote_file_size_only(remote, clean_rel)
    if cached_size is not None:
        return cached_size

    cache_key = f"{remote}/{clean_rel}"
    commands = (
        ["rclone", "lsjson", "--stat", "--no-modtime", "--no-mimetype", "--low-level-retries", "5", cache_key],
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
                timeout=20.0,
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
                    _STREAM_SIZE_CACHE[cache_key] = (time.time(), size)
                _persist_drive_disk_cache()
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


def _estimate_duration_from_head_bytes(data: bytes, ext: str) -> float | None:
    """Extrai duracao exata em segundos a partir dos primeiros bytes (M4A mvhd, FLAC STREAMINFO, WAV)."""
    if not data or len(data) < 32:
        return None
    ext_low = (ext or "").lower()
    try:
        if ext_low in {".m4a", ".mp4", ".alac"}:
            idx = data.find(b"mvhd")
            if idx >= 4 and idx + 24 <= len(data):
                version = data[idx + 4]
                if version == 0 and idx + 24 <= len(data):
                    timescale, duration = struct.unpack(">II", data[idx + 16 : idx + 24])
                elif version == 1 and idx + 36 <= len(data):
                    timescale = struct.unpack(">I", data[idx + 24 : idx + 28])[0]
                    duration = struct.unpack(">Q", data[idx + 28 : idx + 36])[0]
                else:
                    timescale, duration = 0, 0
                if timescale > 0 and duration > 0:
                    secs = float(duration) / float(timescale)
                    if 0.5 <= secs <= 86400.0:
                        return round(secs, 3)
        elif ext_low == ".flac":
            if data[:4] == b"fLaC" and len(data) >= 42:
                block_type = data[4] & 0x7F
                block_len = int.from_bytes(data[5:8], "big")
                if block_type == 0 and block_len >= 34:
                    # STREAMINFO: bytes 8..42; offset +10..+18 (file 18..26) contem sample_rate(20b)+ch(3b)+bps(5b)+samples(36b)
                    packed = int.from_bytes(data[18:26], "big")
                    sample_rate = (packed >> 44) & 0xFFFFF
                    total_samples = packed & 0xFFFFFFFFF
                    if sample_rate > 0 and total_samples > 0:
                        secs = float(total_samples) / float(sample_rate)
                        if 0.5 <= secs <= 86400.0:
                            return round(secs, 3)
        elif ext_low == ".wav":
            if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
                pos = 12
                byte_rate = 0
                data_size = 0
                while pos + 8 <= len(data):
                    cid = data[pos : pos + 4]
                    csz = struct.unpack("<I", data[pos + 4 : pos + 8])[0]
                    if cid == b"fmt " and pos + 8 + 12 <= len(data):
                        byte_rate = struct.unpack("<I", data[pos + 16 : pos + 20])[0]
                    elif cid == b"data":
                        data_size = csz
                        break
                    pos += 8 + csz + (csz & 1)
                if byte_rate > 0 and data_size > 0:
                    secs = float(data_size) / float(byte_rate)
                    if 0.5 <= secs <= 86400.0:
                        return round(secs, 3)
    except Exception:
        return None
    return None


def _read_audio_duration_mutagen(local_path: Path) -> float | None:
    """Le duracao exata de um arquivo local em cache_audio/ usando mutagen."""
    if not local_path or not local_path.is_file():
        return None
    try:
        from mutagen import File as MutagenFile

        audio = MutagenFile(local_path)
        if audio is not None and getattr(audio, "info", None) is not None:
            length = float(getattr(audio.info, "length", 0) or 0)
            if 0.5 <= length <= 86400.0:
                return round(length, 3)
    except Exception:
        return None
    return None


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


def set_fullscreen_callback(cb: Callable[[bool], bool] | None) -> None:
    global _fullscreen_callback
    _fullscreen_callback = cb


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


class FavoriteToggleRequest(BaseModel):
    path: str
    title: str = ""
    artist: str = ""
    album: str = ""


class FavoriteReplaceRequest(BaseModel):
    tracks: list[str] = Field(default_factory=list)


class FavoriteMergeRequest(BaseModel):
    tracks: list[dict] = Field(default_factory=list)


class PlaylistAddTrackRequest(BaseModel):
    path: str


class TrackEditMetadataRequest(BaseModel):
    rel_path: str
    title: str = ""
    artist: str = ""
    album_artist: str = ""
    album: str = ""
    year: str = ""
    track: int | None = None
    new_filename: str = ""
    auto_fix: bool = False
    fetch_cover: bool = True
    organize_folder: bool = False
    cover_data_url: str = ""
    cover_url: str = ""
    auto_fetch_cover: bool = False


class TrackDeleteRequest(BaseModel):
    rel_path: str


class EditAlbumRequest(BaseModel):
    artist: str = Field(..., min_length=1)
    old_album: str = Field(..., min_length=1)
    new_album: str = ""
    year: str = ""
    rename_folder: bool = True
    cover_data_url: str = ""
    cover_url: str = ""
    auto_fetch_cover: bool = False


class SmartPlaylistPreviewRequest(BaseModel):
    query: str
    limit: int = Field(default=150, ge=1, le=500)
    use_external: bool = True


class SmartPlaylistDownloadTrackRequest(BaseModel):
    artist: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    album: str = ""
    query: str = ""


class SmartPlaylistSaveRequest(BaseModel):
    name: str
    tracks: list[str] = Field(default_factory=list)
    save_local: bool = False


class LooseTracksScanRequest(BaseModel):
    artist: str = ""
    all_with_loose: bool = False
    read_tags: bool = True


class LooseTrackApplyItem(BaseModel):
    rel_path: str
    artist: str = ""
    title: str = ""
    album: str
    year: str = ""
    track: int | None = None
    cover_url: str = ""


class LooseTracksApplyRequest(BaseModel):
    items: list[LooseTrackApplyItem] = Field(default_factory=list)


class LastSessionRequest(BaseModel):
    path: str = ""
    title: str = ""
    artist: str = ""
    album: str = ""
    coverUrl: str = ""
    currentTime: float = 0.0
    duration: float = 0.0
    volume: float = 0.85
    shuffle: bool = False
    repeat: str = "off"
    queue: list[dict] = Field(default_factory=list)
    originalQueue: list[dict] = Field(default_factory=list)
    queueIndex: int = -1
    queueLabel: str = ""
    updatedAt: int = 0


class UiStateUpdateRequest(BaseModel):
    theme: str | None = None
    accent: str | None = None
    catalog_view: str | None = None
    artist_albums_view: str | None = None
    nowplaying_open: bool | None = None
    sidebar_collapsed: bool | None = None
    recent_tracks: list[dict] | None = None
    track_durations: dict[str, float] | None = None


class WindowFullscreenRequest(BaseModel):
    fullscreen: bool = True


class StorageSettingsRequest(BaseModel):
    audio_cache_max_mb: int = Field(..., ge=MIN_AUDIO_CACHE_MB, le=MAX_AUDIO_CACHE_MB)


class StorageClearRequest(BaseModel):
    target: str = Field(..., min_length=1)


class StorageDeleteAudioFileRequest(BaseModel):
    filename: str = Field(..., min_length=1)


def _get_configured_audio_cache_max_bytes() -> int:
    ui = load_ui_state_store(UI_STATE_FILE)
    mb = ui.get("audio_cache_max_mb")
    if isinstance(mb, int) and MIN_AUDIO_CACHE_MB <= mb <= MAX_AUDIO_CACHE_MB:
        return mb * 1024 * 1024
    return AUDIO_CACHE_MAX_BYTES


def _dir_size_and_count(dir_path: Path, recursive: bool = True) -> tuple[int, int]:
    if not dir_path.is_dir():
        return (0, 0)
    total = 0
    count = 0
    try:
        iterator = dir_path.rglob("*") if recursive else dir_path.iterdir()
        for entry in iterator:
            try:
                if entry.is_file():
                    total += entry.stat().st_size
                    count += 1
            except OSError:
                continue
    except OSError:
        pass
    return (total, count)


def _clear_directory_files(dir_path: Path) -> tuple[int, int]:
    if not dir_path.is_dir():
        return (0, 0)
    removed = 0
    freed = 0
    for entry in list(dir_path.iterdir()):
        try:
            if entry.is_file():
                sz = int(entry.stat().st_size)
                entry.unlink()
                removed += 1
                freed += sz
        except OSError:
            continue
    return (removed, freed)


def _build_storage_summary() -> dict:
    max_bytes = _get_configured_audio_cache_max_bytes()
    max_mb = max_bytes // (1024 * 1024)

    audio_stats = get_audio_cache_stats(AUDIO_CACHE_DIR, max_bytes=max_bytes)
    covers_bytes, covers_count = _dir_size_and_count(COVERS_CACHE_DIR, recursive=False)
    lyrics_bytes, lyrics_count = _dir_size_and_count(LYRICS_CACHE_DIR, recursive=False)
    webview_bytes, webview_count = _dir_size_and_count(WEBVIEW_PROFILE_DIR, recursive=True)

    meta_files = [
        ("Catálogo local", CATALOG_CACHE_FILE),
        ("Gêneros de artistas", gl.GENRE_CACHE_FILE),
        ("Anos de álbuns", ALBUM_YEARS_CACHE_FILE),
        ("Cache de leituras do Drive", DRIVE_CACHE_FILE),
        ("Resumo de playlists", PLAYLISTS_SUMMARY_CACHE_FILE),
        ("Músicas Curtidas", FAVORITES_FILE),
        ("Sessão de reprodução", LAST_SESSION_FILE),
        ("Preferências da UI", UI_STATE_FILE),
        ("Estado da janela", BASE_DIR / "window_state.json"),
    ]
    meta_bytes = 0
    meta_count = 0
    meta_breakdown: list[dict] = []
    for label, fp in meta_files:
        try:
            if fp.is_file():
                sz = int(fp.stat().st_size)
                meta_bytes += sz
                meta_count += 1
                meta_breakdown.append({"label": label, "filename": fp.name, "size_bytes": sz})
        except OSError:
            continue

    total_app_bytes = audio_stats["total_bytes"] + covers_bytes + lyrics_bytes + webview_bytes + meta_bytes

    # Espaco livre no volume onde o app esta instalado
    disk_total = 0
    disk_free = 0
    disk_used = 0
    try:
        du = shutil.disk_usage(str(BASE_DIR))
        disk_total = int(du.total)
        disk_free = int(du.free)
        disk_used = int(du.used)
    except OSError:
        pass

    # Mapeia arquivos de cache_audio/ de volta para artista/album/titulo reais via catalogo_cache.json
    cache_name_map: dict[str, dict] = {}
    catalog = load_catalog_cache(CATALOG_CACHE_FILE)
    tracks_by_artist = (catalog or {}).get("tracks_by_artist") or {}
    for artist_name, rel_list in tracks_by_artist.items():
        for rel in rel_list or []:
            norm = str(rel or "").replace("\\", "/").lstrip("/")
            if not norm:
                continue
            cname = make_audio_cache_path(norm, cache_dir=AUDIO_CACHE_DIR).name
            parts = norm.split("/")
            art = parts[0] if len(parts) >= 2 else artist_name
            alb = parts[1] if len(parts) >= 3 else ""
            title = Path(parts[-1]).stem or parts[-1]
            cache_name_map[cname] = {
                "path": norm,
                "artist": art,
                "album": alb,
                "title": title,
            }

    raw_audio_entries = list_cached_audio_entries(AUDIO_CACHE_DIR)
    audio_items: list[dict] = []
    for it in raw_audio_entries:
        meta = cache_name_map.get(it["filename"])
        audio_items.append(
            {
                "filename": it["filename"],
                "size_bytes": it["size_bytes"],
                "mtime": it["mtime"],
                "ext": it["ext"],
                "title": (meta or {}).get("title") or Path(it["filename"]).stem,
                "artist": (meta or {}).get("artist") or "Faixa em cache",
                "album": (meta or {}).get("album") or "",
                "path": (meta or {}).get("path") or "",
            }
        )

    return {
        "base_dir": str(BASE_DIR),
        "total_bytes": total_app_bytes,
        "audio_cache_max_mb": max_mb,
        "audio_cache_max_bytes": max_bytes,
        "audio_cache_min_mb": MIN_AUDIO_CACHE_MB,
        "audio_cache_limit_cap_mb": MAX_AUDIO_CACHE_MB,
        "audio_cache_default_mb": DEFAULT_AUDIO_CACHE_MB,
        "disk": {
            "total_bytes": disk_total,
            "free_bytes": disk_free,
            "used_bytes": disk_used,
            "drive_label": Path(BASE_DIR).drive or str(BASE_DIR.anchor or "/"),
        },
        "categories": {
            "audio": {
                "bytes": audio_stats["total_bytes"],
                "count": audio_stats["file_count"],
                "max_bytes": max_bytes,
                "path": str(AUDIO_CACHE_DIR),
            },
            "covers": {
                "bytes": covers_bytes,
                "count": covers_count,
                "path": str(COVERS_CACHE_DIR),
            },
            "lyrics": {
                "bytes": lyrics_bytes,
                "count": lyrics_count,
                "path": str(LYRICS_CACHE_DIR),
            },
            "webview": {
                "bytes": webview_bytes,
                "count": webview_count,
                "path": str(WEBVIEW_PROFILE_DIR),
            },
            "metadata": {
                "bytes": meta_bytes,
                "count": meta_count,
                "files": meta_breakdown,
            },
        },
        "audio_items": audio_items,
    }


def create_app(port: int = DEFAULT_PORT) -> FastAPI:
    app = FastAPI(title="Music Fetcher Studio", version="2.0.0")

    @app.middleware("http")
    async def _revalidate_static_assets(request: Request, call_next):
        response = await call_next(request)
        req_path = request.url.path
        if req_path == "/" or req_path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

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

    @app.post("/api/window/fullscreen")
    def api_window_fullscreen(req: WindowFullscreenRequest):
        if _fullscreen_callback is None:
            return {"ok": True, "handled": False, "fullscreen": bool(req.fullscreen)}
        try:
            handled = bool(_fullscreen_callback(bool(req.fullscreen)))
        except Exception:
            handled = False
        return {"ok": True, "handled": handled, "fullscreen": bool(req.fullscreen)}

    # --- Last Playback Session Persistence (last_session.json) ---

    @app.get("/api/session/last")
    def api_get_last_session():
        data = load_last_session_store(LAST_SESSION_FILE)
        return {
            "available": bool(data and data.get("path")),
            "session": data,
        }

    @app.post("/api/session/last")
    def api_save_last_session(req: LastSessionRequest):
        saved = save_last_session_store(req.model_dump(), LAST_SESSION_FILE)
        return {"ok": True, "session": saved}

    @app.delete("/api/session/last")
    def api_clear_last_session():
        with _LAST_SESSION_LOCK:
            try:
                if LAST_SESSION_FILE.is_file():
                    LAST_SESSION_FILE.unlink()
            except OSError:
                pass
        return {"ok": True}

    @app.get("/api/ui-state")
    def api_get_ui_state():
        return {"state": load_ui_state_store(UI_STATE_FILE)}

    @app.post("/api/ui-state")
    def api_save_ui_state(req: UiStateUpdateRequest):
        patch = req.model_dump(exclude_none=True)
        saved = save_ui_state_store(patch, UI_STATE_FILE)
        return {"ok": True, "state": saved}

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

    @app.get("/api/catalog/tracks/index")
    def api_catalog_tracks_index():
        """Retorna indice compacto de todas as faixas do catalogo local para busca 100% em memoria no frontend."""
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        tracks_by_artist = (cache or {}).get("tracks_by_artist") or {}
        if not tracks_by_artist:
            return {"total": 0, "updated_at": (cache or {}).get("updated_at"), "items": []}

        items: list[list[str]] = []
        for artist_name in sorted(tracks_by_artist.keys(), key=sort_key_alpha):
            for rel in tracks_by_artist.get(artist_name) or []:
                norm = str(rel or "").replace("\\", "/").lstrip("/")
                if not norm:
                    continue
                parts = norm.split("/")
                art = parts[0] if len(parts) >= 2 else artist_name
                alb = parts[1] if len(parts) >= 3 else ""
                fname = parts[-1]
                title = Path(fname).stem or fname
                items.append([norm, art, alb, title])
        return {
            "total": len(items),
            "updated_at": (cache or {}).get("updated_at"),
            "items": items,
        }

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

    @app.get("/api/catalog/albums/random")
    def api_random_catalog_albums(limit: int = Query(default=10, ge=1, le=50)):
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        tracks_by_artist = (cache or {}).get("tracks_by_artist") or {}
        if not tracks_by_artist:
            return {"albums": []}

        album_buckets: dict[tuple[str, str], list[str]] = {}
        for artist, tracks in tracks_by_artist.items():
            for rel in tracks:
                clean = normalize_rel_track_path(rel)
                if not clean or not clean.lower().endswith(AUDIO_EXTENSIONS):
                    continue
                parts = clean.split("/")
                if len(parts) < 3:
                    continue
                alb_name = "/".join(parts[1:-1]).strip()
                if not alb_name or alb_name.lower() in {"singles", "(faixas soltas na raiz)"}:
                    continue
                album_buckets.setdefault((artist, alb_name), []).append(clean)

        if not album_buckets:
            return {"albums": []}

        keys = list(album_buckets.keys())
        chosen_keys = random.sample(keys, min(limit, len(keys)))
        albums_out = []
        for artist, alb_name in chosen_keys:
            raw_tracks = sorted(album_buckets[(artist, alb_name)], key=lambda p: p.casefold())
            parsed_tracks = [parse_playlist_track_item(p) for p in raw_tracks]
            albums_out.append(
                {
                    "artist": artist,
                    "album": alb_name,
                    "track_count": len(parsed_tracks),
                    "tracks": parsed_tracks,
                }
            )
        return {"albums": albums_out}

    @app.get("/api/catalog/track/metadata")
    def api_inspect_track_metadata(path: str = Query(..., min_length=1)):
        try:
            return inspect_track_metadata(path, cache_dir=AUDIO_CACHE_DIR)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err))

    @app.get("/api/catalog/track/lookup")
    def api_lookup_track_metadata(
        artist: str = Query(default=""),
        title: str = Query(..., min_length=1),
    ):
        found = lookup_track_metadata(artist.strip(), title.strip(), download_cover=False)
        if not found:
            raise HTTPException(status_code=404, detail="Nenhum metadado oficial encontrado no Deezer/iTunes.")
        return found

    @app.get("/api/catalog/track/cover-search")
    def api_search_track_covers(
        artist: str = Query(default=""),
        title: str = Query(default=""),
        album: str = Query(default=""),
        limit: int = Query(default=6, ge=1, le=12),
    ):
        if not (artist.strip() or title.strip() or album.strip()):
            raise HTTPException(
                status_code=400,
                detail="Informe ao menos artista, titulo ou album nos metadados para buscar capas.",
            )
        items = search_cover_candidates_online(
            artist=artist.strip(),
            title=title.strip(),
            album=album.strip(),
            limit=limit,
        )
        return {"items": items, "count": len(items)}

    @app.post("/api/catalog/track/edit")
    def api_edit_track_metadata(req: TrackEditMetadataRequest):
        cover_bytes: bytes | None = None
        cover_mime = ""
        raw_data_url = str(req.cover_data_url or "").strip()
        if raw_data_url:
            m_data = re.match(r"^data:(image/[a-z0-9.+-]+);base64,(.+)$", raw_data_url, re.IGNORECASE | re.DOTALL)
            if not m_data:
                raise HTTPException(status_code=400, detail="Imagem enviada invalida (formato data URL esperado).")
            cover_mime = m_data.group(1).lower()
            try:
                cover_bytes = base64.b64decode(m_data.group(2), validate=True)
            except Exception:
                raise HTTPException(status_code=400, detail="Base64 da imagem enviada esta corrompido.")
            if len(cover_bytes) > 5 * 1024 * 1024:
                raise HTTPException(status_code=400, detail="A imagem da capa excede o limite de 5 MB.")

        config = load_config()
        remote = load_remote(config)

        def _task(log_cb):
            res = update_track_metadata_on_drive(
                rel_path=req.rel_path,
                remote=remote,
                config=config,
                title=req.title,
                artist=req.artist,
                album_artist=req.album_artist,
                album=req.album,
                year=req.year,
                track=req.track,
                new_filename=req.new_filename,
                auto_fix=req.auto_fix,
                fetch_cover=req.fetch_cover,
                organize_folder=req.organize_folder,
                cover_bytes=cover_bytes,
                cover_mime=cover_mime,
                cover_url=req.cover_url,
                auto_fetch_cover=req.auto_fetch_cover,
                audio_cache_dir=AUDIO_CACHE_DIR,
                catalog_cache_path=CATALOG_CACHE_FILE,
                covers_cache_dir=COVERS_CACHE_DIR,
                log_cb=log_cb,
            )
            with _STREAM_SIZE_LOCK:
                _STREAM_SIZE_CACHE.pop(f"{remote}/{res['old_path']}", None)
                _STREAM_SIZE_CACHE.pop(f"{remote}/{res['new_path']}", None)
            with _STREAM_DURATION_LOCK:
                _STREAM_DURATION_CACHE.pop(res["old_path"].casefold(), None)
                _STREAM_DURATION_CACHE.pop(res["new_path"].casefold(), None)
            if not res.get("cover_updated") and res.get("artist") and res.get("album"):
                invalidate_cover_cache(res["artist"], res["album"], cache_dir=COVERS_CACHE_DIR)
            _update_favorites_on_track_change(
                res["old_path"],
                {
                    "path": res["new_path"],
                    "m3u_line": to_musicolet_rel_path(res["new_path"]),
                    "title": res["title"],
                    "artist": res["artist"],
                    "album": res["album"],
                    "filename": Path(res["new_path"]).name,
                },
                fav_path=FAVORITES_FILE,
            )
            return res

        job_id = job_manager.start_job("edit_track_metadata", _task)
        return {"job_id": job_id}

    @app.post("/api/catalog/album/edit")
    def api_edit_album_on_drive(req: EditAlbumRequest):
        cover_bytes: bytes | None = None
        cover_mime = ""
        raw_data_url = str(req.cover_data_url or "").strip()
        if raw_data_url:
            m_data = re.match(r"^data:(image/[a-z0-9.+-]+);base64,(.+)$", raw_data_url, re.IGNORECASE | re.DOTALL)
            if not m_data:
                raise HTTPException(status_code=400, detail="Imagem enviada invalida (formato data URL esperado).")
            cover_mime = m_data.group(1).lower()
            try:
                cover_bytes = base64.b64decode(m_data.group(2), validate=True)
            except Exception:
                raise HTTPException(status_code=400, detail="Base64 da imagem enviada esta corrompido.")
            if len(cover_bytes) > 5 * 1024 * 1024:
                raise HTTPException(status_code=400, detail="A imagem da capa excede o limite de 5 MB.")

        config = load_config()
        remote = load_remote(config)

        def _task(log_cb):
            res = update_album_on_drive(
                artist=req.artist,
                old_album=req.old_album,
                remote=remote,
                config=config,
                new_album=req.new_album,
                year=req.year,
                rename_folder=req.rename_folder,
                cover_bytes=cover_bytes,
                cover_mime=cover_mime,
                cover_url=req.cover_url,
                auto_fetch_cover=req.auto_fetch_cover,
                audio_cache_dir=AUDIO_CACHE_DIR,
                catalog_cache_path=CATALOG_CACHE_FILE,
                covers_cache_dir=COVERS_CACHE_DIR,
                album_years_cache_path=ALBUM_YEARS_CACHE_FILE,
                log_cb=log_cb,
            )
            for item in res.get("updated_tracks") or []:
                old_p = item["old_path"]
                new_p = item["new_path"]
                with _STREAM_SIZE_LOCK:
                    _STREAM_SIZE_CACHE.pop(f"{remote}/{old_p}", None)
                    _STREAM_SIZE_CACHE.pop(f"{remote}/{new_p}", None)
                with _STREAM_DURATION_LOCK:
                    _STREAM_DURATION_CACHE.pop(old_p.casefold(), None)
                    _STREAM_DURATION_CACHE.pop(new_p.casefold(), None)
                if item.get("moved"):
                    _update_favorites_on_track_change(
                        old_p,
                        {
                            "path": new_p,
                            "m3u_line": to_musicolet_rel_path(new_p),
                            "title": item["title"],
                            "artist": item["artist"],
                            "album": item["album"],
                            "filename": Path(new_p).name,
                        },
                        fav_path=FAVORITES_FILE,
                    )
            return res

        job_id = job_manager.start_job("edit_album", _task)
        return {"job_id": job_id}

    @app.post("/api/catalog/track/delete")
    def api_delete_track(req: TrackDeleteRequest):
        config = load_config()
        remote = load_remote(config)
        try:
            res = delete_track_from_drive(
                rel_path=req.rel_path,
                remote=remote,
                audio_cache_dir=AUDIO_CACHE_DIR,
                catalog_cache_path=CATALOG_CACHE_FILE,
            )
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err))
        except RcloneError as err:
            raise HTTPException(status_code=502, detail=err.message)

        with _STREAM_SIZE_LOCK:
            _STREAM_SIZE_CACHE.pop(f"{remote}/{res['deleted_path']}", None)
        _update_favorites_on_track_change(res["deleted_path"], None, fav_path=FAVORITES_FILE)
        return res

    # --- Persistent Liked Songs (Musicas Curtidas) ---

    @app.get("/api/favorites")
    def api_get_favorites():
        tracks = load_favorites_store(FAVORITES_FILE)
        if not tracks and not FAVORITES_FILE.is_file():
            # Se nao existe favoritas.json local, tenta importar Favoritas.m3u8 do Drive (se existir)
            remote = load_remote()
            try:
                raw_m3u = _get_cached_remote_playlist_content(remote, FAVORITES_PLAYLIST_FILENAME, force_refresh=False)
                parsed = parse_existing_playlist(raw_m3u, [])
                imported = [parse_playlist_track_item(l) for l in parsed["existing_track_lines"]]
                if imported:
                    tracks = save_favorites_store(imported, FAVORITES_FILE)
            except Exception:
                pass
        return {
            "filename": FAVORITES_PLAYLIST_FILENAME,
            "display_name": "Músicas Curtidas",
            "count": len(tracks),
            "tracks": tracks,
            "mosaic_covers": build_playlist_mosaic_covers(tracks, limit=4),
        }

    @app.post("/api/favorites/toggle")
    def api_toggle_favorite(req: FavoriteToggleRequest):
        clean_path = normalize_rel_track_path(req.path)
        if not clean_path:
            raise HTTPException(status_code=400, detail="Caminho da faixa obrigatorio.")
        tracks = load_favorites_store(FAVORITES_FILE)
        key = normalize_track_key(clean_path)
        existing_idx = next((i for i, t in enumerate(tracks) if normalize_track_key(t["path"]) == key), -1)

        if existing_idx >= 0:
            tracks.pop(existing_idx)
            favorited = False
        else:
            parsed = parse_playlist_track_item(clean_path)
            tracks.insert(
                0,
                {
                    **parsed,
                    "title": req.title.strip() or parsed["title"],
                    "artist": req.artist.strip() or parsed["artist"],
                    "album": req.album.strip() if req.album.strip() else parsed["album"],
                    "added_at": int(time.time() * 1000),
                },
            )
            favorited = True

        saved = save_favorites_store(tracks, FAVORITES_FILE)
        sync_favorites_m3u8_to_drive(saved, background=True)
        return {
            "ok": True,
            "favorited": favorited,
            "count": len(saved),
            "tracks": saved,
        }

    @app.post("/api/favorites/merge")
    def api_merge_favorites(req: FavoriteMergeRequest):
        """Migra/mescla favoritas legadas do localStorage para favoritas.json + Favoritas.m3u8."""
        current = load_favorites_store(FAVORITES_FILE)
        before_len = len(current)
        combined = list(current) + list(req.tracks)
        saved = save_favorites_store(combined, FAVORITES_FILE)
        if len(saved) != before_len:
            sync_favorites_m3u8_to_drive(saved, background=True)
        return {"ok": True, "count": len(saved), "tracks": saved}

    @app.put("/api/favorites")
    def api_replace_favorites(req: FavoriteReplaceRequest):
        items = [parse_playlist_track_item(p) for p in req.tracks if normalize_rel_track_path(p)]
        saved = save_favorites_store(items, FAVORITES_FILE)
        sync_favorites_m3u8_to_drive(saved, background=True)
        return {
            "ok": True,
            "filename": FAVORITES_PLAYLIST_FILENAME,
            "display_name": "Músicas Curtidas",
            "count": len(saved),
            "tracks": saved,
            "mosaic_covers": build_playlist_mosaic_covers(saved, limit=4),
        }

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
        years_cache = load_album_years_cache(ALBUM_YEARS_CACHE_FILE)
        for alb_entry in tree.get("albums") or []:
            cached_yr = get_cached_album_year(
                clean_artist,
                alb_entry.get("album") or "",
                cache_path=ALBUM_YEARS_CACHE_FILE,
                preloaded=years_cache,
            )
            if cached_yr:
                alb_entry["year"] = cached_yr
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
        found = get_or_fetch_cover(
            clean_artist,
            album.strip(),
            cache_dir=COVERS_CACHE_DIR,
            remote=load_remote(),
            audio_cache_dir=AUDIO_CACHE_DIR,
            catalog_cache_path=CATALOG_CACHE_FILE,
        )
        if not found:
            raise HTTPException(status_code=404, detail="Capa nao encontrada.")
        cover_path, mime = found
        return FileResponse(
            str(cover_path),
            media_type=mime,
            headers={"Cache-Control": "public, max-age=3600, must-revalidate"},
        )

    @app.get("/api/album/year")
    def api_get_album_year(
        artist: str = Query(default=""),
        album: str = Query(default=""),
    ):
        clean_artist = artist.strip()
        clean_album = album.strip()
        if not clean_artist or not clean_album:
            return {"artist": clean_artist, "album": clean_album, "year": ""}
        yr = get_or_fetch_album_year(
            clean_artist,
            clean_album,
            cache_path=ALBUM_YEARS_CACHE_FILE,
            remote=load_remote(),
            audio_cache_dir=AUDIO_CACHE_DIR,
            catalog_cache_path=CATALOG_CACHE_FILE,
        )
        return {"artist": clean_artist, "album": clean_album, "year": yr or ""}

    @app.get("/api/lyrics")
    def api_get_lyrics(
        artist: str = "",
        title: str = "",
        album: str = "",
        duration: float | None = None,
        refresh: bool = False,
    ):
        return get_or_fetch_lyrics(
            artist=artist,
            title=title,
            album=album,
            duration=duration,
            cache_dir=LYRICS_CACHE_DIR,
            force_refresh=bool(refresh),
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
                # Baixa prioridade: aguarda brevemente se houver streaming ao vivo ativo
                wait_deadline = time.monotonic() + 6.0
                while time.monotonic() < wait_deadline:
                    with _ACTIVE_STREAM_LOCK:
                        live_cnt = _ACTIVE_LIVE_STREAMS
                    if live_cnt <= 0:
                        break
                    time.sleep(0.2)

                local_file = ensure_audio_cached(
                    remote=remote,
                    rel_path=clean_rel,
                    cache_dir=AUDIO_CACHE_DIR,
                    max_bytes=_get_configured_audio_cache_max_bytes(),
                )
                try:
                    size = local_file.stat().st_size
                    with _STREAM_SIZE_LOCK:
                        _STREAM_SIZE_CACHE[f"{remote}/{clean_rel}"] = (time.time(), size)
                    _persist_drive_disk_cache()
                except OSError:
                    pass
            except Exception:
                pass
            finally:
                with _PREFETCH_LOCK:
                    _PREFETCH_IN_FLIGHT.discard(flight_key)

        _PREFETCH_EXECUTOR.submit(_bg_prefetch)
        return {"ok": True, "cached": False, "status": "prefetching", "path": clean_rel}

    def _build_progressive_stream_response(
        remote: str,
        clean_rel: str,
        content_type: str,
        range_header: str,
        client_host: str,
    ):
        """
        Faz streaming progressivo (chunks de 128 KB) direto do Drive via `rclone cat`
        com suporte a Range (206 Partial Content) e gravacao paralela em cache_audio/.
        """
        global _ACTIVE_LIVE_STREAMS

        # Verifica se o pedido e do inicio (sem Range ou Range: bytes=0-) para evitar chamar
        # rclone lsjson bloqueante antes do rclone cat quando o tamanho ainda nao esta em cache
        is_open_start_range = (
            not range_header
            or re.fullmatch(r"bytes=0-\s*", range_header, flags=re.IGNORECASE) is not None
        )
        total_size = _get_cached_remote_file_size_only(remote, clean_rel)
        if total_size is None and not is_open_start_range:
            total_size = _get_remote_file_size(remote, clean_rel)

        headers: dict[str, str] = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, max-age=3600",
        }

        start = 0
        count: int | None = None
        status_code = 200
        is_full_from_start = True

        if range_header and total_size is not None and total_size > 0:
            start, end = _parse_http_range(range_header, total_size)
            count = end - start + 1
            status_code = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{total_size}"
            headers["Content-Length"] = str(count)
            is_full_from_start = start == 0 and end == (total_size - 1)
        elif total_size is not None and total_size > 0:
            headers["Content-Length"] = str(total_size)
            count = total_size
            is_full_from_start = True

        cmd = ["rclone", "cat", *RCLONE_STREAM_FAST_FLAGS]
        if start > 0:
            cmd.extend(["--offset", str(start)])
        if count is not None and not is_full_from_start:
            cmd.extend(["--count", str(count)])
        cmd.append(f"{remote}/{clean_rel}")

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=STREAM_CHUNK_SIZE,
                creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
                startupinfo=_build_silent_startupinfo(),
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail="Executavel 'rclone' nao encontrado no PATH.") from exc
        except OSError as exc:
            raise HTTPException(status_code=502, detail=f"Falha ao iniciar streaming: {exc}") from exc

        # Inclui start na chave para nao matar probes de Range paralelos do mesmo .m4a
        stream_key = f"{client_host}:{clean_rel.casefold()}:{start}"
        _register_stream_process(stream_key, proc, cancel_previous=True)

        # Le o primeiro chunk imediatamente para validar erro/404 antes de abrir o stream HTTP
        first_chunk = b""
        try:
            if proc.stdout is not None:
                read_len = min(STREAM_CHUNK_SIZE, count) if count is not None else STREAM_CHUNK_SIZE
                first_chunk = proc.stdout.read(read_len)
        except Exception:
            first_chunk = b""

        if not first_chunk:
            stderr_txt = ""
            try:
                if proc.stderr is not None:
                    stderr_txt = proc.stderr.read().decode("utf-8", errors="replace").strip()
            except Exception:
                pass
            rc = proc.poll()
            _unregister_stream_process(stream_key, proc)
            _close_stream_process(proc)
            err = format_rclone_error(stderr_txt, rc if rc is not None else 1, f"fazer streaming de '{clean_rel}'")
            msg_low = err.message.lower()
            det_low = (err.detail or "").lower()
            if "nao encontrado" in msg_low or "not found" in det_low:
                raise HTTPException(status_code=404, detail=err.message)
            # Fallback automatico para download completo em cache_audio/ em caso de falha transitoria no rclone cat
            try:
                cached_fb = ensure_audio_cached(
                    remote=remote,
                    rel_path=clean_rel,
                    cache_dir=AUDIO_CACHE_DIR,
                    max_bytes=_get_configured_audio_cache_max_bytes(),
                )
                return _build_local_audio_response(
                    cached_fb,
                    content_type,
                    range_header=range_header,
                    method="GET",
                )
            except RcloneError as fb_err:
                fb_low = fb_err.message.lower()
                if "nao encontrado" in fb_low or "not found" in (fb_err.detail or "").lower():
                    raise HTTPException(status_code=404, detail=fb_err.message)
                raise HTTPException(status_code=502, detail=fb_err.message)
            except Exception:
                raise HTTPException(status_code=502, detail=err.message)

        # Extrai duracao instantanea do cabecalho (mvhd/STREAMINFO/WAV) quando stream inicia do byte 0
        if start == 0 and first_chunk:
            head_dur = _estimate_duration_from_head_bytes(first_chunk, Path(clean_rel).suffix.lower())
            if head_dur is not None:
                with _STREAM_DURATION_LOCK:
                    _STREAM_DURATION_CACHE[clean_rel.casefold()] = head_dur
                headers["X-Audio-Duration"] = f"{head_dur:.3f}"

        # Prepara caminho temporario para salvar no cache_audio/ em paralelo se vier do inicio ao fim
        cache_dir = AUDIO_CACHE_DIR
        final_cache_path: Path | None = None
        tmp_part_path: Path | None = None
        if is_full_from_start:
            try:
                cache_dir.mkdir(parents=True, exist_ok=True)
                final_cache_path = make_audio_cache_path(clean_rel, cache_dir=cache_dir)
                tmp_part_path = cache_dir / f".{final_cache_path.name}.{uuid.uuid4().hex[:8]}.part"
            except OSError:
                tmp_part_path = None

        with _ACTIVE_STREAM_LOCK:
            _ACTIVE_LIVE_STREAMS += 1

        def _stream_generator():
            global _ACTIVE_LIVE_STREAMS
            part_fh = None
            bytes_sent = 0
            completed_eof = False
            try:
                if tmp_part_path is not None:
                    try:
                        part_fh = open(tmp_part_path, "wb")
                    except OSError:
                        part_fh = None
                chunk = first_chunk
                while chunk:
                    if count is not None and bytes_sent + len(chunk) > count:
                        chunk = chunk[: count - bytes_sent]
                    if part_fh is not None:
                        try:
                            part_fh.write(chunk)
                        except OSError:
                            try:
                                part_fh.close()
                            except OSError:
                                pass
                            part_fh = None
                    bytes_sent += len(chunk)
                    yield chunk
                    if count is not None and bytes_sent >= count:
                        completed_eof = True
                        break
                    if proc.stdout is None:
                        completed_eof = True
                        break
                    next_len = (
                        min(STREAM_CHUNK_SIZE, count - bytes_sent)
                        if count is not None
                        else STREAM_CHUNK_SIZE
                    )
                    chunk = proc.stdout.read(next_len)
                else:
                    completed_eof = True
            finally:
                with _ACTIVE_STREAM_LOCK:
                    _ACTIVE_LIVE_STREAMS = max(0, _ACTIVE_LIVE_STREAMS - 1)
                _unregister_stream_process(stream_key, proc)
                rc = proc.poll()
                if completed_eof and rc is None:
                    try:
                        rc = proc.wait(timeout=2.0)
                    except Exception:
                        rc = None
                _close_stream_process(proc)

                if part_fh is not None:
                    try:
                        part_fh.close()
                    except OSError:
                        pass
                    part_fh = None

                # Promove .part para cache_audio/ somente se o arquivo completo chegou sem abortar
                if (
                    tmp_part_path is not None
                    and final_cache_path is not None
                    and completed_eof
                    and bytes_sent > 0
                    and (rc in (0, None))
                    and (total_size is None or bytes_sent == total_size)
                ):
                    try:
                        if not final_cache_path.is_file() or final_cache_path.stat().st_size == 0:
                            os.replace(tmp_part_path, final_cache_path)
                            touch_cache_file(final_cache_path)
                            with _STREAM_SIZE_LOCK:
                                _STREAM_SIZE_CACHE[f"{remote}/{clean_rel}"] = (time.time(), bytes_sent)
                            cached_dur = _read_audio_duration_mutagen(final_cache_path)
                            if cached_dur is not None:
                                with _STREAM_DURATION_LOCK:
                                    _STREAM_DURATION_CACHE[clean_rel.casefold()] = cached_dur
                            _persist_drive_disk_cache()
                            threading.Thread(
                                target=enforce_lru_limit,
                                kwargs={
                                    "cache_dir": cache_dir,
                                    "max_bytes": _get_configured_audio_cache_max_bytes(),
                                    "protect_path": final_cache_path,
                                },
                                daemon=True,
                            ).start()
                        else:
                            tmp_part_path.unlink(missing_ok=True)
                    except OSError:
                        try:
                            tmp_part_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                elif tmp_part_path is not None:
                    try:
                        tmp_part_path.unlink(missing_ok=True)
                    except OSError:
                        pass

        return StreamingResponse(
            _stream_generator(),
            status_code=status_code,
            media_type=content_type,
            headers=headers,
        )

    @app.api_route("/api/stream", methods=["GET", "HEAD"])
    def api_stream_track(
        request: Request,
        path: str = Query(..., min_length=1),
    ):
        clean_rel, content_type = _validate_stream_rel_path(path)
        remote = load_remote()
        method = str(getattr(request, "method", "GET") or "GET").upper()
        range_header = request.headers.get("range", "").strip() if request is not None else ""
        client_host = str(getattr(getattr(request, "client", None), "host", None) or "local")

        cached = get_cached_audio_path(clean_rel, cache_dir=AUDIO_CACHE_DIR, touch=(method != "HEAD"))
        if cached is not None:
            try:
                size = cached.stat().st_size
                with _STREAM_SIZE_LOCK:
                    _STREAM_SIZE_CACHE[f"{remote}/{clean_rel}"] = (time.time(), size)
            except OSError:
                pass
            return _build_local_audio_response(
                cached,
                content_type,
                range_header=range_header,
                method=method,
            )

        if method == "HEAD":
            total_size = _get_remote_file_size(remote, clean_rel)
            headers: dict[str, str] = {
                "Accept-Ranges": "bytes",
                "Cache-Control": "private, max-age=3600",
            }
            if total_size is not None and total_size > 0:
                headers["Content-Length"] = str(total_size)
            return Response(status_code=200, media_type=content_type, headers=headers)

        return _build_progressive_stream_response(
            remote=remote,
            clean_rel=clean_rel,
            content_type=content_type,
            range_header=range_header,
            client_host=client_host,
        )

    @app.get("/api/stream/duration")
    def api_stream_track_duration(path: str = Query(..., min_length=1)):
        clean_rel, _ = _validate_stream_rel_path(path)
        key = clean_rel.casefold()
        with _STREAM_DURATION_LOCK:
            cached_dur = _STREAM_DURATION_CACHE.get(key)
        cached_file = get_cached_audio_path(clean_rel, cache_dir=AUDIO_CACHE_DIR, touch=False)
        if cached_dur is None and cached_file is not None:
            cached_dur = _read_audio_duration_mutagen(cached_file)
            if cached_dur is not None:
                with _STREAM_DURATION_LOCK:
                    _STREAM_DURATION_CACHE[key] = cached_dur
        return {
            "path": clean_rel,
            "duration": cached_dur,
            "cached": cached_file is not None,
        }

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
    def api_playlists_summary(
        refresh: bool = False,
        cache_only: bool = False,
    ):
        remote = load_remote()
        disk_cache = load_playlists_summary_disk_cache(PLAYLISTS_SUMMARY_CACHE_FILE)

        if cache_only:
            return {
                "remote": f"{remote}/Playlists",
                "playlists": (disk_cache or {}).get("playlists") or [],
                "from_cache": True,
                "stale": False,
                "updated_at": (disk_cache or {}).get("updated_at"),
                "error": None,
            }

        if not refresh and disk_cache and disk_cache.get("playlists"):
            return {
                "remote": f"{remote}/Playlists",
                "playlists": disk_cache["playlists"],
                "from_cache": True,
                "stale": False,
                "updated_at": disk_cache.get("updated_at"),
                "error": None,
            }

        try:
            filenames = _get_cached_remote_playlists(remote, force_refresh=refresh)
        except RcloneError as err:
            if disk_cache and disk_cache.get("playlists"):
                return {
                    "remote": f"{remote}/Playlists",
                    "playlists": disk_cache["playlists"],
                    "from_cache": True,
                    "stale": True,
                    "updated_at": disk_cache.get("updated_at"),
                    "error": err.message,
                }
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
            save_playlists_summary_disk_cache(remote, [], PLAYLISTS_SUMMARY_CACHE_FILE)
            return {
                "remote": f"{remote}/Playlists",
                "playlists": [],
                "from_cache": False,
                "stale": False,
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "error": None,
            }

        workers = min(6, len(filenames))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            summaries = list(pool.map(_summarize_one, filenames))
        save_playlists_summary_disk_cache(remote, summaries, PLAYLISTS_SUMMARY_CACHE_FILE)
        return {
            "remote": f"{remote}/Playlists",
            "playlists": summaries,
            "from_cache": False,
            "stale": False,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "error": None,
        }

    @app.post("/api/playlists/remote/{filename:path}/add-track")
    def api_add_track_to_remote_playlist(filename: str, req: PlaylistAddTrackRequest):
        clean_path = normalize_rel_track_path(req.path)
        if not clean_path:
            raise HTTPException(status_code=400, detail="Caminho da faixa obrigatorio.")

        if _is_favorites_playlist_name(filename):
            tracks = load_favorites_store(FAVORITES_FILE)
            key = normalize_track_key(clean_path)
            if any(normalize_track_key(t["path"]) == key for t in tracks):
                return {
                    "ok": True,
                    "added": False,
                    "already_exists": True,
                    "filename": FAVORITES_PLAYLIST_FILENAME,
                    "total_tracks": len(tracks),
                }
            tracks.insert(0, parse_playlist_track_item(clean_path))
            saved = save_favorites_store(tracks, FAVORITES_FILE)
            sync_favorites_m3u8_to_drive(saved, background=True)
            return {
                "ok": True,
                "added": True,
                "already_exists": False,
                "filename": FAVORITES_PLAYLIST_FILENAME,
                "total_tracks": len(saved),
            }

        config = load_config()
        remote = load_remote(config)
        try:
            raw_content = _get_cached_remote_playlist_content(remote, filename, force_refresh=False)
            parsed = parse_existing_playlist(raw_content, [])
        except RcloneError as err:
            raise HTTPException(status_code=502, detail=err.message)

        new_key = normalize_track_key(clean_path)
        if new_key in parsed["existing_track_keys"]:
            return {
                "ok": True,
                "added": False,
                "already_exists": True,
                "filename": filename,
                "total_tracks": len(parsed["existing_track_lines"]),
            }

        new_line = to_musicolet_rel_path(clean_path)
        all_lines = list(parsed["existing_track_lines"]) + [new_line]
        artists_set = set(parsed["matched_artists"]) | set(parsed["extra_artists"])
        art = extract_artist_from_track_line(new_line)
        if art:
            artists_set.add(art)
        all_artists = sorted(artists_set, key=sort_key_alpha)

        target_filename = filename
        if filename.lower().endswith(".m3u") and not filename.lower().endswith(".m3u8"):
            target_filename = sanitize_playlist_filename(filename, force_m3u8=True)

        updated_content = build_m3u8_content(
            all_artists,
            [new_line],
            preserved_body_lines=parsed["preserved_body_lines"],
            existing_track_keys=parsed["existing_track_keys"],
        )
        try:
            write_and_upload_playlist(
                filename=target_filename,
                content=updated_content,
                remote=remote,
                config=config,
                save_local=False,
            )
            _update_cached_playlist_after_write(remote, filename, target_filename, updated_content)
        except RcloneError as err:
            raise HTTPException(status_code=502, detail=err.message)

        return {
            "ok": True,
            "added": True,
            "already_exists": False,
            "filename": target_filename,
            "total_tracks": len(all_lines),
        }

    @app.get("/api/playlists/remote/{filename:path}")
    def api_read_remote_playlist(filename: str, refresh: bool = Query(default=False)):
        remote = load_remote()
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        catalog_artists = (cache or {}).get("artists") or []

        if _is_favorites_playlist_name(filename):
            fav_tracks = load_favorites_store(FAVORITES_FILE)
            raw_content, _ = _build_favorites_m3u8(fav_tracks)
            parsed = parse_existing_playlist(raw_content, catalog_artists)
            genre_cache = gl.load_genre_cache(gl.GENRE_CACHE_FILE)
            counts = (cache or {}).get("counts") or {}
            missing_enriched = [
                {
                    "name": art,
                    "track_count": int(counts.get(art, 0)),
                    "genres": gl.get_cached_entry(art, genre_cache).get("genres") or [],
                    "country": gl.get_cached_entry(art, genre_cache).get("country") or "",
                    "nacional": gl.get_cached_entry(art, genre_cache).get("nacional"),
                }
                for art in parsed["missing_artists"]
            ]
            return {
                "filename": FAVORITES_PLAYLIST_FILENAME,
                "display_name": "Músicas Curtidas",
                "is_favorites": True,
                "existing_track_count": len(fav_tracks),
                "tracks": fav_tracks,
                "mosaic_covers": build_playlist_mosaic_covers(fav_tracks, limit=4),
                "matched_artists": parsed["matched_artists"],
                "extra_artists": parsed["extra_artists"],
                "missing_artists": missing_enriched,
                "cola": format_artists_cola(parsed["matched_artists"] + parsed["extra_artists"]),
            }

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
        track_items = [parse_playlist_track_item(line) for line in normalized_lines]
        is_fav_pl = _is_favorites_playlist_name(target_filename)
        if is_fav_pl:
            save_favorites_store(track_items, FAVORITES_FILE)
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
            if is_fav_pl:
                _update_cached_playlist_after_write(remote, filename, target_filename, content)
                saved = {
                    "filename": target_filename,
                    "remote_path": f"{remote}/Playlists/{target_filename}",
                    "local_path": str(FAVORITES_FILE),
                    "synced_drive": False,
                    "sync_warning": err.message,
                }
            else:
                raise HTTPException(status_code=502, detail=err.message)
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

    # --- Smart Playlist Builder ---

    @app.post("/api/playlists/smart-preview")
    def api_smart_playlist_preview(req: SmartPlaylistPreviewRequest):
        q = req.query.strip()
        if not q:
            raise HTTPException(status_code=400, detail="Descreva a playlist (ex: 'rock anos 70', 'punk 90', 'mpb calmo').")
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        if not cache:
            raise HTTPException(status_code=400, detail="Catálogo local ainda não sincronizado. Atualize na aba Catálogo & Drive.")
        genre_cache = gl.load_genre_cache(gl.GENRE_CACHE_FILE)
        return build_smart_playlist_preview(
            q,
            cache,
            genre_cache,
            limit=req.limit,
            use_external=bool(req.use_external),
        )

    @app.post("/api/playlists/smart-download-track")
    def api_smart_playlist_download_track(req: SmartPlaylistDownloadTrackRequest):
        clean_artist = req.artist.strip()
        clean_title = req.title.strip()
        search_q = (req.query or f"{clean_artist} - {clean_title}").strip()
        if not search_q:
            raise HTTPException(status_code=400, detail="Informe artista e titulo da faixa para baixar.")
        config = load_config()

        def _task(log_cb):
            res = download_and_upload(
                query=search_q,
                config=config,
                mode="track",
                engine="yt-dlp",
                log_cb=log_cb,
            )
            files = [normalize_rel_track_path(p) for p in (res.get("files") or []) if p]
            if not files:
                raise RuntimeError("Nenhuma faixa foi enviada ao Google Drive.")

            # Atualiza catalogo local imediatamente para tocar e entrar na playlist sem re-escanear tudo
            cache = load_catalog_cache(CATALOG_CACHE_FILE)
            if cache is not None:
                tmap = cache.setdefault("tracks_by_artist", {})
                counts = cache.setdefault("counts", {})
                artists_list = list(cache.get("artists") or [])
                for rel in files:
                    art_name = rel.split("/", 1)[0].strip() if "/" in rel else clean_artist
                    if not art_name:
                        continue
                    bucket = list(tmap.get(art_name) or [])
                    if rel not in bucket:
                        bucket.append(rel)
                        bucket.sort(key=lambda s: s.casefold())
                        tmap[art_name] = bucket
                        counts[art_name] = len(bucket)
                    if art_name not in artists_list:
                        artists_list.append(art_name)
                artists_list.sort(key=sort_key_alpha)
                cache["artists"] = artists_list
                cache["total_artists"] = len(artists_list)
                cache["total_tracks"] = sum(len(v) for v in tmap.values())
                save_catalog_cache(cache, CATALOG_CACHE_FILE)

            first_track = parse_playlist_track_item(files[0])
            first_track["in_drive"] = True
            first_track["matched_by"] = "downloaded"
            return {
                "ok": True,
                "files": files,
                "track": first_track,
            }

        job_id = job_manager.start_job("smart_download_track", _task)
        return {"job_id": job_id}

    @app.post("/api/playlists/smart-save")
    def api_smart_playlist_save(req: SmartPlaylistSaveRequest):
        if not req.name.strip():
            raise HTTPException(status_code=400, detail="Informe o nome da playlist.")
        if not req.tracks:
            raise HTTPException(status_code=400, detail="Adicione ao menos uma faixa antes de salvar.")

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

        if not normalized_lines:
            raise HTTPException(status_code=400, detail="Nenhuma faixa válida para salvar na playlist.")

        all_artists = sorted(artists_set, key=sort_key_alpha)
        filename = sanitize_playlist_filename(req.name, force_m3u8=True)
        content = build_m3u8_content(all_artists, normalized_lines)
        try:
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

        track_items = [parse_playlist_track_item(line) for line in normalized_lines]
        # Atualiza cache em disco de resumo para ja aparecer na Home
        disk_cache = load_playlists_summary_disk_cache(PLAYLISTS_SUMMARY_CACHE_FILE)
        summaries = list((disk_cache or {}).get("playlists") or [])
        display = re.sub(r"\.m3u8?$", "", filename, flags=re.IGNORECASE).strip() or filename
        new_summary = {
            "filename": filename,
            "display_name": display,
            "track_count": len(track_items),
            "mosaic_covers": build_playlist_mosaic_covers(track_items, limit=4),
        }
        summaries = [s for s in summaries if str(s.get("filename", "")).lower() != filename.lower()]
        summaries.append(new_summary)
        summaries.sort(key=lambda s: str(s.get("display_name", "")).casefold())
        save_playlists_summary_disk_cache(remote, summaries, PLAYLISTS_SUMMARY_CACHE_FILE)

        return {
            **saved,
            "display_name": display,
            "total_tracks": len(track_items),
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

    @app.get("/api/maintenance/loose-tracks/artists")
    def api_loose_tracks_artists():
        items = list_artists_with_loose_tracks(CATALOG_CACHE_FILE)
        return {
            "total_artists": len(items),
            "total_loose": sum(it["loose_count"] for it in items),
            "artists": items,
        }

    @app.post("/api/maintenance/loose-tracks/scan")
    def api_scan_loose_tracks(req: LooseTracksScanRequest):
        config = load_config()
        remote = load_remote(config)

        def _task(log_cb):
            return scan_loose_tracks_for_organization(
                remote=remote,
                artist=req.artist,
                all_with_loose=req.all_with_loose,
                read_tags=req.read_tags,
                audio_cache_dir=AUDIO_CACHE_DIR,
                catalog_cache_path=CATALOG_CACHE_FILE,
                log_cb=log_cb,
            )

        job_id = job_manager.start_job("scan_loose_tracks", _task)
        return {"job_id": job_id}

    @app.post("/api/maintenance/loose-tracks/apply")
    def api_apply_loose_tracks(req: LooseTracksApplyRequest):
        if not req.items:
            raise HTTPException(status_code=400, detail="Selecione ao menos uma faixa para organizar.")
        config = load_config()
        remote = load_remote(config)

        def _task(log_cb):
            res = apply_loose_tracks_organization(
                remote=remote,
                items=[it.model_dump() for it in req.items],
                config=config,
                audio_cache_dir=AUDIO_CACHE_DIR,
                catalog_cache_path=CATALOG_CACHE_FILE,
                covers_cache_dir=COVERS_CACHE_DIR,
                log_cb=log_cb,
            )
            for mv in res.get("moved") or []:
                with _STREAM_SIZE_LOCK:
                    _STREAM_SIZE_CACHE.pop(f"{remote}/{mv['old_path']}", None)
                    _STREAM_SIZE_CACHE.pop(f"{remote}/{mv['new_path']}", None)
                _update_favorites_on_track_change(
                    mv["old_path"],
                    {
                        "path": mv["new_path"],
                        "m3u_line": to_musicolet_rel_path(mv["new_path"]),
                        "title": mv["title"],
                        "artist": mv["artist"],
                        "album": mv["album"],
                        "filename": Path(mv["new_path"]).name,
                    },
                    fav_path=FAVORITES_FILE,
                )
            return res

        job_id = job_manager.start_job("apply_loose_tracks", _task)
        return {"job_id": job_id}

    # --- Armazenamento & Cache Local ---

    @app.get("/api/storage/summary")
    def api_storage_summary():
        return _build_storage_summary()

    @app.post("/api/storage/settings")
    def api_storage_settings(req: StorageSettingsRequest):
        mb = max(MIN_AUDIO_CACHE_MB, min(MAX_AUDIO_CACHE_MB, int(req.audio_cache_max_mb)))
        save_ui_state_store({"audio_cache_max_mb": mb}, UI_STATE_FILE)
        evicted = enforce_lru_limit(
            cache_dir=AUDIO_CACHE_DIR,
            max_bytes=mb * 1024 * 1024,
        )
        return {
            "ok": True,
            "audio_cache_max_mb": mb,
            "evicted_count": int(evicted.get("evicted_count", 0)),
            "evicted_bytes": int(evicted.get("evicted_bytes", 0)),
            "summary": _build_storage_summary(),
        }

    @app.post("/api/storage/clear")
    def api_storage_clear(req: StorageClearRequest):
        target = str(req.target or "").strip().lower()
        removed = 0
        freed = 0

        if target == "audio":
            res = clear_audio_cache(AUDIO_CACHE_DIR, keep_fraction=0.0)
            removed, freed = res["removed_count"], res["freed_bytes"]
        elif target == "audio_old":
            res = clear_audio_cache(AUDIO_CACHE_DIR, keep_fraction=0.5)
            removed, freed = res["removed_count"], res["freed_bytes"]
        elif target == "covers":
            removed, freed = _clear_directory_files(COVERS_CACHE_DIR)
        elif target == "lyrics":
            removed, freed = _clear_directory_files(LYRICS_CACHE_DIR)
        elif target == "drive_cache":
            for fp in (DRIVE_CACHE_FILE, ALBUM_YEARS_CACHE_FILE):
                try:
                    if fp.is_file():
                        freed += int(fp.stat().st_size)
                        fp.unlink()
                        removed += 1
                except OSError:
                    pass
            invalidate_drive_read_caches()
        elif target == "all_caches":
            r_aud = clear_audio_cache(AUDIO_CACHE_DIR, keep_fraction=0.0)
            r_cov, f_cov = _clear_directory_files(COVERS_CACHE_DIR)
            r_lyr, f_lyr = _clear_directory_files(LYRICS_CACHE_DIR)
            removed = r_aud["removed_count"] + r_cov + r_lyr
            freed = r_aud["freed_bytes"] + f_cov + f_lyr
            for fp in (DRIVE_CACHE_FILE, ALBUM_YEARS_CACHE_FILE):
                try:
                    if fp.is_file():
                        freed += int(fp.stat().st_size)
                        fp.unlink()
                        removed += 1
                except OSError:
                    pass
            invalidate_drive_read_caches()
        else:
            raise HTTPException(status_code=400, detail=f"Alvo de limpeza invalido: '{target}'.")

        return {
            "ok": True,
            "target": target,
            "removed_count": removed,
            "freed_bytes": freed,
            "summary": _build_storage_summary(),
        }

    @app.post("/api/storage/audio-file/delete")
    def api_storage_delete_audio_file(req: StorageDeleteAudioFileRequest):
        freed = delete_cached_audio_filename(req.filename, cache_dir=AUDIO_CACHE_DIR)
        if freed <= 0:
            raise HTTPException(status_code=404, detail="Arquivo de cache nao encontrado.")
        return {
            "ok": True,
            "freed_bytes": freed,
            "summary": _build_storage_summary(),
        }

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
