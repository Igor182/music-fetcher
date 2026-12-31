import hashlib
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from core.catalog import BASE_DIR, normalize_artist_key, strip_accents

LYRICS_CACHE_DIR = BASE_DIR / "cache_letras"
LYRICS_TIMEOUT_SECONDS = 8.0
LYRICS_HEADERS = {
    "User-Agent": "MusicFetcherStudio/2.0 (https://github.com/igormelo/music-fetcher)",
    "Accept": "application/json",
}
_LYRICS_LOCK = threading.Lock()

# Limpa prefixos de numero de faixa ("01 - ", "03. ") e sufixos comuns de audio/remaster
_LEADING_TRACK_NUM_RE = re.compile(r"^\s*\d{1,3}\s*[-._–—)\]]+\s*")
_SUFFIX_NOISE_RE = re.compile(
    r"\s*[\(\[](?:official\s*(?:music\s*)?(?:video|audio|lyric\s*video)|"
    r"remaster(?:ed)?(?:\s*\d{4})?|\d{4}\s*remaster(?:ed)?|"
    r"audio|lyrics?|hd|hq|4k|explicit|clean|album\s*version|single\s*version|"
    r"radio\s*edit|bonus\s*track|deluxe(?:\s*edition)?|feat\.?[^)\]]*)[\)\]]",
    re.IGNORECASE,
)
_DASH_REMASTER_RE = re.compile(
    r"\s*[-–—]\s*(?:\d{4}\s*)?(?:remaster(?:ed)?|live(?:\s+at\s+.+)?|ao\s+vivo(?:\s+.+)?|acoustic|acustico|radio\s+edit).*$",
    re.IGNORECASE,
)
_LRC_LINE_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\]")


def clean_title_for_lyrics(raw_title: str) -> str:
    """Remove numeracao inicial e sufixos de remaster/video para melhorar a busca de letras."""
    t = str(raw_title or "").strip()
    if not t:
        return ""
    # Remove extensao de audio caso tenha vindo o nome do arquivo
    t = re.sub(r"\.(?:m4a|mp3|flac|ogg|opus|wav|aac|wma|mp4)$", "", t, flags=re.IGNORECASE)
    t = _LEADING_TRACK_NUM_RE.sub("", t).strip()
    t = _SUFFIX_NOISE_RE.sub("", t).strip()
    t = _DASH_REMASTER_RE.sub("", t).strip()
    t = re.sub(r"\s{2,}", " ", t).strip(" -–—")
    return t or str(raw_title or "").strip()


def clean_album_for_lyrics(raw_album: str) -> str:
    alb = str(raw_album or "").strip()
    if not alb or "faixas soltas" in strip_accents(alb).lower():
        return ""
    alb = re.sub(r"^\s*(?:19|20)\d{2}\s*[-–—]\s*", "", alb).strip()
    alb = _SUFFIX_NOISE_RE.sub("", alb).strip()
    return alb


def parse_lrc_lines(synced_lyrics: str) -> list[dict]:
    """Converte texto LRC ([mm:ss.xx] texto) em lista ordenada de {time, text}."""
    if not synced_lyrics or not isinstance(synced_lyrics, str):
        return []
    parsed: list[dict] = []
    for raw_line in synced_lyrics.splitlines():
        matches = list(_LRC_LINE_RE.finditer(raw_line))
        if not matches:
            continue
        text = _LRC_LINE_RE.sub("", raw_line).strip()
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac = m.group(3) or "0"
            if len(frac) == 1:
                ms = int(frac) * 100
            elif len(frac) == 2:
                ms = int(frac) * 10
            else:
                ms = int(frac[:3])
            ts = round(mins * 60 + secs + ms / 1000.0, 3)
            parsed.append({"time": ts, "text": text})
    parsed.sort(key=lambda item: item["time"])
    return parsed


def _make_lyrics_cache_path(artist: str, title: str, cache_dir: Path = LYRICS_CACHE_DIR) -> Path:
    a_key = normalize_artist_key(artist)
    t_key = normalize_artist_key(clean_title_for_lyrics(title))
    digest = hashlib.sha1(f"{a_key}|{t_key}".encode("utf-8")).hexdigest()[:20]
    slug = re.sub(r"[^a-z0-9]+", "_", f"{a_key}_{t_key}")[:48].strip("_") or "lyrics"
    return cache_dir / f"{slug}_{digest}.json"


