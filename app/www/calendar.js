/* 小纸鹤 · 日历模块（月 / 周 / 日 / 日程四视图，农历与拖拽改期） */

const HOUR_H = 52;
const cal = {
  view: localStorage.getItem("papercrane.view") || "month",
  anchor: new Date(),
  selected: null,
  weekStart: Number(localStorage.getItem("papercrane.weekstart") || 1),
  data: null,
  token: 0,
  sideTab: "day",
  sideData: null,
  sideToken: 0,
};

function dkey(d) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
function pdate(s) {
  const [y, m, d] = String(s).split("-").map(Number);
  return new Date(y, m - 1, d);
}
function addDays(d, n) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
}
function startOfWeek(d, weekStart) {
  const off = weekStart === 1 ? (d.getDay() + 6) % 7 : d.getDay();
  return addDays(d, -off);
}
function monthGridDates(anchor, weekStart) {
  const first = new Date(anchor.getFullYear(), anchor.getMonth(), 1);
  const start = startOfWeek(first, weekStart);
  return Array.from({ length: 42 }, (_, i) => addDays(start, i));
}
function rangeForView() {
  const a = cal.anchor;
  if (cal.view === "month") {
    const ds = monthGridDates(a, cal.weekStart);
    return { start: dkey(ds[0]), end: dkey(ds[41]) };
  }
  if (cal.view === "week") {
    const s = startOfWeek(a, cal.weekStart);
    return { start: dkey(s), end: dkey(addDays(s, 6)) };
  }
  if (cal.view === "day") return { start: dkey(a), end: dkey(a) };
  return { start: dkey(a), end: dkey(addDays(a, 29)) };
}
function titleForView() {
  const a = cal.anchor;
  if (cal.view === "month") return `${a.getFullYear()} 年 ${a.getMonth() + 1} 月`;
  if (cal.view === "day") {
    return `${a.getFullYear()} 年 ${a.getMonth() + 1} 月 ${a.getDate()} 日 · 星期${"日一二三四五六"[a.getDay()]}`;
  }
  if (cal.view === "agenda") {
    const e = addDays(a, 29);
    return `${a.getMonth() + 1}月${a.getDate()}日 – ${e.getMonth() + 1}月${e.getDate()}日 · 日程`;
  }
  const s = startOfWeek(a, cal.weekStart), e = addDays(s, 6);
  return `${s.getFullYear()} 年 ${s.getMonth() + 1}月${s.getDate()}日 – ${e.getMonth() + 1}月${e.getDate()}日`;
}
function calDay(dateStr) {
  return (cal.data?.days || []).find(d => d.date === dateStr);
}
function filterCalEvents(list) {
  const q = document.getElementById("cal-search").value.trim().toLowerCase();
  const kind = document.getElementById("cal-kind-filter").value;
  const ch = document.getElementById("cal-channel-filter").value;
  return (list || []).filter(ev =>
    (!q || (ev.title + " " + (ev.note || "")).toLowerCase().includes(q)) &&
    (!kind || ev.kind === kind) &&
    (!ch || (ev.channel_id || "") === ch)
  );
}
function visibleEvents() {
  return filterCalEvents(cal.data?.events || []);
}
function sideEvents() {
  return filterCalEvents(cal.sideData?.events || []);
}
function eventsByDate() {
  const map = {};
  for (const ev of visibleEvents()) (map[ev.date] ||= []).push(ev);
  for (const k of Object.keys(map)) {
    map[k].sort((a, b) => (-a.all_day + b.all_day) || a.time.localeCompare(b.time) || a.title.localeCompare(b.title));
  }
  return map;
}

let calInflightKey = "";
let calInflightPromise = null;

function renderCalendar() {
  const { start, end } = rangeForView();
  const cp = calPrefs();
  const key = `${cal.view}:${start}:${end}:${cp.cal_show_holiday_badge}:${cp.cal_show_memorial}:${cp.cal_show_lunar}`;
  // 单飞合并：启动或切页瞬间并发触发多次渲染时，共用同一个在途请求，不重复打接口
  if (calInflightPromise && calInflightKey === key) return calInflightPromise;
  const token = ++cal.token;
  const p = (async () => {
    document.getElementById("cal-title").textContent = titleForView();
    document.querySelectorAll("#cal-views button").forEach(b => b.classList.toggle("active", b.dataset.view === cal.view));
    try {
      const data = await App.req(`calendar?start=${start}&end=${end}`);
      if (token !== cal.token) return;
      cal.data = data;
      if (!cal.selected || cal.selected < start || cal.selected > end) {
        cal.selected = data.today >= start && data.today <= end ? data.today : start;
      }
      renderStage();
      await reloadSide();
    } catch (err) {
      // 过期请求失败时绝不覆盖已渲染成功的新视图
      if (token === cal.token) {
        document.getElementById("cal-stage").innerHTML = `<div class="empty">加载日历失败：${App.esc(err.message)}</div>`;
      }
    }
    if (window.App && App.syncWideDock) App.syncWideDock();
  })();
  calInflightKey = key;
  calInflightPromise = p;
  return p.finally(() => {
    if (calInflightPromise === p) { calInflightPromise = null; calInflightKey = ""; }
  });
}

