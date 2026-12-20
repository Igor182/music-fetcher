const STORAGE_KEY_CATALOG_VIEW = "music_fetcher_catalog_view";
const STORAGE_KEY_PLAYER_VOLUME = "music_fetcher_player_volume";
const STORAGE_KEY_PLAYER_SHUFFLE = "music_fetcher_player_shuffle";
const STORAGE_KEY_PLAYER_REPEAT = "music_fetcher_player_repeat";
const STORAGE_KEY_LAST_TRACK = "music_fetcher_last_track";
const STORAGE_KEY_RECENT_TRACKS = "music_fetcher_recent_tracks";
const STORAGE_KEY_FAVORITE_TRACKS = "music_fetcher_favorite_tracks";
const MAX_RECENT_TRACKS = 12;

function loadSavedShuffle() {
  try {
    return localStorage.getItem(STORAGE_KEY_PLAYER_SHUFFLE) === "1";
  } catch {
    return false;
  }
}

function loadSavedRepeat() {
  try {
    const val = localStorage.getItem(STORAGE_KEY_PLAYER_REPEAT);
    return val === "all" || val === "one" ? val : "off";
  } catch {
    return "off";
  }
}

function loadSavedCatalogView() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY_CATALOG_VIEW);
    return saved === "grade" ? "grade" : "lista";
  } catch {
    return "lista";
  }
}

const state = {
  catalog: [],
  topGenres: [],
  catalogView: loadSavedCatalogView(),
  expandedArtists: new Map(),
  selectedPlaylistArtists: new Set(),
  existingPlaylistFilename: null,
  existingMissingArtists: [],
  selectedMissingToAdd: new Set(),
  remotePlaylists: [],
  homePlaylistSummaries: [],
  homeFeaturedArtists: [],
  homeActiveGenre: "",
  homeGenreTracks: [],
  homeSearchTracks: [],
  activePlaylist: null, // { filename, displayName, tracks: [], dirty: false }
  colaModalTarget: "new",
  auditItems: [],
  auditCategory: "all",
  replaceTargetPath: null,
  player: {
    path: null,
    title: "",
    artist: "",
    album: "",
    isSeeking: false,
    isSeekingAudio: false,
    pendingSeekTime: null,
    savedCurrentTime: 0,
    needsInitialLoad: false,
    lastSavedAt: 0,
    estimatedDuration: null,
    isLoading: false,
    lastVolume: 0.85,
    shuffle: loadSavedShuffle(),
    repeatMode: loadSavedRepeat(), // "off" | "all" | "one"
    originalQueue: [],
    queue: [],
    queueIndex: -1,
    queueLabel: "",
    prefetchedPath: null,
  },
};

// --- Utilities ---

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

const COVER_PALETTES = [
  ["#1d4ed8", "#0f172a"],
  ["#047857", "#064e3b"],
  ["#7c3aed", "#1e1b4b"],
  ["#b45309", "#451a03"],
  ["#be123c", "#4c0519"],
  ["#0369a1", "#0c4a6e"],
  ["#4338ca", "#1e1b4b"],
  ["#0f766e", "#134e4a"],
];

function getInitials(label) {
  const cleaned = String(label || "")
    .replace(/^\s*(?:19|20)\d{2}\s*[-–—]\s*/, "")
    .trim();
  if (!cleaned) return "♪";
  const words = cleaned.split(/[\s\-_/]+/).filter(Boolean);
  if (words.length >= 2) {
    return (words[0][0] + words[1][0]).toUpperCase();
  }
  return cleaned.slice(0, 2).toUpperCase();
}

function getCoverPalette(seed) {
  let hash = 0;
  const text = String(seed || "");
  for (let i = 0; i < text.length; i++) {
    hash = (hash * 31 + text.charCodeAt(i)) >>> 0;
  }
  return COVER_PALETTES[hash % COVER_PALETTES.length];
}

function buildCoverUrl(artist, album = "") {
  const params = new URLSearchParams({ artist: String(artist || "") });
  const cleanAlb = String(album || "").trim();
  if (cleanAlb && !cleanAlb.toLowerCase().includes("faixas soltas")) {
    params.set("album", cleanAlb);
  }
  return `/api/cover?${params.toString()}`;
}

function renderCoverHtml({ artist, album = "", sizeClass = "cover-sm" }) {
  const label = album && !album.toLowerCase().includes("faixas soltas") ? album : artist;
  const initials = escapeHtml(getInitials(label));
  const [c1, c2] = getCoverPalette(`${artist}|${album}`);
  const url = escapeHtml(buildCoverUrl(artist, album));
  return `
    <div class="cover-box ${sizeClass}" style="--cover-bg-1:${c1};--cover-bg-2:${c2};">
      <span class="cover-initials">${initials}</span>
      <img src="${url}" alt="${escapeHtml(label)}" loading="lazy" decoding="async" onload="this.classList.add('loaded')" onerror="this.classList.add('error')" />
    </div>
  `;
}

function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "--:--";
  const total = Math.floor(seconds);
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

function formatTrackDisplayTitle(filename) {
  return String(filename || "").replace(/\.[^.]+$/, "");
}

async function apiFetch(url, options = {}) {
  const opts = {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  };
  const resp = await fetch(url, opts);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || data.error || `Erro HTTP ${resp.status}`);
  }
  return data;
}

function showToast(message, type = "ok") {
  const container = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type === "error" ? "error" : type === "warn" ? "warn" : ""}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.25s ease";
    setTimeout(() => el.remove(), 260);
  }, 3600);
}

async function copyText(text, okMsg = "Copiado para a área de transferência!") {
  if (!text) {
    showToast("Nada para copiar.", "warn");
    return;
  }
  try {
    await navigator.clipboard.writeText(text);
    showToast(okMsg);
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    showToast(okMsg);
  }
}

function closeJobPanel(id) {
  document.getElementById(id)?.classList.add("hidden");
}
window.closeJobPanel = closeJobPanel;

function pollJob(jobId, { onLog, onDone, onError }) {
  let cursor = 0;
  const tick = async () => {
    try {
      const data = await apiFetch(`/api/jobs/${jobId}?after=${cursor}`);
      if (data.logs && data.logs.length > 0) {
        cursor = data.total_logs;
        onLog?.(data.logs, data);
      }
      if (data.status === "done") {
        onDone?.(data.result, data);
        return;
      }
      if (data.status === "error") {
        onError?.(data.error || "Falha na tarefa.", data);
        return;
      }
      setTimeout(tick, 450);
    } catch (err) {
      onError?.(err.message);
    }
  };
  tick();
}

// --- Navigation & Initial Load ---

function switchTab(tabName) {
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `tab-${tabName}`);
  });
  if (tabName === "home") {
    renderHomeGreeting();
    renderHomeFavorites();
    renderHomeRecentTracks();
  }
}

function switchPlaylistMode(mode) {
  document.querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.plMode === mode);
  });
  document.getElementById("pl-mode-new").classList.toggle("hidden", mode !== "new");
  document.getElementById("pl-mode-edit").classList.toggle("hidden", mode !== "edit");
  if (mode === "edit") loadRemotePlaylistsList();
}

async function loadStatus() {
  try {
    const st = await apiFetch("/api/status");
    document.getElementById("sidebar-remote").textContent = st.remote;
    document.getElementById("footer-lan-url").textContent = st.lan_url;
    document.getElementById("dot-rclone").className = `dot ${st.dependencies.rclone ? "ok" : "err"}`;
    document.getElementById("dot-spotdl").className = `dot ${st.dependencies.spotdl ? "ok" : "err"}`;
    document.getElementById("dot-ffmpeg").className = `dot ${st.dependencies.ffmpeg ? "ok" : "err"}`;
    document.getElementById("sidebar-cache-age").textContent = st.catalog_cache.updated_at
      ? `Cache: ${st.catalog_cache.updated_at}`
      : "Cache: não sincronizado";
  } catch (err) {
    showToast(`Falha ao consultar status: ${err.message}`, "error");
  }
}

async function loadCatalog() {
  try {
    const data = await apiFetch("/api/catalog");
    state.catalog = data.artists || [];
    state.topGenres = data.top_genres || [];

    const withGenres = state.catalog.filter((a) => a.genres && a.genres.length > 0).length;
    document.getElementById("stat-artists").textContent = data.cached ? data.total_artists : "0";
    document.getElementById("stat-tracks").textContent = data.cached ? data.total_tracks : "0";
    document.getElementById("stat-genres").textContent = `${withGenres}/${state.catalog.length}`;
    document.getElementById("stat-updated").textContent = data.updated_at || "Não sincronizado";

    document.getElementById("catalog-empty").classList.toggle("hidden", data.cached && state.catalog.length > 0);
    renderCatalogList();
    renderPlaylistTopGenres();
    renderPlaylistArtistCheckboxes();
    renderHomeSummarySubtitle(data);
    renderHomeGenreChips();
    renderHomeFeaturedArtists(false);
  } catch (err) {
    showToast(`Erro ao carregar catálogo: ${err.message}`, "error");
  }
}

// --- Tab 0: Home (Streaming Style) ---

function formatGenreLabel(genre) {
  return String(genre || "")
    .split(/\s+/)
    .map((w) => (w ? w[0].toUpperCase() + w.slice(1) : ""))
    .join(" ");
}

function loadFavoriteTracksFromStorage() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY_FAVORITE_TRACKS);
    const parsed = JSON.parse(raw || "[]");
    return Array.isArray(parsed) ? parsed.filter((t) => t && t.path) : [];
  } catch {
    return [];
  }
}

function saveFavoriteTracksToStorage(list) {
  try {
    localStorage.setItem(STORAGE_KEY_FAVORITE_TRACKS, JSON.stringify(list));
  } catch {
    // ignore storage errors
  }
}

function isTrackFavorite(path) {
  if (!path) return false;
  return loadFavoriteTracksFromStorage().some((t) => t.path === path);
}

function toggleFavoriteTrack({ path, title, artist, album }) {
  if (!path) return false;
  const list = loadFavoriteTracksFromStorage();
  const idx = list.findIndex((t) => t.path === path);
  let nowFav = false;
  if (idx >= 0) {
    list.splice(idx, 1);
    nowFav = false;
    showToast(`'${title || path.split("/").pop()}' removida das Favoritas.`);
  } else {
    list.unshift({
      path,
      title: title || formatTrackDisplayTitle(path.split("/").pop()),
      artist: artist || path.split("/")[0] || "Desconhecido",
      album: album || "",
      addedAt: Date.now(),
    });
    nowFav = true;
    showToast(`'${title || path.split("/").pop()}' adicionada às Favoritas ♥`);
  }
  saveFavoriteTracksToStorage(list);
  renderHomeFavorites();
  syncFavoriteButtons();
  return nowFav;
}

function syncFavoriteButtons() {
  const favPaths = new Set(loadFavoriteTracksFromStorage().map((t) => t.path));
  const mpFavBtn = document.getElementById("mp-fav-btn");
  if (mpFavBtn) {
    const hasTrack = Boolean(state.player.path);
    const isFav = hasTrack && favPaths.has(state.player.path);
    mpFavBtn.disabled = !hasTrack;
    mpFavBtn.classList.toggle("is-fav", isFav);
    mpFavBtn.textContent = isFav ? "♥" : "♡";
    mpFavBtn.title = isFav ? "Remover das Favoritas" : "Favoritar faixa";
  }

  document.querySelectorAll(".btn-heart-mini[data-fav-path]").forEach((btn) => {
    const isFav = favPaths.has(btn.dataset.favPath);
    btn.classList.toggle("is-fav", isFav);
    btn.textContent = isFav ? "♥" : "♡";
    btn.title = isFav ? "Remover das Favoritas" : "Favoritar faixa";
  });
}

function renderHomeFavorites() {
  const grid = document.getElementById("home-favorites-grid");
  const actionsEl = document.getElementById("home-fav-actions");
  if (!grid) return;

  const favs = loadFavoriteTracksFromStorage();
  if (actionsEl) actionsEl.classList.toggle("hidden", favs.length === 0);

  if (!favs.length) {
    grid.innerHTML = `<div class="home-empty-card muted">Clique no coração <strong>♡</strong> no mini player para favoritar suas músicas preferidas e fixá-las aqui.</div>`;
    return;
  }

  const audioEl = document.getElementById("mini-player-audio");
  const isPlayingNow = audioEl && !audioEl.paused && !audioEl.ended;

  grid.innerHTML = favs
    .map((t, idx) => {
      const isCurrent = state.player.path === t.path;
      const showPause = isCurrent && isPlayingNow;
      return `
        <div class="home-recent-item ${isCurrent ? "playing" : ""}" data-track-path="${escapeHtml(t.path)}" data-fav-idx="${idx}">
          <div class="home-recent-left">
            ${renderCoverHtml({ artist: t.artist, album: t.album, sizeClass: "cover-sm" })}
            <div class="pl-track-text">
              <div class="pl-track-title" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</div>
              <div class="pl-track-artist">${escapeHtml(t.artist)}${t.album ? ` · ${escapeHtml(t.album)}` : ""}</div>
            </div>
          </div>
          <div class="home-recent-actions">
            <button type="button" class="btn-heart-mini is-fav" data-fav-path="${escapeHtml(t.path)}" title="Remover das Favoritas">♥</button>
            <button type="button" class="btn-play-track ${showPause ? "is-playing" : ""}" title="${showPause ? "Pausar" : "Tocar"}">${showPause ? "❚❚" : "▶"}</button>
          </div>
        </div>
      `;
    })
    .join("");
}

function renderHomeGenreChips() {
  const container = document.getElementById("home-genre-chips");
  const bar = document.getElementById("home-genre-bar");
  if (!container || !bar) return;

  if (!state.topGenres.length) {
    bar.classList.add("hidden");
    return;
  }
  bar.classList.remove("hidden");

  const chips = [
    `<button type="button" class="home-genre-chip ${!state.homeActiveGenre ? "active" : ""}" data-home-genre="">Todos</button>`,
    ...state.topGenres.slice(0, 14).map((g) => {
      const active = state.homeActiveGenre.toLowerCase() === g.genre.toLowerCase();
      return `<button type="button" class="home-genre-chip ${active ? "active" : ""}" data-home-genre="${escapeHtml(g.genre)}">${escapeHtml(formatGenreLabel(g.genre))}</button>`;
    }),
  ];
  container.innerHTML = chips.join("");
}

