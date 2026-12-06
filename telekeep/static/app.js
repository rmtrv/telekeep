const state = {
  filterType: "all", // all | favorite | category
  category: "all",
  mediaType: "all", // all | video | image
  query: "",
  sort: "newest",
  status: null,
  videos: [],
  activeVideo: null,
};

const CATEGORY_ICONS = {
  nature: "🌿",
  health: "💚",
  inbox: "📥",
  fitness: "💪",
  cooking: "🍳",
  travel: "✈️",
  science: "🔬",
};

function catIcon(name) {
  return CATEGORY_ICONS[name.toLowerCase()] || "📁";
}

function formatBytes(bytes) {
  let v = Number(bytes || 0);
  const units = ["B", "KB", "MB", "GB"];
  for (const u of units) {
    if (v < 1024 || u === "GB") {
      return u === "B" ? `${Math.round(v)} B` : `${v.toFixed(1)} ${u}`;
    }
    v /= 1024;
  }
  return `${bytes} B`;
}

function formatDuration(seconds) {
  if (!seconds || seconds <= 0) return "";
  const total = Math.round(seconds);
  const s = total % 60;
  const m = Math.floor(total / 60) % 60;
  const h = Math.floor(total / 3600);
  const pad = (n) => String(n).padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
}

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.add("hidden"), 3000);
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  const contentType = res.headers.get("content-type") || "";
  const data = contentType.includes("application/json") ? await res.json() : await res.text();
  if (!res.ok) {
    const errMsg = (data && data.error) || (typeof data === "string" ? data : "Request failed");
    throw new Error(errMsg);
  }
  return data;
}

async function refreshStatus() {
  state.status = await api("/api/status");
  renderSidebar();
}

async function refreshVideos() {
  const params = new URLSearchParams();
  if (state.filterType === "category") {
    params.set("category", state.category);
  } else if (state.filterType === "favorite") {
    params.set("favorite", "1");
  }
  if (state.mediaType !== "all") {
    params.set("media_type", state.mediaType);
  }
  if (state.query.trim()) params.set("q", state.query.trim());
  params.set("sort", state.sort);

  const data = await api(`/api/videos?${params.toString()}`);
  state.videos = data.videos || [];
  renderVideos();
}

function renderSidebar() {
  const { bot, config, stats } = state.status;

  // Bot pill
  const pill = document.getElementById("bot-pill");
  const pillText = document.getElementById("bot-pill-text");
  pill.className = `bot-pill status-${bot.state}`;
  if (bot.state === "running") {
    pillText.textContent = `@${bot.bot_username || "bot"} connected`;
  } else if (bot.state === "error") {
    pillText.textContent = `Bot error: ${bot.last_error || "check token"}`;
  } else if (bot.state === "starting") {
    pillText.textContent = "Connecting bot...";
  } else {
    pillText.textContent = "Bot not configured";
  }

  document.getElementById("setup-banner").classList.toggle("hidden", bot.state === "running");

  document.getElementById("count-all").textContent = stats.total_count;
  document.getElementById("count-favorites").textContent = stats.favorites_count;
  document.getElementById("storage-used").textContent = formatBytes(stats.total_bytes);

  const dirEl = document.getElementById("media-dir-label");
  dirEl.textContent = config.media_dir;
  dirEl.title = config.media_dir;

  // Update active nav buttons
  document.querySelectorAll(".nav-item[data-filter-type]").forEach((btn) => {
    const ft = btn.dataset.filterType;
    btn.classList.toggle("active", state.filterType === ft);
  });

  // Categories
  const catList = document.getElementById("category-list");
  catList.innerHTML = "";
  for (const cat of config.categories) {
    const count = (stats.categories[cat] && stats.categories[cat].count) || 0;
    const row = document.createElement("div");
    row.className = "cat-row";

    const btn = document.createElement("button");
    btn.className = "nav-item";
    if (state.filterType === "category" && state.category === cat) {
      btn.classList.add("active");
    }
    btn.innerHTML = `<span>${catIcon(cat)} ${escapeHtml(cat)}</span><span class="count">${count}</span>`;
    btn.addEventListener("click", () => {
      state.filterType = "category";
      state.category = cat;
      renderSidebar();
      refreshVideos();
    });
    row.appendChild(btn);

    if (cat !== "Inbox") {
      const delBtn = document.createElement("button");
      delBtn.className = "cat-del-btn";
      delBtn.title = `Delete folder ${cat}`;
      delBtn.setAttribute("aria-label", `Delete folder ${cat}`);
      delBtn.textContent = "✕";
      delBtn.addEventListener("click", async () => {
        const promptMsg =
          count > 0
            ? `Delete folder "${cat}"? Its ${count} video(s) will be moved to Inbox.`
            : `Delete empty folder "${cat}"?`;
        if (!confirm(promptMsg)) return;
        try {
          const res = await api(`/api/categories/${encodeURIComponent(cat)}`, {
            method: "DELETE",
          });
          if (state.filterType === "category" && state.category === cat) {
            state.filterType = "all";
            state.category = "all";
          }
          await Promise.all([refreshStatus(), refreshVideos()]);
          const movedNote =
            res.moved_to_inbox > 0 ? ` (${res.moved_to_inbox} moved to Inbox)` : "";
          showToast(`Deleted "${cat}"${movedNote}`);
        } catch (err) {
          showToast(err.message);
        }
      });
      row.appendChild(delBtn);
    }

    catList.appendChild(row);
  }

  // Populate select dropdowns
  populateCategorySelect("detail-category", config.categories);
  populateCategorySelect("add-url-category", config.categories, config.default_category);
  populateCategorySelect("upload-category", config.categories, config.default_category);
  populateCategorySelect("set-default-category", config.categories, config.default_category);
}

