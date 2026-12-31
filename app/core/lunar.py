"""纯标准库农历、二十四节气与节日换算（1900-2100）。

数据为公开天文历算常数，不涉及任何第三方代码；换算逻辑独立实现。
用于日历格展示农历/节气/节日，以及按农历重复的生日、纪念日。
"""

from datetime import date, datetime, timedelta

# 1900-2100 年农历编码：低 4 位为闰月月份，bit4~15 为 12 个月大小月（1=30 天），
# bit16 为闰月天数（1=30 天），最高位 bit17 为当年正月十一至除夕的天数偏移信息。
LUNAR_INFO = [
    0x04bd8, 0x04ae0, 0x0a570, 0x054d5, 0x0d260, 0x0d950, 0x16554, 0x056a0, 0x09ad0, 0x055d2,
    0x04ae0, 0x0a5b6, 0x0a4d0, 0x0d250, 0x1d255, 0x0b540, 0x0d6a0, 0x0ada2, 0x095b0, 0x14977,
    0x04970, 0x0a4b0, 0x0b4b5, 0x06a50, 0x06d40, 0x1ab54, 0x02b60, 0x09570, 0x052f2, 0x04970,
    0x06566, 0x0d4a0, 0x0ea50, 0x06e95, 0x05ad0, 0x02b60, 0x186e3, 0x092e0, 0x1c8d7, 0x0c950,
    0x0d4a0, 0x1d8a6, 0x0b550, 0x056a0, 0x1a5b4, 0x025d0, 0x092d0, 0x0d2b2, 0x0a950, 0x0b557,
    0x06ca0, 0x0b550, 0x15355, 0x04da0, 0x0a5b0, 0x14573, 0x052b0, 0x0a9a8, 0x0e950, 0x06aa0,
    0x0aea6, 0x0ab50, 0x04b60, 0x0aae4, 0x0a570, 0x05260, 0x0f263, 0x0d950, 0x05b57, 0x056a0,
    0x096d0, 0x04dd5, 0x04ad0, 0x0a4d0, 0x0d4d4, 0x0d250, 0x0d558, 0x0b540, 0x0b6a0, 0x195a6,
    0x095b0, 0x049b0, 0x0a974, 0x0a4b0, 0x0b27a, 0x06a50, 0x06d40, 0x0af46, 0x0ab60, 0x09570,
    0x04af5, 0x04970, 0x064b0, 0x074a3, 0x0ea50, 0x06b58, 0x05ac0, 0x0ab60, 0x096d5, 0x092e0,
    0x0c960, 0x0d954, 0x0d4a0, 0x0da50, 0x07552, 0x056a0, 0x0abb7, 0x025d0, 0x092d0, 0x0cab5,
    0x0a950, 0x0b4a0, 0x0baa4, 0x0ad50, 0x055d9, 0x04ba0, 0x0a5b0, 0x15176, 0x052b0, 0x0a930,
    0x07954, 0x06aa0, 0x0ad50, 0x05b52, 0x04b60, 0x0a6e6, 0x0a4e0, 0x0d260, 0x0ea65, 0x0d530,
    0x05aa0, 0x076a3, 0x096d0, 0x04afb, 0x04ad0, 0x0a4d0, 0x1d0b6, 0x0d250, 0x0d520, 0x0dd45,
    0x0b5a0, 0x056d0, 0x055b2, 0x049b0, 0x0a577, 0x0a4b0, 0x0aa50, 0x1b255, 0x06d20, 0x0ada0,
    0x14b63, 0x09370, 0x049f8, 0x04970, 0x064b0, 0x168a6, 0x0ea50, 0x06b20, 0x1a6c4, 0x0aae0,
    0x0a2e0, 0x0d2e3, 0x0c960, 0x0d557, 0x0d4a0, 0x0da50, 0x05d55, 0x056a0, 0x0a6d0, 0x055d4,
    0x052d0, 0x0a9b8, 0x0a950, 0x0b4a0, 0x0b6a6, 0x0ad50, 0x055a0, 0x0aba4, 0x0a5b0, 0x052b0,
    0x0b273, 0x06930, 0x07337, 0x06aa0, 0x0ad50, 0x14b55, 0x04b60, 0x0a570, 0x054e4, 0x0d160,
    0x0e968, 0x0d520, 0x0daa0, 0x16aa6, 0x056d0, 0x04ae0, 0x0a9d4, 0x0a2d0, 0x0d150, 0x0f252,
    0x0d520,
]

MONTH_NAMES = ("", "正", "二", "三", "四", "五", "六", "七", "八", "九", "十", "冬", "腊")
DAY_NAMES = (
    "", "初一", "初二", "初三", "初四", "初五", "初六", "初七", "初八", "初九", "初十",
    "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十",
    "廿一", "廿二", "廿三", "廿四", "廿五", "廿六", "廿七", "廿八", "廿九", "三十",
)

# 二十四节气顺序：小寒起，奇数为「节」，偶数为「气」
TERM_NAMES = (
    "小寒", "大寒", "立春", "雨水", "惊蛰", "春分", "清明", "谷雨",
    "立夏", "小满", "芒种", "夏至", "小暑", "大暑", "立秋", "处暑",
    "白露", "秋分", "寒露", "霜降", "立冬", "小雪", "大雪", "冬至",
)
TERM_OFFSETS = (
    0, 21208, 42467, 63836, 85337, 107014, 128867, 150921,
    173149, 195551, 218072, 240693, 263343, 285989, 308563, 331033,
    353350, 375494, 397447, 419210, 440795, 462224, 483532, 504758,
)

