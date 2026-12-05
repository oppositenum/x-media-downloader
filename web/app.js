const $ = (id) => document.getElementById(id);

const state = {
  jobs: [],
  library: [],
  settings: { out_dir: "", quality: "best", proxy: "system", proxy_label: "" },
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
  render();
}

function upsertJob(job) {
  const i = state.jobs.findIndex((j) => j.id === job.id);
  if (i >= 0) state.jobs[i] = job;
  else state.jobs.unshift(job);
  renderJobs();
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
  renderJobs();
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
    const canPlay = ["done", "skipped"].includes(job.status) && job.filename;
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
          ${canRetry ? `<button class="ghost" data-retry="${job.id}">重试</button>` : ""}
          ${canCancel ? `<button class="ghost" data-cancel="${job.id}">取消</button>` : ""}
        </div>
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
    const thumb = item.thumb
      ? `<img alt="" src="${escapeAttr(item.thumb)}" />`
      : "";
    el.innerHTML = `
      <div class="thumb" data-play="${escapeAttr(item.filename)}">
        ${thumb}
        <span class="play-dot"></span>
        <span class="chip">${escapeHtml(fmtDur(item.duration) || item.quality || "视频")}</span>
      </div>
      <div class="card-body">
        <strong>@${escapeHtml(item.author || "unknown")}</strong>
        <p>${escapeHtml(preview(item.text) || item.filename)}</p>
      </div>
      <div class="card-foot">
        <button class="ghost" data-play="${escapeAttr(item.filename)}">播放</button>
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

function renderHgSearch() {
  const box = $("hgSearch");
  const list = $("hgResults");
  const hg = state.hg;
  if (!hg.items.length && !hg.query) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const label = hg.source === "eve568" ? "eve568" : "黄果";
  const shown = hg.label || hg.query;
  $("hgSearchTitle").textContent = shown ? `${label}「${shown}」` : `${label}搜索`;
  $("hgSearchTitle").title = hg.query || "";
  $("hgSearchMeta").textContent = hg.items.length ? `本页 ${hg.items.length} 部，已选 ${hg.picked.size}` : "没有结果";
  $("hgPage").textContent = `${hg.page} / ${hg.pages}`;
  $("hgPrev").disabled = hg.page <= 1;
  $("hgNext").disabled = hg.page >= hg.pages;
  $("hgDownload").disabled = hg.picked.size === 0;
  const action = hg.source === "huangguo" ? "下载所选全集" : "下载所选";
  $("hgDownload").textContent = hg.picked.size ? `${action}（${hg.picked.size}）` : action;
  list.innerHTML = "";
  for (const item of hg.items) {
    const el = document.createElement("label");
    el.className = `hg-card${hg.picked.has(item.url) ? " picked" : ""}`;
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
}

async function runHgSearch(query, page, source) {
  const hint = $("composerHint");
  const channel = source || state.hg.source || "huangguo";
  hint.textContent = channel === "eve568" ? "正在搜索 eve568…" : "正在搜索黄果短剧…";
  hint.classList.remove("ok");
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
    hint.textContent = `找到结果，勾选后再下载。共 ${state.hg.pages} 页。`;
    hint.classList.add("ok");
    renderHgSearch();
  } catch (err) {
    hint.textContent = err.message;
    state.hg.items = [];
    renderHgSearch();
  }
}

$("download").addEventListener("click", async () => {
  const text = $("urls").value.trim();
  $("composerHint").textContent = "";
  $("composerHint").classList.remove("ok");
  if (!text) {
    $("composerHint").textContent = "先贴一条链接，或直接贴名字做 eve568 搜索。黄果关键词会先列出封面再选。";
    return;
  }
  const picked = keywordSearchQuery(text);
  if (picked) {
    state.hg.picked = new Set();
    state.hg.source = picked.source;
    await runHgSearch(picked.query, 1, picked.source);
    return;
  }
  $("download").disabled = true;
  try {
    await api("/api/download", { text, quality: $("quality").value });
    $("urls").value = "";
  } catch (err) {
    $("composerHint").textContent = err.message;
  } finally {
    $("download").disabled = false;
  }
});

$("hgResults").addEventListener("change", (ev) => {
  const box = ev.target.closest("[data-hg-url]");
  if (!box) return;
  if (box.checked) state.hg.picked.add(box.dataset.hgUrl);
  else state.hg.picked.delete(box.dataset.hgUrl);
  renderHgSearch();
});

$("hgSelectPage").addEventListener("click", () => {
  const allPicked = state.hg.items.every((item) => state.hg.picked.has(item.url));
  for (const item of state.hg.items) {
    if (allPicked) state.hg.picked.delete(item.url);
    else state.hg.picked.add(item.url);
  }
  renderHgSearch();
});

$("hgClearPick").addEventListener("click", () => {
  state.hg.picked = new Set();
  renderHgSearch();
});

$("hgPrev").addEventListener("click", () => {
  if (state.hg.page > 1) runHgSearch(state.hg.query, state.hg.page - 1, state.hg.source);
});

$("hgNext").addEventListener("click", () => {
  if (state.hg.page < state.hg.pages) runHgSearch(state.hg.query, state.hg.page + 1, state.hg.source);
});

function askBaiduUpload(count) {
  const dialog = $("baiduDialog");
  $("baiduDialogCount").textContent = `已选 ${count} 部，每部下载全集。`;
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
  let baidu = false;
  if (state.hg.source === "huangguo") {
    const choice = await askBaiduUpload(urls.length);
    if (choice === "cancel") return;
    baidu = choice === "upload";
  }
  $("hgDownload").disabled = true;
  $("composerHint").textContent = "";
  $("composerHint").classList.remove("ok");
  try {
    await api("/api/download", { text: urls.join("\n"), quality: $("quality").value, baidu });
    let note = state.hg.source === "huangguo" ? "每部下载全集" : "按所选条目下载";
    if (baidu) note += "，下载完自动上传网盘";
    $("composerHint").textContent = `已加入 ${urls.length} 部，${note}。`;
    $("composerHint").classList.add("ok");
    state.hg.picked = new Set();
    renderHgSearch();
  } catch (err) {
    $("composerHint").textContent = err.message;
    $("hgDownload").disabled = false;
  }
});

$("urls").addEventListener("keydown", (ev) => {
  if ((ev.metaKey || ev.ctrlKey) && ev.key === "Enter") $("download").click();
});

$("quality").addEventListener("change", () => {
  api("/api/settings", { quality: $("quality").value }).catch(() => {});
});

async function saveProxy() {
  $("composerHint").textContent = "";
  $("proxyStatus").dataset.locked = "";
  try {
    const data = await api("/api/settings", { proxy: $("proxy").value.trim() || "system" });
    if (data.settings) state.settings = data.settings;
    $("proxy").value = state.settings.proxy || "system";
    $("proxyStatus").textContent = `当前：${state.settings.proxy_label || "系统环境"}`;
    $("proxyStatus").classList.remove("ok", "bad");
  } catch (err) {
    $("composerHint").textContent = err.message;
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
  $("composerHint").textContent = "";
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
  const hint = $("composerHint");
  hint.textContent = "";
  hint.classList.remove("ok");
  try {
    const data = await api("/api/retry-failed", {});
    const n = data.count || (data.jobs || []).length;
    hint.textContent = n ? `已重新入队 ${n} 条失败任务` : "没有失败任务";
    if (n) hint.classList.add("ok");
  } catch (err) {
    hint.textContent = err.message;
  }
});
$("clearDone").addEventListener("click", () => api("/api/clear-done").catch(() => {}));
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
  const t = ev.target.closest("[data-play],[data-cancel],[data-retry],[data-open],[data-del],[data-close]");
  if (!t) return;
  if (t.dataset.close) return closePlayer();
  if (t.dataset.play) return openPlayer(t.dataset.play);
  if (t.dataset.retry) return api("/api/retry-failed", { id: t.dataset.retry }).catch((err) => {
    $("composerHint").textContent = err.message;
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

api("/api/state").then(applyState).catch((err) => {
  $("composerHint").textContent = err.message;
});
connectEvents();
