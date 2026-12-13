import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Callable

try:
    from core.catalog import BASE_DIR
except Exception:
    BASE_DIR = Path(__file__).resolve().parent

GENRE_CACHE_FILE = BASE_DIR / "artistas_generos.json"

MUSICBRAINZ_USER_AGENT = "music-fetcher-cli/1.0 (https://github.com/Igor182/music-fetcher)"
HTTP_TIMEOUT_SECONDS = 8.0
MUSICBRAINZ_MIN_INTERVAL = 1.05
DEEZER_MIN_INTERVAL = 0.15

BRAZILIAN_MARKERS = frozenset(
    {
        "brazilian",
        "brazil",
        "brasil",
        "brasileiro",
        "brasileira",
        "mpb",
        "bossa nova",
        "sertanejo",
        "pagode",
        "samba",
        "forro",
        "axe",
        "funk carioca",
        "funk brasileiro",
        "tropicalia",
        "jovem guarda",
        "manguebeat",
        "rock brasileiro",
        "rock nacional",
        "brazilian rock",
        "brazilian punk",
        "brazilian metal",
        "brazilian hip hop",
        "rap nacional",
        "samba rock",
    }
)

ADJUST_TOKEN_RE = re.compile(r"^([+-])(\d+)(?:-(\d+))?$")


def strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_artist_key(name: str) -> str:
    cleaned = strip_accents(str(name)).lower()
    return re.sub(r"[^a-z0-9]+", "", cleaned)


def normalize_genre_text(text: str) -> str:
    cleaned = strip_accents(str(text)).lower()
    cleaned = re.sub(r"[-_/]+", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _contains_term(normalized_text: str, normalized_term: str) -> bool:
    if not normalized_text or not normalized_term:
        return False
    pattern = rf"(?<!\w){re.escape(normalized_term)}(?!\w)"
    return re.search(pattern, normalized_text) is not None


def detect_is_brazilian(
    country: str = "",
    area_name: str = "",
    tags: list[str] | None = None,
) -> bool | None:
    """Identifica se o artista é brasileiro (True), internacional (False) ou desconhecido (None)."""
    country_up = str(country or "").strip().upper()
    if country_up == "BR":
        return True

    area_norm = normalize_genre_text(area_name)
    if area_norm in {"brazil", "brasil"}:
        return True

    for tag in tags or []:
        tag_norm = normalize_genre_text(tag)
        for marker in BRAZILIAN_MARKERS:
            if _contains_term(tag_norm, marker):
                return True

    if country_up:
        return False
    if area_norm:
        return False
    return None


def _normalize_cache_entry(raw_entry) -> dict:
    """Aceita tanto dicionários completos quanto listas simples editadas manualmente."""
    if isinstance(raw_entry, list):
        genres = [str(g).strip().lower() for g in raw_entry if str(g).strip()]
        return {
            "genres": list(dict.fromkeys(genres)),
            "country": "",
            "nacional": detect_is_brazilian(tags=genres),
            "source": "manual",
            "updated_at": "",
        }
    if isinstance(raw_entry, dict):
        raw_genres = raw_entry.get("genres") or []
        genres = [str(g).strip().lower() for g in raw_genres if str(g).strip()]
        country = str(raw_entry.get("country") or "").strip().upper()
        nacional = raw_entry.get("nacional")
        if nacional not in (True, False, None):
            nacional = detect_is_brazilian(country=country, tags=genres)
        elif nacional is None:
            nacional = detect_is_brazilian(country=country, tags=genres)
        return {
            "genres": list(dict.fromkeys(genres)),
            "country": country,
            "nacional": nacional,
            "source": str(raw_entry.get("source") or "cache"),
            "updated_at": str(raw_entry.get("updated_at") or ""),
        }
    return {
        "genres": [],
        "country": "",
        "nacional": None,
        "source": "none",
        "updated_at": "",
    }


def load_genre_cache(cache_path: Path = GENRE_CACHE_FILE) -> dict[str, dict]:
    if not cache_path.is_file():
        return {}
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}

    if not isinstance(raw, dict):
        return {}

    return {str(k): _normalize_cache_entry(v) for k, v in raw.items() if str(k).strip()}


