"""时区支持（纯标准库）：为每条事项按「用户选定的 IANA 时区」解释墙上时间，并按该时刻推送。

设计要点：
- 事项保存 `tz`（IANA 名，如 Asia/Shanghai；留空 = 跟随服务器本地时区），日期/时间始终按该时区的
  墙上时钟解释；调度时再换算成带偏移的时刻写入 occurrences，因此重复规则跨夏令时不会漂移
  （每天 09:00 仍然是当地 09:00，而不是固定间隔 24 小时）。
- fnOS / Linux 上 zoneinfo 读取系统 tzdata，完整支持夏令时。本地 Windows 调试环境若没有
  tzdata，会退回到下表里的标准时间固定偏移（不处理夏令时），保证功能仍可测试。
- 夏令时边界策略：春季跳过的本地时刻按 Python zoneinfo 默认规则顺延（如 02:30 → 03:30），
  秋季重复的本地时刻取第一次（fold=0），同一实例只生成一次，不会重复推送。
"""

from datetime import datetime, timedelta, timezone, tzinfo

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except Exception:  # pragma: no cover 极老 Python
    ZoneInfo = None
    ZoneInfoNotFoundError = Exception

# (IANA, 中文说明, 标准时间偏移分钟) —— 覆盖常见华人/跨境使用地区
_ZONE_ROWS = [
    ("Asia", "Asia/Shanghai", "中国标准时间（北京 / 上海）", 480),
    ("Asia", "Asia/Hong_Kong", "中国香港", 480),
    ("Asia", "Asia/Taipei", "中国台湾（台北）", 480),
    ("Asia", "Asia/Tokyo", "日本（东京）", 540),
    ("Asia", "Asia/Seoul", "韩国（首尔）", 540),
    ("Asia", "Asia/Singapore", "新加坡", 480),
    ("Asia", "Asia/Kuala_Lumpur", "马来西亚（吉隆坡）", 480),
    ("Asia", "Asia/Bangkok", "泰国（曼谷）", 420),
    ("Asia", "Asia/Ho_Chi_Minh", "越南（胡志明市）", 420),
    ("Asia", "Asia/Jakarta", "印度尼西亚（雅加达）", 420),
    ("Asia", "Asia/Manila", "菲律宾（马尼拉）", 480),
    ("Asia", "Asia/Kolkata", "印度（加尔各答）", 330),
    ("Asia", "Asia/Karachi", "巴基斯坦（卡拉奇）", 300),
    ("Asia", "Asia/Dhaka", "孟加拉国（达卡）", 360),
    ("Asia", "Asia/Dubai", "阿联酋（迪拜）", 240),
    ("Asia", "Asia/Riyadh", "沙特阿拉伯（利雅得）", 180),
    ("Europe", "Europe/London", "英国（伦敦）", 0),
    ("Europe", "Europe/Paris", "法国（巴黎）", 60),
    ("Europe", "Europe/Berlin", "德国（柏林）", 60),
    ("Europe", "Europe/Madrid", "西班牙（马德里）", 60),
    ("Europe", "Europe/Rome", "意大利（罗马）", 60),
    ("Europe", "Europe/Amsterdam", "荷兰（阿姆斯特丹）", 60),
    ("Europe", "Europe/Moscow", "俄罗斯（莫斯科）", 180),
    ("Europe", "Europe/Istanbul", "土耳其（伊斯坦布尔）", 180),
    ("America", "America/New_York", "美国东部（纽约）", -300),
    ("America", "America/Chicago", "美国中部（芝加哥）", -360),
    ("America", "America/Denver", "美国山地（丹佛）", -420),
    ("America", "America/Los_Angeles", "美国西部（洛杉矶）", -480),
    ("America", "America/Toronto", "加拿大东部（多伦多）", -300),
    ("America", "America/Vancouver", "加拿大西部（温哥华）", -480),
    ("America", "America/Mexico_City", "墨西哥（墨西哥城）", -360),
    ("America", "America/Sao_Paulo", "巴西（圣保罗）", -180),
    ("Oceania", "Australia/Perth", "澳大利亚西部（珀斯）", 480),
    ("Oceania", "Australia/Sydney", "澳大利亚东部（悉尼）", 600),
    ("Oceania", "Pacific/Auckland", "新西兰（奥克兰）", 720),
    ("Africa", "Africa/Cairo", "埃及（开罗）", 120),
    ("Africa", "Africa/Johannesburg", "南非（约翰内斯堡）", 120),
    ("Africa", "Africa/Lagos", "尼日利亚（拉各斯）", 60),
    ("Africa", "Africa/Nairobi", "肯尼亚（内罗毕）", 180),
    ("UTC", "UTC", "协调世界时", 0),
]

ZONES = [
    {"id": zid, "label": label, "region": region, "std_offset": offset}
    for region, zid, label, offset in _ZONE_ROWS
]
ZONE_IDS = [z["id"] for z in ZONES]
_ZONE_MAP = {z["id"]: z for z in ZONES}

REGION_LABELS = {
    "Asia": "亚洲", "Europe": "欧洲", "America": "美洲",
    "Oceania": "大洋洲", "Africa": "非洲", "UTC": "协调世界时",
}


