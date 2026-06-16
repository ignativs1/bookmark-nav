const state = {
  q: "",
  category: "",
  tag: "",
  status: "all",
  hidden: false,
  tagsExpanded: false,
  page: 1,
  limit: 60,
  total: 0,
  items: [],
  draggingBookmarkId: null,
  importTimer: null,
};

const els = {
  summary: document.querySelector("#summary"),
  statsRow: document.querySelector("#statsRow"),
  categoryList: document.querySelector("#categoryList"),
  tagStrip: document.querySelector("#tagStrip"),
  bookmarkList: document.querySelector("#bookmarkList"),
  resultCount: document.querySelector("#resultCount"),
  searchInput: document.querySelector("#searchInput"),
  statusFilter: document.querySelector("#statusFilter"),
  hiddenToggle: document.querySelector("#hiddenToggle"),
  exportChrome: document.querySelector("#exportChrome"),
  importBookmarks: document.querySelector("#importBookmarks"),
  importFile: document.querySelector("#importFile"),
  importPanel: document.querySelector("#importPanel"),
  importMessage: document.querySelector("#importMessage"),
  importPercent: document.querySelector("#importPercent"),
  importProgress: document.querySelector("#importProgress"),
  importChecks: document.querySelector("#importChecks"),
  toggleTags: document.querySelector("#toggleTags"),
  clearFilters: document.querySelector("#clearFilters"),
  prevPage: document.querySelector("#prevPage"),
  nextPage: document.querySelector("#nextPage"),
  pageInfo: document.querySelector("#pageInfo"),
  detailDialog: document.querySelector("#detailDialog"),
  detailTitle: document.querySelector("#detailTitle"),
  detailBody: document.querySelector("#detailBody"),
  closeDetail: document.querySelector("#closeDetail"),
};

function debounce(fn, delay = 240) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), delay);
  };
}

function params(extra = {}) {
  const data = {
    q: state.q,
    category: state.category,
    tag: state.tag,
    status: state.status,
    hidden: state.hidden ? "1" : "0",
    page: state.page,
    limit: state.limit,
    ...extra,
  };
  const search = new URLSearchParams();
  Object.entries(data).forEach(([key, value]) => {
    if (value !== "" && value !== null && value !== undefined) search.set(key, value);
  });
  return search.toString();
}

async function api(path, options) {
  const response = await fetch(path, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.message || response.statusText);
  return payload;
}

async function uploadImportFile(file) {
  const form = new FormData();
  form.append("bookmark_file", file);
  const response = await fetch("/api/import", { method: "POST", body: form });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.message || response.statusText);
  return payload;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function statusLabel(item) {
  if (item.check_status === "ok") return `${item.http_status || ""} · ${item.response_ms || "-"}ms`;
  if (item.check_status === "http_error") return `HTTP ${item.http_status || "-"}`;
  if (item.check_status === "error") return "连接错误";
  return "未知";
}

function categoryName(path) {
  if (!path) return "未放入文件夹";
  const parts = path.split(" / ").filter(Boolean);
  return parts.length ? parts[parts.length - 1] : path;
}

function renderStats(stats) {
  els.summary.textContent = `${stats.enabled || 0} enabled · ${stats.hidden || 0} hidden`;
  const entries = [
    ["启用链接", stats.enabled || 0],
    ["可访问", stats.ok_count || 0],
    ["HTTP 错误", stats.http_error_count || 0],
    ["连接错误", stats.error_count || 0],
  ];
  els.statsRow.innerHTML = entries
    .map(([label, value]) => `<div class="stat"><span>${label}</span><strong>${value}</strong></div>`)
    .join("");
}

function renderCategories(categories) {
  els.categoryList.innerHTML = categories
    .map((item) => {
      const active = state.category === item.path ? " active" : "";
      return `
        <div class="category-row">
          <button class="nav-item category-filter${active}" data-category="${escapeHtml(item.path)}" data-drop-category="${escapeHtml(item.path)}" title="${escapeHtml(item.path)}">
            <span class="nav-name">${escapeHtml(categoryName(item.path))}</span>
            <span class="count">${item.count}</span>
          </button>
          <button class="category-edit" data-action="rename-category" data-path="${escapeHtml(item.path)}" title="修改分类名称">改名</button>
        </div>
      `;
    })
    .join("");
}

