"""自然语言时间 → 具体日期/时间的确定性规则层（为二期「AI 协助设置」预留）。

设计原则：时间用规则算，语义交给模型：
- 大模型只负责理解语义（把「下周三下午三点」原样交出来）；
- 具体日期、星期、提前量一律由这里的机械规则计算，不依赖模型算日期；
- 纯标准库、无网络、无副作用，所有接口返回确定性结果。

支持范围：
  绝对日期   2026-12-31 / 2026/12/31 / 2026年12月31日 / 12月31日 / 31日
  相对日     今天 明天 后天 大后天 昨天 前天
  星期       周三 星期三 礼拜三 / 本周三 这周三 / 下周三 下下周三 / 上周三（可带 1-7）
  偏移       N天后 / N周后 / N个月后 / N年后（N 支持阿拉伯数字与中文数字，如 三天后、两周后）
  时刻       15:00 / 15点 / 15点30分 / 下午三点半 / 晚上8点 / 上午9点一刻 / 中午12点 / 凌晨12点
  提前量     提前3天 / 提前2小时 / 提前30分钟 / 半小时 / 1周 / 4320（纯数字按分钟）
"""

import re
from datetime import date, timedelta

import calendar as _cal

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
MAX_LEAD_MINUTES = 60 * 24 * 365  # 最多提前 365 天，与事项 lead_minutes 上限一致

_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_WD_MAP = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
    "日": 7, "天": 7, "七": 7, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7,
}

_NUM = r"(?:\d{1,3}|[零〇一二两三四五六七八九十]{1,3})"

_TIME_RE = re.compile(
    r"(?:(?P<period>凌晨|早上|早晨|清晨|上午|中午|下午|傍晚|晚上|晚间|夜里|夜晚)\s*)?"
    r"(?:"
    r"(?P<h1>" + _NUM + r")\s*[:：]\s*(?P<m1>\d{1,2})"
    r"|(?P<h2>" + _NUM + r")\s*[点时]\s*(?:(?P<half>半)|(?P<quarter>一刻|三刻)|(?P<m2>" + _NUM + r")\s*分?)?"
    r")\s*整?\s*$"
)

_FULL_DATE_RE = re.compile(r"^(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*[日号]?$")
_MONTH_DAY_RE = re.compile(r"^(?:(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?|(\d{1,2})[-/](\d{1,2}))$")
_DAY_ONLY_RE = re.compile(r"^(\d{1,2})\s*[日号]$")
_WEEKDAY_RE = re.compile(r"^(?P<pre>下下|下|这|本|上)?(?:周|星期|礼拜)(?P<wd>[一二三四五六日天七1-7])$")
_OFFSET_RE = re.compile(
    r"^(?P<n>\d+|[零〇一二两三四五六七八九十]+)\s*(?P<unit>天|日|周|个?星期|个?月|年)\s*(?:后|以后|之后|过后)$"
)
_REL_DAYS = {
    "今天": 0, "今日": 0, "当天": 0,
    "明天": 1, "明日": 1,
    "后天": 2,
    "大后天": 3,
    "昨天": -1, "昨日": -1,
    "前天": -2,
}
_LEAD_RE = re.compile(
    r"^(?:提前|提早)?\s*(?P<n>\d+(?:\.\d+)?|半|[零〇一二两三四五六七八九十]+)\s*"
    r"(?P<unit>分钟|个星期|个月|小时|钟头|星期|周|天|日|分|月)\s*(?:提醒|之前|以前|前)?$"
)
_LEAD_UNITS = {
    "分钟": 1, "分": 1, "小时": 60, "钟头": 60, "天": 1440, "日": 1440,
    "周": 10080, "星期": 10080, "个星期": 10080, "月": 43200, "个月": 43200,
}


def _normalize(text):
    """全角数字/标点转半角，去首尾空白。"""
    trans = str.maketrans("０１２３４５６７８９：／－　", "0123456789:/- ")
    return str(text or "").translate(trans).strip()


def _to_int(raw):
    s = str(raw or "").strip()
    if s.isdigit():
        return int(s)
    if not s:
        return None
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


def _add_months(d, months):
    total = d.year * 12 + (d.month - 1) + months
    y, m = divmod(total, 12)
    m += 1
    return date(y, m, min(d.day, _cal.monthrange(y, m)[1]))


def _mk_date(y, m, d, label):
    try:
        return date(y, m, d)
    except ValueError:
        raise ValueError(f"日期不存在：{label}")


def _split_time(text):
    """从表达末尾拆出时刻，返回 (剩余日期文本, 'HH:MM' 或 None)。"""
    m = _TIME_RE.search(text)
    if not m:
        return text.strip(), None
    period = m.group("period") or ""
    h_raw = m.group("h1") if m.group("h1") is not None else m.group("h2")
    hour = _to_int(h_raw)
    if hour is None:
        return text.strip(), None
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
            return text.strip(), None
    else:
        minute = 0
    if not 0 <= minute <= 59:
        raise ValueError(f"分钟超出范围：{m.group(0).strip()}")
    if period:
        if hour > 23:
            raise ValueError(f"小时超出范围：{m.group(0).strip()}")
        if period == "凌晨":
            if hour == 12:
                hour = 0
        elif period in ("早上", "早晨", "清晨", "上午"):
            if hour > 12:
                raise ValueError(f"小时超出范围：{m.group(0).strip()}")
        elif period == "中午":
            if 1 <= hour <= 3:
                hour += 12
            elif hour > 12:
                raise ValueError(f"小时超出范围：{m.group(0).strip()}")
        else:  # 下午 / 傍晚 / 晚上 / 晚间 / 夜里 / 夜晚
            if 1 <= hour <= 11:
                hour += 12
            elif hour > 23:
                raise ValueError(f"小时超出范围：{m.group(0).strip()}")
    if not 0 <= hour <= 23:
        raise ValueError(f"小时超出范围：{m.group(0).strip()}")
    rest = text[:m.start()].strip(" ，,的")
    return rest, f"{hour:02d}:{minute:02d}"