def save_genre_cache(cache: dict[str, dict], cache_path: Path = GENRE_CACHE_FILE) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    ordered = {k: cache[k] for k in sorted(cache.keys(), key=lambda s: strip_accents(s).casefold())}
    tmp_path = cache_path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(ordered, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp_path, cache_path)


def http_get_json(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: float = HTTP_TIMEOUT_SECONDS,
) -> tuple[dict | None, str | None]:
    req_headers = {"Accept": "application/json", "User-Agent": MUSICBRAINZ_USER_AGENT}
    if headers:
        req_headers.update(headers)

    req = urllib.request.Request(url, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw), None
    except urllib.error.HTTPError as exc:
        if exc.code in (429, 503):
            return None, "rate_limit"
        return None, f"http_{exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, "network_error"
    except json.JSONDecodeError:
        return None, "json_error"


def _pick_best_musicbrainz_candidate(artist_name: str, candidates: list[dict]) -> dict | None:
    target_key = normalize_artist_key(artist_name)
    best_cand = None
    best_rank = -1

    for cand in candidates:
        cand_name = str(cand.get("name") or "")
        cand_key = normalize_artist_key(cand_name)
        score = int(cand.get("score") or 0)
        tags = cand.get("tags") or []

        alias_keys = {
            normalize_artist_key(al.get("name", ""))
            for al in (cand.get("aliases") or [])
            if isinstance(al, dict)
        }

        exact_match = bool(target_key and cand_key == target_key)
        alias_match = bool(target_key and target_key in alias_keys)

        if not exact_match and not alias_match and score < 85:
            continue

        rank = score
        if exact_match:
            rank += 1000
        elif alias_match:
            rank += 500
        if tags:
            rank += 100 + min(len(tags), 25)
        if cand.get("country"):
            rank += 10

        if rank > best_rank:
            best_rank = rank
            best_cand = cand

    return best_cand


def query_musicbrainz_artist(artist_name: str) -> tuple[dict | None, str | None]:
    """Consulta a API pública do MusicBrainz para obter tags/gêneros e país do artista."""
    quoted_query = urllib.parse.quote(f'artist:"{artist_name}"')
    url = f"https://musicbrainz.org/ws/2/artist/?query={quoted_query}&fmt=json&limit=5"

    data, err = http_get_json(url)
    if err == "rate_limit":
        time.sleep(1.5)
        data, err = http_get_json(url)

    if err is not None or not isinstance(data, dict):
        return None, err

    candidates = data.get("artists") or []
    if not candidates:
        # Tenta busca sem aspas para variações de grafia/pontuação
        time.sleep(MUSICBRAINZ_MIN_INTERVAL)
        plain_query = urllib.parse.quote(artist_name)
        fallback_url = f"https://musicbrainz.org/ws/2/artist/?query={plain_query}&fmt=json&limit=5"
        data, err = http_get_json(fallback_url)
        if err is not None or not isinstance(data, dict):
            return None, err
        candidates = data.get("artists") or []

    best = _pick_best_musicbrainz_candidate(artist_name, candidates)
    if not best:
        return None, None

    raw_tags = best.get("tags") or []
    sorted_tags = sorted(
        (t for t in raw_tags if isinstance(t, dict) and str(t.get("name") or "").strip()),
        key=lambda t: int(t.get("count") or 0),
        reverse=True,
    )
    genres = list(
        dict.fromkeys(str(t["name"]).strip().lower() for t in sorted_tags[:20])
    )
    country = str(best.get("country") or "").strip().upper()
    area_name = str((best.get("area") or {}).get("name") or "").strip()
    nacional = detect_is_brazilian(country=country, area_name=area_name, tags=genres)

    return {
        "genres": genres,
        "country": country,
        "nacional": nacional,
        "source": "musicbrainz",
        "updated_at": date.today().isoformat(),
    }, None


def fetch_deezer_genre_map() -> dict[int, str]:
    """Busca o mapa global de IDs de gênero da API pública do Deezer (1 única requisição)."""
    data, err = http_get_json("https://api.deezer.com/genre")
    if err is not None or not isinstance(data, dict):
        return {}

    genre_map: dict[int, str] = {}
    for item in data.get("data") or []:
        if not isinstance(item, dict):
            continue
        gid = item.get("id")
        name = str(item.get("name") or "").strip()
        if isinstance(gid, int) and gid > 0 and name and name.lower() not in {"all", "todos"}:
            genre_map[gid] = name.lower()
    return genre_map


