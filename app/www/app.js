const KIND = { todo: "日常待办", subscription: "会员到期", domain: "域名到期", birthday: "生日提醒", anniversary: "纪念日" };
const KIND_FALLBACK_COLORS = { todo: "#60a5fa", subscription: "#fbbf24", domain: "#fb923c", birthday: "#f472b6", anniversary: "#f472b6" };
const PRIORITY = { 0: "普通", 1: "重要" };
const COUNTER_MODES = { countdown: "倒数日", countup: "正数日" };
const REPEAT = { once: "仅一次", daily: "每天", weekly: "每周", monthly: "每月", yearly: "每年" };
const TYPE_LABEL = { feishu: "飞书", dingtalk: "钉钉", webhook: "Webhook", email: "邮箱" };
const EVENT_LABEL = { deliver: "定时投递", test: "渠道测试", config: "渠道配置", item: "事项变更", scheduler: "调度器", capsule: "未来寄语", daily: "每日推送" };
const TEMPLATE_ACCENTS = {
  blue: "#3b82f6", wathet: "#38bdf8", turquoise: "#14b8a6", green: "#22c55e",
  yellow: "#eab308", orange: "#f59e0b", red: "#ef4444", carmine: "#e11d48",
  violet: "#8b5cf6", purple: "#a855f7", indigo: "#6366f1", grey: "#64748b",
};
const TABS = ["calendar", "items", "templates", "capsules", "daily", "logs"];
const DEFAULT_TPL_BODY = "类型：{{kind}}\n日期：{{due}}\n{{#if note}}> {{note}}\n{{/if}}**{{title}}** 即将开始";
const CHANNEL_FIELDS = {
  feishu: [
    ["webhook", "机器人 Webhook 地址", "https://open.feishu.cn/open-apis/bot/v2/hook/..."],
    ["secret", "签名校验密钥（可选）", "机器人安全设置选「签名校验」后复制的密钥"],
  ],
  dingtalk: [
    ["webhook", "机器人 Webhook 地址", "https://oapi.dingtalk.com/robot/send?access_token=..."],
    ["secret", "加签密钥（可选）", "安全设置选「加签」后复制的 SEC 开头密钥"],
  ],
  webhook: [
    ["url", "Webhook URL", "https://..."],
    ["secret", "Bearer 密钥（可选）", "留空表示不带鉴权"],
  ],
  email: [
    ["to", "收件人邮箱（多个用逗号分隔）", "name@example.com，多个用逗号分隔"],
  ],
};
const SECRET_FIELDS = new Set(["webhook", "url", "secret", "app_secret"]);
const SMTP_PROVIDERS = {
  qq: { host: "smtp.qq.com", port: 465, security: "ssl", fromHint: "123456@qq.com" },
  "163": { host: "smtp.163.com", port: 465, security: "ssl", fromHint: "name@163.com" },
  "126": { host: "smtp.126.com", port: 465, security: "ssl", fromHint: "name@126.com" },
  gmail: { host: "smtp.gmail.com", port: 587, security: "starttls", fromHint: "name@gmail.com" },
  icloud: { host: "smtp.mail.me.com", port: 587, security: "starttls", fromHint: "name@icloud.com" },
  aliyun: { host: "smtp.qiye.aliyun.com", port: 465, security: "ssl", fromHint: "name@company.com" },
  exmail: { host: "smtp.exmail.qq.com", port: 465, security: "ssl", fromHint: "name@company.com" },
  custom: { host: "", port: "", security: "ssl", fromHint: "name@example.com" },
};

let state = { items: [], kinds: [], channels: [], templates: [], template_variables: [], capsules: [], smtp: {}, daily: null, upcoming: [], logs: [], log_stats: {}, today: "", prefs: {}, user: null };
let currentLogs = [];

function api(path) {
  const base = location.href.endsWith("/") ? location.href : location.href + "/";
  return new URL("api/" + path, base).toString();
}
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.remove("show"), 3200);
}
async function req(path, options = {}) {
  const method = String(options.method || "GET").toUpperCase();
  const headers = Object.assign({}, options.headers || {});
  // 仅写请求携带自定义头防 CSRF；GET/HEAD 保持「简单请求」，跨源/网关场景也不会触发 OPTIONS 预检
  if (method !== "GET" && method !== "HEAD") headers["X-Papercrane-Request"] = "1";
  const opts = Object.assign({ credentials: "same-origin" }, options, { headers });
  const res = await fetch(api(path), opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.error) {
    if (res.status === 401 && window.__pcAuthed && !String(path).startsWith("auth/")) {
      handleSessionExpired();
    }
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}
function handleSessionExpired() {
  if (!window.__pcAuthed) return;
  window.__pcAuthed = false;
  showAuthScreen({ error: "登录状态已失效，请重新登录", allow_registration: lastAuthConfig.allow_registration, gateway: lastAuthConfig.gateway });
}
function channelMap() {
  return Object.fromEntries((state.channels || []).map(c => [c.id, c]));
}
function channelTypeLabel(type) {
  return (state.channel_types && state.channel_types[type]) || TYPE_LABEL[type] || type;
}
function kindList() {
  if (Array.isArray(state.kinds) && state.kinds.length) return state.kinds;
  return Object.entries(KIND).map(([id, name]) => ({ id, name, color: KIND_FALLBACK_COLORS[id] || "#60a5fa", builtin: 1 }));
}
function kindById(id) {
  return kindList().find(k => k.id === id) || null;
}
function kindName(id) {
  return kindById(id)?.name || KIND[id] || id || "";
}
function kindColor(id) {
  const c = kindById(id)?.color;
  return /^#[0-9a-fA-F]{6}$/.test(c || "") ? c : (KIND_FALLBACK_COLORS[id] || "#60a5fa");
}
function hexAlpha(hex, suffix) {
  let s = String(hex || "").trim();
  if (/^#[0-9a-fA-F]{3}$/.test(s)) s = "#" + s.slice(1).split("").map(ch => ch + ch).join("");
  if (!/^#[0-9a-fA-F]{6}$/.test(s)) s = "#60a5fa";
  return s + String(suffix || "");
}
function kindStyle(id) {
  const c = kindColor(id);
  return `--kind-color:${c};--kind-soft:${hexAlpha(c, "2e")}`;
}
function defaultChannelObj() {
  const id = state.prefs && state.prefs.default_channel_id;
  if (!id) return null;
  const c = (state.channels || []).find(x => String(x.id) === String(id));
  return c && c.enabled ? c : null;
}
function channelName(id, name) {
  if (name) return name;
  if (id) return channelMap()[id]?.name || id;
  const d = defaultChannelObj();
  return d ? `全局默认：${d.name}` : "所有启用渠道";
}
function shortTime(ts) {
  return String(ts || "").replace("T", " ").slice(5, 19);
}
function repeatLabel(it) {
  if (!it || it.repeat === "once") return "仅一次";
  let s = REPEAT[it.repeat] || it.repeat;
  if (it.interval > 1) s = `每 ${it.interval} ${it.repeat === "daily" ? "天" : it.repeat === "weekly" ? "周" : it.repeat === "monthly" ? "月" : "年"}`;
  if (it.repeat === "weekly" && it.weekdays) s += `（周${it.weekdays.split(",").map(n => "日一二三四五六"[Number(n) % 7]).join("、")}）`;
  if (it.repeat === "monthly" && it.month_weekday) s += `（第 ${it.month_weekday} 个星期）`;
  if (it.calendar === "lunar") s = "农历" + s;
  if (it.end_date) s += ` · 至 ${it.end_date}`;
  if (it.end_count) s += ` · 共 ${it.end_count} 次`;
  return s;
}
function countdownHtml(cd) {
  if (!cd) return "";
  const urgent = cd.days <= 3;
  return `<span class="countdown${urgent ? " urgent" : ""}">${esc(cd.label)}${cd.anniversary ? " · " + esc(cd.anniversary) : ""}</span>`;
}

async function refresh() {
  state = await req("state");
  if (state.user) renderUserChip(state.user, state.user.auth_type === "trim" ? "trim_sso" : "local");
  applyDockVisualVars(state.prefs || {});
  renderKindSelects();
  renderTimezoneSelect();
  renderItems();
  renderTicker();
  renderCounters();
  renderDaily();
  renderItemChannelSelect();
  renderItemTemplateSelect(document.getElementById("f-template")?.value || "");
  renderChannelTemplateOptions(document.getElementById("ch-template")?.value || "");
  renderDefaultChannelCard();
  renderChannels();
  renderSmtps();
  renderTemplates();
  renderCapsules();
  renderLogChannelFilter();
  if (!document.getElementById("channel-form").hidden) updateChannelTplPreview();
  if (!document.getElementById("kind-modal").hidden) renderKindList();
  if (window.App && App.renderCalendar && document.getElementById("tab-calendar")?.classList.contains("active")) await App.renderCalendar();
  scheduleDockSync();
  await refreshLogs();
  renderOnboarding();
}

// ---------- 初次使用引导（非模态横幅，状态由真实渠道/事项数量决定） ----------

const ONBOARDING_SNOOZE_KEY = "papercrane.onboarding.snooze";
let onboardingSnoozed = (() => {
  try { return sessionStorage.getItem(ONBOARDING_SNOOZE_KEY) === "1"; } catch (_) { return false; }
})();
let onboardingBound = false;

function renderOnboarding() {
  const el = document.getElementById("onboarding-guide");
  if (!el) return;
  const authScreen = document.getElementById("auth-screen");
  const authVisible = !!(authScreen && !authScreen.hidden);
  const prefs = state.prefs || {};
  const hasChannels = Array.isArray(state.channels) && state.channels.length > 0;
  const hasItems = Array.isArray(state.items) && state.items.length > 0;
  const itemsActive = !!document.querySelector("#tab-items.active");
  const show = !!state.user && !!window.__pcAuthed && !authVisible
    && !onboardingSnoozed && !prefs.onboarding_hidden && (!hasChannels || !hasItems)
    && itemsActive;
  el.hidden = !show;

  const syncStep = (key, done, num, label) => {
    const stepEl = el.querySelector(`[data-step="${key}"]`);
    if (stepEl) {
      stepEl.classList.toggle("done", done);
      stepEl.dataset.done = done ? "1" : "0";
      stepEl.setAttribute("aria-label", label + "：" + (done ? "已完成" : "未完成"));
    }
    const badge = document.getElementById(`onboarding-${key}-badge`);
    if (badge) badge.textContent = done ? "✓" : String(num);
    const btn = document.getElementById(`onboarding-${key}-btn`);
    if (btn) btn.hidden = done;
    const doneText = document.getElementById(`onboarding-${key}-done`);
    if (doneText) doneText.hidden = !done;
  };
  syncStep("channel", hasChannels, 1, "第 1 步 配置推送渠道");
  syncStep("item", hasItems, 2, "第 2 步 添加第一个事项");

  const never = document.getElementById("onboarding-never");
  if (never) never.checked = !!prefs.onboarding_hidden;
  if (!show) {
    const msg = document.getElementById("onboarding-msg");
    if (msg) { msg.textContent = ""; msg.hidden = true; }
  }
}

function snoozeOnboarding() {
  onboardingSnoozed = true;
  try { sessionStorage.setItem(ONBOARDING_SNOOZE_KEY, "1"); } catch (_) {}
  renderOnboarding();
}

function bindOnboardingGuide() {
  if (onboardingBound) return;
  onboardingBound = true;
  document.getElementById("onboarding-channel-btn")?.addEventListener("click", () => openSettings("channels"));
  document.getElementById("onboarding-item-btn")?.addEventListener("click", () => openItemForm(null));
  document.getElementById("onboarding-snooze")?.addEventListener("click", snoozeOnboarding);
  document.getElementById("onboarding-snooze-x")?.addEventListener("click", snoozeOnboarding);

  document.getElementById("onboarding-never")?.addEventListener("change", async e => {
    const cb = e.currentTarget;
    const msg = document.getElementById("onboarding-msg");
    if (msg) { msg.textContent = ""; msg.hidden = true; }
    if (!cb.checked) {
      if (!state.prefs?.onboarding_hidden) renderOnboarding();
      return;
    }
    cb.disabled = true;
    try {
      const r = await req("prefs", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ onboarding_hidden: true }),
      });
      state.prefs = r.prefs || Object.assign({}, state.prefs, { onboarding_hidden: true });
      renderOnboarding();
    } catch (err) {
      cb.checked = false;
      if (msg) { msg.textContent = "保存失败：" + (err?.message || "请稍后重试"); msg.hidden = false; }
      cb.disabled = false;
      return;
    }
    cb.disabled = false;
  });

  document.getElementById("onboarding-reset-btn")?.addEventListener("click", async e => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const r = await req("prefs", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ onboarding_hidden: false }),
      });
      state.prefs = r.prefs || Object.assign({}, state.prefs, { onboarding_hidden: false });
      onboardingSnoozed = false;
      try { sessionStorage.removeItem(ONBOARDING_SNOOZE_KEY); } catch (_) {}
      const modal = document.getElementById("settings-modal");
      if (modal) modal.hidden = true;
      renderOnboarding();
      const complete = (state.channels || []).length > 0 && (state.items || []).length > 0;
      toast(complete ? "已有渠道和事项，无需引导" : "已重新显示新手引导");
    } catch (err) {
      toast("重新显示失败：" + (err?.message || "请稍后重试"));
    } finally {
      btn.disabled = false;
    }
  });
}

// ---------- 事项表单弹窗 ----------

let repeatPresetDispatch = false;
let repeatCustomPicked = false;
let repeatCustomExpanded = false;
let occPreviewTimer = null;
let occPreviewSeq = 0;
let birthdayTipLatest = null;

