// CycleKeep 網頁介面：呼叫 /api，所有使用者輸入一律以 textContent 或跳脫後輸出
"use strict";

const state = {
  dialogSeq: 0, // 每次開啟或關閉對話框都遞增，用來丟棄過時的非同步繪製
  items: [],
  undo: null,
  timezone: "Asia/Taipei",
  showArchived: false,
  dialog: null, // 目前開啟的對話框：{ kind, itemId, cycleId }
};

const $ = (sel, root = document) => root.querySelector(sel);

// ---------- 工具 ----------

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

function num(n, digits = 2) {
  if (n === null || n === undefined) return "";
  return Number(n.toFixed(digits)).toString();
}

function fmtDate(iso) {
  return new Intl.DateTimeFormat("zh-TW", { timeZone: state.timezone, month: "numeric", day: "numeric" })
    .format(new Date(iso));
}

function fmtDateTime(iso) {
  return new Intl.DateTimeFormat("zh-TW", {
    timeZone: state.timezone, month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
  }).format(new Date(iso));
}

function todayInTz() {
  // 取得使用者時區的今天（YYYY-MM-DD），作為日期欄位上限
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone: state.timezone }).format(new Date());
  return parts;
}

function daysSince(iso) {
  return (Date.now() - new Date(iso).getTime()) / 86400000;
}

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (res.ok) return res.json();
  let message = `發生錯誤（${res.status}）`;
  try {
    const data = await res.json();
    if (typeof data.detail === "string") message = data.detail;
    else if (Array.isArray(data.detail)) message = "輸入格式不正確，請檢查數字是否填寫正確";
  } catch { /* 保留預設訊息 */ }
  throw new Error(message);
}

let toastTimer;
function toast(message, isError = false) {
  const el = $("#toast");
  el.textContent = message;
  el.classList.toggle("error", isError);
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), isError ? 5000 : 2800);
}

// ---------- 資料 ----------

async function loadDashboard() {
  const data = await api("GET", `/api/dashboard?include_archived=${state.showArchived}`);
  state.items = data.items;
  state.undo = data.undo;
  render();
}

function findItem(id) {
  return state.items.find((i) => i.id === id);
}

// 執行修改操作：成功後重新載入並保持對話框內容同步
async function mutate(promiseFn, successMessage, { close = false } = {}) {
  try {
    const result = await promiseFn();
    await loadDashboard();
    if (close) closeDialog();
    else await refreshDialog(result);
    toast(successMessage);
    return result;
  } catch (err) {
    toast(err.message, true);
    return null;
  }
}

// ---------- 瓶子 SVG ----------

const BOTTLE_PATH = "M24 2 H40 V14 C40 20 58 22 58 32 V96 Q58 106 48 106 H16 Q6 106 6 96 V32 C6 22 24 20 24 14 Z";
const LIQUID_TOP = 24;
const LIQUID_BOTTOM = 106;

function installSvgDefs() {
  const defs = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  defs.setAttribute("width", "0");
  defs.setAttribute("height", "0");
  defs.setAttribute("aria-hidden", "true");
  defs.style.position = "absolute";
  defs.innerHTML = `
    <defs>
      <clipPath id="bottle-clip"><path d="${BOTTLE_PATH}"/></clipPath>
      <pattern id="unknown-fill" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
        <rect width="8" height="8" fill="#a9cdd5"/><rect width="4" height="8" fill="#3e7c8c" opacity="0.35"/>
      </pattern>
    </defs>`;
  document.body.prepend(defs);
}

function bottleSvg(level) {
  const h = (LIQUID_BOTTOM - LIQUID_TOP) * Math.max(0, Math.min(1, level));
  return `<svg viewBox="0 0 64 108" aria-hidden="true">
    <path class="glass" d="${BOTTLE_PATH}"/>
    <rect class="liquid" x="0" width="64" y="${LIQUID_BOTTOM - h}" height="${h}" clip-path="url(#bottle-clip)"/>
    <path class="outline" d="${BOTTLE_PATH}"/>
  </svg>`;
}

