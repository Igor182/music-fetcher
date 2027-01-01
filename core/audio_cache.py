import hashlib
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

from core.catalog import (
    BASE_DIR,
    SUBPROCESS_NO_WINDOW_FLAGS,
    RcloneError,
    format_rclone_error,
    normalize_artist_key,
)
from core.downloader import _build_silent_startupinfo

AUDIO_CACHE_DIR = BASE_DIR / "cache_audio"
DEFAULT_AUDIO_CACHE_MB = 4096  # 4 GB padrao
MIN_AUDIO_CACHE_MB = 256       # 256 MB minimo
MAX_AUDIO_CACHE_MB = 65536     # 64 GB maximo
AUDIO_CACHE_MAX_BYTES = DEFAULT_AUDIO_CACHE_MB * 1024 * 1024  # 4 GB (4096 MB)
RCLONE_CACHE_DOWNLOAD_TIMEOUT = 180.0
RCLONE_STREAM_FAST_FLAGS = (
    "--buffer-size",
    "16M",
    "--low-level-retries",
    "6",
    "--retries",
    "3",
    "--contimeout",
    "20s",
    "--log-level",
    "ERROR",
)
RCLONE_CACHE_FAST_FLAGS = (
    "--no-traverse",
    "--no-check-dest",
    "--ignore-times",
    "--buffer-size",
    "16M",
    "--retries",
    "3",
    "--low-level-retries",
    "6",
    "--contimeout",
    "20s",
)
STALE_PART_MAX_AGE_SECONDS = 3600.0

_LOCK_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}
_LRU_LOCK = threading.Lock()


def _get_path_lock(key: str) -> threading.Lock:
    with _LOCK_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[key] = lock
        return lock


def normalize_cache_rel_path(rel_path: str) -> str:
    return str(rel_path or "").strip().replace("\\", "/").lstrip("/")


def make_audio_cache_path(rel_path: str, cache_dir: Path = AUDIO_CACHE_DIR) -> Path:
    """Gera caminho deterministico e seguro no disco dentro de cache_audio/ mantendo a extensao."""
    clean = normalize_cache_rel_path(rel_path)
    ext = Path(clean).suffix.lower() or ".m4a"
    digest = hashlib.sha1(clean.casefold().encode("utf-8")).hexdigest()[:16]
    stem_slug = normalize_artist_key(Path(clean).stem)[:32]
    stem_slug = re.sub(r"[^a-z0-9]+", "", stem_slug) or "track"
    return cache_dir / f"{stem_slug}_{digest}{ext}"


def touch_cache_file(file_path: Path) -> None:
    """Atualiza mtime para registrar acesso recente na politica LRU."""
    try:
        os.utime(file_path, None)
    except OSError:
        pass


def get_cached_audio_path(
    rel_path: str,
    cache_dir: Path = AUDIO_CACHE_DIR,
    touch: bool = True,
) -> Path | None:
    """Retorna o caminho em cache_audio/ se ja existir localmente e nao estiver vazio."""
    target = make_audio_cache_path(rel_path, cache_dir=cache_dir)
    try:
        if target.is_file() and target.stat().st_size > 0:
            if touch:
                touch_cache_file(target)
            return target
    except OSError:
        pass
    return None


def invalidate_cached_audio(rel_path: str, cache_dir: Path = AUDIO_CACHE_DIR) -> bool:
    """Remove uma faixa especifica do cache local (ex: apos substituicao no Drive)."""
    target = make_audio_cache_path(rel_path, cache_dir=cache_dir)
    try:
        if target.is_file():
            target.unlink()
            return True
    except OSError:
        pass
    return False


