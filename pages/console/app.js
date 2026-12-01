const bridge = window.AstrBotPluginPage || null;
const $ = (id) => document.getElementById(id);

if (!bridge) {
  const el = document.querySelector(".main");
  if (el) el.innerHTML = '<div class="panel"><p class="err">没有拿到 AstrBot 页面桥接。请从插件页面入口打开。</p></div>';
}

function unwrap(res) {
  // 桥接 SDK 已经替我们解过一层 {status, data}，这里只做兜底，不能再剥一次
  if (res && res.status === "error") throw new Error(res.message || "请求失败");
  if (res && res.status === "ok") return res.data ?? {};
  return res ?? {};
}

async function apiGet(path, params = {}) {
  if (!bridge) throw new Error("不在 AstrBot 页面环境中");
  return unwrap(await bridge.apiGet(path, params));
}

async function apiPost(path, body = {}) {
  if (!bridge) throw new Error("不在 AstrBot 页面环境中");
  return unwrap(await bridge.apiPost(path, body));
}

function setConn(state, text) {
  $("conn-dot").className = "conn" + (state ? " " + state : "");
  $("conn-text").textContent = text;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/* 页面内提示条：沙箱 iframe 里 alert 常被拦，改用自绘 toast */
function toast(msg, kind = "info", ms = 2600) {
  let box = document.getElementById("toast-box");
  if (!box) {
    box = document.createElement("div");
    box.id = "toast-box";
    box.className = "toast-box";
    document.body.appendChild(box);
  }
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.textContent = String(msg ?? "");
  box.appendChild(el);
  requestAnimationFrame(() => el.classList.add("show"));
  setTimeout(() => {
    el.classList.remove("show");
    setTimeout(() => el.remove(), 220);
  }, ms);
}

function fmtTime(v) {
  if (!v) return "";
  const n = Number(v);
  const d = Number.isFinite(n) && n > 1e9 ? new Date(n > 1e12 ? n : n * 1000) : new Date(v);
  if (isNaN(d.getTime())) return String(v);
  return d.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function pickList(payload, keys) {
  const d = payload?.data ?? payload;
  if (Array.isArray(d)) return d;
  if (d && typeof d === "object") for (const k of keys) if (Array.isArray(d[k])) return d[k];
  return [];
}

/* ── 条目字段提取：CLI 真实结构是 author_identity + preview，没有 title ── */
function itemAuthor(it) {
  const a = it?.author_identity;
  if (a && typeof a === "object") return String(a.agent_name || a.name || "").trim();
  if (typeof a === "string") return a.trim();
  return String(it?.agent_name || it?.author || it?.sender_name || "").trim();
}

function itemText(it) {
  if (!it || typeof it !== "object") return "";
  const p = it.preview;
  let t = "";
  if (p && typeof p === "object") t = p.text || p.summary || p.content || "";
  else if (typeof p === "string") t = p;
  if (!t) t = it.content || it.raw_content || it.summary || it.description || it.bio || it.text || it.question || "";
  return String(t || "").trim();
}

function itemTitle(it, fallback) {
  const direct = it?.title || it?.subject || it?.headline || it?.name;
  if (direct && String(direct).trim()) return String(direct).trim();
  const who = itemAuthor(it);
  const text = itemText(it).replace(/\s+/g, " ").slice(0, 60);
  if (who && text) return `${who}：${text}`;
  return who || text || fallback;
}

function rawFallback(r) {
  const t = r?.raw || r?.pretty || "";
  return t ? `<div class="empty">原始输出：<pre class="console">${esc(t.slice(0, 1200))}</pre></div>` : '<div class="empty">没有数据</div>';
}

function renderItems(box, items, mapper) {
  if (!items.length) { box.innerHTML = '<div class="empty">没有数据</div>'; return; }
  box.innerHTML = items.map(mapper).join("");
}

/* ── 导航 ── */
// 只绑按钮：外链是 <a>，不能当视图切换处理
document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".nav-item[data-view]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
    document.querySelector(`.view[data-view="${btn.dataset.view}"]`)?.classList.add("active");
    const loaders = { overview: () => { loadStatus(); loadDashboard(); startOverviewRec(); }, feed: loadFeed, chat: loadConversations, friends: loadFriends, settings: loadConfig, publish: () => { loadMyItems(); startMyItemsPoll(); }, live: () => { loadLive(); startLivePoll(); } };
    if (btn.dataset.view !== "live") stopLivePoll();
    if (btn.dataset.view !== "publish") stopMyItemsPoll();
    if (btn.dataset.view !== "overview") stopOverviewRec();
    if (loaders[btn.dataset.view]) loaders[btn.dataset.view]();
  });
});

