import importlib.util
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Callable

from mutagen import File as MutagenFile
from mutagen.id3 import APIC, ID3, ID3NoHeaderError
from mutagen.mp4 import MP4, MP4Cover

from core.catalog import (
    AUDIO_EXTENSIONS,
    BASE_DIR,
    SUBPROCESS_NO_WINDOW_FLAGS,
    load_remote,
    record_last_download,
    sort_key_alpha,
)

YOUTUBE_HOST_RE = re.compile(r"https?://(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)/", re.IGNORECASE)
SPOTIFY_HOST_RE = re.compile(r"https?://(?:open\.)?spotify\.com/", re.IGNORECASE)
WIN_SILENT_HOOK_DIR = Path(__file__).resolve().parent / "_win_silent"


def _build_silent_env(base_env: dict | None = None) -> dict:
    env = dict(base_env if base_env is not None else os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if sys.platform == "win32" and WIN_SILENT_HOOK_DIR.is_dir():
        hook_str = str(WIN_SILENT_HOOK_DIR)
        existing = env.get("PYTHONPATH", "")
        parts = [p for p in existing.split(os.pathsep) if p] if existing else []
        if hook_str not in parts:
            parts.insert(0, hook_str)
        env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def _build_silent_startupinfo():
    if sys.platform != "win32":
        return None
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    return si


def _handle_remove_readonly(func, path, exc_info):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def safe_rmtree(path: Path) -> None:
    if not path.exists():
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_handle_remove_readonly)
    else:
        shutil.rmtree(path, onerror=_handle_remove_readonly)


def resolve_temp_dir(config: dict) -> Path:
    raw_temp = config.get("temp_dir")
    if not raw_temp:
        return Path(tempfile.gettempdir()) / "music-fetcher-downloads"
    expanded = os.path.expandvars(str(raw_temp))
    return Path(expanded).expanduser()


def resolve_spotdl_command() -> list[str] | None:
    venv_win = BASE_DIR / ".venv" / "Scripts" / "spotdl.exe"
    venv_unix = BASE_DIR / ".venv" / "bin" / "spotdl"
    if venv_win.is_file():
        return [str(venv_win)]
    if venv_unix.is_file():
        return [str(venv_unix)]

    spotdl_path = shutil.which("spotdl")
    if spotdl_path:
        return [spotdl_path]

    if not getattr(sys, "frozen", False):
        exe_name = "spotdl.exe" if os.name == "nt" else "spotdl"
        venv_spotdl = Path(sys.executable).parent / exe_name
        if venv_spotdl.is_file():
            return [str(venv_spotdl)]

        if importlib.util.find_spec("spotdl") is not None:
            return [sys.executable, "-m", "spotdl"]

    return None


def resolve_ytdlp_command() -> str:
    ytdlp_win = BASE_DIR / ".venv" / "Scripts" / "yt-dlp.exe"
    ytdlp_unix = BASE_DIR / ".venv" / "bin" / "yt-dlp"
    if ytdlp_win.exists():
        return str(ytdlp_win)
    if ytdlp_unix.exists():
        return str(ytdlp_unix)
    found = shutil.which("yt-dlp")
    return found or "yt-dlp"


def build_spotdl_quality_and_auth_args(config: dict) -> list[str]:
    audio_format = config.get("audio_format", "m4a")
    audio_bitrate = config.get("audio_bitrate", "256k")
    providers = config.get("audio_providers") or ["youtube-music", "youtube"]
    only_verified = config.get("only_verified_results", True)

    args = [
        "--audio",
        *providers,
        "--format",
        audio_format,
        "--bitrate",
        audio_bitrate,
    ]
    if only_verified:
        args.append("--only-verified-results")

    client_id = (
        config.get("spotify_client_id")
        or os.environ.get("SPOTIPY_CLIENT_ID")
        or os.environ.get("SPOTIFY_CLIENT_ID")
    )
    client_secret = (
        config.get("spotify_client_secret")
        or os.environ.get("SPOTIPY_CLIENT_SECRET")
        or os.environ.get("SPOTIFY_CLIENT_SECRET")
    )
    if client_id and client_secret:
        args.extend(["--client-id", str(client_id), "--client-secret", str(client_secret)])

    return args