async function reloadSide() {
  const today = (cal.data && cal.data.today) || dkey(new Date());
  const sel = cal.selected || today;
  const token = ++cal.sideToken;
  const weekStart = today;
  const weekEnd = dkey(addDays(pdate(today), 6));
  const selD = pdate(sel);
  const mStart = dkey(new Date(selD.getFullYear(), selD.getMonth(), 1));
  const mEnd = dkey(new Date(selD.getFullYear(), selD.getMonth() + 1, 0));
  const hullStart = mStart < weekStart ? mStart : weekStart;
  const hullEnd = mEnd > weekEnd ? mEnd : weekEnd;
  const spanDays = Math.round((pdate(hullEnd) - pdate(hullStart)) / 86400000);
  try {
    let events = [];
    if (spanDays <= 400) {
      const data = await App.req(`calendar?start=${hullStart}&end=${hullEnd}`);
      events = data.events || [];
    } else {
      const [w, m] = await Promise.all([
        App.req(`calendar?start=${weekStart}&end=${weekEnd}`),
        App.req(`calendar?start=${mStart}&end=${mEnd}`),
      ]);
      const byId = new Map();
      for (const ev of [...(w.events || []), ...(m.events || [])]) byId.set(ev.id, ev);
      events = [...byId.values()];
    }
    if (token !== cal.sideToken) return;
    cal.sideData = { today, events };
    renderSide();
  } catch (err) {
    if (token !== cal.sideToken) return;
    cal.sideData = { today, events: [] };
    renderSide();
  }
}

function kindVars(kind) {
  const c = App.kindColor(kind);
  return `--kind-color:${c};--kind-soft:${App.hexAlpha(c, "2e")}`;
}
function evPrioLabel(p) {
  return Number(p) >= 1 ? "重要" : "";
}
function evTitleExtra(ev) {
  let s = "";
  const pl = evPrioLabel(ev.priority);
  if (pl) s += ` · ${pl}`;
  if (ev.elapsed && ev.elapsed.days != null) s += ` · 纪念日已过去 ${Number(ev.elapsed.days)} 天`;
  return s;
}
function evHtml(ev, compact) {
  const t = ev.all_day ? "" : `<span class="ev-time">${App.esc(ev.time)}</span>`;
  return `<div class="ev kind-dyn${ev.all_day ? " allday" : ""}" style="${kindVars(ev.kind)}" draggable="true"
    data-ev-id="${App.esc(ev.id)}" data-ev-date="${App.esc(ev.date)}" data-ev-item="${App.esc(ev.item_id)}"
    title="${App.esc(ev.title)} · ${ev.all_day ? "全天" : App.esc(ev.time)} · ${App.esc(App.kindName(ev.kind))}${App.esc(evTitleExtra(ev))}">
    ${t}<span>${App.esc(ev.title)}</span></div>`;
}

function calPrefs() {
  const p = (window.App && App.state && App.state.prefs) || {};
  return Object.assign({ cal_show_lunar: true, cal_show_holiday_badge: true, cal_show_memorial: true }, p);
}
function dayLabel(d, prefs = calPrefs()) {
  if (!d) return "";
  if (d.festival) return d.festival;
  if (prefs.cal_show_memorial !== false && d.memorial) return d.memorial;
  if (d.solar_term) return d.solar_term;
  if (prefs.cal_show_lunar !== false) return d.lunar;
  return "";
}
function dayLabelCls(d, label) {
  if (!d || !label) return "";
  if (label === d.festival) return "festival";
  if (label === d.solar_term) return "term";
  if (label === d.memorial) return "memorial";
  return "";
}
function dayOffTagHtml(d, prefs = calPrefs(), large = false) {
  if (!prefs.cal_show_holiday_badge || !d || !d.day_off) return "";
  const cls = d.day_off === "休" ? "off" : "work";
  return large
    ? `<span class="side-badge-lg ${cls}">${d.day_off === "休" ? "放假 · 休" : "调休 · 班"}</span>`
    : `<span class="day-off-tag ${cls}">${d.day_off}</span>`;
}
function festChipsHtml(d, prefs = calPrefs(), excludeMemorial = true) {
  const arr = (Array.isArray(d?.festivals) ? d.festivals : []).filter(f => !(excludeMemorial && f.category === "memorial"));
  if (!arr.length) return "";
  return `<div class="day-fest-chips">${arr.map(f => `<span class="f-chip ${App.esc(f.category || "festival")}" title="${App.esc(f.badge || "")}">${App.esc(f.name)}</span>`).join("")}</div>`;
}
function dayTipText(d, evs) {
  const bits = [];
  if (d.lunar) bits.push("农历" + d.lunar);
  if (d.ganzhi) bits.push(`${d.ganzhi.replace("年", "")}${d.zodiac || ""}年`);
  if (d.festivals && d.festivals.length) bits.push(d.festivals.map(f => f.name).join("、"));
  if (d.day_off === "休") bits.push("放假休息（" + (d.holiday_span || "法定节假日") + "）");
  if (d.day_off === "班") bits.push(d.workday_note || "调休上班");
  if (evs && evs.length) bits.push(`${evs.length} 项个人安排`);
  return bits.join(" · ") + "\n单击查看详情，双击新建事项";
}