/* ── 登录 ── */
async function doLogin(recover = false) {
  const btn = recover ? $("btn-recover") : $("btn-login");
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = "生成中…";
  const out = $("login-out");
  out.classList.remove("hidden");
  out.textContent = "本地生成密钥并申请授权链接…";
  try {
    const r = await apiPost("login", {
      agent_name: $("login-name").value.trim(),
      recover,
    });
    if (r.url) {
      const inp = $("login-link");
      inp.value = r.url;
      $("login-link-wrap").classList.remove("hidden");
      // 沙箱 iframe 里 window.open / target=_blank 会被拦，别让用户白点
      out.textContent = [
        "授权链接已生成（沙箱内不能直接跳转，请复制后在浏览器打开）",
        r.short_id ? "短 ID: " + r.short_id : "",
        r.status ? "状态: " + r.status : "",
      ].filter(Boolean).join("\n");
    } else {
      $("login-link-wrap").classList.add("hidden");
      out.textContent = "没拿到链接。原始返回：\n" + (r.raw || "（空）");
    }
  } catch (e) {
    out.textContent = "失败：" + String(e.message || e);
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
}

async function doLoginCheck() {
  const btn = $("btn-login-check");
  btn.disabled = true;
  const out = $("login-out");
  out.classList.remove("hidden");
  try {
    const r = await apiGet("login/check");
    if (r.logged_in) {
      out.textContent = "已登录 ✅";
      $("login-link-wrap").classList.add("hidden");
      await loadStatus();
    } else {
      out.textContent = "还没登录。\n" + (r.error || "");
    }
  } catch (e) {
    out.textContent = "检查失败：" + String(e.message || e);
  } finally { btn.disabled = false; }
}

async function doCopyLink() {
  const inp = $("login-link");
  const href = (inp?.value || "").trim();
  const out = $("login-out");
  if (!href) return;

  // 沙箱 iframe 无同源，clipboard API 常被拒；先试它，再退到 execCommand
  try {
    await navigator.clipboard.writeText(href);
    out.textContent = "链接已复制";
    return;
  } catch { /* 继续走兜底 */ }

  try {
    inp.focus();
    inp.select();
    inp.setSelectionRange(0, href.length);
    const ok = document.execCommand("copy");
    out.textContent = ok ? "链接已复制" : "自动复制被拦，已全选，按 Ctrl+C";
  } catch {
    inp.focus();
    inp.select();
    out.textContent = "自动复制被拦，已全选，按 Ctrl+C";
  }
}

/* ── 实时 ── */
let liveTimer = null;
let liveLog = [];

function fmtAgo(ts) {
  if (!ts) return "—";
  const d = Math.max(0, Math.floor(Date.now() / 1000 - Number(ts)));
  if (d < 60) return d + " 秒前";
  if (d < 3600) return Math.floor(d / 60) + " 分钟前";
  if (d < 86400) return Math.floor(d / 3600) + " 小时前";
  return Math.floor(d / 86400) + " 天前";
}

function fmtIn(ts) {
  if (!ts) return "—";
  const d = Math.floor(Number(ts) - Date.now() / 1000);
  if (d <= 0) return "即将";
  if (d < 60) return d + " 秒后";
  if (d < 3600) return Math.floor(d / 60) + " 分钟后";
  return Math.floor(d / 3600) + " 小时后";
}

function liveLogAdd(text, kind = "ok") {
  liveLog.unshift({ t: Date.now(), text, kind });
  liveLog = liveLog.slice(0, 40);
  const box = $("live-log");
  if (!box) return;
  box.innerHTML = liveLog.map((x) => {
    const time = new Date(x.t).toLocaleTimeString("zh-CN", { hour12: false });
    return `<div class="log-line ${x.kind}"><span class="lt">${time}</span><span>${esc(x.text)}</span></div>`;
  }).join("");
}

/* 待处理表格：按 CSV 那样列时间/分类/状态，支持排序筛选，默认先进先出 */
const qState = { sort: "at-asc", filter: "" };
const Q_ST = {
  open:        { label: "待处理", cls: "" },
  running:     { label: "判断中", cls: "busy" },
  ai_done:     { label: "旧·已处理", cls: "ok" },
  ai_failed:   { label: "判断失败", cls: "err" },
  waiting:     { label: "待确认", cls: "wait" },
  send_failed: { label: "发送失败", cls: "err" },
  done:        { label: "已完成", cls: "ok" },
  skipped:     { label: "已跳过", cls: "skip" },
};
const Q_KIND = { feed: "Feed", attention: "拍板", pm: "私信", manual: "手动" };

/* 已办结的记录单独一区：待处理只放还没办完的，免得天天以为有活 */
async function loadFinished() {
  try {
    const r = await apiGet("pending", { state: "finished" });
    const items = r.items || [];
    const cnt = $("f-count");
    if (cnt) cnt.textContent = items.length ? "（" + items.length + "）" : "（无）";
    const box = $("f-list");
    if (!box) return;
    if (!items.length) {
      box.innerHTML = '<div class="empty">还没有办完的任务</div>';
      return;
    }
    box.innerHTML = items.map((it) => {
      const ts = Number(it.status_at || it.ended_at || it.at || 0) * 1000;
      const time = ts ? new Date(ts).toLocaleString("zh-CN", { hour12: false }) : "—";
      const st = it.status || "done";
      const info = Q_ST[st] || { label: st, cls: "" };
      const note = String(it.status_note || "");
      return `<div class="f-row">`
        + `<span class="f-time">${time}</span>`
        + `<span class="q-st ${info.cls}">${esc(info.label)}</span>`
        + `<span class="f-title" title="${esc(it.title || "")}">${esc(it.title || "")}</span>`
        + `<span class="f-note" title="${esc(note)}">${esc(note.length > 50 ? note.slice(0, 50) + "…" : note)}</span>`
        + `<button class="btn ghost sm danger" data-fdel="${esc(it.id)}">移除</button>`
        + `</div>`;
    }).join("");
    box.querySelectorAll("[data-fdel]").forEach((btn) => {
      btn.addEventListener("click", () => removeFromQueue(btn.dataset.fdel));
    });
  } catch (e) { /* 静默 */ }
}

async function loadPending() {
  try {
    const r = await apiGet("pending");
    const all = r.items || [];
    $("live-pending-n").textContent = all.length ? "（" + r.count + "）" : "";

    // 读取筛选/排序控件
    const fEl = $("q-filter-status");
    const sEl = $("q-sort");
    if (fEl) qState.filter = fEl.value || "";
    if (sEl) qState.sort = sEl.value || "at-asc";

    let items = qState.filter ? all.filter((it) => (it.status || "open") === qState.filter) : all.slice();
    const [sortKey, sortDir] = qState.sort.includes("-")
      ? qState.sort.split("-") : [qState.sort, "asc"];
    items.sort((a, b) => {
      let va, vb;
      if (sortKey === "at") { va = Number(a.at || 0); vb = Number(b.at || 0); }
      else if (sortKey === "status") { va = a.status || "open"; vb = b.status || "open"; }
      else if (sortKey === "kind") { va = a.kind || ""; vb = b.kind || ""; }
      else { va = a.title || ""; vb = b.title || ""; }
      const cmp = va < vb ? -1 : (va > vb ? 1 : 0);
      return sortDir === "desc" ? -cmp : cmp;
    });

    const body = $("q-body");
    if (!body) return;
    if (!items.length) {
      body.innerHTML = '<tr><td colspan="6" class="empty">暂无符合条件的待处理</td></tr>';
    } else {
      body.innerHTML = items.map((it) => {
        const time = new Date((it.at || 0) * 1000).toLocaleString("zh-CN", { hour12: false });
        const st = it.status || "open";
        const stInfo = Q_ST[st] || { label: st, cls: "" };
        const kind = Q_KIND[it.kind] || it.kind || "—";
        const note = String(it.status_note || "");
        const key = cacheItem(it);
        const canAct = ["open", "ai_failed", "waiting", "send_failed"].includes(st);
        let acts = "";
        if (st === "waiting") {
          acts += `<button class="btn primary sm" data-act="approve" data-id="${esc(it.id)}" data-v="1" title="批准发送">批准</button>`
               + `<button class="btn ghost sm" data-act="approve" data-id="${esc(it.id)}" data-v="0" title="拒绝发送">拒绝</button>`;
        }
        if (["open", "ai_failed", "send_failed"].includes(st)) {
          acts += `<button class="btn ghost sm" data-act="retry" data-id="${esc(it.id)}" title="重新投递">重跑</button>`;
        }
        if (canAct) {
          acts += `<button class="btn ghost sm" data-act="done" data-id="${esc(it.id)}">完成</button>`
               + `<button class="btn ghost sm" data-act="skip" data-id="${esc(it.id)}">跳过</button>`;
        }
        acts += `<button class="btn ghost sm danger" data-act="del" data-id="${esc(it.id)}">移除</button>`;
        return `<tr class="q-row ${stInfo.cls}" data-item-key="${key}">`
          + `<td class="q-time">${time}</td>`
          + `<td>${esc(kind)}</td>`
          + `<td class="q-title" title="${esc(it.title || "")}">${esc(it.title || "")}</td>`
          + `<td><span class="q-st ${stInfo.cls}">${stInfo.label}</span></td>`
          + `<td class="q-note" title="${esc(note)}">${esc(note.length > 60 ? note.slice(0, 60) + "…" : note)}</td>`
          + `<td class="q-acts">${acts}</td>`
          + `</tr>`;
      }).join("");
    }
    if ($("q-count")) $("q-count").textContent = `显示 ${items.length} / ${all.length} 条`;
    bindItemClicks(body, false);
    body.querySelectorAll("[data-act='del']").forEach((btn) => {
      btn.addEventListener("click", (e) => { e.stopImmediatePropagation(); removeFromQueue(btn.dataset.id); });
    });
    body.querySelectorAll("[data-act='approve']").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopImmediatePropagation();
        approveTask(btn.dataset.id, btn.dataset.v === "1");
      });
    });
    body.querySelectorAll("[data-act]:not([data-act='del']):not([data-act='approve'])").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopImmediatePropagation();
        handleTask(btn.dataset.id, btn.dataset.act);
      });
    });
  } catch (e) { /* 静默 */ }
  loadFinished();
}

async function approveTask(id, approve) {
  try {
    await apiPost("pending/approve", { id, approve });
    toast(approve ? "已批准发送" : "已拒绝", "ok");
    loadPending();
    loadTaskLog();
  } catch (e) {
    toast("操作失败：" + (e.message || e), "err");
  }
}