def query_deezer_artist(
    artist_name: str,
    genre_map: dict[int, str] | None = None,
) -> tuple[dict | None, str | None]:
    """Consulta a API pública gratuita do Deezer para obter gêneros do artista via álbuns."""
    encoded = urllib.parse.quote(artist_name)
    url = f"https://api.deezer.com/search/artist?q={encoded}&limit=5"
    data, err = http_get_json(url)
    if err is not None or not isinstance(data, dict):
        return None, err

    candidates = data.get("data") or []
    if not candidates:
        return None, None

    target_key = normalize_artist_key(artist_name)
    best = None
    for cand in candidates:
        if not isinstance(cand, dict):
            continue
        if normalize_artist_key(cand.get("name", "")) == target_key:
            best = cand
            break
    if best is None:
        first = candidates[0]
        first_key = normalize_artist_key(first.get("name", ""))
        if target_key and (target_key in first_key or first_key in target_key):
            best = first
    if best is None:
        return None, None

    artist_id = best.get("id")
    if not artist_id:
        return None, None

    time.sleep(DEEZER_MIN_INTERVAL)
    albums_data, albums_err = http_get_json(
        f"https://api.deezer.com/artist/{artist_id}/albums?limit=6"
    )
    if albums_err is not None or not isinstance(albums_data, dict):
        return None, albums_err

    gmap = genre_map if genre_map is not None else {}
    genres: list[str] = []
    seen_ids: set[int] = set()

    for alb in albums_data.get("data") or []:
        if not isinstance(alb, dict):
            continue
        gid = alb.get("genre_id")
        if not isinstance(gid, int) or gid <= 0 or gid in seen_ids:
            continue
        seen_ids.add(gid)

        gname = gmap.get(gid)
        if not gname:
            time.sleep(DEEZER_MIN_INTERVAL)
            gdata, _ = http_get_json(f"https://api.deezer.com/genre/{gid}")
            if isinstance(gdata, dict) and gdata.get("name"):
                raw_name = str(gdata["name"]).strip().lower()
                if raw_name not in {"all", "todos"}:
                    gname = raw_name
                    gmap[gid] = raw_name
        if gname and gname not in genres:
            genres.append(gname)

    nacional = detect_is_brazilian(tags=genres)
    return {
        "genres": genres,
        "country": "BR" if nacional is True else "",
        "nacional": nacional,
        "source": "deezer",
        "updated_at": date.today().isoformat(),
    }, None


def fetch_artist_genre_metadata(
    artist_name: str,
    deezer_genre_map_holder: list[dict[int, str] | None] | None = None,
    mb_last_call: list[float] | None = None,
) -> tuple[dict | None, bool]:
    """
    Consulta MusicBrainz (gêneros detalhados + país) e usa Deezer como fallback/complemento.
    Retorna (entry_dict | None, network_failed).
    Se ambas falharem por erro de rede, retorna (None, True) para não poluir o cache.
    """
    if mb_last_call is not None and mb_last_call:
        elapsed = time.monotonic() - mb_last_call[0]
        if elapsed < MUSICBRAINZ_MIN_INTERVAL:
            time.sleep(MUSICBRAINZ_MIN_INTERVAL - elapsed)

    mb_res, mb_err = query_musicbrainz_artist(artist_name)
    if mb_last_call is not None:
        if mb_last_call:
            mb_last_call[0] = time.monotonic()
        else:
            mb_last_call.append(time.monotonic())

    if mb_res and mb_res.get("genres"):
        return mb_res, False

    # Carrega o mapa de gêneros do Deezer apenas se o fallback for realmente necessário
    deezer_genre_map: dict[int, str] | None = None
    if deezer_genre_map_holder is not None:
        if deezer_genre_map_holder[0] is None:
            deezer_genre_map_holder[0] = fetch_deezer_genre_map()
        deezer_genre_map = deezer_genre_map_holder[0]

    # Fallback/complemento no Deezer quando MusicBrainz não trouxe tags ou falhou
    dz_res, dz_err = query_deezer_artist(artist_name, genre_map=deezer_genre_map)
    if dz_res and dz_res.get("genres"):
        country = (mb_res or {}).get("country") or dz_res.get("country") or ""
        nacional = (mb_res or {}).get("nacional")
        if nacional is None:
            nacional = dz_res.get("nacional")
        if nacional is None:
            nacional = detect_is_brazilian(country=country, tags=dz_res["genres"])
        source = "musicbrainz+deezer" if mb_res else "deezer"
        return {
            "genres": dz_res["genres"],
            "country": country,
            "nacional": nacional,
            "source": source,
            "updated_at": date.today().isoformat(),
        }, False

    # Se ambos falharam por rede/timeout, não gravamos entrada vazia permanente no cache
    if mb_err == "network_error" and dz_err == "network_error":
        return None, True

    country = (mb_res or {}).get("country") or (dz_res or {}).get("country") or ""
    nacional = (mb_res or {}).get("nacional")
    if nacional is None and dz_res:
        nacional = dz_res.get("nacional")

    return {
        "genres": [],
        "country": country,
        "nacional": nacional,
        "source": "none",
        "updated_at": date.today().isoformat(),
    }, False


