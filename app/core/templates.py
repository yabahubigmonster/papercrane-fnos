"""推送模板：变量渲染（含 {{#if 变量}}...{{/if}} 条件块）+ 内置模板 + 预览上下文。

模板只负责「怎么把一条提醒写成消息文案」，不负责发送；
定时投递与手动扫描（server.run_due / /api/run-due）、模板预览（/api/templates/preview）
全部走这里的同一套渲染逻辑，保证预览 = 实际收到。

模板解析顺序（R11b 起支持事项专用模板）：
  1. 事项专用模板（items.template_id，只对这条事项生效）
  → 2. 渠道显式绑定的模板（channels.template_id）
  → 3. 该事项类型专属模板（templates.kind_id = 事项 kind）
  → 4. 全局默认模板（通用模板 is_default=1）
  → 5. 内置 tpl_simple「简洁文本」兜底
  某层指向的模板 id 已不存在时视为该层未命中，自动继续向下匹配。
"""

import hashlib
import re
from datetime import date, datetime, timedelta

from . import calendar as cal
from . import db, lunar, timezones

# 变量清单：(key, 中文名, 说明, 示例)
VARIABLES = [
    ("title", "事项标题", "事项的标题文字", "域名续费"),
    ("kind", "类型", "事项类型名称（可在「管理类型」自定义）", "会员到期"),
    ("date", "日期", "事项日期 YYYY-MM-DD", "2026-12-27"),
    ("time", "时间", "事项时间 HH:MM", "15:00"),
    ("due", "计划时间", "日期 + 时间（按事项所选时区的墙上时间）", "2026-12-27 15:00"),
    ("weekday", "星期", "计划日期是周几", "周日"),
    ("lunar", "农历", "计划日期的农历写法", "冬月十九"),
    ("days", "距今天数", "计划日期距今天的天数（数字）", "1"),
    ("days_text", "倒计时文案", "今天 / 还有 N 天 / 已过 N 天", "还有 1 天"),
    ("lead_text", "提前量", "准点 / 提前 15 分钟 / 提前 1 天", "提前 1 天"),
    ("anniversary", "周年 / 周岁", "每年重复时是第几个生日 / 纪念日（没有则为空）", "1 周年"),
    ("elapsed_text", "纪念日已过去", "纪念日从起始日到今天已过多久（仅纪念日且日期已到，其他为空）", "已经过去 360 天"),
    ("elapsed_days", "纪念日天数", "纪念日已过去的天数（数字，其他为空）", "360"),
    ("priority", "优先级", "标记为「重要」时输出「重要」；普通事项为空（适合 {{#if priority}}）", "重要"),
    ("note", "备注", "事项备注原文", "记得提前续费"),
    ("repeat", "重复说明", "重复规则的中文说明", "每年，共 10 次"),
    ("tz", "时区", "事项指定的 IANA 时区（跟随系统时为空）", "Asia/Shanghai"),
    ("tz_label", "时区说明", "时区可读说明（跟随系统时为空）", "Asia/Shanghai · 中国标准时间（北京 / 上海） · UTC+8"),
    ("channel", "渠道名", "要发送到的推送渠道名称", "我的钉钉"),
    ("today", "今天日期", "渲染时的当天日期（按事项时区）", "2026-12-26"),
]

VARIABLE_KEYS = [v[0] for v in VARIABLES]

# 内置模板：3 套通用 + 5 套按事项类型（kind_id）专属样板
# v0.0.14 默认内置模板正文哈希：升级时只替换「用户没动过」的内置模板，用户改过的保持原样
V14_BUILTIN_HASHES = {"tpl_simple": ["0f197946c495770cdb4ad99b9908d1b5e51b5cc51241a9e748cc70c6c296b40a"], "tpl_card": ["0cb253040c609755e1f3523b8e11a33df17d5bd2f6e9ed16145150ed0c68bb78"], "tpl_care": ["8acf5c7c2a1e4866a42e9e754c0e2a6946d3984112077c6857348cceaea76313"], "tpl_kind_todo": ["e5a57484a7db0b35eeee0cb26ad3c603b6d3d571fae109c9064c0b588c713536"], "tpl_kind_subscription": ["21f2bb37c77fe7a3cb52e613c6029c0e5e15e6b32314dc7033ebf15d6c9de576"], "tpl_kind_domain": ["39c929037222fd43ba9e2e1ce5d6148a9edaf3f181ea03d2353dd1638f490810"], "tpl_kind_birthday": ["83e2b45a8c17a8577fb298bfbe31a8d95a7c0fec95dbe3ff36a2137c2be8f4d2"], "tpl_kind_anniversary": ["424af123e35b168eeef2d81c15fe6e80864a19aa3d172778569a4dfce1727002"]}