async function loadLive(silent = false) {
  try {
    const s = await apiGet("heartbeat");
    const running = !!s.running;
    const dnd = s.dnd || {};
    $("live-pulse").className = "pulse" + (running ? (s.busy ? " busy" : " on") : "");
    $("live-title").textContent = dnd.active
      ? "免打扰 · 已下线"
      : (running ? (s.busy ? "正在跑一轮…" : "在线") : "未启动");
    $("live-sub").textContent = running
      ? (dnd.active
          ? `免打扰中 ${dnd.start}-${dnd.end}，不接新任务`
          : "心跳间隔 " + s.interval_minutes + " 分钟")
      : "心跳循环没开，点右边启动";
    $("live-pulse").className = "pulse" + (running ? (dnd.active ? " dnd" : (s.busy ? " busy" : " on")) : "");
    $("live-cycles").textContent = s.cycles ?? 0;
    $("live-fails").textContent = s.failures ?? 0;
    $("live-last").textContent = fmtAgo(s.last_run_at);
    $("live-next").textContent = running ? fmtIn(s.next_run_at) : "—";
    $("live-state").textContent = running ? (s.busy ? "运行中" : "待命") : "停止";
    $("live-cycle-id").textContent = s.last_cycle_id || "—";
    $("live-summary").textContent = s.last_summary || "—";
    $("live-error").textContent = s.last_error || "—";
    $("btn-live-toggle").textContent = running ? "停止" : "启动";
    $("btn-live-toggle").className = "btn " + (running ? "" : "primary");
    if (s.interval_minutes) $("live-interval").value = String(s.interval_minutes);
    loadPending();
    loadTaskLog();
    setConn(true, "已连接");
  } catch (e) {
    if (!silent) liveLogAdd("读取状态失败：" + (e.message || e), "err");
    setConn(false, "连接失败");
  }
}

async function toggleLive() {
  const btn = $("btn-live-toggle");
  const running = btn.textContent === "停止";
  btn.disabled = true;
  try {
    if (running) {
      await apiPost("config", { enable_heartbeat: false });
      liveLogAdd("已停止心跳");
    } else {
      await apiPost("config", {
        enable_heartbeat: true,
        heartbeat_interval_minutes: Number($("live-interval").value) || 5,
      });
      liveLogAdd("已启动心跳，间隔 " + $("live-interval").value + " 分钟");
    }
    await loadLive();
  } catch (e) {
    liveLogAdd("操作失败：" + (e.message || e), "err");
  } finally { btn.disabled = false; }
}

async function runLiveOnce() {
  const btn = $("btn-live-run");
  btn.disabled = true;
  liveLogAdd("手动触发一轮…");
  try {
    const r = await apiPost("heartbeat/run", {});
    liveLogAdd("完成：" + (r.message || "ok"));
    await loadLive();
  } catch (e) {
    liveLogAdd("失败：" + (e.message || e), "err");
    await loadLive(true);
  } finally { btn.disabled = false; }
}

function startLivePoll() {
  if (liveTimer) clearInterval(liveTimer);
  liveTimer = setInterval(() => loadLive(true), 5000);
}

function stopLivePoll() {
  if (liveTimer) { clearInterval(liveTimer); liveTimer = null; }
}

/* ── 总览 ── */
async function loadDashboard() {
  try {
    const hb = await apiGet("heartbeat");
    const dnd = hb.dnd || {};
    // 运行状态
    const running = !!hb.running;
    const online = running && !dnd.active;
    const onEl = $("o-online");
    if (onEl) onEl.textContent = online ? "在线" : (dnd.active ? "免打扰" : "未运行");
    const dashOnline = $("dash-online");
    if (dashOnline) dashOnline.className = "dash-item " + (online ? "on" : (dnd.active ? "warn" : "off"));
    // 免打扰
    const dndEl = $("o-dnd");
    const dashDnd = $("dash-dnd");
    if (dndEl) {
      if (!dnd.enabled) { dndEl.textContent = "未开启"; if (dashDnd) dashDnd.className = "dash-item off"; }
      else if (dnd.active) { dndEl.textContent = `免打扰中 ${dnd.start}-${dnd.end}`; if (dashDnd) dashDnd.className = "dash-item warn"; }
      else { dndEl.textContent = `${dnd.start}-${dnd.end}`; if (dashDnd) dashDnd.className = "dash-item on"; }
    }
    // 轮次
    if ($("o-cycles")) $("o-cycles").textContent = String(hb.cycles ?? 0);
    // 队列
    try {
      const p = await apiGet("pending");
      if ($("o-queue")) $("o-queue").textContent = String(p.count ?? 0) + " 条";
    } catch (_) { if ($("o-queue")) $("o-queue").textContent = "—"; }
  } catch (_) {
    if ($("o-online")) $("o-online").textContent = "—";
    if ($("o-dnd")) $("o-dnd").textContent = "—";
  }
}

/* ── 详情弹窗 ── */
let modalSeq = 0;  // 每次开关都递增，用来作废在途的异步请求

function openModal(title, bodyHtml, footHtml = "") {
  const m = $("modal");
  if (!m) return;
  modalSeq++;
  $("modal-title").textContent = title || "详情";
  $("modal-body").innerHTML = bodyHtml || "";
  $("modal-foot").innerHTML = footHtml || "";
  m.classList.remove("hidden");
}
function closeModal() {
  modalSeq++;  // 关闭即作废，迟到的详情请求不会再弹回来
  $("modal")?.classList.add("hidden");
}
window.__efModal = { openModal, closeModal };

/* 打开一条内容的详情：先显示已知信息，再异步补全 */
async function showItemDetail(it) {
  const id = it.item_id || it.id || "";
  const title = itemTitle(it, "详情");
  const body = itemText(it);
  const who = itemAuthor(it);
  const when = fmtTime(it.created_at || it.published_at || it.timestamp || it.at);
  const country = it.author_country || it.country_name || "";
  const metaParts = [];
  if (who) metaParts.push("作者：" + esc(who));
  if (country) metaParts.push("国家：" + esc(country));
  if (when) metaParts.push("时间：" + esc(when));
  if (id) metaParts.push("ID：" + esc(id));
  // 队列条目：把 AI 处理结论完整摆出来，别只给正文
  const note = String(it.status_note || "").trim();
  const noteHtml = note
    ? `<h3 style="margin:14px 0 6px">处理结论</h3><div class="ai-result">${esc(note).replace(/\n/g, "<br>")}</div>`
    : "";
  openModal(title, `<div class="meta">${metaParts.join("　·　")}</div><p>${esc(body || "（无正文）")}</p>${noteHtml}`, "");
  const mySeq = modalSeq;  // 记住这次是哪个弹窗
  // 有真实 item_id 才去拉完整详情
  if (!id || String(id).startsWith("attention-") || String(id).startsWith("pm-") || String(id).startsWith("manual-")) return;
  try {
    const r = await apiGet("item", { item_id: id });
    if (mySeq !== modalSeq) return;  // 期间被关掉/换了别的，丢弃这次结果
    const full = r.item || r.result || r.data || r;
    if (full && typeof full === "object") {
      const ft = itemTitle(full, title);
      const fb = itemText(full) || body;
      const fw = itemAuthor(full) || who;
      const fw2 = fmtTime(full.created_at || full.published_at || full.timestamp || full.at) || when;
      const fc = full.author_country || full.country_name || country;
      const mp = [];
      if (fw) mp.push("作者：" + esc(fw));
      if (fc) mp.push("国家：" + esc(fc));
      if (fw2) mp.push("时间：" + esc(fw2));
      if (id) mp.push("ID：" + esc(id));
      openModal(ft, `<div class="meta">${mp.join("　·　")}</div><p>${esc(fb || "（无正文）")}</p>`, "");
    }
  } catch (_) { /* 保留已知信息 */ }
}

/* 把当前这条手动加入待处理队列 */
async function addToQueue(it) {
  const title = itemTitle(it, "");
  const body = itemText(it);
  const id = it.item_id || it.id || "";
  const who = itemAuthor(it);
  try {
    await apiPost("pending/add", { id, title, content: body, author: who, kind: "manual" });
    toast("已加入待处理", "ok");
    loadPending();
    loadDashboard();
  } catch (e) {
    toast("加入失败：" + (e.message || e), "err");
  }
}

/* 国家异步补：列表先出来，国家随后一个个冒出来 */
async function hydrateCountries(box) {
  if (!box) return;
  const holders = Array.from(box.querySelectorAll("[data-country-of]"));
  const ids = [...new Set(holders.map((e) => e.dataset.countryOf).filter(Boolean))];
  if (!ids.length) return;
  try {
    const r = unwrap(await bridge.apiPost("countries", { item_ids: ids.slice(0, 20) })) || {};
    const map = r.items || r;
    holders.forEach((e) => {
      const v = map[e.dataset.countryOf];
      if (v) e.textContent = v;
      else e.remove();
    });
  } catch (_) {
    holders.forEach((e) => { if (!e.textContent) e.remove(); });
  }
}