function syncRepeatPresetUI() {
  const repSel = document.getElementById("f-repeat");
  const intervalEl = document.getElementById("f-interval");
  const calSel = document.getElementById("f-calendar");
  const customWrap = document.getElementById("f-repeat-custom");
  const adv = document.getElementById("f-interval-adv");
  const weeklyOpts = document.getElementById("f-weekly-opts");
  const monthlyOpts = document.getElementById("f-monthly-opts");
  if (!repSel || !intervalEl) return;
  const repeat = repSel.value || "once";
  const rawIv = String(intervalEl.value).trim();
  const ivNum = Number(rawIv);
  const nonUnit = rawIv === "" || !Number.isInteger(ivNum) || ivNum !== 1;
  const hasWeekdays = String(document.getElementById("f-weekdays")?.value || "").trim() !== "";
  const hasMonthWeekday = String(document.getElementById("f-month-weekday")?.value || "").trim() !== "";
  const nonLastDay = (document.getElementById("f-monthly-day-mode")?.value || "last_day") !== "last_day";
  const isLunar = !!(calSel && calSel.value === "lunar");
  const known = ["once", "daily", "weekly", "monthly", "yearly"].includes(repeat);
  const customMode = !isLunar && (nonUnit || hasWeekdays || hasMonthWeekday || nonLastDay || repeatCustomPicked || repeatCustomExpanded || !known);
  const activeKey = isLunar ? "yearly" : (customMode ? "custom" : repeat);
  if (customWrap) customWrap.hidden = !customMode;
  if (adv) {
    adv.open = customMode;
    adv.hidden = !customMode || repeat === "once";
  }
  if (weeklyOpts) weeklyOpts.hidden = !(customMode && repeat === "weekly");
  if (monthlyOpts) monthlyOpts.hidden = !(customMode && repeat === "monthly");
  document.querySelectorAll("#f-repeat-presets button[data-repeat-preset]").forEach(b => {
    const on = b.dataset.repeatPreset === activeKey;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

function syncAdvancedFields() {
  const repeat = document.getElementById("f-repeat").value;
  const cal = document.getElementById("f-calendar").value;
  const endMode = document.getElementById("f-end-mode").value;
  document.getElementById("f-interval-adv").hidden = repeat === "once";
  syncIntervalHint();
  document.getElementById("f-weekly-opts").hidden = repeat !== "weekly";
  document.getElementById("f-monthly-opts").hidden = repeat !== "monthly";
  document.getElementById("f-end-date-wrap").hidden = endMode !== "date";
  document.getElementById("f-end-count-wrap").hidden = endMode !== "count";
  const calSel = document.getElementById("f-calendar");
  const repSel = document.getElementById("f-repeat");
  const calHint = document.getElementById("f-calendar-hint");
  if (cal === "lunar") {
    repSel.value = "yearly";
    repSel.disabled = true;
    if (calHint) calHint.textContent = "按农历（阴历）日期每年提醒：先把所选日期换算成对应农历月日（如 2026-09-25 为农历八月十五），以后每年按同一农历日提醒（对应公历日期每年不同）。仅用于每年重复；遇闰月且当年无闰月时按非闰同月提醒；支持 1900–2100 年。农历三十若遇当月只有 29 天，自动在二十九提醒。";
  } else {
    repSel.disabled = false;
    if (calHint) calHint.textContent = "按公历（阳历）固定月日提醒；2 月 29 日遇平年在 2 月 28 日提醒。";
  }
  const allDay = document.getElementById("f-all-day").checked;
  document.getElementById("f-time").disabled = false;
  const timeLabel = document.getElementById("f-time-label");
  const allDayHint = document.getElementById("f-all-day-hint");
  if (timeLabel) timeLabel.textContent = allDay ? "当天推送时间" : "时间";
  if (allDayHint) allDayHint.hidden = !allDay;
  syncWeekdayPicker();
  syncMonthlyPolicyHint();
  updateRepeatKindTip();
  syncRepeatPresetUI();
}
// 重复间隔收在折叠区里；单位与白话说明统一用「每 N 天」避免「每隔一天」的歧义
function syncIntervalHint() {
  const repeatEl = document.getElementById("f-repeat");
  const input = document.getElementById("f-interval");
  const unitEl = document.getElementById("f-interval-unit");
  const hint = document.getElementById("f-interval-hint");
  const summaryEl = document.getElementById("f-interval-summary");
  if (!repeatEl || !input) return;
  const repeat = repeatEl.value;
  if (repeat === "once") {
    if (hint) { hint.hidden = true; hint.textContent = ""; }
    return;
  }
  const meta = {
    daily: { unit: "天", once: "每天", extra: "" },
    weekly: { unit: "周", once: "每周", extra: "具体星期几看下方「重复星期」，留空按开始日期" },
    monthly: { unit: "个月", once: "每月", extra: "每月几号按开始日期" },
    yearly: { unit: "年", once: "每年", extra: "每年同月同日" },
  }[repeat] || { unit: "天", once: "每天", extra: "" };
  if (unitEl) unitEl.textContent = meta.unit;
  const raw = String(input.value).trim();
  const n = Number(raw);
  const ok = raw !== "" && Number.isInteger(n) && n >= 1 && n <= 100;
  if (summaryEl) {
    summaryEl.textContent = ok
      ? (n === 1
        ? `自定义重复间隔（当前：每 1 ${meta.unit}一次，即${meta.once}）`
        : `自定义重复间隔（当前：每 ${n} ${meta.unit}一次）`)
      : "自定义重复间隔（请输入 1–100 的整数）";
  }
  if (hint) {
    hint.hidden = false;
    if (!ok) {
      // 输入过程中的小数/空值/越界不谎报天数，先提示合法范围；失焦后由 change 统一规范化
      hint.textContent = `请输入 1–100 的整数（例如 2 表示每 2 ${meta.unit}提醒一次）`;
    } else {
      const head = n === 1 ? `每 1 ${meta.unit}提醒一次，即${meta.once}` : `每 ${n} ${meta.unit}提醒一次`;
      hint.textContent = `${head}${meta.extra ? "；" + meta.extra : ""}（从开始日期起算）`;
    }
  }
}
// 生日提醒 / 纪念日按常识默认每年一次；仅新建表单自动套用，用户手动改过「重复」后不再干预
function autoYearlyKind(kind) {
  return kind === "birthday" || kind === "anniversary";
}
function updateRepeatKindTip() {
  const tip = document.getElementById("f-repeat-kind-tip");
  const form = document.getElementById("item-form");
  if (!tip || !form) return;
  const kind = document.getElementById("f-kind").value;
  const repeat = document.getElementById("f-repeat").value;
  const active = form.dataset.repeatAuto === "1" && autoYearlyKind(kind) && repeat === "yearly";
  tip.hidden = !active;
  tip.textContent = active
    ? `已按「${kindName(kind) || KIND[kind] || "该类型"}」自动设为每年重复一次；如果只需提醒这一次，可在上方「重复」改回「仅一次」。`
    : "";
}
function syncMonthlyPolicyHint() {
  const repeat = document.getElementById("f-repeat").value;
  const wrap = document.getElementById("f-monthly-mode-wrap");
  const hint = document.getElementById("f-monthly-policy-hint");
  if (!wrap || !hint) return;
  if (repeat !== "monthly") {
    wrap.hidden = true;
    hint.hidden = true;
    hint.textContent = "";
    return;
  }
  const mw = String(document.getElementById("f-month-weekday").value || "").trim();
  if (mw) {
    wrap.hidden = true;
    hint.hidden = false;
    hint.textContent = "当前按「每月第 N 个星期几」规则提醒（不按月号）；若选第 5 个而该月不足 5 个该星期，该月跳过不提醒。";
    return;
  }
  wrap.hidden = false;
  hint.hidden = false;
  const val = document.getElementById("f-date").value;
  let day = Number(String(val || "").slice(8, 10)) || 0;
  if (!(day >= 1 && day <= 31)) {
    const dt = new Date(val);
    day = Number.isFinite(dt.getTime()) ? dt.getDate() : 1;
  }
  const mode = document.getElementById("f-monthly-day-mode").value || "last_day";
  const texts = {
    "31|last_day": "注意：每月 31 号，小月（4、6、9、11 月）只有 30 天，2 月只有 28 或 29 天。默认策略：这些月份回落到当月最后一天（30 号或 28/29 号）提醒，不会漏掉当月。",
    "31|skip": "注意：已选严格跳过——没有 31 号的月份（4、6、9、11 月及所有年份的 2 月）都会跳过不提醒，只在 1、3、5、7、8、10、12 月提醒。",
    "30|last_day": "注意：每月 30 号，2 月最多只有 29 天（平年 28 天）。默认策略：2 月回落到当月最后一天（平年 2 月 28 日、闰年 2 月 29 日）提醒。",
    "30|skip": "注意：已选严格跳过——2 月永远没有 30 号，所有年份的 2 月都会跳过（闰年 2 月 29 日也不触发），其余月份每月 30 日照常提醒。",
    "29|last_day": "注意：每月 29 号，平年 2 月只有 28 天，会回落到 2 月 28 日提醒；闰年 2 月 29 日照常提醒。",
    "29|skip": "注意：已选严格跳过——平年 2 月（28 天）没有 29 号会跳过，闰年 2 月 29 日照常提醒，其余月份照常。",
  };
  hint.textContent = texts[day + "|" + mode] || "每月 1–28 号每个月都存在，不会遇到小月缺日；「回落月末」与「缺日跳过」两种策略效果一致。";
}
function renderKindSelects() {
  const list = kindList();
  const opts = list.map(k => `<option value="${esc(k.id)}">${esc(k.name)}</option>`).join("");
  for (const id of ["f-kind", "item-kind", "cal-kind-filter"]) {
    const sel = document.getElementById(id);
    if (!sel) continue;
    const prev = sel.value;
    const isForm = id === "f-kind";
    sel.innerHTML = (isForm ? "" : `<option value="">全部类型</option>`) + opts;
    if (prev && [...sel.options].some(o => o.value === prev)) sel.value = prev;
    else if (isForm) sel.value = list.some(k => k.id === "todo") ? "todo" : (list[0]?.id || "");
  }
}
function localTodayKey() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
function utcDayNumber(dateStr) {
  const s = String(dateStr || "");
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) return null;
  const [y, m, d] = s.split("-").map(Number);
  if (y < 1 || m < 1 || m > 12 || d < 1 || d > 31) return null;
  const dt = new Date(Date.UTC(y, m - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== m - 1 || dt.getUTCDate() !== d) return null;
  return Math.round(Date.UTC(y, m - 1, d) / 86400000);
}
function todayDayNumber() {
  const fromState = utcDayNumber(state.today);
  return fromState !== null ? fromState : utcDayNumber(localTodayKey());
}
function renderTimezoneSelect() {
  const sel = document.getElementById("f-tz");
  if (sel) fillTzSelect(sel, sel.value);
}
function fillTzSelect(sel, selectedVal, emptyLabel = "") {
  if (!sel) return;
  const prev = selectedVal !== undefined ? selectedVal : sel.value;
  const groups = new Map();
  for (const z of (state.timezones || [])) {
    const region = z.region_label || "其他";
    if (!groups.has(region)) groups.set(region, []);
    groups.get(region).push(z);
  }
  const firstLabel = emptyLabel || (sel.id === "daily-tz" ? "跟随 NAS 系统时区" : `跟随系统时区（${state.server_timezone?.offset || ""}）`);
  let html = `<option value="">${esc(firstLabel)}</option>`;
  for (const [region, list] of groups) {
    html += `<optgroup label="${esc(region)}">` + list.map(z =>
      `<option value="${esc(z.id)}" title="${esc(z.id)}">${esc(z.label)} · ${esc(z.offset)}</option>`
    ).join("") + `</optgroup>`;
  }
  sel.innerHTML = html;
  sel.value = prev && [...sel.options].some(o => o.value === prev) ? prev : "";
}
const BIRTHDAY_TIP_PHRASES = [
  "愿生日被温柔记得。",
  "愿这一天有光，也有小小的惊喜。",
  "被惦记的日子，总会被温柔想起。",
  "愿新的一岁，日子清亮，心里安然。",
  "重要的日子，小纸鹤替你记着。",
  "愿你今天笑得多一点，心里暖一点。",
  "愿这一天，所有的好都如约而至。",
  "愿今天的风，也对你温柔一点。",
  "愿今天的每一刻，都值得被记住。",
];
const ANNIVERSARY_TIP_PHRASES = [
  "愿它一直被记得。",
  "愿这段时光被温柔收藏。",
  "走过的每一步，都算数。",
  "值得记住的日子，值得被温柔提起。",
  "愿这份纪念陪你继续往前走。",
  "日子有迹可循，回忆有处安放。",
  "重要的日子，小纸鹤替你记着。",
  "愿此刻的你，一切都好。",
];
function pickRandomTipPhrase(pool) {
  return pool[Math.floor(Math.random() * pool.length)];
}
function updateAnniversaryTip(birthdayTip) {
  birthdayTipLatest = (birthdayTip && typeof birthdayTip === "object" && birthdayTip.date)
    ? birthdayTip
    : null;
  const tip = document.getElementById("f-anniversary-tip");
  if (!tip) return;
  const kind = document.getElementById("f-kind").value;
  const target = utcDayNumber(document.getElementById("f-date").value);
  const today = todayDayNumber();
  if (kind === "birthday") {
    if (target === null) {
      tip.hidden = true;
      tip.textContent = "";
      return;
    }
    if (birthdayTipLatest) {
      const days = Number(birthdayTipLatest.days);
      if (days === 0) {
        tip.textContent = `今天就是生日，生日快乐！${pickRandomTipPhrase(BIRTHDAY_TIP_PHRASES)}`;
      } else {
        tip.textContent = `距离下一个生日还有 ${days} 天（${birthdayTipLatest.date}，${birthdayTipLatest.weekday}）。${pickRandomTipPhrase(BIRTHDAY_TIP_PHRASES)}`;
      }
    } else {
      tip.textContent = "正在计算生日倒计时…";
    }
    tip.hidden = false;
    return;
  }
  if (kind !== "anniversary" || target === null || today === null) {
    tip.hidden = true;
    tip.textContent = "";
    return;
  }
  const diff = target - today;
  tip.textContent = diff <= 0
    ? `这个纪念日已经走过 ${-diff} 天。${pickRandomTipPhrase(ANNIVERSARY_TIP_PHRASES)}`
    : `距离这一天还有 ${diff} 天。${pickRandomTipPhrase(ANNIVERSARY_TIP_PHRASES)}`;
  tip.hidden = false;
}
function initKindSelects() {
  renderKindSelects();
  renderTimezoneSelect();
  document.getElementById("cal-weekstart").value = localStorage.getItem("papercrane.weekstart") || "1";
  document.getElementById("f-kind").addEventListener("change", updateAnniversaryTip);
  document.getElementById("f-date").addEventListener("change", updateAnniversaryTip);
  document.getElementById("f-date").addEventListener("input", updateAnniversaryTip);
}
function syncLeadPresets() {
  const input = document.getElementById("f-lead");
  if (!input) return;
  const raw = String(input.value).trim();
  const num = raw === "" ? NaN : Number(raw);
  document.querySelectorAll(".quick-leads button[data-lead]").forEach(b => {
    const active = Number.isFinite(num) && num === Number(b.dataset.lead);
    b.classList.toggle("active", active);
    b.setAttribute("aria-pressed", active ? "true" : "false");
  });
}

function syncWeekdayPicker() {
  const input = document.getElementById("f-weekdays");
  const picker = document.getElementById("f-weekday-picker");
  if (!input || !picker) return;
  const selected = new Set(String(input.value || "").split(",").map(s => s.trim())
    .filter(s => /^[1-7]$/.test(s)).map(Number));
  picker.querySelectorAll("button[data-wd]").forEach(b => {
    const on = selected.has(Number(b.dataset.wd));
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

function itemToFormFields(item, presetDate) {
  const defaultKind = kindList().some(k => k.id === "todo") ? "todo" : (kindList()[0]?.id || "todo");
  return {
    id: item ? item.id : "",
    kind: item ? item.kind : defaultKind,
    calendar: item ? (item.calendar || "solar") : "solar",
    title: item ? item.title : "",
    date: item ? item.date : (presetDate || state.today || new Date().toISOString().slice(0, 10)),
    time: item ? (item.time || "09:00") : "09:00",
    all_day: item ? (item.all_day ? 1 : 0) : 0,
    priority: item && Number(item.priority) >= 1 ? 1 : 0,
    tz: item ? (item.tz || "") : "",
    repeat: item ? item.repeat : "once",
    interval: item ? (item.interval || 1) : 1,
    weekdays: item ? (item.weekdays || "") : "",
    month_weekday: item ? (item.month_weekday || "") : "",
    monthly_day_mode: item ? (item.monthly_day_mode || "last_day") : "last_day",
    end_date: item && item.end_date ? item.end_date : "",
    end_count: item && Number(item.end_count) > 0 ? Number(item.end_count) : 0,
    lead_minutes: item ? (item.lead_minutes || 0) : 0,
    channel_id: item ? (item.channel_id || "") : "",
    template_id: item ? (item.template_id || "") : "",
    note: item ? (item.note || "") : "",
  };
}

function fillItemForm(fields, options = {}) {
  const m = Object.assign(itemToFormFields(null, options.presetDate), fields || {});
  const form = document.getElementById("item-form");
  resetOccurrencesPreview();
  form.reset();
  delete form.dataset.repeatAuto;
  repeatCustomPicked = false;
  repeatCustomExpanded = false;
  document.getElementById("form-msg").textContent = "";
  document.getElementById("f-id").value = m.id || "";
  document.getElementById("form-title").textContent = m.id ? "编辑事项" : "新建事项";
  const kindVal = [...document.getElementById("f-kind").options].some(o => o.value === m.kind) ? m.kind : (kindList().some(k => k.id === "todo") ? "todo" : (kindList()[0]?.id || "todo"));
  document.getElementById("f-kind").value = kindVal;
  document.getElementById("f-priority").value = Number(m.priority) >= 1 ? "1" : "0";
  const tzSel = document.getElementById("f-tz");
  const tz = m.tz || "";
  tzSel.value = [...tzSel.options].some(o => o.value === tz) ? tz : "";
  document.getElementById("f-calendar").value = m.calendar || "solar";
  document.getElementById("f-title").value = m.title || "";
  document.getElementById("f-date").value = m.date || "";
  document.getElementById("f-time").value = m.time || "09:00";
  document.getElementById("f-all-day").checked = !!m.all_day;
  document.getElementById("f-repeat").value = m.repeat || "once";
  document.getElementById("f-interval").value = m.interval == null ? 1 : m.interval;
  document.getElementById("f-weekdays").value = m.weekdays || "";
  document.getElementById("f-month-weekday").value = m.month_weekday || "";
  document.getElementById("f-monthly-day-mode").value = m.monthly_day_mode || "last_day";
  document.getElementById("f-lead").value = m.lead_minutes == null || m.lead_minutes === "" ? 0 : m.lead_minutes;
  document.getElementById("f-channel").value = m.channel_id || "";
  renderItemTemplateSelect(m.template_id || "");
  document.getElementById("f-note").value = m.note || "";
  setItemTemplatePreviewOpen(false);
  const advBox = document.getElementById("f-item-adv");
  if (advBox) advBox.open = !!(String(m.tz || "").trim() || Number(m.priority) >= 1 || m.end_date || Number(m.end_count) > 0);
  if (m.end_date) {
    document.getElementById("f-end-mode").value = "date";
    document.getElementById("f-end-date").value = m.end_date;
    document.getElementById("f-end-count").value = 10;
  } else if (Number(m.end_count) > 0) {
    document.getElementById("f-end-mode").value = "count";
    document.getElementById("f-end-date").value = "";
    document.getElementById("f-end-count").value = m.end_count;
  } else {
    document.getElementById("f-end-mode").value = "never";
    document.getElementById("f-end-date").value = "";
    document.getElementById("f-end-count").value = 10;
  }
  syncAdvancedFields();
  updateAnniversaryTip();
  if (lgTouch()) lgBlurTextFocus();
  document.getElementById("item-modal").hidden = false;
  syncLeadPresets();
  renderItemTemplatePreview();
  scheduleOccurrencesPreview(0);
}

function openItemForm(item, presetDate) {
  fillItemForm(itemToFormFields(item, presetDate));
  if (!item) {
    if (!lgTouch()) setTimeout(() => document.getElementById("f-title").focus(), 40);
  } else if (document.activeElement && /^(INPUT|TEXTAREA)$/.test(document.activeElement.tagName)) {
    document.activeElement.blur();
  }
}
function closeItemForm() { if (lgTouch()) lgBlurTextFocus();
  lgCloseAllPickers();
  resetOccurrencesPreview();
  document.getElementById("item-modal").hidden = true;
  syncLeadPresets();
}
function itemPayloadFromForm() {
  const endMode = document.getElementById("f-end-mode").value;
  return {
    kind: document.getElementById("f-kind").value,
    calendar: document.getElementById("f-calendar").value,
    title: document.getElementById("f-title").value,
    date: document.getElementById("f-date").value,
    time: document.getElementById("f-time").value || "09:00",
    priority: Number(document.getElementById("f-priority").value) >= 1 ? 1 : 0,
    tz: document.getElementById("f-tz").value || "",
    all_day: document.getElementById("f-all-day").checked ? 1 : 0,
    repeat: document.getElementById("f-repeat").value,
    interval: document.getElementById("f-interval").value,
    weekdays: document.getElementById("f-weekdays").value,
    month_weekday: document.getElementById("f-month-weekday").value,
    monthly_day_mode: document.getElementById("f-monthly-day-mode").value,
    end_date: endMode === "date" ? document.getElementById("f-end-date").value : "",
    end_count: endMode === "count" ? document.getElementById("f-end-count").value : 0,
    lead_minutes: document.getElementById("f-lead").value,
    channel_id: document.getElementById("f-channel").value,
    template_id: document.getElementById("f-template").value,
    note: document.getElementById("f-note").value,
  };
}

// ---------- 表单未来 3 次提醒预览（只读接口，不写库） ----------

function resetOccurrencesPreview() {
  clearTimeout(occPreviewTimer);
  occPreviewTimer = null;
  occPreviewSeq++;
  birthdayTipLatest = null;
  const list = document.getElementById("f-occ-preview-list");
  const empty = document.getElementById("f-occ-preview-empty");
  const status = document.getElementById("f-occ-preview-status");
  const tip = document.getElementById("f-anniversary-tip");
  if (list) { list.innerHTML = ""; list.hidden = false; }
  if (empty) { empty.hidden = true; empty.textContent = ""; }
  if (status) { status.hidden = true; status.textContent = ""; }
  if (tip) { tip.hidden = true; tip.textContent = ""; }
}
function scheduleOccurrencesPreview(delay = 250) {
  const modal = document.getElementById("item-modal");
  if (!modal || modal.hidden) return;
  clearTimeout(occPreviewTimer);
  occPreviewSeq++;
  occPreviewTimer = setTimeout(() => {
    occPreviewTimer = null;
    runOccurrencesPreview().catch(() => {});
  }, Math.max(0, Number(delay) || 0));
}
async function runOccurrencesPreview() {
  const modal = document.getElementById("item-modal");
  if (!modal || modal.hidden) return;
  const seq = ++occPreviewSeq;
  const status = document.getElementById("f-occ-preview-status");
  if (status) { status.textContent = "更新中…"; status.hidden = false; }
  try {
    const r = await req("items/occurrences-preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(itemPayloadFromForm()),
    });
    if (seq !== occPreviewSeq || modal.hidden) return;
    renderOccurrencesPreview(r || {});
  } catch (err) {
    if (seq !== occPreviewSeq || modal.hidden) return;
    if (status) { status.textContent = "预览暂时不可用"; status.hidden = false; }
    if (document.getElementById("f-kind").value === "birthday") {
      const tip = document.getElementById("f-anniversary-tip");
      if (tip && utcDayNumber(document.getElementById("f-date").value) !== null) {
        birthdayTipLatest = null;
        tip.textContent = "暂时无法计算生日倒计时";
        tip.hidden = false;
      }
    }
  }
}
function renderOccurrencesPreview(data) {
  updateAnniversaryTip(data ? data.birthday_tip : null);
  const list = document.getElementById("f-occ-preview-list");
  const empty = document.getElementById("f-occ-preview-empty");
  const status = document.getElementById("f-occ-preview-status");
  if (!list || !empty) return;
  const occs = Array.isArray(data.occurrences) ? data.occurrences : [];
  if (status) { status.hidden = true; status.textContent = ""; }
  list.innerHTML = occs.map(o => {
    const dueHm = String(o.due || "").slice(11, 16) || String(o.notify_time || "");
    const sub = Number(o.lead_minutes) > 0 ? `<span class="occ-sub">（事项 ${esc(dueHm)}，提前 ${esc(o.lead_minutes)} 分钟）</span>` : "";
    const tag = Number(o.all_day) > 0 ? `<span class="occ-tag">全天</span>` : "";
    return `<li class="occ-preview-item"><span class="occ-main">${esc(o.date)}（${esc(o.weekday)}）${esc(o.notify_time)} 推送</span>${tag}${sub}</li>`;
  }).join("");
  list.hidden = occs.length === 0;
  empty.hidden = occs.length > 0;
  empty.textContent = occs.length > 0 ? "" : (data.note || "按当前规则没有未来提醒");
}

function applyRepeatPreset(preset) {
  const repSel = document.getElementById("f-repeat");
  const calSel = document.getElementById("f-calendar");
  if (!repSel || repSel.disabled || (calSel && calSel.value === "lunar")) return;
  const knownPresets = ["once", "daily", "weekly", "monthly", "yearly"];
  if (preset === "custom") {
    repeatCustomPicked = true;
    repeatCustomExpanded = true;
    syncAdvancedFields();
    syncIntervalHint();
    const ivEl = document.getElementById("f-interval");
    if (ivEl) ivEl.focus();
    return;
  }
  if (!knownPresets.includes(preset)) return;
  repeatCustomPicked = false;
  repeatCustomExpanded = false;
  document.getElementById("f-interval").value = "1";
  document.getElementById("f-weekdays").value = "";
  document.getElementById("f-month-weekday").value = "";
  document.getElementById("f-monthly-day-mode").value = "last_day";
  syncWeekdayPicker();
  repeatPresetDispatch = true;
  try {
    repSel.value = preset;
    repSel.dispatchEvent(new Event("change", { bubbles: true }));
  } finally {
    repeatPresetDispatch = false;
  }
  syncAdvancedFields();
  syncIntervalHint();
  syncWeekdayPicker();
  renderItemTemplatePreview();
  scheduleOccurrencesPreview(250);
}

// ---------- 事项列表 ----------

function renderItemChannelSelect() {
  const d = defaultChannelObj();
  for (const id of ["f-channel", "item-channel", "cal-channel-filter"]) {
    const sel = document.getElementById(id);
    if (!sel) continue;
    const prev = sel.value;
    const channels = state.channels || [];
    const firstLabel = id === "f-channel"
      ? (d ? `跟随全局默认渠道（${esc(d.name)}）` : "所有启用渠道（未设置全局默认渠道）")
      : "全部渠道";
    sel.innerHTML = `<option value="">${firstLabel}</option>` +
      channels.map(c => `<option value="${esc(c.id)}">${esc(c.name)}（${esc(channelTypeLabel(c.type))}）</option>`).join("");
    if ([...sel.options].some(o => o.value === prev)) sel.value = prev;
  }
}
function renderItemTemplateSelect(selectedId = "") {
  const sel = document.getElementById("f-template");
  if (!sel) return;
  const sorted = (state.templates || []).slice().sort((a, b) => (a.kind_id ? 1 : 0) - (b.kind_id ? 1 : 0));
  sel.innerHTML = `<option value="">自动（跟随渠道 / 类型 / 全局默认）</option>` + sorted
    .map(t => {
      const fmtLabel = t.format === "card" ? "卡片" : "文本";
      const label = t.kind_id
        ? `${t.name}（${fmtLabel} · ${t.kind_name || kindName(t.kind_id)}专属）`
        : `${t.name}（${fmtLabel} · 通用）`;
      return `<option value="${esc(t.id)}">${esc(label)}</option>`;
    }).join("");
  sel.value = selectedId && [...sel.options].some(o => o.value === selectedId) ? selectedId : "";
}
const ITEM_PAGE_SIZE = 60;
let itemMoreFiltered = [];
let itemShownCount = 0;
let itemFilterKey = null;

function itemCardHtml(it) {
  const prio = Number(it.priority) >= 1 ? 1 : 0;
  const prioBadge = prio === 1 ? `<span class="prio-badge prio-1">${PRIORITY[1]}</span>` : "";
  const tzLabel = it.tz ? ((state.timezones || []).find(z => z.id === it.tz)?.label || it.tz) : "";
  const tplMeta = it.template_id && (state.templates || []).some(t => t.id === it.template_id)
    ? " · 专用模板：" + esc(templateNameById(it.template_id)) : "";
  return `<div class="item${it.completed ? " done" : ""}">
      <div style="flex:1;min-width:0">
        <div class="item-title"><span class="type-badge kind-dyn" style="${kindStyle(it.kind)}">${esc(kindName(it.kind))}</span>${prioBadge}<span class="item-name" title="${esc(it.title)}">${esc(it.title)}</span></div>
        <div class="item-meta">${it.all_day ? "全天" : esc(it.time)} · ${esc(it.date)}${tzLabel ? " · " + esc(tzLabel) : ""} · ${esc(repeatLabel(it))} · ${it.completed ? "已完成" : (it.enabled ? "" : "已停用")} · 提前 ${it.lead_minutes} 分钟 · ${esc(channelName(it.channel_id))}${tplMeta}${it.countdown ? " · " + countdownHtml(it.countdown) : ""}</div>
        ${it.elapsed && it.elapsed.text ? `<div class="item-warmtip">${esc(it.elapsed.text)}</div>` : ""}
        ${it.note ? `<div class="item-meta item-note" title="${esc(it.note)}">备注：${esc(it.note.slice(0, 140))}</div>` : ""}
      </div>
      <div class="item-actions">
        <button class="link-btn" data-toggle-done="${it.id}">${it.completed ? "恢复" : "完成"}</button>
        <button class="link-btn" data-edit="${it.id}">编辑</button>
        <button class="link-btn" data-toggle-enabled="${it.id}">${it.enabled ? "停用" : "启用"}</button>
        <button class="link-btn" data-test="${it.id}">测试</button>
        <button class="link-btn danger" data-del="${it.id}">删除</button>
      </div></div>`;
}

function syncItemMore() {
  const wrap = document.getElementById("item-more");
  const btn = document.getElementById("item-more-btn");
  wrap.hidden = itemShownCount >= itemMoreFiltered.length;
  btn.textContent = `加载更多（已显示 ${itemShownCount} / 共 ${itemMoreFiltered.length} 条）`;
}

function renderItems() {
  const rows = state.items || [];
  const q = document.getElementById("item-q").value.trim().toLowerCase();
  const kind = document.getElementById("item-kind").value;
  const status = document.getElementById("item-status").value;
  const ch = document.getElementById("item-channel").value;
  const filtered = rows.filter(it =>
    (!q || (it.title + " " + (it.note || "")).toLowerCase().includes(q)) &&
    (!kind || it.kind === kind) && (!ch || (it.channel_id || "") === ch) &&
    (!status || (status === "done" ? it.completed : status === "disabled" ? !it.enabled : !it.completed && it.enabled))
  );
  document.getElementById("item-stats").textContent =
    `共 ${rows.length} 条 · 待办 ${rows.filter(i => !i.completed && i.enabled).length} · 已完成 ${rows.filter(i => i.completed).length}`;
  const filterKey = [q, kind, status, ch].join("\u0001");
  const firstPage = Math.min(ITEM_PAGE_SIZE, filtered.length);
  // 筛选条件变化时回到首批；条件不变（如完成/停用/删除后的刷新）保留已展开的条数
  itemShownCount = filterKey === itemFilterKey
    ? Math.min(Math.max(itemShownCount, firstPage), filtered.length)
    : firstPage;
  itemFilterKey = filterKey;
  itemMoreFiltered = filtered;
  document.getElementById("item-list").innerHTML = filtered.length
    ? filtered.slice(0, itemShownCount).map(itemCardHtml).join("")
    : `<div class="empty"><span class="paper-plane">✦</span>没有符合条件的事项</div>`;
  syncItemMore();
}

function loadMoreItems() {
  const next = itemMoreFiltered.slice(itemShownCount, itemShownCount + ITEM_PAGE_SIZE);
  if (next.length) {
    document.getElementById("item-list").insertAdjacentHTML("beforeend", next.map(itemCardHtml).join(""));
    itemShownCount += next.length;
  }
  syncItemMore();
}

// ---------- 顶栏最近事项通知条 ----------

let tickerItems = [];
let tickerIndex = 0;
let tickerTimer = null;
let tickerSwapTimer = null;
let tickerPaused = false;
let tickerSignature = "";

function tickerReducedMotion() {
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}
function showTickerCurrent(animate = false) {
  const textEl = document.getElementById("notice-text");
  const btn = document.getElementById("notice-ticker");
  clearTimeout(tickerSwapTimer);
  textEl.classList.remove("swap");
  if (!tickerItems.length) {
    textEl.textContent = "最近没有待办事项";
    textEl.title = "";
    btn.title = "点此新建事项";
    btn.setAttribute("aria-label", "最近没有待办事项，点此新建事项");
    return;
  }
  const it = tickerItems[tickerIndex] || tickerItems[0];
  textEl.textContent = it.text;
  textEl.title = it.text;
  btn.title = it.text;
  btn.setAttribute("aria-label", "最近事项：" + it.text + "，点击查看");
  if (animate && !tickerReducedMotion()) {
    void textEl.offsetWidth;
    textEl.classList.add("swap");
    tickerSwapTimer = setTimeout(() => textEl.classList.remove("swap"), 340);
  }
}
function startTickerTimer() {
  clearInterval(tickerTimer);
  tickerTimer = null;
  if (tickerItems.length > 1 && !tickerPaused && !tickerReducedMotion()) {
    tickerTimer = setInterval(() => {
      tickerIndex = (tickerIndex + 1) % tickerItems.length;
      showTickerCurrent(true);
    }, 4500);
  }
}
function renderTicker() {
  clearInterval(tickerTimer);
  tickerTimer = null;
  const items = (state.items || [])
    .filter(it => it.enabled && !it.completed && it.countdown && it.countdown.days >= 0)
    .sort((a, b) =>
      (a.countdown.days - b.countdown.days) ||
      String(a.time || "").localeCompare(String(b.time || "")) ||
      String(a.title || "").localeCompare(String(b.title || "")))
    .slice(0, 5)
    .map(it => {
      const days = it.countdown.days;
      const text = days === 0
        ? (it.all_day ? `${it.title} · 今天 · 全天` : `${it.title} · 今天 · ${it.time}`)
        : `${it.title} · ${it.countdown.label}`;
      return { item: it, text };
    });
  const sig = items.length + "|" + (items[0]?.text || "");
  if (sig !== tickerSignature) {
    tickerSignature = sig;
    tickerIndex = 0;
  } else if (tickerIndex >= items.length) {
    tickerIndex = 0;
  }
  tickerItems = items;
  showTickerCurrent(false);
  startTickerTimer();
}
function bindTicker() {
  const btn = document.getElementById("notice-ticker");
  btn.addEventListener("mouseenter", () => {
    tickerPaused = true;
    startTickerTimer();
  });
  btn.addEventListener("mouseleave", () => {
    tickerPaused = false;
    startTickerTimer();
  });
  btn.addEventListener("focusin", () => {
    tickerPaused = true;
    startTickerTimer();
  });
  btn.addEventListener("focusout", () => {
    tickerPaused = false;
    startTickerTimer();
  });
  btn.addEventListener("click", () => {
    const cur = tickerItems[tickerIndex]?.item;
    if (cur) {
      const dateStr = (cur.countdown && cur.countdown.date) || cur.date;
      switchTab("calendar");
      if (App.openCalendarDate) App.openCalendarDate(dateStr);
    } else {
      App.openItemForm(null);
    }
  });
}

// ---------- 推送渠道 ----------

function openSmtpForm(sender) {
  const form = document.getElementById("smtp-form");
  const providerSel = document.getElementById("smtp-provider");
  const hostEl = document.getElementById("smtp-host");
  const portEl = document.getElementById("smtp-port");
  const secEl = document.getElementById("smtp-security");
  const fromEl = document.getElementById("smtp-from");
  const fromnameEl = document.getElementById("smtp-fromname");
  const passEl = document.getElementById("smtp-pass");
  form.hidden = false;
  if (!sender || (!sender.exists && !sender.from_addr && !sender.host)) {
    const p = SMTP_PROVIDERS.qq;
    document.getElementById("smtp-form-title").textContent = "配置发件邮箱";
    providerSel.value = "qq";
    hostEl.value = p.host;
    portEl.value = p.port;
    secEl.value = p.security;
    fromEl.value = "";
    fromEl.placeholder = "例如：" + p.fromHint;
    fromnameEl.value = "";
    passEl.value = "";
    passEl.placeholder = "填写邮箱授权码 / 应用专用密码";
  } else {
    const key = smtpHostToProvider(sender.host);
    const p = SMTP_PROVIDERS[key] || SMTP_PROVIDERS.custom;
    document.getElementById("smtp-form-title").textContent = "编辑发件邮箱";
    providerSel.value = key;
    hostEl.value = sender.host || p.host;
    portEl.value = sender.port || p.port;
    secEl.value = sender.security || p.security;
    fromEl.value = sender.from_addr || "";
    fromEl.placeholder = "例如：" + p.fromHint;
    fromnameEl.value = sender.from_name || "";
    passEl.value = "";
    passEl.placeholder = sender.password_configured ? "已保存，留空保持不变" : "填写邮箱授权码 / 应用专用密码";
  }
  document.getElementById("smtp-form-msg").textContent = "";
  form.scrollIntoView({ behavior: "smooth", block: "nearest" });
  if (lgTouch()) lgBlurTextFocus();
  else fromEl.focus();
}
function closeSmtpForm() { if (lgTouch()) lgBlurTextFocus(); 
  lgCloseAllPickers();
  document.getElementById("smtp-form").hidden = true;
}
function renderSmtps() {
  const list = document.getElementById("smtp-list");
  if (!list) return;
  const s = state.smtp || {};
  const newBtn = document.getElementById("smtp-new");
  if (newBtn) newBtn.hidden = !!s.exists;
  if (!s.exists) {
    list.innerHTML = `<div class="empty">还没有配置发件邮箱。点右上角「配置发件邮箱」，邮箱渠道与未来寄语都需要它才能发信。</div>`;
    return;
  }
  list.innerHTML = `
    <div class="smtp-card">
      <div class="smtp-card-head">
        <strong class="smtp-card-title">${esc(s.from_addr || "（未填发件地址）")}</strong>
        <span class="pill ${s.configured ? "ok" : "fail"}">${s.configured ? "已配置" : "待补全"}</span>
      </div>
      <div class="smtp-card-meta">${esc(s.from_name || "未填发件人名称")} · ${esc(s.host || "—")}:${esc(String(s.port || "—"))} · ${esc((s.security || "ssl").toUpperCase())}</div>
      <div class="smtp-card-meta">授权码：${s.password_configured ? "已保存（不回显）" : "未填写"}${!s.configured && s.missing?.length ? " · 缺少：" + esc(s.missing.join("、")) : ""}</div>
      <div class="smtp-card-actions">
        <button type="button" class="link-btn" data-smtp-test="1">测试</button>
        <button type="button" class="link-btn" data-smtp-edit="1">编辑</button>
        <button type="button" class="link-btn danger" data-smtp-del="1">删除</button>
      </div>
    </div>`;

  list.querySelector("[data-smtp-test]").addEventListener("click", async () => {
    toast("正在发送测试邮件...");
    try {
      const r = await req("smtp/test", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}),
      });
      toast(r.ok ? "测试邮件已发送：" + r.detail : "测试失败：" + r.detail);
    } catch (err) { toast(err.message); }
    await refresh();
  });
  list.querySelector("[data-smtp-edit]").addEventListener("click", () => {
    openSmtpForm(state.smtp);
  });
  list.querySelector("[data-smtp-del]").addEventListener("click", b => {
    armConfirm(b.currentTarget, async () => {
      try {
        await req("smtp", { method: "DELETE" });
        toast("已删除发件邮箱");
        await refresh();
      } catch (err) { toast(err.message); renderSmtps(); }
    });
  });
}
function smtpHostToProvider(host) {
  const h = String(host || "").trim();
  if (!h) return "qq";
  return Object.keys(SMTP_PROVIDERS).find(k => k !== "custom" && SMTP_PROVIDERS[k].host === h) || "custom";
}
function renderEmailSenderBlock() {
  const s = state.smtp || {};
  const status = document.getElementById("ch-smtp-status");
  const hint = document.getElementById("ch-smtp-hint");
  if (!s.exists) {
    status.textContent = "未配置";
    hint.textContent = "还没有发件邮箱：请先到下方「发件邮箱（SMTP）」卡片配置一个，再保存邮箱渠道。";
  } else {
    status.textContent = s.configured ? "已配置" : "待补全";
    hint.textContent = `将使用发件邮箱 ${s.from_addr || "（未填地址）"} 发送`;
  }
}
function renderChannelFields(type, savedState) {
  const fields = CHANNEL_FIELDS[type] || [];
  const emailExtra = document.getElementById("ch-email-extra");
  if (emailExtra) {
    emailExtra.hidden = type !== "email";
    if (type === "email") renderEmailSenderBlock(savedState);
  }
  const extraHint = (type === "feishu" || type === "dingtalk")
    ? `<p class="hint">消息会发到机器人所在的群：个人使用可建一个只有自己的群并添加机器人，消息不经过任何第三方中转。Webhook 地址与密钥只保存本机，不回显、不写日志。</p>`
    : "";
  document.getElementById("ch-fields").innerHTML = fields.map(([key, label, placeholder]) => {
    const isSecret = SECRET_FIELDS.has(key);
    const saved = savedState?.fields?.[key];
    const ph = saved
      ? (type === "email" && key === "to" ? "已保存，留空保持不变（多个用逗号分隔）" : "已保存，留空保持不变")
      : placeholder;
    return `<label>${esc(label)}<input id="ch-${key}" type="${isSecret ? "password" : "text"}" placeholder="${esc(ph)}" autocomplete="off" /></label>`;
  }).join("") + extraHint;
  const webhookHint = document.getElementById("ch-webhook-hint");
  if (webhookHint) webhookHint.hidden = type !== "webhook";
  const bottomHint = document.getElementById("ch-secret-hint");
  if (bottomHint) {
    bottomHint.textContent = type === "email"
      ? "凭据独立保存在 NAS 私有目录（0600 权限保护），接口与日志不回显明文；发件邮箱在下方「发件邮箱（SMTP）」卡片管理，可先点「测试」验证投递再保存。"
      : "凭据独立保存在 NAS 私有目录（0600 权限保护），不写入数据库；接口与日志不回显明文，留空表示保持原值。可先点「测试」验证连通性再保存。";
  }
}
function renderChannelTemplateOptions(selectedId = "") {
  const sel = document.getElementById("ch-template");
  if (!sel) return;
  const sorted = (state.templates || []).slice().sort((a, b) => (a.kind_id ? 1 : 0) - (b.kind_id ? 1 : 0));
  sel.innerHTML = `<option value="">自动（跟随事项专用 / 类型专属 / 全局默认）</option>` + sorted
    .map(t => {
      const label = t.kind_id ? `${t.name}（${t.kind_name || kindName(t.kind_id)}专属）` : `${t.name}（通用）`;
      return `<option value="${esc(t.id)}">${esc(label)}</option>`;
    }).join("");
  sel.value = selectedId && [...sel.options].some(o => o.value === selectedId) ? selectedId : "";
}
function templateNameById(id) {
  if (!id) return "自动（跟随事项专用 / 类型专属 / 全局默认）";
  const t = (state.templates || []).find(x => x.id === id);
  return t ? t.name : "默认模板";
}
let chTplPreviewTimer = null;
let chTplPreviewSeq = 0;
let chDraftTest = null;

function channelTestSig(payload) {
  const keys = new Set(["type", ...((CHANNEL_FIELDS[payload.type] || []).map(([k]) => k))]);
  keys.delete("name");
  keys.delete("template_id");
  keys.delete("enabled");
  const sigObj = {};
  for (const k of [...keys].sort()) {
    sigObj[k] = payload[k] === undefined || payload[k] === null ? "" : String(payload[k]);
  }
  return JSON.stringify(sigObj);
}

function updateChannelTplPreview(delay = 200) {
  if (!document.getElementById("ch-tpl-preview")) return;
  clearTimeout(chTplPreviewTimer);
  const seq = ++chTplPreviewSeq;
  chTplPreviewTimer = setTimeout(() => fetchChannelTplPreview(seq), delay);
}
async function fetchChannelTplPreview(seq) {
  const form = document.getElementById("channel-form");
  if (form && form.hidden) return;
  const box = document.getElementById("ch-tpl-preview");
  const nameEl = document.getElementById("ch-tpl-preview-name");
  const tid = document.getElementById("ch-template").value || "";
  if (tid) {
    const t = (state.templates || []).find(x => x.id === tid);
    if (!t) {
      nameEl.textContent = "模板不可用";
      box.innerHTML = tplBubbleHtml("text", "blue", "未找到该模板", "请重新选择推送模板");
      return;
    }
    nameEl.textContent = t.name;
    try {
      const r = await req("templates/preview", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: tid }),
      });
      if (seq !== chTplPreviewSeq) return;
      box.innerHTML = tplBubbleHtml(r.format || t.format, r.accent || t.accent, r.title, r.body);
    } catch (_) {
      if (seq !== chTplPreviewSeq) return;
      const p = localPreview(t);
      box.innerHTML = tplBubbleHtml(p.format, p.accent, p.title, p.body);
    }
    return;
  }
  nameEl.textContent = "按事项/类型自动匹配";
  const note = `<p class="hint ch-tpl-auto-note">自动模式（未指定本渠道模板）：优先使用事项专用模板；否则按事项类型匹配（日常待办→清单卡、会员到期→续费提醒、域名到期→预警、生日→祝福、纪念日→时光笺）；自定义类型回落全局默认模板。事项上单独指定的模板优先于渠道绑定。</p>`;
  const defaultTpl = (state.templates || []).find(t => t.is_default && !t.kind_id) || (state.templates || []).find(t => !t.kind_id);
  if (!defaultTpl) {
    box.innerHTML = note + `<p class="hint">暂无全局默认模板，将使用内置简洁文本。</p>`;
    return;
  }
  box.innerHTML = note + tplBubbleHtml(defaultTpl.format, defaultTpl.accent, defaultTpl.preview?.title || "", defaultTpl.preview?.body || "");
  try {
    const r = await req("templates/preview", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: defaultTpl.id }),
    });
    if (seq !== chTplPreviewSeq) return;
    box.innerHTML = note + tplBubbleHtml(r.format || defaultTpl.format, r.accent || defaultTpl.accent, r.title, r.body);
  } catch (_) {
    if (seq !== chTplPreviewSeq) return;
    const p = localPreview(defaultTpl);
    box.innerHTML = note + tplBubbleHtml(p.format, p.accent, p.title, p.body);
  }
}
function openChannelForm(ch, presetType) {
  chDraftTest = null;
  const form = document.getElementById("channel-form");
  form.hidden = false;
  document.getElementById("channel-form-title").textContent = ch ? "编辑渠道" : "添加渠道";
  document.getElementById("ch-id").value = ch ? ch.id : "";
  document.getElementById("ch-name").value = ch ? ch.name : "";
  const type = ch ? ch.type : (presetType || "feishu");
  document.getElementById("ch-type").value = type;
  renderChannelFields(type, ch ? ch.secret_state : null);
  renderChannelTemplateOptions(ch ? (ch.template_id || "") : "");
  const msgEl = document.getElementById("channel-form-msg");
  msgEl.textContent = "";
  msgEl.classList.remove("ok");
  updateChannelTplPreview();
  if (lgTouch()) lgBlurTextFocus();
  else document.getElementById("ch-name").focus();
}
function closeChannelForm() { if (lgTouch()) lgBlurTextFocus();  chDraftTest = null; lgCloseAllPickers(); document.getElementById("channel-form").hidden = true; }
function renderDefaultChannelCard() {
  const sel = document.getElementById("set-default-channel");
  if (!sel) return;
  const channels = state.channels || [];
  const prefId = String((state.prefs && state.prefs.default_channel_id) || "");
  const opts = [`<option value="">不设置（未指定渠道的事项发到所有启用渠道）</option>`];
  for (const c of channels) {
    const isPref = String(c.id) === prefId;
    const suffix = c.enabled ? "" : (isPref ? "（已停用，暂不生效，重新启用后恢复生效）" : "（已停用）");
    opts.push(`<option value="${esc(c.id)}"${(!c.enabled && !isPref) ? " disabled" : ""}>${esc(c.name)}（${esc(channelTypeLabel(c.type))}）${suffix}</option>`);
  }
  if (prefId && !channels.some(c => String(c.id) === prefId)) {
    opts.push(`<option value="${esc(prefId)}">原默认渠道已删除（请重新选择）</option>`);
  }
  sel.innerHTML = opts.join("");
  sel.value = prefId;
  const chk = document.getElementById("set-lifecycle-notify");
  if (chk) chk.checked = !(state.prefs && state.prefs.lifecycle_notify === false);
}
function renderChannels() {
  const rows = state.channels || [];
  document.getElementById("channel-list").innerHTML = rows.length ? rows.map(c => {
    const st = c.secret_state || {};
    const configured = !!st.configured;
    const test = c.last_test_at
      ? `<span class="pill ${c.last_test_ok ? "ok" : "fail"}">最近测试 ${c.last_test_ok ? "成功" : "失败"} · ${shortTime(c.last_test_at)}</span>`
      : `<span class="pill muted">未测试</span>`;
    const smtpWarn = c.type === "email" && st.smtp_missing?.length
      ? `<span class="fail-text"> · SMTP 缺少：${esc(st.smtp_missing.join("、"))}</span>` : "";
    return `<div class="item">
      <div class="channel-main">
        <div class="channel-title">
          ${esc(c.name)}
          <span class="type-badge ${esc(c.type)}">${esc(channelTypeLabel(c.type))}</span>
          <span class="pill ${configured ? "ok" : "fail"}">${configured ? "已配置" : "待补全"}</span>
          <span class="pill ${c.enabled ? "ok" : "muted"}">${c.enabled ? "启用" : "停用"}</span>
        </div>
        <div class="channel-meta">${test} <span class="tpl-bind">模板：${esc(templateNameById(c.template_id))}</span>${c.type === "email" && st.smtp_from ? ` · <span class="tpl-bind">发件：${esc(st.smtp_from)}</span>` : ""}${c.last_error ? " · " + esc(c.last_error.slice(0, 120)) : ""}${smtpWarn}</div>
      </div>
      <div class="item-actions">
        <button class="link-btn" data-ch-test="${c.id}">测试</button>
        <button class="link-btn" data-ch-edit="${c.id}">编辑</button>
        <button class="link-btn" data-ch-toggle="${c.id}">${c.enabled ? "停用" : "启用"}</button>
        <button class="link-btn danger" data-ch-del="${c.id}">删除</button>
      </div></div>`;
  }).join("") : `<div class="empty"><span class="paper-plane">✦</span>还没有推送渠道<br>点右上角「+ 添加渠道」新增飞书、钉钉、邮箱或通用 Webhook</div>`;

  document.querySelectorAll("[data-ch-test]").forEach(b => b.addEventListener("click", async () => {
    const c = (state.channels || []).find(x => String(x.id) === String(b.dataset.chTest));
    if (!c) return;
    const chForm = document.getElementById("channel-form");
    const editingThis = chForm && !chForm.hidden && String(document.getElementById("ch-id").value || "") === String(c.id);
    const templateId = editingThis ? (document.getElementById("ch-template").value || "") : (c.template_id || "");
    toast("正在测试渠道...");
    try {
      const r = await req("channels/" + encodeURIComponent(c.id) + "/test", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ template_id: templateId }),
      });
      if (r.ok) {
        if (r.rendered) {
          toast(`测试已发送 · 模板「${r.rendered.template_name || "自动"}」`);
          if (editingThis) {
            clearTimeout(chTplPreviewTimer);
            chTplPreviewSeq++;
            document.getElementById("ch-tpl-preview").innerHTML = tplBubbleHtml(r.rendered.format, r.rendered.accent, r.rendered.title, r.rendered.body);
            document.getElementById("ch-tpl-preview-name").textContent = r.rendered.template_name || templateNameById(templateId);
          }
        } else {
          toast("测试成功：" + r.detail);
        }
      } else {
        toast("测试失败：" + (r.detail || ""));
        if (r.meta?.hint) console.warn("排查建议：", r.meta.hint);
      }
    } catch (e) { toast(e.message); }
    await refresh();
  }));
  document.querySelectorAll("[data-ch-edit]").forEach(b => b.addEventListener("click", () => {
    openChannelForm(state.channels.find(c => c.id === b.dataset.chEdit));
  }));
  document.querySelectorAll("[data-ch-toggle]").forEach(b => b.addEventListener("click", async () => {
    const c = state.channels.find(x => x.id === b.dataset.chToggle);
    if (!c) return;
    await req("channels/" + encodeURIComponent(c.id), {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: c.enabled ? 0 : 1 })
    });
    await refresh();
  }));
  document.querySelectorAll("[data-ch-del]").forEach(b => b.addEventListener("click", () => {
    const c = state.channels.find(x => x.id === b.dataset.chDel);
    if (!c) return;
    armConfirm(b, async () => {
      try {
        await req("channels?id=" + encodeURIComponent(c.id), { method: "DELETE" });
        toast("已删除渠道");
        await refresh();
      } catch (err) { toast("删除失败：" + err.message); }
    });
  }));
}

// ---------- 事项类型管理 ----------