# 内置模板：3 套通用 + 5 套按事项类型（kind_id）专属样板
# 设计原则：每套的标题前缀、结构骨架、语气、主题色都不同，一眼能区分
BUILTIN_TEMPLATES = [
    {
        "id": "tpl_simple",
        "name": "简洁文本",
        "format": "text",
        "accent": "blue",
        "title_tpl": "[{{kind}}] {{title}}",
        "body_tpl": (
            "时间：{{due}}"
            "{{#if lead_text}} · {{lead_text}}{{/if}}"
            "{{#if priority}}\n标记：{{priority}}{{/if}}"
            "{{#if note}}\n备注：{{note}}{{/if}}"
        ),
        "builtin": 1,
        "is_default": 1,
        "kind_id": "",
    },
    {
        "id": "tpl_card",
        "name": "卡片通知",
        "format": "card",
        "accent": "indigo",
        "title_tpl": "▸ 日程提醒｜{{title}}",
        "body_tpl": (
            "**{{days_text}}**"
            "{{#if priority}} · {{priority}}{{/if}}\n\n"
            "- 事项类型：{{kind}}\n"
            "- 计划时间：{{due}}\n"
            "- 星期农历：{{weekday}} · 农历{{lunar}}\n"
            "- 提前提醒：{{lead_text}}"
            "{{#if note}}\n- 备注：{{note}}{{/if}}"
            "\n\n来自小纸鹤的日程卡片"
        ),
        "builtin": 1,
        "is_default": 0,
        "kind_id": "",
    },
    {
        "id": "tpl_care",
        "name": "温暖卡片",
        "format": "card",
        "accent": "turquoise",
        "title_tpl": "✦ 给你捎句话 · {{title}}",
        "body_tpl": (
            "> 别怕事情多，一件一件来就好。\n\n"
            "关于「**{{title}}**」：{{days_text}}"
            "{{#if priority}}（{{priority}}）{{/if}}\n"
            "定在 {{due}}（{{weekday}}），{{lead_text}}提醒你。"
            "{{#if note}}\n\n记得带上：{{note}}{{/if}}"
            "\n\n愿今天顺顺利利，小纸鹤陪你。 —— 来自 {{today}} 的惦记"
        ),
        "builtin": 1,
        "is_default": 0,
        "kind_id": "",
    },
    {
        "id": "tpl_kind_todo",
        "name": "日常待办 · 清单卡",
        "format": "card",
        "accent": "blue",
        "title_tpl": "待办清单｜{{title}}",
        "body_tpl": (
            "□ **{{title}}**（{{days_text}}）\n"
            "{{#if priority}}标记：**{{priority}}**\n\n{{/if}}"
            "- 执行时间：{{due}}（{{weekday}}）\n"
            "- 提前提醒：{{lead_text}}"
            "{{#if note}}\n- 随身材料：{{note}}{{/if}}\n\n"
            "做完这一项，记得勾掉它。"
        ),
        "builtin": 1,
        "is_default": 0,
        "kind_id": "todo",
    },
    {
        "id": "tpl_kind_subscription",
        "name": "会员到期 · 续费提醒",
        "format": "card",
        "accent": "orange",
        "title_tpl": "续费提醒 · {{title}}",
        "body_tpl": (
            "**续费倒计时：{{days_text}}**"
            "{{#if priority}}（{{priority}}）{{/if}}\n\n"
            "- **服务名称**：{{title}}\n"
            "- **到期时刻**：{{due}}（{{weekday}}）\n"
            "- **提前通知**：{{lead_text}}"
            "{{#if note}}\n- **备注**：{{note}}{{/if}}\n\n"
            "> 还要继续用就及时续费；不用了记得去关闭自动扣款。"
        ),
        "builtin": 1,
        "is_default": 0,
        "kind_id": "subscription",
    },
    {
        "id": "tpl_kind_domain",
        "name": "域名到期 · 到期预警",
        "format": "card",
        "accent": "red",
        "title_tpl": "【域名预警】{{title}} 即将到期",
        "body_tpl": (
            "**到期倒计时：{{days_text}}**\n\n"
            "- **域名**：{{title}}\n"
            "- **到期时间**：{{due}}（{{weekday}}）\n"
            "- **建议提前量**：{{lead_text}}\n\n"
            "**需要做两件事**\n"
            "- 登录域名商后台续费并确认实名状态正常\n"
            "- 顺手检查 DNS 解析与自动续费开关"
            "{{#if note}}\n\n> 备注：{{note}}{{/if}}\n\n"
            "域名过期会导致网站和邮箱一起不可用，别拖到最后一天。"
        ),
        "builtin": 1,
        "is_default": 0,
        "kind_id": "domain",
    },
    {
        "id": "tpl_kind_birthday",
        "name": "生日提醒 · 温暖祝福",
        "format": "card",
        "accent": "carmine",
        "title_tpl": "生日快乐 · {{title}}",
        "body_tpl": (
            "**写给 {{title}}：**\n"
            "> 愿新的一岁，眼里有光，心中有爱，所求皆如愿。"
            "{{#if anniversary}}\n\n今年特别的日子：**{{anniversary}}**{{/if}}\n"
            "{{#if elapsed_text}}\n\n{{elapsed_text}}\n{{/if}}\n"
            "日期：{{due}}（{{weekday}} · 农历{{lunar}}）"
            "{{#if note}}\n\n**准备清单**：{{note}}{{/if}}"
            "\n\n—— 小纸鹤替你记着这个重要的日子"
        ),
        "builtin": 1,
        "is_default": 0,
        "kind_id": "birthday",
    },
    {
        "id": "tpl_kind_anniversary",
        "name": "纪念日 · 时光笺",
        "format": "card",
        "accent": "violet",
        "title_tpl": "时光笺 · {{title}}",
        "body_tpl": (
            "{{#if elapsed_text}}**{{elapsed_text}}**，每一步都算数。\n\n{{/if}}"
            "约定的日子：**{{due}}**（{{weekday}} · 农历{{lunar}}）"
            "{{#if anniversary}}\n今年的刻度：{{anniversary}}{{/if}}"
            "{{#if note}}\n\n**今年的约定**：{{note}}{{/if}}\n\n"
            "> 时间会把普通的日子，酿成值得纪念的故事。 —— 小纸鹤"
        ),
        "builtin": 1,
        "is_default": 0,
        "kind_id": "anniversary",
    },
]

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
WEEKDAY_NUM = {"1": "周一", "2": "周二", "3": "周三", "4": "周四", "5": "周五", "6": "周六", "7": "周日"}
REPEAT_BASE = {"once": "仅一次", "daily": "每天", "weekly": "每周", "monthly": "每月", "yearly": "每年"}
REPEAT_UNIT = {"daily": "天", "weekly": "周", "monthly": "月", "yearly": "年"}