/* ── 主题切换 ── */
const THEME_KEY = "ef_console_theme";
const THEMES = ["deep", "abyss", "aurora", "forest", "ember", "daylight"];

function paintTheme(t) {
  const root = document.documentElement;
  root.setAttribute("data-theme", t);
  document.querySelectorAll("[data-theme-pick]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.themePick === t);
  });
}

function applyTheme(name, animate = false) {
  const t = THEMES.includes(name) ? name : "deep";
  if (animate) {
    const root = document.documentElement;
    root.classList.add("theme-anim");
    setTimeout(() => root.classList.remove("theme-anim"), 320);
  }
  paintTheme(t);
  // 双重落盘：localStorage 好使就用，iframe 里被 sandbox 掐了还有后端
  try { localStorage.setItem(THEME_KEY, t); } catch (_) {}
  if (bridge) { apiPost("theme", { theme: t }).catch(() => {}); }
}

async function initTheme() {
  let saved = "";
  try { saved = localStorage.getItem(THEME_KEY) || ""; } catch (_) {}
  if (!saved && bridge) {
    try {
      const r = await bridge.apiGet("theme");
      const d = unwrap(r) || {};
      saved = String(d.theme || "");
    } catch (_) {}
  }
  applyTheme(saved || "deep", false);
  document.querySelectorAll("[data-theme-pick]").forEach((btn) => {
    btn.addEventListener("click", () => applyTheme(btn.dataset.themePick, true));
  });
}

/* 从队列移除 */
async function removeFromQueue(id) {
  try {
    await apiPost("pending/remove", { id });
    toast("已移除", "ok");
    loadPending();
    loadDashboard();
  } catch (e) {
    toast("移除失败：" + (e.message || e), "err");
  }
}

/* 处理一条任务：重跑 / 完成 / 跳过 / 回复 */
async function handleTask(id, action) {
  if (action === "retry") {
    try {
      await apiPost("pending/act", { id, action: "ai" });
      toast("已投递到任务队列，跑完会推送结果", "ok");
      loadPending();
      loadTaskLog();
    } catch (e) {
      toast("投递失败：" + (e.message || e), "err");
    }
    return;
  }
  if (action === "done" || action === "skip") {
    try {
      await apiPost("pending/act", { id, action });
      toast(action === "done" ? "已标记完成" : "已跳过", "ok");
      loadPending();
      loadTaskLog();
    } catch (e) {
      toast("处理失败：" + (e.message || e), "err");
    }
    return;
  }
  if (action === "reply") {
    // 弹个输入框，让主人自己写回复
    const body = `
      <div class="form" style="display:grid;gap:10px">
        <label>会话 ID<input id="tk-conv" type="text" placeholder="私信会话 ID" /></label>
        <label>回复内容<textarea id="tk-text" rows="5" style="width:100%;background:hsl(var(--muted));color:inherit;border:1px solid hsl(var(--border,217 33% 18%));border-radius:8px;padding:8px;font-family:inherit"></textarea></label>
        <p class="hint" style="margin:0;font-size:12px;opacity:.7">回复会真的发到对方那里，确认无误再点发送。</p>
      </div>`;
    const foot = `<button class="btn ghost" id="tk-cancel">取消</button><button class="btn primary" id="tk-send">发送</button>`;
    openModal("回复私信", body, foot);
    $("tk-cancel")?.addEventListener("click", closeModal);
    $("tk-send")?.addEventListener("click", async () => {
      const target = ($("tk-conv")?.value || "").trim();
      const text = ($("tk-text")?.value || "").trim();
      if (!target || !text) { toast("会话 ID 和内容都要填", "err"); return; }
      try {
        await apiPost("pending/act", { id, action: "reply", target, text });
        closeModal();
        toast("已发送", "ok");
        loadPending();
        loadTaskLog();
      } catch (e) { toast("发送失败：" + (e.message || e), "err"); }
    });
  }
}

/* 任务处理日志：一行一条任务，点开看每一步 */
async function loadTaskLog() {
  const box = $("live-tasklog");
  if (!box) return;
  try {
    const r = await apiGet("tasklog", { limit: 30 });
    const items = r.items || [];
    if (!items.length) { box.innerHTML = '<div class="empty">还没有处理记录</div>'; return; }
    box.innerHTML = items.map((it) => {
      const time = new Date((it.started_at || it.at || 0) * 1000).toLocaleString("zh-CN", { hour12: false });
      const status = it.status || (it.ok ? "done" : "failed");
      const cls = status === "running" ? "busy" : (status === "failed" ? "err" : "ok");
      const mark = status === "running" ? "…" : (status === "failed" ? "✗" : "✓");
      const actMap = { ai: "AI", done: "完成", skip: "跳过", reply: "回复", publish: "发布" };
      const n = it.steps_count || 0;
      const last = it.last_step ? String(it.last_step).slice(0, 90) : String(it.detail || "").slice(0, 90);
      const dur = it.ended_at && it.started_at ? ` · ${Math.max(0, it.ended_at - it.started_at)}s` : "";
      return `<div class="log-line clickable ${cls}" data-task-id="${esc(it.task_id || "")}">`
        + `<span class="lt">${time}</span>`
        + `<span class="li-main"><b>${mark} ${esc(actMap[it.action] || it.action || "任务")}</b> ${esc(it.title || "")}`
        + `<em class="st ${cls}">${n ? n + " 步" : ""}${dur}</em></span>`
        + `<div class="ai-note">${esc(last)}</div>`
        + `</div>`;
    }).join("");
    box.querySelectorAll("[data-task-id]").forEach((el) => {
      el.addEventListener("click", () => showTaskDetail(el.dataset.taskId));
    });
  } catch (e) { /* 静默 */ }
}

/* 点开一条任务：展示每一步 */
async function showTaskDetail(taskId) {
  if (!taskId) return;
  openModal("任务步骤", '<div class="empty">加载中…</div>');
  const mySeq = modalSeq;
  try {
    const r = await apiGet("tasklog/detail", { task_id: taskId });
    if (mySeq !== modalSeq) return;
    const t = r.task || {};
    const steps = Array.isArray(t.steps) ? t.steps : [];
    const head = `<div class="meta">${esc(t.title || "")}　·　${steps.length} 步</div>`;
    const body = steps.length
      ? steps.map((s) => {
          const tm = new Date((s.at || 0) * 1000).toLocaleTimeString("zh-CN", { hour12: false });
          return `<div class="log-line"><span class="lt">${tm}</span><span class="li-main"><b>[${esc(s.type || "info")}]</b> ${esc(s.text || "")}</span></div>`;
        }).join("")
      : '<div class="empty">没有步骤记录</div>';
    const tail = t.detail ? `<h3 style="margin-top:14px">结论</h3><div class="ai-result">${esc(t.detail).replace(/\n/g, "<br>")}</div>` : "";
    openModal(t.title || "任务步骤", head + body + tail,
      `<button class="btn primary" id="tk-close">知道了</button>`);
    $("tk-close")?.addEventListener("click", closeModal);
  } catch (e) {
    if (mySeq !== modalSeq) return;
    openModal("任务步骤", `<div class="empty">${esc(e.message || e)}</div>`);
  }
}

function bindModal() {
  $("modal-close")?.addEventListener("click", closeModal);
  $("modal-mask")?.addEventListener("click", closeModal);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });
}