function armConfirm(btn, action) {
  if (btn.dataset.armed === "1") {
    clearTimeout(btn._armTimer);
    btn.dataset.armed = "";
    action();
    return;
  }
  btn.dataset.armed = "1";
  btn.dataset.origText = btn.textContent;
  btn.textContent = "确认删除？";
  btn.classList.add("confirming");
  clearTimeout(btn._armTimer);
  btn._armTimer = setTimeout(() => {
    if (!btn.isConnected) return;
    btn.dataset.armed = "";
    btn.textContent = btn.dataset.origText || "删除";
    btn.classList.remove("confirming");
  }, 3000);
}
function renderKindList() {
  const box = document.getElementById("kind-list");
  if (!box) return;
  const rows = kindList();
  box.innerHTML = rows.map(k => {
    const count = (state.items || []).filter(it => it.kind === k.id).length;
    return `<div class="kind-row">
      <input type="color" data-kind-color="${esc(k.id)}" value="${esc(kindColor(k.id))}" title="修改颜色（选择后立即保存）" aria-label="${esc(k.name)} 颜色" />
      <input type="text" class="kind-name-input" data-kind-name="${esc(k.id)}" value="${esc(k.name)}" maxlength="30" aria-label="类型名称" />
      <span class="kind-count">${count} 条事项</span>
      ${k.builtin ? `<span class="pill muted">内置</span>` : `<button type="button" class="link-btn danger" data-kind-del="${esc(k.id)}">删除</button>`}
    </div>`;
  }).join("");
}
function bindKindModal() {
  document.getElementById("kind-manage").addEventListener("click", () => {
    renderKindList();
    document.getElementById("kind-modal").hidden = false;
  });
  const list = document.getElementById("kind-list");
  list.addEventListener("change", async e => {
    const colorInput = e.target.closest("[data-kind-color]");
    const nameInput = e.target.closest("[data-kind-name]");
    if (colorInput) {
      const k = kindById(colorInput.dataset.kindColor);
      if (!k) return;
      try {
        await req("kinds", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: k.id, name: k.name, color: colorInput.value }) });
        await refresh();
      } catch (err) { toast(err.message); await refresh().catch(() => {}); }
      return;
    }
    if (nameInput) {
      const k = kindById(nameInput.dataset.kindName);
      if (!k) return;
      const name = nameInput.value.trim();
      if (name === k.name) return;
      try {
        await req("kinds", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: k.id, name, color: kindColor(k.id) }) });
        toast("类型已保存");
        await refresh();
      } catch (err) {
        toast(err.message);
        await refresh().catch(() => { renderKindList(); });
      }
    }
  });
  list.addEventListener("keydown", e => {
    if (e.key === "Enter" && e.target.matches("[data-kind-name]")) {
      e.preventDefault();
      e.target.blur();
    }
  });
  list.addEventListener("click", e => {
    const delBtn = e.target.closest("[data-kind-del]");
    if (!delBtn) return;
    const id = delBtn.dataset.kindDel;
    armConfirm(delBtn, async () => {
      try {
        await req("kinds?id=" + encodeURIComponent(id), { method: "DELETE" });
        toast("已删除类型");
        await refresh();
      } catch (err) { toast(err.message); }
    });
  });
  document.getElementById("kind-form").addEventListener("submit", async e => {
    e.preventDefault();
    const nameEl = document.getElementById("kind-name");
    const colorEl = document.getElementById("kind-color");
    try {
      await req("kinds", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: nameEl.value.trim(), color: colorEl.value }) });
      nameEl.value = "";
      await refresh();
      toast("已添加类型");
      if (!lgTouch()) nameEl.focus();
    } catch (err) { toast(err.message); }
  });
}

// ---------- 推送模板 ----------

