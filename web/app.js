const STORAGE_KEY_CATALOG_VIEW = "music_fetcher_catalog_view";
const STORAGE_KEY_ARTIST_ALBUMS_VIEW = "music_fetcher_artist_albums_view";
const STORAGE_KEY_TRACK_DURATIONS = "music_fetcher_track_durations";
const STORAGE_KEY_THEME = "music_fetcher_theme";
const STORAGE_KEY_ACCENT = "music_fetcher_accent";
const STORAGE_KEY_NOWPLAYING_OPEN = "music_fetcher_nowplaying_open";
const STORAGE_KEY_SIDEBAR_COLLAPSED = "music_fetcher_sidebar_collapsed";
const STORAGE_KEY_PLAYER_VOLUME = "music_fetcher_player_volume";
const STORAGE_KEY_PLAYER_SHUFFLE = "music_fetcher_player_shuffle";
const STORAGE_KEY_PLAYER_REPEAT = "music_fetcher_player_repeat";
const STORAGE_KEY_LAST_TRACK = "music_fetcher_last_track";
const STORAGE_KEY_RECENT_TRACKS = "music_fetcher_recent_tracks";
const STORAGE_KEY_FAVORITE_TRACKS = "music_fetcher_favorite_tracks";
const STORAGE_KEY_PLAYLISTS_CACHE = "music_fetcher_playlists_summary_cache";
const FAVORITES_PLAYLIST_FILENAME = "Favoritas.m3u8";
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

function loadSavedArtistAlbumsView() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY_ARTIST_ALBUMS_VIEW);
    return saved === "lista" ? "lista" : "grade";
  } catch {
    return "grade";
  }
}

function loadTrackDurationsCache() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY_TRACK_DURATIONS);
    const parsed = JSON.parse(raw || "{}");
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

let _uiStatePendingPatch = {};
let _uiStateSaveTimer = null;
let _uiStateHydrating = false;

function schedulePersistUiState(patch) {
  if (_uiStateHydrating || !patch || typeof patch !== "object") return;
  Object.assign(_uiStatePendingPatch, patch);
  if (_uiStateSaveTimer) clearTimeout(_uiStateSaveTimer);
  _uiStateSaveTimer = setTimeout(() => {
    _uiStateSaveTimer = null;
    const payload = _uiStatePendingPatch;
    _uiStatePendingPatch = {};
    if (!Object.keys(payload).length) return;
    fetch("/api/ui-state", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }).catch(() => {});
  }, 400);
}

function flushUiStateOnExit() {
  if (_uiStateSaveTimer) {
    clearTimeout(_uiStateSaveTimer);
    _uiStateSaveTimer = null;
  }
  const payload = _uiStatePendingPatch;
  _uiStatePendingPatch = {};
  if (!Object.keys(payload).length) return;
  try {
    if (navigator.sendBeacon) {
      const blob = new Blob([JSON.stringify(payload)], { type: "application/json" });
      navigator.sendBeacon("/api/ui-state", blob);
    }
  } catch {
    // ignore
  }
}

window.addEventListener("pagehide", flushUiStateOnExit);
window.addEventListener("beforeunload", flushUiStateOnExit);

async function restoreUiStateFromServer() {
  try {
    const res = await fetch("/api/ui-state");
    if (!res.ok) return;
    const data = await res.json();
    const srv = (data && data.state) || null;
    if (!srv || typeof srv !== "object") return;

    const hasServerState = Boolean(srv.updated_at);
    if (!hasServerState) {
      // Primeira sincronizacao: envia o que ja existir no localStorage para o disco
      schedulePersistUiState({
        theme: loadSavedTheme(),
        accent: loadSavedAccent(),
        catalog_view: state.catalogView,
        artist_albums_view: state.artistAlbumsView,
        nowplaying_open: Boolean(state.player.nowPlayingOpen),
        sidebar_collapsed: loadSavedSidebarCollapsed(),
        recent_tracks: loadRecentTracksFromStorage(),
        track_durations: state.trackDurations,
      });
      return;
    }

    _uiStateHydrating = true;
    try {
      if (srv.theme || srv.accent) {
        applyAppearance(srv.theme || loadSavedTheme(), srv.accent || loadSavedAccent());
      }
      if (srv.catalog_view) {
        applyCatalogViewPreference(srv.catalog_view);
      }
      if (srv.artist_albums_view) {
        setArtistAlbumsViewPreference(srv.artist_albums_view);
      }
      if (typeof srv.nowplaying_open === "boolean" && srv.nowplaying_open !== state.player.nowPlayingOpen) {
        toggleNowPlayingPanel(srv.nowplaying_open);
      }
      if (typeof srv.sidebar_collapsed === "boolean") {
        applySidebarCollapsed(srv.sidebar_collapsed, { persist: false });
      }
      if (srv.track_durations && typeof srv.track_durations === "object") {
        state.trackDurations = { ...srv.track_durations, ...state.trackDurations };
        try {
          localStorage.setItem(STORAGE_KEY_TRACK_DURATIONS, JSON.stringify(state.trackDurations));
        } catch {
          // ignore
        }
      }
      if (Array.isArray(srv.recent_tracks)) {
        const localRecent = loadRecentTracksFromStorage();
        // Usa o historico do servidor se local estiver vazio ou servidor tiver dados mais novos
        if (!localRecent.length || srv.recent_tracks.length >= localRecent.length) {
          try {
            localStorage.setItem(STORAGE_KEY_RECENT_TRACKS, JSON.stringify(srv.recent_tracks));
          } catch {
            // ignore
          }
          renderHomeRecentTracks();
          renderHomeQuickGrid();
          renderHomeBecauseYouListened();
        }
      }
    } finally {
      _uiStateHydrating = false;
    }
  } catch {
    // fallback silencioso ao localStorage
  }
}

function loadSavedSidebarCollapsed() {
  try {
    return localStorage.getItem(STORAGE_KEY_SIDEBAR_COLLAPSED) === "1";
  } catch {
    return false;
  }
}

function applySidebarCollapsed(collapsed, { persist = true } = {}) {
  const isCollapsed = Boolean(collapsed);
  const sidebarEl = document.getElementById("app-sidebar");
  const toggleBtn = document.getElementById("btn-sidebar-toggle");
  if (sidebarEl) {
    sidebarEl.classList.toggle("collapsed", isCollapsed);
  }
  if (toggleBtn) {
    const label = isCollapsed ? "Expandir menu lateral" : "Recolher menu lateral";
    toggleBtn.title = label;
    toggleBtn.setAttribute("aria-label", label);
    toggleBtn.setAttribute("aria-expanded", isCollapsed ? "false" : "true");
  }
  try {
    localStorage.setItem(STORAGE_KEY_SIDEBAR_COLLAPSED, isCollapsed ? "1" : "0");
  } catch {
    // ignore
  }
  if (persist) {
    schedulePersistUiState({ sidebar_collapsed: isCollapsed });
  }
}

(function initSidebarCollapseToggle() {
  applySidebarCollapsed(loadSavedSidebarCollapsed(), { persist: false });
  const btn = document.getElementById("btn-sidebar-toggle");
  if (!btn) return;
  btn.addEventListener("click", () => {
    const sidebarEl = document.getElementById("app-sidebar");
    const next = sidebarEl ? !sidebarEl.classList.contains("collapsed") : !loadSavedSidebarCollapsed();
    applySidebarCollapsed(next, { persist: true });
  });
})();

function saveTrackDurationCache(path, duration) {
  if (!path || !Number.isFinite(duration) || duration <= 0) return;
  const key = path.toLowerCase();
  if (Math.abs((state.trackDurations[key] || 0) - duration) < 1) return;
  const rounded = Math.round(duration);
  state.trackDurations[key] = rounded;
  try {
    const entries = Object.entries(state.trackDurations);
    if (entries.length > 1200) {
      state.trackDurations = Object.fromEntries(entries.slice(-1000));
    }
    localStorage.setItem(STORAGE_KEY_TRACK_DURATIONS, JSON.stringify(state.trackDurations));
  } catch {
    // ignore storage quota errors
  }
  schedulePersistUiState({ track_durations: { [key]: rounded } });
}

const state = {
  catalog: [],
  topGenres: [],
  searchTrackIndex: [],
  searchTrackIndexLoaded: false,
  catalogRenderLimit: 60,
  catalogView: loadSavedCatalogView(),
  artistAlbumsView: loadSavedArtistAlbumsView(),
  activeAlbum: null, // { artist, album, cleanTitle, year, tracks: [] }
  trackDurations: loadTrackDurationsCache(),
  smartPlaylist: { query: "", suggestedName: "", filters: null, tracks: [], total: 0 },
  looseTracks: { items: [], artistsWithLoose: [] },
  expandedArtists: new Map(),
  selectedPlaylistArtists: new Set(),
  existingPlaylistFilename: null,
  existingMissingArtists: [],
  selectedMissingToAdd: new Set(),
  remotePlaylists: [],
  favorites: [],
  homePlaylistSummaries: [],
  homeRandomAlbums: [],
  homeFeaturedArtists: [],
  homeHiddenGems: [],
  homeQuickItems: [],
  homeActiveGenre: "",
  homeGenreTracks: [],
  homeSearchTracks: [],
  activePlaylist: null, // { filename, displayName, tracks: [], dirty: false }
  contextTrack: null,
  editMetaTargetPath: null,
  deleteTargetTrack: null,
  addToPlTargetTrack: null,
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
    loadStartedAt: 0,
    lastVolume: 0.85,
    shuffle: loadSavedShuffle(),
    repeatMode: loadSavedRepeat(), // "off" | "all" | "one"
    originalQueue: [],
    queue: [],
    queueIndex: -1,
    queueLabel: "",
    queueOpen: false,
    nowPlayingOpen: false,
    fullscreenOpen: false,
    manualQueueCount: 0,
    prefetchedPaths: new Set(),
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

function renderArtistLinkHtml(artistName) {
  const clean = String(artistName || "").trim();
  if (!clean) return "";
  return `<button type="button" class="artist-link" data-open-artist="${escapeHtml(clean)}" title="Ver ${escapeHtml(clean)} no Catálogo">${escapeHtml(clean)}</button>`;
}

function parseAlbumTitleAndYear(rawAlbumName) {
  const raw = String(rawAlbumName || "").trim();
  if (!raw) return { year: "", cleanTitle: "" };
  const m = raw.match(/^((?:19|20)\d{2})\s*[-–—]\s*(.+)$/);
  if (m) {
    return { year: m[1], cleanTitle: m[2].trim() };
  }
  const mTrail = raw.match(/^(.+?)\s*[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]$/);
  if (mTrail) {
    return { year: mTrail[2], cleanTitle: mTrail[1].trim() };
  }
  return { year: "", cleanTitle: raw };
}

const _albumYearsMemory = new Map();
const _albumYearInFlight = new Map();

function _albumYearKey(artist, album) {
  return `${String(artist || "").trim().toLowerCase()}|${String(album || "").trim().toLowerCase()}`;
}

function getKnownAlbumYear(artist, album, fallbackYear = "") {
  const parsed = parseAlbumTitleAndYear(album || "");
  if (parsed.year) return parsed.year;
  if (fallbackYear) return String(fallbackYear);
  const k = _albumYearKey(artist, album);
  return _albumYearsMemory.get(k) || "";
}

async function resolveAlbumYearAsync(artist, album) {
  const cleanArtist = String(artist || "").trim();
  const cleanAlbum = String(album || "").trim();
  if (!cleanArtist || !cleanAlbum || cleanAlbum.toLowerCase().includes("faixas soltas")) return "";

  const already = getKnownAlbumYear(cleanArtist, cleanAlbum);
  if (already) return already;

  const k = _albumYearKey(cleanArtist, cleanAlbum);
  if (_albumYearsMemory.has(k)) return _albumYearsMemory.get(k) || "";
  if (_albumYearInFlight.has(k)) return _albumYearInFlight.get(k);

  const req = (async () => {
    try {
      const qs = `?artist=${encodeURIComponent(cleanArtist)}&album=${encodeURIComponent(cleanAlbum)}`;
      const res = await fetch(`/api/album/year${qs}`);
      if (!res.ok) return "";
      const data = await res.json();
      const yr = String((data && data.year) || "").trim();
      _albumYearsMemory.set(k, yr);
      if (yr) {
        // Atualiza tree em cache do artista se estiver expandido
        const tree = state.expandedArtists.get(cleanArtist);
        if (tree && Array.isArray(tree.albums)) {
          const albItem = tree.albums.find(
            (a) => (a.album || "").toLowerCase() === cleanAlbum.toLowerCase()
          );
          if (albItem && !albItem.year) {
            albItem.year = yr;
            const openCard = document.querySelector(
              `#catalog-artist-list .artist-item.open[data-artist="${CSS.escape(cleanArtist)}"] .artist-details`
            );
            if (openCard) openCard.innerHTML = renderArtistDetailsHtml(tree);
          }
        }
        // Atualiza pagina dedicada do album se ainda estiver aberta neste album
        if (
          state.activeAlbum &&
          state.activeAlbum.artist.toLowerCase() === cleanArtist.toLowerCase() &&
          state.activeAlbum.album.toLowerCase() === cleanAlbum.toLowerCase() &&
          !state.activeAlbum.year
        ) {
          state.activeAlbum.year = yr;
          renderAlbumPage();
        }
        // Atualiza painel Tocando Agora se estiver tocando este album
        if (
          state.player.nowPlayingOpen &&
          (state.player.artist || "").toLowerCase() === cleanArtist.toLowerCase() &&
          (state.player.album || "").toLowerCase() === cleanAlbum.toLowerCase()
        ) {
          renderNowPlayingPanel();
        }
        // Atualiza tela cheia (Now Playing) se estiver aberta neste album
        if (
          state.player.fullscreenOpen &&
          (state.player.artist || "").toLowerCase() === cleanArtist.toLowerCase() &&
          (state.player.album || "").toLowerCase() === cleanAlbum.toLowerCase()
        ) {
          syncFullscreenMetadata();
        }
      }
      return yr;
    } catch {
      return "";
    } finally {
      _albumYearInFlight.delete(k);
    }
  })();

  _albumYearInFlight.set(k, req);
  return req;
}

function renderAlbumLinkHtml(artistName, albumName, customLabel = null) {
  const cleanArtist = String(artistName || "").trim();
  const cleanAlbum = String(albumName || "").trim();
  const label = customLabel !== null ? String(customLabel) : cleanAlbum;
  if (!cleanAlbum) return "";
  if (!cleanArtist || cleanAlbum.toLowerCase().includes("faixas soltas")) {
    return `<span>${escapeHtml(label)}</span>`;
  }
  return `<button type="button" class="album-link" data-open-album-artist="${escapeHtml(cleanArtist)}" data-open-album-name="${escapeHtml(cleanAlbum)}" title="Abrir álbum ${escapeHtml(cleanAlbum)}">${escapeHtml(label)}</button>`;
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

const _coverVersionMap = new Map();

function bumpCoverVersion(artist, album = "") {
  const key = `${String(artist || "").trim().toLowerCase()}|${String(album || "").trim().toLowerCase()}`;
  _coverVersionMap.set(key, Date.now());
}

function buildCoverUrl(artist, album = "") {
  const params = new URLSearchParams({ artist: String(artist || "") });
  const cleanAlb = String(album || "").trim();
  if (cleanAlb && !cleanAlb.toLowerCase().includes("faixas soltas")) {
    params.set("album", cleanAlb);
    params.set("src", "embedded");
  }
  const key = `${String(artist || "").trim().toLowerCase()}|${cleanAlb.toLowerCase()}`;
  const ver = _coverVersionMap.get(key);
  if (ver) params.set("v", String(ver));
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
  } else if (tabName === "maintenance") {
    loadLooseTracksArtistsInfo();
  } else if (tabName === "storage") {
    if (typeof loadStorageSummary === "function") loadStorageSummary();
  }
}

function switchPlaylistMode(mode) {
  document.querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.plMode === mode);
  });
  document.getElementById("pl-mode-new").classList.toggle("hidden", mode !== "new");
  document.getElementById("pl-mode-smart").classList.toggle("hidden", mode !== "smart");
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

function normalizeSearchText(str) {
  return String(str || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .trim();
}

async function loadSearchTrackIndex() {
  try {
    const data = await apiFetch("/api/catalog/tracks/index");
    const rawItems = Array.isArray(data.items) ? data.items : [];
    state.searchTrackIndex = rawItems.map((row) => {
      const path = String(row[0] || "");
      const artist = String(row[1] || "");
      const album = String(row[2] || "");
      const title = String(row[3] || "");
      const titleNorm = normalizeSearchText(title);
      const artistNorm = normalizeSearchText(artist);
      const albumNorm = normalizeSearchText(album);
      return {
        path,
        artist,
        album,
        title,
        titleNorm,
        artistNorm,
        albumNorm,
        blob: `${titleNorm} ${artistNorm} ${albumNorm}`,
      };
    });
    state.searchTrackIndexLoaded = true;
  } catch {
    state.searchTrackIndexLoaded = false;
  }
}

async function loadCatalog() {
  try {
    const data = await apiFetch("/api/catalog");
    state.catalog = (data.artists || []).map((a) => ({
      ...a,
      _normName: normalizeSearchText(a.name),
      _normGenres: (a.genres || []).map((g) => normalizeSearchText(g)),
    }));
    state.topGenres = data.top_genres || [];
    state.catalogRenderLimit = 60;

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
    renderHomeDailyMixes();
    renderHomeFeaturedArtists(false);
    renderHomeHiddenGems(false);
    renderHomeBecauseYouListened();
    renderHomeQuickGrid();
    loadHomeRandomAlbums();
    populateLooseArtistsDatalist();
    loadSearchTrackIndex();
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
  if (Array.isArray(state.favorites) && state.favorites.length > 0) {
    return state.favorites;
  }
  try {
    const raw = localStorage.getItem(STORAGE_KEY_FAVORITE_TRACKS);
    const parsed = JSON.parse(raw || "[]");
    return Array.isArray(parsed) ? parsed.filter((t) => t && t.path) : [];
  } catch {
    return [];
  }
}

function saveFavoriteTracksToStorage(list) {
  state.favorites = Array.isArray(list) ? list : [];
  try {
    localStorage.setItem(STORAGE_KEY_FAVORITE_TRACKS, JSON.stringify(state.favorites));
  } catch {
    // ignore storage errors
  }
}

async function loadFavoritesFromServer() {
  let localLegacy = [];
  try {
    const raw = localStorage.getItem(STORAGE_KEY_FAVORITE_TRACKS);
    const parsed = JSON.parse(raw || "[]");
    if (Array.isArray(parsed)) localLegacy = parsed.filter((t) => t && t.path);
  } catch {
    localLegacy = [];
  }

  try {
    const res = await apiFetch("/api/favorites");
    let tracks = res.tracks || [];
    // Migra silenciosamente favoritas antigas do localStorage para favoritas.json + Favoritas.m3u8
    const serverPaths = new Set(tracks.map((t) => (t.path || "").toLowerCase()));
    const missingOnServer = localLegacy.filter((t) => !serverPaths.has((t.path || "").toLowerCase()));
    if (missingOnServer.length > 0) {
      const merged = await apiFetch("/api/favorites/merge", {
        method: "POST",
        body: JSON.stringify({ tracks: missingOnServer }),
      });
      tracks = merged.tracks || tracks;
    }
    saveFavoriteTracksToStorage(tracks);
  } catch {
    state.favorites = localLegacy;
  }
  renderHomePlaylists();
  renderHomeFavorites();
  renderRemotePlaylistsCards();
  syncFavoriteButtons();
}

function isTrackFavorite(path) {
  if (!path) return false;
  const low = String(path).toLowerCase();
  return loadFavoriteTracksFromStorage().some((t) => (t.path || "").toLowerCase() === low);
}

async function toggleFavoriteTrack({ path, title, artist, album }) {
  if (!path) return false;
  const cleanTitle = title || formatTrackDisplayTitle(path.split("/").pop());
  const cleanArtist = artist || path.split("/")[0] || "Desconhecido";
  const cleanAlbum = album || "";

  // Atualizacao otimista instantanea na UI
  const list = [...loadFavoriteTracksFromStorage()];
  const low = path.toLowerCase();
  const idx = list.findIndex((t) => (t.path || "").toLowerCase() === low);
  let nowFav = false;
  if (idx >= 0) {
    list.splice(idx, 1);
    nowFav = false;
  } else {
    list.unshift({
      path,
      title: cleanTitle,
      artist: cleanArtist,
      album: cleanAlbum,
      added_at: Date.now(),
    });
    nowFav = true;
  }
  saveFavoriteTracksToStorage(list);
  renderHomePlaylists();
  renderHomeFavorites();
  renderRemotePlaylistsCards();
  syncFavoriteButtons();

  // Atualiza visualizador se 'Musicas Curtidas' estiver aberta
  if (state.activePlaylist && state.activePlaylist.isFavorites) {
    state.activePlaylist.tracks = list.map((t) => ({ ...t }));
    state.activePlaylist.dirty = false;
    renderSpotifyPlaylistViewer();
  }

  try {
    const res = await apiFetch("/api/favorites/toggle", {
      method: "POST",
      body: JSON.stringify({
        path,
        title: cleanTitle,
        artist: cleanArtist,
        album: cleanAlbum,
      }),
    });
    if (Array.isArray(res.tracks)) {
      saveFavoriteTracksToStorage(res.tracks);
      nowFav = Boolean(res.favorited);
      renderHomePlaylists();
      renderHomeFavorites();
      renderRemotePlaylistsCards();
      syncFavoriteButtons();
    }
  } catch (err) {
    showToast(`Aviso: salvo localmente, mas falha ao sincronizar Favoritas: ${err.message}`, "warn");
  }

  showToast(
    nowFav
      ? `'${cleanTitle}' adicionada a Músicas Curtidas ♥`
      : `'${cleanTitle}' removida de Músicas Curtidas.`
  );
  return nowFav;
}

function syncFavoriteButtons() {
  const favPaths = new Set(loadFavoriteTracksFromStorage().map((t) => (t.path || "").toLowerCase()));
  const mpFavBtn = document.getElementById("mp-fav-btn");
  const fsFavBtn = document.getElementById("fs-fav-btn");
  const npFavBtn = document.getElementById("np-fav-btn");
  [mpFavBtn, fsFavBtn, npFavBtn].forEach((btn) => {
    if (!btn) return;
    const hasTrack = Boolean(state.player.path);
    const isFav = hasTrack && favPaths.has(state.player.path.toLowerCase());
    btn.disabled = !hasTrack;
    btn.classList.toggle("is-fav", isFav);
    btn.textContent = isFav ? "♥" : "♡";
    btn.title = isFav ? "Remover de Músicas Curtidas" : "Adicionar a Músicas Curtidas";
  });

  document.querySelectorAll(".btn-heart-mini[data-fav-path]").forEach((btn) => {
    const isFav = favPaths.has((btn.dataset.favPath || "").toLowerCase());
    btn.classList.toggle("is-fav", isFav);
    btn.textContent = isFav ? "♥" : "♡";
    btn.title = isFav ? "Remover de Músicas Curtidas" : "Adicionar a Músicas Curtidas";
  });

  if (typeof syncAlbumPageFavButton === "function") {
    syncAlbumPageFavButton();
  }
}

function renderHomeFavorites() {
  const section = document.getElementById("home-favorites-section");
  const grid = document.getElementById("home-favorites-grid");
  const actionsEl = document.getElementById("home-fav-actions");
  if (!grid || !section) return;

  const favs = loadFavoriteTracksFromStorage();
  section.classList.toggle("hidden", favs.length === 0);
  if (actionsEl) actionsEl.classList.toggle("hidden", favs.length === 0);

  if (!favs.length) {
    grid.innerHTML = "";
    return;
  }

  const audioEl = document.getElementById("mini-player-audio");
  const isPlayingNow = audioEl && !audioEl.paused && !audioEl.ended;

  grid.innerHTML = favs
    .slice(0, 6)
    .map((t, idx) => {
      const isCurrent = state.player.path === t.path;
      const showPause = isCurrent && isPlayingNow;
      return `
        <div
          class="home-recent-item ${isCurrent ? "playing" : ""}"
          data-track-path="${escapeHtml(t.path)}"
          data-track-title="${escapeHtml(t.title)}"
          data-track-artist="${escapeHtml(t.artist)}"
          data-track-album="${escapeHtml(t.album || "")}"
          data-fav-idx="${idx}"
        >
          <div class="home-recent-left">
            ${renderCoverHtml({ artist: t.artist, album: t.album, sizeClass: "cover-sm" })}
            <div class="pl-track-text">
              <div class="pl-track-title" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</div>
              <div class="pl-track-artist">${renderArtistLinkHtml(t.artist)}${t.album ? ` · ${renderAlbumLinkHtml(t.artist, t.album)}` : ""}</div>
            </div>
          </div>
          <div class="home-recent-actions">
            <button type="button" class="btn-heart-mini is-fav" data-fav-path="${escapeHtml(t.path)}" title="Remover de Músicas Curtidas">♥</button>
            <button type="button" class="btn-play-track ${showPause ? "is-playing" : ""}" title="${showPause ? "Pausar" : "Tocar"}">${showPause ? "❚❚" : "▶"}</button>
          </div>
        </div>
      `;
    })
    .join("");
}

const DAILY_MIX_PALETTES = [
  ["#1db954", "#064e3b"],
  ["#7c3aed", "#1e1b4b"],
  ["#0284c7", "#0c4a6e"],
  ["#d97706", "#451a03"],
  ["#e11d48", "#4c0519"],
];

function getGenreSampleCovers(genreName, count = 4) {
  const gLow = String(genreName || "").toLowerCase();
  const pool = gLow
    ? state.catalog.filter((a) => (a.genres || []).some((g) => g.toLowerCase().includes(gLow)))
    : state.catalog.filter((a) => a.track_count > 0);
  const picks = (pool.length ? pool : state.catalog).slice(0, count);
  return picks.map((a) => ({ artist: a.name, album: "" }));
}

function renderHomeDailyMixes() {
  const grid = document.getElementById("home-mixes-grid");
  if (!grid) return;

  const top3 = (state.topGenres || []).slice(0, 3);
  const mixes = top3.map((g, i) => ({
    title: `Mix ${formatGenreLabel(g.genre)}`,
    subtitle: `${g.count} artista(s) do catálogo`,
    eyebrow: "MIX DO DIA",
    genre: g.genre,
    smartQuery: "",
    covers: getGenreSampleCovers(g.genre, 4),
    palette: DAILY_MIX_PALETTES[i % DAILY_MIX_PALETTES.length],
  }));

  mixes.push({
    title: "Mix Anos 90/2000",
    subtitle: "Clássicos de 1990 a 2009",
    eyebrow: "NOSTALGIA",
    genre: "",
    smartQuery: "1990-2009",
    covers: getGenreSampleCovers("rock", 4),
    palette: DAILY_MIX_PALETTES[4],
  });

  mixes.push({
    title: "Mix Aleatório Total",
    subtitle: "Seleção surpresa da biblioteca",
    eyebrow: "DESCOBERTA",
    genre: "",
    smartQuery: "",
    covers: getGenreSampleCovers("", 4),
    palette: DAILY_MIX_PALETTES[3],
  });

  grid.innerHTML = mixes
    .map(
      (m) => `
      <div
        class="home-mix-card"
        style="--mix-c1:${m.palette[0]};--mix-c2:${m.palette[1]};"
        data-mix-genre="${escapeHtml(m.genre)}"
        data-mix-smart="${escapeHtml(m.smartQuery)}"
        data-mix-title="${escapeHtml(m.title)}"
      >
        <div class="home-mix-art-wrap">
          ${renderMosaicHtml(m.covers, m.title)}
          <span class="home-mix-art-badge">${escapeHtml(m.eyebrow)}</span>
          <button type="button" class="home-pl-quick-play" title="Tocar ${escapeHtml(m.title)}" aria-label="Tocar ${escapeHtml(m.title)}">▶</button>
        </div>
        <div class="home-mix-title" title="${escapeHtml(m.title)}">${escapeHtml(m.title)}</div>
        <div class="home-mix-sub" title="${escapeHtml(m.subtitle)}">${escapeHtml(m.subtitle)}</div>
      </div>
    `
    )
    .join("");
}

function renderHomeQuickGrid() {
  const grid = document.getElementById("home-quick-grid");
  if (!grid) return;

  const tiles = [];
  const favs = loadFavoriteTracksFromStorage();
  tiles.push({
    kind: "favorites",
    title: "Músicas Curtidas",
    subtitle: `${favs.length} faixa(s)`,
    filename: FAVORITES_PLAYLIST_FILENAME,
  });

  const playlists = (state.homePlaylistSummaries || []).filter(
    (pl) => (pl.filename || "").toLowerCase() !== FAVORITES_PLAYLIST_FILENAME.toLowerCase()
  );
  for (const pl of playlists.slice(0, 4)) {
    tiles.push({
      kind: "playlist",
      title: pl.display_name,
      filename: pl.filename,
      mosaic: pl.mosaic_covers || [],
    });
  }

  const seenKeys = new Set(tiles.map((t) => t.title.toLowerCase()));
  const recent = loadRecentTracksFromStorage();
  for (const r of recent) {
    if (tiles.length >= 8) break;
    const cleanAlb = parseAlbumTitleAndYear(r.album || "").cleanTitle;
    if (cleanAlb && r.artist && !seenKeys.has(cleanAlb.toLowerCase())) {
      seenKeys.add(cleanAlb.toLowerCase());
      tiles.push({
        kind: "album",
        title: cleanAlb,
        artist: r.artist,
        album: r.album,
      });
    } else if (r.artist && !seenKeys.has(r.artist.toLowerCase())) {
      seenKeys.add(r.artist.toLowerCase());
      tiles.push({
        kind: "artist",
        title: r.artist,
        artist: r.artist,
      });
    }
  }

  for (const a of state.homeFeaturedArtists || state.catalog || []) {
    if (tiles.length >= 8) break;
    if (!a || !a.name || seenKeys.has(a.name.toLowerCase())) continue;
    seenKeys.add(a.name.toLowerCase());
    tiles.push({
      kind: "artist",
      title: a.name,
      artist: a.name,
    });
  }

  state.homeQuickItems = tiles.slice(0, 8);
  grid.innerHTML = state.homeQuickItems
    .map((item, idx) => {
      let thumbHtml = "";
      if (item.kind === "favorites") {
        thumbHtml = `<div class="liked-cover-art" aria-hidden="true">♥</div>`;
      } else if (item.kind === "playlist") {
        thumbHtml = renderMosaicHtml(item.mosaic, item.title);
      } else if (item.kind === "album") {
        thumbHtml = renderCoverHtml({ artist: item.artist, album: item.album, sizeClass: "cover-sm" });
      } else {
        thumbHtml = renderCoverHtml({ artist: item.artist, sizeClass: "cover-sm" });
      }
      return `
        <div class="home-quick-tile ${item.kind === "favorites" ? "liked-quick-tile" : ""}" data-quick-idx="${idx}" title="${escapeHtml(item.title)}">
          <div class="home-quick-thumb">${thumbHtml}</div>
          <div class="home-quick-title">${escapeHtml(item.title)}</div>
          <button type="button" class="home-quick-play" data-quick-play="${idx}" title="Tocar ${escapeHtml(item.title)}" aria-label="Tocar ${escapeHtml(item.title)}">▶</button>
        </div>
      `;
    })
    .join("");
}

function renderHomeBecauseYouListened() {
  const section = document.getElementById("home-because-section");
  const titleEl = document.getElementById("home-because-title");
  const grid = document.getElementById("home-because-grid");
  if (!section || !grid) return;

  const recent = loadRecentTracksFromStorage();
  const refArtist = state.player.artist || (recent[0] && recent[0].artist) || "";
  if (!refArtist || !state.catalog.length) {
    section.classList.add("hidden");
    return;
  }

  const refEntry = state.catalog.find((a) => a.name.toLowerCase() === refArtist.toLowerCase());
  const primaryGenre = refEntry && refEntry.genres && refEntry.genres.length ? refEntry.genres[0] : "";
  if (!primaryGenre) {
    section.classList.add("hidden");
    return;
  }

  const gLow = primaryGenre.toLowerCase();
  const related = state.catalog.filter(
    (a) =>
      a.name.toLowerCase() !== refArtist.toLowerCase() &&
      a.track_count > 0 &&
      (a.genres || []).some((g) => g.toLowerCase().includes(gLow) || gLow.includes(g.toLowerCase()))
  );

  if (!related.length) {
    section.classList.add("hidden");
    return;
  }

  const shuffled = [...related];
  for (let i = shuffled.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]];
  }
  const picks = shuffled.slice(0, 12);

  section.classList.remove("hidden");
  if (titleEl) {
    titleEl.textContent = `Mais de ${formatGenreLabel(primaryGenre)} (baseado em ${refArtist})`;
  }
  grid.innerHTML = picks
    .map((a) => {
      const originTag = a.country
        ? `<span class="badge ${a.nacional ? "badge-warn" : "badge-cyan"}">${escapeHtml(a.country)}</span>`
        : "";
      return `
        <div class="home-album-card" data-home-artist="${escapeHtml(a.name)}">
          <div class="home-album-cover-wrap">
            ${renderCoverHtml({ artist: a.name, sizeClass: "cover-md" })}
            <button type="button" class="home-pl-quick-play" data-play-artist-quick="${escapeHtml(a.name)}" title="Tocar ${escapeHtml(a.name)}" aria-label="Tocar ${escapeHtml(a.name)}">▶</button>
          </div>
          <div class="home-pl-title" title="${escapeHtml(a.name)}">${escapeHtml(a.name)}</div>
          <div class="home-pl-meta">${originTag} ${a.track_count} faixa(s)</div>
        </div>
      `;
    })
    .join("");
}

