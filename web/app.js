/* 旅迹 · 前端交互(原生 JS,无依赖) */
"use strict";

// ---------- 工具 ----------
const $ = (id) => document.getElementById(id);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
  );

function toast(msg, ms = 3500) {
  const t = $("toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(t._timer);
  t._timer = setTimeout(() => (t.hidden = true), ms);
}

function showView(name) {
  ["form", "chat", "progress", "result"].forEach((v) => {
    $("view-" + v).hidden = v !== name;
  });
  // 表单/对话两种模式与顶栏 tab 联动
  if (name === "form" || name === "chat") {
    $("tabForm").classList.toggle("active", name === "form");
    $("tabChat").classList.toggle("active", name === "chat");
  }
  window.scrollTo({ top: 0 });
}

// ---------- 表单状态 ----------
const destinations = [];

// 目的地 tag 输入
const destTags = $("destTags");
const destInput = $("destInput");

function renderDestTags() {
  destTags.querySelectorAll(".tag").forEach((el) => el.remove());
  destinations.forEach((d, i) => {
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.innerHTML = `${esc(d)}<button type="button" aria-label="删除">×</button>`;
    tag.querySelector("button").onclick = () => {
      destinations.splice(i, 1);
      renderDestTags();
    };
    destTags.insertBefore(tag, destInput);
  });
}

function addDestination() {
  const v = destInput.value.trim().replace(/[,,]$/, "");
  if (v && !destinations.includes(v)) {
    destinations.push(v);
    renderDestTags();
  }
  destInput.value = "";
  $("destErr").hidden = destinations.length > 0;
}

destInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === "," || e.key === ",") {
    e.preventDefault();
    addDestination();
  } else if (e.key === "Backspace" && !destInput.value && destinations.length) {
    destinations.pop();
    renderDestTags();
  }
});
destInput.addEventListener("blur", addDestination);
destTags.addEventListener("click", () => destInput.focus());

// 返回地 = 出发地
const sameReturn = $("sameReturn");
const returnTo = $("returnTo");
const departure = $("departure");
sameReturn.addEventListener("change", () => {
  returnTo.disabled = sameReturn.checked;
  if (sameReturn.checked) returnTo.value = departure.value;
});
departure.addEventListener("input", () => {
  if (sameReturn.checked) returnTo.value = departure.value;
});

// 快捷 chips
function pressChip(group, btn) {
  group.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", b === btn ? "true" : "false"));
}
$("budgetChips").addEventListener("click", (e) => {
  if (e.target.dataset.v) {
    $("budget").value = e.target.dataset.v;
    pressChip($("budgetChips"), e.target);
  }
});
$("dayChips").addEventListener("click", (e) => {
  if (e.target.dataset.v) {
    $("days").value = e.target.dataset.v;
    pressChip($("dayChips"), e.target);
  }
});
$("travelerChips").addEventListener("click", (e) => {
  if (e.target.dataset.v) {
    $("travelers").value = e.target.dataset.v;
    pressChip($("travelerChips"), e.target);
  }
});
// 出游类型单选,再点一次取消
$("tripTypeChips").addEventListener("click", (e) => {
  if (e.target.tagName !== "BUTTON") return;
  const wasOn = e.target.classList.contains("active");
  $("tripTypeChips").querySelectorAll("button").forEach((b) => {
    b.classList.remove("active");
    b.setAttribute("aria-pressed", "false");
  });
  if (!wasOn) {
    e.target.classList.add("active");
    e.target.setAttribute("aria-pressed", "true");
  }
});
$("prefChips").addEventListener("click", (e) => {
  if (e.target.tagName === "BUTTON") {
    const on = e.target.classList.toggle("active");
    e.target.setAttribute("aria-pressed", on ? "true" : "false");
  }
});

