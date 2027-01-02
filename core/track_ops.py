import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Callable

from core.audio_cache import AUDIO_CACHE_DIR, get_cached_audio_path, invalidate_cached_audio
from core.catalog import (
    AUDIO_EXTENSIONS,
    CATALOG_CACHE_FILE,
    SUBPROCESS_NO_WINDOW_FLAGS,
    RcloneError,
    format_rclone_error,
    load_catalog_cache,
    save_catalog_cache,
    sort_key_alpha,
)
from core.covers import (
    ALBUM_YEARS_CACHE_FILE,
    COVERS_CACHE_DIR,
    _detect_image_mime,
    _download_image_bytes,
    clean_album_for_search,
    invalidate_cover_cache,
    lookup_deezer_cover_url,
    lookup_itunes_cover_url,
    lookup_track_metadata,
    save_album_year_cache_entry,
    save_cover_bytes_to_cache,
)
from core.downloader import (
    _build_silent_startupinfo,
    _sanitize_path_segment,
    aplicar_metadados_fallback,
    extrair_metadados_originais,
    run_streaming_subprocess,
)


def _clean_rel_path(rel_path: str) -> str:
    clean = str(rel_path or "").strip().replace("\\", "/").lstrip("/")
    if not clean:
        raise ValueError("Caminho relativo da faixa nao informado.")
    parts = [p for p in clean.split("/") if p]
    if any(p in {".", ".."} for p in parts):
        raise ValueError("Caminho relativo da faixa invalido.")
    ext = Path(clean).suffix.lower()
    if ext not in AUDIO_EXTENSIONS:
        raise ValueError(f"Extensao de audio nao suportada: {ext or '(vazia)'}.")
    return clean


def inspect_track_metadata(
    rel_path: str,
    cache_dir: Path = AUDIO_CACHE_DIR,
) -> dict:
    """Le metadados do arquivo em cache_audio/ (se disponivel) ou extrai do caminho relativo."""
    clean_rel = _clean_rel_path(rel_path)
    cached_file = get_cached_audio_path(clean_rel, cache_dir=cache_dir, touch=False)
    local_path = cached_file if cached_file is not None else Path(clean_rel)
    meta = extrair_metadados_originais(local_path, clean_rel)
    return {
        "path": clean_rel,
        "filename": Path(clean_rel).name,
        "ext": Path(clean_rel).suffix.lower(),
        "artist": meta.get("artist") or "",
        "album_artist": meta.get("album_artist") or meta.get("artist") or "",
        "album": meta.get("album") or "",
        "title": meta.get("title") or Path(clean_rel).stem,
        "year": meta.get("year") or "",
        "track": meta.get("track"),
        "has_cover": bool(meta.get("cover_bytes")),
        "from_audio_cache": cached_file is not None,
    }


def update_catalog_cache_track_move(
    old_rel: str,
    new_rel: str | None,
    cache_path: Path = CATALOG_CACHE_FILE,
) -> None:
    """Atualiza catalogo_cache.json localmente apos renomear/mover ou apagar uma faixa."""
    cache = load_catalog_cache(cache_path)
    if not cache:
        return

    tba: dict[str, list[str]] = cache.setdefault("tracks_by_artist", {})
    counts: dict[str, int] = cache.setdefault("counts", {})
    artists_set = set(cache.get("artists") or [])

    old_norm = old_rel.strip().replace("\\", "/").lstrip("/")
    old_key = old_norm.casefold()
    old_artist = old_norm.split("/", 1)[0] if "/" in old_norm else ""

    if old_artist and old_artist in tba:
        filtered = [p for p in tba[old_artist] if p.strip().replace("\\", "/").lstrip("/").casefold() != old_key]
        if filtered:
            tba[old_artist] = filtered
            counts[old_artist] = len(filtered)
        else:
            tba.pop(old_artist, None)
            counts.pop(old_artist, None)
            artists_set.discard(old_artist)

    if new_rel:
        new_norm = new_rel.strip().replace("\\", "/").lstrip("/")
        if "/" in new_norm:
            new_artist = new_norm.split("/", 1)[0]
            artists_set.add(new_artist)
            lst = tba.setdefault(new_artist, [])
            if all(p.casefold() != new_norm.casefold() for p in lst):
                lst.append(new_norm)
                lst.sort(key=lambda p: p.casefold())
            counts[new_artist] = len(lst)

    sorted_artists = sorted(artists_set, key=sort_key_alpha)
    cache["artists"] = sorted_artists
    cache["total_artists"] = len(sorted_artists)
    cache["total_tracks"] = sum(int(counts.get(a, 0)) for a in sorted_artists)
    save_catalog_cache(cache, cache_path)


