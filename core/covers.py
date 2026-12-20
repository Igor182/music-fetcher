import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from core.catalog import BASE_DIR, normalize_artist_key, strip_accents

COVERS_CACHE_DIR = BASE_DIR / "cache_capas"
HTTP_TIMEOUT_SECONDS = 8.0
MISS_CACHE_TTL_SECONDS = 7 * 24 * 3600  # 7 dias
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB

COVER_HEADERS = {
    "User-Agent": "MusicFetcherStudio/2.0 (+https://github.com/Igor182/music-fetcher)",
    "Accept": "application/json, image/*;q=0.9",
}

YEAR_PREFIX_RE = re.compile(r"^\s*(?:\[(?:19|20)\d{2}\]|(?:19|20)\d{2})\s*[-–—._:]\s*")
DISC_SUFFIX_RE = re.compile(r"\s*[\(\[]?(?:cd|disc|disco)\s*\d+[\)\]]?\s*$", re.IGNORECASE)
LOOSE_ALBUM_MARKERS = frozenset(
    {
        "(faixas soltas na raiz)",
        "faixas soltas",
        "singles",
        "avulsas",
        "desconhecido",
        "unknown",
        "unknown album",
    }
)

_LOCK_GUARD = threading.Lock()
_KEY_LOCKS: dict[str, threading.Lock] = {}


def _get_key_lock(key: str) -> threading.Lock:
    with _LOCK_GUARD:
        lock = _KEY_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _KEY_LOCKS[key] = lock
        return lock


def clean_album_for_search(album: str) -> str:
    """Remove prefixos de ano ('1991 - Nevermind' -> 'Nevermind') e sufixos de disco."""
    text = str(album or "").strip()
    if not text:
        return ""
    if text.lower() in LOOSE_ALBUM_MARKERS:
        return ""
    # Se houver subpastas (ex: '1991 - Album/CD 1'), pega primeiro segmento relevante
    parts = [p.strip() for p in text.replace("\\", "/").split("/") if p.strip()]
    primary = parts[0] if parts else text
    cleaned = YEAR_PREFIX_RE.sub("", primary).strip()
    cleaned = DISC_SUFFIX_RE.sub("", cleaned).strip()
    if cleaned.lower() in LOOSE_ALBUM_MARKERS:
        return ""
    return cleaned


def make_cover_cache_key(artist: str, album: str = "") -> str:
    """Gera chave deterministica e segura para filesystem a partir de artista e album."""
    art_norm = normalize_artist_key(artist)
    alb_clean = clean_album_for_search(album)
    alb_norm = normalize_artist_key(alb_clean) if alb_clean else ""
    raw_id = f"artist:{art_norm}|album:{alb_norm}"
    digest = hashlib.sha1(raw_id.encode("utf-8")).hexdigest()[:16]
    slug_base = f"{art_norm[:24]}_{alb_norm[:24]}" if alb_norm else art_norm[:32]
    slug = re.sub(r"[^a-z0-9_]+", "", slug_base).strip("_") or "cover"
    return f"{slug}_{digest}"


def _find_cached_cover(cache_dir: Path, key: str) -> tuple[Path, str] | None:
    ext_map = (
        (".jpg", "image/jpeg"),
        (".jpeg", "image/jpeg"),
        (".png", "image/png"),
        (".webp", "image/webp"),
    )
    for ext, mime in ext_map:
        candidate = cache_dir / f"{key}{ext}"
        if candidate.is_file() and candidate.stat().st_size > 0:
            return (candidate, mime)
    return None


def _is_recent_miss(cache_dir: Path, key: str) -> bool:
    miss_file = cache_dir / f"{key}.miss"
    if not miss_file.is_file():
        return False
    try:
        age = time.time() - miss_file.stat().st_mtime
        return age < MISS_CACHE_TTL_SECONDS
    except OSError:
        return False


def _mark_miss(cache_dir: Path, key: str) -> None:
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / f"{key}.miss").write_text("miss\n", encoding="utf-8")
    except OSError:
        pass


