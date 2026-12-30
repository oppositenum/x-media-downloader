const $ = (id) => document.getElementById(id);

const PAGES = {
  download: { title: "下载", desc: "粘贴链接或关键词，搜索结果在本页完整列出。" },
  jobs: { title: "任务", desc: "下载、上传进度都在这里，不会被其它功能挡住。" },
  watch: { title: "追剧", desc: "启用、暂停、触发时间和每部剧的状态都在这一页。" },
  library: { title: "片库", desc: "本机已下载的视频，点封面播放。" },
  settings: { title: "设置", desc: "保存目录、代理和后台常驻。" },
};

const state = {
  page: "download",
  jobs: [],
  library: [],
  watches: [],
  settings: { out_dir: "", quality: "best", proxy: "system", proxy_label: "", watch_hour: 9, watch_enabled: true, watch_last_date: "", service: {} },
  playing: null,
  hg: { source: "huangguo", query: "", label: "", page: 1, pages: 1, items: [], picked: new Set() },
};

function fmtBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(0)} KB`;
  if (n < 1073741824) return `${(n / 1048576).toFixed(1)} MB`;
  return `${(n / 1073741824).toFixed(2)} GB`;
}

function fmtDur(sec) {
  sec = Math.round(Number(sec) || 0);
  if (sec <= 0) return "";
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  if (h) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function fmtSpeed(n) {
  n = Number(n) || 0;
  if (n <= 0) return "";
  return `${(n / 1048576).toFixed(1)} MB/s`;
}

function preview(text) {
  return (text || "").replace(/\s+/g, " ").trim();
}

async function api(path, body) {
  const res = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.ok === false) throw new Error(data.error || res.statusText);
  return data;
}

function applyState(payload) {
  if (payload.settings) state.settings = payload.settings;
  if (payload.jobs) state.jobs = payload.jobs;
  if (payload.library) state.library = payload.library;
  if (payload.watches) state.watches = payload.watches;
  render();
}

function setHint(text, ok) {
  const nodes = [$("pageHint"), $("composerHint")].filter(Boolean);
  for (const el of nodes) {
    el.textContent = text || "";
    el.classList.toggle("ok", Boolean(ok) && Boolean(text));
  }
}

function showPage(name) {
  const page = PAGES[name] ? name : "download";
  state.page = page;
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.page === page);
  });
  document.querySelectorAll(".page").forEach((el) => {
    const on = el.dataset.page === page;
    el.classList.toggle("is-active", on);
    el.hidden = !on;
  });
  if ($("pageTitle")) $("pageTitle").textContent = PAGES[page].title;
  if ($("pageDesc")) $("pageDesc").textContent = PAGES[page].desc;
  try {
    history.replaceState(null, "", `#${page}`);
  } catch {
    /* ignore */
  }
}

function renderNav() {
  const running = jobCounts().running;
  const watching = state.watches.filter((item) => item.enabled).length;
  const lib = state.library.length;
  const setBadge = (id, n) => {
    const el = $(id);
    if (!el) return;
    el.hidden = !n;
    el.textContent = String(n);
  };
  setBadge("navJobs", running);
  setBadge("navWatch", watching);
  setBadge("navLibrary", lib);
  if ($("sidebarProxy")) {
    $("sidebarProxy").textContent = `代理：${state.settings.proxy_label || state.settings.proxy || "系统环境"}`;
  }
  if ($("settingsService")) {
    const svc = state.settings.service || {};
    if (svc.running) $("settingsService").textContent = "后台已在跑，关页面也会追。到「追剧」页可以停用。";
    else if (svc.installed) $("settingsService").textContent = "后台已安装，开机自启。到「追剧」页可以停用。";
    else $("settingsService").textContent = "后台未启用。到「追剧」页点「启用后台」。";
  }
}

function upsertJob(job) {
  const i = state.jobs.findIndex((j) => j.id === job.id);
  if (i >= 0) state.jobs[i] = job;
  else state.jobs.unshift(job);
  renderJobs();
  renderNav();
}

function render() {
  $("outDir").textContent = state.settings.out_dir || "—";
  $("outDir").title = state.settings.out_dir || "";
  if (state.settings.quality) $("quality").value = state.settings.quality;
  if (document.activeElement !== $("proxy")) {
    $("proxy").value = state.settings.proxy || "system";
  }
  if (!$("proxyStatus").dataset.locked) {
    $("proxyStatus").textContent = `当前：${state.settings.proxy_label || "系统环境"}`;
    $("proxyStatus").classList.remove("ok", "bad");
  }
  if ($("watchHour") && document.activeElement !== $("watchHour") && Number.isFinite(Number(state.settings.watch_hour))) {
    $("watchHour").value = String(state.settings.watch_hour);
  }
  if ($("watchEnabled") && document.activeElement !== $("watchEnabled")) {
    $("watchEnabled").checked = state.settings.watch_enabled !== false;
  }
  renderNav();
  renderJobs();
  renderWatches();
  renderLibrary();
}

