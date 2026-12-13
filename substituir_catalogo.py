import os
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path
from mutagen import File as MutagenFile
from mutagen.id3 import APIC, ID3, ID3NoHeaderError
from mutagen.mp4 import MP4, MP4Cover

from core.downloader import (
    aplicar_metadados_fallback,
    extrair_metadados_originais,
    resolve_ytdlp_command as resolver_ytdlp,
)
from main import (
    BASE_DIR,
    build_spotdl_quality_and_auth_args,
    check_dependencies,
    configure_console_encoding,
    load_config,
    safe_rmtree,
)

EXTENSOES_AUDIO = (".m4a", ".mp3", ".flac", ".opus", ".ogg")
TMP_REPLACE_DIR = BASE_DIR / ".tmp_spotdl_replace"


def norm(texto: str) -> str:
    t = unicodedata.normalize("NFKD", str(texto))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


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


def substituir_faixa(config: dict, spotdl_cmd: list[str], remote: str):
    termo = input("\nDigite o nome da música ou artista para buscar no catálogo: ").strip()
    if not termo:
        print("Termo vazio. Operação cancelada.")
        return

    print(f"Buscando '{termo}' em {remote}...")
    todos = rclone_lsf(remote, ["-R", "--files-only"])
    palavras_busca = norm(termo).split()

    resultados = []
    for rel in sorted(todos):
        if not rel.lower().endswith(EXTENSOES_AUDIO):
            continue
        rel_norm = norm(rel)
        if all(p in rel_norm for p in palavras_busca):
            resultados.append(rel)

    if not resultados:
        print(f"Nenhuma faixa encontrada para '{termo}'.")
        return

    limite = 40
    exibidos = resultados[:limite]
    print(f"\nFaixas encontradas ({len(resultados)} total):")
    for i, r in enumerate(exibidos, start=1):
        print(f"  [{i}] {r}")
    if len(resultados) > limite:
        print(f"  ... (+{len(resultados) - limite} resultados; refine a busca se necessário)")

    escolha = input("\nEscolha o número da faixa para substituir (ou Enter para cancelar): ").strip()
    if not escolha.isdigit() or not (1 <= int(escolha) <= len(exibidos)):
        print("Operação cancelada.")
        return

    caminho_relativo = exibidos[int(escolha) - 1]
    ext_original = Path(caminho_relativo).suffix.lower() or ".m4a"
    formato_alvo = ext_original.lstrip(".") if ext_original in {".m4a", ".mp3", ".flac", ".opus"} else "m4a"

    safe_rmtree(TMP_REPLACE_DIR)
    dir_orig = TMP_REPLACE_DIR / "original"
    dir_novo = TMP_REPLACE_DIR / "novo"
    dir_orig.mkdir(parents=True, exist_ok=True)
    dir_novo.mkdir(parents=True, exist_ok=True)

    arq_orig_local = dir_orig / Path(caminho_relativo).name
    print(f"\nLendo metadados atuais de '{caminho_relativo}'...")
    subprocess.run(
        ["rclone", "copyto", f"{remote}/{caminho_relativo}", str(arq_orig_local)],
        capture_output=True,
    )
    meta_orig = extrair_metadados_originais(arq_orig_local, caminho_relativo)
    print(
        f"  Artista: {meta_orig['artist']} | Álbum: {meta_orig['album']} | "
        f"Faixa: {meta_orig['track'] or '?'} - {meta_orig['title']}"
    )

    print("\nEscolha a fonte de substituição:")
    print("  [1] Busca automática em alta qualidade (YouTube Music oficial)")
    print("  [2] Link específico do Spotify (faixa de estúdio correta)")
    print("  [3] URL direta do YouTube / YouTube Music + metadados")
    fonte = input("Opção (1/2/3) [Enter = 1]: ").strip() or "1"

    subprocess_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    cfg_replace = {**config, "audio_format": formato_alvo, "audio_bitrate": "256k"}
    output_tpl = str(dir_novo / "{title}.{output-ext}")

    if fonte == "1":
        query = f"{meta_orig['artist']} - {meta_orig['title']}".strip(" -")
        cmd = [
            *spotdl_cmd,
            "download",
            query,
            "--output",
            output_tpl,
            *build_spotdl_quality_and_auth_args(cfg_replace),
        ]
        subprocess.run(cmd, env=subprocess_env)

    elif fonte == "2":
        url_spotify = input("Cole o link da faixa no Spotify: ").strip()
        if not url_spotify:
            print("URL vazia. Cancelando.")
            safe_rmtree(TMP_REPLACE_DIR)
            return
        cmd = [
            *spotdl_cmd,
            "download",
            url_spotify,
            "--output",
            output_tpl,
            *build_spotdl_quality_and_auth_args(cfg_replace),
        ]
        subprocess.run(cmd, env=subprocess_env)

    elif fonte == "3":
        url_yt = input("Cole a URL direta do áudio no YouTube / YouTube Music: ").strip()
        if not url_yt:
            print("URL vazia. Cancelando.")
            safe_rmtree(TMP_REPLACE_DIR)
            return
        url_sp = input("Link do Spotify para metadados (opcional, Enter para usar tags atuais): ").strip()
        if url_sp:
            cmd = [
                *spotdl_cmd,
                "download",
                f"{url_yt}|{url_sp}",
                "--output",
                output_tpl,
                *build_spotdl_quality_and_auth_args(cfg_replace),
            ]
            subprocess.run(cmd, env=subprocess_env)
        else:
            ytdlp_exe = resolver_ytdlp()
            destino_ytdlp = str(dir_novo / f"replace.%(ext)s")
            cmd = [
                ytdlp_exe,
                "-x",
                "--audio-format",
                formato_alvo,
                "--audio-quality",
                "256K",
                "-o",
                destino_ytdlp,
                url_yt,
            ]
            subprocess.run(cmd, env=subprocess_env)
    else:
        print("Opção inválida.")
        safe_rmtree(TMP_REPLACE_DIR)
        return

    baixados = [f for f in dir_novo.rglob("*") if f.is_file() and f.suffix.lower() in EXTENSOES_AUDIO]
    if not baixados:
        print("\n[ERRO] Não foi possível baixar o áudio substituto.")
        safe_rmtree(TMP_REPLACE_DIR)
        return

    novo_arquivo = baixados[0]
    aplicar_metadados_fallback(novo_arquivo, meta_orig)

    print(f"\nSobrescrevendo no Google Drive: {remote}/{caminho_relativo}...")
    up = subprocess.run(
        ["rclone", "copyto", str(novo_arquivo), f"{remote}/{caminho_relativo}"],
    )
    safe_rmtree(TMP_REPLACE_DIR)
    if up.returncode == 0:
        print(f"[SUCESSO] Faixa '{caminho_relativo}' substituída mantendo o caminho original!")
    else:
        print("[ERRO] Falha ao enviar faixa substituta para o Google Drive.")