function collectRequest() {
  const prefs = [...$("prefChips").querySelectorAll("button.active")].map(
    (b) => b.textContent
  );
  const extra = $("prefText").value.trim();
  if (extra) prefs.push(extra);
  const req = {
    departure: departure.value.trim(),
    destinations: [...destinations],
    return_to: (sameReturn.checked ? departure.value : returnTo.value).trim(),
    budget: parseFloat($("budget").value),
    days: parseInt($("days").value, 10),
    travelers: parseInt($("travelers").value, 10) || 1,
    preferences: prefs.join("、"),
  };
  const tripType = $("tripTypeChips").querySelector("button.active");
  if (tripType) req.trip_type = tripType.textContent;
  const d = $("startDate").value;
  if (d) req.start_date = d;
  return req;
}

function validate(req) {
  let ok = true;
  $("depErr").hidden = !!req.departure || (ok = false);
  $("destErr").hidden = req.destinations.length > 0 || (ok = false);
  $("budgetErr").hidden = (req.budget > 0) || (ok = false);
  $("daysErr").hidden = (req.days >= 1) || (ok = false);
  if (!req.return_to) req.return_to = req.departure;
  return ok;
}

// ---------- 生成流程(SSE)----------
let es = null;
let elapsedTimer = null;
let hintTimer = null;
const waitHosts = [];   // 已收到的来源域名,供等待提示轮换
let startTs = 0;
let lastReq = null;
let genBackView = "form";

const STEP_ORDER = ["queries", "search", "llm", "done"];

function setStep(stage) {
  // queries 生成即完成第一步;search/rail 阶段第二步;llm 第三步;done 全部完成
  const map = { queries: 1, search_done: 1, rail_done: 1, llm_start: 2, done: 3 };
  const idx = map[stage];
  if (idx === undefined) return;
  $("steps").querySelectorAll("li").forEach((li, i) => {
    li.classList.toggle("done", i < idx);
    li.classList.toggle("active", i === idx && stage !== "done");
    if (stage === "done") li.classList.add("done");
  });
}

function addFeed(title, url) {
  const feed = $("sourceFeed");
  const li = document.createElement("li");
  let host = "";
  try { host = new URL(url).hostname.replace(/^www\./, ""); } catch {}
  if (host && !waitHosts.includes(host)) waitHosts.push(host);
  li.innerHTML = `<span class="src-title">${esc(title)}</span><span class="src-host">${esc(host)}</span>`;
  feed.appendChild(li);
  feed.scrollTop = feed.scrollHeight;
  $("feedCount").textContent = `(${feed.children.length})`;
}

// 等待提示:每 3s 用已收到的来源域名轮换一条,缓解等待焦虑
function startWaitHints() {
  waitHosts.length = 0;
  const el = $("waitHint");
  el.textContent = "正在为你搜集全网攻略…";
  el.hidden = false;
  hintTimer = setInterval(() => {
    if (waitHosts.length) {
      const host = waitHosts[Math.floor(Math.random() * waitHosts.length)];
      el.textContent = `正在浏览 ${host} 的攻略…`;
    }
  }, 3000);
}

function stopWaitHints() {
  clearInterval(hintTimer);
  hintTimer = null;
  $("waitHint").hidden = true;
}

$("planForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const req = collectRequest();
  if (!validate(req)) return;
  startGeneration(req);
});

// 失败后可直接重发上一次请求
$("retryBtn").addEventListener("click", () => {
  if (lastReq) startGeneration(lastReq);
});

function showRetry() {
  $("retryBtn").hidden = !lastReq;
}

async function createPlanTask(req) {
  const resp = await fetch("/api/v1/plan/tasks", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    throw new Error(err.detail || `请求失败(${resp.status})`);
  }
  return (await resp.json()).task_id;
}