function renderHomeHiddenGems(forceReshuffle = false) {
  const section = document.getElementById("home-gems-section");
  const grid = document.getElementById("home-gems-grid");
  if (!section || !grid) return;

  if (!state.catalog.length) {
    section.classList.add("hidden");
    return;
  }

  if (forceReshuffle || !state.homeHiddenGems.length) {
    const recentArtists = new Set(loadRecentTracksFromStorage().map((t) => (t.artist || "").toLowerCase()));
    let pool = state.catalog.filter(
      (a) => a.track_count > 0 && a.track_count <= 14 && !recentArtists.has(a.name.toLowerCase())
    );
    if (pool.length < 6) {
      pool = state.catalog.filter((a) => a.track_count > 0 && !recentArtists.has(a.name.toLowerCase()));
    }
    if (!pool.length) pool = [...state.catalog];

    const copy = [...pool];
    for (let i = copy.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [copy[i], copy[j]] = [copy[j], copy[i]];
    }
    state.homeHiddenGems = copy.slice(0, 12);
  }

  section.classList.remove("hidden");
  grid.innerHTML = state.homeHiddenGems
    .map(
      (a) => `
      <div class="home-album-card" data-home-artist="${escapeHtml(a.name)}">
        <div class="home-album-cover-wrap">
          ${renderCoverHtml({ artist: a.name, sizeClass: "cover-md" })}
          <button type="button" class="home-pl-quick-play" data-play-artist-quick="${escapeHtml(a.name)}" title="Tocar ${escapeHtml(a.name)}" aria-label="Tocar ${escapeHtml(a.name)}">▶</button>
        </div>
        <div class="home-pl-title" title="${escapeHtml(a.name)}">${escapeHtml(a.name)}</div>
        <div class="home-pl-meta">${a.track_count} faixa(s) · pouco ouvido</div>
      </div>
    `
    )
    .join("");
}

async function playArtistQuick(artistName) {
  if (!artistName) return;
  try {
    let tree = state.expandedArtists.get(artistName);
    if (!tree) {
      tree = await apiFetch(`/api/catalog/artist/${encodeURIComponent(artistName)}`);
      state.expandedArtists.set(artistName, tree);
    }
    const tracks = [];
    for (const alb of tree.albums || []) {
      for (const t of alb.tracks || []) {
        tracks.push({
          path: t.path,
          title: formatTrackDisplayTitle(t.filename),
          artist: tree.artist || artistName,
          album: alb.album,
        });
      }
    }
    if (!tracks.length) {
      showToast(`Nenhuma faixa encontrada para ${artistName}.`, "warn");
      return;
    }
    playFromQueue(tracks, 0, tree.artist || artistName);
  } catch (err) {
    showToast(`Erro ao tocar ${artistName}: ${err.message}`, "error");
  }
}

async function loadHomeRandomAlbums() {
  const grid = document.getElementById("home-albums-grid");
  if (!grid) return;
  try {
    const res = await apiFetch("/api/catalog/albums/random?limit=18");
    const rawAlbums = res.albums || [];
    const recentAlbums = new Set(
      loadRecentTracksFromStorage().map((t) => `${(t.artist || "").toLowerCase()}|${(t.album || "").toLowerCase()}`)
    );
    const unplayed = rawAlbums.filter(
      (a) => !recentAlbums.has(`${(a.artist || "").toLowerCase()}|${(a.album || "").toLowerCase()}`)
    );
    state.homeRandomAlbums = (unplayed.length >= 6 ? unplayed : rawAlbums).slice(0, 14);
    renderHomeRandomAlbums();
  } catch {
    grid.innerHTML = `<div class="home-empty-card muted">Atualize o catálogo na aba Catálogo &amp; Drive para redescobrir seus álbuns.</div>`;
  }
}