def enforce_lru_limit(
    cache_dir: Path = AUDIO_CACHE_DIR,
    max_bytes: int = AUDIO_CACHE_MAX_BYTES,
    protect_path: Path | None = None,
) -> dict:
    """
    Aplica politica LRU em cache_audio/: remove os arquivos menos recentemente acessados
    (menor mtime) ate que o tamanho total fique <= max_bytes (padrao 4 GB).
    """
    if not cache_dir.is_dir():
        return {"total_bytes": 0, "file_count": 0, "evicted_count": 0, "evicted_bytes": 0}

    protected_resolved = protect_path.resolve() if protect_path is not None else None
    now = time.time()

    with _LRU_LOCK:
        entries: list[tuple[float, int, Path]] = []
        total_bytes = 0

        for entry in cache_dir.iterdir():
            try:
                if not entry.is_file():
                    continue
                st = entry.stat()
                if entry.name.endswith(".part") or entry.name.startswith("."):
                    if (now - st.st_mtime) > STALE_PART_MAX_AGE_SECONDS:
                        entry.unlink(missing_ok=True)
                    continue
                entries.append((st.st_mtime, st.st_size, entry))
                total_bytes += st.st_size
            except OSError:
                continue

        evicted_count = 0
        evicted_bytes = 0

        if total_bytes > max_bytes:
            # Ordena pelo mtime mais antigo primeiro (LRU)
            entries.sort(key=lambda item: item[0])
            for _mtime, size, path in entries:
                if total_bytes <= max_bytes:
                    break
                if protected_resolved is not None:
                    try:
                        if path.resolve() == protected_resolved:
                            continue
                    except OSError:
                        pass
                try:
                    path.unlink()
                    total_bytes -= size
                    evicted_count += 1
                    evicted_bytes += size
                except OSError:
                    # Arquivo pode estar em uso momentaneo no Windows; pula para o proximo mais antigo
                    continue

        remaining_files = max(0, len(entries) - evicted_count)
        return {
            "total_bytes": max(0, total_bytes),
            "file_count": remaining_files,
            "evicted_count": evicted_count,
            "evicted_bytes": evicted_bytes,
        }


def get_audio_cache_stats(
    cache_dir: Path = AUDIO_CACHE_DIR,
    max_bytes: int = AUDIO_CACHE_MAX_BYTES,
) -> dict:
    if not cache_dir.is_dir():
        return {"file_count": 0, "total_bytes": 0, "max_bytes": max_bytes}
    total_bytes = 0
    file_count = 0
    for entry in cache_dir.iterdir():
        try:
            if not entry.is_file() or entry.name.endswith(".part") or entry.name.startswith("."):
                continue
            total_bytes += entry.stat().st_size
            file_count += 1
        except OSError:
            continue
    return {
        "file_count": file_count,
        "total_bytes": total_bytes,
        "max_bytes": max_bytes,
    }


def list_cached_audio_entries(cache_dir: Path = AUDIO_CACHE_DIR) -> list[dict]:
    """Lista arquivos validos em cache_audio/ com tamanho, extensao e mtime."""
    if not cache_dir.is_dir():
        return []
    entries: list[dict] = []
    for entry in cache_dir.iterdir():
        try:
            if not entry.is_file() or entry.name.endswith(".part") or entry.name.startswith("."):
                continue
            st = entry.stat()
            if st.st_size <= 0:
                continue
            entries.append(
                {
                    "filename": entry.name,
                    "size_bytes": int(st.st_size),
                    "mtime": float(st.st_mtime),
                    "ext": entry.suffix.lower().lstrip(".") or "audio",
                }
            )
        except OSError:
            continue
    return entries


def delete_cached_audio_filename(filename: str, cache_dir: Path = AUDIO_CACHE_DIR) -> int:
    """Remove um arquivo especifico dentro de cache_audio/ (sem path traversal). Retorna bytes liberados."""
    raw = str(filename or "").strip()
    clean_name = Path(raw).name
    if not clean_name or clean_name != raw or clean_name.startswith("."):
        return 0
    target = cache_dir / clean_name
    try:
        resolved_dir = cache_dir.resolve()
        resolved_target = target.resolve()
        if resolved_target.parent != resolved_dir or not resolved_target.is_file():
            return 0
        size = int(resolved_target.stat().st_size)
        resolved_target.unlink()
        return size
    except OSError:
        return 0