def ensure_artists_in_cache(
    artists: list[str],
    cache_path: Path = GENRE_CACHE_FILE,
    progress_cb: Callable[[int, int, str, dict | None, bool], None] | None = None,
    max_consecutive_network_errors: int = 3,
) -> tuple[dict[str, dict], dict[str, int | bool]]:
    """
    Garante que todos os artistas do Drive tenham metadados em `artistas_generos.json`.
    Reaproveita entradas já cacheadas (inclusive variações normalizadas como 'Blink 182'/'blink-182')
    e salva o cache incrementalmente para preservar progresso em caso de interrupção.
    """
    cache = load_genre_cache(cache_path)

    # Mapa auxiliar por chave normalizada para evitar consultas duplicadas
    by_norm: dict[str, dict] = {}
    for cached_name, entry in cache.items():
        key = normalize_artist_key(cached_name)
        if key and (key not in by_norm or len(entry.get("genres", [])) > len(by_norm[key].get("genres", []))):
            by_norm[key] = entry

    missing: list[str] = []
    cache_dirty = False
    reused_count = 0

    for artist in artists:
        if artist in cache:
            continue
        key = normalize_artist_key(artist)
        if key and key in by_norm:
            cache[artist] = dict(by_norm[key])
            cache_dirty = True
            reused_count += 1
        else:
            missing.append(artist)

    stats: dict[str, int | bool] = {
        "already_cached": len(artists) - len(missing),
        "reused_variants": reused_count,
        "fetched": 0,
        "not_found": 0,
        "network_errors": 0,
        "aborted_offline": False,
        "interrupted": False,
    }

    if not missing:
        if cache_dirty:
            save_genre_cache(cache, cache_path)
        return cache, stats

    deezer_genre_map_holder: list[dict[int, str] | None] = [None]
    mb_last_call: list[float] = []
    consecutive_net_errors = 0
    total = len(missing)

    try:
        for idx, artist in enumerate(missing, start=1):
            # Reconfere caso uma variação anterior neste mesmo loop já tenha sido buscada
            key = normalize_artist_key(artist)
            if key and key in by_norm:
                entry = dict(by_norm[key])
                cache[artist] = entry
                cache_dirty = True
                stats["reused_variants"] = int(stats["reused_variants"]) + 1
                if progress_cb:
                    progress_cb(idx, total, artist, entry, False)
                continue

            entry, net_failed = fetch_artist_genre_metadata(
                artist,
                deezer_genre_map_holder=deezer_genre_map_holder,
                mb_last_call=mb_last_call,
            )

            if net_failed:
                consecutive_net_errors += 1
                stats["network_errors"] = int(stats["network_errors"]) + 1
                if progress_cb:
                    progress_cb(idx, total, artist, None, True)
                if consecutive_net_errors >= max_consecutive_network_errors:
                    stats["aborted_offline"] = True
                    break
                continue

            consecutive_net_errors = 0
            if entry is not None:
                cache[artist] = entry
                if key:
                    by_norm[key] = entry
                cache_dirty = True
                if entry.get("genres"):
                    stats["fetched"] = int(stats["fetched"]) + 1
                else:
                    stats["not_found"] = int(stats["not_found"]) + 1

            if progress_cb:
                progress_cb(idx, total, artist, entry, False)

            if cache_dirty and idx % 5 == 0:
                save_genre_cache(cache, cache_path)
                cache_dirty = False
    except KeyboardInterrupt:
        stats["interrupted"] = True
    finally:
        if cache_dirty:
            save_genre_cache(cache, cache_path)

    return cache, stats