function renderHomeRandomAlbums() {
  const grid = document.getElementById("home-albums-grid");
  if (!grid) return;
  const albums = state.homeRandomAlbums || [];
  if (!albums.length) {
    grid.innerHTML = `<div class="home-empty-card muted">Nenhum álbum encontrado no cache local.</div>`;
    return;
  }
  grid.innerHTML = albums
    .map((alb, idx) => {
      const { cleanTitle, year } = parseAlbumTitleAndYear(alb.album);
      const displayTitle = cleanTitle || alb.album;
      const metaSub = year ? `${alb.artist} · ${year}` : `${alb.artist} · ${alb.track_count} faixas`;
      return `
      <div class="home-album-card" data-home-album-idx="${idx}">
        <div class="home-album-cover-wrap">
          ${renderCoverHtml({ artist: alb.artist, album: alb.album, sizeClass: "cover-md" })}
          <button type="button" class="home-pl-quick-play" title="Tocar álbum ${escapeHtml(displayTitle)}" aria-label="Tocar álbum ${escapeHtml(displayTitle)}">▶</button>
        </div>
        <div class="home-pl-title" title="${escapeHtml(displayTitle)}">${escapeHtml(displayTitle)}</div>
        <div class="home-pl-meta" title="${escapeHtml(metaSub)}">${escapeHtml(metaSub)}</div>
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
                  <div class="pl-track-artist">${renderArtistLinkHtml(t.artist)}${t.album ? ` · ${renderAlbumLinkHtml(t.artist, t.album)}` : ""}</div>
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
const HOME_SEARCH_TRACK_LIMIT = 12;
const HOME_SEARCH_ARTIST_LIMIT = 8;
const HOME_SEARCH_PLAYLIST_LIMIT = 6;

function searchTracksInMemory(normQuery, limit = HOME_SEARCH_TRACK_LIMIT) {
  const tokens = normQuery.split(/\s+/).filter(Boolean);
  if (!tokens.length || !state.searchTrackIndex.length) {
    return { total: 0, items: [] };
  }
  const scored = [];
  for (let i = 0; i < state.searchTrackIndex.length; i += 1) {
    const item = state.searchTrackIndex[i];
    let matchedAll = true;
    for (let t = 0; t < tokens.length; t += 1) {
      if (!item.blob.includes(tokens[t])) {
        matchedAll = false;
        break;
      }
    }
    if (!matchedAll) continue;
    let rank = 3;
    if (item.titleNorm === normQuery) rank = 0;
    else if (item.titleNorm.startsWith(normQuery)) rank = 1;
    else if (item.titleNorm.includes(normQuery)) rank = 2;
    scored.push({ rank, item });
  }
  scored.sort((a, b) => a.rank - b.rank || a.item.title.localeCompare(b.item.title));
  return {
    total: scored.length,
    items: scored.slice(0, limit).map((entry) => entry.item),
  };
}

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

  const qNorm = normalizeSearchText(q);
  const qTokens = qNorm.split(/\s+/).filter(Boolean);

  const allMatchedArtists = state.catalog.filter((a) => {
    const nameNorm = a._normName || normalizeSearchText(a.name);
    const genresNorm = a._normGenres || (a.genres || []).map((g) => normalizeSearchText(g));
    return qTokens.every(
      (tok) => nameNorm.includes(tok) || genresNorm.some((g) => g.includes(tok))
    );
  });
  const matchedArtists = allMatchedArtists.slice(0, HOME_SEARCH_ARTIST_LIMIT);

  const matchedPlaylists = (state.homePlaylistSummaries || [])
    .filter((pl) => {
      const n = normalizeSearchText(`${pl.display_name || ""} ${pl.filename || ""}`);
      return qTokens.every((tok) => n.includes(tok));
    })
    .slice(0, HOME_SEARCH_PLAYLIST_LIMIT);

  resultsEl.classList.remove("hidden");

  let matchedTracks = [];
  let totalTracksFound = 0;
  if (state.searchTrackIndexLoaded) {
    const memRes = searchTracksInMemory(qNorm, HOME_SEARCH_TRACK_LIMIT);
    matchedTracks = memRes.items;
    totalTracksFound = memRes.total;
  } else {
    resultsEl.innerHTML = `<p class="muted" style="font-size:13px;">Buscando "${escapeHtml(q)}"...</p>`;
    try {
      const res = await apiFetch(`/api/catalog/tracks/search?q=${encodeURIComponent(q)}&limit=${HOME_SEARCH_TRACK_LIMIT}`);
      matchedTracks = res.items || [];
      totalTracksFound = res.total || matchedTracks.length;
    } catch {
      matchedTracks = [];
      totalTracksFound = 0;
    }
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
    const tracksLabel =
      totalTracksFound > matchedTracks.length
        ? `Faixas (${matchedTracks.length} de ${totalTracksFound})`
        : `Faixas (${matchedTracks.length})`;
    sections.push(`
      <div>
        <div class="home-search-group-title">${tracksLabel}</div>
        <div class="home-recent-grid">
          ${matchedTracks
            .map((t, idx) => {
              const isCurrent = state.player.path === t.path;
              const showPause = isCurrent && isPlayingNow;
              const isLoadingCurrent = isCurrent && state.player.isLoading;
              const isFav = favPaths.has(t.path);
              return `
                <div class="home-recent-item ${isCurrent ? "playing" : ""}" data-track-path="${escapeHtml(t.path)}" data-home-search-track="${idx}">
                  <div class="home-recent-left">
                    ${renderCoverHtml({ artist: t.artist, album: t.album, sizeClass: "cover-xs" })}
                    <div class="pl-track-text">
                      <div class="pl-track-title" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</div>
                      <div class="pl-track-artist">${renderArtistLinkHtml(t.artist)}${t.album ? ` · ${renderAlbumLinkHtml(t.artist, t.album)}` : ""}</div>
                    </div>
                  </div>
                  <div class="home-recent-actions">
                    <button type="button" class="btn-heart-mini ${isFav ? "is-fav" : ""}" data-fav-path="${escapeHtml(t.path)}" data-fav-title="${escapeHtml(t.title)}" data-fav-artist="${escapeHtml(t.artist)}" data-fav-album="${escapeHtml(t.album || "")}">${isFav ? "♥" : "♡"}</button>
                    <button type="button" class="btn-play-track ${showPause ? "is-playing" : ""} ${isLoadingCurrent ? "is-loading" : ""}">${showPause ? "❚❚" : "▶"}</button>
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
    const artistsLabel =
      allMatchedArtists.length > matchedArtists.length
        ? `Artistas (${matchedArtists.length} de ${allMatchedArtists.length})`
        : `Artistas (${matchedArtists.length})`;
    sections.push(`
      <div>
        <div class="home-search-group-title">${artistsLabel}</div>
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
  schedulePersistUiState({ recent_tracks: trimmed });
  renderHomeRecentTracks();
  renderHomeQuickGrid();
  renderHomeBecauseYouListened();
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
              <div class="pl-track-artist">${renderArtistLinkHtml(t.artist)}${t.album ? ` · ${renderAlbumLinkHtml(t.artist, t.album)}` : ""}</div>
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

function setHomePlaylistsStatus(message = "", showRetry = false) {
  const noteEl = document.getElementById("home-playlists-status");
  const retryBtn = document.getElementById("btn-home-playlists-retry");
  if (noteEl) {
    noteEl.textContent = message;
    noteEl.classList.toggle("hidden", !message);
  }
  if (retryBtn) {
    retryBtn.classList.toggle("hidden", !showRetry);
  }
}

function loadCachedHomePlaylistsFromBrowser() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY_PLAYLISTS_CACHE);
    const parsed = JSON.parse(raw || "[]");
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function saveCachedHomePlaylistsToBrowser(items) {
  try {
    localStorage.setItem(STORAGE_KEY_PLAYLISTS_CACHE, JSON.stringify(items || []));
  } catch {
    // ignore
  }
}

async function loadHomePlaylists(forceRefresh = false, { silent = false } = {}) {
  const grid = document.getElementById("home-playlists-grid");
  if (!grid) return;

  // Renderiza imediatamente o cache local do navegador + card Músicas Curtidas antes da rede
  if (!state.homePlaylistSummaries.length) {
    const localCached = loadCachedHomePlaylistsFromBrowser();
    if (localCached.length) {
      state.homePlaylistSummaries = localCached;
    }
    renderHomePlaylists();
  }

  try {
    const qs = forceRefresh ? "?refresh=true" : "";
    const res = await apiFetch(`/api/playlists/summary${qs}`);
    const playlists = res.playlists || [];
    state.homePlaylistSummaries = playlists;
    saveCachedHomePlaylistsToBrowser(playlists);
    renderHomePlaylists();

    if (res.stale) {
      setHomePlaylistsStatus("Cache local · Drive demorou a responder", true);
    } else {
      setHomePlaylistsStatus("", false);
    }

    // Se veio do cache local do servidor na abertura, sincroniza silenciosamente em background
    if (res.from_cache && !forceRefresh && !silent) {
      loadHomePlaylists(true, { silent: true });
    }
  } catch (err) {
    renderHomePlaylists();
    setHomePlaylistsStatus("Usando cache local (Drive indisponível)", true);
    if (!silent && !state.homePlaylistSummaries.length) {
      showToast(`Não foi possível atualizar playlists do Drive: ${err.message}`, "warn");
    }
  }
}

function renderHomePlaylists() {
  const grid = document.getElementById("home-playlists-grid");
  if (!grid) return;

  const favs = loadFavoriteTracksFromStorage();
  const likedCardHtml = `
    <div class="home-pl-card liked-card" data-home-pl="${FAVORITES_PLAYLIST_FILENAME}">
      <div class="home-pl-cover-wrap">
        <div class="liked-cover-art" aria-hidden="true">♥</div>
        <button
          type="button"
          class="home-pl-quick-play"
          data-home-pl-play="${FAVORITES_PLAYLIST_FILENAME}"
          title="Tocar Músicas Curtidas"
          aria-label="Tocar Músicas Curtidas"
        >▶</button>
      </div>
      <div class="home-pl-title">Músicas Curtidas</div>
      <div class="home-pl-meta">${favs.length} faixa(s) salvas</div>
    </div>
  `;

  const items = (state.homePlaylistSummaries || []).filter(
    (pl) => (pl.filename || "").toLowerCase() !== FAVORITES_PLAYLIST_FILENAME.toLowerCase()
  );

  const remoteCardsHtml = items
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

  grid.innerHTML = likedCardHtml + remoteCardsHtml;
  renderHomeQuickGrid();
}

function renderHomeFeaturedArtists(forceReshuffle = false) {
  const grid = document.getElementById("home-artists-grid");
  if (!grid) return;

  if (!state.catalog.length) {
    grid.innerHTML = `<div class="home-empty-card muted">Atualize o catálogo na aba Catálogo &amp; Drive para explorar seus artistas.</div>`;
    return;
  }

  if (forceReshuffle || !state.homeFeaturedArtists.length) {
    const pool = state.catalog.filter((a) => a.track_count > 0);
    const source = pool.length >= 12 ? [...pool] : [...state.catalog];
    for (let i = source.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [source[i], source[j]] = [source[j], source[i]];
    }
    state.homeFeaturedArtists = source.slice(0, 18);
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
  const cleanName = String(artistName || "").trim();
  if (!cleanName) return;

  // Fecha overlays abertos antes de navegar para o Catálogo
  if (typeof closeTrackContextMenu === "function") closeTrackContextMenu();
  if (typeof toggleQueueDrawer === "function" && state.player.queueOpen) toggleQueueDrawer(false);
  if (typeof toggleNowPlayingPanel === "function" && state.player.nowPlayingOpen) toggleNowPlayingPanel(false);
  if (typeof toggleFullscreenPlayer === "function" && state.player.fullscreenOpen) toggleFullscreenPlayer(false);
  if (typeof closeAlbumPage === "function" && state.activeAlbum) closeAlbumPage({ openArtist: false });

  const exactEntry =
    state.catalog.find((a) => a.name === cleanName) ||
    state.catalog.find((a) => a.name.toLowerCase() === cleanName.toLowerCase());
  const resolvedName = exactEntry ? exactEntry.name : cleanName;

  switchTab("catalog");
  const searchInput = document.getElementById("catalog-search");
  const originSelect = document.getElementById("catalog-origin-filter");
  if (searchInput) searchInput.value = resolvedName;
  if (originSelect) originSelect.value = "todos";
  renderCatalogList();

  const listEl = document.getElementById("catalog-artist-list");
  const targetItem =
    Array.from(listEl.querySelectorAll(".artist-item")).find((el) => el.dataset.artist === resolvedName) ||
    Array.from(listEl.querySelectorAll(".artist-item")).find(
      (el) => (el.dataset.artist || "").toLowerCase() === resolvedName.toLowerCase()
    );
  if (!targetItem) return;

  const finalArtist = targetItem.dataset.artist || resolvedName;
  targetItem.classList.add("open");
  const detailsEl = targetItem.querySelector(".artist-details");
  detailsEl.classList.remove("hidden");
  if (state.expandedArtists.has(finalArtist)) {
    detailsEl.innerHTML = renderArtistDetailsHtml(state.expandedArtists.get(finalArtist));
  } else {
    detailsEl.innerHTML = `<p class="muted">Carregando faixas de ${escapeHtml(finalArtist)}...</p>`;
    try {
      const tree = await apiFetch(`/api/catalog/artist/${encodeURIComponent(finalArtist)}`);
      state.expandedArtists.set(finalArtist, tree);
      detailsEl.innerHTML = renderArtistDetailsHtml(tree);
    } catch (err) {
      detailsEl.innerHTML = `<p class="danger-text">Erro: ${escapeHtml(err.message)}</p>`;
    }
  }
  targetItem.scrollIntoView({ behavior: "smooth", block: "start" });
}

document.addEventListener("click", (e) => {
  const artistLink = e.target.closest(".artist-link[data-open-artist]");
  if (artistLink) {
    e.preventDefault();
    e.stopPropagation();
    openArtistInCatalog(artistLink.dataset.openArtist);
    return;
  }
  const albumLink = e.target.closest(".album-link[data-open-album-artist][data-open-album-name]");
  if (albumLink) {
    e.preventDefault();
    e.stopPropagation();
    openAlbumPage(albumLink.dataset.openAlbumArtist, albumLink.dataset.openAlbumName);
  }
}, true);

document.querySelectorAll("[data-home-go]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const dest = btn.dataset.homeGo;
    switchTab(dest);
    if (dest === "playlists") {
      switchPlaylistMode("edit");
    }
  });
});

document.getElementById("btn-home-playlists-retry").addEventListener("click", () => {
  setHomePlaylistsStatus("Atualizando playlists...", false);
  loadHomePlaylists(true, { silent: false });
});

document.getElementById("btn-home-open-favorites-pl").addEventListener("click", () => {
  switchTab("playlists");
  switchPlaylistMode("edit");
  openExistingPlaylist(FAVORITES_PLAYLIST_FILENAME);
});

document.getElementById("home-quick-grid").addEventListener("click", async (e) => {
  const playBtn = e.target.closest("[data-quick-play]");
  const tile = e.target.closest("[data-quick-idx]");
  if (!tile) return;
  const idx = parseInt(tile.dataset.quickIdx, 10);
  const item = state.homeQuickItems[idx];
  if (!item) return;

  if (playBtn) {
    e.stopPropagation();
    if (item.kind === "favorites") {
      const favs = loadFavoriteTracksFromStorage();
      if (!favs.length) return showToast("Curta algumas músicas primeiro!", "warn");
      playFromQueue(favs, 0, "Músicas Curtidas");
    } else if (item.kind === "playlist") {
      try {
        const res = await apiFetch(`/api/playlists/remote/${encodeURIComponent(item.filename)}`);
        const tracks = res.tracks || [];
        if (!tracks.length) return showToast("Esta playlist está vazia.", "warn");
        playFromQueue(tracks, 0, res.display_name || item.title);
      } catch (err) {
        showToast(`Erro ao tocar playlist: ${err.message}`, "error");
      }
    } else if (item.kind === "album") {
      try {
        let tree = state.expandedArtists.get(item.artist);
        if (!tree) {
          tree = await apiFetch(`/api/catalog/artist/${encodeURIComponent(item.artist)}`);
          state.expandedArtists.set(item.artist, tree);
        }
        const found = (tree.albums || []).find(
          (a) => a.album === item.album || a.album.toLowerCase() === (item.album || "").toLowerCase()
        );
        if (found && found.tracks && found.tracks.length) {
          playFromQueue(
            found.tracks.map((t) => ({
              path: t.path,
              title: formatTrackDisplayTitle(t.filename),
              artist: tree.artist || item.artist,
              album: found.album,
            })),
            0,
            `${item.artist} · ${item.title}`,
            { forceSequential: true }
          );
        }
      } catch (err) {
        showToast(`Erro ao tocar álbum: ${err.message}`, "error");
      }
    } else if (item.kind === "artist") {
      playArtistQuick(item.artist);
    }
    return;
  }

  if (item.kind === "favorites" || item.kind === "playlist") {
    switchTab("playlists");
    switchPlaylistMode("edit");
    openExistingPlaylist(item.filename);
  } else if (item.kind === "album") {
    openAlbumPage(item.artist, item.album);
  } else if (item.kind === "artist") {
    openArtistInCatalog(item.artist);
  }
});

document.getElementById("btn-home-shuffle-gems").addEventListener("click", () => {
  renderHomeHiddenGems(true);
});

["home-because-grid", "home-gems-grid"].forEach((id) => {
  document.getElementById(id).addEventListener("click", (e) => {
    const playArtBtn = e.target.closest("[data-play-artist-quick]");
    if (playArtBtn) {
      e.stopPropagation();
      playArtistQuick(playArtBtn.dataset.playArtistQuick);
      return;
    }
    const card = e.target.closest("[data-home-artist]");
    if (card) {
      openArtistInCatalog(card.dataset.homeArtist);
    }
  });
});

document.getElementById("home-mixes-grid").addEventListener("click", async (e) => {
  const card = e.target.closest(".home-mix-card");
  if (!card) return;
  const genre = card.dataset.mixGenre || "";
  const smartQuery = card.dataset.mixSmart || "";
  const label = card.dataset.mixTitle || "Mix Rápido";
  try {
    let items = [];
    if (smartQuery) {
      const res = await apiFetch("/api/playlists/smart-preview", {
        method: "POST",
        body: JSON.stringify({ query: smartQuery, limit: 80 }),
      });
      items = res.tracks || [];
    } else {
      const qs = genre ? `?limit=50&genre=${encodeURIComponent(genre)}` : "?limit=50";
      const res = await apiFetch(`/api/catalog/tracks/random${qs}`);
      items = res.items || [];
    }
    if (!items.length) {
      showToast(`Nenhuma faixa disponível para ${label}.`, "warn");
      return;
    }
    playFromQueue(
      items.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
      0,
      label,
      { forceShuffle: true }
    );
    showToast(`Tocando ${label} (${items.length} faixas)!`);
  } catch (err) {
    showToast(`Erro ao iniciar ${label}: ${err.message}`, "error");
  }
});

document.getElementById("btn-home-shuffle-albums").addEventListener("click", loadHomeRandomAlbums);

document.getElementById("home-albums-grid").addEventListener("click", (e) => {
  const card = e.target.closest("[data-home-album-idx]");
  if (!card) return;
  const idx = parseInt(card.dataset.homeAlbumIdx, 10);
  const alb = state.homeRandomAlbums[idx];
  if (!alb || !alb.tracks || !alb.tracks.length) return;
  if (e.target.closest(".home-pl-quick-play")) {
    e.stopPropagation();
    playFromQueue(
      alb.tracks.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
      0,
      `${alb.artist} · ${alb.album}`,
      { forceSequential: true }
    );
    return;
  }
  openAlbumPage(alb.artist, alb.album);
});

document.getElementById("home-playlists-grid").addEventListener("click", async (e) => {
  const playBtn = e.target.closest("[data-home-pl-play]");
  if (playBtn) {
    e.stopPropagation();
    const filename = playBtn.dataset.homePlPlay;
    if (filename.toLowerCase() === FAVORITES_PLAYLIST_FILENAME.toLowerCase()) {
      const favs = loadFavoriteTracksFromStorage();
      if (!favs.length) {
        showToast("Você ainda não curtiu nenhuma música. Clique no ♡ no player!", "warn");
        return;
      }
      playFromQueue(
        favs.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
        0,
        "Músicas Curtidas"
      );
      return;
    }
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
  homeSearchTimer = setTimeout(() => runHomeGlobalSearch(q), 150);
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
      const chosen = state.homeSearchTracks[idx];
      if (state.player.shuffle) {
        playSearchTrackWithSmartQueue({
          path: chosen.path,
          title: chosen.title,
          artist: chosen.artist,
          album: chosen.album,
        });
      } else {
        playFromQueue(
          state.homeSearchTracks.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
          idx,
          "Busca"
        );
      }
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
  schedulePersistUiState({ recent_tracks: [] });
  renderHomeRecentTracks();
  renderHomeQuickGrid();
  renderHomeBecauseYouListened();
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
  const qNorm = normalizeSearchText(document.getElementById("catalog-search").value);
  const qTokens = qNorm ? qNorm.split(/\s+/).filter(Boolean) : [];
  const origin = document.getElementById("catalog-origin-filter").value;

  return state.catalog.filter((a) => {
    if (origin === "internacional" && a.nacional === true) return false;
    if (origin === "nacional" && a.nacional !== true) return false;
    if (!qTokens.length) return true;
    const nameNorm = a._normName || normalizeSearchText(a.name);
    const genresNorm = a._normGenres || (a.genres || []).map((g) => normalizeSearchText(g));
    return qTokens.every(
      (tok) => nameNorm.includes(tok) || genresNorm.some((g) => g.includes(tok))
    );
  });
}

function applyCatalogViewPreference(viewMode) {
  state.catalogView = viewMode === "grade" ? "grade" : "lista";
  try {
    localStorage.setItem(STORAGE_KEY_CATALOG_VIEW, state.catalogView);
  } catch {
    // ignore storage errors
  }
  schedulePersistUiState({ catalog_view: state.catalogView });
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
  const visibleSlice = filtered.slice(0, state.catalogRenderLimit);
  const remainingCount = filtered.length - visibleSlice.length;

  const cardsHtml = visibleSlice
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

  const loadMoreHtml =
    remainingCount > 0
      ? `<div class="catalog-load-more-wrap"><button type="button" class="btn btn-secondary" id="btn-catalog-load-more">Mostrar mais artistas (+${remainingCount} restantes)</button></div>`
      : "";

  listEl.innerHTML = cardsHtml + loadMoreHtml;
}

function setArtistAlbumsViewPreference(viewMode) {
  state.artistAlbumsView = viewMode === "lista" ? "lista" : "grade";
  try {
    localStorage.setItem(STORAGE_KEY_ARTIST_ALBUMS_VIEW, state.artistAlbumsView);
  } catch {
    // ignore storage errors
  }
  schedulePersistUiState({ artist_albums_view: state.artistAlbumsView });
  document.querySelectorAll("#catalog-artist-list .artist-item.open").forEach((item) => {
    const artistName = item.dataset.artist;
    const detailsEl = item.querySelector(".artist-details");
    if (detailsEl && state.expandedArtists.has(artistName)) {
      detailsEl.innerHTML = renderArtistDetailsHtml(state.expandedArtists.get(artistName));
    }
  });
}

function renderArtistDetailsHtml(tree) {
  if (!tree) return `<p class="muted">Carregando álbuns e faixas...</p>`;
  if (!tree.albums || !tree.albums.length) {
    return `<p class="muted">Nenhuma faixa de áudio encontrada nesta pasta.</p>`;
  }

  const viewMode = state.artistAlbumsView === "lista" ? "lista" : "grade";
  const toolbarHtml = `
    <div class="artist-albums-toolbar">
      <div class="artist-albums-toolbar-left">
        <span class="artist-albums-summary">Discografia · ${tree.albums.length} álbum(ns) · ${tree.total_tracks} faixa(s)</span>
        <div class="artist-albums-play-actions">
          <button type="button" class="btn btn-primary btn-xs" data-artist-play-all="${escapeHtml(tree.artist)}" title="Reproduzir todas as faixas de ${escapeHtml(tree.artist)}">▶ Tocar artista</button>
          <button type="button" class="btn btn-secondary btn-xs" data-artist-shuffle-all="${escapeHtml(tree.artist)}" title="Tocar todas as faixas de ${escapeHtml(tree.artist)} em modo aleatório">🔀 Aleatório</button>
        </div>
      </div>
      <div class="view-toggle" role="group" aria-label="Modo de visualização dos álbuns">
        <button type="button" class="view-toggle-btn ${viewMode === "lista" ? "active" : ""}" data-albums-view="lista" title="Álbuns em lista">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/></svg>
          <span>Lista</span>
        </button>
        <button type="button" class="view-toggle-btn ${viewMode === "grade" ? "active" : ""}" data-albums-view="grade" title="Álbuns em grade">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></svg>
          <span>Grade</span>
        </button>
      </div>
    </div>
  `;

  if (viewMode === "grade") {
    const cardsHtml = tree.albums
      .map((alb) => {
        const { year: parsedYear, cleanTitle } = parseAlbumTitleAndYear(alb.album);
        const year = getKnownAlbumYear(tree.artist, alb.album, alb.year || parsedYear);
        const displayTitle = cleanTitle || alb.album;
        const countLabel = alb.count === 1 ? "1 faixa" : `${alb.count} faixas`;
        const metaLine = year ? `${year} · ${countLabel}` : countLabel;
        return `
          <div
            class="artist-album-card"
            data-open-album-card="1"
            data-open-album-artist="${escapeHtml(tree.artist)}"
            data-open-album-name="${escapeHtml(alb.album)}"
          >
            <div class="artist-album-cover-wrap">
              ${renderCoverHtml({ artist: tree.artist, album: alb.album, sizeClass: "cover-md" })}
              <button
                type="button"
                class="home-pl-quick-play"
                data-play-album-artist="${escapeHtml(tree.artist)}"
                data-play-album-name="${escapeHtml(alb.album)}"
                title="Tocar ${escapeHtml(displayTitle)}"
                aria-label="Tocar álbum ${escapeHtml(displayTitle)}"
              >▶</button>
            </div>
            <div class="artist-album-card-title" title="${escapeHtml(displayTitle)}">${escapeHtml(displayTitle)}</div>
            <div class="artist-album-card-meta">${escapeHtml(metaLine)}</div>
          </div>
        `;
      })
      .join("");
    return `${toolbarHtml}<div class="artist-albums-grid">${cardsHtml}</div>`;
  }

  const audioEl = document.getElementById("mini-player-audio");
  const isPlayingNow = audioEl && !audioEl.paused && !audioEl.ended;

  const listHtml = tree.albums
    .map((alb) => {
      const albumCover = renderCoverHtml({
        artist: tree.artist,
        album: alb.album,
        sizeClass: "cover-xs",
      });
      return `
      <div class="album-block">
        <div
          class="album-header album-header-clickable"
          data-open-album-card="1"
          data-open-album-artist="${escapeHtml(tree.artist)}"
          data-open-album-name="${escapeHtml(alb.album)}"
          title="Abrir página do álbum ${escapeHtml(alb.album)}"
        >
          ${albumCover}
          <div class="album-title">${escapeHtml(alb.album)} (${alb.count})</div>
        </div>
        ${alb.tracks
          .map((t) => {
            const isCurrent = state.player.path === t.path;
            const showPause = isCurrent && isPlayingNow;
            return `
            <div
              class="track-row ${isCurrent ? "playing" : ""}"
              data-track-path="${escapeHtml(t.path)}"
              data-track-title="${escapeHtml(formatTrackDisplayTitle(t.filename))}"
              data-track-artist="${escapeHtml(tree.artist)}"
              data-track-album="${escapeHtml(alb.album)}"
            >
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

  return toolbarHtml + listHtml;
}

function formatTotalAlbumDuration(tracks) {
  if (!tracks || !tracks.length) return "";
  let knownSum = 0;
  let knownCount = 0;
  for (const t of tracks) {
    const d = state.trackDurations[(t.path || "").toLowerCase()];
    if (Number.isFinite(d) && d > 0) {
      knownSum += d;
      knownCount += 1;
    }
  }
  const isExact = knownCount === tracks.length;
  const totalSec = isExact ? knownSum : knownSum + (tracks.length - knownCount) * 210;
  const totalMins = Math.max(1, Math.round(totalSec / 60));
  if (totalMins >= 60) {
    const h = Math.floor(totalMins / 60);
    const m = totalMins % 60;
    return `${isExact ? "" : "~"}${h} h ${m} min`;
  }
  return `${isExact ? "" : "~"}${totalMins} min`;
}

function syncAlbumPageFavButton() {
  const alb = state.activeAlbum;
  const iconEl = document.getElementById("btn-album-fav-icon");
  const labelEl = document.getElementById("btn-album-fav-label");
  if (!alb || !iconEl || !labelEl) return;
  const favPaths = new Set(loadFavoriteTracksFromStorage().map((t) => (t.path || "").toLowerCase()));
  const allFav = alb.tracks.length > 0 && alb.tracks.every((t) => favPaths.has((t.path || "").toLowerCase()));
  iconEl.textContent = allFav ? "♥" : "♡";
  iconEl.style.color = allFav ? "var(--accent)" : "";
  labelEl.textContent = allFav ? "Álbum curtido" : "Curtir álbum";
}

function syncAlbumPagePlayButton() {
  const alb = state.activeAlbum;
  const btn = document.getElementById("btn-album-play");
  const iconEl = document.getElementById("btn-album-play-icon");
  if (!alb || !btn || !iconEl) return;
  const isPlayingNow = !mpAudio.paused && !mpAudio.ended && Boolean(state.player.path);
  const albumPaths = new Set(alb.tracks.map((t) => (t.path || "").toLowerCase()));
  const playingThisAlbum = isPlayingNow && albumPaths.has((state.player.path || "").toLowerCase());
  btn.classList.toggle("is-playing", playingThisAlbum);
  iconEl.textContent = playingThisAlbum ? "❚❚" : "▶";
  btn.title = playingThisAlbum ? "Pausar álbum" : "Tocar álbum em sequência";
}

function renderAlbumPage() {
  const alb = state.activeAlbum;
  const pageView = document.getElementById("album-page-view");
  const mainView = document.getElementById("catalog-main-view");
  if (!alb || !pageView || !mainView) return;

  mainView.classList.add("hidden");
  pageView.classList.remove("hidden");

  const [c1, c2] = getCoverPalette(`${alb.artist}|${alb.album}`);
  const coverUrl = buildCoverUrl(alb.artist, alb.album);
  const initials = getInitials(alb.cleanTitle || alb.album || alb.artist);

  const heroEl = document.getElementById("album-hero");
  const heroBgEl = document.getElementById("album-hero-bg");
  const heroCoverEl = document.getElementById("album-hero-cover");
  const heroInitEl = document.getElementById("album-hero-initials");
  const heroImgEl = document.getElementById("album-hero-img");

  if (heroEl) {
    heroEl.style.setProperty("--alb-bg-1", c1);
    heroEl.style.setProperty("--alb-bg-2", c2);
  }
  if (heroCoverEl) {
    heroCoverEl.style.setProperty("--cover-bg-1", c1);
    heroCoverEl.style.setProperty("--cover-bg-2", c2);
  }
  if (heroInitEl) heroInitEl.textContent = initials;
  if (heroImgEl) {
    heroImgEl.classList.remove("loaded", "error");
    heroImgEl.onload = () => {
      heroImgEl.classList.add("loaded");
    };
    heroImgEl.onerror = () => {
      heroImgEl.classList.add("error");
    };
    heroImgEl.src = coverUrl;
  }

  document.getElementById("album-hero-eyebrow").textContent = alb.tracks.length === 1 ? "SINGLE" : "ÁLBUM";
  document.getElementById("album-page-title").textContent = alb.cleanTitle || alb.album;

  const countText = alb.tracks.length === 1 ? "1 música" : `${alb.tracks.length} músicas`;
  const durText = formatTotalAlbumDuration(alb.tracks);
  const metaParts = [
    `<span class="album-hero-artist-chip">${renderCoverHtml({ artist: alb.artist, sizeClass: "cover-xs" })}${renderArtistLinkHtml(alb.artist)}</span>`,
  ];
  if (alb.year) metaParts.push(`<span>${escapeHtml(alb.year)}</span>`);
  metaParts.push(`<span>${escapeHtml(countText)}</span>`);
  if (durText) metaParts.push(`<span>${escapeHtml(durText)}</span>`);
  document.getElementById("album-page-meta").innerHTML = metaParts.join(" · ");

  const backBtn = document.getElementById("btn-album-back");
  if (backBtn) backBtn.textContent = `← Voltar para ${alb.artist}`;

  const listEl = document.getElementById("album-tracks-list");
  const isPlayingNow = !mpAudio.paused && !mpAudio.ended;
  const favPaths = new Set(loadFavoriteTracksFromStorage().map((t) => (t.path || "").toLowerCase()));

  listEl.innerHTML = alb.tracks
    .map((t, idx) => {
      const isCurrent = state.player.path === t.path;
      const showPause = isCurrent && isPlayingNow;
      const isFav = favPaths.has((t.path || "").toLowerCase());
      const cachedDur = state.trackDurations[(t.path || "").toLowerCase()];
      const durDisplay = Number.isFinite(cachedDur) && cachedDur > 0 ? formatDuration(cachedDur) : "—";
      return `
        <div
          class="album-track-row ${isCurrent ? "playing" : ""}"
          data-album-track-idx="${idx}"
          data-track-path="${escapeHtml(t.path)}"
          data-track-title="${escapeHtml(t.title)}"
          data-track-artist="${escapeHtml(t.artist)}"
          data-track-album="${escapeHtml(t.album)}"
        >
          <div class="album-track-num-cell">
            <span class="album-track-num">${idx + 1}</span>
            <button
              type="button"
              class="btn-play-track ${showPause ? "is-playing" : ""}"
              data-album-play-idx="${idx}"
              title="${showPause ? "Pausar" : "Tocar"}"
              aria-label="Tocar ${escapeHtml(t.title)}"
            >${showPause ? "❚❚" : "▶"}</button>
          </div>
          <div class="album-track-title-col">
            <div class="album-track-title" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</div>
            <div class="album-track-sub">${renderArtistLinkHtml(t.artist)}</div>
          </div>
          <div class="album-track-fav-col">
            <button
              type="button"
              class="btn-heart-mini ${isFav ? "is-fav" : ""}"
              data-fav-path="${escapeHtml(t.path)}"
              data-fav-title="${escapeHtml(t.title)}"
              data-fav-artist="${escapeHtml(t.artist)}"
              data-fav-album="${escapeHtml(t.album)}"
              title="${isFav ? "Remover de Músicas Curtidas" : "Adicionar a Músicas Curtidas"}"
            >${isFav ? "♥" : "♡"}</button>
          </div>
          <div class="album-track-dur-col">${escapeHtml(durDisplay)}</div>
        </div>
      `;
    })
    .join("");

  syncAlbumPageFavButton();
  syncAlbumPagePlayButton();
}

function closeAlbumPage({ openArtist = false } = {}) {
  const prevArtist = state.activeAlbum ? state.activeAlbum.artist : "";
  state.activeAlbum = null;
  const pageView = document.getElementById("album-page-view");
  const mainView = document.getElementById("catalog-main-view");
  if (pageView) pageView.classList.add("hidden");
  if (mainView) mainView.classList.remove("hidden");
  if (openArtist && prevArtist) {
    openArtistInCatalog(prevArtist);
  }
}

async function openAlbumPage(artistName, albumName) {
  const cleanArtist = String(artistName || "").trim();
  const cleanAlbum = String(albumName || "").trim();
  if (!cleanArtist || !cleanAlbum) return;

  // Fecha overlays abertos antes de navegar
  if (typeof closeTrackContextMenu === "function") closeTrackContextMenu();
  if (typeof toggleQueueDrawer === "function" && state.player.queueOpen) toggleQueueDrawer(false);
  if (typeof toggleNowPlayingPanel === "function" && state.player.nowPlayingOpen) toggleNowPlayingPanel(false);
  if (typeof toggleFullscreenPlayer === "function" && state.player.fullscreenOpen) toggleFullscreenPlayer(false);

  const exactEntry =
    state.catalog.find((a) => a.name === cleanArtist) ||
    state.catalog.find((a) => a.name.toLowerCase() === cleanArtist.toLowerCase());
  const resolvedArtist = exactEntry ? exactEntry.name : cleanArtist;

  switchTab("catalog");
  const pageView = document.getElementById("album-page-view");
  const mainView = document.getElementById("catalog-main-view");
  if (mainView) mainView.classList.add("hidden");
  if (pageView) pageView.classList.remove("hidden");
  document.getElementById("album-page-title").textContent = parseAlbumTitleAndYear(cleanAlbum).cleanTitle || cleanAlbum;
  document.getElementById("album-page-meta").innerHTML = `<span class="muted">Carregando faixas de ${escapeHtml(resolvedArtist)}...</span>`;
  document.getElementById("album-tracks-list").innerHTML = `<p class="muted" style="padding:16px;">Carregando faixas...</p>`;

  try {
    let tree = state.expandedArtists.get(resolvedArtist);
    if (!tree) {
      tree = await apiFetch(`/api/catalog/artist/${encodeURIComponent(resolvedArtist)}`);
      state.expandedArtists.set(resolvedArtist, tree);
    }
    const albums = tree.albums || [];
    const targetLow = cleanAlbum.toLowerCase();
    const targetCleanLow = parseAlbumTitleAndYear(cleanAlbum).cleanTitle.toLowerCase();
    const found =
      albums.find((a) => a.album === cleanAlbum) ||
      albums.find((a) => a.album.toLowerCase() === targetLow) ||
      albums.find((a) => parseAlbumTitleAndYear(a.album).cleanTitle.toLowerCase() === targetCleanLow);

    if (!found) {
      showToast(`Álbum '${cleanAlbum}' não encontrado em ${resolvedArtist}.`, "warn");
      closeAlbumPage({ openArtist: false });
      openArtistInCatalog(resolvedArtist);
      return;
    }

    const { year: parsedYear, cleanTitle } = parseAlbumTitleAndYear(found.album);
    const resolvedArtName = tree.artist || resolvedArtist;
    const knownYear = getKnownAlbumYear(resolvedArtName, found.album, found.year || parsedYear);
    state.activeAlbum = {
      artist: resolvedArtName,
      album: found.album,
      cleanTitle: cleanTitle || found.album,
      year: knownYear,
      tracks: (found.tracks || []).map((t) => ({
        path: t.path,
        filename: t.filename,
        title: formatTrackDisplayTitle(t.filename),
        artist: resolvedArtName,
        album: found.album,
      })),
    };
    renderAlbumPage();
    if (!knownYear) {
      resolveAlbumYearAsync(resolvedArtName, found.album);
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  } catch (err) {
    showToast(`Erro ao carregar álbum: ${err.message}`, "error");
    closeAlbumPage({ openArtist: false });
  }
}

document.getElementById("btn-album-back").addEventListener("click", () => {
  closeAlbumPage({ openArtist: true });
});

document.getElementById("btn-album-play").addEventListener("click", () => {
  const alb = state.activeAlbum;
  if (!alb || !alb.tracks.length) return;
  const albumPaths = new Set(alb.tracks.map((t) => (t.path || "").toLowerCase()));
  if (state.player.path && albumPaths.has(state.player.path.toLowerCase()) && mpAudio.src && !state.player.needsInitialLoad) {
    mpPlayBtn.click();
    return;
  }
  playFromQueue(
    alb.tracks.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
    0,
    `${alb.artist} · ${alb.cleanTitle}`,
    { forceSequential: true }
  );
});

document.getElementById("btn-album-shuffle").addEventListener("click", () => {
  const alb = state.activeAlbum;
  if (!alb || !alb.tracks.length) return;
  playFromQueue(
    alb.tracks.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
    0,
    `${alb.artist} · ${alb.cleanTitle}`,
    { forceShuffle: true }
  );
});

document.getElementById("btn-album-queue-all").addEventListener("click", () => {
  const alb = state.activeAlbum;
  if (!alb || !alb.tracks.length) return;
  alb.tracks.forEach((t) => {
    addTrackToQueue({ path: t.path, title: t.title, artist: t.artist, album: t.album }, { silent: true });
  });
  showToast(`${alb.tracks.length} faixa(s) de '${alb.cleanTitle}' adicionadas à fila!`);
});

document.getElementById("btn-album-fav-all").addEventListener("click", async () => {
  const alb = state.activeAlbum;
  if (!alb || !alb.tracks.length) return;
  const favs = [...loadFavoriteTracksFromStorage()];
  const favSet = new Set(favs.map((t) => (t.path || "").toLowerCase()));
  const allFav = alb.tracks.every((t) => favSet.has((t.path || "").toLowerCase()));

  let nextTracks;
  if (allFav) {
    const albSet = new Set(alb.tracks.map((t) => (t.path || "").toLowerCase()));
    nextTracks = favs.filter((t) => !albSet.has((t.path || "").toLowerCase()));
  } else {
    const toAdd = alb.tracks.filter((t) => !favSet.has((t.path || "").toLowerCase()));
    nextTracks = [...toAdd, ...favs];
  }

  saveFavoriteTracksToStorage(nextTracks);
  renderHomePlaylists();
  renderHomeFavorites();
  renderRemotePlaylistsCards();
  syncFavoriteButtons();
  try {
    await apiFetch("/api/favorites", {
      method: "PUT",
      body: JSON.stringify({ tracks: nextTracks.map((t) => t.path) }),
    });
  } catch {
    // mantem localmente
  }
  showToast(
    allFav
      ? `Faixas de '${alb.cleanTitle}' removidas de Músicas Curtidas.`
      : `Todas as faixas de '${alb.cleanTitle}' adicionadas a Músicas Curtidas ♥`
  );
});

document.getElementById("album-tracks-list").addEventListener("click", (e) => {
  const alb = state.activeAlbum;
  if (!alb) return;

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

  const playBtn = e.target.closest("[data-album-play-idx]");
  if (playBtn) {
    const idx = parseInt(playBtn.dataset.albumPlayIdx, 10);
    if (Number.isInteger(idx) && idx >= 0 && idx < alb.tracks.length) {
      playFromQueue(
        alb.tracks.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
        idx,
        `${alb.artist} · ${alb.cleanTitle}`,
        { forceSequential: true }
      );
    }
    return;
  }

  const row = e.target.closest(".album-track-row[data-album-track-idx]");
  if (row && e.detail === 2) {
    const idx = parseInt(row.dataset.albumTrackIdx, 10);
    if (Number.isInteger(idx) && idx >= 0 && idx < alb.tracks.length) {
      playFromQueue(
        alb.tracks.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
        idx,
        `${alb.artist} · ${alb.cleanTitle}`,
        { forceSequential: true }
      );
    }
  }
});

document.getElementById("catalog-view-toggle").addEventListener("click", (e) => {
  const btn = e.target.closest(".view-toggle-btn");
  if (!btn) return;
  const viewMode = btn.dataset.view;
  if (viewMode === state.catalogView) return;
  applyCatalogViewPreference(viewMode);
  renderCatalogList();
});

document.getElementById("catalog-artist-list").addEventListener("click", async (e) => {
  const albumsViewBtn = e.target.closest("[data-albums-view]");
  if (albumsViewBtn) {
    e.stopPropagation();
    setArtistAlbumsViewPreference(albumsViewBtn.dataset.albumsView);
    return;
  }

  const artistPlayBtn = e.target.closest("[data-artist-play-all], [data-artist-shuffle-all]");
  if (artistPlayBtn) {
    e.stopPropagation();
    const isShuffle = Boolean(artistPlayBtn.dataset.artistShuffleAll);
    const artName = artistPlayBtn.dataset.artistShuffleAll || artistPlayBtn.dataset.artistPlayAll;
    const tree = state.expandedArtists.get(artName);
    if (tree && Array.isArray(tree.albums)) {
      const allTracks = [];
      tree.albums.forEach((alb) => {
        (alb.tracks || []).forEach((t) => {
          allTracks.push({
            path: t.path,
            title: formatTrackDisplayTitle(t.filename),
            artist: tree.artist || artName,
            album: alb.album,
          });
        });
      });
      if (!allTracks.length) {
        showToast("Este artista não possui faixas reproduzíveis.", "warn");
        return;
      }
      playFromQueue(
        allTracks,
        0,
        tree.artist || artName,
        isShuffle ? { forceShuffle: true } : { forceSequential: true }
      );
      showToast(
        isShuffle
          ? `Tocando ${tree.artist || artName} em modo aleatório (${allTracks.length} faixas)!`
          : `Tocando ${tree.artist || artName} (${allTracks.length} faixas)!`
      );
    }
    return;
  }

  const playAlbumBtn = e.target.closest("[data-play-album-artist][data-play-album-name]");
  if (playAlbumBtn) {
    e.stopPropagation();
    const artName = playAlbumBtn.dataset.playAlbumArtist;
    const albName = playAlbumBtn.dataset.playAlbumName;
    const tree = state.expandedArtists.get(artName);
    const found = (tree?.albums || []).find((a) => a.album === albName);
    if (found && found.tracks && found.tracks.length) {
      const { cleanTitle } = parseAlbumTitleAndYear(found.album);
      playFromQueue(
        found.tracks.map((t) => ({
          path: t.path,
          title: formatTrackDisplayTitle(t.filename),
          artist: tree.artist || artName,
          album: found.album,
        })),
        0,
        `${tree.artist || artName} · ${cleanTitle || found.album}`,
        { forceSequential: true }
      );
    }
    return;
  }

  const openAlbumCard = e.target.closest("[data-open-album-card]");
  if (openAlbumCard) {
    e.stopPropagation();
    openAlbumPage(openAlbumCard.dataset.openAlbumArtist, openAlbumCard.dataset.openAlbumName);
    return;
  }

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

let catalogSearchTimer = null;
document.getElementById("catalog-search").addEventListener("input", () => {
  clearTimeout(catalogSearchTimer);
  catalogSearchTimer = setTimeout(() => {
    state.catalogRenderLimit = 60;
    renderCatalogList();
  }, 150);
});
document.getElementById("catalog-origin-filter").addEventListener("change", () => {
  state.catalogRenderLimit = 60;
  renderCatalogList();
});
document.getElementById("catalog-artist-list").addEventListener("click", (e) => {
  const moreBtn = e.target.closest("#btn-catalog-load-more");
  if (!moreBtn) return;
  state.catalogRenderLimit += 80;
  renderCatalogList();
});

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
  if (!cardsEl) return;
  const activeFile = state.activePlaylist?.filename || "";
  const favCount = loadFavoriteTracksFromStorage().length;
  const isFavActive = activeFile.toLowerCase() === FAVORITES_PLAYLIST_FILENAME.toLowerCase();

  const likedCard = `
    <button type="button" class="pl-remote-card liked-remote-card ${isFavActive ? "active" : ""}" data-pl-file="${FAVORITES_PLAYLIST_FILENAME}">
      <div class="pl-remote-icon" aria-hidden="true">♥</div>
      <div class="pl-remote-card-text">
        <div class="pl-remote-card-name">Músicas Curtidas</div>
        <div class="pl-remote-card-file">${favCount} faixa(s) · ${FAVORITES_PLAYLIST_FILENAME}</div>
      </div>
    </button>
  `;

  const others = (state.remotePlaylists || []).filter(
    (f) => f.toLowerCase() !== FAVORITES_PLAYLIST_FILENAME.toLowerCase()
  );
  const otherCards = others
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

  cardsEl.innerHTML = likedCard + otherCards;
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
      isFavorites: Boolean(res.is_favorites) || res.filename.toLowerCase() === FAVORITES_PLAYLIST_FILENAME.toLowerCase(),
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

  // Mosaico 2x2 de capas (ou coração verde destacado para Músicas Curtidas)
  const mosaicEl = document.getElementById("pl-hero-mosaic");
  if (pl.isFavorites) {
    mosaicEl.classList.add("mosaic-single");
    mosaicEl.innerHTML = `<div class="liked-cover-art" style="font-size:64px;">♥</div>`;
  } else {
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
        <div
          class="pl-track-row ${isCurrent ? "playing" : ""}"
          data-track-path="${escapeHtml(track.path)}"
          data-track-title="${escapeHtml(track.title)}"
          data-track-artist="${escapeHtml(track.artist || "")}"
          data-track-album="${escapeHtml(track.album || "")}"
          data-pl-index="${index}"
        >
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
              <div class="pl-track-artist">${track.artist ? renderArtistLinkHtml(track.artist) : "Artista desconhecido"}</div>
            </div>
          </div>
          <div class="pl-track-album" title="${escapeHtml(track.album || "")}">${track.album ? renderAlbumLinkHtml(track.artist || "", track.album) : "—"}</div>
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
    if (pl.isFavorites) {
      saveFavoriteTracksToStorage(pl.tracks);
      renderHomeFavorites();
      syncFavoriteButtons();
    }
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
  const shuffleBtns = [mpShuffleBtn, document.getElementById("fs-shuffle-btn")];
  shuffleBtns.forEach((btn) => {
    if (!btn) return;
    btn.classList.toggle("active", state.player.shuffle);
    btn.setAttribute("aria-pressed", state.player.shuffle ? "true" : "false");
    btn.title = state.player.shuffle ? "Aleatório: ativado" : "Aleatório: desativado";
  });

  const mode = state.player.repeatMode;
  const repeatTitle =
    mode === "one"
      ? "Repetir: faixa atual (1)"
      : mode === "all"
      ? "Repetir: fila / playlist"
      : "Repetir: desativado";
  const repeatPairs = [
    [mpRepeatBtn, mpRepeatOneBadge],
    [document.getElementById("fs-repeat-btn"), document.getElementById("fs-repeat-one-badge")],
  ];
  repeatPairs.forEach(([btn, badge]) => {
    if (!btn) return;
    btn.classList.toggle("active", mode !== "off");
    btn.setAttribute("aria-pressed", mode !== "off" ? "true" : "false");
    if (badge) badge.classList.toggle("hidden", mode !== "one");
    btn.title = repeatTitle;
  });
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
    state.player.manualQueueCount = 0;
    prefetchNextInQueue();
  }
  updateShuffleRepeatUi();
  updateQueueNavButtons();
  renderQueueDrawer();
  saveLastTrackState();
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
  renderQueueDrawer();
  saveLastTrackState();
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
const mpQueueBtn = document.getElementById("mp-queue-btn");
const mpQueueCount = document.getElementById("mp-queue-count");
const mpFullscreenBtn = document.getElementById("mp-fullscreen-btn");
const queueDrawerEl = document.getElementById("queue-drawer");
const fsPlayerEl = document.getElementById("fs-player");
const fsSeek = document.getElementById("fs-seek");
const fsCurTime = document.getElementById("fs-current-time");
const fsDuration = document.getElementById("fs-duration");
const fsPlayBtn = document.getElementById("fs-play-pause");
const fsPlayIcon = document.getElementById("fs-play-icon");
const fsPrevBtn = document.getElementById("fs-prev-btn");
const fsNextBtn = document.getElementById("fs-next-btn");
const fsQueueBtn = document.getElementById("fs-queue-btn");
const fsQueueCount = document.getElementById("fs-queue-count");

function renderMiniPlayerArtistHtml(artist, album, queuePosText = "") {
  const parts = [];
  if (artist) parts.push(renderArtistLinkHtml(artist));
  if (album) parts.push(renderAlbumLinkHtml(artist, album));
  if (queuePosText) parts.push(`<span>${escapeHtml(queuePosText)}</span>`);
  return parts.join(" · ");
}

function updateMiniPlayerSubtitle() {
  if (!state.player.path) return;
  const posText =
    state.player.queue.length > 1 && state.player.queueIndex >= 0
      ? `${state.player.queueIndex + 1}/${state.player.queue.length}`
      : "";
  document.getElementById("mp-artist").innerHTML = renderMiniPlayerArtistHtml(
    state.player.artist,
    state.player.album,
    posText
  );
  syncFullscreenMetadata();
}

function syncFullscreenMetadata() {
  const titleEl = document.getElementById("fs-title");
  const artistEl = document.getElementById("fs-artist");
  const albumEl = document.getElementById("fs-album");
  const sourceEl = document.getElementById("fs-source-label");
  if (!titleEl || !artistEl || !albumEl) return;

  if (!state.player.path) {
    titleEl.textContent = "Nenhuma faixa selecionada";
    artistEl.textContent = "Escolha uma música para ouvir";
    albumEl.textContent = "";
    if (sourceEl) sourceEl.textContent = "Music Fetcher Studio";
    return;
  }

  titleEl.textContent = state.player.title;
  artistEl.innerHTML = renderArtistLinkHtml(state.player.artist);

  const cleanAlbum = String(state.player.album || "").trim();
  const parsedAlb = parseAlbumTitleAndYear(cleanAlbum);
  const knownYear = getKnownAlbumYear(state.player.artist, cleanAlbum, parsedAlb.year);
  if (cleanAlbum && !cleanAlbum.toLowerCase().includes("faixas soltas")) {
    const label = parsedAlb.cleanTitle || cleanAlbum;
    albumEl.innerHTML = knownYear
      ? `${renderAlbumLinkHtml(state.player.artist, cleanAlbum, label)} · ${escapeHtml(knownYear)}`
      : renderAlbumLinkHtml(state.player.artist, cleanAlbum, label);
    if (!knownYear && state.player.fullscreenOpen) {
      resolveAlbumYearAsync(state.player.artist, cleanAlbum);
    }
  } else {
    albumEl.textContent = "";
  }

  if (sourceEl) {
    const pos =
      state.player.queue.length > 1 && state.player.queueIndex >= 0
        ? ` · ${state.player.queueIndex + 1}/${state.player.queue.length}`
        : "";
    sourceEl.textContent = (state.player.queueLabel || state.player.artist || "Music Fetcher Studio") + pos;
  }
}

async function syncNativeOrBrowserFullscreen(wantFullscreen) {
  const want = Boolean(wantFullscreen);

  // 1. Ponte direta pywebview js_api (funciona mesmo se outra instancia do servidor estiver na porta 8000)
  try {
    if (
      window.pywebview &&
      window.pywebview.api &&
      typeof window.pywebview.api.set_fullscreen === "function"
    ) {
      const ok = await window.pywebview.api.set_fullscreen(want);
      if (ok) return;
    }
  } catch {
    // continua para fallback HTTP / Browser API
  }

  // 2. Endpoint backend (quando a janela desktop registrou callback no servidor)
  try {
    const res = await fetch("/api/window/fullscreen", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fullscreen: want }),
    });
    if (res.ok) {
      const data = await res.json();
      if (data && data.handled) {
        return;
      }
    }
  } catch {
    // fallback para Fullscreen API do navegador
  }

  // 3. Fullscreen API padrao do navegador (Chrome / Edge / Android)
  try {
    if (want) {
      if (!document.fullscreenElement && document.documentElement.requestFullscreen) {
        await document.documentElement.requestFullscreen();
      }
    } else if (document.fullscreenElement && document.exitFullscreen) {
      await document.exitFullscreen();
    }
  } catch {
    // navegador pode bloquear fullscreen sem gesto direto
  }
}

document.addEventListener("fullscreenchange", () => {
  if (!document.fullscreenElement && state.player.fullscreenOpen) {
    toggleFullscreenPlayer(false, { skipOsSync: true });
  }
});

function toggleFullscreenPlayer(forceState = null, { skipOsSync = false } = {}) {
  if (!fsPlayerEl) return;
  const nextOpen = typeof forceState === "boolean" ? forceState : !state.player.fullscreenOpen;
  const changed = nextOpen !== state.player.fullscreenOpen;
  state.player.fullscreenOpen = nextOpen;
  fsPlayerEl.classList.toggle("open", nextOpen);
  fsPlayerEl.setAttribute("aria-hidden", nextOpen ? "false" : "true");
  document.documentElement.classList.toggle("fs-open", nextOpen);
  document.body.classList.toggle("fs-open", nextOpen);
  if (mpFullscreenBtn) {
    mpFullscreenBtn.classList.toggle("active", nextOpen);
    mpFullscreenBtn.setAttribute("aria-expanded", nextOpen ? "true" : "false");
    mpFullscreenBtn.title = nextOpen ? "Recolher tela cheia (Esc)" : "Modo tela cheia (Now Playing)";
  }
  syncFullscreenMetadata();
  updateSeekUi();
  syncTrackPlayButtons();
  if (changed && !skipOsSync) {
    syncNativeOrBrowserFullscreen(nextOpen);
  }
}

function updateQueueBadge() {
  const upcomingCount =
    state.player.queueIndex >= 0
      ? Math.max(0, state.player.queue.length - state.player.queueIndex - 1)
      : 0;
  const badgeText = upcomingCount > 99 ? "99+" : String(upcomingCount);
  [mpQueueCount, fsQueueCount].forEach((badgeEl) => {
    if (!badgeEl) return;
    badgeEl.textContent = badgeText;
    badgeEl.classList.toggle("hidden", upcomingCount === 0);
  });
  [mpQueueBtn, fsQueueBtn, document.getElementById("fs-queue-btn-top")].forEach((btn) => {
    if (!btn) return;
    btn.classList.toggle("active", Boolean(state.player.queueOpen));
    btn.setAttribute("aria-expanded", state.player.queueOpen ? "true" : "false");
    btn.title = state.player.queueOpen
      ? "Fechar fila de reprodução"
      : upcomingCount > 0
      ? `Fila de reprodução (${upcomingCount} a seguir)`
      : "Fila de reprodução";
  });
}

function renderQueueDrawer() {
  updateQueueBadge();
  const nowEl = document.getElementById("queue-now-playing");
  const listEl = document.getElementById("queue-up-next-list");
  const sourceEl = document.getElementById("queue-drawer-source");
  const labelEl = document.getElementById("queue-up-next-label");
  const shufflePill = document.getElementById("queue-shuffle-pill");
  const shuffleNextBtn = document.getElementById("btn-queue-shuffle-next");
  const clearBtn = document.getElementById("btn-queue-clear");
  if (!nowEl || !listEl) return;

  const isPlayingNow = !mpAudio.paused && !mpAudio.ended && Boolean(state.player.path);
  const upcoming =
    state.player.queueIndex >= 0
      ? state.player.queue.slice(state.player.queueIndex + 1)
      : [];

  if (sourceEl) {
    sourceEl.textContent = state.player.queueLabel ? `De: ${state.player.queueLabel}` : "";
  }
  if (labelEl) {
    labelEl.textContent = upcoming.length
      ? `A seguir na fila (${upcoming.length})`
      : "A seguir na fila";
  }
  if (shufflePill) {
    shufflePill.classList.toggle("hidden", !state.player.shuffle);
  }
  if (shuffleNextBtn) {
    shuffleNextBtn.classList.toggle("hidden", upcoming.length < 2);
  }
  if (clearBtn) {
    clearBtn.classList.toggle("hidden", upcoming.length === 0);
  }

  if (state.player.path) {
    const showPause = isPlayingNow;
    nowEl.innerHTML = `
      <div
        class="queue-now-card playing"
        data-track-path="${escapeHtml(state.player.path)}"
        data-track-title="${escapeHtml(state.player.title)}"
        data-track-artist="${escapeHtml(state.player.artist)}"
        data-track-album="${escapeHtml(state.player.album || "")}"
      >
        <div class="queue-now-left">
          ${renderCoverHtml({ artist: state.player.artist, album: state.player.album, sizeClass: "cover-sm" })}
          <div class="queue-item-text">
            <div class="queue-now-title" title="${escapeHtml(state.player.title)}">${escapeHtml(state.player.title)}</div>
            <div class="queue-now-artist">${renderArtistLinkHtml(state.player.artist)}${state.player.album ? ` · ${renderAlbumLinkHtml(state.player.artist, state.player.album)}` : ""}</div>
          </div>
        </div>
        <button
          type="button"
          class="btn-play-track ${showPause ? "is-playing" : ""}"
          id="btn-queue-now-toggle"
          title="${showPause ? "Pausar" : "Tocar"}"
          aria-label="${showPause ? "Pausar" : "Tocar"}"
        >${state.player.isLoading ? "…" : showPause ? "❚❚" : "▶"}</button>
      </div>
    `;
  } else {
    nowEl.innerHTML = `<div class="queue-empty">Nenhuma faixa tocando no momento.</div>`;
  }

  if (!upcoming.length) {
    let extraNote = "";
    if (state.player.repeatMode === "one" && state.player.path) {
      extraNote = `<div class="queue-repeat-note">Modo Repetir 1 ativo — a faixa atual será repetida ao terminar.</div>`;
    } else if (state.player.repeatMode === "all" && state.player.queue.length > 1) {
      const firstTitle = state.player.queue[0]?.title || "primeira faixa";
      extraNote = `<div class="queue-repeat-note">Modo Repetir fila ativo — próxima ao encerrar: <strong>${escapeHtml(firstTitle)}</strong>.</div>`;
    }
    listEl.innerHTML = `
      <div class="queue-empty">
        Nenhuma música a seguir na fila.<br />
        Clique com o botão direito em qualquer música e escolha <strong>Adicionar à fila</strong> ou dê Play em uma playlist/álbum.
      </div>
      ${extraNote}
    `;
    return;
  }

  const MAX_RENDER = 150;
  const visible = upcoming.slice(0, MAX_RENDER);
  const rowsHtml = visible
    .map((t, offset) => {
      const realIdx = state.player.queueIndex + 1 + offset;
      const title = t.title || formatTrackDisplayTitle((t.path || "").split("/").pop());
      const artist = t.artist || (t.path || "").split("/")[0] || "Desconhecido";
      const album = t.album || "";
      return `
        <div
          class="queue-item"
          data-queue-idx="${realIdx}"
          data-track-path="${escapeHtml(t.path)}"
          data-track-title="${escapeHtml(title)}"
          data-track-artist="${escapeHtml(artist)}"
          data-track-album="${escapeHtml(album)}"
        >
          <div class="queue-item-left">
            <span class="queue-item-num">${offset + 1}</span>
            ${renderCoverHtml({ artist, album, sizeClass: "cover-sm" })}
            <div class="queue-item-text">
              <div class="queue-item-title" title="${escapeHtml(title)}">${escapeHtml(title)}</div>
              <div class="queue-item-artist">${renderArtistLinkHtml(artist)}${album ? ` · ${renderAlbumLinkHtml(artist, album)}` : ""}</div>
            </div>
          </div>
          <div class="queue-item-actions">
            <button type="button" class="btn-play-track" data-queue-play="${realIdx}" title="Pular para esta faixa" aria-label="Tocar ${escapeHtml(title)}">▶</button>
            <button type="button" class="queue-remove-btn" data-queue-remove="${realIdx}" title="Remover da fila" aria-label="Remover ${escapeHtml(title)} da fila">&times;</button>
          </div>
        </div>
      `;
    })
    .join("");

  const overflowNote =
    upcoming.length > MAX_RENDER
      ? `<div class="queue-empty" style="margin-top:6px;">Mostrando as próximas ${MAX_RENDER} de ${upcoming.length} faixas na fila.</div>`
      : "";

  listEl.innerHTML = rowsHtml + overflowNote;
}

function toggleQueueDrawer(forceState = null) {
  if (!queueDrawerEl) return;
  const nextOpen = typeof forceState === "boolean" ? forceState : !state.player.queueOpen;
  if (nextOpen && state.player.nowPlayingOpen) {
    toggleNowPlayingPanel(false);
  }
  if (nextOpen && state.player.lyricsOpen && typeof toggleLyricsDrawer === "function") {
    toggleLyricsDrawer(false);
  }
  state.player.queueOpen = nextOpen;
  queueDrawerEl.classList.toggle("open", nextOpen);
  queueDrawerEl.setAttribute("aria-hidden", nextOpen ? "false" : "true");
  renderQueueDrawer();
  if (typeof syncAlbumPagePlayButton === "function") {
    syncAlbumPagePlayButton();
  }
  updateMediaSessionPlaybackState();
}

const npPanelEl = document.getElementById("nowplaying-panel");
const mpNowPlayingBtn = document.getElementById("mp-nowplaying-btn");

function renderNowPlayingPanel() {
  if (!npPanelEl) return;
  const sourceEl = document.getElementById("np-source");
  const titleEl = document.getElementById("np-title");
  const artistEl = document.getElementById("np-artist");
  const albumEl = document.getElementById("np-album");
  const badgesEl = document.getElementById("np-meta-badges");
  const nextListEl = document.getElementById("np-next-list");
  const heroCardEl = document.getElementById("np-hero-card");
  const coverBox = document.getElementById("np-cover");
  const initEl = document.getElementById("np-cover-initials");
  const imgEl = document.getElementById("np-cover-img");

  if (mpNowPlayingBtn) {
    mpNowPlayingBtn.classList.toggle("active", Boolean(state.player.nowPlayingOpen));
    mpNowPlayingBtn.setAttribute("aria-expanded", state.player.nowPlayingOpen ? "true" : "false");
  }

  if (!state.player.path) {
    if (sourceEl) sourceEl.textContent = "Music Fetcher Studio";
    if (titleEl) titleEl.textContent = "Nenhuma faixa selecionada";
    if (artistEl) artistEl.textContent = "Escolha uma música para ouvir";
    if (albumEl) albumEl.textContent = "";
    if (badgesEl) badgesEl.innerHTML = "";
    if (nextListEl) nextListEl.innerHTML = `<div class="muted" style="font-size:12px;padding:6px 2px;">Nenhuma próxima faixa na fila.</div>`;
    return;
  }

  if (sourceEl) sourceEl.textContent = state.player.queueLabel || state.player.artist || "Music Fetcher Studio";
  if (titleEl) titleEl.textContent = state.player.title;
  if (artistEl) artistEl.innerHTML = renderArtistLinkHtml(state.player.artist);

  const parsedAlb = parseAlbumTitleAndYear(state.player.album || "");
  const cleanAlb = parsedAlb.cleanTitle || state.player.album || "";
  if (albumEl) {
    albumEl.innerHTML = cleanAlb && !cleanAlb.toLowerCase().includes("faixas soltas")
      ? renderAlbumLinkHtml(state.player.artist, state.player.album, cleanAlb)
      : "";
  }

  const [c1, c2] = getCoverPalette(`${state.player.artist}|${state.player.album}`);
  if (heroCardEl) heroCardEl.style.setProperty("--np-bg-1", `${c1}44`);
  if (coverBox) {
    coverBox.style.setProperty("--cover-bg-1", c1);
    coverBox.style.setProperty("--cover-bg-2", c2);
  }
  if (initEl) initEl.textContent = getInitials(cleanAlb || state.player.artist);
  if (imgEl) {
    const url = buildCoverUrl(state.player.artist, state.player.album);
    if (imgEl.dataset.lastUrl !== url) {
      imgEl.dataset.lastUrl = url;
      imgEl.classList.remove("loaded", "error");
      imgEl.onload = () => imgEl.classList.add("loaded");
      imgEl.onerror = () => imgEl.classList.add("error");
      imgEl.src = url;
    }
  }

  if (badgesEl) {
    const artistEntry = state.catalog.find(
      (a) => a.name.toLowerCase() === (state.player.artist || "").toLowerCase()
    );
    const pills = [];
    const npYear = getKnownAlbumYear(state.player.artist, state.player.album, parsedAlb.year);
    if (npYear) {
      pills.push(`<span class="badge">${escapeHtml(npYear)}</span>`);
    } else if (state.player.nowPlayingOpen && state.player.artist && state.player.album) {
      resolveAlbumYearAsync(state.player.artist, state.player.album);
    }
    if (artistEntry && artistEntry.country) {
      pills.push(`<span class="badge ${artistEntry.nacional ? "badge-warn" : "badge-cyan"}">${escapeHtml(artistEntry.country)}</span>`);
    }
    if (artistEntry && artistEntry.genres && artistEntry.genres.length) {
      artistEntry.genres.slice(0, 3).forEach((g) => {
        pills.push(`<span class="badge badge-accent">${escapeHtml(formatGenreLabel(g))}</span>`);
      });
    }
    badgesEl.innerHTML = pills.join("");
  }

  if (nextListEl) {
    const upcoming =
      state.player.queueIndex >= 0
        ? state.player.queue.slice(state.player.queueIndex + 1, state.player.queueIndex + 4)
        : [];
    if (!upcoming.length) {
      nextListEl.innerHTML = `<div class="muted" style="font-size:12px;padding:6px 2px;">Nenhuma próxima faixa na fila.</div>`;
    } else {
      nextListEl.innerHTML = upcoming
        .map((t, offset) => {
          const realIdx = state.player.queueIndex + 1 + offset;
          const tTitle = t.title || formatTrackDisplayTitle((t.path || "").split("/").pop());
          const tArt = t.artist || (t.path || "").split("/")[0] || "Desconhecido";
          return `
            <div class="np-next-item" data-track-path="${escapeHtml(t.path)}" data-track-title="${escapeHtml(tTitle)}" data-track-artist="${escapeHtml(tArt)}" data-track-album="${escapeHtml(t.album || "")}">
              <div class="np-next-left">
                ${renderCoverHtml({ artist: tArt, album: t.album || "", sizeClass: "cover-xs" })}
                <div class="pl-track-text">
                  <div class="pl-track-title" title="${escapeHtml(tTitle)}">${escapeHtml(tTitle)}</div>
                  <div class="pl-track-artist">${renderArtistLinkHtml(tArt)}</div>
                </div>
              </div>
              <button type="button" class="btn-play-track" data-np-play-idx="${realIdx}" title="Tocar agora">▶</button>
            </div>
          `;
        })
        .join("");
    }
  }
}

function toggleNowPlayingPanel(forceState = null) {
  if (!npPanelEl) return;
  const nextOpen = typeof forceState === "boolean" ? forceState : !state.player.nowPlayingOpen;
  if (nextOpen && state.player.queueOpen) {
    toggleQueueDrawer(false);
  }
  if (nextOpen && state.player.lyricsOpen && typeof toggleLyricsDrawer === "function") {
    toggleLyricsDrawer(false);
  }
  state.player.nowPlayingOpen = nextOpen;
  npPanelEl.classList.toggle("open", nextOpen);
  npPanelEl.setAttribute("aria-hidden", nextOpen ? "false" : "true");
  try {
    localStorage.setItem(STORAGE_KEY_NOWPLAYING_OPEN, nextOpen ? "1" : "0");
  } catch {
    // ignore
  }
  schedulePersistUiState({ nowplaying_open: nextOpen });
  renderNowPlayingPanel();
}

if (mpNowPlayingBtn) {
  mpNowPlayingBtn.addEventListener("click", () => toggleNowPlayingPanel());
}
document.getElementById("btn-close-nowplaying").addEventListener("click", () => toggleNowPlayingPanel(false));
document.getElementById("np-fav-btn").addEventListener("click", () => mpFavBtn.click());
document.getElementById("btn-np-open-queue").addEventListener("click", () => {
  toggleNowPlayingPanel(false);
  toggleQueueDrawer(true);
});
document.getElementById("np-next-list").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-np-play-idx]");
  if (!btn) return;
  const idx = parseInt(btn.dataset.npPlayIdx, 10);
  playQueueItemAt(idx);
});

function playQueueItemAt(index) {
  if (!Number.isInteger(index) || index < 0 || index >= state.player.queue.length) return;
  const skipped = Math.max(0, index - state.player.queueIndex);
  state.player.manualQueueCount = Math.max(0, state.player.manualQueueCount - skipped);
  state.player.queueIndex = index;
  playPreviewTrack(state.player.queue[index], { preserveQueue: true });
}

function removeQueueItemAt(index) {
  if (!Number.isInteger(index) || index <= state.player.queueIndex || index >= state.player.queue.length) {
    return;
  }
  const [removed] = state.player.queue.splice(index, 1);
  if (index <= state.player.queueIndex + state.player.manualQueueCount) {
    state.player.manualQueueCount = Math.max(0, state.player.manualQueueCount - 1);
  }
  if (removed && removed.path) {
    const origIdx = state.player.originalQueue.findIndex(
      (t, i) => i > 0 && t.path === removed.path
    );
    if (origIdx >= 0) {
      state.player.originalQueue.splice(origIdx, 1);
    }
  }
  prefetchNextInQueue();
  updateQueueNavButtons();
  updateMiniPlayerSubtitle();
  renderQueueDrawer();
  saveLastTrackState();
}

function clearUpcomingQueue() {
  if (state.player.queueIndex < 0 || state.player.queueIndex >= state.player.queue.length - 1) {
    return;
  }
  const current = state.player.queue[state.player.queueIndex];
  state.player.queue = current ? [current] : [];
  state.player.originalQueue = current ? [{ ...current }] : [];
  state.player.queueIndex = current ? 0 : -1;
  state.player.manualQueueCount = 0;
  updateQueueNavButtons();
  updateMiniPlayerSubtitle();
  renderQueueDrawer();
  saveLastTrackState();
  showToast("Próximas faixas removidas da fila.");
}

function shuffleUpcomingQueue() {
  const start = state.player.queueIndex + 1;
  if (state.player.queueIndex < 0 || start >= state.player.queue.length - 1) {
    return;
  }
  const rest = state.player.queue.slice(start);
  for (let i = rest.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [rest[i], rest[j]] = [rest[j], rest[i]];
  }
  state.player.queue = [...state.player.queue.slice(0, start), ...rest];
  state.player.manualQueueCount = 0;
  prefetchNextInQueue();
  renderQueueDrawer();
  saveLastTrackState();
  showToast("Próximas faixas da fila embaralhadas!");
}

function addTrackToQueue(track, { silent = false } = {}) {
  if (!track || !track.path) return;
  const item = {
    path: track.path,
    title: track.title || formatTrackDisplayTitle(track.path.split("/").pop()),
    artist: track.artist || track.path.split("/")[0] || "Desconhecido",
    album: track.album || "",
    duration: Number.isFinite(track.duration) ? track.duration : null,
  };

  if (!state.player.path) {
    playFromQueue([item], 0, "Fila");
    if (!silent) showToast(`'${item.title}' adicionada à fila!`);
    return;
  }

  if (!state.player.queue.length || state.player.queueIndex < 0) {
    const currentItem = {
      path: state.player.path,
      title: state.player.title,
      artist: state.player.artist,
      album: state.player.album,
      duration: state.player.estimatedDuration,
    };
    state.player.queue = [currentItem];
    state.player.originalQueue = [{ ...currentItem }];
    state.player.queueIndex = 0;
  }

  const insertAt = Math.min(
    state.player.queue.length,
    state.player.queueIndex + 1 + state.player.manualQueueCount
  );
  state.player.queue.splice(insertAt, 0, item);
  state.player.manualQueueCount += 1;

  const origCurIdx = state.player.originalQueue.findIndex((t) => t.path === state.player.path);
  const origInsertAt =
    origCurIdx >= 0
      ? Math.min(state.player.originalQueue.length, origCurIdx + state.player.manualQueueCount)
      : state.player.originalQueue.length;
  state.player.originalQueue.splice(origInsertAt, 0, { ...item });

  prefetchNextInQueue();
  updateQueueNavButtons();
  updateMiniPlayerSubtitle();
  renderQueueDrawer();
  saveLastTrackState();
  if (!silent) showToast(`'${item.title}' adicionada à fila!`);
}

if (mpQueueBtn) {
  mpQueueBtn.addEventListener("click", () => toggleQueueDrawer());
}

if (mpFullscreenBtn) {
  mpFullscreenBtn.addEventListener("click", () => toggleFullscreenPlayer());
}

document.getElementById("btn-close-fs-player").addEventListener("click", () => {
  toggleFullscreenPlayer(false);
});

[fsQueueBtn, document.getElementById("fs-queue-btn-top")].forEach((btn) => {
  if (btn) btn.addEventListener("click", () => toggleQueueDrawer());
});

document.getElementById("fs-play-pause").addEventListener("click", () => mpPlayBtn.click());
document.getElementById("fs-prev-btn").addEventListener("click", playPrevInQueue);
document.getElementById("fs-next-btn").addEventListener("click", () => playNextInQueue(false));
document.getElementById("fs-shuffle-btn").addEventListener("click", () => {
  setShuffleState(!state.player.shuffle, { rebuildQueue: true });
});
document.getElementById("fs-repeat-btn").addEventListener("click", cycleRepeatMode);
document.getElementById("fs-fav-btn").addEventListener("click", () => mpFavBtn.click());

async function playSearchTrackWithSmartQueue(targetTrack) {
  if (!targetTrack || !targetTrack.path) return;
  const target = {
    path: targetTrack.path,
    title: targetTrack.title || formatTrackDisplayTitle(targetTrack.path.split("/").pop()),
    artist: targetTrack.artist || targetTrack.path.split("/")[0] || "Desconhecido",
    album: targetTrack.album || "",
    duration: null,
  };

  // Inicia imediatamente a música clicada sem atrasar o áudio
  playFromQueue([target], 0, "Mix inteligente da busca");

  // Busca em paralelo faixas do mesmo gênero (se mapeado) + variedade do catálogo
  const artistEntry = state.catalog.find(
    (a) => a.name.toLowerCase() === target.artist.toLowerCase()
  );
  const primaryGenre = artistEntry && artistEntry.genres && artistEntry.genres.length ? artistEntry.genres[0] : "";

  try {
    const requests = [apiFetch("/api/catalog/tracks/random?limit=35")];
    if (primaryGenre) {
      requests.unshift(
        apiFetch(`/api/catalog/tracks/random?limit=25&genre=${encodeURIComponent(primaryGenre)}`)
      );
    }
    const results = await Promise.all(requests);
    const sameGenreTracks = primaryGenre ? (results[0]?.items || []) : [];
    const generalTracks = primaryGenre ? (results[1]?.items || []) : (results[0]?.items || []);

    // Aborta atualização se usuário já mudou de música enquanto a busca carregava
    if (state.player.path !== target.path) return;

    const seen = new Set([target.path.toLowerCase()]);
    const upcoming = [];

    const pushUnique = (list, maxCount) => {
      const shuffled = [...list];
      for (let i = shuffled.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        [shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]];
      }
      let added = 0;
      for (const t of shuffled) {
        if (!t || !t.path) continue;
        const key = t.path.toLowerCase();
        if (seen.has(key)) continue;
        seen.add(key);
        upcoming.push({
          path: t.path,
          title: t.title || formatTrackDisplayTitle(t.path.split("/").pop()),
          artist: t.artist || t.path.split("/")[0] || "Desconhecido",
          album: t.album || "",
        });
        added += 1;
        if (added >= maxCount) break;
      }
    };

    if (sameGenreTracks.length) {
      pushUnique(sameGenreTracks, 20);
    }
    pushUnique(generalTracks, 40 - upcoming.length);

    if (!upcoming.length) return;

    // Intercala/embaralha a fila resultante para máxima variedade
    for (let i = upcoming.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [upcoming[i], upcoming[j]] = [upcoming[j], upcoming[i]];
    }

    const fullQueue = [target, ...upcoming];
    state.player.queue = fullQueue;
    state.player.originalQueue = fullQueue.map((t) => ({ ...t }));
    state.player.queueIndex = 0;
    state.player.manualQueueCount = 0;
    state.player.queueLabel = primaryGenre
      ? `Mix inteligente · ${formatGenreLabel(primaryGenre)}`
      : "Mix aleatório da busca";

    updateQueueNavButtons();
    updateMiniPlayerSubtitle();
    renderQueueDrawer();
    prefetchNextInQueue();
    saveLastTrackState();
  } catch {
    // Se a busca de sugestões falhar, a música escolhida continua tocando normalmente
  }
}

document.getElementById("btn-close-queue-drawer").addEventListener("click", () => {
  toggleQueueDrawer(false);
});

document.getElementById("btn-queue-clear").addEventListener("click", clearUpcomingQueue);
document.getElementById("btn-queue-shuffle-next").addEventListener("click", shuffleUpcomingQueue);

document.getElementById("queue-now-playing").addEventListener("click", (e) => {
  if (e.target.closest("#btn-queue-now-toggle")) {
    mpPlayBtn.click();
  }
});

document.getElementById("queue-up-next-list").addEventListener("click", (e) => {
  const removeBtn = e.target.closest("[data-queue-remove]");
  if (removeBtn) {
    e.stopPropagation();
    const idx = parseInt(removeBtn.dataset.queueRemove, 10);
    removeQueueItemAt(idx);
    return;
  }
  const playBtn = e.target.closest("[data-queue-play]");
  if (playBtn) {
    const idx = parseInt(playBtn.dataset.queuePlay, 10);
    playQueueItemAt(idx);
    return;
  }
  const itemRow = e.target.closest(".queue-item[data-queue-idx]");
  if (itemRow && e.detail === 2) {
    const idx = parseInt(itemRow.dataset.queueIdx, 10);
    playQueueItemAt(idx);
  }
});

function buildSessionSnapshot(overrideTime = null) {
  if (!state.player.path) return null;
  const dur = getEffectiveDuration() || 0;
  const cur =
    overrideTime !== null
      ? overrideTime
      : mpAudio.src && !state.player.needsInitialLoad
      ? mpAudio.currentTime || 0
      : state.player.savedCurrentTime || 0;
  const safeCur = Number.isFinite(cur) && cur >= 0 ? cur : 0;
  const safeDur = Number.isFinite(dur) && dur > 0 ? dur : 0;
  const curVol = mpAudio.muted ? 0 : Number.isFinite(mpAudio.volume) ? mpAudio.volume : 0.85;

  const serializeQueue = (arr) =>
    (Array.isArray(arr) ? arr : [])
      .slice(0, 500)
      .filter((t) => t && t.path)
      .map((t) => ({
        path: t.path,
        title: t.title || "",
        artist: t.artist || "",
        album: t.album || "",
        duration: Number.isFinite(t.duration) && t.duration > 0 ? t.duration : null,
      }));

  return {
    path: state.player.path,
    title: state.player.title,
    artist: state.player.artist,
    album: state.player.album,
    coverUrl: buildCoverUrl(state.player.artist, state.player.album),
    currentTime: safeCur,
    duration: safeDur,
    volume: Math.min(1, Math.max(0, curVol)),
    shuffle: Boolean(state.player.shuffle),
    repeat: state.player.repeatMode || "off",
    queue: serializeQueue(state.player.queue),
    originalQueue: serializeQueue(state.player.originalQueue),
    queueIndex: state.player.queueIndex,
    queueLabel: state.player.queueLabel || "",
    updatedAt: Date.now(),
  };
}

function saveLastTrackState(overrideTime = null, { syncServer = true, useBeacon = false } = {}) {
  const payload = buildSessionSnapshot(overrideTime);
  if (!payload) return null;

  const serialized = JSON.stringify(payload);
  try {
    localStorage.setItem(STORAGE_KEY_LAST_TRACK, serialized);
    state.player.lastSavedAt = Date.now();
  } catch {
    // ignore storage errors
  }

  if (syncServer) {
    if (useBeacon && typeof navigator !== "undefined" && typeof navigator.sendBeacon === "function") {
      try {
        const blob = new Blob([serialized], { type: "application/json" });
        const sent = navigator.sendBeacon("/api/session/last", blob);
        if (sent) return payload;
      } catch {
        // fallback para fetch keepalive abaixo
      }
    }
    fetch("/api/session/last", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: serialized,
      keepalive: true,
    }).catch(() => {});
  }
  return payload;
}

async function saveLastTrackStateNow(overrideTime = null) {
  const payload = buildSessionSnapshot(overrideTime);
  if (!payload) return;
  const serialized = JSON.stringify(payload);
  try {
    localStorage.setItem(STORAGE_KEY_LAST_TRACK, serialized);
    state.player.lastSavedAt = Date.now();
  } catch {
    // ignore
  }
  try {
    await fetch("/api/session/last", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: serialized,
      keepalive: true,
    });
  } catch {
    // ignore
  }
}

function applyRestoredSession(saved) {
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
    if (fsSeek) {
      fsSeek.value = "0";
      fsSeek.max = "100";
    }
    if (fsCurTime) fsCurTime.textContent = "0:00";
    if (fsDuration) fsDuration.textContent = "--:--";
    syncTrackPlayButtons();
    return;
  }

  // Restaura volume, shuffle e repeat se salvos na sessão
  if (Number.isFinite(Number(saved.volume))) {
    const vol = Math.min(1, Math.max(0, Number(saved.volume)));
    mpAudio.volume = vol;
    mpAudio.muted = vol === 0;
    mpVolume.value = String(vol);
    if (vol > 0) state.player.lastVolume = vol;
    try {
      localStorage.setItem(STORAGE_KEY_PLAYER_VOLUME, String(vol));
    } catch {
      // ignore
    }
  }
  if (typeof saved.shuffle === "boolean") {
    state.player.shuffle = saved.shuffle;
    try {
      localStorage.setItem(STORAGE_KEY_PLAYER_SHUFFLE, saved.shuffle ? "1" : "0");
    } catch {
      // ignore
    }
  }
  if (saved.repeat === "off" || saved.repeat === "all" || saved.repeat === "one") {
    state.player.repeatMode = saved.repeat;
    try {
      localStorage.setItem(STORAGE_KEY_PLAYER_REPEAT, saved.repeat);
    } catch {
      // ignore
    }
  }
  updateShuffleRepeatUi();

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
  state.player.manualQueueCount = 0;

  const currentItem = {
    path: state.player.path,
    title: state.player.title,
    artist: state.player.artist,
    album: state.player.album,
    duration: dur,
  };

  const restoredQueue = Array.isArray(saved.queue) ? saved.queue.filter((t) => t && t.path) : [];
  const restoredOrig = Array.isArray(saved.originalQueue) ? saved.originalQueue.filter((t) => t && t.path) : [];

  if (restoredQueue.length > 0) {
    state.player.queue = restoredQueue.map((t) => ({
      path: t.path,
      title: t.title || formatTrackDisplayTitle(t.path.split("/").pop()),
      artist: t.artist || t.path.split("/")[0] || "Desconhecido",
      album: t.album || "",
      duration: Number.isFinite(Number(t.duration)) && Number(t.duration) > 0 ? Number(t.duration) : null,
    }));
    const savedIdx = Number.isInteger(saved.queueIndex) ? saved.queueIndex : -1;
    const matchIdx =
      savedIdx >= 0 && savedIdx < state.player.queue.length && state.player.queue[savedIdx].path === state.player.path
        ? savedIdx
        : state.player.queue.findIndex((t) => t.path === state.player.path);
    if (matchIdx >= 0) {
      state.player.queueIndex = matchIdx;
    } else {
      state.player.queue.unshift(currentItem);
      state.player.queueIndex = 0;
    }
    state.player.originalQueue =
      restoredOrig.length > 0
        ? restoredOrig.map((t) => ({ ...t }))
        : state.player.queue.map((t) => ({ ...t }));
    state.player.queueLabel = saved.queueLabel || "";
  } else {
    state.player.originalQueue = [currentItem];
    state.player.queue = [currentItem];
    state.player.queueIndex = 0;
    state.player.queueLabel = "";
  }

  mpEl.classList.remove("is-idle");
  mpPlayBtn.disabled = false;
  mpSeek.disabled = false;

  document.getElementById("mp-title").textContent = state.player.title;
  updateMiniPlayerSubtitle();
  updateMiniPlayerCover(state.player.artist, state.player.album);
  syncFullscreenMetadata();

  mpSeek.max = String(dur || 100);
  mpSeek.value = String(clampedSaved);
  mpCurTime.textContent = formatDuration(clampedSaved);
  mpDuration.textContent = dur ? formatDuration(dur) : "--:--";
  if (fsSeek) {
    fsSeek.max = mpSeek.max;
    fsSeek.value = mpSeek.value;
  }
  if (fsCurTime) fsCurTime.textContent = mpCurTime.textContent;
  if (fsDuration) fsDuration.textContent = mpDuration.textContent;
  syncTrackPlayButtons();
  updateMediaSessionMetadata();
  updateMediaSessionPositionState();

  // Pré-aquece apenas a faixa restaurada enquanto ocioso; próximas da fila só após evento playing
  requestTrackPrefetch(state.player.path);
}