def update_track_metadata_on_drive(
    rel_path: str,
    remote: str,
    config: dict,
    *,
    title: str = "",
    artist: str = "",
    album_artist: str = "",
    album: str = "",
    year: str = "",
    track: int | None = None,
    new_filename: str = "",
    auto_fix: bool = False,
    fetch_cover: bool = True,
    organize_folder: bool = False,
    cover_bytes: bytes | None = None,
    cover_mime: str = "",
    cover_url: str = "",
    auto_fetch_cover: bool = False,
    audio_cache_dir: Path = AUDIO_CACHE_DIR,
    catalog_cache_path: Path = CATALOG_CACHE_FILE,
    covers_cache_dir: Path = COVERS_CACHE_DIR,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    """
    Edita metadados/capa de uma faixa no Drive (opcionalmente renomeando ou reorganizando em Artista/Album).
    Grava tags e capa (covr/APIC) com mutagen, envia ao Drive via rclone e atualiza os caches locais.
    """
    clean_rel = _clean_rel_path(rel_path)
    ext = Path(clean_rel).suffix.lower() or ".m4a"
    subprocess_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}

    tmp_dir = Path(tempfile.mkdtemp(prefix=f"mf_edit_{uuid.uuid4().hex[:6]}_"))
    local_file = tmp_dir / Path(clean_rel).name

    try:
        cached = get_cached_audio_path(clean_rel, cache_dir=audio_cache_dir, touch=False)
        if cached is not None:
            if log_cb:
                log_cb(f"[1/4] Usando copia local em cache de '{clean_rel}'...")
            shutil.copy2(cached, local_file)
        else:
            if log_cb:
                log_cb(f"[1/4] Baixando '{clean_rel}' do Google Drive...")
            rc_dl = run_streaming_subprocess(
                ["rclone", "copyto", f"{remote}/{clean_rel}", str(local_file)],
                env=subprocess_env,
                log_cb=log_cb,
            )
            if rc_dl != 0 or not local_file.is_file():
                raise RuntimeError(f"Falha ao baixar '{clean_rel}' do Google Drive (codigo {rc_dl}).")

        orig_meta = extrair_metadados_originais(local_file, clean_rel)

        final_artist = artist.strip() or orig_meta.get("artist") or ""
        final_album_artist = album_artist.strip() or final_artist
        final_album = album.strip() or orig_meta.get("album") or ""
        final_title = title.strip() or orig_meta.get("title") or Path(clean_rel).stem
        final_year = str(year or "").strip() or orig_meta.get("year") or ""
        final_track = track if (isinstance(track, int) and track > 0) else orig_meta.get("track")
        final_cover_bytes = orig_meta.get("cover_bytes")
        final_cover_is_png = bool(orig_meta.get("cover_is_png"))
        custom_cover_applied = False
        custom_cover_mime = ""

        if auto_fix:
            if log_cb:
                log_cb(f"[2/4] Consultando metadados oficiais + capa (Deezer/iTunes) para '{final_artist} - {final_title}'...")
            api_meta = lookup_track_metadata(final_artist, final_title, download_cover=True)
            if api_meta:
                final_artist = api_meta.get("artist") or final_artist
                final_album_artist = api_meta.get("album_artist") or final_artist
                final_album = api_meta.get("album") or final_album
                final_title = api_meta.get("title") or final_title
                final_year = api_meta.get("year") or final_year
                final_track = api_meta.get("track") or final_track
                if api_meta.get("cover_bytes"):
                    final_cover_bytes = api_meta["cover_bytes"]
                    final_cover_is_png = bool(api_meta.get("cover_is_png"))
                    custom_cover_applied = True
                    custom_cover_mime = "image/png" if final_cover_is_png else "image/jpeg"
                if log_cb:
                    log_cb(
                        f"  Encontrado ({api_meta.get('source')}): {final_artist} / {final_album} / "
                        f"{final_title} ({final_year or '----'})"
                    )
            elif log_cb:
                log_cb("  [AVISO] Nenhum resultado oficial encontrado na API; aplicando tags informadas.")
        elif log_cb:
            log_cb(f"[2/4] Preparando tags: {final_artist} / {final_album} / {final_title}")

        # Sobrescreve capa se o usuario enviou imagem, colou URL ou pediu busca automatica
        if cover_bytes:
            conv_bytes, conv_mime = _convert_image_to_embeddable(cover_bytes, cover_mime)
            final_cover_bytes = conv_bytes
            final_cover_is_png = conv_mime == "image/png"
            custom_cover_applied = True
            custom_cover_mime = conv_mime
            if log_cb:
                log_cb(f"  [CAPA] Usando imagem enviada ({len(conv_bytes) // 1024} KB, {conv_mime}).")
        elif str(cover_url or "").strip():
            url_clean = str(cover_url).strip()
            if log_cb:
                log_cb(f"  [CAPA] Baixando capa selecionada de {url_clean}...")
            dl = _download_image_bytes(url_clean)
            if not dl:
                raise ValueError("Nao foi possivel baixar a imagem da URL informada.")
            conv_bytes, conv_mime = _convert_image_to_embeddable(dl[0], dl[1])
            final_cover_bytes = conv_bytes
            final_cover_is_png = conv_mime == "image/png"
            custom_cover_applied = True
            custom_cover_mime = conv_mime
        elif auto_fetch_cover:
            if log_cb:
                log_cb(
                    f"  [CAPA] Buscando capa na internet pelos metadados ({final_artist} / {final_album or final_title})..."
                )
            found_url = None
            if final_artist and final_album:
                found_url = lookup_deezer_cover_url(final_artist, final_album) or lookup_itunes_cover_url(
                    final_artist, final_album
                )
            if not found_url and final_title:
                tr_meta = lookup_track_metadata(final_artist, final_title, download_cover=False)
                found_url = (tr_meta or {}).get("cover_url")
            if found_url:
                dl = _download_image_bytes(found_url)
                if dl:
                    conv_bytes, conv_mime = _convert_image_to_embeddable(dl[0], dl[1])
                    final_cover_bytes = conv_bytes
                    final_cover_is_png = conv_mime == "image/png"
                    custom_cover_applied = True
                    custom_cover_mime = conv_mime
                    if log_cb:
                        log_cb(f"  Capa oficial baixada ({len(conv_bytes) // 1024} KB).")
            elif log_cb:
                log_cb("  [AVISO] Nenhuma capa encontrada na internet para estes metadados.")

        if log_cb:
            log_cb("[3/4] Gravando metadados e capa no arquivo com mutagen...")
        aplicar_metadados_fallback(
            local_file,
            {
                "artist": final_artist,
                "album_artist": final_album_artist,
                "album": final_album,
                "title": final_title,
                "year": final_year,
                "track": final_track,
                "cover_bytes": final_cover_bytes,
                "cover_is_png": final_cover_is_png,
            },
            overwrite=True,
            fetch_cover_if_missing=bool((fetch_cover or auto_fix) and not custom_cover_applied),
        )

        # Determina caminho final no Drive
        parts = clean_rel.split("/")
        cur_parent = "/".join(parts[:-1]) if len(parts) > 1 else ""
        desired_name = new_filename.strip()
        if desired_name:
            desired_stem = Path(desired_name).stem if desired_name.lower().endswith(ext) else desired_name
            safe_file = f"{_sanitize_path_segment(desired_stem, fallback=Path(clean_rel).stem)}{ext}"
        elif organize_folder:
            safe_file = f"{_sanitize_path_segment(final_title, fallback=Path(clean_rel).stem)}{ext}"
        else:
            safe_file = Path(clean_rel).name

        if organize_folder and final_artist:
            art_seg = _sanitize_path_segment(final_artist, fallback=parts[0] if parts else "Desconhecido")
            alb_seg = _sanitize_path_segment(final_album or "Singles", fallback="Singles")
            new_rel = f"{art_seg}/{alb_seg}/{safe_file}"
        else:
            new_rel = f"{cur_parent}/{safe_file}" if cur_parent else safe_file

        moved = new_rel.casefold() != clean_rel.casefold()
        if log_cb:
            if moved:
                log_cb(f"[4/4] Enviando para novo caminho no Drive: {remote}/{new_rel}...")
            else:
                log_cb(f"[4/4] Atualizando arquivo no Drive: {remote}/{new_rel}...")

        rc_up = run_streaming_subprocess(
            ["rclone", "copyto", str(local_file), f"{remote}/{new_rel}"],
            env=subprocess_env,
            log_cb=log_cb,
        )
        if rc_up != 0:
            raise RuntimeError(f"Falha ao enviar arquivo atualizado para o Drive (codigo {rc_up}).")

        if moved:
            if log_cb:
                log_cb(f"  Removendo caminho antigo: {remote}/{clean_rel}...")
            subprocess.run(
                ["rclone", "deletefile", f"{remote}/{clean_rel}"],
                capture_output=True,
                creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
                startupinfo=_build_silent_startupinfo(),
            )
            if cur_parent:
                subprocess.run(
                    ["rclone", "rmdirs", f"{remote}/{cur_parent}"],
                    capture_output=True,
                    creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
                    startupinfo=_build_silent_startupinfo(),
                )

        invalidate_cached_audio(clean_rel, cache_dir=audio_cache_dir)
        if moved:
            invalidate_cached_audio(new_rel, cache_dir=audio_cache_dir)
            update_catalog_cache_track_move(clean_rel, new_rel, cache_path=catalog_cache_path)

        if custom_cover_applied and final_cover_bytes and final_artist and final_album:
            save_cover_bytes_to_cache(
                final_artist,
                final_album,
                final_cover_bytes,
                custom_cover_mime or ("image/png" if final_cover_is_png else "image/jpeg"),
                cache_dir=covers_cache_dir,
            )

        if log_cb:
            log_cb(f"[SUCESSO] Metadados atualizados em '{new_rel}'!")
        return {
            "ok": True,
            "old_path": clean_rel,
            "new_path": new_rel,
            "moved": moved,
            "artist": final_artist,
            "album_artist": final_album_artist,
            "album": final_album,
            "title": final_title,
            "year": final_year,
            "track": final_track,
            "cover_updated": custom_cover_applied,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def delete_track_from_drive(
    rel_path: str,
    remote: str,
    *,
    audio_cache_dir: Path = AUDIO_CACHE_DIR,
    catalog_cache_path: Path = CATALOG_CACHE_FILE,
) -> dict:
    """Apaga permanentemente uma faixa do Google Drive e limpa caches locais."""
    clean_rel = _clean_rel_path(rel_path)
    remote_target = f"{remote}/{clean_rel}"
    try:
        res = subprocess.run(
            ["rclone", "deletefile", remote_target],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60.0,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
            startupinfo=_build_silent_startupinfo(),
        )
    except FileNotFoundError as exc:
        raise RcloneError("Executavel 'rclone' nao encontrado no PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(f"Tempo limite excedido ao apagar '{clean_rel}'.") from exc
    except OSError as exc:
        raise RcloneError(f"Falha ao executar rclone deletefile: {exc}") from exc

    if res.returncode != 0:
        err_low = (res.stderr or "").lower()
        if "object not found" not in err_low and "not found" not in err_low:
            raise format_rclone_error(res.stderr, res.returncode, f"apagar '{clean_rel}' no Drive")

    invalidate_cached_audio(clean_rel, cache_dir=audio_cache_dir)
    update_catalog_cache_track_move(clean_rel, None, cache_path=catalog_cache_path)

    artist = clean_rel.split("/", 1)[0] if "/" in clean_rel else ""
    return {
        "ok": True,
        "deleted_path": clean_rel,
        "artist": artist,
    }


def _convert_image_to_embeddable(data: bytes, mime: str = "") -> tuple[bytes, str]:
    """Garante formato JPEG/PNG compativel com MP4 covr / ID3 APIC / FLAC Picture."""
    detected = _detect_image_mime(data, mime)
    if not detected:
        raise ValueError("Arquivo de capa invalido ou formato nao suportado (use JPG, PNG ou WEBP ate 5 MB).")
    if detected in {"image/jpeg", "image/png"}:
        return data, detected
    # Converte WEBP -> JPEG via Pillow se disponivel
    try:
        from io import BytesIO
        from PIL import Image

        with Image.open(BytesIO(data)) as img:
            rgb = img.convert("RGB")
            buf = BytesIO()
            rgb.save(buf, format="JPEG", quality=92)
            return buf.getvalue(), "image/jpeg"
    except Exception as exc:
        raise ValueError(
            "Imagem WEBP nao pode ser convertida automaticamente (Pillow indisponivel). Envie JPG ou PNG."
        ) from exc


def update_album_on_drive(
    artist: str,
    old_album: str,
    remote: str,
    config: dict,
    *,
    new_album: str = "",
    year: str = "",
    rename_folder: bool = True,
    cover_bytes: bytes | None = None,
    cover_mime: str = "",
    cover_url: str = "",
    auto_fetch_cover: bool = False,
    audio_cache_dir: Path = AUDIO_CACHE_DIR,
    catalog_cache_path: Path = CATALOG_CACHE_FILE,
    covers_cache_dir: Path = COVERS_CACHE_DIR,
    album_years_cache_path: Path = ALBUM_YEARS_CACHE_FILE,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    """
    Edita nome, ano e/ou capa embutida de todas as faixas de um album diretamente
    nos arquivos brutos no Google Drive (mutagen + rclone), atualizando pasta e caches locais.
    """
    clean_artist = str(artist or "").strip().strip("/")
    clean_old_album = str(old_album or "").strip().strip("/")
    if not clean_artist or not clean_old_album:
        raise ValueError("Artista e album originais sao obrigatorios.")

    is_loose_virtual = clean_old_album.lower() in {"(faixas soltas na raiz)", "faixas soltas"}
    cache = load_catalog_cache(catalog_cache_path)
    if not cache:
        raise ValueError("Catalogo local nao encontrado. Atualize o catalogo do Drive primeiro.")

    tba: dict[str, list[str]] = cache.get("tracks_by_artist") or {}
    artist_tracks = tba.get(clean_artist)
    if artist_tracks is None:
        for k, v in tba.items():
            if k.casefold() == clean_artist.casefold():
                clean_artist = k
                artist_tracks = v
                break
    if not artist_tracks:
        raise ValueError(f"Artista '{clean_artist}' nao encontrado no catalogo local.")

    album_tracks: list[str] = []
    for raw_rel in artist_tracks:
        norm = str(raw_rel or "").strip().replace("\\", "/").lstrip("/")
        if not norm or not norm.lower().endswith(AUDIO_EXTENSIONS):
            continue
        parts = [p for p in norm.split("/") if p]
        if is_loose_virtual:
            if len(parts) == 2:
                album_tracks.append(norm)
        else:
            if len(parts) >= 3:
                seg = "/".join(parts[1:-1]).strip()
                if seg.casefold() == clean_old_album.casefold():
                    album_tracks.append(norm)

    if not album_tracks:
        raise ValueError(f"Nenhuma faixa encontrada para o album '{clean_old_album}' de '{clean_artist}'.")

    clean_new_album = str(new_album or "").strip()
    clean_year = str(year or "").strip()
    if clean_year:
        import re as _re

        m_yr = _re.search(r"(19|20)\d{2}", clean_year)
        clean_year = m_yr.group(0) if m_yr else ""

    if is_loose_virtual and not clean_new_album:
        raise ValueError("Informe o novo nome do album para organizar estas faixas.")

    final_album_tag = clean_new_album or (
        clean_album_for_search(clean_old_album) or clean_old_album
    )
    if is_loose_virtual:
        target_folder_seg = _sanitize_path_segment(clean_new_album, fallback="Album")
        will_rename_folder = True
    elif rename_folder and clean_new_album and clean_new_album.casefold() != clean_old_album.casefold():
        target_folder_seg = _sanitize_path_segment(clean_new_album, fallback=clean_old_album)
        will_rename_folder = target_folder_seg.casefold() != clean_old_album.casefold()
    else:
        target_folder_seg = clean_old_album
        will_rename_folder = False

    # Resolve nova capa (upload do PC -> URL -> busca automatica Deezer/iTunes)
    resolved_cover_bytes: bytes | None = None
    resolved_cover_mime: str = ""
    if cover_bytes:
        resolved_cover_bytes, resolved_cover_mime = _convert_image_to_embeddable(cover_bytes, cover_mime)
        if log_cb:
            log_cb(f"[CAPA] Usando imagem enviada ({len(resolved_cover_bytes) // 1024} KB, {resolved_cover_mime}).")
    elif str(cover_url or "").strip():
        url_clean = str(cover_url).strip()
        if log_cb:
            log_cb(f"[CAPA] Baixando nova capa de {url_clean}...")
        dl = _download_image_bytes(url_clean)
        if not dl:
            raise ValueError("Nao foi possivel baixar a imagem da URL informada.")
        resolved_cover_bytes, resolved_cover_mime = _convert_image_to_embeddable(dl[0], dl[1])
    elif auto_fetch_cover:
        if log_cb:
            log_cb(f"[CAPA] Buscando capa oficial no Deezer / iTunes para '{clean_artist} - {final_album_tag}'...")
        found_url = lookup_deezer_cover_url(clean_artist, final_album_tag) or lookup_itunes_cover_url(
            clean_artist, final_album_tag
        )
        if not found_url:
            raise ValueError(
                f"Nenhuma capa oficial encontrada no Deezer/iTunes para '{clean_artist} - {final_album_tag}'."
            )
        dl = _download_image_bytes(found_url)
        if not dl:
            raise ValueError("Falha ao baixar a capa encontrada na API.")
        resolved_cover_bytes, resolved_cover_mime = _convert_image_to_embeddable(dl[0], dl[1])
        if log_cb:
            log_cb(f"  Capa oficial baixada ({len(resolved_cover_bytes) // 1024} KB).")

    name_changed = bool(clean_new_album and clean_new_album.casefold() != clean_old_album.casefold())
    if not name_changed and not clean_year and not resolved_cover_bytes and not will_rename_folder:
        raise ValueError("Nenhuma alteracao informada (altere o nome, o ano ou escolha uma nova capa).")

    cover_is_png = resolved_cover_mime == "image/png"
    subprocess_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"mf_albedit_{uuid.uuid4().hex[:6]}_"))

    updated_tracks: list[dict] = []
    failed_tracks: list[dict] = []
    total = len(album_tracks)

    if log_cb:
        log_cb(
            f"Iniciando edicao do album '{clean_old_album}' -> '{final_album_tag}' "
            f"({total} faixa(s) em '{clean_artist}')..."
        )

    try:
        for idx, rel_path in enumerate(album_tracks, start=1):
            filename = Path(rel_path).name
            local_file = tmp_dir / f"{idx:03d}_{filename}"
            try:
                cached = get_cached_audio_path(rel_path, cache_dir=audio_cache_dir, touch=False)
                if cached is not None:
                    if log_cb:
                        log_cb(f"[{idx}/{total}] Lendo do cache local: {filename}")
                    shutil.copy2(cached, local_file)
                else:
                    if log_cb:
                        log_cb(f"[{idx}/{total}] Baixando do Drive: {filename}")
                    rc_dl = run_streaming_subprocess(
                        ["rclone", "copyto", f"{remote}/{rel_path}", str(local_file)],
                        env=subprocess_env,
                    )
                    if rc_dl != 0 or not local_file.is_file():
                        raise RuntimeError(f"rclone copyto download falhou (codigo {rc_dl})")

                orig_meta = extrair_metadados_originais(local_file, rel_path)
                meta_payload = {
                    "artist": orig_meta.get("artist") or clean_artist,
                    "album_artist": orig_meta.get("album_artist") or clean_artist,
                    "album": final_album_tag,
                    "title": orig_meta.get("title") or Path(filename).stem,
                    "year": clean_year or orig_meta.get("year") or "",
                    "track": orig_meta.get("track"),
                    "cover_bytes": resolved_cover_bytes if resolved_cover_bytes is not None else orig_meta.get("cover_bytes"),
                    "cover_is_png": cover_is_png if resolved_cover_bytes is not None else bool(orig_meta.get("cover_is_png")),
                }

                aplicar_metadados_fallback(
                    local_file,
                    meta_payload,
                    overwrite=True,
                    fetch_cover_if_missing=False,
                )

                if will_rename_folder:
                    new_rel = f"{clean_artist}/{target_folder_seg}/{filename}"
                else:
                    new_rel = rel_path

                moved = new_rel.casefold() != rel_path.casefold()
                rc_up = run_streaming_subprocess(
                    ["rclone", "copyto", str(local_file), f"{remote}/{new_rel}"],
                    env=subprocess_env,
                )
                if rc_up != 0:
                    raise RuntimeError(f"rclone copyto upload falhou (codigo {rc_up})")

                if moved:
                    subprocess.run(
                        ["rclone", "deletefile", f"{remote}/{rel_path}"],
                        capture_output=True,
                        creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
                        startupinfo=_build_silent_startupinfo(),
                    )

                invalidate_cached_audio(rel_path, cache_dir=audio_cache_dir)
                if moved:
                    invalidate_cached_audio(new_rel, cache_dir=audio_cache_dir)
                    update_catalog_cache_track_move(rel_path, new_rel, cache_path=catalog_cache_path)

                updated_tracks.append(
                    {
                        "old_path": rel_path,
                        "new_path": new_rel,
                        "moved": moved,
                        "title": meta_payload["title"],
                        "artist": clean_artist,
                        "album": target_folder_seg,
                    }
                )
                if log_cb:
                    action_txt = f"movida -> {target_folder_seg}/{filename}" if moved else "tags/capa atualizadas no Drive"
                    log_cb(f"  OK [{idx}/{total}] {filename} ({action_txt})")
            except Exception as err:
                failed_tracks.append({"path": rel_path, "error": str(err)})
                if log_cb:
                    log_cb(f"  [ERRO] [{idx}/{total}] {filename}: {err}")
            finally:
                try:
                    local_file.unlink(missing_ok=True)
                except OSError:
                    pass

        if will_rename_folder and not is_loose_virtual and updated_tracks and not failed_tracks:
            if log_cb:
                log_cb(f"Limpando pasta antiga vazia: {remote}/{clean_artist}/{clean_old_album}...")
            subprocess.run(
                ["rclone", "rmdirs", f"{remote}/{clean_artist}/{clean_old_album}"],
                capture_output=True,
                creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
                startupinfo=_build_silent_startupinfo(),
            )

        # Atualiza cache de capas e ano do album
        invalidate_cover_cache(clean_artist, clean_old_album, cache_dir=covers_cache_dir)
        invalidate_cover_cache(clean_artist, target_folder_seg, cache_dir=covers_cache_dir)
        if resolved_cover_bytes:
            save_cover_bytes_to_cache(
                clean_artist,
                target_folder_seg,
                resolved_cover_bytes,
                resolved_cover_mime,
                cache_dir=covers_cache_dir,
            )
            if final_album_tag.casefold() != target_folder_seg.casefold():
                save_cover_bytes_to_cache(
                    clean_artist,
                    final_album_tag,
                    resolved_cover_bytes,
                    resolved_cover_mime,
                    cache_dir=covers_cache_dir,
                )

        if clean_year:
            save_album_year_cache_entry(
                clean_artist,
                target_folder_seg,
                clean_year,
                cache_path=album_years_cache_path,
            )

        if not updated_tracks:
            raise RuntimeError("Nenhuma faixa do album pode ser atualizada no Google Drive.")

        if log_cb:
            log_cb(
                f"[SUCESSO] Album atualizado no Drive: {len(updated_tracks)}/{total} faixa(s) concluida(s)"
                + (f", {len(failed_tracks)} falha(s)." if failed_tracks else ".")
            )

        return {
            "ok": True,
            "artist": clean_artist,
            "old_album": clean_old_album,
            "new_album": final_album_tag,
            "new_folder": target_folder_seg,
            "folder_renamed": will_rename_folder,
            "year": clean_year,
            "cover_updated": resolved_cover_bytes is not None,
            "updated_count": len(updated_tracks),
            "failed_count": len(failed_tracks),
            "updated_tracks": updated_tracks,
            "failed_tracks": failed_tracks,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