function renderStage() {
  const by = eventsByDate();
  const days = cal.data?.days || [];
  if (cal.view === "month") renderMonth(days, by);
  else if (cal.view === "agenda") renderAgenda(days, by);
  else {
    renderTimeGrid(days, by, cal.view === "day");
    const wrap = document.querySelector("#cal-stage .time-grid-wrap");
    if (wrap) wrap.scrollTop = Math.max(0, 7 * HOUR_H - 20);
  }
  const stage = document.getElementById("cal-stage");
  stage.dataset.view = cal.view;
  stage.classList.remove("swap", "swap-out");
  void stage.offsetWidth;  // 重排以重放视图切换动效
  stage.classList.add("swap");
  bindStageEvents();
}

// 视图/翻页切换：先让当前舞台渐出，再重建新内容渐入（渐进渐出）
let calStageSwapTimer = 0;
function softRenderCalendar() {
  const stage = document.getElementById("cal-stage");
  if (!stage || window.matchMedia("(prefers-reduced-motion: reduce)").matches) { renderCalendar(); return; }
  stage.classList.remove("swap");
  stage.classList.add("swap-out");
  clearTimeout(calStageSwapTimer);
  calStageSwapTimer = setTimeout(() => {
    stage.classList.remove("swap-out");
    renderCalendar();
  }, 180);
}

function renderMonth(days, by) {
  const names = cal.weekStart === 1 ? ["一", "二", "三", "四", "五", "六", "日"] : ["日", "一", "二", "三", "四", "五", "六"];
  const prefs = calPrefs();
  const viewMonth = cal.anchor.getMonth();
  let html = `<div class="weekdays">${names.map((n, i) => `<span class="${(cal.weekStart === 1 ? i >= 5 : i === 0 || i === 6) ? "weekend" : ""}">${n}</span>`).join("")}</div><div class="month-grid">`;
  for (const d of days) {
    const cls = ["day"];
    if (pdate(d.date).getMonth() !== viewMonth) cls.push("other");
    if (d.is_weekend) cls.push("weekend");
    if (d.is_today) cls.push("today");
    if (d.date === cal.selected) cls.push("selected");
    if (prefs.cal_show_holiday_badge !== false && d.day_off === "休") cls.push("holiday-off");
    if (prefs.cal_show_memorial !== false && d.memorial) cls.push("has-memorial");
    const evs = by[d.date] || [];
    const calLabel = dayLabel(d, prefs);
    const calCls = dayLabelCls(d, calLabel);
    const offTag = dayOffTagHtml(d, prefs);
    const miniMem = (prefs.cal_show_memorial !== false && d.memorial && calLabel !== d.memorial)
      ? `<div class="day-memorial-mini" title="${App.esc(d.memorial_full || d.memorial)}">${App.esc(d.memorial)}</div>` : "";
    html += `<div class="${cls.join(" ")}" data-day="${d.date}" title="${App.esc(dayTipText(d, evs))}">
      <div class="day-head"><span class="day-left"><span class="day-num">${pdate(d.date).getDate()}</span></span><span class="day-right">${offTag}<span class="day-cal ${calCls}">${App.esc(calLabel)}</span></span></div>
      ${miniMem}
      <div class="day-events">${evs.slice(0, 3).map(ev => evHtml(ev, true)).join("")}
      ${evs.length > 3 ? `<span class="more-count">+${evs.length - 3} 项</span>` : ""}</div></div>`;
  }
  document.getElementById("cal-stage").innerHTML = html + "</div>";
}