// 公共生成流程:创建任务 → 进度视图 → SSE 订阅 → 结果视图
// opts.backView:失败/取消后返回的视图(表单模式为 form,对话模式为 chat)
// opts.createTask:自定义任务创建(对话模式走 /chat/sessions/{sid}/plan)
// opts.onFail:任务创建失败回调
async function startGeneration(req, opts = {}) {
  lastReq = req;
  const backView = opts.backView || "form";
  genBackView = backView;
  if (backView === "form") $("retryBtn").hidden = true;

  let taskId;
  try {
    taskId = await (opts.createTask ? opts.createTask() : createPlanTask(req));
  } catch (err) {
    toast(err.message || "无法创建任务,请检查服务是否启动");
    if (opts.onFail) opts.onFail();
    return;
  }

  // 进入进度视图
  $("sourceFeed").innerHTML = "";
  $("feedCount").textContent = "";
  setStep("queries");
  showView("progress");
  startTs = Date.now();
  elapsedTimer = setInterval(() => {
    const s = Math.floor((Date.now() - startTs) / 1000);
    $("elapsed").textContent =
      String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
  }, 1000);
  startWaitHints();

  es = new EventSource(`/api/v1/plan/tasks/${taskId}/events`);
  es.addEventListener("stage", (ev) => {
    const d = JSON.parse(ev.data);
    setStep(d.stage);
    if (d.stage === "rail_done") addFeed("12306 票价查询完成", "");
  });
  es.addEventListener("source", (ev) => {
    const d = JSON.parse(ev.data);
    addFeed(d.title, d.url);
  });
  es.addEventListener("done", (ev) => {
    const d = JSON.parse(ev.data);
    finish();
    setStep("done");
    saveHistory(lastReq, d.plan);
    renderResult(lastReq, d.plan);
    showView("result");
  });
  es.addEventListener("error", (ev) => {
    finish();
    let msg = "生成失败";
    try { msg = JSON.parse(ev.data).message || msg; } catch {}
    toast(msg, 5000);
    showView(backView);
    if (backView === "form") showRetry();
  });
  es.onerror = () => {
    finish();
    toast("连接中断,请重试", 5000);
    showView(backView);
    if (backView === "form") showRetry();
  };
}

$("cancelBtn").addEventListener("click", () => {
  finish();
  toast("已取消");
  showView(genBackView);
});

function finish() {
  if (es) { es.close(); es = null; }
  clearInterval(elapsedTimer);
  stopWaitHints();
}

// ---------- 结果渲染 ----------
const DONUT_COLORS = ["#0d9488", "#14b8a6", "#5eead4", "#f59e0b", "#94a3b8"];

function renderResult(req, plan) {
  // 概要
  const reqLine =
    `${esc(req.departure)} → ${esc(req.destinations.join("、"))} → ${esc(req.return_to)}` +
    ` · ${req.days} 天 · ${req.travelers || 1} 人` +
    (req.trip_type ? ` · ${esc(req.trip_type)}` : "") +
    ` · 预算 ¥${req.budget}` +
    (req.preferences ? ` · ${esc(req.preferences)}` : "");
  let summaryHtml = `<div class="req-line">${reqLine}</div><p>${esc(plan.summary)}</p>`;
  // 最佳季节为新增字段,旧结果可能没有,需兼容
  if (plan.best_season) {
    summaryHtml += `<div class="season-line">最佳季节:${esc(plan.best_season)}</div>`;
  }
  if (plan.raw && !plan.itinerary?.length) {
    summaryHtml += `<pre style="white-space:pre-wrap;font-size:13px;margin-top:12px">${esc(plan.raw)}</pre>`;
  }
  $("summaryCard").innerHTML = summaryHtml;

  renderBudget(req, plan.budget_breakdown || []);
  renderRouteMap(plan);
  renderItinerary(plan.itinerary || []);
  renderTips(plan);
  renderSources(plan.sources || []);
}