_IF_RE = re.compile(r"\{\{#if\s+(\w+)\s*\}\}(.*?)\{\{/if\}\}", re.S)
_VAR_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")


def _tpl_hash(title_tpl, body_tpl):
    return hashlib.sha256((str(title_tpl or "") + "\n" + str(body_tpl or "")).encode("utf-8")).hexdigest()


def ensure_builtin():
    """补种缺失的内置模板；对「未改动过」的旧内置模板升级到新版成品样板（不覆盖用户修改）。

    同时清理历史遗留：类型专属模板不允许挂全局默认标记 is_default=1。
    """
    now = db.now_iso()
    rows = db.list_templates()
    existing = {t["id"]: t for t in rows}
    allowed_hashes = {}
    for t in BUILTIN_TEMPLATES:
        allowed_hashes.setdefault(t["id"], set()).update(V14_BUILTIN_HASHES.get(t["id"], []))
        allowed_hashes[t["id"]].add(_tpl_hash(t["title_tpl"], t["body_tpl"]))

    for tpl in BUILTIN_TEMPLATES:
        cur = existing.get(tpl["id"])
        if not cur:
            db.execute(
                """INSERT INTO templates (id,name,format,accent,title_tpl,body_tpl,builtin,is_default,kind_id,created_at,updated_at)
                   VALUES (:id,:name,:format,:accent,:title_tpl,:body_tpl,:builtin,:is_default,:kind_id,:created_at,:updated_at)""",
                {**tpl, "created_at": now, "updated_at": now},
            )
            continue
        # 已存在的通用模板保留库内当前默认标记，避免覆盖用户选择或把出厂默认写回成双默认
        clean_is_default = 0 if tpl["kind_id"] else int(cur.get("is_default") or 0)
        h = _tpl_hash(cur.get("title_tpl"), cur.get("body_tpl"))
        if h in allowed_hashes[tpl["id"]]:
            db.execute(
                """UPDATE templates SET format=?, accent=?, title_tpl=?, body_tpl=?, kind_id=?, is_default=?, updated_at=?
                   WHERE id=?""",
                (tpl["format"], tpl["accent"], tpl["title_tpl"], tpl["body_tpl"], tpl["kind_id"], clean_is_default, now, tpl["id"]),
            )
        elif cur.get("kind_id") != tpl["kind_id"] or (tpl["kind_id"] and cur.get("is_default")):
            # 用户改过正文但 kind_id / 全局默认标记需要修正时，只修正归属，不动正文
            db.execute(
                "UPDATE templates SET kind_id=?, is_default=? WHERE id=?",
                (tpl["kind_id"], clean_is_default, tpl["id"]),
            )
    # 清理所有类型专属模板上的全局默认标记
    db.execute("UPDATE templates SET is_default = 0 WHERE kind_id <> '' AND is_default <> 0")
    # 多默认去重：优先保留非 tpl_simple 中最近修改的一条；只有 tpl_simple 时保留它
    defaults = db.query("SELECT id FROM templates WHERE kind_id = '' AND is_default = 1")
    if len(defaults) > 1:
        ordered = db.query(
            """SELECT id FROM templates WHERE kind_id = '' AND is_default = 1
               ORDER BY (id = 'tpl_simple'), updated_at DESC, created_at DESC, id DESC"""
        )
        keep_id = ordered[0]["id"]
        db.execute("UPDATE templates SET is_default = 0 WHERE kind_id = '' AND id <> ? AND is_default <> 0", (keep_id,))
    if not db.query("SELECT 1 AS x FROM templates WHERE is_default = 1 AND kind_id = '' LIMIT 1"):
        row = db.query("SELECT id FROM templates WHERE kind_id = '' ORDER BY builtin DESC, created_at, id LIMIT 1")
        if row:
            db.execute("UPDATE templates SET is_default = 1 WHERE id = ?", (row[0]["id"],))