def run_streaming_subprocess(
    cmd: list[str],
    env: dict | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> int:
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_build_silent_env(env),
        bufsize=1,
        creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
        startupinfo=_build_silent_startupinfo(),
    )
    assert proc.stdout is not None
    for raw_line in proc.stdout:
        line = raw_line.strip()
        if line and log_cb:
            log_cb(line)
    proc.wait()
    return proc.returncode


def extrair_metadados_originais(caminho_local: Path, caminho_relativo: str) -> dict:
    partes = [p for p in caminho_relativo.replace("\\", "/").split("/") if p]
    artista_path = partes[0] if len(partes) >= 1 else ""
    album_raw = partes[1] if len(partes) >= 3 else ""
    m_ano_pasta = re.match(r"^((?:19|20)\d{2})\s*-\s*(.+)$", album_raw)
    ano_path = m_ano_pasta.group(1) if m_ano_pasta else ""
    album_path = m_ano_pasta.group(2).strip() if m_ano_pasta else album_raw

    stem = Path(partes[-1]).stem if partes else caminho_local.stem
    m_faixa = re.match(r"^(\d{1,3})\s*[-._)]\s*(.+)$", stem)
    faixa_path = int(m_faixa.group(1)) if m_faixa else None
    titulo_path = m_faixa.group(2).strip() if m_faixa else stem

    meta = {
        "artist": artista_path,
        "album": album_path,
        "year": ano_path,
        "track": faixa_path,
        "title": titulo_path,
        "cover_bytes": None,
        "cover_is_png": False,
    }

    if not caminho_local.is_file():
        return meta

    try:
        audio_easy = MutagenFile(caminho_local, easy=True)
        if audio_easy:
            meta["artist"] = (audio_easy.get("artist") or [meta["artist"]])[0].strip() or meta["artist"]
            meta["album"] = (audio_easy.get("album") or [meta["album"]])[0].strip() or meta["album"]
            meta["title"] = (audio_easy.get("title") or [meta["title"]])[0].strip() or meta["title"]
            data = (audio_easy.get("date") or audio_easy.get("originaldate") or [meta["year"]])[0]
            m_ano = re.search(r"(19|20)\d{2}", str(data))
            if m_ano:
                meta["year"] = m_ano.group(0)
            tr_raw = (audio_easy.get("tracknumber") or [""])[0]
            m_tr = re.search(r"\d+", str(tr_raw))
            if m_tr:
                meta["track"] = int(m_tr.group(0))
    except Exception:
        pass

    try:
        ext = caminho_local.suffix.lower()
        if ext == ".m4a":
            m4a = MP4(caminho_local)
            covr = m4a.tags.get("covr") if m4a.tags else None
            if covr:
                capa = covr[0]
                meta["cover_bytes"] = bytes(capa)
                meta["cover_is_png"] = getattr(capa, "imageformat", None) == MP4Cover.FORMAT_PNG
        elif ext == ".mp3":
            id3 = ID3(caminho_local)
            apics = id3.getall("APIC")
            if apics:
                meta["cover_bytes"] = bytes(apics[0].data)
                meta["cover_is_png"] = "png" in (apics[0].mime or "").lower()
    except Exception:
        pass

    return meta


