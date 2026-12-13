import json
import re
import subprocess
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable

from mutagen import File as MutagenFile

from core.catalog import (
    AUDIO_EXTENSIONS,
    BASE_DIR,
    DEFAULT_IGNORED_FOLDERS,
    SUBPROCESS_NO_WINDOW_FLAGS,
    RcloneError,
    is_ignored_folder,
    normalize_artist_key,
    run_rclone,
    sort_key_alpha,
)
from core.downloader import safe_rmtree

RELATORIO_PATH = BASE_DIR / "auditoria_catalogo.txt"

PADROES_SUSPEITOS = re.compile(
    r"\b(official\s*video|music\s*video|videoclipe|lyric\s*video|visualizer|"
    r"live|ao\s*vivo|clip|clipe|full\s*album|teaser|trailer)\b",
    re.IGNORECASE,
)

TAMANHO_MIN_BYTES = 1_300_000
TAMANHO_MAX_LOSSY_BYTES = 14_500_000
DURACAO_MAX_SEGUNDOS = 450
BITRATE_MIN_KBPS = 128


def pontuar_grafia(nome: str) -> int:
    palavras = re.findall(r"[A-Za-zÀ-ÿ0-9]+", nome)
    return sum(1 for p in palavras if p[0].isupper())


def contar_arquivos_pasta_remota(remote: str, pasta: str) -> int:
    res = subprocess.run(
        ["rclone", "lsf", f"{remote}/{pasta}", "-R", "--files-only"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
    )
    if res.returncode != 0:
        return 0
    return sum(1 for l in res.stdout.splitlines() if l.strip())


def find_duplicate_artist_groups(
    remote: str,
    ignored: frozenset[str] = DEFAULT_IGNORED_FOLDERS,
    counts_hint: dict[str, int] | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> list[dict]:
    """Detecta grupos de pastas duplicadas na raiz (ex: 'Blink 182' e 'blink-182')."""
    if log_cb:
        log_cb(f"Listando pastas na raiz de '{remote}'...")
    stdout = run_rclone(["lsf", remote, "--dirs-only"], action=f"listar pastas em '{remote}'")
    pastas = [l.strip().rstrip("/") for l in stdout.splitlines() if l.strip()]

    grupos: dict[str, list[str]] = {}
    for p in pastas:
        if is_ignored_folder(p, ignored):
            continue
        chave = normalize_artist_key(p)
        if not chave:
            continue
        grupos.setdefault(chave, []).append(p)

    duplicados = {k: sorted(v, key=sort_key_alpha) for k, v in grupos.items() if len(v) > 1}
    if log_cb:
        log_cb(f"[OK] {len(duplicados)} grupo(s) de pastas duplicadas encontrado(s).")

    result: list[dict] = []
    for chave, opcoes in sorted(duplicados.items()):
        contagens = {}
        for p in opcoes:
            if counts_hint is not None and p in counts_hint:
                contagens[p] = counts_hint[p]
            else:
                contagens[p] = contar_arquivos_pasta_remota(remote, p)

        sugerida = max(opcoes, key=lambda p: (contagens[p], pontuar_grafia(p)))
        result.append(
            {
                "key": chave,
                "suggested": sugerida,
                "options": [
                    {
                        "name": p,
                        "count": contagens[p],
                        "suggested": p == sugerida,
                    }
                    for p in opcoes
                ],
            }
        )

    return result


def merge_artist_folders(
    remote: str,
    origins: list[str],
    destination: str,
    config: dict,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    """Mescla pastas de origem na pasta destino no Google Drive."""
    dest = destination.strip()
    orig_list = [o.strip() for o in origins if o.strip() and o.strip() != dest]
    if not dest or not orig_list:
        raise ValueError("Informe destino e pelo menos uma pasta de origem diferente.")

    merged: list[str] = []
    for origem in orig_list:
        if log_cb:
            log_cb(f"Mesclando '{origem}' --> '{dest}'...")
        run_rclone(
            [
                "move",
                f"{remote}/{origem}",
                f"{remote}/{dest}",
                "--delete-empty-src-dirs",
                "--ignore-existing",
                "--transfers",
                str(config.get("rclone_transfers", 3)),
                "--checkers",
                str(config.get("rclone_checkers", 4)),
                "--tpslimit",
                str(config.get("rclone_tpslimit", 2)),
                "--retries",
                str(config.get("rclone_retries", 5)),
                "--log-level",
                "ERROR",
            ],
            action=f"mesclar '{origem}' em '{dest}'",
            timeout=300.0,
        )
        subprocess.run(
            ["rclone", "rmdirs", f"{remote}/{origem}"],
            capture_output=True,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
        )
        subprocess.run(
            ["rclone", "rmdir", f"{remote}/{origem}"],
            capture_output=True,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
        )
        merged.append(origem)
        if log_cb:
            log_cb(f"[OK] '{origem}' unificada em '{dest}'.")

    return {"ok": True, "destination": dest, "merged": merged}


def formatar_duracao(segundos: float) -> str:
    m, s = divmod(int(segundos), 60)
    return f"{m}:{s:02d}"


def inspecionar_arquivo_local(remote_alvo: str, rel_path: str) -> tuple[float | None, int | None]:
    tmp_dir = BASE_DIR / f".tmp_audit_{uuid.uuid4().hex[:8]}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    local_file = tmp_dir / Path(rel_path).name
    try:
        res = subprocess.run(
            ["rclone", "copyto", f"{remote_alvo}/{rel_path}", str(local_file)],
            capture_output=True,
            creationflags=SUBPROCESS_NO_WINDOW_FLAGS,
        )
        if res.returncode != 0 or not local_file.is_file():
            return None, None

        duracao = None
        bitrate_kbps = None
        try:
            audio = MutagenFile(local_file)
            if audio and getattr(audio, "info", None):
                duracao = getattr(audio.info, "length", None)
                br = getattr(audio.info, "bitrate", None)
                if br:
                    bitrate_kbps = int(br // 1000)
        except Exception:
            pass
        return duracao, bitrate_kbps
    finally:
        safe_rmtree(tmp_dir)


def analyze_audit_items(
    itens: list[dict],
    remote_alvo: str,
    prefix_artist: str = "",
    inspect_tags: bool = False,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    """Analisa itens vindos do `rclone lsjson` e produz estrutura para tabela GUI e relatório TXT."""
    arquivos_audio = [
        it for it in itens if Path(str(it.get("Path", ""))).suffix.lower() in AUDIO_EXTENSIONS
    ]

    rows: list[dict] = []
    suspeitos_nome: list[str] = []
    suspeitos_bitrate: list[str] = []
    suspeitos_duracao: list[str] = []

    for it in sorted(arquivos_audio, key=lambda x: str(x.get("Path", ""))):
        rel = str(it.get("Path", "")).replace("\\", "/").lstrip("/")
        full_rel = f"{prefix_artist}/{rel}" if prefix_artist else rel
        size = int(it.get("Size") or 0)
        ext = Path(rel).suffix.lower()
        size_mb = round(size / (1024 * 1024), 2)

        m_termo = PADROES_SUSPEITOS.search(Path(rel).stem)
        flag_tamanho_baixo = size < TAMANHO_MIN_BYTES
        flag_tamanho_alto = ext in {".m4a", ".mp3", ".opus", ".ogg"} and size > TAMANHO_MAX_LOSSY_BYTES

        if not (m_termo or flag_tamanho_baixo or flag_tamanho_alto):
            continue

        duracao = None
        bitrate_kbps = None
        if inspect_tags:
            if log_cb:
                log_cb(f"  Inspecionando tags: {full_rel}")
            duracao, bitrate_kbps = inspecionar_arquivo_local(remote_alvo, rel)

        categories: list[str] = []
        reasons: list[str] = []

        if m_termo:
            categories.append("clip_live")
            detalhe = f" | duracao: {formatar_duracao(duracao)}" if duracao else ""
            reasons.append(f"Termo suspeito: '{m_termo.group(0)}'")
            suspeitos_nome.append(f"{full_rel} (termo: '{m_termo.group(0)}' | {size_mb:.2f} MB{detalhe})")

        if bitrate_kbps is not None:
            if bitrate_kbps < BITRATE_MIN_KBPS:
                categories.append("low_bitrate")
                reasons.append(f"Bitrate baixo: {bitrate_kbps} kbps")
                suspeitos_bitrate.append(f"{full_rel} ({bitrate_kbps} kbps | {size_mb:.2f} MB)")
        elif flag_tamanho_baixo:
            kbps_est = int((size * 8) / 180 / 1000)
            categories.append("low_bitrate")
            reasons.append(f"Arquivo pequeno ({size_mb:.2f} MB, ~{kbps_est} kbps est.)")
            suspeitos_bitrate.append(f"{full_rel} ({size_mb:.2f} MB | ~{kbps_est} kbps estimados p/ 3min)")

        if duracao is not None:
            if duracao > DURACAO_MAX_SEGUNDOS:
                categories.append("long_duration")
                reasons.append(f"Duracao longa: {formatar_duracao(duracao)}")
                suspeitos_duracao.append(f"{full_rel} (duracao: {formatar_duracao(duracao)} | {size_mb:.2f} MB)")
        elif flag_tamanho_alto:
            min_est = (size * 8) / (256_000 * 60)
            categories.append("long_duration")
            reasons.append(f"Arquivo grande ({size_mb:.2f} MB, ~{min_est:.1f} min est.)")
            suspeitos_duracao.append(f"{full_rel} ({size_mb:.2f} MB | ~{min_est:.1f} min estimados a 256 kbps)")

        if not categories:
            continue

        parts = full_rel.split("/")
        artist_name = parts[0] if len(parts) >= 2 else ""
        album_name = parts[1] if len(parts) >= 3 else "(Raiz)"
        rows.append(
            {
                "path": full_rel,
                "artist": artist_name,
                "album": album_name,
                "filename": parts[-1],
                "ext": ext.lstrip("."),
                "size_mb": size_mb,
                "duration": formatar_duracao(duracao) if duracao is not None else None,
                "bitrate_kbps": bitrate_kbps,
                "categories": categories,
                "primary_category": categories[0],
                "reason": " · ".join(reasons),
            }
        )

    return {
        "total_analyzed": len(arquivos_audio),
        "items": rows,
        "summary": {
            "clip_live": len(suspeitos_nome),
            "low_bitrate": len(suspeitos_bitrate),
            "long_duration": len(suspeitos_duracao),
            "total_issues": len(rows),
        },
        "suspeitos_nome": suspeitos_nome,
        "suspeitos_bitrate": suspeitos_bitrate,
        "suspeitos_duracao": suspeitos_duracao,
    }


def run_catalog_audit(
    remote_base: str,
    artist_filter: str | None = None,
    inspect_tags: bool = False,
    save_report: bool = True,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    artist_clean = (artist_filter or "").strip().strip("/")
    remote_alvo = f"{remote_base}/{artist_clean}" if artist_clean else remote_base
    titulo_escopo = f"Artista: {artist_clean}" if artist_clean else f"Catalogo completo ({remote_base})"

    if log_cb:
        log_cb(f"Escaneando metadados em '{remote_alvo}' via rclone lsjson...")

    stdout = run_rclone(
        ["lsjson", remote_alvo, "-R", "--files-only"],
        action=f"auditar '{remote_alvo}'",
        timeout=240.0,
    )
    try:
        itens = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RcloneError(f"Resposta JSON invalida do rclone lsjson: {exc}") from exc

    analyzed = analyze_audit_items(
        itens,
        remote_alvo=remote_alvo,
        prefix_artist=artist_clean,
        inspect_tags=inspect_tags,
        log_cb=log_cb,
    )

    linhas = [
        "============================================================",
        "           RELATÓRIO DE AUDITORIA DO CATÁLOGO",
        "============================================================",
        f"Data/Hora : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Escopo    : {titulo_escopo}",
        f"Total     : {analyzed['total_analyzed']} faixa(s) analisada(s)",
        "------------------------------------------------------------",
        f"\n[1] Nomes suspeitos de Clipe / Live ({len(analyzed['suspeitos_nome'])}):",
    ]
    linhas.extend(f"  - {s}" for s in analyzed["suspeitos_nome"]) if analyzed["suspeitos_nome"] else linhas.append("  Nenhum encontrado.")
    linhas.append(f"\n[2] Bitrate baixo (< 128 kbps) ou arquivo muito pequeno ({len(analyzed['suspeitos_bitrate'])}):")
    linhas.extend(f"  - {s}" for s in analyzed["suspeitos_bitrate"]) if analyzed["suspeitos_bitrate"] else linhas.append("  Nenhum encontrado.")
    linhas.append(f"\n[3] Duração atípica (> 7m30s) ou arquivo muito grande ({len(analyzed['suspeitos_duracao'])}):")
    linhas.extend(f"  - {s}" for s in analyzed["suspeitos_duracao"]) if analyzed["suspeitos_duracao"] else linhas.append("  Nenhum encontrado.")
    linhas.append("\n============================================================")
    report_text = "\n".join(linhas) + "\n"

    if save_report:
        RELATORIO_PATH.write_text(report_text, encoding="utf-8")

    if log_cb:
        log_cb(
            f"[OK] Auditoria concluida: {analyzed['total_analyzed']} faixa(s) analisadas, "
            f"{analyzed['summary']['total_issues']} alerta(s)."
        )

    return {
        "scope": titulo_escopo,
        "total_analyzed": analyzed["total_analyzed"],
        "summary": analyzed["summary"],
        "items": analyzed["items"],
        "report_text": report_text,
        "report_path": str(RELATORIO_PATH) if save_report else None,
    }
