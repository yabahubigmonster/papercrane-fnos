"""节假日、官方放假调休安排（国务院办公厅通知）、国家纪念日 / 国家公祭日与历法扩展信息。

原则：
- 放假「休 / 班」只标在国务院办公厅已正式公布通知的年份（当前收录 2025、2026、2027），绝不臆测调休。
- 国家公祭日与纪念日使用官方规范名称与庄重说明（不与普通节庆混色）。
"""

from datetime import date, datetime, timedelta
import math

NOTICE_YEARS = (2025, 2026, 2027)
NOTICE_SOURCE = "国务院办公厅历年《部分节假日安排的通知》（国办发明电〔2025〕7号、国办发明电〔2026〕10号等）"

# (假期名, 放假开始, 放假结束, [调休上班日期...])
OFFICIAL_SCHEDULES = [
    # 2025 年（国务院办公厅 2024-11-12 发布）
    ("元旦", "2025-01-01", "2025-01-01", []),
    ("春节", "2025-01-28", "2025-02-04", ["2025-01-26", "2025-02-08"]),
    ("清明节", "2025-04-04", "2025-04-06", []),
    ("劳动节", "2025-05-01", "2025-05-05", ["2025-04-27"]),
    ("端午节", "2025-05-31", "2025-06-02", []),
    ("国庆节、中秋节", "2025-10-01", "2025-10-08", ["2025-09-28", "2025-10-11"]),
    # 2026 年（国办发明电〔2025〕7 号，2025-11-04 发布）
    ("元旦", "2026-01-01", "2026-01-03", ["2026-01-04"]),
    ("春节", "2026-02-15", "2026-02-23", ["2026-02-14", "2026-02-28"]),
    ("清明节", "2026-04-04", "2026-04-06", []),
    ("劳动节", "2026-05-01", "2026-05-05", ["2026-05-09"]),
    ("端午节", "2026-06-19", "2026-06-21", []),
    ("中秋节", "2026-09-25", "2026-09-27", []),
    ("国庆节", "2026-10-01", "2026-10-07", ["2026-09-20", "2026-10-10"]),
    # 2027 年（国办发明电〔2026〕10 号，2026-11-05 发布）
    ("元旦", "2027-01-01", "2027-01-03", []),
    ("春节", "2027-02-05", "2027-02-13", ["2027-01-31", "2027-02-14"]),
    ("清明节", "2027-04-03", "2027-04-05", []),
    ("劳动节", "2027-05-01", "2027-05-05", ["2027-05-08"]),
    ("端午节", "2027-06-09", "2027-06-09", []),
    ("中秋节", "2027-09-15", "2027-09-15", []),
    ("国庆节", "2027-10-01", "2027-10-07", ["2027-09-26", "2027-10-09"]),
]


def _build_schedule_map():
    mp = {}
    for name, s, e, workdays in OFFICIAL_SCHEDULES:
        ds, de = date.fromisoformat(s), date.fromisoformat(e)
        span = (ds, de)
        total = (de - ds).days + 1
        cur = ds
        while cur <= de:
            mp[cur] = {
                "off": True, "name": name, "span": span, "days_count": total,
                "work": False,
            }
            cur += timedelta(days=1)
        for w in workdays:
            wd = date.fromisoformat(w)
            mp[wd] = {
                "off": False, "name": name, "span": span, "days_count": total,
                "work": True,
            }
    return mp


_SCHEDULE_MAP = _build_schedule_map()


# 国家纪念日 / 国家公祭日（官方规范名称）
# short 用于月格紧凑展示，name 为正式全称
NATIONAL_MEMORIALS = {
    (9, 3): {
        "short": "抗战胜利纪念日",
        "name": "中国人民抗日战争胜利纪念日",
        "badge": "国家纪念日",
        "note": "2014年全国人大常委会决定设立，铭记中国人民抗日战争胜利，国家举行纪念活动。",
    },
    (9, 18): {
        "short": "九一八纪念日",
        "name": "九一八事变纪念日",
        "badge": "国家纪念日",
        "note": "铭记九一八事变、勿忘国耻；每年9月18日多地鸣响防空警报缅怀先烈。",
    },
    (9, 30): {
        "short": "烈士纪念日",
        "name": "烈士纪念日",
        "badge": "国家纪念日",
        "note": "2014年全国人大常委会决定设立，每年9月30日国家举行向人民英雄敬献花篮仪式。",
    },
    (12, 13): {
        "short": "国家公祭日",
        "name": "南京大屠杀死难者国家公祭日",
        "badge": "国家公祭日",
        "note": "2014年全国人大常委会决定设立，每年12月13日国家举行公祭仪式，悼念南京大屠杀死难者。",
    },
}