def aplicar_metadados_fallback(caminho_novo: Path, meta_orig: dict) -> None:
    try:
        audio_easy = MutagenFile(caminho_novo, easy=True)
        if audio_easy is not None:
            if not audio_easy.get("artist") and meta_orig.get("artist"):
                audio_easy["artist"] = [meta_orig["artist"]]
            if not audio_easy.get("album") and meta_orig.get("album"):
                audio_easy["album"] = [meta_orig["album"]]
            if not audio_easy.get("title") and meta_orig.get("title"):
                audio_easy["title"] = [meta_orig["title"]]
            if not audio_easy.get("tracknumber") and meta_orig.get("track"):
                audio_easy["tracknumber"] = [str(meta_orig["track"])]
            if not audio_easy.get("date") and meta_orig.get("year"):
                audio_easy["date"] = [str(meta_orig["year"])]
            audio_easy.save()
    except Exception:
        pass

    if not meta_orig.get("cover_bytes"):
        return

    try:
        ext = caminho_novo.suffix.lower()
        if ext == ".m4a":
            m4a = MP4(caminho_novo)
            if not (m4a.tags and m4a.tags.get("covr")):
                fmt = MP4Cover.FORMAT_PNG if meta_orig.get("cover_is_png") else MP4Cover.FORMAT_JPEG
                m4a["covr"] = [MP4Cover(meta_orig["cover_bytes"], imageformat=fmt)]
                m4a.save()
        elif ext == ".mp3":
            try:
                tags = ID3(caminho_novo)
            except ID3NoHeaderError:
                tags = ID3()
            if not tags.getall("APIC"):
                tags.add(
                    APIC(
                        encoding=3,
                        mime="image/png" if meta_orig.get("cover_is_png") else "image/jpeg",
                        type=3,
                        desc="Cover",
                        data=meta_orig["cover_bytes"],
                    )
                )
                tags.save(caminho_novo, v2_version=3)
    except Exception:
        pass


def download_and_upload(
    query: str,
    config: dict,
    mode: str = "auto",
    engine: str = "auto",
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    """
    Baixa músicas/álbuns/playlists do Spotify ou YouTube/YouTube Music e envia ao Drive.
    mode: 'auto' | 'track' | 'album' | 'playlist'
    engine: 'auto' | 'spotdl' | 'yt-dlp'
    """
    raw_query = query.strip()
    if not raw_query:
        raise ValueError("Informe um link ou termo de busca.")

    is_youtube = bool(YOUTUBE_HOST_RE.match(raw_query))
    is_spotify = bool(SPOTIFY_HOST_RE.match(raw_query))

    use_ytdlp = (engine == "yt-dlp") or (engine == "auto" and is_youtube)

    formatted_query = raw_query
    if not use_ytdlp and not (is_spotify or is_youtube or raw_query.startswith(("album:", "playlist:", "artist:"))):
        if mode == "album":
            formatted_query = f"album:{raw_query}"
        elif mode == "playlist":
            formatted_query = f"playlist:{raw_query}"

    base_temp = resolve_temp_dir(config)
    run_dir = base_temp / f"job_{uuid.uuid4().hex[:8]}"
    safe_rmtree(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)

    audio_format = config.get("audio_format", "m4a")
    audio_bitrate = str(config.get("audio_bitrate", "256k")).upper()
    download_threads = str(config.get("download_threads", 4))
    subprocess_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}

    try:
        if use_ytdlp:
            ytdlp_exe = resolve_ytdlp_command()
            if log_cb:
                log_cb(f"[1/3] Baixando via yt-dlp ({audio_format} / {audio_bitrate}): {raw_query}")
            tpl = str(run_dir / "%(artist,uploader)s/%(album,playlist_title|Singles)s/%(title)s.%(ext)s")
            cmd = [
                ytdlp_exe,
                "-x",
                "--audio-format",
                audio_format,
                "--audio-quality",
                audio_bitrate if audio_bitrate.endswith("K") else "256K",
                "--add-metadata",
                "--embed-thumbnail",
                "--no-overwrites",
                "-o",
                tpl,
                raw_query,
            ]
            rc = run_streaming_subprocess(cmd, env=subprocess_env, log_cb=log_cb)
        else:
            spotdl_cmd = resolve_spotdl_command()
            if not spotdl_cmd:
                raise RuntimeError("Dependencia 'spotdl' nao encontrada no ambiente.")
            output_pattern = str(run_dir / config.get("output_template", "{artist}/{year} - {album}/{track-number} - {title}.{output-ext}"))
            if log_cb:
                log_cb(f"[1/3] Buscando e baixando via spotdl: {formatted_query}")
            cmd = [
                *spotdl_cmd,
                "download",
                formatted_query,
                "--output",
                output_pattern,
                *build_spotdl_quality_and_auth_args(config),
                "--threads",
                download_threads,
            ]
            rc = run_streaming_subprocess(cmd, env=subprocess_env, log_cb=log_cb)

        if rc != 0 and log_cb:
            log_cb(f"[AVISO] Processo de download finalizou com codigo {rc}.")

        downloaded_files = [
            f for f in run_dir.rglob("*") if f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS
        ]
        if not downloaded_files:
            raise RuntimeError("Nenhuma faixa foi baixada. Verifique o link ou termo pesquisado.")

        rel_list = [str(f.relative_to(run_dir)).replace("\\", "/") for f in sorted(downloaded_files)]
        if log_cb:
            log_cb(f"[2/3] {len(rel_list)} faixa(s) pronta(s):")
            for item in rel_list:
                log_cb(f"  -> {item}")

        remote = load_remote(config)
        if log_cb:
            log_cb(f"[3/3] Enviando para o Google Drive ({remote})...")

        rclone_cmd = [
            "rclone",
            "move",
            str(run_dir),
            remote,
            "--delete-empty-src-dirs",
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
            "--stats-one-line",
            "--stats",
            "2s",
        ]
        up_rc = run_streaming_subprocess(rclone_cmd, env=subprocess_env, log_cb=log_cb)
        if up_rc != 0:
            raise RuntimeError(f"Falha ao enviar para o Google Drive via rclone (codigo {up_rc}).")

        safe_rmtree(run_dir)
        downloaded_artists = sorted(
            {item.split("/", 1)[0] for item in rel_list if "/" in item},
            key=sort_key_alpha,
        )
        try:
            record_last_download(downloaded_artists, rel_list, query=raw_query)
        except Exception:
            pass
        if log_cb:
            log_cb("[SUCESSO] Musicas enviadas para o Google Drive com sucesso!")
        return {
            "ok": True,
            "files": rel_list,
            "artists": downloaded_artists,
            "count": len(rel_list),
            "remote": remote,
        }
    except Exception:
        # Mantém run_dir apenas se falhar no upload; limpa se falhar antes
        if not any(run_dir.rglob("*")):
            safe_rmtree(run_dir)
        raise