function restoreLastTrackState() {
  let saved = null;
  try {
    const raw = localStorage.getItem(STORAGE_KEY_LAST_TRACK);
    if (raw) saved = JSON.parse(raw);
  } catch {
    saved = null;
  }
  applyRestoredSession(saved);
}

async function restoreSessionFromServer() {
  let localSaved = null;
  try {
    const raw = localStorage.getItem(STORAGE_KEY_LAST_TRACK);
    if (raw) localSaved = JSON.parse(raw);
  } catch {
    localSaved = null;
  }

  try {
    const res = await apiFetch("/api/session/last");
    const serverSession = res && res.available ? res.session : null;
    if (!serverSession || !serverSession.path) return;

    // Só sobrescreve se o usuário ainda não deu Play em outra coisa nesta abertura
    if (mpAudio.src && !state.player.needsInitialLoad) return;

    const localTs = Number(localSaved?.updatedAt || 0);
    const serverTs = Number(serverSession.updatedAt || 0);
    const shouldUseServer = !localSaved || !localSaved.path || serverTs >= localTs;
    if (shouldUseServer) {
      applyRestoredSession(serverSession);
      try {
        localStorage.setItem(STORAGE_KEY_LAST_TRACK, JSON.stringify(serverSession));
      } catch {
        // ignore
      }
    }
  } catch {
    // Fallback silencioso para localStorage
  }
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
  const key = (state.player.path || "").toLowerCase();
  const cachedDur = key ? state.trackDurations[key] : null;
  if (Number.isFinite(cachedDur) && cachedDur > 0) {
    return cachedDur;
  }
  return null;
}

let _durationHintTimer = null;

function clearDurationHintTimer() {
  if (_durationHintTimer) {
    clearTimeout(_durationHintTimer);
    _durationHintTimer = null;
  }
}

async function fetchStreamDurationHint(trackPath, attempt = 0) {
  if (!trackPath || state.player.path !== trackPath) return;
  if (Number.isFinite(mpAudio.duration) && mpAudio.duration > 0) return;
  try {
    const res = await fetch(`/api/stream/duration?path=${encodeURIComponent(trackPath)}`);
    if (!res.ok || state.player.path !== trackPath) return;
    const data = await res.json();
    const dur = Number(data && data.duration);
    if (Number.isFinite(dur) && dur > 0) {
      state.player.estimatedDuration = dur;
      saveTrackDurationCache(trackPath, dur);
      updateSeekUi();
      saveLastTrackState();
      updateMediaSessionPositionState();
      return;
    }
  } catch {
    // ignore
  }
  if (attempt < 4 && state.player.path === trackPath && !getEffectiveDuration()) {
    clearDurationHintTimer();
    _durationHintTimer = setTimeout(() => {
      _durationHintTimer = null;
      fetchStreamDurationHint(trackPath, attempt + 1);
    }, attempt === 0 ? 1200 : 2500);
  }
}

