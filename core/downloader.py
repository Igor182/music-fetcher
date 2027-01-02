import html as html_lib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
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
SPOTIFY_HOST_RE = re.compile(
    r"^(?:https?://(?:open\.|play\.)?spotify\.com/|spotify:(?:track|album|playlist|artist):)",
    re.IGNORECASE,
)
SPOTIFY_RESOURCE_RE = re.compile(
    r"(?:https?://(?:open\.|play\.)?spotify\.com/(?:intl-[a-z]{2}(?:-[a-z]{2})?/)?(?:embed/)?(track|album|playlist|artist)/([A-Za-z0-9]+))|(?:spotify:(track|album|playlist|artist):([A-Za-z0-9]+))",
    re.IGNORECASE,
)
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
NEXT_DATA_RE = re.compile(
    r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
META_TAG_RE = re.compile(r"<meta\s+([^>]+)>", re.IGNORECASE)
TITLE_TAG_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
WIN_SILENT_HOOK_DIR = Path(__file__).resolve().parent / "_win_silent"
SPOTIFY_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,pt-BR;q=0.8",
}


def clean_spotify_url(raw_url: str) -> str:
    """Remove parametros de rastreamento (?si=, &pt=, utm_*) e normaliza links do Spotify."""
    text = str(raw_url or "").strip()
    if not text:
        return text

    m = SPOTIFY_RESOURCE_RE.search(text)
    if m:
        kind = (m.group(1) or m.group(3) or "").lower()
        res_id = m.group(2) or m.group(4) or ""
        if kind and res_id:
            return f"https://open.spotify.com/{kind}/{res_id}"

    if SPOTIFY_HOST_RE.match(text):
        parsed = urllib.parse.urlsplit(text)
        clean_path = re.sub(r"^/intl-[a-z]{2}(?:-[a-z]{2})?/", "/", parsed.path, flags=re.IGNORECASE)
        return urllib.parse.urlunsplit((parsed.scheme or "https", parsed.netloc, clean_path, "", ""))

    return text


def parse_spotify_resource(url: str) -> tuple[str, str] | None:
    """Extrai (tipo, id) de uma URL/URI do Spotify (track, playlist, album ou artist)."""
    m = SPOTIFY_RESOURCE_RE.search(str(url or "").strip())
    if not m:
        return None
    kind = (m.group(1) or m.group(3) or "").lower()
    res_id = m.group(2) or m.group(4) or ""
    if kind and res_id:
        return (kind, res_id)
    return None


def _sanitize_path_segment(name: str, fallback: str = "Desconhecido") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", str(name or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(".")
    return cleaned or fallback


def _build_silent_env(base_env: dict | None = None) -> dict:
    env = dict(base_env if base_env is not None else os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["NO_COLOR"] = "1"
    env["TERM"] = "dumb"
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
    venv_py_win = BASE_DIR / ".venv" / "Scripts" / "python.exe"
    venv_spotdl_win = BASE_DIR / ".venv" / "Scripts" / "spotdl.exe"
    venv_py_unix = BASE_DIR / ".venv" / "bin" / "python"
    venv_spotdl_unix = BASE_DIR / ".venv" / "bin" / "spotdl"

    # Preferir 'python -m spotdl' dentro da venv para evitar problemas de launcher .exe e buffering
    if venv_py_win.is_file() and venv_spotdl_win.is_file():
        return [str(venv_py_win), "-m", "spotdl"]
    if venv_py_unix.is_file() and venv_spotdl_unix.is_file():
        return [str(venv_py_unix), "-m", "spotdl"]
    if venv_spotdl_win.is_file():
        return [str(venv_spotdl_win)]
    if venv_spotdl_unix.is_file():
        return [str(venv_spotdl_unix)]

    if not getattr(sys, "frozen", False):
        if importlib.util.find_spec("spotdl") is not None:
            return [sys.executable, "-m", "spotdl"]
        exe_name = "spotdl.exe" if os.name == "nt" else "spotdl"
        venv_spotdl = Path(sys.executable).parent / exe_name
        if venv_spotdl.is_file():
            return [str(venv_spotdl)]

    spotdl_path = shutil.which("spotdl")
    if spotdl_path:
        return [spotdl_path]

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


YTDLP_PREFERRED_AUDIO_FORMAT = "140/234/ba[ext=m4a]/bestaudio/best"
YTDLP_RETRY_AUDIO_FORMAT = "234/233/140/bestaudio/best"
YTDLP_JS_PRIMARY_EXTRACTOR_ARGS = "youtube:player_client=tv,web,default"
YTDLP_JS_RETRY_EXTRACTOR_ARGS = "youtube:player_client=tv_downgraded,web_embedded,default"
YTDLP_NOJS_RETRY_EXTRACTOR_ARGS = "youtube:player_client=default,android_vr,ios"


def resolve_ytdlp_argv() -> list[str]:
    """Retorna comando argv confiavel para yt-dlp (preferindo python -m yt_dlp na venv)."""
    venv_py_win = BASE_DIR / ".venv" / "Scripts" / "python.exe"
    ytdlp_win = BASE_DIR / ".venv" / "Scripts" / "yt-dlp.exe"
    venv_py_unix = BASE_DIR / ".venv" / "bin" / "python"
    ytdlp_unix = BASE_DIR / ".venv" / "bin" / "yt-dlp"

    if venv_py_win.is_file() and ytdlp_win.is_file():
        return [str(venv_py_win), "-m", "yt_dlp"]
    if venv_py_unix.is_file() and ytdlp_unix.is_file():
        return [str(venv_py_unix), "-m", "yt_dlp"]
    if not getattr(sys, "frozen", False) and importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]
    return [resolve_ytdlp_command()]


def detect_js_runtime() -> str | None:
    """Detecta runtime JS disponivel (node, deno, bun) para --js-runtimes do yt-dlp."""
    for name in ("node", "deno", "bun"):
        if shutil.which(name) is not None:
            return name
    home = Path.home()
    for candidate_name, candidate_path in (
        ("deno", home / ".spotdl" / "deno.exe"),
        ("deno", home / ".deno" / "bin" / "deno.exe"),
        ("node", Path("C:/Program Files/nodejs/node.exe")),
    ):
        if candidate_path.is_file():
            return f"{candidate_name}:{candidate_path}"
    return None


def has_node_runtime() -> bool:
    """Verifica se Node.js esta disponivel no PATH para o --js-runtimes do yt-dlp."""
    return shutil.which("node") is not None