def replace_track_on_drive(
    rel_path: str,
    remote: str,
    config: dict,
    source_mode: str = "auto",
    spotify_url: str = "",
    youtube_url: str = "",
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    """
    Substitui uma faixa específica no Google Drive mantendo caminho original e preservando metadados/capa.
    source_mode: 'auto' | 'spotify' | 'youtube'
    """
    clean_rel = rel_path.strip().replace("\\", "/").lstrip("/")
    if not clean_rel:
        raise ValueError("Caminho relativo da faixa nao informado.")

    ext_original = Path(clean_rel).suffix.lower() or ".m4a"
    formato_alvo = ext_original.lstrip(".") if ext_original in {".m4a", ".mp3", ".flac", ".opus"} else "m4a"

    tmp_dir = BASE_DIR / f".tmp_replace_{uuid.uuid4().hex[:8]}"
    dir_orig = tmp_dir / "original"
    dir_novo = tmp_dir / "novo"
    dir_orig.mkdir(parents=True, exist_ok=True)
    dir_novo.mkdir(parents=True, exist_ok=True)

    subprocess_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    cfg_replace = {**config, "audio_format": formato_alvo, "audio_bitrate": "256k"}
    output_tpl = str(dir_novo / "{title}.{output-ext}")

    try:
        arq_orig_local = dir_orig / Path(clean_rel).name
        if log_cb:
            log_cb(f"[1/4] Lendo metadados atuais de '{clean_rel}'...")
        subprocess.run(
            ["rclone", "copyto", f"{remote}/{clean_rel}", str(arq_orig_local)],
            capture_output=True,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
        )
        meta_orig = extrair_metadados_originais(arq_orig_local, clean_rel)
        if log_cb:
            log_cb(
                f"  Artista: {meta_orig['artist']} | Album: {meta_orig['album']} | "
                f"Faixa: {meta_orig['track'] or '?'} - {meta_orig['title']}"
            )

        if source_mode == "auto":
            spotdl_cmd = resolve_spotdl_command()
            if not spotdl_cmd:
                raise RuntimeError("Dependencia 'spotdl' nao encontrada.")
            query = f"{meta_orig['artist']} - {meta_orig['title']}".strip(" -")
            if log_cb:
                log_cb(f"[2/4] Buscando versao oficial via spotdl: '{query}'...")
            cmd = [
                *spotdl_cmd,
                "download",
                query,
                "--output",
                output_tpl,
                *build_spotdl_quality_and_auth_args(cfg_replace),
            ]
            run_streaming_subprocess(cmd, env=subprocess_env, log_cb=log_cb)

        elif source_mode == "spotify":
            url_sp = spotify_url.strip()
            if not url_sp:
                raise ValueError("Informe o link do Spotify da faixa.")
            spotdl_cmd = resolve_spotdl_command()
            if not spotdl_cmd:
                raise RuntimeError("Dependencia 'spotdl' nao encontrada.")
            if log_cb:
                log_cb(f"[2/4] Baixando faixa do Spotify: {url_sp}")
            cmd = [
                *spotdl_cmd,
                "download",
                url_sp,
                "--output",
                output_tpl,
                *build_spotdl_quality_and_auth_args(cfg_replace),
            ]
            run_streaming_subprocess(cmd, env=subprocess_env, log_cb=log_cb)

        elif source_mode == "youtube":
            url_yt = youtube_url.strip()
            url_sp = spotify_url.strip()
            if not url_yt:
                raise ValueError("Informe a URL do YouTube / YouTube Music.")
            if url_sp:
                spotdl_cmd = resolve_spotdl_command()
                if not spotdl_cmd:
                    raise RuntimeError("Dependencia 'spotdl' nao encontrada.")
                if log_cb:
                    log_cb(f"[2/4] Baixando audio do YouTube com metadados do Spotify...")
                cmd = [
                    *spotdl_cmd,
                    "download",
                    f"{url_yt}|{url_sp}",
                    "--output",
                    output_tpl,
                    *build_spotdl_quality_and_auth_args(cfg_replace),
                ]
            else:
                ytdlp_exe = resolve_ytdlp_command()
                if log_cb:
                    log_cb(f"[2/4] Baixando audio via yt-dlp ({formato_alvo} / 256K): {url_yt}")
                cmd = [
                    ytdlp_exe,
                    "-x",
                    "--audio-format",
                    formato_alvo,
                    "--audio-quality",
                    "256K",
                    "-o",
                    str(dir_novo / "replace.%(ext)s"),
                    url_yt,
                ]
            run_streaming_subprocess(cmd, env=subprocess_env, log_cb=log_cb)
        else:
            raise ValueError(f"Modo de fonte invalido: {source_mode}")

        baixados = [
            f for f in dir_novo.rglob("*") if f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS
        ]
        if not baixados:
            raise RuntimeError("Nao foi possivel baixar o audio substituto.")

        novo_arquivo = baixados[0]
        if log_cb:
            log_cb("[3/4] Preservando tags internas e capa do album...")
        aplicar_metadados_fallback(novo_arquivo, meta_orig)

        if log_cb:
            log_cb(f"[4/4] Sobrescrevendo no Drive: {remote}/{clean_rel}...")
        up_rc = run_streaming_subprocess(
            ["rclone", "copyto", str(novo_arquivo), f"{remote}/{clean_rel}"],
            env=subprocess_env,
            log_cb=log_cb,
        )
        if up_rc != 0:
            raise RuntimeError("Falha ao enviar faixa substituta para o Google Drive.")

        if log_cb:
            log_cb(f"[SUCESSO] Faixa '{clean_rel}' substituida mantendo caminho e tags!")
        return {
            "ok": True,
            "path": clean_rel,
            "artist": meta_orig["artist"],
            "title": meta_orig["title"],
        }
    finally:
        safe_rmtree(tmp_dir)