async function moveBookmarkToCategory(bookmarkId, categoryPath) {
  const item = state.items.find((entry) => entry.id === bookmarkId);
  if (!item || item.category_path === categoryPath) return;

  await api(`/api/bookmarks/${bookmarkId}/category`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path: categoryPath }),
  });
  await refresh({ preserveScroll: true });
}

async function renameCategory(path) {
  const oldName = categoryName(path);
  const nextName = window.prompt("修改分类名称", oldName);
  if (nextName === null) return;
  const trimmedName = nextName.trim();
  if (!trimmedName || trimmedName === oldName) return;

  const payload = await api("/api/categories/rename", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, name: trimmedName }),
  });

  if (state.category === payload.old_path || state.category.startsWith(`${payload.old_path} / `)) {
    state.category = state.category.replace(payload.old_path, payload.new_path);
  }
  state.page = 1;
  await refresh();
}

function renderTags(tags) {
  els.tagStrip.classList.toggle("expanded", state.tagsExpanded);
  els.toggleTags.textContent = state.tagsExpanded ? "收起" : "展开";
  els.toggleTags.setAttribute("aria-expanded", String(state.tagsExpanded));

  const all = `<button class="tag-chip${state.tag ? "" : " active"}" data-tag="">全部标签</button>`;
  els.tagStrip.innerHTML =
    all +
    tags
      .map((tag) => {
        const active = state.tag === tag.name ? " active" : "";
        return `<button class="tag-chip${active}" data-tag="${escapeHtml(tag.name)}">${escapeHtml(tag.name)} · ${tag.count}</button>`;
      })
      .join("");
}

function renderImportTask(task) {
  els.importPanel.hidden = false;
  const percent = Math.max(0, Math.min(100, Number(task.percent) || 0));
  const checkPercent = Math.max(1, Math.min(100, Number(task.check_percent) || 1));
  const displayPercent = task.phase === "check" ? checkPercent : percent;
  const labelPrefix = task.phase === "check" ? "巡检 " : "";
  els.importMessage.textContent = task.message || "正在导入";
  els.importPercent.textContent = `${labelPrefix}${displayPercent}%`;
  els.importProgress.style.width = `${displayPercent}%`;

  const checks = task.checks || [];
  els.importChecks.innerHTML = checks
    .map((check) => {
      const status = check.status === "error" ? "error" : "ok";
      return `
        <div class="import-check ${status}">
          <span>${status === "ok" ? "✓" : "!"}</span>
          <strong>${escapeHtml(check.name)}</strong>
          <em>${escapeHtml(check.detail || "")}</em>
        </div>
      `;
    })
    .join("");

  if (task.status === "error") {
    els.importMessage.textContent = task.error ? `导入失败：${task.error}` : "导入失败";
  }
}

async function pollImportTask(taskId) {
  window.clearInterval(state.importTimer);
  state.importTimer = window.setInterval(async () => {
    try {
      const task = await api(`/api/import/${taskId}`);
      renderImportTask(task);
      if (task.status === "done" || task.status === "error") {
        window.clearInterval(state.importTimer);
        state.importTimer = null;
        els.importBookmarks.disabled = false;
        if (task.status === "done") {
          state.page = 1;
          await refresh();
        }
      }
    } catch (error) {
      window.clearInterval(state.importTimer);
      state.importTimer = null;
      els.importBookmarks.disabled = false;
      els.importMessage.textContent = `导入状态读取失败：${error.message}`;
    }
  }, 700);
}