def reset_builtin():
    """强制把全部内置模板恢复为出厂 name/format/accent/title_tpl/body_tpl/kind_id/is_default。

    已存在的 UPDATE 并保留 created_at，缺失的 INSERT，builtin 统一为 1；
    类型专属模板强制 is_default=0，tpl_simple 恢复为全局默认（其它通用模板 is_default=0）；
    用户自建模板（builtin=0）不删除、不改名、不改内容。返回恢复的内置模板数量。
    """
    now = db.now_iso()
    for tpl in BUILTIN_TEMPLATES:
        kid = str(tpl.get("kind_id") or "")
        is_default = 1 if (not kid and tpl["id"] == "tpl_simple") else 0
        params = {
            "id": tpl["id"], "name": tpl["name"], "format": tpl["format"],
            "accent": tpl["accent"], "title_tpl": tpl["title_tpl"], "body_tpl": tpl["body_tpl"],
            "is_default": is_default, "kind_id": kid, "created_at": now, "updated_at": now,
        }
        if db.get_template(tpl["id"]):
            db.execute(
                """UPDATE templates SET name=:name, format=:format, accent=:accent,
                   title_tpl=:title_tpl, body_tpl=:body_tpl, builtin=1, is_default=:is_default,
                   kind_id=:kind_id, updated_at=:updated_at WHERE id=:id""",
                params,
            )
        else:
            db.execute(
                """INSERT INTO templates (id,name,format,accent,title_tpl,body_tpl,builtin,is_default,kind_id,created_at,updated_at)
                   VALUES (:id,:name,:format,:accent,:title_tpl,:body_tpl,1,:is_default,:kind_id,:created_at,:updated_at)""",
                params,
            )
    # 类型专属模板不允许挂全局默认；tpl_simple 为唯一通用默认
    db.execute("UPDATE templates SET is_default = 0 WHERE kind_id <> '' AND is_default <> 0")
    db.execute("UPDATE templates SET is_default = 0 WHERE id <> 'tpl_simple' AND kind_id = '' AND is_default <> 0")
    if not db.query("SELECT 1 AS x FROM templates WHERE is_default = 1 AND kind_id = '' LIMIT 1"):
        db.execute("UPDATE templates SET is_default = 1 WHERE id = 'tpl_simple'")
    return len(BUILTIN_TEMPLATES)