function jobCounts() {
  const counts = { total: 0, done: 0, skipped: 0, running: 0, error: 0, cancelled: 0 };
  for (const job of state.jobs) {
    counts.total += 1;
    const status = job.status || "";
    if (status === "done" || status === "skipped") counts.done += 1;
    else if (status === "error") counts.error += 1;
    else if (status === "cancelled") counts.cancelled += 1;
    else counts.running += 1;
    if (status === "skipped") counts.skipped += 1;
  }
  return counts;
}

function renderJobSummary() {
  const box = $("jobSummary");
  const bar = $("jobSummaryBar");
  if (!box) return;
  const c = jobCounts();
  box.hidden = c.total === 0;
  const doneLabel = c.skipped ? `已完成 ${c.done}（跳过 ${c.skipped}）` : `已完成 ${c.done}`;
  const set = (key, text) => {
    const el = box.querySelector(`[data-k="${key}"]`);
    if (el) el.textContent = text;
  };
  set("total", `共 ${c.total}`);
  set("done", doneLabel);
  set("running", `进行中 ${c.running}`);
  set("error", `失败 ${c.error}`);
  set("cancelled", `已取消 ${c.cancelled}`);
  const finished = c.done + c.error + c.cancelled;
  if (bar) bar.style.width = `${c.total ? Math.round((finished * 100) / c.total) : 0}%`;
}

function renderJobs() {
  renderJobSummary();
  const box = $("jobs");
  const empty = $("jobsEmpty");
  box.innerHTML = "";
  empty.hidden = state.jobs.length > 0;
  for (const job of state.jobs) {
    const el = document.createElement("article");
    el.className = "job";
    const title = job.author ? `@${job.author}` : job.source;
    const sub = preview(job.text) || job.filename || job.source;
    const canCancel = ["queued", "resolving", "downloading"].includes(job.status);
    const baiduNote = job.baidu ? `<span class="job-baidu">网盘：${escapeHtml(job.baidu_dest || "/AI 漫剧/" + (job.subdir || ""))}</span>` : "";
    const canRetry = job.status === "error";
    const isImage = /\.(jpe?g|png|webp|gif)$/i.test(job.filename || "");
    const canPlay = ["done", "skipped"].includes(job.status) && job.filename && !isImage;
    const canOpen = ["done", "skipped"].includes(job.status) && job.filename;
    el.innerHTML = `
      <div class="job-top">
        <div>
          <div class="job-title">${escapeHtml(title)}</div>
          <div class="job-sub">${escapeHtml(sub)}</div>
        </div>
        <span class="badge ${job.status}">${escapeHtml(job.stage || job.status)}</span>
      </div>
      <div class="bar"><span style="width:${job.percent || 0}%"></span></div>
      <div class="job-foot">
        <span>${jobFoot(job)}${baiduNote ? "  ·  " + baiduNote : ""}</span>
        <div class="job-actions">
          ${canPlay ? `<button class="ghost" data-play="${escapeAttr(job.filename)}">播放</button>` : ""}
          ${canOpen && isImage ? `<button class="ghost" data-open="${escapeAttr(job.filename)}">访达</button>` : ""}
          ${canRetry ? `<button class="ghost" data-retry="${job.id}">重试</button>` : ""}
          ${canCancel ? `<button class="ghost" data-cancel="${job.id}">取消</button>` : ""}
        </div>
      </div>
    `;
    box.appendChild(el);
  }
}