function cycleStatus(c) {
  // 回傳瓶子的狀態類別、主要文字與補充說明
  const mult = c.size_multiplier !== 1 ? `，${num(c.size_multiplier)}x` : "";
  if (!c.has_prediction) {
    return { cls: "unknown", level: 0.5, days: "計時中", sub: `已用 ${Math.floor(daysSince(c.start_at))} 天${mult}` };
  }
  const level = 1 - (c.progress ?? 0);
  if (c.paused) return { cls: "paused", level, days: "暫停中", sub: `每日 0 次${mult}` };
  if (c.overdue) {
    return { cls: "overdue", level: 0, days: `超過 ${Math.max(1, Math.round(c.overdue_days))} 天`, sub: `原訂 ${fmtDate(c.est_end_at)}${mult}` };
  }
  const days = c.remaining_days < 1 ? "不到 1 天" : `剩 ${Math.round(c.remaining_days)} 天`;
  return { cls: c.due_soon ? "soon" : "", level, days, sub: `約 ${fmtDate(c.est_end_at)} 用完${mult}` };
}

// ---------- 主畫面 ----------

function render() {
  const undoBtn = $("#undo-btn");
  undoBtn.disabled = !state.undo;
  undoBtn.title = state.undo ? `復原：${state.undo.summary}` : "沒有可以復原的操作";

  const buy = state.items.filter((i) => i.needs_purchase && !i.is_archived);
  $("#shopping").hidden = buy.length === 0;
  $("#shopping-list").innerHTML = buy.map((i) => `
    <li>${esc(i.name)}（備品 ${i.stock_qty}）
      <button type="button" class="btn small" data-action="restock-one" data-item="${i.id}">補貨 +1</button>
    </li>`).join("");

  $("#empty").hidden = state.items.length > 0;
  $("#shelves").innerHTML = state.items.map(shelfHtml).join("");
}

function stockDots(item) {
  const shown = Math.min(item.stock_qty, 8);
  const missing = Math.max(0, Math.min(item.safety_stock, 8) - shown);
  return "<i></i>".repeat(shown) + '<i class="missing"></i>'.repeat(missing);
}

function shelfHtml(item) {
  const dots = stockDots(item);
  let flag = "";
  if (item.needs_purchase) flag = '<span class="flag buy">需要補貨</span>';
  else if (item.due_soon_count > 0) flag = '<span class="flag soon">即將換新</span>';
  if (item.is_archived) flag = '<span class="flag soon">已停用</span>';

  const bottles = item.cycles.map((c) => {
    const s = cycleStatus(c);
    return `<button type="button" class="bottle ${s.cls}" data-action="cycle" data-item="${item.id}" data-cycle="${c.id}"
        aria-label="${esc(item.name)}，${esc(c.location)}，${esc(s.days)}">
      ${bottleSvg(s.level)}
      <span class="loc">${esc(c.location)}</span>
      <span class="days">${esc(s.days)}</span>
      <span class="sub">${esc(s.sub)}</span>
    </button>`;
  }).join("");

  const addBottle = item.is_archived ? "" : `
    <button type="button" class="bottle add" data-action="open-form" data-item="${item.id}" aria-label="${esc(item.name)}：開一瓶新的">
      <svg viewBox="0 0 64 108" aria-hidden="true">
        <path class="glass" d="${BOTTLE_PATH}"/>
        <path class="plus" d="M32 52 V80 M18 66 H46"/>
      </svg>
      <span class="loc">開瓶</span>
    </button>`;

  return `<li class="shelf${item.is_archived ? " archived" : ""}">
    <div class="label-card">
      <button type="button" class="name" data-action="item" data-item="${item.id}">${esc(item.name)}</button>
      <p class="meta">每日 ${num(item.default_daily_rate)} 次，提前 ${item.lead_time_days} 天提醒</p>
      <div class="stock">${dots ? `<span class="stock-dots" aria-hidden="true">${dots}</span>` : ""}備品 ${item.stock_qty}</div>
      ${flag}
    </div>
    <div class="bottles">${bottles}${addBottle}</div>
  </li>`;
}

// ---------- 對話框 ----------

const dialog = () => $("#dialog");

function showDialog(title, html, ctx) {
  state.dialogSeq += 1;
  state.dialog = ctx;
  $("#dialog-title").textContent = title;
  $("#dialog-body").innerHTML = html;
  if (!dialog().open) dialog().showModal();
  const first = $("#dialog-body [autofocus]");
  if (first) first.focus();
}

function closeDialog() {
  state.dialogSeq += 1;
  state.dialog = null;
  if (dialog().open) dialog().close();
}

