import importlib.util
import os
import shutil
import socket
import threading
import time
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import genre_lookup as gl
from core.catalog import (
    BASE_DIR,
    BUNDLE_DIR,
    CATALOG_CACHE_FILE,
    RcloneError,
    build_artist_album_tree,
    fetch_tracks_for_artists,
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
from core.downloader import (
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
    filter_artist_tracks,
    format_artists_cola,
    list_remote_playlists,
    match_artists_by_names,
    normalize_track_key,
    parse_existing_playlist,
    parse_year_range_strict,
    read_remote_playlist,
    sanitize_playlist_filename,
    write_and_upload_playlist,
)

WEB_DIR = BUNDLE_DIR / "web" if (BUNDLE_DIR / "web").is_dir() else BASE_DIR / "web"
ASSETS_DIR = BUNDLE_DIR / "assets" if (BUNDLE_DIR / "assets").is_dir() else BASE_DIR / "assets"
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8000

job_manager = JobManager()
_shutdown_callback: Callable[[], None] | None = None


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
            return {
                "updated_at": data["updated_at"],
                "total_artists": data["total_artists"],
                "total_tracks": data["total_tracks"],
            }

        job_id = job_manager.start_job("catalog_refresh", _task)
        return {"job_id": job_id}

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
            return replace_track_on_drive(
                rel_path=req.rel_path,
                remote=remote,
                config=config,
                source_mode=req.source_mode,
                spotify_url=req.spotify_url,
                youtube_url=req.youtube_url,
                log_cb=log_cb,
            )

        job_id = job_manager.start_job("replace_track", _task)
        return {"job_id": job_id}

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
        except RcloneError as err:
            raise HTTPException(status_code=502, detail=err.message)

        return {
            **saved,
            "total_tracks": len(faixas_rel),
            "artists": selected,
            "cola": format_artists_cola(selected),
        }

    @app.get("/api/playlists/remote")
    def api_list_remote_playlists():
        remote = load_remote()
        try:
            playlists = list_remote_playlists(remote)
        except RcloneError as err:
            raise HTTPException(status_code=502, detail=err.message)
        return {"remote": f"{remote}/Playlists", "playlists": playlists}

    @app.get("/api/playlists/remote/{filename:path}")
    def api_read_remote_playlist(filename: str):
        remote = load_remote()
        cache = load_catalog_cache(CATALOG_CACHE_FILE)
        catalog_artists = (cache or {}).get("artists") or []

        try:
            raw_content = read_remote_playlist(remote, filename)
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

        return {
            "filename": filename,
            "existing_track_count": len(parsed["existing_track_lines"]),
            "matched_artists": parsed["matched_artists"],
            "extra_artists": parsed["extra_artists"],
            "missing_artists": missing_enriched,
            "cola": format_artists_cola(parsed["matched_artists"] + parsed["extra_artists"]),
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
            raw_content = read_remote_playlist(remote, filename)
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
            return merge_artist_folders(
                remote=remote,
                origins=req.origins,
                destination=req.destination,
                config=config,
                log_cb=log_cb,
            )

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