def build_ytdlp_audio_cmd(
    target: str,
    output_template: str,
    audio_format: str = "m4a",
    audio_bitrate: str = "256K",
    format_selector: str = YTDLP_PREFERRED_AUDIO_FORMAT,
    extractor_args: str | None = None,
    rm_cache_dir: bool = False,
    add_metadata: bool = False,
    embed_thumbnail: bool = False,
    no_playlist: bool = True,
    no_overwrites: bool = True,
) -> list[str]:
    """Monta comando yt-dlp priorizando formato 140/234 m4a, clientes validos no yt-dlp 2026 e JS runtime se disponivel."""
    bitrate_arg = str(audio_bitrate or "256K").upper()
    if not bitrate_arg.endswith("K"):
        bitrate_arg = "256K"

    js_rt = detect_js_runtime()
    cmd = [
        *resolve_ytdlp_argv(),
        "-f",
        format_selector,
    ]
    if extractor_args:
        cmd.extend(["--extractor-args", extractor_args])
    if rm_cache_dir:
        cmd.append("--rm-cache-dir")
    if js_rt:
        cmd.extend(["--js-runtimes", js_rt])

    cmd.extend(
        [
            "-x",
            "--audio-format",
            audio_format,
            "--audio-quality",
            bitrate_arg,
        ]
    )
    if add_metadata:
        cmd.append("--add-metadata")
    if embed_thumbnail:
        cmd.append("--embed-thumbnail")
    if no_playlist:
        cmd.append("--no-playlist")
    if no_overwrites:
        cmd.append("--no-overwrites")

    cmd.extend(["-o", output_template, target])
    return cmd


def _is_http_403_output(lines: list[str]) -> bool:
    joined = "\n".join(lines).lower()
    return "403" in joined or "forbidden" in joined


def run_ytdlp_with_403_retry(
    target: str,
    output_template: str,
    work_dir: Path,
    audio_format: str = "m4a",
    audio_bitrate: str = "256K",
    add_metadata: bool = False,
    embed_thumbnail: bool = False,
    no_playlist: bool = True,
    no_overwrites: bool = True,
    env: dict | None = None,
    log_cb: Callable[[str], None] | None = None,
    captured_out: list[str] | None = None,
) -> tuple[int, list[Path]]:
    """
    Executa yt-dlp priorizando formato 140/234 m4a (evitando 251 com 403).
    - Com JS runtime (node/deno): usa player_client=tv,web,default -> retry tv_downgraded,web_embedded,default.
    - Sem JS runtime: usa cliente padrao funcional com formato 140 -> retry HLS 234/233 com --rm-cache-dir e clientes validos (default,android_vr,ios).
    """
    before = {
        p.resolve()
        for p in work_dir.rglob("*")
        if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS
    }

    has_js = detect_js_runtime() is not None
    primary_extractor = YTDLP_JS_PRIMARY_EXTRACTOR_ARGS if has_js else None
    retry_extractor = YTDLP_JS_RETRY_EXTRACTOR_ARGS if has_js else YTDLP_NOJS_RETRY_EXTRACTOR_ARGS

    attempt1_logs: list[str] = []
    cmd1 = build_ytdlp_audio_cmd(
        target=target,
        output_template=output_template,
        audio_format=audio_format,
        audio_bitrate=audio_bitrate,
        format_selector=YTDLP_PREFERRED_AUDIO_FORMAT,
        extractor_args=primary_extractor,
        rm_cache_dir=False,
        add_metadata=add_metadata,
        embed_thumbnail=embed_thumbnail,
        no_playlist=no_playlist,
        no_overwrites=no_overwrites,
    )
    rc1 = run_streaming_subprocess(cmd1, env=env, log_cb=log_cb, captured_out=attempt1_logs)
    if captured_out is not None:
        captured_out.extend(attempt1_logs)

    after1 = [
        p
        for p in work_dir.rglob("*")
        if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS and p.resolve() not in before
    ]
    if rc1 == 0 and after1:
        return 0, after1

    got_403 = _is_http_403_output(attempt1_logs)
    if got_403 or not after1:
        for part_file in list(work_dir.rglob("*.part")) + list(work_dir.rglob("*.ytdl")):
            try:
                part_file.unlink(missing_ok=True)
            except OSError:
                pass

        if log_cb:
            reason = "HTTP 403 Forbidden" if got_403 else f"falha na tentativa inicial (codigo {rc1})"
            log_cb(
                f"  [RETRY yt-dlp] {reason}. Limpando cache (--rm-cache-dir) e tentando formato HLS "
                f"({YTDLP_RETRY_AUDIO_FORMAT}) com {retry_extractor}..."
            )

        attempt2_logs: list[str] = []
        cmd2 = build_ytdlp_audio_cmd(
            target=target,
            output_template=output_template,
            audio_format=audio_format,
            audio_bitrate=audio_bitrate,
            format_selector=YTDLP_RETRY_AUDIO_FORMAT,
            extractor_args=retry_extractor,
            rm_cache_dir=True,
            add_metadata=add_metadata,
            embed_thumbnail=embed_thumbnail,
            no_playlist=no_playlist,
            no_overwrites=no_overwrites,
        )
        rc2 = run_streaming_subprocess(cmd2, env=env, log_cb=log_cb, captured_out=attempt2_logs)
        if captured_out is not None:
            captured_out.extend(attempt2_logs)

        after2 = [
            p
            for p in work_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS and p.resolve() not in before
        ]
        return rc2, after2

    return rc1, after1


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
        "--simple-tui",
        "--print-errors",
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
        args.extend(
            [
                "--client-id",
                str(client_id),
                "--client-secret",
                str(client_secret),
                "--use-official-api",
            ]
        )

    return args


def _strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


def extract_error_summary(lines: list[str], max_lines: int = 4) -> str:
    """Extrai as linhas de erro reais mais relevantes da saida capturada de stdout/stderr."""
    cleaned = [_strip_ansi(l).strip() for l in lines if _strip_ansi(l).strip()]
    if not cleaned:
        return ""

    error_keywords = (
        "error",
        "erro",
        "exception",
        "traceback",
        "failed",
        "lookup",
        "spotify",
        "spotapi",
        "baseclienterror",
        "session auth",
        "auth token",
        "rate limit",
        "429",
        "403",
        "404",
        "401",
        "timeout",
        "audio provider",
        "no results",
        "unable to",
    )
    matched = [l for l in cleaned if any(k in l.lower() for k in error_keywords)]
    chosen = matched[-max_lines:] if matched else cleaned[-max_lines:]
    return " | ".join(chosen)