async function selectHomeGenre(genre) {
  const clean = String(genre || "").trim();
  if (!clean || clean.toLowerCase() === state.homeActiveGenre.toLowerCase()) {
    state.homeActiveGenre = "";
    state.homeGenreTracks = [];
    document.getElementById("home-genre-spotlight").classList.add("hidden");
    renderHomeGenreChips();
    return;
  }

  state.homeActiveGenre = clean;
  renderHomeGenreChips();

  const spotlight = document.getElementById("home-genre-spotlight");
  const titleEl = document.getElementById("home-genre-title");
  const subEl = document.getElementById("home-genre-subtitle");
  const tracksEl = document.getElementById("home-genre-tracks");
  const artistsEl = document.getElementById("home-genre-artists");

  spotlight.classList.remove("hidden");
  titleEl.textContent = formatGenreLabel(clean);
  subEl.textContent = "Carregando artistas e faixas deste gênero...";
  tracksEl.innerHTML = `<div class="home-empty-card muted">Carregando faixas...</div>`;
  artistsEl.innerHTML = "";

  try {
    const [genreRes, tracksRes] = await Promise.all([
      apiFetch("/api/playlists/filter-genres", {
        method: "POST",
        body: JSON.stringify({ genres: clean, origin_mode: "todos" }),
      }),
      apiFetch(`/api/catalog/tracks/random?limit=30&genre=${encodeURIComponent(clean)}`),
    ]);

    const matchedArtistNames = new Set(genreRes.artists || []);
    const matchedArtists = state.catalog.filter((a) => matchedArtistNames.has(a.name));
    state.homeGenreTracks = tracksRes.items || [];

    subEl.textContent = `${matchedArtists.length} artista(s) · ${tracksRes.total || state.homeGenreTracks.length} faixa(s) no catálogo`;

    const favPaths = new Set(loadFavoriteTracksFromStorage().map((t) => t.path));
    const audioEl = document.getElementById("mini-player-audio");
    const isPlayingNow = audioEl && !audioEl.paused && !audioEl.ended;

    if (!state.homeGenreTracks.length) {
      tracksEl.innerHTML = `<div class="home-empty-card muted">Nenhuma faixa encontrada neste gênero.</div>`;
    } else {
      tracksEl.innerHTML = state.homeGenreTracks
        .slice(0, 6)
        .map((t, idx) => {
          const isCurrent = state.player.path === t.path;
          const showPause = isCurrent && isPlayingNow;
          const isFav = favPaths.has(t.path);
          return `
            <div class="home-recent-item ${isCurrent ? "playing" : ""}" data-track-path="${escapeHtml(t.path)}" data-genre-track-idx="${idx}">
              <div class="home-recent-left">
                ${renderCoverHtml({ artist: t.artist, album: t.album, sizeClass: "cover-sm" })}
                <div class="pl-track-text">
                  <div class="pl-track-title" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</div>
                  <div class="pl-track-artist">${escapeHtml(t.artist)}${t.album ? ` · ${escapeHtml(t.album)}` : ""}</div>
                </div>
              </div>
              <div class="home-recent-actions">
                <button type="button" class="btn-heart-mini ${isFav ? "is-fav" : ""}" data-fav-path="${escapeHtml(t.path)}" data-fav-title="${escapeHtml(t.title)}" data-fav-artist="${escapeHtml(t.artist)}" data-fav-album="${escapeHtml(t.album || "")}">${isFav ? "♥" : "♡"}</button>
                <button type="button" class="btn-play-track ${showPause ? "is-playing" : ""}">${showPause ? "❚❚" : "▶"}</button>
              </div>
            </div>
          `;
        })
        .join("");
    }

    if (!matchedArtists.length) {
      artistsEl.innerHTML = `<div class="home-empty-card muted">Nenhum artista mapeado neste gênero.</div>`;
    } else {
      artistsEl.innerHTML = matchedArtists
        .slice(0, 8)
        .map((a) => {
          const originTag = a.country
            ? `<span class="badge ${a.nacional ? "badge-warn" : "badge-cyan"}">${escapeHtml(a.country)}</span>`
            : "";
          return `
            <div class="home-artist-card" data-home-artist="${escapeHtml(a.name)}">
              ${renderCoverHtml({ artist: a.name, sizeClass: "cover-md" })}
              <div class="home-artist-name" title="${escapeHtml(a.name)}">${escapeHtml(a.name)}</div>
              <div class="home-artist-meta">
                ${originTag}
                <span>${a.track_count} faixa(s)</span>
              </div>
            </div>
          `;
        })
        .join("");
    }
  } catch (err) {
    subEl.textContent = `Erro: ${err.message}`;
  }
}

let homeSearchTimer = null;

async function runHomeGlobalSearch(query) {
  const resultsEl = document.getElementById("home-search-results");
  const clearBtn = document.getElementById("btn-home-search-clear");
  const q = String(query || "").trim();
  if (clearBtn) clearBtn.classList.toggle("hidden", !q);

  if (!q) {
    state.homeSearchTracks = [];
    resultsEl.classList.add("hidden");
    resultsEl.innerHTML = "";
    return;
  }

  const qLow = q.toLowerCase();
  const matchedArtists = state.catalog
    .filter(
      (a) =>
        a.name.toLowerCase().includes(qLow) ||
        (a.genres || []).some((g) => g.toLowerCase().includes(qLow))
    )
    .slice(0, 6);

  const matchedPlaylists = (state.homePlaylistSummaries || [])
    .filter(
      (pl) =>
        pl.display_name.toLowerCase().includes(qLow) ||
        pl.filename.toLowerCase().includes(qLow)
    )
    .slice(0, 6);

  resultsEl.classList.remove("hidden");
  resultsEl.innerHTML = `<p class="muted" style="font-size:13px;">Buscando "${escapeHtml(q)}"...</p>`;

  let matchedTracks = [];
  try {
    const res = await apiFetch(`/api/catalog/tracks/search?q=${encodeURIComponent(q)}&limit=10`);
    matchedTracks = res.items || [];
  } catch {
    matchedTracks = [];
  }
  state.homeSearchTracks = matchedTracks;

  if (!matchedTracks.length && !matchedArtists.length && !matchedPlaylists.length) {
    resultsEl.innerHTML = `<p class="muted" style="font-size:13px;">Nenhum resultado encontrado para <strong>${escapeHtml(q)}</strong>.</p>`;
    return;
  }

  const favPaths = new Set(loadFavoriteTracksFromStorage().map((t) => t.path));
  const audioEl = document.getElementById("mini-player-audio");
  const isPlayingNow = audioEl && !audioEl.paused && !audioEl.ended;
  const sections = [];

  if (matchedTracks.length) {
    sections.push(`
      <div>
        <div class="home-search-group-title">Faixas (${matchedTracks.length})</div>
        <div class="home-recent-grid">
          ${matchedTracks
            .map((t, idx) => {
              const isCurrent = state.player.path === t.path;
              const showPause = isCurrent && isPlayingNow;
              const isFav = favPaths.has(t.path);
              return `
                <div class="home-recent-item ${isCurrent ? "playing" : ""}" data-track-path="${escapeHtml(t.path)}" data-home-search-track="${idx}">
                  <div class="home-recent-left">
                    ${renderCoverHtml({ artist: t.artist, album: t.album, sizeClass: "cover-xs" })}
                    <div class="pl-track-text">
                      <div class="pl-track-title" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</div>
                      <div class="pl-track-artist">${escapeHtml(t.artist)}${t.album ? ` · ${escapeHtml(t.album)}` : ""}</div>
                    </div>
                  </div>
                  <div class="home-recent-actions">
                    <button type="button" class="btn-heart-mini ${isFav ? "is-fav" : ""}" data-fav-path="${escapeHtml(t.path)}" data-fav-title="${escapeHtml(t.title)}" data-fav-artist="${escapeHtml(t.artist)}" data-fav-album="${escapeHtml(t.album || "")}">${isFav ? "♥" : "♡"}</button>
                    <button type="button" class="btn-play-track ${showPause ? "is-playing" : ""}">${showPause ? "❚❚" : "▶"}</button>
                  </div>
                </div>
              `;
            })
            .join("")}
        </div>
      </div>
    `);
  }

  if (matchedArtists.length) {
    sections.push(`
      <div>
        <div class="home-search-group-title">Artistas (${matchedArtists.length})</div>
        <div class="home-artists-grid">
          ${matchedArtists
            .map(
              (a) => `
              <div class="home-artist-card" data-home-artist="${escapeHtml(a.name)}">
                ${renderCoverHtml({ artist: a.name, sizeClass: "cover-md" })}
                <div class="home-artist-name" title="${escapeHtml(a.name)}">${escapeHtml(a.name)}</div>
                <div class="home-artist-meta"><span>${a.track_count} faixa(s)</span></div>
              </div>
            `
            )
            .join("")}
        </div>
      </div>
    `);
  }

  if (matchedPlaylists.length) {
    sections.push(`
      <div>
        <div class="home-search-group-title">Playlists (${matchedPlaylists.length})</div>
        <div class="home-playlists-grid">
          ${matchedPlaylists
            .map(
              (pl) => `
              <div class="home-pl-card" data-home-pl="${escapeHtml(pl.filename)}">
                <div class="home-pl-cover-wrap">
                  ${renderMosaicHtml(pl.mosaic_covers, pl.display_name)}
                  <button type="button" class="home-pl-quick-play" data-home-pl-play="${escapeHtml(pl.filename)}" title="Tocar ${escapeHtml(pl.display_name)}">▶</button>
                </div>
                <div class="home-pl-title">${escapeHtml(pl.display_name)}</div>
                <div class="home-pl-meta">${pl.track_count} faixa(s)</div>
              </div>
            `
            )
            .join("")}
        </div>
      </div>
    `);
  }

  resultsEl.innerHTML = sections.join("");
}

function renderHomeGreeting() {
  const hour = new Date().getHours();
  const greeting = hour >= 5 && hour < 12 ? "Bom dia" : hour >= 12 && hour < 18 ? "Boa tarde" : "Boa noite";
  const el = document.getElementById("home-greeting");
  if (el) el.textContent = greeting;
}

function renderHomeSummarySubtitle(catalogData) {
  const el = document.getElementById("home-subtitle");
  if (!el) return;
  if (catalogData && catalogData.cached && catalogData.total_artists > 0) {
    el.textContent = `${catalogData.total_artists} artista(s) e ${catalogData.total_tracks} faixa(s) disponíveis no seu Google Drive.`;
  } else {
    el.textContent = "Conecte-se ao seu Google Drive na aba Catálogo para indexar suas músicas.";
  }
}

function loadRecentTracksFromStorage() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY_RECENT_TRACKS);
    const parsed = JSON.parse(raw || "[]");
    return Array.isArray(parsed) ? parsed.filter((t) => t && t.path) : [];
  } catch {
    return [];
  }
}

function recordRecentTrack({ path, title, artist, album }) {
  if (!path) return;
  const list = loadRecentTracksFromStorage().filter((t) => t.path !== path);
  list.unshift({
    path,
    title: title || formatTrackDisplayTitle(path.split("/").pop()),
    artist: artist || path.split("/")[0] || "Desconhecido",
    album: album || "",
    coverUrl: buildCoverUrl(artist || path.split("/")[0] || "", album || ""),
    playedAt: Date.now(),
  });
  const trimmed = list.slice(0, MAX_RECENT_TRACKS);
  try {
    localStorage.setItem(STORAGE_KEY_RECENT_TRACKS, JSON.stringify(trimmed));
  } catch {
    // ignore storage quota errors
  }
  renderHomeRecentTracks();
}

function renderHomeRecentTracks() {
  const grid = document.getElementById("home-recent-grid");
  const clearBtn = document.getElementById("btn-home-clear-recent");
  if (!grid) return;

  const recent = loadRecentTracksFromStorage();
  if (clearBtn) clearBtn.classList.toggle("hidden", recent.length === 0);

  if (!recent.length) {
    grid.innerHTML = `<div class="home-empty-card muted">Nenhuma faixa tocada recentemente. Clique em Play em qualquer música para começar.</div>`;
    return;
  }

  const audioEl = document.getElementById("mini-player-audio");
  const isPlayingNow = audioEl && !audioEl.paused && !audioEl.ended;
  const favPaths = new Set(loadFavoriteTracksFromStorage().map((t) => t.path));

  grid.innerHTML = recent
    .map((t, idx) => {
      const isCurrent = state.player.path === t.path;
      const showPause = isCurrent && isPlayingNow;
      const isFav = favPaths.has(t.path);
      return `
        <div class="home-recent-item ${isCurrent ? "playing" : ""}" data-track-path="${escapeHtml(t.path)}" data-recent-idx="${idx}">
          <div class="home-recent-left">
            ${renderCoverHtml({ artist: t.artist, album: t.album, sizeClass: "cover-sm" })}
            <div class="pl-track-text">
              <div class="pl-track-title" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</div>
              <div class="pl-track-artist">${escapeHtml(t.artist)}${t.album ? ` · ${escapeHtml(t.album)}` : ""}</div>
            </div>
          </div>
          <div class="home-recent-actions">
            <button type="button" class="btn-heart-mini ${isFav ? "is-fav" : ""}" data-fav-path="${escapeHtml(t.path)}" data-fav-title="${escapeHtml(t.title)}" data-fav-artist="${escapeHtml(t.artist)}" data-fav-album="${escapeHtml(t.album || "")}" title="${isFav ? "Remover das Favoritas" : "Favoritar faixa"}">${isFav ? "♥" : "♡"}</button>
            <button
              type="button"
              class="btn-play-track ${showPause ? "is-playing" : ""}"
              title="${showPause ? "Pausar" : "Tocar"}"
              aria-label="Tocar ${escapeHtml(t.title)}"
            >${showPause ? "❚❚" : "▶"}</button>
          </div>
        </div>
      `;
    })
    .join("");
}

function renderMosaicHtml(covers, fallbackName) {
  if (!covers || !covers.length) {
    return `<div class="home-pl-mosaic mosaic-single">${renderCoverHtml({ artist: fallbackName, sizeClass: "cover-md" })}</div>`;
  }
  if (covers.length === 1) {
    return `<div class="home-pl-mosaic mosaic-single">${renderCoverHtml({ artist: covers[0].artist, album: covers[0].album, sizeClass: "cover-md" })}</div>`;
  }
  const slots = [];
  for (let i = 0; i < 4; i++) slots.push(covers[i % covers.length]);
  return `<div class="home-pl-mosaic">${slots
    .map((c) => renderCoverHtml({ artist: c.artist, album: c.album, sizeClass: "cover-md" }))
    .join("")}</div>`;
}

async function loadHomePlaylists(forceRefresh = false) {
  const grid = document.getElementById("home-playlists-grid");
  if (!grid) return;
  try {
    const qs = forceRefresh ? "?refresh=true" : "";
    const res = await apiFetch(`/api/playlists/summary${qs}`);
    state.homePlaylistSummaries = res.playlists || [];
    renderHomePlaylists();
  } catch (err) {
    grid.innerHTML = `<div class="home-empty-card muted">Não foi possível carregar playlists do Drive (${escapeHtml(err.message)}).</div>`;
  }
}

function renderHomePlaylists() {
  const grid = document.getElementById("home-playlists-grid");
  if (!grid) return;
  const items = state.homePlaylistSummaries || [];
  if (!items.length) {
    grid.innerHTML = `<div class="home-empty-card muted">Nenhuma playlist encontrada em <code>gdrive:Músicas/Playlists</code>. Crie uma na aba Playlists!</div>`;
    return;
  }
  grid.innerHTML = items
    .map(
      (pl) => `
      <div class="home-pl-card" data-home-pl="${escapeHtml(pl.filename)}">
        <div class="home-pl-cover-wrap">
          ${renderMosaicHtml(pl.mosaic_covers, pl.display_name)}
          <button
            type="button"
            class="home-pl-quick-play"
            data-home-pl-play="${escapeHtml(pl.filename)}"
            title="Tocar ${escapeHtml(pl.display_name)}"
            aria-label="Tocar playlist ${escapeHtml(pl.display_name)}"
          >▶</button>
        </div>
        <div class="home-pl-title" title="${escapeHtml(pl.display_name)}">${escapeHtml(pl.display_name)}</div>
        <div class="home-pl-meta">${pl.track_count} faixa(s)</div>
      </div>
    `
    )
    .join("");
}

function renderHomeFeaturedArtists(forceReshuffle = false) {
  const grid = document.getElementById("home-artists-grid");
  if (!grid) return;

  if (!state.catalog.length) {
    grid.innerHTML = `<div class="home-empty-card muted">Atualize o catálogo na aba Catálogo &amp; Drive para ver seus artistas em destaque.</div>`;
    return;
  }

  if (forceReshuffle || !state.homeFeaturedArtists.length) {
    const pool = state.catalog.filter((a) => a.track_count > 0);
    const source = pool.length >= 6 ? [...pool] : [...state.catalog];
    for (let i = source.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [source[i], source[j]] = [source[j], source[i]];
    }
    state.homeFeaturedArtists = source.slice(0, 12);
  }

  grid.innerHTML = state.homeFeaturedArtists
    .map((a) => {
      const originTag = a.country
        ? `<span class="badge ${a.nacional ? "badge-warn" : "badge-cyan"}">${escapeHtml(a.country)}</span>`
        : "";
      return `
        <div class="home-artist-card" data-home-artist="${escapeHtml(a.name)}">
          ${renderCoverHtml({ artist: a.name, sizeClass: "cover-md" })}
          <div class="home-artist-name" title="${escapeHtml(a.name)}">${escapeHtml(a.name)}</div>
          <div class="home-artist-meta">
            ${originTag}
            <span>${a.track_count} faixa(s)</span>
          </div>
        </div>
      `;
    })
    .join("");
}