def render(text, ctx):
    """渲染模板：先处理 {{#if 变量}}...{{/if}}（变量为空/空白视为假），再替换 {{变量}}。未知变量原样保留。"""
    s = str(text or "")
    for _ in range(12):
        m = _IF_RE.search(s)
        if not m:
            break
        truthy = str(ctx.get(m.group(1), "") or "").strip() != ""
        s = s[:m.start()] + (m.group(2) if truthy else "") + s[m.end():]

    def sub(m):
        key = m.group(1)
        if key in ctx:
            v = ctx.get(key)
            return "" if v is None else str(v)
        return m.group(0)

    return _VAR_RE.sub(sub, s)


def lead_text_of(minutes):
    m = int(minutes or 0)
    if m <= 0:
        return "准点"
    if m % 10080 == 0:
        return f"提前 {m // 10080} 周"
    if m % 1440 == 0:
        return f"提前 {m // 1440} 天"
    if m % 60 == 0:
        return f"提前 {m // 60} 小时"
    return f"提前 {m} 分钟"


def repeat_text(item):
    if not item:
        return ""
    r = item.get("repeat") or "once"
    base = REPEAT_BASE.get(r, r)
    try:
        iv = int(item.get("interval") or 1)
    except (TypeError, ValueError):
        iv = 1
    if r != "once" and iv > 1:
        base = f"每 {iv} {REPEAT_UNIT.get(r, '')}"
    if r == "weekly" and item.get("weekdays"):
        names = [WEEKDAY_NUM.get(x.strip(), x.strip()) for x in str(item["weekdays"]).split(",") if x.strip()]
        if names:
            base += "（" + "、".join(names) + "）"
    if item.get("calendar") == "lunar":
        base = "农历" + base
    if item.get("end_date"):
        base += f"，至 {item['end_date']}"
    if item.get("end_count"):
        base += f"，共 {int(item['end_count'])} 次"
    return base


def priority_text_of(item):
    """重要（1）返回「重要」；普通（0）返回空串，方便模板用 {{#if priority}} 隐藏。"""
    try:
        pr = int((item or {}).get("priority") or 0)
    except (TypeError, ValueError):
        pr = 0
    if pr <= 0:
        return ""
    return db.ITEM_PRIORITIES.get(pr, "")


