import json
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from core.catalog import (
    AUDIO_EXTENSIONS,
    LOCAL_OUTPUT_DIR,
    RCLONE_LSD_TIMEOUT_SECONDS,
    SUBPROCESS_NO_WINDOW_FLAGS,
    RcloneError,
    format_rclone_error,
    normalize_artist_key,
    run_rclone,
    sort_key_alpha,
    strip_accents,
)

ARTISTS_COMMENT_RE = re.compile(r"^\s*#\s*ARTISTS\s*:\s*(.+?)\s*$", re.IGNORECASE)
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
LEADING_TRACK_NUM_RE = re.compile(r"^\s*\d{1,3}\s*[-._)]\s+")


def normalize_rel_track_path(raw_path: str) -> str:
    """Normaliza linha .m3u8 ou caminho relativo para 'Artista/Album/Faixa.ext'."""
    norm = str(raw_path or "").strip().replace("\\", "/")
    while norm.startswith("../"):
        norm = norm[3:]
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def to_musicolet_rel_path(raw_path: str) -> str:
    """Converte caminho de faixa para o formato relativo '../Artista/...' usado pelo Musicolet."""
    clean = normalize_rel_track_path(raw_path)
    return f"../{clean}" if clean else ""


def parse_playlist_track_item(raw_line: str) -> dict:
    """Extrai metadados estruturados de uma linha de faixa de playlist ou caminho do catalogo."""
    clean_path = normalize_rel_track_path(raw_line)
    parts = [p for p in clean_path.split("/") if p]
    artist = parts[0] if len(parts) >= 2 else ""
    album = "/".join(parts[1:-1]) if len(parts) >= 3 else ""
    filename = parts[-1] if parts else clean_path
    stem = Path(filename).stem if filename else clean_path
    title = LEADING_TRACK_NUM_RE.sub("", stem).strip() or stem
    ext = Path(filename).suffix.lower().lstrip(".")
    return {
        "path": clean_path,
        "m3u_line": to_musicolet_rel_path(clean_path),
        "artist": artist,
        "album": album,
        "filename": filename,
        "title": title,
        "ext": ext,
    }


def build_playlist_mosaic_covers(track_items: list[dict], limit: int = 4) -> list[dict]:
    """Seleciona ate 4 pares distintos de (artist, album) para o mosaico de capas da playlist."""
    seen: set[tuple[str, str]] = set()
    covers: list[dict] = []
    for item in track_items:
        artist = str(item.get("artist") or "").strip()
        album = str(item.get("album") or "").strip()
        if not artist:
            continue
        key = (normalize_artist_key(artist), normalize_artist_key(album))
        if key in seen:
            continue
        seen.add(key)
        covers.append({"artist": artist, "album": album})
        if len(covers) >= limit:
            break
    return covers


def search_catalog_tracks(
    tracks_by_artist: dict[str, list[str]],
    query: str = "",
    limit: int = 40,
) -> tuple[int, list[dict]]:
    """Busca rapida de faixas no catalogo por nome da musica, artista ou album."""
    tokens = [
        strip_accents(tok).casefold()
        for tok in re.split(r"\s+", str(query or "").strip())
        if tok.strip()
    ]
    matches: list[dict] = []
    total = 0

    for artist in sorted(tracks_by_artist.keys(), key=sort_key_alpha):
        tracks = tracks_by_artist.get(artist) or []
        for rel in tracks:
            clean_rel = normalize_rel_track_path(rel)
            if not clean_rel or not clean_rel.lower().endswith(AUDIO_EXTENSIONS):
                continue
            if tokens:
                haystack = strip_accents(clean_rel).casefold()
                if not all(tok in haystack for tok in tokens):
                    continue
            total += 1
            if len(matches) < limit:
                matches.append(parse_playlist_track_item(clean_rel))

    return total, matches


def parse_number_selection(raw_input: str, max_index: int) -> tuple[list[int], list[str]]:
    text = raw_input.strip()
    if not text or max_index <= 0:
        return [], []

    normalized = re.sub(r"\s*-\s*", "-", text)
    tokens = [tok for tok in re.split(r"[,;\s]+", normalized) if tok]

    selected_set: set[int] = set()
    invalid: list[str] = []

    for tok in tokens:
        low = tok.lower()
        if low in {"todos", "all", "*"}:
            selected_set.update(range(1, max_index + 1))
            continue

        range_match = re.fullmatch(r"(\d+)-(\d+)", tok)
        if range_match:
            start = int(range_match.group(1))
            end = int(range_match.group(2))
            if 1 <= start <= max_index and 1 <= end <= max_index:
                lo, hi = min(start, end), max(start, end)
                selected_set.update(range(lo, hi + 1))
            else:
                invalid.append(tok)
            continue

        if tok.isdigit():
            val = int(tok)
            if 1 <= val <= max_index:
                selected_set.add(val)
            else:
                invalid.append(tok)
            continue

        invalid.append(tok)

    return sorted(selected_set), invalid


