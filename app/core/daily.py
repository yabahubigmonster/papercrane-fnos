"""每日推送模块（v0.0.15 起，独立成模块方便按用户后续规划扩展）。

当前已可用：
- 每天按指定时间（可选 IANA 时区，默认跟随 NAS）定时推送到指定渠道；
- 温馨小文案：内置文案池，或用户自己每行一条的文案池，按天轮换不重复；
- 页面实时预览（不保存也能预览表单草稿）、手动发送测试；
- 结构化诊断日志：事件 key = `daily`（界面显示「每日推送」）。

天气部分（等用户规划后再定数据源与细节）：
- 已预留 `content_mode="weather"` 与 `weather_city`、`tz` 字段及 `build_weather_body()` 接入点；
- 在天气数据源接入前（WEATHER_READY=False），预览明确标注「数据源未接入」，调度器到期只记录
  一条「跳过：天气数据源未接入」日志并按日去重，绝不发假天气、不每 30 秒刷屏；
- 天气接入时只需实现 `fetch_weather(cfg)` 返回文本并令 WEATHER_READY=True，其余调度/去重/日志复用。
"""

import json
import re
from datetime import datetime, timedelta

from . import db, lunar, notifier, timezones

EVENT_KEY = "daily"
EVENT_LABEL = "每日推送"
WEATHER_READY = False
WEATHER_NOTE = "天气数据源尚未接入：已为你预留城市、时区与推送时间配置，等你规划好天气内容与来源后接入。"

BUILTIN_QUOTES = [
    "愿你今天心里有光，眼里有暖，抬头有风来。",
    "日子慢慢来，事情一件件做，你已经做得很好了。",
    "把普通的一天过好，就是不普通的本事。",
    "别忘了给自己留十分钟，喝杯热水，看看窗外。",
    "今天的你不必完美，认真生活就已经值得夸奖。",
    "愿你遇事宜缓、处变不惊，守住自己的节奏。",
    "小小的期待也值得被认真对待，今天也要开心一点。",
    "烦恼先放一放，先把眼前这一小步走好。",
    "愿你三冬暖，愿你春不寒，愿你今天有好心情。",
    "给生活一点耐心，它会在不经意处给你惊喜。",
    "累了就歇一会儿，休息不是偷懒，是为了走得更远。",
    "今天适合做一件让自己开心的小事，比如吃顿好的。",
    "温柔地对待世界，也别忘了温柔地对待自己。",
    "所有的好运气，都藏在认真生活的细节里。",
    "愿你眼里有星河，笑里藏清风，日日是好日。",
    "不必追赶别人的时钟，你自有你的花期。",
    "风很温柔，花很浪漫，今天也很值得。",
    "把期待放小一点，快乐就容易大一点。",
    "昨夜星河长明，今朝万事可期。",
    "去做想做的事吧，趁阳光正好，微风不燥。",
    "愿你被这个世界温柔以待，也有余力温柔别人。",
    "平凡的一天，也值得被好好收藏。",
    "今日份的小好运正在派送途中，记得查收。",
    "睡前把灯调暗，让一天的忙碌慢慢落幕。",
    "清晨推开窗，让第一缕阳光替你说声早安。",
    "新的一天开始了，先给自己一个轻轻的微笑。",
    "早饭热乎乎地吃，今天就有了暖暖的开头。",
    "出门前整理好心情，路边的小花也在为你开放。",
    "午后犯困的时候，允许自己闭眼歇一小会儿。",
    "忙了这么久，起身伸个懒腰，肩膀放松一下吧。",
    "把桌面收拾整齐，心也会跟着亮堂起来。",
    "认真吃好每一顿饭，就是对自己最实在的照顾。",
    "口渴了记得喝水，照顾好自己从这些小事开始。",
    "傍晚去走一走，让晚风把一天的疲惫吹散。",
    "抬头看看天上的云，它们从不着急赶往哪里。",
    "今天不想说话也没关系，安静也是一种休息。",
    "做不到的事情先放一放，明天再试也来得及。",
    "允许自己偶尔慢一点，脚步轻了心也松了。",
    "你不需要一直坚强，累了也可以靠一靠。",
    "多看看自己已经做到的，每一小步都算数。",
    "新芽在悄悄长大，你的小小愿望也在发芽。",
    "下雨的午后适合听一首歌，让心安静待一会儿。",
    "起风的日子带来凉意，也带来清爽的好精神。",
    "阳光晒在背上的午后，连时间都慢了下来。",
    "给很久没联系的朋友发句问候，想念不用等理由。",
    "一句轻轻的叮咛，是藏在日常里的牵挂。",
    "空闲的日子不用排满行程，睡到自然醒也很幸福。",
    "留一点时间什么都不做，发发呆也很有意义。",
    "专注做完手边这一件小事，再安心喝杯茶。",
    "把大目标拆成今天能完成的一小格，慢慢来。",
    "今晚早点关灯休息，好梦正在被窝等你。",
    "睡前想一想今天的小确幸，安安稳稳睡个好觉。",
    "结束了今天的忙碌，对自己说一句辛苦啦。",
    "未完成的清单先合上，夜晚属于安静和好眠。",
    "街角的面包香、路边的树影，都值得多看一眼。",
    "如果今天有点小失落，抱抱自己，慢慢来也没关系。",
    "好运也许就在下一个路口，慢慢走，不着急。",
    "给明天留一个小小的期待，今晚安心睡个好觉。",
    "不着急成为更好的人，先喜欢今天的自己。",
    "把心里的感谢说给在乎的人听，温暖会来回流动。",
]