function setSeekFillPct(curSec, durSec) {
  const pct = durSec > 0 ? Math.min(100, Math.max(0, (curSec / durSec) * 100)) : 0;
  const pctStr = `${pct.toFixed(2)}%`;
  mpSeek.style.setProperty("--seek-pct", pctStr);
  if (fsSeek) fsSeek.style.setProperty("--seek-pct", pctStr);
}

function updateQueueNavButtons() {
  const hasQueue = state.player.queue.length > 1 && state.player.queueIndex >= 0;
  const canWrap = state.player.repeatMode === "all" && hasQueue;
  const prevDisabled = !hasQueue || (!canWrap && state.player.queueIndex <= 0);
  const nextDisabled = !hasQueue || (!canWrap && state.player.queueIndex >= state.player.queue.length - 1);
  mpPrevBtn.disabled = prevDisabled;
  mpNextBtn.disabled = nextDisabled;
  if (fsPrevBtn) fsPrevBtn.disabled = prevDisabled;
  if (fsNextBtn) fsNextBtn.disabled = nextDisabled;
}

function syncTrackPlayButtons() {
  const isPlaying = !mpAudio.paused && !mpAudio.ended && Boolean(state.player.path);
  const iconText = state.player.isLoading ? "…" : isPlaying ? "❚❚" : "▶";
  mpPlayBtn.disabled = !state.player.path;
  mpSeek.disabled = !state.player.path;
  mpPlayBtn.classList.toggle("loading", state.player.isLoading);
  mpPlayIcon.textContent = iconText;
  if (fsPlayBtn) {
    fsPlayBtn.disabled = !state.player.path;
    fsPlayBtn.classList.toggle("loading", state.player.isLoading);
  }
  if (fsPlayIcon) fsPlayIcon.textContent = iconText;
  if (fsSeek) fsSeek.disabled = !state.player.path;
  updateQueueNavButtons();
  syncFavoriteButtons();
  syncFullscreenMetadata();

  document.querySelectorAll("[data-track-path]").forEach((row) => {
    const isCurrent = row.dataset.trackPath === state.player.path;
    row.classList.toggle("playing", isCurrent);
    const btn = row.querySelector(".btn-play-track");
    if (btn) {
      const active = isCurrent && isPlaying;
      const loadingNow = isCurrent && state.player.isLoading;
      btn.classList.toggle("is-playing", active);
      btn.classList.toggle("is-loading", loadingNow);
      btn.textContent = loadingNow ? "" : active ? "❚❚" : "▶";
      btn.title = loadingNow ? "Carregando faixa..." : active ? "Pausar prévia" : "Tocar prévia";
    }
  });
  renderQueueDrawer();
  if (typeof renderNowPlayingPanel === "function") {
    renderNowPlayingPanel();
  }
  if (typeof syncLyricsForCurrentTrack === "function") {
    syncLyricsForCurrentTrack();
  }
  if (typeof syncAlbumPagePlayButton === "function") {
    syncAlbumPagePlayButton();
  }
  updateMediaSessionPlaybackState();
}

function updateMiniPlayerCover(artist, album) {
  const coverBox = document.getElementById("mp-cover");
  const initialsEl = document.getElementById("mp-cover-initials");
  const imgEl = document.getElementById("mp-cover-img");

  const label = album && !album.toLowerCase().includes("faixas soltas") ? album : artist;
  const [c1, c2] = getCoverPalette(`${artist}|${album}`);
  const coverUrl = buildCoverUrl(artist, album);
  const initials = getInitials(label);

  coverBox.style.setProperty("--cover-bg-1", c1);
  coverBox.style.setProperty("--cover-bg-2", c2);
  initialsEl.textContent = initials;

  imgEl.classList.remove("loaded", "error");
  imgEl.onload = () => {
    imgEl.classList.add("loaded");
    if (typeof updateMediaSessionMetadata === "function") {
      updateMediaSessionMetadata({ artworkFailed: false });
    }
  };
  imgEl.onerror = () => {
    imgEl.classList.add("error");
    if (typeof updateMediaSessionMetadata === "function") {
      updateMediaSessionMetadata({ artworkFailed: true });
    }
  };
  imgEl.src = coverUrl;

  // Sincroniza capa grande e fundo dinâmico no modo Tela Cheia
  const fsCoverBox = document.getElementById("fs-cover");
  const fsInitialsEl = document.getElementById("fs-cover-initials");
  const fsImgEl = document.getElementById("fs-cover-img");
  const fsGradEl = document.getElementById("fs-backdrop-gradient");
  const fsBgImgEl = document.getElementById("fs-backdrop-img");

  if (fsGradEl) {
    fsGradEl.style.setProperty("--fs-bg-1", c1);
    fsGradEl.style.setProperty("--fs-bg-2", c2);
  }
  if (fsCoverBox) {
    fsCoverBox.style.setProperty("--cover-bg-1", c1);
    fsCoverBox.style.setProperty("--cover-bg-2", c2);
  }
  if (fsInitialsEl) fsInitialsEl.textContent = initials;
  if (fsImgEl) {
    fsImgEl.classList.remove("loaded", "error");
    if (fsBgImgEl) fsBgImgEl.classList.remove("has-image");
    fsImgEl.onload = () => {
      fsImgEl.classList.add("loaded");
      if (fsBgImgEl) {
        fsBgImgEl.style.backgroundImage = `url("${coverUrl.replaceAll('"', '\\"')}")`;
        fsBgImgEl.classList.add("has-image");
      }
    };
    fsImgEl.onerror = () => {
      fsImgEl.classList.add("error");
      if (fsBgImgEl) {
        fsBgImgEl.classList.remove("has-image");
        fsBgImgEl.style.backgroundImage = "";
      }
    };
    fsImgEl.src = coverUrl;
  }
}

function playFromQueue(queueItems, startIndex = 0, queueLabel = "", options = {}) {
  if (!queueItems || !queueItems.length) return;
  const forceShuffle = Boolean(options.forceShuffle);
  const forceSequential = Boolean(options.forceSequential);
  const clonedOriginal = queueItems.map((t) => ({ ...t }));

  if (forceShuffle) {
    setShuffleState(true, { rebuildQueue: false });
    state.player.originalQueue = clonedOriginal;
    state.player.queue = buildShuffledQueue(clonedOriginal, null, state.player.path);
    state.player.queueIndex = 0;
    state.player.manualQueueCount = 0;
    state.player.queueLabel = queueLabel;
    playPreviewTrack(state.player.queue[0], { preserveQueue: true });
    return;
  }

  const idx = Math.max(0, Math.min(startIndex, clonedOriginal.length - 1));
  const target = clonedOriginal[idx];

  // Se já está carregada exatamente esta faixa e mesma fila, apenas alterna play/pause
  const sameQueue =
    state.player.queueLabel === queueLabel &&
    state.player.originalQueue.length === clonedOriginal.length &&
    state.player.queue.some((t) => t.path === target.path);
  if (sameQueue && state.player.path === target.path && mpAudio.src && !state.player.needsInitialLoad) {
    playPreviewTrack(target, { preserveQueue: true });
    return;
  }

  state.player.originalQueue = clonedOriginal;
  state.player.manualQueueCount = 0;
  if (!forceSequential && state.player.shuffle && clonedOriginal.length > 1) {
    state.player.queue = buildShuffledQueue(clonedOriginal, target.path);
    state.player.queueIndex = 0;
  } else {
    state.player.queue = [...clonedOriginal];
    state.player.queueIndex = idx;
  }
  state.player.queueLabel = queueLabel;
  playPreviewTrack(state.player.queue[state.player.queueIndex], { preserveQueue: true });
}

async function playAudioElementWithAutoRetry(trackPath) {
  const attemptPlay = async (retryBust = false) => {
    const qs = retryBust ? `&r=${Date.now()}` : "";
    mpAudio.pause();
    mpAudio.src = `/api/stream?path=${encodeURIComponent(trackPath)}${qs}`;
    mpAudio.load();
    await mpAudio.play();
  };

  try {
    await attemptPlay(false);
    return true;
  } catch (err) {
    if (err && err.name === "AbortError") return false;
    if (state.player.path !== trackPath) return false;
    // Retry automatico unico se o Drive deu rate-limit/502 transitorio (NotSupportedError)
    const isSourceErr =
      (err && err.name === "NotSupportedError") ||
      (err && /no supported sources|failed to load/i.test(String(err.message || "")));
    if (isSourceErr) {
      await new Promise((resolve) => setTimeout(resolve, 600));
      if (state.player.path !== trackPath) return false;
      try {
        await attemptPlay(true);
        return true;
      } catch (err2) {
        if (err2 && err2.name === "AbortError") return false;
        throw err2;
      }
    }
    throw err;
  }
}

function formatPlaybackErrorMessage(err) {
  const raw = String((err && err.message) || err || "");
  if (/no supported sources|failed to load/i.test(raw)) {
    return "O Google Drive demorou ou limitou a resposta para esta faixa. Clique em Play novamente em alguns segundos.";
  }
  return raw || "Erro desconhecido ao reproduzir.";
}

async function loadAndPlayCurrentRestoredTrack() {
  if (!state.player.path) return;
  if (state.player.isLoading && Date.now() - (state.player.loadStartedAt || 0) < 1800) {
    return;
  }
  const dur = state.player.estimatedDuration;
  const resumeAt =
    state.player.savedCurrentTime > 1 && (!dur || state.player.savedCurrentTime < dur - 2)
      ? state.player.savedCurrentTime
      : null;

  state.player.needsInitialLoad = false;
  state.player.isLoading = true;
  state.player.loadStartedAt = Date.now();
  state.player.pendingSeekTime = resumeAt;
  syncTrackPlayButtons();

  try {
    const started = await playAudioElementWithAutoRetry(state.player.path);
    if (!started) return;
    recordRecentTrack({
      path: state.player.path,
      title: state.player.title,
      artist: state.player.artist,
      album: state.player.album,
    });
    saveLastTrackState(resumeAt ?? 0);
    updateMediaSessionMetadata();
    updateMediaSessionPlaybackState();
    updateMediaSessionPositionState();
  } catch (err) {
    if (err && err.name === "AbortError") return;
    state.player.isLoading = false;
    syncTrackPlayButtons();
    showToast(`Falha ao retomar reprodução: ${formatPlaybackErrorMessage(err)}`, "error");
  }
}

async function playPreviewTrack({ path, title, artist, album, duration = null }, options = {}) {
  if (!path) return;

  if (!options.preserveQueue) {
    state.player.originalQueue = [{ path, title, artist, album, duration }];
    state.player.queue = [...state.player.originalQueue];
    state.player.queueIndex = 0;
    state.player.manualQueueCount = 0;
    state.player.queueLabel = "";
  }

  if (state.player.path === path && state.player.needsInitialLoad) {
    await loadAndPlayCurrentRestoredTrack();
    return;
  }

  // Anti-duplo-clique: se a mesma faixa já está carregando/bufferizando, não cancela nem reinicia o stream
  if (state.player.path === path && state.player.isLoading && Date.now() - (state.player.loadStartedAt || 0) < 1800) {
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
  state.player.isLoading = true;
  state.player.loadStartedAt = Date.now();
  clearScheduledPrefetch();
  clearDurationHintTimer();

  mpEl.classList.remove("is-idle");
  mpPlayBtn.disabled = false;
  mpSeek.disabled = false;

  document.getElementById("mp-title").textContent = state.player.title;
  updateMiniPlayerSubtitle();
  updateMiniPlayerCover(state.player.artist, state.player.album);

  const initialDur = getEffectiveDuration();
  mpSeek.value = "0";
  mpSeek.max = initialDur ? String(initialDur) : "100";
  setSeekFillPct(0, initialDur || 100);
  mpCurTime.textContent = "0:00";
  mpDuration.textContent = initialDur
    ? formatDuration(initialDur)
    : "--:--";
  if (fsSeek) {
    fsSeek.value = "0";
    fsSeek.max = mpSeek.max;
  }
  if (fsCurTime) fsCurTime.textContent = "0:00";
  if (fsDuration) fsDuration.textContent = mpDuration.textContent;

  recordRecentTrack({
    path: state.player.path,
    title: state.player.title,
    artist: state.player.artist,
    album: state.player.album,
  });
  saveLastTrackState(0);
  syncTrackPlayButtons();
  updateMediaSessionMetadata();
  updateMediaSessionPositionState();

  try {
    const started = await playAudioElementWithAutoRetry(path);
    if (!started) return;
    updateMediaSessionMetadata();
    updateMediaSessionPlaybackState();
    updateMediaSessionPositionState();
  } catch (err) {
    if (err && err.name === "AbortError") return;
    state.player.isLoading = false;
    syncTrackPlayButtons();
    showToast(`Falha ao iniciar reprodução: ${formatPlaybackErrorMessage(err)}`, "error");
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
    state.player.manualQueueCount = Math.max(0, state.player.manualQueueCount - 1);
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
      // Se o elemento <audio> ficou em estado de erro anterior (networkState=3 ou error), recarrega o stream
      if (mpAudio.error || mpAudio.networkState === 3 || !mpAudio.src) {
        state.player.isLoading = true;
        state.player.loadStartedAt = Date.now();
        syncTrackPlayButtons();
        await playAudioElementWithAutoRetry(state.player.path);
      } else {
        await mpAudio.play();
      }
    } catch (err) {
      if (err && err.name === "AbortError") return;
      state.player.isLoading = false;
      showToast(`Erro ao reproduzir: ${formatPlaybackErrorMessage(err)}`, "error");
    }
  } else {
    mpAudio.pause();
  }
  syncTrackPlayButtons();
});

function syncSeekBarsImmediate(seconds) {
  const valStr = String(seconds);
  const formatted = formatDuration(seconds);
  const maxVal = getEffectiveDuration() || parseFloat(mpSeek.max) || 0;
  mpSeek.value = valStr;
  mpCurTime.textContent = formatted;
  if (fsSeek) fsSeek.value = valStr;
  if (fsCurTime) fsCurTime.textContent = formatted;
  setSeekFillPct(seconds, maxVal);
}

function performSafeSeek(targetSeconds) {
  if (!Number.isFinite(targetSeconds) || targetSeconds < 0) return;

  if (state.player.needsInitialLoad) {
    state.player.savedCurrentTime = targetSeconds;
    syncSeekBarsImmediate(targetSeconds);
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
      syncSeekBarsImmediate(clamped);
      mpAudio.currentTime = clamped;
      return;
    }
  }

  // Metadados/faixa ainda carregando: guarda alvo sem resetar a barra para 0
  state.player.pendingSeekTime = targetSeconds;
  syncSeekBarsImmediate(targetSeconds);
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

const PREFETCH_LOOKAHEAD = 3;
let _prefetchDelayTimer = null;

function clearScheduledPrefetch() {
  if (_prefetchDelayTimer) {
    clearTimeout(_prefetchDelayTimer);
    _prefetchDelayTimer = null;
  }
}

function schedulePrefetchAfterPlaying(expectedPath) {
  clearScheduledPrefetch();
  if (!expectedPath) return;
  // Aguarda 1.2s após 'playing' para garantir que a faixa atual não dispute banda com o prefetch
  _prefetchDelayTimer = setTimeout(() => {
    _prefetchDelayTimer = null;
    if (state.player.path === expectedPath && !mpAudio.paused && !mpAudio.ended && !state.player.isLoading) {
      prefetchNextInQueue();
    }
  }, 1200);
}

function requestTrackPrefetch(trackPath) {
  if (!trackPath) return;
  if (state.player.prefetchedPaths.has(trackPath)) return;
  if (state.player.prefetchedPaths.size >= 64) {
    state.player.prefetchedPaths.clear();
  }
  state.player.prefetchedPaths.add(trackPath);
  fetch(`/api/stream/prefetch?path=${encodeURIComponent(trackPath)}`, {
    method: "POST",
    keepalive: true,
  }).catch(() => {
    state.player.prefetchedPaths.delete(trackPath);
  });
}

function prefetchNextInQueue(lookahead = PREFETCH_LOOKAHEAD) {
  const queueLen = state.player.queue.length;
  if (state.player.queueIndex < 0 || !queueLen) {
    return;
  }
  const maxAhead = Math.min(Math.max(1, lookahead), Math.max(1, queueLen - 1));
  const seen = new Set();
  if (state.player.path) seen.add(state.player.path);

  for (let offset = 1; offset <= maxAhead; offset += 1) {
    let nextIdx = state.player.queueIndex + offset;
    if (nextIdx >= queueLen) {
      if (state.player.repeatMode === "all" && queueLen > 1) {
        nextIdx = nextIdx % queueLen;
      } else {
        break;
      }
    }
    const nextItem = state.player.queue[nextIdx];
    if (!nextItem || !nextItem.path || seen.has(nextItem.path)) continue;
    seen.add(nextItem.path);
    requestTrackPrefetch(nextItem.path);
  }
}

mpAudio.addEventListener("play", () => {
  updateMediaSessionMetadata();
  updateMediaSessionPlaybackState();
  updateMediaSessionPositionState();
});

mpAudio.addEventListener("playing", () => {
  state.player.isLoading = false;
  state.player.isSeekingAudio = false;
  syncTrackPlayButtons();
  saveLastTrackState();
  updateMediaSessionMetadata();
  updateMediaSessionPlaybackState();
  updateMediaSessionPositionState();
  schedulePrefetchAfterPlaying(state.player.path);
  if (state.player.path && !getEffectiveDuration()) {
    fetchStreamDurationHint(state.player.path, 0);
  }
});

mpAudio.addEventListener("canplay", () => {
  state.player.isLoading = false;
  applyPendingSeekIfReady();
  updateSeekUi();
  syncTrackPlayButtons();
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
  updateMediaSessionPositionState();
});

mpAudio.addEventListener("pause", () => {
  syncTrackPlayButtons();
  saveLastTrackState();
  updateMediaSessionPlaybackState();
  updateMediaSessionPositionState();
});

mpAudio.addEventListener("ended", () => {
  saveLastTrackState(0);
  syncTrackPlayButtons();
  updateMediaSessionPlaybackState();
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
    const durText = formatDuration(dur);
    mpDuration.textContent = durText;
    if (fsDuration) fsDuration.textContent = durText;
    if (parseFloat(mpSeek.max) !== dur) {
      mpSeek.max = String(dur);
    }
    if (fsSeek && parseFloat(fsSeek.max) !== dur) {
      fsSeek.max = String(dur);
    }
  } else {
    mpDuration.textContent = "--:--";
    if (fsDuration) fsDuration.textContent = "--:--";
  }

  // Não sobrescreve a posição visual da barra enquanto usuário arrasta ou seek está em curso
  if (state.player.isSeeking || state.player.isSeekingAudio || state.player.pendingSeekTime !== null) {
    return;
  }

  const cur = mpAudio.src ? mpAudio.currentTime || 0 : state.player.savedCurrentTime || 0;
  const curText = formatDuration(cur);
  mpCurTime.textContent = curText;
  if (fsCurTime) fsCurTime.textContent = curText;
  if (dur !== null) {
    const clampedNum = Math.min(cur, dur);
    const clamped = String(clampedNum);
    mpSeek.value = clamped;
    if (fsSeek) fsSeek.value = clamped;
    setSeekFillPct(clampedNum, dur);
  } else {
    setSeekFillPct(0, 100);
  }
  if (typeof updateActiveLyricLine === "function") {
    updateActiveLyricLine(cur);
  }

  if (mpAudio.src && !mpAudio.paused && Date.now() - state.player.lastSavedAt > 3500) {
    saveLastTrackState(cur);
    updateMediaSessionPositionState();
  }
}

mpAudio.addEventListener("timeupdate", updateSeekUi);
mpAudio.addEventListener("loadedmetadata", () => {
  if (state.player.path && Number.isFinite(mpAudio.duration) && mpAudio.duration > 0) {
    saveTrackDurationCache(state.player.path, mpAudio.duration);
    if (state.activeAlbum) renderAlbumPage();
  }
  applyPendingSeekIfReady();
  updateSeekUi();
  saveLastTrackState();
  updateMediaSessionMetadata();
  updateMediaSessionPositionState();
});
mpAudio.addEventListener("durationchange", () => {
  applyPendingSeekIfReady();
  updateSeekUi();
  updateMediaSessionPositionState();
});
mpAudio.addEventListener("progress", applyPendingSeekIfReady);

[mpSeek, fsSeek].forEach((seekInput) => {
  if (!seekInput) return;

  ["pointerdown", "mousedown", "touchstart"].forEach((evName) => {
    seekInput.addEventListener(evName, () => {
      state.player.isSeeking = true;
    });
  });

  ["pointerup", "mouseup", "touchend", "pointercancel"].forEach((evName) => {
    seekInput.addEventListener(evName, () => {
      if (state.player.isSeeking) {
        const target = parseFloat(seekInput.value);
        state.player.isSeeking = false;
        const baseline = mpAudio.src ? mpAudio.currentTime || 0 : state.player.savedCurrentTime || 0;
        if (Number.isFinite(target) && Math.abs(target - baseline) > 0.35) {
          performSafeSeek(target);
        }
      }
    });
  });

  seekInput.addEventListener("input", () => {
    state.player.isSeeking = true;
    const val = parseFloat(seekInput.value);
    if (Number.isFinite(val)) {
      const formatted = formatDuration(val);
      mpCurTime.textContent = formatted;
      if (fsCurTime) fsCurTime.textContent = formatted;
      if (seekInput !== mpSeek) mpSeek.value = String(val);
      if (fsSeek && seekInput !== fsSeek) fsSeek.value = String(val);
      const maxVal = getEffectiveDuration() || parseFloat(mpSeek.max) || 0;
      setSeekFillPct(val, maxVal);
    }
  });

  seekInput.addEventListener("change", () => {
    const target = parseFloat(seekInput.value);
    state.player.isSeeking = false;
    if (Number.isFinite(target)) {
      performSafeSeek(target);
    }
  });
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

mpVolume.addEventListener("change", () => {
  saveLastTrackState();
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
  saveLastTrackState();
});

window.addEventListener("beforeunload", () => {
  saveLastTrackState(null, { syncServer: true, useBeacon: true });
});

window.addEventListener("pagehide", () => {
  saveLastTrackState(null, { syncServer: true, useBeacon: true });
});

// --- Spotify-style Right-Click Context Menu & Track Management Modals ---

const ctxMenuEl = document.getElementById("track-context-menu");

function extractTrackFromElement(el) {
  if (!el) return null;
  const path = (el.dataset.trackPath || "").trim();
  if (!path) return null;
  const parts = path.split("/").filter(Boolean);
  const filename = parts[parts.length - 1] || path;
  const title = el.dataset.trackTitle || formatTrackDisplayTitle(filename);
  const artist = el.dataset.trackArtist || (parts.length >= 2 ? parts[0] : "");
  const album = el.dataset.trackAlbum || (parts.length >= 3 ? parts.slice(1, -1).join("/") : "");
  return { path, title, artist, album, filename };
}

function closeTrackContextMenu() {
  if (!ctxMenuEl) return;
  ctxMenuEl.classList.add("hidden");
  state.contextTrack = null;
}

const albumCtxMenuEl = document.getElementById("album-context-menu");

function closeAlbumContextMenu() {
  if (!albumCtxMenuEl) return;
  albumCtxMenuEl.classList.add("hidden");
  state.contextAlbum = null;
}

function extractAlbumFromContextTarget(targetEl) {
  if (!targetEl) return null;
  const card = targetEl.closest("[data-open-album-artist][data-open-album-name]");
  if (card) {
    return {
      artist: card.dataset.openAlbumArtist || "",
      album: card.dataset.openAlbumName || "",
    };
  }
  const homeAlb = targetEl.closest(".home-album-card[data-home-album-idx]");
  if (homeAlb) {
    const idx = parseInt(homeAlb.dataset.homeAlbumIdx, 10);
    const alb = (state.homeRandomAlbums || [])[idx];
    if (alb && alb.artist && alb.album) {
      return { artist: alb.artist, album: alb.album };
    }
  }
  if (targetEl.closest("#album-hero-cover") && state.activeAlbum) {
    return { artist: state.activeAlbum.artist, album: state.activeAlbum.album };
  }
  return null;
}

function openAlbumContextMenu(albumInfo, clientX, clientY) {
  if (!albumCtxMenuEl || !albumInfo || !albumInfo.artist || !albumInfo.album) return;
  closeTrackContextMenu();
  state.contextAlbum = albumInfo;

  const parsed = parseAlbumTitleAndYear(albumInfo.album);
  document.getElementById("ctx-album-title").textContent = parsed.cleanTitle || albumInfo.album;
  document.getElementById("ctx-album-artist").textContent = albumInfo.artist;

  albumCtxMenuEl.classList.remove("hidden");
  albumCtxMenuEl.style.left = "0px";
  albumCtxMenuEl.style.top = "0px";

  const rect = albumCtxMenuEl.getBoundingClientRect();
  const pad = 10;
  let left = clientX;
  let top = clientY;
  if (left + rect.width + pad > window.innerWidth) {
    left = Math.max(pad, window.innerWidth - rect.width - pad);
  }
  if (top + rect.height + pad > window.innerHeight) {
    top = Math.max(pad, window.innerHeight - rect.height - pad);
  }
  albumCtxMenuEl.style.left = `${left}px`;
  albumCtxMenuEl.style.top = `${top}px`;
}

function openTrackContextMenu(track, clientX, clientY) {
  if (!ctxMenuEl || !track || !track.path) return;
  closeAlbumContextMenu();
  state.contextTrack = track;

  document.getElementById("ctx-track-title").textContent = track.title || track.filename;
  document.getElementById("ctx-track-artist").textContent = track.album
    ? `${track.artist} · ${track.album}`
    : track.artist || track.path;

  const isFav = isTrackFavorite(track.path);
  document.getElementById("ctx-fav-icon").textContent = isFav ? "♥" : "♡";
  document.getElementById("ctx-fav-label").textContent = isFav
    ? "Remover de Músicas Curtidas"
    : "Adicionar a Músicas Curtidas";

  ctxMenuEl.classList.remove("hidden");
  ctxMenuEl.style.left = "0px";
  ctxMenuEl.style.top = "0px";

  const rect = ctxMenuEl.getBoundingClientRect();
  const pad = 10;
  let left = clientX;
  let top = clientY;
  if (left + rect.width + pad > window.innerWidth) {
    left = Math.max(pad, window.innerWidth - rect.width - pad);
  }
  if (top + rect.height + pad > window.innerHeight) {
    top = Math.max(pad, window.innerHeight - rect.height - pad);
  }
  ctxMenuEl.style.left = `${left}px`;
  ctxMenuEl.style.top = `${top}px`;
}

document.addEventListener("contextmenu", (e) => {
  const trackEl = e.target.closest("[data-track-path]");
  if (trackEl) {
    const track = extractTrackFromElement(trackEl);
    if (!track) return;
    e.preventDefault();
    openTrackContextMenu(track, e.clientX, e.clientY);
    return;
  }
  const albumInfo = extractAlbumFromContextTarget(e.target);
  if (albumInfo) {
    e.preventDefault();
    openAlbumContextMenu(albumInfo, e.clientX, e.clientY);
    return;
  }
  closeTrackContextMenu();
  closeAlbumContextMenu();
});

document.addEventListener("click", (e) => {
  if (ctxMenuEl && !ctxMenuEl.classList.contains("hidden") && !e.target.closest("#track-context-menu")) {
    closeTrackContextMenu();
  }
  if (albumCtxMenuEl && !albumCtxMenuEl.classList.contains("hidden") && !e.target.closest("#album-context-menu")) {
    closeAlbumContextMenu();
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key === "F11" && state.player.path) {
    e.preventDefault();
    toggleFullscreenPlayer();
    return;
  }
  if (e.key === "Escape") {
    if (ctxMenuEl && !ctxMenuEl.classList.contains("hidden")) {
      closeTrackContextMenu();
      return;
    }
    if (albumCtxMenuEl && !albumCtxMenuEl.classList.contains("hidden")) {
      closeAlbumContextMenu();
      return;
    }
    const editAlbModal = document.getElementById("edit-album-modal");
    if (editAlbModal && !editAlbModal.classList.contains("hidden")) {
      editAlbModal.classList.add("hidden");
      return;
    }
    if (state.player.queueOpen) {
      toggleQueueDrawer(false);
      return;
    }
    if (state.player.lyricsOpen && typeof toggleLyricsDrawer === "function") {
      toggleLyricsDrawer(false);
      return;
    }
    if (state.player.nowPlayingOpen) {
      toggleNowPlayingPanel(false);
      return;
    }
    if (state.player.fullscreenOpen) {
      toggleFullscreenPlayer(false);
    }
  }
});

window.addEventListener(
  "scroll",
  () => {
    closeTrackContextMenu();
    closeAlbumContextMenu();
  },
  true
);
window.addEventListener("resize", () => {
  closeTrackContextMenu();
  closeAlbumContextMenu();
});

if (albumCtxMenuEl) {
  albumCtxMenuEl.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-album-ctx-action]");
    if (!btn || !state.contextAlbum) return;
    const albInfo = { ...state.contextAlbum };
    const action = btn.dataset.albumCtxAction;
    closeAlbumContextMenu();

    if (action === "open") {
      openAlbumPage(albInfo.artist, albInfo.album);
    } else if (action === "play" || action === "shuffle") {
      try {
        let tree = state.expandedArtists.get(albInfo.artist);
        if (!tree) {
          tree = await apiFetch(`/api/catalog/artist/${encodeURIComponent(albInfo.artist)}`);
          state.expandedArtists.set(albInfo.artist, tree);
        }
        const found = (tree.albums || []).find(
          (a) => a.album.toLowerCase() === albInfo.album.toLowerCase()
        );
        if (!found || !found.tracks || !found.tracks.length) {
          showToast("Nenhuma faixa encontrada neste álbum.", "warn");
          return;
        }
        const queueItems = found.tracks.map((t) => ({
          path: t.path,
          title: formatTrackDisplayTitle(t.filename),
          artist: tree.artist,
          album: found.album,
        }));
        const label = parseAlbumTitleAndYear(found.album).cleanTitle || found.album;
        playFromQueue(queueItems, 0, label, {
          forceShuffle: action === "shuffle",
          forceSequential: action === "play",
        });
      } catch (err) {
        showToast(`Erro ao carregar álbum: ${err.message}`, "error");
      }
    } else if (action === "edit") {
      openEditAlbumModal(albInfo.artist, albInfo.album);
    }
  });
}

// Modal: Editar Nome / Capa do Álbum no Drive
let _editAlbumCoverDataUrl = "";
let _editAlbumTarget = null;

function setEditAlbumPreviewSrc(src, statusText = "Capa atual") {
  const img = document.getElementById("edit-album-cover-img");
  const statusEl = document.getElementById("edit-album-cover-status");
  if (statusEl) statusEl.textContent = statusText;
  if (!img) return;
  img.classList.remove("loaded", "error");
  if (!src) {
    img.src = "";
    img.classList.add("error");
    return;
  }
  img.onload = () => img.classList.add("loaded");
  img.onerror = () => img.classList.add("error");
  img.src = src;
}

function openEditAlbumModal(artist, album) {
  _editAlbumTarget = { artist, album };
  _editAlbumCoverDataUrl = "";

  const isLoose = album.toLowerCase().includes("faixas soltas");
  const parsed = parseAlbumTitleAndYear(album);
  const knownYear = getKnownAlbumYear(artist, album, parsed.year);

  document.getElementById("edit-album-orig-label").textContent = `${artist} / ${album}`;
  document.getElementById("edit-album-name").value = isLoose ? "" : parsed.cleanTitle || album;
  document.getElementById("edit-album-year").value = knownYear || "";
  document.getElementById("edit-album-rename-folder").checked = true;
  document.getElementById("edit-album-cover-url").value = "";
  document.getElementById("edit-album-auto-cover").checked = false;
  document.getElementById("edit-album-cover-file").value = "";
  document.getElementById("btn-edit-album-clear-file").classList.add("hidden");
  document.getElementById("edit-album-job-panel").classList.add("hidden");
  document.getElementById("edit-album-job-log").textContent = "";
  const saveBtn = document.getElementById("btn-save-edit-album");
  saveBtn.disabled = false;
  saveBtn.textContent = "Salvar no Drive";

  setEditAlbumPreviewSrc(buildCoverUrl(artist, album), "Capa atual");
  document.getElementById("edit-album-modal").classList.remove("hidden");
}