SOLAR_FESTIVALS = {
    (1, 1): "元旦", (2, 14): "情人节", (3, 8): "妇女节", (3, 12): "植树节",
    (4, 1): "愚人节", (5, 1): "劳动节", (5, 4): "青年节", (6, 1): "儿童节",
    (7, 1): "建党节", (8, 1): "建军节", (9, 10): "教师节",
    (10, 1): "国庆节", (12, 24): "平安夜", (12, 25): "圣诞节",
}
LUNAR_FESTIVALS = {
    (1, 1): "春节", (1, 15): "元宵节", (2, 2): "龙抬头", (5, 5): "端午节",
    (7, 7): "七夕", (7, 15): "中元节", (8, 15): "中秋节", (9, 9): "重阳节",
    (12, 8): "腊八节", (12, 23): "小年",
}

_BASE = date(1900, 1, 31)


def _year_days(y):
    info = LUNAR_INFO[y - 1900]
    days = 348 + sum((info >> i) & 1 for i in range(4, 16))
    if info & 0xF:
        days += 30 if info & 0x10000 else 29
    return days


def _month_days(y, m, leap=False):
    if leap:
        return 30 if LUNAR_INFO[y - 1900] & 0x10000 else 29
    return 30 if LUNAR_INFO[y - 1900] & (1 << (15 - (m - 1))) else 29


def _leap_month(y):
    return LUNAR_INFO[y - 1900] & 0xF


def solar_to_lunar(y, m, d):
    """公历年月日 -> (农历年, 农历月, 农历日, 是否闰月)。超出 1900-2100 返回 None。"""
    if not 1900 <= y <= 2100:
        return None
    try:
        offset = (date(y, m, d) - _BASE).days
    except ValueError:
        return None
    if offset < 0:
        return None
    ly = 1900
    while ly <= 2100:
        days = _year_days(ly)
        if offset < days:
            break
        offset -= days
        ly += 1
    else:
        return None
    leap = _leap_month(ly)
    for lm in range(1, 13):
        days = _month_days(ly, lm)
        if offset < days:
            return ly, lm, offset + 1, False
        offset -= days
        if lm == leap:
            days = _month_days(ly, lm, True)
            if offset < days:
                return ly, lm, offset + 1, True
            offset -= days
    return ly, 12, 30, False


def lunar_to_solar(ly, lm, ld, is_leap=False):
    """农历年月日 -> date；不存在返回 None。"""
    if not 1900 <= ly <= 2100 or not 1 <= lm <= 12 or not 1 <= ld <= 30:
        return None
    if is_leap and _leap_month(ly) != lm:
        return None
    if ld > _month_days(ly, lm, is_leap):
        return None
    offset = 0
    for y in range(1900, ly):
        offset += _year_days(y)
    leap = _leap_month(ly)
    for m in range(1, lm):
        offset += _month_days(ly, m)
        if m == leap:
            offset += _month_days(ly, m, True)
    if is_leap:
        # 上方循环已累加非闰月 1..lm-1（含其中的闰月）；进入闰月 lm 前还需累加普通月 lm 本身的天数，
        # 绝不能再加 1..lm 的整段和（否则重复累加，闰月日期整体推后数月甚至跨年）。
        offset += _month_days(ly, lm)
    return _BASE + timedelta(days=offset + ld - 1)


def lunar_label(lm, ld, is_leap=False):
    prefix = "闰" if is_leap else ""
    return f"{prefix}{MONTH_NAMES[lm]}月{DAY_NAMES[ld]}"


def solar_term(y, m, d):
    """返回该公历日对应的节气名（东八区近似，误差一般不超过 1 天）。"""
    if not 1900 <= y <= 2100:
        return ""
    # 每月通常有两个节气：上半月取 (m-1)*2，下半月取 (m-1)*2+1
    idx = 0 if d < 16 else 1
    n = (m - 1) * 2 + idx
    base = datetime(1900, 1, 6, 2, 5)
    delta = timedelta(milliseconds=31556925974.7 * (y - 1900) + TERM_OFFSETS[n] * 60000)
    term_day = (base + delta).date()
    return TERM_NAMES[n] if term_day == date(y, m, d) else ""


def _nth_weekday(y, m, wd, n):
    """第 n 个星期 wd（0=周一），如母亲节 n=2 wd=6。"""
    first = date(y, m, 1)
    delta = (wd - first.weekday()) % 7
    return first + timedelta(days=delta + 7 * (n - 1))


def day_info(d):
    """返回某日的农历、节气、节日、放假调休、国家纪念日与扩展历法信息。d 可为 date 或字符串。"""
    if isinstance(d, str):
        d = date.fromisoformat(d)
    lu = solar_to_lunar(d.year, d.month, d.day)
    if not lu:
        base = {"lunar": "", "lunar_month": 0, "lunar_day": 0, "lunar_leap": False,
                "festival": "", "solar_term": "", "important": False}
    else:
        ly, lm, ld, leap = lu
        festival = SOLAR_FESTIVALS.get((d.month, d.day), "")
        if not festival:
            festival = LUNAR_FESTIVALS.get((lm, ld), "") if not leap else ""
        if not festival:
            if d == _nth_weekday(d.year, 5, 6, 2):
                festival = "母亲节"
            elif d == _nth_weekday(d.year, 6, 6, 3):
                festival = "父亲节"
            elif d == _nth_weekday(d.year, 11, 3, 4):
                festival = "感恩节"
        term = solar_term(d.year, d.month, d.day)
        base = {
            "lunar": lunar_label(lm, ld, leap),
            "lunar_month": lm,
            "lunar_day": ld,
            "lunar_leap": leap,
            "festival": festival,
            "solar_term": term,
            "important": bool(festival or term),
        }
    from . import holidays
    return holidays.decorate(d, base)
