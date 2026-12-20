# Music Fetcher Studio

Aplicativo desktop/web em estilo streaming (Dark Mode + **FastAPI** + **pywebview**) e suíte CLI em Python (compatível com **Windows** e **Arch Linux**) para ouvir, baixar, organizar com metadados/capas, gerenciar playlists `.m3u8` interativas direto da nuvem e sincronizar uma biblioteca musical pessoal entre o PC, o **Google Drive** e o smartphone **Android** (**FolderSync** + **Musicolet**).

![Music Fetcher Studio — Tela Home](assets/screenshot_home.jpg)

---

## Destaques da Interface (Music Fetcher Studio)

- **Tela Home estilo streaming:** busca global em tempo real (Faixas, Artistas e Playlists), botão **"Tocar algo aleatório"** (mix do catálogo inteiro), chips clicáveis de gêneros, **Suas Playlists** com mosaico 2×2 de capas e play rápido, **Suas Favoritas ♥**, **Tocados recentemente** e **Artistas em destaque**.
- **Mini Player fixo no rodapé:** sempre visível com memória automática da última faixa e do minuto exato (`localStorage`), modos **Aleatório (Shuffle)**, **Repetir (fila / faixa única)**, botão de **Favoritar (♡/♥)**, controle de volume, avanço automático na fila e **seek instantâneo**.
- **Cache local inteligente (1 GB LRU) + Pré-carregamento:** faixas tocadas ficam em `cache_audio/` (até 1 GB com remoção automática das menos recentes) com suporte completo a `HTTP 206 Partial Content` (`Accept-Ranges: bytes`) e pré-carregamento em segundo plano da próxima faixa da fila (`/api/stream/prefetch`).
- **Catálogo em Lista ou Grade com capas em cache:** alternância Lista/Grade salva em `localStorage`, capas buscadas sob demanda (`loading="lazy"`) via Deezer/iTunes Search API sem chave e salvas em `cache_capas/` (com fallback limpo por iniciais).
- **Visualizador e Editor de Playlists (`.m3u8`):** clique em qualquer playlist do Drive para abrir com mosaico 2×2 de capas, tocar em sequência ou aleatório, adicionar músicas por busca rápida, remover faixas e salvar direto em `gdrive:Músicas/Playlists/` mantendo caminhos relativos para o Musicolet.
- **Downloads & Substituição resilientes:** limpeza automática de parâmetros de rastreamento do Spotify (`?si=`, `&pt=`, `/intl-pt/`), exibição de logs reais em tempo real e **fallback automático via `yt-dlp`** (com extração de metadados da página do Spotify, formato `140/234` anti-403, retry com `--rm-cache-dir` e preservação de tags + capa via `mutagen`).
- **Janela Desktop com memória de posição (`pywebview`):** centralizada no monitor principal na primeira abertura e restaurada automaticamente (`x`, `y`, `width`, `height`, `maximized`) em `window_state.json`, com execução 100% silenciosa no Windows (sem janelas de terminal).
- **Acesso na rede local (Android / Wi-Fi):** abra a mesma interface responsiva no celular usando o endereço LAN exibido no rodapé.

---

## Arquitetura do Fluxo

```mermaid
flowchart LR
    U["Music Fetcher Studio\nDesktop (pywebview) & Web/LAN"] --> API["FastAPI Backend\nweb_server.py + core/"]
    API <--> AC["Cache Local\ncache_audio/ (LRU 1 GB)\ncache_capas/ + caches em memória"]
    API --> DL["core/downloader.py\nspotdl + fallback yt-dlp\n(anti-403) + mutagen"]
    DL --> E["Google Drive\ngdrive:Músicas"]
    API <--> E
    E --> F["FolderSync (Android)\nUnidirecional: To local folder"]
    F --> G["Musicolet\n/storage/emulated/0/Music/\n(Faixas + Playlists/*.m3u8)"]
```

---

## Instalação Rápida (1 comando)

### 1. Pré-requisitos

- **Arch Linux:**
  ```bash
  sudo pacman -S --needed python ffmpeg rclone
  ```
- **Windows (PowerShell):**
  ```powershell
  winget install Python.Python.3.12 Gyan.FFmpeg Rclone.Rclone
  ```
  *(Reinicie o terminal após instalar pelo `winget`.)*