MODES = ("quote", "weather")
MODE_LABELS = {"quote": "温馨小文案", "weather": "每日天气（预留）"}
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _log_fields(channel, meta=None, detail="", extra=None):
    meta = meta or {}
    out = {
        "channel_id": channel["id"] if channel else "",
        "channel_name": channel["name"] if channel else "",
        "channel_type": channel["type"] if channel else "",
        "detail": detail,
        "http_status": meta.get("http_status"),
        "error_code": meta.get("error_code", ""),
        "request_info": meta.get("request_info", ""),
        "response_info": meta.get("response_info", ""),
        "duration_ms": meta.get("duration_ms"),
        "extra": extra or {},
    }
    if meta.get("hint"):
        out["extra"]["hint"] = meta["hint"]
    return out


def default_config():
    return {
        "enabled": 0,
        "time": "08:30",
        "tz": "",
        "channel_id": "",
        "content_mode": "quote",
        "quotes": [],
        "weather_city": "",
        "format": "card",
        "accent": "turquoise",
    }


def get_config():
    cfg = default_config()
    row = db.get_daily_row()
    if row and row.get("config"):
        try:
            saved = json.loads(row["config"])
            if isinstance(saved, dict):
                for k in cfg:
                    if k in saved:
                        cfg[k] = saved[k]
        except (ValueError, TypeError):
            pass
    return cfg


def clean_quotes(raw):
    """支持传字符串（每行一条）或字符串列表；去空、去重、最多 50 条、每条 ≤200 字。"""
    if isinstance(raw, str):
        lines = raw.replace("\r\n", "\n").split("\n")
    elif isinstance(raw, list):
        lines = [str(x) for x in raw]
    else:
        lines = []
    out = []
    for ln in lines:
        t = ln.strip()[:200]
        if t and t not in out:
            out.append(t)
        if len(out) >= 50:
            break
    return out


