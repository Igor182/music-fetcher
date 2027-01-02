import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from core.catalog import (
    AUDIO_EXTENSIONS,
    BASE_DIR,
    CATALOG_CACHE_FILE,
    SUBPROCESS_NO_WINDOW_FLAGS,
    load_catalog_cache,
    normalize_artist_key,
    strip_accents,
)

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
_EMBEDDED_EXTRACT_SEM = threading.Semaphore(3)
EMBEDDED_HEADER_PROBE_BYTES = 524288  # 512 KB (cobre covr/APIC/Picture no inicio da grande maioria dos arquivos)
_CATALOG_MEM_LOCK = threading.Lock()
_CATALOG_MEM_CACHE: dict = {"path": None, "mtime": None, "data": None}


def _detect_image_mime(data: bytes | None, hint_mime: str = "") -> str | None:
    if not data or len(data) > MAX_IMAGE_BYTES:
        return None
    hint = (hint_mime or "").split(";")[0].strip().lower()
    if hint == "image/jpg":
        hint = "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and b"WEBP" in data[:16]:
        return "image/webp"
    if hint in {"image/jpeg", "image/png", "image/webp"}:
        return hint
    return None


def _get_catalog_cached_fast(catalog_cache_path: Path = CATALOG_CACHE_FILE) -> dict | None:
    try:
        mtime = catalog_cache_path.stat().st_mtime
    except OSError:
        return None
    with _CATALOG_MEM_LOCK:
        if _CATALOG_MEM_CACHE["path"] == catalog_cache_path and _CATALOG_MEM_CACHE["mtime"] == mtime:
            return _CATALOG_MEM_CACHE["data"]
    data = load_catalog_cache(catalog_cache_path)
    with _CATALOG_MEM_LOCK:
        _CATALOG_MEM_CACHE["path"] = catalog_cache_path
        _CATALOG_MEM_CACHE["mtime"] = mtime
        _CATALOG_MEM_CACHE["data"] = data
    return data


def _extract_album_segment_from_rel_path(rel_path: str) -> str:
    clean = str(rel_path or "").strip().replace("\\", "/").lstrip("/")
    parts = [p for p in clean.split("/") if p]
    if len(parts) < 3:
        return ""
    return "/".join(parts[1:-1]).strip()


def find_sample_track_for_album(
    artist: str,
    album: str,
    catalog_cache_path: Path = CATALOG_CACHE_FILE,
    audio_cache_dir: Path | None = None,
) -> str | None:
    """Encontra uma faixa representativa do album no catalogo (priorizando faixas ja em cache_audio/)."""
    clean_art = str(artist or "").strip()
    clean_alb = str(album or "").strip()
    if not clean_art or not clean_alb:
        return None
    if clean_alb.lower() in LOOSE_ALBUM_MARKERS:
        return None

    cache = _get_catalog_cached_fast(catalog_cache_path)
    if not cache:
        return None
    tba: dict[str, list[str]] = cache.get("tracks_by_artist") or {}
    if not tba:
        return None

    tracks = tba.get(clean_art)
    if tracks is None:
        target_art_key = normalize_artist_key(clean_art)
        for name, lst in tba.items():
            if name.casefold() == clean_art.casefold() or normalize_artist_key(name) == target_art_key:
                tracks = lst
                break
    if not tracks:
        return None

    target_raw_low = clean_alb.casefold()
    target_clean_key = normalize_artist_key(clean_album_for_search(clean_alb))

    matches: list[str] = []
    for rel in tracks:
        norm_rel = str(rel or "").strip().replace("\\", "/").lstrip("/")
        if not norm_rel.lower().endswith(AUDIO_EXTENSIONS):
            continue
        seg = _extract_album_segment_from_rel_path(norm_rel)
        if not seg:
            continue
        if seg.casefold() == target_raw_low:
            matches.append(norm_rel)
            continue
        if target_clean_key and normalize_artist_key(clean_album_for_search(seg)) == target_clean_key:
            matches.append(norm_rel)

    if not matches:
        return None

    if audio_cache_dir is not None:
        try:
            from core.audio_cache import get_cached_audio_path

            for rel in matches:
                if get_cached_audio_path(rel, cache_dir=audio_cache_dir, touch=False) is not None:
                    return rel
        except Exception:
            pass

    return matches[0]


