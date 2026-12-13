const state = {
  catalog: [],
  topGenres: [],
  expandedArtists: new Map(),
  selectedPlaylistArtists: new Set(),
  existingPlaylistFilename: null,
  existingMissingArtists: [],
  selectedMissingToAdd: new Set(),
  colaModalTarget: "new",
  auditItems: [],
  auditCategory: "all",
  replaceTargetPath: null,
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
  } catch (err) {
    showToast(`Erro ao carregar catálogo: ${err.message}`, "error");
  }
}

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

function renderCatalogList() {
  const listEl = document.getElementById("catalog-artist-list");
  const filtered = getFilteredCatalogArtists();
  document.getElementById("catalog-visible-count").textContent = `${filtered.length} exibidos`;

  if (!filtered.length) {
    listEl.innerHTML = state.catalog.length
      ? `<div class="empty-state"><p class="muted">Nenhum artista corresponde ao filtro atual.</p></div>`
      : "";
    return;
  }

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
              <div class="artist-title-wrap">
                <div class="artist-name">${escapeHtml(a.name)}</div>
                <div class="artist-genres">${escapeHtml(genresStr)}</div>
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

  return tree.albums
    .map(
      (alb) => `
      <div class="album-block">
        <div class="album-title">${escapeHtml(alb.album)} (${alb.count})</div>
        ${alb.tracks
          .map(
            (t) => `
            <div class="track-row">
              <span class="track-name" title="${escapeHtml(t.path)}">${escapeHtml(t.filename)}</span>
              <button class="btn btn-secondary btn-xs btn-replace-track" data-path="${escapeHtml(t.path)}">
                Substituir
              </button>
            </div>
          `
          )
          .join("")}
      </div>
    `
    )
    .join("");
}

document.getElementById("catalog-artist-list").addEventListener("click", async (e) => {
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
        await loadCatalog();
        await loadStatus();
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
    document.querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    const mode = btn.dataset.plMode;
    document.getElementById("pl-mode-new").classList.toggle("hidden", mode !== "new");
    document.getElementById("pl-mode-edit").classList.toggle("hidden", mode !== "edit");
    if (mode === "edit") loadRemotePlaylistsList();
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

// Edit / Complete Existing Playlist
async function loadRemotePlaylistsList() {
  const select = document.getElementById("pl-remote-select");
  select.innerHTML = `<option value="">Carregando playlists do Drive...</option>`;
  try {
    const res = await apiFetch("/api/playlists/remote");
    if (!res.playlists.length) {
      select.innerHTML = `<option value="">Nenhuma playlist encontrada em Playlists/</option>`;
      return;
    }
    select.innerHTML =
      `<option value="">Selecione uma playlist (${res.playlists.length})...</option>` +
      res.playlists.map((p) => `<option value="${escapeHtml(p)}">${escapeHtml(p)}</option>`).join("");
  } catch (err) {
    select.innerHTML = `<option value="">Erro ao carregar playlists</option>`;
    showToast(err.message, "error");
  }
}

document.getElementById("btn-pl-reload-remote").addEventListener("click", loadRemotePlaylistsList);

document.getElementById("btn-pl-load-existing").addEventListener("click", async () => {
  const filename = document.getElementById("pl-remote-select").value;
  if (!filename) {
    showToast("Escolha uma playlist existente primeiro.", "warn");
    return;
  }
  try {
    const res = await apiFetch(`/api/playlists/remote/${encodeURIComponent(filename)}`);
    state.existingPlaylistFilename = res.filename;
    state.existingMissingArtists = res.missing_artists || [];
    state.selectedMissingToAdd.clear();

    document.getElementById("pl-edit-workspace").classList.remove("hidden");
    document.getElementById("pl-edit-title").textContent = res.filename;
    document.getElementById("pl-edit-stats").textContent =
      `${res.existing_track_count} faixas atuais · ${res.matched_artists.length} artista(s) do Drive incluídos`;
    document.getElementById("pl-edit-existing-cola").value = res.cola || "";
    document.getElementById("pl-missing-count").textContent = `${state.existingMissingArtists.length} faltantes`;

    renderMissingArtistsCheckboxes();
    renderMissingAddTags();
  } catch (err) {
    showToast(err.message, "error");
  }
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
    document.getElementById("pl-remote-select").value = res.filename;
    document.getElementById("btn-pl-load-existing").click();
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Atualizar e Salvar no Drive";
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
        showToast(errMsg, "error");
      },
    });
  } catch (err) {
    btn.disabled = false;
    badge.className = "badge badge-danger";
    badge.textContent = "Erro";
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

// --- Footer Actions & Init ---

document.getElementById("btn-copy-lan").addEventListener("click", () => {
  copyText(document.getElementById("footer-lan-url").textContent, "URL da rede local copiada!");
});

document.getElementById("btn-shutdown-app").addEventListener("click", async () => {
  if (!confirm("Deseja encerrar o servidor local do Music Fetcher Studio?")) return;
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
loadStatus();
loadCatalog();