function timePosition(ev) {
  const [h, m] = ev.time.split(":").map(Number);
  const top = (h + m / 60) * HOUR_H;
  return { top, height: Math.max(24, HOUR_H - 4) };
}
function layoutDayEvents(evs) {
  const timed = evs.filter(e => !e.all_day).sort((a, b) => a.time.localeCompare(b.time));
  const groups = [];
  for (const ev of timed) {
    const pos = timePosition(ev);
    let g = groups.find(x => pos.top < x.end);
    if (!g) { g = { end: pos.top + 120, items: [] }; groups.push(g); }
    g.items.push({ ev, pos });
    g.end = Math.max(g.end, pos.top + pos.height);
  }
  return groups.flatMap(g => g.items.map((x, i) => ({ ...x, left: i / g.items.length * 100, width: 100 / g.items.length })));
}
function renderTimeGrid(days, by, single) {
  const today = cal.data?.today;
  const prefs = calPrefs();
  const cols = days.map(d => {
    const lbl = dayLabel(d, prefs);
    const offPrefix = prefs.cal_show_holiday_badge !== false && d.day_off ? d.day_off + " · " : "";
    return `<div class="time-head-cell ${d.is_today ? "today" : ""}" title="${App.esc(dayTipText(d, []))}">
      <span class="th-num">${single ? `${pdate(d.date).getMonth() + 1}月${pdate(d.date).getDate()}日` : pdate(d.date).getDate()}</span>
      <span class="th-sub ${dayLabelCls(d, lbl)}">${App.esc(offPrefix + lbl)}</span>
    </div>`;
  }).join("");
  const allDay = days.map(d => `<div class="allday-cell" data-day="${d.date}">${(by[d.date] || []).filter(e => e.all_day).map(e => evHtml(e)).join("")}</div>`).join("");
  const slots = Array.from({ length: 24 }, (_, h) => `<div class="time-slot" data-hour="${h}"></div>`).join("");
  const columns = days.map(d => {
    const laid = layoutDayEvents(by[d.date] || []);
    const evs = laid.map(({ ev, pos, left, width }) => `<div class="time-ev kind-dyn"
      style="${kindVars(ev.kind)};top:${pos.top}px;height:${pos.height}px;left:calc(${left}% + 3px);width:calc(${width}% - 6px)"
      data-ev-id="${App.esc(ev.id)}" data-ev-date="${App.esc(ev.date)}" data-ev-item="${App.esc(ev.item_id)}"
      title="${App.esc(ev.title)} · ${App.esc(ev.time)}${App.esc(evTitleExtra(ev))}">${App.esc(ev.time)} ${App.esc(ev.title)}</div>`).join("");
    let now = "";
    if (d.date === today) {
      const n = new Date();
      now = `<div class="now-line" style="top:${(n.getHours() + n.getMinutes() / 60) * HOUR_H}px"></div>`;
    }
    return `<div class="time-col ${d.is_weekend ? "weekend" : ""}" data-day="${d.date}">${slots}${evs}${now}</div>`;
  }).join("");
  const colsCss = `54px repeat(${days.length}, minmax(0, 1fr))`;
  document.getElementById("cal-stage").innerHTML = `
    <div class="time-grid-wrap">
      <div class="time-head" style="grid-template-columns:${colsCss}"><div class="time-head-cell"></div>${cols}</div>
      <div class="allday-row" style="grid-template-columns:${colsCss}"><div class="allday-cell">全天</div>${allDay}</div>
      <div class="time-body" style="grid-template-columns:${colsCss}"><div class="time-gutter">${Array.from({ length: 24 }, (_, h) => `<div class="time-hour">${String(h).padStart(2, "0")}:00</div>`).join("")}</div>${columns}</div>
    </div>`;
}

function renderAgenda(days, by) {
  const today = cal.data?.today;
  const prefs = calPrefs();
  let html = `<div class="agenda-list">`;
  let blocks = 0;
  for (const d of days) {
    const evs = by[d.date] || [];
    if (!evs.length) continue;
    const dt = pdate(d.date);
    const calLabel = dayLabel(d, prefs);
    const offTag = dayOffTagHtml(d, prefs, true);
    blocks++;
    html += `<div class="agenda-day" data-day="${d.date}">
      <div class="agenda-day-head">
        <span class="agenda-date">${dt.getMonth() + 1} 月 ${dt.getDate()} 日 · 星期${"日一二三四五六"[dt.getDay()]}</span>
        ${calLabel ? `<span class="agenda-cal ${dayLabelCls(d, calLabel)}">${App.esc(calLabel)}</span>` : ""}
        ${offTag}
        ${d.date === today ? `<span class="pill ok">今天</span>` : ""}
      </div>
      ${evs.map(ev => `<div class="agenda-row" data-ev-id="${App.esc(ev.id)}" data-ev-date="${App.esc(ev.date)}" data-ev-item="${App.esc(ev.item_id)}" draggable="true"
        title="${App.esc(ev.title)} · ${ev.all_day ? "全天" : App.esc(ev.time)} · ${App.esc(App.kindName(ev.kind))}${App.esc(evTitleExtra(ev))}">
        <span class="agenda-time">${ev.all_day ? "全天" : App.esc(ev.time)}</span>
        <div class="agenda-main"><div class="agenda-title"><span class="type-badge kind-dyn" style="${kindVars(ev.kind)}">${App.esc(App.kindName(ev.kind))}</span> ${App.esc(ev.title)}</div>
        <div class="agenda-meta">${App.esc(repeatLabel(App.state.items.find(i => i.id === ev.item_id) || {}))} · ${App.esc(App.channelName(ev.channel_id))}${ev.countdown && ev.countdown.date === ev.date ? " · " + App.countdownHtml(ev.countdown) : ""}${ev.elapsed ? ` · 纪念日已过 ${Number(ev.elapsed.days)} 天` : ""}</div></div>
      </div>`).join("")}
    </div>`;
  }
  html += `</div>`;
  document.getElementById("cal-stage").innerHTML = blocks ? html :
    `<div class="empty"><span class="paper-plane">✦</span>未来 30 天没有符合条件的日程</div>`;
}