def validate_and_normalize(data, base=None):
    """合并并校验配置（只取已知字段）。返回 (cfg, error)。"""
    cfg = dict(base or default_config())
    data = data or {}
    for k in cfg:
        if k in data:
            cfg[k] = data[k]
    cfg["enabled"] = 1 if str(cfg.get("enabled")).lower() in ("1", "true", "on", "yes") else 0
    cfg["time"] = str(cfg.get("time") or "").strip()
    if not TIME_RE.match(cfg["time"]):
        return None, "每日推送时间格式应为 HH:MM（如 08:30）"
    cfg["tz"] = timezones.normalize_zone(cfg.get("tz"))
    if cfg["tz"] is None:
        return None, "不支持的时区，请从时区下拉列表中选择"
    mode = str(cfg.get("content_mode") or "quote").strip()
    if mode not in MODES:
        return None, "推送内容类型只能是 quote（温馨小文案）或 weather（每日天气）"
    cfg["content_mode"] = mode
    cfg["quotes"] = clean_quotes(cfg.get("quotes"))
    cfg["weather_city"] = str(cfg.get("weather_city") or "").strip()[:40]
    fmt = str(cfg.get("format") or "card")
    if fmt not in db.VALID_TEMPLATE_FORMATS:
        fmt = "card"
    cfg["format"] = fmt
    accent = str(cfg.get("accent") or "turquoise")
    if accent not in db.TEMPLATE_ACCENTS:
        accent = "turquoise"
    cfg["accent"] = accent

    ch_id = str(cfg.get("channel_id") or "").strip()
    cfg["channel_id"] = ch_id
    if ch_id and not db.get_channel(ch_id):
        return None, "所选推送渠道不存在，请重新选择"
    eff_id = ch_id or db.default_channel_id()
    if cfg["enabled"] and not eff_id:
        return None, "开启每日推送前，请先选择推送到哪个渠道（或先在推送设置里设置全局默认渠道）"
    if cfg["enabled"] and eff_id:
        ch = db.get_channel(eff_id) or {}
        if not ch.get("enabled"):
            return None, f"渠道「{ch.get('name', '')}」当前已停用，请先启用该渠道或换一个渠道"
    return cfg, None


def save_config(data):
    row = db.get_daily_row()
    cur = get_config()
    cfg, err = validate_and_normalize(data, base=cur)
    if err:
        return None, err
    last_sent = (row or {}).get("last_sent", "")
    last_status = (row or {}).get("last_status", "")
    db.save_daily_row(json.dumps(cfg, ensure_ascii=False), last_sent, last_status)
    db.add_log(event="config", status="ok", channel_name=EVENT_LABEL,
               detail=f"更新每日推送配置（{'已开启' if cfg['enabled'] else '已关闭'} · {cfg['time']} · {MODE_LABELS[cfg['content_mode']]}）",
               extra={"daily": True})
    return public_state(cfg), None


def _pick_quote(cfg, day):
    pool = cfg.get("quotes") or BUILTIN_QUOTES
    if not pool:
        pool = BUILTIN_QUOTES
    return pool[day.toordinal() % len(pool)]


def _quote_text(cfg, day):
    return _pick_quote(cfg, day)


def build_weather_body(cfg, day):
    """天气接入点（待用户规划数据源后实现 fetch_weather）。

    返回 (body_text, ready)。当前数据源未接入：返回规划说明与 ready=False，
    调度器不会把它当真实天气发出。
    """
    return WEATHER_NOTE, False


def render_daily(cfg, now=None):
    """渲染某一天的每日推送内容，返回 (title, body, meta_dict)。"""
    tzinfo_ = timezones.tz_for(cfg.get("tz"))
    now = now or datetime.now().astimezone()
    local_now = now.astimezone(tzinfo_)
    today = local_now.date()
    weekday = "一二三四五六日"[today.weekday()]
    lunar_str = lunar.day_info(today).get("lunar", "")
    mode = cfg.get("content_mode", "quote")
    tz_label = timezones.label_of(cfg.get("tz"), local_now) if cfg.get("tz") else ""
    meta = {
        "date": today.isoformat(),
        "weekday": "星期" + weekday,
        "lunar": lunar_str,
        "tz_label": tz_label,
        "content_mode": mode,
        "mode_label": MODE_LABELS.get(mode, mode),
        "weather_ready": WEATHER_READY,
    }
    if mode == "weather":
        city = cfg.get("weather_city") or "未填写城市"
        body_ready, ok = build_weather_body(cfg, today)
        title = f"每日天气 · {city} · {today.month}月{today.day}日"
        if ok:
            meta["content_text"] = body_ready
            body = f"**{today.month}月{today.day}日 · 星期{weekday}**（{city}）\n\n{body_ready}"
        else:
            meta["content_text"] = body_ready
            body = (
                f"**{today.month}月{today.day}日 · 星期{weekday}**（城市：{city}）\n\n"
                f"{body_ready}\n\n"
                "> 这封预览仅用于确认推送样式；天气数据源接入前不会自动发送天气内容。"
            )
        return title, body, meta

    quote = _quote_text(cfg, today)
    meta["quote"] = quote
    meta["content_text"] = quote
    title = f"小纸鹤 · 每日一句（{today.month}月{today.day}日）"
    body = (
        f"**{today.month}月{today.day}日 · 星期{weekday}**"
        f"{f'（农历{lunar_str}）' if lunar_str else ''}\n\n"
        f"> {quote}\n\n"
        "—— 来自小纸鹤的每日问候"
    )
    return title, body, meta