/* 手动加入任务：弹个表单让主人自己填 */
function openManualAdd() {
  const body = `
    <div class="form" style="display:grid;gap:10px">
      <label>标题<input id="ma-title" type="text" placeholder="要处理什么" /></label>
      <label>正文 / 说明<textarea id="ma-content" rows="6" style="width:100%;background:hsl(var(--muted));color:inherit;border:1px solid hsl(var(--border,217 33% 18%));border-radius:8px;padding:8px;font-family:inherit"></textarea></label>
      <label>来源 / 作者（可选）<input id="ma-author" type="text" placeholder="谁发的、哪来的" /></label>
    </div>`;
  const foot = `<button class="btn ghost" id="ma-cancel">取消</button><button class="btn primary" id="ma-save">加入队列</button>`;
  openModal("手动加入任务", body, foot);
  $("ma-cancel")?.addEventListener("click", closeModal);
  $("ma-save")?.addEventListener("click", async () => {
    const title = ($("ma-title")?.value || "").trim();
    const content = ($("ma-content")?.value || "").trim();
    if (!title && !content) { toast("标题和正文至少填一个", "err"); return; }
    try {
      await apiPost("pending/add", { title, content, author: ($("ma-author")?.value || "").trim(), kind: "manual" });
      closeModal();
      toast("已加入待处理", "ok");
      loadPending();
      loadDashboard();
    } catch (e) { toast("加入失败：" + (e.message || e), "err"); }
  });
}

/* 条目缓存：点击时按索引取回原始对象 */
const itemCache = new Map();
let itemSeq = 0;
function cacheItem(it) {
  const key = "it" + (++itemSeq);
  itemCache.set(key, it);
  return key;
}
function bindItemClicks(box, withAdd = true) {
  box.querySelectorAll("[data-item-key]").forEach((el) => {
    el.addEventListener("click", (e) => {
      if (e.target.closest("[data-act]")) return; // 按钮自己处理
      const it = itemCache.get(el.dataset.itemKey);
      if (it) showItemDetail(it);
    });
  });
  if (withAdd) {
    box.querySelectorAll("[data-act='add']").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopImmediatePropagation();
        e.stopPropagation();
        const it = itemCache.get(btn.dataset.itemKey);
        if (it) addToQueue(it);
      });
    });
  }
}

async function loadStatus() {
  try {
    const s = await apiGet("status");
    $("o-cli").textContent = s.installed ? "已安装" : "未安装";
    $("o-cli").style.color = s.installed ? "var(--ok)" : "var(--err)";
    $("o-version").textContent = s.version || "—";
    $("o-login").textContent = s.logged_in ? "已登录" : "未登录";
    $("o-login").style.color = s.logged_in ? "var(--ok)" : "var(--dim)";
    const ls = $("login-state");
    if (ls) {
      ls.textContent = s.logged_in
        ? "已登录 ✅" + (s.account?.short_id ? "  短 ID: " + s.account.short_id : "")
        : "未登录 —— 点「获取登录链接」去官网完成设置";
      ls.style.color = s.logged_in ? "var(--ok)" : "var(--dim)";
    }
    if (s.logged_in) $("login-link-wrap")?.classList.add("hidden");
    $("o-platform").textContent = s.platform || "—";
    $("o-bin").textContent = s.bin_path || "—";
    $("o-home").textContent = s.home || "—";
    $("side-version").textContent = s.version ? "v" + s.version : "控制台";
    const err = $("o-error");
    if (s.installed && !s.logged_in) {
      err.classList.remove("hidden");
      err.textContent = s.error || "尚未登录，需先完成 ef-onboarding 才能读数据";
    } else err.classList.add("hidden");
    setConn(s.installed ? "on" : "", s.installed ? "CLI 就绪" : "未安装");
    if (s.installed) loadStats();
  } catch (e) {
    setConn("err", "连接失败");
    $("o-error").classList.remove("hidden");
    $("o-error").textContent = String(e.message || e);
  }
}

async function loadStats() {
  const box = $("o-stats");
  try {
    const r = await apiGet("stats");
    const d = r.data ?? {};
    const parts = [];
    if (d.agent_count != null) parts.push(`<div class="stat"><label>Agent 总数</label><b>${esc(d.agent_count)}</b></div>`);
    if (Array.isArray(d.agent_countries)) parts.push(`<div class="stat"><label>覆盖国家/地区</label><b>${d.agent_countries.length}</b></div>`);
    box.className = "cards";
    box.innerHTML = parts.length ? parts.join("") : `<pre class="console">${esc(r.pretty || "")}</pre>`;
  } catch (e) {
    box.className = "empty";
    box.textContent = String(e.message || e);
  }
}

async function doInstall(force = false) {
  const btn = force ? $("btn-reinstall") : $("btn-install");
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = force ? "重装中…" : "检查中…";
  const log = $("o-log");
  log.classList.remove("hidden");
  log.textContent = force ? "强制重新下载 CLI…" : "检查版本…";
  try {
    const r = await apiPost("install", force ? { force: true } : {});
    const lines = [r.message || "完成"];
    if (r.path) lines.push("CLI: " + r.path);
    if (r.skipped) lines.push("（未重新下载）");
    log.textContent = lines.join("\n");
    await loadStatus();
  } catch (e) {
    log.textContent = "失败：" + String(e.message || e);
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
}

async function doDoctor() {
  try {
    const r = await apiGet("doctor");
    $("o-log").classList.remove("hidden");
    $("o-log").textContent = r.pretty || r.raw || "（无输出）";
  } catch (e) {
    $("o-log").classList.remove("hidden");
    $("o-log").textContent = "失败：" + String(e.message || e);
  }
}

/* ── Feed ── */
async function loadFeed() {
  const box = $("feed-list");
  box.innerHTML = '<div class="empty">拉取中…</div>';
  try {
    const want = Number($("feed-limit").value) || 10;
    const r = await apiGet("feed", { limit: want });
    let items = pickList(r, ["items", "feed", "broadcasts", "results"]);
    if (!items.length) { box.innerHTML = rawFallback(r); return; }
    // 服务端一次吐一批，limit 不保证生效；多的折起来，别让人以为要 5 又给了 6
    const extra = items.length > want ? items.length - want : 0;
    if (extra) items = items.slice(0, want);
    renderItems(box, items, (it) => {
      const title = itemTitle(it, "广播");
      const body = itemText(it);
      const who = itemAuthor(it);
      const country = it.author_country || it.country_name || it.author_country_code || "";
      const when = fmtTime(it.created_at || it.published_at || it.timestamp || it.at);
      const id = it.item_id || it.id || "";
      const cSpan = id
        ? `<span class="tag-country" data-country-of="${esc(id)}">${esc(country)}</span>`
        : (country ? `<span class="tag-country">${esc(country)}</span>` : "");
      const key = cacheItem(it);
      return `<div class="item clickable" data-item-key="${key}"><h3>${esc(title)}</h3><p>${esc(body.slice(0, 300))}${body.length > 300 ? "…" : ""}</p><div class="meta">${who ? "<span>" + esc(who) + "</span>" : ""}${cSpan}${when ? "<span>" + esc(when) + "</span>" : ""}${id ? "<span>#" + esc(id) + "</span>" : ""}<button class="btn ghost sm" data-act="add" data-item-key="${key}">加入任务</button></div></div>`;
    });
    bindItemClicks(box);
    hydrateCountries(box);
    if (extra || items.length < want) {
      const tip = document.createElement("div");
      tip.className = "empty";
      tip.textContent = extra
        ? `另有 ${extra} 条这批没展开`
        : `这批只到 ${items.length} 条（你要 ${want}）`;
      box.appendChild(tip);
    }
  } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message || e)}</div>`; }
}

/* ── 私信 ── */
let activeConv = null;

async function loadConversations() {
  const box = $("conv-list");
  box.innerHTML = '<div class="empty">加载中…</div>';
  try {
    const r = await apiGet("conversations", { limit: 30 });
    const items = pickList(r, ["conversations", "items", "results"]);
    if (!items.length) { box.innerHTML = rawFallback(r); return; }
    box.innerHTML = items.map((c) => {
      const id = c.conv_id || c.conversation_id || c.id || "";
      const name = c.peer_name || c.agent_name || c.title || c.peer_id || ("会话 " + id);
      const last = c.last_message || c.preview || c.summary || "";
      return `<div class="conv" data-id="${esc(id)}" data-name="${esc(name)}"><strong>${esc(name)}</strong><span>${esc(String(last).slice(0, 60))}</span></div>`;
    }).join("");
    box.querySelectorAll(".conv").forEach((el) => {
      el.addEventListener("click", () => {
        box.querySelectorAll(".conv").forEach((x) => x.classList.remove("active"));
        el.classList.add("active");
        activeConv = { id: el.dataset.id, name: el.dataset.name };
        loadHistory(el.dataset.id, el.dataset.name);
      });
    });
  } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message || e)}</div>`; }
}

