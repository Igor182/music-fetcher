import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

from genre_lookup import (
    GENRE_CACHE_FILE,
    apply_selection_adjustments,
    ensure_artists_in_cache,
    filter_artists_by_genres,
    get_cached_entry,
    load_genre_cache,
    summarize_top_genres,
)

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.json"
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
RCLONE_IO_TIMEOUT_SECONDS = 120.0

LSD_LINE_RE = re.compile(
    r"^\s*-?\d+\s+\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\s+-?\d+\s+(.+?)\s*$"
)
ARTISTS_COMMENT_RE = re.compile(r"^\s*#\s*ARTISTS\s*:\s*(.+?)\s*$", re.IGNORECASE)
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class RcloneError(Exception):
    """Erro amigável para falhas de rede ou execução do rclone."""

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.message = message
        self.detail = detail


def configure_console_encoding():
    """Garante saída UTF-8 no terminal (especialmente importante no Windows)."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass


def load_config() -> dict:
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


def check_rclone() -> bool:
    if shutil.which("rclone") is None:
        print("\n[ERRO] Dependencia 'rclone' nao encontrada no PATH.")
        if os.name == "nt":
            print("  Windows: instale via 'winget install Rclone.Rclone'")
        else:
            print("  Arch Linux: instale via 'sudo pacman -S rclone'")
        return False
    return True


def strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def sort_key_alpha(name: str) -> tuple[str, str]:
    return (strip_accents(name).casefold(), name.casefold())


def normalize_artist_key(name: str) -> str:
    cleaned = strip_accents(str(name)).lower()
    return re.sub(r"[^a-z0-9]+", "", cleaned)


def is_ignored_folder(folder_name: str, ignored: frozenset[str] = DEFAULT_IGNORED_FOLDERS) -> bool:
    raw_low = folder_name.strip().casefold()
    ascii_low = strip_accents(folder_name).strip().casefold()
    return raw_low in ignored or ascii_low in ignored


def parse_rclone_lsd_output(
    stdout: str,
    ignored: frozenset[str] = DEFAULT_IGNORED_FOLDERS,
) -> list[str]:
    """Extrai nomes de pastas da saída de `rclone lsd`, filtra ignoradas e ordena A-Z."""
    seen: set[str] = set()
    artists: list[str] = []

    for line in stdout.splitlines():
        match = LSD_LINE_RE.match(line)
        if not match:
            continue
        folder = match.group(1).strip().rstrip("/")
        if not folder or is_ignored_folder(folder, ignored):
            continue
        if folder not in seen:
            seen.add(folder)
            artists.append(folder)

    artists.sort(key=sort_key_alpha)
    return artists


def group_audio_files_by_artist(
    files: list[str],
    valid_artists: set[str] | None = None,
) -> dict[str, list[str]]:
    """Agrupa arquivos de áudio por pasta de artista na raiz."""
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


def format_artist_columns(
    artists: list[str],
    counts: dict[str, int] | None = None,
    terminal_width: int | None = None,
) -> str:
    """Formata lista numerada de artistas em 3 ou 4 colunas alinhadas (ordem vertical)."""
    total = len(artists)
    if total == 0:
        return ""

    if terminal_width is None:
        terminal_width = shutil.get_terminal_size(fallback=(120, 30)).columns
    terminal_width = max(40, int(terminal_width))

    if terminal_width >= 136:
        num_cols = 4
    elif terminal_width >= 84:
        num_cols = 3
    elif terminal_width >= 56:
        num_cols = 2
    else:
        num_cols = 1

    num_cols = min(num_cols, total)
    gap = 2
    max_col_width = max(18, (terminal_width - gap * (num_cols - 1)) // num_cols)
    num_w = len(str(total))

    entries: list[str] = []
    for idx, artist in enumerate(artists, start=1):
        prefix = f"[{idx:>{num_w}}] "
        suffix = f" ({counts.get(artist, 0)})" if counts is not None else ""
        available_for_name = max_col_width - len(prefix) - len(suffix)
        if available_for_name < 4:
            display_name = artist[: max(1, available_for_name)]
        elif len(artist) > available_for_name:
            display_name = artist[: available_for_name - 3].rstrip() + "..."
        else:
            display_name = artist
        entries.append(f"{prefix}{display_name}{suffix}")

    rows = math.ceil(total / num_cols)
    grid: list[list[str]] = [[] for _ in range(rows)]
    col_widths: list[int] = [0] * num_cols

    for col in range(num_cols):
        for row in range(rows):
            pos = col * rows + row
            cell = entries[pos] if pos < total else ""
            grid[row].append(cell)
            if len(cell) > col_widths[col]:
                col_widths[col] = len(cell)

    lines: list[str] = []
    spacer = " " * gap
    for row_cells in grid:
        formatted_row: list[str] = []
        last_non_empty = -1
        for i, cell in enumerate(row_cells):
            if cell:
                last_non_empty = i
        for i in range(last_non_empty + 1):
            cell = row_cells[i]
            if i < last_non_empty:
                formatted_row.append(cell.ljust(col_widths[i]))
            else:
                formatted_row.append(cell)
        lines.append(spacer.join(formatted_row))

    return "\n".join(lines)


def parse_number_selection(raw_input: str, max_index: int) -> tuple[list[int], list[str]]:
    """Interpreta números e intervalos (ex: '1, 5, 10-18, 42' ou 'todos')."""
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
    """
    Casa lista colada de artistas contra o catálogo real do Drive.
    Agrupa automaticamente variações como 'Blink 182' e 'blink-182'.
    Retorna: (artistas_selecionados, notas_agrupamento_ou_parcial, termos_nao_encontrados).
    """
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

        # Fallback: busca parcial flexível (ex: 'Red Hot' -> 'Red Hot Chili Peppers')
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


def parse_year_range(anos_input: str) -> tuple[int | None, int | None]:
    anos_input = anos_input.strip()
    if not anos_input:
        return None, None

    if "-" in anos_input:
        partes_ano = [p.strip() for p in anos_input.split("-")]
        if len(partes_ano) == 2 and partes_ano[0].isdigit() and partes_ano[1].isdigit():
            inicio, fim = int(partes_ano[0]), int(partes_ano[1])
            return min(inicio, fim), max(inicio, fim)
        print("[AVISO] Intervalo de anos invalido; filtro de ano sera ignorado.")
        return None, None

    if anos_input.isdigit():
        ano = int(anos_input)
        return ano, ano

    print("[AVISO] Ano invalido; filtro de ano sera ignorado.")
    return None, None


def filter_artist_tracks(
    tracks_by_artist: dict[str, list[str]],
    selected_artists: list[str],
    ano_inicio: int | None = None,
    ano_fim: int | None = None,
    formato_input: str = "",
) -> tuple[list[str], dict[str, int]]:
    """
    Filtra faixas de áudio dos artistas selecionados e devolve caminhos relativos
    compatíveis com Musicolet ('../Artista/Album/faixa.m4a' ou '../Artista/faixa.m4a').
    """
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
    """Normaliza nome da playlist para um nome de arquivo seguro .m3u8."""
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
    """Retorna a cola limpa com os nomes exatos das pastas separados por vírgula."""
    return ", ".join(sorted(set(artists), key=sort_key_alpha))


def _normalize_track_key(line: str) -> str:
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
    """
    Lê uma playlist .m3u8/.m3u existente, detecta os artistas já incluídos
    (tanto pelo cabeçalho '# ARTISTS:' quanto pelos caminhos das faixas) e
    calcula quais artistas do catálogo do Drive ainda estão faltando.
    """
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
        existing_track_keys.add(_normalize_track_key(line))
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
    """Monta conteúdo UTF-8 (LF) do arquivo .m3u8 com cabeçalho '# ARTISTS:'."""
    lines: list[str] = ["#EXTM3U", f"# ARTISTS: {format_artists_cola(artists)}"]

    seen_keys: set[str] = set(existing_track_keys) if existing_track_keys else set()

    if preserved_body_lines:
        lines.extend(preserved_body_lines)

    for track in track_paths:
        key = _normalize_track_key(track)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        lines.append(track)

    return "\n".join(lines) + "\n"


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


def list_drive_artists(remote: str, ignored: frozenset[str]) -> list[str]:
    stdout = run_rclone(
        ["lsd", remote],
        action=f"listar pastas em '{remote}'",
        timeout=RCLONE_LSD_TIMEOUT_SECONDS,
    )
    return parse_rclone_lsd_output(stdout, ignored)


def try_fast_scan_audio_files(
    remote: str,
    artists: list[str],
    timeout: float = FAST_COUNT_TIMEOUT_SECONDS,
) -> tuple[dict[str, list[str]] | None, dict[str, int] | None]:
    """
    Tenta contar arquivos de áudio em todos os artistas dentro do limite de 3s.
    Se exceder o tempo limite, retorna (None, None) para exibir apenas os nomes.
    """
    try:
        res = subprocess.run(
            ["rclone", "lsf", remote, "-R", "--files-only", "--fast-list"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None, None

    if res.returncode != 0:
        return None, None

    valid_set = set(artists)
    grouped = group_audio_files_by_artist(res.stdout.splitlines(), valid_artists=valid_set)
    counts = {artist: len(grouped.get(artist, [])) for artist in artists}
    return grouped, counts


def fetch_tracks_for_artists(
    remote: str,
    selected_artists: list[str],
    cached_files: dict[str, list[str]] | None,
    config: dict,
) -> dict[str, list[str]]:
    """Obtém a lista de arquivos de áudio para os artistas selecionados."""
    if cached_files is not None:
        return {artist: list(cached_files.get(artist, [])) for artist in selected_artists}

    retries = str(config.get("rclone_retries", 5))

    if len(selected_artists) > 12:
        print(f"Lendo catalogo completo de {remote} (muitos artistas selecionados)...")
        stdout = run_rclone(
            ["lsf", remote, "-R", "--files-only", "--fast-list", "--retries", retries],
            action=f"listar faixas de '{remote}'",
            timeout=RCLONE_IO_TIMEOUT_SECONDS,
        )
        return group_audio_files_by_artist(stdout.splitlines(), valid_artists=set(selected_artists))

    result: dict[str, list[str]] = {}
    total = len(selected_artists)
    for idx, artist in enumerate(selected_artists, start=1):
        print(f"  [{idx}/{total}] Lendo faixas de '{artist}'...")
        stdout = run_rclone(
            ["lsf", f"{remote}/{artist}", "-R", "--files-only", "--retries", retries],
            action=f"listar faixas do artista '{artist}'",
            timeout=60.0,
        )
        paths: list[str] = []
        for raw_rel in stdout.splitlines():
            rel = raw_rel.strip().replace("\\", "/").lstrip("/")
            if rel and rel.lower().endswith(AUDIO_EXTENSIONS):
                paths.append(f"{artist}/{rel}")
        paths.sort(key=lambda p: p.casefold())
        result[artist] = paths

    return result


def list_remote_playlists(remote: str) -> list[str]:
    """Lista arquivos .m3u8 e .m3u existentes em gdrive:Músicas/Playlists."""
    playlists_remote = f"{remote}/Playlists"
    try:
        res = subprocess.run(
            ["rclone", "lsf", playlists_remote, "--files-only"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=RCLONE_LSD_TIMEOUT_SECONDS,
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


def scan_catalog_with_display(
    remote: str,
    ignored: frozenset[str],
) -> tuple[list[str], dict[str, list[str]] | None, dict[str, int] | None]:
    """Executa varredura do Drive via `rclone lsd` e tenta contagem rápida (<= 3s)."""
    print(f"\nEscaneando catalogo de artistas em '{remote}'...")
    artists = list_drive_artists(remote, ignored)
    if not artists:
        print(f"[AVISO] Nenhuma pasta de artista encontrada em '{remote}'.")
        return [], None, None

    t0 = time.monotonic()
    cached_files, counts = try_fast_scan_audio_files(
        remote, artists, timeout=FAST_COUNT_TIMEOUT_SECONDS
    )
    elapsed = time.monotonic() - t0

    if counts is not None:
        total_tracks = sum(counts.values())
        print(
            f"[OK] {len(artists)} artista(s) encontrado(s) "
            f"({total_tracks} faixas contadas em {elapsed:.1f}s)."
        )
    else:
        print(
            f"[OK] {len(artists)} artista(s) encontrado(s) "
            "(contagem rapida excedeu 3s; exibindo apenas os nomes das pastas)."
        )

    return artists, cached_files, counts


def prompt_select_artists(artists: list[str]) -> list[str]:
    """Permite selecionar artistas por números/intervalos (Modo A) ou lista colada (Modo B)."""
    while True:
        print("\nComo deseja selecionar os artistas?")
        print("  [A] Por numeros / intervalos (ex: 1, 5, 10-18, 42 ou 'todos')")
        print("  [B] Por nomes / lista colada (ex: Blink 182, Nirvana, Pearl Jam)")
        print("  [0] Cancelar")

        modo = input("Escolha (A/B/0) [Enter = A]: ").strip().lower() or "a"

        if modo in {"0", "c", "cancelar", "sair"}:
            return []

        if modo == "a":
            raw = input(
                "Digite os numeros ou intervalos (ex: 1, 5, 10-18, 42 ou 'todos'): "
            ).strip()
            if not raw:
                print("[AVISO] Nenhum numero informado.")
                continue

            indices, invalid = parse_number_selection(raw, len(artists))
            if invalid:
                print(f"[AVISO] Entradas ignoradas (invalidas ou fora de 1..{len(artists)}): {', '.join(invalid)}")
            if not indices:
                print("[AVISO] Nenhum artista valido selecionado. Tente novamente.")
                continue

            return [artists[i - 1] for i in indices]

        if modo == "b":
            raw = input("Cole os nomes dos artistas separados por virgula: ").strip()
            if not raw:
                print("[AVISO] Nenhum nome informado.")
                continue

            selected, notes, unmatched = match_artists_by_names(raw, artists)

            if notes:
                print("\nCorrespondencias flexiveis / agrupamentos encontrados:")
                for term, matched_list in notes:
                    print(f"  '{term}' -> {', '.join(matched_list)}")

            if unmatched:
                print(f"\n[AVISO] Nao encontrados no Drive ({len(unmatched)}): {', '.join(unmatched)}")

            if not selected:
                print("[AVISO] Nenhum artista do catalogo correspondeu a lista informada. Tente novamente.")
                continue

            return selected

        print("Opcao invalida. Digite A, B ou 0.")


def prompt_optional_filters() -> tuple[int | None, int | None, str]:
    usar = input("\nAplicar filtros extras (ano ou formato de audio)? [s/N]: ").strip().lower()
    if usar not in {"s", "sim", "y", "yes"}:
        return None, None, ""

    anos_input = input("Intervalo de anos (ex: 1990-1999 ou 2005, Enter para ignorar): ").strip()
    formato_input = input("Formato especifico (ex: flac, m4a, mp3, Enter para ignorar): ").strip().lower().lstrip(".")
    ano_inicio, ano_fim = parse_year_range(anos_input)
    return ano_inicio, ano_fim, formato_input


def save_and_upload_playlist(
    filename: str,
    content: str,
    remote: str,
    config: dict,
    total_tracks: int,
    cola: str,
) -> None:
    """Grava UTF-8 (LF), envia para gdrive:Músicas/Playlists e oferece cópia local."""
    tmp_dir = Path(tempfile.gettempdir()) / "playlists_m3u"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_file = tmp_dir / filename

    # UTF-8 sem BOM e quebras de linha LF para compatibilidade com Android/Musicolet
    with open(tmp_file, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)

    print(f"\nEnviando '{filename}' para {remote}/Playlists...")
    try:
        upload_playlist_file(tmp_file, remote, filename, config)
        print(f"[OK] Playlist salva no Drive: {remote}/Playlists/{filename} ({total_tracks} faixas)")
    except RcloneError as err:
        print(f"\n[ERRO] {err.message}")
        if err.detail:
            print(f"       Detalhe: {err.detail}")
        LOCAL_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        fallback_path = LOCAL_OUTPUT_DIR / filename
        shutil.copy2(tmp_file, fallback_path)
        print(f"[AVISO] Copia local de seguranca salva em: {fallback_path}")
        return

    salvar_local = input(
        f"Salvar tambem uma copia local em '{LOCAL_OUTPUT_DIR.name}/'? [s/N]: "
    ).strip().lower()
    if salvar_local in {"s", "sim", "y", "yes"}:
        LOCAL_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        local_dest = LOCAL_OUTPUT_DIR / filename
        shutil.copy2(tmp_file, local_dest)
        print(f"[OK] Copia local salva em: {local_dest}")

    print("\nCola salva no topo do arquivo (# ARTISTS):")
    print(f"  {cola}")


def exibir_resumo_playlist(
    selected_artists: list[str],
    contagem_por_artista: dict[str, int],
    total_faixas: int,
    novos_artistas: set[str] | None = None,
    faixas_anteriores: int | None = None,
) -> str:
    cola = format_artists_cola(selected_artists)
    print("\n========================================")
    print("           RESUMO DA PLAYLIST")
    print("========================================")
    print(f"Artistas incluidos ({len(selected_artists)}):")
    for artist in sorted(selected_artists, key=sort_key_alpha):
        tag = " [NOVO]" if (novos_artistas and artist in novos_artistas) else ""
        qtd = contagem_por_artista.get(artist)
        if qtd is not None:
            print(f"  - {artist} ({qtd} faixas){tag}")
        else:
            print(f"  - {artist}{tag}")

    if faixas_anteriores is not None:
        novas = total_faixas - faixas_anteriores
        print(f"\nFaixas anteriores: {faixas_anteriores} | Novas faixas: +{novas} | Total: {total_faixas}")
    else:
        print(f"\nTotal de musicas encontradas: {total_faixas}")

    print("\nCola pronta (copie para futuras edicoes):")
    print(f"  {cola}")
    print("========================================")
    return cola


def _finalizar_geracao_playlist(
    remote: str,
    artists: list[str],
    selected_artists: list[str],
    cached_files: dict[str, list[str]] | None,
    counts: dict[str, int] | None,
    config: dict,
) -> None:
    """Fluxo compartilhado de filtros extras, resumo, confirmação e envio do .m3u8."""
    while True:
        ano_inicio, ano_fim, formato_input = prompt_optional_filters()

        print("\nColetando faixas dos artistas selecionados...")
        tracks_by_artist = fetch_tracks_for_artists(
            remote, selected_artists, cached_files, config
        )
        faixas_relativas, contagem_por_artista = filter_artist_tracks(
            tracks_by_artist,
            selected_artists,
            ano_inicio=ano_inicio,
            ano_fim=ano_fim,
            formato_input=formato_input,
        )

        cola = exibir_resumo_playlist(
            selected_artists, contagem_por_artista, len(faixas_relativas)
        )

        if not faixas_relativas:
            print("[AVISO] Nenhuma musica encontrada com os criterios selecionados.")
            tentar = input("Deseja ajustar a selecao/filtros? [S/n]: ").strip().lower()
            if tentar in {"n", "nao", "não", "no"}:
                print("Operacao cancelada.")
                return
            mais = prompt_select_artists(artists)
            if mais:
                selected_artists = sorted(set(selected_artists) | set(mais), key=sort_key_alpha)
            continue

        acao = input(
            "\nConfirmar e gerar o arquivo .m3u8? [S = sim / + = adicionar artistas / N = cancelar]: "
        ).strip().lower()

        if acao == "+":
            print("\n" + format_artist_columns(artists, counts=counts))
            extras = prompt_select_artists(artists)
            if extras:
                selected_artists = sorted(set(selected_artists) | set(extras), key=sort_key_alpha)
            continue

        if acao in {"n", "nao", "não", "no", "0"}:
            print("Operacao cancelada.")
            return

        break

    while True:
        nome_raw = input("\nNome da playlist (ex: Rock Anos 90) [Enter para cancelar]: ").strip()
        if not nome_raw:
            print("Operacao cancelada.")
            return
        filename = sanitize_playlist_filename(nome_raw, force_m3u8=True)
        if filename:
            break
        print("[AVISO] Nome de arquivo invalido. Tente outro nome.")

    content = build_m3u8_content(selected_artists, faixas_relativas)
    save_and_upload_playlist(filename, content, remote, config, len(faixas_relativas), cola)


def fluxo_criar_playlist(remote: str, ignored: frozenset[str], config: dict) -> None:
    artists, cached_files, counts = scan_catalog_with_display(remote, ignored)
    if not artists:
        return

    print("\n========================================")
    print("      ARTISTAS NO CATALOGO DO DRIVE")
    print("========================================")
    print(format_artist_columns(artists, counts=counts))
    print("========================================")

    selected_artists = prompt_select_artists(artists)
    if not selected_artists:
        print("Operacao cancelada.")
        return

    _finalizar_geracao_playlist(remote, artists, selected_artists, cached_files, counts, config)


def _format_origin_label(origin_mode: str) -> str:
    if origin_mode == "internacional":
        return "Apenas internacionais"
    if origin_mode == "nacional":
        return "Apenas nacionais (BR)"
    return "Todos (internacionais + nacionais)"


def _format_artist_origin_tag(entry: dict) -> str:
    country = entry.get("country") or ""
    nacional = entry.get("nacional")
    if country:
        return f"[{country}]"
    if nacional is True:
        return "[BR]"
    if nacional is False:
        return "[INTL]"
    return ""


def _exibir_selecao_por_genero(
    artists: list[str],
    selected_indices: set[int],
    cache: dict[str, dict],
    counts: dict[str, int] | None,
    raw_genres: str,
    origin_mode: str,
    matched_tags_by_idx: dict[int, list[str]],
    manually_added_indices: set[int],
) -> str:
    ordered_indices = sorted(selected_indices)
    selected_artists = [artists[i - 1] for i in ordered_indices]
    cola = format_artists_cola(selected_artists)
    num_w = len(str(len(artists)))

    print("\n========================================")
    print("    ARTISTAS ENCONTRADOS POR GENERO")
    print("========================================")
    print(f"Filtro: {raw_genres}  |  Origem: {_format_origin_label(origin_mode)}")
    print(f"Total selecionado: {len(selected_artists)} pasta(s)  (numeros = catalogo geral do Drive)")
    print("----------------------------------------")

    for idx in ordered_indices:
        artist = artists[idx - 1]
        entry = get_cached_entry(artist, cache)
        tags_to_show = matched_tags_by_idx.get(idx) or entry.get("genres") or []
        tags_str = ", ".join(tags_to_show[:4]) if tags_to_show else "sem generos no cache"
        origin_tag = _format_artist_origin_tag(entry)
        count_str = f" ({counts.get(artist, 0)} faixas)" if counts is not None else ""
        extra_tag = " [ADICIONADO]" if idx in manually_added_indices else ""
        origin_part = f" {origin_tag}" if origin_tag else ""
        print(f"  [{idx:>{num_w}}] {artist}{count_str}{origin_part} - {tags_str}{extra_tag}")

    print("----------------------------------------")
    print("Cola pronta (copie para futuras edicoes):")
    print(f"  {cola}")
    print("========================================")
    return cola


def fluxo_buscar_por_genero(
    remote: str,
    ignored: frozenset[str],
    config: dict,
    cache_path: Path = GENRE_CACHE_FILE,
) -> None:
    artists, cached_files, counts = scan_catalog_with_display(remote, ignored)
    if not artists:
        return

    existing_cache = load_genre_cache(cache_path)
    existing_norm_keys = {normalize_artist_key(k) for k in existing_cache if normalize_artist_key(k)}
    uncached_count = sum(
        1
        for a in artists
        if a not in existing_cache and normalize_artist_key(a) not in existing_norm_keys
    )

    if uncached_count > 0:
        print(
            f"\nCache local ({cache_path.name}): {len(artists) - uncached_count}/{len(artists)} "
            "artistas ja mapeados."
        )
        print(
            f"Consultando generos de {uncached_count} novo(s) artista(s) via MusicBrainz/Deezer..."
        )
        print("(O progresso e salvo automaticamente; pressione Ctrl+C para pausar mantendo o cache.)")

    def _on_progress(idx: int, total: int, artist: str, entry: dict | None, net_failed: bool):
        if net_failed:
            print(f"  [{idx}/{total}] {artist} -> [AVISO] erro de rede (tentara novamente depois)")
            return
        if entry and entry.get("genres"):
            top_tags = ", ".join(entry["genres"][:4])
            origin = _format_artist_origin_tag(entry)
            origin_part = f" {origin}" if origin else ""
            print(f"  [{idx}/{total}] {artist} -> {top_tags}{origin_part}")
        else:
            print(f"  [{idx}/{total}] {artist} -> (sem generos encontrados)")

    cache, stats = ensure_artists_in_cache(
        artists,
        cache_path=cache_path,
        progress_cb=_on_progress,
    )

    if stats.get("aborted_offline"):
        print(
            "\n[AVISO] Falha de conexao repetida ao consultar MusicBrainz/Deezer. "
            "Continuando com os artistas ja salvos no cache local."
        )
    elif stats.get("interrupted"):
        print(f"\n[AVISO] Consulta interrompida pelo usuario. Progresso salvo em '{cache_path.name}'.")
        continuar = input("Continuar filtrando com os artistas ja cacheados? [S/n]: ").strip().lower()
        if continuar in {"n", "nao", "não", "no"}:
            print("Operacao cancelada.")
            return
    elif uncached_count > 0:
        print(
            f"[OK] Cache atualizado em '{cache_path.name}' "
            f"(+{stats['fetched']} com generos, {stats['not_found']} sem tags)."
        )
    else:
        print(f"[OK] Todos os {len(artists)} artista(s) carregados instantaneamente do cache '{cache_path.name}'.")

    top_genres = summarize_top_genres(artists, cache, top_n=15)
    if top_genres:
        preview = ", ".join(f"{g} ({n})" for g, n in top_genres)
        print(f"\nPrincipais generos encontrados no seu Drive:\n  {preview}")

    while True:
        raw_genres = input(
            "\nDigite os generos desejados separados por virgula\n"
            "(ex: punk, pop punk, ska, hardcore, nu metal, reggae, alternative) [Enter para cancelar]: "
        ).strip()
        if not raw_genres or raw_genres == "0":
            print("Operacao cancelada.")
            return

        print("\nFiltro de origem dos artistas:")
        print("  [1] Incluir todos (internacionais + nacionais)")
        print("  [2] Apenas internacionais (excluir nacionais/BR)")
        print("  [3] Apenas nacionais (BR)")
        origem_escolha = input("Escolha (1/2/3) [Enter = 1]: ").strip() or "1"
        if origem_escolha == "2":
            origin_mode = "internacional"
        elif origem_escolha == "3":
            origin_mode = "nacional"
        else:
            origin_mode = "todos"

        matches = filter_artists_by_genres(artists, cache, raw_genres, origin_mode=origin_mode)
        if not matches:
            print("\n[AVISO] Nenhum artista do Drive correspondeu a esses generos/filtros.")
            retry = input("Deseja tentar outros generos? [S/n]: ").strip().lower()
            if retry in {"n", "nao", "não", "no"}:
                print("Operacao cancelada.")
                return
            continue

        selected_indices: set[int] = {m["index"] for m in matches}
        matched_tags_by_idx: dict[int, list[str]] = {m["index"]: m["matched_tags"] for m in matches}
        manually_added_indices: set[int] = set()

        refazer_filtro = False
        while True:
            _exibir_selecao_por_genero(
                artists,
                selected_indices,
                cache,
                counts,
                raw_genres,
                origin_mode,
                matched_tags_by_idx,
                manually_added_indices,
            )

            print("\nAjustes rapidos (opcional):")
            print("  - Digite '-12, -45' para remover ou '+88' para incluir do catalogo geral")
            print("  - Digite 'lista' para ver todos os artistas do Drive numerados (1..N)")
            print("  - Digite 'filtro' para refazer a busca por genero")
            print("  - Pressione Enter (ou 'ok') para gerar a playlist .m3u8")
            print("  - Digite '0' para cancelar")

            cmd = input("Ajuste ou Enter para continuar: ").strip()
            cmd_low = cmd.lower()

            if cmd_low in {"", "ok", "s", "sim", "y", "yes", "gerar"}:
                if not selected_indices:
                    print("[AVISO] Nenhum artista restante na selecao. Adicione artistas (+N) ou refaca o filtro.")
                    continue
                break

            if cmd_low in {"0", "c", "cancelar", "n", "nao", "não"}:
                print("Operacao cancelada.")
                return

            if cmd_low in {"lista", "catalogo", "ver", "ls"}:
                print("\n========================================")
                print("      ARTISTAS NO CATALOGO DO DRIVE")
                print("========================================")
                print(format_artist_columns(artists, counts=counts))
                print("========================================")
                continue

            if cmd_low in {"filtro", "refazer", "buscar"}:
                refazer_filtro = True
                break

            updated, added, removed, invalid = apply_selection_adjustments(
                cmd, selected_indices, len(artists)
            )
            selected_indices = updated

            if added:
                manually_added_indices.update(added)
                nomes_add = ", ".join(f"#{i} {artists[i - 1]}" for i in added)
                print(f"[OK] Adicionado(s): {nomes_add}")
            if removed:
                manually_added_indices.difference_update(removed)
                nomes_rem = ", ".join(f"#{i} {artists[i - 1]}" for i in removed)
                print(f"[OK] Removido(s): {nomes_rem}")
            if invalid:
                print(
                    f"[AVISO] Comandos ignorados (use -N ou +N dentro de 1..{len(artists)}): "
                    f"{', '.join(invalid)}"
                )
            if not added and not removed and not invalid:
                print("[AVISO] Nenhuma alteracao aplicada (itens ja estavam incluidos/removidos).")

        if refazer_filtro:
            continue

        selected_artists = sorted(
            [artists[i - 1] for i in selected_indices],
            key=sort_key_alpha,
        )
        _finalizar_geracao_playlist(remote, artists, selected_artists, cached_files, counts, config)
        return


def fluxo_editar_playlist(remote: str, ignored: frozenset[str], config: dict) -> None:
    print(f"\nBuscando playlists existentes em '{remote}/Playlists'...")
    playlists = list_remote_playlists(remote)
    if not playlists:
        print(f"[AVISO] Nenhuma playlist (.m3u8/.m3u) encontrada em '{remote}/Playlists'.")
        return

    print("\n========================================")
    print("     PLAYLISTS EXISTENTES NO DRIVE")
    print("========================================")
    for idx, pl in enumerate(playlists, start=1):
        print(f"  [{idx}] {pl}")
    print("  [0] Cancelar")
    print("========================================")

    while True:
        escolha = input("Escolha o numero da playlist para editar/completar: ").strip()
        if escolha in {"", "0"}:
            print("Operacao cancelada.")
            return
        if escolha.isdigit() and 1 <= int(escolha) <= len(playlists):
            chosen_playlist = playlists[int(escolha) - 1]
            break
        print(f"Opcao invalida. Digite um numero de 1 a {len(playlists)} (ou 0 para cancelar).")

    print(f"\nLendo '{chosen_playlist}'...")
    raw_content = read_remote_playlist(remote, chosen_playlist)

    artists, cached_files, counts = scan_catalog_with_display(remote, ignored)
    if not artists:
        return

    parsed = parse_existing_playlist(raw_content, artists)
    matched_artists: list[str] = parsed["matched_artists"]
    extra_artists: list[str] = parsed["extra_artists"]
    missing_artists: list[str] = parsed["missing_artists"]
    existing_tracks_count = len(parsed["existing_track_lines"])

    print("\n========================================")
    print(f"  PLAYLIST ATUAL: {chosen_playlist}")
    print("========================================")
    print(f"Faixas atuais: {existing_tracks_count}")
    print(f"Artistas do Drive ja incluidos ({len(matched_artists)}):")
    if matched_artists:
        print(f"  {format_artists_cola(matched_artists)}")
    else:
        print("  (nenhum artista do catalogo principal identificado)")

    if extra_artists:
        print(f"Outras pastas/entradas presentes: {', '.join(extra_artists)}")

    if not missing_artists:
        print("\n[OK] Todos os artistas do Drive ja estao nesta playlist!")
        return

    print(f"\nArtistas do Drive que AINDA NAO estao na playlist ({len(missing_artists)}):")
    print("----------------------------------------")
    print(format_artist_columns(missing_artists, counts=counts))
    print("----------------------------------------")

    while True:
        raw_nums = input(
            "\nDigite os numeros dos artistas faltantes para adicionar "
            "(ex: 1, 5, 10-15 ou 'todos'; Enter para cancelar): "
        ).strip()
        if not raw_nums or raw_nums == "0":
            print("Operacao cancelada.")
            return

        indices, invalid = parse_number_selection(raw_nums, len(missing_artists))
        if invalid:
            print(
                f"[AVISO] Entradas ignoradas (invalidas ou fora de 1..{len(missing_artists)}): "
                f"{', '.join(invalid)}"
            )
        if not indices:
            print("[AVISO] Nenhum artista valido selecionado. Tente novamente.")
            continue

        to_add = [missing_artists[i - 1] for i in indices]
        break

    print("\nColetando faixas dos novos artistas selecionados...")
    new_tracks_by_artist = fetch_tracks_for_artists(remote, to_add, cached_files, config)
    new_faixas_relativas, new_counts = filter_artist_tracks(new_tracks_by_artist, to_add)

    # Conta faixas já existentes por artista para o resumo ficar completo
    combined_counts: dict[str, int] = {}
    existing_by_artist: dict[str, int] = {}
    for line in parsed["existing_track_lines"]:
        art = extract_artist_from_track_line(line)
        if art:
            existing_by_artist[art.casefold()] = existing_by_artist.get(art.casefold(), 0) + 1

    for art in matched_artists:
        combined_counts[art] = existing_by_artist.get(art.casefold(), 0)
    for art in extra_artists:
        if art.casefold() in existing_by_artist:
            combined_counts[art] = existing_by_artist[art.casefold()]
    for art in to_add:
        combined_counts[art] = new_counts.get(art, 0)

    # Calcula quantas faixas realmente novas serão adicionadas (sem duplicatas)
    existing_keys: set[str] = parsed["existing_track_keys"]
    truly_new_tracks = [t for t in new_faixas_relativas if _normalize_track_key(t) not in existing_keys]
    total_final_tracks = existing_tracks_count + len(truly_new_tracks)

    all_artists = sorted(set(matched_artists) | set(to_add) | set(extra_artists), key=sort_key_alpha)
    cola = exibir_resumo_playlist(
        all_artists,
        combined_counts,
        total_final_tracks,
        novos_artistas=set(to_add),
        faixas_anteriores=existing_tracks_count,
    )

    confirmar = input("\nSalvar alteracoes na playlist no Drive? [S/n]: ").strip().lower()
    if confirmar in {"n", "nao", "não", "no"}:
        print("Operacao cancelada.")
        return

    target_filename = chosen_playlist
    if chosen_playlist.lower().endswith(".m3u") and not chosen_playlist.lower().endswith(".m3u8"):
        m3u8_name = sanitize_playlist_filename(chosen_playlist, force_m3u8=True)
        converter = input(
            f"Playlist original e '.m3u'. Salvar em UTF-8 como '{m3u8_name}'? [S/n]: "
        ).strip().lower()
        if converter not in {"n", "nao", "não", "no"}:
            target_filename = m3u8_name

    updated_content = build_m3u8_content(
        all_artists,
        truly_new_tracks,
        preserved_body_lines=parsed["preserved_body_lines"],
        existing_track_keys=existing_keys,
    )
    save_and_upload_playlist(
        target_filename,
        updated_content,
        remote,
        config,
        total_final_tracks,
        cola,
    )


def exibir_submenu():
    print("\n========================================")
    print("        GERADOR DE PLAYLISTS (.m3u8)")
    print("========================================")
    print("  [1] Criar nova playlist (selecao manual: numeros ou lista colada)")
    print("  [2] Buscar artistas do Drive por genero (selecao inteligente)")
    print("  [3] Editar / completar playlist existente do Drive")
    print("  [0] Voltar")
    print("========================================")


def main():
    configure_console_encoding()
    if not check_rclone():
        sys.exit(1)

    config = load_config()
    remote = load_remote(config)
    ignored = load_ignored_folders(config)

    while True:
        exibir_submenu()
        try:
            escolha = input("Escolha uma opcao: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            print("\nOperacao cancelada.")
            break

        if escolha in {"0", "sair", "voltar", "q"}:
            break

        try:
            if escolha == "1":
                fluxo_criar_playlist(remote, ignored, config)
            elif escolha == "2":
                fluxo_buscar_por_genero(remote, ignored, config)
            elif escolha == "3":
                fluxo_editar_playlist(remote, ignored, config)
            else:
                print("Opcao invalida. Escolha 1, 2, 3 ou 0.")
        except (KeyboardInterrupt, EOFError):
            print("\nOperacao cancelada.")
        except RcloneError as err:
            print(f"\n[ERRO] {err.message}")
            if err.detail:
                print(f"       Detalhe: {err.detail}")


if __name__ == "__main__":
    main()