function renderSide() {
  const today = cal.sideData?.today || cal.data?.today || dkey(new Date());
  const key = cal.selected || today;
  const d = calDay(key);
  const dt = pdate(key);
  const weekEnd = dkey(addDays(pdate(today), 6));
  const cmp = (a, b) => a.date.localeCompare(b.date)
    || (-a.all_day + b.all_day)
    || String(a.time || "").localeCompare(String(b.time || ""))
    || String(a.title || "").localeCompare(String(b.title || ""));
  const valid = sideEvents().filter(e => e.date >= today);
  const dayList = valid.filter(e => e.date === key).sort(cmp);
  const weekList = valid.filter(e => e.date >= today && e.date <= weekEnd).sort(cmp);
  const monthList = valid.filter(e => e.date.startsWith(key.slice(0, 7)) && e.date >= today).sort(cmp);
  const tab = cal.sideTab;
  const showDate = tab !== "day";
  const list = { day: dayList, week: weekList, month: monthList }[tab] || dayList;
  const titleText = { day: "当天安排", week: "未来 7 天安排", month: "本月安排" }[tab] || "当天安排";
  const emptyText = tab === "day"
    ? (key < today ? "这一天已经过去，过期事项不再显示" : "这一天还没有安排")
    : (tab === "week" ? "未来 7 天没有安排" : "这个月没有安排了");
  const prefs = calPrefs();
  const weekStr = `星期${"日一二三四五六"[dt.getDay()]}`;
  const sub = d ? [weekStr, prefs.cal_show_lunar !== false && d.lunar ? "农历" + d.lunar : "", d.solar_term && d.solar_term !== d.festival ? d.solar_term : ""].filter(Boolean) : [weekStr];
  const metaChips = [];
  if (d) {
    if (prefs.cal_show_lunar !== false && d.ganzhi) metaChips.push(`${d.ganzhi.replace("年", "")}${d.zodiac || ""}年`);
    if (d.constellation) metaChips.push(d.constellation);
    if (d.moon_phase) metaChips.push(`月相 ${d.moon_phase}${d.moon_illum != null ? " " + d.moon_illum + "%" : ""}`);
    if (d.day_of_year) metaChips.push(`今年第 ${d.day_of_year} 天`);
  }
  const showMemCard = prefs.cal_show_memorial !== false && d && d.memorial_full;
  const showHolidayCard = prefs.cal_show_holiday_badge !== false && d && (d.holiday_span || d.workday_note);
  const tabDefs = [
    ["day", "当天事项", dayList.length],
    ["week", "未来 7 天", weekList.length],
    ["month", "本月事项", monthList.length],
  ];

  document.getElementById("cal-side").innerHTML = `
    <div class="side-date-row">
      <div class="side-date">${dt.getMonth() + 1} 月 ${dt.getDate()} 日</div>
      <div class="side-big-badges">${dayOffTagHtml(d, prefs, true)}${d && d.is_today ? `<span class="side-badge-lg today">今天</span>` : ""}</div>
    </div>
    <div class="side-sub">${sub.map((s, i) => `<span class="${i === 2 ? "fest" : ""}">${App.esc(s)}</span>`).join(" · ")}</div>
    ${metaChips.length ? `<div class="side-meta-chips">${metaChips.map(c => `<span class="side-meta-chip">${App.esc(c)}</span>`).join("")}</div>` : ""}
    ${d ? festChipsHtml(d, prefs, true) : ""}
    ${showMemCard ? `<div class="day-memorial-card">
      <div class="mm-head"><span class="mm-badge">${App.esc(d.memorial_badge || "国家纪念日")}</span><span class="mm-title">${App.esc(d.memorial_full)}</span></div>
      ${d.memorial_note ? `<p>${App.esc(d.memorial_note)}</p>` : ""}
    </div>` : ""}
    ${showHolidayCard ? `<div class="day-holiday-card${d.workday_note ? " work" : ""}">${App.esc(d.holiday_span || d.workday_note)}${d.holiday_span && d.day_off === "休" && d.festival ? " · " + App.esc(d.festival) : ""}</div>` : ""}
    <div class="side-summary">
      ${tabDefs.map(([k, label, count]) => `<button type="button" class="side-stat${tab === k ? " active" : ""}" data-side-tab="${k}" aria-pressed="${tab === k}"><b>${count}</b><span>${label}</span></button>`).join("")}
    </div>
    <div class="card-head"><h3>${titleText}</h3><button type="button" class="link-btn" id="side-add">+ 添加</button></div>
    <div class="side-events">${list.length ? list.map(ev => {
      const pHtml = Number(ev.priority) >= 1 ? `<span class="side-mini-prio p1">重要</span>` : "";
      const eHtml = ev.elapsed && ev.elapsed.days != null
        ? `<span class="side-mini-elapsed">已过 ${Number(ev.elapsed.days)} 天</span>` : "";
      const tip = ev.title + " · " + ev.date + " " + (ev.all_day ? "全天" : ev.time) + " · " + App.kindName(ev.kind)
        + (ev.elapsed && ev.elapsed.days != null ? ` · 已过 ${Number(ev.elapsed.days)} 天` : "");
      return `<button type="button" class="side-mini kind-dyn" style="${kindVars(ev.kind)}" data-side-item="${App.esc(ev.item_id)}" title="${App.esc(tip)}">
      ${showDate ? `<span class="side-mini-date">${Number(ev.date.slice(5,7))}/${Number(ev.date.slice(8,10))}</span>` : ""}
      <span class="side-mini-time">${ev.all_day ? "全天" : App.esc(ev.time)}</span>${pHtml}
      <span class="side-mini-title">${App.esc(ev.title)}</span>${eHtml}
    </button>`;
    }).join("") : `<div class="empty"><span class="paper-plane">✦</span>${emptyText}</div>`}</div>`;

  document.getElementById("side-add").onclick = () => App.openItemForm(null, tab === "day" ? key : today);
  document.querySelectorAll("[data-side-tab]").forEach(b => b.onclick = () => {
    const next = b.dataset.sideTab;
    if (cal.sideTab !== next) { cal.sideTab = next; renderSide(); }
  });
  document.querySelectorAll("[data-side-item]").forEach(b => b.onclick = () => {
    const item = (App.state.items || []).find(i => i.id === b.dataset.sideItem);
    if (item) App.openItemForm(item);
  });
}