def _parse_date_text(text, base):
    """把日期表达解析为 (date, explanation)。"""
    s = text.strip(" ，,的")
    if not s:
        return base, "未指定日期，按基准日"

    m = _FULL_DATE_RE.match(s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return _mk_date(y, mo, d, s), f"绝对日期 {y:04d}-{mo:02d}-{d:02d}"

    m = _MONTH_DAY_RE.match(s)
    if m:
        mo = int(m.group(1) or m.group(3))
        d = int(m.group(2) or m.group(4))
        y = base.year
        try:
            cand = date(y, mo, d)
        except ValueError:
            raise ValueError(f"日期不存在：{s}")
        if cand < base:
            y += 1
            cand = _mk_date(y, mo, d, s)
            return cand, f"{s} 在今年已过，按规则取明年（{cand.isoformat()}）"
        return cand, f"{s} 取今年（{cand.isoformat()}）"

    m = _DAY_ONLY_RE.match(s)
    if m:
        d = int(m.group(1))
        y, mo = base.year, base.month
        try:
            cand = date(y, mo, d)
        except ValueError:
            raise ValueError(f"日期不存在：{s}")
        if cand < base:
            total = y * 12 + (mo - 1) + 1
            y, mo = divmod(total, 12)
            mo += 1
            try:
                cand = date(y, mo, d)
            except ValueError:
                raise ValueError(f"日期不存在：{s}")
            return cand, f"本月 {s} 已过，按规则取下月（{cand.isoformat()}）"
        return cand, f"取本月 {s}（{cand.isoformat()}）"

    if s in _REL_DAYS:
        offset = _REL_DAYS[s]
        return base + timedelta(days=offset), {"今天": "基准日当天", "今日": "基准日当天", "当天": "基准日当天"}.get(s, f"相对基准日 {offset:+d} 天")

    m = _WEEKDAY_RE.match(s)
    if m:
        pre = m.group("pre") or ""
        wd = _WD_MAP[m.group("wd")]
        monday = base - timedelta(days=base.isoweekday() - 1)
        target = monday + timedelta(days=wd - 1)
        if pre in ("这", "本"):
            note = "本周对应日期" + ("（已过）" if target < base else "")
            return target, note
        if pre == "下":
            return target + timedelta(days=7), "下周对应日期"
        if pre == "下下":
            return target + timedelta(days=14), "下下周对应日期"
        if pre == "上":
            return target - timedelta(days=7), "上周对应日期"
        if target < base:
            target += timedelta(days=7)
            return target, "最近的下一次该星期（本周已过，顺延一周）"
        return target, "最近的下一次该星期"

    m = _OFFSET_RE.match(s)
    if m:
        n = _to_int(m.group("n"))
        if n is None:
            raise ValueError(f"无法识别的时间表达：{text}")
        unit = m.group("unit")
        if unit in ("天", "日"):
            return base + timedelta(days=n), f"基准日加 {n} 天"
        if unit in ("周", "星期", "个星期"):
            return base + timedelta(days=n * 7), f"基准日加 {n} 周"
        if unit in ("月", "个月"):
            return _add_months(base, n), f"基准日加 {n} 个月"
        y = base.year + n
        try:
            cand = base.replace(year=y)
        except ValueError:  # 2 月 29 日顺延到 2 月 28 日
            cand = base.replace(year=y, day=28)
        return cand, f"基准日加 {n} 年"

    raise ValueError(f"无法识别的时间表达：{text}")


def resolve_datetime(expr, base=None):
    """解析日期（可带时刻）表达。base 可为 date 或 'YYYY-MM-DD'。

    返回 {"date": "YYYY-MM-DD", "time": "HH:MM"|None, "datetime": 可选, "weekday": "周三", "explanation": str}
    """
    if isinstance(base, str):
        base = date.fromisoformat(base[:10])
    base = base or date.today()
    text = _normalize(expr)
    if not text:
        raise ValueError("时间表达不能为空")
    rest, tm = _split_time(text)
    if rest:
        d, explain = _parse_date_text(rest, base)
    else:
        d, explain = base, "未指定日期，按基准日"
    out = {
        "date": d.isoformat(),
        "time": tm,
        "weekday": WEEKDAYS[d.isoweekday() - 1],
        "explanation": explain,
    }
    if tm:
        out["datetime"] = f"{d.isoformat()}T{tm}"
    return out


def resolve_lead(expr):
    """解析提前提醒表达，返回分钟数（0–525600）。"""
    text = _normalize(expr)
    if not text:
        return 0
    if re.fullmatch(r"\d+", text):
        minutes = int(text)
        if minutes > MAX_LEAD_MINUTES:
            raise ValueError("提前提醒最多 365 天")
        return minutes
    m = _LEAD_RE.match(text)
    if not m:
        raise ValueError(f"无法识别的提前提醒表达：{expr}")
    raw = m.group("n")
    if raw == "半":
        n = 0.5
    elif re.fullmatch(r"\d+(?:\.\d+)?", raw):
        n = float(raw)
    else:
        n = _to_int(raw)
        if n is None:
            raise ValueError(f"无法识别的提前提醒表达：{expr}")
    minutes = int(round(n * _LEAD_UNITS[m.group("unit")]))
    if minutes > MAX_LEAD_MINUTES:
        raise ValueError("提前提醒最多 365 天")
    return max(0, minutes)