function renderBookmarks(data) {
  state.total = data.total;
  state.items = data.items;
  els.resultCount.textContent = data.total;

  const totalPages = Math.max(1, Math.ceil(data.total / state.limit));
  els.pageInfo.textContent = `${state.page} / ${totalPages}`;
  els.prevPage.disabled = state.page <= 1;
  els.nextPage.disabled = state.page >= totalPages;

  if (!data.items.length) {
    els.bookmarkList.innerHTML = `<div class="empty">没有符合条件的链接</div>`;
    return;
  }

  els.bookmarkList.innerHTML = data.items
    .map((item) => {
      const description = item.page_description || item.last_error || "";
      const tags = item.tags
        .slice(0, 5)
        .map(
          (tag) =>
            `<button class="mini-chip draggable-chip" draggable="true" data-drag-bookmark="${item.id}" data-tag="${escapeHtml(tag)}" title="拖到左侧分类可更换分类；点击按标签筛选">${escapeHtml(tag)}</button>`
        )
        .join("");
      const hiddenClass = item.enabled ? "" : `<span class="mini-chip">hidden</span>`;
      const action = item.enabled
        ? `<button class="danger-button" data-action="delete" data-id="${item.id}" title="软删除，设为 enabled=0">删除</button>`
        : `<button class="ghost-button" data-action="restore" data-id="${item.id}" title="恢复，设为 enabled=1">恢复</button>`;
      return `
        <article class="bookmark" draggable="true" data-drag-bookmark="${item.id}" title="拖到左侧分类可更换分类">
          <div class="bookmark-main">
            <h2 class="bookmark-title">
              <span class="status-dot status-${escapeHtml(item.check_status || "unknown")}"></span>
              <a href="${escapeHtml(item.url)}" target="_blank" rel="noreferrer">${escapeHtml(item.display_title || item.title)}</a>
            </h2>
            <div class="meta">
              <span>${escapeHtml(item.domain)}</span>
              <span>${escapeHtml(statusLabel(item))}</span>
              <span>${escapeHtml(item.category_path || "未放入文件夹")}</span>
            </div>
            ${description ? `<div class="description">${escapeHtml(description)}</div>` : ""}
            <div class="chips">${hiddenClass}${tags}</div>
          </div>
          <div class="bookmark-actions">
            <button class="icon-button" data-action="detail" data-id="${item.id}" title="详情">i</button>
            ${action}
          </div>
        </article>
      `;
    })
    .join("");
}

function showDetail(item) {
  els.detailTitle.textContent = item.display_title || item.title;
  const fields = [
    ["标题", item.title],
    ["打开地址", `<a href="${escapeHtml(item.url)}" target="_blank" rel="noreferrer">${escapeHtml(item.url)}</a>`],
    ["域名", item.domain],
    ["分类", item.category_path || "未放入文件夹"],
    ["标签", item.tags.join(", ") || "-"],
    ["状态", `${statusLabel(item)} · ${item.check_status || "-"}`],
    ["最后检查", item.last_checked_at || "-"],
    ["描述", item.page_description || "-"],
    ["错误", item.last_error || "-"],
  ];
  els.detailBody.innerHTML = fields
    .map(([label, value]) => `<div class="detail-row"><span>${label}</span><span>${value}</span></div>`)
    .join("");
  els.detailDialog.showModal();
}

async function loadBookmarks() {
  els.bookmarkList.innerHTML = `<div class="loading">正在加载链接...</div>`;
  try {
    const data = await api(`/api/bookmarks?${params()}`);
    renderBookmarks(data);
  } catch (error) {
    els.bookmarkList.innerHTML = `<div class="empty">${escapeHtml(error.message)}</div>`;
  }
}

async function loadSidebar() {
  const [stats, categories, tags] = await Promise.all([
    api("/api/stats"),
    api(`/api/categories?hidden=${state.hidden ? "1" : "0"}`),
    api(`/api/tags?hidden=${state.hidden ? "1" : "0"}`),
  ]);
  renderStats(stats);
  renderCategories(categories);
  renderTags(tags);
}

async function refresh(options = {}) {
  const previousScrollY = window.scrollY;
  await Promise.all([loadSidebar(), loadBookmarks()]);
  if (options.preserveScroll) {
    requestAnimationFrame(() => window.scrollTo({ top: previousScrollY, left: 0 }));
  }
}

els.searchInput.addEventListener(
  "input",
  debounce((event) => {
    state.q = event.target.value.trim();
    state.page = 1;
    loadBookmarks();
  })
);

els.statusFilter.addEventListener("change", (event) => {
  state.status = event.target.value;
  state.page = 1;
  loadBookmarks();
});

els.hiddenToggle.addEventListener("change", (event) => {
  state.hidden = event.target.checked;
  state.page = 1;
  refresh();
});

els.exportChrome.addEventListener("click", () => {
  const exportParams = params({ page: "", limit: "" });
  window.location.href = `/export/chrome-bookmarks.html?${exportParams}`;
});

els.importBookmarks.addEventListener("click", () => {
  els.importFile.click();
});

els.importFile.addEventListener("change", async (event) => {
  const file = event.target.files?.[0];
  if (!file) return;

  els.importBookmarks.disabled = true;
  els.importPanel.hidden = false;
  els.importChecks.innerHTML = "";
  els.importMessage.textContent = `上传文件：${file.name}`;
  els.importPercent.textContent = "0%";
  els.importProgress.style.width = "0%";

  try {
    const task = await uploadImportFile(file);
    renderImportTask(task);
    await pollImportTask(task.id);
  } catch (error) {
    els.importBookmarks.disabled = false;
    els.importMessage.textContent = `导入启动失败：${error.message}`;
  } finally {
    els.importFile.value = "";
  }
});