def run_streaming_subprocess(
    cmd: list[str],
    env: dict | None = None,
    log_cb: Callable[[str], None] | None = None,
    captured_out: list[str] | None = None,
) -> int:
    try:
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
    except OSError as exc:
        err_line = f"[ERRO] Falha ao iniciar comando '{cmd[0]}': {exc}"
        if captured_out is not None:
            captured_out.append(err_line)
        if log_cb:
            log_cb(err_line)
        return 1

    assert proc.stdout is not None
    for raw_line in proc.stdout:
        for part in raw_line.replace("\r", "\n").splitlines():
            line = _strip_ansi(part).strip()
            if not line:
                continue
            if captured_out is not None:
                captured_out.append(line)
            if log_cb:
                log_cb(line)
    proc.wait()
    return proc.returncode


def _http_fetch_text(url: str, timeout: float = 12.0) -> str:
    req = urllib.request.Request(url, headers=SPOTIFY_HTTP_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, errors="replace")


def _normalize_nbsp(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("\u00a0", " ")).strip()


def parse_spotify_embed_html(html_text: str, kind: str) -> dict | None:
    """Extrai titulo, artista(s) e faixas do JSON __NEXT_DATA__ da pagina embed do Spotify."""
    m = NEXT_DATA_RE.search(html_text or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return None

    entity = (
        data.get("props", {})
        .get("pageProps", {})
        .get("state", {})
        .get("data", {})
        .get("entity")
    )
    if not isinstance(entity, dict):
        return None

    collection_name = _normalize_nbsp(entity.get("name") or entity.get("title") or "")
    release_iso = ""
    rel_date = entity.get("releaseDate")
    if isinstance(rel_date, dict):
        release_iso = str(rel_date.get("isoString") or "")
    elif isinstance(rel_date, str):
        release_iso = rel_date
    m_year = re.search(r"(19|20)\d{2}", release_iso)
    year = m_year.group(0) if m_year else ""

    tracks: list[dict] = []
    track_list = entity.get("trackList")
    if isinstance(track_list, list) and track_list:
        for idx, item in enumerate(track_list, start=1):
            if not isinstance(item, dict):
                continue
            title = _normalize_nbsp(item.get("title") or item.get("name") or "")
            artist = _normalize_nbsp(item.get("subtitle") or "")
            if not artist and isinstance(item.get("artists"), list):
                artist = ", ".join(
                    _normalize_nbsp(a.get("name", ""))
                    for a in item["artists"]
                    if isinstance(a, dict) and a.get("name")
                )
            if title:
                primary_artist = artist.split(",")[0].strip() if artist else ""
                tracks.append(
                    {
                        "artist": primary_artist or artist,
                        "artists_all": artist,
                        "title": title,
                        # Nunca usar nome de playlist (ex: "This Is Pearl Jam") como album
                        "album": collection_name if kind == "album" else "",
                        "year": year if kind == "album" else "",
                        "track_number": idx if kind == "album" else None,
                    }
                )
    else:
        title = collection_name
        artists_raw = entity.get("artists")
        artist_names: list[str] = []
        if isinstance(artists_raw, list):
            for a in artists_raw:
                if isinstance(a, dict) and a.get("name"):
                    artist_names.append(_normalize_nbsp(a["name"]))
        artist_all = ", ".join(artist_names) or _normalize_nbsp(entity.get("subtitle") or "")
        primary_artist = artist_names[0] if artist_names else (artist_all.split(",")[0].strip() if artist_all else "")
        album_name = ""
        if isinstance(entity.get("album"), dict):
            album_name = _normalize_nbsp(entity["album"].get("name") or "")
        if title:
            tracks.append(
                {
                    "artist": primary_artist,
                    "artists_all": artist_all,
                    "title": title,
                    "album": album_name,
                    "year": year,
                    "track_number": None,
                }
            )

    if not tracks:
        return None
    return {
        "kind": kind,
        "name": collection_name,
        "tracks": tracks,
        "source": "spotify_embed",
    }


def _extract_meta_tags(html_text: str) -> dict[str, str]:
    tags: dict[str, str] = {}
    for match in META_TAG_RE.finditer(html_text or ""):
        attrs_raw = match.group(1)
        attr_pairs = dict(
            (k.lower(), html_lib.unescape(v))
            for k, v in re.findall(r'([a-zA-Z0-9_:-]+)\s*=\s*["\']([^"\']*)["\']', attrs_raw)
        )
        key = attr_pairs.get("property") or attr_pairs.get("name")
        val = attr_pairs.get("content")
        if key and val and key not in tags:
            tags[key.lower()] = _normalize_nbsp(val)
    return tags


def parse_spotify_page_meta_html(html_text: str, kind: str) -> dict | None:
    """Fallback: extrai titulo e artista das meta tags OpenGraph / <title> da pagina do Spotify."""
    metas = _extract_meta_tags(html_text)
    og_title = metas.get("og:title") or ""
    og_desc = metas.get("og:description") or ""
    musician = metas.get("music:musician_description") or ""

    title_match = TITLE_TAG_RE.search(html_text or "")
    page_title = _normalize_nbsp(html_lib.unescape(title_match.group(1))) if title_match else ""

    title = og_title
    artist = musician
    album = ""
    year = ""

    # Ex: "Smells Like Teen Spirit - song and lyrics by Nirvana | Spotify"
    if not artist and page_title:
        m_by = re.search(
            r"^(?P<title>.+?)\s*[-–]\s*(?:song(?:\s+and\s+lyrics)?\s+by|m[uú]sica(?:\s+e\s+letra)?\s+(?:de|por)|album\s+by|[aá]lbum\s+de)\s+(?P<artist>.+?)(?:\s*\|\s*Spotify)?$",
            page_title,
            re.IGNORECASE,
        )
        if m_by:
            title = title or _normalize_nbsp(m_by.group("title"))
            artist = _normalize_nbsp(m_by.group("artist"))

    # Ex: "Nirvana · Nevermind · Song · 1991" ou "Listen to X on Spotify. Song · Nirvana · 1991"
    if og_desc:
        parts = [_normalize_nbsp(p) for p in re.split(r"[·•]", og_desc) if _normalize_nbsp(p)]
        for p in parts:
            if not year and re.fullmatch(r"(19|20)\d{2}", p):
                year = p
        if not artist and parts:
            ignore_tokens = {"song", "música", "musica", "single", "ep", "album", "álbum", "playlist"}
            filtered = [
                p
                for p in parts
                if p.lower() not in ignore_tokens
                and not re.fullmatch(r"(19|20)\d{2}", p)
                and not p.lower().startswith(("listen to ", "ouça ", "ouca "))
            ]
            if filtered:
                artist = filtered[0]
            if len(filtered) >= 2 and kind == "track":
                album = filtered[1]

    if not title and page_title:
        title = re.sub(r"\s*\|\s*Spotify\s*$", "", page_title, flags=re.IGNORECASE).strip()

    if not title:
        return None

    if kind == "playlist":
        # Pagina HTML de playlist sem __NEXT_DATA__ nao tem faixas individuais confiaveis
        return None

    return {
        "kind": kind,
        "name": title,
        "tracks": [
            {
                "artist": artist,
                "artists_all": artist,
                "title": title,
                "album": album,
                "year": year,
                "track_number": None,
            }
        ],
        "source": "spotify_page_meta",
    }


def fetch_spotify_metadata_fallback(clean_url: str, timeout: float = 12.0) -> dict:
    """Busca metadados de faixa/playlist/album do Spotify sem chave de API (embed -> html -> oEmbed)."""
    parsed = parse_spotify_resource(clean_url)
    if not parsed:
        raise RuntimeError(f"Link do Spotify nao reconhecido para fallback: {clean_url}")
    kind, res_id = parsed

    errors: list[str] = []

    # 1. Pagina Embed (possui __NEXT_DATA__ com lista completa de faixas para playlists/albuns e faixas)
    embed_url = f"https://open.spotify.com/embed/{kind}/{res_id}"
    try:
        embed_html = _http_fetch_text(embed_url, timeout=timeout)
        meta = parse_spotify_embed_html(embed_html, kind)
        if meta and meta.get("tracks"):
            return meta
    except Exception as exc:
        errors.append(f"embed: {exc}")

    # 2. Pagina publica padrao do Spotify (og:title, og:description, <title>)
    try:
        page_html = _http_fetch_text(clean_url, timeout=timeout)
        meta = parse_spotify_page_meta_html(page_html, kind)
        if meta and meta.get("tracks"):
            return meta
    except Exception as exc:
        errors.append(f"pagina: {exc}")

    # 3. Endpoint publico oEmbed
    try:
        oembed_url = f"https://open.spotify.com/oembed?url={urllib.parse.quote(clean_url, safe='')}"
        oembed_json = json.loads(_http_fetch_text(oembed_url, timeout=timeout))
        title = _normalize_nbsp(oembed_json.get("title") or "")
        if title:
            return {
                "kind": kind,
                "name": title,
                "tracks": [
                    {
                        "artist": "",
                        "artists_all": "",
                        "title": title,
                        "album": "Singles",
                        "year": "",
                        "track_number": None,
                    }
                ],
                "source": "spotify_oembed",
            }
    except Exception as exc:
        errors.append(f"oembed: {exc}")

    raise RuntimeError(
        "Nao foi possivel extrair titulo/artista da pagina do Spotify (" + "; ".join(errors) + ")"
    )


def enrich_track_for_fallback(tr: dict, collection_kind: str = "", collection_name: str = "") -> dict:
    """
    Enriquece metadados reais da faixa via Deezer / iTunes Search API:
    - Garante que o titulo de playlist (ex: 'This Is Pearl Jam') NUNCA vire pasta de artista ou album.
    - Retorna artist, album_artist, album, title, year, track, cover_bytes e cover_is_png.
    """
    from core.covers import is_likely_playlist_name, lookup_track_metadata

    raw_artist = str(tr.get("artist") or "").strip()
    raw_artists_all = str(tr.get("artists_all") or raw_artist).strip()
    raw_title = str(tr.get("title") or "").strip()
    raw_album = str(tr.get("album") or "").strip()
    raw_year = str(tr.get("year") or "").strip()
    raw_track = tr.get("track_number")

    # Protecao contra nome da playlist vazando para artista ou album
    if collection_kind == "playlist":
        if raw_album and raw_album.casefold() == str(collection_name or "").casefold():
            raw_album = ""
        if raw_artist and raw_artist.casefold() == str(collection_name or "").casefold():
            raw_artist = ""
            raw_artists_all = ""
    if is_likely_playlist_name(raw_artist):
        raw_artist = ""
        raw_artists_all = ""
    if is_likely_playlist_name(raw_album, artist_hint=raw_artist):
        raw_album = ""

    api_meta = None
    try:
        api_meta = lookup_track_metadata(raw_artist, raw_title, download_cover=True)
    except Exception:
        api_meta = None

    official_artist = (api_meta or {}).get("artist") or raw_artist or "Desconhecido"
    official_album_artist = (api_meta or {}).get("album_artist") or official_artist
    official_album = (api_meta or {}).get("album") or raw_album or "Singles"
    official_title = (api_meta or {}).get("title") or raw_title
    official_year = (api_meta or {}).get("year") or raw_year
    official_track = (api_meta or {}).get("track") or (
        int(raw_track) if isinstance(raw_track, int) and raw_track > 0 else None
    )

    # Ainda garante que album nao virou nome de playlist do artista
    if is_likely_playlist_name(official_album, artist_hint=official_artist):
        official_album = "Singles"

    return {
        "artist": official_artist,
        "artists_all": raw_artists_all if raw_artists_all and not is_likely_playlist_name(raw_artists_all) else official_artist,
        "album_artist": official_album_artist,
        "album": official_album,
        "title": official_title,
        "year": official_year,
        "track": official_track,
        "cover_bytes": (api_meta or {}).get("cover_bytes"),
        "cover_is_png": bool((api_meta or {}).get("cover_is_png")),
        "metadata_source": (api_meta or {}).get("source") or "spotify",
    }


def download_spotify_via_ytdlp_fallback(
    clean_url: str,
    run_dir: Path,
    config: dict,
    log_cb: Callable[[str], None] | None = None,
    single_output_template: str | None = None,
) -> list[Path]:
    """Extrai titulo/artista da pagina do Spotify, enriquece via Deezer/iTunes e baixa via yt-dlp."""
    meta = fetch_spotify_metadata_fallback(clean_url)
    tracks = meta.get("tracks") or []
    if not tracks:
        raise RuntimeError("Nenhuma faixa encontrada nos metadados da pagina do Spotify.")

    collection_kind = str(meta.get("kind") or "")
    collection_name = str(meta.get("name") or "")
    audio_format = config.get("audio_format", "m4a")
    audio_bitrate = str(config.get("audio_bitrate", "256k")).upper()
    bitrate_arg = audio_bitrate if audio_bitrate.endswith("K") else "256K"
    subprocess_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}

    if log_cb:
        label = collection_name or clean_url
        log_cb(
            f"[FALLBACK] {len(tracks)} faixa(s) extraida(s) do Spotify ('{label}', fonte: {meta.get('source')}). "
            f"Consultando metadados/capa (Deezer/iTunes) e baixando via yt-dlp..."
        )

    downloaded: list[Path] = []
    total = len(tracks)
    for idx, tr in enumerate(tracks, start=1):
        raw_artist = str(tr.get("artist") or "").strip()
        raw_title = str(tr.get("title") or "").strip()
        if not raw_title and not raw_artist:
            continue

        enriched = enrich_track_for_fallback(
            tr,
            collection_kind=collection_kind,
            collection_name=collection_name,
        )
        artist = enriched["artist"]
        album = enriched["album"]
        title = enriched["title"] or raw_title

        search_term = f"{raw_artist or artist} - {raw_title or title}".strip(" -")
        if not search_term:
            continue
        search_query = f"ytsearch1:{search_term} official audio"

        if single_output_template:
            out_tpl = single_output_template
            target_dir = Path(single_output_template).parent
            target_dir.mkdir(parents=True, exist_ok=True)
        else:
            # Estrutura padrao do Drive: {Artist}/{Album}/{Title}.m4a (sanitizado p/ Windows/Android)
            artist_seg = _sanitize_path_segment(artist, fallback="Desconhecido")
            album_seg = _sanitize_path_segment(album, fallback="Singles")
            title_seg = _sanitize_path_segment(title, fallback=f"track_{idx}")
            target_dir = run_dir / artist_seg / album_seg
            target_dir.mkdir(parents=True, exist_ok=True)
            out_tpl = str(target_dir / f"{title_seg}.%(ext)s")

        if log_cb:
            cover_tag = " + capa" if enriched.get("cover_bytes") else ""
            log_cb(
                f"  [yt-dlp {idx}/{total}] {artist} / {album} / {title}"
                f" ({enriched['metadata_source']}{cover_tag})"
            )

        yt_logs: list[str] = []
        rc, after = run_ytdlp_with_403_retry(
            target=search_query,
            output_template=out_tpl,
            work_dir=run_dir,
            audio_format=audio_format,
            audio_bitrate=bitrate_arg,
            add_metadata=False,
            embed_thumbnail=False,
            no_playlist=True,
            no_overwrites=True,
            env=subprocess_env,
            log_cb=log_cb,
            captured_out=yt_logs,
        )
        if rc == 0 and after:
            new_file = after[0]
            aplicar_metadados_fallback(
                new_file,
                {
                    "artist": enriched["artists_all"],
                    "album_artist": enriched["album_artist"],
                    "album": album,
                    "title": title,
                    "year": enriched["year"],
                    "track": enriched["track"],
                    "cover_bytes": enriched["cover_bytes"],
                    "cover_is_png": enriched["cover_is_png"],
                },
                overwrite=True,
                fetch_cover_if_missing=True,
            )
            downloaded.append(new_file)
        elif log_cb:
            err_msg = extract_error_summary(yt_logs, max_lines=2)
            log_cb(f"  [AVISO] Falha no fallback yt-dlp para '{search_term}': {err_msg or f'codigo {rc}'}")

    return downloaded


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
        "album_artist": artista_path,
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
            meta["album_artist"] = (
                audio_easy.get("albumartist")
                or audio_easy.get("album_artist")
                or [meta["album_artist"] or meta["artist"]]
            )[0].strip() or meta["artist"]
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
            if m4a.tags:
                if not meta.get("album_artist") and m4a.tags.get("aART"):
                    meta["album_artist"] = str(m4a.tags["aART"][0]).strip()
                covr = m4a.tags.get("covr")
                if covr:
                    capa = covr[0]
                    meta["cover_bytes"] = bytes(capa)
                    meta["cover_is_png"] = getattr(capa, "imageformat", None) == MP4Cover.FORMAT_PNG
        elif ext == ".mp3":
            id3 = ID3(caminho_local)
            if not meta.get("album_artist") and id3.get("TPE2"):
                meta["album_artist"] = str(id3.get("TPE2")).strip()
            apics = id3.getall("APIC")
            if apics:
                meta["cover_bytes"] = bytes(apics[0].data)
                meta["cover_is_png"] = "png" in (apics[0].mime or "").lower()
        elif ext == ".flac":
            from mutagen.flac import FLAC

            fl = FLAC(caminho_local)
            if not meta.get("album_artist") and fl.get("albumartist"):
                meta["album_artist"] = str(fl["albumartist"][0]).strip()
            if fl.pictures:
                pic = fl.pictures[0]
                meta["cover_bytes"] = bytes(pic.data)
                meta["cover_is_png"] = "png" in (pic.mime or "").lower()
    except Exception:
        pass

    return meta