// 操作成功後依目前對話框重新繪製內容
async function refreshDialog() {
  const ctx = state.dialog;
  if (!ctx) return;
  if (ctx.kind === "item") await openItemDialog(ctx.itemId, ctx.section);
  else if (ctx.kind === "cycle") {
    const item = findItem(ctx.itemId);
    const cycle = item?.cycles.find((c) => c.id === ctx.cycleId);
    if (cycle) openCycleDialog(ctx.itemId, ctx.cycleId);
    else openItemDialog(ctx.itemId);
  } else closeDialog();
}

function rateFieldsHtml(prefix, defaultRate = "") {
  return `<div class="row">
    <label class="field"><span>頻率單位</span>
      <select name="${prefix}unit"><option value="daily">每日</option><option value="weekly">每週</option></select>
    </label>
    <label class="field"><span>次數</span>
      <input type="number" name="${prefix}rate" min="0" step="any" required value="${esc(defaultRate)}">
    </label>
  </div>`;
}

function readRate(form, prefix = "") {
  const value = Number(form.elements[`${prefix}rate`].value);
  const unit = form.elements[`${prefix}unit`].value;
  return { unit, value, daily: unit === "weekly" ? value / 7 : value };
}

// 新增品項
function openAddItemDialog() {
  showDialog("新增品項", `
    <form class="stack" id="add-item-form">
      <label class="field"><span>名稱</span><input name="name" required maxlength="100" autofocus placeholder="例如：洗手乳"></label>
      ${rateFieldsHtml("", "")}
      <div class="row">
        <label class="field"><span>提前幾天提醒</span><input type="number" name="lead" min="0" step="1" value="3" required></label>
        <label class="field"><span>目前備品</span><input type="number" name="stock" min="0" step="1" value="0" required></label>
        <label class="field"><span>安全庫存</span><input type="number" name="safety" min="0" step="1" value="0" required></label>
      </div>
      <label class="field"><span>一瓶大約用幾天（選填）</span>
        <input type="number" name="est" min="0" step="any" placeholder="不確定可留空">
        <small>留空時，第一瓶只計時；用完後會依實際用量開始預測。</small>
      </label>
      <p class="error" id="form-error"></p>
      <div class="row"><button class="btn primary" type="submit">新增品項</button></div>
    </form>`, { kind: "add" });

  $("#add-item-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    const rate = readRate(f);
    if (rate.daily <= 0) { $("#form-error").textContent = "使用次數必須大於 0"; return; }
    const est = f.elements.est.value;
    const body = {
      name: f.elements.name.value,
      default_daily_rate: rate.daily,
      lead_time_days: Number(f.elements.lead.value),
      stock_qty: Number(f.elements.stock.value),
      safety_stock: Number(f.elements.safety.value),
      est_days: est === "" ? null : Number(est),
    };
    const item = await mutate(() => api("POST", "/api/items", body), `已新增品項：${body.name.trim()}`, { close: true });
    if (item) openItemDialog(item.id, "open");
  });
}

function baselineText(item) {
  if (item.baseline_source === "HISTORY") return `歷史平均一瓶約 ${num(item.baseline_uses, 1)} 次`;
  if (item.baseline_source === "INITIAL") return `依初始預估約 ${num(item.initial_est_days, 1)} 天（${num(item.baseline_uses, 1)} 次）`;
  return "還沒有資料，第一瓶用完後自動產生";
}