function bindStageEvents() {
  const stage = document.getElementById("cal-stage");
  stage.querySelectorAll("[data-day]").forEach(el => {
    el.addEventListener("dblclick", e => {
      if (e.target.closest(".ev, .time-ev, .agenda-row")) return;
      App.openItemForm(null, el.dataset.day);
    });
    el.addEventListener("click", e => {
      if (e.target.closest(".ev, .time-ev, .agenda-row")) return;
      cal.selected = el.dataset.day;
      if (cal.view === "month") {
        // 单击只切换选中并即时刷新右侧丰富详情，双击才新建事项（浏览纪念日不再被弹窗打断）
        stage.querySelectorAll(".day.selected").forEach(x => x.classList.remove("selected"));
        el.classList.add("selected");
        renderSide();
        reloadSide();
      } else {
        renderSide();
        reloadSide();
        if (e.target.classList.contains("time-slot")) {
          const hh = e.target.dataset.hour;
          App.openItemForm(null, el.dataset.day);
          document.getElementById("f-time").value = `${String(hh).padStart(2, "0")}:00`;
        }
      }
    });
    el.addEventListener("dragover", e => { e.preventDefault(); el.classList.add("dragover"); });
    el.addEventListener("dragleave", () => el.classList.remove("dragover"));
    el.addEventListener("drop", async e => {
      e.preventDefault();
      el.classList.remove("dragover");
      const payload = e.dataTransfer.getData("text/plain");
      if (!payload) return;
      let drag;
      try { drag = JSON.parse(payload); } catch (_) { return; }
      const from = pdate(drag.date), to = pdate(el.dataset.day);
      const shift = Math.round((to - from) / 86400000);
      if (!shift) return;
      const item = App.state.items.find(i => i.id === drag.item_id);
      if (!item) return;
      const nd = pdate(item.date);
      nd.setDate(nd.getDate() + shift);
      const newDate = dkey(nd);
      if (!(await App.askConfirm(`将「${item.title}」的起始日期从 ${item.date} 改为 ${newDate}？（重复规则保持不变）`, { title: "确认改期", okText: "确认改期" }))) return;
      try {
        await App.req("items", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ...item, date: newDate }) });
        App.toast(`已改期至 ${newDate}`);
        cal.selected = el.dataset.day;
        await App.refresh();
      } catch (err) { App.toast(err.message); }
    });
  });
  stage.querySelectorAll("[data-ev-id], .agenda-row").forEach(el => {
    el.addEventListener("click", e => {
      e.stopPropagation();
      const item = App.state.items.find(i => i.id === el.dataset.evItem);
      if (item) App.openItemForm(item);
    });
    el.addEventListener("dragstart", e => {
      e.dataTransfer.setData("text/plain", JSON.stringify({ item_id: el.dataset.evItem, date: el.dataset.evDate }));
      e.dataTransfer.effectAllowed = "move";
    });
  });
}

