import re
import subprocess
import sys
import unicodedata
from pathlib import Path

from main import configure_console_encoding, load_config

BASE_DIR = Path(__file__).resolve().parent
PASTAS_IGNORADAS = {"playlists"}


def normalizar_artista_chave(nome: str) -> str:
    t = unicodedata.normalize("NFKD", str(nome))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", "", t)


def rclone_lsf(caminho: str, extra: list[str]) -> list[str]:
    res = subprocess.run(
        ["rclone", "lsf", caminho] + extra,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode != 0:
        print("Erro rclone:", res.stderr)
        sys.exit(1)
    return [l.strip().rstrip("/") for l in res.stdout.splitlines() if l.strip()]


def contar_arquivos_artista(remote: str, pasta: str) -> int:
    res = subprocess.run(
        ["rclone", "lsf", f"{remote}/{pasta}", "-R", "--files-only"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode != 0:
        return 0
    return sum(1 for l in res.stdout.splitlines() if l.strip())


def pontuar_grafia(nome: str) -> int:
    palavras = re.findall(r"[A-Za-zÀ-ÿ0-9]+", nome)
    return sum(1 for p in palavras if p[0].isupper())


def main():
    configure_console_encoding()
    config = load_config()
    remote = config.get("rclone_remote", "gdrive:Músicas").rstrip("/")

    print(f"Listando pastas de artistas na raiz de {remote}...")
    pastas = rclone_lsf(remote, ["--dirs-only"])

    grupos: dict[str, list[str]] = {}
    for p in pastas:
        if p.strip().lower() in PASTAS_IGNORADAS:
            continue
        chave = normalizar_artista_chave(p)
        if not chave:
            continue
        grupos.setdefault(chave, []).append(p)

    duplicados = {k: sorted(v) for k, v in grupos.items() if len(v) > 1}
    if not duplicados:
        print("\nNenhuma pasta de artista duplicada encontrada na raiz!")
        return

    print(f"\nEncontrados {len(duplicados)} grupo(s) de pastas de artistas duplicadas:\n")

    for idx_grupo, (chave, opcoes) in enumerate(sorted(duplicados.items()), start=1):
        print(f"=== Grupo {idx_grupo}/{len(duplicados)} (chave: '{chave}') ===")
        contagens = {p: contar_arquivos_artista(remote, p) for p in opcoes}
        sugerida = max(opcoes, key=lambda p: (contagens[p], pontuar_grafia(p)))

        for i, p in enumerate(opcoes, start=1):
            tag_sug = " [Sugerido]" if p == sugerida else ""
            print(f"  [{i}] {p} ({contagens[p]} arquivo(s)){tag_sug}")
        print("  [0] Pular este grupo")

        try:
            escolha = input(f"Qual pasta manter como destino? [Enter = {sugerida}]: ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\nOperação cancelada.")
            return

        if escolha == "0":
            print("Grupo pulado.\n")
            continue

        if not escolha:
            destino = sugerida
        elif escolha.isdigit() and 1 <= int(escolha) <= len(opcoes):
            destino = opcoes[int(escolha) - 1]
        else:
            print("Opção inválida. Pulando grupo.\n")
            continue

        origens = [p for p in opcoes if p != destino]
        for origem in origens:
            print(f"  Mesclando '{origem}' --> '{destino}'...")
            cmd_move = [
                "rclone",
                "move",
                f"{remote}/{origem}",
                f"{remote}/{destino}",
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
            ]
            subprocess.run(cmd_move, check=True)
            subprocess.run(["rclone", "rmdirs", f"{remote}/{origem}"], capture_output=True)
            subprocess.run(["rclone", "rmdir", f"{remote}/{origem}"], capture_output=True)
            print(f"  [OK] '{origem}' unificada em '{destino}'.")
        print()

    print("Concluído!")


if __name__ == "__main__":
    main()