function renderBudget(req, items) {
  const total = items.reduce((s, b) => s + (b.amount || 0), 0);
  const donut = $("budgetDonut");
  const legend = $("budgetLegend");
  if (!items.length || total <= 0) {
    donut.innerHTML = "";
    legend.innerHTML = "<li>暂无预算数据</li>";
    $("budgetTotal").innerHTML = "";
    return;
  }
  const R = 70, C = 2 * Math.PI * R;
  let offset = 0;
  let circles = `<circle cx="90" cy="90" r="${R}" fill="none" stroke="#e5e7eb" stroke-width="22"/>`;
  items.forEach((b, i) => {
    const frac = b.amount / total;
    const len = Math.max(frac * C - 2, 0.5);
    circles += `<circle cx="90" cy="90" r="${R}" fill="none"
      stroke="${DONUT_COLORS[i % DONUT_COLORS.length]}" stroke-width="22"
      stroke-dasharray="${len} ${C - len}" stroke-dashoffset="${-offset}"
      transform="rotate(-90 90 90)"/>`;
    offset += frac * C;
  });
  donut.innerHTML =
    `<svg width="180" height="180" viewBox="0 0 180 180">${circles}
      <text x="90" y="86" text-anchor="middle" font-size="13" fill="#6b7280">合计</text>
      <text x="90" y="106" text-anchor="middle" font-size="16" font-weight="700" fill="#1f2937">¥${Math.round(total)}</text>
    </svg>`;
  legend.innerHTML = items
    .map((b, i) => {
      const note = b.note ? ` title="${esc(b.note)}"` : "";
      return `<li${note}><span class="dot" style="background:${DONUT_COLORS[i % DONUT_COLORS.length]}"></span>
        ${esc(b.category)}<span class="amt">¥${b.amount}</span></li>`;
    })
    .join("");
  const pct = Math.min((total / req.budget) * 100, 100);
  const over = total > req.budget;
  $("budgetTotal").innerHTML =
    `合计 <b>¥${Math.round(total)}</b> / 预算 ¥${req.budget} — ` +
    `<span class="${over ? "over" : "ok"}">${over ? "超支" : "未超支"}</span>
     <div class="budget-bar"><i style="width:${pct}%;${over ? "background:var(--danger)" : ""}"></i></div>`;
}

// 路线地图卡:静态路线图 + 各段高德导航链接;两者都空则不渲染(兼容旧历史数据)
function renderRouteMap(plan) {
  const card = $("mapCard");
  const box = $("routeMap");
  const img = plan.map_image || "";
  const localImg = plan.local_map_image || "";
  const links = plan.map_links || [];
  if (!img && !localImg && !links.length) {
    card.hidden = true;
    box.innerHTML = "";
    return;
  }
  let html = "";
  // 城际路线图 + 目的地内路线图并列展示
  const mapBlock = (src, caption) => `
    <div class="route-map-block">
      ${caption ? `<div class="route-map-caption">${esc(caption)}</div>` : ""}
      <img class="route-map-img" src="${esc(src)}" alt="${esc(caption || "路线地图")}" referrerpolicy="no-referrer"
        onerror="this.closest('.route-map-block').remove()">
    </div>`;
  if (img) html += mapBlock(img, "城际路线");
  if (localImg) html += mapBlock(localImg, "目的地内路线");
  if (links.length) {
    html += `<div class="chips map-links">` +
      links.map((l) => `<a href="${esc(l.url)}" target="_blank" rel="noopener">${esc(l.label || "导航")}</a>`).join("") +
      `</div>`;
  }
  box.innerHTML = html;
  card.hidden = false;
}

function renderItinerary(days) {
  const box = $("itinerary");
  if (!days.length) {
    box.innerHTML = "<p>暂无行程数据</p>";
    return;
  }
  box.innerHTML = "";
  days.forEach((d, i) => {
    const item = document.createElement("div");
    item.className = "day-item" + (i === 0 ? " open" : "");
    const list = (arr) => (arr || []).map((a) => `<li>${esc(a)}</li>`).join("");
    item.innerHTML = `
      <div class="day-head" role="button" tabindex="0" aria-expanded="${i === 0 ? "true" : "false"}">
        <span class="day-num">D${d.day}</span>
        <span class="day-title">${esc(d.title || `第 ${d.day} 天`)}</span>
        ${d.estimated_cost != null ? `<span class="day-cost">约 ¥${d.estimated_cost}</span>` : ""}
        <span class="day-arrow">▼</span>
      </div>
      <div class="day-body">
        ${d.activities?.length ? `<div class="day-sec"><b>活动安排</b><ul>${list(d.activities)}</ul></div>` : ""}
        ${d.meals?.length ? `<div class="day-sec"><b>餐饮</b><ul>${list(d.meals)}</ul></div>` : ""}
        ${d.accommodation ? `<div class="day-sec"><b>住宿</b><p>${esc(d.accommodation)}</p></div>` : ""}
        ${d.transport ? `<div class="day-sec"><b>交通</b><p>${esc(d.transport)}</p></div>` : ""}
      </div>`;
    const head = item.querySelector(".day-head");
    const toggle = () => {
      const open = item.classList.toggle("open");
      head.setAttribute("aria-expanded", open ? "true" : "false");
    };
    head.onclick = toggle;
    head.onkeydown = (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        toggle();
      }
    };
    box.appendChild(item);
  });
}

