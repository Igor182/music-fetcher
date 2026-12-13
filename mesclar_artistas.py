from core.catalog import DEFAULT_IGNORED_FOLDERS, RcloneError, load_config, load_remote
from core.maintenance import find_duplicate_artist_groups, merge_artist_folders
from main import configure_console_encoding


def main():
    configure_console_encoding()
    config = load_config()
    remote = load_remote(config)

    print(f"Listando pastas de artistas na raiz de {remote}...")
    try:
        duplicados = find_duplicate_artist_groups(remote, ignored=DEFAULT_IGNORED_FOLDERS)
    except RcloneError as err:
        print(f"[ERRO] {err.message}")
        if err.detail:
            print(f"       Detalhe: {err.detail}")
        return

    if not duplicados:
        print("\nNenhuma pasta de artista duplicada encontrada na raiz!")
        return

    print(f"\nEncontrados {len(duplicados)} grupo(s) de pastas de artistas duplicadas:\n")

    for idx_grupo, grupo in enumerate(duplicados, start=1):
        opcoes = grupo["options"]
        sugerida = grupo["suggested"]
        print(f"=== Grupo {idx_grupo}/{len(duplicados)} (chave: '{grupo['key']}') ===")

        for i, item in enumerate(opcoes, start=1):
            tag_sug = " [Sugerido]" if item["suggested"] else ""
            print(f"  [{i}] {item['name']} ({item['count']} arquivo(s)){tag_sug}")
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
            destino = opcoes[int(escolha) - 1]["name"]
        else:
            print("Opção inválida. Pulando grupo.\n")
            continue

        origens = [item["name"] for item in opcoes if item["name"] != destino]
        try:
            merge_artist_folders(
                remote,
                origens,
                destino,
                config,
                log_cb=lambda msg: print(f"  {msg}"),
            )
        except RcloneError as err:
            print(f"  [ERRO] {err.message}")
        print()

    print("Concluído!")


if __name__ == "__main__":
    main()