els.toggleTags.addEventListener("click", () => {
  state.tagsExpanded = !state.tagsExpanded;
  els.tagStrip.classList.toggle("expanded", state.tagsExpanded);
  els.toggleTags.textContent = state.tagsExpanded ? "收起" : "展开";
  els.toggleTags.setAttribute("aria-expanded", String(state.tagsExpanded));
});

document.body.addEventListener("dragstart", (event) => {
  const dragSource = event.target.closest("[data-drag-bookmark]");
  if (!dragSource) return;

  const bookmarkId = dragSource.dataset.dragBookmark;
  state.draggingBookmarkId = Number(bookmarkId);
  event.dataTransfer.effectAllowed = "move";
  event.dataTransfer.setData("text/plain", bookmarkId);
  dragSource.classList.add("is-dragging");
});

document.body.addEventListener("dragover", (event) => {
  const dropTarget = event.target.closest("[data-drop-category]");
  if (!dropTarget || !state.draggingBookmarkId) return;

  event.preventDefault();
  event.dataTransfer.dropEffect = "move";
  dropTarget.classList.add("drop-target");
});

document.body.addEventListener("dragleave", (event) => {
  const dropTarget = event.target.closest("[data-drop-category]");
  if (!dropTarget) return;
  if (dropTarget.contains(event.relatedTarget)) return;
  dropTarget.classList.remove("drop-target");
});

document.body.addEventListener("drop", async (event) => {
  const dropTarget = event.target.closest("[data-drop-category]");
  if (!dropTarget || !state.draggingBookmarkId) return;

  event.preventDefault();
  document.querySelectorAll(".drop-target").forEach((target) => target.classList.remove("drop-target"));
  const bookmarkId = Number(event.dataTransfer.getData("text/plain")) || state.draggingBookmarkId;
  try {
    await moveBookmarkToCategory(bookmarkId, dropTarget.dataset.dropCategory || "");
  } catch (error) {
    window.alert(`移动分类失败：${error.message}`);
  }
});

document.body.addEventListener("dragend", () => {
  state.draggingBookmarkId = null;
  document.querySelectorAll(".is-dragging, .drop-target").forEach((target) => {
    target.classList.remove("is-dragging", "drop-target");
  });
});

document.body.addEventListener("click", async (event) => {
  const actionButton = event.target.closest("[data-action]");
  if (actionButton?.dataset.action === "rename-category") {
    await renameCategory(actionButton.dataset.path || "");
    return;
  }

  const categoryButton = event.target.closest("[data-category]");
  if (categoryButton) {
    state.category = categoryButton.dataset.category || "";
    state.page = 1;
    document.querySelectorAll("[data-category]").forEach((button) => button.classList.remove("active"));
    categoryButton.classList.add("active");
    loadBookmarks();
    return;
  }

  const tagButton = event.target.closest("[data-tag]");
  if (tagButton) {
    state.tag = tagButton.dataset.tag || "";
    state.page = 1;
    renderTags(await api(`/api/tags?hidden=${state.hidden ? "1" : "0"}`));
    loadBookmarks();
    return;
  }

  if (actionButton) {
    const id = Number(actionButton.dataset.id);
    const action = actionButton.dataset.action;
    const item = state.items.find((entry) => entry.id === id);
    if (action === "detail" && item) {
      showDetail(item);
    } else if ((action === "delete" || action === "restore") && item) {
      await api(`/api/bookmarks/${id}/${action}`, { method: "POST" });
      await refresh({ preserveScroll: true });
    }
  }
});

els.clearFilters.addEventListener("click", () => {
  state.q = "";
  state.category = "";
  state.tag = "";
  state.status = "all";
  state.page = 1;
  els.searchInput.value = "";
  els.statusFilter.value = "all";
  refresh();
});

els.prevPage.addEventListener("click", () => {
  if (state.page > 1) {
    state.page -= 1;
    loadBookmarks();
  }
});

els.nextPage.addEventListener("click", () => {
  const totalPages = Math.max(1, Math.ceil(state.total / state.limit));
  if (state.page < totalPages) {
    state.page += 1;
    loadBookmarks();
  }
});

els.closeDetail.addEventListener("click", () => els.detailDialog.close());

refresh();