def build_context(item, due_dt, notify_dt=None, channel=None, now=None):
    """把事项 + 触发时刻整理成模板变量字典。due_dt/notify_dt 为带时区 datetime。

    v0.0.14：所有日期/时刻/天数都以「事项所选时区」的墙上时间为准（空 = 服务器时区），
    与调度器写入的 UTC 时刻解耦。
    """
    now = now or datetime.now().astimezone()
    if now.tzinfo is None:
        now = now.astimezone()
    due_dt = due_dt or now
    if due_dt.tzinfo is None:
        due_dt = due_dt.astimezone()
    item = item or {}
    tz_key = str(item.get("tz") or "")
    tzinfo_ = timezones.tz_for(tz_key)
    now_local = now.astimezone(tzinfo_)
    due_local = due_dt.astimezone(tzinfo_)
    today = now_local.date()
    due_date = due_local.date()
    days = (due_date - today).days
    if days == 0:
        days_text = "今天"
    elif days > 0:
        days_text = f"还有 {days} 天"
    else:
        days_text = f"已过 {-days} 天"
    if notify_dt is not None:
        if notify_dt.tzinfo is None:
            notify_dt = notify_dt.astimezone()
        lead_minutes = max(0, int(round((due_dt - notify_dt).total_seconds() / 60)))
    else:
        try:
            lead_minutes = max(0, int(item.get("lead_minutes") or 0))
        except (TypeError, ValueError):
            lead_minutes = 0
    kind = db.get_kind(item.get("kind") or "") or {}
    info = lunar.day_info(due_date)
    try:
        cd = cal.countdown(item, today) if item else None
    except Exception:  # noqa: BLE001 日期异常时不影响推送
        cd = None
    elapsed = cal.elapsed_anniversary(item, today) if item else None
    hhmm = str(item.get("time") or due_local.strftime("%H:%M"))
    return {
        "title": str(item.get("title") or ""),
        "kind": str(kind.get("name") or item.get("kind") or ""),
        "kind_color": str(kind.get("color") or ""),
        "date": due_date.isoformat(),
        "time": hhmm,
        "due": f"{due_date.isoformat()} {hhmm}",
        "weekday": WEEKDAYS[due_date.weekday()],
        "lunar": info.get("lunar", "") or "",
        "days": str(days),
        "days_text": days_text,
        "lead_minutes": str(lead_minutes),
        "lead_text": lead_text_of(lead_minutes),
        "anniversary": str((cd or {}).get("anniversary") or ""),
        "elapsed_text": (elapsed or {}).get("text", ""),
        "elapsed_days": str((elapsed or {}).get("days", "")) if elapsed else "",
        "priority": priority_text_of(item),
        "note": str(item.get("note") or ""),
        "repeat": repeat_text(item),
        "channel": str((channel or {}).get("name") or ""),
        "today": today.isoformat(),
        "tz": tz_key,
        "tz_label": timezones.label_of(tz_key, now) if tz_key else "",
    }


def _sample_item(kind_id, today):
    """按事项类型给出用于模板预览的示例事项（返回 item, due_date）。"""
    if kind_id == "todo":
        due = today + timedelta(days=1)
        return {
            "kind": "todo", "title": "交房租", "note": "记得提前转账",
            "date": due.isoformat(), "time": "10:00", "repeat": "once",
            "interval": 1, "lead_minutes": 60, "calendar": "solar",
        }, due
    if kind_id == "domain":
        due = today + timedelta(days=15)
        return {
            "kind": "domain", "title": "example.com 域名", "note": "记得提前续费，别让网站掉线",
            "date": due.isoformat(), "time": "09:00", "repeat": "yearly",
            "interval": 1, "lead_minutes": 10080, "calendar": "solar",
        }, due
    if kind_id == "birthday":
        due = today + timedelta(days=3)
        base = due - timedelta(days=365 * 30)
        return {
            "kind": "birthday", "title": "妈妈生日", "note": "订蛋糕",
            "date": base.isoformat(), "time": "09:00", "repeat": "yearly",
            "interval": 1, "lead_minutes": 1440, "calendar": "solar",
        }, due
    if kind_id == "anniversary":
        base = today - timedelta(days=360)
        item = {
            "kind": "anniversary", "title": "我们的纪念日", "note": "一起去看海",
            "date": base.isoformat(), "time": "09:00", "repeat": "yearly",
            "interval": 1, "lead_minutes": 1440, "calendar": "solar",
        }
        due = cal.next_occurrence(item, today) or (today + timedelta(days=5))
        return item, due
    if kind_id == "subscription":
        due = today + timedelta(days=1)
        base = due - timedelta(days=365)
        return {
            "kind": "subscription", "title": "视频网站年费会员",
            "note": "年付 198 元，不常用可考虑取消自动续费",
            "date": base.isoformat(), "time": "15:00", "repeat": "yearly",
            "interval": 1, "lead_minutes": 1440, "calendar": "solar",
        }, due
    # 通用模板示例：日常待办（不再借用域名续费，避免和类型专属模板看着像）
    due = today + timedelta(days=1)
    return {
        "kind": "todo", "title": "给妈妈打个电话",
        "note": "问问周末要不要回家吃饭",
        "date": due.isoformat(), "time": "19:30", "repeat": "once",
        "interval": 1, "lead_minutes": 30, "calendar": "solar",
    }, due


