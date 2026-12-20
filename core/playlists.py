import re
import shutil
import subprocess
import tempfile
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