function fmtCheckTime(ts) {
  const n = Number(ts) || 0;
  if (!n) return "尚未检测";
  const d = new Date(n * 1000);
  const pad = (x) => String(x).padStart(2, "0");
  return `${d.getMonth() + 1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function watchStatus(item) {
  if (item.error) return item.error;
  if (item.cloud_status === "complete" || (item.complete && !item.enabled)) {
    return item.badge ? `${item.badge}，网盘已标记全集` : "网盘已标记全集，下次跳过";
  }
  if (item.complete) return item.badge || "已完结";
  const listed = item.listed || 0;
  const cloud = item.cloud || 0;
  const local = item.local || 0;
  const total = item.total || listed;
  const badge = item.badge || (listed ? `更新至${listed}集` : "连载中");
  const extra = listed && total && listed !== total ? `（已出 ${listed}）` : "";
  const kept = item.baidu ? `网盘 ${cloud}` : `本地 ${local}`;
  return `${badge} · ${kept}/${total || "?"}${extra}`;
}

function renderWatches() {
  const box = $("watches");
  const empty = $("watchesEmpty");
  const meta = $("watchMeta");
  if (!box) return;
  const hour = Number(state.settings.watch_hour);
  const hourLabel = Number.isFinite(hour) ? `${String(hour).padStart(2, "0")}:00` : "09:00";
  const on = state.settings.watch_enabled !== false;
  const last = state.settings.watch_last_date ? `上次定时 ${state.settings.watch_last_date}` : "今天还没跑过定时";
  const svc = state.settings.service || {};
  if (meta) {
    const run = on ? `每天 ${hourLabel} 只扫网盘「更新中」和新目录` : "定时已暂停，不会自动检测";
    meta.textContent = `${run}。全集写进 /AI 漫剧/追剧汇总.json，下次跳过。${last}。`;
  }
  const svcEl = $("watchService");
  const installBtn = $("watchInstall");
  const uninstallBtn = $("watchUninstall");
  if (svcEl) {
    svcEl.classList.toggle("ok", Boolean(svc.running || svc.installed));
    if (svc.running) svcEl.textContent = "后台已在跑，关页面也会追";
    else if (svc.deferred) svcEl.textContent = "后台已登记，关掉这个窗口后系统会接管";
    else if (svc.installed) svcEl.textContent = "后台已安装，开机自启";
    else svcEl.textContent = "后台未启用，关这个进程定时会停";
  }
  if (installBtn) installBtn.hidden = Boolean(svc.installed);
  if (uninstallBtn) uninstallBtn.hidden = !svc.installed;
  box.innerHTML = "";
  empty.hidden = state.watches.length > 0;
  for (const item of state.watches) {
    const el = document.createElement("article");
    el.className = `watch-card${item.enabled ? "" : " off"}`;
    const cover = item.cover
      ? item.cover
      : item.thumbnail
        ? `/api/huangguo-cover?url=${encodeURIComponent(item.thumbnail)}`
        : "";
    el.innerHTML = `
      ${cover ? `<img alt="" src="${escapeAttr(cover)}" />` : `<div class="watch-ph"></div>`}
      <div class="watch-body">
        <strong>${escapeHtml(item.title || item.video_id)}</strong>
        <p>${escapeHtml(watchStatus(item))}</p>
        <p class="watch-sub">${item.last_new ? `上次补 ${item.last_new} 集 · ` : ""}${fmtCheckTime(item.last_check)}</p>
      </div>
      <div class="watch-actions">
        <button class="text-btn" data-watch-check="${escapeAttr(item.url)}">检测</button>
        <button class="text-btn" data-watch-toggle="${escapeAttr(item.url)}">${item.enabled ? "暂停" : "恢复"}</button>
        <button class="text-btn" data-watch-del="${escapeAttr(item.url)}">移除</button>
      </div>
    `;
    box.appendChild(el);
  }
}

function jobFoot(job) {
  if (job.error) return job.error;
  const bits = [];
  if (job.total) bits.push(`${fmtBytes(job.downloaded)} / ${fmtBytes(job.total)}`);
  else if (job.downloaded) bits.push(fmtBytes(job.downloaded));
  if (job.speed) bits.push(fmtSpeed(job.speed));
  if (job.eta && job.status === "downloading") bits.push(`剩余 ${fmtDur(job.eta)}`);
  if (job.quality) bits.push(job.quality);
  return bits.join("  ·  ") || "等待解析";
}

function renderLibrary() {
  const q = ($("search").value || "").trim().toLowerCase();
  const items = state.library.filter((item) => {
    if (!q) return true;
    const hay = `${item.author} ${item.text} ${item.tweet_id} ${item.filename}`.toLowerCase();
    return hay.includes(q);
  });
  const box = $("library");
  const empty = $("libEmpty");
  box.innerHTML = "";
  empty.hidden = items.length > 0;
  empty.textContent = state.library.length
    ? "没有匹配的视频。"
    : "这里会列出下过的视频，点封面就能播放。";
  for (const item of items) {
    const el = document.createElement("article");
    el.className = "card";
    const isImage = /\.(jpe?g|png|webp|gif)$/i.test(item.filename || "");
    const thumb = item.thumb
      ? `<img alt="" src="${escapeAttr(item.thumb)}" />`
      : isImage
        ? `<img alt="" src="${escapeAttr(`/media/${item.filename.split("/").map(encodeURIComponent).join("/")}`)}" />`
        : "";
    el.innerHTML = `
      <div class="thumb" ${isImage ? `data-open="${escapeAttr(item.filename)}"` : `data-play="${escapeAttr(item.filename)}"`}>
        ${thumb}
        ${isImage ? "" : `<span class="play-dot"></span>`}
        <span class="chip">${escapeHtml(isImage ? "图片" : fmtDur(item.duration) || item.quality || "视频")}</span>
      </div>
      <div class="card-body">
        <strong>@${escapeHtml(item.author || "unknown")}</strong>
        <p>${escapeHtml(preview(item.text) || item.filename)}</p>
      </div>
      <div class="card-foot">
        ${isImage ? "" : `<button class="ghost" data-play="${escapeAttr(item.filename)}">播放</button>`}
        <button class="ghost" data-open="${escapeAttr(item.filename)}">访达</button>
        <button class="ghost" data-del="${escapeAttr(item.filename)}">删除</button>
      </div>
    `;
    box.appendChild(el);
  }
}

function escapeHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function escapeAttr(s) {
  return escapeHtml(s).replace(/'/g, "&#39;");
}

function findLibrary(filename) {
  return state.library.find((x) => x.filename === filename) || state.jobs.find((x) => x.filename === filename);
}

function openPlayer(filename) {
  const item = findLibrary(filename) || { filename };
  state.playing = item;
  const player = $("player");
  const video = $("video");
  $("playerTitle").textContent = item.author ? `@${item.author}` : filename;
  $("playerSub").textContent = [fmtDur(item.duration), item.quality, fmtBytes(item.size), preview(item.text)]
    .filter(Boolean)
    .join("  ·  ");
  video.src = `/media/${filename.split("/").map(encodeURIComponent).join("/")}`;
  player.hidden = false;
  player.classList.remove("hidden");
  video.play().catch(() => {});
}

function closePlayer() {
  const player = $("player");
  const video = $("video");
  video.pause();
  video.removeAttribute("src");
  video.load();
  player.hidden = true;
  player.classList.add("hidden");
  state.playing = null;
}

function seekVideo(direction) {
  const video = $("video");
  if ($("player").hidden || !Number.isFinite(video.duration)) return;
  const seconds = Number($("seekSeconds").value);
  video.currentTime = Math.max(0, Math.min(video.duration, video.currentTime + direction * seconds));
}

function connectEvents() {
  const es = new EventSource("/api/events");
  es.onmessage = (ev) => {
    let msg;
    try {
      msg = JSON.parse(ev.data);
    } catch {
      return;
    }
    if (msg.type === "hello" && msg.state) applyState(msg.state);
    if (msg.type === "job" && msg.job) upsertJob(msg.job);
    if (msg.type === "watches") {
      if (msg.watches) state.watches = msg.watches;
      if (msg.settings) state.settings = msg.settings;
      renderWatches();
      renderNav();
      if ($("watchHour") && document.activeElement !== $("watchHour") && Number.isFinite(Number(state.settings.watch_hour))) {
        $("watchHour").value = String(state.settings.watch_hour);
      }
      if ($("watchEnabled") && document.activeElement !== $("watchEnabled")) {
        $("watchEnabled").checked = state.settings.watch_enabled !== false;
      }
    }
    if (msg.type === "library" || msg.type === "jobs-cleared") {
      api("/api/state").then(applyState).catch(() => {});
    }
  };
}

function keywordSearchQuery(text) {
  const raw = (text || "").trim();
  if (!raw || raw.includes("\n")) return null;
  if (/huangguoai\.com\/search\/(?:video|post)\//i.test(raw)) return { source: "huangguo", query: raw };
  // Channel / category / rank pages: /original/manju/, /ai-duanju/random/, /ranks/hot/ ...
  if (/^(?:https?:\/\/)?(?:[\w-]+\.)*huangguoai\.com\/(?!video\/|search\/)[\w-]+/i.test(raw)) {
    return { source: "huangguo", query: raw };
  }
  if (/eve568\.com\/v\/(?:[\w-]+\/)?search/i.test(raw)) return { source: "eve568", query: raw };
  if (/^https?:\/\//i.test(raw)) return null;
  if (/^\d{6,}$/.test(raw)) return null;
  const source = ($("searchSource") && $("searchSource").value) || "huangguo";
  return { source, query: raw };
}

function watchOnDownload() {
  return Boolean($("watchOnDownload") && $("watchOnDownload").checked);
}

function syncWatchOnDownloadRow() {
  const row = $("watchRow");
  const box = $("watchOnDownload");
  if (!row || !box) return;
  const huangguo = (($("searchSource") && $("searchSource").value) || state.hg.source) === "huangguo";
  row.hidden = !huangguo;
  if (box.dataset.ready) return;
  box.checked = localStorage.getItem("xdl-watch-on-download") !== "0";
  box.dataset.ready = "1";
}

function renderHgSearchMeta() {
  const hg = state.hg;
  const pageCount = hg.items.filter((item) => hg.picked.has(item.url)).length;
  $("hgSearchMeta").textContent = hg.items.length ? `本页 ${hg.items.length} 部，已选 ${hg.picked.size}` : "没有结果";
  $("hgPage").textContent = `${hg.page} / ${hg.pages}`;
  $("hgPrev").disabled = hg.page <= 1;
  $("hgNext").disabled = hg.page >= hg.pages;
  $("hgDownload").disabled = hg.picked.size === 0;
  const action = hg.source === "huangguo" ? "下载所选全集" : "下载所选";
  $("hgDownload").textContent = hg.picked.size ? `${action}（${hg.picked.size}）` : action;
  const selectBtn = $("hgSelectPage");
  if (selectBtn && hg.items.length) {
    selectBtn.textContent = pageCount === hg.items.length ? "取消本页" : "全选本页";
  }
}

function renderHgSearch() {
  const box = $("hgSearch");
  const list = $("hgResults");
  const hg = state.hg;
  syncWatchOnDownloadRow();
  if (!hg.items.length && !hg.query) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const label = hg.source === "eve568" ? "eve568" : "黄果";
  const shown = hg.label || hg.query;
  $("hgSearchTitle").textContent = shown ? `${label}「${shown}」` : `${label}搜索`;
  $("hgSearchTitle").title = hg.query || "";
  renderHgSearchMeta();
  const scrollTop = list.scrollTop;
  list.innerHTML = "";
  for (const item of hg.items) {
    const el = document.createElement("div");
    el.className = `hg-card${hg.picked.has(item.url) ? " picked" : ""}`;
    el.dataset.hgCard = item.url;
    const cover = !item.cover
      ? ""
      : hg.source === "huangguo"
        ? `/api/huangguo-cover?url=${encodeURIComponent(item.cover)}`
        : item.cover;
    el.innerHTML = `
      ${cover ? `<img alt="" src="${escapeAttr(cover)}" />` : `<img alt="" />`}
      ${item.episode ? `<span class="hg-ep">${escapeHtml(item.episode)}</span>` : ""}
      <input type="checkbox" data-hg-url="${escapeAttr(item.url)}" ${hg.picked.has(item.url) ? "checked" : ""} />
      <div class="hg-title">${escapeHtml(item.title || item.id)}</div>
    `;
    list.appendChild(el);
  }
  list.scrollTop = scrollTop;
}

function setHgPicked(url, on) {
  if (on) state.hg.picked.add(url);
  else state.hg.picked.delete(url);
  const cards = document.querySelectorAll(".hg-card[data-hg-card]");
  for (const card of cards) {
    if (card.dataset.hgCard !== url) continue;
    card.classList.toggle("picked", on);
    const box = card.querySelector("[data-hg-url]");
    if (box) box.checked = on;
    break;
  }
  renderHgSearchMeta();
}

async function runHgSearch(query, page, source) {
  const channel = source || state.hg.source || "huangguo";
  setHint(channel === "eve568" ? "正在搜索 eve568…" : "正在搜索黄果短剧…");
  state.hg.source = channel;
  if (query !== state.hg.query) state.hg.label = "";
  state.hg.query = query;
  state.hg.page = page || 1;
  $("hgSearch").hidden = false;
  const endpoint = channel === "eve568" ? "/api/eve568-search" : "/api/huangguo-search";
  try {
    const data = await api(
      `${endpoint}?q=${encodeURIComponent(query)}&page=${state.hg.page}`
    );
    state.hg.source = channel;
    // Listing pages return the real paging base in data.query (e.g. /ai-duanju/ pages via /ai-duanju/hot/N/).
    state.hg.query = data.query || data.keyword || query;
    state.hg.label = data.query ? data.keyword || "" : "";
    state.hg.page = data.page || 1;
    state.hg.pages = data.pages || 1;
    state.hg.items = data.items || [];
    setHint(`找到结果，勾选后再下载。共 ${state.hg.pages} 页。`, true);
    renderHgSearch();
  } catch (err) {
    setHint(err.message);
    state.hg.items = [];
    renderHgSearch();
  }
}

$("download").addEventListener("click", async () => {
  const text = $("urls").value.trim();
  setHint("");
  if (!text) {
    setHint("先贴一条链接，或直接贴名字做搜索。黄果关键词会先列出封面再选。");
    return;
  }
  const picked = keywordSearchQuery(text);
  if (picked) {
    state.hg.picked = new Set();
    state.hg.source = picked.source;
    showPage("download");
    await runHgSearch(picked.query, 1, picked.source);
    return;
  }
  const watch = watchOnDownload();
  const choice = await askBaiduUpload({ count: 1, kind: pasteDownloadKind(text) });
  if (choice === "cancel") return;
  const baidu = choice === "upload";
  $("download").disabled = true;
  try {
    await api("/api/download", {
      text,
      quality: $("quality").value,
      watch,
      baidu: baidu || (watch && pasteDownloadKind(text) === "huangguo"),
    });
    $("urls").value = "";
    let note = "已加入下载队列";
    if (baidu || watch) note += "，下完上传网盘";
    setHint(`${note}。`, true);
    showPage("jobs");
  } catch (err) {
    setHint(err.message);
  } finally {
    $("download").disabled = false;
  }
});

$("hgResults").addEventListener("click", (ev) => {
  if (ev.target.closest("input")) return;
  const card = ev.target.closest(".hg-card");
  if (!card) return;
  const box = card.querySelector("[data-hg-url]");
  if (!box) return;
  setHgPicked(box.dataset.hgUrl, !box.checked);
});

$("hgResults").addEventListener("change", (ev) => {
  const box = ev.target.closest("[data-hg-url]");
  if (!box) return;
  setHgPicked(box.dataset.hgUrl, box.checked);
});

$("hgSelectPage").addEventListener("click", () => {
  const allPicked = state.hg.items.length && state.hg.items.every((item) => state.hg.picked.has(item.url));
  for (const item of state.hg.items) setHgPicked(item.url, !allPicked);
});

$("hgClearPick").addEventListener("click", () => {
  for (const url of [...state.hg.picked]) setHgPicked(url, false);
});

$("hgPrev").addEventListener("click", () => {
  if (state.hg.page > 1) runHgSearch(state.hg.query, state.hg.page - 1, state.hg.source);
});

$("hgNext").addEventListener("click", () => {
  if (state.hg.page < state.hg.pages) runHgSearch(state.hg.query, state.hg.page + 1, state.hg.source);
});

function pasteDownloadKind(text) {
  const raw = text || "";
  if (/huangguoai\.com\/video\//i.test(raw)) return "huangguo";
  if (/eve568\.com\//i.test(raw)) return "eve568";
  if (/\/author\/\d+\//i.test(raw)) return "haijiao-author";
  return "other";
}

function askBaiduUpload(opts) {
  const options = typeof opts === "number" ? { count: opts, kind: "huangguo" } : opts || {};
  const count = Number(options.count) || 1;
  const kind = options.kind || "other";
  const dialog = $("baiduDialog");
  const countEl = $("baiduDialogCount");
  const detailEl = $("baiduDialogDetail");
  if (kind === "huangguo") {
    countEl.textContent = `已选 ${count} 部，每部下载全集。`;
    if (detailEl) {
      detailEl.textContent =
        "每集下载完成后自动上传到 /AI 漫剧/剧名/，网盘里已有且大小一致的会跳过。追剧任务传完会删掉本机这一集。";
    }
  } else {
    countEl.textContent =
      kind === "haijiao-author"
        ? "海角作者页会从最后一页往前抓，按发布时间排队。"
        : count > 1
          ? `即将下载 ${count} 条。`
          : "即将开始下载。";
    if (detailEl) {
      detailEl.textContent =
        kind === "haijiao-author"
          ? "先下最旧的一页，再往新的翻。下载完成后可上传到百度网盘（按作者分目录）。网盘里已有且大小一致的会跳过。本机文件会留在片库。"
          : "下载完成后可上传到百度网盘（推文按作者分目录）。网盘里已有且大小一致的会跳过。本机文件会留在片库。";
    }
  }
  const account = $("baiduDialogAccount");
  const uploadBtn = $("baiduDialogUpload");
  account.textContent = "正在检查网盘账号…";
  account.className = "";
  uploadBtn.disabled = true;
  api("/api/baidu-status")
    .then((s) => {
      if (s.available) {
        account.textContent = `当前账号：${s.user}`;
        account.className = "ok";
        uploadBtn.disabled = false;
      } else {
        account.textContent = `无法上传：${s.error || "网盘不可用"}`;
        account.className = "bad";
      }
    })
    .catch((err) => {
      account.textContent = `无法上传：${err.message}`;
      account.className = "bad";
    });
  return new Promise((resolve) => {
    const onClick = (ev) => {
      const btn = ev.target.closest("[data-choice]");
      if (!btn || btn.disabled) return;
      dialog.close(btn.dataset.choice);
    };
    const onClose = () => {
      dialog.removeEventListener("click", onClick);
      resolve(dialog.returnValue || "cancel");
    };
    dialog.returnValue = "";
    dialog.addEventListener("click", onClick);
    dialog.addEventListener("close", onClose, { once: true });
    dialog.showModal();
  });
}

$("hgDownload").addEventListener("click", async () => {
  const urls = [...state.hg.picked];
  if (!urls.length) return;
  const choice = await askBaiduUpload({
    count: urls.length,
    kind: state.hg.source === "huangguo" ? "huangguo" : state.hg.source || "other",
  });
  if (choice === "cancel") return;
  const baidu = choice === "upload";
  const watchAll = watchOnDownload() && state.hg.source === "huangguo";
  $("hgDownload").disabled = true;
  setHint("");
  try {
    await api("/api/download", {
      text: urls.join("\n"),
      quality: $("quality").value,
      baidu: baidu || watchAll,
      watch: watchAll,
    });
    let note = state.hg.source === "huangguo" ? "每部下载全集" : "按所选条目下载";
    if (baidu) note += state.hg.source === "huangguo" ? "，下载完上传网盘并删本地" : "，下载完上传网盘";
    if (watchAll) note += `，${urls.length} 部加入每日追剧（对照网盘补缺）`;
    setHint(`已加入 ${urls.length} 部，${note}。`, true);
    state.hg.picked = new Set();
    renderHgSearch();
    showPage("jobs");
  } catch (err) {
    setHint(err.message);
    $("hgDownload").disabled = false;
  }
});

$("urls").addEventListener("keydown", (ev) => {
  if ((ev.metaKey || ev.ctrlKey) && ev.key === "Enter") $("download").click();
});

$("quality").addEventListener("change", () => {
  api("/api/settings", { quality: $("quality").value }).catch(() => {});
});

if ($("watchOnDownload")) {
  $("watchOnDownload").addEventListener("change", () => {
    localStorage.setItem("xdl-watch-on-download", watchOnDownload() ? "1" : "0");
  });
}
if ($("searchSource")) {
  $("searchSource").addEventListener("change", syncWatchOnDownloadRow);
}

async function saveProxy() {
  setHint("");
  $("proxyStatus").dataset.locked = "";
  try {
    const data = await api("/api/settings", { proxy: $("proxy").value.trim() || "system" });
    if (data.settings) state.settings = data.settings;
    $("proxy").value = state.settings.proxy || "system";
    $("proxyStatus").textContent = `当前：${state.settings.proxy_label || "系统环境"}`;
    $("proxyStatus").classList.remove("ok", "bad");
    renderNav();
  } catch (err) {
    setHint(err.message);
  }
}

$("proxyApply").addEventListener("click", saveProxy);
$("proxy").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter") {
    ev.preventDefault();
    saveProxy();
  }
});
$("proxyTest").addEventListener("click", async () => {
  setHint("");
  $("proxyTest").disabled = true;
  $("proxyStatus").textContent = "正在测试代理…";
  $("proxyStatus").classList.remove("ok", "bad");
  $("proxyStatus").dataset.locked = "1";
  try {
    const data = await api("/api/proxy-test", { proxy: $("proxy").value.trim() || "system" });
    if (data.settings) state.settings = data.settings;
    $("proxy").value = state.settings.proxy || "system";
    const test = data.test || {};
    if (test.ok) {
      const ip = test.ip ? ` · IP ${test.ip}` : "";
      $("proxyStatus").textContent = `连通 ${test.via}${ip} · ${test.elapsed}s`;
      $("proxyStatus").classList.add("ok");
    } else {
      $("proxyStatus").textContent = `失败 ${test.via || ""}：${test.error || "无法连接"}`;
      $("proxyStatus").classList.add("bad");
    }
  } catch (err) {
    $("proxyStatus").textContent = err.message;
    $("proxyStatus").classList.add("bad");
  } finally {
    $("proxyTest").disabled = false;
    setTimeout(() => {
      $("proxyStatus").dataset.locked = "";
    }, 8000);
  }
});

$("search").addEventListener("input", renderLibrary);
$("retryFailed").addEventListener("click", async () => {
  setHint("");
  try {
    const data = await api("/api/retry-failed", {});
    const n = data.count || (data.jobs || []).length;
    setHint(n ? `已重新入队 ${n} 条失败任务` : "没有失败任务", Boolean(n));
  } catch (err) {
    setHint(err.message);
  }
});
$("clearDone").addEventListener("click", () => api("/api/clear-done").catch(() => {}));

(function fillWatchHour() {
  const sel = $("watchHour");
  if (!sel || sel.options.length) return;
  for (let h = 0; h < 24; h += 1) {
    const opt = document.createElement("option");
    opt.value = String(h);
    opt.textContent = `${String(h).padStart(2, "0")}:00`;
    sel.appendChild(opt);
  }
  sel.value = "9";
})();

$("watchHour").addEventListener("change", () => {
  api("/api/settings", { watch_hour: Number($("watchHour").value) }).then((data) => {
    if (data.settings) state.settings = data.settings;
    renderWatches();
  }).catch((err) => {
    setHint(err.message);
  });
});

$("watchEnabled").addEventListener("change", () => {
  api("/api/settings", { watch_enabled: $("watchEnabled").checked }).then((data) => {
    if (data.settings) state.settings = data.settings;
    renderWatches();
  }).catch((err) => {
    setHint(err.message);
    $("watchEnabled").checked = state.settings.watch_enabled !== false;
  });
});

function applyServiceResult(data) {
  if (data.settings) state.settings = data.settings;
  if (data.service) state.settings.service = data.service;
  renderWatches();
}

$("watchInstall").addEventListener("click", async () => {
  setHint("");
  $("watchInstall").disabled = true;
  try {
    const port = Number(window.location.port) || 50000;
    const data = await api("/api/watch", { action: "install-service", port });
    applyServiceResult(data);
    setHint(
      data.service && data.service.deferred
        ? "后台已登记。关掉这个窗口后系统会接管，之后不用一直开着。"
        : "后台已启用，关页面、关机再开也会继续追剧。",
      true
    );
  } catch (err) {
    setHint(err.message);
  } finally {
    $("watchInstall").disabled = false;
  }
});

$("watchUninstall").addEventListener("click", async () => {
  setHint("");
  try {
    const data = await api("/api/watch", { action: "uninstall-service" });
    applyServiceResult(data);
    setHint("后台已停用。这个窗口关掉后定时不会再跑。");
  } catch (err) {
    setHint(err.message);
  }
});

$("watchCheck").addEventListener("click", async () => {
  $("watchCheck").disabled = true;
  setHint("正在扫网盘更新中的剧，目录大时会等一会儿…");
  try {
    const data = await api("/api/watch", { action: "check" });
    if (data.watches) state.watches = data.watches;
    if (data.settings) state.settings = data.settings;
    renderWatches();
    renderNav();
    if (data.busy) setHint("正在检测中，稍后再看。网盘目录比较大时会等一会儿。");
    else {
      const extra = [];
      if (data.scanned) extra.push(`扫目录 ${data.scanned}`);
      if (data.skipped) extra.push(`跳过全集 ${data.skipped}`);
      if (data.imported) extra.push(`新纳入 ${data.imported}`);
      if (data.complete) extra.push(`汇总全集 ${data.complete}`);
      if (data.updating) extra.push(`更新中 ${data.updating}`);
      const suffix = extra.length ? `（${extra.join("，")}）` : "";
      setHint(`检测 ${data.checked || 0} 部，新入队 ${data.queued || 0} 集${data.errors ? `，失败 ${data.errors}` : ""}${suffix}。`, true);
    }
  } catch (err) {
    setHint(err.message);
  } finally {
    $("watchCheck").disabled = false;
  }
});
$("openDir").addEventListener("click", () => api("/api/open", { folder: true }).catch(() => {}));
$("pickDir").addEventListener("click", async () => {
  const data = await api("/api/pick-dir").catch(() => null);
  if (data && data.out_dir) {
    state.settings.out_dir = data.out_dir;
    const fresh = await api("/api/state");
    applyState(fresh);
  }
});

document.addEventListener("click", async (ev) => {
  const t = ev.target.closest("[data-play],[data-cancel],[data-retry],[data-open],[data-del],[data-close],[data-watch-check],[data-watch-toggle],[data-watch-del]");
  if (!t) return;
  if (t.dataset.close) return closePlayer();
  if (t.dataset.play) return openPlayer(t.dataset.play);
  if (t.dataset.watchCheck) {
    return api("/api/watch", { action: "check", url: t.dataset.watchCheck })
      .then((data) => {
        if (data.watches) state.watches = data.watches;
        renderWatches();
        setHint(data.busy ? "正在检测中" : `新入队 ${data.queued || 0} 集`, true);
      })
      .catch((err) => {
        setHint(err.message);
      });
  }
  if (t.dataset.watchToggle) {
    const item = state.watches.find((w) => w.url === t.dataset.watchToggle);
    return api("/api/watch", {
      action: "update",
      url: t.dataset.watchToggle,
      enabled: !(item && item.enabled),
    })
      .then((data) => {
        if (data.watches) state.watches = data.watches;
        renderWatches();
        renderNav();
      })
      .catch((err) => {
        setHint(err.message);
      });
  }
  if (t.dataset.watchDel) {
    if (!confirm("从追剧列表移除这部剧？已下载的文件不会删。")) return;
    return api("/api/watch", { action: "remove", url: t.dataset.watchDel })
      .then((data) => {
        if (data.watches) state.watches = data.watches;
        renderWatches();
        renderNav();
      })
      .catch((err) => {
        setHint(err.message);
      });
  }
  if (t.dataset.retry) return api("/api/retry-failed", { id: t.dataset.retry }).catch((err) => {
    setHint(err.message);
  });
  if (t.dataset.cancel) return api("/api/cancel", { id: t.dataset.cancel }).catch(() => {});
  if (t.dataset.open) return api("/api/open", { filename: t.dataset.open }).catch(() => {});
  if (t.dataset.del) {
    if (!confirm(`删除 ${t.dataset.del}？`)) return;
    await api("/api/delete", { filename: t.dataset.del }).catch((err) => alert(err.message));
    if (state.playing && state.playing.filename === t.dataset.del) closePlayer();
  }
});

$("playerClose").addEventListener("click", closePlayer);
$("seekBack").addEventListener("click", () => seekVideo(-1));
$("seekForward").addEventListener("click", () => seekVideo(1));
const savedSeekSeconds = localStorage.getItem("xdl-seek-seconds");
if (["5", "10", "15", "30"].includes(savedSeekSeconds)) $("seekSeconds").value = savedSeekSeconds;
$("seekSeconds").addEventListener("change", (ev) => {
  localStorage.setItem("xdl-seek-seconds", ev.target.value);
});
$("playerReveal").addEventListener("click", () => {
  if (state.playing && state.playing.filename) {
    api("/api/open", { filename: state.playing.filename }).catch(() => {});
  }
});

document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") closePlayer();
  if ($("player").hidden || ev.altKey || ev.ctrlKey || ev.metaKey || ev.target === $("seekSeconds")) return;
  if (ev.key === "ArrowLeft" || ev.key === "ArrowRight") {
    ev.preventDefault();
    seekVideo(ev.key === "ArrowLeft" ? -1 : 1);
  }
});

$("nav").addEventListener("click", (ev) => {
  const btn = ev.target.closest("[data-page]");
  if (btn) showPage(btn.dataset.page);
});

const startPage = (location.hash || "").replace(/^#/, "");
showPage(PAGES[startPage] ? startPage : "download");
syncWatchOnDownloadRow();

api("/api/state").then(applyState).catch((err) => {
  setHint(err.message);
});
connectEvents();