def extract_embedded_cover_from_file(file_path: Path) -> tuple[bytes, str] | None:
    """Extrai a capa embutida (covr/APIC/FLAC Picture/Vorbis) de um arquivo de audio local via mutagen."""
    if not file_path or not file_path.is_file():
        return None
    ext = file_path.suffix.lower()

    # 1. MP4 / M4A / ALAC (atomo covr)
    if ext in {".m4a", ".mp4", ".alac", ".aac"}:
        try:
            from mutagen.mp4 import MP4, MP4Cover

            audio = MP4(str(file_path))
            covr = audio.tags.get("covr") if audio.tags else None
            if covr:
                first = covr[0]
                raw = bytes(first)
                hint = "image/png" if getattr(first, "imageformat", None) == MP4Cover.FORMAT_PNG else "image/jpeg"
                mime = _detect_image_mime(raw, hint)
                if mime:
                    return (raw, mime)
        except Exception:
            pass

    # 2. MP3 (frames ID3 APIC)
    if ext == ".mp3":
        try:
            from mutagen.id3 import ID3

            tags = ID3(str(file_path))
            apics = [f for f in tags.values() if getattr(f, "FrameID", "") == "APIC" and getattr(f, "data", None)]
            if apics:
                # Prioriza capa frontal (type == 3)
                apics.sort(key=lambda f: 0 if getattr(f, "type", 0) == 3 else 1)
                chosen = apics[0]
                raw = bytes(chosen.data)
                mime = _detect_image_mime(raw, getattr(chosen, "mime", ""))
                if mime:
                    return (raw, mime)
        except Exception:
            pass

    # 3. FLAC (blocos PICTURE)
    if ext == ".flac":
        try:
            from mutagen.flac import FLAC

            audio = FLAC(str(file_path))
            pics = list(getattr(audio, "pictures", None) or [])
            if pics:
                pics.sort(key=lambda p: 0 if getattr(p, "type", 0) == 3 else 1)
                chosen = pics[0]
                raw = bytes(chosen.data)
                mime = _detect_image_mime(raw, getattr(chosen, "mime", ""))
                if mime:
                    return (raw, mime)
        except Exception:
            pass

    # 4. Generico (OGG / Opus metadata_block_picture, WMA, etc.)
    try:
        import mutagen
        from mutagen.flac import Picture

        audio = mutagen.File(str(file_path))
        if audio is None:
            return None
        pics = list(getattr(audio, "pictures", None) or [])
        if pics:
            raw = bytes(pics[0].data)
            mime = _detect_image_mime(raw, getattr(pics[0], "mime", ""))
            if mime:
                return (raw, mime)
        tags = getattr(audio, "tags", None)
        if tags:
            b64_list = tags.get("metadata_block_picture") or tags.get("METADATA_BLOCK_PICTURE")
            if b64_list:
                pic = Picture(base64.b64decode(b64_list[0]))
                raw = bytes(pic.data)
                mime = _detect_image_mime(raw, getattr(pic, "mime", ""))
                if mime:
                    return (raw, mime)
            covr = tags.get("covr")
            if covr:
                raw = bytes(covr[0])
                mime = _detect_image_mime(raw)
                if mime:
                    return (raw, mime)
    except Exception:
        pass

    return None


def _download_track_head_for_cover(remote: str, rel_path: str, dest_path: Path, count: int = EMBEDDED_HEADER_PROBE_BYTES) -> bool:
    """Le apenas os primeiros 512 KB da faixa no Drive via rclone cat --count (muito mais rapido que baixar a musica inteira)."""
    if not remote or not rel_path:
        return False
    startupinfo = None
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
    try:
        res = subprocess.run(
            ["rclone", "cat", f"{remote}/{rel_path}", "--count", str(int(count)), "--retries", "1"],
            capture_output=True,
            timeout=10.0,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
            startupinfo=startupinfo,
        )
        if res.returncode == 0 and res.stdout:
            dest_path.write_bytes(res.stdout)
            return True
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass
    return False


def _download_track_temp_for_cover(remote: str, rel_path: str, dest_path: Path) -> bool:
    """Fallback: baixa temporariamente a faixa completa via rclone copyto quando o atomo moov estiver no final do arquivo."""
    if not remote or not rel_path:
        return False
    startupinfo = None
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
    try:
        res = subprocess.run(
            ["rclone", "copyto", f"{remote}/{rel_path}", str(dest_path), "--retries", "1"],
            capture_output=True,
            timeout=18.0,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
            startupinfo=startupinfo,
        )
        return res.returncode == 0 and dest_path.is_file() and dest_path.stat().st_size > 0
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False


def extract_embedded_cover_for_album(
    artist: str,
    album: str,
    *,
    remote: str | None = None,
    audio_cache_dir: Path | None = None,
    catalog_cache_path: Path | None = None,
) -> tuple[bytes, str] | None:
    """
    Tenta extrair a capa embutida (covr/APIC/Picture) de uma faixa do album.
    1) Usa cache_audio/ imediatamente se ja estiver em disco.
    2) Tenta leitura rapida dos primeiros 512 KB via rclone cat --count (instante).
    3) So baixa o arquivo completo se os metadados estiverem no final do arquivo.
    """
    cat_path = catalog_cache_path if catalog_cache_path is not None else CATALOG_CACHE_FILE
    rel_path = find_sample_track_for_album(
        artist,
        album,
        catalog_cache_path=cat_path,
        audio_cache_dir=audio_cache_dir,
    )
    if not rel_path:
        return None

    # 1. Se a faixa ja esta em cache_audio/, extrai instantaneamente do disco
    if audio_cache_dir is not None:
        try:
            from core.audio_cache import get_cached_audio_path

            cached_audio = get_cached_audio_path(rel_path, cache_dir=audio_cache_dir, touch=False)
            if cached_audio is not None:
                embedded = extract_embedded_cover_from_file(cached_audio)
                if embedded is not None:
                    return embedded
        except Exception:
            pass

    # 2. Caso contrario, tenta leitura rapida do cabecalho (512 KB) e fallback para arquivo inteiro
    if not remote:
        return None

    ext = Path(rel_path).suffix.lower() or ".m4a"
    tmp_path = Path(tempfile.gettempdir()) / f"mf_cov_{uuid.uuid4().hex[:10]}{ext}"
    with _EMBEDDED_EXTRACT_SEM:
        try:
            if _download_track_head_for_cover(remote, rel_path, tmp_path):
                embedded = extract_embedded_cover_from_file(tmp_path)
                if embedded is not None:
                    return embedded
            if _download_track_temp_for_cover(remote, rel_path, tmp_path):
                return extract_embedded_cover_from_file(tmp_path)
        finally:
            try:
                if tmp_path.is_file():
                    tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    return None