async function openArtistInCatalog(artistName) {
  if (!artistName) return;
  switchTab("catalog");
  const searchInput = document.getElementById("catalog-search");
  const originSelect = document.getElementById("catalog-origin-filter");
  if (searchInput) searchInput.value = artistName;
  if (originSelect) originSelect.value = "todos";
  renderCatalogList();

  const listEl = document.getElementById("catalog-artist-list");
  const targetItem = Array.from(listEl.querySelectorAll(".artist-item")).find(
    (el) => el.dataset.artist === artistName
  );
  if (!targetItem) return;

  targetItem.classList.add("open");
  const detailsEl = targetItem.querySelector(".artist-details");
  detailsEl.classList.remove("hidden");
  if (state.expandedArtists.has(artistName)) {
    detailsEl.innerHTML = renderArtistDetailsHtml(state.expandedArtists.get(artistName));
  } else {
    detailsEl.innerHTML = `<p class="muted">Carregando faixas de ${escapeHtml(artistName)}...</p>`;
    try {
      const tree = await apiFetch(`/api/catalog/artist/${encodeURIComponent(artistName)}`);
      state.expandedArtists.set(artistName, tree);
      detailsEl.innerHTML = renderArtistDetailsHtml(tree);
    } catch (err) {
      detailsEl.innerHTML = `<p class="danger-text">Erro: ${escapeHtml(err.message)}</p>`;
    }
  }
  targetItem.scrollIntoView({ behavior: "smooth", block: "start" });
}

document.querySelectorAll("[data-home-go]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const dest = btn.dataset.homeGo;
    switchTab(dest);
    if (dest === "playlists") {
      switchPlaylistMode("edit");
    }
  });
});

document.getElementById("home-playlists-grid").addEventListener("click", async (e) => {
  const playBtn = e.target.closest("[data-home-pl-play]");
  if (playBtn) {
    e.stopPropagation();
    const filename = playBtn.dataset.homePlPlay;
    playBtn.disabled = true;
    playBtn.textContent = "…";
    try {
      const res = await apiFetch(`/api/playlists/remote/${encodeURIComponent(filename)}`);
      const tracks = res.tracks || [];
      if (!tracks.length) {
        showToast("Esta playlist está vazia.", "warn");
        return;
      }
      playFromQueue(
        tracks.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
        0,
        res.display_name || filename.replace(/\.m3u8?$/i, "")
      );
    } catch (err) {
      showToast(`Erro ao tocar playlist: ${err.message}`, "error");
    } finally {
      playBtn.disabled = false;
      playBtn.textContent = "▶";
    }
    return;
  }

  const card = e.target.closest("[data-home-pl]");
  if (!card) return;
  const filename = card.dataset.homePl;
  switchTab("playlists");
  switchPlaylistMode("edit");
  openExistingPlaylist(filename);
});

document.getElementById("home-recent-grid").addEventListener("click", (e) => {
  const heartBtn = e.target.closest(".btn-heart-mini");
  if (heartBtn) {
    e.stopPropagation();
    toggleFavoriteTrack({
      path: heartBtn.dataset.favPath,
      title: heartBtn.dataset.favTitle,
      artist: heartBtn.dataset.favArtist,
      album: heartBtn.dataset.favAlbum,
    });
    return;
  }
  const item = e.target.closest(".home-recent-item");
  if (!item) return;
  const idx = parseInt(item.dataset.recentIdx, 10);
  const recent = loadRecentTracksFromStorage();
  if (!Number.isInteger(idx) || idx < 0 || idx >= recent.length) return;
  playFromQueue(
    recent.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
    idx,
    "Tocados recentemente"
  );
});

// Home Global Search events
document.getElementById("home-global-search").addEventListener("input", (e) => {
  const q = e.target.value;
  clearTimeout(homeSearchTimer);
  homeSearchTimer = setTimeout(() => runHomeGlobalSearch(q), 160);
});

document.getElementById("btn-home-search-clear").addEventListener("click", () => {
  const input = document.getElementById("home-global-search");
  input.value = "";
  runHomeGlobalSearch("");
  input.focus();
});

document.getElementById("home-search-results").addEventListener("click", async (e) => {
  const heartBtn = e.target.closest(".btn-heart-mini");
  if (heartBtn) {
    e.stopPropagation();
    toggleFavoriteTrack({
      path: heartBtn.dataset.favPath,
      title: heartBtn.dataset.favTitle,
      artist: heartBtn.dataset.favArtist,
      album: heartBtn.dataset.favAlbum,
    });
    return;
  }

  const trackRow = e.target.closest("[data-home-search-track]");
  if (trackRow) {
    const idx = parseInt(trackRow.dataset.homeSearchTrack, 10);
    if (Number.isInteger(idx) && idx >= 0 && idx < state.homeSearchTracks.length) {
      playFromQueue(
        state.homeSearchTracks.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
        idx,
        "Busca"
      );
    }
    return;
  }

  const artistCard = e.target.closest("[data-home-artist]");
  if (artistCard) {
    openArtistInCatalog(artistCard.dataset.homeArtist);
    return;
  }

  const plPlayBtn = e.target.closest("[data-home-pl-play]");
  if (plPlayBtn) {
    e.stopPropagation();
    const filename = plPlayBtn.dataset.homePlPlay;
    try {
      const res = await apiFetch(`/api/playlists/remote/${encodeURIComponent(filename)}`);
      const tracks = res.tracks || [];
      if (!tracks.length) {
        showToast("Esta playlist está vazia.", "warn");
        return;
      }
      playFromQueue(
        tracks.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
        0,
        res.display_name || filename.replace(/\.m3u8?$/i, "")
      );
    } catch (err) {
      showToast(`Erro ao tocar playlist: ${err.message}`, "error");
    }
    return;
  }

  const plCard = e.target.closest("[data-home-pl]");
  if (plCard) {
    switchTab("playlists");
    switchPlaylistMode("edit");
    openExistingPlaylist(plCard.dataset.homePl);
  }
});