- **Conectar o Google Drive no `rclone` (apenas 1 vez):**
  ```bash
  rclone config
  ```
  Crie um remote chamado `gdrive` do tipo **Google Drive** (`drive`) e conclua o login OAuth no navegador.

### 2. Clonar e instalar

- **Arch Linux / Linux:**
  ```bash
  git clone https://github.com/Igor182/music-fetcher.git
  cd music-fetcher
  ./install.sh
  ```
  O `install.sh` cria a `.venv`, instala o `requirements.txt` e registra automaticamente os comandos `baixar-musica` e `criar-playlist` no seu `~/.bashrc` / `~/.zshrc`. Basta recarregar o shell (`source ~/.bashrc` ou `source ~/.zshrc`).

- **Windows (PowerShell):**
  ```powershell
  git clone https://github.com/Igor182/music-fetcher.git
  cd music-fetcher
  .\install.ps1
  ```
  O `install.ps1` cria a `.venv`, instala o `requirements.txt` e registra automaticamente a pasta no `PATH` do usuário para você usar `baixar-musica` e `criar-playlist` em qualquer terminal (PowerShell, CMD ou `Win + R`).

  > Se o PowerShell bloquear a execução de scripts, rode uma vez:
  > `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

---

## Como Usar

### Interface Gráfica Desktop & Web (`iniciar_app.pyw` / `desktop_app.py`)

O projeto conta com uma interface gráfica moderna em Dark Mode (FastAPI + HTML/CSS/JS responsivo, sem Node.js) que funciona em paralelo ao CLI e já está pronta para uso também pelo navegador no **Android** na mesma rede Wi-Fi:

- **Windows (1 clique, sem CMD):** dê duplo clique em **`iniciar_app.pyw`** (ou **`iniciar_app.bat`**) na raiz do projeto.
- **Linux / Terminal:** `.venv/bin/python desktop_app.py` (escuta em `0.0.0.0:8000`).
- **Janela nativa com persistência:** com `pywebview` instalado, abre como aplicativo desktop nativo lembrando posição, tamanho e estado maximizado (`window_state.json`); sem `pywebview`, abre automaticamente no navegador padrão.
- **Acesso no celular (Android):** consulte o endereço de rede exibido no rodapé da interface (ex.: `http://192.168.x.x:8000`) e abra no navegador do smartphone.

Abas disponíveis na interface gráfica:
1. **Home:** tela inicial com busca global (faixas, artistas e playlists), botão *Tocar algo aleatório*, chips clicáveis de gêneros, cards de *Suas Playlists* (com mosaico 2×2 e play rápido), *Suas Favoritas ♥*, *Tocados recentemente* e *Artistas em destaque*.
2. **Catálogo & Drive:** visualização em **Lista** ou **Grade** (`localStorage`), capas com `loading="lazy"` em cache local (`cache_capas/`), filtro por texto/gênero/origem, expansão de álbuns com botão **▶ Play** em cada faixa e substituição de faixas erradas (clipe/ao vivo) com 1 clique (com fallback automático via `yt-dlp`).
3. **Playlists (.m3u8):** criação de novas playlists por gênero (`artistas_generos.json`) ou lista colada, além do visualizador/editor **Minhas Playlists** estilo Spotify (mosaico 2×2, tocar em sequência ou aleatório, adicionar músicas por busca rápida, remover faixas, completar por artistas faltantes e salvar direto no Drive).
4. **Baixar Músicas:** download de links do Spotify (track, álbum ou playlist, com limpeza automática de `?si=`/`&pt=` e fallback via `yt-dlp`), YouTube / YouTube Music ou busca por texto, com log em tempo real na tela e envio automático ao Drive.
5. **Manutenção & Auditoria:** mesclagem visual de pastas duplicadas lado a lado e tabela filtrável de auditoria de qualidade/clipes com botão *Substituir* em cada linha.
6. **Mini Player fixo no rodapé:** sempre acessível em qualquer aba com memória da última faixa/posição, *Shuffle*, *Repeat* (`off`/`all`/`one`), *Favoritar* (`♡`/`♥`), barra de progresso com seek instantâneo (cache local LRU de 1 GB em `cache_audio/` + prefetch da próxima faixa) e controle de volume.

### Menu Unificado CLI (`app-musica` / `app_musica.py`)