def substituir_album(config: dict, spotdl_cmd: list[str], remote: str):
    termo_artista = input("\nDigite o nome do artista: ").strip()
    if not termo_artista:
        print("Artista não informado.")
        return

    pastas_raiz = rclone_lsf(remote, ["--dirs-only"])
    alvo_norm = norm(termo_artista)
    candidatos_art = [p for p in pastas_raiz if alvo_norm in norm(p)]
    if not candidatos_art:
        print(f"Nenhum artista encontrado para '{termo_artista}'.")
        return

    if len(candidatos_art) == 1:
        artista = candidatos_art[0]
    else:
        print("\nArtistas encontrados:")
        for i, a in enumerate(candidatos_art, start=1):
            print(f"  [{i}] {a}")
        idx = input("Escolha o número do artista: ").strip()
        if not idx.isdigit() or not (1 <= int(idx) <= len(candidatos_art)):
            print("Opção inválida.")
            return
        artista = candidatos_art[int(idx) - 1]

    albuns = rclone_lsf(f"{remote}/{artista}", ["--dirs-only"])
    if not albuns:
        print(f"Nenhuma subpasta de álbum encontrada em '{artista}'.")
        return

    print(f"\nÁlbuns de '{artista}':")
    for i, alb in enumerate(albuns, start=1):
        print(f"  [{i}] {alb}")
    escolha_alb = input("Escolha o número do álbum para substituir: ").strip()
    if not escolha_alb.isdigit() or not (1 <= int(escolha_alb) <= len(albuns)):
        print("Operação cancelada.")
        return

    pasta_album = albuns[int(escolha_alb) - 1]
    url_album = input("Cole o link do álbum no Spotify: ").strip()
    if not url_album:
        print("Link não informado. Operação cancelada.")
        return

    safe_rmtree(TMP_REPLACE_DIR)
    dir_album = TMP_REPLACE_DIR / "album"
    dir_album.mkdir(parents=True, exist_ok=True)

    cfg_replace = {**config, "audio_format": "m4a", "audio_bitrate": "256k"}
    output_pattern = str(dir_album / "{track-number} - {title}.{output-ext}")
    cmd = [
        *spotdl_cmd,
        "download",
        url_album,
        "--output",
        output_pattern,
        *build_spotdl_quality_and_auth_args(cfg_replace),
        "--threads",
        str(config.get("download_threads", 4)),
    ]

    subprocess_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    print(f"\n[1/3] Baixando álbum oficial em .m4a (256k) para substituir '{artista}/{pasta_album}'...")
    subprocess.run(cmd, env=subprocess_env)

    faixas_novas = list(dir_album.rglob("*.m4a"))
    if not faixas_novas:
        print("[ERRO] Nenhuma faixa foi baixada. O álbum no Drive NÃO foi alterado.")
        safe_rmtree(TMP_REPLACE_DIR)
        return

    remoto_album = f"{remote}/{artista}/{pasta_album}"
    print(f"\n[2/3] Removendo {len(faixas_novas)} faixa(s) antiga(s) de '{remoto_album}'...")
    subprocess.run(
        [
            "rclone",
            "delete",
            remoto_album,
            "--include",
            "*.{m4a,mp3,flac,opus,ogg}",
        ],
        check=True,
    )

    print(f"\n[3/3] Enviando {len(faixas_novas)} faixa(s) nova(s) para '{remoto_album}'...")
    rclone_cmd = [
        "rclone",
        "move",
        str(dir_album),
        remoto_album,
        "--delete-empty-src-dirs",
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
        "--stats-one-line",
        "--stats",
        "2s",
    ]
    up = subprocess.run(rclone_cmd)
    safe_rmtree(TMP_REPLACE_DIR)
    if up.returncode == 0:
        print(f"\n[SUCESSO] Álbum '{artista}/{pasta_album}' substituído com sucesso!")
    else:
        print("\n[ERRO] Falha ao enviar novas faixas do álbum para o Drive.")


def main():
    configure_console_encoding()
    spotdl_cmd = check_dependencies()
    config = load_config()
    remote = config.get("rclone_remote", "gdrive:Músicas").rstrip("/")

    print("\n=== Substituir / Rebaixar Música ou Álbum no Catálogo ===")
    print("  [1] Uma faixa específica")
    print("  [2] Um álbum inteiro")
    try:
        tipo = input("Escolha (1/2): ").strip()
    except (KeyboardInterrupt, EOFError):
        print("\nOperação cancelada.")
        return

    if tipo == "1":
        substituir_faixa(config, spotdl_cmd, remote)
    elif tipo == "2":
        substituir_album(config, spotdl_cmd, remote)
    else:
        print("Opção inválida.")


if __name__ == "__main__":
    main()