// Home "Tocar algo aleatório" (Me Surpreenda)
document.getElementById("btn-home-surprise").addEventListener("click", async () => {
  const btn = document.getElementById("btn-home-surprise");
  btn.disabled = true;
  try {
    const res = await apiFetch("/api/catalog/tracks/random?limit=50");
    const items = res.items || [];
    if (!items.length) {
      showToast("Catálogo vazio. Atualize do Drive primeiro na aba Catálogo.", "warn");
      return;
    }
    playFromQueue(
      items.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
      0,
      "Mix Aleatório",
      { forceShuffle: true }
    );
    showToast(`Tocando mix aleatório (${items.length} faixas na fila)!`);
  } catch (err) {
    showToast(`Erro ao sortear faixas: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
  }
});

// Home Genre Chips & Spotlight events
document.getElementById("home-genre-chips").addEventListener("click", (e) => {
  const chip = e.target.closest(".home-genre-chip");
  if (!chip) return;
  selectHomeGenre(chip.dataset.homeGenre);
});

document.getElementById("btn-home-close-genre").addEventListener("click", () => {
  selectHomeGenre("");
});

document.getElementById("btn-home-play-genre").addEventListener("click", () => {
  if (!state.homeGenreTracks.length) {
    showToast("Nenhuma faixa encontrada neste gênero.", "warn");
    return;
  }
  playFromQueue(
    state.homeGenreTracks.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
    0,
    `Mix ${formatGenreLabel(state.homeActiveGenre)}`,
    { forceShuffle: true }
  );
});

document.getElementById("home-genre-tracks").addEventListener("click", (e) => {
  const heartBtn = e.target.closest(".btn-heart-mini");
  if (heartBtn) {
    e.stopPropagation();
    toggleFavoriteTrack({
      path: heartBtn.dataset.favPath,
      title: heartBtn.dataset.favTitle,
      artist: heartBtn.dataset.favArtist,
      album: heartBtn.dataset.favAlbum,
    });
    return;
  }
  const row = e.target.closest("[data-genre-track-idx]");
  if (!row) return;
  const idx = parseInt(row.dataset.genreTrackIdx, 10);
  if (Number.isInteger(idx) && idx >= 0 && idx < state.homeGenreTracks.length) {
    playFromQueue(
      state.homeGenreTracks.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
      idx,
      `Mix ${formatGenreLabel(state.homeActiveGenre)}`
    );
  }
});

document.getElementById("home-genre-artists").addEventListener("click", (e) => {
  const card = e.target.closest("[data-home-artist]");
  if (!card) return;
  openArtistInCatalog(card.dataset.homeArtist);
});

// Home Favorites events
document.getElementById("home-favorites-grid").addEventListener("click", (e) => {
  const heartBtn = e.target.closest(".btn-heart-mini");
  if (heartBtn) {
    e.stopPropagation();
    const favs = loadFavoriteTracksFromStorage();
    const target = favs.find((t) => t.path === heartBtn.dataset.favPath);
    if (target) toggleFavoriteTrack(target);
    return;
  }
  const row = e.target.closest("[data-fav-idx]");
  if (!row) return;
  const idx = parseInt(row.dataset.favIdx, 10);
  const favs = loadFavoriteTracksFromStorage();
  if (Number.isInteger(idx) && idx >= 0 && idx < favs.length) {
    playFromQueue(
      favs.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
      idx,
      "Favoritas"
    );
  }
});

document.getElementById("btn-home-play-favorites").addEventListener("click", () => {
  const favs = loadFavoriteTracksFromStorage();
  if (!favs.length) return;
  playFromQueue(
    favs.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
    0,
    "Favoritas"
  );
});

document.getElementById("btn-home-shuffle-favorites").addEventListener("click", () => {
  const favs = loadFavoriteTracksFromStorage();
  if (!favs.length) return;
  playFromQueue(
    favs.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
    0,
    "Favoritas",
    { forceShuffle: true }
  );
});

document.getElementById("btn-home-clear-recent").addEventListener("click", () => {
  try {
    localStorage.removeItem(STORAGE_KEY_RECENT_TRACKS);
  } catch {
    // ignore
  }
  renderHomeRecentTracks();
  showToast("Histórico recente limpo.");
});

document.getElementById("btn-home-shuffle-artists").addEventListener("click", () => {
  renderHomeFeaturedArtists(true);
});

document.getElementById("home-artists-grid").addEventListener("click", (e) => {
  const card = e.target.closest("[data-home-artist]");
  if (!card) return;
  openArtistInCatalog(card.dataset.homeArtist);
});

// --- Tab 1: Catalog & Drive ---

function getFilteredCatalogArtists() {
  const q = document.getElementById("catalog-search").value.trim().toLowerCase();
  const origin = document.getElementById("catalog-origin-filter").value;

  return state.catalog.filter((a) => {
    if (origin === "internacional" && a.nacional === true) return false;
    if (origin === "nacional" && a.nacional !== true) return false;
    if (!q) return true;
    if (a.name.toLowerCase().includes(q)) return true;
    return (a.genres || []).some((g) => g.toLowerCase().includes(q));
  });
}

function applyCatalogViewPreference(viewMode) {
  state.catalogView = viewMode === "grade" ? "grade" : "lista";
  try {
    localStorage.setItem(STORAGE_KEY_CATALOG_VIEW, state.catalogView);
  } catch {
    // ignore storage errors
  }
  const listEl = document.getElementById("catalog-artist-list");
  if (listEl) {
    listEl.classList.toggle("grid-view", state.catalogView === "grade");
  }
  document.querySelectorAll("#catalog-view-toggle .view-toggle-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === state.catalogView);
  });
}

function renderCatalogList() {
  const listEl = document.getElementById("catalog-artist-list");
  listEl.classList.toggle("grid-view", state.catalogView === "grade");

  const filtered = getFilteredCatalogArtists();
  document.getElementById("catalog-visible-count").textContent = `${filtered.length} exibidos`;

  if (!filtered.length) {
    listEl.innerHTML = state.catalog.length
      ? `<div class="empty-state" style="grid-column: 1 / -1;"><p class="muted">Nenhum artista corresponde ao filtro atual.</p></div>`
      : "";
    return;
  }

  const coverSize = state.catalogView === "grade" ? "cover-md" : "cover-sm";

  listEl.innerHTML = filtered
    .map((a) => {
      const isOpen = state.expandedArtists.has(a.name);
      const originTag = a.country
        ? `<span class="badge ${a.nacional ? "badge-warn" : "badge-cyan"}">${escapeHtml(a.country)}</span>`
        : a.nacional === true
        ? `<span class="badge badge-warn">BR</span>`
        : "";
      const genresStr = (a.genres || []).slice(0, 5).join(", ") || "sem gêneros no cache";

      return `
        <div class="artist-item ${isOpen ? "open" : ""}" data-artist="${escapeHtml(a.name)}">
          <div class="artist-row">
            <div class="artist-main">
              <svg class="chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"/></svg>
              ${renderCoverHtml({ artist: a.name, sizeClass: coverSize })}
              <div class="artist-title-wrap">
                <div class="artist-name" title="${escapeHtml(a.name)}">${escapeHtml(a.name)}</div>
                <div class="artist-genres" title="${escapeHtml(genresStr)}">${escapeHtml(genresStr)}</div>
              </div>
            </div>
            <div class="artist-meta">
              ${originTag}
              <span class="badge">${a.track_count} faixa(s)</span>
            </div>
          </div>
          <div class="artist-details ${isOpen ? "" : "hidden"}">
            ${isOpen ? renderArtistDetailsHtml(state.expandedArtists.get(a.name)) : ""}
          </div>
        </div>
      `;
    })
    .join("");
}

function renderArtistDetailsHtml(tree) {
  if (!tree) return `<p class="muted">Carregando álbuns e faixas...</p>`;
  if (!tree.albums || !tree.albums.length) {
    return `<p class="muted">Nenhuma faixa de áudio encontrada nesta pasta.</p>`;
  }

  const audioEl = document.getElementById("mini-player-audio");
  const isPlayingNow = audioEl && !audioEl.paused && !audioEl.ended;

  return tree.albums
    .map((alb) => {
      const albumCover = renderCoverHtml({
        artist: tree.artist,
        album: alb.album,
        sizeClass: "cover-xs",
      });
      return `
      <div class="album-block">
        <div class="album-header">
          ${albumCover}
          <div class="album-title">${escapeHtml(alb.album)} (${alb.count})</div>
        </div>
        ${alb.tracks
          .map((t) => {
            const isCurrent = state.player.path === t.path;
            const showPause = isCurrent && isPlayingNow;
            return `
            <div class="track-row ${isCurrent ? "playing" : ""}" data-track-path="${escapeHtml(t.path)}">
              <div class="track-left">
                <button
                  type="button"
                  class="btn-play-track ${showPause ? "is-playing" : ""}"
                  data-path="${escapeHtml(t.path)}"
                  data-artist="${escapeHtml(tree.artist)}"
                  data-album="${escapeHtml(alb.album)}"
                  data-title="${escapeHtml(formatTrackDisplayTitle(t.filename))}"
                  title="${showPause ? "Pausar prévia" : "Tocar prévia"}"
                  aria-label="Tocar ${escapeHtml(t.filename)}"
                >${showPause ? "❚❚" : "▶"}</button>
                <span class="track-name" title="${escapeHtml(t.path)}">${escapeHtml(t.filename)}</span>
              </div>
              <button class="btn btn-secondary btn-xs btn-replace-track" data-path="${escapeHtml(t.path)}">
                Substituir
              </button>
            </div>
          `;
          })
          .join("")}
      </div>
    `;
    })
    .join("");
}

document.getElementById("catalog-view-toggle").addEventListener("click", (e) => {
  const btn = e.target.closest(".view-toggle-btn");
  if (!btn) return;
  const viewMode = btn.dataset.view;
  if (viewMode === state.catalogView) return;
  applyCatalogViewPreference(viewMode);
  renderCatalogList();
});

document.getElementById("catalog-artist-list").addEventListener("click", async (e) => {
  const playBtn = e.target.closest(".btn-play-track");
  if (playBtn) {
    e.stopPropagation();
    const albumBlock = playBtn.closest(".album-block");
    const albumButtons = albumBlock ? Array.from(albumBlock.querySelectorAll(".btn-play-track")) : [];
    if (albumButtons.length > 1) {
      const queueItems = albumButtons.map((b) => ({
        path: b.dataset.path,
        title: b.dataset.title,
        artist: b.dataset.artist,
        album: b.dataset.album,
      }));
      const clickedIdx = Math.max(0, albumButtons.indexOf(playBtn));
      playFromQueue(queueItems, clickedIdx, playBtn.dataset.album || playBtn.dataset.artist || "");
    } else {
      playPreviewTrack({
        path: playBtn.dataset.path,
        title: playBtn.dataset.title,
        artist: playBtn.dataset.artist,
        album: playBtn.dataset.album,
      });
    }
    return;
  }

  const replaceBtn = e.target.closest(".btn-replace-track");
  if (replaceBtn) {
    e.stopPropagation();
    openReplaceModal(replaceBtn.dataset.path);
    return;
  }

  const row = e.target.closest(".artist-row");
  if (!row) return;
  const item = row.closest(".artist-item");
  const artistName = item.dataset.artist;

  if (state.expandedArtists.has(artistName)) {
    state.expandedArtists.delete(artistName);
    item.classList.remove("open");
    item.querySelector(".artist-details").classList.add("hidden");
    return;
  }

  item.classList.add("open");
  const detailsEl = item.querySelector(".artist-details");
  detailsEl.classList.remove("hidden");
  detailsEl.innerHTML = `<p class="muted">Carregando faixas de ${escapeHtml(artistName)}...</p>`;

  try {
    const tree = await apiFetch(`/api/catalog/artist/${encodeURIComponent(artistName)}`);
    state.expandedArtists.set(artistName, tree);
    detailsEl.innerHTML = renderArtistDetailsHtml(tree);
  } catch (err) {
    detailsEl.innerHTML = `<p class="danger-text">Erro: ${escapeHtml(err.message)}</p>`;
  }
});

document.getElementById("catalog-search").addEventListener("input", renderCatalogList);
document.getElementById("catalog-origin-filter").addEventListener("change", renderCatalogList);

document.getElementById("btn-refresh-catalog").addEventListener("click", async () => {
  const btn = document.getElementById("btn-refresh-catalog");
  const panel = document.getElementById("catalog-job-panel");
  const logEl = document.getElementById("catalog-job-log");
  const titleEl = document.getElementById("catalog-job-title");

  btn.disabled = true;
  panel.classList.remove("hidden");
  titleEl.textContent = "Atualizando catálogo do Google Drive...";
  logEl.textContent = "Iniciando varredura via rclone...\n";

  try {
    const { job_id } = await apiFetch("/api/catalog/refresh", { method: "POST" });
    pollJob(job_id, {
      onLog: (lines) => {
        logEl.textContent += lines.join("\n") + "\n";
        logEl.scrollTop = logEl.scrollHeight;
      },
      onDone: async () => {
        btn.disabled = false;
        titleEl.textContent = "Catálogo atualizado!";
        state.expandedArtists.clear();
        state.homeFeaturedArtists = [];
        await loadCatalog();
        await loadStatus();
        loadHomePlaylists(true);
        showToast("Catálogo atualizado direto do Google Drive!");
      },
      onError: (errMsg) => {
        btn.disabled = false;
        titleEl.textContent = "Erro ao atualizar catálogo";
        showToast(errMsg, "error");
      },
    });
  } catch (err) {
    btn.disabled = false;
    showToast(err.message, "error");
  }
});

document.getElementById("btn-sync-genres").addEventListener("click", async () => {
  const btn = document.getElementById("btn-sync-genres");
  const panel = document.getElementById("catalog-job-panel");
  const logEl = document.getElementById("catalog-job-log");
  const titleEl = document.getElementById("catalog-job-title");

  btn.disabled = true;
  panel.classList.remove("hidden");
  titleEl.textContent = "Sincronizando gêneros (MusicBrainz / Deezer)...";
  logEl.textContent = "Consultando artistas ainda não mapeados em artistas_generos.json...\n";

  try {
    const { job_id } = await apiFetch("/api/genres/sync", { method: "POST" });
    pollJob(job_id, {
      onLog: (lines) => {
        logEl.textContent += lines.join("\n") + "\n";
        logEl.scrollTop = logEl.scrollHeight;
      },
      onDone: async () => {
        btn.disabled = false;
        titleEl.textContent = "Gêneros sincronizados!";
        await loadCatalog();
        await loadStatus();
        showToast("Cache de gêneros atualizado com sucesso!");
      },
      onError: (errMsg) => {
        btn.disabled = false;
        titleEl.textContent = "Erro na sincronização de gêneros";
        showToast(errMsg, "error");
      },
    });
  } catch (err) {
    btn.disabled = false;
    showToast(err.message, "error");
  }
});

// --- Tab 2: Playlist Builder (.m3u8) ---

document.querySelectorAll(".seg-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    switchPlaylistMode(btn.dataset.plMode);
  });
});

function renderPlaylistTopGenres() {
  const container = document.getElementById("pl-top-genre-chips");
  if (!state.topGenres.length) {
    container.innerHTML = `<span class="muted" style="font-size:12px;">Sincronize gêneros na aba Catálogo para habilitar chips rápidos.</span>`;
    return;
  }
  container.innerHTML = state.topGenres
    .slice(0, 16)
    .map(
      (g) =>
        `<button type="button" class="chip" data-genre="${escapeHtml(g.genre)}">${escapeHtml(g.genre)} (${g.count})</button>`
    )
    .join("");
}

document.getElementById("pl-top-genre-chips").addEventListener("click", (e) => {
  const chip = e.target.closest(".chip");
  if (!chip) return;
  const input = document.getElementById("pl-genre-input");
  const cur = input.value
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  const g = chip.dataset.genre;
  if (!cur.some((x) => x.toLowerCase() === g.toLowerCase())) {
    cur.push(g);
    input.value = cur.join(", ");
  }
});

function getVisiblePlaylistArtists() {
  const q = document.getElementById("pl-artist-search").value.trim().toLowerCase();
  if (!q) return state.catalog;
  return state.catalog.filter(
    (a) =>
      a.name.toLowerCase().includes(q) ||
      (a.genres || []).some((g) => g.toLowerCase().includes(q))
  );
}

function renderPlaylistArtistCheckboxes() {
  const grid = document.getElementById("pl-artist-checkboxes");
  const visible = getVisiblePlaylistArtists();
  if (!visible.length) {
    grid.innerHTML = `<p class="muted">Nenhum artista disponível. Atualize o catálogo primeiro.</p>`;
    updatePlaylistSelectionSummary();
    return;
  }

  grid.innerHTML = visible
    .map((a) => {
      const checked = state.selectedPlaylistArtists.has(a.name);
      return `
        <label class="chk-item ${checked ? "checked" : ""}">
          <input type="checkbox" value="${escapeHtml(a.name)}" ${checked ? "checked" : ""} />
          <span title="${escapeHtml(a.name)}">${escapeHtml(a.name)}</span>
          <small>${a.track_count}</small>
        </label>
      `;
    })
    .join("");

  updatePlaylistSelectionSummary();
}

function updatePlaylistSelectionSummary() {
  const selected = Array.from(state.selectedPlaylistArtists).sort((a, b) =>
    a.localeCompare(b, "pt-BR", { sensitivity: "base" })
  );
  document.getElementById("pl-selected-count").textContent = `${selected.length} artista(s)`;
  document.getElementById("pl-cola-text").value = selected.join(", ");
}

document.getElementById("pl-artist-checkboxes").addEventListener("change", (e) => {
  if (e.target.type !== "checkbox") return;
  const name = e.target.value;
  if (e.target.checked) {
    state.selectedPlaylistArtists.add(name);
    e.target.closest(".chk-item").classList.add("checked");
  } else {
    state.selectedPlaylistArtists.delete(name);
    e.target.closest(".chk-item").classList.remove("checked");
  }
  updatePlaylistSelectionSummary();
});

document.getElementById("pl-artist-search").addEventListener("input", renderPlaylistArtistCheckboxes);

document.getElementById("btn-pl-select-visible").addEventListener("click", () => {
  getVisiblePlaylistArtists().forEach((a) => state.selectedPlaylistArtists.add(a.name));
  renderPlaylistArtistCheckboxes();
  refreshPlaylistPreview();
});

document.getElementById("btn-pl-clear").addEventListener("click", () => {
  state.selectedPlaylistArtists.clear();
  renderPlaylistArtistCheckboxes();
  document.getElementById("pl-preview-list").innerHTML = `<p class="muted">Selecione artistas para visualizar as faixas.</p>`;
  document.getElementById("pl-preview-total").textContent = "0 faixas";
});

document.getElementById("btn-pl-apply-genre").addEventListener("click", async () => {
  const genres = document.getElementById("pl-genre-input").value.trim();
  const origin_mode = document.getElementById("pl-origin-select").value;
  if (!genres) {
    showToast("Digite ao menos um gênero (ex: punk, pop punk, ska).", "warn");
    return;
  }
  try {
    const res = await apiFetch("/api/playlists/filter-genres", {
      method: "POST",
      body: JSON.stringify({ genres, origin_mode }),
    });
    state.selectedPlaylistArtists = new Set(res.artists || []);
    renderPlaylistArtistCheckboxes();
    await refreshPlaylistPreview();
    showToast(`${res.artists.length} artista(s) selecionados por gênero!`);
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("btn-copy-cola").addEventListener("click", () => {
  copyText(document.getElementById("pl-cola-text").value, "Cola de artistas copiada!");
});

async function refreshPlaylistPreview() {
  const artists = Array.from(state.selectedPlaylistArtists);
  const year_range = document.getElementById("pl-year-input").value.trim();
  const audio_format = document.getElementById("pl-format-select").value;
  const listEl = document.getElementById("pl-preview-list");

  if (!artists.length) {
    document.getElementById("pl-preview-total").textContent = "0 faixas";
    listEl.innerHTML = `<p class="muted">Selecione artistas para visualizar as faixas.</p>`;
    return;
  }

  listEl.innerHTML = `<p class="muted">Calculando faixas...</p>`;
  try {
    const res = await apiFetch("/api/playlists/preview", {
      method: "POST",
      body: JSON.stringify({ artists, year_range, audio_format }),
    });
    document.getElementById("pl-preview-total").textContent = `${res.total_tracks} faixa(s)`;
    if (!res.tracks.length) {
      listEl.innerHTML = `<p class="muted">Nenhuma faixa encontrada com esses filtros.</p>`;
      return;
    }
    listEl.innerHTML =
      res.tracks.map((t) => `<div>${escapeHtml(t)}</div>`).join("") +
      (res.truncated ? `<div class="muted">... e mais faixas (exibindo 500 primeiras)</div>` : "");
  } catch (err) {
    listEl.innerHTML = `<p class="danger-text">${escapeHtml(err.message)}</p>`;
  }
}

document.getElementById("btn-pl-preview").addEventListener("click", refreshPlaylistPreview);

document.getElementById("btn-pl-generate").addEventListener("click", async () => {
  const name = document.getElementById("pl-name-input").value.trim();
  const artists = Array.from(state.selectedPlaylistArtists);
  const year_range = document.getElementById("pl-year-input").value.trim();
  const audio_format = document.getElementById("pl-format-select").value;
  const save_local = document.getElementById("pl-save-local").checked;

  if (!name) {
    showToast("Informe um nome para a playlist.", "warn");
    return;
  }
  if (!artists.length) {
    showToast("Selecione ao menos um artista.", "warn");
    return;
  }

  const btn = document.getElementById("btn-pl-generate");
  btn.disabled = true;
  btn.textContent = "Gerando e enviando ao Drive...";
  try {
    const res = await apiFetch("/api/playlists/generate", {
      method: "POST",
      body: JSON.stringify({ name, artists, year_range, audio_format, save_local }),
    });
    showToast(`Playlist '${res.filename}' salva no Drive com ${res.total_tracks} faixas!`);
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Gerar e Salvar no Drive";
  }
});

// Paste Cola Modal (compartilhado entre Nova Playlist e Editar Existente)
function openColaModal(target) {
  state.colaModalTarget = target;
  document.getElementById("cola-paste-input").value = "";
  document.getElementById("cola-modal").classList.remove("hidden");
  setTimeout(() => document.getElementById("cola-paste-input").focus(), 40);
}

document.getElementById("btn-pl-paste-cola").addEventListener("click", () => openColaModal("new"));
document.getElementById("btn-pl-edit-paste-cola").addEventListener("click", () => {
  if (!state.existingMissingArtists.length) {
    showToast("Carregue uma playlist com artistas faltantes primeiro.", "warn");
    return;
  }
  openColaModal("edit");
});

["btn-close-cola-modal", "btn-cancel-cola-modal"].forEach((id) =>
  document.getElementById(id).addEventListener("click", () => {
    document.getElementById("cola-modal").classList.add("hidden");
  })
);
document.getElementById("btn-apply-cola-modal").addEventListener("click", async () => {
  const names = document.getElementById("cola-paste-input").value.trim();
  if (!names) return;
  try {
    const isEdit = state.colaModalTarget === "edit";
    const payload = isEdit
      ? { names, candidates: state.existingMissingArtists.map((a) => a.name) }
      : { names };
    const res = await apiFetch("/api/playlists/match-names", {
      method: "POST",
      body: JSON.stringify(payload),
    });

    document.getElementById("cola-modal").classList.add("hidden");

    if (isEdit) {
      res.selected.forEach((a) => state.selectedMissingToAdd.add(a));
      renderMissingArtistsCheckboxes();
      renderMissingAddTags();
      if (res.unmatched.length) {
        showToast(
          `${res.selected.length} faltante(s) marcados. Não encontrados entre faltantes: ${res.unmatched.join(", ")}`,
          "warn"
        );
      } else {
        showToast(`${res.selected.length} artista(s) faltantes marcados da lista colada!`);
      }
    } else {
      res.selected.forEach((a) => state.selectedPlaylistArtists.add(a));
      renderPlaylistArtistCheckboxes();
      await refreshPlaylistPreview();
      if (res.unmatched.length) {
        showToast(`${res.selected.length} encontrados. Não achados: ${res.unmatched.join(", ")}`, "warn");
      } else {
        showToast(`${res.selected.length} artista(s) adicionados da cola!`);
      }
    }
  } catch (err) {
    showToast(err.message, "error");
  }
});

// Marcar Recentes (Ultimo Download / Pastas Recentes) na aba Editar Existente
document.getElementById("btn-pl-edit-mark-recent").addEventListener("click", async () => {
  if (!state.existingMissingArtists.length) {
    showToast("Nenhum artista faltante disponível para marcar.", "warn");
    return;
  }

  const btn = document.getElementById("btn-pl-edit-mark-recent");
  btn.disabled = true;
  try {
    const recent = await apiFetch("/api/playlists/recent-artists");
    const recentArtists = recent.artists || [];
    if (!recentArtists.length) {
      showToast(
        "Nenhum download recente registrado ainda. Faça um download ou clique em 'Atualizar do Drive'.",
        "warn"
      );
      return;
    }

    const matchRes = await apiFetch("/api/playlists/match-names", {
      method: "POST",
      body: JSON.stringify({
        names: recentArtists.join(", "),
        candidates: state.existingMissingArtists.map((a) => a.name),
      }),
    });

    const newlyMarked = matchRes.selected || [];
    if (!newlyMarked.length) {
      showToast(
        `Todos os artistas de '${recent.source_label}' já estão nesta playlist!`,
        "warn"
      );
      return;
    }

    newlyMarked.forEach((a) => state.selectedMissingToAdd.add(a));
    renderMissingArtistsCheckboxes();
    renderMissingAddTags();
    showToast(`${newlyMarked.length} recente(s) marcados (${recent.source_label}): ${newlyMarked.slice(0, 4).join(", ")}${newlyMarked.length > 4 ? "..." : ""}`);
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    btn.disabled = false;
  }
});

// Edit / Complete Existing Playlist & Spotify-style Playlist Viewer
async function loadRemotePlaylistsList(forceRefresh = false) {
  const select = document.getElementById("pl-remote-select");
  const cardsEl = document.getElementById("pl-remote-cards");
  select.innerHTML = `<option value="">Carregando playlists do Drive...</option>`;
  cardsEl.innerHTML = `<p class="muted">Carregando playlists em <code>gdrive:Músicas/Playlists</code>...</p>`;

  try {
    const url = forceRefresh ? "/api/playlists/remote?refresh=true" : "/api/playlists/remote";
    const res = await apiFetch(url);
    state.remotePlaylists = res.playlists || [];
    if (!state.remotePlaylists.length) {
      select.innerHTML = `<option value="">Nenhuma playlist encontrada em Playlists/</option>`;
      cardsEl.innerHTML = `<p class="muted">Nenhuma playlist encontrada em <code>gdrive:Músicas/Playlists</code>.</p>`;
      return;
    }
    select.innerHTML =
      `<option value="">Selecione uma playlist (${state.remotePlaylists.length})...</option>` +
      state.remotePlaylists.map((p) => `<option value="${escapeHtml(p)}">${escapeHtml(p)}</option>`).join("");
    renderRemotePlaylistsCards();
  } catch (err) {
    select.innerHTML = `<option value="">Erro ao carregar playlists</option>`;
    cardsEl.innerHTML = `<p class="danger-text">Erro ao carregar playlists: ${escapeHtml(err.message)}</p>`;
    showToast(err.message, "error");
  }
}

function renderRemotePlaylistsCards() {
  const cardsEl = document.getElementById("pl-remote-cards");
  if (!state.remotePlaylists.length) {
    cardsEl.innerHTML = `<p class="muted">Nenhuma playlist encontrada.</p>`;
    return;
  }
  const activeFile = state.activePlaylist?.filename || "";
  cardsEl.innerHTML = state.remotePlaylists
    .map((filename) => {
      const display = filename.replace(/\.m3u8?$/i, "");
      const isActive = filename === activeFile;
      return `
        <button type="button" class="pl-remote-card ${isActive ? "active" : ""}" data-pl-file="${escapeHtml(filename)}">
          <div class="pl-remote-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>
          </div>
          <div class="pl-remote-card-text">
            <div class="pl-remote-card-name" title="${escapeHtml(display)}">${escapeHtml(display)}</div>
            <div class="pl-remote-card-file">${escapeHtml(filename)}</div>
          </div>
        </button>
      `;
    })
    .join("");
}

document.getElementById("pl-remote-cards").addEventListener("click", (e) => {
  const card = e.target.closest(".pl-remote-card");
  if (!card) return;
  const filename = card.dataset.plFile;
  if (!filename) return;
  if (state.activePlaylist?.dirty && state.activePlaylist.filename !== filename) {
    if (!confirm("Você tem alterações não salvas nesta playlist. Deseja abrir outra e descartar?")) {
      return;
    }
  }
  openExistingPlaylist(filename);
});

document.getElementById("btn-pl-reload-remote").addEventListener("click", async () => {
  await loadRemotePlaylistsList(true);
  if (state.activePlaylist && !state.activePlaylist.dirty) {
    await openExistingPlaylist(state.activePlaylist.filename, true);
  }
  showToast("Playlists recarregadas direto do Google Drive!");
});

async function openExistingPlaylist(filename, forceRefresh = false) {
  if (!filename) return;
  document.getElementById("pl-remote-select").value = filename;
  const viewer = document.getElementById("pl-spotify-viewer");
  viewer.classList.remove("hidden");
  document.getElementById("pl-hero-title").textContent = filename.replace(/\.m3u8?$/i, "");
  document.getElementById("pl-hero-meta").textContent = "Carregando faixas da playlist...";
  document.getElementById("pl-tracks-list").innerHTML = `<p class="muted" style="padding:18px;">Lendo playlist do Google Drive...</p>`;

  try {
    const qs = forceRefresh ? "?refresh=true" : "";
    const res = await apiFetch(`/api/playlists/remote/${encodeURIComponent(filename)}${qs}`);
    state.existingPlaylistFilename = res.filename;
    state.existingMissingArtists = res.missing_artists || [];
    state.selectedMissingToAdd.clear();

    state.activePlaylist = {
      filename: res.filename,
      displayName: res.display_name || res.filename.replace(/\.m3u8?$/i, ""),
      tracks: (res.tracks || []).map((t) => ({ ...t })),
      dirty: false,
    };

    document.getElementById("pl-tracks-filter").value = "";
    document.getElementById("pl-edit-title").textContent = res.filename;
    document.getElementById("pl-edit-stats").textContent =
      `${res.existing_track_count} faixas atuais · ${res.matched_artists.length} artista(s) do Drive incluídos`;
    document.getElementById("pl-edit-existing-cola").value = res.cola || "";
    document.getElementById("pl-missing-count").textContent = `${state.existingMissingArtists.length} faltantes`;

    renderRemotePlaylistsCards();
    renderSpotifyPlaylistViewer();
    renderMissingArtistsCheckboxes();
    renderMissingAddTags();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function computeMosaicCovers(tracks) {
  const seen = new Set();
  const covers = [];
  for (const t of tracks || []) {
    const artist = (t.artist || "").trim();
    const album = (t.album || "").trim();
    if (!artist) continue;
    const key = `${artist.toLowerCase()}|${album.toLowerCase()}`;
    if (seen.has(key)) continue;
    seen.add(key);
    covers.push({ artist, album });
    if (covers.length >= 4) break;
  }
  return covers;
}

function renderSpotifyPlaylistViewer() {
  const pl = state.activePlaylist;
  if (!pl) return;

  const uniqueArtists = new Set(pl.tracks.map((t) => t.artist).filter(Boolean));
  document.getElementById("pl-hero-title").textContent = pl.displayName;
  document.getElementById("pl-hero-meta").textContent =
    `${pl.tracks.length} faixa(s) · ${uniqueArtists.size} artista(s) · ${pl.filename}`;

  const dirtyBadge = document.getElementById("pl-dirty-badge");
  const saveBtn = document.getElementById("btn-pl-save-tracks");
  dirtyBadge.classList.toggle("hidden", !pl.dirty);
  saveBtn.classList.toggle("btn-save-dirty", pl.dirty);
  saveBtn.textContent = pl.dirty ? "Salvar Alterações no Drive" : "Salvar no Drive";

  // Mosaico 2x2 de capas dos álbuns presentes na playlist
  const mosaicEl = document.getElementById("pl-hero-mosaic");
  const covers = computeMosaicCovers(pl.tracks);
  if (!covers.length) {
    mosaicEl.classList.add("mosaic-single");
    mosaicEl.innerHTML = renderCoverHtml({ artist: pl.displayName, sizeClass: "cover-md" });
  } else if (covers.length === 1) {
    mosaicEl.classList.add("mosaic-single");
    mosaicEl.innerHTML = renderCoverHtml({
      artist: covers[0].artist,
      album: covers[0].album,
      sizeClass: "cover-md",
    });
  } else {
    mosaicEl.classList.remove("mosaic-single");
    const slots = [];
    for (let i = 0; i < 4; i++) {
      slots.push(covers[i % covers.length]);
    }
    mosaicEl.innerHTML = slots
      .map((c) => renderCoverHtml({ artist: c.artist, album: c.album, sizeClass: "cover-md" }))
      .join("");
  }

  renderSpotifyPlaylistTracks();
  syncTrackPlayButtons();
}

function renderSpotifyPlaylistTracks() {
  const pl = state.activePlaylist;
  const listEl = document.getElementById("pl-tracks-list");
  if (!pl) return;

  const q = document.getElementById("pl-tracks-filter").value.trim().toLowerCase();
  const indexed = pl.tracks
    .map((t, idx) => ({ track: t, index: idx }))
    .filter(({ track }) => {
      if (!q) return true;
      return (
        (track.title || "").toLowerCase().includes(q) ||
        (track.artist || "").toLowerCase().includes(q) ||
        (track.album || "").toLowerCase().includes(q) ||
        (track.filename || "").toLowerCase().includes(q)
      );
    });

  document.getElementById("pl-tracks-visible-count").textContent =
    indexed.length === pl.tracks.length
      ? `${pl.tracks.length} faixa(s)`
      : `${indexed.length} de ${pl.tracks.length} faixa(s)`;

  if (!indexed.length) {
    listEl.innerHTML = pl.tracks.length
      ? `<p class="muted" style="padding:18px;">Nenhuma faixa corresponde ao filtro.</p>`
      : `<p class="muted" style="padding:18px;">Esta playlist ainda não tem faixas. Clique em <strong>+ Adicionar música</strong> acima.</p>`;
    return;
  }

  const isPlayingNow = !mpAudio.paused && !mpAudio.ended;
  listEl.innerHTML = indexed
    .map(({ track, index }) => {
      const isCurrent = state.player.path === track.path;
      const showPause = isCurrent && isPlayingNow;
      return `
        <div class="pl-track-row ${isCurrent ? "playing" : ""}" data-track-path="${escapeHtml(track.path)}" data-pl-index="${index}">
          <div class="pl-track-num-cell">
            <span class="pl-track-num">${index + 1}</span>
            <button
              type="button"
              class="btn-play-track btn-pl-play-row ${showPause ? "is-playing" : ""}"
              data-pl-index="${index}"
              title="${showPause ? "Pausar" : "Tocar"}"
              aria-label="Tocar ${escapeHtml(track.title)}"
            >${showPause ? "❚❚" : "▶"}</button>
          </div>
          <div class="pl-track-title-cell">
            ${renderCoverHtml({ artist: track.artist || pl.displayName, album: track.album || "", sizeClass: "cover-xs" })}
            <div class="pl-track-text">
              <div class="pl-track-title" title="${escapeHtml(track.filename)}">${escapeHtml(track.title)}</div>
              <div class="pl-track-artist">${escapeHtml(track.artist || "Artista desconhecido")}</div>
            </div>
          </div>
          <div class="pl-track-album" title="${escapeHtml(track.album || "")}">${escapeHtml(track.album || "—")}</div>
          <div>
            <button type="button" class="btn-remove-pl-track" data-pl-index="${index}" title="Remover da playlist" aria-label="Remover faixa">&times;</button>
          </div>
        </div>
      `;
    })
    .join("");
}

document.getElementById("pl-tracks-filter").addEventListener("input", renderSpotifyPlaylistTracks);

document.getElementById("btn-pl-play-all").addEventListener("click", () => {
  const pl = state.activePlaylist;
  if (!pl || !pl.tracks.length) {
    showToast("Esta playlist não possui faixas para tocar.", "warn");
    return;
  }
  const queueItems = pl.tracks.map((t) => ({
    path: t.path,
    title: t.title,
    artist: t.artist,
    album: t.album,
  }));
  playFromQueue(queueItems, 0, pl.displayName);
});

document.getElementById("btn-pl-shuffle-all").addEventListener("click", () => {
  const pl = state.activePlaylist;
  if (!pl || !pl.tracks.length) {
    showToast("Esta playlist não possui faixas para tocar.", "warn");
    return;
  }
  const queueItems = pl.tracks.map((t) => ({
    path: t.path,
    title: t.title,
    artist: t.artist,
    album: t.album,
  }));
  playFromQueue(queueItems, 0, pl.displayName, { forceShuffle: true });
  showToast(`Tocando '${pl.displayName}' em modo aleatório!`);
});

document.getElementById("pl-tracks-list").addEventListener("click", (e) => {
  const pl = state.activePlaylist;
  if (!pl) return;

  const removeBtn = e.target.closest(".btn-remove-pl-track");
  if (removeBtn) {
    const idx = parseInt(removeBtn.dataset.plIndex, 10);
    if (Number.isInteger(idx) && idx >= 0 && idx < pl.tracks.length) {
      const removed = pl.tracks.splice(idx, 1)[0];
      pl.dirty = true;
      renderSpotifyPlaylistViewer();
      refreshAddTrackSearchState();
      showToast(`'${removed.title}' removida (clique em Salvar no Drive para confirmar).`, "warn");
    }
    return;
  }

  const playBtn = e.target.closest(".btn-pl-play-row");
  if (playBtn) {
    const idx = parseInt(playBtn.dataset.plIndex, 10);
    if (Number.isInteger(idx) && idx >= 0 && idx < pl.tracks.length) {
      const queueItems = pl.tracks.map((t) => ({
        path: t.path,
        title: t.title,
        artist: t.artist,
        album: t.album,
      }));
      playFromQueue(queueItems, idx, pl.displayName);
    }
  }
});

// Quick-add track search panel (+ Adicionar música)
let plTrackSearchTimer = null;
let lastAddSearchItems = [];

document.getElementById("btn-pl-toggle-add-track").addEventListener("click", () => {
  const panel = document.getElementById("pl-add-track-panel");
  panel.classList.toggle("hidden");
  if (!panel.classList.contains("hidden")) {
    const input = document.getElementById("pl-add-track-search");
    input.focus();
    runPlaylistTrackSearch(input.value.trim());
  }
});

document.getElementById("btn-pl-close-add-track").addEventListener("click", () => {
  document.getElementById("pl-add-track-panel").classList.add("hidden");
});

document.getElementById("pl-add-track-search").addEventListener("input", (e) => {
  const q = e.target.value.trim();
  clearTimeout(plTrackSearchTimer);
  plTrackSearchTimer = setTimeout(() => runPlaylistTrackSearch(q), 160);
});

async function runPlaylistTrackSearch(q) {
  const resultsEl = document.getElementById("pl-add-track-results");
  resultsEl.innerHTML = `<p class="muted" style="padding:8px; font-size:12.5px;">Buscando faixas no catálogo...</p>`;
  try {
    const res = await apiFetch(`/api/catalog/tracks/search?q=${encodeURIComponent(q)}&limit=40`);
    lastAddSearchItems = res.items || [];
    renderAddTrackSearchResults(res.total || 0);
  } catch (err) {
    resultsEl.innerHTML = `<p class="danger-text" style="padding:8px;">Erro na busca: ${escapeHtml(err.message)}</p>`;
  }
}

function refreshAddTrackSearchState() {
  const panel = document.getElementById("pl-add-track-panel");
  if (!panel.classList.contains("hidden") && lastAddSearchItems.length) {
    renderAddTrackSearchResults(lastAddSearchItems.length);
  }
}

function renderAddTrackSearchResults(totalCount) {
  const resultsEl = document.getElementById("pl-add-track-results");
  if (!lastAddSearchItems.length) {
    resultsEl.innerHTML = `<p class="muted" style="padding:8px; font-size:12.5px;">Nenhuma música encontrada no catálogo local.</p>`;
    return;
  }

  const existingKeys = new Set(
    (state.activePlaylist?.tracks || []).map((t) => (t.path || "").toLowerCase())
  );

  resultsEl.innerHTML =
    lastAddSearchItems
      .map((item, idx) => {
        const alreadyIn = existingKeys.has((item.path || "").toLowerCase());
        return `
          <div class="pl-search-row">
            <div class="pl-search-left">
              ${renderCoverHtml({ artist: item.artist, album: item.album, sizeClass: "cover-xs" })}
              <div class="pl-track-text">
                <div class="pl-track-title" title="${escapeHtml(item.filename)}">${escapeHtml(item.title)}</div>
                <div class="pl-track-artist">${escapeHtml(item.artist)}${item.album ? ` · ${escapeHtml(item.album)}` : ""}</div>
              </div>
            </div>
            <button
              type="button"
              class="btn ${alreadyIn ? "btn-ghost" : "btn-primary"} btn-xs btn-add-track-one"
              data-search-idx="${idx}"
              ${alreadyIn ? "disabled" : ""}
            >${alreadyIn ? "Adicionada" : "+ Adicionar"}</button>
          </div>
        `;
      })
      .join("") +
    (totalCount > lastAddSearchItems.length
      ? `<p class="muted" style="padding:6px 10px; font-size:11.5px;">Exibindo ${lastAddSearchItems.length} de ${totalCount} resultado(s). Refine a busca para encontrar mais rápido.</p>`
      : "");
}

document.getElementById("pl-add-track-results").addEventListener("click", (e) => {
  const btn = e.target.closest(".btn-add-track-one");
  if (!btn || btn.disabled) return;
  const pl = state.activePlaylist;
  if (!pl) return;
  const idx = parseInt(btn.dataset.searchIdx, 10);
  const item = lastAddSearchItems[idx];
  if (!item) return;

  const exists = pl.tracks.some((t) => (t.path || "").toLowerCase() === (item.path || "").toLowerCase());
  if (exists) {
    showToast("Essa música já está na playlist.", "warn");
    return;
  }

  pl.tracks.push({ ...item });
  pl.dirty = true;
  renderSpotifyPlaylistViewer();
  refreshAddTrackSearchState();
  showToast(`'${item.title}' adicionada à playlist!`);
});

// Save modified playlist tracks directly to gdrive:Músicas/Playlists/
document.getElementById("btn-pl-save-tracks").addEventListener("click", async () => {
  const pl = state.activePlaylist;
  if (!pl) return;
  const btn = document.getElementById("btn-pl-save-tracks");
  btn.disabled = true;
  btn.textContent = "Salvando no Drive...";
  try {
    const res = await apiFetch(
      `/api/playlists/remote/${encodeURIComponent(pl.filename)}/tracks`,
      {
        method: "PUT",
        body: JSON.stringify({
          tracks: pl.tracks.map((t) => t.path),
          convert_to_m3u8: true,
          save_local: document.getElementById("pl-tracks-save-local").checked,
        }),
      }
    );
    pl.filename = res.filename;
    pl.tracks = (res.tracks || []).map((t) => ({ ...t }));
    pl.dirty = false;
    state.existingPlaylistFilename = res.filename;
    document.getElementById("pl-edit-existing-cola").value = res.cola || "";
    renderRemotePlaylistsCards();
    renderSpotifyPlaylistViewer();
    loadHomePlaylists();
    showToast(`Playlist '${res.filename}' salva no Google Drive com ${res.total_tracks} faixa(s)!`);
  } catch (err) {
    showToast(err.message, "error");
    renderSpotifyPlaylistViewer();
  } finally {
    btn.disabled = false;
  }
});

// Toggle painel "Completar por Artistas Faltantes"
document.getElementById("btn-pl-toggle-missing-panel").addEventListener("click", () => {
  document.getElementById("pl-edit-workspace").classList.toggle("hidden");
});

function renderMissingArtistsCheckboxes() {
  const grid = document.getElementById("pl-missing-checkboxes");
  const q = document.getElementById("pl-missing-search").value.trim().toLowerCase();
  const filtered = state.existingMissingArtists.filter(
    (a) =>
      !q ||
      a.name.toLowerCase().includes(q) ||
      (a.genres || []).some((g) => g.toLowerCase().includes(q))
  );

  if (!filtered.length) {
    grid.innerHTML = `<p class="muted">Nenhum artista faltante encontrado.</p>`;
    return;
  }
  grid.innerHTML = filtered
    .map((a) => {
      const checked = state.selectedMissingToAdd.has(a.name);
      return `
        <label class="chk-item ${checked ? "checked" : ""}">
          <input type="checkbox" value="${escapeHtml(a.name)}" ${checked ? "checked" : ""} />
          <span title="${escapeHtml(a.name)}">${escapeHtml(a.name)}</span>
          <small>${a.track_count}</small>
        </label>
      `;
    })
    .join("");
}

function renderMissingAddTags() {
  const list = Array.from(state.selectedMissingToAdd).sort();
  document.getElementById("pl-add-count").textContent = list.length;
  document.getElementById("pl-add-tags").innerHTML = list.length
    ? list.map((a) => `<span class="badge badge-accent">${escapeHtml(a)}</span>`).join("")
    : `<span class="muted">Nenhum artista faltante marcado ainda.</span>`;
}

document.getElementById("pl-missing-search").addEventListener("input", renderMissingArtistsCheckboxes);
document.getElementById("pl-missing-checkboxes").addEventListener("change", (e) => {
  if (e.target.type !== "checkbox") return;
  if (e.target.checked) {
    state.selectedMissingToAdd.add(e.target.value);
    e.target.closest(".chk-item").classList.add("checked");
  } else {
    state.selectedMissingToAdd.delete(e.target.value);
    e.target.closest(".chk-item").classList.remove("checked");
  }
  renderMissingAddTags();
});

document.getElementById("btn-copy-existing-cola").addEventListener("click", () => {
  copyText(document.getElementById("pl-edit-existing-cola").value, "Cola copiada!");
});

document.getElementById("btn-pl-complete-save").addEventListener("click", async () => {
  if (!state.existingPlaylistFilename) return;
  const add_artists = Array.from(state.selectedMissingToAdd);
  if (!add_artists.length) {
    showToast("Marque ao menos um artista faltante para adicionar.", "warn");
    return;
  }
  const btn = document.getElementById("btn-pl-complete-save");
  btn.disabled = true;
  btn.textContent = "Atualizando no Drive...";
  try {
    const res = await apiFetch(
      `/api/playlists/remote/${encodeURIComponent(state.existingPlaylistFilename)}/complete`,
      {
        method: "POST",
        body: JSON.stringify({
          add_artists,
          convert_to_m3u8: true,
          save_local: document.getElementById("pl-edit-save-local").checked,
        }),
      }
    );
    showToast(`'${res.filename}' atualizada (+${res.added_tracks} faixas, total ${res.total_tracks})!`);
    // Recarrega detalhes da playlist atualizada
    await openExistingPlaylist(res.filename);
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Adicionar Artistas e Salvar no Drive";
  }
});

// --- Tab 3: Downloads ---

document.getElementById("btn-start-download").addEventListener("click", async () => {
  const query = document.getElementById("dl-query-input").value.trim();
  const mode = document.getElementById("dl-mode-select").value;
  const engine = document.getElementById("dl-engine-select").value;
  if (!query) {
    showToast("Cole um link ou digite o nome da música/álbum.", "warn");
    return;
  }

  const btn = document.getElementById("btn-start-download");
  const consoleEl = document.getElementById("dl-console");
  const badge = document.getElementById("dl-status-badge");

  btn.disabled = true;
  badge.className = "badge badge-cyan";
  badge.textContent = "Baixando...";
  consoleEl.textContent = `Iniciando tarefa para: ${query}\n`;

  try {
    const { job_id } = await apiFetch("/api/downloads", {
      method: "POST",
      body: JSON.stringify({ query, mode, engine }),
    });
    pollJob(job_id, {
      onLog: (lines) => {
        consoleEl.textContent += lines.join("\n") + "\n";
        consoleEl.scrollTop = consoleEl.scrollHeight;
      },
      onDone: (res) => {
        btn.disabled = false;
        badge.className = "badge badge-accent";
        badge.textContent = `Concluído (${res.count} faixas)`;
        showToast(`${res.count} faixa(s) enviadas para o Google Drive!`);
      },
      onError: (errMsg) => {
        btn.disabled = false;
        badge.className = "badge badge-danger";
        badge.textContent = "Erro";
        if (errMsg && !consoleEl.textContent.includes(errMsg)) {
          consoleEl.textContent += `[ERRO] ${errMsg}\n`;
          consoleEl.scrollTop = consoleEl.scrollHeight;
        }
        showToast(errMsg, "error");
      },
    });
  } catch (err) {
    btn.disabled = false;
    badge.className = "badge badge-danger";
    badge.textContent = "Erro";
    consoleEl.textContent += `[ERRO] ${err.message}\n`;
    showToast(err.message, "error");
  }
});

// --- Tab 4: Maintenance & Audit ---

document.getElementById("btn-scan-duplicates").addEventListener("click", async () => {
  const btn = document.getElementById("btn-scan-duplicates");
  const panel = document.getElementById("dup-job-panel");
  const logEl = document.getElementById("dup-job-log");
  const listEl = document.getElementById("duplicates-list");

  btn.disabled = true;
  panel.classList.remove("hidden");
  logEl.textContent = "Escaneando pastas duplicadas na raiz do Drive...\n";
  listEl.innerHTML = "";

  try {
    const { job_id } = await apiFetch("/api/maintenance/duplicates/scan", { method: "POST" });
    pollJob(job_id, {
      onLog: (lines) => {
        logEl.textContent += lines.join("\n") + "\n";
        logEl.scrollTop = logEl.scrollHeight;
      },
      onDone: (res) => {
        btn.disabled = false;
        const groups = res.groups || [];
        if (!groups.length) {
          listEl.innerHTML = `<div class="empty-state"><p>Nenhuma pasta de artista duplicada encontrada na raiz!</p></div>`;
          showToast("Nenhuma pasta duplicada encontrada!");
          return;
        }
        renderDuplicateGroups(groups);
        showToast(`${groups.length} grupo(s) de pastas duplicadas encontrados.`);
      },
      onError: (errMsg) => {
        btn.disabled = false;
        showToast(errMsg, "error");
      },
    });
  } catch (err) {
    btn.disabled = false;
    showToast(err.message, "error");
  }
});

function renderDuplicateGroups(groups) {
  const listEl = document.getElementById("duplicates-list");
  listEl.innerHTML = groups
    .map((g, gi) => {
      const optsHtml = g.options
        .map(
          (opt) => `
          <label class="dup-option ${opt.suggested ? "selected" : ""}">
            <input type="radio" name="dup-group-${gi}" value="${escapeHtml(opt.name)}" ${opt.suggested ? "checked" : ""} />
            <div>
              <strong>${escapeHtml(opt.name)}</strong>
              <div class="muted" style="font-size:12px;">${opt.count} arquivo(s) ${opt.suggested ? "· <span style='color:#6ee7b7'>Sugerido</span>" : ""}</div>
            </div>
          </label>
        `
        )
        .join("");

      const allNames = JSON.stringify(g.options.map((o) => o.name));
      return `
        <div class="dup-card" data-group-idx="${gi}" data-all-names='${escapeHtml(allNames)}'>
          <div class="row-between">
            <strong>Grupo: <code>${escapeHtml(g.key)}</code></strong>
            <span class="badge badge-warn">${g.options.length} pastas</span>
          </div>
          <div class="dup-options">${optsHtml}</div>
          <button class="btn btn-primary btn-sm btn-merge-group">Mesclar na pasta selecionada</button>
        </div>
      `;
    })
    .join("");
}

document.getElementById("duplicates-list").addEventListener("change", (e) => {
  if (e.target.type !== "radio") return;
  const card = e.target.closest(".dup-card");
  card.querySelectorAll(".dup-option").forEach((el) => el.classList.remove("selected"));
  e.target.closest(".dup-option").classList.add("selected");
});

document.getElementById("duplicates-list").addEventListener("click", async (e) => {
  const btn = e.target.closest(".btn-merge-group");
  if (!btn) return;
  const card = btn.closest(".dup-card");
  const selectedRadio = card.querySelector('input[type="radio"]:checked');
  if (!selectedRadio) return;

  const destination = selectedRadio.value;
  const allNames = JSON.parse(card.dataset.allNames);
  const origins = allNames.filter((n) => n !== destination);

  const panel = document.getElementById("dup-job-panel");
  const logEl = document.getElementById("dup-job-log");
  panel.classList.remove("hidden");
  btn.disabled = true;
  btn.textContent = "Mesclando...";

  try {
    const { job_id } = await apiFetch("/api/maintenance/duplicates/merge", {
      method: "POST",
      body: JSON.stringify({ origins, destination }),
    });
    pollJob(job_id, {
      onLog: (lines) => {
        logEl.textContent += lines.join("\n") + "\n";
        logEl.scrollTop = logEl.scrollHeight;
      },
      onDone: () => {
        card.innerHTML = `<div class="badge badge-accent">Unificado em '${escapeHtml(destination)}'</div>`;
        showToast(`Pastas unificadas em '${destination}'!`);
      },
      onError: (errMsg) => {
        btn.disabled = false;
        btn.textContent = "Mesclar na pasta selecionada";
        showToast(errMsg, "error");
      },
    });
  } catch (err) {
    btn.disabled = false;
    btn.textContent = "Mesclar na pasta selecionada";
    showToast(err.message, "error");
  }
});

// Audit Table
document.getElementById("btn-run-audit").addEventListener("click", async () => {
  const artist_filter = document.getElementById("audit-artist-input").value.trim();
  const inspect_tags = document.getElementById("audit-inspect-tags").checked;
  const btn = document.getElementById("btn-run-audit");
  const panel = document.getElementById("audit-job-panel");
  const logEl = document.getElementById("audit-job-log");

  btn.disabled = true;
  panel.classList.remove("hidden");
  logEl.textContent = "Executando auditoria de qualidade e clipes...\n";

  try {
    const { job_id } = await apiFetch("/api/maintenance/audit/run", {
      method: "POST",
      body: JSON.stringify({ artist_filter, inspect_tags }),
    });
    pollJob(job_id, {
      onLog: (lines) => {
        logEl.textContent += lines.join("\n") + "\n";
        logEl.scrollTop = logEl.scrollHeight;
      },
      onDone: (res) => {
        btn.disabled = false;
        state.auditItems = res.items || [];
        document.getElementById("aud-cnt-all").textContent = res.summary.total_issues;
        document.getElementById("aud-cnt-clip").textContent = res.summary.clip_live;
        document.getElementById("aud-cnt-low").textContent = res.summary.low_bitrate;
        document.getElementById("aud-cnt-long").textContent = res.summary.long_duration;
        document.getElementById("audit-results-area").classList.remove("hidden");
        renderAuditTable();
        showToast(`Auditoria finalizada: ${res.summary.total_issues} alerta(s) em ${res.total_analyzed} faixas.`);
      },
      onError: (errMsg) => {
        btn.disabled = false;
        showToast(errMsg, "error");
      },
    });
  } catch (err) {
    btn.disabled = false;
    showToast(err.message, "error");
  }
});

document.getElementById("audit-category-pills").addEventListener("click", (e) => {
  const pill = e.target.closest(".pill");
  if (!pill) return;
  document.querySelectorAll("#audit-category-pills .pill").forEach((p) => p.classList.remove("active"));
  pill.classList.add("active");
  state.auditCategory = pill.dataset.auditCat;
  renderAuditTable();
});

document.getElementById("audit-table-search").addEventListener("input", renderAuditTable);

function renderAuditTable() {
  const tbody = document.getElementById("audit-table-body");
  const q = document.getElementById("audit-table-search").value.trim().toLowerCase();
  const filtered = state.auditItems.filter((it) => {
    if (state.auditCategory !== "all" && !(it.categories || []).includes(state.auditCategory)) {
      return false;
    }
    if (!q) return true;
    return (
      it.path.toLowerCase().includes(q) ||
      (it.reason || "").toLowerCase().includes(q)
    );
  });

  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted" style="text-align:center; padding: 24px;">Nenhum alerta neste filtro.</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map((it) => {
      const catBadge = it.categories.includes("clip_live")
        ? "badge-danger"
        : it.categories.includes("low_bitrate")
        ? "badge-warn"
        : "badge-cyan";
      return `
        <tr>
          <td><strong>${escapeHtml(it.artist || "—")}</strong></td>
          <td>
            <div>${escapeHtml(it.filename)}</div>
            <div class="muted mono-small">${escapeHtml(it.album)}</div>
          </td>
          <td style="font-variant-numeric: tabular-nums;">${it.size_mb.toFixed(2)} MB</td>
          <td><span class="badge ${catBadge}">${escapeHtml(it.reason)}</span></td>
          <td class="col-action">
            <button class="btn btn-secondary btn-xs btn-audit-replace" data-path="${escapeHtml(it.path)}">Substituir</button>
          </td>
        </tr>
      `;
    })
    .join("");
}

document.getElementById("audit-table-body").addEventListener("click", (e) => {
  const btn = e.target.closest(".btn-audit-replace");
  if (btn) openReplaceModal(btn.dataset.path);
});

// --- Replace Track Modal ---

function openReplaceModal(relPath) {
  state.replaceTargetPath = relPath;
  document.getElementById("replace-track-path").textContent = relPath;
  document.querySelector('input[name="replace-source"][value="auto"]').checked = true;
  document.getElementById("replace-spotify-url").value = "";
  document.getElementById("replace-youtube-url").value = "";
  document.getElementById("replace-youtube-spotify-url").value = "";
  document.getElementById("replace-job-panel").classList.add("hidden");
  document.getElementById("replace-job-log").textContent = "";
  document.getElementById("btn-confirm-replace").disabled = false;
  updateReplaceSourceFields();
  document.getElementById("replace-modal").classList.remove("hidden");
}

function updateReplaceSourceFields() {
  const val = document.querySelector('input[name="replace-source"]:checked').value;
  document.getElementById("replace-spotify-field").classList.toggle("hidden", val !== "spotify");
  document.getElementById("replace-youtube-field").classList.toggle("hidden", val !== "youtube");
}

document.querySelectorAll('input[name="replace-source"]').forEach((r) =>
  r.addEventListener("change", updateReplaceSourceFields)
);

["btn-close-replace-modal", "btn-cancel-replace"].forEach((id) =>
  document.getElementById(id).addEventListener("click", () => {
    document.getElementById("replace-modal").classList.add("hidden");
  })
);

document.getElementById("btn-confirm-replace").addEventListener("click", async () => {
  if (!state.replaceTargetPath) return;
  const source_mode = document.querySelector('input[name="replace-source"]:checked').value;
  const spotify_url =
    source_mode === "spotify"
      ? document.getElementById("replace-spotify-url").value.trim()
      : document.getElementById("replace-youtube-spotify-url").value.trim();
  const youtube_url = document.getElementById("replace-youtube-url").value.trim();

  const btn = document.getElementById("btn-confirm-replace");
  const panel = document.getElementById("replace-job-panel");
  const logEl = document.getElementById("replace-job-log");
  const titleEl = document.getElementById("replace-job-title");

  btn.disabled = true;
  panel.classList.remove("hidden");
  titleEl.textContent = "Substituindo faixa...";
  logEl.textContent = "";

  try {
    const { job_id } = await apiFetch("/api/catalog/replace", {
      method: "POST",
      body: JSON.stringify({
        rel_path: state.replaceTargetPath,
        source_mode,
        spotify_url,
        youtube_url,
      }),
    });
    pollJob(job_id, {
      onLog: (lines) => {
        logEl.textContent += lines.join("\n") + "\n";
        logEl.scrollTop = logEl.scrollHeight;
      },
      onDone: () => {
        titleEl.textContent = "Substituição concluída!";
        showToast("Faixa substituída no Google Drive com sucesso!");
        btn.disabled = false;
      },
      onError: (errMsg) => {
        titleEl.textContent = "Erro na substituição";
        showToast(errMsg, "error");
        btn.disabled = false;
      },
    });
  } catch (err) {
    showToast(err.message, "error");
    btn.disabled = false;
  }
});

// --- Persistent Mini Player (Always Visible + Last Track Memory + Seek + Queue) ---

const mpEl = document.getElementById("mini-player");
const mpAudio = document.getElementById("mini-player-audio");
const mpPlayBtn = document.getElementById("mp-play-pause");
const mpPlayIcon = document.getElementById("mp-play-icon");
const mpShuffleBtn = document.getElementById("mp-shuffle-btn");
const mpRepeatBtn = document.getElementById("mp-repeat-btn");
const mpRepeatOneBadge = document.getElementById("mp-repeat-one-badge");
const mpFavBtn = document.getElementById("mp-fav-btn");
const mpPrevBtn = document.getElementById("mp-prev-btn");
const mpNextBtn = document.getElementById("mp-next-btn");

function fisherYatesShuffle(items) {
  const arr = [...items];
  for (let i = arr.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [arr[i], arr[j]] = [arr[j], arr[i]];
  }
  return arr;
}

function buildShuffledQueue(items, pinnedFirstPath = null, avoidFirstPath = null) {
  if (!items || items.length <= 1) return [...(items || [])];
  if (pinnedFirstPath) {
    const pinnedIdx = items.findIndex((t) => t.path === pinnedFirstPath);
    if (pinnedIdx >= 0) {
      const pinned = items[pinnedIdx];
      const rest = items.filter((_, i) => i !== pinnedIdx);
      return [pinned, ...fisherYatesShuffle(rest)];
    }
  }
  const shuffled = fisherYatesShuffle(items);
  if (avoidFirstPath && shuffled.length > 1 && shuffled[0].path === avoidFirstPath) {
    const swapIdx = 1 + Math.floor(Math.random() * (shuffled.length - 1));
    [shuffled[0], shuffled[swapIdx]] = [shuffled[swapIdx], shuffled[0]];
  }
  return shuffled;
}

function updateShuffleRepeatUi() {
  if (mpShuffleBtn) {
    mpShuffleBtn.classList.toggle("active", state.player.shuffle);
    mpShuffleBtn.setAttribute("aria-pressed", state.player.shuffle ? "true" : "false");
    mpShuffleBtn.title = state.player.shuffle ? "Aleatório: ativado" : "Aleatório: desativado";
  }
  if (mpRepeatBtn) {
    const mode = state.player.repeatMode;
    mpRepeatBtn.classList.toggle("active", mode !== "off");
    mpRepeatBtn.setAttribute("aria-pressed", mode !== "off" ? "true" : "false");
    if (mpRepeatOneBadge) {
      mpRepeatOneBadge.classList.toggle("hidden", mode !== "one");
    }
    mpRepeatBtn.title =
      mode === "one"
        ? "Repetir: faixa atual (1)"
        : mode === "all"
        ? "Repetir: fila / playlist"
        : "Repetir: desativado";
  }
}

function setShuffleState(enabled, { rebuildQueue = true } = {}) {
  state.player.shuffle = Boolean(enabled);
  try {
    localStorage.setItem(STORAGE_KEY_PLAYER_SHUFFLE, state.player.shuffle ? "1" : "0");
  } catch {
    // ignore
  }
  if (rebuildQueue && state.player.originalQueue.length > 1) {
    const curPath = state.player.path;
    if (state.player.shuffle) {
      state.player.queue = buildShuffledQueue(state.player.originalQueue, curPath);
      state.player.queueIndex = curPath
        ? Math.max(0, state.player.queue.findIndex((t) => t.path === curPath))
        : 0;
    } else {
      state.player.queue = [...state.player.originalQueue];
      state.player.queueIndex = curPath
        ? Math.max(0, state.player.queue.findIndex((t) => t.path === curPath))
        : 0;
    }
    state.player.prefetchedPath = null;
    prefetchNextInQueue();
  }
  updateShuffleRepeatUi();
  updateQueueNavButtons();
}

function cycleRepeatMode() {
  const order = ["off", "all", "one"];
  const next = order[(order.indexOf(state.player.repeatMode) + 1) % order.length];
  state.player.repeatMode = next;
  try {
    localStorage.setItem(STORAGE_KEY_PLAYER_REPEAT, next);
  } catch {
    // ignore
  }
  updateShuffleRepeatUi();
  updateQueueNavButtons();
}

mpShuffleBtn.addEventListener("click", () => {
  setShuffleState(!state.player.shuffle, { rebuildQueue: true });
});

mpRepeatBtn.addEventListener("click", cycleRepeatMode);

mpFavBtn.addEventListener("click", () => {
  if (!state.player.path) return;
  toggleFavoriteTrack({
    path: state.player.path,
    title: state.player.title,
    artist: state.player.artist,
    album: state.player.album,
  });
});
const mpSeek = document.getElementById("mp-seek");
const mpCurTime = document.getElementById("mp-current-time");
const mpDuration = document.getElementById("mp-duration");
const mpVolume = document.getElementById("mp-volume");
const mpMuteBtn = document.getElementById("mp-mute-btn");

function saveLastTrackState(overrideTime = null) {
  if (!state.player.path) return;
  const dur = getEffectiveDuration() || 0;
  const cur =
    overrideTime !== null
      ? overrideTime
      : mpAudio.src
      ? mpAudio.currentTime || 0
      : state.player.savedCurrentTime || 0;
  const payload = {
    path: state.player.path,
    title: state.player.title,
    artist: state.player.artist,
    album: state.player.album,
    coverUrl: buildCoverUrl(state.player.artist, state.player.album),
    currentTime: Number.isFinite(cur) && cur >= 0 ? cur : 0,
    duration: Number.isFinite(dur) && dur > 0 ? dur : 0,
  };
  try {
    localStorage.setItem(STORAGE_KEY_LAST_TRACK, JSON.stringify(payload));
    state.player.lastSavedAt = Date.now();
  } catch {
    // ignore storage errors
  }
}

function restoreLastTrackState() {
  let saved = null;
  try {
    const raw = localStorage.getItem(STORAGE_KEY_LAST_TRACK);
    if (raw) saved = JSON.parse(raw);
  } catch {
    saved = null;
  }

  if (!saved || !saved.path) {
    mpEl.classList.add("is-idle");
    mpPlayBtn.disabled = true;
    mpSeek.disabled = true;
    document.getElementById("mp-title").textContent = "Nenhuma faixa selecionada";
    document.getElementById("mp-artist").textContent = "Escolha uma música para ouvir";
    mpCurTime.textContent = "0:00";
    mpDuration.textContent = "--:--";
    mpSeek.value = "0";
    mpSeek.max = "100";
    syncTrackPlayButtons();
    return;
  }

  const dur = Number.isFinite(Number(saved.duration)) && Number(saved.duration) > 0 ? Number(saved.duration) : null;
  const savedTime =
    Number.isFinite(Number(saved.currentTime)) && Number(saved.currentTime) > 0
      ? Number(saved.currentTime)
      : 0;
  const clampedSaved = dur ? Math.min(savedTime, dur) : savedTime;

  state.player.path = saved.path;
  state.player.title = saved.title || formatTrackDisplayTitle(saved.path.split("/").pop());
  state.player.artist = saved.artist || saved.path.split("/")[0] || "Desconhecido";
  state.player.album = saved.album || "";
  state.player.estimatedDuration = dur;
  state.player.savedCurrentTime = clampedSaved;
  state.player.needsInitialLoad = true;
  state.player.originalQueue = [
    {
      path: state.player.path,
      title: state.player.title,
      artist: state.player.artist,
      album: state.player.album,
      duration: dur,
    },
  ];
  state.player.queue = [...state.player.originalQueue];
  state.player.queueIndex = 0;
  state.player.queueLabel = "";

  mpEl.classList.remove("is-idle");
  mpPlayBtn.disabled = false;
  mpSeek.disabled = false;

  document.getElementById("mp-title").textContent = state.player.title;
  document.getElementById("mp-artist").textContent = state.player.album
    ? `${state.player.artist} · ${state.player.album}`
    : state.player.artist;
  updateMiniPlayerCover(state.player.artist, state.player.album);

  mpSeek.max = String(dur || 100);
  mpSeek.value = String(clampedSaved);
  mpCurTime.textContent = formatDuration(clampedSaved);
  mpDuration.textContent = dur ? formatDuration(dur) : "--:--";
  syncTrackPlayButtons();
}

function initMiniPlayerVolume() {
  let vol = 0.85;
  try {
    const saved = parseFloat(localStorage.getItem(STORAGE_KEY_PLAYER_VOLUME));
    if (Number.isFinite(saved) && saved >= 0 && saved <= 1) {
      vol = saved;
    }
  } catch {
    // ignore
  }
  state.player.lastVolume = vol > 0 ? vol : 0.85;
  mpAudio.volume = vol;
  mpVolume.value = String(vol);
}

function getEffectiveDuration() {
  if (Number.isFinite(mpAudio.duration) && mpAudio.duration > 0) {
    return mpAudio.duration;
  }
  if (Number.isFinite(state.player.estimatedDuration) && state.player.estimatedDuration > 0) {
    return state.player.estimatedDuration;
  }
  return null;
}

function updateQueueNavButtons() {
  const hasQueue = state.player.queue.length > 1 && state.player.queueIndex >= 0;
  const canWrap = state.player.repeatMode === "all" && hasQueue;
  mpPrevBtn.disabled = !hasQueue || (!canWrap && state.player.queueIndex <= 0);
  mpNextBtn.disabled = !hasQueue || (!canWrap && state.player.queueIndex >= state.player.queue.length - 1);
}

function syncTrackPlayButtons() {
  const isPlaying = !mpAudio.paused && !mpAudio.ended && Boolean(state.player.path);
  mpPlayBtn.disabled = !state.player.path;
  mpSeek.disabled = !state.player.path;
  mpPlayBtn.classList.toggle("loading", state.player.isLoading);
  mpPlayIcon.textContent = state.player.isLoading ? "…" : isPlaying ? "❚❚" : "▶";
  updateQueueNavButtons();
  syncFavoriteButtons();

  document.querySelectorAll("[data-track-path]").forEach((row) => {
    const isCurrent = row.dataset.trackPath === state.player.path;
    row.classList.toggle("playing", isCurrent);
    const btn = row.querySelector(".btn-play-track");
    if (btn) {
      const active = isCurrent && isPlaying;
      btn.classList.toggle("is-playing", active);
      btn.textContent = isCurrent && state.player.isLoading ? "…" : active ? "❚❚" : "▶";
      btn.title = active ? "Pausar prévia" : "Tocar prévia";
    }
  });
}

function updateMiniPlayerCover(artist, album) {
  const coverBox = document.getElementById("mp-cover");
  const initialsEl = document.getElementById("mp-cover-initials");
  const imgEl = document.getElementById("mp-cover-img");

  const label = album && !album.toLowerCase().includes("faixas soltas") ? album : artist;
  const [c1, c2] = getCoverPalette(`${artist}|${album}`);
  coverBox.style.setProperty("--cover-bg-1", c1);
  coverBox.style.setProperty("--cover-bg-2", c2);
  initialsEl.textContent = getInitials(label);

  imgEl.classList.remove("loaded", "error");
  imgEl.onload = () => imgEl.classList.add("loaded");
  imgEl.onerror = () => imgEl.classList.add("error");
  imgEl.src = buildCoverUrl(artist, album);
}

function playFromQueue(queueItems, startIndex = 0, queueLabel = "", options = {}) {
  if (!queueItems || !queueItems.length) return;
  const forceShuffle = Boolean(options.forceShuffle);
  const clonedOriginal = queueItems.map((t) => ({ ...t }));

  if (forceShuffle) {
    setShuffleState(true, { rebuildQueue: false });
    state.player.originalQueue = clonedOriginal;
    state.player.queue = buildShuffledQueue(clonedOriginal, null, state.player.path);
    state.player.queueIndex = 0;
    state.player.queueLabel = queueLabel;
    playPreviewTrack(state.player.queue[0], { preserveQueue: true });
    return;
  }

  const idx = Math.max(0, Math.min(startIndex, clonedOriginal.length - 1));
  const target = clonedOriginal[idx];

  // Se já está carregada exatamente esta faixa e mesma fila, apenas alterna play/pause
  if (state.player.path === target.path && mpAudio.src && !state.player.needsInitialLoad) {
    playPreviewTrack(target, { preserveQueue: true });
    return;
  }

  state.player.originalQueue = clonedOriginal;
  if (state.player.shuffle && clonedOriginal.length > 1) {
    state.player.queue = buildShuffledQueue(clonedOriginal, target.path);
    state.player.queueIndex = 0;
  } else {
    state.player.queue = [...clonedOriginal];
    state.player.queueIndex = idx;
  }
  state.player.queueLabel = queueLabel;
  playPreviewTrack(state.player.queue[state.player.queueIndex], { preserveQueue: true });
}

async function loadAndPlayCurrentRestoredTrack() {
  if (!state.player.path) return;
  const dur = state.player.estimatedDuration;
  const resumeAt =
    state.player.savedCurrentTime > 1 && (!dur || state.player.savedCurrentTime < dur - 2)
      ? state.player.savedCurrentTime
      : null;

  state.player.needsInitialLoad = false;
  state.player.isLoading = true;
  state.player.pendingSeekTime = resumeAt;
  syncTrackPlayButtons();

  mpAudio.src = `/api/stream?path=${encodeURIComponent(state.player.path)}`;
  mpAudio.load();

  try {
    await mpAudio.play();
    recordRecentTrack({
      path: state.player.path,
      title: state.player.title,
      artist: state.player.artist,
      album: state.player.album,
    });
    saveLastTrackState(resumeAt ?? 0);
  } catch (err) {
    if (err && err.name === "AbortError") return;
    state.player.isLoading = false;
    syncTrackPlayButtons();
    showToast(`Falha ao retomar reprodução: ${err.message}`, "error");
  }
}

async function playPreviewTrack({ path, title, artist, album, duration = null }, options = {}) {
  if (!path) return;

  if (!options.preserveQueue) {
    state.player.originalQueue = [{ path, title, artist, album, duration }];
    state.player.queue = [...state.player.originalQueue];
    state.player.queueIndex = 0;
    state.player.queueLabel = "";
  }

  if (state.player.path === path && state.player.needsInitialLoad) {
    await loadAndPlayCurrentRestoredTrack();
    return;
  }

  if (state.player.path === path && mpAudio.src) {
    if (mpAudio.paused || mpAudio.ended) {
      try {
        await mpAudio.play();
      } catch (err) {
        showToast(`Não foi possível reproduzir: ${err.message}`, "error");
      }
    } else {
      mpAudio.pause();
    }
    syncTrackPlayButtons();
    return;
  }

  state.player.path = path;
  state.player.title = title || formatTrackDisplayTitle(path.split("/").pop());
  state.player.artist = artist || path.split("/")[0] || "Desconhecido";
  state.player.album = album || "";
  state.player.estimatedDuration = Number.isFinite(duration) && duration > 0 ? duration : null;
  state.player.savedCurrentTime = 0;
  state.player.needsInitialLoad = false;
  state.player.isSeeking = false;
  state.player.isSeekingAudio = false;
  state.player.pendingSeekTime = null;
  state.player.prefetchedPath = null;
  state.player.isLoading = true;

  mpEl.classList.remove("is-idle");
  mpPlayBtn.disabled = false;
  mpSeek.disabled = false;

  document.getElementById("mp-title").textContent = state.player.title;
  const subtitleParts = [state.player.artist];
  if (state.player.album) subtitleParts.push(state.player.album);
  if (state.player.queueLabel && state.player.queue.length > 1) {
    subtitleParts.push(`${state.player.queueIndex + 1}/${state.player.queue.length}`);
  }
  document.getElementById("mp-artist").textContent = subtitleParts.join(" · ");
  updateMiniPlayerCover(state.player.artist, state.player.album);

  mpSeek.value = "0";
  mpSeek.max = state.player.estimatedDuration ? String(state.player.estimatedDuration) : "100";
  mpCurTime.textContent = "0:00";
  mpDuration.textContent = state.player.estimatedDuration
    ? formatDuration(state.player.estimatedDuration)
    : "--:--";

  recordRecentTrack({
    path: state.player.path,
    title: state.player.title,
    artist: state.player.artist,
    album: state.player.album,
  });
  saveLastTrackState(0);
  syncTrackPlayButtons();

  mpAudio.pause();
  mpAudio.src = `/api/stream?path=${encodeURIComponent(path)}`;
  mpAudio.load();

  try {
    await mpAudio.play();
  } catch (err) {
    if (err && err.name === "AbortError") return;
    state.player.isLoading = false;
    syncTrackPlayButtons();
    showToast(`Falha ao iniciar reprodução: ${err.message}`, "error");
  }
}

function playNextInQueue(auto = false) {
  if (auto && state.player.repeatMode === "one" && state.player.path && mpAudio.src) {
    mpAudio.currentTime = 0;
    mpAudio.play().catch(() => {});
    return true;
  }

  if (state.player.queueIndex + 1 < state.player.queue.length) {
    state.player.queueIndex += 1;
    const nextItem = state.player.queue[state.player.queueIndex];
    playPreviewTrack(nextItem, { preserveQueue: true });
    return true;
  }

  if (state.player.repeatMode === "all" && state.player.queue.length > 0) {
    if (state.player.shuffle && state.player.originalQueue.length > 1) {
      state.player.queue = buildShuffledQueue(state.player.originalQueue, null, state.player.path);
    }
    state.player.queueIndex = 0;
    const firstItem = state.player.queue[0];
    if (firstItem.path === state.player.path && mpAudio.src) {
      mpAudio.currentTime = 0;
      mpAudio.play().catch(() => {});
    } else {
      playPreviewTrack(firstItem, { preserveQueue: true });
    }
    return true;
  }

  if (!auto) {
    showToast("Fim da fila.", "warn");
  }
  return false;
}

function playPrevInQueue() {
  if (mpAudio.currentTime > 3 && mpAudio.seekable && mpAudio.seekable.length > 0) {
    mpAudio.currentTime = 0;
    return;
  }
  if (state.player.queueIndex > 0) {
    state.player.queueIndex -= 1;
    const prevItem = state.player.queue[state.player.queueIndex];
    playPreviewTrack(prevItem, { preserveQueue: true });
    return;
  }
  if (state.player.repeatMode === "all" && state.player.queue.length > 1) {
    state.player.queueIndex = state.player.queue.length - 1;
    const lastItem = state.player.queue[state.player.queueIndex];
    playPreviewTrack(lastItem, { preserveQueue: true });
  }
}

mpPrevBtn.addEventListener("click", playPrevInQueue);
mpNextBtn.addEventListener("click", () => playNextInQueue(false));

mpPlayBtn.addEventListener("click", async () => {
  if (!state.player.path) return;
  if (state.player.needsInitialLoad || !mpAudio.src) {
    await loadAndPlayCurrentRestoredTrack();
    return;
  }
  if (mpAudio.paused || mpAudio.ended) {
    try {
      await mpAudio.play();
    } catch (err) {
      showToast(`Erro ao reproduzir: ${err.message}`, "error");
    }
  } else {
    mpAudio.pause();
  }
  syncTrackPlayButtons();
});

function performSafeSeek(targetSeconds) {
  if (!Number.isFinite(targetSeconds) || targetSeconds < 0) return;

  if (state.player.needsInitialLoad) {
    state.player.savedCurrentTime = targetSeconds;
    mpSeek.value = String(targetSeconds);
    mpCurTime.textContent = formatDuration(targetSeconds);
    saveLastTrackState(targetSeconds);
    return;
  }

  if (mpAudio.seekable && mpAudio.seekable.length > 0) {
    const minSeek = mpAudio.seekable.start(0);
    const maxSeek = mpAudio.seekable.end(mpAudio.seekable.length - 1);
    if (Number.isFinite(maxSeek) && maxSeek > minSeek) {
      const clamped = Math.min(Math.max(minSeek, targetSeconds), maxSeek);
      state.player.pendingSeekTime = null;
      state.player.isSeekingAudio = true;
      mpSeek.value = String(clamped);
      mpCurTime.textContent = formatDuration(clamped);
      mpAudio.currentTime = clamped;
      return;
    }
  }

  // Metadados/faixa ainda carregando: guarda alvo sem resetar a barra para 0
  state.player.pendingSeekTime = targetSeconds;
  mpSeek.value = String(targetSeconds);
  mpCurTime.textContent = formatDuration(targetSeconds);
}

function applyPendingSeekIfReady() {
  if (state.player.pendingSeekTime === null) return;
  if (mpAudio.seekable && mpAudio.seekable.length > 0) {
    const maxSeek = mpAudio.seekable.end(mpAudio.seekable.length - 1);
    if (Number.isFinite(maxSeek) && maxSeek > 0) {
      performSafeSeek(state.player.pendingSeekTime);
    }
  }
}

function prefetchNextInQueue() {
  if (state.player.queueIndex < 0 || !state.player.queue.length) {
    return;
  }
  let nextIdx = state.player.queueIndex + 1;
  if (nextIdx >= state.player.queue.length) {
    if (state.player.repeatMode === "all" && state.player.queue.length > 1) {
      nextIdx = 0;
    } else {
      return;
    }
  }
  const nextItem = state.player.queue[nextIdx];
  if (!nextItem || !nextItem.path || nextItem.path === state.player.path) return;
  if (state.player.prefetchedPath === nextItem.path) return;

  state.player.prefetchedPath = nextItem.path;
  fetch(`/api/stream/prefetch?path=${encodeURIComponent(nextItem.path)}`, {
    method: "POST",
    keepalive: true,
  }).catch(() => {});
}

mpAudio.addEventListener("playing", () => {
  state.player.isLoading = false;
  state.player.isSeekingAudio = false;
  syncTrackPlayButtons();
  saveLastTrackState();
  prefetchNextInQueue();
});

mpAudio.addEventListener("canplay", () => {
  state.player.isLoading = false;
  applyPendingSeekIfReady();
  updateSeekUi();
  syncTrackPlayButtons();
  prefetchNextInQueue();
});

mpAudio.addEventListener("waiting", () => {
  state.player.isLoading = true;
  syncTrackPlayButtons();
});

mpAudio.addEventListener("seeking", () => {
  state.player.isSeekingAudio = true;
  state.player.isLoading = true;
  syncTrackPlayButtons();
});

mpAudio.addEventListener("seeked", () => {
  state.player.isSeekingAudio = false;
  state.player.isLoading = false;
  updateSeekUi();
  syncTrackPlayButtons();
  saveLastTrackState();
});

mpAudio.addEventListener("pause", () => {
  syncTrackPlayButtons();
  saveLastTrackState();
});

mpAudio.addEventListener("ended", () => {
  saveLastTrackState(0);
  syncTrackPlayButtons();
  playNextInQueue(true);
});

mpAudio.addEventListener("error", () => {
  if (!state.player.path) return;
  state.player.isLoading = false;
  state.player.isSeekingAudio = false;
  syncTrackPlayButtons();
  showToast("Erro ao fazer streaming da faixa direto do Google Drive.", "error");
});

function updateSeekUi() {
  const dur = getEffectiveDuration();
  if (dur !== null) {
    mpDuration.textContent = formatDuration(dur);
    if (parseFloat(mpSeek.max) !== dur) {
      mpSeek.max = String(dur);
    }
  } else {
    mpDuration.textContent = "--:--";
  }

  // Não sobrescreve a posição visual da barra enquanto usuário arrasta ou seek está em curso
  if (state.player.isSeeking || state.player.isSeekingAudio || state.player.pendingSeekTime !== null) {
    return;
  }

  const cur = mpAudio.src ? mpAudio.currentTime || 0 : state.player.savedCurrentTime || 0;
  mpCurTime.textContent = formatDuration(cur);
  if (dur !== null) {
    mpSeek.value = String(Math.min(cur, dur));
  }

  if (mpAudio.src && !mpAudio.paused && Date.now() - state.player.lastSavedAt > 3000) {
    saveLastTrackState(cur);
  }
}

mpAudio.addEventListener("timeupdate", updateSeekUi);
mpAudio.addEventListener("loadedmetadata", () => {
  applyPendingSeekIfReady();
  updateSeekUi();
  saveLastTrackState();
});
mpAudio.addEventListener("durationchange", () => {
  applyPendingSeekIfReady();
  updateSeekUi();
});
mpAudio.addEventListener("progress", applyPendingSeekIfReady);

["pointerdown", "mousedown", "touchstart"].forEach((evName) => {
  mpSeek.addEventListener(evName, () => {
    state.player.isSeeking = true;
  });
});

["pointerup", "mouseup", "touchend", "pointercancel"].forEach((evName) => {
  mpSeek.addEventListener(evName, () => {
    if (state.player.isSeeking) {
      const target = parseFloat(mpSeek.value);
      state.player.isSeeking = false;
      const baseline = mpAudio.src ? mpAudio.currentTime || 0 : state.player.savedCurrentTime || 0;
      if (Number.isFinite(target) && Math.abs(target - baseline) > 0.35) {
        performSafeSeek(target);
      }
    }
  });
});

mpSeek.addEventListener("input", () => {
  state.player.isSeeking = true;
  const val = parseFloat(mpSeek.value);
  if (Number.isFinite(val)) {
    mpCurTime.textContent = formatDuration(val);
  }
});

mpSeek.addEventListener("change", () => {
  const target = parseFloat(mpSeek.value);
  state.player.isSeeking = false;
  if (Number.isFinite(target)) {
    performSafeSeek(target);
  }
});

mpVolume.addEventListener("input", () => {
  const val = parseFloat(mpVolume.value);
  mpAudio.volume = val;
  mpAudio.muted = val === 0;
  if (val > 0) state.player.lastVolume = val;
  try {
    localStorage.setItem(STORAGE_KEY_PLAYER_VOLUME, String(val));
  } catch {
    // ignore
  }
});

mpMuteBtn.addEventListener("click", () => {
  if (mpAudio.muted || mpAudio.volume === 0) {
    mpAudio.muted = false;
    const restored = state.player.lastVolume > 0 ? state.player.lastVolume : 0.85;
    mpAudio.volume = restored;
    mpVolume.value = String(restored);
  } else {
    state.player.lastVolume = mpAudio.volume > 0 ? mpAudio.volume : 0.85;
    mpAudio.muted = true;
    mpAudio.volume = 0;
    mpVolume.value = "0";
  }
});

window.addEventListener("beforeunload", () => {
  saveLastTrackState();
});

// --- Footer Actions & Init ---

document.getElementById("btn-copy-lan").addEventListener("click", () => {
  copyText(document.getElementById("footer-lan-url").textContent, "URL da rede local copiada!");
});

document.getElementById("btn-shutdown-app").addEventListener("click", async () => {
  if (!confirm("Deseja encerrar o servidor local do Music Fetcher Studio?")) return;
  saveLastTrackState();
  try {
    await apiFetch("/api/shutdown", { method: "POST" });
    showToast("Servidor encerrado. Você pode fechar esta aba.");
  } catch {
    showToast("Servidor encerrado.");
  }
});

document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

// Bootstrap
renderHomeGreeting();
applyCatalogViewPreference(state.catalogView);
initMiniPlayerVolume();
updateShuffleRepeatUi();
restoreLastTrackState();
renderHomeFavorites();
renderHomeRecentTracks();
loadStatus();
loadCatalog();
loadHomePlaylists();