function mdLite(text) {
  const inline = s => esc(s).replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  const out = [];
  let list = [];
  let quote = [];
  const flushList = () => { if (list.length) { out.push(`<ul>${list.map(li => `<li>${li}</li>`).join("")}</ul>`); list = []; } };
  const flushQuote = () => { if (quote.length) { out.push(`<blockquote>${quote.join("<br>")}</blockquote>`); quote = []; } };
  for (const line of String(text ?? "").split(/\r?\n/)) {
    if (/^\s*-\s+/.test(line)) {
      flushQuote();
      list.push(inline(line.replace(/^\s*-\s+/, "")));
    } else if (/^>\s?/.test(line)) {
      flushList();
      quote.push(inline(line.replace(/^>\s?/, "")));
    } else {
      flushList();
      flushQuote();
      if (line.trim()) out.push(`<p>${inline(line)}</p>`);
      else out.push(`<div class="md-gap"></div>`);
    }
  }
  flushList();
  flushQuote();
  return out.join("");
}
function accentTextOn(hex) {
  const n = parseInt(String(hex || "").replace("#", ""), 16);
  const r = (n >> 16) & 255, g = (n >> 8) & 255, b = n & 255;
  return (0.299 * r + 0.587 * g + 0.114 * b) > 150 ? "#0f172a" : "#ffffff";
}
function cardInlineHtml(text) {
  return esc(text)
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`\n]+)`/g, "<code>$1</code>");
}
function cardPlainText(text) {
  return String(text ?? "").replace(/\*\*/g, "").replace(/`/g, "").trim();
}
function feishuCardModel(body) {
  const raw = String(body ?? "").slice(0, 4000).replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const lines = raw.split("\n");
  let leadIdx = -1;
  for (let i = 0; i < lines.length; i++) {
    if (lines[i].trim()) {
      if (/^\*\*[^*\n]+\*\*/.test(lines[i].trim())) leadIdx = i;
      break;
    }
  }
  const blocks = [];
  let fieldsBuf = [], bulletsBuf = [], quoteBuf = [], paraBuf = [];
  const flushFields = () => { if (fieldsBuf.length) { blocks.push({ kind: "fields", fields: fieldsBuf }); fieldsBuf = []; } };
  const flushBullets = () => { if (bulletsBuf.length) { blocks.push({ kind: "bullets", items: bulletsBuf }); bulletsBuf = []; } };
  const flushQuote = () => { if (quoteBuf.length) { blocks.push({ kind: "quote", lines: quoteBuf }); quoteBuf = []; } };
  const flushPara = () => { if (paraBuf.length) { blocks.push({ kind: "p", lines: paraBuf }); paraBuf = []; } };
  const flushAll = () => { flushFields(); flushBullets(); flushQuote(); flushPara(); };
  const parseField = item => {
    const m = /^(.+?)[：:]\s*(.+)$/.exec(item);
    if (!m) return null;
    let key = m[1].trim();
    if (key.startsWith("**") && key.endsWith("**") && key.length >= 4) key = key.slice(2, -2).trim();
    const value = m[2].trim();
    if (!key || !value) return null;
    return { key, value, is_short: key.length <= 10 && value.length <= 22 };
  };
  lines.forEach((ln, i) => {
    const s = ln.trim();
    if (!s) { flushAll(); return; }
    if (i === leadIdx) { flushAll(); blocks.push({ kind: "lead", content: ln }); return; }
    if (s.startsWith(">")) {
      flushFields(); flushBullets(); flushPara();
      quoteBuf.push(cardPlainText(s.replace(/^>\s?/, "")));
      return;
    }
    const bm = /^[-*]\s+(.+)$/.exec(s);
    if (bm) {
      flushQuote(); flushPara();
      const item = bm[1].trim();
      const fld = parseField(item);
      if (fld) { flushBullets(); fieldsBuf.push(fld); }
      else { flushFields(); bulletsBuf.push(item); }
      return;
    }
    flushFields(); flushBullets(); flushQuote();
    paraBuf.push(ln);
  });
  flushAll();
  return { raw, blocks };
}
function cardBodyHtml(body) {
  const { raw, blocks } = feishuCardModel(body);
  const html = blocks.map((blk, idx) => {
    if (blk.kind === "lead") return `<div class="tpl-card-lead">${cardInlineHtml(blk.content)}</div>`;
    if (blk.kind === "fields") {
      return `<div class="tpl-fields">${blk.fields.map(f => `<div class="tpl-field${f.is_short ? "" : " long"}"><div class="tpl-field-k">${esc(f.key)}</div><div class="tpl-field-v">${cardInlineHtml(f.value)}</div></div>`).join("")}</div>`;
    }
    if (blk.kind === "bullets") {
      return `<div class="tpl-card-list">${blk.items.map(it => `<div>• ${cardInlineHtml(it)}</div>`).join("")}</div>`;
    }
    if (blk.kind === "quote") {
      const text = cardPlainText(blk.lines.join("\n")).slice(0, 500);
      return `<div class="tpl-card-note">${esc(text).replace(/\n/g, "<br>")}</div>`;
    }
    const text = blk.lines.join("\n").trim();
    const isFooter = idx === blocks.length - 1 && text.length <= 60
      && (text.startsWith("来自") || text.startsWith("——") || text.startsWith("—") || text.includes("小纸鹤"));
    if (isFooter) {
      const note = `<div class="tpl-card-note">${esc(cardPlainText(text).slice(0, 500))}</div>`;
      return `<hr class="tpl-card-hr">${note}`;
    }
    return `<div class="tpl-card-p">${blk.lines.map(ln => cardInlineHtml(ln)).join("<br>")}</div>`;
  });
  return html.length ? html.join("") : `<div class="tpl-card-p">${cardInlineHtml(raw)}</div>`;
}
function tplBubbleHtml(format, accent, title, body) {
  if (format === "card") {
    const color = TEMPLATE_ACCENTS[accent] || TEMPLATE_ACCENTS.blue;
    return `<div class="tpl-bubble card-mode">
      <div class="tpl-bubble-head" style="background-color:${color};color:${accentTextOn(color)}">${esc(title || "（无标题）")}</div>
      <div class="tpl-bubble-body">${cardBodyHtml(body)}</div>
    </div>`;
  }
  return `<div class="tpl-bubble text-mode">
    <div class="tpl-text-title">${esc(title || "（无标题）")}</div>
    <div class="tpl-bubble-body">${mdLite(body)}</div>
  </div>`;
}
function localRenderTpl(titleTpl, bodyTpl, ctx) {
  const renderOne = text => {
    let s = String(text ?? "");
    const ifRe = /\{\{#if\s+(\w+)\s*\}\}([\s\S]*?)\{\{\/if\}\}/g;
    for (let i = 0; i < 12; i++) {
      const before = s;
      s = s.replace(ifRe, (_, key, inner) => {
        const v = ctx[key];
        const keep = v !== undefined && v !== null && String(v).trim() !== "" && String(v) !== "普通";
        return keep ? inner : "";
      });
      if (s === before) break;
    }
    return s.replace(/\{\{\s*(\w+)\s*\}\}/g, (m, key) =>
      Object.prototype.hasOwnProperty.call(ctx, key) ? (ctx[key] == null ? "" : String(ctx[key])) : m
    );
  };
  return { title: renderOne(titleTpl), body: renderOne(bodyTpl) };
}
function localLeadText(minutes) {
  const m = Math.max(0, Number(minutes) || 0);
  if (m <= 0) return "准点";
  if (m % 10080 === 0) return `提前 ${m / 10080} 周`;
  if (m % 1440 === 0) return `提前 ${m / 1440} 天`;
  if (m % 60 === 0) return `提前 ${m / 60} 小时`;
  return `提前 ${m} 分钟`;
}
function localRepeatText(it) {
  const r = it.repeat || "once";
  let base = REPEAT[r] || r;
  const iv = Number(it.interval || 1);
  if (r !== "once" && iv > 1) base = `每 ${iv} ${{ daily: "天", weekly: "周", monthly: "个月", yearly: "年" }[r] || r}`;
  if (it.calendar === "lunar") base = "农历" + base;
  if (it.end_date) base += `，至 ${it.end_date}`;
  if (it.end_count) base += `，共 ${it.end_count} 次`;
  return base;
}
function localWeekdayCn(dateKey) {
  const n = utcDayNumber(dateKey);
  if (n === null) return "";
  return "周" + "一二三四五六日"[(new Date(n * 86400000).getUTCDay() + 6) % 7];
}
function localDateOffset(baseKey, days) {
  const n = utcDayNumber(baseKey);
  return n === null ? baseKey : new Date((n + days) * 86400000).toISOString().slice(0, 10);
}
function localCtxFromItem(it) {
  const todayKey = state.today || localTodayKey();
  const dateKey = (it.countdown && it.countdown.date) || it.date || todayKey;
  const time = it.time || "09:00";
  const baseDay = todayDayNumber();
  const targetDay = utcDayNumber(dateKey);
  const days = targetDay !== null && baseDay !== null ? targetDay - baseDay : Number(it.countdown?.days || 0);
  const daysText = days === 0 ? "今天" : (days > 0 ? `还有 ${days} 天` : `已过 ${-days} 天`);
  const tz = it.tz || "";
  const tzLabel = tz ? ((state.timezones || []).find(z => z.id === tz)?.label || tz) : "";
  return {
    title: it.title || "",
    kind: kindName(it.kind),
    kind_color: kindColor(it.kind),
    date: dateKey,
    time,
    due: `${dateKey} ${time}`,
    weekday: localWeekdayCn(dateKey),
    lunar: "",
    days: String(days),
    days_text: daysText,
    lead_minutes: String(Number(it.lead_minutes) || 0),
    lead_text: localLeadText(it.lead_minutes),
    anniversary: it.countdown?.anniversary || "",
    note: it.note || "",
    repeat: localRepeatText(it),
    priority: Number(it.priority) >= 1 ? "重要" : "",
    elapsed_text: it.elapsed?.text || "",
    elapsed_days: it.elapsed?.days != null ? String(it.elapsed.days) : "",
    tz,
    tz_label: tzLabel,
    channel: "示例渠道",
    today: todayKey,
  };
}
function localPreviewCtx(kindId) {
  if (kindId) {
    const match = (state.items || []).find(it => it.kind === kindId);
    if (match) return localCtxFromItem(match);
  }
  const todayKey = state.today || localTodayKey();
  const samples = {
    todo: { kind: "todo", title: "交房租", offset: 1, time: "10:00", lead_minutes: 60, note: "记得提前转账", repeat: "once" },
    subscription: { kind: "subscription", title: "视频网站年费会员", offset: 1, time: "15:00", lead_minutes: 1440, note: "年付 198 元，不常用可考虑取消自动续费", repeat: "yearly" },
    domain: { kind: "domain", title: "example.com 域名", offset: 15, time: "09:00", lead_minutes: 10080, note: "记得提前续费，别让网站掉线", repeat: "yearly" },
    birthday: { kind: "birthday", title: "妈妈生日", offset: 3, time: "09:00", lead_minutes: 1440, note: "订蛋糕", repeat: "yearly", anniversary: "30 周岁" },
    anniversary: { kind: "anniversary", title: "我们的纪念日", offset: 5, time: "09:00", lead_minutes: 1440, note: "一起去看海", repeat: "yearly", elapsedDays: 360 },
  };
  const s = samples[kindId] || samples.todo;
  const dateKey = localDateOffset(todayKey, s.offset);
  return localCtxFromItem({
    kind: s.kind, title: s.title, date: dateKey, time: s.time, lead_minutes: s.lead_minutes,
    note: s.note, repeat: s.repeat, priority: s.priority || 0,
    countdown: { date: dateKey, days: s.offset, anniversary: s.anniversary || "" },
    elapsed: s.elapsedDays ? { days: s.elapsedDays, text: `已经过去 ${s.elapsedDays} 天` } : null,
  });
}
function localPreview(t, kindId = "", itemId = "") {
  const item = itemId ? (state.items || []).find(it => String(it.id) === String(itemId)) : null;
  const ctx = item ? localCtxFromItem(item) : localPreviewCtx(kindId || t?.kind_id || "");
  const r = localRenderTpl(t?.title_tpl || "", t?.body_tpl || "", ctx);
  return { title: r.title, body: r.body, format: t?.format || "card", accent: t?.accent || "blue" };
}
function localPreviewForItem(t, item) {
  const r = localRenderTpl(t?.title_tpl || "", t?.body_tpl || "", localCtxFromItem(item || {}));
  return { title: r.title, body: r.body, format: t?.format || "card", accent: t?.accent || "blue" };
}
// 模板预览沿用后端 resolve_template / templates_for_kind 的层级与排序
const ITEM_FALLBACK_TPL = {
  id: "tpl_simple", name: "简洁文本", format: "text", accent: "blue",
  title_tpl: "[{{kind}}] {{title}}",
  body_tpl: "时间：{{due}}{{#if lead_text}} · {{lead_text}}{{/if}}{{#if priority}}\n标记：{{priority}}{{/if}}{{#if note}}\n备注：{{note}}{{/if}}",
  kind_id: "", is_default: 1,
};
function resolveItemFormTemplate(payload = {}) {
  const list = state.templates || [];
  const byId = id => id ? list.find(t => String(t.id) === String(id)) : null;
  const direct = byId(payload.template_id);
  if (direct) return { tpl: direct, sourceLabel: "事项专用模板" };
  if (payload.channel_id) {
    const ch = (state.channels || []).find(c => String(c.id) === String(payload.channel_id));
    const chTpl = ch && byId(ch.template_id);
    if (chTpl) return { tpl: chTpl, sourceLabel: "渠道绑定模板" };
  }
  if (payload.kind) {
    const kindRows = list.filter(t => (t.kind_id || "") === payload.kind).slice();
    kindRows.sort((a, b) => (String(a.name || "") < String(b.name || "") ? -1 : (String(a.name || "") > String(b.name || "") ? 1 : 0)) || (String(a.id || "") < String(b.id || "") ? -1 : (String(a.id || "") > String(b.id || "") ? 1 : 0)));
    kindRows.sort((a, b) => String(a.updated_at || a.created_at || "").localeCompare(String(b.updated_at || b.created_at || "")) * -1);
    kindRows.sort((a, b) => Number(b.is_default || 0) - Number(a.is_default || 0));
    if (kindRows.length) return { tpl: kindRows[0], sourceLabel: "事项类型专属模板" };
  }
  const globals = list.filter(t => !t.kind_id && Number(t.is_default || 0) === 1).slice();
  globals.sort((a, b) => String(a.created_at || "").localeCompare(String(b.created_at || "")));
  if (globals.length) return { tpl: globals[0], sourceLabel: "全局默认模板" };
  const anyGeneral = list.find(t => !t.kind_id);
  if (anyGeneral) return { tpl: anyGeneral, sourceLabel: "全局默认模板" };
  return { tpl: ITEM_FALLBACK_TPL, sourceLabel: "内置简洁文本" };
}
function renderItemTemplatePreview() {
  const panel = document.getElementById("f-template-preview");
  if (!panel || panel.hidden) return;
  const draft = Object.assign({ id: "" }, itemPayloadFromForm());
  const { tpl, sourceLabel } = resolveItemFormTemplate(draft);
  const r = localPreviewForItem(tpl, draft);
  document.getElementById("f-tpl-preview-name").textContent = `模板：${tpl.name} · ${sourceLabel}`;
  document.getElementById("f-tpl-preview-bubble").innerHTML = tplBubbleHtml(r.format, r.accent, r.title, r.body);
}
function setItemTemplatePreviewOpen(open) {
  const panel = document.getElementById("f-template-preview");
  const btn = document.getElementById("f-template-preview-btn");
  if (!panel || !btn) return;
  panel.hidden = !open;
  btn.setAttribute("aria-expanded", open ? "true" : "false");
  btn.textContent = open ? "收起预览" : "预览效果";
  if (open) renderItemTemplatePreview();
  else document.getElementById("f-tpl-preview-bubble").innerHTML = "";
}
let compareCache = {};
let compareSeq = 0;
function tplUsageInfo(t) {
  let base = "";
  if (t.kind_id) {
    base = `自动用于「${t.kind_name || kindName(t.kind_id)}」类型事项`;
  } else if (t.is_default) {
    base = "全局默认（未指定模板时兜底）";
  } else {
    base = "通用模板（需被渠道或事项选中才用）";
  }
  const chNames = (state.channels || []).filter(c => c.template_id === t.id).map(c => c.name);
  const itemNames = (state.items || []).filter(it => it.template_id === t.id).map(it => it.title);
  let extra = "";
  if (chNames.length) {
    const chText = chNames.length > 2 ? `${chNames.slice(0, 2).join("、")} 等 ${chNames.length} 个` : chNames.join("、");
    extra += ` · 绑定渠道：${chText}`;
  }
  if (itemNames.length) {
    const itemText = itemNames.length > 2 ? `${itemNames.slice(0, 2).join("、")} 等 ${itemNames.length} 条` : itemNames.join("、");
    extra += ` · 事项专用：${itemText}`;
  }
  return base + extra;
}
function tplGuideHtml() {
  const vars = state.template_variables || [];
  const varRows = vars.map(v =>
    `<tr><td class="tpl-var-col"><code>{{${esc(v.key)}}}</code></td><td>${esc(v.label)}：${esc(v.desc)}</td><td>${esc(v.sample)}</td></tr>`
  ).join("");
  return `
    <h5>1. 模板是什么？怎么和事项、渠道联动？</h5>
    <p>模板只管「消息长什么样」（标题、正文、版式与主题色），不管「什么时候提醒」（看事项的日期 / 时间 / 提前提醒），也不管「发到哪」（看事项的推送渠道）。发送时会按下面顺序挑一套模板，前一层命中就不再往下找；某一层绑定的模板后来被删除了，会自动跳过它继续往下匹配：</p>
    <ol>
      <li><strong>事项专用模板</strong>：在「编辑事项 → 推送模板」里指定，只对这一条事项生效（优先级最高）。</li>
      <li><strong>渠道绑定模板</strong>：在「设置 → 推送设置 → 编辑渠道 → 推送模板」里指定，作为这个渠道默认使用的模板。</li>
      <li><strong>事项类型专属模板</strong>：在「编辑模板 → 适用类型」里选择类型（如「域名到期 · 到期预警」），该类型事项自动匹配。</li>
      <li><strong>全局默认模板</strong>：在通用模板卡片上点「设为默认」指定（内置默认是「简洁文本」）。</li>
      <li><strong>内置简洁文本兜底</strong>：以上都没有匹配到时使用内置「简洁文本」。</li>
    </ol>
    <p class="hint">小技巧：用上方「用同一条事项预览所有模板」选一条你建好的真实事项，就能横向对比每套模板在它身上的实际效果。</p>
    <h5>2. 模板编辑器字段说明与变量表</h5>
    <ul>
      <li><strong>名称</strong>：模板在列表和下拉框里的显示名（≤30 字），不影响消息内容。</li>
      <li><strong>适用类型</strong>：留空（通用）表示不限定类型，可被渠道/事项指定或设为全局默认；选某个类型后作为该类型的专属模板（优先级第 3 层）。</li>
      <li><strong>格式</strong>：文本或卡片，决定各渠道按纯文字还是排版卡片发送（详见下方边界表）。</li>
      <li><strong>主题色</strong>：卡片格式下的配色（飞书标题栏颜色、邮件顶条与标签色等；文本格式不显示颜色，钉钉卡片也不带颜色）。</li>
      <li><strong>标题模板</strong>：消息的标题（≤200 字），可插入变量。</li>
      <li><strong>正文模板</strong>：消息的正文（≤2000 字），支持变量、条件块与简单排版记号。</li>
    </ul>
    <div class="tpl-table-wrap">
      <table class="tpl-help-table tpl-var-table">
        <thead><tr><th>变量</th><th>含义</th><th>示例</th></tr></thead>
        <tbody>${varRows}</tbody>
      </table>
    </div>
    <p><strong>变量语法</strong>：</p>
    <ul>
      <li><code>{{变量}}</code>：替换成对应内容；写错或不认识的变量会原样保留（不会报错，也不会变空）。</li>
      <li><code>{{#if 变量}}…{{/if}}</code>：当变量为空或只有空白时，把整段隐藏；条件块之间可以嵌套。普通事项的 <code>{{priority}}</code> 为空（只有标为「重要」才输出「重要」），最适合包在 <code>{{#if priority}}</code> 里。</li>
      <li>点「标题模板 / 正文模板」下方的变量小标签（<code>{{...}}</code> 胶囊按钮），会把变量插入到最后一次聚焦的输入框（标题或正文）的当前光标处。</li>
    </ul>
    <h5>3. 各渠道卡片边界（文本 vs 卡片到底发成什么样）</h5>
    <p><strong>「文本」格式所有渠道都按纯文字发送（标题 + 换行 + 正文），不做排版；只有「卡片」格式才做排版。</strong>同一套模板发到不同渠道，外观差异很大：</p>
    <div class="tpl-table-wrap">
      <table class="tpl-help-table tpl-channel-table">
        <thead><tr><th>渠道</th><th>文本格式</th><th>卡片格式</th><th>边界与注意</th></tr></thead>
        <tbody>
          <tr>
            <td class="tpl-var-col">飞书</td>
            <td><code>text</code> 消息（标题 + 换行 + 正文）</td>
            <td><code>interactive</code> 卡片：主题色标题栏（标题截断 120 字）、正文首行加粗作摘要、<code>- 字段：值</code> 变双列信息栏、其它 <code>- </code> 行是圆点列表、<code>&gt;</code> 引用显示灰色备注、结尾短句（含「来自 / —— / 小纸鹤」）显示灰色备注且前面自动带 <code>hr</code> 分隔线</td>
            <td>半宽双列要求「键 ≤10 字且值 ≤22 字」，否则独占整行；正文最多 4000 字、备注 500 字。单独写 <code>---</code> 按普通文字显示（自动分隔线只在结尾备注前生成）。<strong>不支持</strong>表格 / 图片 / 跳转按钮（actionCard 暂不做），<code>#</code> 标题与斜体等不保证生效。</td>
          </tr>
          <tr>
            <td class="tpl-var-col">钉钉</td>
            <td><code>text</code> 文本消息</td>
            <td>Markdown 消息：标题自动加粗置顶，<code>**加粗**</code>、<code>- </code> 列表、<code>&gt;</code> 引用可用，<code>---</code> 转成 <code>────────</code> 分隔线，行内反引号会被去掉，总长 ≤5000 字</td>
            <td><strong>没有</strong>彩色卡片与双列字段，主题色不生效；<code>- 字段：值</code> 按普通列表逐行显示。</td>
          </tr>
          <tr>
            <td class="tpl-var-col">邮箱</td>
            <td>纯文本邮件</td>
            <td>HTML 卡片邮件（600px 白卡 + 6px 主题色顶条 +「小纸鹤 · 提醒」标签），支持标题 / 粗斜体 / 删除线 / 行内代码 / 有序无序列表 / 引用 / 代码块 / 分隔线 / 安全链接（http、https、mailto），深色模式适配，另附纯文本副本</td>
            <td>不加载外链 CSS / 图片 / 脚本，邮件里不要指望插图或外部样式生效。</td>
          </tr>
          <tr>
            <td class="tpl-var-col">通用 Webhook</td>
            <td>POST JSON：<code>title</code>、<code>text</code>、<code>content</code>、<code>msgtype:"text"</code></td>
            <td>同上且 <code>msgtype:"markdown"</code>，另带 <code>markdown</code> 字段（原始正文，不做平台排版，由接收端渲染）</td>
            <td>是否好看取决于接收端（如自建服务 / 自动化平台）怎么解析；可选带 <code>dedupe_key</code> 与请求头 <code>Authorization: Bearer</code>。</td>
          </tr>
          <tr>
            <td class="tpl-var-col">未来寄语</td>
            <td colspan="2">固定走邮件 HTML 卡片（violet 主题色，发件人显示「小纸鹤 · 未来寄语」）</td>
            <td>未来寄语<strong>不使用</strong>推送模板，给它选模板不会生效。</td>
          </tr>
        </tbody>
      </table>
    </div>
    <h5>4. 改坏了怎么恢复？</h5>
    <p>内置模板可以改、可以复制，但不可删除；自建模板可自由删除。如果内置模板文案改乱了，到「设置 → 偏好设置 → 恢复默认设置 → 内置模板」一键恢复出厂文案（自建模板保留）。删除某套自建模板时，原来绑定它的渠道和事项会自动清空该绑定，回到自动匹配。</p>
  `;
}
function renderTplGuide() {
  const html = tplGuideHtml();
  const pageBox = document.getElementById("tpl-guide-body");
  const inlineBox = document.getElementById("tpl-help-inline");
  if (pageBox) pageBox.innerHTML = html;
  if (inlineBox) inlineBox.innerHTML = html;
}
function tplCardHtml(t, compareItem) {
  const key = compareItem ? `${compareItem.id}:${t.id}:${t.updated_at || ""}` : "";
  const cached = compareItem ? compareCache[key] : null;
  const pv = compareItem
    ? (cached || localPreviewForItem(t, compareItem))
    : (t.preview && t.preview.title !== undefined
      ? { title: t.preview.title, body: t.preview.body, format: t.format, accent: t.accent }
      : localPreview(t));
  const color = TEMPLATE_ACCENTS[t.accent] || TEMPLATE_ACCENTS.blue;
  return `<div class="tpl-card" style="--tpl-color:${color}">
    <div class="tpl-card-head">
      <strong class="tpl-name" title="${esc(t.name)}">${esc(t.name)}</strong>
      <div class="tpl-badges">
        ${t.is_default && !t.kind_id ? `<span class="pill ok">全局默认</span>` : ""}
        ${t.builtin ? `<span class="pill muted">内置</span>` : ""}
        ${t.kind_id ? `<span class="pill">适用于 ${esc(t.kind_name || kindName(t.kind_id))}</span>` : ""}
        <span class="type-badge">${t.format === "card" ? "卡片" : "文本"}</span>
      </div>
    </div>
    <p class="hint tpl-usage">${esc(tplUsageInfo(t))}</p>
    ${compareItem ? `<p class="hint tpl-compare-hint">基于同一事项「${esc(compareItem.title)}」渲染</p>` : ""}
    <div data-tpl-bubble="${esc(t.id)}">${tplBubbleHtml(pv.format || t.format, pv.accent || t.accent, pv.title, pv.body)}</div>
    <div class="tpl-card-actions">
      <button type="button" class="link-btn" data-tpl-edit="${esc(t.id)}">编辑</button>
      <button type="button" class="link-btn" data-tpl-copy="${esc(t.id)}">复制</button>
      ${!t.kind_id ? (t.is_default ? `<span class="hint tpl-auto-hint">当前全局默认</span>` : `<button type="button" class="link-btn" data-tpl-default="${esc(t.id)}">设为默认</button>`) : `<span class="hint tpl-auto-hint">已随类型自动生效</span>`}
      ${!t.builtin ? `<button type="button" class="link-btn danger" data-tpl-del="${esc(t.id)}">删除</button>` : ""}
    </div>
  </div>`;
}
function renderTemplates() {
  const grid = document.getElementById("tpl-grid");
  const kindGrid = document.getElementById("tpl-kind-grid");
  if (!grid || !kindGrid) return;
  const compareSel = document.getElementById("tpl-compare-item");
  let compareItem = null;
  if (compareSel) {
    const prev = compareSel.value || "";
    compareSel.innerHTML = `<option value="">各模板默认示例数据</option>` + (state.items || [])
      .map(it => `<option value="${esc(it.id)}">${esc(kindName(it.kind))} · ${esc(it.title)}</option>`).join("");
    compareSel.value = prev && [...compareSel.options].some(o => o.value === prev) ? prev : "";
    compareItem = compareSel.value ? (state.items || []).find(it => String(it.id) === compareSel.value) || null : null;
  }
  const rows = state.templates || [];
  const general = rows.filter(t => !t.kind_id);
  const specific = rows.filter(t => t.kind_id);
  grid.innerHTML = general.length ? general.map(t => tplCardHtml(t, compareItem)).join("")
    : `<div class="empty tpl-empty">还没有通用模板</div>`;
  kindGrid.innerHTML = specific.length ? specific.map(t => tplCardHtml(t, compareItem)).join("")
    : `<div class="empty tpl-empty">还没有类型专属模板，可在编辑模板时选择「适用类型」</div>`;
  renderTplGuide();
  scheduleComparePreviews(compareItem, [...general, ...specific]);
}

// 用服务端真实预览渲染「同一事项对比」（保证农历/周年/时区等变量与实际推送一致），失败时才用本地兜底
async function scheduleComparePreviews(compareItem, rows) {
  if (!compareItem) return;
  const itemId = String(compareItem.id);
  const seq = ++compareSeq;
  const jobs = rows.filter(t => !compareCache[`${itemId}:${t.id}:${t.updated_at || ""}`]).map(async t => {
    try {
      const r = await req("templates/preview", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title_tpl: t.title_tpl, body_tpl: t.body_tpl, format: t.format, accent: t.accent, item_id: itemId,
        }),
      });
      return [t, { title: r.title, body: r.body, format: r.format || t.format, accent: r.accent || t.accent }];
    } catch (_) {
      return [t, null];
    }
  });
  const results = await Promise.all(jobs);
  if (seq !== compareSeq) return;
  const curSel = document.getElementById("tpl-compare-item");
  if (!curSel || String(curSel.value) !== itemId) return;
  for (const [t, res] of results) {
    if (!res) continue;
    compareCache[`${itemId}:${t.id}:${t.updated_at || ""}`] = res;
    const box = document.querySelector(`[data-tpl-bubble="${CSS.escape(t.id)}"]`);
    if (box) box.innerHTML = tplBubbleHtml(res.format, res.accent, res.title, res.body);
  }
}
function bindTemplateGrid() {
  const wrap = document.getElementById("tpl-groups");
  if (!wrap || wrap.dataset.bound === "1") return;
  wrap.dataset.bound = "1";
  wrap.addEventListener("click", async e => {
    const btn = e.target.closest("button[data-tpl-edit], button[data-tpl-copy], button[data-tpl-default], button[data-tpl-del]");
    if (!btn) return;
    const id = btn.dataset.tplEdit || btn.dataset.tplCopy || btn.dataset.tplDefault || btn.dataset.tplDel;
    const t = (state.templates || []).find(x => x.id === id);
    if (!t) return;
    if (btn.dataset.tplEdit) { openTplEditor(t); return; }
    if (btn.dataset.tplCopy) {
      try {
        await req("templates", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: (t.name + " 副本").slice(0, 30), format: t.format, accent: t.accent,
            title_tpl: t.title_tpl, body_tpl: t.body_tpl, is_default: 0, kind_id: t.kind_id || "",
          }) });
        toast("已复制模板");
        await refresh();
      } catch (err) { toast(err.message); }
      return;
    }
    if (btn.dataset.tplDefault) {
      try {
        await req("templates", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            id: t.id, name: t.name, format: t.format, accent: t.accent,
            title_tpl: t.title_tpl, body_tpl: t.body_tpl, is_default: 1, kind_id: t.kind_id || "",
          }) });
        toast("已设为全局默认模板（未单独绑定模板、且类型无专属模板时使用）");
        await refresh();
      } catch (err) { toast(err.message); }
      return;
    }
    if (btn.dataset.tplDel) {
      armConfirm(btn, async () => {
        try {
          await req("templates?id=" + encodeURIComponent(t.id), { method: "DELETE" });
          toast("已删除模板");
          await refresh();
        } catch (err) { toast(err.message); }
      });
    }
  });
  const compareSel = document.getElementById("tpl-compare-item");
  if (compareSel) compareSel.addEventListener("change", renderTemplates);
}

// ---------- 模板编辑器弹窗 ----------

let tplFormat = "card";
let tplAccent = "blue";
let tplIsDefault = 0;
let tplLastFocusId = "tpl-body";
let tplPreviewTimer = null;
let tplPreviewSeq = 0;

function renderAccentDots() {
  const box = document.getElementById("tpl-accent-dots");
  box.innerHTML = Object.entries(TEMPLATE_ACCENTS).map(([name, color]) =>
    `<button type="button" class="accent-dot${name === tplAccent ? " active" : ""}" data-accent="${name}" style="background-color:${color}" title="${name}" aria-label="主题色 ${name}"></button>`
  ).join("");
}
function syncTplFormatUI() {
  document.querySelectorAll("#tpl-format button[data-format]").forEach(b => {
    const on = b.dataset.format === tplFormat;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", String(on));
  });
  document.getElementById("tpl-accent").hidden = tplFormat !== "card";
  document.querySelectorAll("#tpl-accent-dots .accent-dot").forEach(b => b.classList.toggle("active", b.dataset.accent === tplAccent));
  const fh = document.getElementById("tpl-format-hint");
  if (fh) {
    fh.textContent = tplFormat === "text"
      ? "文本格式：各渠道都按纯文字发送（标题 + 换行 + 正文），不做排版，最稳妥。"
      : "卡片格式：飞书彩色交互卡片 / 钉钉 Markdown / 邮件 HTML 卡片 / 通用 Webhook markdown，各渠道具体显示边界见下方说明。";
  }
}
function renderTplVars() {
  const vars = state.template_variables || [];
  document.getElementById("tpl-vars").innerHTML = vars.map(v =>
    `<button type="button" class="var-chip" data-var-key="${esc(v.key)}" title="${esc(v.label)}：${esc(v.desc)}（示例：${esc(v.sample)}）">{{${esc(v.key)}}}</button>`
  ).join("");
}
function renderTplKindOptions(selectedId = "") {
  const sel = document.getElementById("tpl-kind");
  if (!sel) return;
  sel.innerHTML = `<option value="">通用（不限定类型）</option>` + kindList()
    .map(k => `<option value="${esc(k.id)}">${esc(k.name)}</option>`).join("");
  sel.value = selectedId && [...sel.options].some(o => o.value === selectedId) ? selectedId : "";
}
function currentTplFormat() {
  return tplFormat;
}
async function runTplPreview() {
  if (document.getElementById("tpl-modal").hidden) return;
  const seq = ++tplPreviewSeq;
  const box = document.getElementById("tpl-preview");
  const noteEl = document.getElementById("tpl-preview-note");
  const payload = {
    title_tpl: document.getElementById("tpl-title").value,
    body_tpl: document.getElementById("tpl-body").value,
    format: currentTplFormat(),
    accent: tplAccent,
  };
  const itemId = document.getElementById("tpl-preview-item").value;
  const kindId = document.getElementById("tpl-kind").value || "";
  if (itemId) payload.item_id = itemId;
  else payload.kind_id = kindId;
  try {
    const r = await req("templates/preview", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    if (seq !== tplPreviewSeq || document.getElementById("tpl-modal").hidden) return;
    box.innerHTML = tplBubbleHtml(r.format || tplFormat, r.accent || tplAccent, r.title, r.body);
    if (noteEl) { noteEl.hidden = true; noteEl.textContent = ""; }
  } catch (err) {
    if (seq !== tplPreviewSeq || document.getElementById("tpl-modal").hidden) return;
    const item = itemId ? (state.items || []).find(it => String(it.id) === String(itemId)) : null;
    const ctx = item ? localCtxFromItem(item) : localPreviewCtx(kindId);
    const local = localRenderTpl(payload.title_tpl, payload.body_tpl, ctx);
    box.innerHTML = tplBubbleHtml(tplFormat, tplAccent, local.title, local.body);
    if (noteEl) {
      noteEl.textContent = `已用本地数据预览（服务端预览暂不可用：${err.message}）`;
      noteEl.hidden = false;
    }
  }
}
function scheduleTplPreview(delay = 250) {
  clearTimeout(tplPreviewTimer);
  tplPreviewTimer = setTimeout(runTplPreview, delay);
}
function openTplEditor(t) {
  clearTimeout(tplPreviewTimer);
  tplPreviewSeq++;
  tplFormat = t ? (t.format || "text") : "card";
  tplAccent = t ? (t.accent || "blue") : "blue";
  tplIsDefault = t ? (t.is_default ? 1 : 0) : 0;
  tplLastFocusId = "tpl-body";
  document.getElementById("tpl-id").value = t ? t.id : "";
  document.getElementById("tpl-form-title").textContent = t ? "编辑模板" : "新建模板";
  document.getElementById("tpl-name").value = t ? t.name : "";
  renderTplKindOptions(t?.kind_id || "");
  document.getElementById("tpl-title").value = t ? t.title_tpl : "{{title}}";
  document.getElementById("tpl-body").value = t ? t.body_tpl : DEFAULT_TPL_BODY;
  document.getElementById("tpl-msg").textContent = "";
  const noteEl = document.getElementById("tpl-preview-note");
  if (noteEl) { noteEl.hidden = true; noteEl.textContent = ""; }
  document.getElementById("tpl-preview-item").innerHTML = `<option value="">示例数据</option>` +
    (state.items || []).map(it => `<option value="${esc(it.id)}">${esc(kindName(it.kind))} · ${esc(it.title)}</option>`).join("");
  renderAccentDots();
  renderTplVars();
  renderTplGuide();
  syncTplFormatUI();
  document.getElementById("tpl-modal").hidden = false;
  runTplPreview();
}
function closeTplEditor() {
  clearTimeout(tplPreviewTimer);
  tplPreviewSeq++;
  lgCloseAllPickers();
  document.getElementById("tpl-modal").hidden = true;
}
function bindTplEditor() {
  document.getElementById("tpl-new").addEventListener("click", () => openTplEditor(null));
  document.getElementById("tpl-cancel").addEventListener("click", closeTplEditor);
  document.getElementById("tpl-format").addEventListener("click", e => {
    const b = e.target.closest("button[data-format]");
    if (!b) return;
    tplFormat = b.dataset.format;
    syncTplFormatUI();
    scheduleTplPreview();
  });
  document.getElementById("tpl-accent-dots").addEventListener("click", e => {
    const b = e.target.closest("[data-accent]");
    if (!b) return;
    tplAccent = b.dataset.accent;
    syncTplFormatUI();
    scheduleTplPreview();
  });
  for (const id of ["tpl-title", "tpl-body"]) {
    document.getElementById(id).addEventListener("focus", () => { tplLastFocusId = id; });
  }
  ["tpl-title", "tpl-body"].forEach(id => {
    document.getElementById(id).addEventListener("input", () => scheduleTplPreview());
  });
  document.getElementById("tpl-preview-item").addEventListener("change", () => scheduleTplPreview());
  document.getElementById("tpl-kind").addEventListener("change", () => {
    document.getElementById("tpl-preview-item").value = "";
    scheduleTplPreview(0);
  });
  const varsBox = document.getElementById("tpl-vars");
  varsBox.addEventListener("mousedown", e => {
    if (e.target.closest(".var-chip")) e.preventDefault();
  });
  varsBox.addEventListener("click", e => {
    const chip = e.target.closest(".var-chip");
    if (!chip) return;
    const target = document.getElementById(tplLastFocusId || "tpl-body") || document.getElementById("tpl-body");
    const token = "{{" + chip.dataset.varKey + "}}";
    const val = target.value;
    const start = Number.isInteger(target.selectionStart) ? target.selectionStart : val.length;
    const end = Number.isInteger(target.selectionEnd) ? target.selectionEnd : start;
    target.value = val.slice(0, start) + token + val.slice(end);
    if (!lgTouch()) target.focus();
    target.setSelectionRange(start + token.length, start + token.length);
    scheduleTplPreview();
  });
  document.getElementById("tpl-form").addEventListener("submit", async e => {
    e.preventDefault();
    const id = document.getElementById("tpl-id").value;
    const payload = {
      name: document.getElementById("tpl-name").value.trim(),
      format: tplFormat,
      accent: tplAccent,
      title_tpl: document.getElementById("tpl-title").value,
      body_tpl: document.getElementById("tpl-body").value,
      is_default: tplIsDefault,
      kind_id: document.getElementById("tpl-kind").value || "",
    };
    if (id) payload.id = id;
    try {
      await req("templates", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      closeTplEditor();
      toast("模板已保存");
      await refresh();
    } catch (err) { document.getElementById("tpl-msg").textContent = err.message; }
  });
}

// ---------- 每日推送 ----------

const DAILY_FALLBACK_QUOTES = [
  "愿你今天心里有光，手边有事做，抬头有风来。",
  "把普通的一天过好，就是不普通的本事。",
  "别忘了给自己留十分钟，喝杯热水，看看窗外。",
  "平凡的一天，也值得被好好收藏。",
];
const DAILY_WEATHER_FALLBACK_NOTE = "天气数据源尚未接入：已为你预留城市、时区与推送时间配置，等你规划好天气内容与来源后接入。";
let dailyFormDirty = false;
let dailyPreviewTimer = null;
let dailyPreviewSeq = 0;

function dailyQuotesList() {
  const out = [];
  for (const line of document.getElementById("daily-quotes").value.split(/\r?\n/)) {
    const t = line.trim().slice(0, 200);
    if (t && !out.includes(t)) out.push(t);
    if (out.length >= 50) break;
  }
  return out;
}
function renderDailyChannelOptions(selectedId) {
  const sel = document.getElementById("daily-channel");
  if (!sel) return;
  const prev = selectedId !== undefined ? selectedId : sel.value;
  const d = defaultChannelObj();
  const firstLabel = d
    ? `跟随全局默认渠道（${esc(d.name)}）`
    : "请选择推送渠道（或先到推送设置里设置全局默认渠道）";
  sel.innerHTML = `<option value="">${firstLabel}</option>` + (state.channels || []).map(c => {
    const typeLabel = c.type === "webhook" ? "通用 Webhook" : channelTypeLabel(c.type);
    return `<option value="${esc(c.id)}">${esc(c.name)}（${esc(typeLabel)}）${c.enabled ? "" : "（已停用）"}</option>`;
  }).join("");
  sel.value = prev && [...sel.options].some(o => o.value === prev) ? prev : "";
}
function fillDailyForm(cfg = {}) {
  document.getElementById("daily-enabled").checked = cfg.enabled === true || Number(cfg.enabled) === 1;
  document.getElementById("daily-time").value = cfg.time || "08:30";
  fillTzSelect(document.getElementById("daily-tz"), cfg.tz || "", "跟随 NAS 系统时区");
  renderDailyChannelOptions(cfg.channel_id || "");
  document.getElementById("daily-mode").value = "quote";
  document.getElementById("daily-quotes").value = Array.isArray(cfg.quotes) ? cfg.quotes.join("\n") : "";
  document.getElementById("daily-city").value = cfg.weather_city || "";
  document.getElementById("daily-format").value = cfg.format === "text" ? "text" : "card";
  document.getElementById("daily-accent").value = TEMPLATE_ACCENTS[cfg.accent] ? cfg.accent : "turquoise";
  dailyFormDirty = false;
  syncDailyBoxes();
}
function syncDailyBoxes() {
  const mode = document.getElementById("daily-mode").value;
  document.getElementById("daily-quote-box").hidden = mode !== "quote";
  document.getElementById("daily-weather-box").hidden = mode !== "weather";
  document.getElementById("daily-mode-badge").textContent = mode === "weather" ? "每日天气·预留" : "温馨小文案";
  const count = dailyQuotesList().length;
  const builtinCount = state.daily?.builtin_quote_count ?? DAILY_FALLBACK_QUOTES.length;
  document.getElementById("daily-quote-hint").textContent = count > 0
    ? `保存后将使用你的 ${count} 条自定义文案轮换`
    : `当前将使用内置 ${builtinCount} 条温馨文案，每天自动轮换；填写下方任意文案即可替换为你的文案池`;
}
function renderDaily() {
  const form = document.getElementById("daily-form");
  if (!form) return;
  const d = state.daily || {};
  const cfg = d.config || {};
  const pill = document.getElementById("daily-status-pill");
  pill.textContent = cfg.enabled ? "已开启 · 每天 " + (cfg.time || "08:30") : "未开启";
  pill.className = `pill ${cfg.enabled ? "ok" : "muted"}`;
  let nextText = String(d.next_run_text || "");
  if (!nextText) nextText = "未开启每日定时推送";
  else if (!nextText.startsWith("未开启") && !nextText.startsWith("下次预计")) nextText = "下次预计：" + nextText;
  document.getElementById("daily-next-run").innerHTML =
    esc(nextText) + (d.last_status ? `<br>上次结果：${esc(d.last_status)}` : "");
  document.getElementById("daily-weather-note").textContent = d.weather_note || DAILY_WEATHER_FALLBACK_NOTE;
  if (!dailyFormDirty && !form.contains(document.activeElement)) {
    fillDailyForm(cfg);
  } else {
    renderDailyChannelOptions();
    const tzSel = document.getElementById("daily-tz");
    if (!tzSel.options.length) fillTzSelect(tzSel, cfg.tz || "", "跟随 NAS 系统时区");
  }
  syncDailyBoxes();
  scheduleDailyPreview(150);
}
function dailyPayloadFromForm() {
  return {
    enabled: document.getElementById("daily-enabled").checked ? 1 : 0,
    time: document.getElementById("daily-time").value || "08:30",
    tz: document.getElementById("daily-tz").value || "",
    channel_id: document.getElementById("daily-channel").value || "",
    content_mode: document.getElementById("daily-mode").value || "quote",
    quotes: dailyQuotesList(),
    weather_city: document.getElementById("daily-city").value.trim(),
    format: document.getElementById("daily-format").value || "card",
    accent: document.getElementById("daily-accent").value || "turquoise",
  };
}
function localDailyNextText(payload) {
  const now = new Date();
  const [hh, mm] = payload.time.split(":").map(Number);
  const next = new Date(now.getFullYear(), now.getMonth(), now.getDate(), hh || 0, mm || 0, 0);
  if (next <= now) next.setDate(next.getDate() + 1);
  const md = `${String(next.getMonth() + 1).padStart(2, "0")}-${String(next.getDate()).padStart(2, "0")}`;
  return payload.enabled
    ? `下次预计：${md} ${payload.time}（${payload.tz ? "所选时区" : "跟随 NAS 时区"}）`
    : `未开启定时推送（开启后每天 ${payload.time} 发送；下次预计 ${md} ${payload.time}）`;
}
function renderLocalDailyPreview(payload, reason) {
  const now = new Date();
  const m = now.getMonth() + 1, day = now.getDate();
  const weekday = "星期" + "日一二三四五六"[now.getDay()];
  let title, body;
  if (payload.content_mode === "weather") {
    const city = payload.weather_city || "未填写城市";
    title = `每日天气 · ${city} · ${m}月${day}日`;
    body = `**${m}月${day}日 · ${weekday}**（城市：${city}）\n\n${DAILY_WEATHER_FALLBACK_NOTE}\n\n> 这封预览仅用于确认推送样式；天气数据源接入前不会自动发送天气内容。`;
  } else {
    const pool = payload.quotes.length ? payload.quotes : DAILY_FALLBACK_QUOTES;
    const quote = pool[(now.getDate() + m * 31) % pool.length];
    title = `小纸鹤 · 每日一句（${m}月${day}日）`;
    body = `**${m}月${day}日 · ${weekday}**\n\n> ${quote}\n\n—— 来自小纸鹤的每日问候`;
  }
  document.getElementById("daily-preview").innerHTML = tplBubbleHtml(payload.format, payload.accent, title, body);
  document.getElementById("daily-preview-next").textContent = `${localDailyNextText(payload)} · 本地预览（服务端预览暂不可用：${reason}）`;
}
async function updateDailyPreview() {
  const seq = ++dailyPreviewSeq;
  const payload = dailyPayloadFromForm();
  try {
    const r = await req("daily/preview", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    if (seq !== dailyPreviewSeq || !r.preview) return;
    document.getElementById("daily-preview").innerHTML =
      tplBubbleHtml(r.preview.format, r.preview.accent, r.preview.title, r.preview.body);
    document.getElementById("daily-preview-next").textContent = r.next_run_text || "";
  } catch (err) {
    if (seq !== dailyPreviewSeq) return;
    renderLocalDailyPreview(payload, err.message || "网络异常");
  }
}
function scheduleDailyPreview(delay = 300) {
  clearTimeout(dailyPreviewTimer);
  dailyPreviewTimer = setTimeout(updateDailyPreview, delay);
}
function bindDaily() {
  const form = document.getElementById("daily-form");
  if (!form || form.dataset.bound === "1") return;
  form.dataset.bound = "1";
  const onEdit = () => {
    dailyFormDirty = true;
    syncDailyBoxes();
    scheduleDailyPreview(300);
  };
  form.addEventListener("input", onEdit);
  form.addEventListener("change", onEdit);
  form.addEventListener("submit", async e => {
    e.preventDefault();
    const msg = document.getElementById("daily-msg");
    const btn = document.getElementById("daily-save");
    msg.textContent = "";
    btn.disabled = true;
    try {
      await req("daily", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(dailyPayloadFromForm()),
      });
      dailyFormDirty = false;
      toast("每日推送设置已保存");
      await refresh();
      fillDailyForm(state.daily?.config || {});
      scheduleDailyPreview(0);
    } catch (err) {
      msg.textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  });
  document.getElementById("daily-test").addEventListener("click", async () => {
    const btn = document.getElementById("daily-test");
    const msg = document.getElementById("daily-msg");
    msg.textContent = "";
    btn.disabled = true;
    try {
      const r = await req("daily/test", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(dailyPayloadFromForm()),
      });
      const detail = r.detail || r.error || "";
      if (r.ok) toast("测试已发送：" + detail);
      else {
        toast("测试未成功：" + detail);
        msg.textContent = detail;
      }
    } catch (err) {
      toast("测试未成功：" + err.message);
      msg.textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  });
}

// ---------- 未来寄语（代码沿用 capsule 命名） ----------

const CAP_LOCK_SVG = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="10" width="16" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/><path d="M12 14.5v2.5"/></svg>`;
const CAP_DEFAULT_SALUTATION = "致未来的你";

function renderCapsules() {
  const box = document.getElementById("capsule-list");
  if (!box) return;
  const rows = Array.isArray(state.capsules) ? state.capsules : [];
  if (!rows.length) {
    box.innerHTML = `<div class="empty">还没有未来寄语。写几句话，交给未来的自己。</div>`;
    return;
  }
  box.innerHTML = rows.map(c => {
    const isSent = c.status === "sent";
    const isFailed = c.status === "failed";
    const cls = isSent ? "is-sent" : (isFailed ? "is-failed" : "is-sealed");
    const pill = isSent
      ? `<span class="pill ok">已送达</span>`
      : (isFailed ? `<span class="pill fail">投递失败</span>` : `<span class="pill ok">已封存</span>`);
    const fallbackCd = isSent ? "已送达" : (isFailed ? "投递失败" : "等待投递");
    const err = String(c.last_error || "");
    const shortErr = err.length > 120 ? err.slice(0, 120) + "…" : err;
    return `<div class="capsule-card ${cls}">
      <div class="capsule-lock" aria-hidden="true">${CAP_LOCK_SVG}</div>
      <div class="capsule-main">
        <div class="capsule-head">
          <strong class="capsule-title">写于 ${esc(c.created_at || "")} 的一封信</strong>
          ${pill}
        </div>
        <div class="capsule-meta">
          <span>开启时间：${esc(c.deliver_at || "")}</span>
          <span>收件人：${esc(c.recipient_masked || "")}</span>
          <span>发件：${esc(c.smtp_from || "未配置发件邮箱")}</span>
          <span>封存于 ${esc(c.created_at || "")}</span>
          ${c.sent_at ? `<span>送达于 ${esc(c.sent_at)}</span>` : ""}
        </div>
        ${isFailed && err ? `<div class="capsule-error" title="${esc(err)}">${esc(shortErr)}</div>` : ""}
      </div>
      <div class="capsule-side">
        <div class="capsule-countdown">${esc(c.countdown || fallbackCd)}</div>
        <div class="capsule-actions">
          ${isFailed ? `<button type="button" class="secondary" data-cap-retry="${esc(c.id)}">重试投递</button>` : ""}
          <button type="button" class="link-btn danger" data-cap-del="${esc(c.id)}">${isSent ? "删除记录" : "销毁"}</button>
        </div>
      </div>
    </div>`;
  }).join("");
}

function nextYearCapsuleDate(now = new Date()) {
  const month = now.getMonth();
  const day = month === 1 && now.getDate() === 29 ? 28 : now.getDate();
  const pad = n => String(n).padStart(2, "0");
  return `${now.getFullYear() + 1}-${pad(month + 1)}-${pad(day)}`;
}
function syncCapsuleCount() {
  document.getElementById("cap-count").textContent = `${document.getElementById("cap-body").value.length} / 5000`;
}
function syncCapsuleSmtpWarn() {
  document.getElementById("cap-smtp-warn").hidden = !!(state.smtp && state.smtp.configured);
}
function openCapsuleModal() {
  document.getElementById("capsule-form").reset();
  document.getElementById("cap-salutation").value = CAP_DEFAULT_SALUTATION;
  document.getElementById("cap-date").value = nextYearCapsuleDate();
  document.getElementById("cap-time").value = "09:00";
  document.getElementById("cap-msg").textContent = "";
  syncCapsuleCount();
  syncCapsuleSmtpWarn();
  if (lgTouch()) lgBlurTextFocus();
  document.getElementById("capsule-modal").hidden = false;
  if (!lgTouch()) document.getElementById("cap-recipient").focus();
}
function closeCapsuleModal() { if (lgTouch()) lgBlurTextFocus(); 
  lgCloseAllPickers();
  document.getElementById("capsule-modal").hidden = true;
}
function bindCapsules() {
  document.getElementById("capsule-new").addEventListener("click", openCapsuleModal);
  document.getElementById("cap-cancel").addEventListener("click", closeCapsuleModal);
  document.getElementById("cap-body").addEventListener("input", syncCapsuleCount);
  document.getElementById("cap-go-smtp").addEventListener("click", () => {
    closeCapsuleModal();
    openSettings("channels");
    if (!(state.smtp && state.smtp.configured)) openSmtpForm();
    else setTimeout(() => document.getElementById("smtp-section").scrollIntoView({ behavior: "smooth", block: "start" }), 80);
  });

  document.getElementById("capsule-list").addEventListener("click", e => {
    const retryBtn = e.target.closest("[data-cap-retry]");
    if (retryBtn) {
      retryBtn.disabled = true;
      req("capsules/" + encodeURIComponent(retryBtn.dataset.capRetry) + "/retry", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
      }).then(() => {
        toast("已重新提交投递");
        return refresh();
      }).catch(err => {
        retryBtn.disabled = false;
        toast(err.message);
      });
      return;
    }
    const delBtn = e.target.closest("[data-cap-del]");
    if (!delBtn) return;
    armConfirm(delBtn, async () => {
      try {
        await req("capsules?id=" + encodeURIComponent(delBtn.dataset.capDel), { method: "DELETE" });
        toast("已销毁");
        await refresh();
      } catch (err) {
        toast(err.message);
        renderCapsules();
      }
    });
  });

  const modal = document.getElementById("capsule-modal");
  modal.addEventListener("keydown", e => {
    e.stopPropagation();
    if (e.key === "Escape") {
      e.preventDefault();
      closeCapsuleModal();
      return;
    }
    if (e.key === "Enter" && e.target.tagName !== "TEXTAREA") {
      e.preventDefault();
    }
  });

  document.getElementById("capsule-form").addEventListener("submit", async e => {
    e.preventDefault();
    const msg = document.getElementById("cap-msg");
    msg.textContent = "";
    if (!document.getElementById("cap-confirm").checked) {
      msg.textContent = "请先勾选确认：封存后不可修改、不可查看";
      return;
    }
    const date = document.getElementById("cap-date").value;
    const time = document.getElementById("cap-time").value || "09:00";
    const parts = String(date).split("-").map(Number);
    const tParts = String(time).split(":").map(Number);
    const deliverDate = parts.length === 3 && tParts.length >= 2
      ? new Date(parts[0], parts[1] - 1, parts[2], tParts[0], tParts[1], 0, 0) : new Date(NaN);
    const now = new Date();
    const minDate = new Date(now.getFullYear(), now.getMonth(), now.getDate(), now.getHours(), now.getMinutes() + 1, 0, 0);
    if (isNaN(deliverDate.getTime()) || deliverDate.getFullYear() !== parts[0] || deliverDate.getMonth() !== parts[1] - 1
        || deliverDate.getDate() !== parts[2] || deliverDate < minDate) {
      msg.textContent = "开启时间需晚于当前时间：请选择当前时间的下一个整分钟或更晚";
      return;
    }
    const payload = {
      recipient: document.getElementById("cap-recipient").value.trim(),
      salutation: document.getElementById("cap-salutation").value.trim() || CAP_DEFAULT_SALUTATION,
      deliver_at: `${date}T${time}`,
      subject: document.getElementById("cap-subject").value.trim(),
      body: document.getElementById("cap-body").value,
    };
    const submitBtn = e.currentTarget.querySelector('button[type="submit"]');
    if (submitBtn) submitBtn.disabled = true;
    try {
      await req("capsules", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      closeCapsuleModal();
      switchTab("capsules");
      toast(`已封存，约定 ${date} ${time} 送达`);
      await refresh();
    } catch (err) {
      msg.textContent = err.message;
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  });
}

// ---------- 日子（倒数日 / 正数日） ----------

let counterMode = "countdown";
const DOCK_COLLAPSED_KEY = "papercrane.dock.collapsed";

function orderedCounters() {
  const rows = Array.isArray(state.counters) ? state.counters.slice() : [];
  const prefOrder = state.prefs && Array.isArray(state.prefs.counter_order) ? state.prefs.counter_order : [];
  if (!prefOrder.length) return rows;
  const rank = new Map();
  prefOrder.forEach(id => {
    if (typeof id === "string" && !rank.has(id)) rank.set(id, rank.size);
  });
  const matched = rows.filter(c => rank.has(String(c.id)))
    .sort((a, b) => rank.get(String(a.id)) - rank.get(String(b.id)));
  if (!matched.length) return rows;
  const matchedIds = new Set(matched.map(c => String(c.id)));
  return matched.concat(rows.filter(c => !matchedIds.has(String(c.id))));
}

function updateCounterCapsulePreviewText() {
  const capEl = document.getElementById("dock-capsule-preview");
  if (!capEl) return;
  const rows = orderedCounters();
  const first = rows[0];
  capEl.textContent = first ? `${first.text} · ${first.title}` : "还没有日子";
  capEl.title = rows.length ? rows.slice(0, 6).map(r => `${r.title}（${r.text}）`).join("\n") : "还没有日子";
}

function renderCounters() {
  const box = document.getElementById("counter-cards");
  if (!box) return;
  const rows = orderedCounters();
  const cntEl = document.getElementById("dock-count");
  if (cntEl) cntEl.textContent = String(rows.length);
  updateCounterCapsulePreviewText();
  // 拖拽进行中（含长按准备期）绝不 innerHTML 重建，避免把 body 上的悬浮原卡与占位槽冲掉
  if (counterDragActive || counterDragState) return;
  if (!rows.length) {
    box.innerHTML = `<div class="counter-empty">还没有日子。记下期待的那天，或开始计数的第一天。</div>`;
    return;
  }
  box.innerHTML = rows.map(c => {
    const color = /^#[0-9a-fA-F]{6}$/.test(c.color || "") ? c.color : "#60a5fa";
    const textHtml = esc(c.text || "").replace(/(\d+)/, "<b>$1</b>");
    return `<button type="button" class="counter-card" data-counter-edit="${esc(c.id)}" style="--counter-color:${color};--counter-soft:${hexAlpha(color, "22")}" title="长按拖动排序 · 单击编辑：${esc(c.title)}">
      <span class="counter-pill">${esc(c.mode_label || COUNTER_MODES[c.mode] || "倒数日")}</span>
      <span class="counter-title">${esc(c.title)}</span>
      <span class="counter-text">${textHtml}</span>
      <span class="counter-meta">${esc(c.date)}${c.weekday ? " · 周" + esc(c.weekday) : ""}</span>
    </button>`;
  }).join("");
}
function resetCounterDelButton() {
  const del = document.getElementById("counter-del");
  if (!del) return;
  clearTimeout(del._armTimer);
  del.dataset.armed = "";
  del.textContent = "删除";
  del.classList.remove("confirming");
}
function openCounterForm(counter) {
  document.getElementById("counter-form").reset();
  counterMode = counter?.mode === "countup" ? "countup" : "countdown";
  document.getElementById("counter-form-title").textContent = counter ? "编辑日子" : "新建日子";
  document.getElementById("counter-id").value = counter?.id || "";
  document.getElementById("counter-title").value = counter?.title || "";
  document.getElementById("counter-date").value = counter?.date || state.today || localTodayKey();
  document.getElementById("counter-color").value = /^#[0-9a-fA-F]{6}$/.test(counter?.color || "") ? counter.color : "#60a5fa";
  document.getElementById("counter-msg").textContent = "";
  resetCounterDelButton();
  document.getElementById("counter-del").hidden = !counter;
  syncCounterMode();
  if (lgTouch()) lgBlurTextFocus();
  document.getElementById("counter-modal").hidden = false;
  if (!counter) {
    if (!lgTouch()) setTimeout(() => document.getElementById("counter-title").focus(), 40);
  } else if (document.activeElement && /^(INPUT|TEXTAREA)$/.test(document.activeElement.tagName)) {
    document.activeElement.blur();
  }
}
function closeCounterForm() { if (lgTouch()) lgBlurTextFocus(); 
  lgCloseAllPickers();
  document.getElementById("counter-modal").hidden = true;
  document.getElementById("counter-msg").textContent = "";
  resetCounterDelButton();
}
function setCounterMode(mode) {
  counterMode = mode === "countup" ? "countup" : "countdown";
  syncCounterMode();
}
function syncCounterMode() {
  document.querySelectorAll("#counter-mode button[data-counter-mode]").forEach(b => {
    const on = b.dataset.counterMode === counterMode;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", String(on));
  });
  document.getElementById("counter-date-label").textContent = counterMode === "countup" ? "起始日期" : "目标日期";
  updateCounterPreview();
}
function updateCounterPreview() {
  const el = document.getElementById("counter-preview");
  if (!el) return;
  const day = utcDayNumber(document.getElementById("counter-date").value);
  const today = todayDayNumber();
  if (day === null || today === null) { el.textContent = ""; return; }
  const diff = day - today;
  let text;
  if (counterMode === "countup") {
    text = diff < 0 ? `已经 ${-diff} 天` : (diff === 0 ? "从今天开始" : `还有 ${diff} 天开始`);
  } else {
    text = diff > 0 ? `还有 ${diff} 天` : (diff === 0 ? "就是今天" : `已过 ${-diff} 天`);
  }
  el.textContent = "预览：" + text;
}
function applyDockVisualVars(prefs = {}) {
  const dock = document.getElementById("cal-dock");
  if (!dock) return;
  const rawCol = Number(prefs.dock_collapsed_opacity ?? 0.10);
  const col = isFinite(rawCol) ? Math.min(0.95, Math.max(0, rawCol)) : 0.10;
  const exp = Number(prefs.dock_expanded_opacity ?? 0.88);
  dock.style.setProperty("--dock-a-col", String(col));
  dock.style.setProperty("--dock-col-blur", (col * 110).toFixed(2) + "px");
  dock.classList.toggle("dock-col-clear", col <= 0.0001);
  dock.style.setProperty("--dock-a-exp", String(isFinite(exp) ? exp : 0.88));
}

const DOCK_WIDE_MQ = window.matchMedia("(min-width: 1440px)");
let dockManualTouched = false;

// 宽屏（≥1440px）时日子卡是日历页的第三栏：纵向跟随当天详情卡（#cal-side）的上下缘，
// 展开时三张卡片同顶同底；收起时胶囊底部与卡片底缘齐平。窄屏仍由 CSS 固定在右下角。
let dockSyncRaf = 0;
let dockSyncKey = "";
function syncWideDockPosition() {
  const dock = document.getElementById("cal-dock");
  if (!dock) return;
  const wideCal = DOCK_WIDE_MQ.matches && document.body.classList.contains("tab-calendar-on");
  const side = document.getElementById("cal-side");
  if (!wideCal || !side) {
    if (dockSyncKey === "narrow") return;
    dockSyncKey = "narrow";
    dock.style.removeProperty("top");
    dock.style.removeProperty("bottom");
    dock.style.removeProperty("left");
    dock.style.removeProperty("right");
    return;
  }
  const r = side.getBoundingClientRect();
  if (!r.height) return;
  // 宽屏下展开卡与收起胶囊共用同一落点：第三栏左下角，贴详情卡右缘 12px、底缘与卡片底齐平；
  // 展开时按内容高度向上生长。允许负值以在页面滚动时继续跟随卡片（同页滚动）。
  const bottom = Math.round(window.innerHeight - r.bottom);
  const left = Math.round(r.right + 12);
  const key = left + "," + bottom;
  // 数值没变就不回写内联样式（滚动/重复调度时不触发多余样式失效）
  if (key === dockSyncKey) return;
  dockSyncKey = key;
  dock.style.top = "auto";
  dock.style.bottom = bottom + "px";
  dock.style.left = left + "px";
  dock.style.right = "auto";
}
let dockSyncTimer = 0;
function scheduleDockSync() {
  // 立即对齐一次；再在卡片入场动效（panelIn / stageIn 约 0.3s）结束后补一次，避免取到动画中的中间 rect
  if (!dockSyncRaf) dockSyncRaf = requestAnimationFrame(() => { dockSyncRaf = 0; syncWideDockPosition(); });
  clearTimeout(dockSyncTimer);
  dockSyncTimer = setTimeout(syncWideDockPosition, 420);
}

function setDockCollapsed(value, remember = true) {
  const dock = document.getElementById("cal-dock");
  const toggle = document.getElementById("dock-toggle");
  if (!dock || !toggle) return;
  // 落点只取决于详情卡：先对齐再切类，避免切类弄脏布局后立即读 rect 触发同步重排
  syncWideDockPosition();
  dock.classList.toggle("collapsed", value);
  // 图标为 chevron 箭头，旋转完全交给 CSS transform 平滑过渡（不与文字切换叠加）
  toggle.setAttribute("aria-expanded", String(!value));
  toggle.title = value ? "展开日子卡片" : "收起为日子胶囊";
  if (remember) {
    try { localStorage.setItem(DOCK_COLLAPSED_KEY, value ? "1" : "0"); } catch (_) {}
  }
}

function desiredDockCollapsedByPref() {
  const mode = (state.prefs && state.prefs.dock_default) || "auto";
  if (mode === "collapsed") return true;
  if (mode === "expanded") return false;
  if (mode === "last") {
    try { return localStorage.getItem(DOCK_COLLAPSED_KEY) !== "0"; } catch (_) { return true; }
  }
  // auto：宽屏完全展开时默认在最右侧展开，窄屏/手机默认胶囊悬浮右下角
  return !DOCK_WIDE_MQ.matches;
}

function applyDockDefaultFromPrefs() {
  dockManualTouched = false;
  setDockCollapsed(desiredDockCollapsedByPref(), state.prefs && state.prefs.dock_default === "last");
}

if (DOCK_WIDE_MQ.addEventListener) {
  DOCK_WIDE_MQ.addEventListener("change", () => {
    const mode = (state.prefs && state.prefs.dock_default) || "auto";
    if (mode === "auto") {
      setDockCollapsed(!DOCK_WIDE_MQ.matches, false);
    }
    scheduleDockSync();
  });
}

window.addEventListener("resize", scheduleDockSync);
window.addEventListener("scroll", scheduleDockSync, { passive: true });
window.addEventListener("load", scheduleDockSync);
// 日历面板/主卡入场动效结束（panelIn / stageIn 含位移缩放）后再校准一次，避免停在动效中间态
document.addEventListener("animationend", e => {
  if (e.animationName === "stageIn" || e.animationName === "panelIn") scheduleDockSync();
}, true);

function initCounterDock() {
  const dock = document.getElementById("cal-dock");
  const toggle = document.getElementById("dock-toggle");
  if (!dock || !toggle) return;
  applyDockVisualVars(state.prefs || {});
  applyDockDefaultFromPrefs();
  toggle.addEventListener("click", e => {
    e.stopPropagation();
    dockManualTouched = true;
    setDockCollapsed(!dock.classList.contains("collapsed"), true);
  });
  const titleBtn = document.getElementById("dock-title-btn");
  if (titleBtn) titleBtn.addEventListener("click", e => {
    e.stopPropagation();
    dockManualTouched = true;
    setDockCollapsed(!dock.classList.contains("collapsed"), true);
  });
  // 收起态点击胶囊本身（徽标、预览文字或空白处）即可展开；展开态点击空白不收起
  dock.addEventListener("click", e => {
    if (!dock.classList.contains("collapsed")) return;
    if (e.target && e.target.closest && e.target.closest("#counter-new, #dock-toggle, .counter-card")) return;
    dockManualTouched = true;
    setDockCollapsed(false, true);
  });
  document.getElementById("counter-new").addEventListener("click", e => {
    e.stopPropagation();
    openCounterForm(null);
  });
}
let suppressCounterClickUntil = 0;
let counterDragState = null;
let counterDragActive = false;
const COUNTER_PRESS_MOVE_TOLERANCE = 8;   // 长按触发前位移超过 8px 视为滑屏，取消本次长按
const COUNTER_PRESS_MS_MOUSE = 220;       // 鼠标长按阈值（ms）
const COUNTER_PRESS_MS_TOUCH = 240;       // 触屏/笔长按阈值（ms）
const COUNTER_FLIP_DURATION = 390;        // 兄弟卡 Q 弹避让时长（ms）
const COUNTER_FLIP_EASING = "cubic-bezier(0.22, 1.38, 0.36, 1)"; // 温和过冲后回弹
const COUNTER_LAND_DURATION = 340;        // 落定位移动画时长（ms）
// 拖拽期间临时加在卡片上的行内属性；收尾逐个 removeProperty，保留 --counter-color / --counter-soft
const COUNTER_FLOAT_INLINE_PROPS = [
  "position", "left", "top", "width", "height", "margin", "z-index",
  "pointer-events", "transform", "transition", "will-change",
];

function counterReducedMotion() {
  try { return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches); }
  catch (_) { return false; }
}

// 兄弟卡 FLIP：先取视觉 First（含旧动画剩余位移）→ 移动 DOM → 只取消自己的 _flipAnim 读 Last → Invert/Play
function flipCounterSiblings(box, mutateDom) {
  const reduced = counterReducedMotion();
  const cards = [...box.querySelectorAll(".counter-card")];
  const firstRects = new Map();
  if (!reduced) cards.forEach(el => firstRects.set(el, el.getBoundingClientRect()));
  mutateDom();
  if (reduced) return;
  for (const el of cards) {
    if (el._flipAnim) {
      try { el._flipAnim.cancel(); } catch (_) {}
      el._flipAnim = null;
    }
    const last = el.getBoundingClientRect();
    const first = firstRects.get(el);
    const dx = first.left - last.left;
    const dy = first.top - last.top;
    if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) continue;
    const anim = el.animate(
      [{ transform: `translate(${dx.toFixed(2)}px, ${dy.toFixed(2)}px)` }, { transform: "translate(0px, 0px)" }],
      { duration: COUNTER_FLIP_DURATION, easing: COUNTER_FLIP_EASING }
    );
    el._flipAnim = anim;
    const clearRef = () => { if (el._flipAnim === anim) el._flipAnim = null; };
    anim.addEventListener("finish", clearRef);
    anim.addEventListener("cancel", clearRef);
  }
}

// 用 offsetTop 布局坐标（不用视觉 rect，避免 FLIP 中位移反馈振荡）
function counterLayoutTopClientY(box, el) {
  const br = box.getBoundingClientRect();
  return br.top + box.clientTop - box.scrollTop + el.offsetTop;
}

function counterLayoutLeftClientX(box, el) {
  const br = box.getBoundingClientRect();
  return br.left + box.clientLeft - box.scrollLeft + el.offsetLeft;
}

// 纯函数：把悬浮卡左/上边缘（clientX/clientY 为指针位置）钳制在 #counter-cards 可视矩形内
function computeClampedCounterFloat(st, clientX, clientY) {
  const boxRect = st.box.getBoundingClientRect();
  const pad = 4;
  let minLeft = boxRect.left + pad;
  let maxLeft = boxRect.right - st.width - pad;
  if (maxLeft < minLeft) {
    minLeft = maxLeft = boxRect.left + (boxRect.width - st.width) / 2;
  }
  let minTop = boxRect.top + pad;
  let maxTop = boxRect.bottom - st.height - pad;
  if (maxTop < minTop) {
    minTop = maxTop = boxRect.top + (boxRect.height - st.height) / 2;
  }
  const clampedLeft = Math.min(Math.max(clientX - st.grabDX, minLeft), maxLeft);
  const clampedTop = Math.min(Math.max(clientY - st.grabDY, minTop), maxTop);
  return {
    x: clampedLeft - st.baseLeft,
    y: clampedTop - st.baseTop,
    left: clampedLeft,
    top: clampedTop,
    boxRect,
  };
}

function writeCounterFloatTransform(st) {
  if (st.dropping || st.cancelling) return;
  let tx = st.curX, ty = st.curY;
  // scale/rotate 围绕中心放大时视觉外接框会略大于未缩放尺寸，贴边时微调平移保证视觉矩形不越出列表
  if (st.floating && st.box) {
    const rad = (st.curRot || 0) * Math.PI / 180;
    const s = st.curScale || 1;
    const extX = (st.width * s * Math.abs(Math.cos(rad)) + st.height * s * Math.abs(Math.sin(rad))) / 2;
    const extY = (st.width * s * Math.abs(Math.sin(rad)) + st.height * s * Math.abs(Math.cos(rad))) / 2;
    const br = st.box.getBoundingClientRect();
    const visPad = 1;
    let minCx = br.left + extX + visPad, maxCx = br.right - extX - visPad;
    let minCy = br.top + extY + visPad, maxCy = br.bottom - extY - visPad;
    if (maxCx < minCx) minCx = maxCx = br.left + br.width / 2;
    if (maxCy < minCy) minCy = maxCy = br.top + br.height / 2;
    const cx = st.baseLeft + st.curX + st.width / 2;
    const cy = st.baseTop + st.curY + st.height / 2;
    tx += Math.min(Math.max(cx, minCx), maxCx) - cx;
    ty += Math.min(Math.max(cy, minCy), maxCy) - cy;
  }
  const s = `translate3d(${tx.toFixed(2)}px, ${ty.toFixed(2)}px, 0) scale(${st.curScale.toFixed(4)}) rotate(${st.curRot.toFixed(3)}deg)`;
  if (s !== st.lastTransformStr) {
    st.card.style.transform = s;
    st.lastTransformStr = s;
  }
}

function updateCounterSlotPosition(st) {
  const { box, slot } = st;
  if (!box || !slot || slot.parentElement !== box) return;
  const others = [...box.querySelectorAll(".counter-card[data-counter-edit]")];
  if (!others.length) {
    if (slot !== box.lastElementChild) flipCounterSiblings(box, () => box.appendChild(slot));
    st.lastTargetKey = "empty";
    return;
  }
  // 贴紧滚动容器上/下边缘（钳制极限 2px 内）时明确落到最前/最后，消除滞回区间与 2 列网格在首末位置形成的落点死角/振荡
  const boxRect = box.getBoundingClientRect();
  const floatTop = st.baseTop + st.curY;
  const floatBottom = floatTop + st.height;
  if (floatTop <= boxRect.top + 6) {
    st.lastTargetKey = "edge:first";
    if (slot.previousElementSibling !== null) flipCounterSiblings(box, () => box.insertBefore(slot, others[0]));
    return;
  }
  if (floatBottom >= boxRect.bottom - 6) {
    st.lastTargetKey = "edge:last";
    if (slot.nextElementSibling !== null) flipCounterSiblings(box, () => box.appendChild(slot));
    return;
  }

  // 悬浮卡视觉中心（clientX/clientY 坐标系）
  const floatCX = st.baseLeft + st.curX + st.width / 2;
  const floatCY = st.baseTop + st.curY + st.height / 2;
  let cols = 1;
  try { cols = Math.max(1, getComputedStyle(box).gridTemplateColumns.split(/\s+/).filter(Boolean).length); } catch (_) {}

  // 找最近的目标兄弟卡：1 列按纵向中心距离；2 列网格用二维欧氏距离
  let best = others[0];
  let bestScore = Infinity;
  for (const el of others) {
    const w = el.offsetWidth || 1;
    const h = el.offsetHeight || 1;
    const cx = counterLayoutLeftClientX(box, el) + w / 2;
    const cy = counterLayoutTopClientY(box, el) + h / 2;
    const score = cols > 1
      ? Math.hypot(floatCX - cx, floatCY - cy)
      : Math.abs(floatCY - cy);
    if (score < bestScore) { bestScore = score; best = el; }
  }
  const target = best;
  const targetTop = counterLayoutTopClientY(box, target);
  const targetH = target.offsetHeight || st.height || 1;
  const localY = (floatCY - targetTop) / targetH;

  // 滞回防抖：当前已在目标前，需 localY>0.58 才改到后；已在目标后，需 localY<0.42 才改到前；否则 0.5 分界
  let curPos = null;
  if (slot.nextElementSibling === target) curPos = "before";
  else if (slot.previousElementSibling === target) curPos = "after";
  let before;
  if (curPos === "before") before = localY <= 0.58;
  else if (curPos === "after") before = localY < 0.42;
  else before = localY <= 0.5;

  const ti = others.indexOf(target);
  const desiredCountBefore = before ? ti : ti + 1;
  let actualCountBefore = 0;
  for (const el of others) {
    if (el.compareDocumentPosition(slot) & Node.DOCUMENT_POSITION_FOLLOWING) actualCountBefore++;
  }
  if (desiredCountBefore !== actualCountBefore) {
    const refNode = before ? target : (others[ti + 1] || null);
    const key = `${target.dataset.counterEdit}:${before ? "b" : "a"}`;
    st.lastTargetKey = key;
    flipCounterSiblings(box, () => box.insertBefore(slot, refNode));
  }
}

function counterDragFrame(st) {
  if (counterDragState !== st || !st.floating || st.dropping || st.cancelling) return;
  const now = performance.now();
  // 前 160ms 从 scale 1 平滑起飞到 1.045、rotate 0 到 1.2deg；位移本身零延迟跟手
  const lp = Math.min(1, (now - st.floatStartAt) / 160);
  const ease = 1 - Math.pow(1 - lp, 3);
  st.curScale = 1 + 0.045 * ease;
  st.curRot = 1.2 * ease;
  const pos = computeClampedCounterFloat(st, st.lastX, st.lastY);
  st.curX = pos.x;
  st.curY = pos.y;
  writeCounterFloatTransform(st);

  // 靠近滚动容器上下边缘 44px 内按比例自动滚动（每帧约 1~8px），用钳制后的卡片上下边缘判断
  const br = pos.boxRect;
  const edge = 44;
  const cardTop = pos.top;
  const cardBottom = pos.top + st.height;
  if (cardTop < br.top + edge) {
    const ratio = Math.min(1, Math.max(0, (br.top + edge - cardTop) / edge));
    st.box.scrollTop = Math.max(0, st.box.scrollTop - (1 + 7 * ratio));
  } else if (cardBottom > br.bottom - edge) {
    const ratio = Math.min(1, Math.max(0, (cardBottom - (br.bottom - edge)) / edge));
    st.box.scrollTop += (1 + 7 * ratio);
  }
  updateCounterSlotPosition(st);
  st.rafId = requestAnimationFrame(() => counterDragFrame(st));
}

function clearCounterFloatingStyles(card) {
  COUNTER_FLOAT_INLINE_PROPS.forEach(p => card.style.removeProperty(p));
}

function removeCounterGestureListeners(st) {
  if (!st || st.listenersRemoved) return;
  st.listenersRemoved = true;
  window.removeEventListener("pointermove", st.onWinMove);
  window.removeEventListener("pointerup", st.onWinUp);
  window.removeEventListener("pointercancel", st.onWinCancel);
  window.removeEventListener("blur", st.onWinBlur);
  window.removeEventListener("keydown", st.onKeyDown, true);
  document.removeEventListener("touchmove", st.onTouchMove, { passive: false });
  document.removeEventListener("contextmenu", st.onContextMenu, true);
}

function cleanupCounterDragChrome(st) {
  const { box, card, slot } = st;
  card.classList.remove("counter-floating", "is-landing", "is-pressing");
  clearCounterFloatingStyles(card);
  if (box) box.classList.remove("is-counter-floating");
  if (document.body) document.body.classList.remove("counter-drag-active");
  if (slot) slot.remove();
  counterDragState = null;
  counterDragActive = false;
}

function landCounterCard(st, cancelled) {
  if (!st || st.dropping) return;
  st.dropping = true;
  if (cancelled) st.cancelling = true;
  clearTimeout(st.pressTimer);
  if (st.rafId) cancelAnimationFrame(st.rafId);
  st.rafId = 0;

  const { box, card, slot } = st;
  // 取消时先把占位槽移回原位置（兄弟卡 FLIP 让回原位），再把悬浮卡飞回槽位
  if (cancelled && slot && slot.parentElement === box) {
    flipCounterSiblings(box, () => {
      if (st.homeNextSibling && st.homeNextSibling.parentElement === box && st.homeNextSibling !== slot) {
        box.insertBefore(slot, st.homeNextSibling);
      } else {
        box.appendChild(slot);
      }
    });
  }

  const targetRect = slot ? slot.getBoundingClientRect() : card.getBoundingClientRect();
  const tx = targetRect.left - st.baseLeft;
  const ty = targetRect.top - st.baseTop;
  card.classList.remove("is-pressing");
  card.classList.add("is-landing");
  card.style.transition = counterReducedMotion() ? "none" : `transform ${COUNTER_LAND_DURATION}ms cubic-bezier(0.2, 1.28, 0.32, 1), box-shadow .28s ease, border-color .28s ease`;
  // 强制 reflow，确保从当前起飞/跟手姿态平滑过渡
  void card.offsetWidth;
  card.style.transform = `translate3d(${tx.toFixed(2)}px, ${ty.toFixed(2)}px, 0) scale(1) rotate(0deg)`;

  let finished = false;
  const finishOnce = () => {
    if (finished || counterDragState !== st) return;
    finished = true;
    try {
      card.removeEventListener("transitionend", onTransEnd);
      // 把原卡片节点插回占位槽位置并移除占位槽；绝不丢失原节点
      if (slot && slot.parentElement === box) box.insertBefore(card, slot);
      else if (card.parentElement !== box) box.appendChild(card);
      if (slot) slot.remove();
      cleanupCounterDragChrome(st);

      // 取消归位时兜底校准 DOM 顺序与拖拽前完全一致（复用节点移动，不 innerHTML）
      if (cancelled) {
        const byId = new Map([...box.querySelectorAll(".counter-card[data-counter-edit]")].map(el => [el.dataset.counterEdit, el]));
        const expected = st.origIds.map(id => byId.get(id)).filter(Boolean);
        const curNow = [...box.querySelectorAll(".counter-card[data-counter-edit]")];
        if (expected.length === curNow.length && expected.some((el, i) => el !== curNow[i])) {
          expected.forEach(el => box.appendChild(el));
        }
      }

      // 短促落位确认脉冲（装饰动画，reduced-motion 下关闭）
      if (!counterReducedMotion() && typeof card.animate === "function") {
        card.animate([{ transform: "scale(1.03)" }, { transform: "scale(1)" }], { duration: 200, easing: "ease-out" });
      }
      // 拦截拖拽产生的残余 click，绝不误弹编辑窗
      suppressCounterClickUntil = performance.now() + 450;

      if (!cancelled) {
        const nextIds = [...box.querySelectorAll(".counter-card[data-counter-edit]")].map(el => el.dataset.counterEdit);
        if (nextIds.join("\u0000") !== st.origIds.join("\u0000")) {
          persistCounterOrder(nextIds, { skipRender: true });
        }
      } else {
        updateCounterCapsulePreviewText();
      }
    } catch (err) {
      // 异常兜底：无论如何把卡片找回 box、清掉行内定位，绝不留在 body 上
      try {
        if (card.parentElement !== box) box.appendChild(card);
        cleanupCounterDragChrome(st);
      } catch (_) {}
    } finally {
      removeCounterGestureListeners(st);
    }
  };
  const onTransEnd = e => {
    if (e.propertyName === "transform") finishOnce();
  };
  card.addEventListener("transitionend", onTransEnd);
  setTimeout(finishOnce, counterReducedMotion() ? 30 : 380);
}

function startCounterFloating(st) {
  if (counterDragState !== st || !st.pressing || !st.card.isConnected || st.card.parentElement !== st.box) return;
  const { box, card } = st;
  const r = card.getBoundingClientRect();
  const grabDX = st.lastX - r.left;
  const grabDY = st.lastY - r.top;
  st.grabDX = grabDX;
  st.grabDY = grabDY;
  st.baseLeft = r.left;
  st.baseTop = r.top;
  st.width = r.width;
  st.height = r.height;
  const pos = computeClampedCounterFloat(st, st.lastX, st.lastY);
  st.curX = pos.x;
  st.curY = pos.y;
  st.curScale = 1;
  st.curRot = 0;

  const slot = document.createElement("div");
  slot.className = "counter-drop-slot";
  slot.textContent = "拖到目标位置 · 松开放下";
  slot.style.height = `${r.height}px`;
  slot.style.minHeight = `${r.height}px`;
  box.insertBefore(slot, card);
  st.slot = slot;

  card.classList.remove("is-pressing");
  card.classList.add("counter-floating");
  card.style.position = "fixed";
  card.style.left = `${r.left}px`;
  card.style.top = `${r.top}px`;
  card.style.width = `${r.width}px`;
  card.style.height = `${r.height}px`;
  card.style.margin = "0";
  card.style.zIndex = "1000";
  card.style.pointerEvents = "none";
  card.style.willChange = "transform";
  card.style.transition = "box-shadow .22s ease, border-color .22s ease, background-color .22s ease";
  // 挂 body 而非 #cal-dock：避开 backdrop-filter/transform 形成 fixed 包含块并裁剪
  document.body.appendChild(card);
  box.classList.add("is-counter-floating");
  document.body.classList.add("counter-drag-active");

  st.pressing = false;
  st.floating = true;
  counterDragActive = true;
  st.floatStartAt = performance.now();
  writeCounterFloatTransform(st);
  updateCounterSlotPosition(st);
  try { if (navigator.vibrate) navigator.vibrate(8); } catch (_) {}
  st.rafId = requestAnimationFrame(() => counterDragFrame(st));
}

function cancelPressGestureKeepListeners(st) {
  // 提前移动/按下 Esc 取消长按：只取消按压，保留 pointerup/cancel 监听直到手势物理结束，确保残余 click 一定被拦截
  if (!st) return;
  clearTimeout(st.pressTimer);
  st.pressTimer = null;
  st.pressing = false;
  st.suppressClickOnUp = true;
  suppressCounterClickUntil = performance.now() + 400;
  if (st.card) st.card.classList.remove("is-pressing");
}

function abortCounterPress(st, suppressClick) {
  if (!st) return;
  clearTimeout(st.pressTimer);
  st.pressing = false;
  if (st.card) st.card.classList.remove("is-pressing");
  if (suppressClick || st.suppressClickOnUp) suppressCounterClickUntil = performance.now() + 400;
  if (counterDragState === st) {
    removeCounterGestureListeners(st);
    counterDragState = null;
    counterDragActive = false;
  }
}

function bindCounterDrag(box) {
  if (!box || box.dataset.dragBound === "1") return;
  box.dataset.dragBound = "1";

  box.addEventListener("pointerdown", e => {
    if (counterDragState) return;
    const isMouse = e.pointerType === "mouse";
    if (isMouse ? e.button !== 0 : e.isPrimary === false) return;
    const dock = document.getElementById("cal-dock");
    if (dock && dock.classList.contains("collapsed")) return;
    const card = e.target.closest(".counter-card[data-counter-edit]");
    if (!card || card.parentElement !== box) return;

    const st = {
      pointerId: e.pointerId, card, box, id: card.dataset.counterEdit,
      startX: e.clientX, startY: e.clientY, lastX: e.clientX, lastY: e.clientY,
      pointerType: e.pointerType || "mouse",
      homeNextSibling: card.nextElementSibling,
      origIds: [...box.querySelectorAll(".counter-card[data-counter-edit]")].map(el => el.dataset.counterEdit),
      pressing: true, floating: false, dropping: false, cancelling: false,
      pressTimer: null, rafId: 0, slot: null, suppressClickOnUp: false,
    };
    counterDragState = st;
    card.classList.add("is-pressing");

    st.onWinMove = ev => {
      if (counterDragState !== st || ev.pointerId !== st.pointerId) return;
      st.lastX = ev.clientX;
      st.lastY = ev.clientY;
      if (st.pressing && Math.hypot(ev.clientX - st.startX, ev.clientY - st.startY) > COUNTER_PRESS_MOVE_TOLERANCE) {
        // 提前移动超过 8px：用户想滚动列表，取消长按并等松手收尾
        cancelPressGestureKeepListeners(st);
      }
    };
    st.onWinUp = ev => {
      if (counterDragState !== st || ev.pointerId !== st.pointerId) return;
      st.lastX = ev.clientX;
      st.lastY = ev.clientY;
      if (st.suppressClickOnUp) suppressCounterClickUntil = performance.now() + 400; // 滑动/滚动取消后松手绝不弹编辑
      if (st.floating && !st.dropping) landCounterCard(st, false);
      else abortCounterPress(st, false); // 普通短按不拦截 click，交给 click 委托打开编辑；已取消手势会拦截
    };
    st.onWinCancel = ev => {
      if (counterDragState !== st || ev.pointerId !== st.pointerId) return;
      if (st.floating && !st.dropping) landCounterCard(st, true);
      else abortCounterPress(st, st.suppressClickOnUp);
    };
    st.onWinBlur = () => {
      if (counterDragState !== st) return;
      if (st.floating && !st.dropping) landCounterCard(st, true);
      else abortCounterPress(st, st.suppressClickOnUp);
    };
    st.onKeyDown = ev => {
      if (ev.key !== "Escape" || counterDragState !== st) return;
      ev.preventDefault();
      ev.stopPropagation();
      if (st.floating && !st.dropping) landCounterCard(st, true);
      else if (st.pressing) cancelPressGestureKeepListeners(st);
    };
    st.onTouchMove = ev => {
      if (counterDragState === st && st.floating) ev.preventDefault();
    };
    st.onContextMenu = ev => {
      if (counterDragState === st) ev.preventDefault();
    };

    window.addEventListener("pointermove", st.onWinMove);
    window.addEventListener("pointerup", st.onWinUp);
    window.addEventListener("pointercancel", st.onWinCancel);
    window.addEventListener("blur", st.onWinBlur);
    window.addEventListener("keydown", st.onKeyDown, true);
    document.addEventListener("touchmove", st.onTouchMove, { passive: false });
    document.addEventListener("contextmenu", st.onContextMenu, true);

    st.pressTimer = setTimeout(() => startCounterFloating(st),
      st.pointerType === "mouse" ? COUNTER_PRESS_MS_MOUSE : COUNTER_PRESS_MS_TOUCH);
  });
}

async function persistCounterOrder(nextIds, opts = {}) {
  const skipRender = !!(opts && opts.skipRender);
  const prevOrder = state.prefs && Array.isArray(state.prefs.counter_order) ? state.prefs.counter_order.slice() : [];
  state.prefs = Object.assign({}, state.prefs || {}, { counter_order: nextIds.slice() });
  if (skipRender) updateCounterCapsulePreviewText();
  else renderCounters();
  try {
    const r = await req("prefs", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ counter_order: nextIds }),
    });
    state.prefs = r.prefs || Object.assign({}, state.prefs, { counter_order: nextIds.slice() });
    if (skipRender) updateCounterCapsulePreviewText();
    else renderCounters();
  } catch (err) {
    state.prefs = Object.assign({}, state.prefs || {}, { counter_order: prevOrder });
    renderCounters();
    toast("顺序保存失败：" + err.message);
  }
}