// 品項詳細
async function openItemDialog(itemId, section) {
  const seq = ++state.dialogSeq;
  let item;
  try {
    item = await api("GET", `/api/items/${itemId}`);
  } catch (err) {
    toast(err.message, true);
    return;
  }
  let locations = [];
  try { locations = await api("GET", "/api/locations"); } catch { /* 地點建議非必要 */ }
  // 等待資料期間使用者已關閉或開了別的對話框，就不再繪製，避免對話框自己跳回來
  if (seq !== state.dialogSeq) return;

  const cycles = item.cycles.map((c) => {
    const s = cycleStatus(c);
    return `<div class="cycle-row">
      <span>${esc(c.location)}：${esc(s.days)}（每日 ${num(c.current_rate)} 次）</span>
      <button type="button" class="btn small" data-action="cycle" data-item="${item.id}" data-cycle="${c.id}">調整或用完</button>
    </div>`;
  }).join("") || "<p class=\"meta\">目前沒有使用中的瓶子。</p>";

  const history = item.history.length ? `<div class="history-wrap"><table class="history">
      <thead><tr><th>地點</th><th>期間</th><th>天數</th><th>次數</th><th>換算 1x</th></tr></thead>
      <tbody>${item.history.map((h) => `<tr class="${h.excluded ? "excluded" : ""}" title="${h.excluded ? "未計入平均" : ""}">
        <td>${esc(h.location)}${h.size_multiplier !== 1 ? `（${num(h.size_multiplier)}x）` : ""}</td>
        <td>${fmtDate(h.start_at)}–${fmtDate(h.end_at)}</td>
        <td>${num(h.days, 1)}</td><td>${num(h.total_actual_uses, 1)}</td><td>${num(h.normalized_uses, 1)}</td>
      </tr>`).join("")}</tbody></table></div>` : '<p class="meta">還沒有用完的紀錄。</p>';

  const openForm = item.is_archived ? '<p class="meta">已停用的品項無法開瓶，請先重新啟用。</p>' : `
    <form class="stack" id="open-form">
      <label class="field"><span>地點</span>
        <input name="location" list="location-list" placeholder="預設地點" maxlength="50" ${section === "open" ? "autofocus" : ""}>
        <datalist id="location-list">${locations.map((l) => `<option value="${esc(l)}">`).join("")}</datalist>
      </label>
      ${locations.length ? `<div class="chips" aria-label="用過的地點">${locations.map((l) => `<button type="button" class="chip" data-action="pick-location" data-value="${esc(l)}">${esc(l)}</button>`).join("")}</div>` : ""}
      <div class="row">
        <label class="field"><span>容量倍率</span>
          <select name="mult"><option value="1">1x（一般）</option><option value="2">2x（大包裝）</option><option value="custom">自訂</option></select>
        </label>
        <label class="field" id="custom-mult" hidden><span>自訂倍率</span><input type="number" name="multCustom" min="0.1" step="any" value="1.5"></label>
        <label class="field"><span>開瓶日期</span><input type="date" name="date" max="${todayInTz()}" value="${todayInTz()}"></label>
      </div>
      <p class="meta">${item.stock_qty > 0 ? `開瓶會使用 1 個備品（目前 ${item.stock_qty} 個）。` : "目前沒有備品，開瓶不會扣庫存。"}</p>
      <div class="row"><button class="btn primary" type="submit">開瓶</button></div>
    </form>`;

  showDialog(item.name, `
    <section>
      <dl class="facts">
        <dt>預測基準</dt><dd>${esc(baselineText(item))}</dd>
        <dt>預設頻率</dt><dd>每日 ${num(item.default_daily_rate)} 次</dd>
        <dt>備品</dt><dd>${item.stock_qty} 個（安全庫存 ${item.safety_stock}）</dd>
      </dl>
    </section>
    <section><h3>使用中</h3>${cycles}</section>
    <section><h3>開一瓶新的</h3>${openForm}</section>
    <section>
      <h3>備品</h3>
      <form class="inline" id="restock-form">
        <label class="field"><span>補貨數量</span><input type="number" name="qty" min="1" step="1" value="1" required></label>
        <button class="btn" type="submit">補貨</button>
      </form>
      <form class="inline" id="adjust-form" style="margin-top:0.6rem">
        <label class="field"><span>盤點後實際數量</span><input type="number" name="qty" min="0" step="1" value="${item.stock_qty}" required></label>
        <button class="btn" type="submit">更新數量</button>
      </form>
    </section>
    <section>
      <h3>設定</h3>
      <form class="stack" id="edit-form">
        <label class="field"><span>名稱</span><input name="name" required maxlength="100" value="${esc(item.name)}"></label>
        <div class="row">
          <label class="field"><span>預設每日次數</span><input type="number" name="rate" min="0" step="any" required value="${num(item.default_daily_rate, 4)}"></label>
          <label class="field"><span>提前幾天提醒</span><input type="number" name="lead" min="0" step="1" required value="${item.lead_time_days}"></label>
          <label class="field"><span>安全庫存</span><input type="number" name="safety" min="0" step="1" required value="${item.safety_stock}"></label>
        </div>
        <label class="field"><span>一瓶大約用幾天（初始預估，選填）</span>
          <input type="number" name="est" min="0" step="any" value="${item.initial_est_days ?? ""}">
        </label>
        <div class="row"><button class="btn" type="submit">儲存設定</button></div>
      </form>
    </section>
    <section><h3>用完的紀錄</h3>${history}</section>
    <section>
      <button type="button" class="btn ${item.is_archived ? "" : "warn"}" data-action="archive" data-item="${item.id}" data-archived="${!item.is_archived}">
        ${item.is_archived ? "重新啟用品項" : "停用品項"}
      </button>
    </section>`, { kind: "item", itemId: item.id, section });

  const openF = $("#open-form");
  if (openF) {
    openF.elements.mult.addEventListener("change", (e) => { $("#custom-mult").hidden = e.target.value !== "custom"; });
    openF.addEventListener("submit", (e) => {
      e.preventDefault();
      const f = e.target;
      const mult = f.elements.mult.value === "custom" ? Number(f.elements.multCustom.value) : Number(f.elements.mult.value);
      const location = f.elements.location.value.trim() || null;
      const body = { item_id: item.id, location, size_multiplier: mult, start_date: f.elements.date.value || null };
      state.dialog.section = null;
      mutate(() => api("POST", "/api/cycles", body), `已開瓶：${item.name}（${location ?? "預設地點"}）`);
    });
  }
  $("#restock-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const qty = Number(e.target.elements.qty.value);
    mutate(() => api("POST", `/api/items/${item.id}/restock`, { qty }), `已補貨 +${qty}：${item.name}`);
  });
  $("#adjust-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const qty = Number(e.target.elements.qty.value);
    mutate(() => api("POST", `/api/items/${item.id}/stock`, { qty }), `已更新備品數量為 ${qty}`);
  });
  $("#edit-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const f = e.target;
    const est = f.elements.est.value;
    const body = {
      name: f.elements.name.value,
      default_daily_rate: Number(f.elements.rate.value),
      lead_time_days: Number(f.elements.lead.value),
      safety_stock: Number(f.elements.safety.value),
      est_days: est === "" ? null : Number(est),
    };
    mutate(() => api("PATCH", `/api/items/${item.id}`, body), "已儲存設定");
  });
}