def sample_context(now=None, kind_id=""):
    """模板预览用的示例变量（按类型切换示例事项）。"""
    now = now or datetime.now().astimezone()
    today = now.date()
    item, due = _sample_item(kind_id or "", today)
    try:
        hh, mm = (int(x) for x in str(item.get("time") or "09:00").split(":")[:2])
    except (ValueError, AttributeError):
        hh, mm = 9, 0
    tzinfo_ = timezones.tz_for("")
    due_dt = datetime(due.year, due.month, due.day, hh, mm, tzinfo=tzinfo_)
    notify_dt = due_dt - timedelta(minutes=int(item.get("lead_minutes") or 0))
    return build_context(item, due_dt, notify_dt, {"name": "示例渠道"}, now)


def templates_for_kind(kind_id):
    """某个事项类型可用的专属模板（默认优先；同类多个时取最近修改/新建的那份）。"""
    if not kind_id:
        return []
    rows = [t for t in db.list_templates() if (t.get("kind_id") or "") == kind_id]
    rows.sort(key=lambda t: ((t.get("name") or ""), (t.get("id") or "")))
    rows.sort(key=lambda t: str(t.get("updated_at") or t.get("created_at") or ""), reverse=True)
    rows.sort(key=lambda t: -(t.get("is_default") or 0))
    return rows


def resolve_template(channel, item=None):
    """解析应使用的模板，返回 (tpl, source)。

    优先级：事项专用模板 item.template_id → 渠道绑定 template_id → 类型专属（kind_id = item.kind）
    → 全局默认（通用模板 is_default=1）→ 内置简洁文本兜底。
    source 取值：item / channel / kind / global / builtin；某层模板 id 悬空时继续向下回落。
    """
    item_tid = str((item or {}).get("template_id") or "").strip()
    if item_tid:
        tpl = db.get_template(item_tid)
        if tpl:
            return tpl, "item"
    ch_tid = str((channel or {}).get("template_id") or "").strip()
    if ch_tid:
        tpl = db.get_template(ch_tid)
        if tpl:
            return tpl, "channel"
    kind_id = str((item or {}).get("kind") or "")
    if kind_id:
        rows = templates_for_kind(kind_id)
        if rows:
            return rows[0], "kind"
    rows = db.query("SELECT * FROM templates WHERE kind_id = '' AND is_default = 1 ORDER BY created_at LIMIT 1")
    if rows:
        return rows[0], "global"
    return dict(BUILTIN_TEMPLATES[0]), "builtin"


def template_for_channel(channel, item=None):
    """按新解析链返回模板（签名兼容旧调用方；优先级详见 resolve_template）。"""
    tpl, _ = resolve_template(channel, item)
    return tpl