function bindCounters() {
  document.getElementById("counter-mode").addEventListener("click", e => {
    const b = e.target.closest("button[data-counter-mode]");
    if (b) setCounterMode(b.dataset.counterMode);
  });
  for (const evName of ["input", "change"]) {
    document.getElementById("counter-date").addEventListener(evName, updateCounterPreview);
    document.getElementById("counter-color").addEventListener(evName, updateCounterPreview);
  }
  document.getElementById("counter-cancel").addEventListener("click", closeCounterForm);
  const counterCardsBox = document.getElementById("counter-cards");
  bindCounterDrag(counterCardsBox);
  counterCardsBox.addEventListener("click", e => {
    if (counterDragActive || counterDragState || performance.now() < suppressCounterClickUntil) {
      e.preventDefault();
      e.stopImmediatePropagation();
      return;
    }
    const card = e.target.closest("[data-counter-edit]");
    if (!card) return;
    const item = (state.counters || []).find(c => String(c.id) === String(card.dataset.counterEdit));
    if (item) openCounterForm(item);
  });
  // 悬浮卡挂 body 期间，拖拽残余 click 的共同祖先可能在 body/document，做一次捕获兜底拦截
  document.addEventListener("click", e => {
    if (!counterDragActive && performance.now() >= suppressCounterClickUntil) return;
    if (e.target && e.target.closest && (e.target.closest(".counter-card") || e.target.closest("#counter-cards"))) {
      e.preventDefault();
      e.stopImmediatePropagation();
    }
  }, true);
  document.getElementById("counter-del").addEventListener("click", e => {
    const btn = e.currentTarget;
    armConfirm(btn, async () => {
      const id = document.getElementById("counter-id").value;
      if (!id) return;
      try {
        await req("counters?id=" + encodeURIComponent(id), { method: "DELETE" });
        closeCounterForm();
        toast("已删除");
        await refresh();
      } catch (err) { document.getElementById("counter-msg").textContent = err.message; }
    });
  });
  document.getElementById("counter-form").addEventListener("submit", async e => {
    e.preventDefault();
    const msg = document.getElementById("counter-msg");
    msg.textContent = "";
    const title = document.getElementById("counter-title").value.trim();
    const date = document.getElementById("counter-date").value;
    if (!title || utcDayNumber(date) === null) {
      msg.textContent = "请填写名称并选择有效日期";
      return;
    }
    const id = document.getElementById("counter-id").value;
    const payload = {
      title, date, mode: counterMode,
      color: document.getElementById("counter-color").value || "#60a5fa",
    };
    if (id) payload.id = id;
    const submitBtn = document.getElementById("counter-save");
    submitBtn.disabled = true;
    try {
      await req("counters", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      closeCounterForm();
      toast("日子已保存");
      if (document.getElementById("cal-dock")?.classList.contains("collapsed")) {
        dockManualTouched = true;
        setDockCollapsed(false, false);
      }
      await refresh();
    } catch (err) { msg.textContent = err.message; }
    finally { submitBtn.disabled = false; }
  });
}

// ---------- 日志 ----------

function renderLogChannelFilter() {
  const sel = document.getElementById("log-channel");
  const prev = sel.value;
  sel.innerHTML = `<option value="">全部渠道</option>` +
    (state.channels || []).map(c => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("");
  if ([...sel.options].some(o => o.value === prev)) sel.value = prev;
}
function logQuery() {
  const p = new URLSearchParams();
  p.set("limit", "150");
  const status = document.getElementById("log-status").value;
  const event = document.getElementById("log-event").value;
  const channel = document.getElementById("log-channel").value;
  const q = document.getElementById("log-q").value.trim();
  if (status) p.set("status", status);
  if (event) p.set("event", event);
  if (channel) p.set("channel_id", channel);
  if (q) p.set("q", q);
  return p.toString();
}
async function refreshLogs() {
  const r = await req("logs?" + logQuery());
  currentLogs = r.logs || [];
  const st = r.stats || {};
  document.getElementById("log-stats").innerHTML =
    `<span class="badge">共 ${(st.ok || 0) + (st.fail || 0) + (st.skip || 0)} 条</span>` +
    `<span class="pill ok">成功 ${st.ok || 0}</span>` +
    `<span class="pill fail">失败 ${st.fail || 0}</span>`;
  const retention = r.retention || {};
  const retEl = document.getElementById("log-retention");
  if (retEl) {
    retEl.textContent = `自动清理：每个账号最多保留最近 ${retention.max_rows || 2000} 条、${retention.max_age_days || 180} 天，超出后自动清理最旧记录；程序运行日志 app.log 超过 ${retention.app_log_max_mb || 5} MB 自动轮转保留 ${retention.app_log_keep || 3} 份。`;
  }
  const box = document.getElementById("log-list");
  box.innerHTML = currentLogs.length ? currentLogs.map(l => {
    const extra = (() => { try { return JSON.parse(l.extra || "{}"); } catch (e) { return {}; } })();
    const hint = extra.hint || "";
    const meta = [
      l.http_status ? `HTTP ${l.http_status}` : "",
      l.error_code ? `错误码 ${l.error_code}` : "",
      l.duration_ms != null ? `${l.duration_ms}ms` : "",
      extra.attempt ? `第 ${extra.attempt}/${extra.max_attempts || 3} 次` : "",
      extra.rate_limited && !extra.defer_exhausted ? `限流延后 · 约 ${(extra.retry_after_seconds||0) >= 120 ? Math.round((extra.retry_after_seconds||0)/60) + " 分钟" : (extra.retry_after_seconds||0) + " 秒"}后自动重试` : "",
    ].filter(Boolean).join(" · ");
    return `<div class="log log-row" data-log-id="${l.id}">
      <div style="flex:1;min-width:0">
        <div><span class="log-badge ${l.status}">${{ ok: "成功", fail: "失败", skip: "跳过" }[l.status] || l.status}</span>
          <span class="type-badge">${EVENT_LABEL[l.event] || l.event}</span>
          ${l.channel_name ? `<strong>${esc(l.channel_name)}</strong>` : ""}
          ${l.item_title ? " · " + esc(l.item_title) : ""}
        </div>
        <div class="log-meta">${esc(shortTime(l.ts))}${meta ? " · " + esc(meta) : ""} · ${esc(l.detail || "")}</div>
        <div class="log-detail">
          ${hint ? `<div class="hint-box">排查建议：${esc(hint)}</div>` : ""}
          ${l.request_info ? `<div>请求</div><pre>${esc(l.request_info)}</pre>` : ""}
          ${l.response_info ? `<div>响应</div><pre>${esc(l.response_info)}</pre>` : ""}
          ${l.occurrence_id ? `<div class="log-meta">实例 ID：${esc(l.occurrence_id)}</div>` : ""}
        </div>
      </div>
    </div>`;
  }).join("") : `<div class="empty"><span class="paper-plane">✦</span>当前筛选条件下没有日志</div>`;

  box.querySelectorAll(".log-row").forEach(el => el.addEventListener("click", () => el.classList.toggle("expanded")));
}
function copyDiagnostics() {
  // 只复制当前筛选结果（未筛选时即当前列表里的全部日志，最多 150 条）
  const lines = currentLogs.map(l => {
    let extra = {};
    try { extra = JSON.parse(l.extra || "{}"); } catch (e) {}
    return [
      `[${l.ts}] ${l.status.toUpperCase()} ${EVENT_LABEL[l.event] || l.event} ${l.channel_name || ""} ${l.item_title || ""}`,
      `  详情: ${l.detail}`,
      l.http_status ? `  HTTP: ${l.http_status} | 错误码: ${l.error_code || "-"} | 耗时: ${l.duration_ms ?? "-"}ms` : "",
      l.request_info ? `  请求: ${l.request_info}` : "",
      l.response_info ? `  响应: ${l.response_info}` : "",
      extra.hint ? `  建议: ${extra.hint}` : "",
    ].filter(Boolean).join("\n");
  });
  if (!lines.length) { toast("当前筛选下没有日志"); return; }
  navigator.clipboard.writeText(lines.join("\n\n")).then(() => toast(`已复制当前筛选的 ${lines.length} 条日志`))
    .catch(() => toast("复制失败，请检查浏览器剪贴板权限"));
}

async function exportDiagnostics() {
  const btn = document.getElementById("log-export");
  if (btn) btn.disabled = true;
  try {
    const res = await fetch(api("logs/export"), { credentials: "same-origin" });
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      throw new Error(d.error || `HTTP ${res.status}`);
    }
    const blob = await res.blob();
    const cd = res.headers.get("Content-Disposition") || "";
    const m = cd.match(/filename="([^"]+)"/);
    const fname = m ? m[1] : "papercrane-logs.json";
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = fname;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
    toast("已导出日志诊断包（含版本、统计与全部日志）");
  } catch (err) {
    toast("导出失败：" + err.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

// ---------- 主题管理 ----------

const THEME_KEY = "papercrane.theme";
const THEME_MODES = ["system", "light", "dark"];
let themeMode = "system";
let themeMedia = null;
let themeStorageBound = false;

function isThemeMode(value) {
  return THEME_MODES.includes(value);
}
function readStoredTheme() {
  try {
    const saved = localStorage.getItem(THEME_KEY);
    return isThemeMode(saved) ? saved : "system";
  } catch (_) {
    return "system";
  }
}
function systemTheme() {
  try {
    return window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  } catch (_) {
    return "dark";
  }
}
function resolveTheme(mode = themeMode) {
  return mode === "system" ? systemTheme() : mode;
}
function applyTheme(mode, persist = false) {
  themeMode = isThemeMode(mode) ? mode : "system";
  const resolved = resolveTheme(themeMode);
  const root = document.documentElement;
  root.dataset.theme = resolved;
  root.style.colorScheme = resolved;

  if (persist) {
    try { localStorage.setItem(THEME_KEY, themeMode); } catch (_) {}
  }

  const wrap = document.getElementById("theme-switch");
  if (wrap) {
    const index = THEME_MODES.indexOf(themeMode);
    wrap.style.setProperty("--theme-index", String(Math.max(0, index)));
    wrap.dataset.mode = themeMode;
    wrap.querySelectorAll("button[data-theme]").forEach(btn => {
      const active = btn.dataset.theme === themeMode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }
}
function setTheme(mode) {
  applyTheme(mode, true);
}
function initTheme() {
  applyTheme(readStoredTheme(), false);

  if (!themeMedia) {
    try { themeMedia = window.matchMedia("(prefers-color-scheme: light)"); } catch (_) { themeMedia = null; }
    if (themeMedia) {
      const onSystemChange = () => {
        if (themeMode === "system") applyTheme("system", false);
      };
      if (themeMedia.addEventListener) themeMedia.addEventListener("change", onSystemChange);
      else if (themeMedia.addListener) themeMedia.addListener(onSystemChange);
    }
  }

  const wrap = document.getElementById("theme-switch");
  if (wrap && !wrap.dataset.bound) {
    wrap.dataset.bound = "1";
    wrap.querySelectorAll("button[data-theme]").forEach(btn => {
      btn.addEventListener("click", () => setTheme(btn.dataset.theme));
    });
  }

  if (!themeStorageBound) {
    themeStorageBound = true;
    window.addEventListener("storage", e => {
      if (e.key === THEME_KEY) applyTheme(readStoredTheme(), false);
    });
  }
}

// ---------- 皮肤管理（与主题明暗正交，仅保存在当前浏览器） ----------

let skinMode = "minimal";
let skinStorageBound = false;

function readStoredSkin() {
  return window.PapercraneSkins.readStored();
}
function renderSkinOptions(listOverride) {
  const registry = window.PapercraneSkins;
  const wrap = document.getElementById("set-skin-switch");
  if (!registry || !wrap) return;
  const items = Array.isArray(listOverride) ? listOverride : registry.list;
  wrap.replaceChildren();
  items.forEach(item => {
    if (!item || !item.id) return;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "skin-option";
    btn.dataset.skin = item.id;
    btn.setAttribute("aria-pressed", "false");

    const title = document.createElement("span");
    title.className = "skin-option-title";
    title.textContent = String(item.name || item.id);
    if (item.badge) {
      const badge = document.createElement("span");
      badge.className = "skin-option-badge";
      badge.textContent = String(item.badge);
      title.appendChild(badge);
    }

    const desc = document.createElement("span");
    desc.className = "skin-option-desc";
    desc.textContent = String(item.desc || "");
    btn.append(title, desc);
    wrap.appendChild(btn);
  });
  applySkin(skinMode, false);
}
function applySkin(mode, persist = false) {
  const registry = window.PapercraneSkins;
  skinMode = registry.normalize(mode);
  document.documentElement.dataset.skin = skinMode;

  if (persist) registry.writeStored(skinMode);

  const wrap = document.getElementById("set-skin-switch");
  if (wrap) {
    wrap.dataset.mode = skinMode;
    wrap.querySelectorAll("button[data-skin]").forEach(btn => {
      const active = btn.dataset.skin === skinMode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }
}
function setSkin(mode) {
  applySkin(mode, true);
}
function initSkin() {
  const registry = window.PapercraneSkins;
  renderSkinOptions();
  applySkin(readStoredSkin(), false);

  const wrap = document.getElementById("set-skin-switch");
  if (wrap && !wrap.dataset.skinBound) {
    wrap.dataset.skinBound = "1";
    wrap.addEventListener("click", e => {
      const btn = e.target.closest("button[data-skin]");
      if (btn && wrap.contains(btn)) setSkin(btn.dataset.skin);
    });
  }

  if (!skinStorageBound) {
    skinStorageBound = true;
    window.addEventListener("storage", e => {
      if (e.key === registry.STORAGE_KEY || e.key === null) applySkin(readStoredSkin(), false);
    });
  }
}

// ---------- 事件绑定 ----------

window.App = {
  KIND, REPEAT, TYPE_LABEL, EVENT_LABEL, PRIORITY,
  get state() { return state; },
  api, req, esc, toast, channelName, countdownHtml, repeatLabel, refresh, tplBubbleHtml,
  kindList, kindById, kindName, kindColor, hexAlpha, kindStyle,
  openItemForm, closeItemForm, fillItemForm, renderCapsules, openCapsuleModal, closeCapsuleModal,
  resolveItemFormTemplate, renderItemTemplatePreview,
  setTheme, applyTheme, initTheme,
  getTheme: () => themeMode,
  getResolvedTheme: () => document.documentElement.dataset.theme,
  theme: {
    get mode() { return themeMode; },
    get resolved() { return document.documentElement.dataset.theme; },
    set: setTheme,
    apply: applyTheme,
  },
  setSkin, applySkin, initSkin, renderSkinOptions,
  skins: () => window.PapercraneSkins.list.map(item => ({ ...item })),
  getSkin: () => skinMode,
  skin: {
    get mode() { return skinMode; },
    set: setSkin,
    apply: applySkin,
  },
  renderCalendar() {},
  askConfirm,
  syncWideDock: syncWideDockPosition,
  openSettings: (tab) => openSettings(tab),
  renderOnboarding,
};

function switchTab(name) {
  const target = document.getElementById("tab-" + name);
  const prev = document.querySelector(".panel.active");
  document.querySelectorAll(".tab").forEach(x => x.classList.toggle("active", x.dataset.tab === name));
  // 旧面板做一张固定在原位的静态快照淡出，与新面板渐入交叉过渡（不延迟新面板生效）
  if (prev && target && prev !== target && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    const r = prev.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) {
      const ghost = prev.cloneNode(true);
      ghost.removeAttribute("id");
      ghost.querySelectorAll("[id]").forEach(n => n.removeAttribute("id"));
      ghost.className = "panel panel-ghost";
      ghost.setAttribute("aria-hidden", "true");
      ghost.inert = true;
      ghost.style.left = r.left + "px";
      ghost.style.top = r.top + "px";
      ghost.style.width = r.width + "px";
      ghost.style.height = r.height + "px";
      const dropGhost = () => ghost.remove();
      ghost.addEventListener("animationend", dropGhost, { once: true });
      setTimeout(dropGhost, 420);
      document.body.appendChild(ghost);
    }
  }
  document.querySelectorAll(".panel").forEach(x => { if (x !== target) x.classList.remove("active"); });
  if (target) target.classList.add("active");
  document.body.classList.toggle("tab-calendar-on", name === "calendar");
  document.body.classList.toggle("tab-templates-on", name === "templates");
  renderOnboarding();
  scheduleDockSync();
  if (name === "calendar" && App.renderCalendar) Promise.resolve(App.renderCalendar()).catch(e => toast(e.message));
  if (name === "daily") {
    if (!dailyFormDirty) fillDailyForm(state.daily?.config || {});
    renderDaily();
    scheduleDailyPreview(0);
  }
  if (name === "logs") refreshLogs().catch(e => toast(e.message));
}
document.querySelectorAll(".tab").forEach(t => t.addEventListener("click", () => switchTab(t.dataset.tab)));

document.querySelectorAll("[data-close-modal]").forEach(el => el.addEventListener("click", () => {
  const modal = el.closest(".modal");
  lgCloseAllPickers();
  if (modal) modal.hidden = true;
  if (modal && modal.id === "item-modal") resetOccurrencesPreview();
  if (modal && modal.id === "counter-modal") closeCounterForm();
}));
document.addEventListener("keydown", e => {
  if (e.key !== "Escape") return;
  for (const id of ["capsule-modal", "tpl-modal", "kind-modal", "counter-modal", "settings-modal"]) {
    const m = document.getElementById(id);
    if (m && !m.hidden) {
      lgCloseAllPickers();
      m.hidden = true;
      if (id === "tpl-modal") { clearTimeout(tplPreviewTimer); tplPreviewSeq++; }
      if (id === "counter-modal") document.getElementById("counter-msg").textContent = "";
      e.stopPropagation();
      return;
    }
  }
});
document.getElementById("f-calendar").onchange = syncAdvancedFields;
document.getElementById("f-repeat").onchange = () => {
  // 用户手动改过「重复」后，取消类型自动套用的 yearly 标记，不再提示也不回退
  delete document.getElementById("item-form").dataset.repeatAuto;
  if (!repeatPresetDispatch) {
    repeatCustomPicked = true;
    repeatCustomExpanded = true;
  }
  syncAdvancedFields();
  syncRepeatPresetUI();
};
document.querySelectorAll("#f-repeat-presets button[data-repeat-preset]").forEach(b => {
  b.addEventListener("click", () => applyRepeatPreset(b.dataset.repeatPreset));
});
document.getElementById("f-kind").addEventListener("change", () => {
  const form = document.getElementById("item-form");
  const kind = document.getElementById("f-kind").value;
  const rep = document.getElementById("f-repeat");
  const isNew = !document.getElementById("f-id").value;
  if (isNew && autoYearlyKind(kind) && rep.value === "once") {
    rep.value = "yearly";
    form.dataset.repeatAuto = "1";
  } else if (form.dataset.repeatAuto === "1" && !autoYearlyKind(kind)) {
    if (rep.value === "yearly") rep.value = "once";
    delete form.dataset.repeatAuto;
  }
  syncAdvancedFields();
});
document.getElementById("f-interval").addEventListener("input", syncIntervalHint);
document.getElementById("f-interval").addEventListener("input", syncRepeatPresetUI);
// 把小数/空值/越界统一规范成 1–100 的整数并写回输入框，保证提示、输入框与提交值三者一致
function sanitizeIntervalInput() {
  const el = document.getElementById("f-interval");
  if (!el) return;
  const raw = String(el.value).trim();
  let n = Number(raw);
  if (raw === "" || !Number.isFinite(n)) n = 1;
  n = Math.trunc(n);
  if (n < 1) n = 1;
  else if (n > 100) n = 100;
  el.value = String(n);
  syncIntervalHint();
  syncRepeatPresetUI();
}
document.getElementById("f-interval").addEventListener("change", sanitizeIntervalInput);
// 未失焦直接点保存（或回车提交）时，浏览器会先按 step=1 做原生校验并静默拦截；
// 这里在 invalid 捕获阶段先做与 change 相同的规范化、给出中文提示，并在值已合法时自动继续提交
let intervalResubmitGuard = false;
document.getElementById("item-form").addEventListener("invalid", e => {
  const t = e.target;
  if (!t || t.id !== "f-interval") return;
  sanitizeIntervalInput();
  const el = document.getElementById("f-interval");
  const msg = document.getElementById("form-msg");
  if (msg) msg.textContent = `重复间隔请输入 1–100 的整数，已自动按 ${el.value} 处理`;
  if (el.validity.valid && !intervalResubmitGuard) {
    intervalResubmitGuard = true;
    setTimeout(() => {
      intervalResubmitGuard = false;
      const f = document.getElementById("item-form");
      if (f && el.validity.valid && typeof f.requestSubmit === "function") f.requestSubmit();
    }, 0);
  }
}, true);
document.getElementById("f-end-mode").onchange = syncAdvancedFields;
document.getElementById("f-all-day").onchange = syncAdvancedFields;
document.getElementById("f-date").addEventListener("change", syncAdvancedFields);
document.getElementById("f-date").addEventListener("input", syncAdvancedFields);
document.getElementById("f-month-weekday").addEventListener("input", syncAdvancedFields);
document.getElementById("f-month-weekday").addEventListener("change", syncAdvancedFields);
document.getElementById("f-monthly-day-mode").addEventListener("change", syncAdvancedFields);
document.getElementById("f-weekdays").addEventListener("input", syncRepeatPresetUI);
document.getElementById("f-weekdays").addEventListener("change", syncRepeatPresetUI);
document.getElementById("f-lead").addEventListener("input", syncLeadPresets);
document.getElementById("f-lead").addEventListener("change", syncLeadPresets);
document.querySelectorAll(".quick-leads button[data-lead]").forEach(b => b.addEventListener("click", () => {
  document.getElementById("f-lead").value = b.dataset.lead;
  syncLeadPresets();
  renderItemTemplatePreview();
  scheduleOccurrencesPreview(250);
}));
document.getElementById("f-weekday-picker")?.addEventListener("click", e => {
  const btn = e.target.closest("button[data-wd]");
  if (!btn) return;
  const wd = Number(btn.dataset.wd);
  const input = document.getElementById("f-weekdays");
  const cur = new Set(String(input.value || "").split(",").map(s => Number(s.trim())).filter(n => n >= 1 && n <= 7));
  if (cur.has(wd)) cur.delete(wd); else cur.add(wd);
  input.value = [...cur].sort((a, b) => a - b).join(",");
  syncWeekdayPicker();
  syncRepeatPresetUI();
  renderItemTemplatePreview();
  scheduleOccurrencesPreview(250);
});
document.getElementById("f-template-preview-btn").addEventListener("click", () => {
  setItemTemplatePreviewOpen(document.getElementById("f-template-preview").hidden);
});
for (const evt of ["input", "change"]) {
  document.getElementById("item-form").addEventListener(evt, renderItemTemplatePreview);
  document.getElementById("item-form").addEventListener(evt, () => scheduleOccurrencesPreview(250));
}
syncLeadPresets();
document.getElementById("reset-form").onclick = () => { openItemForm(null, document.getElementById("f-date").value); syncLeadPresets(); };
document.getElementById("item-form").onsubmit = async e => {
  e.preventDefault();
  const payload = itemPayloadFromForm();
  const id = document.getElementById("f-id").value;
  if (id) payload.id = id;
  try {
    await req("items", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    closeItemForm();
    toast("已保存");
    await refresh();
  } catch (err) { document.getElementById("form-msg").textContent = err.message; }
};
document.getElementById("item-new").onclick = () => openItemForm(null);

let quickParseBusy = false;
document.getElementById("quick-add-form")?.addEventListener("submit", async e => {
  e.preventDefault();
  if (quickParseBusy) return;
  const input = document.getElementById("quick-add-input");
  const msgEl = document.getElementById("quick-add-msg");
  const btn = document.getElementById("quick-add-btn");
  const text = String(input.value || "").trim();
  const showMsg = txt => { if (msgEl) { msgEl.textContent = txt; msgEl.hidden = !txt; } };
  if (!text) { showMsg("请输入要添加的内容"); return; }
  quickParseBusy = true;
  if (btn) { btn.disabled = true; btn.textContent = "解析中…"; }
  try {
    const r = await req("items/quick-parse", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    const fields = (r && r.fields) ? r.fields : {};
    fillItemForm(Object.assign({ id: "" }, fields));
    input.value = "";
    const warns = Array.isArray(r.warnings) ? r.warnings.filter(Boolean) : [];
    let msg = "已解析：" + (r.summary || `${fields.date || ""} ${fields.time || ""}`.trim());
    if (warns.length) msg += "；提示：" + warns.join("；");
    showMsg(msg);
    if (!lgTouch()) setTimeout(() => {
      const t = document.getElementById("f-title");
      if (t && !document.getElementById("item-modal").hidden) t.focus();
    }, 40);
  } catch (err) {
    showMsg("解析失败：" + String((err && err.message) || err || "请稍后重试"));
  } finally {
    quickParseBusy = false;
    if (btn) { btn.disabled = false; btn.textContent = "解析预览"; }
  }
});

["item-q", "item-kind", "item-status", "item-channel"].forEach(id => {
  document.getElementById(id).addEventListener("input", renderItems);
  document.getElementById(id).addEventListener("change", renderItems);
});

document.getElementById("item-more-btn").addEventListener("click", loadMoreItems);
document.getElementById("item-list").addEventListener("click", async e => {
  const b = e.target.closest("[data-edit], [data-toggle-done], [data-toggle-enabled], [data-test], [data-del]");
  if (!b || !e.currentTarget.contains(b)) return;
  if (b.dataset.edit !== undefined) {
    openItemForm(state.items.find(x => x.id === b.dataset.edit));
  } else if (b.dataset.toggleDone !== undefined) {
    const it = state.items.find(x => x.id === b.dataset.toggleDone);
    if (!it) return;
    await req("items/complete", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: it.id, completed: !it.completed }) });
    toast(it.completed ? "已恢复事项" : "已标记完成");
    await refresh();
  } else if (b.dataset.toggleEnabled !== undefined) {
    const it = state.items.find(x => x.id === b.dataset.toggleEnabled);
    if (!it) return;
    await req("items", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...it, enabled: it.enabled ? 0 : 1 }) });
    await refresh();
  } else if (b.dataset.test !== undefined) {
    if (b.disabled) return;
    b.disabled = true;
    b.textContent = "发送中…";
    try {
      const r = await req("items/test", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: b.dataset.test }) });
      if (r && r.ok) toast("已发送测试消息");
      else toast("测试发送失败：" + String((r && r.detail) || "未知原因").slice(0, 120));
    } catch (err) {
      toast("测试发送失败：" + String(err?.message || err).slice(0, 120));
    } finally {
      b.disabled = false;
      b.textContent = "测试";
    }
    await refresh().catch(() => {});
  } else if (b.dataset.del !== undefined) {
    armConfirm(b, async () => {
      try {
        await req("items?id=" + encodeURIComponent(b.dataset.del), { method: "DELETE" });
        toast("已删除");
        await refresh();
      } catch (err) { toast("删除失败：" + err.message); }
    });
  }
});