Depois de instalar, basta digitar **`app-musica`** de qualquer pasta no terminal (Arch Linux ou Windows CMD/PowerShell) para abrir o menu central interativo com todas as ferramentas da suíte:

```text
========================================
             APP-MUSICA CLI
========================================
  [1] Baixar musicas / albuns / playlists (Spotify)
  [2] Criar / gerar / editar playlist (.m3u8)
  [3] Arrumar pasta de artista (agrupar faixas soltas)
  [4] Numerar faixas de album (tracklist online / tag interna)
  [5] Aplicar capa do album nos arquivos (cover.jpg/png)
  [6] Atualizar repositorio (git pull)
  [7] Mesclar pastas de artistas duplicadas na raiz
  [8] Substituir / rebaixar musica ou album ja existente no catalogo
  [9] Auditar qualidade e possiveis clipes no catalogo
  [0] Sair
========================================
```

Você também pode chamar cada ferramenta diretamente pelo seu atalho individual:

### 1. Baixar músicas e sincronizar (`baixar-musica` / `main.py`)

```bash
baixar-musica
```

Digite o nome da música, álbum, playlist ou cole um link do Spotify/YouTube. O `main.py`:
1. Baixa via `spotdl` + `ffmpeg` embutindo capa e metadados na estrutura `Artista/Ano - Álbum/Número - Título.ext`.
2. Move automaticamente para `gdrive:Músicas` usando `rclone move` com flags de rate-limit e limpa a pasta temporária local.

---

### 2. Gerar e editar playlists interativas na nuvem (`criar-playlist` / `playlist_gen.py`)

```bash
criar-playlist
```

O `playlist_gen.py` escaneia automaticamente o catálogo real no Google Drive (`rclone lsd gdrive:Músicas`, ignorando pastas de sistema como `Playlists`, `Geral`, `Samsung`, `PES 2009`, `GH3`, `SK8`, `K-Rose`, `Kdst`, `Radio X`) e oferece três modos:

1. **Criar nova playlist (seleção manual)**:
   - Lista todos os artistas do Drive em ordem alfabética (numerados de `1` a `N`, em 3 ou 4 colunas alinhadas, com contagem rápida de faixas caso conclua em até 3s).
   - **Seleção flexível**:
     - **Modo A (Por números / intervalos)**: ex. `1, 5, 10-18, 42` ou `todos`.
     - **Modo B (Por nomes / lista colada)**: cola uma lista separada por vírgula com matching flexível (*case-insensitive* e sem pontuação, agrupando variações como `Blink 182` e `blink-182`).
   - **Filtros extras opcionais** (intervalo de anos ou formato específico).
   - Exibe um **resumo completo** antes de salvar, incluindo a **cola pronta** com os nomes exatos das pastas (também gravada no cabeçalho `# ARTISTS: ...` do arquivo `.m3u8`).
2. **Buscar artistas do Drive por gênero (seleção inteligente)**:
   - Mantém um cache local (`artistas_generos.json` na raiz do projeto) preenchido automaticamente via API pública gratuita do **MusicBrainz** (com fallback no **Deezer**) apenas para artistas novos.
   - Permite informar múltiplos gêneros separados por vírgula (ex.: `punk, pop punk, ska, hardcore, nu metal, reggae, alternative`) e filtrar por origem (**todos**, **apenas internacionais** ou **apenas nacionais/BR**).
   - Exibe a lista numerada dos artistas encontrados, total de pastas e a "cola" pronta, permitindo ajustes rápidos antes de gerar (`-12, -45` para remover, `+88` para adicionar do catálogo geral, `lista` para consultar todos os artistas do Drive).
3. **Editar / completar playlist existente do Drive**:
   - Lista as playlists já salvas em `gdrive:Músicas/Playlists/`, identifica os artistas já incluídos, exibe apenas os artistas do Drive que ainda **não** estão na playlist e permite adicionar os faltantes digitando seus números.

#### Como funcionam os caminhos relativos (`../`) no `.m3u8`

As playlists geradas são enviadas para `gdrive:Músicas/Playlists/<Nome>.m3u8` em **UTF-8** com cabeçalho `#EXTM3U`, metadado `# ARTISTS: ...`, quebras de linha LF (`\n`) e caminhos relativos partindo da subpasta `Playlists/` (com opção de salvar cópia local em `playlists_m3u/`):

