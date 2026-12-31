"""中文快速添加的确定性自然语言解析（纯标准库、无网络、不写库）。

只覆盖常见明确句式，复杂/无法确认的表达保留在标题中并给出 warnings，
由用户在表单里最终确认后再保存。
"""

import calendar as _cal
import re
from datetime import date, timedelta

from . import timeresolve

MAX_TEXT_LEN = 200

_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_WD_CHAR = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
    "日": 7, "天": 7, "七": 7,
    "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7,
}
_WD_SHORT = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "日"}
_NUM_RE = r"(?:\d{1,3}|[零〇一二两三四五六七八九十]{1,4})"

_LEAD_RE = re.compile(
    r"提前\s*(?P<n>\d+(?:\.\d+)?|半|[零〇一二两三四五六七八九十]+)\s*"
    r"(?P<unit>个星期|个月|分钟|小时|钟头|星期|周|天|日|分|月)"
    r"(?:\s*(?:提醒|之前|以前))?"
)
_WORKDAY_RE = re.compile(r"每\s*(?:个\s*)?(?:周|星期)?\s*工作日")
_WEEKLY_PREFIX_RE = re.compile(
    r"每\s*(?:个\s*)?(?:隔\s*)?(?:(?P<n>\d+|[零〇一二两三四五六七八九十]+)\s*个?\s*)?(?:周|星期|礼拜)"
)
_WD_SEQ_RE = re.compile(
    r"\s*((?:周|星期|礼拜)?[一二三四五六日天七1-7]"
    r"(?:\s*(?:[、,，和及与]\s*)?(?:周|星期|礼拜)?[一二三四五六日天七1-7])*)"
)
_DAILY_RE = re.compile(
    r"每\s*(?:个\s*)?(?:隔\s*)?(?:(?P<n>\d+|[零〇一二两三四五六七八九十]+)\s*)?(?:天|日)"
)
_MONTHLY_PREFIX_RE = re.compile(
    r"每\s*(?:个\s*)?(?:隔\s*)?(?:(?P<n>\d+|[零〇一二两三四五六七八九十]+)\s*个?\s*)?(?:个\s*月|月)"
)
_MONTH_DAY_AFTER_RE = re.compile(r"\s*(?P<d>\d{1,2}|[零〇一二两三四五六七八九十]{1,4})\s*[号日]")
_MONTH_NTH_WD_RE = re.compile(
    r"\s*第\s*(?P<nth>[一二三四五1-5]|最后|-1)\s*(?:一个|个一|个)?\s*(?:周|星期)(?P<wd>[一二三四五六日天七1-7])"
)
_YEARLY_PREFIX_RE = re.compile(
    r"每\s*(?:个\s*)?(?:隔\s*)?(?:(?P<n>\d+|[零〇一二两三四五六七八九十]+)\s*个?\s*)?年"
)
_MD_AFTER_RE = re.compile(r"\s*(?P<m>\d{1,2})\s*月\s*(?P<d>\d{1,2})\s*[日号]?")

_TIME_RE = re.compile(
    r"(?:(?P<period>凌晨|早上|早晨|清晨|上午|中午|下午|傍晚|晚上|晚间|夜里|夜晚)\s*)?"
    r"(?:"
    r"(?P<h1>" + _NUM_RE + r")\s*[:：]\s*(?P<m1>\d{1,2})(?!\d)"
    r"|(?P<h2>" + _NUM_RE + r")\s*(?:点|时)(?!\s*间)(?:(?P<half>半)|(?P<quarter>一刻|三刻)|(?P<m2>" + _NUM_RE + r")\s*分?)?\s*整?"
    r")"
)

_FULL_DATE_RE = re.compile(r"\d{4}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2}\s*[日号]?")
_MD_DATE_RE = re.compile(r"\d{1,2}\s*月\s*\d{1,2}\s*[日号]?|(?<!\d)\d{1,2}[-/]\d{1,2}(?!\d)")
_REL_DATE_RE = re.compile(r"大后天|后天|明天|明日|今天|今日|昨天|昨日|前天")
_WD_DATE_RE = re.compile(r"(?:下下|下|这|本|上)?(?:周|星期|礼拜)[一二三四五六日天七1-7]")
_OFFSET_DATE_RE = re.compile(
    r"(?<!\d)(?:\d+|[零〇一二两三四五六七八九十]+)\s*(?:天|日|周|个星期|个?月|年)\s*(?:以后|之后|后)"
)
_BAD_WD_RE = re.compile(r"(?:周|星期|礼拜)[八九]")