function renderTips(plan) {
  const blocks = [
    ["交通建议", plan.transport_tips],
    ["住宿建议", plan.accommodation_tips],
    ["门票与预约", plan.ticket_tips],
    ["美食推荐", plan.food_tips],
    ["必备物品", plan.packing_list],
    ["避坑提示", plan.pitfalls, true],
  ].filter(([, arr]) => arr && arr.length);
  $("tipsCard").innerHTML = blocks.length
    ? `<h3 class="card-title">实用建议</h3><div class="tips-grid">` +
      blocks
        .map(
          ([t, arr, pit]) => `
        <div class="tip-block${pit ? " pitfalls" : ""}">
          <b>${t}</b><ul>${arr.map((a) => `<li>${esc(a)}</li>`).join("")}</ul>
        </div>`
        )
        .join("") +
      `</div>`
    : "";
  $("tipsCard").style.display = blocks.length ? "" : "none";
}

function renderSources(sources) {
  const box = $("sources");
  if (!sources.length) {
    box.innerHTML = "<p>暂无来源</p>";
    return;
  }
  const groups = {};
  sources.forEach((s) => {
    let host = "";
    try { host = new URL(s.url).hostname.replace(/^www\./, ""); } catch { host = "其他"; }
    (groups[host] = groups[host] || []).push(s);
  });
  box.innerHTML = Object.entries(groups)
    .map(
      ([host, list]) => `
    <div class="src-group">
      <div class="src-host-name">${esc(host)} · ${list.length} 篇</div>
      <div class="src-links">
        ${list.map((s) => `<a href="${esc(s.url)}" target="_blank" rel="noopener" title="${esc(s.title)}">${esc(s.title)}</a>`).join("")}
      </div>
    </div>`
    )
    .join("");
}

// ---------- 导出 ----------
function buildMarkdown(req, plan) {
  const L = [];
  L.push(`# ${req.departure} → ${req.destinations.join("、")} ${req.days} 天旅行攻略`);
  L.push("");
  L.push(`> 出发:${req.departure} | 返回:${req.return_to} | 人数:${req.travelers || 1} 人${req.trip_type ? `(${req.trip_type})` : ""} | 预算:¥${req.budget} | 偏好:${req.preferences || "无"}`);
  L.push("");
  L.push(plan.summary || "");
  if (plan.itinerary?.length) {
    L.push("\n## 每日行程\n");
    plan.itinerary.forEach((d) => {
      L.push(`### D${d.day} ${d.title || ""}${d.estimated_cost != null ? `(约 ¥${d.estimated_cost})` : ""}`);
      (d.activities || []).forEach((a) => L.push(`- ${a}`));
      (d.meals || []).forEach((m) => L.push(`- 🍜 ${m}`));
      if (d.accommodation) L.push(`- 住宿:${d.accommodation}`);
      if (d.transport) L.push(`- 交通:${d.transport}`);
      L.push("");
    });
  }
  if (plan.budget_breakdown?.length) {
    L.push("## 预算拆分\n");
    plan.budget_breakdown.forEach((b) => L.push(`- ${b.category}:¥${b.amount}${b.note ? `(${b.note})` : ""}`));
    L.push("");
  }
  if (plan.map_links?.length) {
    L.push("## 路线地图\n");
    plan.map_links.forEach((l) => L.push(`- [${l.label || "导航"}](${l.url})`));
    L.push("");
  }
  const tips = [
    ["交通建议", plan.transport_tips], ["住宿建议", plan.accommodation_tips],
    ["门票与预约", plan.ticket_tips], ["美食推荐", plan.food_tips], ["避坑提示", plan.pitfalls],
  ];
  tips.forEach(([t, arr]) => {
    if (arr?.length) {
      L.push(`## ${t}\n`);
      arr.forEach((a) => L.push(`- ${a}`));
      L.push("");
    }
  });
  if (plan.sources?.length) {
    L.push("## 参考来源\n");
    plan.sources.forEach((s) => L.push(`- [${s.title}](${s.url})`));
  }
  return L.join("\n");
}