// 使用中的瓶子：調整頻率或記錄用完
function openCycleDialog(itemId, cycleId) {
  const item = findItem(itemId);
  const c = item?.cycles.find((x) => x.id === cycleId);
  if (!c) { openItemDialog(itemId); return; }
  const s = cycleStatus(c);
  const usage = c.target_uses !== null
    ? `已用約 ${num(c.used_uses, 0)} 次，預計一瓶 ${num(c.target_uses, 0)} 次`
    : `已用約 ${num(c.used_uses, 0)} 次`;

  showDialog(`${item.name}（${c.location}）`, `
    <section>
      <dl class="facts">
        <dt>狀態</dt><dd>${esc(s.days)}</dd>
        <dt>開瓶</dt><dd>${fmtDateTime(c.start_at)}</dd>
        <dt>容量倍率</dt><dd>${num(c.size_multiplier)}x</dd>
        <dt>目前頻率</dt><dd>${c.paused ? "暫停中" : `每日 ${num(c.current_rate)} 次`}</dd>
        <dt>用量</dt><dd>${esc(usage)}</dd>
      </dl>
    </section>
    <section>
      <h3>用完了</h3>
      <form class="stack" id="complete-form">
        <label class="check"><input type="checkbox" name="openNew" checked> 直接開一瓶新的（同一個地點）</label>
        <label class="field" id="new-mult-field"><span>新瓶容量倍率</span>
          <select name="mult"><option value="1">1x（一般）</option><option value="2">2x（大包裝）</option></select>
        </label>
        <p class="meta">${item.stock_qty > 0 ? `開新瓶會使用 1 個備品（目前 ${item.stock_qty} 個）。` : "目前沒有備品，開新瓶不會扣庫存。"}</p>
        <div class="row"><button class="btn primary" type="submit">記錄用完</button></div>
      </form>
    </section>
    <section>
      <h3>調整頻率</h3>
      <form class="stack" id="rate-form">
        ${rateFieldsHtml("", num(c.current_rate, 4))}
        <div class="row">
          <button class="btn" type="submit">更新頻率</button>
          ${c.paused ? "" : '<button class="btn ghost" type="button" data-action="pause">暫停使用</button>'}
        </div>
      </form>
    </section>`, { kind: "cycle", itemId, cycleId });

  const cf = $("#complete-form");
  cf.elements.openNew.addEventListener("change", (e) => { $("#new-mult-field").hidden = !e.target.checked; });
  cf.addEventListener("submit", (e) => {
    e.preventDefault();
    const openNew = cf.elements.openNew.checked;
    const body = { open_new: openNew, new_multiplier: Number(cf.elements.mult.value) };
    mutate(() => api("POST", `/api/cycles/${cycleId}/complete`, body), openNew ? "已記錄用完，並開了新瓶" : "已記錄用完");
  });
  $("#rate-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const r = readRate(e.target);
    const body = r.unit === "weekly" ? { weekly: r.value } : { daily_rate: r.value };
    mutate(() => api("POST", `/api/cycles/${cycleId}/rate`, body), r.daily === 0 ? "已暫停使用" : "已更新頻率");
  });
}