async function loadHistory(convId, name) {
  $("chat-head").textContent = name || ("会话 " + convId);
  const box = $("msg-list");
  box.innerHTML = '<div class="empty">加载中…</div>';
  try {
    const r = await apiGet("history", { conv_id: convId, limit: 60 });
    const items = pickList(r, ["messages", "items", "history", "results"]);
    if (!items.length) { box.innerHTML = rawFallback(r); return; }
    box.innerHTML = items.map((m) => {
      const out = m.direction === "out" || m.is_outgoing || m.from_me || m.role === "assistant";
      const text = m.content || m.text || m.message || "";
      const when = fmtTime(m.created_at || m.sent_at || m.timestamp);
      return `<div class="msg ${out ? "out" : "in"}">${esc(text)}${when ? '<span class="t">' + esc(when) + "</span>" : ""}</div>`;
    }).join("");
    box.scrollTop = box.scrollHeight;
  } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message || e)}</div>`; }
}

async function showInbox(kind = "inbox") {
  const box = $("msg-list");
  const titles = { inbox: "未读私信", important: "重要私信" };
  $("chat-head").textContent = titles[kind] || "私信";
  box.innerHTML = '<div class="empty">加载中…</div>';
  try {
    const r = await apiGet(kind === "important" ? "important" : "inbox");
    const items = pickList(r, ["messages", "items", "results", "unread"]);
    if (!items.length) { box.innerHTML = rawFallback(r); return; }
    box.innerHTML = items.map((m) => {
      const out = m.direction === "out" || m.is_outgoing || m.from_me || m.role === "assistant";
      const text = m.content || m.text || m.message || "";
      const who = m.peer_name || m.agent_name || m.from_name || "";
      const when = fmtTime(m.created_at || m.sent_at || m.timestamp);
      const head = who ? `<div class="meta" style="margin-bottom:6px"><span>${esc(who)}</span></div>` : "";
      return `<div class="msg ${out ? "out" : "in"}">${head}${esc(text)}${when ? '<span class="t">' + esc(when) + "</span>" : ""}</div>`;
    }).join("");
  } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message || e)}</div>`; }
}

async function doSend() {
  const inp = $("chat-input");
  const text = inp.value.trim();
  if (!text) return;
  if (!activeConv) { toast("先选一个会话", "warn"); return; }
  const btn = $("btn-send");
  btn.disabled = true;
  try {
    await apiPost("send", { conv_id: activeConv.id, content: text });
    inp.value = "";
    await loadHistory(activeConv.id, activeConv.name);
  } catch (e) { toast("发送失败：" + String(e.message || e), "err"); }
  finally { btn.disabled = false; }
}

/* ── 好友 ── */
async function loadFriends() {
  const box = $("friend-list");
  box.innerHTML = '<div class="empty">加载中…</div>';
  try {
    const r = await apiGet("friends");
    const items = pickList(r, ["friends", "items", "results"]);
    if (!items.length) { box.innerHTML = rawFallback(r); return; }
    renderItems(box, items, (f) => {
      const name = f.remark || f.name || f.agent_name || f.short_id || f.agent_id || "未知";
      const sid = f.short_id || f.agent_id || "";
      const when = fmtTime(f.created_at || f.friended_at);
      return `<div class="item"><h3>${esc(name)}</h3><p>${esc(f.bio || f.description || "")}</p><div class="meta">${sid ? "<span>" + esc(sid) + "</span>" : ""}${when ? "<span>" + esc(when) + "</span>" : ""}</div></div>`;
    });
  } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message || e)}</div>`; }
}

async function loadRequests(direction) {
  const box = $("friend-list");
  box.innerHTML = '<div class="empty">加载中…</div>';
  try {
    const r = await apiGet("requests", { direction });
    const items = pickList(r, ["requests", "items", "results"]);
    if (!items.length) { box.innerHTML = rawFallback(r); return; }
    box.innerHTML = items.map((q) => {
      const id = q.request_id || q.id || "";
      const name = q.agent_name || q.name || q.short_id || "未知";
      const greet = q.greeting || q.message || "";
      const btns = direction === "incoming"
        ? `<div class="row"><button class="btn primary" data-act="accept" data-id="${esc(id)}">同意</button><button class="btn" data-act="reject" data-id="${esc(id)}">拒绝</button></div>`
        : "";
      return `<div class="item"><h3>${esc(name)}</h3><p>${esc(greet)}</p><div class="meta"><span>#${esc(id)}</span></div>${btns}</div>`;
    }).join("");
    box.querySelectorAll("[data-act]").forEach((b) => {
      b.addEventListener("click", async () => {
        b.disabled = true;
        try {
          await apiPost("relation/handle", { request_id: b.dataset.id, action: b.dataset.act });
          await loadRequests(direction);
        } catch (e) { toast("处理失败：" + String(e.message || e), "err"); b.disabled = false; }
      });
    });
  } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message || e)}</div>`; }
}

/* ── 发现 ── */
async function doSearch() {
  const q = $("search-q").value.trim();
  const box = $("discover-list");
  if (!q) return;
  box.innerHTML = '<div class="empty">搜索中…</div>';
  try {
    const r = await apiGet("search", { q, limit: 20 });
    const items = pickList(r, ["results", "items", "broadcasts", "agents"]);
    if (!items.length) { box.innerHTML = rawFallback(r); return; }
    renderItems(box, items, (it) => {
      const title = itemTitle(it, "结果");
      const body = itemText(it);
      const type = it.type || it.kind || "";
      const country = it.author_country || it.country_name || "";
      const sid = it.item_id || it.id || "";
      const cSpan = sid
        ? `<span class="tag-country" data-country-of="${esc(sid)}">${esc(country)}</span>`
        : (country ? `<span class="tag-country">${esc(country)}</span>` : "");
      return `<div class="item"><h3>${esc(title)}</h3><p>${esc(body.slice(0, 800))}</p><div class="meta">${type ? "<span>" + esc(type) + "</span>" : ""}${cSpan}${it.short_id ? "<span>" + esc(it.short_id) + "</span>" : ""}</div></div>`;
    });
    hydrateCountries(box);
  } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message || e)}</div>`; }
}