function stepPage(dir) {
  const a = cal.anchor;
  if (cal.view === "month") cal.anchor = new Date(a.getFullYear(), a.getMonth() + dir, 1);
  else if (cal.view === "week") cal.anchor = addDays(a, dir * 7);
  else if (cal.view === "day") cal.anchor = addDays(a, dir);
  else cal.anchor = addDays(a, dir * 30);
  softRenderCalendar();
}

// ---------- 控件绑定 ----------

document.getElementById("cal-today").onclick = () => { cal.anchor = new Date(); cal.selected = dkey(cal.anchor); softRenderCalendar(); };
document.getElementById("cal-prev").onclick = () => stepPage(-1);
document.getElementById("cal-next").onclick = () => stepPage(1);
document.querySelectorAll("#cal-views button").forEach(b => b.onclick = () => {
  const next = b.dataset.view;
  if (next === cal.view) return;
  cal.view = next;
  localStorage.setItem("papercrane.view", cal.view);
  document.querySelectorAll("#cal-views button").forEach(x => x.classList.toggle("active", x.dataset.view === cal.view));
  document.getElementById("cal-title").textContent = titleForView();
  softRenderCalendar();
});
document.getElementById("cal-weekstart").onchange = e => {
  cal.weekStart = Number(e.target.value);
  localStorage.setItem("papercrane.weekstart", String(cal.weekStart));
  renderCalendar();
};
["cal-kind-filter", "cal-channel-filter"].forEach(id => {
  document.getElementById(id).addEventListener("input", () => {
    if (cal.data) { renderStage(); renderSide(); }
  });
  document.getElementById(id).addEventListener("change", () => {
    if (cal.data) { renderStage(); renderSide(); }
  });
});

// ---------- 日历全局搜索（下拉结果 + 跳转定位，同时即时过滤当前视图） ----------
const calSearchInput = document.getElementById("cal-search");
const calSearchResults = document.getElementById("cal-search-results");
let searchMatches = [];
let searchActive = -1;

function searchAllItems(q) {
  const kw = q.trim().toLowerCase();
  if (!kw) return [];
  return (App.state.items || [])
    .filter(it => it.enabled && !it.completed &&
      ((it.title || "") + " " + (it.note || "")).toLowerCase().includes(kw))
    .sort((a, b) => {
      const da = a.countdown?.days, db = b.countdown?.days;
      if (typeof da === "number" && typeof db === "number" && da !== db) return da - db;
      const fa = (a.countdown && a.countdown.date) || a.date || "";
      const fb = (b.countdown && b.countdown.date) || b.date || "";
      return fa.localeCompare(fb);
    })
    .slice(0, 8);
}

function closeCalSearch(clearInput = false) {
  calSearchResults.hidden = true;
  calSearchInput.setAttribute("aria-expanded", "false");
  searchActive = -1;
  if (clearInput) {
    calSearchInput.value = "";
    if (cal.data) { renderStage(); renderSide(); }
  }
}

function renderCalSearch() {
  const q = calSearchInput.value.trim();
  if (!q) { closeCalSearch(false); return; }
  searchMatches = searchAllItems(q);
  searchActive = searchMatches.length ? 0 : -1;
  const rowsHtml = searchMatches.length ? searchMatches.map((it, i) => {
    const dateStr = (it.countdown && it.countdown.date) || it.date || "";
    const sub = it.countdown ? it.countdown.label : App.repeatLabel(it);
    const active = i === searchActive;
    return `<button type="button" class="search-item${active ? " active" : ""}" role="option" aria-selected="${active}" data-search-item="${i}">
      <span class="type-badge kind-dyn" style="${kindVars(it.kind)}">${App.esc(App.kindName(it.kind))}</span>
      <span class="search-item-title" title="${App.esc(it.title)}">${App.esc(it.title)}</span>
      <span class="search-item-meta">${App.esc(dateStr)}${sub ? " · " + App.esc(sub) : ""}</span>
    </button>`;
  }).join("") : `<div class="search-empty">没有找到匹配的事项</div>`;
  calSearchResults.innerHTML = `<div class="search-head">全部事项 · 点击结果跳转</div>` + rowsHtml;
  calSearchResults.hidden = false;
  calSearchInput.setAttribute("aria-expanded", "true");
}