["btn-close-edit-album-modal", "btn-cancel-edit-album"].forEach((id) => {
  const el = document.getElementById(id);
  if (el) {
    el.addEventListener("click", () => {
      document.getElementById("edit-album-modal").classList.add("hidden");
    });
  }
});

(function initEditAlbumModalHandlers() {
  const pickBtn = document.getElementById("btn-edit-album-pick-file");
  const fileInput = document.getElementById("edit-album-cover-file");
  const clearBtn = document.getElementById("btn-edit-album-clear-file");
  const urlInput = document.getElementById("edit-album-cover-url");
  const autoCheck = document.getElementById("edit-album-auto-cover");
  const saveBtn = document.getElementById("btn-save-edit-album");

  if (pickBtn && fileInput) {
    pickBtn.addEventListener("click", () => fileInput.click());
    fileInput.addEventListener("change", () => {
      const file = fileInput.files && fileInput.files[0];
      if (!file) return;
      if (file.size > 5 * 1024 * 1024) {
        showToast("A imagem deve ter no máximo 5 MB.", "error");
        fileInput.value = "";
        return;
      }
      const reader = new FileReader();
      reader.onload = () => {
        _editAlbumCoverDataUrl = String(reader.result || "");
        if (urlInput) urlInput.value = "";
        if (autoCheck) autoCheck.checked = false;
        if (clearBtn) clearBtn.classList.remove("hidden");
        setEditAlbumPreviewSrc(_editAlbumCoverDataUrl, `Nova capa (${file.name})`);
      };
      reader.readAsDataURL(file);
    });
  }

  if (clearBtn) {
    clearBtn.addEventListener("click", () => {
      _editAlbumCoverDataUrl = "";
      if (fileInput) fileInput.value = "";
      if (urlInput) urlInput.value = "";
      if (autoCheck) autoCheck.checked = false;
      clearBtn.classList.add("hidden");
      if (_editAlbumTarget) {
        setEditAlbumPreviewSrc(
          buildCoverUrl(_editAlbumTarget.artist, _editAlbumTarget.album),
          "Capa atual"
        );
      }
    });
  }

  if (urlInput) {
    urlInput.addEventListener("input", () => {
      const val = urlInput.value.trim();
      if (val) {
        _editAlbumCoverDataUrl = "";
        if (fileInput) fileInput.value = "";
        if (autoCheck) autoCheck.checked = false;
        if (clearBtn) clearBtn.classList.remove("hidden");
        if (/^https?:\/\//i.test(val)) {
          setEditAlbumPreviewSrc(val, "Nova capa (URL)");
        }
      } else if (!_editAlbumCoverDataUrl && _editAlbumTarget) {
        if (clearBtn) clearBtn.classList.add("hidden");
        setEditAlbumPreviewSrc(
          buildCoverUrl(_editAlbumTarget.artist, _editAlbumTarget.album),
          "Capa atual"
        );
      }
    });
  }

  if (autoCheck) {
    autoCheck.addEventListener("change", () => {
      if (autoCheck.checked) {
        _editAlbumCoverDataUrl = "";
        if (fileInput) fileInput.value = "";
        if (urlInput) urlInput.value = "";
        if (clearBtn) clearBtn.classList.remove("hidden");
        const statusEl = document.getElementById("edit-album-cover-status");
        if (statusEl) statusEl.textContent = "Buscar automática";
      } else if (!_editAlbumCoverDataUrl && _editAlbumTarget) {
        if (clearBtn) clearBtn.classList.add("hidden");
        const statusEl = document.getElementById("edit-album-cover-status");
        if (statusEl) statusEl.textContent = "Capa atual";
      }
    });
  }

  if (saveBtn) {
    saveBtn.addEventListener("click", async () => {
      if (!_editAlbumTarget) return;
      const { artist, album: oldAlbum } = _editAlbumTarget;
      const newAlbum = document.getElementById("edit-album-name").value.trim();
      const year = document.getElementById("edit-album-year").value.trim();
      const renameFolder = document.getElementById("edit-album-rename-folder").checked;
      const coverUrl = urlInput ? urlInput.value.trim() : "";
      const autoFetchCover = autoCheck ? autoCheck.checked : false;

      if (
        !_editAlbumCoverDataUrl &&
        !coverUrl &&
        !autoFetchCover &&
        !year &&
        (!newAlbum || newAlbum.toLowerCase() === oldAlbum.toLowerCase())
      ) {
        showToast("Altere o nome, o ano ou selecione uma nova capa.", "warn");
        return;
      }

      const panel = document.getElementById("edit-album-job-panel");
      const titleEl = document.getElementById("edit-album-job-title");
      const logEl = document.getElementById("edit-album-job-log");
      panel.classList.remove("hidden");
      titleEl.textContent = "Atualizando arquivos do álbum no Drive...";
      logEl.textContent = "";
      saveBtn.disabled = true;
      saveBtn.textContent = "Salvando...";

      try {
        const res = await apiFetch("/api/catalog/album/edit", {
          method: "POST",
          body: JSON.stringify({
            artist,
            old_album: oldAlbum,
            new_album: newAlbum,
            year,
            rename_folder: renameFolder,
            cover_data_url: _editAlbumCoverDataUrl,
            cover_url: coverUrl,
            auto_fetch_cover: autoFetchCover,
          }),
        });

        pollJob(res.job_id, {
          onLog: (lines) => {
            logEl.textContent += lines.join("\n") + "\n";
            logEl.scrollTop = logEl.scrollHeight;
          },
          onDone: async (result) => {
            const safeRes = result && typeof result === "object" ? result : {};
            const finalFolder = safeRes.new_folder || oldAlbum;
            titleEl.textContent = `Concluído (${safeRes.updated_count || 0} faixa(s) atualizada(s))`;
            saveBtn.disabled = false;
            saveBtn.textContent = "Salvar no Drive";

            // Atualiza o alvo do modal caso o usuário edite novamente sem fechar
            _editAlbumTarget = { artist, album: finalFolder };
            document.getElementById("edit-album-orig-label").textContent = `${artist} / ${finalFolder}`;
            _editAlbumCoverDataUrl = "";
            if (fileInput) fileInput.value = "";
            if (urlInput) urlInput.value = "";
            if (autoCheck) autoCheck.checked = false;
            if (clearBtn) clearBtn.classList.add("hidden");

            showToast(`Álbum "${safeRes.new_album || finalFolder}" atualizado no Drive!`);

            // Cache-busting das capas (antiga e nova) + recarregamento do artista/álbum
            bumpCoverVersion(artist, oldAlbum);
            bumpCoverVersion(artist, finalFolder);
            if (safeRes.new_album) bumpCoverVersion(artist, safeRes.new_album);
            setEditAlbumPreviewSrc(buildCoverUrl(artist, finalFolder), "Capa atualizada");

            if (safeRes.year) {
              state.albumYears[`${artist.toLowerCase()}|${finalFolder.toLowerCase()}`] = safeRes.year;
            }

            // Recarrega detalhes do artista expandido e catálogo
            state.expandedArtists.delete(artist);
            await loadCatalog({ silent: true });
            try {
              const freshTree = await apiFetch(`/api/catalog/artist/${encodeURIComponent(artist)}`);
              state.expandedArtists.set(artist, freshTree);
              renderCatalog();
            } catch {
              // ignore
            }

            // Se a página deste álbum estiver aberta, atualiza para o novo nome/capa
            if (
              state.activeAlbum &&
              state.activeAlbum.artist.toLowerCase() === artist.toLowerCase() &&
              state.activeAlbum.album.toLowerCase() === oldAlbum.toLowerCase()
            ) {
              await openAlbumPage(artist, finalFolder);
            }

            // Atualiza capa no mini player se uma faixa deste álbum estiver tocando
            if (
              state.player.artist &&
              state.player.artist.toLowerCase() === artist.toLowerCase() &&
              (state.player.album || "").toLowerCase() === oldAlbum.toLowerCase()
            ) {
              state.player.album = finalFolder;
              updateMiniPlayerSubtitle();
              updateMiniPlayerCover(artist, finalFolder);
            }
          },
          onError: (errMsg) => {
            const msg = typeof errMsg === "string" && errMsg.trim() ? errMsg : "Falha ao atualizar álbum.";
            titleEl.textContent = "Falha ao atualizar álbum";
            if (!logEl.textContent.trim()) {
              logEl.textContent = `${msg}\n`;
            }
            saveBtn.disabled = false;
            saveBtn.textContent = "Salvar no Drive";
            showToast(`Erro ao atualizar álbum: ${msg}`, "error");
          },
        });
      } catch (err) {
        titleEl.textContent = "Erro";
        logEl.textContent = `${err.message}\n`;
        saveBtn.disabled = false;
        saveBtn.textContent = "Salvar no Drive";
        showToast(`Erro: ${err.message}`, "error");
      }
    });
  }
})();

ctxMenuEl.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-ctx-action]");
  if (!btn || !state.contextTrack) return;
  const track = { ...state.contextTrack };
  const action = btn.dataset.ctxAction;
  closeTrackContextMenu();

  if (action === "play") {
    playPreviewTrack(track);
  } else if (action === "add-to-queue") {
    addTrackToQueue(track);
  } else if (action === "favorite") {
    toggleFavoriteTrack(track);
  } else if (action === "add-to-playlist") {
    openAddToPlaylistModal(track);
  } else if (action === "edit-meta") {
    openEditMetadataModal(track);
  } else if (action === "replace") {
    openReplaceModal(track.path);
  } else if (action === "delete") {
    openDeleteTrackModal(track);
  }
});

// Modal: Adicionar à Playlist
async function openAddToPlaylistModal(track) {
  state.addToPlTargetTrack = track;
  document.getElementById("add-to-pl-track-label").textContent = `${track.artist} — ${track.title}`;
  const listEl = document.getElementById("add-to-pl-list");
  document.getElementById("add-to-playlist-modal").classList.remove("hidden");

  let names = (state.remotePlaylists || []).length
    ? [...state.remotePlaylists]
    : (state.homePlaylistSummaries || []).map((p) => p.filename);

  if (!names.length) {
    listEl.innerHTML = `<p class="muted">Carregando playlists do Drive...</p>`;
    try {
      const res = await apiFetch("/api/playlists/remote");
      names = res.playlists || [];
      state.remotePlaylists = names;
    } catch (err) {
      listEl.innerHTML = `<p class="danger-text">Erro ao listar playlists: ${escapeHtml(err.message)}</p>`;
      return;
    }
  }

  const others = names.filter((f) => f.toLowerCase() !== FAVORITES_PLAYLIST_FILENAME.toLowerCase());
  const allOptions = [
    { filename: FAVORITES_PLAYLIST_FILENAME, label: "♥ Músicas Curtidas" },
    ...others.map((f) => ({ filename: f, label: f.replace(/\.m3u8?$/i, "") })),
  ];

  listEl.innerHTML = allOptions
    .map(
      (opt) => `
      <button type="button" class="add-to-pl-item" data-target-pl="${escapeHtml(opt.filename)}">
        <span>${escapeHtml(opt.label)}</span>
        <span class="badge">+ Adicionar</span>
      </button>
    `
    )
    .join("");
}

["btn-close-add-to-pl-modal", "btn-cancel-add-to-pl-modal"].forEach((id) => {
  document.getElementById(id).addEventListener("click", () => {
    document.getElementById("add-to-playlist-modal").classList.add("hidden");
  });
});

document.getElementById("add-to-pl-list").addEventListener("click", async (e) => {
  const btn = e.target.closest(".add-to-pl-item");
  if (!btn || btn.disabled || !state.addToPlTargetTrack) return;
  const filename = btn.dataset.targetPl;
  const track = state.addToPlTargetTrack;
  btn.disabled = true;
  const badge = btn.querySelector(".badge");
  if (badge) badge.textContent = "Adicionando...";

  try {
    const res = await apiFetch(`/api/playlists/remote/${encodeURIComponent(filename)}/add-track`, {
      method: "POST",
      body: JSON.stringify({ path: track.path }),
    });
    if (res.already_exists) {
      if (badge) badge.textContent = "Já existe";
      showToast(`Essa música já está em '${filename.replace(/\.m3u8?$/i, "")}'.`, "warn");
    } else {
      if (badge) {
        badge.className = "badge badge-accent";
        badge.textContent = "Adicionada!";
      }
      if (filename.toLowerCase() === FAVORITES_PLAYLIST_FILENAME.toLowerCase()) {
        await loadFavoritesFromServer();
      } else {
        loadHomePlaylists(true, { silent: true });
      }
      if (state.activePlaylist && state.activePlaylist.filename.toLowerCase() === filename.toLowerCase()) {
        await openExistingPlaylist(state.activePlaylist.filename);
      }
      showToast(`'${track.title}' adicionada em '${filename.replace(/\.m3u8?$/i, "")}'!`);
    }
  } catch (err) {
    btn.disabled = false;
    if (badge) badge.textContent = "+ Adicionar";
    showToast(`Erro ao adicionar: ${err.message}`, "error");
  }
});

// Modal: Arrumar Música / Editar Metadados (com alteração de capa e busca na internet)
let _editMetaCoverDataUrl = "";
let _editMetaOrigTrack = null;

function setEditMetaCoverPreview(src, statusText = "Capa atual") {
  const img = document.getElementById("edit-meta-cover-img");
  const statusEl = document.getElementById("edit-meta-cover-status");
  if (statusEl) statusEl.textContent = statusText;
  if (!img) return;
  img.classList.remove("loaded", "error");
  if (!src) {
    img.src = "";
    img.classList.add("error");
    return;
  }
  img.onload = () => img.classList.add("loaded");
  img.onerror = () => img.classList.add("error");
  img.src = src;
}

function resetEditMetaCoverControls(artist, album) {
  _editMetaCoverDataUrl = "";
  const fileInput = document.getElementById("edit-meta-cover-file");
  const urlInput = document.getElementById("edit-meta-cover-url");
  const clearBtn = document.getElementById("btn-edit-meta-clear-file");
  const resultsEl = document.getElementById("edit-meta-cover-results");
  if (fileInput) fileInput.value = "";
  if (urlInput) urlInput.value = "";
  if (clearBtn) clearBtn.classList.add("hidden");
  if (resultsEl) {
    resultsEl.innerHTML = "";
    resultsEl.classList.add("hidden");
  }
  setEditMetaCoverPreview(artist ? buildCoverUrl(artist, album || "") : "", "Capa atual");
}

async function openEditMetadataModal(track) {
  state.editMetaTargetPath = track.path;
  _editMetaOrigTrack = { ...track };
  document.getElementById("edit-meta-path").textContent = track.path;
  document.getElementById("edit-meta-title").value = track.title || "";
  document.getElementById("edit-meta-artist").value = track.artist || "";
  document.getElementById("edit-meta-album-artist").value = track.artist || "";
  document.getElementById("edit-meta-album").value = track.album || "";
  document.getElementById("edit-meta-year").value = "";
  document.getElementById("edit-meta-track").value = "";
  document.getElementById("edit-meta-filename").value = track.filename || track.path.split("/").pop() || "";
  document.getElementById("edit-meta-fetch-cover").checked = true;
  document.getElementById("edit-meta-organize-folder").checked = false;
  document.getElementById("edit-meta-job-panel").classList.add("hidden");
  document.getElementById("edit-meta-job-log").textContent = "";
  document.getElementById("btn-save-edit-meta").disabled = false;
  resetEditMetaCoverControls(track.artist || "", track.album || "");
  document.getElementById("edit-meta-modal").classList.remove("hidden");

  try {
    const meta = await apiFetch(`/api/catalog/track/metadata?path=${encodeURIComponent(track.path)}`);
    document.getElementById("edit-meta-title").value = meta.title || "";
    document.getElementById("edit-meta-artist").value = meta.artist || "";
    document.getElementById("edit-meta-album-artist").value = meta.album_artist || meta.artist || "";
    document.getElementById("edit-meta-album").value = meta.album || "";
    document.getElementById("edit-meta-year").value = meta.year || "";
    document.getElementById("edit-meta-track").value = meta.track ? String(meta.track) : "";
    document.getElementById("edit-meta-filename").value = meta.filename || "";
    if (!_editMetaCoverDataUrl && !document.getElementById("edit-meta-cover-url").value.trim()) {
      setEditMetaCoverPreview(
        buildCoverUrl(meta.artist || track.artist || "", meta.album || track.album || ""),
        meta.has_cover ? "Capa embutida" : "Capa atual"
      );
    }
  } catch {
    // mantem valores preenchidos do DOM
  }
}

["btn-close-edit-meta-modal", "btn-cancel-edit-meta"].forEach((id) => {
  document.getElementById(id).addEventListener("click", () => {
    document.getElementById("edit-meta-modal").classList.add("hidden");
  });
});