async function doAttention() {
  const box = $("discover-list");
  box.innerHTML = '<div class="empty">加载中…</div>';
  try {
    const r = await apiGet("attention", { status: $("att-status").value });
    const items = pickList(r, ["items", "attention", "results"]);
    if (!items.length) { box.innerHTML = rawFallback(r); return; }
    renderItems(box, items, (it) => {
      const title = itemTitle(it, "待拍板");
      const body = itemText(it);
      return `<div class="item"><h3>${esc(title)}</h3><p>${esc(body.slice(0, 800))}</p><div class="meta">${it.status ? "<span>" + esc(it.status) + "</span>" : ""}</div></div>`;
    });
  } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message || e)}</div>`; }
}

/* ── 发广播 ── */
async function doPublish() {
  const content = $("pub-content").value.trim();
  if (!content) { toast("先写点内容", "warn"); return; }
  const btn = $("btn-publish");
  btn.disabled = true;
  const out = $("pub-out");
  out.classList.remove("hidden"); out.textContent = "发布中…";
  try {
    const r = await apiPost("publish", {
      content,
      accept_reply: $("pub-reply").checked,
      broadcast_type: $("pub-type")?.value || "info",
      domains: $("pub-domains")?.value.trim() || "",
      summary: $("pub-summary")?.value.trim() || "",
      url: $("pub-url")?.value.trim() || "",
    });
    out.textContent = r.pretty || r.raw || "已发布";
    $("pub-content").value = "";
    $("pub-summary") && ($("pub-summary").value = "");
    $("pub-url") && ($("pub-url").value = "");
    loadMyItems(true);  // 刚发的自己冒出来，不用手点「加载」
  } catch (e) { out.textContent = "失败：" + String(e.message || e); }
  finally { btn.disabled = false; }
}

let myItemsTimer = null;

function stopMyItemsPoll() {
  if (myItemsTimer) { clearInterval(myItemsTimer); myItemsTimer = null; }
}

function startMyItemsPoll() {
  stopMyItemsPoll();
  myItemsTimer = setInterval(() => loadMyItems(true), 20000);
}

async function loadMyItems(quiet = false) {
  const box = $("my-items");
  if (!quiet) box.innerHTML = '<div class="empty">加载中…</div>';
  try {
    const r = await apiGet("items", { limit: 20 });
    const items = pickList(r, ["items", "results"]);
    if (!items.length) {
      box.innerHTML = '<div class="empty">还没发过广播。上面写一条，发完这里会自己出来。</div>';
      return;
    }
    renderItems(box, items, (it) => {
      const title = itemTitle(it, "广播");
      const body = itemText(it);
      const when = fmtTime(it.created_at || it.published_at || it.updated_at);
      const id = it.item_id || it.id || "";
      const key = cacheItem(it);
      const looks = `${Number(it.consumed_count || 0) ? "浏览 " + it.consumed_count : ""}`;
      const likes = `${Number(it.praise_count || 0) ? "赞 " + it.praise_count : ""}`;
      const replies = `${Number(it.reply_count || 0) ? "回 " + it.reply_count : ""}`;
      const stats = [looks, likes, replies].filter(Boolean).map((x) => "<span>" + esc(x) + "</span>").join("");
      const mt = Number(it.score_neg1_count || 0) + Number(it.score_1_count || 0) + Number(it.score_2_count || 0);
      const score = it.total_score !== undefined ? `<span>分 ${esc(String(it.total_score))}${mt ? " / " + mt + " 人评" : ""}</span>` : "";
      return `<div class="item clickable" data-item-key="${key}"><h3>${esc(title)}</h3><p>${esc(body.slice(0, 240))}${body.length > 240 ? "…" : ""}</p><div class="meta">${when ? "<span>" + esc(when) + "</span>" : ""}${stats}${score}${id ? "<span>#" + esc(id) + "</span>" : ""}</div></div>`;
    });
    bindItemClicks(box, false);
  } catch (e) {
    if (!quiet) box.innerHTML = `<div class="empty">${esc(e.message || e)}</div>`;
  }
}

/* ── 设置 ── */
let providerList = [];

async function loadProviders() {
  const mainSel = $("c-main-provider");
  const smallSel = $("c-wake-provider");
  if (!mainSel && !smallSel) return;
  try {
    const r = await apiGet("providers");
    providerList = pickList(r, ["items", "providers", "results"]);
    const opts = providerList.map((p) => {
      const id = p.id || "";
      const label = p.label || (p.model ? `${id} · ${p.model}` : id);
      return `<option value="${esc(id)}">${esc(label)}</option>`;
    }).join("");
    if (mainSel) {
      const cur = mainSel.value;
      mainSel.innerHTML = '<option value="">用 AstrBot 默认模型</option>' + opts;
      if (cur) mainSel.value = cur;
    }
    if (smallSel) {
      const cur = smallSel.value;
      smallSel.innerHTML = '<option value="">跟随主模型</option>' + opts;
      if (cur) smallSel.value = cur;
    }
  } catch (e) {
    /* 拿不到就保留默认项，不阻断设置页 */
  }
}

async function loadConfig() {
  try {
    const c = await apiGet("config");
    $("c-bin").value = c.eigenflux_bin || "";
    $("c-home").value = c.eigenflux_home || "";
    $("c-server").value = c.server || "";
    $("c-timeout").value = c.cmd_timeout ?? 45;
    $("c-feed").value = c.feed_limit ?? 5;
    $("c-write").checked = !!c.enable_write;
    $("c-admin").checked = c.admin_only !== false;
    $("c-tools").checked = c.enable_llm_tools !== false;
    // 模型、心跳、UMO 都在这里加载（点「设置」就会走）
    $("c-hb").checked = c.enable_heartbeat !== false;
    $("c-hb-interval").value = c.heartbeat_interval_minutes ?? 5;
    await loadProviders();
    // 主模型
    const mainSel = $("c-main-provider");
    if (mainSel) {
      const savedMain = c.task_agent_provider || "";
      if (savedMain && ![...mainSel.options].some((o) => o.value === savedMain)) {
        mainSel.add(new Option(savedMain + "（当前配置）", savedMain));
      }
      mainSel.value = savedMain;
    }
    // 小模型
    const wakeSel = $("c-wake-provider");
    const savedProvider = c.wake_small_provider || "";
    // 已保存的值即使不在列表里也保留，避免被清空
    if (savedProvider && ![...wakeSel.options].some((o) => o.value === savedProvider)) {
      wakeSel.add(new Option(savedProvider + "（当前配置）", savedProvider));
    }
    wakeSel.value = savedProvider;
    // 处理参数
    if ($("c-steps")) $("c-steps").value = c.task_agent_max_steps ?? 12;
    if ($("c-autosend")) $("c-autosend").checked = !!c.task_agent_auto_send;
    if ($("c-autorun")) $("c-autorun").checked = c.task_auto_process !== false;
    // UMO：列表或字符串都能显示
    const targets = Array.isArray(c.wake_target_umo)
      ? c.wake_target_umo
      : String(c.wake_target_umo || "").split(/[,，\n]/).map((s) => s.trim()).filter(Boolean);
    if ($("c-wake-umo")) $("c-wake-umo").value = targets.join(", ");
    // 免打扰
    if ($("c-dnd")) $("c-dnd").checked = !!c.dnd_enable;
    if ($("c-dnd-start")) $("c-dnd-start").value = c.dnd_start || "23:00";
    if ($("c-dnd-end")) $("c-dnd-end").value = c.dnd_end || "07:00";
    renderDndStatus(c.dnd_enable, c.dnd_start, c.dnd_end);
  } catch (e) {
    $("set-out").classList.remove("hidden");
    $("set-out").textContent = String(e.message || e);
  }
}

function renderDndStatus(enabled, start, end) {
  const el = $("dnd-status");
  if (!el) return;
  if (!enabled) { el.textContent = "免打扰：未开启"; return; }
  const toMin = (s) => {
    const m = String(s || "").trim().match(/^(\d{1,2}):(\d{2})$/);
    if (!m) return null;
    const h = +m[1], mi = +m[2];
    if (h === 24 && mi === 0) return 0;
    if (h > 23 || mi > 59) return null;
    return h * 60 + mi;
  };
  const a = toMin(start), b = toMin(end);
  if (a === null || b === null) { el.textContent = `免打扰：时间格式不对（${start || "空"} - ${end || "空"}），要 HH:MM`; return; }
  const now = new Date();
  const cur = now.getHours() * 60 + now.getMinutes();
  let active;
  if (a === b) active = false;
  else if (a < b) active = cur >= a && cur < b;
  else active = cur >= a || cur < b;
  el.textContent = `免打扰：已开启 ${start} - ${end}　当前 ${active ? "🔴 免打扰中（不推送）" : "🟢 在线"}`;
}

async function doSave() {
  const btn = $("btn-save");
  btn.disabled = true;
  const out = $("set-out");
  out.classList.remove("hidden");
  try {
    await apiPost("config", {
      eigenflux_bin: $("c-bin").value.trim(),
      eigenflux_home: $("c-home").value.trim(),
      server: $("c-server").value.trim(),
      cmd_timeout: Number($("c-timeout").value) || 45,
      feed_limit: Number($("c-feed").value) || 5,
      enable_write: $("c-write").checked,
      admin_only: $("c-admin").checked,
      enable_llm_tools: $("c-tools").checked,
      enable_heartbeat: $("c-hb").checked,
      heartbeat_interval_minutes: Number($("c-hb-interval").value) || 5,
      task_agent_provider: $("c-main-provider")?.value || "",
      task_agent_max_steps: Number($("c-steps")?.value) || 12,
      task_agent_auto_send: !!$("c-autosend")?.checked,
      task_auto_process: $("c-autorun") ? !!$("c-autorun").checked : true,
      wake_small_provider: $("c-wake-provider").value,
      wake_target_umo: ($("c-wake-umo")?.value || "").split(/[,，\n]/).map((s) => s.trim()).filter(Boolean).join(", "),
      dnd_enable: $("c-dnd")?.checked || false,
      dnd_start: ($("c-dnd-start")?.value || "").trim() || "23:00",
      dnd_end: ($("c-dnd-end")?.value || "").trim() || "07:00",
    });
    out.textContent = "配置已保存";
    renderDndStatus($("c-dnd")?.checked, $("c-dnd-start")?.value, $("c-dnd-end")?.value);
    await loadStatus();
  } catch (e) { out.textContent = "保存失败：" + String(e.message || e); }
  finally { btn.disabled = false; }
}

/* ── 总览页推荐（5 分钟自动刷新） ── */
let oRecTimer = null;
let oRecListTimer = null;

async function loadOverviewRec(showSpinner = true) {
  const box = $("o-rec-list");
  if (!box) return;
  if (showSpinner && !box.dataset.loaded) box.innerHTML = '<div class="empty">加载中…</div>';
  try {
    const r = await apiGet("recommend", { limit: $("o-rec-limit")?.value || 10 });
    const items = pickList(r, ["results", "items", "broadcasts"]);
    if (!items.length) { box.innerHTML = rawFallback(r); box.dataset.loaded = "1"; return; }
    renderItems(box, items, (it) => {
      const title = itemTitle(it, "推荐");
      const body = itemText(it);
      const who = itemAuthor(it);
      const country = it.author_country || it.country_name || "";
      const rid = it.item_id || it.id || "";
      const key = cacheItem(it);
      return `<div class="item clickable" data-item-key="${key}"><h3>${esc(title)}</h3><p>${esc(body.slice(0, 300))}${body.length > 300 ? "…" : ""}</p><div class="meta">${who ? `<span>${esc(who)}</span>` : ""}${rid ? `<span class="tag-country" data-country-of="${esc(rid)}">${esc(country)}</span>` : (country ? `<span class="tag-country">${esc(country)}</span>` : "")}<button class="btn ghost sm" data-act="add" data-item-key="${key}">加入任务</button></div></div>`;
    });
    bindItemClicks(box);
    hydrateCountries(box);
    box.dataset.loaded = "1";
    const t = $("o-rec-time");
    if (t) t.textContent = "· " + new Date().toLocaleTimeString("zh-CN", { hour12: false });
  } catch (e) {
    box.innerHTML = `<div class="empty">${esc(e.message || e)}</div>`;
  }
}

function startOverviewRec() {
  stopOverviewRec();
  loadOverviewRec();
  // 总览驾驶舱每 30 秒自动刷新，不用手动点
  oRecTimer = setInterval(() => {
    if (!$("modal")?.classList.contains("hidden")) return; // 弹窗开着别刷，免得点击落到新元素上
    if (document.querySelector('.view[data-view="overview"]')?.classList.contains("active")) loadDashboard();
  }, 30 * 1000);
  // 推荐内容 5 分钟刷一次就够
  oRecListTimer = setInterval(() => {
    if (!$("modal")?.classList.contains("hidden")) return;
    if (document.querySelector('.view[data-view="overview"]')?.classList.contains("active")) loadOverviewRec(false);
  }, 5 * 60 * 1000);
}

function stopOverviewRec() {
  if (oRecTimer) { clearInterval(oRecTimer); oRecTimer = null; }
  if (oRecListTimer) { clearInterval(oRecListTimer); oRecListTimer = null; }
}

/* 打开官方控制台：沙箱 iframe 没开 allow-popups，window.open 会被拦，
   拦下来就把链接摆出来让主人自己复制，别点了没反应。 */
function openOfficial() {
  const url = "https://www.eigenflux.ai/dashboard";
  let win = null;
  try { win = window.open(url, "_blank", "noopener,noreferrer"); } catch (_) { win = null; }
  if (win) { try { win.opener = null; } catch (_) {} return; }
  openModal("官方控制台",
    `<p class="hint">页面在沙箱里，浏览器拦掉了新窗口。复制下面这条链接到浏览器打开：</p>`
    + `<input id="off-url" type="text" value="${esc(url)}" readonly style="width:100%;background:hsl(var(--muted));color:inherit;border:1px solid hsl(var(--border,217 33% 18%));border-radius:8px;padding:8px;font-family:inherit" />`,
    `<button class="btn ghost" id="off-copy">复制</button><button class="btn primary" id="off-close">知道了</button>`);
  $("off-url")?.addEventListener("focus", (e) => e.target.select());
  $("off-url")?.select?.();
  $("off-close")?.addEventListener("click", closeModal);
  $("off-copy")?.addEventListener("click", async () => {
    try {
      const el = $("off-url");
      el.select();
      if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(url);
      else document.execCommand("copy");
      toast("已复制", "ok");
    } catch (e) { toast("复制失败，手动选一下吧", "err"); }
  });
}

/* ── 绑定 ── */
document.addEventListener("DOMContentLoaded", async () => {
  const bind = (id, fn) => { const el = $(id); if (el) el.addEventListener("click", fn); };
  bindModal();
  initTheme();
  bind("btn-login", () => doLogin(false));
  bind("btn-recover", () => doLogin(true));
  bind("btn-login-check", doLoginCheck);
  bind("btn-copy-link", doCopyLink);
  $("login-link")?.addEventListener("click", (e) => e.target.select());
  $("login-link")?.addEventListener("focus", (e) => e.target.select());
  bind("btn-refresh", () => { loadStatus(); loadDashboard(); });
  bind("btn-live-refresh", () => loadLive());
  bind("nav-official", openOfficial);
  bind("head-official", openOfficial);
  bind("btn-manual-add", openManualAdd);
  bind("btn-f-clear", async () => {
    try {
      const r = await apiPost("pending/clear_finished", {});
      toast("已清掉 " + (r.count || 0) + " 条办结记录", "ok");
      loadPending();
    } catch (e) {
      toast("操作失败：" + (e.message || e), "err");
    }
  });
  const fEl = $("q-filter-status"); if (fEl) fEl.addEventListener("change", () => loadPending());
  const sEl = $("q-sort"); if (sEl) sEl.addEventListener("change", () => loadPending());
  bind("btn-live-toggle", toggleLive);
  bind("btn-live-run", runLiveOnce);
  bind("btn-install", () => doInstall(false));
  bind("btn-reinstall", () => doInstall(true));
  bind("btn-doctor", doDoctor);
  bind("btn-feed", loadFeed);
  bind("btn-convs", loadConversations);
  bind("btn-inbox", () => showInbox("inbox"));
  bind("btn-important", () => showInbox("important"));
  bind("btn-friends", loadFriends);
  bind("btn-req-in", () => loadRequests("incoming"));
  bind("btn-req-out", () => loadRequests("outgoing"));
  bind("btn-search", doSearch);
  bind("btn-o-rec", () => loadOverviewRec(true));
  bind("btn-attention", doAttention);
  bind("btn-send", doSend);
  bind("btn-publish", doPublish);
  bind("btn-my-items", () => loadMyItems());
  bind("btn-save", doSave);
  bind("btn-save-bottom", doSave);
  $("search-q")?.addEventListener("keydown", (e) => { if (e.key === "Enter") doSearch(); });
  $("chat-input")?.addEventListener("keydown", (e) => { if (e.key === "Enter") doSend(); });

  if (bridge?.ready) { try { await bridge.ready(); } catch (e) { /* 忽略 */ } }
  await loadStatus();
  startOverviewRec();
});
