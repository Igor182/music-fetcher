# Music Fetcher Studio

**Music Fetcher Studio** é um **player e gerenciador de biblioteca musical pessoal estilo Spotify Desktop** (Dark Mode, construído com **FastAPI + pywebview + HTML/CSS/JS puro**, sem Node.js) para **ouvir via streaming**, **baixar**, **editar metadados/capas**, **montar playlists `.m3u8`** e **sincronizar sua coleção direto no Google Drive** — funcionando como aplicativo desktop nativo (**Windows** e **Linux**) e também acessível pelo celular (**Android** na mesma rede Wi-Fi + sincronização com **FolderSync** e **Musicolet**).

![Music Fetcher Studio — Tela Home](assets/screenshot_home.jpg)

---

## Principais Recursos

### Experiência de Streaming (estilo Spotify Desktop)
- **Tela Home interativa:** busca global em tempo real (**Faixas**, **Artistas** e **Playlists**), **Mix rápido do dia** (gerado pelos principais gêneros da sua biblioteca + *Mix Aleatório Total*), **Redescobrir álbuns**, **Suas Playlists** (com cache local resiliente e atualização em segundo plano), **Músicas Curtidas ♥**, **Tocados recentemente**, chips clicáveis de gêneros e grade **Explorar Artistas**.
- **Catálogo em Grade/Lista & Página Dedicada do Álbum:**
  - Alterne entre **Lista** e **Grade** tanto para artistas quanto para a **discografia de álbuns** de cada artista (preferência salva em `localStorage`).
  - **Página dedicada do Álbum:** cabeçalho dinâmico, capa em destaque, rótulo `ÁLBUM` / `SINGLE`, artista clicável, ano, total de músicas, duração, botões **Play sequencial**, **Aleatório**, **Curtir álbum**, **Adicionar à fila** e tabela limpa de faixas.
  - **Navegação cruzada completa:** o nome do **artista** e do **álbum** são clicáveis no mini player, no modo Tela Cheia, na Fila, na Busca, em Tocados recentemente e nas Playlists.
- **Mini Player fixo + Modo Tela Cheia ("Now Playing") + Fila de Reprodução (Queue):**
  - Mini player sempre visível com **Aleatório (Shuffle)**, **Repetir** (`off` / fila / faixa única), **Favoritar (`♡`/`♥`)**, volume, seek instantâneo (`HTTP 206 Partial Content`), **botão de Fila** (com contador) e **botão de Tela Cheia**.
  - **Painel lateral da Fila de Reprodução:** exibe *Tocando agora* e *A seguir na fila* em tempo real (respeitando o modo Aleatório), com ações rápidas de pular, remover faixa (`×`), **Embaralhar** e **Limpar fila**.
  - **Fila inteligente na busca:** ao clicar em uma música nos resultados da busca com **Aleatório** ativo, ela toca imediatamente e preenche a fila automaticamente com faixas relacionadas da biblioteca (mantendo álbuns sempre restritos às suas próprias faixas).
  - **Modo Tela Cheia (`Now Playing`):** capa grande em destaque, controles completos, barra de progresso, acesso à Fila e fechamento rápido por `Esc`.
- **Músicas Curtidas como playlist real e persistente:** salvas em `favoritas.json` local e sincronizadas automaticamente com `gdrive:Músicas/Playlists/Favoritas.m3u8` (compatível com o Musicolet), aparecendo fixadas no topo da Home e na aba Playlists.
- **Menu de contexto com botão direito (estilo Spotify Desktop):** clique com o botão direito em qualquer faixa para **Tocar agora**, **Adicionar à fila**, **Curtir/Descurtir**, **Adicionar à playlist...**, **Arrumar música / Editar metadados e capa**, **Substituir faixa no Drive** ou **Apagar música do Drive**.

### Performance, Capas Reais & Persistência
- **Capas extraídas direto dos seus arquivos de áudio:** lê primeiro a arte embutida real (`covr` / `APIC` / `FLAC Picture` via `mutagen`) baixando apenas os **primeiros 512 KB** da faixa (ou lendo instantaneamente de `cache_audio/`) e salva em `cache_capas/`. Só recorre à API pública da Deezer/iTunes se o arquivo não tiver capa embutida (sem substituir por capa errada caso o álbum não bata).
- **Cache local de áudio LRU de 1 GB + Pré-carregamento:** faixas tocadas ficam em `cache_audio/` (limite automático de 1 GB) tornando play e seek instantâneos, com pré-carregamento em segundo plano da próxima música da fila (`/api/stream/prefetch`).
- **Lembra exatamente onde você parou:**
  - **Sessão de reprodução (`last_session.json` + `localStorage`):** salva automaticamente a última música, **minutagem exata**, fila, volume, Aleatório e Repetir (a cada mudança, pausa, seek, a cada ~3,5s e ao fechar o app), restaurando tudo pronto para continuar com 1 clique no Play.
  - **Janela Desktop multi-monitor (`window_state.json`):** lembra exatamente o **monitor**, posição, tamanho e estado maximizado (com detecção Win32 multi-monitor e recentralização automática no monitor principal caso o monitor secundário seja desconectado).