function jumpToSearchItem(index) {
  const it = searchMatches[index];
  if (!it) return;
  const dateStr = (it.countdown && it.countdown.date) || it.date;
  if (!dateStr) return;
  const [y, m, d] = String(dateStr).split("-").map(Number);
  if (!y || !m || !d) return;
  cal.anchor = new Date(y, m - 1, d);
  cal.selected = dateStr;
  calSearchInput.value = "";
  closeCalSearch(false);
  renderCalendar();
  App.toast("已定位到 " + dateStr);
}

calSearchInput.addEventListener("input", () => {
  renderCalSearch();
  if (cal.data) { renderStage(); renderSide(); }
});
calSearchInput.addEventListener("keydown", e => {
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    if (calSearchResults.hidden) {
      if (calSearchInput.value.trim()) renderCalSearch();
      e.preventDefault();
      return;
    }
    if (searchMatches.length) {
      e.preventDefault();
      const step = e.key === "ArrowDown" ? 1 : -1;
      searchActive = (searchActive + step + searchMatches.length) % searchMatches.length;
      calSearchResults.querySelectorAll(".search-item").forEach((el, i) => {
        const on = i === searchActive;
        el.classList.toggle("active", on);
        el.setAttribute("aria-selected", String(on));
      });
      calSearchResults.querySelector(`.search-item[data-search-item="${searchActive}"]`)?.scrollIntoView({ block: "nearest" });
    }
  } else if (e.key === "Enter") {
    if (!calSearchResults.hidden && calSearchInput.value.trim()) {
      e.preventDefault();
      jumpToSearchItem(searchActive >= 0 ? searchActive : 0);
    }
  } else if (e.key === "Escape") {
    if (!calSearchResults.hidden || calSearchInput.value) {
      e.preventDefault();
      e.stopPropagation();
      closeCalSearch(true);
      calSearchInput.blur();
    }
  }
});
calSearchResults.addEventListener("mousedown", e => e.preventDefault());
calSearchResults.addEventListener("click", e => {
  const btn = e.target.closest("[data-search-item]");
  if (btn) jumpToSearchItem(Number(btn.dataset.searchItem));
});
document.addEventListener("click", e => {
  if (!e.target.closest(".search-box")) closeCalSearch(false);
});
document.getElementById("cal-new").onclick = () => App.openItemForm(null, cal.selected);

document.addEventListener("keydown", e => {
  if (e.key === "Escape" && !document.getElementById("item-modal").hidden) { App.closeItemForm(); return; }
  const tag = (e.target.tagName || "").toLowerCase();
  if (tag === "input" || tag === "textarea" || tag === "select" || e.ctrlKey || e.metaKey || e.altKey) return;
  if (pcHasVisibleModal() || pcHasVisiblePicker()) return;
  if (!document.getElementById("tab-calendar").classList.contains("active")) return;
  if (e.key === "t" || e.key === "T") document.getElementById("cal-today").click();
  else if (e.key === "ArrowLeft") stepPage(-1);
  else if (e.key === "ArrowRight") stepPage(1);
  else if (e.key === "n" || e.key === "N") document.getElementById("cal-new").click();
  else if (e.key === "/") { e.preventDefault(); document.getElementById("cal-search").focus(); }
  else if (["1", "2", "3", "4"].includes(e.key)) {
    const v = ["month", "week", "day", "agenda"][Number(e.key) - 1];
    document.querySelector(`#cal-views button[data-view="${v}"]`)?.click();
  }
});

// 支持 ?view=week&date=2026-12-26 直达指定视图与日期
(() => {
  const q = new URLSearchParams(location.search);
  if (["month", "week", "day", "agenda"].includes(q.get("view"))) {
    cal.view = q.get("view");
    localStorage.setItem("papercrane.view", cal.view);
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(q.get("date") || "")) {
    cal.anchor = pdate(q.get("date"));
    cal.selected = q.get("date");
  }
})();

function openCalendarDate(dateStr) {
  const [y, m, d] = String(dateStr || "").split("-").map(Number);
  if (!y || !m || !d) return;
  if (!document.getElementById("tab-calendar")?.classList.contains("active")) {
    document.querySelector('.tab[data-tab="calendar"]')?.click();
  }
  cal.anchor = new Date(y, m - 1, d);
  cal.selected = dateStr;
  renderCalendar();
}

App.renderCalendar = renderCalendar;
App.openCalendarDate = openCalendarDate;
// 初次加载由 app.js 的 bootApp()/refresh()/switchTab() 统一驱动，避免重复并发请求
