import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Callable


def get_bundle_dir() -> Path:
    """Pasta de recursos empacotados (web/, assets/) via PyInstaller (_MEIPASS) ou raiz."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent.parent


def get_runtime_root() -> Path:
    """Pasta raiz de dados mutaveis (config.json, caches, .venv, playlists_m3u)."""
    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parent.parent

    exe_dir = Path(sys.executable).resolve().parent
    for candidate in (exe_dir, exe_dir.parent, exe_dir.parent.parent):
        if (candidate / "config.json").is_file() or (candidate / ".venv").is_dir():
            return candidate
    return exe_dir


BUNDLE_DIR = get_bundle_dir()
BASE_DIR = get_runtime_root()
CONFIG_FILE = BASE_DIR / "config.json"
ENV_FILE = BASE_DIR / ".env"
CATALOG_CACHE_FILE = BASE_DIR / "catalogo_cache.json"
LOCAL_OUTPUT_DIR = BASE_DIR / "playlists_m3u"
DEFAULT_REMOTE = "gdrive:Músicas"

AUDIO_EXTENSIONS = (".mp3", ".m4a", ".flac", ".ogg", ".opus", ".wav", ".aac", ".wma", ".alac")

DEFAULT_IGNORED_FOLDERS = frozenset(
    {
        "playlists",
        "geral",
        "samsung",
        "pes 2009",
        "gh3",
        "sk8",
        "k-rose",
        "kdst",
        "radio x",
    }
)

FAST_COUNT_TIMEOUT_SECONDS = 3.0
RCLONE_LSD_TIMEOUT_SECONDS = 30.0
RCLONE_IO_TIMEOUT_SECONDS = 180.0

LSD_LINE_RE = re.compile(
    r"^\s*-?\d+\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+-?\d+\s+(.+?)\s*$"
)
SUBPROCESS_NO_WINDOW_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


class RcloneError(Exception):
    """Erro amigavel para falhas de rede ou execucao do rclone."""

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.message = message
        self.detail = detail


def strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def sort_key_alpha(name: str) -> tuple[str, str]:
    return (strip_accents(name).casefold(), name.casefold())


def normalize_artist_key(name: str) -> str:
    cleaned = strip_accents(str(name)).lower()
    return re.sub(r"[^a-z0-9]+", "", cleaned)


def load_dotenv_if_present() -> None:
    if not ENV_FILE.is_file():
        return
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except OSError:
        pass


def load_config() -> dict:
    load_dotenv_if_present()
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except (OSError, json.JSONDecodeError):
            pass
    return {}


def load_remote(config: dict | None = None) -> str:
    cfg = config if config is not None else load_config()
    remote = cfg.get("rclone_remote")
    if remote:
        return str(remote).rstrip("/")
    return DEFAULT_REMOTE


def load_ignored_folders(config: dict | None = None) -> frozenset[str]:
    cfg = config if config is not None else load_config()
    extras = cfg.get("playlist_ignored_folders")
    if isinstance(extras, list):
        extra_set = {
            strip_accents(str(item)).strip().casefold()
            for item in extras
            if str(item).strip()
        }
        return DEFAULT_IGNORED_FOLDERS | extra_set
    return DEFAULT_IGNORED_FOLDERS


def is_rclone_available() -> bool:
    return shutil.which("rclone") is not None


def is_ignored_folder(
    folder_name: str,
    ignored: frozenset[str] = DEFAULT_IGNORED_FOLDERS,
) -> bool:
    raw_low = folder_name.strip().casefold()
    ascii_low = strip_accents(folder_name).strip().casefold()
    return raw_low in ignored or ascii_low in ignored


def format_rclone_error(stderr: str, returncode: int, action: str) -> RcloneError:
    err_low = (stderr or "").lower()
    first_line = next((l.strip() for l in (stderr or "").splitlines() if l.strip()), "")

    if "didn't find section in config file" in err_low:
        msg = (
            f"Remote do rclone nao configurado ao {action}. "
            "Verifique 'rclone_remote' em config.json ou rode 'rclone config'."
        )
    elif any(k in err_low for k in ("invalid_grant", "token", "oauth", "401", "unauthorized")):
        msg = (
            f"Falha de autenticacao no Google Drive ao {action}. "
            "Tente reconectar sua conta com 'rclone config reconnect gdrive:'."
        )
    elif any(k in err_low for k in ("rate limit", "ratelimit", "403", "429", "quota")):
        msg = (
            f"Limite de requisicoes da API do Google Drive atingido ao {action}. "
            "Aguarde alguns segundos e tente novamente."
        )
    elif any(
        k in err_low
        for k in (
            "no such host",
            "connection refused",
            "i/o timeout",
            "network is unreachable",
            "dial tcp",
            "eof",
            "tls",
            "temporarily unavailable",
        )
    ):
        msg = (
            f"Erro de rede ao {action}. "
            "Verifique sua conexao com a internet e tente novamente."
        )
    elif "directory not found" in err_low or "object not found" in err_low:
        msg = f"Caminho remoto nao encontrado no Drive ao {action}."
    else:
        msg = f"Erro do rclone (codigo {returncode}) ao {action}."

    return RcloneError(msg, detail=first_line)


def run_rclone(
    args: list[str],
    action: str,
    timeout: float | None = RCLONE_IO_TIMEOUT_SECONDS,
) -> str:
    try:
        res = subprocess.run(
            ["rclone", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
        )
    except FileNotFoundError as exc:
        raise RcloneError("Executavel 'rclone' nao encontrado no PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(
            f"Tempo limite excedido ({int(timeout or 0)}s) ao {action}. "
            "Verifique sua conexao com o Google Drive."
        ) from exc
    except OSError as exc:
        raise RcloneError(f"Falha ao executar rclone ao {action}: {exc}") from exc

    if res.returncode != 0:
        raise format_rclone_error(res.stderr, res.returncode, action)

    return res.stdout


def parse_rclone_lsd_with_modtimes(
    stdout: str,
    ignored: frozenset[str] = DEFAULT_IGNORED_FOLDERS,
) -> tuple[list[str], dict[str, str]]:
    seen: set[str] = set()
    artists: list[str] = []
    modtimes: dict[str, str] = {}

    for line in stdout.splitlines():
        match = LSD_LINE_RE.match(line)
        if not match:
            continue
        modtime = match.group(1).strip()
        folder = match.group(2).strip().rstrip("/")
        if not folder or is_ignored_folder(folder, ignored):
            continue
        if folder not in seen:
            seen.add(folder)
            artists.append(folder)
            modtimes[folder] = modtime

    artists.sort(key=sort_key_alpha)
    return artists, modtimes


def parse_rclone_lsd_output(
    stdout: str,
    ignored: frozenset[str] = DEFAULT_IGNORED_FOLDERS,
) -> list[str]:
    artists, _ = parse_rclone_lsd_with_modtimes(stdout, ignored)
    return artists


def group_audio_files_by_artist(
    files: list[str],
    valid_artists: set[str] | None = None,
) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    if valid_artists is not None:
        for artist in valid_artists:
            grouped[artist] = []

    for raw_path in files:
        path = raw_path.strip().replace("\\", "/").lstrip("/")
        if not path or not path.lower().endswith(AUDIO_EXTENSIONS):
            continue
        if "/" not in path:
            continue
        artist = path.split("/", 1)[0]
        if valid_artists is not None and artist not in valid_artists:
            continue
        grouped.setdefault(artist, []).append(path)

    for artist in grouped:
        grouped[artist].sort(key=lambda p: p.casefold())

    return grouped


def list_drive_artists_with_modtimes(
    remote: str,
    ignored: frozenset[str] = DEFAULT_IGNORED_FOLDERS,
) -> tuple[list[str], dict[str, str]]:
    stdout = run_rclone(
        ["lsd", remote],
        action=f"listar pastas em '{remote}'",
        timeout=RCLONE_LSD_TIMEOUT_SECONDS,
    )
    return parse_rclone_lsd_with_modtimes(stdout, ignored)


def list_drive_artists(
    remote: str,
    ignored: frozenset[str] = DEFAULT_IGNORED_FOLDERS,
) -> list[str]:
    artists, _ = list_drive_artists_with_modtimes(remote, ignored)
    return artists


def try_fast_scan_audio_files(
    remote: str,
    artists: list[str],
    timeout: float = FAST_COUNT_TIMEOUT_SECONDS,
) -> tuple[dict[str, list[str]] | None, dict[str, int] | None]:
    try:
        res = subprocess.run(
            ["rclone", "lsf", remote, "-R", "--files-only", "--fast-list"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None, None

    if res.returncode != 0:
        return None, None

    valid_set = set(artists)
    grouped = group_audio_files_by_artist(res.stdout.splitlines(), valid_artists=valid_set)
    counts = {artist: len(grouped.get(artist, [])) for artist in artists}
    return grouped, counts


def list_artist_tracks_live(remote: str, artist: str, retries: int = 5) -> list[str]:
    stdout = run_rclone(
        ["lsf", f"{remote}/{artist}", "-R", "--files-only", "--retries", str(retries)],
        action=f"listar faixas do artista '{artist}'",
        timeout=60.0,
    )
    paths: list[str] = []
    for raw_rel in stdout.splitlines():
        rel = raw_rel.strip().replace("\\", "/").lstrip("/")
        if rel and rel.lower().endswith(AUDIO_EXTENSIONS):
            paths.append(f"{artist}/{rel}")
    paths.sort(key=lambda p: p.casefold())
    return paths


def fetch_tracks_for_artists(
    remote: str,
    selected_artists: list[str],
    cached_files: dict[str, list[str]] | None,
    config: dict,
    log_cb: Callable[[str], None] | None = None,
) -> dict[str, list[str]]:
    if cached_files is not None:
        return {artist: list(cached_files.get(artist, [])) for artist in selected_artists}

    retries = int(config.get("rclone_retries", 5))

    if len(selected_artists) > 12:
        if log_cb:
            log_cb(f"Lendo catalogo completo de {remote} (muitos artistas selecionados)...")
        stdout = run_rclone(
            ["lsf", remote, "-R", "--files-only", "--fast-list", "--retries", str(retries)],
            action=f"listar faixas de '{remote}'",
            timeout=RCLONE_IO_TIMEOUT_SECONDS,
        )
        return group_audio_files_by_artist(stdout.splitlines(), valid_artists=set(selected_artists))

    result: dict[str, list[str]] = {}
    total = len(selected_artists)
    for idx, artist in enumerate(selected_artists, start=1):
        if log_cb:
            log_cb(f"  [{idx}/{total}] Lendo faixas de '{artist}'...")
        result[artist] = list_artist_tracks_live(remote, artist, retries=retries)

    return result


def build_artist_album_tree(artist: str, tracks: list[str]) -> dict:
    """Agrupa caminhos relativos de um artista em álbuns e faixas soltas."""
    albums: dict[str, list[dict]] = {}
    loose_tracks: list[dict] = []

    for rel in sorted(tracks, key=lambda p: p.casefold()):
        clean = rel.strip().replace("\\", "/").lstrip("/")
        parts = clean.split("/")
        filename = parts[-1] if parts else clean
        ext = Path(filename).suffix.lower().lstrip(".")
        item = {
            "path": clean,
            "filename": filename,
            "ext": ext,
        }
        if len(parts) >= 3:
            album_name = "/".join(parts[1:-1])
            albums.setdefault(album_name, []).append(item)
        else:
            loose_tracks.append(item)

    album_list = [
        {"album": alb, "tracks": tlist, "count": len(tlist)}
        for alb, tlist in sorted(albums.items(), key=lambda kv: sort_key_alpha(kv[0]))
    ]
    if loose_tracks:
        album_list.append(
            {"album": "(Faixas Soltas na Raiz)", "tracks": loose_tracks, "count": len(loose_tracks)}
        )

    return {
        "artist": artist,
        "total_tracks": len(tracks),
        "album_count": len(albums),
        "albums": album_list,
    }


def load_catalog_cache(cache_path: Path = CATALOG_CACHE_FILE) -> dict | None:
    if not cache_path.is_file():
        return None
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("artists"), list):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return None


def save_catalog_cache(data: dict, cache_path: Path = CATALOG_CACHE_FILE) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cache_path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp_path, cache_path)


def record_last_download(
    artists: list[str],
    files: list[str],
    query: str = "",
    cache_path: Path = CATALOG_CACHE_FILE,
) -> None:
    """Registra os artistas do último download em catalogo_cache.json e atualiza o cache se existir."""
    clean_artists = sorted({a.strip() for a in artists if a.strip()}, key=sort_key_alpha)
    if not clean_artists:
        return

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cache = load_catalog_cache(cache_path) or {
        "remote": load_remote(),
        "updated_at": now_str,
        "artists": [],
        "counts": {},
        "tracks_by_artist": {},
        "total_artists": 0,
        "total_tracks": 0,
    }

    tracks_by_artist = cache.setdefault("tracks_by_artist", {})
    counts = cache.setdefault("counts", {})
    artists_set = set(cache.get("artists") or [])
    modtimes = cache.setdefault("artist_modtimes", {})

    for rel in files:
        norm_rel = rel.strip().replace("\\", "/").lstrip("/")
        if "/" not in norm_rel:
            continue
        art = norm_rel.split("/", 1)[0]
        artists_set.add(art)
        existing = tracks_by_artist.setdefault(art, [])
        if norm_rel not in existing:
            existing.append(norm_rel)
            existing.sort(key=lambda p: p.casefold())
        counts[art] = len(existing)
        modtimes[art] = now_str

    for art in clean_artists:
        artists_set.add(art)
        modtimes[art] = now_str

    sorted_artists = sorted(artists_set, key=sort_key_alpha)
    cache["artists"] = sorted_artists
    cache["total_artists"] = len(sorted_artists)
    cache["total_tracks"] = sum(int(counts.get(a, 0)) for a in sorted_artists)
    cache["last_download"] = {
        "artists": clean_artists,
        "files": list(files),
        "query": query.strip(),
        "count": len(files),
        "at": now_str,
    }
    save_catalog_cache(cache, cache_path)


def refresh_full_catalog(
    remote: str,
    ignored: frozenset[str] = DEFAULT_IGNORED_FOLDERS,
    config: dict | None = None,
    cache_path: Path = CATALOG_CACHE_FILE,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    """Atualiza lista completa de artistas e faixas direto do Drive e persiste em cache local."""
    cfg = config if config is not None else load_config()
    retries = str(cfg.get("rclone_retries", 5))
    prev_cache = load_catalog_cache(cache_path)

    if log_cb:
        log_cb(f"Listando pastas de artistas em '{remote}' via rclone lsd...")
    artists, modtimes = list_drive_artists_with_modtimes(remote, ignored)
    if log_cb:
        log_cb(f"[OK] {len(artists)} artista(s) encontrado(s). Mapeando todas as faixas...")

    stdout = run_rclone(
        ["lsf", remote, "-R", "--files-only", "--fast-list", "--retries", retries],
        action=f"listar biblioteca completa em '{remote}'",
        timeout=RCLONE_IO_TIMEOUT_SECONDS,
    )
    tracks_by_artist = group_audio_files_by_artist(
        stdout.splitlines(),
        valid_artists=set(artists),
    )
    counts = {artist: len(tracks_by_artist.get(artist, [])) for artist in artists}
    total_tracks = sum(counts.values())

    recent_added: list[str] = []
    if prev_cache:
        prev_artists = set(prev_cache.get("artists") or [])
        prev_counts = prev_cache.get("counts") or {}
        for art in artists:
            if art not in prev_artists or counts.get(art, 0) > int(prev_counts.get(art, 0)):
                recent_added.append(art)
        if not recent_added:
            recent_added = list(prev_cache.get("recent_added_artists") or [])

    payload = {
        "remote": remote,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "artists": artists,
        "counts": counts,
        "tracks_by_artist": tracks_by_artist,
        "artist_modtimes": modtimes,
        "recent_added_artists": recent_added,
        "last_download": (prev_cache or {}).get("last_download"),
        "total_artists": len(artists),
        "total_tracks": total_tracks,
    }
    save_catalog_cache(payload, cache_path)
    if log_cb:
        log_cb(
            f"[SUCESSO] Catalogo atualizado: {len(artists)} artistas, {total_tracks} faixas "
            f"(salvo em {cache_path.name})."
        )
    return payload