def _next_run_info(cfg, now=None):
    if not cfg.get("enabled"):
        return "", "未开启每日定时推送"
    tzinfo_ = timezones.tz_for(cfg.get("tz"))
    now = now or datetime.now().astimezone()
    local_now = now.astimezone(tzinfo_)
    hh, mm = (int(x) for x in cfg["time"].split(":"))
    cand = local_now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    last_sent = (db.get_daily_row() or {}).get("last_sent", "")
    today_key = local_now.date().isoformat()
    if cand <= local_now or last_sent == today_key:
        cand = cand + timedelta(days=1)
    label = timezones.label_of(cfg.get("tz"), cand) if cfg.get("tz") else "跟随 NAS 时区"
    return cand.isoformat(timespec="minutes"), f"{cand.strftime('%m-%d %H:%M')}（{label}）"


def effective_channel_id(cfg):
    """每日推送实际使用的渠道：显式指定的优先，未指定时跟随全局默认渠道。"""
    cid = str((cfg or {}).get("channel_id") or "").strip()
    return cid or db.default_channel_id()


def public_state(cfg=None):
    cfg = cfg or get_config()
    row = db.get_daily_row() or {}
    title, body, meta = render_daily(cfg)
    next_iso, next_text = _next_run_info(cfg)
    eff_id = effective_channel_id(cfg)
    ch = db.get_channel(eff_id) if eff_id else None
    return {
        "config": cfg,
        "last_sent": row.get("last_sent", ""),
        "last_status": row.get("last_status", ""),
        "next_run_at": next_iso,
        "next_run_text": next_text,
        "channel_name": ch["name"] if ch else "",
        "channel_type": ch["type"] if ch else "",
        "effective_channel_id": eff_id,
        "channel_inherited": (not cfg.get("channel_id")) and bool(eff_id),
        "weather_ready": WEATHER_READY,
        "weather_note": WEATHER_NOTE,
        "builtin_quote_count": len(BUILTIN_QUOTES),
        "custom_quote_count": len(cfg.get("quotes") or []),
        "preview": {"title": title, "body": body, "format": cfg["format"], "accent": cfg["accent"], "meta": meta},
    }


def preview_api(data=None):
    """用表单当前内容（可未保存）生成预览，不写库、不发送；渠道尚未选也能预览文案。"""
    base = get_config()
    relaxed = dict(data or {})
    relaxed["enabled"] = 0
    ch_id = str(relaxed.get("channel_id", base.get("channel_id", "")) or "").strip()
    if ch_id and not db.get_channel(ch_id):
        relaxed["channel_id"] = ""
    cfg, err = validate_and_normalize(relaxed, base=base)
    if err:
        return None, err
    data = data or {}
    form_enabled = str(data.get("enabled", base.get("enabled", 0))).lower() in ("1", "true", "on", "yes")
    view = public_state(cfg)
    _, t_text = _next_run_info({**cfg, "enabled": 1})
    next_text = f"下次预计：{t_text}" if form_enabled else f"未开启定时推送（开启后每天 {cfg['time']} 发送；下次预计 {t_text}）"
    return {
        "preview": view["preview"],
        "next_run_text": next_text,
        "weather_note": WEATHER_NOTE,
    }, None