function download(filename, text, type = "text/plain") {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: type + ";charset=utf-8" }));
  a.download = filename;
  a.click();
  URL.revokeObjectURL(a.href);
}

let currentPlan = null;

$("copyMdBtn").addEventListener("click", async () => {
  if (!currentPlan) return;
  try {
    await navigator.clipboard.writeText(buildMarkdown(currentPlan.req, currentPlan.plan));
    toast("已复制 Markdown");
  } catch {
    toast("复制失败,请用下载");
  }
});
$("dlMdBtn").addEventListener("click", () => {
  if (currentPlan) download("旅行攻略.md", buildMarkdown(currentPlan.req, currentPlan.plan), "text/markdown");
});
$("dlJsonBtn").addEventListener("click", () => {
  if (currentPlan) download("旅行攻略.json", JSON.stringify(currentPlan.plan, null, 2), "application/json");
});
$("againBtn").addEventListener("click", () => showView("form"));

// 渲染时记录当前结果
const _renderResult = renderResult;
renderResult = function (req, plan) {
  currentPlan = { req, plan };
  _renderResult(req, plan);
};

// ---------- 历史记录 ----------
const HKEY = "tourplan.history";

function saveHistory(req, plan) {
  try {
    const list = JSON.parse(localStorage.getItem(HKEY) || "[]");
    list.unshift({ ts: Date.now(), req, plan });
    localStorage.setItem(HKEY, JSON.stringify(list.slice(0, 10)));
  } catch {}
}

function loadHistory() {
  try { return JSON.parse(localStorage.getItem(HKEY) || "[]"); } catch { return []; }
}

function renderHistory() {
  const list = loadHistory();
  const ul = $("historyList");
  ul.innerHTML = list.length
    ? ""
    : `<div class="history-empty">还没有生成过攻略</div>`;
  list.forEach((h, i) => {
    const li = document.createElement("li");
    const time = new Date(h.ts).toLocaleString("zh-CN", { hour12: false });
    li.innerHTML = `<div class="h-title">${esc(h.req.destinations.join("、"))} · ${h.req.days} 天</div>
      <div class="h-time">${esc(h.req.departure)}出发 · ¥${h.req.budget} · ${time}</div>`;
    li.onclick = () => {
      renderResult(h.req, h.plan);
      showView("result");
      $("historyPanel").hidden = true;
    };
    ul.appendChild(li);
  });
}

$("historyBtn").addEventListener("click", () => {
  renderHistory();
  $("historyPanel").hidden = false;
});
$("historyClose").addEventListener("click", () => ($("historyPanel").hidden = true));
$("historyClear").addEventListener("click", () => {
  localStorage.removeItem(HKEY);
  renderHistory();
});

// ---------- 对话规划模式 ----------
let chatSessionId = null;   // 会话 id,切换 tab 不销毁,切回继续
let chatBusy = false;       // 等待助手回复中,禁止连发
let chatSlotsData = {};     // 最近一次 turn 的 slots

$("tabForm").addEventListener("click", () => showView("form"));
$("tabChat").addEventListener("click", () => {
  showView("chat");
  // 首次进入创建会话并展示 opening,之后切回直接继续
  if (!chatSessionId) startChatSession();
});

function scrollChat() {
  const box = $("chatMessages");
  box.scrollTop = box.scrollHeight;
}

function addMessage(role, text) {
  const row = document.createElement("div");
  row.className = `msg msg-${role}`;
  row.innerHTML = `<div class="bubble">${esc(text)}</div>`;
  $("chatMessages").appendChild(row);
  scrollChat();
  return row;
}