function openUndoDialog() {
  if (!state.undo) return;
  const u = state.undo;
  showDialog("復原上一步", `
    <section>
      <p>即將復原：<strong>${esc(u.summary)}</strong></p>
      <p class="meta">操作時間 ${fmtDateTime(u.created_at)}。可以連續復原，每次往回一步。</p>
      <div class="row"><button class="btn primary" type="button" data-action="confirm-undo" data-id="${u.action_id}" autofocus>復原這一步</button></div>
    </section>`, { kind: "undo" });
}

// ---------- 事件 ----------

document.addEventListener("click", (e) => {
  const el = e.target.closest("[data-action]");
  if (!el) return;
  const itemId = Number(el.dataset.item);
  switch (el.dataset.action) {
    case "close": closeDialog(); break;
    case "add-item": openAddItemDialog(); break;
    case "item": openItemDialog(itemId); break;
    case "open-form": openItemDialog(itemId, "open"); break;
    case "cycle": openCycleDialog(itemId, Number(el.dataset.cycle)); break;
    case "pick-location": {
      const input = $("#open-form").elements.location;
      input.value = el.dataset.value;
      document.querySelectorAll(".chip").forEach((chip) => chip.setAttribute("aria-pressed", String(chip === el)));
      break;
    }
    case "restock-one": {
      const item = findItem(itemId);
      mutate(() => api("POST", `/api/items/${itemId}/restock`, { qty: 1 }), `已補貨 +1：${item.name}`);
      break;
    }
    case "archive": {
      const archived = el.dataset.archived === "true";
      mutate(() => api("POST", `/api/items/${itemId}/archive`, { archived }), archived ? "已停用品項" : "已重新啟用品項");
      break;
    }
    case "pause": {
      const { cycleId } = state.dialog;
      mutate(() => api("POST", `/api/cycles/${cycleId}/rate`, { daily_rate: 0 }), "已暫停使用");
      break;
    }
    case "confirm-undo": {
      // 先記下摘要，重新載入後 state.undo 會變成下一筆
      const actionId = Number(el.dataset.id);
      const summary = state.undo?.summary ?? "";
      mutate(() => api("POST", "/api/undo", { action_id: actionId }), `已復原：${summary}`, { close: true });
      break;
    }
    default: break;
  }
});

$("#add-item-btn").addEventListener("click", openAddItemDialog);
$("#undo-btn").addEventListener("click", openUndoDialog);
$("#show-archived").addEventListener("change", (e) => { state.showArchived = e.target.checked; loadDashboard(); });
// Esc 等原生方式關閉時也要讓進行中的繪製失效
// close 事件為非同步觸發；closeDialog() 已先清空 state.dialog，這裡只處理 Esc 等原生關閉
dialog().addEventListener("close", () => {
  if (state.dialog) { state.dialogSeq += 1; state.dialog = null; }
});
// 點擊對話框外的背景關閉
dialog().addEventListener("click", (e) => { if (e.target === dialog()) closeDialog(); });

(async function init() {
  installSvgDefs();
  try {
    const meta = await api("GET", "/api/meta");
    state.timezone = meta.timezone;
    await loadDashboard();
  } catch (err) {
    toast(`無法載入資料：${err.message}`, true);
  }
})();