(function initEditMetaCoverControls() {
  const pickBtn = document.getElementById("btn-edit-meta-pick-file");
  const fileInput = document.getElementById("edit-meta-cover-file");
  const clearBtn = document.getElementById("btn-edit-meta-clear-file");
  const urlInput = document.getElementById("edit-meta-cover-url");
  const searchBtn = document.getElementById("btn-edit-meta-search-cover");
  const resultsEl = document.getElementById("edit-meta-cover-results");

  if (pickBtn && fileInput) {
    pickBtn.addEventListener("click", () => fileInput.click());
    fileInput.addEventListener("change", () => {
      const file = fileInput.files && fileInput.files[0];
      if (!file) return;
      if (file.size > 5 * 1024 * 1024) {
        showToast("A imagem deve ter no máximo 5 MB.", "error");
        fileInput.value = "";
        return;
      }
      const reader = new FileReader();
      reader.onload = () => {
        _editMetaCoverDataUrl = String(reader.result || "");
        if (urlInput) urlInput.value = "";
        if (resultsEl) {
          resultsEl.querySelectorAll(".cover-cand-btn").forEach((b) => b.classList.remove("active"));
        }
        if (clearBtn) clearBtn.classList.remove("hidden");
        setEditMetaCoverPreview(_editMetaCoverDataUrl, `Nova capa (${file.name})`);
      };
      reader.readAsDataURL(file);
    });
  }

  if (clearBtn) {
    clearBtn.addEventListener("click", () => {
      const art = document.getElementById("edit-meta-artist").value.trim() || (_editMetaOrigTrack?.artist || "");
      const alb = document.getElementById("edit-meta-album").value.trim() || (_editMetaOrigTrack?.album || "");
      resetEditMetaCoverControls(art, alb);
    });
  }

  if (urlInput) {
    urlInput.addEventListener("input", () => {
      const val = urlInput.value.trim();
      if (val) {
        _editMetaCoverDataUrl = "";
        if (fileInput) fileInput.value = "";
        if (clearBtn) clearBtn.classList.remove("hidden");
        if (/^https?:\/\//i.test(val)) {
          setEditMetaCoverPreview(val, "Nova capa (URL)");
        }
      } else if (!_editMetaCoverDataUrl) {
        if (clearBtn) clearBtn.classList.add("hidden");
        const art = document.getElementById("edit-meta-artist").value.trim() || (_editMetaOrigTrack?.artist || "");
        const alb = document.getElementById("edit-meta-album").value.trim() || (_editMetaOrigTrack?.album || "");
        setEditMetaCoverPreview(buildCoverUrl(art, alb), "Capa atual");
      }
    });
  }

  if (searchBtn) {
    searchBtn.addEventListener("click", async () => {
      const artist = document.getElementById("edit-meta-artist").value.trim();
      const title = document.getElementById("edit-meta-title").value.trim();
      const album = document.getElementById("edit-meta-album").value.trim();
      if (!artist && !title && !album) {
        showToast("Preencha artista, título ou álbum nos metadados para buscar capas.", "warn");
        return;
      }
      searchBtn.disabled = true;
      searchBtn.textContent = "Buscando...";
      try {
        const params = new URLSearchParams({ artist, title, album, limit: "6" });
        const data = await apiFetch(`/api/catalog/track/cover-search?${params.toString()}`);
        const items = data.items || [];
        if (!items.length) {
          showToast("Nenhuma capa encontrada na internet para esses metadados.", "warn");
          if (resultsEl) {
            resultsEl.innerHTML = "";
            resultsEl.classList.add("hidden");
          }
          return;
        }
        if (resultsEl) {
          resultsEl.innerHTML = items
            .map((it, idx) => {
              const tip = `${it.album || it.title || "Capa"} — ${it.artist || ""} (${it.source || "Web"})`;
              return `
                <button
                  type="button"
                  class="cover-cand-btn ${idx === 0 ? "active" : ""}"
                  data-cover-cand-url="${escapeHtml(it.cover_url)}"
                  data-cover-cand-source="${escapeHtml(it.source || "Web")}"
                  title="${escapeHtml(tip)}"
                >
                  <img src="${escapeHtml(it.cover_url)}" alt="${escapeHtml(tip)}" loading="lazy" />
                  <span class="cover-cand-tag">${escapeHtml(it.source || "Web")}</span>
                </button>
              `;
            })
            .join("");
          resultsEl.classList.remove("hidden");
        }
        // Seleciona automaticamente o melhor resultado encontrado
        const first = items[0];
        _editMetaCoverDataUrl = "";
        if (fileInput) fileInput.value = "";
        if (urlInput) urlInput.value = first.cover_url;
        if (clearBtn) clearBtn.classList.remove("hidden");
        setEditMetaCoverPreview(first.cover_url, `Encontrada (${first.source || "Web"})`);
        showToast(`${items.length} capa(s) encontrada(s)! Clique em uma opção ou salve no Drive.`);
      } catch (err) {
        showToast(err.message, "warn");
      } finally {
        searchBtn.disabled = false;
        searchBtn.textContent = "🔍 Buscar capa na internet";
      }
    });
  }

  if (resultsEl) {
    resultsEl.addEventListener("click", (e) => {
      const btn = e.target.closest(".cover-cand-btn");
      if (!btn) return;
      const chosenUrl = btn.dataset.coverCandUrl || "";
      const srcLabel = btn.dataset.coverCandSource || "Web";
      if (!chosenUrl) return;
      resultsEl.querySelectorAll(".cover-cand-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      _editMetaCoverDataUrl = "";
      if (fileInput) fileInput.value = "";
      if (urlInput) urlInput.value = chosenUrl;
      if (clearBtn) clearBtn.classList.remove("hidden");
      setEditMetaCoverPreview(chosenUrl, `Selecionada (${srcLabel})`);
    });
  }
})();

document.getElementById("btn-edit-meta-autofill").addEventListener("click", async () => {
  const artist = document.getElementById("edit-meta-artist").value.trim();
  const title = document.getElementById("edit-meta-title").value.trim();
  if (!title) {
    showToast("Informe ao menos o título da música para buscar.", "warn");
    return;
  }
  const btn = document.getElementById("btn-edit-meta-autofill");
  btn.disabled = true;
  btn.textContent = "Consultando Deezer / iTunes...";
  try {
    const res = await apiFetch(
      `/api/catalog/track/lookup?artist=${encodeURIComponent(artist)}&title=${encodeURIComponent(title)}`
    );
    if (res.title) document.getElementById("edit-meta-title").value = res.title;
    if (res.artist) document.getElementById("edit-meta-artist").value = res.artist;
    if (res.album_artist || res.artist) {
      document.getElementById("edit-meta-album-artist").value = res.album_artist || res.artist;
    }
    if (res.album) document.getElementById("edit-meta-album").value = res.album;
    if (res.year) document.getElementById("edit-meta-year").value = res.year;
    if (res.track) document.getElementById("edit-meta-track").value = String(res.track);
    if (res.title) {
      const ext = (state.editMetaTargetPath || ".m4a").match(/\.[^.]+$/)?.[0] || ".m4a";
      document.getElementById("edit-meta-filename").value = `${res.title}${ext}`;
    }
    if (res.cover_url) {
      _editMetaCoverDataUrl = "";
      const urlInput = document.getElementById("edit-meta-cover-url");
      const clearBtn = document.getElementById("btn-edit-meta-clear-file");
      if (urlInput) urlInput.value = res.cover_url;
      if (clearBtn) clearBtn.classList.remove("hidden");
      setEditMetaCoverPreview(res.cover_url, `Oficial (${res.source || "Web"})`);
    }
    document.getElementById("edit-meta-fetch-cover").checked = true;
    showToast(`Metadados oficiais preenchidos (${res.source})! Clique em Salvar no Drive.`);
  } catch (err) {
    showToast(err.message, "warn");
  } finally {
    btn.disabled = false;
    btn.textContent = "✨ Corrigir via Deezer / iTunes";
  }
});

document.getElementById("btn-save-edit-meta").addEventListener("click", async () => {
  if (!state.editMetaTargetPath) return;
  const btn = document.getElementById("btn-save-edit-meta");
  const panel = document.getElementById("edit-meta-job-panel");
  const logEl = document.getElementById("edit-meta-job-log");
  const titleEl = document.getElementById("edit-meta-job-title");

  const trackRaw = document.getElementById("edit-meta-track").value.trim();
  const trackNum = trackRaw && /^\d+$/.test(trackRaw) ? parseInt(trackRaw, 10) : null;
  const coverUrlVal = (document.getElementById("edit-meta-cover-url")?.value || "").trim();

  btn.disabled = true;
  panel.classList.remove("hidden");
  titleEl.textContent = "Atualizando metadados no Google Drive...";
  logEl.textContent = "";

  try {
    const { job_id } = await apiFetch("/api/catalog/track/edit", {
      method: "POST",
      body: JSON.stringify({
        rel_path: state.editMetaTargetPath,
        title: document.getElementById("edit-meta-title").value.trim(),
        artist: document.getElementById("edit-meta-artist").value.trim(),
        album_artist: document.getElementById("edit-meta-album-artist").value.trim(),
        album: document.getElementById("edit-meta-album").value.trim(),
        year: document.getElementById("edit-meta-year").value.trim(),
        track: trackNum,
        new_filename: document.getElementById("edit-meta-filename").value.trim(),
        fetch_cover: document.getElementById("edit-meta-fetch-cover").checked,
        organize_folder: document.getElementById("edit-meta-organize-folder").checked,
        cover_data_url: _editMetaCoverDataUrl,
        cover_url: coverUrlVal,
      }),
    });
    pollJob(job_id, {
      onLog: (lines) => {
        logEl.textContent += lines.join("\n") + "\n";
        logEl.scrollTop = logEl.scrollHeight;
      },
      onDone: async (res) => {
        titleEl.textContent = "Metadados salvos no Drive!";
        btn.disabled = false;
        if (res && res.new_path) {
          state.editMetaTargetPath = res.new_path;
          document.getElementById("edit-meta-path").textContent = res.new_path;
        }
        if (res && (res.cover_updated || res.album)) {
          const art = res.artist || document.getElementById("edit-meta-artist").value.trim();
          const alb = res.album || document.getElementById("edit-meta-album").value.trim();
          if (art) {
            bumpCoverVersion(art, alb);
            if (_editMetaOrigTrack?.album) bumpCoverVersion(art, _editMetaOrigTrack.album);
          }
          if (state.player.path && res.old_path && state.player.path.toLowerCase() === res.old_path.toLowerCase()) {
            state.player.path = res.new_path || state.player.path;
            state.player.title = res.title || state.player.title;
            state.player.artist = art || state.player.artist;
            state.player.album = alb || state.player.album;
            document.getElementById("mp-title").textContent = state.player.title;
            updateMiniPlayerSubtitle();
            updateMiniPlayerCover(state.player.artist, state.player.album);
          }
        }
        state.expandedArtists.clear();
        await loadCatalog();
        await loadFavoritesFromServer();
        showToast(`Faixa atualizada em '${res.new_path}'!`);
      },
      onError: (errMsg) => {
        titleEl.textContent = "Erro ao atualizar metadados";
        btn.disabled = false;
        showToast(errMsg, "error");
      },
    });
  } catch (err) {
    btn.disabled = false;
    showToast(err.message, "error");
  }
});

// Modal: Confirmar Exclusão da Faixa no Drive
function openDeleteTrackModal(track) {
  state.deleteTargetTrack = track;
  document.getElementById("delete-track-title").textContent = track.title || track.filename;
  document.getElementById("delete-track-artist").textContent = track.album
    ? `${track.artist} · ${track.album}`
    : track.artist || "—";
  document.getElementById("delete-track-path").textContent = track.path;
  document.getElementById("btn-confirm-delete-track").disabled = false;
  document.getElementById("delete-track-modal").classList.remove("hidden");
}

["btn-close-delete-modal", "btn-cancel-delete-track"].forEach((id) => {
  document.getElementById(id).addEventListener("click", () => {
    document.getElementById("delete-track-modal").classList.add("hidden");
  });
});

document.getElementById("btn-confirm-delete-track").addEventListener("click", async () => {
  const track = state.deleteTargetTrack;
  if (!track || !track.path) return;
  const btn = document.getElementById("btn-confirm-delete-track");
  btn.disabled = true;
  btn.textContent = "Apagando...";

  try {
    await apiFetch("/api/catalog/track/delete", {
      method: "POST",
      body: JSON.stringify({ rel_path: track.path }),
    });
    document.getElementById("delete-track-modal").classList.add("hidden");

    // Se era a faixa tocando no mini player, pausa e limpa
    if (state.player.path && state.player.path.toLowerCase() === track.path.toLowerCase()) {
      mpAudio.pause();
      mpAudio.removeAttribute("src");
      mpAudio.load();
      state.player.path = null;
      state.player.isLoading = false;
      try {
        localStorage.removeItem(STORAGE_KEY_LAST_TRACK);
      } catch {
        // ignore
      }
      fetch("/api/session/last", { method: "DELETE" }).catch(() => {});
      restoreLastTrackState();
    }

    // Remove da fila de reprodução se estiver lá
    const delLow = track.path.toLowerCase();
    if (state.player.queue.length) {
      const removedBeforeCur = state.player.queue
        .slice(0, Math.max(0, state.player.queueIndex))
        .filter((t) => (t.path || "").toLowerCase() === delLow).length;
      state.player.queue = state.player.queue.filter(
        (t) => (t.path || "").toLowerCase() !== delLow
      );
      state.player.originalQueue = state.player.originalQueue.filter(
        (t) => (t.path || "").toLowerCase() !== delLow
      );
      if (!state.player.queue.length) {
        state.player.queueIndex = -1;
        state.player.manualQueueCount = 0;
      } else {
        state.player.queueIndex = Math.max(
          0,
          Math.min(state.player.queueIndex - removedBeforeCur, state.player.queue.length - 1)
        );
      }
      renderQueueDrawer();
    }

    // Remove de tocados recentemente
    const recentFiltered = loadRecentTracksFromStorage().filter(
      (t) => (t.path || "").toLowerCase() !== track.path.toLowerCase()
    );
    try {
      localStorage.setItem(STORAGE_KEY_RECENT_TRACKS, JSON.stringify(recentFiltered));
    } catch {
      // ignore
    }
    schedulePersistUiState({ recent_tracks: recentFiltered });

    // Remove do álbum aberto na tela (se estiver lá)
    if (state.activeAlbum) {
      const beforeAlb = state.activeAlbum.tracks.length;
      state.activeAlbum.tracks = state.activeAlbum.tracks.filter(
        (t) => (t.path || "").toLowerCase() !== track.path.toLowerCase()
      );
      if (state.activeAlbum.tracks.length !== beforeAlb) {
        if (state.activeAlbum.tracks.length) {
          renderAlbumPage();
        } else {
          closeAlbumPage({ openArtist: false });
        }
      }
    }

    // Remove da playlist aberta na tela (se estiver lá)
    if (state.activePlaylist) {
      const before = state.activePlaylist.tracks.length;
      state.activePlaylist.tracks = state.activePlaylist.tracks.filter(
        (t) => (t.path || "").toLowerCase() !== track.path.toLowerCase()
      );
      if (state.activePlaylist.tracks.length !== before) {
        renderSpotifyPlaylistViewer();
      }
    }

    state.expandedArtists.clear();
    await loadFavoritesFromServer();
    renderHomeRecentTracks();
    await loadCatalog();
    showToast(`'${track.title}' apagada permanentemente do Google Drive.`);
  } catch (err) {
    showToast(`Erro ao apagar faixa: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Apagar permanentemente";
  }
});

// --- Footer Actions & Init ---

document.getElementById("btn-copy-lan").addEventListener("click", () => {
  copyText(document.getElementById("footer-lan-url").textContent, "URL da rede local copiada!");
});

document.getElementById("btn-shutdown-app").addEventListener("click", async () => {
  if (!confirm("Deseja encerrar o servidor local do Music Fetcher Studio?")) return;
  await saveLastTrackStateNow();
  try {
    await apiFetch("/api/shutdown", { method: "POST" });
    showToast("Servidor encerrado. Você pode fechar esta aba.");
  } catch {
    showToast("Servidor encerrado.");
  }
});

document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (btn.dataset.tab === "catalog" && state.activeAlbum) {
      closeAlbumPage({ openArtist: false });
    }
    switchTab(btn.dataset.tab);
  });
});

// --- 1. Media Session API (Controles na Tela de Bloqueio / Bluetooth / Windows SMTC) ---

function updateMediaSessionMetadata({ artworkFailed = false } = {}) {
  if (!state.player.path) {
    document.title = "Music Fetcher Studio";
    if (typeof navigator !== "undefined" && "mediaSession" in navigator) {
      try {
        navigator.mediaSession.metadata = null;
        navigator.mediaSession.playbackState = "none";
      } catch {
        // ignore
      }
    }
    return;
  }

  const fallbackStem = formatTrackDisplayTitle(String(state.player.path).split("/").pop() || "Faixa");
  const safeTitle = String(state.player.title || "").trim() || fallbackStem || "Faixa";
  const safeArtist =
    String(state.player.artist || "").trim() ||
    String(state.player.path).split("/")[0]?.trim() ||
    "Music Fetcher Studio";
  const parsedAlb = parseAlbumTitleAndYear(state.player.album || "");
  const rawAlb = String(parsedAlb.cleanTitle || state.player.album || "").trim();
  const safeAlbum =
    rawAlb && !rawAlb.toLowerCase().includes("faixas soltas")
      ? rawAlb
      : "Music Fetcher Studio";

  document.title = `${safeTitle} · ${safeArtist} — Music Fetcher Studio`;

  if (typeof navigator === "undefined" || !("mediaSession" in navigator) || typeof MediaMetadata === "undefined") {
    return;
  }

  const origin = window.location.origin || "";
  const coverRel = buildCoverUrl(safeArtist, state.player.album || "");
  const coverAbs = coverRel.startsWith("http") ? coverRel : `${origin}${coverRel}`;
  const fallbackIconAbs = `${origin}/assets/app_icon.png`;

  const artwork = artworkFailed
    ? [{ src: fallbackIconAbs, sizes: "512x512", type: "image/png" }]
    : [
        { src: coverAbs, sizes: "512x512", type: "image/jpeg" },
        { src: coverAbs, sizes: "512x512", type: "image/png" },
        { src: fallbackIconAbs, sizes: "512x512", type: "image/png" },
      ];

  try {
    navigator.mediaSession.metadata = new MediaMetadata({
      title: safeTitle,
      artist: safeArtist,
      album: safeAlbum,
      artwork,
    });
  } catch {
    // Fallback sem artwork caso algum navegador rejeite o array de imagens
    try {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: safeTitle,
        artist: safeArtist,
        album: safeAlbum,
      });
    } catch {
      // ignore unsupported environments
    }
  }
}

function updateMediaSessionPlaybackState() {
  if (typeof navigator === "undefined" || !("mediaSession" in navigator)) return;
  try {
    if (!state.player.path) {
      navigator.mediaSession.playbackState = "none";
    } else if (!mpAudio.paused && !mpAudio.ended) {
      navigator.mediaSession.playbackState = "playing";
    } else {
      navigator.mediaSession.playbackState = "paused";
    }
  } catch {
    // ignore
  }
}

function updateMediaSessionPositionState() {
  if (
    typeof navigator === "undefined" ||
    !("mediaSession" in navigator) ||
    typeof navigator.mediaSession.setPositionState !== "function"
  ) {
    return;
  }
  try {
    const dur = getEffectiveDuration();
    if (!Number.isFinite(dur) || dur <= 0) return;
    const rawPos =
      mpAudio.src && !state.player.needsInitialLoad
        ? mpAudio.currentTime || 0
        : state.player.savedCurrentTime || 0;
    const pos = Math.min(dur, Math.max(0, Number.isFinite(rawPos) ? rawPos : 0));
    navigator.mediaSession.setPositionState({
      duration: dur,
      playbackRate: Number.isFinite(mpAudio.playbackRate) && mpAudio.playbackRate > 0 ? mpAudio.playbackRate : 1,
      position: pos,
    });
  } catch {
    // ignore when duration/position not ready
  }
}

function initMediaSessionHandlers() {
  if (typeof navigator === "undefined" || !("mediaSession" in navigator)) return;
  const bind = (action, handler) => {
    try {
      navigator.mediaSession.setActionHandler(action, handler);
    } catch {
      // ignore unsupported action
    }
  };

  bind("play", async () => {
    if (!state.player.path) return;
    if (state.player.needsInitialLoad || !mpAudio.src) {
      await loadAndPlayCurrentRestoredTrack();
    } else if (mpAudio.paused || mpAudio.ended) {
      await mpAudio.play().catch(() => {});
    }
    syncTrackPlayButtons();
    updateMediaSessionPositionState();
  });

  bind("pause", () => {
    if (!mpAudio.paused) mpAudio.pause();
    syncTrackPlayButtons();
    updateMediaSessionPositionState();
  });

  bind("previoustrack", () => {
    playPrevInQueue();
  });

  bind("nexttrack", () => {
    playNextInQueue(false);
  });

  bind("seekto", (details) => {
    if (details && Number.isFinite(details.seekTime)) {
      performSafeSeek(details.seekTime);
      updateMediaSessionPositionState();
    }
  });

  bind("seekbackward", (details) => {
    const offset = details && Number.isFinite(details.seekOffset) ? details.seekOffset : 10;
    const cur = mpAudio.src ? mpAudio.currentTime || 0 : state.player.savedCurrentTime || 0;
    performSafeSeek(Math.max(0, cur - offset));
    updateMediaSessionPositionState();
  });

  bind("seekforward", (details) => {
    const offset = details && Number.isFinite(details.seekOffset) ? details.seekOffset : 10;
    const dur = getEffectiveDuration();
    const cur = mpAudio.src ? mpAudio.currentTime || 0 : state.player.savedCurrentTime || 0;
    const nextPos = dur ? Math.min(dur, cur + offset) : cur + offset;
    performSafeSeek(nextPos);
    updateMediaSessionPositionState();
  });
}

// --- 2. Tema Claro / Escuro + Seletor de Paleta de Cores ---

const VALID_THEMES = ["dark", "amoled", "light"];
const VALID_ACCENTS = ["green", "blue", "purple", "amber", "coral"];

function loadSavedTheme() {
  try {
    const val = localStorage.getItem(STORAGE_KEY_THEME);
    return VALID_THEMES.includes(val) ? val : "dark";
  } catch {
    return "dark";
  }
}

function loadSavedAccent() {
  try {
    const val = localStorage.getItem(STORAGE_KEY_ACCENT);
    return VALID_ACCENTS.includes(val) ? val : "green";
  } catch {
    return "green";
  }
}

function applyAppearance(theme, accent, { persist = true } = {}) {
  const cleanTheme = VALID_THEMES.includes(theme) ? theme : "dark";
  const cleanAccent = VALID_ACCENTS.includes(accent) ? accent : "green";
  document.documentElement.dataset.theme = cleanTheme;
  document.documentElement.dataset.accent = cleanAccent;
  try {
    localStorage.setItem(STORAGE_KEY_THEME, cleanTheme);
    localStorage.setItem(STORAGE_KEY_ACCENT, cleanAccent);
  } catch {
    // ignore
  }
  if (persist) {
    schedulePersistUiState({ theme: cleanTheme, accent: cleanAccent });
  }

  document.querySelectorAll(".theme-mode-btn[data-theme-choice]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.themeChoice === cleanTheme);
  });
  document.querySelectorAll(".accent-swatch[data-accent-choice]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.accentChoice === cleanAccent);
  });
  const modeIcon = document.getElementById("appearance-mode-icon");
  if (modeIcon) {
    modeIcon.textContent = cleanTheme === "light" ? "☀️" : cleanTheme === "amoled" ? "🖤" : "🌙";
  }
}

(function initAppearanceUi() {
  const toggleBtn = document.getElementById("btn-appearance-toggle");
  const popover = document.getElementById("appearance-popover");
  if (!toggleBtn || !popover) return;

  applyAppearance(loadSavedTheme(), loadSavedAccent(), { persist: false });

  const closePopover = () => {
    popover.classList.add("hidden");
    toggleBtn.setAttribute("aria-expanded", "false");
  };

  toggleBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    const isHidden = popover.classList.toggle("hidden");
    toggleBtn.setAttribute("aria-expanded", isHidden ? "false" : "true");
  });

  popover.addEventListener("click", (e) => {
    const themeBtn = e.target.closest("[data-theme-choice]");
    if (themeBtn) {
      applyAppearance(themeBtn.dataset.themeChoice, document.documentElement.dataset.accent || loadSavedAccent());
      return;
    }
    const accentBtn = e.target.closest("[data-accent-choice]");
    if (accentBtn) {
      applyAppearance(document.documentElement.dataset.theme || loadSavedTheme(), accentBtn.dataset.accentChoice);
    }
  });

  document.addEventListener("click", (e) => {
    if (!popover.classList.contains("hidden") && !e.target.closest(".sidebar-appearance")) {
      closePopover();
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !popover.classList.contains("hidden")) {
      closePopover();
    }
  });
})();

// --- 3. Criador Inteligente de Playlists ---

function renderSmartPlaylistPreview() {
  const wrap = document.getElementById("smart-pl-results-wrap");
  const listEl = document.getElementById("smart-pl-tracks-list");
  const countEl = document.getElementById("smart-pl-count");
  const badgesEl = document.getElementById("smart-pl-filters-badges");
  const noteEl = document.getElementById("smart-pl-note");
  if (!wrap || !listEl) return;

  wrap.classList.remove("hidden");
  const sp = state.smartPlaylist;
  const tracks = sp.tracks || [];
  countEl.textContent = `${tracks.length} faixa(s) na prévia${sp.total > tracks.length ? ` (de ${sp.total} encontradas)` : ""}`;

  const badges = [];
  const f = sp.filters || {};
  if (f.genres && f.genres.length) badges.push(`Gênero: ${f.genres.join(", ")}`);
  if (f.moods && f.moods.length) badges.push(`Clima: ${f.moods.join(", ")}`);
  if (f.year_min || f.year_max) {
    badges.push(
      f.year_min && f.year_max
        ? f.year_min === f.year_max
          ? `Ano: ${f.year_min}`
          : `Anos: ${f.year_min}–${f.year_max}`
        : f.year_max
        ? `Até ${f.year_max}`
        : `A partir de ${f.year_min}`
    );
  }
  if (f.origin_mode && f.origin_mode !== "todos") {
    badges.push(f.origin_mode === "nacional" ? "Origem: Nacional (BR)" : "Origem: Internacional");
  }
  if (f.audio_format) badges.push(`Formato: ${f.audio_format.toUpperCase()}`);
  if (f.track_keywords && f.track_keywords.length) badges.push(`Termo: ${f.track_keywords[0]}`);
  if (f.artists && f.artists.length) badges.push(`Artista: ${f.artists.join(", ")}`);
  badgesEl.innerHTML = badges.map((b) => `<span class="badge badge-accent">${escapeHtml(b)}</span>`).join("");

  if (noteEl) {
    noteEl.textContent = sp.note || "";
    noteEl.classList.toggle("hidden", !sp.note);
  }

  if (!tracks.length) {
    listEl.innerHTML = `<p class="muted" style="padding:14px;text-align:center;">Nenhuma faixa encontrada no seu Drive para esta descrição. Veja as sugestões externas abaixo ou use "+ Adicionar música".</p>`;
  } else {
    const isPlayingNow = !mpAudio.paused && !mpAudio.ended;
    listEl.innerHTML = tracks
      .map((t, idx) => {
        const isCurrent = state.player.path === t.path;
        const showPause = isCurrent && isPlayingNow;
        const matchBadge =
          t.matched_by === "deezer" || t.matched_by === "itunes"
            ? `<span class="badge badge-accent" title="Encontrada na API externa e já disponível no seu Drive">✓ No Drive · ${escapeHtml(t.matched_by === "itunes" ? "iTunes" : "Deezer")}</span>`
            : t.matched_by === "downloaded"
            ? `<span class="badge badge-accent">✓ Baixada no Drive</span>`
            : `<span class="badge badge-accent">✓ No Drive</span>`;
        return `
          <div
            class="smart-pl-row ${isCurrent ? "playing" : ""}"
            data-smart-idx="${idx}"
            data-track-path="${escapeHtml(t.path)}"
            data-track-title="${escapeHtml(t.title)}"
            data-track-artist="${escapeHtml(t.artist || "")}"
            data-track-album="${escapeHtml(t.album || "")}"
          >
            <div class="smart-pl-row-left">
              <button type="button" class="btn-play-track ${showPause ? "is-playing" : ""}" data-smart-play="${idx}" title="Tocar">${showPause ? "❚❚" : "▶"}</button>
              ${renderCoverHtml({ artist: t.artist || "", album: t.album || "", sizeClass: "cover-xs" })}
              <div class="pl-track-text">
                <div class="pl-track-title" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</div>
                <div class="pl-track-artist">${renderArtistLinkHtml(t.artist)}${t.album ? ` · ${renderAlbumLinkHtml(t.artist, t.album)}` : ""}</div>
              </div>
            </div>
            <div class="smart-pl-row-right">
              ${matchBadge}
              <button type="button" class="queue-remove-btn" data-smart-remove="${idx}" title="Remover da lista">&times;</button>
            </div>
          </div>
        `;
      })
      .join("");
  }

  // Sugestoes externas fora do Drive (Deezer / iTunes) com botao "Baixar e adicionar a playlist"
  const extWrap = document.getElementById("smart-pl-external-wrap");
  const extTitle = document.getElementById("smart-pl-external-title");
  const extCount = document.getElementById("smart-pl-external-count");
  const extList = document.getElementById("smart-pl-external-list");
  const extItems = sp.externalSuggestions || [];

  if (extWrap && extList) {
    if (!extItems.length) {
      extWrap.classList.add("hidden");
      extList.innerHTML = "";
    } else {
      extWrap.classList.remove("hidden");
      const srcName = sp.externalSource || "Deezer";
      if (extTitle) extTitle.textContent = `Sugestões fora do Drive (${srcName})`;
      if (extCount) extCount.textContent = `${extItems.length} faixa(s)`;
      extList.innerHTML = extItems
        .map((item, idx) => {
          const thumbHtml = item.cover_url
            ? `<img class="smart-pl-ext-thumb" src="${escapeHtml(item.cover_url)}" alt="" loading="lazy" />`
            : renderCoverHtml({ artist: item.artist, album: item.album, sizeClass: "cover-xs" });
          const subLine = [item.artist, item.album].filter(Boolean).join(" · ");
          const isBusy = Boolean(item._downloading);
          return `
            <div class="smart-pl-ext-row" data-smart-ext-idx="${idx}">
              <div class="smart-pl-ext-left">
                ${thumbHtml}
                <div class="pl-track-text">
                  <div class="pl-track-title" title="${escapeHtml(item.title)}">${escapeHtml(item.title)}</div>
                  <div class="pl-track-artist" title="${escapeHtml(subLine)}">${escapeHtml(subLine)}</div>
                </div>
              </div>
              <button
                type="button"
                class="btn btn-secondary btn-xs"
                data-smart-download-idx="${idx}"
                ${isBusy ? "disabled" : ""}
              >${isBusy ? "Baixando..." : "⬇ Baixar e adicionar à playlist"}</button>
            </div>
          `;
        })
        .join("");
    }
  }
}

async function runSmartPlaylistSearch(queryText) {
  const q = String(queryText || "").trim();
  if (!q) {
    showToast("Descreva a playlist (ex: rock anos 70, punk 90, mpb calmo).", "warn");
    return;
  }
  const btn = document.getElementById("btn-smart-pl-search");
  btn.disabled = true;
  btn.textContent = "Buscando...";
  try {
    const res = await apiFetch("/api/playlists/smart-preview", {
      method: "POST",
      body: JSON.stringify({ query: q, limit: 180, use_external: true }),
    });
    state.smartPlaylist = {
      query: res.query || q,
      suggestedName: res.suggested_name || q,
      filters: res.filters || {},
      note: res.note || "",
      externalSource: res.external_source || "",
      externalPlaylists: res.external_playlists || [],
      deezerMatchedCount: res.deezer_matched_count || 0,
      externalSuggestions: res.external_suggestions || [],
      total: res.total || 0,
      tracks: res.tracks || [],
    };
    document.getElementById("smart-pl-name").value = state.smartPlaylist.suggestedName;
    renderSmartPlaylistPreview();
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Gerar Prévia";
  }
}

document.getElementById("smart-pl-external-list")?.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-smart-download-idx]");
  if (!btn || btn.disabled) return;
  const idx = parseInt(btn.dataset.smartDownloadIdx, 10);
  const extItems = state.smartPlaylist.externalSuggestions || [];
  const item = extItems[idx];
  if (!item || item._downloading) return;

  item._downloading = true;
  renderSmartPlaylistPreview();
  showToast(`Baixando "${item.title}" (${item.artist}) para o Drive...`);

  try {
    const { job_id } = await apiFetch("/api/playlists/smart-download-track", {
      method: "POST",
      body: JSON.stringify({
        artist: item.artist,
        title: item.title,
        album: item.album || "",
        query: item.query || `${item.artist} - ${item.title}`,
      }),
    });

    pollJob(job_id, {
      onDone: async (res) => {
        const addedTrack = res && res.track;
        state.smartPlaylist.externalSuggestions = (state.smartPlaylist.externalSuggestions || []).filter(
          (x) => x !== item
        );
        if (addedTrack && addedTrack.path) {
          const exists = (state.smartPlaylist.tracks || []).some(
            (t) => (t.path || "").toLowerCase() === addedTrack.path.toLowerCase()
          );
          if (!exists) {
            state.smartPlaylist.tracks.unshift(addedTrack);
            state.smartPlaylist.total = Math.max(state.smartPlaylist.total || 0, state.smartPlaylist.tracks.length);
          }
        }
        renderSmartPlaylistPreview();
        loadCatalog();
        showToast(`"${item.title}" baixada no Drive e adicionada à playlist!`);
      },
      onError: (errMsg) => {
        item._downloading = false;
        renderSmartPlaylistPreview();
        showToast(`Falha ao baixar "${item.title}": ${errMsg}`, "error");
      },
    });
  } catch (err) {
    item._downloading = false;
    renderSmartPlaylistPreview();
    showToast(`Erro ao iniciar download: ${err.message}`, "error");
  }
});

document.getElementById("btn-smart-pl-search").addEventListener("click", () => {
  runSmartPlaylistSearch(document.getElementById("smart-pl-query").value);
});

document.getElementById("smart-pl-query").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    runSmartPlaylistSearch(e.target.value);
  }
});

document.getElementById("smart-pl-examples").addEventListener("click", (e) => {
  const chip = e.target.closest("[data-smart-example]");
  if (!chip) return;
  const val = chip.dataset.smartExample;
  document.getElementById("smart-pl-query").value = val;
  runSmartPlaylistSearch(val);
});

document.getElementById("btn-smart-pl-play").addEventListener("click", () => {
  const tracks = state.smartPlaylist.tracks || [];
  if (!tracks.length) return showToast("Gere uma prévia com faixas primeiro.", "warn");
  const label = document.getElementById("smart-pl-name").value.trim() || state.smartPlaylist.suggestedName || "Playlist Inteligente";
  playFromQueue(
    tracks.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
    0,
    label,
    { forceSequential: true }
  );
});

document.getElementById("btn-smart-pl-shuffle").addEventListener("click", () => {
  const tracks = state.smartPlaylist.tracks || [];
  if (!tracks.length) return showToast("Gere uma prévia com faixas primeiro.", "warn");
  const label = document.getElementById("smart-pl-name").value.trim() || state.smartPlaylist.suggestedName || "Playlist Inteligente";
  playFromQueue(
    tracks.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
    0,
    label,
    { forceShuffle: true }
  );
});

document.getElementById("btn-smart-pl-toggle-add").addEventListener("click", () => {
  const panel = document.getElementById("smart-pl-add-panel");
  panel.classList.toggle("hidden");
  if (!panel.classList.contains("hidden")) {
    document.getElementById("smart-pl-add-search").focus();
  }
});

let smartAddSearchTimer = null;
document.getElementById("smart-pl-add-search").addEventListener("input", (e) => {
  const q = e.target.value.trim();
  clearTimeout(smartAddSearchTimer);
  const resultsEl = document.getElementById("smart-pl-add-results");
  if (!q) {
    resultsEl.innerHTML = "";
    return;
  }
  smartAddSearchTimer = setTimeout(async () => {
    try {
      const res = await apiFetch(`/api/catalog/tracks/search?q=${encodeURIComponent(q)}&limit=25`);
      const items = res.items || [];
      const existing = new Set((state.smartPlaylist.tracks || []).map((t) => (t.path || "").toLowerCase()));
      if (!items.length) {
        resultsEl.innerHTML = `<p class="muted" style="font-size:12px;padding:6px;">Nenhuma faixa encontrada.</p>`;
        return;
      }
      resultsEl.innerHTML = items
        .map((t) => {
          const already = existing.has((t.path || "").toLowerCase());
          return `
            <div class="pl-search-row">
              <div class="pl-search-left">
                ${renderCoverHtml({ artist: t.artist, album: t.album, sizeClass: "cover-xs" })}
                <div class="pl-track-text">
                  <div class="pl-track-title">${escapeHtml(t.title)}</div>
                  <div class="pl-track-artist">${escapeHtml(t.artist)}${t.album ? ` · ${escapeHtml(t.album)}` : ""}</div>
                </div>
              </div>
              <button
                type="button"
                class="btn btn-secondary btn-xs"
                data-smart-add-path="${escapeHtml(t.path)}"
                data-smart-add-title="${escapeHtml(t.title)}"
                data-smart-add-artist="${escapeHtml(t.artist)}"
                data-smart-add-album="${escapeHtml(t.album || "")}"
                ${already ? "disabled" : ""}
              >${already ? "Incluída" : "+ Adicionar"}</button>
            </div>
          `;
        })
        .join("");
    } catch {
      resultsEl.innerHTML = "";
    }
  }, 180);
});

document.getElementById("smart-pl-add-results").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-smart-add-path]");
  if (!btn || btn.disabled) return;
  const item = {
    path: btn.dataset.smartAddPath,
    title: btn.dataset.smartAddTitle,
    artist: btn.dataset.smartAddArtist,
    album: btn.dataset.smartAddAlbum,
  };
  state.smartPlaylist.tracks.unshift(item);
  state.smartPlaylist.total = Math.max(state.smartPlaylist.total, state.smartPlaylist.tracks.length);
  btn.disabled = true;
  btn.textContent = "Incluída";
  renderSmartPlaylistPreview();
});

document.getElementById("smart-pl-tracks-list").addEventListener("click", (e) => {
  const rmBtn = e.target.closest("[data-smart-remove]");
  if (rmBtn) {
    const idx = parseInt(rmBtn.dataset.smartRemove, 10);
    if (Number.isInteger(idx) && idx >= 0 && idx < state.smartPlaylist.tracks.length) {
      state.smartPlaylist.tracks.splice(idx, 1);
      renderSmartPlaylistPreview();
    }
    return;
  }
  const playBtn = e.target.closest("[data-smart-play]");
  if (playBtn) {
    const idx = parseInt(playBtn.dataset.smartPlay, 10);
    const tracks = state.smartPlaylist.tracks || [];
    if (Number.isInteger(idx) && idx >= 0 && idx < tracks.length) {
      const label = document.getElementById("smart-pl-name").value.trim() || state.smartPlaylist.suggestedName || "Playlist Inteligente";
      playFromQueue(
        tracks.map((t) => ({ path: t.path, title: t.title, artist: t.artist, album: t.album })),
        idx,
        label
      );
    }
  }
});

document.getElementById("btn-smart-pl-save").addEventListener("click", async () => {
  const name = document.getElementById("smart-pl-name").value.trim();
  const tracks = state.smartPlaylist.tracks || [];
  if (!name) return showToast("Informe o nome da playlist antes de salvar.", "warn");
  if (!tracks.length) return showToast("Adicione ao menos uma faixa antes de salvar.", "warn");

  const btn = document.getElementById("btn-smart-pl-save");
  btn.disabled = true;
  btn.textContent = "Salvando no Drive...";
  try {
    const res = await apiFetch("/api/playlists/smart-save", {
      method: "POST",
      body: JSON.stringify({
        name,
        tracks: tracks.map((t) => t.path),
        save_local: document.getElementById("smart-pl-save-local").checked,
      }),
    });
    showToast(`Playlist '${res.filename}' salva no Drive (${res.total_tracks} faixas)!`);
    loadHomePlaylists(true, { silent: true });
    loadRemotePlaylistsList();
  } catch (err) {
    showToast(`Erro ao salvar playlist: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Salvar no Drive (.m3u8)";
  }
});

// --- 4. Organizador de Faixas Soltas em Álbuns (Manutenção & Auditoria) ---

function populateLooseArtistsDatalist() {
  const dl = document.getElementById("loose-artists-datalist");
  if (!dl) return;
  const looseNames = new Set((state.looseTracks.artistsWithLoose || []).map((a) => a.artist));
  const ordered = [
    ...(state.looseTracks.artistsWithLoose || []).map((a) => a.artist),
    ...state.catalog.map((a) => a.name).filter((n) => !looseNames.has(n)),
  ];
  dl.innerHTML = ordered.map((n) => `<option value="${escapeHtml(n)}"></option>`).join("");
}

async function loadLooseTracksArtistsInfo() {
  const badge = document.getElementById("loose-artists-badge");
  const quickEl = document.getElementById("loose-quick-artists");
  try {
    const res = await apiFetch("/api/maintenance/loose-tracks/artists");
    state.looseTracks.artistsWithLoose = res.artists || [];
    populateLooseArtistsDatalist();
    if (badge) {
      badge.textContent = `${res.total_artists} artista(s) · ${res.total_loose} faixa(s) solta(s)`;
      badge.classList.toggle("hidden", res.total_loose === 0);
    }
    if (quickEl) {
      if (res.artists && res.artists.length) {
        quickEl.classList.remove("hidden");
        quickEl.innerHTML = res.artists
          .slice(0, 14)
          .map(
            (a) =>
              `<button type="button" class="chip" data-loose-pick-artist="${escapeHtml(a.artist)}">${escapeHtml(a.artist)} (${a.loose_count})</button>`
          )
          .join("");
      } else {
        quickEl.classList.add("hidden");
        quickEl.innerHTML = "";
      }
    }
  } catch {
    // silencioso
  }
}

function updateLooseApplyCount() {
  const body = document.getElementById("loose-table-body");
  const btn = document.getElementById("btn-loose-apply");
  if (!body || !btn) return;
  const checkedRows = Array.from(body.querySelectorAll("tr")).filter((tr) => {
    const chk = tr.querySelector(".loose-row-chk");
    const alb = tr.querySelector(".loose-row-album");
    return chk && chk.checked && alb && alb.value.trim();
  });
  btn.textContent = `Aplicar Organização (${checkedRows.length})`;
  btn.disabled = checkedRows.length === 0;
}

function renderLoosePreviewTable() {
  const area = document.getElementById("loose-preview-area");
  const body = document.getElementById("loose-table-body");
  const summary = document.getElementById("loose-preview-summary");
  const items = state.looseTracks.items || [];
  if (!area || !body) return;

  area.classList.remove("hidden");
  if (!items.length) {
    summary.textContent = "Nenhuma faixa solta encontrada na raiz.";
    body.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center;padding:16px;">Tudo organizado! Nenhuma faixa solta na raiz.</td></tr>`;
    updateLooseApplyCount();
    return;
  }

  const matched = items.filter((it) => it.suggested_album).length;
  summary.textContent = `${items.length} faixa(s) solta(s) · ${matched} com álbum sugerido (você pode editar ou desmarcar antes de aplicar)`;

  body.innerHTML = items
    .map((it, idx) => {
      const coverHtml = it.cover_url
        ? `<img class="loose-cover-thumb" src="${escapeHtml(it.cover_url)}" alt="" loading="lazy" />`
        : it.has_embedded_cover
        ? `<div class="loose-cover-placeholder" title="Capa já embutida no arquivo">Embut.</div>`
        : `<div class="loose-cover-placeholder">—</div>`;
      return `
        <tr data-loose-idx="${idx}">
          <td><input type="checkbox" class="loose-row-chk" ${it.selected ? "checked" : ""} /></td>
          <td>${coverHtml}</td>
          <td>
            <strong>${escapeHtml(it.title || it.filename)}</strong>
            <div class="muted mono-small">${escapeHtml(it.rel_path)}</div>
          </td>
          <td><input type="text" class="loose-row-album" value="${escapeHtml(it.suggested_album || "")}" placeholder="Digite o nome do álbum..." /></td>
          <td><input type="text" class="loose-row-year" value="${escapeHtml(it.year || "")}" placeholder="Ano" /></td>
          <td><input type="number" class="loose-row-track" min="1" value="${it.track ? escapeHtml(String(it.track)) : ""}" placeholder="#" /></td>
          <td><span class="badge">${escapeHtml(it.source || "manual")}</span></td>
        </tr>
      `;
    })
    .join("");

  updateLooseApplyCount();
}

async function runLooseTracksScan({ artist = "", allWithLoose = false }) {
  const panel = document.getElementById("loose-job-panel");
  const logEl = document.getElementById("loose-job-log");
  const titleEl = document.getElementById("loose-job-title");
  const btnArtist = document.getElementById("btn-loose-scan-artist");
  const btnAll = document.getElementById("btn-loose-scan-all");

  if (!allWithLoose && !artist.trim()) {
    showToast("Digite o nome de um artista (ex: Skank) ou clique em 'Escanear Todos com Faixas Soltas'.", "warn");
    return;
  }

  btnArtist.disabled = true;
  btnAll.disabled = true;
  panel.classList.remove("hidden");
  titleEl.textContent = allWithLoose
    ? "Escaneando todos os artistas com faixas soltas..."
    : `Escaneando faixas soltas de '${artist}'...`;
  logEl.textContent = "";

  try {
    const { job_id } = await apiFetch("/api/maintenance/loose-tracks/scan", {
      method: "POST",
      body: JSON.stringify({
        artist: artist.trim(),
        all_with_loose: Boolean(allWithLoose),
        read_tags: document.getElementById("loose-read-tags").checked,
      }),
    });
    pollJob(job_id, {
      onLog: (lines) => {
        logEl.textContent += lines.join("\n") + "\n";
        logEl.scrollTop = logEl.scrollHeight;
      },
      onDone: (res) => {
        btnArtist.disabled = false;
        btnAll.disabled = false;
        titleEl.textContent = "Pré-visualização pronta!";
        state.looseTracks.items = (res && res.items) || [];
        renderLoosePreviewTable();
      },
      onError: (errMsg) => {
        btnArtist.disabled = false;
        btnAll.disabled = false;
        titleEl.textContent = "Erro ao escanear faixas soltas";
        showToast(errMsg, "error");
      },
    });
  } catch (err) {
    btnArtist.disabled = false;
    btnAll.disabled = false;
    showToast(err.message, "error");
  }
}

document.getElementById("btn-loose-scan-artist").addEventListener("click", () => {
  runLooseTracksScan({
    artist: document.getElementById("loose-artist-input").value,
    allWithLoose: false,
  });
});

document.getElementById("btn-loose-scan-all").addEventListener("click", () => {
  runLooseTracksScan({ artist: "", allWithLoose: true });
});

document.getElementById("loose-quick-artists").addEventListener("click", (e) => {
  const chip = e.target.closest("[data-loose-pick-artist]");
  if (!chip) return;
  const art = chip.dataset.loosePickArtist;
  document.getElementById("loose-artist-input").value = art;
  runLooseTracksScan({ artist: art, allWithLoose: false });
});

document.getElementById("loose-select-all").addEventListener("change", (e) => {
  const checked = e.target.checked;
  document.querySelectorAll("#loose-table-body .loose-row-chk").forEach((chk) => {
    chk.checked = checked;
  });
  updateLooseApplyCount();
});

document.getElementById("loose-table-body").addEventListener("input", updateLooseApplyCount);
document.getElementById("loose-table-body").addEventListener("change", updateLooseApplyCount);

document.getElementById("btn-loose-apply").addEventListener("click", async () => {
  const rows = Array.from(document.querySelectorAll("#loose-table-body tr[data-loose-idx]"));
  const selectedPayload = [];
  for (const tr of rows) {
    const idx = parseInt(tr.dataset.looseIdx, 10);
    const orig = state.looseTracks.items[idx];
    if (!orig) continue;
    const chk = tr.querySelector(".loose-row-chk");
    const albumVal = tr.querySelector(".loose-row-album")?.value.trim() || "";
    const yearVal = tr.querySelector(".loose-row-year")?.value.trim() || "";
    const trackRaw = tr.querySelector(".loose-row-track")?.value.trim() || "";
    if (!chk?.checked || !albumVal) continue;
    selectedPayload.push({
      rel_path: orig.rel_path,
      artist: orig.artist,
      title: orig.title || orig.filename,
      album: albumVal,
      year: yearVal,
      track: trackRaw && /^\d+$/.test(trackRaw) ? parseInt(trackRaw, 10) : null,
      cover_url: orig.cover_url || "",
    });
  }

  if (!selectedPayload.length) {
    showToast("Marque ao menos uma faixa com álbum preenchido.", "warn");
    return;
  }

  const btn = document.getElementById("btn-loose-apply");
  const panel = document.getElementById("loose-job-panel");
  const logEl = document.getElementById("loose-job-log");
  const titleEl = document.getElementById("loose-job-title");

  btn.disabled = true;
  panel.classList.remove("hidden");
  titleEl.textContent = `Organizando ${selectedPayload.length} faixa(s) no Google Drive...`;
  logEl.textContent = "";

  try {
    const { job_id } = await apiFetch("/api/maintenance/loose-tracks/apply", {
      method: "POST",
      body: JSON.stringify({ items: selectedPayload }),
    });
    pollJob(job_id, {
      onLog: (lines) => {
        logEl.textContent += lines.join("\n") + "\n";
        logEl.scrollTop = logEl.scrollHeight;
      },
      onDone: async (res) => {
        titleEl.textContent = `Organização concluída (${res.moved_count} movida(s))!`;
        const movedSet = new Set((res.moved || []).map((m) => (m.old_path || "").toLowerCase()));
        state.looseTracks.items = state.looseTracks.items.filter(
          (it) => !movedSet.has((it.rel_path || "").toLowerCase())
        );
        renderLoosePreviewTable();
        state.expandedArtists.clear();
        await loadCatalog();
        await loadFavoritesFromServer();
        await loadLooseTracksArtistsInfo();
        showToast(`${res.moved_count} faixa(s) organizada(s) em álbuns no Drive!`);
      },
      onError: (errMsg) => {
        btn.disabled = false;
        titleEl.textContent = "Erro ao aplicar organização";
        showToast(errMsg, "error");
      },
    });
  } catch (err) {
    btn.disabled = false;
    showToast(err.message, "error");
  }
});

// --- Carrossel com Setas Laterais (sem barra de rolagem horizontal) ---

function updateCarouselArrowsForShell(shell) {
  if (!shell) return;
  const row = shell.querySelector(".home-carousel-row");
  const prevBtn = shell.querySelector(".carousel-arrow.prev");
  const nextBtn = shell.querySelector(".carousel-arrow.next");
  if (!row || !prevBtn || !nextBtn) return;

  const maxScroll = Math.max(0, row.scrollWidth - row.clientWidth);
  if (maxScroll <= 6) {
    prevBtn.classList.add("hidden");
    nextBtn.classList.add("hidden");
    return;
  }
  prevBtn.classList.toggle("hidden", row.scrollLeft <= 4);
  nextBtn.classList.toggle("hidden", row.scrollLeft >= maxScroll - 4);
}

function refreshAllCarouselArrows() {
  document.querySelectorAll(".carousel-shell").forEach((shell) => {
    updateCarouselArrowsForShell(shell);
  });
}

function initCarouselArrows() {
  const shells = document.querySelectorAll(".carousel-shell");
  if (!shells.length) return;

  const resizeObs = typeof ResizeObserver !== "undefined"
    ? new ResizeObserver(() => refreshAllCarouselArrows())
    : null;

  shells.forEach((shell) => {
    const row = shell.querySelector(".home-carousel-row");
    if (!row) return;

    row.addEventListener("scroll", () => updateCarouselArrowsForShell(shell), { passive: true });

    const mutObs = new MutationObserver(() => {
      requestAnimationFrame(() => updateCarouselArrowsForShell(shell));
    });
    mutObs.observe(row, { childList: true, subtree: false });

    if (resizeObs) resizeObs.observe(row);
    updateCarouselArrowsForShell(shell);
  });

  document.addEventListener("click", (e) => {
    const arrow = e.target.closest(".carousel-arrow[data-carousel-dir]");
    if (!arrow) return;
    const shell = arrow.closest(".carousel-shell");
    const row = shell && shell.querySelector(".home-carousel-row");
    if (!row) return;
    const dir = parseInt(arrow.dataset.carouselDir, 10) || 1;
    const step = Math.max(260, Math.round(row.clientWidth * 0.78));
    row.scrollBy({ left: dir * step, behavior: "smooth" });
  });

  window.addEventListener("resize", refreshAllCarouselArrows, { passive: true });
}

// --- Letras Sincronizadas (LRCLIB + fallback lyrics.ovh + cache local) ---

const lyricsDrawerEl = document.getElementById("lyrics-drawer");
const mpLyricsBtn = document.getElementById("mp-lyrics-btn");
const fsLyricsBtn = document.getElementById("fs-lyrics-btn");
const fsStageEl = document.getElementById("fs-stage");
const fsLyricsColEl = document.getElementById("fs-lyrics-col");

const _lyricsMemCache = new Map();
const _lyricsState = {
  trackPath: "",
  loading: false,
  data: null,
  activeLineIdx: -1,
  fsLyricsOpen: false,
};

function _lyricsCacheKey(artist, title) {
  return `${String(artist || "").trim().toLowerCase()}|${String(title || "").trim().toLowerCase()}`;
}

function toggleLyricsDrawer(forceState = null) {
  if (!lyricsDrawerEl) return;
  const nextOpen = typeof forceState === "boolean" ? forceState : !state.player.lyricsOpen;
  if (nextOpen && state.player.queueOpen) toggleQueueDrawer(false);
  if (nextOpen && state.player.nowPlayingOpen) toggleNowPlayingPanel(false);

  state.player.lyricsOpen = nextOpen;
  lyricsDrawerEl.classList.toggle("open", nextOpen);
  lyricsDrawerEl.setAttribute("aria-hidden", nextOpen ? "false" : "true");
  if (mpLyricsBtn) {
    mpLyricsBtn.classList.toggle("active", nextOpen);
    mpLyricsBtn.setAttribute("aria-expanded", nextOpen ? "true" : "false");
  }
  if (nextOpen) {
    loadLyricsForCurrentTrack({ forceRefresh: false });
  }
}

function toggleFullscreenLyrics(forceState = null) {
  if (!fsStageEl || !fsLyricsColEl) return;
  const nextOpen = typeof forceState === "boolean" ? forceState : !_lyricsState.fsLyricsOpen;
  _lyricsState.fsLyricsOpen = nextOpen;
  fsStageEl.classList.toggle("has-lyrics", nextOpen);
  fsLyricsColEl.classList.toggle("hidden", !nextOpen);
  if (fsLyricsBtn) {
    fsLyricsBtn.classList.toggle("active", nextOpen);
    fsLyricsBtn.setAttribute("aria-pressed", nextOpen ? "true" : "false");
  }
  if (nextOpen) {
    loadLyricsForCurrentTrack({ forceRefresh: false });
  }
}

function renderLyricsUi() {
  const drawerSub = document.getElementById("lyrics-drawer-subtitle");
  const drawerBadge = document.getElementById("lyrics-drawer-badge");
  const drawerBody = document.getElementById("lyrics-drawer-body");
  const fsSource = document.getElementById("fs-lyrics-source");
  const fsBody = document.getElementById("fs-lyrics-body");

  if (!state.player.path) {
    if (drawerSub) drawerSub.textContent = "Nenhuma faixa selecionada";
    if (drawerBadge) drawerBadge.classList.add("hidden");
    const emptyHtml = `<div class="lyrics-state-box">Dê Play em uma música para visualizar a letra.</div>`;
    if (drawerBody) drawerBody.innerHTML = emptyHtml;
    if (fsBody) fsBody.innerHTML = emptyHtml;
    return;
  }

  if (drawerSub) drawerSub.textContent = `${state.player.title} · ${state.player.artist}`;

  if (_lyricsState.loading) {
    if (drawerBadge) drawerBadge.classList.add("hidden");
    if (fsSource) fsSource.textContent = "Buscando...";
    const loadingHtml = `<div class="lyrics-state-box">Buscando letra para <strong>${escapeHtml(state.player.title)}</strong>...</div>`;
    if (drawerBody) drawerBody.innerHTML = loadingHtml;
    if (fsBody) fsBody.innerHTML = loadingHtml;
    return;
  }

  const data = _lyricsState.data;
  if (!data || !data.found) {
    if (drawerBadge) drawerBadge.classList.add("hidden");
    if (fsSource) fsSource.textContent = "Indisponível";
    const notFoundHtml = `
      <div class="lyrics-state-box">
        <div>Letra não encontrada para <strong>${escapeHtml(state.player.title)}</strong> (${escapeHtml(state.player.artist)}).</div>
        <button type="button" class="btn btn-secondary btn-xs" data-retry-lyrics="1">↻ Tentar novamente</button>
      </div>
    `;
    if (drawerBody) drawerBody.innerHTML = notFoundHtml;
    if (fsBody) fsBody.innerHTML = notFoundHtml;
    return;
  }

  const badgeLabel = data.synced ? `Sincronizada · ${data.source || "LRCLIB"}` : (data.source || "Letra");
  if (drawerBadge) {
    drawerBadge.textContent = data.synced ? "Sincronizada" : (data.source || "Letra");
    drawerBadge.className = `badge ${data.synced ? "badge-accent" : ""}`;
  }
  if (fsSource) fsSource.textContent = badgeLabel;

  let bodyHtml = "";
  if (data.instrumental) {
    bodyHtml = `<div class="lyrics-state-box">♪ Esta faixa é instrumental.</div>`;
  } else if (data.synced && Array.isArray(data.lines) && data.lines.length) {
    bodyHtml = data.lines
      .map((line, idx) => {
        const text = line.text && line.text.trim() ? escapeHtml(line.text) : "♪";
        return `<div class="lyric-line is-synced" data-lyric-idx="${idx}" data-lyric-time="${line.time}" title="Pular para ${formatDuration(line.time)}">${text}</div>`;
      })
      .join("");
  } else if (data.plain) {
    bodyHtml = `<div class="lyrics-plain-text">${escapeHtml(data.plain)}</div>`;
  } else {
    bodyHtml = `<div class="lyrics-state-box">Letra indisponível.</div>`;
  }

  if (drawerBody) drawerBody.innerHTML = bodyHtml;
  if (fsBody) fsBody.innerHTML = bodyHtml;
  _lyricsState.activeLineIdx = -1;
  updateActiveLyricLine(mpAudio.src ? mpAudio.currentTime || 0 : state.player.savedCurrentTime || 0, true);
}

async function loadLyricsForCurrentTrack({ forceRefresh = false } = {}) {
  const path = state.player.path;
  if (!path) {
    _lyricsState.trackPath = "";
    _lyricsState.data = null;
    _lyricsState.loading = false;
    renderLyricsUi();
    return;
  }

  const key = _lyricsCacheKey(state.player.artist, state.player.title);
  if (!forceRefresh && _lyricsState.trackPath === path && _lyricsState.data && !_lyricsState.loading) {
    renderLyricsUi();
    return;
  }

  if (!forceRefresh && _lyricsMemCache.has(key)) {
    _lyricsState.trackPath = path;
    _lyricsState.data = _lyricsMemCache.get(key);
    _lyricsState.loading = false;
    renderLyricsUi();
    return;
  }

  _lyricsState.trackPath = path;
  _lyricsState.loading = true;
  _lyricsState.data = null;
  renderLyricsUi();

  try {
    const params = new URLSearchParams({
      artist: state.player.artist || "",
      title: state.player.title || "",
      album: state.player.album || "",
    });
    const dur = getEffectiveDuration();
    if (dur && Number.isFinite(dur) && dur > 0) params.set("duration", String(Math.round(dur)));
    if (forceRefresh) params.set("refresh", "1");

    const res = await fetch(`/api/lyrics?${params.toString()}`);
    if (!res.ok) throw new Error("Falha ao buscar letra.");
    const data = await res.json();
    if (state.player.path !== path) return;
    if (data && data.found) {
      _lyricsMemCache.set(key, data);
    }
    _lyricsState.data = data;
    _lyricsState.loading = false;
    renderLyricsUi();
  } catch {
    if (state.player.path !== path) return;
    _lyricsState.data = { found: false };
    _lyricsState.loading = false;
    renderLyricsUi();
  }
}

function syncLyricsForCurrentTrack() {
  if (!state.player.lyricsOpen && !(state.player.fullscreenOpen && _lyricsState.fsLyricsOpen)) return;
  if (_lyricsState.trackPath !== state.player.path) {
    loadLyricsForCurrentTrack({ forceRefresh: false });
  }
}

function updateActiveLyricLine(currentSeconds, forceScroll = false) {
  const data = _lyricsState.data;
  if (!data || !data.synced || !Array.isArray(data.lines) || !data.lines.length) return;
  if (!state.player.lyricsOpen && !(state.player.fullscreenOpen && _lyricsState.fsLyricsOpen)) return;

  const t = Number.isFinite(currentSeconds) ? currentSeconds + 0.15 : 0;
  let activeIdx = -1;
  for (let i = 0; i < data.lines.length; i++) {
    if (data.lines[i].time <= t) {
      activeIdx = i;
    } else {
      break;
    }
  }

  if (!forceScroll && activeIdx === _lyricsState.activeLineIdx) return;
  _lyricsState.activeLineIdx = activeIdx;

  [document.getElementById("lyrics-drawer-body"), document.getElementById("fs-lyrics-body")].forEach((container) => {
    if (!container) return;
    const isVisible =
      (container.id === "lyrics-drawer-body" && state.player.lyricsOpen) ||
      (container.id === "fs-lyrics-body" && state.player.fullscreenOpen && _lyricsState.fsLyricsOpen);
    const nodes = container.querySelectorAll(".lyric-line[data-lyric-idx]");
    nodes.forEach((node) => {
      const idx = parseInt(node.dataset.lyricIdx, 10);
      node.classList.toggle("active", idx === activeIdx);
      node.classList.toggle("passed", activeIdx >= 0 && idx < activeIdx);
    });
    if (isVisible && activeIdx >= 0) {
      const activeNode = container.querySelector(`.lyric-line[data-lyric-idx="${activeIdx}"]`);
      if (activeNode) {
        const targetTop = Math.max(0, activeNode.offsetTop - container.clientHeight * 0.36);
        container.scrollTo({ top: targetTop, behavior: forceScroll ? "auto" : "smooth" });
      }
    }
  });
}

if (mpLyricsBtn) {
  mpLyricsBtn.addEventListener("click", () => toggleLyricsDrawer());
}
const closeLyricsBtn = document.getElementById("btn-close-lyrics-drawer");
if (closeLyricsBtn) {
  closeLyricsBtn.addEventListener("click", () => toggleLyricsDrawer(false));
}
const refreshLyricsBtn = document.getElementById("btn-refresh-lyrics");
if (refreshLyricsBtn) {
  refreshLyricsBtn.addEventListener("click", () => loadLyricsForCurrentTrack({ forceRefresh: true }));
}
if (fsLyricsBtn) {
  fsLyricsBtn.addEventListener("click", () => toggleFullscreenLyrics());
}
[document.getElementById("lyrics-drawer-body"), document.getElementById("fs-lyrics-body")].forEach((el) => {
  if (!el) return;
  el.addEventListener("click", (e) => {
    const retry = e.target.closest("[data-retry-lyrics]");
    if (retry) {
      loadLyricsForCurrentTrack({ forceRefresh: true });
      return;
    }
    const lineEl = e.target.closest(".lyric-line.is-synced[data-lyric-time]");
    if (!lineEl) return;
    const ts = parseFloat(lineEl.dataset.lyricTime);
    if (Number.isFinite(ts)) {
      performSafeSeek(ts);
    }
  });
});

// --- Tab 5: Armazenamento & Cache Local no PC ---

let _storageSummaryData = null;
let _storageSelectedLimitMb = 4096;
let _storageFilterTimer = null;

function formatBytesBr(bytes) {
  const num = Number(bytes) || 0;
  if (num < 1024) return `${Math.round(num)} B`;
  if (num < 1024 * 1024) return `${(num / 1024).toFixed(1).replace(".", ",")} KB`;
  if (num < 1024 * 1024 * 1024) return `${(num / (1024 * 1024)).toFixed(1).replace(".", ",")} MB`;
  return `${(num / (1024 * 1024 * 1024)).toFixed(2).replace(".", ",")} GB`;
}

function formatMbLimitBr(mb) {
  const n = Number(mb) || 0;
  if (n >= 1024) {
    const gb = n / 1024;
    return `${Number.isInteger(gb) ? gb : gb.toFixed(1).replace(".", ",")} GB`;
  }
  return `${n} MB`;
}

function formatRelativeTimeBr(epochSeconds) {
  const ts = Number(epochSeconds) || 0;
  if (!ts) return "—";
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (diff < 60) return "agora há pouco";
  if (diff < 3600) return `há ${Math.floor(diff / 60)} min`;
  if (diff < 86400) return `há ${Math.floor(diff / 3600)} h`;
  const days = Math.floor(diff / 86400);
  return days === 1 ? "há 1 dia" : `há ${days} dias`;
}

function updateStorageLimitPreview(mbVal) {
  const cleanMb = Math.max(256, Math.min(65536, parseInt(mbVal, 10) || 4096));
  _storageSelectedLimitMb = cleanMb;

  const slider = document.getElementById("storage-limit-slider");
  const readout = document.getElementById("storage-limit-readout");
  const estEl = document.getElementById("storage-capacity-estimate");

  if (slider) {
    slider.value = String(Math.min(parseInt(slider.max, 10) || 32768, cleanMb));
  }
  if (readout) {
    readout.textContent = formatMbLimitBr(cleanMb);
  }
  document.querySelectorAll(".storage-preset-btn[data-storage-mb]").forEach((btn) => {
    btn.classList.toggle("active", parseInt(btn.dataset.storageMb, 10) === cleanMb);
  });

  if (estEl) {
    const estM4a = Math.max(1, Math.round(cleanMb / 7.2));
    const estFlac = Math.max(1, Math.round(cleanMb / 28));
    let note = `Cabem aprox. <strong>${estM4a.toLocaleString("pt-BR")} músicas M4A</strong> ou <strong>${estFlac.toLocaleString("pt-BR")} faixas FLAC</strong>.`;
    const curAudioBytes = _storageSummaryData?.categories?.audio?.bytes || 0;
    const newBytes = cleanMb * 1024 * 1024;
    if (curAudioBytes > newBytes) {
      const toFree = formatBytesBr(curAudioBytes - newBytes);
      note += ` <span style="color:var(--warn);">Ao salvar, ~${toFree} das faixas mais antigas serão liberadas automaticamente.</span>`;
    }
    estEl.innerHTML = note;
  }
}

function renderStorageAudioTable() {
  const tbody = document.getElementById("storage-audio-tbody");
  const subEl = document.getElementById("storage-explorer-sub");
  if (!tbody) return;

  const allItems = (_storageSummaryData && _storageSummaryData.audio_items) || [];
  if (!allItems.length) {
    if (subEl) subEl.textContent = "Nenhuma faixa guardada no cache de áudio no momento.";
    tbody.innerHTML = `<tr><td colspan="5" class="muted" style="text-align:center; padding: 20px;">O cache de áudio está vazio. Assim que você ouvir músicas, elas aparecerão aqui.</td></tr>`;
    return;
  }

  const qNorm = normalizeSearchText(document.getElementById("storage-audio-filter")?.value || "");
  const sortMode = document.getElementById("storage-audio-sort")?.value || "size_desc";

  let list = allItems.filter((it) => {
    if (!qNorm) return true;
    const blob = normalizeSearchText(`${it.title} ${it.artist} ${it.album} ${it.ext}`);
    return blob.includes(qNorm);
  });

  list = [...list];
  if (sortMode === "recent_desc") {
    list.sort((a, b) => b.mtime - a.mtime);
  } else if (sortMode === "oldest_asc") {
    list.sort((a, b) => a.mtime - b.mtime);
  } else {
    list.sort((a, b) => b.size_bytes - a.size_bytes);
  }

  const visible = list.slice(0, 80);
  if (subEl) {
    subEl.textContent =
      list.length > visible.length
        ? `Exibindo ${visible.length} de ${list.length} faixas em cache.`
        : `${list.length} faixa(s) em cache local.`;
  }

  if (!visible.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted" style="text-align:center; padding: 18px;">Nenhuma faixa em cache corresponde ao filtro.</td></tr>`;
    return;
  }

  tbody.innerHTML = visible
    .map((it) => {
      const subParts = [it.artist, it.album].filter(Boolean).join(" · ");
      const extUpper = String(it.ext || "audio").toUpperCase();
      const badgeCls = extUpper === "FLAC" ? "badge-accent" : "badge";
      return `
        <tr>
          <td>
            <div class="storage-track-cell">
              <span class="storage-track-title" title="${escapeHtml(it.title)}">${escapeHtml(it.title)}</span>
              <span class="storage-track-sub" title="${escapeHtml(subParts)}">${escapeHtml(subParts)}</span>
            </div>
          </td>
          <td><span class="badge ${badgeCls}">${escapeHtml(extUpper)}</span></td>
          <td style="font-variant-numeric: tabular-nums; font-weight: 600;">${escapeHtml(formatBytesBr(it.size_bytes))}</td>
          <td class="muted" style="font-size: 12.5px;">${escapeHtml(formatRelativeTimeBr(it.mtime))}</td>
          <td style="text-align:right;">
            <button
              type="button"
              class="btn-icon danger-text"
              data-storage-del-audio="${escapeHtml(it.filename)}"
              title="Remover esta faixa do cache local (não apaga do Google Drive)"
              aria-label="Remover do cache"
              style="font-size:18px;"
            >&times;</button>
          </td>
        </tr>
      `;
    })
    .join("");
}

function renderStorageSummary(data) {
  _storageSummaryData = data;
  if (!data) return;

  const totalBytes = data.total_bytes || 0;
  const cats = data.categories || {};
  const audioB = cats.audio?.bytes || 0;
  const coversB = cats.covers?.bytes || 0;
  const lyricsB = cats.lyrics?.bytes || 0;
  const webviewB = cats.webview?.bytes || 0;
  const metaB = cats.metadata?.bytes || 0;
  const lyricsMetaB = lyricsB + metaB;

  const setText = (id, txt) => {
    const el = document.getElementById(id);
    if (el) el.textContent = txt;
  };

  setText("storage-total-used", formatBytesBr(totalBytes));
  setText("storage-base-dir", data.base_dir || "");

  // Saude do disco (SSD/HD)
  const disk = data.disk || {};
  const driveLabel = disk.drive_label ? `Disco ${disk.drive_label}` : "Disco local";
  setText("storage-disk-label", driveLabel);
  if (disk.total_bytes > 0) {
    const usedPct = Math.min(100, Math.round((disk.used_bytes / disk.total_bytes) * 100));
    setText("storage-disk-free", `${formatBytesBr(disk.free_bytes)} livres de ${formatBytesBr(disk.total_bytes)}`);
    const barFill = document.getElementById("storage-disk-bar-fill");
    if (barFill) barFill.style.width = `${usedPct}%`;
  } else {
    setText("storage-disk-free", "Indisponível");
  }

  // Barra segmentada proporcional
  const denom = Math.max(1, totalBytes);
  const segPct = (val) => (val <= 0 ? 0 : Math.max(1.5, (val / denom) * 100));
  const setSeg = (id, val) => {
    const el = document.getElementById(id);
    if (el) el.style.width = `${segPct(val).toFixed(2)}%`;
  };
  setSeg("seg-bar-audio", audioB);
  setSeg("seg-bar-covers", coversB);
  setSeg("seg-bar-webview", webviewB);
  setSeg("seg-bar-meta", lyricsMetaB);

  setText("leg-audio", `${formatBytesBr(audioB)} (${cats.audio?.count || 0})`);
  setText("leg-covers", `${formatBytesBr(coversB)} (${cats.covers?.count || 0})`);
  setText("leg-webview", formatBytesBr(webviewB));
  setText("leg-meta", formatBytesBr(lyricsMetaB));

  // Barra de limite LRU de audio
  const maxBytes = data.audio_cache_max_bytes || 4 * 1024 * 1024 * 1024;
  const maxMb = data.audio_cache_max_mb || 4096;
  const quotaPct = Math.min(100, Math.round((audioB / Math.max(1, maxBytes)) * 100));
  setText("storage-audio-usage-badge", `${formatBytesBr(audioB)} / ${formatMbLimitBr(maxMb)}`);
  setText("storage-quota-pct", `${quotaPct}%`);
  const quotaFill = document.getElementById("storage-quota-fill");
  if (quotaFill) {
    quotaFill.style.width = `${quotaPct}%`;
    quotaFill.classList.toggle("is-high", quotaPct >= 80 && quotaPct < 95);
    quotaFill.classList.toggle("is-full", quotaPct >= 95);
  }

  updateStorageLimitPreview(maxMb);

  // Cards de categoria
  setText("cat-audio-meta", `${formatBytesBr(audioB)} · ${cats.audio?.count || 0} faixa(s)`);
  setText("cat-covers-meta", `${formatBytesBr(coversB)} · ${cats.covers?.count || 0} imagem(ns)`);
  setText("cat-lyrics-meta", `${formatBytesBr(lyricsB)} · ${cats.lyrics?.count || 0} letra(s)`);
  setText("cat-meta-meta", `${formatBytesBr(metaB)} · ${cats.metadata?.count || 0} arquivo(s)`);

  renderStorageAudioTable();
}

async function loadStorageSummary() {
  try {
    const data = await apiFetch("/api/storage/summary");
    renderStorageSummary(data);
  } catch (err) {
    showToast(`Erro ao ler armazenamento: ${err.message}`, "error");
  }
}

const storageSliderEl = document.getElementById("storage-limit-slider");
if (storageSliderEl) {
  storageSliderEl.addEventListener("input", (e) => {
    updateStorageLimitPreview(e.target.value);
  });
}

const storagePresetRow = document.getElementById("storage-preset-row");
if (storagePresetRow) {
  storagePresetRow.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-storage-mb]");
    if (!btn) return;
    updateStorageLimitPreview(btn.dataset.storageMb);
  });
}