_CMD_RE = re.compile(
    r"提醒我一下|提醒我|提醒一下|提醒|记得|帮我一下|帮我|帮忙|安排一下|安排|"
    r"添加一下|添加|新建一下|新建一个|新建|事项|一下"
)
_TRIM_CHARS = " \t\r\n，,。.、；;：:！!？?、的"


def _to_int(raw):
    s = str(raw or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if "百" in s:
        left, right = s.split("百", 1)
        hundreds = _CN_DIGITS.get(left, 1) if left else 1
        tail = _to_int(right) if right else 0
        if hundreds is None or tail is None:
            return None
        return hundreds * 100 + tail
    if "十" in s:
        left, right = s.split("十", 1)
        tens = _CN_DIGITS.get(left) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        if tens is None or ones is None:
            return None
        return tens * 10 + ones
    if len(s) == 1:
        return _CN_DIGITS.get(s)
    return None


def _coerce_base(base_date):
    if base_date is None or base_date == "":
        return date.today()
    if isinstance(base_date, date):
        return base_date
    try:
        return date.fromisoformat(str(base_date)[:10])
    except ValueError:
        return date.today()


def _next_month_day(base, day):
    for off in range(0, 60):
        total = base.year * 12 + (base.month - 1) + off
        y, m0 = divmod(total, 12)
        m = m0 + 1
        if day > _cal.monthrange(y, m)[1]:
            continue
        cand = date(y, m, day)
        if cand >= base:
            return cand, day
    return None, None


def _next_year_md(base, month, day):
    for off in range(0, 12):
        y = base.year + off
        try:
            cand = date(y, month, day)
        except ValueError:
            if month == 2 and day == 29:
                cand = date(y, 2, 28)
            else:
                continue
        if cand >= base:
            return cand, (month, day)
    return None, None


def _parse_time_match(m):
    period = m.group("period") or ""
    h_raw = m.group("h1") if m.group("h1") is not None else m.group("h2")
    hour = _to_int(h_raw)
    if hour is None:
        return None
    if m.group("h1") is not None:
        minute = int(m.group("m1"))
    elif m.group("half"):
        minute = 30
    elif m.group("quarter") == "一刻":
        minute = 15
    elif m.group("quarter") == "三刻":
        minute = 45
    elif m.group("m2") is not None:
        minute = _to_int(m.group("m2"))
        if minute is None:
            return None
    else:
        minute = 0
    if not 0 <= minute <= 59:
        return None
    if period:
        if hour > 23:
            return None
        if period == "凌晨":
            if hour == 12:
                hour = 0
        elif period in ("早上", "早晨", "清晨", "上午"):
            if hour > 12:
                return None
        elif period == "中午":
            if 1 <= hour <= 3:
                hour += 12
            elif hour > 12:
                return None
        else:
            if 1 <= hour <= 11:
                hour += 12
            elif hour > 23:
                return None
    if not 0 <= hour <= 23:
        return None
    return f"{hour:02d}:{minute:02d}"


def _add_warning(warnings, msg):
    if msg not in warnings:
        warnings.append(msg)


def parse_item_text(text, base_date=None):
    """解析中文事项描述，返回 {fields, summary, warnings}；空文本抛 ValueError。

    不写库、不访问网络；无法确认的片段保留在 title 中并写入 warnings。
    """
    raw = str(text or "").translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    raw = raw[:MAX_TEXT_LEN].strip()
    if not raw:
        raise ValueError("请输入要添加的内容")

    base = _coerce_base(base_date)
    warnings = []
    s = raw

    lead_minutes = 0
    m_lead = _LEAD_RE.search(s)
    if m_lead:
        phrase = m_lead.group(0)
        try:
            lead_minutes = timeresolve.resolve_lead(phrase)
            s = s[:m_lead.start()] + " " + s[m_lead.end():]
        except ValueError as exc:
            _add_warning(warnings, f"{str(exc) or '提前量无法识别'}，请手动确认")

    repeat = "once"
    interval = 1
    weekdays = ""
    month_weekday = ""
    monthly_day_mode = "last_day"
    anchor_date = None
    anchor_desc = ""
    repeat_matched = False

    m_wd_work = _WORKDAY_RE.search(s)
    if m_wd_work:
        repeat = "weekly"
        weekdays = "1,2,3,4,5"
        s = s[:m_wd_work.start()] + " " + s[m_wd_work.end():]
        repeat_matched = True

    if not repeat_matched:
        m_wp = _WEEKLY_PREFIX_RE.search(s)
        if m_wp:
            repeat = "weekly"
            repeat_matched = True
            if m_wp.group("n") is not None:
                iv = _to_int(m_wp.group("n"))
                if iv and iv >= 1:
                    interval = min(100, iv)
            rest = s[m_wp.end():]
            m_seq = _WD_SEQ_RE.match(rest)
            end_pos = m_wp.end()
            if m_seq:
                wds = sorted({_WD_CHAR[c] for c in m_seq.group(1) if c in _WD_CHAR})
                weekdays = ",".join(str(x) for x in wds)
                end_pos += m_seq.end()
            s = s[:m_wp.start()] + " " + s[end_pos:]

    if not repeat_matched:
        m_dp = _DAILY_RE.search(s)
        if m_dp:
            repeat = "daily"
            repeat_matched = True
            if m_dp.group("n") is not None:
                iv = _to_int(m_dp.group("n"))
                if iv and iv >= 1:
                    interval = min(100, iv)
            s = s[:m_dp.start()] + " " + s[m_dp.end():]

    if not repeat_matched:
        m_mp = _MONTHLY_PREFIX_RE.search(s)
        if m_mp:
            repeat = "monthly"
            repeat_matched = True
            if m_mp.group("n") is not None:
                iv = _to_int(m_mp.group("n"))
                if iv and iv >= 1:
                    interval = min(100, iv)
            end_pos = m_mp.end()
            after = s[end_pos:]
            m_mw = _MONTH_NTH_WD_RE.match(after)
            m_day = None if m_mw else _MONTH_DAY_AFTER_RE.match(after)
            if m_mw:
                nth_raw = m_mw.group("nth")
                nth = -1 if nth_raw == "最后" else (-1 if nth_raw == "-1" else _to_int(nth_raw))
                wd = _WD_CHAR.get(m_mw.group("wd"))
                if nth in (1, 2, 3, 4, 5, -1) and wd:
                    month_weekday = f"{nth},{wd}"
                    end_pos += m_mw.end()
                    anchor_desc = f"第{nth_raw}个周{_WD_SHORT[wd]}"
                    anchor_date = base
            elif m_day:
                dnum = _to_int(m_day.group("d"))
                if dnum and 1 <= dnum <= 31:
                    cand, used_day = _next_month_day(base, dnum)
                    if cand:
                        anchor_date = cand
                        anchor_desc = f"{used_day}号"
                        end_pos += m_day.end()
                    else:
                        _add_warning(warnings, "每月日期锚点计算失败，已保留起始日")
                else:
                    _add_warning(warnings, f"无效的每月日期「{m_day.group(0).strip()}」")
            if anchor_date is None and month_weekday == "":
                anchor_date = base
            s = s[:m_mp.start()] + " " + s[end_pos:]

    if not repeat_matched:
        m_yp = _YEARLY_PREFIX_RE.search(s)
        if m_yp:
            repeat = "yearly"
            repeat_matched = True
            if m_yp.group("n") is not None:
                iv = _to_int(m_yp.group("n"))
                if iv and iv >= 1:
                    interval = min(100, iv)
            end_pos = m_yp.end()
            m_md = _MD_AFTER_RE.match(s[end_pos:])
            if m_md:
                mo = int(m_md.group("m"))
                dnum = int(m_md.group("d"))
                if 1 <= mo <= 12 and 1 <= dnum <= 31:
                    cand, md_used = _next_year_md(base, mo, dnum)
                    if cand:
                        anchor_date = cand
                        anchor_desc = f"{md_used[0]}月{md_used[1]}日"
                        end_pos += m_md.end()
                else:
                    _add_warning(warnings, f"无效的每年日期「{m_md.group(0).strip()}」，已保留在标题")
            if anchor_date is None:
                anchor_date = base
            s = s[:m_yp.start()] + " " + s[end_pos:]

    # 时刻提取：取第一处合法时刻，非法时刻保留在标题并写警告
    time_str = None
    search_pos = 0
    while search_pos < len(s):
        mt = _TIME_RE.search(s, search_pos)
        if not mt:
            break
        tm = _parse_time_match(mt)
        if tm and time_str is None:
            time_str = tm
            s = s[:mt.start()] + " " + s[mt.end():]
            break
        frag = mt.group(0).strip()
        _add_warning(warnings, f"无法识别的时间「{frag}」，已保留在标题中")
        search_pos = mt.end()
    if time_str is None:
        time_str = "09:00"

    # 非周期锚点的显式日期提取
    date_str = None
    if anchor_date is not None and repeat in ("monthly", "yearly"):
        date_str = anchor_date.isoformat()
    else:
        patterns = [_FULL_DATE_RE, _MD_DATE_RE, _REL_DATE_RE]
        if repeat != "weekly":
            patterns.append(_WD_DATE_RE)
        patterns.append(_OFFSET_DATE_RE)
        for pat in patterns:
            found = None
            for md in pat.finditer(s):
                phrase = md.group(0)
                try:
                    r = timeresolve.resolve_datetime(phrase, base)
                    found = (md, r["date"])
                    break
                except ValueError:
                    _add_warning(warnings, f"无法识别的日期「{phrase}」，已保留在标题中")
            if found:
                md, date_str = found
                s = s[:md.start()] + " " + s[md.end():]
                break

    if date_str is None:
        date_str = base.isoformat()

    for bw in _BAD_WD_RE.findall(s):
        _add_warning(warnings, f"无法识别的星期「{bw}」，已保留在标题中")

    title = _CMD_RE.sub(" ", s)
    title = re.sub(r"\s+", " ", title).strip(_TRIM_CHARS)
    title = title.strip("，,。.、；;：:！!？? ")
    if not title:
        _add_warning(warnings, "未能识别出事项标题，请在表单中补充")
    elif len(title) > 120:
        title = title[:120]
        _add_warning(warnings, "标题超过 120 字，已截断")

    fields = {
        "title": title,
        "kind": "todo",
        "calendar": "solar",
        "date": date_str,
        "time": time_str,
        "all_day": 0,
        "repeat": repeat,
        "interval": interval,
        "weekdays": weekdays,
        "month_weekday": month_weekday,
        "monthly_day_mode": monthly_day_mode,
        "lead_minutes": lead_minutes,
        "enabled": 1,
        "tz": "",
        "note": "",
    }
    summary = _build_summary(fields, month_weekday, anchor_desc if anchor_date else "", interval)
    return {"fields": fields, "summary": summary, "warnings": warnings}


def _build_summary(fields, month_weekday, anchor_desc, interval):
    repeat = fields["repeat"]
    iv = max(1, int(fields.get("interval") or 1))
    wds = [int(x) for x in str(fields.get("weekdays") or "").split(",") if x.strip().isdigit()]
    if repeat == "once":
        head = f"仅一次 {fields['date']}"
    elif repeat == "daily":
        head = "每天" if iv == 1 else f"每 {iv} 天"
    elif repeat == "weekly":
        if wds:
            wd_txt = "、".join(_WD_SHORT.get(w, "") for w in wds)
            head = f"每 {iv} 周（{wd_txt}）" if iv != 1 else f"每周{wd_txt}"
        else:
            head = "每周" if iv == 1 else f"每 {iv} 周"
    elif repeat == "monthly":
        head = ("每月" if iv == 1 else f"每 {iv} 个月") + (anchor_desc or "")
    elif repeat == "yearly":
        head = ("每年" if iv == 1 else f"每 {iv} 年") + (anchor_desc or "")
    else:
        head = repeat
    parts = [head, fields["time"]]
    if fields.get("lead_minutes"):
        parts.append(f"提前 {fields['lead_minutes']} 分钟")
    return " · ".join(parts)
