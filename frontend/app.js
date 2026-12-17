/* Xbox 360 Local Store — логика фронтенда (Vanilla JS). */

// ---------------------------------------------------------------------
// Локализация: все строки лежат в locales/<lang>.json
// Как добавить язык: скопируйте locales/en.json под именем locales/<код>.json,
// переведите значения, добавьте код в AVAILABLE_LANGS ниже и в <select>
// языка в index.html (настройки и мастер). Плейсхолдеры вида {name}
// в строках подставляются из кода — не переводите имена в скобках.
// ---------------------------------------------------------------------

const AVAILABLE_LANGS = ["ru", "en", "zh", "uk"];
const DEFAULT_LANG = "ru";
const DATE_LOCALES = { ru: "ru-RU", en: "en-US", zh: "zh-CN", uk: "uk-UA" };
const LOCALES = {}; // lang -> { key: string }

async function loadLocale(lang) {
  if (LOCALES[lang]) return;
  try {
    const resp = await fetch(`locales/${lang}.json`);
    LOCALES[lang] = resp.ok ? await resp.json() : {};
  } catch (_) {
    LOCALES[lang] = {};
  }
}

function normalizeLang(lang) {
  return AVAILABLE_LANGS.includes(lang) ? lang : DEFAULT_LANG;
}

const state = {
  games: [],
  consoleGames: [],
  installTasks: {}, // game_id -> task
  downloadTasks: {}, // папка на консоли -> task
  syncTasks: {}, // папка на консоли -> task (синхронизация артов и DLC)
  detailGameId: null, // открытая страница игры из библиотеки
  detailConsolePath: null, // открытая страница игры с консоли
  lightbox: null, // { urls: string[], index: number }
  views: { library: "grid", console: "list" }, // grid | list
  librarySort: "name", // name | size | date
  libraryQuery: "", // строка поиска по библиотеке
  lang: "ru",
  settings: null, // последние загруженные настройки (брендинг)
  logoV: 1, // версия логотипа для сброса кэша
  bgV: 1, // версия своего фона для сброса кэша
};

function t(key, params = {}) {
  const value = LOCALES[state.lang]?.[key] ?? LOCALES[DEFAULT_LANG]?.[key] ?? key;
  return value.replace(/\{(\w+)\}/g, (_, name) => params[name] ?? `{${name}}`);
}

function applyI18n() {
  document.documentElement.lang = state.lang;
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    el.textContent = t(el.dataset.i18n);
  });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
    el.placeholder = t(el.dataset.i18nPlaceholder);
  });
  document.querySelectorAll("[data-i18n-title]").forEach((el) => {
    el.title = t(el.dataset.i18nTitle);
  });
}

// Брендинг: текст заголовка, логотип и фон из настроек
function applyBranding(settings) {
  if (!settings) return;
  state.settings = settings;
  const title = (settings.app_title_text || "").trim() || t("app_title");
  document.getElementById("brand-title").textContent = title;
  document.title = title;
  let bgUrl = "assets/background.webp";
  if (settings.background === "alt") bgUrl = "assets/background_alt.webp";
  if (settings.background === "custom") bgUrl = `/api/settings/background?v=${state.bgV}`;
  document.body.style.backgroundImage = `url("${bgUrl}")`;
  document.getElementById("brand-logo").src = `/api/settings/logo?v=${state.logoV}`;
}

// Иконки переключателя вида (плитки / список)
const VIEW_ICONS = {
  grid: '<svg viewBox="0 0 20 20" fill="currentColor" width="18" height="18"><rect x="2" y="2" width="7" height="7" rx="1.5"/><rect x="11" y="2" width="7" height="7" rx="1.5"/><rect x="2" y="11" width="7" height="7" rx="1.5"/><rect x="11" y="11" width="7" height="7" rx="1.5"/></svg>',
  list: '<svg viewBox="0 0 20 20" fill="currentColor" width="18" height="18"><rect x="2" y="3" width="16" height="2.4" rx="1.2"/><rect x="2" y="8.8" width="16" height="2.4" rx="1.2"/><rect x="2" y="14.6" width="16" height="2.4" rx="1.2"/></svg>',
};

function statusLabel(status) {
  return t(`status_${status}`);
}

function formatLabel(format) {
  return t(`format_${format}`);
}

// ---------------------------------------------------------------------
// Утилиты
// ---------------------------------------------------------------------

async function api(path, options = {}) {
  const response = await fetch(`/api${path}`, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      detail = (await response.json()).detail || detail;
    } catch (_) { /* ответ не JSON */ }
    throw new Error(detail);
  }
  return response.status === 204 ? null : response.json();
}

function humanSize(bytes) {
  let value = bytes;
  const units = [t("unit_b"), t("unit_kb"), t("unit_mb"), t("unit_gb"), t("unit_tb")];
  for (const unit of units) {
    if (value < 1024 || unit === units[units.length - 1]) return `${value.toFixed(1)} ${unit}`;
    value /= 1024;
  }
  return `${value.toFixed(1)} ${units[units.length - 1]}`;
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text ?? "";
  return div.innerHTML;
}

function formatDate(iso) {
  if (!iso) return null;
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleDateString(DATE_LOCALES[state.lang] || "ru-RU", { day: "numeric", month: "long", year: "numeric" });
}

// ---------------------------------------------------------------------
// Всплывающие уведомления (тосты)
// ---------------------------------------------------------------------