def _http_get_json(url: str, timeout: float = HTTP_TIMEOUT_SECONDS) -> dict | None:
    req = urllib.request.Request(url, headers=COVER_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None


def _download_image_bytes(url: str, timeout: float = HTTP_TIMEOUT_SECONDS) -> tuple[bytes, str] | None:
    if not url or not url.startswith(("http://", "https://")):
        return None
    req = urllib.request.Request(url, headers=COVER_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            data = resp.read(MAX_IMAGE_BYTES + 1)
            if not data or len(data) > MAX_IMAGE_BYTES:
                return None
            if content_type not in {"image/jpeg", "image/jpg", "image/png", "image/webp"}:
                if data.startswith(b"\x89PNG"):
                    content_type = "image/png"
                elif data.startswith(b"RIFF") and b"WEBP" in data[:16]:
                    content_type = "image/webp"
                elif data.startswith(b"\xff\xd8"):
                    content_type = "image/jpeg"
                else:
                    return None
            if content_type == "image/jpg":
                content_type = "image/jpeg"
            return (data, content_type)
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


def _is_valid_deezer_image_url(url: str | None) -> bool:
    if not url or not isinstance(url, str):
        return False
    # Deezer retorna URLs com segmento vazio '/artist//' ou '/cover//' quando nao ha imagem real
    if "/images/artist//" in url or "/images/cover//" in url:
        return False
    if "default_artist" in url.lower():
        return False
    return url.startswith(("http://", "https://"))


def _pick_best_artist_match(items: list[dict], target_artist: str, name_getter) -> dict | None:
    target_key = normalize_artist_key(target_artist)
    target_plain = strip_accents(target_artist).lower().strip()
    best = None
    best_score = -1
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(name_getter(item) or "").strip()
        if not name:
            continue
        key = normalize_artist_key(name)
        plain = strip_accents(name).lower().strip()
        score = 0
        if key == target_key and target_key:
            score = 100
        elif plain == target_plain and target_plain:
            score = 95
        elif target_key and (target_key in key or key in target_key):
            score = 60
        else:
            score = 10
        if score > best_score:
            best_score = score
            best = item
    return best if best_score >= 60 else (items[0] if items else None)


def lookup_deezer_cover_url(artist: str, album: str = "") -> str | None:
    """Busca capa de album ou foto de artista na API publica do Deezer (sem chave)."""
    clean_alb = clean_album_for_search(album)
    if clean_alb:
        queries = [
            f'artist:"{artist}" album:"{clean_alb}"',
            f"{artist} {clean_alb}",
        ]
        for q in queries:
            url = f"https://api.deezer.com/search/album?q={urllib.parse.quote(q)}&limit=6"
            data = _http_get_json(url)
            items = (data or {}).get("data") or []
            if not items:
                continue
            target_art_key = normalize_artist_key(artist)
            target_alb_key = normalize_artist_key(clean_alb)
            chosen = None
            for it in items:
                it_art = normalize_artist_key((it.get("artist") or {}).get("name") or "")
                it_alb = normalize_artist_key(it.get("title") or "")
                if target_art_key and target_art_key in it_art and target_alb_key and (
                    target_alb_key in it_alb or it_alb in target_alb_key
                ):
                    chosen = it
                    break
            if chosen is None:
                chosen = items[0]
            for field in ("cover_big", "cover_medium", "cover_xl", "cover"):
                candidate = chosen.get(field)
                if _is_valid_deezer_image_url(candidate):
                    return candidate
        return None

    url = f"https://api.deezer.com/search/artist?q={urllib.parse.quote(artist)}&limit=6"
    data = _http_get_json(url)
    items = (data or {}).get("data") or []
    if not items:
        return None
    chosen = _pick_best_artist_match(items, artist, lambda it: it.get("name"))
    if not chosen:
        return None
    for field in ("picture_big", "picture_medium", "picture_xl", "picture"):
        candidate = chosen.get(field)
        if _is_valid_deezer_image_url(candidate):
            return candidate
    return None


def lookup_itunes_cover_url(artist: str, album: str = "") -> str | None:
    """Fallback na iTunes Search API publica (sem chave)."""
    clean_alb = clean_album_for_search(album)
    term = f"{artist} {clean_alb}".strip() if clean_alb else artist.strip()
    url = (
        "https://itunes.apple.com/search?"
        + urllib.parse.urlencode({"term": term, "entity": "album", "limit": 6})
    )
    data = _http_get_json(url)
    results = (data or {}).get("results") or []
    if not results:
        return None

    target_art_key = normalize_artist_key(artist)
    target_alb_key = normalize_artist_key(clean_alb) if clean_alb else ""

    chosen = None
    for it in results:
        it_art = normalize_artist_key(it.get("artistName") or "")
        it_alb = normalize_artist_key(it.get("collectionName") or "")
        if target_art_key and (target_art_key in it_art or it_art in target_art_key):
            if not target_alb_key or target_alb_key in it_alb or it_alb in target_alb_key:
                chosen = it
                break
    if chosen is None:
        chosen = _pick_best_artist_match(results, artist, lambda it: it.get("artistName"))

    artwork = (chosen or {}).get("artworkUrl100") or (chosen or {}).get("artworkUrl60")
    if not artwork:
        return None
    return re.sub(r"\d+x\d+bb", "400x400bb", str(artwork))


def get_or_fetch_cover(
    artist: str,
    album: str = "",
    cache_dir: Path = COVERS_CACHE_DIR,
) -> tuple[Path, str] | None:
    """
    Retorna (caminho_arquivo, mime_type) do cache local ou busca no Deezer/iTunes e salva em cache_capas/.
    Retorna None se nao encontrar capa (a UI exibe placeholder com iniciais).
    """
    clean_artist = str(artist or "").strip()
    if not clean_artist:
        return None

    clean_alb = clean_album_for_search(album)
    key = make_cover_cache_key(clean_artist, clean_alb)

    cached = _find_cached_cover(cache_dir, key)
    if cached is not None:
        return cached
    if _is_recent_miss(cache_dir, key):
        return None

    lock = _get_key_lock(key)
    with lock:
        cached = _find_cached_cover(cache_dir, key)
        if cached is not None:
            return cached
        if _is_recent_miss(cache_dir, key):
            return None

        img_url = lookup_deezer_cover_url(clean_artist, clean_alb)
        if not img_url:
            img_url = lookup_itunes_cover_url(clean_artist, clean_alb)

        downloaded = _download_image_bytes(img_url) if img_url else None
        if downloaded is None and img_url and "deezer" in img_url.lower():
            # Se a URL do Deezer falhou ao baixar, tenta fallback iTunes
            alt_url = lookup_itunes_cover_url(clean_artist, clean_alb)
            if alt_url:
                downloaded = _download_image_bytes(alt_url)

        if downloaded is None:
            _mark_miss(cache_dir, key)
            return None

        data, mime = downloaded
        ext = ".png" if mime == "image/png" else ".webp" if mime == "image/webp" else ".jpg"
        cache_dir.mkdir(parents=True, exist_ok=True)
        final_path = cache_dir / f"{key}{ext}"
        tmp_path = cache_dir / f"{key}{ext}.tmp"
        try:
            tmp_path.write_bytes(data)
            os.replace(tmp_path, final_path)
            miss_file = cache_dir / f"{key}.miss"
            if miss_file.is_file():
                miss_file.unlink(missing_ok=True)
        except OSError:
            return None

        return (final_path, mime)