def match_artists_by_names(
    raw_input: str,
    catalog_artists: list[str],
) -> tuple[list[str], list[tuple[str, list[str]]], list[str]]:
    cleaned_input = ARTISTS_COMMENT_RE.sub(r"\1", raw_input.strip())
    raw_terms = [t.strip() for t in re.split(r"[,;\n]+", cleaned_input) if t.strip()]

    by_norm_key: dict[str, list[str]] = {}
    for artist in catalog_artists:
        key = normalize_artist_key(artist)
        if key:
            by_norm_key.setdefault(key, []).append(artist)

    selected_set: set[str] = set()
    match_notes: list[tuple[str, list[str]]] = []
    unmatched: list[str] = []

    for term in raw_terms:
        q_key = normalize_artist_key(term)
        if not q_key:
            unmatched.append(term)
            continue

        exact_group = by_norm_key.get(q_key)
        if exact_group:
            selected_set.update(exact_group)
            if len(exact_group) > 1 or exact_group[0].casefold() != term.casefold():
                match_notes.append((term, exact_group))
            continue

        partial_hits: list[str] = []
        term_ascii_low = strip_accents(term).casefold()
        if len(q_key) >= 2:
            for artist in catalog_artists:
                artist_key = normalize_artist_key(artist)
                artist_ascii_low = strip_accents(artist).casefold()
                if q_key in artist_key or term_ascii_low in artist_ascii_low:
                    partial_hits.append(artist)

        if partial_hits:
            selected_set.update(partial_hits)
            match_notes.append((term, partial_hits))
        else:
            unmatched.append(term)

    selected = sorted(selected_set, key=sort_key_alpha)
    return selected, match_notes, unmatched


def parse_year_range_strict(anos_input: str) -> tuple[int | None, int | None, bool]:
    """Retorna (ano_inicio, ano_fim, valido)."""
    text = anos_input.strip()
    if not text:
        return None, None, True

    if "-" in text:
        partes_ano = [p.strip() for p in text.split("-")]
        if len(partes_ano) == 2 and partes_ano[0].isdigit() and partes_ano[1].isdigit():
            inicio, fim = int(partes_ano[0]), int(partes_ano[1])
            return min(inicio, fim), max(inicio, fim), True
        return None, None, False

    if text.isdigit():
        ano = int(text)
        return ano, ano, True

    return None, None, False


def filter_artist_tracks(
    tracks_by_artist: dict[str, list[str]],
    selected_artists: list[str],
    ano_inicio: int | None = None,
    ano_fim: int | None = None,
    formato_input: str = "",
) -> tuple[list[str], dict[str, int]]:
    fmt = formato_input.strip().lower().lstrip(".")
    faixas_relativas: list[str] = []
    contagem_por_artista: dict[str, int] = {}

    for artist in sorted(selected_artists, key=sort_key_alpha):
        artist_tracks = tracks_by_artist.get(artist, [])
        count = 0
        for caminho in sorted(artist_tracks, key=lambda p: p.casefold()):
            caminho_limpo = caminho.strip().replace("\\", "/").lstrip("/")
            caminho_lower = caminho_limpo.lower()
            if not caminho_lower.endswith(AUDIO_EXTENSIONS):
                continue
            if fmt and not caminho_lower.endswith(f".{fmt}"):
                continue

            if ano_inicio is not None and ano_fim is not None:
                partes = caminho_limpo.split("/")
                pasta_album = partes[1] if len(partes) >= 3 else ""
                match_ano = YEAR_RE.search(pasta_album)
                if not match_ano:
                    continue
                ano = int(match_ano.group(1))
                if not (ano_inicio <= ano <= ano_fim):
                    continue

            faixas_relativas.append(f"../{caminho_limpo}")
            count += 1

        contagem_por_artista[artist] = count

    return faixas_relativas, contagem_por_artista