document.getElementById("add-channel").onclick = () => openChannelForm(null);
document.getElementById("cancel-channel").onclick = closeChannelForm;
document.getElementById("ch-type").onchange = e => renderChannelFields(e.target.value);
document.getElementById("ch-template").addEventListener("change", () => updateChannelTplPreview());
document.getElementById("smtp-new").addEventListener("click", () => openSmtpForm());
document.getElementById("cancel-smtp").addEventListener("click", closeSmtpForm);
document.getElementById("smtp-provider").addEventListener("change", e => {
  const key = e.target.value;
  const p = SMTP_PROVIDERS[key] || SMTP_PROVIDERS.custom;
  if (key !== "custom") {
    document.getElementById("smtp-host").value = p.host;
    document.getElementById("smtp-port").value = p.port;
    document.getElementById("smtp-security").value = p.security;
    const label = e.target.selectedOptions[0]?.textContent || key;
    toast(`已填入 ${label} 服务器`);
  }
  document.getElementById("smtp-from").placeholder = "例如：" + p.fromHint;
});
document.getElementById("smtp-form").addEventListener("submit", async e => {
  e.preventDefault();
  const host = document.getElementById("smtp-host").value.trim();
  const port = document.getElementById("smtp-port").value.trim();
  const security = document.getElementById("smtp-security").value;
  const from = document.getElementById("smtp-from").value.trim();
  const fromname = document.getElementById("smtp-fromname").value.trim();
  const pass = document.getElementById("smtp-pass").value;
  const payload = { host, port, security, username: from, password: pass, from_addr: from, from_name: fromname };
  const msgEl = document.getElementById("smtp-form-msg");
  msgEl.textContent = "";
  const submitBtn = e.currentTarget.querySelector('button[type="submit"]');
  if (submitBtn) submitBtn.disabled = true;
  try {
    await req("smtp", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    closeSmtpForm();
    toast("发件邮箱已保存");
    await refresh();
  } catch (err) {
    msgEl.textContent = err.message;
  } finally {
    if (submitBtn) submitBtn.disabled = false;
  }
});
function channelFormPayload() {
  const type = document.getElementById("ch-type").value;
  const id = document.getElementById("ch-id").value;
  const existing = id ? (state.channels || []).find(c => String(c.id) === String(id)) : null;
  const enabled = id ? (existing ? existing.enabled : 1) : 1;
  const payload = { name: document.getElementById("ch-name").value, type, enabled, template_id: document.getElementById("ch-template").value || "" };
  for (const [key] of CHANNEL_FIELDS[type] || []) {
    const v = document.getElementById("ch-" + key)?.value || "";
    if (v.trim()) payload[key] = v.trim();
  }
  if (type === "email" && !(state.smtp && state.smtp.exists)) {
    return { error: "还没有配置发件邮箱，请先到「发件邮箱（SMTP）」卡片配置一个" };
  }
  return { payload };
}

document.getElementById("ch-test-btn").addEventListener("click", async () => {
  const btn = document.getElementById("ch-test-btn");
  const msgEl = document.getElementById("channel-form-msg");
  msgEl.classList.remove("ok");
  const { payload, error } = channelFormPayload();
  if (error) {
    chDraftTest = null;
    msgEl.textContent = error;
    return;
  }
  const id = document.getElementById("ch-id").value || undefined;
  btn.disabled = true;
  btn.textContent = "测试中…";
  try {
    const r = await req("channels/test-draft", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...payload, id }),
    });
    if (r.ok === true) {
      chDraftTest = { sig: channelTestSig(payload), ok: true, error: "" };
      msgEl.textContent = "测试成功 · 已发送测试消息";
      msgEl.classList.add("ok");
      toast("测试成功 · 已发送测试消息");
      if (r.rendered) {
        clearTimeout(chTplPreviewTimer);
        chTplPreviewSeq++;
        const templateId = document.getElementById("ch-template").value || "";
        document.getElementById("ch-tpl-preview").innerHTML = tplBubbleHtml(r.rendered.format, r.rendered.accent, r.rendered.title, r.rendered.body);
        document.getElementById("ch-tpl-preview-name").textContent = r.rendered.template_name || templateNameById(templateId);
      }
    } else if (r.ok === false) {
      chDraftTest = { sig: channelTestSig(payload), ok: false, error: String(r.detail || "").slice(0, 300) };
      msgEl.textContent = "测试失败：" + (r.detail || "");
      toast("测试失败：" + (r.detail || ""));
    } else {
      chDraftTest = null;
    }
  } catch (err) {
    chDraftTest = null;
    msgEl.textContent = err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = "测试";
  }
});

document.getElementById("channel-form").onsubmit = async e => {
  e.preventDefault();
  const msgEl = document.getElementById("channel-form-msg");
  msgEl.classList.remove("ok");
  const { payload, error } = channelFormPayload();
  if (error) {
    msgEl.textContent = error;
    return;
  }
  const id = document.getElementById("ch-id").value;
  const testedOk = !!(chDraftTest && chDraftTest.sig === channelTestSig(payload) && chDraftTest.ok === true);
  if (chDraftTest && chDraftTest.sig === channelTestSig(payload)) {
    if (chDraftTest.ok) payload.draft_test_ok = true;
    else {
      payload.draft_test_ok = false;
      payload.draft_test_error = chDraftTest.error || "保存前测试失败";
    }
  }
  try {
    if (id) {
      await req("channels/" + encodeURIComponent(id), {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
      });
    } else {
      await req("channels", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
      });
    }
    chDraftTest = null;
    closeChannelForm();
    toast(testedOk ? "渠道已保存（保存前测试成功）" : "渠道已保存");
    await refresh();
  } catch (err) { msgEl.textContent = err.message; }
};

["log-status", "log-event", "log-channel", "log-q"].forEach(id => {
  document.getElementById(id).addEventListener("change", () => refreshLogs().catch(e => toast(e.message)));
});
document.getElementById("log-q").addEventListener("input", () => {
  clearTimeout(document.getElementById("log-q")._timer);
  document.getElementById("log-q")._timer = setTimeout(() => refreshLogs().catch(() => {}), 300);
});
document.getElementById("log-refresh").onclick = () => refreshLogs().catch(e => toast(e.message));
document.getElementById("log-copy").onclick = copyDiagnostics;
document.getElementById("log-export").onclick = exportDiagnostics;
document.getElementById("run-due").onclick = async () => {
  try {
    const r = await req("run-due", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    const cap = r.capsules || {};
    toast(`扫描完成：送达 ${r.sent}，失败 ${r.failed}，跳过 ${r.skipped}` + ((r.digests || 0) > 0 ? `（含补发摘要 ${r.digests} 条，合并 ${r.merged || 0} 次提醒）` : "") + ((cap.sent || cap.failed) ? ` · 寄语送达 ${cap.sent||0} 失败 ${cap.failed||0}` : ""));
    await refresh();
  } catch (err) { toast("扫描失败：" + err.message); }
};

// ==================== 认证、设置、备份与启动流程 ====================

let appBooted = false;
let authMode = "login";
let lastAuthConfig = { allow_registration: true, gateway: false };
let pendingBackupBundle = null;
let pendingBackupPreview = null;
const snapshotCacheByName = new Map();

const PREFS_FALLBACK = {
  dock_default: "auto", dock_collapsed_opacity: 0.10, dock_expanded_opacity: 0.88,
  cal_show_lunar: true, cal_show_holiday_badge: true, cal_show_memorial: true,
  onboarding_hidden: false,
};

function renderUserChip(user, mode) {
  if (!user) return;
  const name = user.display_name || user.username || "用户";
  document.getElementById("user-chip-name").textContent = name;
  document.getElementById("user-chip-mode").textContent = (mode === "trim_sso" || user.auth_type === "trim") ? "飞牛免登录" : "本地账号";
  document.getElementById("user-avatar").textContent = Array.from(name)[0] || "小";
}

function setAuthMode(mode) {
  authMode = mode === "register" ? "register" : "login";
  document.querySelectorAll("#auth-tabs button[data-auth-mode]").forEach(b => b.classList.toggle("active", b.dataset.authMode === authMode));
  document.getElementById("auth-display-wrap").hidden = authMode !== "register";
  document.getElementById("auth-password2-wrap").hidden = authMode !== "register";
  document.getElementById("auth-submit").textContent = authMode === "login" ? "登 录" : "注册并进入";
  document.getElementById("auth-password").setAttribute("autocomplete", authMode === "login" ? "current-password" : "new-password");
  document.getElementById("auth-msg").textContent = "";
  renderOnboarding();
}

function showAuthScreen(info = {}) {
  window.__pcAuthed = false;
  const screen = document.getElementById("auth-screen");
  screen.classList.remove("checking");
  screen.hidden = false;
  renderOnboarding();
  lastAuthConfig.allow_registration = info.allow_registration !== false;
  if (typeof info.gateway === "boolean") lastAuthConfig.gateway = info.gateway;
  const regTab = document.getElementById("auth-reg-tab");
  regTab.hidden = !lastAuthConfig.allow_registration;
  if (!lastAuthConfig.allow_registration) setAuthMode("login");
  document.getElementById("auth-msg").textContent = info.error || "";
  document.getElementById("auth-foot").textContent = lastAuthConfig.gateway
    ? "当前运行在飞牛网关模式；请从飞牛桌面打开小纸鹤以使用账号免登录。"
    : "飞牛 NAS 用户从桌面「小纸鹤」图标进入可免登录，并自动隔离各自数据。";
}

function hideAuthScreen() {
  const screen = document.getElementById("auth-screen");
  screen.hidden = true;
  screen.classList.remove("checking");
  renderOnboarding();
}

function bindAuthScreen() {
  document.querySelectorAll("#auth-tabs button[data-auth-mode]").forEach(b => {
    b.addEventListener("click", () => setAuthMode(b.dataset.authMode));
  });
  document.getElementById("auth-form").addEventListener("submit", async e => {
    e.preventDefault();
    const msg = document.getElementById("auth-msg");
    msg.textContent = "";
    const username = document.getElementById("auth-username").value.trim();
    const password = document.getElementById("auth-password").value;
    if (authMode === "register") {
      const p2 = document.getElementById("auth-password2").value;
      if (password !== p2) { msg.textContent = "两次输入的密码不一致"; return; }
    }
    const btn = document.getElementById("auth-submit");
    btn.disabled = true;
    try {
      await req(authMode === "login" ? "auth/login" : "auth/register", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password, display_name: document.getElementById("auth-display").value.trim() }),
      });
      window.__pcAuthed = true;
      location.reload();
    } catch (err) {
      msg.textContent = err.message;
      btn.disabled = false;
    }
  });
}

// ---------- 设置弹窗：偏好 ----------

function fillPrefsForm(prefs) {
  const p = Object.assign({}, PREFS_FALLBACK, prefs || {});
  document.getElementById("set-dock-default").value = p.dock_default;
  const colPct = Math.round(Number(p.dock_collapsed_opacity) * 100);
  const expPct = Math.round(Number(p.dock_expanded_opacity) * 100);
  document.getElementById("set-dock-col-op").value = colPct;
  document.getElementById("set-dock-exp-op").value = expPct;
  document.getElementById("set-col-op-val").textContent = colPct + "%";
  document.getElementById("set-exp-op-val").textContent = expPct + "%";
  document.getElementById("set-cal-lunar").checked = !!p.cal_show_lunar;
  document.getElementById("set-cal-badge").checked = !!p.cal_show_holiday_badge;
  document.getElementById("set-cal-memorial").checked = !!p.cal_show_memorial;
  document.getElementById("prefs-msg").textContent = "";
}

function livePreviewDockAlphaFromForm() {
  const col = Number(document.getElementById("set-dock-col-op").value) / 100;
  const exp = Number(document.getElementById("set-dock-exp-op").value) / 100;
  document.getElementById("set-col-op-val").textContent = Math.round(col * 100) + "%";
  document.getElementById("set-exp-op-val").textContent = Math.round(exp * 100) + "%";
  applyDockVisualVars({ dock_collapsed_opacity: col, dock_expanded_opacity: exp });
}

function collectPrefsFromForm() {
  return {
    dock_default: document.getElementById("set-dock-default").value,
    dock_collapsed_opacity: Number(document.getElementById("set-dock-col-op").value) / 100,
    dock_expanded_opacity: Number(document.getElementById("set-dock-exp-op").value) / 100,
    cal_show_lunar: document.getElementById("set-cal-lunar").checked,
    cal_show_holiday_badge: document.getElementById("set-cal-badge").checked,
    cal_show_memorial: document.getElementById("set-cal-memorial").checked,
  };
}

// ---------- 设置弹窗：账号 ----------

function renderAccountPanel(user, mode) {
  if (!user) return;
  const name = user.display_name || user.username || "用户";
  document.getElementById("set-acc-avatar").textContent = Array.from(name)[0] || "小";
  document.getElementById("set-acc-name").textContent = `${name}（@${user.username}）`;
  const isTrim = user.auth_type === "trim" || mode === "trim_sso";
  document.getElementById("set-acc-sub").textContent = isTrim ? "飞牛账号 · 免注册免登录" : "本地用户名密码账号";
  const badges = [];
  if (isTrim) badges.push('<span class="f-chip observance">飞牛账号识别</span>');
  else badges.push('<span class="f-chip term">本地账号</span>');
  // 飞牛网关模式下身份与管理员权限都来自飞牛系统，这里不再展示无实际意义的「管理员」徽标
  if (user.is_admin && !isTrim) badges.push('<span class="f-chip statutory">管理员</span>');
  if (user.legacy_owner) badges.push('<span class="f-chip traditional">主空间</span>');
  document.getElementById("set-acc-badges").innerHTML = badges.join("");
  document.getElementById("set-acc-owner-note").textContent = user.legacy_owner
    ? "当前账号是主空间拥有者，承载应用接入多用户前保存的历史事项、模板与凭据；其他飞牛账号的数据各自独立存放。"
    : "当前账号的数据保存在独立的用户目录与密钥文件中，与其他账号互不干扰。";
  document.getElementById("local-pw-card").hidden = isTrim;
  document.getElementById("trim-sso-card").hidden = !isTrim;
  document.getElementById("pw-msg").textContent = "";
}

