"""SQLite 存储层：渠道、事项、触发实例与结构化诊断日志。"""

import json
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta

from . import tenant

# 结构化诊断日志的自动清理上限（按每个用户空间分别生效）：防止长期运行后数据库无限膨胀
LOG_MAX_ROWS = 2000
LOG_MAX_AGE_DAYS = 180
_LAST_LOG_PRUNE = 0.0

_LOCK = threading.RLock()
_CONN = None
_DB_PATH = None
_TENANT_CONNS = {}
_TENANT_INITIALIZED = set()

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    template_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_test_at TEXT,
    last_test_ok INTEGER,
    last_error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS kinds (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '#60a5fa',
    builtin INTEGER NOT NULL DEFAULT 0,
    sort INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS templates (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    format TEXT NOT NULL DEFAULT 'text',
    accent TEXT NOT NULL DEFAULT 'blue',
    title_tpl TEXT NOT NULL DEFAULT '',
    body_tpl TEXT NOT NULL DEFAULT '',
    builtin INTEGER NOT NULL DEFAULT 0,
    is_default INTEGER NOT NULL DEFAULT 0,
    kind_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS day_counters (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    date TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'countdown',
    color TEXT NOT NULL DEFAULT '#60a5fa',
    sort INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS capsules (
    id TEXT PRIMARY KEY,
    recipient TEXT NOT NULL,
    deliver_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'sealed',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    cipher TEXT NOT NULL,
    commitment TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sent_at TEXT
);

CREATE TABLE IF NOT EXISTS daily_module (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    config TEXT NOT NULL DEFAULT '{}',
    last_sent TEXT NOT NULL DEFAULT '',
    last_status TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_capsules_due ON capsules(status, deliver_at);

CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    date TEXT NOT NULL,
    time TEXT NOT NULL DEFAULT '09:00',
    repeat TEXT NOT NULL DEFAULT 'once',
    lead_minutes INTEGER NOT NULL DEFAULT 0,
    channel_id TEXT NOT NULL DEFAULT '',
    template_id TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    calendar TEXT NOT NULL DEFAULT 'solar',
    interval INTEGER NOT NULL DEFAULT 1,
    weekdays TEXT NOT NULL DEFAULT '',
    month_weekday TEXT NOT NULL DEFAULT '',
    monthly_day_mode TEXT NOT NULL DEFAULT 'last_day',
    end_date TEXT NOT NULL DEFAULT '',
    end_count INTEGER NOT NULL DEFAULT 0,
    all_day INTEGER NOT NULL DEFAULT 0,
    completed INTEGER NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 0,
    tz TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    confidence REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_drafts (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    preview TEXT NOT NULL DEFAULT '{}',
    confidence REAL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    applied_at TEXT,
    result_id TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_ai_drafts_status ON ai_drafts(status, created_at);

CREATE TABLE IF NOT EXISTS occurrences (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL,
    due_at TEXT NOT NULL,
    notify_at TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    sent_at TEXT,
    retry_at TEXT NOT NULL DEFAULT '',
    rl_defers INTEGER NOT NULL DEFAULT 0,
    UNIQUE(item_id, due_at, channel_id)
);

CREATE INDEX IF NOT EXISTS idx_occ_notify ON occurrences(notify_at, status);

CREATE TABLE IF NOT EXISTS event_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    event TEXT NOT NULL,
    status TEXT NOT NULL,
    channel_id TEXT NOT NULL DEFAULT '',
    channel_name TEXT NOT NULL DEFAULT '',
    channel_type TEXT NOT NULL DEFAULT '',
    item_id TEXT NOT NULL DEFAULT '',
    item_title TEXT NOT NULL DEFAULT '',
    occurrence_id TEXT NOT NULL DEFAULT '',
    http_status INTEGER,
    error_code TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    request_info TEXT NOT NULL DEFAULT '',
    response_info TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER,
    extra TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_logs_ts ON event_logs(id DESC);

CREATE TABLE IF NOT EXISTS user_prefs (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    config TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS scheduler_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    last_run_at TEXT NOT NULL DEFAULT '',
    clean_stop INTEGER NOT NULL DEFAULT 0
);
"""


def _setup_schema(c):
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=10000")
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA)
    cols = {r["name"] for r in c.execute("PRAGMA table_info(items)").fetchall()}
    if "channel_id" not in cols:
        c.execute("ALTER TABLE items ADD COLUMN channel_id TEXT NOT NULL DEFAULT ''")
    ocols = {r["name"] for r in c.execute("PRAGMA table_info(occurrences)").fetchall()}
    if "channel_id" not in ocols:
        c.execute("ALTER TABLE occurrences ADD COLUMN channel_id TEXT NOT NULL DEFAULT ''")
    if "retry_at" not in ocols:
        c.execute("ALTER TABLE occurrences ADD COLUMN retry_at TEXT NOT NULL DEFAULT ''")
    if "rl_defers" not in ocols:
        c.execute("ALTER TABLE occurrences ADD COLUMN rl_defers INTEGER NOT NULL DEFAULT 0")
    new_cols = {
        "calendar": "TEXT NOT NULL DEFAULT 'solar'",
        "interval": "INTEGER NOT NULL DEFAULT 1",
        "weekdays": "TEXT NOT NULL DEFAULT ''",
        "month_weekday": "TEXT NOT NULL DEFAULT ''",
        "monthly_day_mode": "TEXT NOT NULL DEFAULT 'last_day'",
        "end_date": "TEXT NOT NULL DEFAULT ''",
        "end_count": "INTEGER NOT NULL DEFAULT 0",
        "all_day": "INTEGER NOT NULL DEFAULT 0",
        "completed": "INTEGER NOT NULL DEFAULT 0",
        "source": "TEXT NOT NULL DEFAULT 'manual'",
        "confidence": "REAL",
        "priority": "INTEGER NOT NULL DEFAULT 0",
        "tz": "TEXT NOT NULL DEFAULT ''",
        "template_id": "TEXT NOT NULL DEFAULT ''",
    }
    for col, decl in new_cols.items():
        if col not in cols:
            c.execute(f"ALTER TABLE items ADD COLUMN {col} {decl}")
    ccols = {r["name"] for r in c.execute("PRAGMA table_info(channels)").fetchall()}
    if "template_id" not in ccols:
        c.execute("ALTER TABLE channels ADD COLUMN template_id TEXT NOT NULL DEFAULT ''")
    smcols = {r["name"] for r in c.execute("PRAGMA table_info(scheduler_meta)").fetchall()}
    if "clean_stop" not in smcols:
        c.execute("ALTER TABLE scheduler_meta ADD COLUMN clean_stop INTEGER NOT NULL DEFAULT 0")
    tcols = {r["name"] for r in c.execute("PRAGMA table_info(templates)").fetchall()}
    if "kind_id" not in tcols:
        c.execute("ALTER TABLE templates ADD COLUMN kind_id TEXT NOT NULL DEFAULT ''")
    # v0.0.15：优先级收敛为 0 普通 / 1 重要（旧 1 低 → 0 普通，旧 2 中 / 3 高 → 1 重要），用 user_version 只迁一次
    uv = c.execute("PRAGMA user_version").fetchone()[0]
    if uv < 15:
        c.execute("UPDATE items SET priority = CASE WHEN priority >= 2 THEN 1 ELSE 0 END")
        c.execute("PRAGMA user_version = 15")
    c.commit()


def init(db_path):
    global _CONN, _DB_PATH
    _DB_PATH = os.path.abspath(db_path)
    os.makedirs(os.path.dirname(_DB_PATH), exist_ok=True)
    with _LOCK:
        _CONN = sqlite3.connect(_DB_PATH, check_same_thread=False, timeout=15)
        _setup_schema(_CONN)
    _seed_builtin()
    return _CONN


DEFAULT_KINDS = [
    ("todo", "日常待办", "#60a5fa"),
    ("subscription", "会员到期", "#fbbf24"),
    ("domain", "域名到期", "#fb923c"),
    ("birthday", "生日提醒", "#f472b6"),
    ("anniversary", "纪念日", "#f472b6"),
]

# v0.0.14 更名前的内置默认名：只在用户没改过名时迁移
LEGACY_KIND_NAMES = {"todo": "待办", "birthday": "生日"}

ITEM_PRIORITIES = {0: "普通", 1: "重要"}
VALID_PRIORITIES = set(ITEM_PRIORITIES)


def _seed_builtin():
    """首次启动写入内置事项类型；旧库自动迁移默认名并补上「域名到期」（用户改过的不动）。"""
    now = now_iso()
    with _LOCK:
        c = conn()
        if c.execute("SELECT COUNT(*) AS n FROM kinds").fetchone()["n"] == 0:
            for i, (kid, name, color) in enumerate(DEFAULT_KINDS):
                c.execute(
                    "INSERT INTO kinds (id,name,color,builtin,sort,created_at) VALUES (?,?,?,1,?,?)",
                    (kid, name, color, i, now),
                )
        else:
            for kid, old_name in LEGACY_KIND_NAMES.items():
                row = c.execute("SELECT name, builtin FROM kinds WHERE id = ?", (kid,)).fetchone()
                if row and row["builtin"] and row["name"] == old_name:
                    new_name = next(n for k, n, _ in DEFAULT_KINDS if k == kid)
                    c.execute("UPDATE kinds SET name = ? WHERE id = ?", (new_name, kid))
            has_domain = c.execute("SELECT 1 FROM kinds WHERE id = 'domain'").fetchone()
            if not has_domain:
                c.execute(
                    "INSERT INTO kinds (id,name,color,builtin,sort,created_at) VALUES (?,?,?,1,?,?)",
                    ("domain", "域名到期", "#fb923c", 2, now),
                )
                # 原来 生日=2、纪念日=3，给域名到期让出位置
                for kid, old_sort, new_sort in (("birthday", 2, 3), ("anniversary", 3, 4)):
                    c.execute(
                        "UPDATE kinds SET sort = ? WHERE id = ? AND builtin = 1 AND sort = ?",
                        (new_sort, kid, old_sort),
                    )
        c.commit()
    # 延迟导入避免循环依赖：内置模板定义在 templates 模块
    from . import templates as tpl_mod

    tpl_mod.ensure_builtin()


def _tenant_conn_for(ctx):
    """获取（或首次初始化）某用户空间对应的 SQLite 连接；全程在全局 RLock 下保护。"""
    from . import secrets as secrets_mod

    p = os.path.abspath(ctx["db_path"])
    if _CONN is not None and _DB_PATH and p == os.path.abspath(_DB_PATH):
        c = _CONN
    else:
        c = _TENANT_CONNS.get(p)
        if c is None:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            c = sqlite3.connect(p, check_same_thread=False, timeout=15)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA busy_timeout=10000")
            _TENANT_CONNS[p] = c

    if ctx.get("secrets_path"):
        secrets_mod.ensure_path(ctx["secrets_path"])

    if p not in _TENANT_INITIALIZED:
        # 先登记再 seed：seed 内部 db.query/execute 会通过 conn() 找到当前 ctx 的连接
        _TENANT_INITIALIZED.add(p)
        try:
            with tenant.use(ctx):
                _setup_schema(c)
                _seed_builtin()
        except Exception:
            _TENANT_INITIALIZED.discard(p)
            raise
    return c


def ensure_tenant(ctx):
    with _LOCK, tenant.use(ctx):
        return _tenant_conn_for(ctx)


def conn():
    ctx = tenant.current()
    if ctx and ctx.get("db_path"):
        with _LOCK:
            return _tenant_conn_for(ctx)
    if _CONN is None:
        raise RuntimeError("database not initialized")
    return _CONN


def now_iso():
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def clean_inline_text(value):
    """标题、邮件显示名等单行字段：控制换行转空格并压缩连续空白。"""
    text = re.sub(r"[\r\n\t]+", " ", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()


def new_id():
    return uuid.uuid4().hex[:12]


def query(sql, params=()):
    with _LOCK:
        return [dict(r) for r in conn().execute(sql, params).fetchall()]


def execute(sql, params=()):
    with _LOCK:
        cur = conn().execute(sql, params)
        conn().commit()
        return cur


# ---------- 渠道 ----------

VALID_CHANNEL_TYPES = {"feishu", "dingtalk", "webhook", "email"}
CHANNEL_FIELDS = ("name", "type", "enabled", "template_id")


def list_channels():
    return query("SELECT * FROM channels ORDER BY created_at, name")


def get_channel(channel_id):
    rows = query("SELECT * FROM channels WHERE id = ?", (channel_id,))
    return rows[0] if rows else None


def normalize_channel(data, existing=None):
    now = now_iso()
    out = dict(existing) if existing else {
        "id": new_id(), "name": "", "type": "feishu", "enabled": 1, "template_id": "",
        "created_at": now, "updated_at": now,
        "last_test_at": None, "last_test_ok": None, "last_error": "",
    }
    for k in CHANNEL_FIELDS:
        if k in data:
            out[k] = data[k]
    out["name"] = str(out["name"] or "").strip()
    if not out["name"] or len(out["name"]) > 60:
        return None, "渠道名称不能为空且不超过 60 字"
    out["type"] = str(out["type"])
    if out["type"] not in VALID_CHANNEL_TYPES:
        return None, "不支持的渠道类型"
    out["enabled"] = 1 if str(out["enabled"]).lower() in ("1", "true", "on", "yes") else 0
    out["template_id"] = str(out.get("template_id") or "").strip()
    if out["template_id"] and not get_template(out["template_id"]):
        return None, "绑定的推送模板不存在"
    out["updated_at"] = now
    return out, None


def save_channel(channel):
    execute(
        """INSERT INTO channels (id,name,type,enabled,template_id,created_at,updated_at,last_test_at,last_test_ok,last_error)
           VALUES (:id,:name,:type,:enabled,:template_id,:created_at,:updated_at,:last_test_at,:last_test_ok,:last_error)
           ON CONFLICT(id) DO UPDATE SET
             name=excluded.name, type=excluded.type, enabled=excluded.enabled,
             template_id=excluded.template_id, updated_at=excluded.updated_at""",
        channel,
    )
    return channel


def delete_channel(channel_id):
    with _LOCK:
        was_default = str(get_prefs().get("default_channel_id") or "") == channel_id
        conn().execute("DELETE FROM occurrences WHERE channel_id = ? AND status = 'pending'", (channel_id,))
        conn().execute("DELETE FROM channels WHERE id = ?", (channel_id,))
        if was_default:
            # 删除全局默认渠道时同步清空默认设置，并让未指定渠道的事项按「全部启用渠道」重新物化
            _set_default_channel_raw("")
            conn().execute(
                "DELETE FROM occurrences WHERE status = 'pending' AND item_id IN "
                "(SELECT id FROM items WHERE COALESCE(channel_id, '') = '')"
            )
        conn().commit()


def _set_default_channel_raw(channel_id):
    """直接改写 user_prefs 里的默认渠道（不做渠道有效性校验，供删除渠道时清理使用）。"""
    cfg = get_prefs()
    if str(cfg.get("default_channel_id") or "") == str(channel_id or ""):
        return
    cfg["default_channel_id"] = str(channel_id or "")
    execute(
        "INSERT INTO user_prefs (id, config, updated_at) VALUES (1, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET config=excluded.config, updated_at=excluded.updated_at",
        (json.dumps(cfg, ensure_ascii=False), now_iso()),
    )


def update_channel_test(channel_id, ok, detail):
    execute(
        "UPDATE channels SET last_test_at=?, last_test_ok=?, last_error=? WHERE id=?",
        (now_iso(), 1 if ok else 0, "" if ok else str(detail)[:500], channel_id),
    )


# ---------- 事项 ----------

def list_items():
    return query("SELECT * FROM items ORDER BY date, time, priority DESC, title")


def get_item(item_id):
    rows = query("SELECT * FROM items WHERE id = ?", (item_id,))
    return rows[0] if rows else None


VALID_KINDS = {"todo", "subscription", "domain", "birthday", "anniversary"}
VALID_REPEATS = {"once", "daily", "weekly", "monthly", "yearly"}
VALID_CALENDARS = {"solar", "lunar"}
# 仅兼容历史已导入存量事项的 source 字段；0.0.22 起已移除 ICS 导入导出，不再产生新的 ics 来源
VALID_ITEM_SOURCES = {"manual", "ai", "ics"}
ITEM_FIELDS = (
    "kind", "title", "note", "date", "time", "repeat", "lead_minutes",
    "channel_id", "enabled", "calendar", "interval", "weekdays",
    "month_weekday", "monthly_day_mode", "end_date", "end_count", "all_day", "completed",
    "priority", "tz", "template_id",
)


def normalize_item(data, existing=None, check_refs=True):
    """校验并规范化事项字段，返回 (item_dict, error_message)。"""
    out = dict(existing) if existing else {
        "id": new_id(), "kind": "todo", "title": "", "note": "",
        "date": "", "time": "09:00", "repeat": "once",
        "lead_minutes": 0, "channel_id": "", "template_id": "", "enabled": 1,
        "calendar": "solar", "interval": 1, "weekdays": "",
        "month_weekday": "", "monthly_day_mode": "last_day", "end_date": "", "end_count": 0,
        "all_day": 0, "completed": 0, "priority": 0, "tz": "",
        "source": "manual", "confidence": None,
        "created_at": now_iso(), "updated_at": now_iso(),
    }
    if "channel" in data and "channel_id" not in data:
        data["channel_id"] = "" if data["channel"] == "both" else str(data["channel"])
    for k in ITEM_FIELDS:
        if k in data:
            out[k] = data[k]

    out.setdefault("source", "manual")
    out.setdefault("confidence", None)
    if "source" in data:
        src = str(data.get("source") or "manual").strip()
        if src not in VALID_ITEM_SOURCES:
            return None, "不支持的事项来源"
        out["source"] = src
    if "confidence" in data:
        c = data.get("confidence")
        if c in (None, ""):
            out["confidence"] = None
        else:
            try:
                c = float(c)
            except (TypeError, ValueError):
                return None, "置信度应为 0 到 1 之间的小数"
            if not 0 <= c <= 1:
                return None, "置信度应为 0 到 1 之间的小数"
            out["confidence"] = round(c, 3)

    out["title"] = clean_inline_text(out["title"])
    if not out["title"] or len(out["title"]) > 120:
        return None, "标题不能为空且不超过 120 字"
    out["kind"] = str(out["kind"])
    if check_refs and not get_kind(out["kind"]):
        return None, "事项类型不存在（可在「管理类型」中新建）"
    out["repeat"] = str(out["repeat"])
    if out["repeat"] not in VALID_REPEATS:
        return None, "不支持的重复规则"
    out["calendar"] = str(out.get("calendar") or "solar")
    if out["calendar"] not in VALID_CALENDARS:
        return None, "不支持的历法类型"
    if out["calendar"] == "lunar" and out["repeat"] != "yearly":
        return None, "农历重复仅支持「每年」（按农历生日/纪念日）"

    out["channel_id"] = str(out.get("channel_id") or "").strip()
    if check_refs and out["channel_id"] and not get_channel(out["channel_id"]):
        return None, "绑定的推送渠道不存在"
    out["template_id"] = str(out.get("template_id") or "").strip()
    if check_refs and out["template_id"] and not get_template(out["template_id"]):
        return None, "绑定的推送模板不存在"

    try:
        parsed_date = datetime.strptime(str(out["date"]).strip(), "%Y-%m-%d")
        out["date"] = parsed_date.date().isoformat()
    except (ValueError, TypeError):
        return None, "日期格式应为 YYYY-MM-DD"
    try:
        parsed_time = datetime.strptime(str(out["time"]).strip(), "%H:%M")
        out["time"] = parsed_time.strftime("%H:%M")
    except (ValueError, TypeError):
        return None, "时间格式应为 HH:MM"
    try:
        out["lead_minutes"] = int(out["lead_minutes"])
    except (ValueError, TypeError):
        return None, "提前提醒分钟数应为整数"
    if not 0 <= out["lead_minutes"] <= 60 * 24 * 365:
        return None, "提前提醒分钟数超出范围"
    raw_interval = out.get("interval", 1)
    if isinstance(raw_interval, bool) or (isinstance(raw_interval, float) and not raw_interval.is_integer()):
        return None, "重复间隔应为整数"
    try:
        out["interval"] = max(1, min(100, int(raw_interval or 1)))
    except (ValueError, TypeError):
        return None, "重复间隔应为整数"
    try:
        out["end_count"] = max(0, min(10000, int(out.get("end_count") or 0)))
    except (ValueError, TypeError):
        return None, "重复次数应为整数"
    out["end_date"] = str(out.get("end_date") or "").strip()
    if out["end_date"]:
        try:
            parsed_end_date = datetime.strptime(out["end_date"], "%Y-%m-%d")
            out["end_date"] = parsed_end_date.date().isoformat()
        except ValueError:
            return None, "截止日期格式应为 YYYY-MM-DD"
        if parsed_end_date.date() < parsed_date.date():
            return None, "截止日期不能早于起始日期"
    out["weekdays"] = ",".join(
        str(x) for x in sorted({int(p) for p in str(out.get("weekdays") or "").replace("，", ",").split(",")
                               if p.strip().isdigit() and 1 <= int(p) <= 7})
    )
    out["month_weekday"] = str(out.get("month_weekday") or "").strip()
    if out["month_weekday"]:
        parts = [p.strip() for p in out["month_weekday"].replace("，", ",").split(",")]
        if len(parts) != 2 or not parts[0].lstrip("-").isdigit() or not parts[1].isdigit():
            return None, "每月第几个星期几格式应为「3,1」"
        nth, wd = int(parts[0]), int(parts[1])
        if nth not in (-1, 1, 2, 3, 4, 5) or not 1 <= wd <= 7:
            return None, "每月第几个星期几超出范围"
        out["month_weekday"] = f"{nth},{wd}"
    mode = str(out.get("monthly_day_mode") or "last_day").strip()
    if mode not in ("last_day", "skip"):
        return None, "每月缺日策略只能是 last_day（月末回落）或 skip（缺日跳过）"
    out["monthly_day_mode"] = mode if out["repeat"] == "monthly" else "last_day"

    try:
        pr = int(out.get("priority") or 0)
    except (ValueError, TypeError):
        return None, "优先级只能是 0（普通）或 1（重要）"
    if pr not in VALID_PRIORITIES:
        return None, "优先级只能是 0（普通）或 1（重要）"
    out["priority"] = pr
    from . import timezones

    tz = timezones.normalize_zone(out.get("tz"))
    if tz is None:
        return None, "不支持的时区，请从时区列表中选择"
    out["tz"] = tz
    out["enabled"] = 1 if str(out["enabled"]).lower() in ("1", "true", "on", "yes") else 0
    out["all_day"] = 1 if str(out.get("all_day", 0)).lower() in ("1", "true", "on", "yes") else 0
    out["completed"] = 1 if str(out.get("completed", 0)).lower() in ("1", "true", "on", "yes") else 0
    out["note"] = str(out["note"] or "")[:2000]
    out["updated_at"] = now_iso()
    return out, None


def save_item(item):
    execute(
        """INSERT INTO items (
             id,kind,title,note,date,time,repeat,lead_minutes,channel_id,template_id,enabled,
             calendar,interval,weekdays,month_weekday,monthly_day_mode,end_date,end_count,all_day,completed,
             priority,tz,source,confidence,created_at,updated_at)
           VALUES (
             :id,:kind,:title,:note,:date,:time,:repeat,:lead_minutes,:channel_id,:template_id,:enabled,
             :calendar,:interval,:weekdays,:month_weekday,:monthly_day_mode,:end_date,:end_count,:all_day,:completed,
             :priority,:tz,:source,:confidence,:created_at,:updated_at)
           ON CONFLICT(id) DO UPDATE SET
             kind=excluded.kind, title=excluded.title, note=excluded.note,
             date=excluded.date, time=excluded.time, repeat=excluded.repeat,
             lead_minutes=excluded.lead_minutes, channel_id=excluded.channel_id,
             template_id=excluded.template_id, enabled=excluded.enabled, calendar=excluded.calendar,
             interval=excluded.interval, weekdays=excluded.weekdays,
             month_weekday=excluded.month_weekday, monthly_day_mode=excluded.monthly_day_mode, end_date=excluded.end_date,
             end_count=excluded.end_count, all_day=excluded.all_day,
             completed=excluded.completed, priority=excluded.priority, tz=excluded.tz,
             source=excluded.source, confidence=excluded.confidence,
             updated_at=excluded.updated_at""",
        dict(item, template_id=item.get("template_id") or ""),
    )
    return item


def clear_pending_occurrences(item_id):
    execute("DELETE FROM occurrences WHERE item_id = ? AND status = 'pending'", (item_id,))


def set_completed(item_id, completed):
    with _LOCK:
        conn().execute("UPDATE items SET completed=?, updated_at=? WHERE id=?",
                       (1 if completed else 0, now_iso(), item_id))
        if completed:
            conn().execute("DELETE FROM occurrences WHERE item_id = ? AND status = 'pending'", (item_id,))
        conn().commit()


def delete_item(item_id):
    with _LOCK:
        conn().execute("DELETE FROM occurrences WHERE item_id = ?", (item_id,))
        conn().execute("DELETE FROM items WHERE id = ?", (item_id,))
        conn().commit()


def default_channel_id(channels=None):
    """当前生效的全局默认渠道 id：仅在渠道存在且启用时生效，否则返回空串（回落既有行为）。"""
    cid = str(get_prefs().get("default_channel_id") or "")
    if not cid:
        return ""
    if channels is not None:
        hit = next((c for c in channels if c["id"] == cid), None)
    else:
        hit = get_channel(cid)
    return cid if hit and hit.get("enabled") else ""


def clear_unassigned_pending():
    """清掉「未指定渠道」事项的待发实例，让它们在下一次物化时按当前全局默认渠道重新生成。"""
    with _LOCK:
        conn().execute(
            "DELETE FROM occurrences WHERE status = 'pending' AND item_id IN "
            "(SELECT id FROM items WHERE COALESCE(channel_id, '') = '')"
        )
        conn().commit()


_UNSET_DEFAULT = object()


def channel_ids_for(item, channels=None, default_id=_UNSET_DEFAULT):
    """返回该事项应投递的渠道 ID 列表。

    - 事项显式指定了 channel_id → 只用该渠道（不检查启用状态）；
    - 否则若设置了有效的全局默认渠道 → 只用全局默认渠道；
    - 未设置（或默认渠道已停用/删除）→ 保持原行为，使用所有已启用渠道。
    default_id 可由调用方批量预计算传入（materialize 遍历事项时避免重复读偏好）。
    """
    if item.get("channel_id"):
        return [item["channel_id"]]
    channels = channels if channels is not None else list_channels()
    pref = default_channel_id(channels) if default_id is _UNSET_DEFAULT else default_id
    if pref:
        return [pref]
    return [c["id"] for c in channels if c["enabled"]]


def upsert_occurrence(item, due_at, notify_at, channel_id):
    oid = uuid.uuid5(uuid.NAMESPACE_URL, f"{item['id']}|{due_at}|{channel_id}").hex
    with _LOCK:
        conn().execute(
            """INSERT OR IGNORE INTO occurrences
               (id,item_id,due_at,notify_at,channel_id,status,attempts,last_error)
               VALUES (?,?,?,?,?,'pending',0,'')""",
            (oid, item["id"], due_at, notify_at, channel_id),
        )
        conn().commit()


def pending_due(limit=50):
    return query(
        """SELECT o.*, i.title, i.kind, i.note, i.date, i.time, i.repeat
           FROM occurrences o JOIN items i ON i.id = o.item_id
           WHERE o.status = 'pending' AND o.notify_at <= ? AND i.enabled = 1 AND i.completed = 0
             AND (o.retry_at = '' OR o.retry_at <= ?)
           ORDER BY o.notify_at LIMIT ?""",
        (now_iso(), now_iso(), limit),
    )


def pending_due_groups(limit=50):
    """已到点、仍待发且事项启用未完成的 (item_id, channel_id) 分组，按最早到期时间排序。"""
    now = now_iso()
    return query(
        """SELECT o.item_id, o.channel_id, MIN(o.notify_at) AS first_notify, COUNT(*) AS n
           FROM occurrences o JOIN items i ON i.id = o.item_id
           WHERE o.status = 'pending' AND o.notify_at <= ? AND i.enabled = 1 AND i.completed = 0
             AND (o.retry_at = '' OR o.retry_at <= ?)
           GROUP BY o.item_id, o.channel_id
           ORDER BY first_notify LIMIT ?""",
        (now, now, limit),
    )


def pending_due_for(item_id, channel_id):
    """取某一 (事项, 渠道) 当前全部已到点的待发实例（用于合并补发摘要）。"""
    now = now_iso()
    return query(
        """SELECT o.*, i.title, i.kind, i.note, i.date, i.time, i.repeat
           FROM occurrences o JOIN items i ON i.id = o.item_id
           WHERE o.status = 'pending' AND o.notify_at <= ? AND i.enabled = 1 AND i.completed = 0
             AND (o.retry_at = '' OR o.retry_at <= ?)
             AND o.item_id = ? AND o.channel_id = ?
           ORDER BY o.notify_at, o.due_at""",
        (now, now, item_id, channel_id),
    )


def get_last_run():
    """上次调度器运行心跳（用于判断停机时长）；从未记录过返回空串。"""
    rows = query("SELECT last_run_at FROM scheduler_meta WHERE id = 1")
    return str(rows[0]["last_run_at"] or "") if rows else ""


def get_lifecycle_state():
    """调度器生命周期状态：last_run_at 心跳与 clean_stop 是否正常停止（1=正常退出过）。"""
    rows = query("SELECT last_run_at, clean_stop FROM scheduler_meta WHERE id = 1")
    if not rows:
        return {"last_run_at": "", "clean_stop": 0}
    return {
        "last_run_at": str(rows[0]["last_run_at"] or ""),
        "clean_stop": int(rows[0]["clean_stop"] or 0),
    }


def set_last_run(ts):
    # 心跳写入意味着进程正在运行，同时清除"正常停止"标记
    execute(
        "INSERT INTO scheduler_meta (id, last_run_at, clean_stop) VALUES (1, ?, 0) "
        "ON CONFLICT(id) DO UPDATE SET last_run_at = excluded.last_run_at, clean_stop = 0",
        (str(ts or ""),),
    )


def set_lifecycle_state(last_run_at=None, clean_stop=None):
    cur = get_lifecycle_state()
    last = cur["last_run_at"] if last_run_at is None else str(last_run_at)
    clean = cur["clean_stop"] if clean_stop is None else (1 if clean_stop else 0)
    execute(
        "INSERT INTO scheduler_meta (id, last_run_at, clean_stop) VALUES (1, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET last_run_at = excluded.last_run_at, clean_stop = excluded.clean_stop",
        (last, clean),
    )


def mark_occurrence(oid, status, attempts, error, sent_at=None):
    execute(
        "UPDATE occurrences SET status=?, attempts=?, last_error=?, sent_at=? WHERE id=?",
        (status, attempts, error[:500], sent_at, oid),
    )


def defer_occurrence(oid, retry_at, defers, error):
    """限流延后：保持 pending 且不增加 attempts，仅推迟下次可尝试时间。"""
    execute(
        "UPDATE occurrences SET retry_at=?, rl_defers=?, last_error=?, status='pending' WHERE id=?",
        (retry_at, int(defers), str(error or "")[:500], oid),
    )


def defer_occurrences(ids, retry_at, defers, error):
    """批量限流延后（供补发摘要整组延期）；ids 为空时不执行任何写操作。"""
    id_list = list(ids or [])
    if not id_list:
        return
    params = [(retry_at, int(defers), str(error or "")[:500], oid) for oid in id_list]
    with _LOCK:
        conn().executemany(
            "UPDATE occurrences SET retry_at=?, rl_defers=?, last_error=?, status='pending' WHERE id=?",
            params,
        )
        conn().commit()


def upcoming(limit=60):
    return query(
        """SELECT o.id, o.item_id, o.due_at, o.notify_at, o.channel_id, o.status,
                  i.title, i.kind, i.repeat
           FROM occurrences o JOIN items i ON i.id = o.item_id
           WHERE o.notify_at >= ? AND i.enabled = 1 AND i.completed = 0
           ORDER BY o.notify_at LIMIT ?""",
        (now_iso(), limit),
    )


def all_occurrences():
    return query(
        """SELECT o.*, i.title, i.kind, i.note, i.all_day FROM occurrences o
           JOIN items i ON i.id = o.item_id WHERE i.completed = 0 ORDER BY o.due_at"""
    )


# ---------- 事项类型（可自定义，内置 4 个） ----------

KIND_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def list_kinds():
    return query("SELECT * FROM kinds ORDER BY sort, created_at")


def get_kind(kind_id):
    rows = query("SELECT * FROM kinds WHERE id = ?", (kind_id,))
    return rows[0] if rows else None


def kind_map():
    return {k["id"]: k for k in list_kinds()}


def _next_kind_sort():
    rows = query("SELECT COALESCE(MAX(sort), 0) AS m FROM kinds")
    return (rows[0]["m"] if rows else 0) + 1


def normalize_kind(data, existing=None):
    if existing:
        out = dict(existing)
    else:
        out = {
            "id": "k_" + new_id()[:8], "name": "", "color": "#60a5fa",
            "builtin": 0, "sort": _next_kind_sort(), "created_at": now_iso(),
        }
    if "name" in data:
        out["name"] = str(data.get("name") or "").strip()
    if "color" in data:
        out["color"] = str(data.get("color") or "").strip() or "#60a5fa"
    if not out["name"] or len(out["name"]) > 20:
        return None, "类型名称不能为空且不超过 20 字"
    if not KIND_COLOR_RE.match(out["color"]):
        return None, "颜色格式应为 #RRGGBB"
    dup = query("SELECT id FROM kinds WHERE name = ? AND id <> ?", (out["name"], out["id"]))
    if dup:
        return None, "已存在同名类型"
    return out, None


def save_kind(kind):
    execute(
        """INSERT INTO kinds (id,name,color,builtin,sort,created_at)
           VALUES (:id,:name,:color,:builtin,:sort,:created_at)
           ON CONFLICT(id) DO UPDATE SET name=excluded.name, color=excluded.color""",
        kind,
    )
    return kind


def reset_builtin_kinds():
    """把 DEFAULT_KINDS 的 5 个内置类型按 id 恢复出厂 name/color/sort 与 builtin=1（缺失补回，保留 created_at）。

    自建类型（builtin=0）与已有事项的 kind 均不受影响。返回恢复的内置类型数量。
    """
    now = now_iso()
    with _LOCK:
        c = conn()
        for i, (kid, name, color) in enumerate(DEFAULT_KINDS):
            exists = c.execute("SELECT 1 FROM kinds WHERE id = ?", (kid,)).fetchone()
            if exists:
                c.execute(
                    "UPDATE kinds SET name = ?, color = ?, builtin = 1, sort = ? WHERE id = ?",
                    (name, color, i, kid),
                )
            else:
                c.execute(
                    "INSERT INTO kinds (id,name,color,builtin,sort,created_at) VALUES (?,?,?,1,?,?)",
                    (kid, name, color, i, now),
                )
        c.commit()
    return len(DEFAULT_KINDS)


def kind_item_count(kind_id):
    rows = query("SELECT COUNT(*) AS n FROM items WHERE kind = ?", (kind_id,))
    return rows[0]["n"] if rows else 0


def delete_kind(kind_id):
    k = get_kind(kind_id)
    if not k:
        return False, "类型不存在"
    if k["builtin"]:
        return False, "内置类型不可删除，可以改名或改颜色"
    n = kind_item_count(kind_id)
    if n:
        return False, f"还有 {n} 条事项使用该类型，请先把它们改成其他类型"
    execute("DELETE FROM kinds WHERE id = ?", (kind_id,))
    return True, ""


# ---------- 推送模板（文本 / 卡片） ----------

VALID_TEMPLATE_FORMATS = {"text", "card"}
TEMPLATE_ACCENTS = (
    "blue", "wathet", "turquoise", "green", "yellow", "orange",
    "red", "carmine", "violet", "purple", "indigo", "grey",
)


def list_templates():
    return query("SELECT * FROM templates ORDER BY is_default DESC, created_at, name")


def get_template(tid):
    rows = query("SELECT * FROM templates WHERE id = ?", (tid or "",))
    return rows[0] if rows else None


def get_default_template():
    rows = query("SELECT * FROM templates WHERE kind_id = '' ORDER BY is_default DESC, created_at LIMIT 1")
    return rows[0] if rows else None


def normalize_template(data, existing=None):
    now = now_iso()
    if existing:
        out = dict(existing)
    else:
        out = {
            "id": "t_" + new_id()[:8], "name": "", "format": "text", "accent": "blue",
            "title_tpl": "", "body_tpl": "", "builtin": 0, "is_default": 0,
            "kind_id": "", "created_at": now, "updated_at": now,
        }
    for k in ("name", "format", "accent", "title_tpl", "body_tpl"):
        if k in data:
            out[k] = data[k]
    if "kind_id" in data:
        out["kind_id"] = str(data.get("kind_id") or "").strip()
    if "is_default" in data:
        out["is_default"] = 1 if str(data.get("is_default")).lower() in ("1", "true", "on", "yes") else 0
    if str(out.get("kind_id") or "").strip():
        out["is_default"] = 0  # 类型专属模板不参与「全局默认」
    out["name"] = str(out.get("name") or "").strip()
    if not out["name"] or len(out["name"]) > 30:
        return None, "模板名称不能为空且不超过 30 字"
    out["format"] = str(out.get("format") or "text")
    if out["format"] not in VALID_TEMPLATE_FORMATS:
        return None, "模板格式只能是文本（text）或卡片（card）"
    out["accent"] = str(out.get("accent") or "blue")
    if out["accent"] not in TEMPLATE_ACCENTS:
        out["accent"] = "blue"
    out["title_tpl"] = clean_inline_text(out.get("title_tpl"))
    if not out["title_tpl"] or len(out["title_tpl"]) > 200:
        return None, "标题模板不能为空且不超过 200 字"
    out["body_tpl"] = str(out.get("body_tpl") or "")[:2000]
    kid = str(out.get("kind_id") or "").strip()
    if kid and not get_kind(kid):
        return None, "适用事项类型不存在（留空表示通用模板）"
    out["kind_id"] = kid
    out["updated_at"] = now
    return out, None


def save_template(tpl):
    with _LOCK:
        if tpl.get("is_default") and not tpl.get("kind_id"):
            conn().execute("UPDATE templates SET is_default = 0 WHERE id <> ? AND kind_id = ''", (tpl["id"],))
        conn().execute(
            """INSERT INTO templates (id,name,format,accent,title_tpl,body_tpl,builtin,is_default,kind_id,created_at,updated_at)
               VALUES (:id,:name,:format,:accent,:title_tpl,:body_tpl,:builtin,:is_default,:kind_id,:created_at,:updated_at)
               ON CONFLICT(id) DO UPDATE SET
                 name=excluded.name, format=excluded.format, accent=excluded.accent,
                 title_tpl=excluded.title_tpl, body_tpl=excluded.body_tpl,
                 is_default=excluded.is_default, kind_id=excluded.kind_id,
                 updated_at=excluded.updated_at""",
            tpl,
        )
        if not tpl.get("kind_id") and not conn().execute("SELECT 1 FROM templates WHERE is_default = 1 AND kind_id = '' LIMIT 1").fetchone():
            conn().execute("UPDATE templates SET is_default = 1 WHERE id = ?", (tpl["id"],))
        conn().commit()
    return get_template(tpl["id"])


def delete_template(tid):
    t = get_template(tid)
    if not t:
        return False, "模板不存在"
    if t["builtin"]:
        return False, "内置模板不可删除，可以复制一份再修改"
    with _LOCK:
        conn().execute("UPDATE channels SET template_id = '' WHERE template_id = ?", (tid,))
        conn().execute("UPDATE items SET template_id = '' WHERE template_id = ?", (tid,))
        conn().execute("DELETE FROM templates WHERE id = ?", (tid,))
        if t["is_default"] and not t.get("kind_id"):
            row = conn().execute("SELECT id FROM templates WHERE kind_id = '' ORDER BY created_at LIMIT 1").fetchone()
            if row:
                conn().execute("UPDATE templates SET is_default = 1 WHERE id = ?", (row["id"],))
        conn().commit()
    return True, ""


# ---------- 日子卡片（倒数日 / 正数日，钉在日历右下角） ----------

VALID_COUNTER_MODES = {"countdown", "countup"}
COUNTER_FIELDS = ("title", "date", "mode", "color", "sort")


def list_counters():
    return query("SELECT * FROM day_counters ORDER BY CASE mode WHEN 'countdown' THEN 0 ELSE 1 END, date, created_at")


def get_counter(cid):
    rows = query("SELECT * FROM day_counters WHERE id = ?", (cid,))
    return rows[0] if rows else None


def normalize_counter(data, existing=None):
    now = now_iso()
    out = dict(existing) if existing else {
        "id": "dc_" + new_id()[:8], "title": "", "date": "", "mode": "countdown",
        "color": "#60a5fa", "sort": 0, "created_at": now, "updated_at": now,
    }
    for k in COUNTER_FIELDS:
        if k in data:
            out[k] = data[k]
    out["title"] = str(out.get("title") or "").strip()
    if not out["title"] or len(out["title"]) > 40:
        return None, "日子名称不能为空且不超过 40 字"
    out["date"] = str(out.get("date") or "").strip()
    try:
        datetime.strptime(out["date"], "%Y-%m-%d")
    except ValueError:
        return None, "目标日期格式应为 YYYY-MM-DD"
    out["mode"] = str(out.get("mode") or "countdown").strip()
    if out["mode"] not in VALID_COUNTER_MODES:
        return None, "日子类型只能是倒数日（countdown）或正数日（countup）"
    color = str(out.get("color") or "").strip() or "#60a5fa"
    if not KIND_COLOR_RE.match(color):
        return None, "颜色格式应为 #RRGGBB"
    out["color"] = color
    try:
        out["sort"] = int(out.get("sort") or 0)
    except (ValueError, TypeError):
        out["sort"] = 0
    out["updated_at"] = now
    return out, None


def save_counter(counter):
    execute(
        """INSERT INTO day_counters (id,title,date,mode,color,sort,created_at,updated_at)
           VALUES (:id,:title,:date,:mode,:color,:sort,:created_at,:updated_at)
           ON CONFLICT(id) DO UPDATE SET
             title=excluded.title, date=excluded.date, mode=excluded.mode,
             color=excluded.color, sort=excluded.sort, updated_at=excluded.updated_at""",
        counter,
    )
    return counter


def delete_counter(cid):
    execute("DELETE FROM day_counters WHERE id = ?", (cid,))


def counter_view(row, today=None):
    """给前端/接口的视图：附带还有/已经多少天与文案（与前端同一套算法，前后端一致）。"""
    from datetime import date as _date

    today = today or _date.today()
    d = _date.fromisoformat(str(row["date"]))
    diff = (d - today).days
    mode = row.get("mode") or "countdown"
    if mode == "countdown":
        if diff > 0:
            text, days, state = f"还有 {diff} 天", diff, "future"
        elif diff == 0:
            text, days, state = "就是今天", 0, "today"
        else:
            text, days, state = f"已过 {-diff} 天", diff, "past"
        label = "倒数日"
    else:
        if diff < 0:
            text, days, state = f"已经 {-diff} 天", -diff, "counting"
        elif diff == 0:
            text, days, state = "从今天开始", 0, "today"
        else:
            text, days, state = f"还有 {diff} 天开始", diff, "future"
        label = "正数日"
    return {**row, "days": days, "text": text, "state": state,
            "mode_label": label, "weekday": "一二三四五六日"[d.weekday()]}


def list_counter_views(today=None):
    return [counter_view(r, today) for r in list_counters()]


# ---------- 未来寄语（密文存储，到期邮件送达；表名 capsules 沿用旧标识） ----------

def list_capsules():
    return query(
        """SELECT id, recipient, deliver_at, status, attempts, last_error,
                  commitment, created_at, sent_at FROM capsules
           ORDER BY CASE status WHEN 'sent' THEN 1 ELSE 0 END, deliver_at"""
    )


def get_capsule_full(cid):
    rows = query("SELECT * FROM capsules WHERE id = ?", (cid,))
    return rows[0] if rows else None


def insert_capsule(row):
    execute(
        """INSERT INTO capsules (id,recipient,deliver_at,status,attempts,last_error,cipher,commitment,created_at,sent_at)
           VALUES (:id,:recipient,:deliver_at,:status,:attempts,:last_error,:cipher,:commitment,:created_at,:sent_at)""",
        row,
    )
    return row


# ---------- 每日推送模块配置（非凭据配置存 SQLite，凭据仍只引用 channel_id） ----------

def get_daily_row():
    rows = query("SELECT * FROM daily_module WHERE id = 1")
    return rows[0] if rows else None


def save_daily_row(config_text, last_sent, last_status):
    execute(
        """INSERT INTO daily_module (id, config, last_sent, last_status, updated_at)
           VALUES (1, ?, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET config=excluded.config, last_sent=excluded.last_sent,
             last_status=excluded.last_status, updated_at=excluded.updated_at""",
        (config_text, str(last_sent or ""), str(last_status or ""), now_iso()),
    )


def due_capsules(now=None, limit=10):
    return query(
        "SELECT * FROM capsules WHERE status = 'sealed' AND deliver_at <= ? ORDER BY deliver_at LIMIT ?",
        (now or now_iso(), limit),
    )


def mark_capsule(cid, status, attempts, error, sent_at=None):
    execute(
        "UPDATE capsules SET status=?, attempts=?, last_error=?, sent_at=? WHERE id=?",
        (status, attempts, str(error or "")[:500], sent_at, cid),
    )


def delete_capsule_row(cid):
    execute("DELETE FROM capsules WHERE id = ?", (cid,))


# ---------- AI 草稿（二期 AI 协助设置：草稿 → 用户确认 → 落库） ----------

_DRAFT_FIELDS = ("payload", "preview", "confidence", "status", "expires_at", "applied_at", "result_id", "error")


def create_ai_draft(row):
    execute(
        """INSERT INTO ai_drafts (id,type,payload,preview,confidence,status,created_at,expires_at,applied_at,result_id,error)
           VALUES (:id,:type,:payload,:preview,:confidence,:status,:created_at,:expires_at,:applied_at,:result_id,:error)""",
        row,
    )
    return row


def get_ai_draft(draft_id):
    rows = query("SELECT * FROM ai_drafts WHERE id = ?", (draft_id or "",))
    return rows[0] if rows else None


def list_ai_drafts(status="", limit=100):
    sql = "SELECT * FROM ai_drafts"
    params = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(min(int(limit), 500))
    return query(sql, params)


def update_ai_draft(draft_id, **fields):
    keys = [k for k in fields if k in _DRAFT_FIELDS]
    if not keys:
        return
    sets = ", ".join(f"{k} = ?" for k in keys)
    execute(f"UPDATE ai_drafts SET {sets} WHERE id = ?", [fields[k] for k in keys] + [draft_id])


def expire_ai_drafts(now=None):
    """把已过期的待确认草稿标记为 expired。"""
    now = now or now_iso()
    execute(
        "UPDATE ai_drafts SET status = 'expired', error = ? WHERE status = 'pending' AND expires_at <= ?",
        ("草稿已过期，请重新生成", now),
    )


# ---------- 结构化日志 ----------

def prune_logs(max_rows=None, max_age_days=None):
    """清理过期/超量的诊断日志：先删超龄记录，再只保留最近 max_rows 条。返回删除行数。"""
    max_rows = int(max_rows or LOG_MAX_ROWS)
    max_age_days = int(max_age_days or LOG_MAX_AGE_DAYS)
    deleted = 0
    try:
        cutoff = (datetime.now().astimezone().replace(microsecond=0) - timedelta(days=max_age_days)).isoformat()
        deleted += execute("DELETE FROM event_logs WHERE ts < ?", (cutoff,)).rowcount or 0
        rows = query("SELECT id FROM event_logs ORDER BY id DESC LIMIT 1 OFFSET ?", (max_rows,))
        if rows:
            deleted += execute("DELETE FROM event_logs WHERE id <= ?", (rows[0]["id"],)).rowcount or 0
    except sqlite3.Error:
        pass
    return max(deleted, 0)


def log_retention_info():
    total = 0
    try:
        rows = query("SELECT COUNT(*) AS n FROM event_logs")
        total = int(rows[0]["n"]) if rows else 0
    except sqlite3.Error:
        pass
    return {"max_rows": LOG_MAX_ROWS, "max_age_days": LOG_MAX_AGE_DAYS, "total": total}


def _maybe_prune_logs():
    global _LAST_LOG_PRUNE
    now = time.time()
    if now - _LAST_LOG_PRUNE >= 3600:
        _LAST_LOG_PRUNE = now
        prune_logs()
        return
    try:
        rows = query("SELECT COUNT(*) AS n FROM event_logs")
        if rows and int(rows[0]["n"]) > LOG_MAX_ROWS:
            prune_logs()
    except sqlite3.Error:
        pass


def add_log(event="deliver", status="ok", **fields):
    allowed = ("channel_id", "channel_name", "channel_type", "item_id", "item_title",
               "occurrence_id", "http_status", "error_code", "detail", "request_info",
               "response_info", "duration_ms", "extra")
    row = {"ts": now_iso(), "event": event, "status": status}
    for k in allowed:
        v = fields.get(k)
        if isinstance(v, (dict, list)):
            v = json.dumps(v, ensure_ascii=False)
        row[k] = v if v is not None else ("" if k != "http_status" and k != "duration_ms" else None)
    execute(
        """INSERT INTO event_logs
           (ts,event,status,channel_id,channel_name,channel_type,item_id,item_title,
            occurrence_id,http_status,error_code,detail,request_info,response_info,duration_ms,extra)
           VALUES (:ts,:event,:status,:channel_id,:channel_name,:channel_type,:item_id,:item_title,
                   :occurrence_id,:http_status,:error_code,:detail,:request_info,:response_info,:duration_ms,:extra)""",
        row,
    )
    _maybe_prune_logs()
    return row["ts"]


def query_logs(limit=100, status="", event="", channel_id="", keyword=""):
    sql = "SELECT * FROM event_logs WHERE 1=1"
    params = []
    if status:
        sql += " AND status = ?"
        params.append(status)
    if event:
        sql += " AND event = ?"
        params.append(event)
    if channel_id:
        sql += " AND channel_id = ?"
        params.append(channel_id)
    if keyword:
        sql += " AND (detail LIKE ? OR item_title LIKE ? OR channel_name LIKE ? OR error_code LIKE ?)"
        kw = f"%{keyword}%"
        params.extend([kw, kw, kw, kw])
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(min(int(limit), LOG_MAX_ROWS))
    return query(sql, params)


def log_stats():
    rows = query("SELECT status, COUNT(*) AS n FROM event_logs GROUP BY status")
    return {r["status"]: r["n"] for r in rows}


# ---------- 用户个性化偏好（按用户空间独立存储，纳入备份还原） ----------

DEFAULT_PREFS = {
    # 进入应用时日子卡片状态：auto 智能跟随宽度（默认，宽屏右侧展开/窄屏手机右下胶囊）/ collapsed / expanded / last
    "dock_default": "auto",
    # 背景不透明度（不是元素整体 opacity，文字始终清晰）：收起默认接近透明玻璃、展开更清晰
    "dock_collapsed_opacity": 0.10,
    "dock_expanded_opacity": 0.88,
    "cal_show_lunar": True,
    "cal_show_holiday_badge": True,
    "cal_show_memorial": True,
    # 全局默认渠道 id：设置后未指定渠道的事项、每日推送与系统提醒默认走该渠道（空 = 未设置）
    "default_channel_id": "",
    # 启停提醒：小纸鹤被停用/异常中断后恢复时，向通知渠道推送一条启停/恢复通知
    "lifecycle_notify": True,
    "counter_order": [],  # 日子卡片自定义顺序（卡片 id 数组）
    # 初次使用引导：用户勾选「不再弹出」后置 True；未完成两步时由前端据此决定是否显示
    "onboarding_hidden": False,
}


def get_prefs():
    out = dict(DEFAULT_PREFS)
    rows = query("SELECT config FROM user_prefs WHERE id = 1")
    if rows:
        try:
            cfg = json.loads(rows[0]["config"] or "{}")
            if isinstance(cfg, dict):
                out.update({k: v for k, v in cfg.items() if k in DEFAULT_PREFS})
                # 旧默认 36% 迁移为新的透明玻璃默认 10%（用户显式选过的其它数值保持不变）
                if out.get("dock_collapsed_opacity") == 0.36:
                    out["dock_collapsed_opacity"] = DEFAULT_PREFS["dock_collapsed_opacity"]
        except ValueError:
            pass
    # 列表与字符串单独规整，避免多个调用方共享可变引用或旧备份缺字段/类型异常
    out["counter_order"] = list(out["counter_order"]) if isinstance(out.get("counter_order"), list) else []
    out["default_channel_id"] = str(out.get("default_channel_id") or "")
    out["lifecycle_notify"] = bool(out.get("lifecycle_notify", True))
    out["onboarding_hidden"] = bool(out.get("onboarding_hidden", False))
    return out


def save_prefs(patch):
    if not isinstance(patch, dict):
        raise ValueError("偏好设置应为 JSON 对象")
    clean = {}
    if "dock_default" in patch:
        v = str(patch["dock_default"])
        if v not in ("auto", "collapsed", "expanded", "last"):
            raise ValueError("日子卡片默认状态只能是 auto / collapsed / expanded / last")
        clean["dock_default"] = v
    for key, lo, hi in (("dock_collapsed_opacity", 0.0, 0.95), ("dock_expanded_opacity", 0.45, 1.0)):
        if key in patch:
            try:
                v = float(patch[key])
            except (TypeError, ValueError):
                raise ValueError("不透明度应为数字")
            if not lo <= v <= hi:
                raise ValueError(f"不透明度需在 {int(lo*100)}%–{int(hi*100)}% 之间")
            clean[key] = round(v, 2)
    for key in ("cal_show_lunar", "cal_show_holiday_badge", "cal_show_memorial", "lifecycle_notify", "onboarding_hidden"):
        if key in patch:
            clean[key] = bool(patch[key])
    if "default_channel_id" in patch:
        raw = patch.get("default_channel_id")
        cid = "" if raw is None else str(raw).strip()
        if len(cid) > 64:
            raise ValueError("全局默认渠道 id 过长")
        prev_saved = str(get_prefs().get("default_channel_id") or "")
        if cid and cid != prev_saved:
            ch = get_channel(cid)
            if not ch:
                raise ValueError("所选全局默认渠道不存在，请刷新后重新选择")
            if not ch.get("enabled"):
                raise ValueError(f"渠道「{ch['name']}」已停用，请先启用后再设为全局默认渠道")
        clean["default_channel_id"] = cid
    if "counter_order" in patch:
        raw_order = patch["counter_order"]
        if not isinstance(raw_order, list):
            raise ValueError("日子顺序应为数组")
        order = []
        seen = set()
        for item in raw_order:
            if not isinstance(item, str):
                continue
            cid = item.strip()
            if not cid or len(cid) > 64 or cid in seen:
                continue
            seen.add(cid)
            order.append(cid)
            if len(order) >= 500:
                break
        clean["counter_order"] = order
    merged = get_prefs()
    old_default = str(merged.get("default_channel_id") or "")
    merged.update(clean)
    execute(
        "INSERT INTO user_prefs (id, config, updated_at) VALUES (1, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET config=excluded.config, updated_at=excluded.updated_at",
        (json.dumps(merged, ensure_ascii=False), now_iso()),
    )
    if old_default != str(merged.get("default_channel_id") or ""):
        # 切换全局默认渠道后，未指定渠道事项的旧待发实例随旧默认创建，清掉让下次物化按新默认重建，避免双发/漏发
        clear_unassigned_pending()
    return merged