function populateCategorySelect(elementId, categories, selected) {
  const select = document.getElementById(elementId);
  const current = selected || select.value;
  select.innerHTML = "";
  for (const cat of categories) {
    const opt = document.createElement("option");
    opt.value = cat;
    opt.textContent = `${catIcon(cat)} ${cat}`;
    if (cat === current) opt.selected = true;
    select.appendChild(opt);
  }
}

function renderVideos() {
  const titleEl = document.getElementById("view-title");
  const subEl = document.getElementById("view-subtitle");
  if (state.filterType === "favorite") {
    titleEl.textContent = "Favorites";
  } else if (state.filterType === "category") {
    titleEl.textContent = `${catIcon(state.category)} ${state.category}`;
  } else {
    titleEl.textContent = "All Media";
  }
  subEl.textContent = `${state.videos.length} item${state.videos.length === 1 ? "" : "s"}`;

  const grid = document.getElementById("video-grid");
  const empty = document.getElementById("empty-state");
  grid.innerHTML = "";

  if (!state.videos.length) {
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  for (const video of state.videos) {
    const card = document.createElement("article");
    card.className = "video-card";

    const isImage = video.media_type === "image";
    const dur = isImage ? "" : formatDuration(video.duration);
    const badgeHtml = isImage
      ? `<span class="badge-duration">🖼️ IMG</span>`
      : dur
      ? `<span class="badge-duration">${dur}</span>`
      : "";
    const thumbHtml = video.thumb_url
      ? `<img src="${video.thumb_url}" alt="" loading="lazy" />`
      : `<div class="thumb-fallback">${isImage ? "🖼️" : "🎬"}</div>`;

    card.innerHTML = `
      <div class="thumb-wrap">
        ${thumbHtml}
        ${badgeHtml}
      </div>
      <div class="card-body">
        <div class="card-title-row">
          <h3 class="card-title">${escapeHtml(video.title)}</h3>
          <button class="fav-star ${video.favorite ? "active" : ""}" title="Toggle favorite">
            ${video.favorite ? "★" : "☆"}
          </button>
        </div>
        <div class="card-meta">
          <span class="cat-chip">${catIcon(video.category)} ${escapeHtml(video.category)}</span>
          <span>${formatBytes(video.file_size)}</span>
        </div>
      </div>
    `;

    card.querySelector(".thumb-wrap").addEventListener("click", () => openPlayerModal(video));
    card.querySelector(".card-title").addEventListener("click", () => openPlayerModal(video));
    card.querySelector(".fav-star").addEventListener("click", async (e) => {
      e.stopPropagation();
      await api(`/api/videos/${video.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ favorite: !video.favorite }),
      });
      await Promise.all([refreshStatus(), refreshVideos()]);
    });

    grid.appendChild(card);
  }
}

function openPlayerModal(video) {
  state.activeVideo = video;
  const modal = document.getElementById("player-modal");
  const player = document.getElementById("modal-video");
  const imgViewer = document.getElementById("modal-image");
  const isImage = video.media_type === "image";

  if (isImage) {
    player.pause();
    player.removeAttribute("src");
    player.load();
    player.classList.add("hidden");
    imgViewer.src = video.stream_url;
    imgViewer.alt = video.title || "";
    imgViewer.classList.remove("hidden");
  } else {
    imgViewer.removeAttribute("src");
    imgViewer.classList.add("hidden");
    player.classList.remove("hidden");
    player.src = video.stream_url;
  }

  document.getElementById("detail-title").value = video.title;
  document.getElementById("detail-category").value = video.category;
  document.getElementById("detail-notes").value = video.notes || "";
  document.getElementById("detail-download-link").href = video.download_url;

  const favBtn = document.getElementById("detail-fav-btn");
  favBtn.textContent = video.favorite ? "★ Favorited" : "☆ Favorite";

  const dims = video.width && video.height ? `${video.width}×${video.height}` : "Unknown res";
  const dur = isImage ? "Picture" : formatDuration(video.duration) || "Unknown duration";
  document.getElementById("detail-meta").innerHTML = `
    <div><strong>Size:</strong> ${formatBytes(video.file_size)} · ${dur} · ${dims}</div>
    <div><strong>Source:</strong> ${escapeHtml(video.source_type)} ${video.source_chat ? `(${escapeHtml(video.source_chat)})` : ""}</div>
    <div><strong>File:</strong> ${escapeHtml(video.abs_path)}</div>
  `;

  modal.classList.remove("hidden");
}

function closeAllModals() {
  const player = document.getElementById("modal-video");
  player.pause();
  player.removeAttribute("src");
  player.load();
  const imgViewer = document.getElementById("modal-image");
  imgViewer.removeAttribute("src");
  document.querySelectorAll(".modal").forEach((m) => m.classList.add("hidden"));
}

function openSettingsModal() {
  const cfg = state.status.config;
  document.getElementById("set-bot-token").value = "";
  document.getElementById("set-token-hint").textContent = cfg.bot_token_configured
    ? `Current token: ${cfg.bot_token_masked} (leave blank to keep current token)`
    : "No token saved yet.";
  document.getElementById("set-allowed-users").value = (cfg.allowed_user_ids || []).join(", ");
  document.getElementById("set-default-category").value = cfg.default_category;
  document.getElementById("set-api-base").value = cfg.telegram_api_base_url;
  document.getElementById("settings-status-msg").textContent = "";
  document.getElementById("settings-modal").classList.remove("hidden");
}

function escapeHtml(str) {
  return String(str || "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function setupEvents() {
  document.querySelectorAll("[data-close-modal]").forEach((el) => {
    el.addEventListener("click", closeAllModals);
  });

  document.querySelectorAll(".nav-item[data-filter-type]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.filterType = btn.dataset.filterType;
      state.category = "all";
      renderSidebar();
      refreshVideos();
    });
  });

  document.querySelectorAll(".pill-btn[data-media-type]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.mediaType = btn.dataset.mediaType;
      document
        .querySelectorAll(".pill-btn[data-media-type]")
        .forEach((b) => b.classList.toggle("active", b === btn));
      refreshVideos();
    });
  });

  let searchTimer = null;
  document.getElementById("search-input").addEventListener("input", (e) => {
    state.query = e.target.value;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(refreshVideos, 180);
  });

  document.getElementById("sort-select").addEventListener("change", (e) => {
    state.sort = e.target.value;
    refreshVideos();
  });

  document.getElementById("btn-new-category").addEventListener("click", async () => {
    const name = prompt("New folder name (e.g. Mindfulness, Yoga, Wildlife):");
    if (!name || !name.trim()) return;
    try {
      await api("/api/categories", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name.trim() }),
      });
      await refreshStatus();
      showToast(`Created folder "${name.trim()}"`);
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-sync").addEventListener("click", async () => {
    const res = await api("/api/sync", { method: "POST" });
    await Promise.all([refreshStatus(), refreshVideos()]);
    showToast(`Rescan complete: +${res.added} added, -${res.removed} removed`);
  });

  document.getElementById("btn-settings").addEventListener("click", openSettingsModal);
  document.getElementById("btn-banner-setup").addEventListener("click", openSettingsModal);
  document.getElementById("bot-pill").addEventListener("click", openSettingsModal);

  document.getElementById("btn-add-video").addEventListener("click", () => {
    document.getElementById("add-status-msg").textContent = "";
    document.getElementById("add-modal").classList.remove("hidden");
  });

  document.querySelectorAll(".tab-btn").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      const mode = tab.dataset.tab;
      document.getElementById("form-add-url").classList.toggle("hidden", mode !== "url");
      document.getElementById("form-upload-file").classList.toggle("hidden", mode !== "upload");
    });
  });

  document.getElementById("form-add-url").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = document.getElementById("add-status-msg");
    const btn = document.getElementById("btn-submit-url");
    msg.classList.remove("error");
    msg.textContent = "Downloading video... this may take a moment.";
    btn.disabled = true;
    try {
      await api("/api/videos/url", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url: document.getElementById("add-url-input").value,
          category: document.getElementById("add-url-category").value,
          notes: document.getElementById("add-url-notes").value,
        }),
      });
      e.target.reset();
      closeAllModals();
      await Promise.all([refreshStatus(), refreshVideos()]);
      showToast("Video downloaded & saved!");
    } catch (err) {
      msg.classList.add("error");
      msg.textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("form-upload-file").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = document.getElementById("add-status-msg");
    const btn = document.getElementById("btn-submit-upload");
    const fileInput = document.getElementById("upload-file-input");
    if (!fileInput.files.length) return;

    msg.classList.remove("error");
    msg.textContent = "Uploading & processing video...";
    btn.disabled = true;
    try {
      const form = new FormData();
      form.append("file", fileInput.files[0]);
      form.append("title", document.getElementById("upload-title-input").value);
      form.append("category", document.getElementById("upload-category").value);
      await api("/api/videos/upload", { method: "POST", body: form });
      e.target.reset();
      closeAllModals();
      await Promise.all([refreshStatus(), refreshVideos()]);
      showToast("Video uploaded!");
    } catch (err) {
      msg.classList.add("error");
      msg.textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("detail-save-btn").addEventListener("click", async () => {
    if (!state.activeVideo) return;
    const res = await api(`/api/videos/${state.activeVideo.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: document.getElementById("detail-title").value,
        category: document.getElementById("detail-category").value,
        notes: document.getElementById("detail-notes").value,
      }),
    });
    state.activeVideo = res.video;
    await Promise.all([refreshStatus(), refreshVideos()]);
    showToast("Saved changes");
  });

  document.getElementById("detail-fav-btn").addEventListener("click", async () => {
    if (!state.activeVideo) return;
    const res = await api(`/api/videos/${state.activeVideo.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ favorite: !state.activeVideo.favorite }),
    });
    state.activeVideo = res.video;
    document.getElementById("detail-fav-btn").textContent = res.video.favorite
      ? "★ Favorited"
      : "☆ Favorite";
    await Promise.all([refreshStatus(), refreshVideos()]);
  });

  document.getElementById("detail-delete-btn").addEventListener("click", async () => {
    if (!state.activeVideo) return;
    if (!confirm(`Delete "${state.activeVideo.title}" from your disk?`)) return;
    await api(`/api/videos/${state.activeVideo.id}`, { method: "DELETE" });
    closeAllModals();
    await Promise.all([refreshStatus(), refreshVideos()]);
    showToast("Video deleted");
  });

  document.getElementById("form-settings").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = document.getElementById("settings-status-msg");
    msg.classList.remove("error");
    msg.textContent = "Saving & connecting bot...";

    const payload = {
      allowed_user_ids: document.getElementById("set-allowed-users").value,
      default_category: document.getElementById("set-default-category").value,
      telegram_api_base_url: document.getElementById("set-api-base").value,
    };
    const tokenVal = document.getElementById("set-bot-token").value.trim();
    if (tokenVal) payload.bot_token = tokenVal;

    try {
      const res = await api("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      await refreshStatus();
      if (res.bot.state === "error") {
        msg.classList.add("error");
        msg.textContent = `Bot error: ${res.bot.last_error}`;
      } else if (res.bot.state === "running") {
        msg.textContent = `Connected as @${res.bot.bot_username}!`;
        showToast(`Connected @${res.bot.bot_username}`);
      } else {
        msg.textContent = "Settings saved.";
      }
    } catch (err) {
      msg.classList.add("error");
      msg.textContent = err.message;
    }
  });
}

async function init() {
  setupEvents();
  await Promise.all([refreshStatus(), refreshVideos()]);
  setInterval(refreshStatus, 8000);
}

init();
