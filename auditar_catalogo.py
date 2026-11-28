import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from mutagen import File as MutagenFile

from main import BASE_DIR, configure_console_encoding, load_config, safe_rmtree

EXTENSOES_AUDIO = {".m4a", ".mp3", ".flac", ".opus", ".ogg"}
RELATORIO_PATH = BASE_DIR / "auditoria_catalogo.txt"
TMP_AUDIT_DIR = BASE_DIR / ".tmp_audit"

PADROES_SUSPEITOS = re.compile(
    r"\b(official\s*video|music\s*video|videoclipe|lyric\s*video|visualizer|"
    r"live|ao\s*vivo|clip|clipe|full\s*album|teaser|trailer)\b",
    re.IGNORECASE,
)

# Limites para auditoria
TAMANHO_MIN_BYTES = 1_300_000          # ~1.3 MB (provável bitrate < 128 kbps ou faixa truncada)
TAMANHO_MAX_LOSSY_BYTES = 14_500_000   # ~14.5 MB em M4A/MP3 (~7.5+ min a 256 kbps: possível videoclipe longo/live)
DURACAO_MAX_SEGUNDOS = 450             # 7m30s
BITRATE_MIN_KBPS = 128


def rclone_lsjson(caminho: str) -> list[dict]:
    res = subprocess.run(
        ["rclone", "lsjson", caminho, "-R", "--files-only"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode != 0:
        print("Erro rclone lsjson:", res.stderr)
        sys.exit(1)
    try:
        return json.loads(res.stdout)
    except json.JSONDecodeError:
        return []


def inspecionar_arquivo_local(remote_alvo: str, rel_path: str) -> tuple[float | None, int | None]:
    safe_rmtree(TMP_AUDIT_DIR)
    TMP_AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    local_file = TMP_AUDIT_DIR / Path(rel_path).name
    res = subprocess.run(
        ["rclone", "copyto", f"{remote_alvo}/{rel_path}", str(local_file)],
        capture_output=True,
    )
    if res.returncode != 0 or not local_file.is_file():
        safe_rmtree(TMP_AUDIT_DIR)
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

    safe_rmtree(TMP_AUDIT_DIR)
    return duracao, bitrate_kbps


def formatar_duracao(segundos: float) -> str:
    m, s = divmod(int(segundos), 60)
    return f"{m}:{s:02d}"


def main():
    configure_console_encoding()
    config = load_config()
    remote_base = config.get("rclone_remote", "gdrive:Músicas").rstrip("/")

    print("\n=== Auditoria de Qualidade e Possíveis Clipes no Catálogo ===")
    print("  [1] Auditar uma pasta de artista específica")
    print("  [2] Auditar todo o catálogo (gdrive:Músicas)")
    try:
        escopo = input("Escolha (1/2) [Enter = 1]: ").strip() or "1"
    except (KeyboardInterrupt, EOFError):
        print("\nOperação cancelada.")
        return

    if escopo == "1":
        artista = input("Nome da pasta do artista (ex: Blink-182): ").strip()
        if not artista:
            print("Artista não informado.")
            return
        remote_alvo = f"{remote_base}/{artista}"
        titulo_escopo = f"Artista: {artista}"
    else:
        remote_alvo = remote_base
        titulo_escopo = f"Catálogo completo ({remote_base})"

    inspecionar_tags = (
        input("Baixar temporariamente arquivos suspeitos para ler duração/bitrate exatos via mutagen? [s/N]: ")
        .strip()
        .lower()
        in {"s", "sim", "y", "yes"}
    )

    print(f"\nEscaneando metadados em '{remote_alvo}' via rclone lsjson...")
    itens = rclone_lsjson(remote_alvo)
    arquivos_audio = [
        it for it in itens if Path(it.get("Path", "")).suffix.lower() in EXTENSOES_AUDIO
    ]

    if not arquivos_audio:
        print("Nenhum arquivo de áudio encontrado no caminho informado.")
        return

    suspeitos_nome: list[str] = []
    suspeitos_bitrate_tamanho: list[str] = []
    suspeitos_duracao: list[str] = []

    for it in sorted(arquivos_audio, key=lambda x: x.get("Path", "")):
        rel = it.get("Path", "")
        size = int(it.get("Size") or 0)
        ext = Path(rel).suffix.lower()
        size_mb = size / (1024 * 1024)

        m_termo = PADROES_SUSPEITOS.search(Path(rel).stem)
        flag_tamanho_baixo = size < TAMANHO_MIN_BYTES
        flag_tamanho_alto = ext in {".m4a", ".mp3", ".opus", ".ogg"} and size > TAMANHO_MAX_LOSSY_BYTES

        duracao = None
        bitrate_kbps = None
        if inspecionar_tags and (m_termo or flag_tamanho_baixo or flag_tamanho_alto):
            duracao, bitrate_kbps = inspecionar_arquivo_local(remote_alvo, rel)

        if m_termo:
            detalhe_extra = ""
            if duracao:
                detalhe_extra = f" | duração: {formatar_duracao(duracao)}"
            suspeitos_nome.append(
                f"{rel} (termo: '{m_termo.group(0)}' | {size_mb:.2f} MB{detalhe_extra})"
            )

        if bitrate_kbps is not None:
            if bitrate_kbps < BITRATE_MIN_KBPS:
                suspeitos_bitrate_tamanho.append(
                    f"{rel} ({bitrate_kbps} kbps | {size_mb:.2f} MB)"
                )
        elif flag_tamanho_baixo:
            kbps_est = int((size * 8) / 180 / 1000)
            suspeitos_bitrate_tamanho.append(
                f"{rel} ({size_mb:.2f} MB | ~{kbps_est} kbps estimados p/ 3min)"
            )

        if duracao is not None:
            if duracao > DURACAO_MAX_SEGUNDOS:
                suspeitos_duracao.append(
                    f"{rel} (duração: {formatar_duracao(duracao)} | {size_mb:.2f} MB)"
                )
        elif flag_tamanho_alto:
            min_est = (size * 8) / (256_000 * 60)
            suspeitos_duracao.append(
                f"{rel} ({size_mb:.2f} MB | ~{min_est:.1f} min estimados a 256 kbps)"
            )

    linhas = [
        "============================================================",
        "           RELATÓRIO DE AUDITORIA DO CATÁLOGO",
        "============================================================",
        f"Data/Hora : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Escopo    : {titulo_escopo}",
        f"Total     : {len(arquivos_audio)} faixa(s) analisada(s)",
        "------------------------------------------------------------",
        f"\n[1] Nomes suspeitos de Clipe / Live ({len(suspeitos_nome)}):",
    ]
    if suspeitos_nome:
        linhas.extend(f"  - {s}" for s in suspeitos_nome)
    else:
        linhas.append("  Nenhum encontrado.")

    linhas.append(f"\n[2] Bitrate baixo (< 128 kbps) ou arquivo muito pequeno ({len(suspeitos_bitrate_tamanho)}):")
    if suspeitos_bitrate_tamanho:
        linhas.extend(f"  - {s}" for s in suspeitos_bitrate_tamanho)
    else:
        linhas.append("  Nenhum encontrado.")

    linhas.append(f"\n[3] Duração atípica (> 7m30s) ou arquivo muito grande ({len(suspeitos_duracao)}):")
    if suspeitos_duracao:
        linhas.extend(f"  - {s}" for s in suspeitos_duracao)
    else:
        linhas.append("  Nenhum encontrado.")

    linhas.append("\n============================================================")
    relatorio = "\n".join(linhas) + "\n"

    print("\n" + relatorio)
    RELATORIO_PATH.write_text(relatorio, encoding="utf-8")
    print(f"Relatório salvo em: {RELATORIO_PATH}")


if __name__ == "__main__":
    main()