function showToast(text, type = "info", timeout = 6000) {
  const box = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast toast-${type}`;
  const label = document.createElement("span");
  label.className = "toast-text";
  label.textContent = text;
  const close = document.createElement("button");
  close.className = "toast-close";
  close.setAttribute("aria-label", "✕");
  close.textContent = "✕";
  el.append(label, close);
  box.appendChild(el);

  let dismissed = false;
  const timer = setTimeout(dismiss, timeout);
  function dismiss() {
    if (dismissed) return;
    dismissed = true;
    clearTimeout(timer);
    el.classList.add("toast-out");
    setTimeout(() => el.remove(), 250);
  }
  close.addEventListener("click", dismiss);
}

// ---------------------------------------------------------------------
// Вкладки
// ---------------------------------------------------------------------

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    closeGameDetail();
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("tab-active"));
    btn.classList.add("tab-active");

    for (const tab of ["library", "console", "settings"]) {
      document.getElementById(`tab-${tab}`).classList.toggle("hidden", tab !== btn.dataset.tab);
    }
    if (btn.dataset.tab === "console") {
      loadConsoleGames();
      loadConsoleDisk();
    }
    if (btn.dataset.tab === "settings") loadSettings();
  });
});

// ---------------------------------------------------------------------
// Переключатель вида (плитки/список), сохраняется в настройках
// ---------------------------------------------------------------------

function updateViewButtons() {
  const lib = document.getElementById("btn-view-library");
  lib.innerHTML = VIEW_ICONS[state.views.library];
  lib.title = state.views.library === "grid" ? t("view_grid_title") : t("view_list_title");
  const con = document.getElementById("btn-view-console");
  con.innerHTML = VIEW_ICONS[state.views.console];
  con.title = state.views.console === "grid" ? t("view_grid_title") : t("view_list_title");
}

async function toggleView(tab) {
  state.views[tab] = state.views[tab] === "grid" ? "list" : "grid";
  updateViewButtons();
  if (tab === "library") renderGames();
  else renderConsoleGames();
  try {
    await api("/settings", {
      method: "PUT",
      body: JSON.stringify({ [`${tab}_view`]: state.views[tab] }),
    });
  } catch (_) { /* настройка не сохранилась — не критично */ }
}

// ---------------------------------------------------------------------
// Библиотека
// ---------------------------------------------------------------------

async function scanGames() {
  const status = document.getElementById("library-status");
  status.textContent = t("scanning");
  try {
    state.games = await api("/games");
    status.textContent = "";
    renderGames();
  } catch (err) {
    status.textContent = `${t("error_prefix")}: ${err.message}`;
  }
}

function sortedLibraryGames() {
  const query = state.libraryQuery.trim().toLowerCase();
  const games = query
    ? state.games.filter((g) => g.name.toLowerCase().includes(query))
    : [...state.games];
  if (state.librarySort === "size") {
    games.sort((a, b) => b.size - a.size);
  } else if (state.librarySort === "date") {
    games.sort((a, b) => new Date(b.modified || 0) - new Date(a.modified || 0));
  } else {
    games.sort((a, b) => a.name.localeCompare(b.name, state.lang));
  }
  return games;
}

function renderGames() {
  const container = document.getElementById("games-grid");
  container.innerHTML = "";
  const games = sortedLibraryGames();
  document.getElementById("library-count").textContent = state.libraryQuery.trim()
    ? `(${games.length}/${state.games.length})`
    : `(${games.length})`;

  if (!games.length && state.libraryQuery.trim()) {
    container.className = "";
    container.innerHTML = `<div class="text-gray-500 text-sm py-8 text-center">${t("search_empty")}</div>`;
    return;
  }

  if (state.views.library === "list") {
    container.className = "space-y-2";
    for (const game of games) {
      const row = document.createElement("div");
      row.className = "bg-gray-800 border border-gray-700 rounded px-4 py-3 flex items-center gap-4 cursor-pointer transition hover:border-green-500";
      row.innerHTML = `
        <img src="${game.cover_url || "/assets/no_image_front.webp"}" alt="${escapeHtml(game.name)}"
             class="w-10 h-14 object-cover rounded bg-gray-700 shrink-0" loading="lazy"
             onerror="this.src='/assets/no_image_front.webp'" />
        <div class="flex-1 min-w-0">
          <div class="font-medium truncate" title="${escapeHtml(game.name)}">${escapeHtml(game.name)}</div>
          <div class="text-xs text-gray-400">
            ${humanSize(game.size)} · ${formatLabel(game.format)}${game.metadata?.developer ? ` · ${escapeHtml(game.metadata.developer)}` : ""}
          </div>
        </div>
        <div class="task-area w-48 shrink-0" data-game-id="${game.id}"></div>
        <button class="install-btn btn-primary px-3 py-1.5 text-sm shrink-0"
                data-game-id="${game.id}">${t("install")}</button>`;
      row.addEventListener("click", (event) => {
        if (event.target.closest(".install-btn")) return;
        openGameDetail(game.id);
      });
      container.appendChild(row);
    }
  } else {
    container.className = "grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-4";
    for (const game of games) {
      const card = document.createElement("div");
      card.className = "game-card bg-gray-800 rounded-lg overflow-hidden border border-gray-700 flex flex-col cursor-pointer transition hover:border-green-500 hover:shadow-lg hover:shadow-green-900/30";
      card.id = `game-${game.id}`;
      card.innerHTML = `
        <img src="${game.cover_url || "/assets/no_image_front.webp"}" alt="${escapeHtml(game.name)}"
             class="w-full aspect-[575/800] object-cover bg-gray-700" loading="lazy"
             onerror="this.src='/assets/no_image_front.webp'" />
        <div class="p-3 flex flex-col gap-1 flex-1">
          <div class="font-semibold text-sm leading-tight" title="${escapeHtml(game.name)}">${escapeHtml(game.name)}</div>
          <div class="text-xs text-gray-400">${humanSize(game.size)} · ${formatLabel(game.format)}</div>
          ${game.metadata?.developer ? `<div class="text-xs text-gray-500">${escapeHtml(game.metadata.developer)}</div>` : ""}
          <div class="mt-auto pt-2">
            <button class="install-btn btn-primary w-full px-3 py-1.5 text-sm"
                    data-game-id="${game.id}">${t("install")}</button>
            <div class="task-area mt-2" data-game-id="${game.id}"></div>
          </div>
        </div>`;
      card.addEventListener("click", (event) => {
        if (event.target.closest(".install-btn")) return; // клик по кнопке — не открывать страницу
        openGameDetail(game.id);
      });
      container.appendChild(card);
    }
  }

  container.querySelectorAll(".install-btn").forEach((btn) => {
    btn.addEventListener("click", () => installGame(btn.dataset.gameId));
  });
  for (const game of games) {
    const task = state.installTasks[game.id];
    if (task) renderTaskProgress(game.id, task);
  }
}

// ---------------------------------------------------------------------
// Страница игры (общий каркас для библиотеки и консоли)
// ---------------------------------------------------------------------

function metaRow(label, value) {
  if (!value) return "";
  return `
    <div>
      <div class="meta-label">${escapeHtml(label)}</div>
      <div class="meta-value">${escapeHtml(value)}</div>
    </div>`;
}

// Бейджи локализации игры: 💬 текст, 🔊 озвучка; без данных — «?»
function localizationHtml(loc) {
  const badge = (icon, code, label) => code
    ? `<span class="loc-badge" title="${label}: ${escapeHtml(code.toUpperCase())}">${icon} ${escapeHtml(code.toUpperCase())}</span>`
    : `<span class="loc-badge loc-unknown" title="${label}: ?">?</span>`;
  if (!loc || typeof loc !== "object") {
    return `<span class="loc-badge loc-unknown">?</span>`;
  }
  return badge("💬", loc.text, t("loc_text")) + badge("🔊", loc.sound, t("loc_sound"));
}

// Рендерит каркас страницы игры и вешает общие обработчики.
// Кнопки действий передаются в actionsHtml и обрабатываются вызывающим кодом.
function renderDetail({
  backLabel, bgUrl, coverUrl, logoUrl, title,
  metaRows, description, screenshots, similar, actionsHtml, boxartUrl,
  localizationHtml,
}) {
  const detail = document.getElementById("game-detail");
  detail.innerHTML = `
    <!-- Фон: арт игры + затемнение и градиент для читаемости -->
    <img src="${bgUrl}" alt="" class="detail-bg" onerror="this.src='/assets/no_image_front.webp'" />
    <div class="detail-overlay"></div>

    <div class="detail-anim relative min-h-full flex flex-col">
      <button id="detail-back" class="detail-back">${escapeHtml(backLabel)}</button>

      <div class="flex-1 flex flex-col lg:flex-row items-center lg:items-start gap-10 px-6 lg:px-16 pt-6 pb-10 max-w-7xl mx-auto w-full">
        <!-- Обложка и действия -->
        <div class="w-80 shrink-0 flex flex-col gap-4">
          <img src="${coverUrl}" alt="${escapeHtml(title)}"
               class="detail-cover${boxartUrl ? " detail-cover-zoom" : ""}"
               ${boxartUrl ? `title="${t("boxart_preview")}"` : ""}
               onerror="this.src='/assets/no_image_front.webp'" />
          ${actionsHtml}
        </div>

        <!-- Логотип и метаданные -->
        <div class="flex-1 flex flex-col gap-6 min-w-0 pt-2">
          ${logoUrl
            ? `<img src="${logoUrl}" alt="${escapeHtml(title)}" class="detail-logo" />`
            : `<h1 class="detail-title">${escapeHtml(title)}</h1>`}

          <div class="grid grid-cols-2 md:grid-cols-3 gap-x-8 gap-y-5 max-w-2xl">
            ${metaRows.map(([label, value]) => metaRow(label, value)).join("")}
            ${localizationHtml ? `
              <div>
                <div class="meta-label">${t("meta_localization")}</div>
                <div class="loc-badges">${localizationHtml}</div>
              </div>` : ""}
          </div>

          ${description ? `<p class="detail-description">${escapeHtml(description)}</p>` : ""}
        </div>
      </div>

      ${screenshots.length ? `
        <div class="px-6 lg:px-16 pb-6 max-w-7xl mx-auto w-full">
          <div class="meta-label mb-3">${t("screenshots")}</div>
          <div class="screenshots-strip">
            ${screenshots.map((url, i) => `<img src="${url}" alt="${t("screenshot_alt", { i: i + 1 })}" loading="lazy" class="screenshot" data-index="${i}" />`).join("")}
          </div>
        </div>` : ""}

      ${similar.length ? `
        <div class="px-6 lg:px-16 pb-10 max-w-7xl mx-auto w-full">
          <div class="meta-label mb-3">${t("similar")}</div>
          <div class="screenshots-strip similar-strip">
            ${similar.map((g) => `
              <div class="similar-card cursor-pointer group" data-game-id="${g.id}">
                <img src="${g.cover_url || "/assets/no_image_front.webp"}" alt="${escapeHtml(g.name)}"
                     class="w-full aspect-[575/800] object-cover rounded-md bg-gray-700 transition group-hover:ring-2 group-hover:ring-green-500"
                     loading="lazy" onerror="this.src='/assets/no_image_front.webp'" />
                <div class="text-xs text-gray-300 mt-1 leading-tight">${escapeHtml(g.name)}</div>
              </div>`).join("")}
          </div>
        </div>` : ""}
    </div>`;

  detail.classList.remove("hidden");
  document.body.style.overflow = "hidden";

  document.getElementById("detail-back").addEventListener("click", closeGameDetail);
  if (boxartUrl) {
    detail.querySelector(".detail-cover").addEventListener("click", () => {
      openLightbox([boxartUrl], 0);
    });
  }
  detail.querySelectorAll(".screenshot").forEach((img) => {
    img.addEventListener("click", () => openLightbox(screenshots, Number(img.dataset.index)));
  });
  detail.querySelectorAll(".similar-card").forEach((card) => {
    card.addEventListener("click", () => {
      openGameDetail(card.dataset.gameId);
      detail.scrollTop = 0;
    });
  });
  return detail;
}

function openGameDetail(gameId) {
  const game = state.games.find((g) => g.id === gameId);
  if (!game) return;
  state.detailGameId = gameId;
  state.detailConsolePath = null;
  const meta = game.metadata || {};

  const screenshots = (meta.screenshots || []).map(
    (name) => `/api/games/${game.id}/images/${encodeURIComponent(name)}`
  );
  const similar = state.games.filter(
    (g) => g.id !== game.id && meta.genre && g.metadata?.genre === meta.genre
  );

  const detail = renderDetail({
    backLabel: t("back_library"),
    bgUrl: game.bg_url || game.cover_url || "/assets/no_image_front.webp",
    coverUrl: game.cover_url || "/assets/no_image_front.webp",
    logoUrl: game.logo_url,
    title: game.name,
    metaRows: [
      [t("meta_genre"), meta.genre],
      [t("meta_rating"), meta.age_rating],
      [t("meta_release"), formatDate(meta.release_date)],
      [t("meta_developer"), meta.developer],
      [t("meta_players"), meta.players],
    ],
    description: meta.description,
    screenshots,
    similar,
    localizationHtml: localizationHtml(meta.localization),
    boxartUrl: game.cover_url ? `/api/games/${game.id}/boxart` : null,
    actionsHtml: `
      <button class="install-btn btn-primary px-5 py-3.5 rounded-lg font-semibold text-xl"
              data-game-id="${game.id}">${t("install")}</button>
      <div class="task-area" data-game-id="${game.id}"></div>
      <div class="text-sm text-gray-400 text-center">${humanSize(game.size)} · ${formatLabel(game.format)}</div>`,
  });
  detail.querySelector(".install-btn").addEventListener("click", () => installGame(game.id));

  // Если установка уже идёт — показать её прогресс на странице
  const task = state.installTasks[game.id];
  if (task) renderTaskProgress(game.id, task);
}

// Страница игры, установленной на консоли
async function openConsoleDetail(path) {
  const game = state.consoleGames.find((g) => g.path === path);
  if (!game) return;
  state.detailConsolePath = path;
  state.detailGameId = null;

  const detail = document.getElementById("game-detail");
  detail.innerHTML = `<div class="detail-loading">${t("loading")}</div>`;
  detail.classList.remove("hidden");
  document.body.style.overflow = "hidden";

  let d;
  try {
    d = await api(`/console/games/${encodeURIComponent(path)}/details`);
  } catch (err) {
    if (state.detailConsolePath !== path) return; // пользователь уже закрыл
    detail.innerHTML = `
      <div class="detail-anim relative min-h-full flex flex-col items-center justify-center gap-4">
        <div class="text-red-400">${t("error_prefix")}: ${escapeHtml(err.message)}</div>
        <button id="detail-back" class="detail-back" style="margin:0">${t("back_console")}</button>
      </div>`;
    document.getElementById("detail-back").addEventListener("click", closeGameDetail);
    return;
  }
  if (state.detailConsolePath !== path) return;

  const similar = d.genre
    ? state.games.filter((g) => g.metadata?.genre === d.genre)
    : [];

  const root = renderDetail({
    backLabel: t("back_console"),
    bgUrl: d.bg_url || d.cover_url || "/assets/no_image_front.webp",
    coverUrl: d.cover_url || "/assets/no_image_front.webp",
    logoUrl: d.logo_url,
    title: d.name,
    metaRows: [
      [t("meta_genre"), d.genre],
      [t("meta_rating"), d.age_rating],
      [t("meta_release"), formatDate(d.release_date)],
      [t("meta_developer"), d.developer],
      [t("meta_players"), d.players],
    ],
    description: d.description,
    screenshots: d.screenshots || [],
    similar,
    localizationHtml: localizationHtml(d.localization),
    boxartUrl: d.library_game_id ? `/api/games/${d.library_game_id}/boxart` : null,
    actionsHtml: `
      <button class="download-btn bg-blue-600 hover:bg-blue-500 disabled:bg-gray-600 px-5 py-3.5 rounded-lg font-semibold text-xl transition"
              data-path="${escapeHtml(d.path)}" data-name="${escapeHtml(d.name)}" data-label="${t("copy_to_server")}">${t("copy_to_server")}</button>
      <button id="detail-delete" class="bg-red-600 hover:bg-red-500 px-5 py-2.5 rounded-lg font-medium transition">${t("delete_from_console")}</button>
      ${d.library_game_id ? `<button id="detail-sync-assets" class="bg-emerald-700 hover:bg-emerald-600 px-5 py-2.5 rounded-lg font-medium transition">${t("sync_assets")}</button>` : ""}
      <div class="task-area" data-console-path="${escapeHtml(d.path)}"></div>
      <div class="text-sm text-gray-400 text-center">${humanSize(d.size)}</div>`,
  });
  root.querySelector(".download-btn").addEventListener("click", () => downloadGame(d.path, d.name));
  root.querySelector("#detail-delete").addEventListener("click", () => deleteGame(d.path, d.name));
  root.querySelector("#detail-sync-assets")?.addEventListener("click", (event) => syncAssets(d.path, event.currentTarget));

  const task = state.downloadTasks[d.path];
  if (task) renderDownloadProgress(d.path, task);
  const syncTask = state.syncTasks[d.path];
  if (syncTask) renderSyncProgress(d.path, syncTask);
}

function closeGameDetail() {
  state.detailGameId = null;
  state.detailConsolePath = null;
  document.getElementById("game-detail").classList.add("hidden");
  document.body.style.overflow = "";
}

// ---------------------------------------------------------------------
// Лайтбокс скриншотов (карусель)
// ---------------------------------------------------------------------

function openLightbox(urls, index) {
  state.lightbox = { urls, index };
  renderLightbox();
  document.getElementById("lightbox").classList.remove("hidden");
}

function renderLightbox() {
  const { urls, index } = state.lightbox;
  const box = document.getElementById("lightbox");
  const total = urls.length;
  box.innerHTML = `
    <div class="lightbox-backdrop"></div>
    <div class="lightbox-counter">${index + 1} / ${total}</div>
    <button class="lightbox-close" aria-label="✕">✕</button>
    ${total > 1 ? `
      <button class="lightbox-nav lightbox-prev" aria-label="‹">‹</button>
      <button class="lightbox-nav lightbox-next" aria-label="›">›</button>` : ""}
    <img src="${urls[index]}" alt="${t("screenshot_alt", { i: index + 1 })}" class="lightbox-image" />`;

  box.querySelector(".lightbox-backdrop").addEventListener("click", closeLightbox);
  box.querySelector(".lightbox-close").addEventListener("click", closeLightbox);
  box.querySelector(".lightbox-prev")?.addEventListener("click", () => stepLightbox(-1));
  box.querySelector(".lightbox-next")?.addEventListener("click", () => stepLightbox(1));
  box.querySelector(".lightbox-image").addEventListener("click", () => stepLightbox(1));
}

function stepLightbox(delta) {
  const lb = state.lightbox;
  if (!lb) return;
  lb.index = (lb.index + delta + lb.urls.length) % lb.urls.length;
  renderLightbox();
}

function closeLightbox() {
  state.lightbox = null;
  document.getElementById("lightbox").classList.add("hidden");
}

document.addEventListener("keydown", (event) => {
  if (state.lightbox) {
    if (event.key === "Escape") closeLightbox();
    if (event.key === "ArrowLeft") stepLightbox(-1);
    if (event.key === "ArrowRight") stepLightbox(1);
    return;
  }
  if (event.key === "Escape" && (state.detailGameId || state.detailConsolePath)) {
    closeGameDetail();
  }
});

// ---------------------------------------------------------------------
// Установка
// ---------------------------------------------------------------------

async function installGame(gameId) {
  try {
    const task = await api(`/games/${gameId}/install`, { method: "POST" });
    state.installTasks[gameId] = task;
    setButtonBusy(gameId, true);
    renderTaskProgress(gameId, task);
  } catch (err) {
    showToast(t("install_start_failed", { e: err.message }), "error", 8000);
  }
}

function setButtonBusy(gameId, busy) {
  document.querySelectorAll(`.install-btn[data-game-id="${gameId}"]`).forEach((btn) => {
    btn.disabled = busy;
    btn.textContent = busy ? t("installing") : t("install");
  });
}

function renderTaskProgress(gameId, task) {
  document.querySelectorAll(`.task-area[data-game-id="${gameId}"]`).forEach((area) => {
    renderProgress(area, task);
    if (["done", "error"].includes(task.status)) setButtonBusy(gameId, false);
  });
}

function renderProgress(area, task) {
  const isError = task.status === "error";
  const isDone = task.status === "done";
  const label = isError ? `${t("error_prefix")}: ${task.error || ""}` : (task.message || statusLabel(task.status) || task.status);
  area.innerHTML = `
    <div class="text-xs ${isError ? "text-red-400" : isDone ? "text-green-400" : "text-gray-300"} mb-1">${escapeHtml(label)}</div>
    <div class="w-full bg-gray-700 rounded h-2">
      <div class="h-2 rounded ${isError ? "bg-red-500" : isDone ? "bg-green-500" : "bg-blue-500"}"
           style="width:${task.progress}%"></div>
    </div>`;
}

// ---------------------------------------------------------------------
// Консоль
// ---------------------------------------------------------------------

async function loadConsoleGames(refresh = false) {
  const status = document.getElementById("console-status");
  status.textContent = refresh ? t("console_scanning") : t("loading");
  try {
    state.consoleGames = await api("/console/games" + (refresh ? "?refresh=true" : ""));
    status.textContent = "";
    renderConsoleGames();
    // Кэш показан мгновенно — в фоне подтягиваем свежие данные с консоли
    if (!refresh) loadConsoleGames(true);
  } catch (err) {
    status.textContent = `${t("error_prefix")}: ${err.message}`;
  }
}

async function loadConsoleDisk() {
  const el = document.getElementById("console-disk");
  try {
    const d = await api("/console/disk");
    el.textContent = d.free != null ? t("disk_free", { free: humanSize(d.free), total: humanSize(d.total) }) : "";
  } catch (_) {
    el.textContent = "";
  }
}

function renderConsoleGames() {
  const container = document.getElementById("console-list");
  container.innerHTML = "";
  document.getElementById("console-count").textContent = `(${state.consoleGames.length})`;

  if (state.views.console === "grid") {
    container.className = "grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-4";
    for (const game of state.consoleGames) {
      const card = document.createElement("div");
      card.className = "game-card bg-gray-800 rounded-lg overflow-hidden border border-gray-700 flex flex-col cursor-pointer transition hover:border-green-500 hover:shadow-lg hover:shadow-green-900/30";
      card.innerHTML = `
        <img src="/api/console/games/${encodeURIComponent(game.path)}/cover" alt="${escapeHtml(game.name)}"
             class="w-full aspect-[575/800] object-cover bg-gray-700" loading="lazy"
             onerror="this.src='/assets/no_image_front.webp'" />
        <div class="p-3 flex flex-col gap-1 flex-1">
          <div class="font-semibold text-sm leading-tight" title="${escapeHtml(game.name)}">${escapeHtml(game.name)}</div>
          <div class="text-xs text-gray-400">${humanSize(game.size)}</div>
          <div class="mt-auto pt-2 flex gap-2">
            <button class="download-btn flex-1 bg-blue-600 hover:bg-blue-500 disabled:bg-gray-600 px-2 py-1.5 rounded text-xs font-medium"
                    data-path="${escapeHtml(game.path)}" data-name="${escapeHtml(game.name)}" data-label="${t("copy")}">${t("copy")}</button>
            <button class="delete-btn flex-1 bg-red-600 hover:bg-red-500 px-2 py-1.5 rounded text-xs font-medium"
                    data-path="${escapeHtml(game.path)}" data-name="${escapeHtml(game.name)}">${t("delete")}</button>
          </div>
          <div class="task-area mt-2" data-console-path="${escapeHtml(game.path)}"></div>
        </div>`;
      card.addEventListener("click", (event) => {
        if (event.target.closest(".download-btn, .delete-btn")) return;
        openConsoleDetail(game.path);
      });
      container.appendChild(card);
    }
  } else {
    container.className = "space-y-2";
    for (const game of state.consoleGames) {
      const row = document.createElement("div");
      row.className = "bg-gray-800 border border-gray-700 rounded px-4 py-3 flex items-center gap-4 cursor-pointer transition hover:border-green-500";
      row.innerHTML = `
        <div class="flex-1 min-w-0">
          <div class="font-medium truncate">${escapeHtml(game.name)}</div>
          <div class="text-xs text-gray-400">${humanSize(game.size)} · ${escapeHtml(game.path)}</div>
        </div>
        <div class="task-area w-48 shrink-0 text-sm" data-console-path="${escapeHtml(game.path)}"></div>
        <button class="download-btn bg-blue-600 hover:bg-blue-500 disabled:bg-gray-600 px-3 py-1.5 rounded text-sm font-medium shrink-0"
                data-path="${escapeHtml(game.path)}" data-name="${escapeHtml(game.name)}" data-label="${t("copy")}">${t("copy")}</button>
        <button class="delete-btn bg-red-600 hover:bg-red-500 px-3 py-1.5 rounded text-sm font-medium shrink-0"
                data-path="${escapeHtml(game.path)}" data-name="${escapeHtml(game.name)}">${t("delete")}</button>`;
      row.addEventListener("click", (event) => {
        if (event.target.closest(".download-btn, .delete-btn")) return;
        openConsoleDetail(game.path);
      });
      container.appendChild(row);
    }
  }

  container.querySelectorAll(".download-btn").forEach((btn) => {
    btn.addEventListener("click", () => downloadGame(btn.dataset.path, btn.dataset.name));
  });
  container.querySelectorAll(".delete-btn").forEach((btn) => {
    btn.addEventListener("click", () => deleteGame(btn.dataset.path, btn.dataset.name));
  });
  for (const game of state.consoleGames) {
    const task = state.downloadTasks[game.path];
    if (task) renderDownloadProgress(game.path, task);
  }
}

// ---------------------------------------------------------------------
// Копирование с консоли на сервер
// ---------------------------------------------------------------------

async function downloadGame(path, name) {
  try {
    const task = await api(`/console/games/${encodeURIComponent(path)}/download`, { method: "POST" });
    state.downloadTasks[path] = task;
    setDownloadBusy(path, true);
    renderDownloadProgress(path, task);
  } catch (err) {
    showToast(t("copy_start_failed", { e: err.message }), "error", 8000);
  }
}

function setDownloadBusy(path, busy) {
  document.querySelectorAll(`.download-btn[data-path="${path}"]`).forEach((btn) => {
    btn.disabled = busy;
    btn.textContent = busy ? t("copying") : (btn.dataset.label || t("copy"));
  });
}

function renderDownloadProgress(path, task) {
  document.querySelectorAll(`.task-area[data-console-path="${path}"]`).forEach((area) => {
    renderProgress(area, task);
    if (["done", "error"].includes(task.status)) setDownloadBusy(path, false);
  });
}

// ---------------------------------------------------------------------
// Удаление с консоли
// ---------------------------------------------------------------------

async function syncAssets(path, btn) {
  try {
    const task = await api(`/console/games/${encodeURIComponent(path)}/sync-assets`, { method: "POST" });
    state.syncTasks[path] = task;
    renderSyncProgress(path, task);
  } catch (err) {
    showToast(t("sync_assets_failed", { e: err.message }), "error", 10000);
  }
}

function setSyncBusy(path, busy) {
  const detailOpen = state.detailConsolePath === path;
  document.querySelectorAll("#detail-sync-assets").forEach((btn) => {
    if (!detailOpen) return;
    btn.disabled = busy;
    btn.textContent = busy ? t("sync_assets_running") : t("sync_assets");
  });
}

function renderSyncProgress(path, task) {
  setSyncBusy(path, !["done", "error"].includes(task.status));
  document.querySelectorAll(`.task-area[data-console-path="${path}"]`).forEach((area) => {
    renderProgress(area, task);
  });
}

async function deleteGame(path, name) {
  if (!confirm(t("confirm_delete", { name }))) return;
  try {
    const task = await api(`/console/games/${encodeURIComponent(path)}`, { method: "DELETE" });
    pollDeleteTask(task, path);
  } catch (err) {
    showToast(t("delete_failed", { e: err.message }), "error", 8000);
  }
}

function pollDeleteTask(task, path) {
  const timer = setInterval(async () => {
    try {
      const fresh = await api(`/tasks/${task.id}`);
      document.querySelectorAll(`.task-area[data-console-path="${path}"]`).forEach((area) => {
        area.textContent = statusLabel(fresh.status) || fresh.status;
      });
      if (fresh.status === "done") {
        clearInterval(timer);
        document.querySelectorAll(`.task-area[data-console-path="${path}"]`).forEach((area) => {
          area.textContent = t("deleted");
        });
        showToast(t("toast_delete_hint"), "info", 12000);
        if (state.detailConsolePath === path) closeGameDetail();
        loadConsoleDisk();
        setTimeout(loadConsoleGames, 800);
      } else if (fresh.status === "error") {
        clearInterval(timer);
        document.querySelectorAll(`.task-area[data-console-path="${path}"]`).forEach((area) => {
          area.textContent = `${t("error_prefix")}: ${fresh.error || ""}`;
        });
        showToast(t("toast_task_error", { name: fresh.game_name, err: fresh.error || t("error_unknown") }), "error", 8000);
      }
    } catch (_) {
      clearInterval(timer);
    }
  }, 1000);
}

// ---------------------------------------------------------------------
// Опрос фоновых задач (установка и копирование)
// ---------------------------------------------------------------------

async function pollTasks() {
  const activeInstalls = Object.entries(state.installTasks).filter(
    ([, task]) => !["done", "error"].includes(task.status)
  );
  for (const [gameId, task] of activeInstalls) {
    try {
      const fresh = await api(`/tasks/${task.id}`);
      state.installTasks[gameId] = fresh;
      renderTaskProgress(gameId, fresh);
      if (fresh.status === "done") {
        showToast(t("toast_install_done", { name: fresh.game_name }), "success");
        loadConsoleDisk();
      } else if (fresh.status === "error") {
        showToast(t("toast_task_error", { name: fresh.game_name, err: fresh.error || t("error_unknown") }), "error", 8000);
      }
    } catch (_) { /* задача могла быть удалена */ }
  }

  const activeDownloads = Object.entries(state.downloadTasks).filter(
    ([, task]) => !["done", "error"].includes(task.status)
  );
  for (const [path, task] of activeDownloads) {
    try {
      const fresh = await api(`/tasks/${task.id}`);
      state.downloadTasks[path] = fresh;
      renderDownloadProgress(path, fresh);
      if (fresh.status === "done") {
        showToast(t("toast_copy_done", { name: fresh.game_name }), "success");
        scanGames(); // игра появилась в библиотеке
        loadConsoleDisk();
      } else if (fresh.status === "error") {
        showToast(t("toast_task_error", { name: fresh.game_name, err: fresh.error || t("error_unknown") }), "error", 8000);
      }
    } catch (_) { /* задача могла быть удалена */ }
  }

  const activeSyncs = Object.entries(state.syncTasks).filter(
    ([, task]) => !["done", "error"].includes(task.status)
  );
  for (const [path, task] of activeSyncs) {
    try {
      const fresh = await api(`/tasks/${task.id}`);
      state.syncTasks[path] = fresh;
      renderSyncProgress(path, fresh);
      if (fresh.status === "done") {
        showToast(t("sync_assets_done"), "success", 8000);
        const res = fresh.result || {};
        if (res.dlc) showToast(t("sync_assets_dlc", { count: res.dlc }), "success", 8000);
        if (res.import_required) showToast(t("sync_assets_import_hint"), "info", 12000);
      } else if (fresh.status === "error") {
        showToast(t("sync_assets_failed", { e: fresh.error || t("error_unknown") }), "error", 10000);
      }
    } catch (_) { /* задача могла быть удалена */ }
  }
}

// ---------------------------------------------------------------------
// Настройки
// ---------------------------------------------------------------------

async function loadSettings() {
  try {
    const settings = await api("/settings");
    const form = document.getElementById("settings-form");
    for (const [key, value] of Object.entries(settings)) {
      if (form.elements[key]) form.elements[key].value = value ?? "";
    }
    form.elements.ftp_password.value = "";
    form.elements.webui_password.value = "";
  } catch (err) {
    document.getElementById("settings-status").textContent = `${t("error_prefix")}: ${err.message}`;
  }
}

document.getElementById("settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const status = document.getElementById("settings-status");
  const form = event.target;
  const payload = {};
  for (const el of form.elements) {
    if (!el.name || el.value === "") continue;
    payload[el.name] = el.type === "number" ? Number(el.value) : el.value;
  }
  try {
    const saved = await api("/settings", { method: "PUT", body: JSON.stringify(payload) });
    status.textContent = t("saved");
    status.className = "text-sm ml-3 text-green-400";
    applyBranding(saved);
    await applyLanguage(saved.language);
  } catch (err) {
    status.textContent = `${t("error_prefix")}: ${err.message}`;
    status.className = "text-sm ml-3 text-red-400";
  }
});

// Загрузка и сброс пользовательского логотипа
document.getElementById("logo-file").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;
  const body = new FormData();
  body.append("file", file);
  try {
    const resp = await fetch("/api/settings/logo", { method: "POST", body });
    if (!resp.ok) throw new Error((await resp.json()).detail || `HTTP ${resp.status}`);
    state.logoV = Date.now();
    applyBranding(state.settings);
    showToast(t("logo_uploaded"), "success");
  } catch (err) {
    showToast(t("logo_failed", { e: err.message }), "error", 8000);
  }
});

document.getElementById("logo-reset").addEventListener("click", async () => {
  try {
    await fetch("/api/settings/logo", { method: "DELETE" });
    state.logoV = Date.now();
    applyBranding(state.settings);
    showToast(t("logo_reset_done"), "success");
  } catch (err) {
    showToast(t("logo_failed", { e: err.message }), "error", 8000);
  }
});

// Загрузка своего фона: сохраняем файл и переключаем выбор на «Свой»
document.getElementById("bg-file").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;
  const body = new FormData();
  body.append("file", file);
  try {
    const resp = await fetch("/api/settings/background", { method: "POST", body });
    if (!resp.ok) throw new Error((await resp.json()).detail || `HTTP ${resp.status}`);
    const saved = await api("/settings", {
      method: "PUT",
      body: JSON.stringify({ background: "custom" }),
    });
    document.querySelector('#settings-form [name="background"]').value = "custom";
    state.bgV = Date.now();
    applyBranding(saved);
    showToast(t("bg_uploaded"), "success");
  } catch (err) {
    showToast(t("bg_failed", { e: err.message }), "error", 8000);
  }
});

// Применить язык ко всему интерфейсу и перерисовать динамические списки
async function applyLanguage(lang) {
  const next = normalizeLang(lang);
  await loadLocale(next);
  if (next === state.lang) {
    applyI18n();
    applyBranding(state.settings);
    return;
  }
  state.lang = next;
  applyI18n();
  applyBranding(state.settings);
  updateViewButtons();
  renderGames();
  renderConsoleGames();
}

// ---------------------------------------------------------------------
// Мастер первого запуска
// ---------------------------------------------------------------------

function showWizard(settings) {
  const form = document.getElementById("wizard-form");
  for (const [key, value] of Object.entries(settings)) {
    if (form.elements[key]) form.elements[key].value = value ?? "";
  }
  // В мастере пароли вводятся явно — маску подставлять нельзя
  for (const key of ["ftp_password", "webui_password"]) {
    if (form.elements[key].value === "********") form.elements[key].value = "";
  }
  document.getElementById("wizard").classList.remove("hidden");
}

document.getElementById("wizard-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const status = document.getElementById("wizard-status");
  const form = event.target;
  const payload = { setup_completed: true };
  for (const el of form.elements) {
    if (!el.name || el.value === "") continue;
    payload[el.name] = el.type === "number" ? Number(el.value) : el.value;
  }
  try {
    const saved = await api("/settings", { method: "PUT", body: JSON.stringify(payload) });
    document.getElementById("wizard").classList.add("hidden");
    await applyLanguage(saved.language);
    scanGames();
  } catch (err) {
    status.textContent = `${t("error_prefix")}: ${err.message}`;
    status.className = "text-sm text-red-400";
  }
});

// ---------------------------------------------------------------------
// Запуск
// ---------------------------------------------------------------------

document.getElementById("btn-scan").addEventListener("click", scanGames);
document.getElementById("btn-refresh-console").addEventListener("click", () => {
  loadConsoleGames(true);
  loadConsoleDisk();
});
document.getElementById("btn-view-library").addEventListener("click", () => toggleView("library"));
document.getElementById("btn-view-console").addEventListener("click", () => toggleView("console"));
document.getElementById("library-sort").addEventListener("change", (event) => {
  state.librarySort = event.target.value;
  renderGames();
});

document.getElementById("library-search").addEventListener("input", (event) => {
  state.libraryQuery = event.target.value;
  renderGames();
});

async function init() {
  try {
    const settings = await api("/settings");
    state.lang = normalizeLang(settings.language);
    state.views.library = settings.library_view || "grid";
    state.views.console = settings.console_view || "list";
    if (!settings.setup_completed) showWizard(settings);
    await loadLocale(DEFAULT_LANG);
    if (state.lang !== DEFAULT_LANG) await loadLocale(state.lang);
    applyBranding(settings);
  } catch (_) { /* останутся значения по умолчанию */ }
  await loadLocale(DEFAULT_LANG);
  if (state.lang !== DEFAULT_LANG) await loadLocale(state.lang);
  applyI18n();
  updateViewButtons();
  scanGames();
}

init();
setInterval(pollTasks, 1500);