def _http_get_json(url: str, timeout: float = LYRICS_TIMEOUT_SECONDS):
    req = urllib.request.Request(url, headers=LYRICS_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None


def _pick_best_lrclib_result(items: list[dict], artist: str, title: str) -> dict | None:
    if not isinstance(items, list) or not items:
        return None
    a_key = normalize_artist_key(artist)
    t_key = normalize_artist_key(title)

    best = None
    best_score = -1
    for item in items:
        if not isinstance(item, dict):
            continue
        has_synced = bool((item.get("syncedLyrics") or "").strip())
        has_plain = bool((item.get("plainLyrics") or "").strip())
        is_inst = bool(item.get("instrumental"))
        if not (has_synced or has_plain or is_inst):
            continue

        it_art = normalize_artist_key(item.get("artistName") or "")
        it_title = normalize_artist_key(item.get("trackName") or "")

        score = 0
        if a_key and it_art == a_key:
            score += 50
        elif a_key and (a_key in it_art or it_art in a_key):
            score += 30
        if t_key and it_title == t_key:
            score += 50
        elif t_key and (t_key in it_title or it_title in t_key):
            score += 30
        if has_synced:
            score += 20
        elif has_plain:
            score += 10

        if score > best_score:
            best_score = score
            best = item

    return best if best_score >= 50 else None


def lookup_lrclib_lyrics(artist: str, title: str, album: str = "", duration: float | None = None) -> dict | None:
    """Consulta a API publica e gratuita LRCLIB (com suporte a letras sincronizadas .lrc)."""
    clean_art = str(artist or "").strip()
    clean_tit = clean_title_for_lyrics(title)
    clean_alb = clean_album_for_lyrics(album)
    if not clean_art or not clean_tit:
        return None

    # 1. Tentativa exata via /api/get
    params: dict[str, str] = {
        "artist_name": clean_art,
        "track_name": clean_tit,
    }
    if clean_alb:
        params["album_name"] = clean_alb
    if duration and duration > 10:
        params["duration"] = str(int(round(duration)))

    exact_url = f"https://lrclib.net/api/get?{urllib.parse.urlencode(params)}"
    exact = _http_get_json(exact_url)
    chosen = exact if isinstance(exact, dict) and (exact.get("syncedLyrics") or exact.get("plainLyrics") or exact.get("instrumental")) else None

    # 2. Busca flexivel via /api/search
    if chosen is None:
        search_params = urllib.parse.urlencode({"artist_name": clean_art, "track_name": clean_tit})
        results = _http_get_json(f"https://lrclib.net/api/search?{search_params}")
        chosen = _pick_best_lrclib_result(results or [], clean_art, clean_tit)

    if chosen is None:
        q_params = urllib.parse.urlencode({"q": f"{clean_art} {clean_tit}"})
        results = _http_get_json(f"https://lrclib.net/api/search?{q_params}")
        chosen = _pick_best_lrclib_result(results or [], clean_art, clean_tit)

    if not chosen:
        return None

    synced_raw = str(chosen.get("syncedLyrics") or "").strip()
    plain_raw = str(chosen.get("plainLyrics") or "").strip()
    lines = parse_lrc_lines(synced_raw) if synced_raw else []
    if not plain_raw and lines:
        plain_raw = "\n".join(line["text"] for line in lines if line["text"])

    return {
        "found": True,
        "instrumental": bool(chosen.get("instrumental")) and not plain_raw and not lines,
        "synced": bool(lines),
        "lines": lines,
        "plain": plain_raw,
        "source": "LRCLIB",
        "matched_artist": str(chosen.get("artistName") or clean_art),
        "matched_title": str(chosen.get("trackName") or clean_tit),
        "matched_album": str(chosen.get("albumName") or clean_alb),
    }


def lookup_lyrics_ovh(artist: str, title: str) -> dict | None:
    """Fallback gratuito via lyrics.ovh (letra simples)."""
    clean_art = str(artist or "").strip()
    clean_tit = clean_title_for_lyrics(title)
    if not clean_art or not clean_tit:
        return None

    url = (
        f"https://api.lyrics.ovh/v1/"
        f"{urllib.parse.quote(clean_art, safe='')}/"
        f"{urllib.parse.quote(clean_tit, safe='')}"
    )
    data = _http_get_json(url, timeout=6.0)
    raw_lyrics = str((data or {}).get("lyrics") or "").strip()
    if not raw_lyrics:
        return None
    # Remove linha inicial "Paroles de la chanson ..." que a API as vezes inclui
    cleaned = re.sub(r"^Paroles de la chanson [^\r\n]+[\r\n]+", "", raw_lyrics, flags=re.IGNORECASE).strip()
    cleaned = cleaned.replace("\r\n", "\n")
    return {
        "found": True,
        "instrumental": False,
        "synced": False,
        "lines": [],
        "plain": cleaned,
        "source": "lyrics.ovh",
        "matched_artist": clean_art,
        "matched_title": clean_tit,
        "matched_album": "",
    }


def get_or_fetch_lyrics(
    artist: str,
    title: str,
    album: str = "",
    duration: float | None = None,
    cache_dir: Path = LYRICS_CACHE_DIR,
    force_refresh: bool = False,
) -> dict:
    """Busca letra (cache local -> LRCLIB sincronizada -> lyrics.ovh) e persiste em cache_letras/."""
    clean_art = str(artist or "").strip()
    clean_tit = clean_title_for_lyrics(title)
    if not clean_art or not clean_tit:
        return {
            "found": False,
            "instrumental": False,
            "synced": False,
            "lines": [],
            "plain": "",
            "source": "",
            "cached": False,
        }

    cache_file = _make_lyrics_cache_path(clean_art, clean_tit, cache_dir=cache_dir)
    if not force_refresh and cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and cached.get("found"):
                cached["cached"] = True
                return cached
        except (OSError, json.JSONDecodeError):
            pass

    result = lookup_lrclib_lyrics(clean_art, clean_tit, album=album, duration=duration)
    if result is None:
        result = lookup_lyrics_ovh(clean_art, clean_tit)

    if result is None:
        return {
            "found": False,
            "instrumental": False,
            "synced": False,
            "lines": [],
            "plain": "",
            "source": "",
            "cached": False,
        }

    result["cached"] = False
    with _LYRICS_LOCK:
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = cache_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, cache_file)
        except OSError:
            pass
    return result
