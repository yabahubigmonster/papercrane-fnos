"""调度物化：调用日历规则引擎，把未来触发实例落库去重。

提供两个入口：materialize 全量物化所有事项；materialize_item 只物化单个事项。
"""

from datetime import datetime, timedelta

from . import calendar as cal
from . import db


def occurrence_times(item, start, days):
    """兼容旧调用：返回 [start-1天, start+days天] 内的具体触发时刻。"""
    return cal.occurrence_times(item, start, days)


def effective_horizon_days(item, days=60):
    """按事项扩展物化窗口，覆盖最多 365 天提前量及通知瞬间；无提前量时保持原窗口不变。"""
    lead_days = (max(0, int(item.get("lead_minutes") or 0)) + 1439) // 1440
    if lead_days <= 0:
        return days
    # 到期日比通知时刻晚 lead 天，需要把到期日窗口相应前推，避免 notify_at 落进历史导致迟到。
    return min(days + lead_days + 1, days + 367)


def _materialize_item(item, start, channels, default_id, days):
    if not item or not item.get("enabled") or item.get("completed"):
        return
    lead = timedelta(minutes=item.get("lead_minutes") or 0)
    targets = db.channel_ids_for(item, channels, default_id)
    if not targets:
        return
    for due in cal.occurrence_times(item, start, effective_horizon_days(item, days)):
        notify = due - lead
        # occurrences 统一按服务器本地偏移入库：字符串比较即时间先后（旧库数据也兼容）；
        # 渲染与投递时再按事项自身时区还原墙上时间。
        due_s = due.astimezone().isoformat(timespec="minutes")
        notify_s = notify.astimezone().isoformat(timespec="minutes")
        for channel_id in targets:
            db.upsert_occurrence(item, due_s, notify_s, channel_id)


def materialize_item(item, days=60):
    """只展开并去重物化单个事项未来 days 天的触发实例。"""
    start = datetime.now().astimezone().replace(second=0, microsecond=0)
    channels = db.list_channels()
    default_id = db.default_channel_id(channels)
    _materialize_item(item, start, channels, default_id, days)


def materialize(days=60):
    """全量展开未来 days 天所有事项的触发实例并去重入库。"""
    start = datetime.now().astimezone().replace(second=0, microsecond=0)
    channels = db.list_channels()
    default_id = db.default_channel_id(channels)
    for item in db.list_items():
        _materialize_item(item, start, channels, default_id, days)