def clear_audio_cache(
    cache_dir: Path = AUDIO_CACHE_DIR,
    keep_fraction: float = 0.0,
) -> dict:
    """Limpa todo cache_audio/ ou mantem apenas a fracao mais recente (ex: 0.5 = remove 50% mais antigos)."""
    if not cache_dir.is_dir():
        return {"removed_count": 0, "freed_bytes": 0}
    with _LRU_LOCK:
        items = list_cached_audio_entries(cache_dir)
        if not items:
            return {"removed_count": 0, "freed_bytes": 0}
        items.sort(key=lambda x: x["mtime"])  # mais antigos primeiro
        if keep_fraction <= 0.0:
            to_remove = items
        else:
            keep_cnt = max(0, int(len(items) * min(0.95, keep_fraction)))
            to_remove = items[: max(0, len(items) - keep_cnt)]
        removed = 0
        freed = 0
        for it in to_remove:
            target = cache_dir / it["filename"]
            try:
                target.unlink()
                removed += 1
                freed += it["size_bytes"]
            except OSError:
                continue
        return {"removed_count": removed, "freed_bytes": freed}


def _download_remote_to_file(remote: str, clean_rel: str, dest_path: Path) -> None:
    remote_target = f"{remote}/{clean_rel}"
    cmd = ["rclone", "copyto", *RCLONE_CACHE_FAST_FLAGS, remote_target, str(dest_path)]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=RCLONE_CACHE_DOWNLOAD_TIMEOUT,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
            startupinfo=_build_silent_startupinfo(),
        )
    except FileNotFoundError as exc:
        raise RcloneError("Executavel 'rclone' nao encontrado no PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(f"Tempo limite excedido ao baixar '{clean_rel}' para o cache local.") from exc
    except OSError as exc:
        raise RcloneError(f"Falha ao executar rclone ao baixar '{clean_rel}': {exc}") from exc

    if res.returncode != 0:
        raise format_rclone_error(res.stderr, res.returncode, f"baixar '{clean_rel}' para o cache")


def ensure_audio_cached(
    remote: str,
    rel_path: str,
    cache_dir: Path = AUDIO_CACHE_DIR,
    max_bytes: int = AUDIO_CACHE_MAX_BYTES,
) -> Path:
    """
    Garante que a faixa esteja no cache local cache_audio/:
    - Se ja existir, atualiza mtime e retorna imediatamente.
    - Usa lock por path para evitar downloads duplicados em requisicoes simultaneas.
    - Baixa para arquivo temporario .part e move atomicamente para evitar corrupcao.
    - Aplica limpeza LRU de 4 GB apos salvar.
    """
    clean_rel = normalize_cache_rel_path(rel_path)
    if not clean_rel:
        raise ValueError("Caminho relativo da faixa vazio.")

    hit = get_cached_audio_path(clean_rel, cache_dir=cache_dir, touch=True)
    if hit is not None:
        return hit

    lock = _get_path_lock(clean_rel.casefold())
    with lock:
        # Revalida apos adquirir lock (outra thread/prefetch pode ter acabado de baixar)
        hit = get_cached_audio_path(clean_rel, cache_dir=cache_dir, touch=True)
        if hit is not None:
            return hit

        cache_dir.mkdir(parents=True, exist_ok=True)
        final_path = make_audio_cache_path(clean_rel, cache_dir=cache_dir)
        tmp_path = cache_dir / f".{final_path.name}.{uuid.uuid4().hex[:8]}.part"

        try:
            _download_remote_to_file(remote, clean_rel, tmp_path)
            if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
                raise RcloneError(f"Arquivo vazio ou nao encontrado no Drive: '{clean_rel}'.")
            os.replace(tmp_path, final_path)
            touch_cache_file(final_path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

        enforce_lru_limit(cache_dir=cache_dir, max_bytes=max_bytes, protect_path=final_path)
        return final_path
