"""日历规则引擎：把事项按重复/历法/截止规则展开为具体日期。

同时服务于日历视图展示与推送调度，保证「看到的」和「推送的」完全一致。
"""

import calendar as _cal
from datetime import date, datetime, timedelta

from . import lunar, timezones

MAX_OCCURRENCES = 4000


def _parse_date(s):
    return date.fromisoformat(str(s)[:10])


def _add_months(d, months):
    total = d.year * 12 + (d.month - 1) + months
    y, m = divmod(total, 12)
    m += 1
    return date(y, m, min(d.day, _cal.monthrange(y, m)[1]))


def _nth_weekday(y, m, nth, wd):
    """某月第 nth 个星期 wd（ISO 1=周一..7=周日），nth=-1 表示最后一个。"""
    last = _cal.monthrange(y, m)[1]
    if nth == -1:
        d = date(y, m, last)
        return d - timedelta(days=(d.isoweekday() - wd) % 7)
    first = date(y, m, 1)
    d = first + timedelta(days=(wd - first.isoweekday()) % 7 + 7 * (nth - 1))
    if nth > 0 and d.month != m:
        return None
    return d


def _lunar_occurrence_in_year(y, lm, ld, leap):
    """农历重复在公历年份 y 的触发日期：优先同月型，三十遇小月回落二十九，闰月无闰再回落非闰月。"""
    day_candidates = [30, 29] if ld == 30 else [ld]
    leap_candidates = [leap, False] if leap else [leap]
    for leap_flag in leap_candidates:
        for dc in day_candidates:
            d = lunar.lunar_to_solar(y, lm, dc, leap_flag)
            if d is not None:
                return d
    return None


def _weekdays_of(item):
    raw = str(item.get("weekdays") or "").strip()
    out = []
    for part in raw.replace("，", ",").split(","):
        part = part.strip()
        if part.isdigit() and 1 <= int(part) <= 7:
            v = int(part)
            if v not in out:
                out.append(v)
    return sorted(out) or [int(_parse_date(item["date"]).isoweekday())]


def _month_weekday_of(item):
    raw = str(item.get("month_weekday") or "").strip()
    if not raw:
        return None
    parts = [p.strip() for p in raw.replace("，", ",").split(",")]
    if len(parts) != 2:
        return None
    try:
        nth, wd = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if nth not in (-1, 1, 2, 3, 4, 5) or not 1 <= wd <= 7:
        return None
    return nth, wd