def run_due(now=None):
    """调度入口（每 30 秒由 server.scheduler_loop 调用）：到点且今天未发过才发，按日幂等。"""
    cfg = get_config()
    res = {"sent": 0, "failed": 0, "skipped": 0}
    if not cfg.get("enabled"):
        return res
    tzinfo_ = timezones.tz_for(cfg.get("tz"))
    now = now or datetime.now().astimezone()
    local_now = now.astimezone(tzinfo_)
    today_key = local_now.date().isoformat()
    row = db.get_daily_row() or {}
    if row.get("last_sent") == today_key:
        return res
    hh, mm = (int(x) for x in cfg["time"].split(":"))
    target = local_now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if local_now < target:
        return res

    def mark(status_key, status_log, detail, meta=None, channel=None):
        db.save_daily_row(json.dumps(cfg, ensure_ascii=False), today_key, detail)
        db.add_log(event=EVENT_KEY, status=status_log, **_log_fields(
            channel, meta, detail, {"daily": True, "date": today_key, "content_mode": cfg["content_mode"]}
        ))
        res[status_key] += 1

    eff_id = effective_channel_id(cfg)
    ch = db.get_channel(eff_id) if eff_id else None
    if not ch or not ch.get("enabled"):
        if not eff_id:
            detail = f"每日推送跳过：未选择推送渠道且未设置全局默认渠道（{today_key}）"
        else:
            detail = f"每日推送跳过：推送渠道不存在或已停用（{today_key}）"
        mark("skipped", "skip", detail, channel=ch)
        return res

    try:
        title, body, meta = render_daily(cfg, now)
    except Exception as exc:  # noqa: BLE001
        mark("failed", "fail", f"每日推送渲染异常（{type(exc).__name__}: {exc}）", channel=ch)
        return res
    if cfg["content_mode"] == "weather" and not WEATHER_READY:
        # 天气源未接入：明确写跳过日志，不发占位内容骚扰用户
        mark("skipped", "skip", f"每日天气已跳过（数据源尚未接入，{today_key}）", channel=ch)
        return res

    try:
        ok, detail, nmeta = notifier.send(
            ch, title, body, dedupe_key=f"daily:{today_key}:{ch['id']}",
            fmt=cfg["format"], accent=cfg["accent"],
        )
    except Exception as exc:  # noqa: BLE001
        ok, detail, nmeta = False, f"发送异常（{type(exc).__name__}: {exc}）", {}
    mark("sent" if ok else "failed", "ok" if ok else "fail",
         f"每日推送{'已发送' if ok else '失败'}：{detail}", nmeta, ch)
    return res


def send_test(data=None):
    """手动发送一次测试（不受启用开关限制；天气模式未接入时发送明确标注的样式预览）。"""
    base = get_config()
    payload = dict(data or {})
    payload["enabled"] = 0  # 测试不要求已开启
    cfg, err = validate_and_normalize(payload, base=base)
    if err:
        return {"ok": False, "error": err}, None
    eff_id = effective_channel_id(cfg)
    if not eff_id:
        return {"ok": False, "error": "请先选择推送到哪个渠道，或先在推送设置里设置全局默认渠道"}, None
    ch = db.get_channel(eff_id)
    if not ch:
        return {"ok": False, "error": "所选推送渠道不存在"}, None
    if not ch.get("enabled"):
        return {"ok": False, "error": f"渠道「{ch['name']}」已停用，请先启用后再测试"}, None

    title, body, meta = render_daily(cfg)
    is_weather_preview = cfg["content_mode"] == "weather" and not WEATHER_READY
    if is_weather_preview:
        title = "[样式预览] " + title
    else:
        title = title + "（测试）"
    ok, detail, nmeta = notifier.send(
        ch, title, body, dedupe_key=f"daily_test:{db.new_id()}",
        fmt=cfg["format"], accent=cfg["accent"],
    )
    status_txt = "已发送" if ok else f"发送失败：{detail}"
    db.add_log(event=EVENT_KEY, status="ok" if ok else "fail",
               **_log_fields(ch, nmeta, f"每日推送测试（{MODE_LABELS[cfg['content_mode']]}）：{status_txt}",
                             {"daily": True, "test": True, "weather_preview": is_weather_preview}))
    if not ok and (nmeta.get("http_status") in (401, 403) or "token.invalid" in nmeta.get("error_code", "")):
        notifier.invalidate_token(ch["id"], ch["type"])
    return {
        "ok": ok,
        "detail": detail if not is_weather_preview else ("已发送天气样式预览（真实天气需数据源接入后才会发送）" if ok else detail),
        "title": title,
        "body": body,
        "meta": nmeta,
    }, None if ok else 400