def invalidate_cover_cache(artist: str, album: str = "", cache_dir: Path = COVERS_CACHE_DIR) -> None:
    """Remove do cache_capas/ a capa (ou marcador .miss) de um artista/album especifico."""
    if not artist or not cache_dir.is_dir():
        return
    keys = {make_cover_cache_key(artist, clean_album_for_search(album))}
    if album:
        keys.add(make_cover_cache_key(artist, album))
    for key in keys:
        for ext in (".jpg", ".jpeg", ".png", ".webp", ".miss"):
            p = cache_dir / f"{key}{ext}"
            try:
                if p.is_file():
                    p.unlink(missing_ok=True)
            except OSError:
                pass


def save_cover_bytes_to_cache(
    artist: str,
    album: str,
    data: bytes,
    mime: str = "",
    cache_dir: Path = COVERS_CACHE_DIR,
) -> Path | None:
    """Grava (sobrescrevendo) a capa de um artista/album diretamente em cache_capas/."""
    detected = _detect_image_mime(data, mime)
    if not artist or not data or not detected:
        return None
    invalidate_cover_cache(artist, album, cache_dir=cache_dir)
    key = make_cover_cache_key(artist, clean_album_for_search(album))
    ext = ".png" if detected == "image/png" else (".webp" if detected == "image/webp" else ".jpg")
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        final_path = cache_dir / f"{key}{ext}"
        tmp_path = cache_dir / f"{key}{ext}.tmp"
        tmp_path.write_bytes(data)
        os.replace(tmp_path, final_path)
        return final_path
    except OSError:
        return None


def clear_album_covers_cache(cache_dir: Path = COVERS_CACHE_DIR) -> int:
    """
    Remove capas de albuns antigas (e marcadores .miss) de cache_capas/,
    preservando fotos de artistas (que tem apenas 1 underscore antes do hash).
    """
    if not cache_dir.is_dir():
        return 0
    album_file_re = re.compile(r"^[a-z0-9]+_[a-z0-9]+_[0-9a-f]{16}\.(?:jpg|jpeg|png|webp|miss)$", re.IGNORECASE)
    removed = 0
    for entry in cache_dir.iterdir():
        if not entry.is_file():
            continue
        if album_file_re.match(entry.name) or entry.suffix.lower() == ".miss":
            try:
                entry.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed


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


def _albums_match_strict(target_album: str, candidate_album: str) -> bool:
    """Verifica se o titulo do album retornado pela API realmente corresponde ao album pedido."""
    t_key = normalize_artist_key(clean_album_for_search(target_album))
    c_key = normalize_artist_key(clean_album_for_search(candidate_album))
    if not t_key or not c_key:
        return False
    if t_key == c_key:
        return True
    # Aceita contencao apenas quando a parte menor tem tamanho significativo (evita falsos positivos curtos)
    shorter, longer = (t_key, c_key) if len(t_key) <= len(c_key) else (c_key, t_key)
    if len(shorter) >= 4 and shorter in longer:
        return True
    # Comparacao por tokens significativos
    t_tokens = {w for w in re.findall(r"[a-z0-9]+", strip_accents(clean_album_for_search(target_album)).lower()) if len(w) >= 2}
    c_tokens = {w for w in re.findall(r"[a-z0-9]+", strip_accents(clean_album_for_search(candidate_album)).lower()) if len(w) >= 2}
    if not t_tokens or not c_tokens:
        return False
    overlap = len(t_tokens & c_tokens)
    return overlap >= max(1, int(len(t_tokens) * 0.7)) and overlap >= max(1, int(len(c_tokens) * 0.5))


def lookup_deezer_cover_url(artist: str, album: str = "") -> str | None:
    """Busca capa de album ou foto de artista na API publica do Deezer (sem chave)."""
    clean_alb = clean_album_for_search(album)
    if clean_alb:
        queries = [
            f'artist:"{artist}" album:"{clean_alb}"',
            f"{artist} {clean_alb}",
        ]
        target_art_key = _artist_match_key(artist)
        for q in queries:
            url = f"https://api.deezer.com/search/album?q={urllib.parse.quote(q)}&limit=8"
            data = _http_get_json(url)
            items = (data or {}).get("data") or []
            if not items:
                continue
            chosen = None
            for it in items:
                it_art = _artist_match_key((it.get("artist") or {}).get("name") or "")
                it_alb = str(it.get("title") or "")
                art_ok = bool(target_art_key and it_art and (target_art_key == it_art or target_art_key in it_art or it_art in target_art_key))
                if art_ok and _albums_match_strict(clean_alb, it_alb):
                    chosen = it
                    break
            # Nunca faz fallback para items[0] ou capa generica do artista se o album nao deu match
            if chosen is None:
                continue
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
        + urllib.parse.urlencode({"term": term, "entity": "album", "limit": 8})
    )
    data = _http_get_json(url)
    results = (data or {}).get("results") or []
    if not results:
        return None

    target_art_key = _artist_match_key(artist)

    chosen = None
    for it in results:
        it_art = _artist_match_key(it.get("artistName") or "")
        it_alb = str(it.get("collectionName") or "")
        art_ok = bool(target_art_key and it_art and (target_art_key == it_art or target_art_key in it_art or it_art in target_art_key))
        if art_ok:
            if not clean_alb or _albums_match_strict(clean_alb, it_alb):
                chosen = it
                break
    # Se um album especifico foi pedido e nenhum resultado deu match real, NAO faz fallback generico para artista
    if chosen is None and not clean_alb:
        chosen = _pick_best_artist_match(results, artist, lambda it: it.get("artistName"))

    artwork = (chosen or {}).get("artworkUrl100") or (chosen or {}).get("artworkUrl60")
    if not artwork:
        return None
    return re.sub(r"\d+x\d+bb", "400x400bb", str(artwork))


