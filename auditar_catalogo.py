from core.catalog import RcloneError, load_config, load_remote
from core.maintenance import run_catalog_audit
from main import configure_console_encoding


def main():
    configure_console_encoding()
    config = load_config()
    remote_base = load_remote(config)

    print("\n=== Auditoria de Qualidade e Possíveis Clipes no Catálogo ===")
    print("  [1] Auditar uma pasta de artista específica")
    print("  [2] Auditar todo o catálogo (gdrive:Músicas)")
    try:
        escopo = input("Escolha (1/2) [Enter = 1]: ").strip() or "1"
    except (KeyboardInterrupt, EOFError):
        print("\nOperação cancelada.")
        return

    artist_filter = None
    if escopo == "1":
        artista = input("Nome da pasta do artista (ex: Blink-182): ").strip()
        if not artista:
            print("Artista não informado.")
            return
        artist_filter = artista

    inspecionar_tags = (
        input("Baixar temporariamente arquivos suspeitos para ler duração/bitrate exatos via mutagen? [s/N]: ")
        .strip()
        .lower()
        in {"s", "sim", "y", "yes"}
    )

    try:
        res = run_catalog_audit(
            remote_base,
            artist_filter=artist_filter,
            inspect_tags=inspecionar_tags,
            save_report=True,
            log_cb=print,
        )
    except RcloneError as err:
        print(f"\n[ERRO] {err.message}")
        if err.detail:
            print(f"       Detalhe: {err.detail}")
        return

    if res["total_analyzed"] == 0:
        print("Nenhum arquivo de áudio encontrado no caminho informado.")
        return

    print("\n" + res["report_text"])
    if res.get("report_path"):
        print(f"Relatório salvo em: {res['report_path']}")


if __name__ == "__main__":
    main()