```m3u8
#EXTM3U
# ARTISTS: Nirvana, Pearl Jam
../Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a
../Pearl Jam/1991 - Ten/03 - Alive.m4a
```

Quando o **FolderSync** sincroniza `/Músicas` para `/storage/emulated/0/Music/`, a estrutura no Android fica:

```text
/storage/emulated/0/Music/
├── Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a
├── Pearl Jam/1991 - Ten/03 - Alive.m4a
└── Playlists/
    └── Rock Anos 90.m3u8  (usa ../ para voltar a /Music/)
```

Assim, o **Musicolet** importa os arquivos `.m3u8` automaticamente com acentuação perfeita (UTF-8) e sem depender de caminhos absolutos do dispositivo.

---

### 3. Organizar biblioteca no Google Drive (`arrumar_artista.py` e `numerar_album.py`)

Dois scripts CLI adicionais permitem manter a biblioteca organizada diretamente no Google Drive (`gdrive:Músicas`) usando `rclone`, `mutagen` e `yt-dlp`:

#### Agrupar músicas soltas de um artista (`arrumar_artista.py`)

Lê a pasta de um artista no Drive, identifica faixas soltas na raiz e lê suas tags internas locais (`album`, `date`/`originaldate`, `tracknumber` e `title` via `mutagen`) para movê-las para pastas de álbuns — **reaproveitando pastas já existentes** (com normalização de nomes) e detectando duplicatas já presentes em álbuns.

```bash
# Simular sem alterar o Google Drive
.venv/bin/python arrumar_artista.py "Frank Sinatra" --dry-run

# Mover faixas soltas para seus respectivos álbuns
.venv/bin/python arrumar_artista.py "Frank Sinatra"

# Mover faixas soltas e apagar duplicatas já existentes dentro de álbuns
.venv/bin/python arrumar_artista.py "Frank Sinatra" --apagar-duplicatas
```

*(No Windows, use `.\.venv\Scripts\python.exe arrumar_artista.py ...`.)*

#### Corrigir numeração interna de faixas de um álbum (`numerar-album` / `numerar_album.py`)

Localiza a pasta do álbum no Google Drive pelo nome (ou caminho direto `"Artista/Álbum"`), busca a tracklist oficial via `yt-dlp` no YouTube/YouTube Music (ou recebe uma fonte manual via `--url` ou arquivo `--lista`) e grava **apenas a tag interna de número da faixa** (`trkn` em `.m4a` e `tracknumber` em `.mp3`), removendo prefixos numéricos antigos para manter os nomes dos arquivos limpos.

```bash
# Modo interativo (digite no terminal e ele pede o nome do álbum)
numerar-album

# Ou passando o nome/caminho e flags opcionais
numerar-album "Nevermind" --dry-run
numerar-album "Nirvana/1991 - Nevermind"
numerar-album "Nevermind" --url "https://music.youtube.com/playlist?list=..."
numerar-album "Nevermind" --lista lista.txt -y
```

*(Caso não tenha rodado o instalador, execute com `.venv/bin/python numerar_album.py` no Linux ou `.\.venv\Scripts\python.exe numerar_album.py` no Windows.)*

#### Embutir capa de álbum nos arquivos (`aplicar-capa` / `aplicar_capa.py`)

Localiza a pasta do álbum no Google Drive, identifica a imagem de capa já existente na pasta (priorizando `cover.jpg`, `cover.png`, `folder.jpg`, `folder.png` ou permitindo escolher quando houver mais de uma), baixa as faixas `.mp3`/`.m4a` em paralelo via `rclone`, embute a arte nas tags internas (`APIC` para MP3 e `covr` para M4A via `mutagen`) e reenvia os arquivos atualizados em lote para o Drive.

```bash
# Modo interativo (pergunta o nome do álbum)
aplicar-capa

# Ou passando o nome do álbum e/ou imagem específica
aplicar-capa "Return Of The Dream Canteen"
aplicar-capa "Return Of The Dream Canteen" --imagem "cover.jpg"
```

---

## Configuração Manual de Aliases (opcional)

Caso prefira configurar manualmente sem rodar o `install.sh`:

**Arch Linux (`~/.bashrc` ou `~/.zshrc`):**