def _resolve_cover_bytes_from_cache(meta_orig: dict) -> tuple[bytes, bool] | None:
    """Busca capa no cache local / Deezer / iTunes caso o arquivo original nao tenha capa embutida."""
    artist = str(meta_orig.get("album_artist") or meta_orig.get("artist") or "").strip()
    album = str(meta_orig.get("album") or "").strip()
    if not artist:
        return None
    try:
        from core.covers import COVERS_CACHE_DIR, get_or_fetch_cover

        found = get_or_fetch_cover(artist, album, cache_dir=COVERS_CACHE_DIR)
        if not found and album:
            found = get_or_fetch_cover(artist, "", cache_dir=COVERS_CACHE_DIR)
        if not found:
            return None
        cover_path, mime = found
        if mime not in {"image/jpeg", "image/png"}:
            return None
        data = cover_path.read_bytes()
        if not data:
            return None
        return (data, mime == "image/png")
    except Exception:
        return None


def aplicar_metadados_fallback(
    caminho_novo: Path,
    meta_orig: dict,
    overwrite: bool = False,
    fetch_cover_if_missing: bool = False,
) -> None:
    try:
        audio_easy = MutagenFile(caminho_novo, easy=True)
        if audio_easy is not None:
            if (overwrite or not audio_easy.get("artist")) and meta_orig.get("artist"):
                audio_easy["artist"] = [meta_orig["artist"]]
            album_artist = meta_orig.get("album_artist") or meta_orig.get("artist")
            if (overwrite or not audio_easy.get("albumartist")) and album_artist:
                try:
                    audio_easy["albumartist"] = [album_artist]
                except Exception:
                    pass
            if (overwrite or not audio_easy.get("album")) and meta_orig.get("album"):
                audio_easy["album"] = [meta_orig["album"]]
            if (overwrite or not audio_easy.get("title")) and meta_orig.get("title"):
                audio_easy["title"] = [meta_orig["title"]]
            if (overwrite or not audio_easy.get("tracknumber")) and meta_orig.get("track"):
                audio_easy["tracknumber"] = [str(meta_orig["track"])]
            if (overwrite or not audio_easy.get("date")) and meta_orig.get("year"):
                audio_easy["date"] = [str(meta_orig["year"])]
            audio_easy.save()
    except Exception:
        pass

    # Garante tag album_artist diretamente em MP4/ID3 mesmo se EasyID3/EasyMP4 ignorar
    album_artist = meta_orig.get("album_artist") or meta_orig.get("artist")
    cover_bytes = meta_orig.get("cover_bytes")
    cover_is_png = bool(meta_orig.get("cover_is_png"))

    if not cover_bytes and fetch_cover_if_missing:
        fetched = _resolve_cover_bytes_from_cache(meta_orig)
        if fetched is not None:
            cover_bytes, cover_is_png = fetched

    try:
        ext = caminho_novo.suffix.lower()
        if ext == ".m4a":
            m4a = MP4(caminho_novo)
            if m4a.tags is None:
                m4a.add_tags()
            changed = False
            if meta_orig.get("title") and (overwrite or not m4a.tags.get("\xa9nam")):
                m4a["\xa9nam"] = [str(meta_orig["title"])]
                changed = True
            if meta_orig.get("artist") and (overwrite or not m4a.tags.get("\xa9ART")):
                m4a["\xa9ART"] = [str(meta_orig["artist"])]
                changed = True
            if album_artist and (overwrite or not m4a.tags.get("aART")):
                m4a["aART"] = [str(album_artist)]
                changed = True
            if meta_orig.get("album") and (overwrite or not m4a.tags.get("\xa9alb")):
                m4a["\xa9alb"] = [str(meta_orig["album"])]
                changed = True
            if meta_orig.get("year") and (overwrite or not m4a.tags.get("\xa9day")):
                m4a["\xa9day"] = [str(meta_orig["year"])]
                changed = True
            if meta_orig.get("track") and (overwrite or not m4a.tags.get("trkn")):
                try:
                    m4a["trkn"] = [(int(meta_orig["track"]), 0)]
                    changed = True
                except (TypeError, ValueError):
                    pass
            if cover_bytes and (overwrite or not m4a.tags.get("covr")):
                fmt = MP4Cover.FORMAT_PNG if cover_is_png else MP4Cover.FORMAT_JPEG
                m4a["covr"] = [MP4Cover(cover_bytes, imageformat=fmt)]
                changed = True
            if changed:
                m4a.save()
        elif ext == ".mp3":
            from mutagen.id3 import TALB, TDRC, TIT2, TPE1, TPE2, TRCK

            try:
                tags = ID3(caminho_novo)
            except ID3NoHeaderError:
                tags = ID3()
            changed = False
            if meta_orig.get("title") and (overwrite or not tags.get("TIT2")):
                tags.setall("TIT2", [TIT2(encoding=3, text=[str(meta_orig["title"])])])
                changed = True
            if meta_orig.get("artist") and (overwrite or not tags.get("TPE1")):
                tags.setall("TPE1", [TPE1(encoding=3, text=[str(meta_orig["artist"])])])
                changed = True
            if album_artist and (overwrite or not tags.get("TPE2")):
                tags.setall("TPE2", [TPE2(encoding=3, text=[str(album_artist)])])
                changed = True
            if meta_orig.get("album") and (overwrite or not tags.get("TALB")):
                tags.setall("TALB", [TALB(encoding=3, text=[str(meta_orig["album"])])])
                changed = True
            if meta_orig.get("year") and (overwrite or not tags.get("TDRC")):
                tags.setall("TDRC", [TDRC(encoding=3, text=[str(meta_orig["year"])])])
                changed = True
            if meta_orig.get("track") and (overwrite or not tags.get("TRCK")):
                tags.setall("TRCK", [TRCK(encoding=3, text=[str(meta_orig["track"])])])
                changed = True
            if cover_bytes and (overwrite or not tags.getall("APIC")):
                tags.delall("APIC")
                tags.add(
                    APIC(
                        encoding=3,
                        mime="image/png" if cover_is_png else "image/jpeg",
                        type=3,
                        desc="Cover",
                        data=cover_bytes,
                    )
                )
                changed = True
            if changed:
                tags.save(caminho_novo, v2_version=3)
        elif ext == ".flac":
            from mutagen.flac import FLAC, Picture

            fl = FLAC(caminho_novo)
            changed = False
            if meta_orig.get("title") and (overwrite or not fl.get("title")):
                fl["title"] = [str(meta_orig["title"])]
                changed = True
            if meta_orig.get("artist") and (overwrite or not fl.get("artist")):
                fl["artist"] = [str(meta_orig["artist"])]
                changed = True
            if album_artist and (overwrite or not fl.get("albumartist")):
                fl["albumartist"] = [str(album_artist)]
                changed = True
            if meta_orig.get("album") and (overwrite or not fl.get("album")):
                fl["album"] = [str(meta_orig["album"])]
                changed = True
            if meta_orig.get("year") and (overwrite or not fl.get("date")):
                fl["date"] = [str(meta_orig["year"])]
                changed = True
            if meta_orig.get("track") and (overwrite or not fl.get("tracknumber")):
                fl["tracknumber"] = [str(meta_orig["track"])]
                changed = True
            if cover_bytes and (overwrite or not fl.pictures):
                pic = Picture()
                pic.type = 3
                pic.mime = "image/png" if cover_is_png else "image/jpeg"
                pic.desc = "Cover"
                pic.data = cover_bytes
                fl.clear_pictures()
                fl.add_picture(pic)
                changed = True
            if changed:
                fl.save()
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

    cleaned_query = clean_spotify_url(raw_query) if is_spotify else raw_query
    if is_spotify and cleaned_query != raw_query and log_cb:
        log_cb(f"[INFO] URL do Spotify limpa (sem parametros de rastreamento): {cleaned_query}")

    use_ytdlp = (engine == "yt-dlp") or (engine == "auto" and is_youtube)

    formatted_query = cleaned_query
    if not use_ytdlp and not (is_spotify or is_youtube or cleaned_query.startswith(("album:", "playlist:", "artist:"))):
        if mode == "album":
            formatted_query = f"album:{cleaned_query}"
        elif mode == "playlist":
            formatted_query = f"playlist:{cleaned_query}"

    base_temp = resolve_temp_dir(config)
    run_dir = base_temp / f"job_{uuid.uuid4().hex[:8]}"
    safe_rmtree(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)

    audio_format = config.get("audio_format", "m4a")
    audio_bitrate = str(config.get("audio_bitrate", "256k")).upper()
    download_threads = str(config.get("download_threads", 4))
    subprocess_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    dl_logs: list[str] = []

    try:
        if use_ytdlp:
            if is_spotify:
                if log_cb:
                    log_cb(f"[1/3] Extraindo metadados do Spotify e baixando via yt-dlp: {cleaned_query}")
                download_spotify_via_ytdlp_fallback(cleaned_query, run_dir, config, log_cb=log_cb)
                rc = 0
            else:
                if log_cb:
                    log_cb(f"[1/3] Baixando via yt-dlp ({audio_format} / {audio_bitrate}): {cleaned_query}")
                tpl = str(run_dir / "%(artist,uploader)s/%(album,playlist_title|Singles)s/%(title)s.%(ext)s")
                rc, _ = run_ytdlp_with_403_retry(
                    target=cleaned_query,
                    output_template=tpl,
                    work_dir=run_dir,
                    audio_format=audio_format,
                    audio_bitrate=audio_bitrate if audio_bitrate.endswith("K") else "256K",
                    add_metadata=True,
                    embed_thumbnail=True,
                    no_playlist=False,
                    no_overwrites=True,
                    env=subprocess_env,
                    log_cb=log_cb,
                    captured_out=dl_logs,
                )
        else:
            spotdl_cmd = resolve_spotdl_command()
            if not spotdl_cmd:
                if is_spotify:
                    if log_cb:
                        log_cb("[AVISO] spotdl nao encontrado; usando fallback via yt-dlp para link do Spotify...")
                    download_spotify_via_ytdlp_fallback(cleaned_query, run_dir, config, log_cb=log_cb)
                    rc = 0
                else:
                    raise RuntimeError("Dependencia 'spotdl' nao encontrada no ambiente.")
            else:
                output_pattern = str(
                    run_dir / config.get("output_template", "{artist}/{year} - {album}/{track-number} - {title}.{output-ext}")
                )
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
                rc = run_streaming_subprocess(cmd, env=subprocess_env, log_cb=log_cb, captured_out=dl_logs)

        downloaded_files = [
            f for f in run_dir.rglob("*") if f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS
        ]

        if (rc != 0 or not downloaded_files) and not use_ytdlp:
            err_summary = extract_error_summary(dl_logs)
            if log_cb:
                if err_summary:
                    log_cb(f"[AVISO] spotdl falhou (codigo {rc}): {err_summary}")
                else:
                    log_cb(f"[AVISO] spotdl finalizou com codigo {rc} sem baixar faixas.")

            if is_spotify and not downloaded_files:
                if log_cb:
                    log_cb("[FALLBACK] Tentando baixar o link do Spotify via yt-dlp (extraindo titulo/artista da pagina)...")
                try:
                    download_spotify_via_ytdlp_fallback(cleaned_query, run_dir, config, log_cb=log_cb)
                    downloaded_files = [
                        f for f in run_dir.rglob("*") if f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS
                    ]
                except Exception as fb_exc:
                    if log_cb:
                        log_cb(f"[ERRO] Fallback yt-dlp tambem falhou: {fb_exc}")
                    detail = f"spotdl: {err_summary}" if err_summary else f"spotdl codigo {rc}"
                    raise RuntimeError(f"Falha ao baixar link do Spotify ({detail} | fallback yt-dlp: {fb_exc})") from fb_exc
        elif rc != 0 and log_cb:
            err_summary = extract_error_summary(dl_logs)
            log_cb(f"[AVISO] Processo de download finalizou com codigo {rc}{f': {err_summary}' if err_summary else ''}.")

        if not downloaded_files:
            err_summary = extract_error_summary(dl_logs)
            if err_summary:
                raise RuntimeError(f"Nenhuma faixa foi baixada. Detalhe: {err_summary}")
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
        up_logs: list[str] = []
        up_rc = run_streaming_subprocess(rclone_cmd, env=subprocess_env, log_cb=log_cb, captured_out=up_logs)
        if up_rc != 0:
            up_err = extract_error_summary(up_logs)
            raise RuntimeError(
                f"Falha ao enviar para o Google Drive via rclone (codigo {up_rc})"
                f"{f': {up_err}' if up_err else '.'}"
            )

        safe_rmtree(run_dir)
        downloaded_artists = sorted(
            {item.split("/", 1)[0] for item in rel_list if "/" in item},
            key=sort_key_alpha,
        )
        try:
            record_last_download(downloaded_artists, rel_list, query=cleaned_query)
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