def _zoneinfo_ok():
    global _HAS_TZDATA
    try:
        return _HAS_TZDATA
    except NameError:
        if ZoneInfo is None:
            _HAS_TZDATA = False
        else:
            try:
                ZoneInfo("UTC")
                ZoneInfo("Asia/Shanghai")
                _HAS_TZDATA = True
            except (ZoneInfoNotFoundError, Exception):
                _HAS_TZDATA = False
        return _HAS_TZDATA


def _fallback_tz(zid):
    row = _ZONE_MAP.get(zid)
    if not row:
        return None
    return timezone(timedelta(minutes=row["std_offset"]), zid)


def offset_text(td):
    """把 tzinfo / timedelta 转成 UTC+8 / UTC-5 这种简洁写法。"""
    if td is None:
        return ""
    try:
        off = td.utcoffset(None) if hasattr(td, "utcoffset") else td
    except Exception:  # noqa: BLE001
        off = td
    if off is None:
        return ""
    total = int(off.total_seconds() // 60)
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    h, m = divmod(total, 60)
    return f"UTC{sign}{h}" + (f":{m:02d}" if m else "")


def _system_iana():
    """尽量嗅探服务器本地 IANA 名；拿不到就返回空串。"""
    import os
    env = (os.environ.get("TZ") or "").strip().lstrip(":")
    if env and env in _ZONE_MAP:
        return env
    try:
        if os.path.exists("/etc/timezone"):
            with open("/etc/timezone", "r", encoding="utf-8", errors="ignore") as f:
                name = f.read().strip().splitlines()[0].strip()
            if name:
                return name
    except Exception:  # noqa: BLE001
        pass
    try:
        if os.path.islink("/etc/localtime"):
            import os as _os
            target = _os.path.realpath("/etc/localtime")
            marker = "zoneinfo/"
            if marker in target:
                return target.split(marker, 1)[1]
    except Exception:  # noqa: BLE001
        pass
    return ""


def server_tzinfo():
    """服务器本地时区：优先真实 IANA（支持夏令时），否则固定偏移。"""
    key = _system_iana()
    if key and _zoneinfo_ok():
        try:
            return ZoneInfo(key), key
        except Exception:  # noqa: BLE001
            pass
    if key and key in _ZONE_MAP:
        return _fallback_tz(key), key
    local = datetime.now().astimezone().tzinfo
    return local, ""


def normalize_zone(zid):
    """校验并规范化时区标识：'' 表示跟随服务器；其余必须在内置清单内。"""
    z = str(zid or "").strip()
    if not z:
        return ""
    if z in _ZONE_MAP:
        return z
    return None


def tz_for(zid):
    """返回事项应使用的 tzinfo；空值 = 服务器本地时区。"""
    z = str(zid or "").strip()
    if not z:
        return server_tzinfo()[0]
    if _zoneinfo_ok() and z in _ZONE_MAP:
        try:
            return ZoneInfo(z)
        except Exception:  # noqa: BLE001
            pass
    fb = _fallback_tz(z)
    return fb or server_tzinfo()[0]


def label_of(zid, at=None):
    """展示用标签，如「Asia/Shanghai · 中国标准时间（北京 / 上海） · UTC+8」。"""
    z = str(zid or "").strip()
    at = at or datetime.now().astimezone()
    if not z:
        tzinfo_, key = server_tzinfo()
        off = offset_text(at.astimezone(tzinfo_).utcoffset())
        if key in _ZONE_MAP:
            return f"{key} · {_ZONE_MAP[key]['label']} · {off}"
        return f"服务器本地时区 · {off}"
    row = _ZONE_MAP.get(z)
    try:
        off = offset_text(at.astimezone(tz_for(z)).utcoffset())
    except Exception:  # noqa: BLE001
        off = ""
    if row:
        return f"{z} · {row['label']} · {off}"
    return f"{z} · {off}".strip()


def short_label(zid, at=None):
    """紧凑标签，用在事项卡片/通知里。"""
    z = str(zid or "").strip()
    if not z:
        return ""
    row = _ZONE_MAP.get(z)
    return row["label"].split("（")[0] if row else z


def list_zones(for_frontend=True):
    """给前端的时区清单（附当前 UTC 偏移）。"""
    at = datetime.now().astimezone()
    out = []
    for z in ZONES:
        try:
            off = offset_text(at.astimezone(tz_for(z["id"])).utcoffset())
        except Exception:  # noqa: BLE001
            off = ""
        item = {"id": z["id"], "label": z["label"], "region": z["region"],
                "region_label": REGION_LABELS.get(z["region"], z["region"]), "offset": off}
        if not for_frontend:
            item.pop("region_label", None)
        out.append(item)
    return out


def server_info():
    at = datetime.now().astimezone()
    tzinfo_, key = server_tzinfo()
    return {
        "key": key,
        "label": (f"{key} · {_ZONE_MAP[key]['label']}" if key in _ZONE_MAP else "服务器本地时区"),
        "offset": offset_text(at.astimezone(tzinfo_).utcoffset()),
        "tzdata": bool(_zoneinfo_ok()),
    }