```bash
alias baixar-musica='~/projetos/music-fetcher/.venv/bin/python ~/projetos/music-fetcher/main.py'
alias criar-playlist='python ~/projetos/music-fetcher/playlist_gen.py'
```

*(O `playlist_gen.py` usa apenas a biblioteca padrão do Python + `rclone`, então roda tanto com o `python` do sistema quanto com o da `.venv`.)*

---

## Configuração (`config.json`)

| Chave | Valor padrão | Descrição |
| --- | --- | --- |
| `rclone_remote` | `"gdrive:Músicas"` | Destino remoto no `rclone` (usado por `main.py` e `playlist_gen.py`). |
| `temp_dir` | `null` | Pasta temporária para downloads. Com `null`, usa automaticamente o diretório temporário do sistema (`/tmp/music-fetcher-downloads` no Linux ou `%TEMP%\music-fetcher-downloads` no Windows). |
| `audio_format` | `"m4a"` | Formato de áudio de saída (`m4a`, `flac`, `mp3`, `opus`, etc.). |
| `audio_bitrate` | `"256k"` | Taxa de bits do áudio (`128k`, `256k`, `320k`, `auto`). |
| `output_template` | `"{artist}/{year} - {album}/{track-number} - {title}.{output-ext}"` | Estrutura de pastas e nome de arquivo usada pelo `spotdl`. |
| `download_threads` | `4` | Número de threads simultâneas no `spotdl`. |
| `rclone_transfers` | `3` | Transferências paralelas do `rclone`. |
| `rclone_checkers` | `4` | Verificadores paralelos do `rclone`. |
| `rclone_tpslimit` | `2` | Limite de requisições por segundo à API do Google Drive. |
| `rclone_retries` | `5` | Tentativas automáticas em caso de erro temporário. |

---

## Estrutura do Projeto

| Arquivo | Função |
| --- | --- |
| `desktop_app.py` | Launcher Desktop (`pywebview` com persistência de posição/tamanho/maximizado em `window_state.json` e fallback automático para o navegador) servindo o backend em `0.0.0.0:8000`. |
| `web_server.py` | API FastAPI (catálogo, busca/mix aleatório, capas em cache, streaming com Range/prefetch, playlists `.m3u8`, downloads e manutenção com cache de leituras do Drive). |
| `iniciar_app.pyw` / `iniciar_app.bat` | Atalhos Windows para abrir o Music Fetcher Studio diretamente via `.venv\Scripts\pythonw.exe` sem janela de terminal. |
| `core/audio_cache.py` | Cache local de áudio (`cache_audio/`) com limite LRU de 1 GB, download atômico e lock por faixa. |
| `core/covers.py` | Busca de capas de álbuns e fotos de artistas (Deezer / iTunes Search API sem chave) com cache local em `cache_capas/`. |
| `core/downloader.py` | Motor de download e substituição (`spotdl` + limpeza de URLs do Spotify + fallback automático via `yt-dlp` anti-403 e preservação de tags/capas via `mutagen`). |
| `core/` | Demais módulos reutilizáveis (`catalog.py`, `playlists.py`, `maintenance.py`, `jobs.py`) compartilhados entre CLI e GUI. |
| `web/` | Frontend Dark Mode estilo streaming (`index.html`, `styles.css`, `app.js`) sem build/Node.js, compatível com Desktop e Android. |
| `assets/` | Ícones do aplicativo (`app_icon.ico`, `app_icon.png`) e captura de tela (`screenshot_home.jpg`). |
| `tests/` | Suíte de testes automatizados (`test_web_and_core.py`, `test_playlist_gen.py`). |
| `app_musica.py` | Menu CLI unificado (`app-musica`) que integra todas as funcionalidades da suíte. |
| `main.py` | CLI interativa de download (`spotdl`) e envio automático para o Drive (`rclone move`). |
| `playlist_gen.py` | CLI interativa geradora/editora de playlists `.m3u8` direto da nuvem (seleção manual, por gênero e completar existentes). |
| `genre_lookup.py` | Consulta e cache local (`artistas_generos.json`) de gêneros/tags e origem dos artistas via MusicBrainz e Deezer. |
| `arrumar_artista.py` | Organiza músicas soltas de um artista no Drive em pastas de álbuns lendo tags internas (`mutagen`) e reaproveitando pastas existentes. |
| `numerar_album.py` | Localiza um álbum no Drive, busca a tracklist via `yt-dlp` (ou `--url`/`--lista`) e grava tags internas de faixa (`trkn`/`tracknumber`) mantendo os nomes dos arquivos limpos. |
| `aplicar_capa.py` | Baixa as faixas de um álbum do Drive em paralelo, embute a imagem de capa da pasta (`APIC`/`covr` via `mutagen`) e sobe os arquivos atualizados. |
| `mesclar_artistas.py` | Detecta e unifica pastas de artistas duplicadas na raiz do Drive (ex.: `Blink 182` e `blink-182`). |
| `substituir_catalogo.py` | Substitui/rebaixa uma faixa específica (mantendo caminho e tags) ou um álbum inteiro com versão oficial de estúdio (`.m4a` `256k`). |
| `auditar_catalogo.py` | Audita bitrate/tamanho, duração atípica e nomes suspeitos de videoclipe/live, gerando `auditoria_catalogo.txt`. |
| `config.json` | Configurações de remote, áudio, template de pastas e rate-limit do `rclone`. |
| `requirements.txt` | Dependências Python (`spotdl`, `mutagen`, `yt-dlp`). |
| `install.sh` | Instalador automático para Arch Linux / Linux (cria `.venv`, instala deps e configura aliases). |
| `install.ps1` | Instalador automático para Windows (cria `.venv`, instala deps e registra comandos no `PATH`). |
| `app-musica.cmd` | Wrapper Windows para o menu principal `app_musica.py`. |
| `baixar-musica.cmd` | Wrapper Windows para o `main.py`. |
| `criar-playlist.cmd` | Wrapper Windows para o `playlist_gen.py`. |
| `numerar-album.cmd` | Wrapper Windows para o `numerar_album.py`. |
| `aplicar-capa.cmd` | Wrapper Windows para o `aplicar_capa.py`. |
| `arrumar-artista.cmd` | Wrapper Windows para o `arrumar_artista.py`. |
| `atualizar-music.cmd` | Atualiza o repositório (`git pull`) e dependências Python no Windows com 1 comando. |