def get_or_fetch_cover(
    artist: str,
    album: str = "",
    cache_dir: Path = COVERS_CACHE_DIR,
    *,
    remote: str | None = None,
    audio_cache_dir: Path | None = None,
    catalog_cache_path: Path | None = None,
) -> tuple[Path, str] | None:
    """
    Retorna (caminho_arquivo, mime_type) do cache local.
    Para albuns, tenta PRIMEIRO extrair a capa embutida (covr/APIC/Picture) de uma faixa do album;
    so recorre a API da Deezer/iTunes se o arquivo nao tiver capa embutida (sem fallback generico de artista).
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

        downloaded: tuple[bytes, str] | None = None

        # 1. Prioridade maxima para albuns: extrair a capa real embutida no arquivo de audio do Drive/cache
        if clean_alb:
            downloaded = extract_embedded_cover_for_album(
                clean_artist,
                album,
                remote=remote,
                audio_cache_dir=audio_cache_dir,
                catalog_cache_path=catalog_cache_path,
            )

        # 2. Fallback para API externa (Deezer/iTunes) somente se nao houver capa embutida
        if downloaded is None:
            img_url = lookup_deezer_cover_url(clean_artist, clean_alb)
            if not img_url:
                img_url = lookup_itunes_cover_url(clean_artist, clean_alb)

            downloaded = _download_image_bytes(img_url) if img_url else None
            if downloaded is None and img_url and "deezer" in img_url.lower():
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


TRACK_NOISE_SUFFIX_RE = re.compile(
    r"\s*(?:"
    r"[-–—]\s*(?:\d{4}\s*)?(?:remaster(?:ed)?(?:\s*\d{4})?|radio\s+edit|album\s+version|single\s+version|mono|stereo|deluxe|bonus\s+track|explicit|clean|ao\s+vivo|live|ac[uú]stico|unplugged).*$|"
    r"[\(\[]\s*(?:\d{4}\s*)?(?:remaster(?:ed)?(?:\s*\d{4})?|official\s+(?:audio|video|lyric\s+video|music\s+video)|music\s+video|videoclipe|clipe?\s*oficial|lyrics?|audio|hd|hq|ao\s+vivo[^)\]]*|live[^)\]]*|ac[uú]stico[^)\]]*|unplugged[^)\]]*|feat\.?[^)\]]*|ft\.?[^)\]]*)\s*[\)\]]"
    r")",
    re.IGNORECASE,
)
LEADING_TRACK_PREFIX_RE = re.compile(r"^\s*\d{1,3}\s*[-._)]\s+")
COMPILATION_MARKERS = (
    "greatest hits",
    "best of",
    "karaoke",
    "tribute",
    "lullaby",
    "this is ",
    "essential ",
    "anthology",
    "ultimate ",
    "collection",
    "hits of",
    "now that's what i call",
    "workout",
    "party hits",
    "soundtrack",
    "live at ",
    "live in ",
    "unplugged",
    "private investigations",
    "very best",
    "gold",
    "rock classics",
    "classic rock",
    "rock and roll",
    "rock & roll",
    "80s ",
    "90s ",
    "70s ",
    "anniversary",
    "super deluxe",
    "expanded edition",
)
PLAYLIST_TITLE_RE = re.compile(
    r"^(?:this\s+is\s+|top\s+\d+|best\s+of\s+|all\s+out\s+\d+s|spotify\s+downloads?$)",
    re.IGNORECASE,
)


def is_likely_playlist_name(name: str, artist_hint: str = "") -> bool:
    """Detecta nomes tipicos de playlists do Spotify sem confundir com albuns reais (ex: 'This Is War')."""
    text = str(name or "").strip()
    if not text:
        return True
    low = text.lower()
    if low in {"spotify", "spotify downloads", "spotify download"}:
        return True
    if re.match(r"^(?:top\s+\d+|all\s+out\s+\d+s)\b", low):
        return True
    m_this = re.match(r"^this\s+is\s+(.+)$", text, re.IGNORECASE)
    if m_this:
        subject = m_this.group(1).strip()
        # Se temos artista, so e playlist 'This Is <Artista>' se bater com o artista!
        if artist_hint:
            a_key = normalize_artist_key(artist_hint)
            s_key = normalize_artist_key(subject)
            return bool(a_key and s_key and (a_key == s_key or a_key in s_key or s_key in a_key))
        # Sem artist_hint (ex: checando pasta raiz de artista), 'This Is ...' nunca e nome de artista real
        return True
    return False


def _artist_match_key(name: str) -> str:
    """Normaliza nome de artista tratando '&' e 'and' como equivalentes."""
    text = re.sub(r"\band\b", "&", strip_accents(str(name or "")).lower())
    return re.sub(r"[^a-z0-9]+", "", text)


def clean_track_title_for_lookup(title: str) -> str:
    """Remove numeracao inicial e sufixos como '- Remastered 1996' ou '(Official Audio)' para busca em APIs."""
    text = LEADING_TRACK_PREFIX_RE.sub("", str(title or "").strip())
    # Remove extensao se houver
    text = re.sub(r"\.(?:m4a|mp3|flac|opus|ogg|wav|aac)$", "", text, flags=re.IGNORECASE).strip()
    cleaned = TRACK_NOISE_SUFFIX_RE.sub("", text).strip(" -–—")
    return cleaned or text


def _score_track_candidate(
    cand_artist: str,
    cand_title: str,
    cand_album: str,
    target_artist: str,
    target_title: str,
) -> int:
    t_art = _artist_match_key(target_artist)
    t_tit = normalize_artist_key(target_title)
    c_art = _artist_match_key(cand_artist)
    c_tit = normalize_artist_key(cand_title)
    c_alb_low = strip_accents(cand_album).lower()

    score = 0
    if t_art and c_art:
        if c_art == t_art:
            score += 130
        elif t_art in c_art or c_art in t_art:
            score += 95
        else:
            # Rejeita fortemente covers de outros artistas quando o artista original e conhecido
            score -= 220

    if t_tit and c_tit:
        if c_tit == t_tit:
            score += 120
        elif t_tit in c_tit or c_tit in t_tit:
            score += 75
        else:
            score -= 50

    if cand_album and not is_likely_playlist_name(cand_album, artist_hint=cand_artist or target_artist):
        score += 15
    if t_tit and normalize_artist_key(cand_album) == t_tit:
        score += 20
    if any(m in c_alb_low for m in COMPILATION_MARKERS):
        score -= 70
    if "remaster" in c_alb_low or "deluxe" in c_alb_low:
        score -= 10

    return score


def _save_cover_to_cache_if_needed(
    artist: str,
    album: str,
    data: bytes,
    mime: str,
    cache_dir: Path = COVERS_CACHE_DIR,
) -> None:
    if not artist or not data:
        return
    try:
        key = make_cover_cache_key(artist, album)
        if _find_cached_cover(cache_dir, key) is not None:
            return
        ext = ".png" if mime == "image/png" else ".jpg"
        cache_dir.mkdir(parents=True, exist_ok=True)
        final_path = cache_dir / f"{key}{ext}"
        tmp_path = cache_dir / f"{key}{ext}.tmp"
        tmp_path.write_bytes(data)
        os.replace(tmp_path, final_path)
    except OSError:
        pass


def lookup_track_metadata_deezer(artist: str, title: str) -> dict | None:
    """Consulta a API publica do Deezer para obter artista, album, ano, faixa e capa em alta resolucao."""
    clean_title = clean_track_title_for_lookup(title)
    clean_artist = "" if is_likely_playlist_name(artist) else str(artist or "").strip()

    queries: list[str] = []
    if clean_artist and clean_title:
        queries.append(f'artist:"{clean_artist}" track:"{clean_title}"')
        queries.append(f"{clean_artist} {clean_title}")
    elif clean_title:
        queries.append(clean_title)

    best_item = None
    best_score = -999
    for q in queries:
        url = f"https://api.deezer.com/search/track?q={urllib.parse.quote(q)}&limit=10"
        data = _http_get_json(url)
        items = (data or {}).get("data") or []
        for it in items:
            if not isinstance(it, dict):
                continue
            cand_art = str((it.get("artist") or {}).get("name") or "").strip()
            cand_tit = str(it.get("title") or "").strip()
            cand_alb = str((it.get("album") or {}).get("title") or "").strip()
            sc = _score_track_candidate(cand_art, cand_tit, cand_alb, clean_artist, clean_title)
            if sc > best_score:
                best_score = sc
                best_item = it
        if best_score >= 180:
            break

    if not best_item or best_score < 60:
        return None

    # Busca detalhes completos da faixa para obter release_date e track_position oficiais
    track_id = best_item.get("id")
    detail = None
    if track_id:
        detail = _http_get_json(f"https://api.deezer.com/track/{track_id}")
    src = detail if isinstance(detail, dict) and detail.get("id") else best_item

    art_name = str((src.get("artist") or best_item.get("artist") or {}).get("name") or clean_artist).strip()
    alb_obj = src.get("album") or best_item.get("album") or {}
    alb_name = str(alb_obj.get("title") or "").strip()
    track_title = str(src.get("title") or best_item.get("title") or clean_title).strip()

    rel_date = str(src.get("release_date") or alb_obj.get("release_date") or "")
    m_year = re.search(r"(19|20)\d{2}", rel_date)
    year = m_year.group(0) if m_year else ""

    track_pos = src.get("track_position")
    track_num = int(track_pos) if isinstance(track_pos, int) and track_pos > 0 else None

    cover_url = None
    for field in ("cover_xl", "cover_big", "cover_medium", "cover"):
        cand_url = alb_obj.get(field) or (best_item.get("album") or {}).get(field)
        if _is_valid_deezer_image_url(cand_url):
            cover_url = cand_url
            break

    return {
        "artist": art_name,
        "album_artist": art_name,
        "album": alb_name,
        "title": track_title,
        "year": year,
        "track": track_num,
        "cover_url": cover_url,
        "source": "deezer",
    }


def lookup_track_metadata_itunes(artist: str, title: str) -> dict | None:
    """Consulta a iTunes Search API publica (sem chave) para obter artista, album, ano, faixa e capa 600x600."""
    clean_title = clean_track_title_for_lookup(title)
    clean_artist = "" if is_likely_playlist_name(artist) else str(artist or "").strip()
    term = f"{clean_artist} {clean_title}".strip()
    if not term:
        return None

    url = (
        "https://itunes.apple.com/search?"
        + urllib.parse.urlencode({"term": term, "entity": "song", "limit": 10})
    )
    data = _http_get_json(url)
    results = (data or {}).get("results") or []
    if not results:
        return None

    best_item = None
    best_score = -999
    for it in results:
        if not isinstance(it, dict):
            continue
        cand_art = str(it.get("artistName") or "").strip()
        cand_tit = str(it.get("trackName") or "").strip()
        cand_alb = str(it.get("collectionName") or "").strip()
        sc = _score_track_candidate(cand_art, cand_tit, cand_alb, clean_artist, clean_title)
        coll_artist = str(it.get("collectionArtistName") or "").strip().lower()
        if "various artists" in coll_artist:
            sc -= 90
        track_count = it.get("trackCount")
        if isinstance(track_count, int) and track_count > 22:
            sc -= 25
        rel_date = str(it.get("releaseDate") or "")
        m_y = re.search(r"(19|20)\d{2}", rel_date)
        if m_y:
            # Pequeno bonus para lancamentos originais mais antigos em empate de album de estudio
            yr = int(m_y.group(0))
            if 1950 <= yr <= 2026:
                sc += max(0, (2026 - yr) // 4)
        if sc > best_score:
            best_score = sc
            best_item = it

    if not best_item or best_score < 60:
        return None

    art_name = str(best_item.get("artistName") or clean_artist).strip()
    alb_name = str(best_item.get("collectionName") or "").strip()
    alb_name = re.sub(r"\s*-\s*(?:Single|EP)\s*$", "", alb_name, flags=re.IGNORECASE).strip() or alb_name
    track_title = str(best_item.get("trackName") or clean_title).strip()

    rel_date = str(best_item.get("releaseDate") or "")
    m_year = re.search(r"(19|20)\d{2}", rel_date)
    year = m_year.group(0) if m_year else ""

    track_num_raw = best_item.get("trackNumber")
    track_num = int(track_num_raw) if isinstance(track_num_raw, int) and track_num_raw > 0 else None

    artwork = best_item.get("artworkUrl100") or best_item.get("artworkUrl60")
    cover_url = re.sub(r"\d+x\d+bb", "600x600bb", str(artwork)) if artwork else None

    return {
        "artist": art_name,
        "album_artist": art_name,
        "album": alb_name,
        "title": track_title,
        "year": year,
        "track": track_num,
        "cover_url": cover_url,
        "source": "itunes",
    }


def lookup_track_metadata(
    artist: str,
    title: str,
    download_cover: bool = True,
    cache_dir: Path = COVERS_CACHE_DIR,
) -> dict | None:
    """
    Enriquece metadados oficiais de uma faixa via Deezer (com fallback/complemento iTunes):
    retorna artist, album_artist, album, title, year, track, cover_url, cover_bytes e cover_is_png.
    """
    dz_meta = lookup_track_metadata_deezer(artist, title)
    # Se Deezer retornou coletanea/ausente ou sem album/ano, consulta iTunes que distingue Various Artists e ano original
    dz_alb_low = strip_accents((dz_meta or {}).get("album") or "").lower()
    dz_looks_comp = any(m in dz_alb_low for m in COMPILATION_MARKERS) or (
        isinstance((dz_meta or {}).get("track"), int) and (dz_meta or {}).get("track", 0) > 20
    )

    if dz_meta is None or dz_looks_comp or not dz_meta.get("album") or not dz_meta.get("year"):
        it_meta = lookup_track_metadata_itunes(artist or (dz_meta or {}).get("artist", ""), title)
    else:
        it_meta = None

    if dz_meta is None:
        meta = it_meta
    elif it_meta is not None and dz_looks_comp:
        it_alb_low = strip_accents(it_meta.get("album") or "").lower()
        meta = it_meta if not any(m in it_alb_low for m in COMPILATION_MARKERS) else dz_meta
    else:
        meta = dz_meta
        if it_meta:
            if not meta.get("album") and it_meta.get("album"):
                meta["album"] = it_meta["album"]
            if not meta.get("year") and it_meta.get("year"):
                meta["year"] = it_meta["year"]
            if not meta.get("track") and it_meta.get("track"):
                meta["track"] = it_meta["track"]
            if not meta.get("cover_url") and it_meta.get("cover_url"):
                meta["cover_url"] = it_meta["cover_url"]

    if meta is None:
        return None

    meta["cover_bytes"] = None
    meta["cover_is_png"] = False

    if download_cover and meta.get("cover_url"):
        downloaded = _download_image_bytes(meta["cover_url"])
        if downloaded is None:
            # Tenta capa alternativa via iTunes/Deezer cover lookup
            alt_url = lookup_itunes_cover_url(meta["artist"], meta.get("album") or "")
            if alt_url:
                downloaded = _download_image_bytes(alt_url)
        if downloaded is not None:
            img_bytes, mime = downloaded
            if mime in {"image/jpeg", "image/png"}:
                meta["cover_bytes"] = img_bytes
                meta["cover_is_png"] = mime == "image/png"
                _save_cover_to_cache_if_needed(
                    meta["artist"],
                    meta.get("album") or "",
                    img_bytes,
                    mime,
                    cache_dir=cache_dir,
                )

    return meta


def search_cover_candidates_online(
    artist: str = "",
    title: str = "",
    album: str = "",
    limit: int = 6,
) -> list[dict]:
    """
    Busca opcoes de capa na internet (Deezer + iTunes) a partir dos metadados da faixa
    (artista, titulo e/ou album) para escolha do usuario na UI.
    """
    clean_art = "" if is_likely_playlist_name(artist) else str(artist or "").strip()
    clean_tit = clean_track_title_for_lookup(title) if title else ""
    clean_alb = clean_album_for_search(album) if album else ""

    if not (clean_art or clean_tit or clean_alb):
        return []

    candidates: list[dict] = []
    seen_urls: set[str] = set()

    def _add(url: str | None, alb_name: str, art_name: str, track_name: str, source: str) -> None:
        if not url or len(candidates) >= limit:
            return
        u = str(url).strip()
        if not u.startswith(("http://", "https://")) or u in seen_urls:
            return
        seen_urls.add(u)
        candidates.append(
            {
                "cover_url": u,
                "album": str(alb_name or "").strip(),
                "artist": str(art_name or "").strip(),
                "title": str(track_name or "").strip(),
                "source": source,
            }
        )

    # 1. Busca por album no Deezer (quando album informado)
    if clean_alb:
        q_alb = f'artist:"{clean_art}" album:"{clean_alb}"' if clean_art else clean_alb
        dz_alb = _http_get_json(f"https://api.deezer.com/search/album?q={urllib.parse.quote(q_alb)}&limit=6")
        for it in (dz_alb or {}).get("data") or []:
            if not isinstance(it, dict):
                continue
            c_url = None
            for f in ("cover_xl", "cover_big", "cover_medium"):
                if _is_valid_deezer_image_url(it.get(f)):
                    c_url = it[f]
                    break
            _add(
                c_url,
                it.get("title") or "",
                (it.get("artist") or {}).get("name") or clean_art,
                clean_tit,
                "Deezer",
            )

    # 2. Busca por faixa no Deezer (quando titulo informado)
    if clean_tit and len(candidates) < limit:
        q_tr = f'artist:"{clean_art}" track:"{clean_tit}"' if clean_art else clean_tit
        dz_tr = _http_get_json(f"https://api.deezer.com/search/track?q={urllib.parse.quote(q_tr)}&limit=8")
        for it in (dz_tr or {}).get("data") or []:
            if not isinstance(it, dict):
                continue
            alb_obj = it.get("album") or {}
            c_url = None
            for f in ("cover_xl", "cover_big", "cover_medium"):
                if _is_valid_deezer_image_url(alb_obj.get(f)):
                    c_url = alb_obj[f]
                    break
            _add(
                c_url,
                alb_obj.get("title") or "",
                (it.get("artist") or {}).get("name") or clean_art,
                it.get("title") or clean_tit,
                "Deezer",
            )

    # 3. Complemento via iTunes Search API (song / album)
    if len(candidates) < limit:
        term = " ".join(p for p in (clean_art, clean_tit or clean_alb) if p).strip()
        entity = "song" if clean_tit else "album"
        it_url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
            {"term": term, "entity": entity, "limit": 8}
        )
        it_data = _http_get_json(it_url)
        for it in (it_data or {}).get("results") or []:
            if not isinstance(it, dict):
                continue
            art_url = it.get("artworkUrl100") or it.get("artworkUrl60")
            if not art_url:
                continue
            hi_url = re.sub(r"\d+x\d+bb", "600x600bb", str(art_url))
            _add(
                hi_url,
                it.get("collectionName") or "",
                it.get("artistName") or clean_art,
                it.get("trackName") or clean_tit,
                "iTunes",
            )

    return candidates[:limit]


# --- Resolucao e cache persistente de Ano de Lancamento de Albuns ---

ALBUM_YEARS_CACHE_FILE = BASE_DIR / "album_years_cache.json"
_ALBUM_YEARS_LOCK = threading.Lock()
_YEAR_4_RE = re.compile(r"\b((?:19|20)\d{2})\b")


def _is_loose_album_name(album: str) -> bool:
    low = strip_accents(str(album or "")).lower().strip()
    return not low or "faixas soltas" in low


def _extract_year_from_string(text: str) -> str:
    m = _YEAR_4_RE.search(str(text or ""))
    if not m:
        return ""
    year = int(m.group(1))
    if 1900 <= year <= 2099:
        return str(year)
    return ""


def _make_album_year_key(artist: str, album: str) -> str:
    a_key = normalize_artist_key(artist)
    alb_key = normalize_artist_key(clean_album_for_search(album) or album)
    return f"{a_key}|{alb_key}"


def load_album_years_cache(cache_path: Path = ALBUM_YEARS_CACHE_FILE) -> dict[str, str]:
    with _ALBUM_YEARS_LOCK:
        if not cache_path.is_file():
            return {}
        try:
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(k): str(v) for k, v in raw.items() if isinstance(k, str)}


def _save_album_year_entry(key: str, year: str, cache_path: Path = ALBUM_YEARS_CACHE_FILE) -> None:
    if not key:
        return
    with _ALBUM_YEARS_LOCK:
        data: dict[str, str] = {}
        if cache_path.is_file():
            try:
                raw = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data = {str(k): str(v) for k, v in raw.items() if isinstance(k, str)}
            except (OSError, json.JSONDecodeError):
                data = {}
        data[key] = year
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, cache_path)
        except OSError:
            pass


def save_album_year_cache_entry(
    artist: str,
    album: str,
    year: str,
    cache_path: Path = ALBUM_YEARS_CACHE_FILE,
) -> None:
    """Salva o ano de um album no cache persistente album_years_cache.json."""
    clean_alb = str(album or "").strip()
    if not artist or not clean_alb or _is_loose_album_name(clean_alb):
        return
    clean_yr = _extract_year_from_string(str(year or ""))
    if not clean_yr:
        return
    key = _make_album_year_key(artist, clean_alb)
    _save_album_year_entry(key, clean_yr, cache_path=cache_path)


def get_cached_album_year(
    artist: str,
    album: str,
    cache_path: Path = ALBUM_YEARS_CACHE_FILE,
    preloaded: dict[str, str] | None = None,
) -> str | None:
    """Retorna ano ja conhecido (pasta ou cache em disco) sem fazer rede/rclone."""
    clean_alb = str(album or "").strip()
    if not clean_alb or _is_loose_album_name(clean_alb):
        return ""
    folder_year = _extract_year_from_string(clean_alb)
    if folder_year:
        return folder_year
    key = _make_album_year_key(artist, clean_alb)
    store = preloaded if preloaded is not None else load_album_years_cache(cache_path)
    if key in store:
        return store[key]
    return None


def extract_embedded_year_from_file(file_path: Path) -> str:
    """Extrai o ano (4 digitos) das tags internas (MP4/ID3/FLAC/Vorbis) via mutagen."""
    if not file_path or not file_path.is_file():
        return ""
    try:
        import mutagen

        audio = mutagen.File(str(file_path))
        if audio is None or not getattr(audio, "tags", None):
            return ""
        tags = audio.tags
        for tag_key in ("\xa9day", "TDRC", "TYER", "TDOR", "date", "DATE", "year", "YEAR", "WM/Year"):
            val = tags.get(tag_key)
            if not val:
                continue
            if isinstance(val, (list, tuple)):
                val = val[0] if val else ""
            year = _extract_year_from_string(str(val))
            if year:
                return year
    except Exception:
        pass
    return ""


def lookup_album_year_online(artist: str, album: str) -> str:
    """Busca o ano oficial do album via iTunes Search API (com fallback Deezer)."""
    clean_art = str(artist or "").strip()
    clean_alb = clean_album_for_search(album)
    if not clean_art or not clean_alb:
        return ""

    target_art_key = _artist_match_key(clean_art)

    # 1. iTunes Search API (retorna releaseDate diretamente na busca de album)
    q = f"{clean_art} {clean_alb}"
    it_url = (
        f"https://itunes.apple.com/search?term={urllib.parse.quote(q)}"
        "&entity=album&limit=10"
    )
    it_data = _http_get_json(it_url)
    it_items = (it_data or {}).get("results") or []
    best_years: list[str] = []
    for it in it_items:
        if not isinstance(it, dict):
            continue
        it_art = _artist_match_key(it.get("artistName") or "")
        it_alb = str(it.get("collectionName") or "")
        if not _albums_match_strict(clean_alb, it_alb):
            continue
        if target_art_key and it_art and target_art_key not in it_art and it_art not in target_art_key:
            continue
        yr = _extract_year_from_string(it.get("releaseDate") or "")
        if yr:
            best_years.append(yr)
    if best_years:
        # Prefere o lancamento original mais antigo entre edicoes/remasters correspondentes
        return min(best_years)

    # 2. Fallback Deezer album search + /album/{id}
    dz_url = f"https://api.deezer.com/search/album?q={urllib.parse.quote(q)}&limit=8"
    dz_data = _http_get_json(dz_url)
    dz_items = (dz_data or {}).get("data") or []
    for it in dz_items:
        if not isinstance(it, dict):
            continue
        it_art = _artist_match_key((it.get("artist") or {}).get("name") or "")
        it_alb = str(it.get("title") or "")
        if not _albums_match_strict(clean_alb, it_alb):
            continue
        if target_art_key and it_art and target_art_key not in it_art and it_art not in target_art_key:
            continue
        alb_id = it.get("id")
        if alb_id:
            det = _http_get_json(f"https://api.deezer.com/album/{alb_id}")
            yr = _extract_year_from_string((det or {}).get("release_date") or "")
            if yr:
                return yr
    return ""


def get_or_fetch_album_year(
    artist: str,
    album: str,
    cache_path: Path = ALBUM_YEARS_CACHE_FILE,
    remote: str = "",
    audio_cache_dir: Path | None = None,
    catalog_cache_path: Path = CATALOG_CACHE_FILE,
) -> str:
    """Resolve o ano do album (nome da pasta -> cache -> tag local -> iTunes/Deezer -> tag no Drive)."""
    clean_art = str(artist or "").strip()
    clean_alb = str(album or "").strip()
    if not clean_art or not clean_alb or _is_loose_album_name(clean_alb):
        return ""

    # 1. Nome da pasta ja contem o ano (ex: "2003 - Blink-182" ou "Blink-182 (2003)")
    folder_year = _extract_year_from_string(clean_alb)
    if folder_year:
        return folder_year

    # 2. Cache persistente em disco
    key = _make_album_year_key(clean_art, clean_alb)
    cached = get_cached_album_year(clean_art, clean_alb, cache_path=cache_path)
    if cached is not None:
        return cached

    # 3. Tag interna se alguma faixa do album ja estiver em cache_audio/
    sample_rel = find_sample_track_for_album(
        clean_art,
        clean_alb,
        catalog_cache_path=catalog_cache_path,
        audio_cache_dir=audio_cache_dir,
    )
    if sample_rel and audio_cache_dir is not None:
        try:
            from core.audio_cache import get_cached_audio_path

            local_cached = get_cached_audio_path(sample_rel, cache_dir=audio_cache_dir, touch=False)
            if local_cached is not None:
                yr = extract_embedded_year_from_file(local_cached)
                if yr:
                    _save_album_year_entry(key, yr, cache_path=cache_path)
                    return yr
        except Exception:
            pass

    # 4. API publica iTunes / Deezer
    yr = lookup_album_year_online(clean_art, clean_alb)
    if yr:
        _save_album_year_entry(key, yr, cache_path=cache_path)
        return yr

    # 5. Fallback: le os primeiros 512 KB da faixa no Drive e extrai a tag de ano
    if sample_rel and remote:
        ext = Path(sample_rel).suffix.lower() or ".m4a"
        tmp_probe = cache_path.parent / f".tmp_year_{uuid.uuid4().hex}{ext}"
        try:
            if _download_track_head_for_cover(remote, sample_rel, tmp_probe):
                yr = extract_embedded_year_from_file(tmp_probe)
                if yr:
                    _save_album_year_entry(key, yr, cache_path=cache_path)
                    return yr
        finally:
            try:
                if tmp_probe.is_file():
                    tmp_probe.unlink()
            except OSError:
                pass

    _save_album_year_entry(key, "", cache_path=cache_path)
    return ""