// 新一轮回复前清掉上一轮的快捷 chips 和生成按钮
function clearSuggestions() {
  $("chatMessages").querySelectorAll(".chat-chips, .chat-gen-btn").forEach((el) => el.remove());
}

function showTyping() {
  hideTyping();
  const row = document.createElement("div");
  row.className = "msg msg-assistant";
  row.id = "chatTyping";
  row.innerHTML = `<div class="bubble typing"><i></i><i></i><i></i></div>`;
  $("chatMessages").appendChild(row);
  scrollChat();
}

function hideTyping() {
  const el = $("chatTyping");
  if (el) el.remove();
}

// 对话区顶部的槽位摘要行
function updateChatSlots(slots) {
  if (!slots) return;
  chatSlotsData = slots;
  const parts = [];
  if (slots.departure) parts.push(`出发地 ${esc(slots.departure)}`);
  if (slots.destinations?.length) parts.push(`目的地 ${esc(slots.destinations.join("、"))}`);
  if (slots.days) parts.push(`${slots.days} 天`);
  if (slots.budget) parts.push(`预算 ¥${slots.budget}`);
  if (slots.travelers) parts.push(`${slots.travelers} 人`);
  if (slots.trip_type) parts.push(esc(slots.trip_type));
  if (slots.start_date) parts.push(esc(slots.start_date));
  $("chatSlots").innerHTML = parts.length ? `已确认:${parts.join(" · ")}` : "已确认:—";
}

// 渲染一轮助手回复:气泡 + 快捷 chips + 图片卡片 + (ready 时)生成按钮
function renderTurn(turn) {
  if (!turn) return;
  clearSuggestions();
  const row = addMessage("assistant", turn.reply || "");
  finishTurn(row, turn);
}

// turn 的公共收尾:更新 slots 摘要、渲染 chips / 图片卡片 / 生成按钮
// row 为助手消息节点,正文已在气泡里(流式路径复用同一气泡)
function finishTurn(row, turn) {
  if (!turn) return;
  updateChatSlots(turn.slots);
  renderPlaceCards(row.querySelector(".bubble"), turn.cards);

  const chips = turn.suggested_replies || [];
  if (chips.length) {
    const box = document.createElement("div");
    box.className = "chat-chips";
    chips.forEach((text) => {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = text;
      b.onclick = () => sendChat(text);
      box.appendChild(b);
    });
    row.appendChild(box);
  }

  if (turn.ready) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "primary-btn chat-gen-btn";
    btn.textContent = "开始生成攻略";
    btn.onclick = () => startChatPlan(btn);
    row.appendChild(btn);
  }
  scrollChat();
}

// 推荐地点图片卡:气泡内正文后的横滑卡片条;图片统一走后端代理,失败降级为占位
function renderPlaceCards(bubble, cards) {
  if (!bubble || !cards || !cards.length) return;
  const strip = document.createElement("div");
  strip.className = "place-cards";
  cards.forEach((c) => {
    const card = document.createElement(c.url ? "a" : "div");
    card.className = "place-card";
    if (c.url) {
      card.href = c.url;
      card.target = "_blank";
      card.rel = "noopener";
    }
    if (c.image_url) {
      const img = document.createElement("img");
      // onerror 先挂再设 src,确保加载失败一定能降级为占位卡
      img.onerror = () => img.replaceWith(makeCardPlaceholder(c.title));
      img.referrerPolicy = "no-referrer";
      img.alt = c.title || "";
      img.loading = "lazy";
      img.src = "/api/v1/img?u=" + encodeURIComponent(c.image_url);
      card.appendChild(img);
    } else {
      // image_url 为空:直接渲染渐变占位卡,保证每张卡都有可视块
      card.appendChild(makeCardPlaceholder(c.title));
    }
    const body = document.createElement("div");
    body.className = "place-card-body";
    body.innerHTML =
      `<div class="place-card-title">${esc(c.title)}</div>` +
      (c.subtitle ? `<div class="place-card-sub">${esc(c.subtitle)}</div>` : "");
    card.appendChild(body);
    strip.appendChild(card);
  });
  bubble.appendChild(strip);
}