# 国家级主题日 / 行业性节日（补充日历信息；不挤掉主要传统节日）
EXTRA_OBSERVANCES = {
    (1, 10): [("中国人民警察节", "observance", "行业节日")],
    (3, 15): [("国际消费者权益日", "observance", "主题日")],
    (4, 15): [("全民国家安全教育日", "observance", "国家主题日")],
    (4, 22): [("世界地球日", "observance", "主题日")],
    (4, 23): [("世界读书日", "observance", "主题日")],
    (4, 24): [("中国航天日", "observance", "主题日")],
    (5, 12): [("国际护士节", "festival", "节日"), ("全国防灾减灾日", "observance", "国家主题日")],
    (7, 1): [("香港回归纪念日", "observance", "纪念日")],
    (7, 11): [("中国航海日", "observance", "主题日")],
    (8, 8): [("全民健身日", "observance", "主题日")],
    (8, 19): [("中国医师节", "observance", "行业节日")],
    (11, 8): [("中国记者节", "observance", "行业节日")],
    (11, 9): [("全国消防日", "observance", "国家主题日")],
    (12, 2): [("全国交通安全日", "observance", "国家主题日")],
    (12, 4): [("国家宪法日", "observance", "国家主题日")],
    (12, 20): [("澳门回归纪念日", "observance", "纪念日")],
}

LUNAR_EXTRA = {
    (10, 1): ("寒衣节", "traditional", "传统节日"),
    (10, 15): ("下元节", "traditional", "传统节日"),
}

# 法定节假日名称（用于给节日的节日徽章标注“法定节假日”）
STATUTORY_NAMES = {"元旦", "除夕", "春节", "清明节", "清明", "劳动节", "端午节", "中秋节", "国庆节"}

STEMS = "甲乙丙丁戊己庚辛壬癸"
BRANCHES = "子丑寅卯辰巳午未申酉戌亥"
ZODIACS = "鼠牛虎兔龙蛇马羊猴鸡狗猪"
CONSTELLATIONS = [
    ((1, 20), "水瓶座"), ((2, 19), "双鱼座"), ((3, 21), "白羊座"), ((4, 20), "金牛座"),
    ((5, 21), "双子座"), ((6, 21), "巨蟹座"), ((7, 23), "狮子座"), ((8, 23), "处女座"),
    ((9, 23), "天秤座"), ((10, 24), "天蝎座"), ((11, 22), "射手座"), ((12, 22), "摩羯座"),
]
MOON_PHASES = ("新月", "娥眉月", "上弦月", "盈凸月", "满月", "亏凸月", "下弦月", "残月")


def ganzhi_zodiac(lunar_year):
    if not lunar_year:
        return "", ""
    off = lunar_year - 4
    gz = STEMS[off % 10] + BRANCHES[off % 12]
    return gz + "年", ZODIACS[off % 12]


def constellation(month, day):
    val = month * 100 + day
    cur = "摩羯座"
    for (m, d), name in CONSTELLATIONS:
        if val >= m * 100 + d:
            cur = name
        else:
            break
    return cur


def moon_phase(d):
    """近似月相（朔望月 29.53058885 天，参考历元 2000-01-06 18:14 北京时间）。"""
    ref = datetime(2000, 1, 6, 18, 14)
    cur = datetime(d.year, d.month, d.day, 12, 0)
    age = (cur - ref).total_seconds() / 86400.0 % 29.530588853
    frac = age / 29.530588853
    idx = int(frac * 8 + 0.5) % 8
    illum = int(round((1 - math.cos(2 * math.pi * frac)) / 2 * 100))
    return MOON_PHASES[idx], illum


def _is_chuxi(d):
    from . import lunar
    nxt = d + timedelta(days=1)
    lu = lunar.solar_to_lunar(nxt.year, nxt.month, nxt.day)
    return bool(lu and lu[1] == 1 and lu[2] == 1 and not lu[3])