### Downloads, Playlists & Manutenção na Nuvem
- **Downloads & Substituição resilientes:** aceita links do Spotify (faixa, álbum ou playlist, limpando parâmetros `?si=`/`&pt=`/`/intl-pt/`), YouTube / YouTube Music ou busca por texto, com log ao vivo e **fallback automático via `yt-dlp`** (anti-403, enriquecimento de metadados + capa oficial em alta resolução via Deezer/iTunes gravados via `mutagen` e organização correta em `Artista/Álbum/Faixa.m4a`).
- **Visualizador & Editor de Playlists (`.m3u8`):** criação por filtro de gêneros (`artistas_generos.json`) ou lista colada, edição faixa a faixa com busca rápida e upload direto para `gdrive:Músicas/Playlists/` com caminhos relativos (`../`) prontos para o Musicolet.
- **Manutenção & Auditoria:** mesclagem de pastas duplicadas de artistas e auditoria de qualidade/clipes com substituição em 1 clique.

---

## Arquitetura

```mermaid
flowchart LR
    UI["Music Fetcher Studio\nDesktop (pywebview) & Web/Android LAN"] --> API["FastAPI Backend\nweb_server.py + core/"]
    API <--> CACHE["Caches Locais\ncache_audio/ (LRU 1 GB)\ncache_capas/ (capas embutidas)\nlast_session.json · favoritas.json"]
    API --> DL["core/downloader.py & track_ops.py\nspotdl + fallback yt-dlp\nmutagen + Deezer/iTunes"]
    DL --> GDRIVE["Google Drive\ngdrive:Músicas"]
    API <--> GDRIVE
    GDRIVE --> FS["FolderSync (Android)\nUnidirecional: To local folder"]
    FS --> MUS["Musicolet\n/storage/emulated/0/Music/\n(Faixas + Playlists/*.m3u8)"]
```

---

## Instalação Passo a Passo

### 1. Pré-requisitos

Instale **Python 3.10+**, **FFmpeg** e **rclone**:

- **Windows (PowerShell):**
  ```powershell
  winget install Python.Python.3.12 Gyan.FFmpeg Rclone.Rclone
  ```
  *(Feche e reabra o PowerShell após instalar pelo `winget`.)*

- **Arch Linux:**
  ```bash
  sudo pacman -S --needed python ffmpeg rclone
  ```

- **Ubuntu / Debian:**
  ```bash
  sudo apt update && sudo apt install -y python3 python3-venv ffmpeg rclone
  ```

### 2. Conectar sua conta do Google Drive no `rclone` (apenas 1 vez)

```bash
rclone config
```

1. Escolha `n` (**New remote**).
2. Digite o nome `gdrive`.
3. Escolha **Google Drive** (`drive`).
4. Deixe `client_id` e `client_secret` vazios (ou informe os seus), escolha acesso completo (`1`) e finalize o login OAuth no navegador.
5. Teste se a pasta `Músicas` aparece corretamente:
   ```bash
   rclone lsd gdrive:Músicas
   ```

> Se sua pasta no Drive tiver outro nome, basta ajustar `rclone_remote` em `config.json` (padrão: `"gdrive:Músicas"`).

### 3. Clonar o repositório e instalar as dependências

- **Windows (PowerShell):**
  ```powershell
  git clone https://github.com/Igor182/music-fetcher.git
  cd music-fetcher
  .\install.ps1
  ```
  > Se o PowerShell bloquear scripts, libere uma única vez com:
  > `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

  Para abrir em **janela desktop nativa** (sem barra de navegador, usando WebView2 no Windows), instale também o `pywebview` na `.venv`:
  ```powershell
  .\.venv\Scripts\pip.exe install pywebview
  ```

- **Linux (Arch / Ubuntu / etc.):**
  ```bash
  git clone https://github.com/Igor182/music-fetcher.git
  cd music-fetcher
  ./install.sh
  ```
  *(Opcional para janela desktop nativa no Linux: `.venv/bin/pip install pywebview`.)*

### 4. Como Abrir o Aplicativo

- **Windows (recomendado — 1 clique, sem abrir janela de terminal):**
  - Dê duplo clique em **`iniciar_app.pyw`** na pasta do projeto (você também pode criar um atalho dele na Área de Trabalho usando o ícone `assets/app_icon.ico`).
  - Alternativa via terminal: `.\.venv\Scripts\python.exe desktop_app.py`
- **Linux:**
  ```bash
  .venv/bin/python desktop_app.py
  ```
- **Abrir no navegador (opcional):**
  ```bash
  .venv/bin/python desktop_app.py --browser
  ```
- **Acessar no celular (Android / mesma rede Wi-Fi):**
  - Com o app aberto no PC, copie o endereço LAN exibido no rodapé (ex.: `http://192.168.1.x:8000`) e abra no navegador do celular.

Na primeira abertura, vá na aba **Catálogo & Drive** e clique em **Atualizar do Drive** (e opcionalmente em **Sincronizar Gêneros**) para indexar sua biblioteca localmente.

---