def _download_replace_via_ytdlp_search(
    artist: str,
    title: str,
    dir_novo: Path,
    formato_alvo: str,
    subprocess_env: dict,
    log_cb: Callable[[str], None] | None = None,
) -> list[Path]:
    """Busca e baixa faixa substituta via yt-dlp usando ytsearch1 (official audio -> busca direta) com retry anti-403."""
    base_query = f"{artist} - {title}".strip(" -")
    if not base_query:
        return []

    search_candidates = [
        f"ytsearch1:{base_query} official audio",
        f"ytsearch1:{base_query}",
    ]

    for idx, search_expr in enumerate(search_candidates, start=1):
        if log_cb:
            log_cb(f"  [yt-dlp fallback {idx}/{len(search_candidates)}] Buscando: {search_expr}")
        yt_logs: list[str] = []
        rc, found = run_ytdlp_with_403_retry(
            target=search_expr,
            output_template=str(dir_novo / "replace.%(ext)s"),
            work_dir=dir_novo,
            audio_format=formato_alvo,
            audio_bitrate="256K",
            add_metadata=False,
            embed_thumbnail=False,
            no_playlist=True,
            no_overwrites=True,
            env=subprocess_env,
            log_cb=log_cb,
            captured_out=yt_logs,
        )
        if found:
            return found
        if log_cb and rc != 0:
            yt_err = extract_error_summary(yt_logs, max_lines=2)
            if yt_err:
                log_cb(f"  [AVISO] yt-dlp nao obteve resultado ({yt_err}).")
    return []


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
    used_ytdlp_fallback = False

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
            query = f"{meta_orig['artist']} - {meta_orig['title']}".strip(" -")
            spotdl_cmd = resolve_spotdl_command()
            auto_logs: list[str] = []
            rc_auto = 1

            if spotdl_cmd:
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
                try:
                    rc_auto = run_streaming_subprocess(
                        cmd,
                        env=subprocess_env,
                        log_cb=log_cb,
                        captured_out=auto_logs,
                    )
                except Exception as exc:
                    auto_logs.append(str(exc))
                    rc_auto = 1
            else:
                auto_logs.append("spotdl nao encontrado no ambiente")

            baixados_auto = [
                f for f in dir_novo.rglob("*") if f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS
            ]
            if rc_auto != 0 or not baixados_auto:
                # Limpa possiveis restos parciais do spotdl antes do fallback
                for leftover in list(dir_novo.rglob("*")):
                    if leftover.is_file():
                        leftover.unlink(missing_ok=True)
                err_auto = extract_error_summary(auto_logs)
                err_low = err_auto.lower()
                is_session_err = any(
                    k in err_low for k in ("session auth", "spotapi", "baseclienterror", "auth token")
                )
                if log_cb:
                    if is_session_err:
                        log_cb(
                            f"[FALLBACK] Falha de sessao no spotdl ({err_auto}). "
                            "Acionando fallback automatico via yt-dlp..."
                        )
                    else:
                        log_cb(
                            f"[FALLBACK] spotdl nao baixou a faixa"
                            f"{f' ({err_auto})' if err_auto else f' (codigo {rc_auto})'}. "
                            "Acionando fallback automatico via yt-dlp..."
                        )
                used_ytdlp_fallback = True
                _download_replace_via_ytdlp_search(
                    artist=meta_orig["artist"],
                    title=meta_orig["title"],
                    dir_novo=dir_novo,
                    formato_alvo=formato_alvo,
                    subprocess_env=subprocess_env,
                    log_cb=log_cb,
                )

        elif source_mode == "spotify":
            url_sp = clean_spotify_url(spotify_url.strip())
            if not url_sp:
                raise ValueError("Informe o link do Spotify da faixa.")
            spotdl_cmd = resolve_spotdl_command()
            sp_logs: list[str] = []
            if spotdl_cmd:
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
                run_streaming_subprocess(cmd, env=subprocess_env, log_cb=log_cb, captured_out=sp_logs)

            baixados_sp = [
                f for f in dir_novo.rglob("*") if f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS
            ]
            if not baixados_sp:
                err_sp = extract_error_summary(sp_logs)
                if log_cb:
                    log_cb(
                        f"[FALLBACK] Falha de sessao/download no spotdl{f' ({err_sp})' if err_sp else ''}; "
                        "acionando fallback automatico via yt-dlp..."
                    )
                used_ytdlp_fallback = True
                try:
                    download_spotify_via_ytdlp_fallback(
                        url_sp,
                        dir_novo,
                        cfg_replace,
                        log_cb=log_cb,
                        single_output_template=str(dir_novo / "replace.%(ext)s"),
                    )
                except Exception as fb_exc:
                    if log_cb:
                        log_cb(
                            f"[FALLBACK] Nao foi possivel ler a pagina do Spotify ({fb_exc}); "
                            "buscando pelos metadados originais da faixa via yt-dlp..."
                        )
                    _download_replace_via_ytdlp_search(
                        artist=meta_orig["artist"],
                        title=meta_orig["title"],
                        dir_novo=dir_novo,
                        formato_alvo=formato_alvo,
                        subprocess_env=subprocess_env,
                        log_cb=log_cb,
                    )

        elif source_mode == "youtube":
            url_yt = youtube_url.strip()
            url_sp = clean_spotify_url(spotify_url.strip())
            if not url_yt:
                raise ValueError("Informe a URL do YouTube / YouTube Music.")
            yt_logs: list[str] = []
            if url_sp:
                spotdl_cmd = resolve_spotdl_command()
                if spotdl_cmd:
                    if log_cb:
                        log_cb("[2/4] Baixando audio do YouTube com metadados do Spotify...")
                    cmd = [
                        *spotdl_cmd,
                        "download",
                        f"{url_yt}|{url_sp}",
                        "--output",
                        output_tpl,
                        *build_spotdl_quality_and_auth_args(cfg_replace),
                    ]
                    run_streaming_subprocess(cmd, env=subprocess_env, log_cb=log_cb, captured_out=yt_logs)

            baixados_yt = [
                f for f in dir_novo.rglob("*") if f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS
            ]
            if not baixados_yt:
                if url_sp and log_cb:
                    err_yt = extract_error_summary(yt_logs)
                    log_cb(
                        f"[FALLBACK] spotdl falhou{f' ({err_yt})' if err_yt else ''}. "
                        "Baixando diretamente do link do YouTube via yt-dlp..."
                    )
                used_ytdlp_fallback = True
                if log_cb:
                    log_cb(f"[2/4] Baixando audio via yt-dlp ({formato_alvo} / 256K): {url_yt}")
                run_ytdlp_with_403_retry(
                    target=url_yt,
                    output_template=str(dir_novo / "replace.%(ext)s"),
                    work_dir=dir_novo,
                    audio_format=formato_alvo,
                    audio_bitrate="256K",
                    add_metadata=False,
                    embed_thumbnail=False,
                    no_playlist=True,
                    no_overwrites=True,
                    env=subprocess_env,
                    log_cb=log_cb,
                )
        else:
            raise ValueError(f"Modo de fonte invalido: {source_mode}")

        baixados = [
            f for f in dir_novo.rglob("*") if f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS
        ]
        if not baixados:
            raise RuntimeError("Nao foi possivel baixar o audio substituto (nem via spotdl nem via fallback yt-dlp).")

        novo_arquivo = baixados[0]
        if log_cb:
            log_cb("[3/4] Preservando tags internas (artista, album_artist, album, titulo, faixa) e capa...")
        aplicar_metadados_fallback(
            novo_arquivo,
            meta_orig,
            overwrite=used_ytdlp_fallback,
            fetch_cover_if_missing=True,
        )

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
            fallback_note = " (via fallback automatico yt-dlp)" if used_ytdlp_fallback else ""
            log_cb(f"[SUCESSO] Faixa '{clean_rel}' substituida mantendo caminho e tags{fallback_note}!")
        return {
            "ok": True,
            "path": clean_rel,
            "artist": meta_orig["artist"],
            "title": meta_orig["title"],
            "fallback_used": used_ytdlp_fallback,
        }
    finally:
        safe_rmtree(tmp_dir)