---

## Sincronização Manual em Lote com `rclone` (Evitando Rate Limit)

Para mover uma pasta local inteira de músicas para o Google Drive (como em migrações grandes de biblioteca), use as flags ajustadas empiricamente para evitar erros `403 RATE_LIMIT_EXCEEDED` da API do Google Drive:

**Arch Linux:**

```bash
rclone move ~/Desktop/Music gdrive:Músicas \
  --delete-empty-src-dirs \
  --transfers 3 \
  --checkers 4 \
  --tpslimit 2 \
  --retries 5 \
  --log-level ERROR \
  --progress
```

**Windows (PowerShell):**

```powershell
rclone move "$HOME\Desktop\Music" gdrive:Músicas `
  --delete-empty-src-dirs `
  --transfers 3 `
  --checkers 4 `
  --tpslimit 2 `
  --retries 5 `
  --log-level ERROR `
  --progress
```

- **`--tpslimit 2`**: Limita a 2 transações por segundo na API do Google Drive, evitando bloqueios `403 RATE_LIMIT_EXCEEDED`.
- **`--transfers 3`** e **`--checkers 4`**: Mantém throughput estável sem estourar a cota de requisições simultâneas.
- **`--retries 5`**: Reenvia automaticamente em caso de oscilação de rede ou throttling pontual.
- **`--delete-empty-src-dirs`**: Remove diretórios locais vazios após mover as faixas.

---

## Sincronização no Android (FolderSync + Musicolet)

1. **FolderSync**:
   - Conecte a conta do Google Drive e crie um par de pastas (*Folderpair*):
     - **Pasta remota**: `/Músicas`
     - **Pasta local**: `/storage/emulated/0/Music/`
     - **Tipo de sincronização**: **Unidirecional -> Para a pasta da esquerda (*To local folder*)**
     - Desative a exclusão de arquivos locais/remotos e pule arquivos já existentes para baixar apenas músicas novas e `.m3u` atualizados.
2. **Musicolet**:
   - Aponte a biblioteca para `/storage/emulated/0/Music/`.
   - As playlists em `/storage/emulated/0/Music/Playlists/*.m3u` podem ser importadas diretamente, com os caminhos relativos `../` já apontando para as faixas corretas.