def iter_occurrences(item, start_date, end_date, limit=MAX_OCCURRENCES):
    """返回 [start_date, end_date] 内该事项的所有触发日期（date 列表，升序去重）。

    ordinal 表示「自起始日算起的第几次触发」，因此 end_count 不受查询起点影响。
    """
    try:
        base = _parse_date(item["date"])
        start = _parse_date(start_date)
        end = _parse_date(end_date)
    except (ValueError, KeyError, TypeError):
        return []
    if start > end:
        return []

    end_limit = end
    if item.get("end_date"):
        try:
            end_limit = min(end_limit, _parse_date(item["end_date"]))
        except ValueError:
            pass
    if end_limit < base or end_limit < start:
        return []
    start = max(start, base)

    try:
        interval = max(1, int(item.get("interval") or 1))
    except (ValueError, TypeError):
        interval = 1
    try:
        max_count = max(0, int(item.get("end_count") or 0))
    except (ValueError, TypeError):
        max_count = 0
    repeat = item.get("repeat") or "once"
    lunar_mode = str(item.get("calendar") or "solar") == "lunar" and repeat == "yearly"

    found = []
    seen = set()

    def emit(d, ordinal, show=True):
        if d is None or d < base or d > end_limit:
            return False
        if max_count and ordinal > max_count:
            return True
        if show and d >= start and d not in seen:
            seen.add(d)
            found.append(d)
            if len(found) >= limit:
                return True
        return False

    if repeat == "once":
        emit(base, 1)
        return found

    if repeat == "daily":
        k0 = max(0, (start - base).days // interval - 1)
        k_max = (end_limit - base).days // interval
        if max_count:
            k_max = min(k_max, max_count - 1)
        for k in range(k0, k_max + 1):
            if emit(base + timedelta(days=k * interval), k + 1):
                break
        return found

    if repeat == "weekly":
        wds = _weekdays_of(item)
        step = 7 * interval
        anchor = base - timedelta(days=base.isoweekday() - 1)  # 包含起始日的那一周周一
        first_week_count = sum(1 for wd in wds if wd >= base.isoweekday())
        per_week = len(wds)
        k0 = max(0, (start - anchor).days // step - 1)
        k_max = (end_limit - anchor).days // step + 1
        for k in range(k0, k_max + 1):
            week_start = anchor + timedelta(days=k * step)
            ordinal = 0 if k == 0 else first_week_count + (k - 1) * per_week
            for wd in wds:
                d = week_start + timedelta(days=wd - 1)
                if d < base:
                    continue
                ordinal += 1
                if max_count and ordinal > max_count:
                    return found
                if emit(d, ordinal):
                    return found
        return found

    if repeat == "monthly":
        mw = _month_weekday_of(item)
        day_mode = str(item.get("monthly_day_mode") or "last_day")
        if not mw and day_mode == "last_day":
            # 默认回落月末：与旧版默认路径完全等价（ordinal=k+1）
            m0 = (start.year * 12 + start.month - 1) - (base.year * 12 + base.month - 1)
            k0 = max(0, m0 // interval - 1)
            k_max = ((end_limit.year * 12 + end_limit.month - 1) -
                     (base.year * 12 + base.month - 1)) // interval
            if max_count:
                k_max = min(k_max, max_count - 1)
            for k in range(k0, k_max + 1):
                ym = (base.year * 12 + base.month - 1) + k * interval
                y, m = divmod(ym, 12)
                m += 1
                d = date(y, m, min(base.day, _cal.monthrange(y, m)[1]))
                if emit(d, k + 1):
                    break
            return found

        base_ym = base.year * 12 + base.month - 1
        end_ym = (end_limit.year * 12 + end_limit.month - 1) - base_ym
        mw_ordinal = 0
        seq = 0
        # 从 k=0 数起，保证序号自起始锚点累计，不受查询窗口 start 影响；候选月按 k*interval 对齐，缺日跳过不平移
        for k in range(max(0, end_ym) // interval + 1):
            ym = base_ym + k * interval
            y, m = divmod(ym, 12)
            m += 1
            if mw:
                # month_weekday 分支：第 5 个星期溢出到下月（d=None）不占触发序号；
                # 首月命中日早于 base 的属于「还没开始」，同样不占触发序号（与 weekly 首周口径一致）
                d = _nth_weekday(y, m, mw[0], mw[1])
                if d is None or d < base:
                    continue
                mw_ordinal += 1
                if d > end_limit or (max_count and mw_ordinal > max_count):
                    break
                if d >= start and d not in seen:
                    seen.add(d)
                    found.append(d)
                    if len(found) >= limit:
                        return found
            else:
                # skip 缺日策略分支：无该日期的月份跳过且不占 seq（seq 只计真实触发的次数）
                if base.day > _cal.monthrange(y, m)[1]:
                    continue
                d = date(y, m, base.day)
                if d < base:
                    continue
                seq += 1
                if d > end_limit or (max_count and seq > max_count):
                    break
                if d >= start and d not in seen:
                    seen.add(d)
                    found.append(d)
                    if len(found) >= limit:
                        return found
        return found

    if repeat == "yearly":
        if lunar_mode:
            lu = lunar.solar_to_lunar(base.year, base.month, base.day)
            if not lu:
                return found
            _, lm, ld, leap = lu
            y0 = max(base.year, start.year - 1)
            y = base.year + ((y0 - base.year) // interval) * interval
            while y <= end_limit.year + 1:
                ordinal = (y - base.year) // interval + 1
                d = _lunar_occurrence_in_year(y, lm, ld, leap)
                if emit(d, ordinal):
                    break
                y += interval
            return found
        y0 = max(base.year, start.year - 1)
        k0 = max(0, (y0 - base.year) // interval)
        k_max = (end_limit.year - base.year) // interval
        if max_count:
            k_max = min(k_max, max_count - 1)
        for k in range(k0, k_max + 1):
            y = base.year + k * interval
            try:
                d = base.replace(year=y)
            except ValueError:  # 2 月 29 日在平年降为 2 月 28 日
                d = base.replace(year=y, day=28)
            if emit(d, k + 1):
                break
        return found

    return found


def occurrence_times(item, start, days):
    """供调度器使用：返回 [start-1天, start+days天] 内的具体触发时刻（带时区）。

    v0.0.14：若事项指定了 tz（IANA），按该时区的墙上时间生成日期/时刻，再转成带偏移的
    绝对时刻参与比较；跨夏令时重复规则不会漂移。
    """
    lead_start = (start - timedelta(days=1)).date()
    end_date = (start + timedelta(days=days)).date()
    try:
        hh, mm = (int(x) for x in str(item.get("time") or "09:00").split(":")[:2])
    except (ValueError, AttributeError):
        hh, mm = 9, 0
    tzinfo_ = timezones.tz_for((item or {}).get("tz"))
    dates = iter_occurrences(item, lead_start, end_date)
    out = []
    for d in dates:
        try:
            dt = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tzinfo_)
        except ValueError:
            # 历史库可能残留 25:00 等脏时间；跳过坏行，不阻塞其它提醒。
            continue
        if dt >= start - timedelta(days=1):
            out.append(dt)
    return out


def _lookahead_days(item):
    """按重复规则与间隔估算「下一次触发」最远可能间隔的天数。"""
    repeat = item.get("repeat") or "once"
    try:
        interval = max(1, int(item.get("interval") or 1))
    except (ValueError, TypeError):
        interval = 1
    if repeat == "yearly":
        return 370 * interval + 60
    if repeat == "monthly":
        # 月内缺日跳过（skip / 第 5 个星期缺失）时最多要跨满一轮 12 个候选月
        return 384 * interval + 60
    if repeat == "weekly":
        return 7 * interval + 21
    if repeat == "daily":
        return interval + 2
    return 7


def next_occurrence(item, on_date=None):
    """返回 on_date（含）之后的下一次触发日期。"""
    on = on_date or date.today()
    if isinstance(on, str):
        on = _parse_date(on)
    horizon = on + timedelta(days=max(800, _lookahead_days(item)))
    dates = iter_occurrences(item, on, horizon, limit=1)
    return dates[0] if dates else None


def elapsed_anniversary(item, on_date=None):
    """纪念日从起始日到今天已经过去多久（仅内置「纪念日」类型且起始日不晚于今天）。

    返回 {"days": N, "text": "已经过去 N 天"}；否则 None。用作页面上的温馨提示与模板变量。
    """
    if not item or str(item.get("kind") or "") != "anniversary":
        return None
    if isinstance(on_date, str):
        on_date = _parse_date(on_date)
    on = on_date or date.today()
    try:
        base = _parse_date(item.get("date"))
    except (ValueError, TypeError):
        return None
    if base > on:
        return None
    days = (on - base).days
    return {"days": days, "text": f"已经过去 {days} 天"}


def countdown(item, on_date=None):
    """返回距下一次触发的天数与第几次周年/纪念日，展示在日历与事项列表。"""
    on = on_date or date.today()
    if isinstance(on, str):
        on = _parse_date(on)
    try:
        base = _parse_date(item["date"])
    except (ValueError, KeyError, TypeError):
        return None
    nxt = next_occurrence(item, on)
    if not nxt:
        return None
    days = (nxt - on).days
    anniversary = None
    if item.get("repeat") == "yearly":
        years = nxt.year - base.year
        if years > 0 and item.get("kind") == "birthday":
            anniversary = f"{years} 周岁"
        elif years > 0:
            anniversary = f"{years} 周年"
    label = "今天" if days == 0 else (f"还有 {days} 天" if days > 0 else f"已过 {-days} 天")
    return {"date": nxt.isoformat(), "days": days, "label": label, "anniversary": anniversary}


def month_grid_days(year, month, week_start=1):
    """返回月视图所需的 42 天（6 行 × 7 列）。week_start=1 周一 / 0 周日。"""
    first = date(year, month, 1)
    offset = (first.weekday() - (week_start - 1)) % 7 if week_start == 1 else (first.weekday() + 1) % 7
    start = first - timedelta(days=offset)
    return [start + timedelta(days=i) for i in range(42)]