// 无图/加载失败时的占位卡:旅行绿渐变 + 地点名白字
function makeCardPlaceholder(title) {
  const ph = document.createElement("div");
  ph.className = "place-card-ph";
  ph.textContent = title || "";
  return ph;
}

async function startChatSession() {
  showTyping();
  try {
    const resp = await fetch("/api/v1/chat/sessions", { method: "POST" });
    if (!resp.ok) throw new Error(`创建会话失败(${resp.status})`);
    const data = await resp.json();
    chatSessionId = data.session_id;
    hideTyping();
    renderTurn(data.turn);
  } catch (err) {
    hideTyping();
    toast(err.message || "无法创建对话会话,请检查服务是否启动");
  }
}

// 流式发送:SSE 逐 token 渲染,turn 事件收尾;error 事件提示并移除空气泡
function sendChat(text) {
  text = String(text || "").trim();
  if (!text || chatBusy || !chatSessionId) return;
  chatBusy = true;
  $("chatInput").value = "";
  clearSuggestions();
  addMessage("user", text);

  // 先放一个带闪烁光标的空助手气泡,token 到达后逐字追加
  const row = addMessage("assistant", "");
  const bubble = row.querySelector(".bubble");
  bubble.classList.add("streaming");
  let streamed = "";
  let settled = false;

  const stream = new EventSource(
    `/api/v1/chat/sessions/${chatSessionId}/stream?message=${encodeURIComponent(text)}`
  );
  const settle = () => {
    if (settled) return;
    settled = true;
    stream.close();
    chatBusy = false;
  };
  const fail = (msg) => {
    toast(msg || "发送失败,请重试", 5000);
    row.remove();
    settle();
  };

  stream.addEventListener("token", (ev) => {
    try {
      const d = JSON.parse(ev.data);
      streamed += d.text || "";
      bubble.textContent = streamed;  // 纯文本,不解析 HTML
      scrollChat();
    } catch {}
  });
  stream.addEventListener("turn", (ev) => {
    try {
      const turn = JSON.parse(ev.data);
      bubble.classList.remove("streaming");
      // 以服务端 reply 为准(流式文本可能不完整)
      if (turn.reply != null && turn.reply !== streamed) {
        bubble.textContent = turn.reply;
        streamed = turn.reply;
      }
      finishTurn(row, turn);
    } catch {}
    settle();
  });
  // 服务端 event: error 与连接断开(不带 data)都在这里处理
  const onError = (ev) => {
    if (settled) return;
    let msg = "";
    try { msg = JSON.parse(ev.data).message; } catch {}
    fail(msg || "连接中断,请重试");
  };
  stream.addEventListener("error", onError);
  stream.onerror = onError;
}

$("chatSend").addEventListener("click", () => sendChat($("chatInput").value));
$("chatInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendChat($("chatInput").value);
  }
});

// 用最新 slots 拼一个 TravelRequest 形状,供结果视图渲染与历史记录
function chatReqFromSlots(slots) {
  const req = {
    departure: slots.departure || "",
    destinations: slots.destinations || [],
    return_to: slots.return_to || slots.departure || "",
    budget: slots.budget || 0,
    days: slots.days || 0,
    travelers: slots.travelers || 1,
    preferences: slots.preferences || "",
  };
  if (slots.trip_type) req.trip_type = slots.trip_type;
  if (slots.start_date) req.start_date = slots.start_date;
  return req;
}

// ready 后点击生成:走 /chat/sessions/{sid}/plan 拿 task_id,复用公共 SSE 流程
function startChatPlan(btn) {
  btn.disabled = true;
  startGeneration(chatReqFromSlots(chatSlotsData), {
    backView: "chat",
    onFail: () => { btn.disabled = false; },
    createTask: async () => {
      const resp = await fetch(`/api/v1/chat/sessions/${chatSessionId}/plan`, { method: "POST" });
      if (resp.status === 409) throw new Error("信息还不足,再聊几句补充一下");
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.detail || `请求失败(${resp.status})`);
      }
      return (await resp.json()).task_id;
    },
  });
}