def decorate(d, base):
    """把农历基础结果扩展为完整日历信息（lunar.day_info 末尾调用）。"""
    from . import lunar

    m, day = d.month, d.day
    lu_lm, lu_ld, lu_leap = base.get("lunar_month", 0), base.get("lunar_day", 0), base.get("lunar_leap", False)
    term = base.get("solar_term", "")
    fest = base.get("festival", "")

    items = []

    def add(name, short, category, badge):
        if not name:
            return
        if any(x["name"] == name for x in items):
            return
        items.append({"name": name, "short": short or name, "category": category, "badge": badge})

    # 法定节假日主体 + 传统节日（沿用原主节日判定，同时把清明/除夕等补齐到 festivals 数组）
    if fest:
        if fest in ("元旦", "春节", "劳动节", "端午节", "中秋节", "国庆节"):
            add(fest, fest, "statutory", "法定节假日")
        elif fest in ("清明节",):
            add(fest, fest, "statutory", "法定节假日")
        elif term and fest == term:
            add(fest, fest, "term", "节气")
        elif fest in ("元宵",):
            add(fest, fest, "traditional", "传统节日")
        else:
            traditional_set = {"元宵节", "龙抬头", "七夕", "中元节", "重阳节", "腊八节", "小年"}
            add(fest, fest, "traditional" if fest in traditional_set else "festival",
                "传统节日" if fest in traditional_set else "纪念日 / 节日")

    if term:
        if term == "清明":
            add("清明节", "清明节", "statutory", "法定节假日")
        else:
            add(term, term, "term", "节气")

    # 除夕（腊月最后一天，可能是廿九也可能是三十）
    is_cx = _is_chuxi(d)
    if is_cx:
        base["festival"] = "除夕"
        add("除夕", "除夕", "statutory", "法定节假日 · 传统节日")

    # 农历额外传统节日（不与已有主节日冲突）
    if not lu_leap and (lu_lm, lu_ld) in LUNAR_EXTRA:
        nm, cat, badge = LUNAR_EXTRA[(lu_lm, lu_ld)]
        add(nm, nm, cat, badge)
    if term == "秋分":
        add("中国农民丰收节", "农民丰收节", "observance", "国家主题日")

    # 寒食节：清明节气前一天（与清明传统相邻）
    prev = d - timedelta(days=1)
    if lunar.solar_term(prev.year, prev.month, prev.day) == "清明":
        add("寒食节", "寒食节", "traditional", "传统节日")

    # 国家纪念日 / 公祭日（单独字段 + 加入 festivals 数组）
    mem = NATIONAL_MEMORIALS.get((m, day))
    if mem:
        add(mem["name"], mem["short"], "memorial", mem["badge"])

    # 其他公历节日（如植树节、妇女节、青年节等，未成为主节日的也补充进 festivals 列表）
    solar_nm = lunar.SOLAR_FESTIVALS.get((m, day))
    if solar_nm:
        badge = "法定节假日" if solar_nm in STATUTORY_NAMES else "纪念日 / 节日"
        cat = "statutory" if solar_nm in STATUTORY_NAMES else "festival"
        add(solar_nm, solar_nm, cat, badge)

    for nm, cat, badge in EXTRA_OBSERVANCES.get((m, day), []):
        add(nm, nm, cat, badge)

    # 官方放假 / 调休标记（严格只标已公布通知年份）
    sc = _SCHEDULE_MAP.get(d)
    day_off, holiday_period, holiday_span, workday_note = "", "", "", ""
    if sc:
        holiday_period = sc["name"]
        if sc["off"]:
            day_off = "休"
            ds, de = sc["span"]
            holiday_span = f"{ds.month}月{ds.day}日–{de.month}月{de.day}日 · 共{sc['days_count']}天（{sc['name']}假期）"
        elif sc["work"]:
            day_off = "班"
            workday_note = f"{sc['name']}调休上班（法定上班日）"

    # 排序：法定节假日/传统节日 > 国家纪念日/公祭日 > 节气 > 其他
    order = {"statutory": 0, "traditional": 1, "memorial": 2, "term": 3, "festival": 4, "observance": 5}
    items.sort(key=lambda x: order.get(x["category"], 9))

    # 干支生肖按农历年（民俗习惯），月相为近似天文值
    from . import lunar as _l
    lu = _l.solar_to_lunar(d.year, d.month, d.day)
    ly = lu[0] if lu else 0
    gz, zodiac = ganzhi_zodiac(ly)
    mphase, millum = moon_phase(d)

    base.update({
        "festival": base.get("festival") or "",
        "festivals": items,
        "memorial": mem["short"] if mem else "",
        "memorial_full": mem["name"] if mem else "",
        "memorial_note": mem["note"] if mem else "",
        "memorial_badge": mem["badge"] if mem else "",
        "day_off": day_off,
        "holiday_period": holiday_period,
        "holiday_span": holiday_span,
        "workday_note": workday_note,
        "is_chuxi": is_cx,
        "ganzhi": gz,
        "zodiac": zodiac,
        "constellation": constellation(m, day),
        "moon_phase": mphase,
        "moon_illum": millum,
        "day_of_year": d.timetuple().tm_yday,
        "week_of_year": d.isocalendar()[1],
    })
    base["important"] = bool(base["festival"] or term or mem)
    return base


CALENDAR_EXTRA_KEYS = (
    "lunar_month", "lunar_day", "lunar_leap", "festivals", "memorial", "memorial_full",
    "memorial_note", "memorial_badge", "day_off", "holiday_period", "holiday_span",
    "workday_note", "is_chuxi", "ganzhi", "zodiac", "constellation", "moon_phase",
    "moon_illum", "day_of_year", "week_of_year",
)