## Configuração (`config.json`)

| Chave | Valor padrão | Descrição |
| --- | --- | --- |
| `rclone_remote` | `"gdrive:Músicas"` | Pasta raiz das músicas no `rclone`. |
| `temp_dir` | `null` | Diretório temporário de downloads (`null` usa o temporário padrão do sistema). |
| `audio_format` | `"m4a"` | Formato padrão para novos downloads (`m4a`, `flac`, `mp3`, `opus`, etc.). |
| `audio_bitrate` | `"256k"` | Bitrate alvo (`128k`, `256k`, `320k`, `auto`). |
| `output_template` | `"{artist}/{year} - {album}/{track-number} - {title}.{output-ext}"` | Estrutura de pastas usada pelo `spotdl`. |
| `download_threads` | `4` | Downloads simultâneos no `spotdl`. |
| `rclone_transfers` | `3` | Transferências paralelas do `rclone`. |
| `rclone_checkers` | `4` | Verificadores paralelos do `rclone`. |
| `rclone_tpslimit` | `2` | Limite de transações/s na API do Google Drive (evita `403 RATE_LIMIT_EXCEEDED`). |
| `rclone_retries` | `5` | Tentativas automáticas em caso de oscilação de rede. |

---

## Sincronização no Android (FolderSync + Musicolet)

As playlists `.m3u8` (incluindo `Favoritas.m3u8`) são salvas em `gdrive:Músicas/Playlists/` em **UTF-8** usando caminhos relativos (`../Artista/Álbum/Faixa.m4a`) para funcionar diretamente no Android sem depender de caminhos absolutos:

1. **FolderSync:** crie um par de pastas (*Folderpair*) de `/Músicas` (Google Drive) para `/storage/emulated/0/Music/` em modo **Unidirecional → Pasta local** (*To local folder*).
2. **Musicolet:** aponte a biblioteca para `/storage/emulated/0/Music/`. Todas as músicas, capas embutidas e playlists `.m3u8` sincronizam automaticamente.

---

## Estrutura do Projeto

| Arquivo / Pasta | Função |
| --- | --- |
| `desktop_app.py` | Launcher Desktop (`pywebview` + `uvicorn`), detecção multi-monitor Win32, persistência de janela (`window_state.json`) e execução silenciosa no Windows. |
| `iniciar_app.pyw` | Atalho Windows sem terminal (executa diretamente via `.venv\Scripts\pythonw.exe`). |
| `web_server.py` | Backend FastAPI: catálogo, busca/mix/álbuns aleatórios, capas, streaming com `Range`/prefetch, playlists `.m3u8`, Músicas Curtidas, edição/exclusão de faixas e sessão persistente (`last_session.json`). |
| `web/` | Frontend Dark Mode estilo Spotify (`index.html`, `styles.css`, `app.js`), sem build/Node.js, responsivo para Desktop e Android. |
| `core/covers.py` | Extração prioritária de capa embutida (`covr`/`APIC`/`Picture` via `mutagen` nos primeiros 512 KB) + fallback estrito Deezer/iTunes + cache em `cache_capas/`. |
| `core/audio_cache.py` | Cache local de áudio (`cache_audio/`) com limite LRU de 1 GB, gravação atômica e lock por faixa. |
| `core/downloader.py` | Download e substituição (`spotdl` + limpeza de URLs do Spotify + fallback automático `yt-dlp` anti-403 + tags/capas oficiais via `mutagen`). |
| `core/track_ops.py` | Edição de metadados/capas, renomeação/reorganização de pastas e exclusão segura de faixas no Google Drive + sincronização dos caches locais. |
| `core/` | Módulos base compartilhados (`catalog.py`, `playlists.py`, `maintenance.py`, `jobs.py`). |
| `genre_lookup.py` | Mapeamento e cache local (`artistas_generos.json`) de gêneros e país/origem via MusicBrainz e Deezer. |
| `tests/` | Suíte de testes automatizados (`python -m unittest discover -s tests -v`). |
| `install.ps1` / `install.sh` | Instaladores automatizados para Windows e Linux. |

<details>
<summary><strong>Ferramentas CLI opcionais (modo terminal)</strong></summary>

Além da interface gráfica **Music Fetcher Studio**, o projeto mantém scripts de linha de comando úteis para automações no terminal (registrados automaticamente pelos scripts `install.ps1` / `install.sh`):

- `app-musica` (`app_musica.py`) — menu interativo no terminal
- `baixar-musica` (`main.py`) — download e upload via terminal
- `criar-playlist` (`playlist_gen.py`) — geração e edição de playlists `.m3u8` no terminal
- `arrumar-artista` (`arrumar_artista.py`) — agrupa faixas soltas de um artista em álbuns
- `numerar-album` (`numerar_album.py`) — grava numeração interna (`trkn`/`tracknumber`) de um álbum
- `aplicar-capa` (`aplicar_capa.py`) — embute `cover.jpg`/`png` nos arquivos de um álbum no Drive
- `corrigir_recentes_drive.py` — reorganiza pastas mal estruturadas no Drive aplicando metadados e capas oficiais

</details>