// ---------- 设置弹窗：备份与还原 ----------

const BK_LABELS = { kinds: "类型", templates: "模板", channels: "渠道", items: "事项", day_counters: "日子", capsules: "寄语" };

function armAction(btn, confirmText, action) {
  if (btn.dataset.armed === "1") {
    clearTimeout(btn._armTimer);
    btn.dataset.armed = "";
    btn.textContent = btn.dataset.origText || "执行";
    btn.classList.remove("confirming");
    action();
    return;
  }
  btn.dataset.armed = "1";
  if (!btn.dataset.origText) btn.dataset.origText = btn.textContent;
  btn.textContent = confirmText;
  btn.classList.add("confirming");
  clearTimeout(btn._armTimer);
  btn._armTimer = setTimeout(() => {
    if (!btn.isConnected) return;
    btn.dataset.armed = "";
    btn.textContent = btn.dataset.origText || "执行";
    btn.classList.remove("confirming");
  }, 4500);
}

async function loadBackupSnapshots(preferredName = "") {
  const box = document.getElementById("bk-snapshots");
  try {
    const r = await req("backup/snapshots");
    const rows = r.snapshots || [];
    snapshotCacheByName.clear();
    rows.forEach(s => snapshotCacheByName.set(String(s.name), s));
    box.innerHTML = rows.length ? rows.map(s => {
      const c = s.counts || {};
      const kindLabel = s.kind === "local"
        ? `<span class="pill ok">手动备份</span>`
        : `<span class="pill muted">还原前自动</span>`;
      const secLabel = s.includes_secrets ? "含凭据" : "不含凭据";
      const secNote = s.includes_secrets ? "" : " · 回滚保留当前凭据/寄语";
      const restoreTitle = s.includes_secrets
        ? "覆盖回滚到此快照；回滚前会先自动留存当前状态（含当前凭据与密钥）"
        : "回滚仅替换普通业务数据，当前凭据与已封存寄语保留";
      return `<div class="bk-snap-row">
        <div><b>${App.esc(shortTime(s.created_at))}</b> ${kindLabel}<br><small>事项 ${c.items || 0} · 渠道 ${c.channels || 0} · 寄语 ${c.capsules || 0} · 日子 ${c.day_counters || 0} · ${secLabel} · ${(s.size / 1024).toFixed(1)} KB${secNote}</small></div>
        <div class="bk-snap-ops"><button type="button" class="secondary small-btn" data-snap-export="${App.esc(s.name)}">导出</button><button type="button" class="secondary small-btn" data-snap-restore="${App.esc(s.name)}" data-snap-sec="${s.includes_secrets ? 1 : 0}" title="${restoreTitle}">恢复</button></div>
      </div>`;
    }).join("") : `<p class="hint">还没有本地备份。点击上方「留存到本地（NAS）」即可保存第一份；每次执行还原前也会自动留存一份当前状态。</p>`;
  } catch (err) {
    box.innerHTML = `<p class="hint">加载备份列表失败：${App.esc(err.message)}</p>`;
  }
}

function backupIncludeSecrets() {
  const el = document.getElementById("bk-inc-secrets");
  return el ? !!el.checked : true;
}

function setBackupExportBusy(busy) {
  const localBtn = document.getElementById("bk-local-btn");
  if (localBtn) localBtn.disabled = busy;
  document.querySelectorAll("#bk-snapshots [data-snap-export]").forEach(b => { b.disabled = busy; });
}

function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

function responseFilename(res, fallback) {
  const cd = res.headers.get("Content-Disposition") || "";
  const m = cd.match(/filename="([^"]+)"/);
  return m ? m[1] : fallback;
}

async function exportSnapshotByName(name) {
  name = String(name || "");
  if (!name) return;
  const msg = document.getElementById("bk-export-msg");
  setBackupExportBusy(true);
  msg.textContent = "正在下载所选快照…";
  try {
    const res = await fetch(api("backup/snapshot-file?name=" + encodeURIComponent(name)), {
      method: "GET", credentials: "same-origin",
    });
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      if (res.status === 401) handleSessionExpired();
      throw new Error(d.error || `HTTP ${res.status}`);
    }
    const blob = await res.blob();
    const fname = responseFilename(res, name);
    downloadBlob(blob, fname);
    msg.textContent = `已导出快照 ${name}，可在下方「选择备份 JSON 文件」中重新选回还原。`;
    toast("快照文件已导出");
  } catch (err) {
    msg.textContent = "导出失败：" + err.message;
    toast("导出失败：" + err.message);
  } finally {
    setBackupExportBusy(false);
  }
}

async function createLocalBackup() {
  const btn = document.getElementById("bk-local-btn");
  const msg = document.getElementById("bk-export-msg");
  const incSec = backupIncludeSecrets();
  btn.disabled = true;
  msg.textContent = "正在把备份留存到 NAS 本地…";
  try {
    const r = await req("backup/local", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ include_secrets: incSec }),
    });
    msg.textContent = `已留存到 NAS 本地（${incSec ? "含凭据" : "不含凭据"}），可点下方该条记录右侧的「导出」下载备份 JSON；本地最多保留最近 3 份。`;
    toast("已留存一份本地备份（最多保留 3 份）");
    await loadBackupSnapshots(r && r.snapshot ? r.snapshot : "");
    if (r && r.ok) await refreshLogs().catch(() => {});
  } catch (err) {
    msg.textContent = "留存失败：" + err.message;
  } finally {
    btn.disabled = false;
  }
}

async function handleBackupFile(file) {
  const box = document.getElementById("bk-preview-box");
  const msg = document.getElementById("bk-msg");
  msg.textContent = "";
  if (!file) return;
  if (file.size > 20 * 1024 * 1024) {
    msg.textContent = "备份文件超过 20MB 上限";
    return;
  }
  document.getElementById("bk-file-name").textContent = file.name;
  box.hidden = false;
  box.innerHTML = `<span class="hint">正在校验备份文件…</span>`;
  document.getElementById("bk-restore-btn").disabled = true;
  pendingBackupBundle = null;
  try {
    const bundle = JSON.parse(await file.text());
    const pv = await req("backup/preview", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ bundle }),
    });
    pendingBackupBundle = bundle;
    pendingBackupPreview = pv;
    const c = pv.counts || {};
    box.innerHTML = `
      <div><b>备份校验通过</b> · 导出时间 ${App.esc(shortTime(pv.exported_at) || "未知")} · 版本 ${App.esc(pv.app_version || "?")}${pv.source_user ? " · 来源账号 " + App.esc(pv.source_user) : ""}</div>
      <div class="bk-count-grid">${Object.keys(BK_LABELS).map(k => `<div class="bk-count-item"><b>${c[k] || 0}</b><span>${BK_LABELS[k]}</span></div>`).join("")}</div>
      <div class="hint">封存中寄语 ${pv.sealed_capsules || 0} 封 · ${pv.includes_secrets ? "<b>包含</b>推送凭据与密钥" : "<b>不包含</b>推送凭据与密钥"}</div>
      ${(pv.warnings || []).length ? `<ul style="margin:8px 0 0;padding-left:18px;color:var(--amber-text);font-size:11.5px;line-height:1.65">${pv.warnings.map(w => `<li>${App.esc(w)}</li>`).join("")}</ul>` : ""}
    `;
    document.getElementById("bk-restore-sec-wrap").hidden = !pv.includes_secrets;
    if (!pv.includes_secrets) document.getElementById("bk-restore-secrets").checked = false;
    document.getElementById("bk-restore-btn").disabled = false;
  } catch (err) {
    box.innerHTML = `<span style="color:var(--danger-text)">文件无效：${App.esc(err.message)}</span>`;
  }
}

async function doRestoreBackup() {
  if (!pendingBackupBundle) return;
  const btn = document.getElementById("bk-restore-btn");
  const msg = document.getElementById("bk-msg");
  const mode = document.querySelector('input[name="bk-mode"]:checked')?.value || "merge";
  const restoreSec = !!(pendingBackupPreview?.includes_secrets && document.getElementById("bk-restore-secrets").checked);
  btn.disabled = true;
  msg.textContent = "正在还原数据并重建触发实例…";
  try {
    const r = await req("backup/restore", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ bundle: pendingBackupBundle, mode, restore_secrets: restoreSec }),
    });
    const preserved = Number(r.preserved_sealed_capsules || 0);
    const skippedSec = Number(r.skipped_unkeyed_capsules || 0);
    const safetyParts = [];
    if (preserved > 0) safetyParts.push(`已保护保留当前已封存寄语 ${preserved} 封`);
    if (r.current_secrets_kept) safetyParts.push(r.restored_secrets ? "当前原有凭据键未被清空" : "当前凭据未被清空");
    msg.textContent = `还原成功：恢复事项 ${r.counts?.items || 0} 条、渠道 ${r.counts?.channels || 0} 个、模板 ${r.counts?.templates || 0} 个`
      + `；已拦截 ${r.skipped_past_reminders || 0} 条历史过期提醒补发。${safetyParts.length ? "；" + safetyParts.join("，") : ""}`
      + "。还原前已自动留存安全快照（手动备份与自动快照各保留最近 3 份）。";
    await refresh();
    await loadBackupSnapshots();
    if (skippedSec > 0) {
      const warn = document.createElement("div");
      warn.style.cssText = "margin-top:6px;font-weight:700;color:var(--danger-text)";
      warn.textContent = `注意：有 ${skippedSec} 封已封存寄语因缺少匹配密钥被安全跳过，未写入数据库。`;
      msg.appendChild(warn);
      toast(`还原完成，${skippedSec} 封缺密钥寄语被安全跳过`);
    } else {
      toast("备份还原完成");
    }
  } catch (err) {
    msg.textContent = "还原失败：" + err.message;
  } finally {
    btn.disabled = false;
  }
}

// ---------- 设置弹窗：用户管理（仅管理员） ----------

async function loadAdminUsers() {
  try {
    const cfg = await req("auth/config");
    document.getElementById("adm-allow-reg").checked = cfg.allow_registration !== false;
    const r = await req("auth/users");
    const box = document.getElementById("adm-user-list");
    box.innerHTML = (r.users || []).map(u => {
      const badges = [
        u.auth_type === "trim" ? "飞牛免登录" : "本地账号",
        u.is_admin ? "管理员" : "普通用户",
        u.legacy_owner ? "主空间" : "",
        u.disabled ? "已停用" : "",
      ].filter(Boolean).map(b => `<span class="f-chip ${b === "已停用" ? "statutory" : "observance"}" style="font-size:10px;padding:1px 6px">${b}</span>`).join(" ");
      const self = state.user && state.user.id === u.id;
      return `<div class="adm-user-row" data-u-row="${App.esc(u.id)}">
        <div class="adm-user-main">
          <div><b>${App.esc(u.display_name || u.username)}</b> <span class="hint">@${App.esc(u.username)}</span><div style="margin-top:4px">${badges}</div></div>
          <div class="hint" style="font-size:11px">最近登录：${App.esc(shortTime(u.last_login_at) || "从未")}</div>
        </div>
        <div class="adm-user-ops">
          <button type="button" class="secondary small-btn" data-u-toggle="${App.esc(u.id)}" data-next-disabled="${u.disabled ? "0" : "1"}" ${self && !u.disabled ? "disabled" : ""}>${u.disabled ? "启用账号" : "停用账号"}</button>
          <button type="button" class="secondary small-btn" data-u-admin="${App.esc(u.id)}" data-next-admin="${u.is_admin ? "0" : "1"}">${u.is_admin ? "取消管理员" : "设为管理员"}</button>
          ${u.auth_type === "local" ? `<button type="button" class="secondary small-btn" data-u-pwtoggle="${App.esc(u.id)}">重置密码</button>` : ""}
        </div>
        <div class="pw-reset-wrap" id="pw-reset-${App.esc(u.id)}" hidden>
          <input type="password" placeholder="输入新密码（至少 6 位）" autocomplete="new-password" />
          <button type="button" class="primary small-btn" data-u-pwdo="${App.esc(u.id)}">确认重置</button>
        </div>
      </div>`;
    }).join("");
  } catch (err) {
    document.getElementById("adm-user-list").innerHTML = `<p class="hint">加载用户失败：${App.esc(err.message)}</p>`;
  }
}

async function handleAdminUserAction(e) {
  const tgl = e.target.closest("[data-u-toggle]");
  const adm = e.target.closest("[data-u-admin]");
  const pwT = e.target.closest("[data-u-pwtoggle]");
  const pwDo = e.target.closest("[data-u-pwdo]");
  try {
    if (tgl) {
      tgl.disabled = true;
      await req("auth/users/" + encodeURIComponent(tgl.dataset.uToggle), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ disabled: tgl.dataset.nextDisabled === "1" }),
      });
      toast("已更新账号状态");
      await loadAdminUsers();
    } else if (adm) {
      adm.disabled = true;
      await req("auth/users/" + encodeURIComponent(adm.dataset.uAdmin), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ is_admin: adm.dataset.nextAdmin === "1" }),
      });
      toast("已更新管理员权限");
      await loadAdminUsers();
    } else if (pwT) {
      const row = document.getElementById("pw-reset-" + pwT.dataset.uPwtoggle);
      if (row) {
        row.hidden = !row.hidden;
        if (!lgTouch()) row.querySelector("input")?.focus();
        else lgBlurTextFocus();
      }
    } else if (pwDo) {
      const row = document.getElementById("pw-reset-" + pwDo.dataset.uPwdo);
      const pw = row?.querySelector("input")?.value || "";
      await req("auth/users/" + encodeURIComponent(pwDo.dataset.uPwdo), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reset_password: pw }),
      });
      toast("密码已重置，该用户需用新密码登录");
      await loadAdminUsers();
    }
  } catch (err) {
    toast(err.message);
    await loadAdminUsers();
  }
}

// ---------- 设置弹窗总控 ----------

function switchSettingsTab(tab) {
  const isAdmin = !!(state.user && state.user.is_admin);
  // 飞牛网关模式下账号由飞牛统一识别，无需在应用内做用户管理，隐藏该入口
  const isTrim = !!(state.user && state.user.auth_type === "trim");
  const showUsersTab = isAdmin && !isTrim;
  const panels = ["prefs", "channels", "account", "backup", "users"];
  if (!panels.includes(tab) || (tab === "users" && !showUsersTab)) tab = "prefs";
  document.getElementById("set-nav-users").hidden = !showUsersTab;
  document.querySelectorAll("#settings-nav button[data-set-tab]").forEach(b => b.classList.toggle("active", b.dataset.setTab === tab));
  for (const k of panels) {
    document.getElementById("set-panel-" + k).hidden = k !== tab;
  }
  const scroller = document.querySelector(".settings-scroll");
  if (scroller) scroller.scrollTop = 0;
  if (tab === "users") loadAdminUsers();
  if (tab === "channels") {
    renderChannels();
    renderSmtps();
  }
  if (tab === "backup") loadBackupSnapshots();
}

function openSettings(tab = "prefs") {
  fillPrefsForm(state.prefs || {});
  const dMsg = document.getElementById("default-channel-msg");
  if (dMsg) dMsg.textContent = "";
  applyDockVisualVars(state.prefs || {});
  const mode = (state.user && state.user.auth_type === "trim") ? "trim_sso" : "local";
  renderAccountPanel(state.user, mode);
  if (state.prefs && Array.isArray(state.notice_years)) {
    document.getElementById("set-notice-years-hint").textContent =
      `放假调休依据国务院办公厅通知，已收录 ${state.notice_years.join("、")} 年官方安排；未公布年份只标节日名，不臆测调休。`;
  }
  switchSettingsTab(tab);
  document.getElementById("settings-modal").hidden = false;
}

function bindDefaultChannelCard() {
  const btn = document.getElementById("save-default-channel");
  if (!btn) return;
  btn.addEventListener("click", async () => {
    const msg = document.getElementById("default-channel-msg");
    const cid = document.getElementById("set-default-channel").value || "";
    const chk = document.getElementById("set-lifecycle-notify");
    try {
      const r = await req("prefs", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ default_channel_id: cid, lifecycle_notify: !!(chk && chk.checked) }),
      });
      state.prefs = r.prefs;
      toast("全局默认渠道已保存");
      await refresh();
      const msgNow = document.getElementById("default-channel-msg");
      msgNow.textContent = cid
        ? "已保存：未指定渠道的事项与推送将默认走该渠道，待发实例已按新默认重建。"
        : "已保存：未设置全局默认渠道，未指定渠道的事项仍发到所有启用渠道。";
      msgNow.classList.add("ok");
    } catch (err) {
      msg.textContent = err.message;
      msg.classList.remove("ok");
    }
  });
}
function bindSettingsModal() {
  bindDefaultChannelCard();
  document.getElementById("settings-btn").addEventListener("click", () => openSettings("prefs"));
  document.getElementById("user-chip").addEventListener("click", () => openSettings("account"));
  document.querySelectorAll("#settings-nav button[data-set-tab]").forEach(b => {
    b.addEventListener("click", () => switchSettingsTab(b.dataset.setTab));
  });
  document.getElementById("settings-modal").addEventListener("click", e => {
    if (e.target.closest("[data-close-modal]")) applyDockVisualVars(state.prefs || {});
  });

  for (const id of ["set-dock-col-op", "set-dock-exp-op"]) {
    document.getElementById(id).addEventListener("input", livePreviewDockAlphaFromForm);
  }
  document.getElementById("prefs-save").addEventListener("click", async () => {
    const msg = document.getElementById("prefs-msg");
    try {
      const r = await req("prefs", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(collectPrefsFromForm()),
      });
      state.prefs = r.prefs;
      applyDockVisualVars(state.prefs);
      applyDockDefaultFromPrefs();
      if (window.App && App.renderCalendar) await App.renderCalendar();
      msg.textContent = "已保存并生效；下次进入应用也会按此偏好显示。";
      toast("偏好设置已保存");
    } catch (err) {
      msg.textContent = err.message;
    }
  });
  const resetCardBtns = ["reset-prefs-btn", "reset-templates-btn", "reset-kinds-btn"].map(id => document.getElementById(id));
  const runResetAction = async action => {
    resetCardBtns.forEach(b => { if (b) b.disabled = true; });
    try { await action(); } finally { resetCardBtns.forEach(b => { if (b) b.disabled = false; }); }
  };
  const showResetMsg = (text, ok) => {
    const el = document.getElementById("reset-msg");
    el.textContent = text;
    el.classList.toggle("ok", !!ok);
  };
  document.getElementById("reset-prefs-btn").addEventListener("click", e => {
    armAction(e.currentTarget, "确认恢复默认偏好？", () => runResetAction(async () => {
      try {
        const r = await req("prefs", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            dock_default: "auto", dock_collapsed_opacity: 0.10, dock_expanded_opacity: 0.88,
            cal_show_lunar: true, cal_show_holiday_badge: true, cal_show_memorial: true,
          }),
        });
        state.prefs = r.prefs;
        setSkin(window.PapercraneSkins.DEFAULT_SKIN);
        fillPrefsForm(state.prefs);
        applyDockVisualVars(state.prefs);
        applyDockDefaultFromPrefs();
        renderSkinOptions();
        if (document.getElementById("tab-calendar")?.classList.contains("active") && window.App && App.renderCalendar) {
          await App.renderCalendar();
        }
        showResetMsg("已恢复默认偏好与皮肤（保留日子自定义排序）", true);
        toast("已恢复默认偏好与皮肤");
      } catch (err) {
        showResetMsg("恢复失败：" + err.message, false);
      }
    }));
  });
  document.getElementById("reset-templates-btn").addEventListener("click", e => {
    armAction(e.currentTarget, "确认重置内置模板？", () => runResetAction(async () => {
      try {
        await req("templates/reset-builtin", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
        });
        await refresh();
        showResetMsg("内置模板已恢复出厂内容（自建模板保留）", true);
        toast("内置模板已恢复出厂内容（自建模板保留）");
      } catch (err) {
        showResetMsg("重置失败：" + err.message, false);
      }
    }));
  });
  document.getElementById("reset-kinds-btn").addEventListener("click", e => {
    armAction(e.currentTarget, "确认重置内置类型？", () => runResetAction(async () => {
      try {
        await req("kinds/reset-builtin", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
        });
        await refresh();
        showResetMsg("内置事项类型已恢复默认", true);
        toast("内置事项类型已恢复默认");
      } catch (err) {
        showResetMsg("重置失败：" + err.message, false);
      }
    }));
  });

  document.getElementById("pw-form").addEventListener("submit", async e => {
    e.preventDefault();
    const msg = document.getElementById("pw-msg");
    const p1 = document.getElementById("pw-new").value;
    const p2 = document.getElementById("pw-new2").value;
    if (p1 !== p2) { msg.textContent = "两次输入的新密码不一致"; return; }
    try {
      await req("auth/password", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ old_password: document.getElementById("pw-old").value, new_password: p1 }),
      });
      document.getElementById("pw-old").value = "";
      document.getElementById("pw-new").value = "";
      document.getElementById("pw-new2").value = "";
      msg.textContent = "密码已修改，该账号的其他登录会话已自动退出。";
      toast("密码已修改");
    } catch (err) {
      msg.textContent = err.message;
    }
  });
  document.getElementById("auth-logout-btn").addEventListener("click", async () => {
    try { await req("auth/logout", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }); } catch (_) {}
    window.__pcAuthed = false;
    location.reload();
  });

  // 备份
  const syncBkSecretHints = () => {
    const inc = backupIncludeSecrets();
    document.getElementById("bk-sec-warn").hidden = !inc;
    document.getElementById("bk-no-sec-hint").hidden = inc;
  };
  document.getElementById("bk-inc-secrets").addEventListener("change", syncBkSecretHints);
  syncBkSecretHints();
  document.getElementById("bk-local-btn").addEventListener("click", createLocalBackup);
  document.getElementById("bk-pick-file").addEventListener("click", () => document.getElementById("bk-file").click());
  document.getElementById("bk-file").addEventListener("change", e => {
    handleBackupFile(e.target.files && e.target.files[0]);
    e.target.value = "";
  });
  document.getElementById("bk-restore-btn").addEventListener("click", e => {
    const btn = e.currentTarget;
    const mode = document.querySelector('input[name="bk-mode"]:checked')?.value || "merge";
    armAction(btn, mode === "overwrite" ? "确认覆盖还原当前空间？" : "确认合并还原到当前空间？", doRestoreBackup);
  });
  document.getElementById("bk-snapshots").addEventListener("click", e => {
    const expBtn = e.target.closest("[data-snap-export]");
    if (expBtn) {
      exportSnapshotByName(expBtn.dataset.snapExport);
      return;
    }
    const btn = e.target.closest("[data-snap-restore]");
    if (!btn) return;
    const name = String(btn.dataset.snapRestore || "");
    const cached = snapshotCacheByName.get(name);
    const hasSec = btn.dataset.snapSec !== undefined ? btn.dataset.snapSec === "1" : !!(cached && cached.includes_secrets);
    armAction(btn, hasSec ? "确认覆盖回滚？（已自动留存现状）" : "确认回滚（保留当前凭据/寄语）？", async () => {
      try {
        const r = await req("backup/restore-snapshot", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name }),
        });
        await refresh();
        await loadBackupSnapshots();
        const skippedSec = Number(r.skipped_unkeyed_capsules || 0);
        const baseText = hasSec ? "已从本地备份回滚" : "已回滚（保留了当前凭据与已封存寄语）";
        toast(skippedSec > 0 ? `${baseText}；${skippedSec} 封缺密钥寄语被安全跳过` : baseText);
      } catch (err) {
        toast("回滚失败：" + err.message);
      }
    });
  });

  // 用户管理（事件委托只绑一次）
  document.getElementById("adm-user-list").addEventListener("click", handleAdminUserAction);
  document.getElementById("adm-allow-reg").addEventListener("change", async e => {
    try {
      await req("auth/settings", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ allow_registration: e.target.checked }),
      });
      lastAuthConfig.allow_registration = e.target.checked;
      toast(e.target.checked ? "已允许新用户注册" : "已关闭开放注册");
    } catch (err) {
      e.target.checked = !e.target.checked;
      toast(err.message);
    }
  });
}

// ---------- 玻璃下拉：自绘 select 弹出列表（保留原生 select 与 change 事件，仅替换弹出的系统菜单） ----------
let lgSelMenu = null;
let lgSelTarget = null;
let lgSelIndex = -1;
let lgRepositionTimer = null;

function repositionOpenLgPops() {
  if (lgSelMenu && !lgSelMenu.hidden && lgSelTarget?.isConnected) placeGlassSelectMenu(lgSelTarget);
  if (lgTimePop && !lgTimePop.hidden && lgTimeTarget?.isConnected) placeLgPop(lgTimePop, lgTimeTarget, 212);
  if (lgDatePop && !lgDatePop.hidden && lgDateTarget?.isConnected) placeLgPop(lgDatePop, lgDateTarget, 284);
  if (lgColorPop && !lgColorPop.hidden && lgColorTarget?.isConnected) placeLgPop(lgColorPop, lgColorTarget, 248);
}

function scheduleLgPopReposition() {
  clearTimeout(lgRepositionTimer);
  lgRepositionTimer = setTimeout(repositionOpenLgPops, 60);
}

function initGlassSelects() {
  if (document.getElementById("lg-select-menu")) return;
  const menu = document.createElement("div");
  menu.id = "lg-select-menu";
  menu.className = "lg-select-menu";
  menu.setAttribute("role", "listbox");
  menu.hidden = true;
  document.body.appendChild(menu);
  lgSelMenu = menu;
  // 保持焦点留在 select 上，点击选项不抢焦点
  menu.addEventListener("mousedown", e => e.preventDefault());
  document.querySelectorAll("select").forEach(sel => {
    if (sel.dataset.lgSelectBound === "1") return;
    sel.dataset.lgSelectBound = "1";
    sel.addEventListener("mousedown", e => {
      sel._lgFromMouse = true;
      e.preventDefault();
      if (lgSelTarget === sel && lgSelMenu && !lgSelMenu.hidden) { closeGlassSelect(); return; }
      focusGlassSelect(sel);
      openGlassSelect(sel);
    });
    sel.addEventListener("click", e => {
      if (sel._lgFromMouse) { sel._lgFromMouse = false; return; }
      // 键盘 / label 触发的合成点击
      e.preventDefault();
      if (lgSelTarget === sel && lgSelMenu && !lgSelMenu.hidden) { closeGlassSelect(); return; }
      focusGlassSelect(sel);
      openGlassSelect(sel);
    });
    sel.addEventListener("keydown", e => {
      const open = lgSelTarget === sel && lgSelMenu && !lgSelMenu.hidden;
      if (open) {
        if (e.key === "ArrowDown") { e.preventDefault(); moveGlassSelect(1); }
        else if (e.key === "ArrowUp") { e.preventDefault(); moveGlassSelect(-1); }
        else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); commitGlassSelect(); }
        else if (e.key === "Tab") { closeGlassSelect(); }
        else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeGlassSelect(); }
      } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        focusGlassSelect(sel);
        openGlassSelect(sel);
      }
    });
    sel.addEventListener("blur", e => { if (lgSelTarget === sel && !(e.relatedTarget && lgSelMenu && lgSelMenu.contains(e.relatedTarget))) closeGlassSelect(); });
  });
  document.addEventListener("mousedown", e => {
    if (!lgSelMenu || lgSelMenu.hidden) return;
    if (e.target === lgSelTarget || lgSelMenu.contains(e.target)) return;
    closeGlassSelect();
  }, true);
  window.addEventListener("scroll", e => {
    if (!lgSelMenu || lgSelMenu.hidden) return;
    const t = e.target;
    if (t && t.nodeType === 1 && t.closest && t.closest(".lg-select-menu")) return;
    if (lgTouch()) { if (lgSelTarget) placeGlassSelectMenu(lgSelTarget); return; }
    closeGlassSelect();
  }, true);
}

function focusGlassSelect(sel) {
  if (lgTouch()) { lgBlurTextFocus(); return; }
  try { sel.focus({ preventScroll: true }); } catch (_) { sel.focus(); }
}

function openGlassSelect(sel) {
  if (!lgSelMenu || sel.disabled) return;
  lgSelTarget = sel;
  lgSelIndex = Math.max(0, sel.selectedIndex);
  lgSelMenu.replaceChildren();
  [...sel.options].forEach((o, i) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "lg-select-option" + (o.disabled ? " is-disabled" : "") + (i === sel.selectedIndex ? " is-selected" : "");
    btn.setAttribute("role", "option");
    btn.setAttribute("aria-selected", i === sel.selectedIndex ? "true" : "false");
    btn.dataset.index = String(i);
    btn.disabled = o.disabled;
    btn.textContent = o.textContent;
    btn.addEventListener("click", e => {
      e.preventDefault();
      e.stopPropagation();
      chooseGlassOption(i);
    });
    lgSelMenu.appendChild(btn);
  });
  lgSelMenu.hidden = false;
  placeGlassSelectMenu(sel);
  sel.setAttribute("aria-expanded", "true");
  syncGlassActive();
  scrollGlassActive();
}

function placeGlassSelectMenu(sel) {
  if (!lgSelMenu || !sel) return;
  const r = sel.getBoundingClientRect();
  const width = Math.min(Math.max(r.width, 176), 420);
  placeLgPop(lgSelMenu, sel, width, 320);
}

function syncGlassActive() {
  if (!lgSelMenu) return;
  [...lgSelMenu.children].forEach((el, i) => el.classList.toggle("is-active", i === lgSelIndex));
}

function scrollGlassActive() {
  if (!lgSelMenu) return;
  const el = lgSelMenu.children[lgSelIndex];
  if (!el) return;
  const top = el.offsetTop, bottom = top + el.offsetHeight;
  if (top < lgSelMenu.scrollTop) lgSelMenu.scrollTop = top - 6;
  else if (bottom > lgSelMenu.scrollTop + lgSelMenu.clientHeight) lgSelMenu.scrollTop = bottom - lgSelMenu.clientHeight + 6;
}

function moveGlassSelect(dir) {
  if (!lgSelMenu || !lgSelTarget) return;
  const opts = [...lgSelMenu.children];
  if (!opts.length) return;
  let i = lgSelIndex;
  for (let n = 0; n < opts.length; n++) {
    i = (i + dir + opts.length) % opts.length;
    if (!opts[i].disabled) break;
  }
  lgSelIndex = i;
  syncGlassActive();
  scrollGlassActive();
}

function commitGlassSelect() {
  if (lgSelIndex >= 0) chooseGlassOption(lgSelIndex);
}

function chooseGlassOption(i) {
  const sel = lgSelTarget;
  if (!sel) return;
  if (sel.selectedIndex !== i) {
    sel.selectedIndex = i;
    sel.dispatchEvent(new Event("input", { bubbles: true }));
    sel.dispatchEvent(new Event("change", { bubbles: true }));
  }
  closeGlassSelect();
  focusGlassSelect(sel);
}

function closeGlassSelect() {
  if (!lgSelMenu) return;
  if (lgSelTarget) lgSelTarget.removeAttribute("aria-expanded");
  lgSelMenu.hidden = true;
  lgSelTarget = null;
  lgSelIndex = -1;
}

// ---------- 玻璃原生控件替换：时间 / 日期 / 颜色选择器 + 站内确认框 ----------
const LG_PICKER_COLORS = [
  "#ef4444", "#f97316", "#f59e0b", "#eab308", "#84cc16", "#22c55e",
  "#10b981", "#14b8a6", "#06b6d4", "#0ea5e9", "#3b82f6", "#6366f1",
  "#8b5cf6", "#a855f7", "#d946ef", "#ec4899", "#f43f5e", "#64748b",
  "#94a3b8", "#cbd5e1", "#ffffff", "#0f172a", "#1e293b", "#7c2d12",
];
let lgTimeTarget = null, lgTimePop = null;
let lgDateTarget = null, lgDatePop = null, lgDateY = 0, lgDateM = 0;
let lgDateView = "day", lgDateYearPageStart = 0;
let lgColorTarget = null, lgColorPop = null;
let lgPickerDocBound = false;

function lgPad2(n) { return String(n).padStart(2, "0"); }
// 触屏下收起当前输入框焦点（触发 blur 以收起软键盘，不点击任何其它元素）
function lgBlurTextFocus() {
  try {
    const a = document.activeElement;
    if (a && a !== document.body && (a.tagName === "INPUT" || a.tagName === "TEXTAREA" || a.tagName === "SELECT" || a.isContentEditable)) a.blur();
  } catch (_) {}
}
// 触屏设备（手机/平板）：整块输入框点击都打开自绘选择器，避免系统原生时间/日期面板抢走
function lgTouch() {
  try {
    if (window.matchMedia("(hover: none) and (pointer: coarse)").matches) return true;
    return window.innerWidth <= 820 && (navigator.maxTouchPoints || 0) > 0;
  } catch (_) { return false; }
}
function lgFmtDate(d) { return `${d.getFullYear()}-${lgPad2(d.getMonth() + 1)}-${lgPad2(d.getDate())}`; }

function setLgValue(inp, val) {
  if (!inp || inp.value === val) return;
  inp.value = val;
  inp.dispatchEvent(new Event("input", { bubbles: true }));
  inp.dispatchEvent(new Event("change", { bubbles: true }));
}