def render_for_channel(channel, item, due_dt, notify_dt=None, now=None):
    """按「事项专用 → 渠道绑定 → 类型专属 → 全局默认 → 内置兜底」解析模板并渲染。"""
    tpl, source = resolve_template(channel, item)
    ctx = build_context(item, due_dt, notify_dt, channel, now)
    return {
        "title": render(tpl.get("title_tpl", ""), ctx),
        "body": render(tpl.get("body_tpl", ""), ctx),
        "format": tpl.get("format") or "text",
        "accent": tpl.get("accent") or "blue",
        "template_id": tpl.get("id", ""),
        "template_name": tpl.get("name", ""),
        "template_kind_id": tpl.get("kind_id", ""),
        "template_source": source,
    }


def preview(payload):
    """模板预览：支持传 title_tpl/body_tpl 草稿、或直接传 id / template_id 预览已存模板。

    永不因渲染异常抛 500：任何错误都以 (None, 中文提示) 返回。
    """
    payload = payload or {}
    base = {}
    tpl_id = str(payload.get("id") or payload.get("template_id") or "").strip()
    if tpl_id:
        base = db.get_template(tpl_id) or {}
        if not base and not payload.get("title_tpl"):
            return None, "模板不存在或已被删除"
    title_tpl = str(payload["title_tpl"] if "title_tpl" in payload else base.get("title_tpl") or "")
    body_tpl = str(payload["body_tpl"] if "body_tpl" in payload else base.get("body_tpl") or "")
    if not title_tpl.strip():
        return None, "请填写标题模板"
    fmt = str(payload.get("format") or base.get("format") or "text")
    if fmt not in db.VALID_TEMPLATE_FORMATS:
        fmt = "text"
    accent = str(payload.get("accent") or base.get("accent") or "blue")
    if accent not in db.TEMPLATE_ACCENTS:
        accent = "blue"
    try:
        item_id = str(payload.get("item_id") or "").strip()
        ctx = None
        kind_id = str(payload.get("kind_id") if payload.get("kind_id") is not None else base.get("kind_id") or "").strip()
        if item_id:
            item = db.get_item(item_id)
            if not item:
                return None, "用于预览的事项不存在"
            today = datetime.now().astimezone().date()
            try:
                nxt = cal.next_occurrence(item, today)
                d = nxt or date.fromisoformat(item["date"])
            except Exception:  # noqa: BLE001
                d = today
            try:
                hh, mm = (int(x) for x in str(item.get("time") or "09:00").split(":")[:2])
            except (ValueError, AttributeError):
                hh, mm = 9, 0
            due_dt = datetime(d.year, d.month, d.day, hh, mm, tzinfo=timezones.tz_for(item.get("tz")))
            try:
                notify_dt = due_dt - timedelta(minutes=int(item.get("lead_minutes") or 0))
            except (TypeError, ValueError):
                notify_dt = due_dt
            ctx = build_context(item, due_dt, notify_dt, {"name": "示例渠道"})
            kind_id = item.get("kind") or kind_id
        else:
            ctx = sample_context(kind_id=kind_id)
            kind = db.get_kind(kind_id) if kind_id else None
            if kind:
                ctx["kind"] = kind["name"]
                ctx["kind_color"] = kind.get("color", "")
        return {
            "title": render(title_tpl, ctx),
            "body": render(body_tpl, ctx),
            "format": fmt,
            "accent": accent,
            "using": "item" if item_id else "sample",
            "sample_kind": ctx.get("kind", ""),
            "kind_id": kind_id,
        }, None
    except Exception as exc:  # noqa: BLE001
        return None, f"预览渲染失败：{type(exc).__name__}: {exc}"


def template_view(tpl):
    """给前端列表用的视图：附带按示例数据（按适用类型）渲染好的预览。"""
    kid = tpl.get("kind_id") or ""
    ctx = sample_context(kind_id=kid)
    kind = db.get_kind(kid) if kid else None
    if kind:
        ctx["kind"] = kind["name"]
        ctx["kind_color"] = kind.get("color", "")
    return {
        **tpl,
        "kind_name": kind["name"] if kind else "",
        "sample_title": ctx.get("title", ""),
        "preview": {
            "title": render(tpl.get("title_tpl", ""), ctx),
            "body": render(tpl.get("body_tpl", ""), ctx),
        },
    }