def get_cached_entry(artist: str, cache: dict[str, dict]) -> dict:
    if artist in cache:
        return cache[artist]
    target_key = normalize_artist_key(artist)
    for k, v in cache.items():
        if normalize_artist_key(k) == target_key:
            return v
    return {"genres": [], "country": "", "nacional": None, "source": "none"}


def summarize_top_genres(
    artists: list[str],
    cache: dict[str, dict],
    top_n: int = 15,
) -> list[tuple[str, int]]:
    counter: Counter[str] = Counter()
    for artist in artists:
        entry = get_cached_entry(artist, cache)
        seen_for_artist: set[str] = set()
        for g in entry.get("genres") or []:
            ng = normalize_genre_text(g)
            if ng and ng not in seen_for_artist:
                seen_for_artist.add(ng)
                counter[ng] += 1
    return counter.most_common(top_n)


def filter_artists_by_genres(
    artists: list[str],
    cache: dict[str, dict],
    raw_genres_input: str,
    origin_mode: str = "todos",
) -> list[dict]:
    """
    Filtra artistas do Drive cujos gêneros/tags correspondam aos termos informados.
    origin_mode: 'todos' | 'internacional' | 'nacional'
    """
    terms = [
        normalize_genre_text(t)
        for t in re.split(r"[,;\n]+", raw_genres_input)
        if normalize_genre_text(t)
    ]
    if not terms:
        return []

    matches: list[dict] = []
    for idx, artist in enumerate(artists, start=1):
        entry = get_cached_entry(artist, cache)
        nacional = entry.get("nacional")

        if origin_mode == "internacional" and nacional is True:
            continue
        if origin_mode == "nacional" and nacional is not True:
            continue

        genres = entry.get("genres") or []
        matched_tags: list[str] = []
        for tag in genres:
            tag_norm = normalize_genre_text(tag)
            if any(_contains_term(tag_norm, term) for term in terms):
                matched_tags.append(tag)

        if matched_tags:
            matches.append(
                {
                    "index": idx,
                    "artist": artist,
                    "genres": genres,
                    "matched_tags": matched_tags,
                    "country": entry.get("country") or "",
                    "nacional": nacional,
                }
            )

    return matches


def apply_selection_adjustments(
    raw_input: str,
    current_indices: set[int],
    max_index: int,
) -> tuple[set[int], list[int], list[int], list[str]]:
    """
    Processa ajustes rápidos como '-12, -45', '+88' ou '-10-12, +80-82'.
    Retorna: (novos_indices, adicionados, removidos, tokens_invalidos).
    """
    updated = set(current_indices)
    added: list[int] = []
    removed: list[int] = []
    invalid: list[str] = []

    tokens = [tok.strip() for tok in re.split(r"[,;\s]+", raw_input.strip()) if tok.strip()]
    for tok in tokens:
        match = ADJUST_TOKEN_RE.match(tok)
        if not match:
            invalid.append(tok)
            continue

        op = match.group(1)
        start = int(match.group(2))
        end = int(match.group(3)) if match.group(3) else start
        if not (1 <= start <= max_index and 1 <= end <= max_index):
            invalid.append(tok)
            continue

        lo, hi = min(start, end), max(start, end)
        for idx in range(lo, hi + 1):
            if op == "-":
                if idx in updated:
                    updated.remove(idx)
                    removed.append(idx)
            elif op == "+":
                if idx not in updated:
                    updated.add(idx)
                    added.append(idx)

    return updated, sorted(set(added)), sorted(set(removed)), invalid