function initGlassPickers() {
  document.querySelectorAll('input[type="time"]').forEach(inp => {
    if (inp.dataset.lgPickerBound === "1") return;
    inp.dataset.lgPickerBound = "1";
    inp.addEventListener("mousedown", e => {
      e.preventDefault();
      openGlassTime(inp);
    });
    inp.addEventListener("click", e => {
      e.preventDefault();
      if (lgTimeTarget !== inp) openGlassTime(inp);
    });
  });
  document.querySelectorAll('input[type="date"]').forEach(inp => {
    if (inp.dataset.lgPickerBound === "1") return;
    inp.dataset.lgPickerBound = "1";
    inp.addEventListener("mousedown", e => {
      e.preventDefault();
      openGlassDate(inp);
    });
    inp.addEventListener("click", e => {
      e.preventDefault();
      if (lgDateTarget !== inp) openGlassDate(inp);
    });
  });
  document.querySelectorAll('input[type="color"]').forEach(inp => {
    if (inp.dataset.lgPickerBound === "1") return;
    inp.dataset.lgPickerBound = "1";
    inp.addEventListener("mousedown", e => { e.preventDefault(); openGlassColor(inp); });
    inp.addEventListener("click", e => { e.preventDefault(); if (lgColorTarget !== inp) openGlassColor(inp); });
  });
  if (lgPickerDocBound) return;
  lgPickerDocBound = true;
  document.addEventListener("mousedown", e => {
    if (lgTimePop && !lgTimePop.hidden && e.target !== lgTimeTarget && !lgTimePop.contains(e.target)) closeGlassTime();
    if (lgDatePop && !lgDatePop.hidden && e.target !== lgDateTarget && !lgDatePop.contains(e.target)) closeGlassDate();
    if (lgColorPop && !lgColorPop.hidden && e.target !== lgColorTarget && !lgColorPop.contains(e.target)) closeGlassColor();
  }, true);
  document.addEventListener("touchstart", e => {
    if (!lgTouch()) return;
    const t = e.target;
    const active = document.activeElement;
    if (!active || active === document.body || !t || !t.closest) return;
    if (!/^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName) && !active.isContentEditable) return;
    // 点在输入框内部或自绘弹层内部时不干预（弹层内滚动/选值不受影响）
    if (t.closest("input, textarea, select, label, [contenteditable='true'], .lg-select-menu, .lg-picker-menu")) return;
    try { active.blur(); } catch (_) {}
  }, { capture: true, passive: true });
  document.addEventListener("touchstart", e => {
    const t = e.target;
    if (lgTimePop && !lgTimePop.hidden && t !== lgTimeTarget && !lgTimePop.contains(t)) closeGlassTime();
    if (lgDatePop && !lgDatePop.hidden && t !== lgDateTarget && !lgDatePop.contains(t)) closeGlassDate();
    if (lgColorPop && !lgColorPop.hidden && t !== lgColorTarget && !lgColorPop.contains(t)) closeGlassColor();
    if (lgSelMenu && !lgSelMenu.hidden && t !== lgSelTarget && !lgSelMenu.contains(t)) closeGlassSelect();
  }, true);
  const closeAll = () => { closeGlassTime(); closeGlassDate(); closeGlassColor(); };
  window.addEventListener("scroll", e => {
    const t = e.target;
    // 选择器内部滚动（小时/分钟列）不触发关闭
    if (t && t.nodeType === 1 && t.closest && t.closest(".lg-picker-menu, .lg-select-menu")) return;
    if ((lgTimePop && !lgTimePop.hidden) || (lgDatePop && !lgDatePop.hidden) || (lgColorPop && !lgColorPop.hidden)) {
      if (lgTouch()) repositionOpenLgPops();
      else closeAll();
    }
  }, true);
  window.addEventListener("resize", scheduleLgPopReposition);
  window.addEventListener("orientationchange", scheduleLgPopReposition);
}

function ensureLgPop(kind) {
  const id = "lg-" + kind + "-menu";
  let pop = document.getElementById(id);
  if (!pop) {
    pop = document.createElement("div");
    pop.id = id;
    pop.className = "lg-select-menu lg-picker-menu lg-" + kind + "-menu";
    pop.hidden = true;
    document.body.appendChild(pop);
  }
  return pop;
}

function placeLgPop(pop, anchor, width, naturalCap = Infinity) {
  if (!pop || !anchor) return;
  const r = anchor.getBoundingClientRect();
  const pad = 8, gap = 6;
  const vw = window.innerWidth, vh = window.innerHeight;
  const w = Math.min(width, vw - pad * 2);
  pop.style.width = w + "px";
  pop.style.left = Math.round(Math.min(Math.max(pad, r.left), vw - w - pad)) + "px";
  pop.style.maxHeight = "";
  pop.style.overflowY = "auto";
  pop.style.overscrollBehavior = "contain";

  // 先按自然内容高度测量，再依据上下两侧较大的可用空间压高并内部滚动。
  const naturalHeight = Math.min(pop.offsetHeight, naturalCap);
  const availBelow = Math.max(0, vh - pad - r.bottom - gap);
  const availAbove = Math.max(0, r.top - pad - gap);
  const maxHeight = Math.max(0, Math.min(naturalHeight, Math.max(availBelow, availAbove), vh - pad * 2));
  pop.style.maxHeight = maxHeight + "px";
  const mh = pop.offsetHeight;
  const below = naturalHeight <= availBelow || availBelow >= availAbove;
  let top = below ? r.bottom + gap : r.top - mh - gap;
  top = Math.min(Math.max(pad, top), Math.max(pad, vh - pad - mh));
  pop.style.top = Math.round(top) + "px";
}

function scrollColTo(col, el) {
  if (!col || !el) return;
  const top = el.offsetTop, bottom = top + el.offsetHeight;
  if (top < col.scrollTop) col.scrollTop = top - 6;
  else if (bottom > col.scrollTop + col.clientHeight) col.scrollTop = bottom - col.clientHeight + 6;
}

/* ---- 时间选择 ---- */
function openGlassTime(inp) {
  if (inp.disabled || inp.readOnly) return;
  if (lgTouch()) lgBlurTextFocus();
  closeGlassDate(); closeGlassColor();
  lgTimePop = ensureLgPop("time");
  lgTimeTarget = inp;
  const raw = /^\d{1,2}:\d{2}/.test(inp.value || "") ? inp.value.slice(0, 5) : "09:00";
  const parts = raw.split(":").map(Number);
  const hh = isNaN(parts[0]) ? 0 : Math.min(23, Math.max(0, parts[0]));
  const mm = isNaN(parts[1]) ? 0 : Math.min(59, Math.max(0, parts[1]));
  let hCells = "", mCells = "";
  for (let i = 0; i < 24; i++) hCells += `<button type="button" class="lg-time-cell${i === hh ? " is-sel" : ""}" data-unit="h" data-val="${i}">${lgPad2(i)}</button>`;
  for (let i = 0; i < 60; i++) mCells += `<button type="button" class="lg-time-cell${i === mm ? " is-sel" : ""}" data-unit="m" data-val="${i}">${lgPad2(i)}</button>`;
  lgTimePop.innerHTML = `<div class="lg-time-head"><span>选择时间</span><button type="button" class="lg-time-now">此刻</button></div>
    <div class="lg-time-body"><div class="lg-time-col" data-col="h">${hCells}</div><span class="lg-time-colon">:</span><div class="lg-time-col" data-col="m">${mCells}</div></div>`;
  if (!lgTimePop.dataset.bound) {
    lgTimePop.dataset.bound = "1";
    lgTimePop.addEventListener("mousedown", e => e.preventDefault());
    lgTimePop.addEventListener("click", e => {
      const btn = e.target.closest("button");
      const target = lgTimeTarget;
      if (!btn || !target) return;
      if (btn.classList.contains("lg-time-now")) {
        const d = new Date();
        setLgValue(target, `${lgPad2(d.getHours())}:${lgPad2(d.getMinutes())}`);
        closeGlassTime();
        if (!lgTouch()) { try { target.focus({ preventScroll: true }); } catch (_) {} }
        return;
      }
      const cell = btn.closest(".lg-time-cell");
      if (!cell) return;
      const cur = /^\d{1,2}:\d{2}/.test(target.value || "") ? target.value.slice(0, 5) : "09:00";
      const cp = cur.split(":").map(Number);
      const val = Number(cell.dataset.val);
      const next = cell.dataset.unit === "h" ? `${lgPad2(val)}:${lgPad2(cp[1] || 0)}` : `${lgPad2(cp[0] || 0)}:${lgPad2(val)}`;
      setLgValue(target, next);
      lgTimePop.querySelectorAll(`.lg-time-cell[data-unit="${cell.dataset.unit}"]`).forEach(x => x.classList.toggle("is-sel", x === cell));
      if (cell.dataset.unit === "m") {
        closeGlassTime();
        if (!lgTouch()) { try { target.focus({ preventScroll: true }); } catch (_) {} }
      }
    });
  }
  lgTimePop.hidden = false;
  placeLgPop(lgTimePop, inp, 212);
  if (lgTouch()) setTimeout(() => { if (lgTimeTarget === inp && lgTimePop && !lgTimePop.hidden) placeLgPop(lgTimePop, inp, 212); }, 360);
  scrollColTo(lgTimePop.querySelector('[data-col="h"]'), lgTimePop.querySelector('.lg-time-cell[data-unit="h"].is-sel'));
  scrollColTo(lgTimePop.querySelector('[data-col="m"]'), lgTimePop.querySelector('.lg-time-cell[data-unit="m"].is-sel'));
}
function closeGlassTime() { if (lgTimePop) lgTimePop.hidden = true; lgTimeTarget = null; }

/* ---- 日期选择 ---- */
function lgYearPageFor(y) { return y - 6; }
function commitLgYearInput(inp) {
  const raw = String(inp && inp.value || "").trim();
  const ok = /^\d{4}$/.test(raw) && Number(raw) >= 1900 && Number(raw) <= 2100;
  if (!ok) {
    if (inp) inp.value = String(lgDateY);
    return false;
  }
  lgDateY = Number(raw);
  lgDateView = "day";
  renderGlassDate();
  if (lgDatePop && lgDateTarget) placeLgPop(lgDatePop, lgDateTarget, 284);
  return true;
}
function openGlassDate(inp) {
  if (inp.disabled || inp.readOnly) return;
  if (lgTouch()) lgBlurTextFocus();
  closeGlassTime(); closeGlassColor();
  lgDatePop = ensureLgPop("date");
  lgDateTarget = inp;
  const v = /^\d{4}-\d{2}-\d{2}$/.test(inp.value || "") ? inp.value : "";
  const d = v ? new Date(v + "T00:00:00") : new Date();
  lgDateY = d.getFullYear();
  lgDateM = d.getMonth();
  lgDateView = "day";
  lgDateYearPageStart = lgYearPageFor(lgDateY);
  if (!lgDatePop.dataset.bound) {
    lgDatePop.dataset.bound = "1";
    lgDatePop.addEventListener("mousedown", e => {
      if (e.target && e.target.closest && e.target.closest(".lg-date-year-input")) return;
      e.preventDefault();
    });
    lgDatePop.addEventListener("keydown", e => {
      if (!e.target || !e.target.classList || !e.target.classList.contains("lg-date-year-input")) return;
      if (e.key === "Enter") {
        e.preventDefault();
        e.stopPropagation();
        commitLgYearInput(e.target);
      }
    });
    lgDatePop.addEventListener("focusout", e => {
      const inp2 = e.target;
      if (lgDateView !== "year" || !inp2 || !inp2.classList || !inp2.classList.contains("lg-date-year-input")) return;
      const raw = String(inp2.value || "").trim();
      if (/^\d{4}$/.test(raw) && Number(raw) >= 1900 && Number(raw) <= 2100) {
        lgDateY = Number(raw);
        inp2.value = String(lgDateY);
        lgDatePop.querySelectorAll(".lg-date-year-cell").forEach(b => {
          b.classList.toggle("is-sel", Number(b.dataset.year) === lgDateY);
        });
      } else {
        inp2.value = String(lgDateY);
      }
    });
    lgDatePop.addEventListener("click", e => {
      const target = lgDateTarget;
      if (!target) return;
      const viewBtn = e.target.closest("[data-lg-dview]");
      if (viewBtn) {
        const v = viewBtn.dataset.lgDview;
        if (v === "year") {
          if (lgDateView === "year") lgDateView = "day";
          else { lgDateView = "year"; lgDateYearPageStart = lgYearPageFor(lgDateY); }
        } else if (v === "month") {
          lgDateView = lgDateView === "month" ? "day" : "month";
        } else {
          lgDateView = "day";
        }
        renderGlassDate();
        placeLgPop(lgDatePop, target, 284);
        return;
      }
      const ynav = e.target.closest("[data-ynav]");
      if (ynav) {
        lgDateYearPageStart += Number(ynav.dataset.ynav);
        renderGlassDate();
        placeLgPop(lgDatePop, target, 284);
        return;
      }
      if (e.target.closest("[data-year-go]")) {
        const inp2 = lgDatePop.querySelector(".lg-date-year-input");
        if (inp2) commitLgYearInput(inp2);
        return;
      }
      if (e.target.closest("[data-year-now]")) {
        const curY = new Date().getFullYear();
        lgDateYearPageStart = lgYearPageFor(curY);
        lgDateY = curY;
        renderGlassDate();
        placeLgPop(lgDatePop, target, 284);
        return;
      }
      const yearCell = e.target.closest(".lg-date-year-cell");
      if (yearCell) {
        lgDateY = Number(yearCell.dataset.year);
        lgDateView = "day";
        renderGlassDate();
        placeLgPop(lgDatePop, target, 284);
        return;
      }
      const monthCell = e.target.closest(".lg-date-month-cell");
      if (monthCell) {
        lgDateM = Number(monthCell.dataset.month);
        lgDateView = "day";
        renderGlassDate();
        placeLgPop(lgDatePop, target, 284);
        return;
      }
      const navBtn = e.target.closest("[data-nav]");
      if (navBtn) {
        const nav = navBtn.dataset.nav;
        lgDateM += Number(nav);
        if (lgDateM < 0) { lgDateM = 11; lgDateY--; }
        else if (lgDateM > 11) { lgDateM = 0; lgDateY++; }
        renderGlassDate();
        placeLgPop(lgDatePop, target, 284);
        return;
      }
      if (e.target.closest(".lg-date-today")) {
        const t = new Date();
        const ds = lgFmtDate(t);
        const min = target.min || "", max = target.max || "";
        if (!((min && ds < min) || (max && ds > max))) {
          setLgValue(target, ds);
          closeGlassDate();
          if (!lgTouch()) { try { target.focus({ preventScroll: true }); } catch (_) {} }
        }
        return;
      }
      const day = e.target.closest(".lg-date-day");
      if (day && !day.disabled) {
        setLgValue(target, day.dataset.date);
        closeGlassDate();
        if (!lgTouch()) { try { target.focus({ preventScroll: true }); } catch (_) {} }
      }
    });
  }
  renderGlassDate();
  lgDatePop.hidden = false;
  placeLgPop(lgDatePop, inp, 284);
  if (lgTouch()) setTimeout(() => { if (lgDateTarget === inp && lgDatePop && !lgDatePop.hidden) placeLgPop(lgDatePop, inp, 284); }, 360);
}
function renderGlassDate() {
  const pop = lgDatePop, target = lgDateTarget;
  if (!pop || !target) return;
  const selVal = /^\d{4}-\d{2}-\d{2}$/.test(target.value || "") ? target.value : "";
  const now = new Date();
  const curY = now.getFullYear(), curM = now.getMonth();
  if (lgDateView === "year") {
    let yCells = "";
    for (let y = lgDateYearPageStart; y < lgDateYearPageStart + 12; y++) {
      const cls = ["lg-date-ym-cell", "lg-date-year-cell"];
      if (y === lgDateY) cls.push("is-sel");
      if (y === curY) cls.push("is-today");
      yCells += `<button type="button" class="${cls.join(" ")}" data-year="${y}">${y}</button>`;
    }
    pop.innerHTML = `<div class="lg-date-head">
        <button type="button" class="lg-date-nav" data-ynav="-12" aria-label="上12年">‹</button>
        <div class="lg-date-head-titles">
          <button type="button" class="lg-date-title lg-date-y-title" data-lg-dview="day" title="返回日历">${lgDateY}年</button>
          <button type="button" class="lg-date-title lg-date-range-title" data-lg-dview="day" title="返回日历">${lgDateYearPageStart}–${lgDateYearPageStart + 11}</button>
        </div>
        <button type="button" class="lg-date-nav" data-ynav="12" aria-label="下12年">›</button>
      </div>
      <div class="lg-date-year-bar">
        <input type="text" inputmode="numeric" pattern="[0-9]{4}" maxlength="4" class="lg-date-year-input" value="${lgDateY}" aria-label="输入年份" placeholder="1900-2100" autocomplete="off" />
        <button type="button" class="lg-date-year-btn lg-date-year-go" data-year-go="1">确定</button>
        <button type="button" class="lg-date-year-btn lg-date-year-now" data-year-now="1">今年</button>
      </div>
      <div class="lg-date-ym-grid lg-date-year-grid">${yCells}</div>
      <div class="lg-date-foot"><button type="button" class="lg-date-today">今天</button><button type="button" class="lg-date-back" data-lg-dview="day">返回日历</button></div>`;
    return;
  }
  if (lgDateView === "month") {
    let mCells = "";
    for (let m = 0; m < 12; m++) {
      const cls = ["lg-date-ym-cell", "lg-date-month-cell"];
      if (m === lgDateM) cls.push("is-sel");
      if (m === curM && lgDateY === curY) cls.push("is-today");
      mCells += `<button type="button" class="${cls.join(" ")}" data-month="${m}">${m + 1}月</button>`;
    }
    pop.innerHTML = `<div class="lg-date-head">
        <button type="button" class="lg-date-nav" data-nav="-1" aria-label="上个月">‹</button>
        <div class="lg-date-head-titles">
          <button type="button" class="lg-date-title lg-date-y-title" data-lg-dview="year" title="选择年份">${lgDateY}年</button>
          <button type="button" class="lg-date-title lg-date-m-title" data-lg-dview="month" title="返回日历">${lgDateM + 1}月</button>
        </div>
        <button type="button" class="lg-date-nav" data-nav="1" aria-label="下个月">›</button>
      </div>
      <div class="lg-date-ym-grid lg-date-month-grid">${mCells}</div>
      <div class="lg-date-foot"><button type="button" class="lg-date-today">今天</button><button type="button" class="lg-date-back" data-lg-dview="day">返回日历</button></div>`;
    return;
  }
  const min = target.min || "", max = target.max || "";
  const first = new Date(lgDateY, lgDateM, 1);
  const offset = (first.getDay() + 6) % 7;
  const daysInMonth = new Date(lgDateY, lgDateM + 1, 0).getDate();
  const prevDays = new Date(lgDateY, lgDateM, 0).getDate();
  const todayStr = lgFmtDate(now);
  let cells = "";
  for (let i = 0; i < 42; i++) {
    let y = lgDateY, m = lgDateM, d;
    const n = i - offset + 1;
    if (n < 1) { m = lgDateM - 1; d = prevDays + n; if (m < 0) { m = 11; y--; } }
    else if (n > daysInMonth) { m = lgDateM + 1; d = n - daysInMonth; if (m > 11) { m = 0; y++; } }
    else d = n;
    const ds = `${y}-${lgPad2(m + 1)}-${lgPad2(d)}`;
    const cls = ["lg-date-day"];
    if (n < 1 || n > daysInMonth) cls.push("is-other");
    if (ds === todayStr) cls.push("is-today");
    if (ds === selVal) cls.push("is-sel");
    const dis = (min && ds < min) || (max && ds > max);
    cells += `<button type="button" class="${cls.join(" ")}" data-date="${ds}"${dis ? " disabled" : ""}>${d}</button>`;
  }
  const wk = ["一", "二", "三", "四", "五", "六", "日"].map((w, i) => `<span${i >= 5 ? ' class="wk"' : ""}>${w}</span>`).join("");
  pop.innerHTML = `<div class="lg-date-head">
      <button type="button" class="lg-date-nav" data-nav="-1" aria-label="上个月">‹</button>
      <div class="lg-date-head-titles">
        <button type="button" class="lg-date-title lg-date-y-title" data-lg-dview="year" title="选择年份">${lgDateY}年</button>
        <button type="button" class="lg-date-title lg-date-m-title" data-lg-dview="month" title="选择月份">${lgDateM + 1}月</button>
      </div>
      <button type="button" class="lg-date-nav" data-nav="1" aria-label="下个月">›</button>
    </div>
    <div class="lg-date-week">${wk}</div>
    <div class="lg-date-grid">${cells}</div>
    <div class="lg-date-foot"><button type="button" class="lg-date-today">今天</button><span class="lg-date-hint">${selVal || "选择日期"}</span></div>`;
}
function closeGlassDate() { if (lgDatePop) lgDatePop.hidden = true; lgDateTarget = null; }

/* ---- 颜色选择 ---- */
function openGlassColor(inp) {
  if (inp.disabled) return;
  if (lgTouch()) lgBlurTextFocus();
  closeGlassTime(); closeGlassDate();
  lgColorPop = ensureLgPop("color");
  lgColorTarget = inp;
  const cur = String(inp.value || "").toLowerCase();
  lgColorPop.innerHTML = `<div class="lg-color-title"><span>选择颜色</span><span class="lg-color-cur">${cur || "#000000"}</span></div>
    <div class="lg-color-grid">${LG_PICKER_COLORS.map(c => `<button type="button" class="lg-color-swatch${c === cur ? " is-sel" : ""}" data-color="${c}" style="background-color:${c}" title="${c}" aria-label="${c}"></button>`).join("")}</div>`;
  if (!lgColorPop.dataset.bound) {
    lgColorPop.dataset.bound = "1";
    lgColorPop.addEventListener("mousedown", e => e.preventDefault());
    lgColorPop.addEventListener("click", e => {
      const sw = e.target.closest(".lg-color-swatch");
      if (!sw || !lgColorTarget) return;
      setLgValue(lgColorTarget, sw.dataset.color);
      const t = lgColorTarget;
      closeGlassColor();
      if (!lgTouch()) { try { t.focus({ preventScroll: true }); } catch (_) {} }
    });
  }
  lgColorPop.hidden = false;
  placeLgPop(lgColorPop, inp, 248);
}
function closeGlassColor() { if (lgColorPop) lgColorPop.hidden = true; lgColorTarget = null; }

// 统一关闭所有自绘弹层（下拉 / 时间 / 日期 / 颜色）；返回是否有弹层被关闭
function lgCloseAllPickers() {
  let had = false;
  if (lgTimePop && !lgTimePop.hidden) { closeGlassTime(); had = true; }
  if (lgDatePop && !lgDatePop.hidden) { closeGlassDate(); had = true; }
  if (lgColorPop && !lgColorPop.hidden) { closeGlassColor(); had = true; }
  if (lgSelMenu && !lgSelMenu.hidden) { closeGlassSelect(); had = true; }
  return had;
}
// Esc 分层关闭（捕获阶段最先执行）：任一自绘弹层打开时只关弹层、不连带关闭宿主弹窗；
// 站内确认框打开时交给确认框自己的监听处理 Esc / Enter
document.addEventListener("keydown", e => {
  if (e.key !== "Escape" || e.defaultPrevented) return;
  const cf = document.getElementById("pc-confirm");
  if (cf && !cf.hidden) return;
  if (lgCloseAllPickers()) { e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation(); }
}, true);

/* ---- 站内确认对话框（替代原生 confirm） ---- */
let pcConfirmResolve = null;
function askConfirm(message, opts = {}) {
  return new Promise(resolve => {
    let m = document.getElementById("pc-confirm");
    if (!m) {
      m = document.createElement("div");
      m.id = "pc-confirm";
      m.className = "modal pc-confirm";
      m.hidden = true;
      m.innerHTML = `<div class="modal-backdrop" data-pc-confirm="cancel"></div>
        <div class="modal-card pc-confirm-card" role="dialog" aria-modal="true" aria-labelledby="pc-confirm-title">
          <h2 id="pc-confirm-title"></h2>
          <p class="pc-confirm-msg" id="pc-confirm-msg"></p>
          <div class="actions pc-confirm-actions">
            <button type="button" class="secondary" data-pc-confirm="cancel"></button>
            <button type="button" class="primary" data-pc-confirm="ok"></button>
          </div>
        </div>`;
      document.body.appendChild(m);
      m.addEventListener("click", e => {
        const b = e.target.closest("[data-pc-confirm]");
        if (!b || !m.contains(b)) return;
        settlePcConfirm(b.dataset.pcConfirm === "ok");
      });
      document.addEventListener("keydown", e => {
        if (!m || m.hidden) return;
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); settlePcConfirm(false); }
        else if (e.key === "Enter") {
          const active = document.activeElement;
          const focusedBtn = active && m.contains(active) && active.matches('button[data-pc-confirm]') ? active : null;
          e.preventDefault();
          e.stopPropagation();
          settlePcConfirm(focusedBtn ? focusedBtn.dataset.pcConfirm === "ok" : true);
        }
      }, true);
    }
    m.querySelector("#pc-confirm-title").textContent = opts.title || "请确认";
    m.querySelector("#pc-confirm-msg").textContent = String(message || "");
    m.querySelector('button[data-pc-confirm="cancel"]').textContent = opts.cancelText || "取消";
    const okBtn = m.querySelector('button[data-pc-confirm="ok"]');
    okBtn.textContent = opts.okText || "确认";
    okBtn.classList.toggle("danger", !!opts.danger);
    if (pcConfirmResolve) { const prev = pcConfirmResolve; pcConfirmResolve = null; prev(false); }
    pcConfirmResolve = resolve;
    m.hidden = false;
    if (lgTouch()) lgBlurTextFocus();
    else { try { okBtn.focus({ preventScroll: true }); } catch (_) {} }
  });
}
function settlePcConfirm(ok) {
  const m = document.getElementById("pc-confirm");
  if (m) m.hidden = true;
  const r = pcConfirmResolve;
  pcConfirmResolve = null;
  if (r) r(ok);
}

// ---------- 弹窗返回键保护：所有静态/动态 .modal 共用一条可恢复的历史保护状态 ----------
function pcIsVisible(el) {
  if (!el || !el.isConnected || el.hidden) return false;
  const cs = getComputedStyle(el);
  return cs.display !== "none" && cs.visibility !== "hidden" && el.getClientRects().length > 0;
}
function pcVisibleModals() {
  return [...document.querySelectorAll(".modal")].filter(pcIsVisible);
}
function pcHasVisibleModal() {
  return [...document.querySelectorAll(".modal:not([hidden])")].some(pcIsVisible);
}
function pcHasVisiblePicker() {
  return [...document.querySelectorAll(".lg-select-menu:not([hidden]), .lg-picker-menu:not([hidden])")].some(pcIsVisible);
}

const PC_MODAL_HISTORY_KEY = "pcModal";
const pcModalHistoryToken = `${Date.now()}:${Math.random().toString(36).slice(2)}`;
const pcModalOpenStack = [];
const pcHistoryDrivenCloses = new Set();
let pcUiHistoryBackPending = false;

// 刷新页面后弹窗不会恢复，清除上一次会话遗留的保护标记，避免空白历史项。
try {
  if (history.state && history.state[PC_MODAL_HISTORY_KEY]) {
    const clean = { ...history.state };
    delete clean[PC_MODAL_HISTORY_KEY];
    history.replaceState(clean, "");
  }
} catch (_) {}

function pcHasModalGuard() {
  try { return history.state && history.state[PC_MODAL_HISTORY_KEY] === pcModalHistoryToken; }
  catch (_) { return false; }
}
function pcEnsureModalGuard() {
  if (pcHasModalGuard()) return;
  try {
    const next = history.state && typeof history.state === "object" ? { ...history.state } : {};
    next[PC_MODAL_HISTORY_KEY] = pcModalHistoryToken;
    history.pushState(next, "");
  } catch (_) {}
}
function pcRemoveModalGuardForUi() {
  if (pcUiHistoryBackPending || !pcHasModalGuard()) return;
  pcUiHistoryBackPending = true;
  try { history.back(); } catch (_) { pcUiHistoryBackPending = false; }
}
function pcTopVisibleModal() {
  for (let i = pcModalOpenStack.length - 1; i >= 0; i--) {
    if (pcIsVisible(pcModalOpenStack[i])) return pcModalOpenStack[i];
  }
  const visible = pcVisibleModals();
  return visible[visible.length - 1] || null;
}
function pcCloseModalFromHistory(modal) {
  if (!modal) return;
  pcHistoryDrivenCloses.add(modal);
  if (modal.id === "pc-confirm") { settlePcConfirm(false); return; }
  if (modal.id === "item-modal") { closeItemForm(); return; }
  if (modal.id === "tpl-modal") { closeTplEditor(); return; }
  if (modal.id === "capsule-modal") { closeCapsuleModal(); return; }
  if (modal.id === "counter-modal") { closeCounterForm(); return; }
  modal.hidden = true;
  if (modal.id === "settings-modal") applyDockVisualVars(state.prefs || {});
}
function pcSyncModalHistory(uiClosed) {
  const visible = pcVisibleModals();
  for (let i = pcModalOpenStack.length - 1; i >= 0; i--) {
    if (!pcIsVisible(pcModalOpenStack[i])) pcModalOpenStack.splice(i, 1);
  }
  visible.forEach(m => { if (!pcModalOpenStack.includes(m)) pcModalOpenStack.push(m); });
  if (visible.length) pcEnsureModalGuard();
  else if (uiClosed) pcRemoveModalGuardForUi();
}

const pcModalObserver = new MutationObserver(records => {
  let changed = false, uiClosed = false;
  const shown = m => {
    if (!pcIsVisible(m)) return;
    const at = pcModalOpenStack.indexOf(m);
    if (at >= 0) pcModalOpenStack.splice(at, 1);
    pcModalOpenStack.push(m);
    changed = true;
  };
  const hidden = m => {
    const at = pcModalOpenStack.indexOf(m);
    if (at >= 0) pcModalOpenStack.splice(at, 1);
    if (pcHistoryDrivenCloses.delete(m)) changed = true;
    else if (at >= 0 || m.hidden) { uiClosed = true; changed = true; }
  };
  for (const rec of records) {
    if (rec.type === "attributes") {
      const m = rec.target;
      if (!m.classList?.contains("modal")) continue;
      // attributeOldValue 为 null 表示本次从可见变为 hidden，反之表示由 hidden 打开。
      if (rec.oldValue === null) hidden(m);
      else shown(m);
    } else if (rec.type === "childList") {
      rec.addedNodes.forEach(node => {
        if (node.nodeType !== 1 || !node.matches?.(".modal")) return;
        pcModalObserver.observe(node, { attributes: true, attributeFilter: ["hidden"], attributeOldValue: true });
        shown(node);
      });
      rec.removedNodes.forEach(node => {
        if (node.nodeType === 1 && node.matches?.(".modal")) hidden(node);
      });
    }
  }
  if (changed) pcSyncModalHistory(uiClosed);
});
document.querySelectorAll(".modal").forEach(m => {
  pcModalObserver.observe(m, { attributes: true, attributeFilter: ["hidden"], attributeOldValue: true });
  if (pcIsVisible(m)) pcModalOpenStack.push(m);
});
pcModalObserver.observe(document.body, { childList: true });
if (pcModalOpenStack.length) pcEnsureModalGuard();

window.addEventListener("popstate", () => {
  // UI 主动关闭最后一个弹窗时，仅消费刚压入的保护项，不连带关闭新打开的弹窗。
  if (pcUiHistoryBackPending) {
    pcUiHistoryBackPending = false;
    if (pcVisibleModals().length) pcEnsureModalGuard();
    return;
  }
  if (pcHasVisiblePicker()) {
    lgCloseAllPickers();
    if (pcVisibleModals().length) pcEnsureModalGuard();
    return;
  }
  const top = pcTopVisibleModal();
  if (top) {
    pcCloseModalFromHistory(top);
    if (pcVisibleModals().length) pcEnsureModalGuard();
    return;
  }
  // 用户前进到已被 UI 清理的孤立保护项时，回到无保护的应用页，避免多按一次返回。
  if (pcHasModalGuard()) {
    pcUiHistoryBackPending = true;
    try { history.back(); } catch (_) { pcUiHistoryBackPending = false; }
  }
});

async function bootApp() {
  if (appBooted) return;
  appBooted = true;
  window.__pcAuthed = true;
  bindKindModal();
  bindTemplateGrid();
  bindTplEditor();
  bindTicker();
  bindCapsules();
  bindDaily();
  initCounterDock();
  bindCounters();
  initTheme();
  initSkin();
  initGlassSelects();
  initGlassPickers();
  initKindSelects();
  bindSettingsModal();
  bindOnboardingGuide();
  const initTab = document.querySelector(".tab.active")?.dataset.tab || "calendar";
  document.body.classList.toggle("tab-calendar-on", initTab === "calendar");
  document.body.classList.toggle("tab-templates-on", initTab === "templates");
  await refresh();
  applyDockDefaultFromPrefs();
  applyDockVisualVars(state.prefs || {});

  // 直达参数：?tab=channels 打开指定标签，?tab=channels&add=1 直接展开添加渠道，
  // ?new=1 或 ?new=2026-12-26 直接打开新建弹窗（便于书签/桌面入口）
  const qp = new URLSearchParams(location.search);
  const tab = qp.get("tab");
  if (tab === "channels") {
    openSettings("channels");
    if (qp.get("add")) openChannelForm(null);
  } else if (TABS.includes(tab)) {
    switchTab(tab);
  }
  const nv = qp.get("new");
  if (nv && nv !== "0") {
    const d = /^\d{4}-\d{2}-\d{2}$/.test(nv) ? nv : undefined;
    setTimeout(() => openItemForm(null, d), 40);
  }
}

// 顶栏滚动 scrim：滚动后给 body 挂 is-scrolled（高斯模糊皮肤底膜加厚）
(() => {
  let ticking = false;
  const sync = () => {
    ticking = false;
    const y = window.scrollY || document.documentElement.scrollTop || 0;
    document.body.classList.toggle("is-scrolled", y > 6);
  };
  const onScroll = () => { if (!ticking) { ticking = true; requestAnimationFrame(sync); } };
  window.addEventListener("scroll", onScroll, { passive: true });
  sync();
})();

bindAuthScreen();
(async () => {
  try {
    const me = await req("auth/me");
    lastAuthConfig = { allow_registration: me.allow_registration !== false, gateway: !!me.gateway };
    if (me.authenticated && me.user) {
      state.user = me.user;
      renderUserChip(me.user, me.mode);
      hideAuthScreen();
      await bootApp();
    } else {
      showAuthScreen(me);
    }
  } catch (err) {
    showAuthScreen({ error: "连接服务器失败：" + err.message });
  }
})();