const btnSaveStorageLimit = document.getElementById("btn-storage-save-limit");
if (btnSaveStorageLimit) {
  btnSaveStorageLimit.addEventListener("click", async () => {
    btnSaveStorageLimit.disabled = true;
    try {
      const res = await apiFetch("/api/storage/settings", {
        method: "POST",
        body: JSON.stringify({ audio_cache_max_mb: _storageSelectedLimitMb }),
      });
      renderStorageSummary(res.summary);
      const extra =
        res.evicted_count > 0
          ? ` (${res.evicted_count} faixa(s) antiga(s) removida(s), ${formatBytesBr(res.evicted_bytes)} liberados)`
          : "";
      showToast(`Limite do cache atualizado para ${formatMbLimitBr(res.audio_cache_max_mb)}!${extra}`);
    } catch (err) {
      showToast(`Erro ao salvar limite: ${err.message}`, "error");
    } finally {
      btnSaveStorageLimit.disabled = false;
    }
  });
}

const btnStorageRefresh = document.getElementById("btn-storage-refresh");
if (btnStorageRefresh) {
  btnStorageRefresh.addEventListener("click", () => {
    loadStorageSummary();
    showToast("Leitura de armazenamento atualizada.");
  });
}

const STORAGE_CLEAR_CONFIRM = {
  audio: "Limpar todas as faixas do cache local de áudio? (Suas músicas continuam intactas no Google Drive.)",
  audio_old: "Remover os 50% de faixas em cache tocadas há mais tempo?",
  covers: "Limpar o cache de capas? Elas serão recarregadas automaticamente conforme você navegar.",
  lyrics: "Limpar o cache de letras sincronizadas?",
  drive_cache: "Limpar o cache de leituras do Drive e anos de álbuns?",
  all_caches: "Executar limpeza geral de caches (áudio, capas, letras e Drive)? Suas Favoritas, Tema e Sessão serão mantidos.",
};

async function runStorageClear(target) {
  const msg = STORAGE_CLEAR_CONFIRM[target];
  if (msg && !window.confirm(msg)) return;
  try {
    const res = await apiFetch("/api/storage/clear", {
      method: "POST",
      body: JSON.stringify({ target }),
    });
    renderStorageSummary(res.summary);
    showToast(`Limpeza concluída: ${res.removed_count} arquivo(s) · ${formatBytesBr(res.freed_bytes)} liberados!`);
  } catch (err) {
    showToast(`Erro ao limpar cache: ${err.message}`, "error");
  }
}

document.getElementById("tab-storage")?.addEventListener("click", async (e) => {
  const clearBtn = e.target.closest("[data-storage-clear]");
  if (clearBtn) {
    runStorageClear(clearBtn.dataset.storageClear);
    return;
  }
  const delBtn = e.target.closest("[data-storage-del-audio]");
  if (delBtn) {
    const fname = delBtn.dataset.storageDelAudio;
    delBtn.disabled = true;
    try {
      const res = await apiFetch("/api/storage/audio-file/delete", {
        method: "POST",
        body: JSON.stringify({ filename: fname }),
      });
      renderStorageSummary(res.summary);
      showToast(`Faixa removida do cache (${formatBytesBr(res.freed_bytes)} liberados).`);
    } catch (err) {
      showToast(`Erro ao remover faixa do cache: ${err.message}`, "error");
      delBtn.disabled = false;
    }
  }
});

document.getElementById("btn-storage-clear-all")?.addEventListener("click", () => {
  runStorageClear("all_caches");
});

document.getElementById("storage-audio-filter")?.addEventListener("input", () => {
  clearTimeout(_storageFilterTimer);
  _storageFilterTimer = setTimeout(renderStorageAudioTable, 150);
});

document.getElementById("storage-audio-sort")?.addEventListener("change", renderStorageAudioTable);

// Bootstrap
initCarouselArrows();
initMediaSessionHandlers();
renderHomeGreeting();
_uiStateHydrating = true;
applyCatalogViewPreference(state.catalogView);
_uiStateHydrating = false;
initMiniPlayerVolume();
updateShuffleRepeatUi();
restoreLastTrackState();
restoreSessionFromServer();
try {
  if (localStorage.getItem(STORAGE_KEY_NOWPLAYING_OPEN) === "1") {
    _uiStateHydrating = true;
    toggleNowPlayingPanel(true);
    _uiStateHydrating = false;
  }
} catch {
  _uiStateHydrating = false;
}
restoreUiStateFromServer();
renderHomeRecentTracks();
renderHomeQuickGrid();
loadFavoritesFromServer();
loadStatus();
loadCatalog();
loadHomePlaylists();
loadLooseTracksArtistsInfo();