def sanitize_playlist_filename(raw_name: str, force_m3u8: bool = True) -> str:
    cleaned = INVALID_FILENAME_CHARS_RE.sub("", raw_name.strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        return ""

    if force_m3u8:
        cleaned = re.sub(r"\.m3u8?$", "", cleaned, flags=re.IGNORECASE).strip(" .")
        if not cleaned:
            return ""
        return f"{cleaned}.m3u8"

    if not re.search(r"\.m3u8?$", cleaned, flags=re.IGNORECASE):
        return f"{cleaned}.m3u8"
    return cleaned


def format_artists_cola(artists: list[str]) -> str:
    return ", ".join(sorted(set(artists), key=sort_key_alpha))


def normalize_track_key(line: str) -> str:
    norm = line.strip().replace("\\", "/")
    while norm.startswith("../"):
        norm = norm[3:]
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/").casefold()


def extract_artist_from_track_line(line: str) -> str | None:
    norm = line.strip().replace("\\", "/")
    while norm.startswith("../"):
        norm = norm[3:]
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    if "/" not in norm:
        return None
    artist = norm.split("/", 1)[0].strip()
    return artist or None


def parse_existing_playlist(content: str, catalog_artists: list[str]) -> dict:
    catalog_by_lower = {a.casefold(): a for a in catalog_artists}

    discovered_names: list[str] = []
    preserved_body_lines: list[str] = []
    existing_track_lines: list[str] = []
    existing_track_keys: set[str] = set()

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if line.upper() == "#EXTM3U":
            continue

        artists_match = ARTISTS_COMMENT_RE.match(line)
        if artists_match:
            for item in artists_match.group(1).split(","):
                name = item.strip()
                if name:
                    discovered_names.append(name)
            continue

        preserved_body_lines.append(line)

        if line.startswith("#"):
            continue

        existing_track_lines.append(line)
        existing_track_keys.add(normalize_track_key(line))
        artist_from_path = extract_artist_from_track_line(line)
        if artist_from_path:
            discovered_names.append(artist_from_path)

    matched_catalog_set: set[str] = set()
    extra_artists_set: set[str] = set()

    for name in discovered_names:
        canonical = catalog_by_lower.get(name.casefold())
        if canonical is not None:
            matched_catalog_set.add(canonical)
        else:
            extra_artists_set.add(name)

    matched_catalog = sorted(matched_catalog_set, key=sort_key_alpha)
    extra_artists = sorted(extra_artists_set, key=sort_key_alpha)
    missing_artists = [a for a in catalog_artists if a not in matched_catalog_set]

    return {
        "matched_artists": matched_catalog,
        "extra_artists": extra_artists,
        "missing_artists": missing_artists,
        "preserved_body_lines": preserved_body_lines,
        "existing_track_lines": existing_track_lines,
        "existing_track_keys": existing_track_keys,
    }


def build_m3u8_content(
    artists: list[str],
    track_paths: list[str],
    preserved_body_lines: list[str] | None = None,
    existing_track_keys: set[str] | None = None,
) -> str:
    lines: list[str] = ["#EXTM3U", f"# ARTISTS: {format_artists_cola(artists)}"]

    seen_keys: set[str] = set(existing_track_keys) if existing_track_keys else set()

    if preserved_body_lines:
        lines.extend(preserved_body_lines)

    for track in track_paths:
        key = normalize_track_key(track)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        lines.append(track)

    return "\n".join(lines) + "\n"


def list_remote_playlists(remote: str) -> list[str]:
    playlists_remote = f"{remote}/Playlists"
    try:
        res = subprocess.run(
            ["rclone", "lsf", playlists_remote, "--files-only"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=RCLONE_LSD_TIMEOUT_SECONDS,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
        )
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(
            f"Tempo limite excedido ao listar playlists em '{playlists_remote}'."
        ) from exc
    except OSError as exc:
        raise RcloneError(f"Falha ao executar rclone: {exc}") from exc

    if res.returncode != 0:
        err_low = (res.stderr or "").lower()
        if "directory not found" in err_low or "object not found" in err_low:
            return []
        raise format_rclone_error(res.stderr, res.returncode, f"listar playlists em '{playlists_remote}'")

    playlists = [
        line.strip()
        for line in res.stdout.splitlines()
        if line.strip().lower().endswith((".m3u8", ".m3u"))
    ]
    playlists.sort(key=sort_key_alpha)
    return playlists


def read_remote_playlist(remote: str, filename: str) -> str:
    return run_rclone(
        ["cat", f"{remote}/Playlists/{filename}"],
        action=f"ler playlist '{filename}'",
        timeout=30.0,
    )


def upload_playlist_file(local_path: Path, remote: str, filename: str, config: dict) -> None:
    retries = str(config.get("rclone_retries", 5))
    run_rclone(
        ["copyto", str(local_path), f"{remote}/Playlists/{filename}", "--retries", retries],
        action=f"enviar playlist '{filename}' para '{remote}/Playlists'",
        timeout=60.0,
    )


def write_and_upload_playlist(
    filename: str,
    content: str,
    remote: str,
    config: dict,
    save_local: bool = False,
    local_dir: Path = LOCAL_OUTPUT_DIR,
) -> dict:
    """Grava arquivo .m3u8 UTF-8 (LF), envia para o Drive e opcionalmente salva cópia local."""
    tmp_dir = Path(tempfile.gettempdir()) / "playlists_m3u"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_file = tmp_dir / filename

    with open(tmp_file, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)

    local_saved_path: str | None = None
    try:
        upload_playlist_file(tmp_file, remote, filename, config)
    except RcloneError:
        local_dir.mkdir(parents=True, exist_ok=True)
        fallback = local_dir / filename
        shutil.copy2(tmp_file, fallback)
        raise

    if save_local:
        local_dir.mkdir(parents=True, exist_ok=True)
        dest = local_dir / filename
        shutil.copy2(tmp_file, dest)
        local_saved_path = str(dest)

    return {
        "filename": filename,
        "remote_path": f"{remote}/Playlists/{filename}",
        "local_path": local_saved_path,
    }


SMART_KNOWN_GENRES = (
    "pop punk",
    "punk rock",
    "skate punk",
    "post punk",
    "hard rock",
    "classic rock",
    "alternative rock",
    "alternative metal",
    "rock nacional",
    "nu metal",
    "heavy metal",
    "thrash metal",
    "death metal",
    "black metal",
    "bossa nova",
    "hip hop",
    "old school",
    "singer-songwriter",
    "soft rock",
    "indie rock",
    "folk rock",
    "blues rock",
    "psychedelic rock",
    "progressive rock",
    "rock",
    "punk",
    "hardcore",
    "metal",
    "grunge",
    "rap",
    "mpb",
    "reggae",
    "ska",
    "jazz",
    "blues",
    "pop",
    "indie",
    "alternativo",
    "alternative",
    "funk",
    "soul",
    "folk",
    "country",
    "emo",
    "samba",
    "pagode",
    "sertanejo",
    "forro",
    "eletronica",
    "electronic",
)

SMART_MOOD_EXPANSIONS: dict[str, dict] = {
    "calmo": {
        "genres": ["acoustic", "folk", "mpb", "bossa nova", "jazz", "soul", "soft rock", "indie", "singer-songwriter", "ambient"],
        "keywords": ["acoustic", "acustico", "unplugged", "ballad", "slow"],
        "label": "Calmo",
    },
    "suave": {
        "genres": ["acoustic", "folk", "mpb", "bossa nova", "jazz", "soul", "soft rock", "indie"],
        "keywords": ["acoustic", "acustico", "unplugged"],
        "label": "Suave",
    },
    "relax": {
        "genres": ["acoustic", "folk", "mpb", "bossa nova", "jazz", "soul", "soft rock", "ambient", "reggae"],
        "keywords": ["acoustic", "acustico", "unplugged"],
        "label": "Relax",
    },
    "tranquilo": {
        "genres": ["acoustic", "folk", "mpb", "bossa nova", "jazz", "soul", "reggae", "indie"],
        "keywords": ["acoustic", "acustico", "unplugged"],
        "label": "Tranquilo",
    },
    "chill": {
        "genres": ["acoustic", "folk", "bossa nova", "jazz", "soul", "reggae", "ambient", "indie"],
        "keywords": ["acoustic", "acustico", "unplugged"],
        "label": "Chill",
    },
    "pesado": {
        "genres": ["metal", "heavy metal", "thrash metal", "nu metal", "hardcore", "hard rock", "punk"],
        "keywords": [],
        "label": "Pesado",
    },
    "treino": {
        "genres": ["metal", "hard rock", "punk", "hardcore", "nu metal", "rap", "hip hop"],
        "keywords": [],
        "label": "Treino",
    },
    "energia": {
        "genres": ["punk", "pop punk", "hard rock", "metal", "hardcore", "ska", "rock"],
        "keywords": [],
        "label": "Energia",
    },
    "classico": {
        "genres": ["classic rock", "old school", "blues", "jazz", "soul", "rock"],
        "keywords": [],
        "max_year_hint": 1995,
        "label": "Clássico",
    },
    "classic": {
        "genres": ["classic rock", "old school", "blues", "jazz", "soul", "rock"],
        "keywords": [],
        "max_year_hint": 1995,
        "label": "Clássico",
    },
}

SMART_TRACK_KEYWORD_RULES: dict[str, list[str]] = {
    "acustico": ["acustico", "acoustic", "unplugged"],
    "acoustic": ["acustico", "acoustic", "unplugged"],
    "unplugged": ["unplugged", "acustico", "acoustic"],
    "ao vivo": ["ao vivo", "live", "unplugged", "concert"],
    "live": ["live", "ao vivo", "concert"],
    "remaster": ["remaster", "remastered"],
    "deluxe": ["deluxe"],
    "instrumental": ["instrumental"],
}


def parse_smart_playlist_query(
    query: str,
    catalog_artists: list[str] | None = None,
) -> dict:
    """Interpreta uma descricao natural (ex: 'rock anos 70', 'punk 90', 'mpb calmo') em filtros estruturados."""
    raw = str(query or "").strip()
    plain = strip_accents(raw).lower()

    # 1. Decada ou intervalo de anos
    year_min: int | None = None
    year_max: int | None = None

    m_range = re.search(r"\b(19\d{2}|20\d{2})\s*[-–a]\s*(19\d{2}|20\d{2})\b", plain)
    if m_range:
        y1, y2 = int(m_range.group(1)), int(m_range.group(2))
        year_min, year_max = min(y1, y2), max(y1, y2)
    else:
        m_dec4 = re.search(r"\b(?:anos\s+|decada\s+de\s+)?(19[5-9]0|20[0-2]0)s?\b", plain)
        m_dec2 = re.search(r"\b(?:anos\s+|decada\s+de\s+)?([5-9]0|00|10|20)s\b", plain)
        m_anos2 = re.search(r"\b(?:anos|decada\s+de)\s+([5-9]0|00|10|20)\b", plain)
        m_bare2 = re.search(r"(?:^|\s)(60|70|80|90)(?:\s|$)", plain)
        m_year4 = re.search(r"\b(19\d{2}|20\d{2})\b", plain)

        if m_dec4:
            base = int(m_dec4.group(1))
            year_min, year_max = base, base + 9
        elif m_dec2:
            d = int(m_dec2.group(1))
            base = (2000 + d) if d <= 20 else (1900 + d)
            year_min, year_max = base, base + 9
        elif m_anos2:
            d = int(m_anos2.group(1))
            base = (2000 + d) if d <= 20 else (1900 + d)
            year_min, year_max = base, base + 9
        elif m_bare2:
            d = int(m_bare2.group(1))
            year_min, year_max = 1900 + d, 1909 + d
        elif m_year4:
            y = int(m_year4.group(1))
            year_min, year_max = y, y

    # 2. Origem (nacional / internacional)
    origin_mode = "todos"
    if re.search(r"\b(nacional|nacionais|brasileir[ao]s?|brasil|br|mpb|bossa nova|samba|pagode|sertanejo|forro)\b", plain):
        origin_mode = "nacional"
    elif re.search(r"\b(internacional|internacionais|gring[ao]s?|estrangeir[ao]s?|usa|americano|britanico)\b", plain):
        origin_mode = "internacional"

    # 3. Formato de audio
    audio_format = ""
    m_fmt = re.search(r"\b(flac|m4a|mp3|opus|ogg|wav)\b", plain)
    if m_fmt:
        audio_format = m_fmt.group(1).lower()

    # 4. Generos explicitos
    genres: list[str] = []
    consumed_text = plain
    for g in SMART_KNOWN_GENRES:
        if re.search(rf"(?<![a-z0-9]){re.escape(g)}(?![a-z0-9])", consumed_text):
            mapped = "alternative" if g == "alternativo" else ("electronic" if g == "eletronica" else g)
            if mapped not in genres:
                genres.append(mapped)
            consumed_text = re.sub(rf"(?<![a-z0-9]){re.escape(g)}(?![a-z0-9])", " ", consumed_text)

    # 5. Palavras-chave de faixa (acustico, ao vivo, remaster, instrumental)
    track_keywords: list[str] = []
    for kw_key, kw_variants in SMART_TRACK_KEYWORD_RULES.items():
        if re.search(rf"(?<![a-z0-9]){re.escape(kw_key)}(?![a-z0-9])", plain):
            for v in kw_variants:
                if v not in track_keywords:
                    track_keywords.append(v)

    # 6. Clima / Mood (expande generos ou keywords se nao contradizer generos pedidos)
    moods: list[str] = []
    mood_genres: list[str] = []
    mood_keywords: list[str] = []
    for mood_word, spec in SMART_MOOD_EXPANSIONS.items():
        if re.search(rf"(?<![a-z0-9]){re.escape(mood_word)}(?![a-z0-9])", plain):
            moods.append(spec["label"])
            for mg in spec.get("genres") or []:
                if mg not in mood_genres:
                    mood_genres.append(mg)
            for mk in spec.get("keywords") or []:
                if mk not in mood_keywords:
                    mood_keywords.append(mk)
            if year_min is None and spec.get("max_year_hint"):
                year_max = int(spec["max_year_hint"])

    # 7. Artistas mencionados explicitamente no prompt
    matched_artists: list[str] = []
    if catalog_artists:
        for art in catalog_artists:
            art_plain = strip_accents(art).lower().strip()
            if len(art_plain) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(art_plain)}(?![a-z0-9])", plain):
                matched_artists.append(art)

    # 8. Palavras livres restantes (caso o usuario digite um termo que nao e genero/ano/artista conhecido)
    stopwords = {
        "anos", "ano", "decada", "de", "da", "do", "dos", "das", "para", "pra", "com", "sem",
        "musica", "musicas", "faixa", "faixas", "playlist", "mix", "som", "sons", "e", "ou",
        "nacional", "nacionais", "brasileiro", "brasileira", "brasil", "br", "internacional",
        "internacionais", "flac", "mp3", "m4a", "opus", "ao", "vivo", "live", "acustico",
        "acoustic", "unplugged", "remaster", "deluxe", "instrumental",
        *SMART_MOOD_EXPANSIONS.keys(),
    }
    free_tokens: list[str] = []
    if not genres and not matched_artists and not moods and not track_keywords and year_min is None and year_max is None and not audio_format:
        for tok in re.findall(r"[a-z0-9]+", plain):
            if len(tok) >= 2 and tok not in stopwords:
                free_tokens.append(tok)

    suggested_name = " ".join(w.capitalize() for w in raw.split()) if raw else "Playlist Inteligente"

    return {
        "query": raw,
        "suggested_name": suggested_name[:60],
        "genres": genres,
        "moods": moods,
        "mood_genres": mood_genres,
        "mood_keywords": mood_keywords,
        "origin_mode": origin_mode,
        "year_min": year_min,
        "year_max": year_max,
        "audio_format": audio_format,
        "track_keywords": track_keywords,
        "artists": matched_artists,
        "free_tokens": free_tokens,
    }


_EXT_HTTP_HEADERS = {
    "User-Agent": "MusicFetcherStudio/2.0 (https://github.com/igormelo/music-fetcher)",
    "Accept": "application/json",
}
_EXT_TRACK_PREFIX_RE = re.compile(r"^\s*\d{1,3}\s*[-._–—)\]]+\s*")
_EXT_TRACK_SUFFIX_RE = re.compile(
    r"\s*[\(\[](?:remaster(?:ed)?(?:\s*\d{4})?|\d{4}\s*remaster(?:ed)?|"
    r"official\s*(?:music\s*)?(?:video|audio)|radio\s*edit|album\s*version|"
    r"single\s*version|explicit|clean|deluxe(?:\s*edition)?|bonus\s*track|"
    r"feat\.?[^)\]]*)[\)\]]",
    re.IGNORECASE,
)
_EXT_DASH_SUFFIX_RE = re.compile(
    r"\s*[-–—]\s*(?:\d{4}\s*)?(?:remaster(?:ed)?|radio\s*edit|album\s*version|single\s*version).*$",
    re.IGNORECASE,
)


def _norm_match_title(raw_title: str) -> str:
    t = str(raw_title or "").strip()
    t = re.sub(r"\.(?:m4a|mp3|flac|ogg|opus|wav|aac|wma|mp4)$", "", t, flags=re.IGNORECASE)
    t = _EXT_TRACK_PREFIX_RE.sub("", t).strip()
    t = _EXT_TRACK_SUFFIX_RE.sub("", t).strip()
    t = _EXT_DASH_SUFFIX_RE.sub("", t).strip()
    plain = strip_accents(t).lower()
    return re.sub(r"[^a-z0-9]+", "", plain)


def _norm_match_artist(raw_artist: str) -> str:
    plain = strip_accents(str(raw_artist or "")).lower()
    plain = re.sub(r"^the\s+", "", plain.strip())
    return re.sub(r"[^a-z0-9]+", "", plain)


def _http_get_json_fast(url: str, timeout: float = 4.5):
    req = urllib.request.Request(url, headers=_EXT_HTTP_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None


def lookup_external_smart_tracks(
    query: str,
    max_tracks: int = 45,
    timeout: float = 4.5,
) -> dict:
    """
    Busca playlists e faixas reais correspondentes ao tema na API publica da Deezer
    (sem chave) com fallback rapido na iTunes Search API.
    """
    clean_q = str(query or "").strip()
    if not clean_q:
        return {"source": "", "playlists": [], "items": []}

    items: list[dict] = []
    seen_keys: set[tuple[str, str]] = set()
    used_playlists: list[str] = []
    source_name = ""

    def _add_item(title: str, artist: str, album: str, cover_url: str, duration: int | None, src: str) -> None:
        t_clean = str(title or "").strip()
        a_clean = str(artist or "").strip()
        if not t_clean or not a_clean:
            return
        k = (_norm_match_artist(a_clean), _norm_match_title(t_clean))
        if not k[0] or not k[1] or k in seen_keys:
            return
        seen_keys.add(k)
        items.append(
            {
                "title": t_clean,
                "artist": a_clean,
                "album": str(album or "").strip(),
                "cover_url": str(cover_url or "").strip(),
                "duration": int(duration) if isinstance(duration, (int, float)) and duration > 0 else None,
                "source": src,
                "query": f"{a_clean} - {t_clean}",
            }
        )

    # 1. Deezer: busca playlists tematicas primeiro (ex: "rock anos 70", "punk 90", "mpb calmo")
    pl_url = f"https://api.deezer.com/search/playlist?q={urllib.parse.quote(clean_q)}&limit=4"
    pl_data = _http_get_json_fast(pl_url, timeout=timeout)
    for pl in ((pl_data or {}).get("data") or [])[:2]:
        if not isinstance(pl, dict):
            continue
        pl_id = pl.get("id")
        if not pl_id or int(pl.get("nb_tracks") or 0) <= 0:
            continue
        tr_data = _http_get_json_fast(f"https://api.deezer.com/playlist/{pl_id}/tracks?limit=35", timeout=timeout)
        tr_list = (tr_data or {}).get("data") or []
        if tr_list:
            source_name = "Deezer"
            pl_title = str(pl.get("title") or "").strip()
            if pl_title:
                used_playlists.append(pl_title)
            for tr in tr_list:
                if not isinstance(tr, dict):
                    continue
                art = (tr.get("artist") or {}).get("name") or ""
                alb_obj = tr.get("album") or {}
                alb = alb_obj.get("title") or ""
                cov = alb_obj.get("cover_medium") or alb_obj.get("cover") or ""
                _add_item(tr.get("title") or "", art, alb, cov, tr.get("duration"), "Deezer")
                if len(items) >= max_tracks:
                    break
        if len(items) >= max_tracks:
            break

    # 2. Deezer: complementa com busca direta de faixas se veio pouco das playlists
    if len(items) < 20:
        tr_url = f"https://api.deezer.com/search/track?q={urllib.parse.quote(clean_q)}&limit=25"
        tr_data = _http_get_json_fast(tr_url, timeout=timeout)
        for tr in (tr_data or {}).get("data") or []:
            if not isinstance(tr, dict):
                continue
            art = (tr.get("artist") or {}).get("name") or ""
            alb_obj = tr.get("album") or {}
            alb = alb_obj.get("title") or ""
            cov = alb_obj.get("cover_medium") or alb_obj.get("cover") or ""
            if art and tr.get("title"):
                if not source_name:
                    source_name = "Deezer"
                _add_item(tr.get("title") or "", art, alb, cov, tr.get("duration"), "Deezer")
                if len(items) >= max_tracks:
                    break

    # 3. Fallback iTunes Search API se Deezer falhar ou nao retornar nada
    if not items:
        it_url = f"https://itunes.apple.com/search?term={urllib.parse.quote(clean_q)}&entity=song&limit=30"
        it_data = _http_get_json_fast(it_url, timeout=timeout)
        for tr in (it_data or {}).get("results") or []:
            if not isinstance(tr, dict):
                continue
            dur_ms = tr.get("trackTimeMillis")
            dur_s = int(round(dur_ms / 1000.0)) if isinstance(dur_ms, (int, float)) and dur_ms > 0 else None
            cov = str(tr.get("artworkUrl100") or "").replace("100x100bb", "300x300bb")
            if tr.get("artistName") and tr.get("trackName"):
                source_name = "iTunes"
                _add_item(tr.get("trackName") or "", tr.get("artistName") or "", tr.get("collectionName") or "", cov, dur_s, "iTunes")
                if len(items) >= max_tracks:
                    break

    return {
        "source": source_name,
        "playlists": used_playlists,
        "items": items[:max_tracks],
    }


def _build_catalog_match_index(tracks_by_artist: dict[str, list[str]]) -> tuple[dict[tuple[str, str], str], dict[str, list[tuple[str, str]]]]:
    exact_map: dict[tuple[str, str], str] = {}
    by_artist: dict[str, list[tuple[str, str]]] = {}
    for art, rels in (tracks_by_artist or {}).items():
        art_key = _norm_match_artist(art)
        if not art_key:
            continue
        bucket = by_artist.setdefault(art_key, [])
        for rel in rels or []:
            clean = normalize_rel_track_path(rel)
            if not clean or not clean.lower().endswith(AUDIO_EXTENSIONS):
                continue
            stem = Path(clean).stem
            t_key = _norm_match_title(stem)
            if not t_key:
                continue
            exact_map.setdefault((art_key, t_key), clean)
            bucket.append((t_key, clean))
    return exact_map, by_artist


def _find_catalog_match_for_external(
    artist: str,
    title: str,
    exact_map: dict[tuple[str, str], str],
    by_artist: dict[str, list[tuple[str, str]]],
) -> str | None:
    a_key = _norm_match_artist(artist)
    t_key = _norm_match_title(title)
    if not a_key or not t_key:
        return None

    direct = exact_map.get((a_key, t_key))
    if direct:
        return direct

    candidate_buckets: list[list[tuple[str, str]]] = []
    if a_key in by_artist:
        candidate_buckets.append(by_artist[a_key])
    elif len(a_key) >= 4:
        for cat_a, bucket in by_artist.items():
            if len(cat_a) >= 4 and (a_key in cat_a or cat_a in a_key):
                candidate_buckets.append(bucket)

    for bucket in candidate_buckets:
        for cat_t, rel in bucket:
            if cat_t == t_key:
                return rel
            shorter, longer = (t_key, cat_t) if len(t_key) <= len(cat_t) else (cat_t, t_key)
            if len(shorter) >= 5 and shorter in longer:
                return rel
    return None


def build_smart_playlist_preview(
    query: str,
    catalog_cache: dict,
    genre_cache: dict,
    limit: int = 150,
    use_external: bool = True,
) -> dict:
    """Gera previa inteligente cruzando API publica da Deezer/iTunes com o catalogo local do Drive."""
    import genre_lookup as gl

    all_artists: list[str] = list((catalog_cache or {}).get("artists") or [])
    tracks_by_artist: dict[str, list[str]] = (catalog_cache or {}).get("tracks_by_artist") or {}
    if not all_artists and tracks_by_artist:
        all_artists = sorted(tracks_by_artist.keys(), key=sort_key_alpha)

    parsed = parse_smart_playlist_query(query, catalog_artists=all_artists)

    # 1. Consulta externa opcional (Deezer / iTunes) e cruzamento com o catalogo local do Drive
    external_source = ""
    external_playlists: list[str] = []
    deezer_matched_tracks: list[dict] = []
    external_suggestions: list[dict] = []
    seen_drive_paths: set[str] = set()

    if use_external and parsed["query"] and not parsed["audio_format"]:
        ext = lookup_external_smart_tracks(parsed["query"], max_tracks=45)
        external_source = ext.get("source") or ""
        external_playlists = list(ext.get("playlists") or [])
        ext_items = ext.get("items") or []
        if ext_items:
            exact_map, by_artist = _build_catalog_match_index(tracks_by_artist)
            for item in ext_items:
                matched_rel = _find_catalog_match_for_external(
                    item["artist"],
                    item["title"],
                    exact_map,
                    by_artist,
                )
                if matched_rel:
                    low_p = matched_rel.lower()
                    if low_p not in seen_drive_paths:
                        seen_drive_paths.add(low_p)
                        tr_obj = parse_playlist_track_item(matched_rel)
                        tr_obj["in_drive"] = True
                        tr_obj["matched_by"] = external_source.lower() or "deezer"
                        deezer_matched_tracks.append(tr_obj)
                else:
                    if len(external_suggestions) < 25:
                        external_suggestions.append({**item, "in_drive": False})

    # 2. Filtro local inteligente por genero / decada / clima / origem / artista (sempre ativo como base e fallback)
    if parsed["artists"]:
        candidate_artists = list(parsed["artists"])
    elif parsed["genres"]:
        genre_query = ", ".join(parsed["genres"])
        matches = gl.filter_artists_by_genres(all_artists, genre_cache, genre_query, origin_mode=parsed["origin_mode"])
        candidate_artists = [m["artist"] for m in matches]
    elif parsed["mood_genres"]:
        genre_query = ", ".join(parsed["mood_genres"])
        matches = gl.filter_artists_by_genres(all_artists, genre_cache, genre_query, origin_mode=parsed["origin_mode"])
        candidate_artists = [m["artist"] for m in matches]
    elif parsed["origin_mode"] != "todos":
        candidate_artists = []
        for art in all_artists:
            entry = gl.get_cached_entry(art, genre_cache)
            is_br = entry.get("nacional") is True
            if parsed["origin_mode"] == "nacional" and is_br:
                candidate_artists.append(art)
            elif parsed["origin_mode"] == "internacional" and not is_br:
                candidate_artists.append(art)
    else:
        candidate_artists = list(all_artists)

    year_min = parsed["year_min"]
    year_max = parsed["year_max"]
    fmt = parsed["audio_format"]
    kw_strict = parsed["track_keywords"]
    kw_mood = parsed["mood_keywords"]
    free_tokens = parsed["free_tokens"]

    def _collect_tracks(artists_pool: list[str], require_year: bool, require_mood_kw: bool) -> list[dict]:
        found: list[dict] = []
        for art in artists_pool:
            for rel in tracks_by_artist.get(art) or []:
                clean = normalize_rel_track_path(rel)
                if not clean or not clean.lower().endswith(AUDIO_EXTENSIONS):
                    continue
                if fmt and Path(clean).suffix.lower().lstrip(".") != fmt:
                    continue

                plain_path = strip_accents(clean).lower()
                if free_tokens and not all(tok in plain_path for tok in free_tokens):
                    continue
                if kw_strict and not any(kw in plain_path for kw in kw_strict):
                    continue
                if require_mood_kw and kw_mood and not any(kw in plain_path for kw in kw_mood):
                    continue

                if require_year and (year_min is not None or year_max is not None):
                    years = [int(y) for y in YEAR_RE.findall(clean)]
                    if not years:
                        continue
                    if not any(
                        (year_min is None or y >= year_min) and (year_max is None or y <= year_max)
                        for y in years
                    ):
                        continue

                tr_obj = parse_playlist_track_item(clean)
                tr_obj["in_drive"] = True
                tr_obj["matched_by"] = "local"
                found.append(tr_obj)
        return found

    has_both_genre_and_mood = bool(parsed["genres"] and kw_mood)
    local_tracks = _collect_tracks(candidate_artists, require_year=True, require_mood_kw=has_both_genre_and_mood)
    relaxed_note = ""

    if has_both_genre_and_mood and len(local_tracks) < 12:
        broader = _collect_tracks(candidate_artists, require_year=True, require_mood_kw=False)
        seen_local = {t["path"].lower() for t in local_tracks}
        for t in broader:
            if t["path"].lower() not in seen_local:
                seen_local.add(t["path"].lower())
                local_tracks.append(t)

    # Combina: primeiro as faixas curadas pela Deezer/iTunes que ja existem no Drive, depois as do filtro local
    combined_tracks: list[dict] = list(deezer_matched_tracks)
    for t in local_tracks:
        low_p = t["path"].lower()
        if low_p not in seen_drive_paths:
            seen_drive_paths.add(low_p)
            combined_tracks.append(t)

    if not combined_tracks and (year_min is not None or year_max is not None) and (parsed["genres"] or parsed["artists"]):
        relaxed_note = "Nenhuma pasta local trazia esse ano no nome; veja as sugestões externas abaixo ou ajuste o filtro."
    elif external_source and (deezer_matched_tracks or external_suggestions):
        pl_hint = f" ({', '.join(external_playlists[:2])})" if external_playlists else ""
        relaxed_note = (
            f"Combinado com busca online ({external_source}{pl_hint}): "
            f"{len(deezer_matched_tracks)} faixa(s) já encontradas no seu Drive e "
            f"{len(external_suggestions)} sugestão(ões) disponíveis para baixar."
        )

    total_found = len(combined_tracks)
    return {
        "query": parsed["query"],
        "suggested_name": parsed["suggested_name"],
        "filters": {
            "genres": parsed["genres"] or (parsed["mood_genres"][:4] if parsed["moods"] else []),
            "moods": parsed["moods"],
            "origin_mode": parsed["origin_mode"],
            "year_min": year_min,
            "year_max": year_max,
            "audio_format": fmt,
            "track_keywords": kw_strict,
            "artists": parsed["artists"],
        },
        "note": relaxed_note,
        "external_source": external_source,
        "external_playlists": external_playlists,
        "deezer_matched_count": len(deezer_matched_tracks),
        "external_suggestions": external_suggestions,
        "total": total_found,
        "tracks": combined_tracks[:limit],
    }
