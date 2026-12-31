#!/usr/bin/env python3
"""小纸鹤 · 飞牛 fnOS Native 应用后端（纯标准库，多渠道 Hook 推送，多用户隔离）。

运行方式：
  fnOS: 由 cmd/main 提供 SOCKET_PATH / GATEWAY_PREFIX / DATA_DIR 等环境变量
        统一网关校验飞牛登录态后注入 X-Trim-Userid / X-Trim-Username / X-Trim-Isadmin，应用自动免登录并按用户隔离数据
  本地: python app/server.py  (默认监听 127.0.0.1:8765，用户名密码注册/登录 + HttpOnly 会话 Cookie)

安全要点：
- 仅当监听 Unix Socket（统一网关模式）或显式 PAPERCRANE_SIMULATE_GATEWAY=1（自动化测试）时才信任 X-Trim-* 头；
  本地 TCP 直连时伪造 X-Trim-Userid 不会生效，必须用本地会话 Cookie。
- 所有写操作（POST/DELETE）都要求自定义请求头 X-Papercrane-Request: 1（跨站表单无法携带，防 CSRF）。
- 每个账号拥有独立 SQLite 库与 secrets 文件；业务路由在 tenant.use(ctx) 内运行。
"""

import contextvars
import http.cookies
import json
import os
import posixpath
import re
import signal
import socket
import struct
import sys
import threading
import time
import traceback
import urllib.parse
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import ThreadingMixIn

try:
    from socketserver import UnixStreamServer
except ImportError:  # Windows 本地调试环境无 UnixStreamServer
    UnixStreamServer = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import ai, auth, backup, calendar as cal  # noqa: E402
from core import capsule, daily, db, holidays, lunar  # noqa: E402
from core import notifier, quickparse, schedule, secrets, templates, tenant, timezones  # noqa: E402



DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SECRETS_FILE = os.environ.get("SECRETS_FILE") or os.path.join(DATA_DIR, "secrets.json")
WWW_DIR = os.environ.get("WWW_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "www")
GATEWAY_PREFIX = os.environ.get("GATEWAY_PREFIX", "/app/papercrane").rstrip("/")
SOCKET_PATH = os.environ.get("SOCKET_PATH", "")
GATEWAY_MODE = False  # 仅 UnixHttpServer 真正绑定成功后置 True
PORT = int(os.environ.get("PORT", "8765"))

MAX_ATTEMPTS = 3
SEND_MIN_INTERVAL = 0.25          # 同一渠道同一轮相邻两次发送的最小间隔（秒）
RATE_LIMIT_BACKOFF = {"feishu": 30, "dingtalk": 660}  # 限流后延后秒数：飞书 30s、钉钉 660s
RATE_LIMIT_DEFAULT_BACKOFF = 60   # 其它渠道限流码未知时的兜底延后秒数
RATE_LIMIT_MAX_DEFERS = 5         # 同一条/组最多因限流延后 5 次，之后按普通失败处理
BACKFILL_MAX_DAYS = 30  # 停机/离线超过该天数的历史提醒不再补发
BACKFILL_GROUP_LIMIT = 50  # 单次扫描最多处理的 (事项, 渠道) 分组数
LIFECYCLE_MIN_OFFLINE_SECONDS = 60  # 短暂重启（不足 60 秒）不推送「已恢复运行」通知
LIFECYCLE_NOTICE_TIMEOUT = 5.0  # 启停通知最长等待秒数（超时放弃，不阻塞启停）
CSRF_HEADER = "X-Papercrane-Request"
MAX_BODY_NORMAL = 512 * 1024
MAX_BODY_BACKUP = 20 * 1024 * 1024


def _gateway_security_active():
    """生产看真实绑定；显式 SIMULATE 仅供既有 Windows/CDP 回归。"""
    return GATEWAY_MODE or os.environ.get("PAPERCRANE_SIMULATE_GATEWAY") == "1"


def _real_gateway_auth_only():
    return GATEWAY_MODE and os.environ.get("PAPERCRANE_SIMULATE_GATEWAY") != "1"


def gateway_peer_allowed(conn, platform=None, environ=None, self_uid=None, proc_resolver=None):
    """Linux Unix socket 对端白名单；无法取得 peercred 时为兼容明确放行。

    允许 root、应用自身、PAPERCRANE_GATEWAY_ALLOW_UIDS，或可信系统目录中的常见网关进程。
    该函数不抛未捕获异常，便于分别单测允许与拒绝分支。
    """
    platform = sys.platform if platform is None else platform
    if not str(platform).startswith("linux"):
        return True
    try:
        raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        pid, peer_uid, _gid = struct.unpack("3i", raw)
    except (AttributeError, OSError, struct.error):
        return True
    env = os.environ if environ is None else environ
    uid = os.getuid() if self_uid is None and hasattr(os, "getuid") else (-1 if self_uid is None else self_uid)
    allowed_uids = {0, uid}
    for part in str(env.get("PAPERCRANE_GATEWAY_ALLOW_UIDS") or "").split(","):
        try:
            allowed_uids.add(int(part.strip()))
        except (TypeError, ValueError):
            continue
    if peer_uid in allowed_uids:
        return True
    try:
        resolver = proc_resolver or (lambda p: os.path.realpath(f"/proc/{p}/exe"))
        exe = posixpath.realpath(str(resolver(pid) or ""))
        trusted_roots = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/var/apps")
        in_trusted_root = any(
            posixpath.commonpath((exe, root)) == root for root in trusted_roots
        )
        return in_trusted_root and posixpath.basename(exe) in {
            "nginx", "openresty", "trim", "fnos-gateway", "caddy", "haproxy", "envoy",
        }
    except (OSError, ValueError, TypeError):
        return False


# 程序运行日志（stdout/stderr 重定向到的 app.log）自动轮转，防止长期运行无限增长
APP_LOG_PATH = os.environ.get("PAPERCRANE_LOG_FILE", "")
APP_LOG_MAX_MB = 5
APP_LOG_MAX_BYTES = APP_LOG_MAX_MB * 1024 * 1024
APP_LOG_KEEP = 3  # app.log.1 ~ app.log.3


def rotate_app_log_if_needed():
    """app.log 超过阈值时在进程内安全轮转：重命名旧文件并把 fd 1/2 重新指向新的 app.log。"""
    path = APP_LOG_PATH
    if not path:
        return False
    try:
        if not os.path.isfile(path) or os.path.getsize(path) < APP_LOG_MAX_BYTES:
            return False
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:  # noqa: BLE001
            pass
        for i in range(APP_LOG_KEEP, 0, -1):
            dst = f"{path}.{i}"
            src = path if i == 1 else f"{path}.{i - 1}"
            if i == APP_LOG_KEEP and os.path.exists(dst):
                os.remove(dst)
            if os.path.exists(src):
                os.replace(src, dst)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        os.dup2(fd, 1)
        os.dup2(fd, 2)
        if fd > 2:
            os.close(fd)
        sys.stdout = os.fdopen(1, "w", encoding="utf-8", errors="replace", buffering=1, closefd=False)
        sys.stderr = os.fdopen(2, "w", encoding="utf-8", errors="replace", buffering=1, closefd=False)
        return True
    except OSError:
        return False

STATIC_FILES = {
    "": ("index.html", "text/html; charset=utf-8"),
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/calendar.js": ("calendar.js", "application/javascript; charset=utf-8"),
    "/skins.js": ("skins.js", "application/javascript; charset=utf-8"),
}

KIND_LABEL = {
    "todo": "日常待办",
    "subscription": "会员到期",
    "domain": "域名到期",
    "birthday": "生日提醒",
    "anniversary": "纪念日",
}
CHANNEL_TYPE_LABEL = {"feishu": "飞书", "dingtalk": "钉钉", "webhook": "Webhook", "email": "邮箱"}
TEMPLATE_VARIABLES = [
    {"key": k, "label": lb, "desc": d, "sample": s} for k, lb, d, s in templates.VARIABLES
]

PUBLIC_GET_PATHS = {"/api/health", "/api/auth/config", "/api/auth/me"}
PUBLIC_POST_PATHS = {"/api/auth/login", "/api/auth/register"}


def _channel_url_field(data, ctype):
    """飞书/钉钉表单字段为 webhook，通用 Webhook 表单字段为 url。"""
    key = "url" if ctype == "webhook" else "webhook"
    return str((data or {}).get(key) or "").strip()


def channel_view(ch):
    st = secrets.public_state(ch["id"], ch["type"])
    if ch["type"] == "email":
        cfg = secrets.smtp_get()
        smtp_missing = secrets.smtp_missing()
        st["smtp_from"] = str(cfg.get("from_addr") or "")
        st["smtp_missing"] = [secrets.SMTP_LABELS.get(k, k) for k in smtp_missing]
        if smtp_missing:
            st["configured"] = False
    return {**ch, "secret_state": st}


def kind_name(kind_id):
    k = db.get_kind(kind_id)
    return k["name"] if k else (KIND_LABEL.get(kind_id) or kind_id)


def _resync_after_default_channel_change(old_active_default):
    """全局默认渠道的生效值变化后，重建未指定渠道事项的待发实例。"""
    try:
        if db.default_channel_id() != old_active_default:
            db.clear_unassigned_pending()
            schedule.materialize(days=60)
    except Exception as exc:  # noqa: BLE001
        print("[channels] resync after default channel change failed:", exc, flush=True)


def validate_email_channel(data, ctype):
    """校验 email 渠道的收件人字段（留空表示编辑时保留原值，不在此处拦截）。"""
    if ctype != "email":
        return ""
    raw = str(data.get("to") or "").strip()
    if not raw:
        return ""
    parts = [x.strip() for x in re.split(r"[,;\s]+", raw) if x.strip()]
    if not parts:
        return "请填写收件人邮箱"
    bad = [p for p in parts if not notifier.valid_email(p)]
    if bad:
        return "收件人邮箱格式不正确：" + ", ".join(bad[:3])
    return ""


def validate_smtp(data):
    host = str(data.get("host") or "").strip()
    if host and (" " in host or "/" in host or len(host) > 120):
        return "SMTP 服务器地址不正确（只填主机名，例如 smtp.qq.com）"
    if data.get("port") not in (None, ""):
        try:
            port = int(data["port"])
        except (TypeError, ValueError):
            return "端口应为 1–65535 的整数"
        if not 1 <= port <= 65535:
            return "端口应为 1–65535 的整数"
    if data.get("security") not in (None, "") and data["security"] not in ("ssl", "starttls", "none"):
        return "加密方式只能是 SSL / STARTTLS / 不加密"
    from_addr = str(data.get("from_addr") or "").strip()
    if from_addr and not notifier.valid_email(from_addr):
        return "发件人地址格式不正确（例如 name@example.com）"
    return ""


def send_smtp_test(to_addr):
    """用唯一发件邮箱给指定邮箱发一封测试邮件。"""
    meta = notifier._blank_meta()
    smtp_cfg = secrets.smtp_get()
    missing = secrets.smtp_missing()
    if missing:
        labels = ", ".join(secrets.SMTP_LABELS.get(k, k) for k in missing)
        msg = f"发件邮箱（SMTP）配置不完整，缺少：{labels}"
        meta["response_info"] = msg
        meta["hint"] = "先在「推送设置 → 发件邮箱（SMTP）」补全并保存，再发送测试邮件"
        return False, msg, meta
    title = "小纸鹤 · 发件邮箱测试"
    body = "这是一封测试邮件，说明发件邮箱（SMTP）配置已连通。"
    mail = notifier.build_email(
        smtp_cfg.get("from_addr", ""), smtp_cfg.get("from_name") or "小纸鹤",
        [to_addr], title, body,
    )
    return notifier.send_smtp(smtp_cfg, [to_addr], mail)


def render_channel_test(ch_for_tpl, template_id_override=None):
    """用所选模板 + 示例事项渲染渠道测试消息（已保存渠道测试与表单草稿测试共用）。"""
    ch_render = dict(ch_for_tpl)
    if template_id_override is not None:
        ch_render["template_id"] = str(template_id_override or "")
    sample_item, due_d = templates._sample_item("todo", date.today())
    sample_item = dict(sample_item, title="测试提醒 · " + sample_item["title"])
    hh, mm = (int(x) for x in str(sample_item.get("time") or "09:00").split(":")[:2])
    due_dt = datetime(due_d.year, due_d.month, due_d.day, hh, mm, tzinfo=timezones.tz_for(""))
    notify_dt = due_dt - timedelta(minutes=int(sample_item.get("lead_minutes") or 0))
    return templates.render_for_channel(ch_render, sample_item, due_dt, notify_dt)


def send_item_test(item):
    """按到期投递口径渲染并立即真实发送一次事项测试消息，不写 occurrences、不耗 attempts。"""
    channels = db.list_channels()
    ch_ids = db.channel_ids_for(item, channels, db.default_channel_id(channels))
    by_id = {c["id"]: c for c in channels}
    targets = []
    seen = set()
    for cid in ch_ids:
        ch = by_id.get(cid)
        if ch and ch.get("enabled") and cid not in seen:
            seen.add(cid)
            targets.append(ch)
    if not targets:
        return {
            "ok": False,
            "detail": "没有可用的推送渠道：请先启用目标渠道、设置默认渠道，或调整该事项的推送渠道",
            "results": [],
        }

    tzinfo_ = timezones.tz_for(item.get("tz"))
    today = datetime.now().astimezone().date()
    try:
        nxt = cal.next_occurrence(item, today)
        d = nxt or date.fromisoformat(str(item.get("date") or ""))
    except Exception:  # noqa: BLE001
        d = today
    try:
        hh, mm = (int(x) for x in str(item.get("time") or "09:00").split(":")[:2])
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            hh, mm = 9, 0
    except (ValueError, TypeError):
        hh, mm = 9, 0
    try:
        due_dt = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tzinfo_)
    except (ValueError, TypeError):
        due_dt = datetime(today.year, today.month, today.day, 9, 0, tzinfo=tzinfo_)
    try:
        lead_minutes = int(item.get("lead_minutes") or 0)
    except (TypeError, ValueError):
        lead_minutes = 0
    notify_dt = due_dt - timedelta(minutes=lead_minutes)

    results = []
    for ch in targets:
        try:
            rendered = templates.render_for_channel(ch, item, due_dt, notify_dt)
            ok, detail, meta = notifier.send(
                ch, rendered["title"], rendered["body"], "",
                fmt=rendered["format"], accent=rendered["accent"],
            )
        except Exception as exc:  # noqa: BLE001
            ok, detail, meta = False, f"测试发送异常：{type(exc).__name__}: {exc}", {}
            rendered = {"title": str(item.get("title") or ""), "template_name": ""}
        meta = meta or {}
        db.add_log(event="test", status="ok" if ok else "fail",
                   **log_fields(ch, None, item, meta, detail, {
                       "test": True, "item_test": True,
                       "template": rendered.get("template_name", ""),
                       "message_title": str(rendered.get("title") or "")[:160],
                   }))
        if not ok and (meta.get("http_status") in (401, 403) or "token.invalid" in str(meta.get("error_code") or "")):
            notifier.invalidate_token(ch["id"], ch["type"])
        results.append({"channel_id": ch["id"], "channel_name": ch["name"],
                        "ok": bool(ok), "detail": str(detail or "")})

    all_ok = all(r["ok"] for r in results)
    if all_ok:
        names = "、".join(r["channel_name"] for r in results if r["channel_name"])
        detail = "测试消息已发送：" + (names or "目标渠道")
    else:
        detail = "；".join(r["detail"] or "发送失败" for r in results if not r["ok"])
    return {"ok": all_ok, "detail": detail, "results": results}


def log_fields(channel, occ=None, item=None, meta=None, detail="", extra=None):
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
    if occ:
        out["occurrence_id"] = occ["id"]
    if item:
        out["item_id"] = item["id"]
        out["item_title"] = item["title"]
    return out


def _occ_dt(value):
    """把 occurrences 里的 ISO 时间字符串解析为带时区 datetime（解析失败返回 None）。"""
    try:
        dt = datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


def build_backfill_digest(rendered, rows, tzinfo_, stale_count=0):
    """把同一事项同一渠道堆积的多条已到期提醒，渲染成一条「补发摘要」的 (title, body)。"""
    lines = []
    for r in rows:
        dt = _occ_dt(r.get("due_at"))
        label = dt.astimezone(tzinfo_).strftime("%Y-%m-%d %H:%M") if dt else str(r.get("due_at") or "")
        lines.append("- " + label)
    note = f"停机/离线期间错过 {len(rows)} 次提醒，已合并为这一条：\n" + "\n".join(lines)
    if stale_count:
        note += f"\n更早的 {stale_count} 条超过 {BACKFILL_MAX_DAYS} 天，不再补发。"
    title = "【补发摘要】" + str(rendered.get("title") or "")
    body = (str(rendered.get("body") or "").rstrip() + "\n\n———\n" + note).strip()
    return title, body


def _rate_limit_hit(meta):
    return str((meta or {}).get("error_code") or "") in notifier.RATE_LIMIT_CODES


def _rate_limit_backoff_seconds(ch):
    return int(RATE_LIMIT_BACKOFF.get(str((ch or {}).get("type") or ""), RATE_LIMIT_DEFAULT_BACKOFF))


def _rate_limit_retry_at(backoff):
    return (datetime.now().astimezone() + timedelta(seconds=backoff)).isoformat(timespec="seconds")


def _record_due_exception(ch, occ, item, phase, exc, rendered=None, digest_count=0):
    """单分组渲染/发送异常只消耗该实例的一次尝试，绝不上抛阻塞整批。"""
    detail = f"{phase}异常（{type(exc).__name__}: {exc}）"[:500]
    attempts = int(occ.get("attempts") or 0) + 1
    status = "failed" if attempts >= MAX_ATTEMPTS else "pending"
    db.mark_occurrence(occ["id"], status, attempts, detail, None)
    db.add_log(event="deliver", status="fail", **log_fields(
        ch, occ, item, {}, detail,
        {"attempt": attempts, "max_attempts": MAX_ATTEMPTS,
         "template": (rendered or {}).get("template_name", ""),
         "message_title": str((rendered or {}).get("title") or item.get("title") or "")[:160],
         "backfill_digest": bool(digest_count), "backfill_count": digest_count},
    ))
    return detail


def run_due():
    """在当前用户空间内展开未来实例并投递已到期的提醒。

    - 同一事项同一渠道堆积多条已到期实例：合并为一条「补发摘要」；
    - 停机（调度器未运行，由上次运行心跳判断）超过 BACKFILL_MAX_DAYS 天：
      本次停机期间到期的所有提醒一条都不补发（标 skipped），恢复后新到期的照常提醒；
    - 停机未超限时，仍兜底跳过单条 notify_at 已超过 BACKFILL_MAX_DAYS 天的积压。
    - 命中渠道限流时延后重试（不消耗 attempts），同一渠道本轮剩余分组顺延到下一轮。
    """
    channels = {c["id"]: c for c in db.list_channels()}
    sent = failed = skipped = digests = merged = 0
    now = datetime.now().astimezone()
    last_dt = _occ_dt(db.get_last_run() or "")
    offline = (now - last_dt) if last_dt else None
    long_offline = offline is not None and offline > timedelta(days=BACKFILL_MAX_DAYS)
    db.set_last_run(now.isoformat(timespec="seconds"))
    cutoff = now - timedelta(days=BACKFILL_MAX_DAYS)
    schedule.materialize(days=60)
    limited_channels = set()
    last_send_at = {}
    for grp in db.pending_due_groups(limit=BACKFILL_GROUP_LIMIT):
        channel_id = grp["channel_id"]
        if channel_id in limited_channels:
            continue
        rows = db.pending_due_for(grp["item_id"], channel_id)
        if not rows:
            continue
        ch = channels.get(channel_id)
        first = rows[0]
        item = db.get_item(first["item_id"]) or {
            "id": first["item_id"], "title": first["title"], "kind": first["kind"],
            "note": first.get("note", ""), "date": first.get("date", ""), "time": first.get("time", ""),
        }
        if long_offline:
            skip_detail = f"停机超过 {BACKFILL_MAX_DAYS} 天，漏发的提醒不再补发"
            for r in rows:
                db.mark_occurrence(r["id"], "skipped", r["attempts"], skip_detail, None)
            db.add_log(event="deliver", status="skip",
                       **log_fields(ch, None, item, None,
                                    f"停机超过 {BACKFILL_MAX_DAYS} 天（约 {offline.days} 天），跳过 {len(rows)} 条漏发提醒不再补发",
                                    {"backfill_stale": len(rows), "offline_days": offline.days}))
            skipped += len(rows)
            continue
        stale, fresh = [], []
        for r in rows:
            n_dt = _occ_dt(r.get("notify_at"))
            (stale if (n_dt is not None and n_dt < cutoff) else fresh).append(r)
        if stale:
            skip_detail = f"超过 {BACKFILL_MAX_DAYS} 天未送达，停机过久不再补发"
            for r in stale:
                db.mark_occurrence(r["id"], "skipped", r["attempts"], skip_detail, None)
            db.add_log(event="deliver", status="skip",
                       **log_fields(ch, None, item, None,
                                    f"漏发的 {len(stale)} 条历史提醒已超过 {BACKFILL_MAX_DAYS} 天，不再补发",
                                    {"backfill_stale": len(stale)}))
            skipped += len(stale)
        if not ch or not ch["enabled"]:
            detail = "渠道已删除或已停用，跳过本次投递"
            for occ in fresh:
                db.mark_occurrence(occ["id"], "skipped", occ["attempts"], detail, None)
                db.add_log(event="deliver", status="skip", occurrence_id=occ["id"],
                           item_id=item["id"], item_title=item["title"],
                           channel_id=occ["channel_id"], detail=detail)
                skipped += 1
            continue
        if not fresh:
            continue
        tzinfo_ = timezones.tz_for(item.get("tz"))
        if len(fresh) == 1:
            occ = fresh[0]
            try:
                due_dt = datetime.fromisoformat(occ["due_at"]).astimezone(tzinfo_)
                notify_dt = datetime.fromisoformat(occ["notify_at"]).astimezone(tzinfo_)
            except (ValueError, TypeError):
                due_dt = notify_dt = now
            try:
                rendered = templates.render_for_channel(ch, item, due_dt, notify_dt, now)
            except Exception as exc:  # noqa: BLE001
                _record_due_exception(ch, occ, item, "模板渲染", exc)
                failed += 1
                continue
            prev_send = last_send_at.get(channel_id)
            if prev_send is not None:
                wait = SEND_MIN_INTERVAL - (time.monotonic() - prev_send)
                if wait > 0:
                    time.sleep(wait)
            try:
                ok, detail, meta = notifier.send(
                    ch, rendered["title"], rendered["body"], occ["id"],
                    fmt=rendered["format"], accent=rendered["accent"],
                )
            except Exception as exc:  # noqa: BLE001
                _record_due_exception(ch, occ, item, "消息发送", exc, rendered)
                last_send_at[channel_id] = time.monotonic()
                failed += 1
                continue
            last_send_at[channel_id] = time.monotonic()
            meta = meta or {}
            if not ok and _rate_limit_hit(meta):
                backoff = _rate_limit_backoff_seconds(ch)
                defers = int(occ.get("rl_defers") or 0) + 1
                limited_channels.add(channel_id)
                if defers <= RATE_LIMIT_MAX_DEFERS:
                    retry_at = _rate_limit_retry_at(backoff)
                    db.defer_occurrence(occ["id"], retry_at, defers, detail)
                    db.add_log(event="deliver", status="fail",
                               **log_fields(ch, occ, item, meta, detail,
                                            {"rate_limited": True, "retry_after_seconds": backoff,
                                             "defer": defers, "max_defers": RATE_LIMIT_MAX_DEFERS,
                                             "defer_until": retry_at,
                                             "template": rendered.get("template_name", ""),
                                             "message_title": rendered["title"][:160]}))
                    failed += 1
                    continue
                attempts = occ["attempts"] + 1
                status = "failed" if attempts >= MAX_ATTEMPTS else "pending"
                db.mark_occurrence(occ["id"], status, attempts, detail, None)
                db.add_log(event="deliver", status="fail",
                           **log_fields(ch, occ, item, meta, detail,
                                        {"attempt": attempts, "max_attempts": MAX_ATTEMPTS,
                                         "rate_limited": True, "defer_exhausted": True,
                                         "template": rendered.get("template_name", ""),
                                         "message_title": rendered["title"][:160]}))
                if meta.get("http_status") in (401, 403) or "token.invalid" in meta.get("error_code", ""):
                    notifier.invalidate_token(ch["id"], ch["type"])
                failed += 1
                continue
            attempts = occ["attempts"] + 1
            status = "sent" if ok else ("failed" if attempts >= MAX_ATTEMPTS else "pending")
            db.mark_occurrence(occ["id"], status, attempts, "" if ok else detail,
                               db.now_iso() if ok else None)
            db.add_log(event="deliver", status="ok" if ok else "fail",
                       **log_fields(ch, occ, item, meta, detail,
                                    {"attempt": attempts, "max_attempts": MAX_ATTEMPTS,
                                     "template": rendered.get("template_name", ""),
                                     "message_title": rendered["title"][:160]}))
            if not ok and (meta.get("http_status") in (401, 403) or "token.invalid" in meta.get("error_code", "")):
                notifier.invalidate_token(ch["id"], ch["type"])
            if ok:
                sent += 1
            else:
                failed += 1
            continue
        # 多条堆积：合并为一条补发摘要；载体取最新一条，其余在发送成功后标记为已合并
        carrier, earlier = fresh[-1], fresh[:-1]
        try:
            due_dt = datetime.fromisoformat(carrier["due_at"]).astimezone(tzinfo_)
            notify_dt = datetime.fromisoformat(carrier["notify_at"]).astimezone(tzinfo_)
        except (ValueError, TypeError):
            due_dt = notify_dt = now
        try:
            rendered = templates.render_for_channel(ch, item, due_dt, notify_dt, now)
        except Exception as exc:  # noqa: BLE001
            _record_due_exception(ch, carrier, item, "补发摘要模板渲染", exc, digest_count=len(fresh))
            failed += 1
            continue
        title, body = build_backfill_digest(rendered, fresh, tzinfo_, len(stale))
        prev_send = last_send_at.get(channel_id)
        if prev_send is not None:
            wait = SEND_MIN_INTERVAL - (time.monotonic() - prev_send)
            if wait > 0:
                time.sleep(wait)
        try:
            ok, detail, meta = notifier.send(
                ch, title, body, carrier["id"],
                fmt=rendered["format"], accent=rendered["accent"],
            )
        except Exception as exc:  # noqa: BLE001
            _record_due_exception(ch, carrier, item, "补发摘要发送", exc, rendered, len(fresh))
            last_send_at[channel_id] = time.monotonic()
            failed += 1
            continue
        last_send_at[channel_id] = time.monotonic()
        meta = meta or {}
        if not ok and _rate_limit_hit(meta):
            backoff = _rate_limit_backoff_seconds(ch)
            defers = max(int(r.get("rl_defers") or 0) for r in fresh) + 1
            limited_channels.add(channel_id)
            if defers <= RATE_LIMIT_MAX_DEFERS:
                retry_at = _rate_limit_retry_at(backoff)
                db.defer_occurrences([r["id"] for r in fresh], retry_at, defers, detail)
                db.add_log(event="deliver", status="fail",
                           **log_fields(ch, carrier, item, meta, detail,
                                        {"rate_limited": True, "retry_after_seconds": backoff,
                                         "defer": defers, "max_defers": RATE_LIMIT_MAX_DEFERS,
                                         "defer_until": retry_at,
                                         "template": rendered.get("template_name", ""),
                                         "message_title": title[:160],
                                         "backfill_digest": True, "backfill_count": len(fresh),
                                         "backfill_merged": 0, "backfill_stale_skipped": len(stale)}))
                failed += 1
                continue
            attempts = carrier["attempts"] + 1
            status = "failed" if attempts >= MAX_ATTEMPTS else "pending"
            db.mark_occurrence(carrier["id"], status, attempts, detail, None)
            db.add_log(event="deliver", status="fail",
                       **log_fields(ch, carrier, item, meta, detail,
                                    {"attempt": attempts, "max_attempts": MAX_ATTEMPTS,
                                     "rate_limited": True, "defer_exhausted": True,
                                     "template": rendered.get("template_name", ""),
                                     "message_title": title[:160],
                                     "backfill_digest": True, "backfill_count": len(fresh),
                                     "backfill_merged": 0, "backfill_stale_skipped": len(stale)}))
            if meta.get("http_status") in (401, 403) or "token.invalid" in meta.get("error_code", ""):
                notifier.invalidate_token(ch["id"], ch["type"])
            failed += 1
            continue
        attempts = carrier["attempts"] + 1
        status = "sent" if ok else ("failed" if attempts >= MAX_ATTEMPTS else "pending")
        db.mark_occurrence(carrier["id"], status, attempts, "" if ok else detail,
                           db.now_iso() if ok else None)
        if ok:
            merge_note = f"已合并进补发摘要（随 {carrier['due_at']} 一并发送）"
            for r in earlier:
                db.mark_occurrence(r["id"], "skipped", r["attempts"], merge_note, None)
        db.add_log(event="deliver", status="ok" if ok else "fail",
                   **log_fields(ch, carrier, item, meta, detail,
                                {"attempt": attempts, "max_attempts": MAX_ATTEMPTS,
                                 "template": rendered.get("template_name", ""),
                                 "message_title": title[:160],
                                 "backfill_digest": True, "backfill_count": len(fresh),
                                 "backfill_merged": len(earlier) if ok else 0,
                                 "backfill_stale_skipped": len(stale)}))
        if not ok and (meta.get("http_status") in (401, 403) or "token.invalid" in meta.get("error_code", "")):
            notifier.invalidate_token(ch["id"], ch["type"])
        if ok:
            sent += 1
            digests += 1
            merged += len(fresh)
        else:
            failed += 1
    return {"sent": sent, "failed": failed, "skipped": skipped, "digests": digests, "merged": merged}


def _run_all_tenants(label):
    """后台调度器：遍历所有活跃用户空间分别投递，单用户异常不影响其他用户。"""
    fn = {"reminders": run_due, "capsules": capsule.deliver_due, "daily": daily.run_due}[label]
    for ctx in auth.iter_active_contexts():
        try:
            with tenant.use(ctx):
                db.ensure_tenant(ctx)
                fn()
        except Exception as exc:  # noqa: BLE001
            msg = f"调度器异常（{label}）: {type(exc).__name__}: {exc}"
            print(f"[scheduler:{ctx.get('key')}] " + msg, flush=True)
            try:
                with tenant.use(ctx):
                    db.add_log(event="scheduler", status="fail", detail=msg)
            except Exception:  # noqa: BLE001
                pass


def scheduler_loop(stop_event):
    while not stop_event.wait(30):
        rotate_app_log_if_needed()
        for label in ("reminders", "capsules", "daily"):
            _run_all_tenants(label)


def _fmt_span(seconds):
    """把秒数格式化为「X 天 Y 小时 / X 小时 Y 分钟 / X 分钟 / X 秒」中文文案。"""
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days:
        return f"{days} 天 {hours} 小时" if hours else f"{days} 天"
    if hours:
        return f"{hours} 小时 {mins} 分钟" if mins else f"{hours} 小时"
    if mins:
        return f"{mins} 分钟"
    return f"{seconds} 秒"


def _lifecycle_channel(channels=None):
    """系统启停/恢复通知使用的渠道：全局默认渠道优先，未设置时取最早启用的渠道。"""
    channels = channels if channels is not None else db.list_channels()
    enabled = [c for c in channels if c.get("enabled")]
    if not enabled:
        return None
    pref = db.default_channel_id(channels)
    if pref:
        hit = next((c for c in enabled if c["id"] == pref), None)
        if hit:
            return hit
    return enabled[0]


def _send_lifecycle_notice(title, body, dedupe_key, log_detail):
    """发送一条系统启停/恢复通知并写日志；无可用渠道返回 None。"""
    ch = _lifecycle_channel()
    if not ch:
        return None
    ok, detail, meta = notifier.send(ch, title, body, dedupe_key=dedupe_key, fmt="text")
    db.add_log(
        event="scheduler", status="ok" if ok else "fail",
        **log_fields(ch, None, None, meta,
                     f"{log_detail}：{'已送达' if ok else '发送失败（' + str(detail)[:160] + '）'}",
                     {"lifecycle": True, "message_title": str(title)[:120]}),
    )
    return bool(ok)


def _bounded_call(fn, timeout=LIFECYCLE_NOTICE_TIMEOUT):
    """在守护线程执行可能有网络等待的调用，最多等待 timeout 秒（复制当前租户上下文）。"""
    ctx_copy = contextvars.copy_context()
    t = threading.Thread(target=ctx_copy.run, args=(fn,), daemon=True)
    t.start()
    t.join(timeout)
    return not t.is_alive()


def notify_startup():
    """启动时（当前用户空间）检测上次停机：非正常中断或停用超过 60 秒则推送恢复通知。

    不修改 last_run_at 心跳（让首轮 run_due 仍能按原心跳判断停机时长与 30 天补发上限）。
    返回诊断 dict，供测试与排错使用。
    """
    now = datetime.now().astimezone()
    meta = db.get_lifecycle_state()
    last_s = meta["last_run_at"]
    out = {"notified": False, "reason": "", "offline_seconds": 0, "abnormal": False, "sent": None}
    if not last_s:
        out["reason"] = "first_run"
        return out
    last_dt = _occ_dt(last_s)
    if not last_dt:
        out["reason"] = "bad_heartbeat"
        return out
    offline = max(0, int((now - last_dt).total_seconds()))
    out["offline_seconds"] = offline
    out["abnormal"] = meta["clean_stop"] != 1
    if offline < LIFECYCLE_MIN_OFFLINE_SECONDS:
        out["reason"] = "short_restart"
        return out
    prefs = db.get_prefs()
    if not prefs.get("lifecycle_notify", True):
        out["reason"] = "disabled"
        return out
    span = _fmt_span(offline)
    long_offline = offline > BACKFILL_MAX_DAYS * 86400
    if meta["clean_stop"] == 1:
        title = "小纸鹤已重新启用"
        lead = f"小纸鹤在停用约 {span} 后已重新启动运行。"
        reason = "reactivated"
    else:
        title = "小纸鹤已恢复运行（上次异常中断）"
        lead = f"小纸鹤检测到上次未正常退出（可能被强制停止、崩溃或断电），停机约 {span} 后已恢复运行。"
        reason = "abnormal_recovered"
    if long_offline:
        tail = f"本次停机超过 {BACKFILL_MAX_DAYS} 天，停机期间到期的提醒不再补发；恢复后新到期的提醒会正常推送。"
    else:
        tail = "停机期间到期的提醒会合并为一条「补发摘要」补发，不会逐条发送；恢复后新到期的提醒照常推送。"
    body = lead + "\n" + tail
    result = {"ok": None}

    def _work():
        result["ok"] = _send_lifecycle_notice(title, body, f"lifecycle:start:{last_s}", "启停提醒：启动恢复")

    finished = _bounded_call(_work)
    out["notified"] = True
    out["reason"] = reason
    out["sent"] = result.get("ok") if finished else False
    if not finished:
        print("[lifecycle] startup notice timed out waiting for channel", flush=True)
    return out


def notify_graceful_stop():
    """进程正常停止前：向每个活跃用户空间推送一条「已停止运行」通知并标记正常停止。

    仅在已有运行心跳（曾正常运行过）且开启启停提醒时发送；发送限时且失败不影响退出。
    """
    now_s = datetime.now().astimezone().isoformat(timespec="seconds")
    for ctx in auth.iter_active_contexts():
        try:
            with tenant.use(ctx):
                db.ensure_tenant(ctx)
                meta = db.get_lifecycle_state()
                prefs = db.get_prefs()
                if meta["last_run_at"] and prefs.get("lifecycle_notify", True):
                    def _work():
                        try:
                            _send_lifecycle_notice(
                                "小纸鹤已停止运行",
                                "小纸鹤已正常停止运行（可能是你停用了应用，或 NAS 关机/重启/升级）。\n"
                                "停用期间事项提醒、每日推送与未来寄语都不会送达；重新启用后，停机期间到期的提醒会合并为一条「补发摘要」补发"
                                f"（停机超过 {BACKFILL_MAX_DAYS} 天则不再补发）。",
                                f"lifecycle:stop:{now_s}",
                                "启停提醒：停用通知",
                            )
                        except Exception as exc:  # noqa: BLE001
                            print(f"[lifecycle] send stop notice failed ({ctx.get('key')}):", exc, flush=True)

                    finished = _bounded_call(_work)
                    if not finished:
                        print(f"[lifecycle] stop notice timed out ({ctx.get('key')})", flush=True)
                db.set_lifecycle_state(last_run_at=now_s, clean_stop=1)
        except Exception as exc:  # noqa: BLE001
            print(f"[lifecycle] graceful stop failed ({ctx.get('key')}):", exc, flush=True)


def build_calendar_view(start_s, end_s, today=None):
    """按日期范围展开事项并合并农历/节气/法定假日/国家纪念日等详细信息，供日历各视图共用。"""
    today = today or date.today()
    start = date.fromisoformat(start_s)
    end = date.fromisoformat(end_s)
    if (end - start).days > 400:
        raise ValueError("查询范围不能超过 400 天")

    by_date = {}
    for item in db.list_items():
        if not item["enabled"] or item.get("completed"):
            continue
        cd = cal.countdown(item, today)
        for d in cal.iter_occurrences(item, start, end, limit=1500):
            ev = {
                "id": f"{item['id']}:{d.isoformat()}",
                "item_id": item["id"], "date": d.isoformat(),
                "time": item["time"], "all_day": int(item.get("all_day") or 0),
                "title": item["title"], "kind": item["kind"],
                "repeat": item["repeat"], "calendar": item.get("calendar", "solar"),
                "channel_id": item.get("channel_id", ""), "note": item.get("note", ""),
                "lead_minutes": item.get("lead_minutes", 0),
                "priority": int(item.get("priority") or 0),
                "tz": item.get("tz", ""),
                "elapsed": cal.elapsed_anniversary(item, today),
                "countdown": cd,
            }
            by_date.setdefault(d.isoformat(), []).append(ev)

    days = []
    cur = start
    while cur <= end:
        info = lunar.day_info(cur)
        key = cur.isoformat()
        row = {
            "date": key,
            "weekday": cur.isoweekday(),  # ISO 1=周一..7=周日
            "is_weekend": cur.weekday() >= 5,
            "is_today": cur == today,
            "lunar": info["lunar"],
            "festival": info["festival"],
            "solar_term": info["solar_term"],
            "important": info["important"],
            "events": sorted(by_date.get(key, []), key=lambda e: (-e["all_day"], e["time"], e["title"])),
        }
        for k in holidays.CALENDAR_EXTRA_KEYS:
            row[k] = info.get(k)
        days.append(row)
        cur += timedelta(days=1)
    flat = [ev for day in days for ev in day["events"]]
    return {
        "start": start_s, "end": end_s, "today": today.isoformat(),
        "notice_years": list(holidays.NOTICE_YEARS),
        "days": days, "events": flat,
    }


def preview_item_occurrences(draft):
    """按草稿规则计算未来 3 次实际推送时刻（只读，不落库、不写日志）。"""
    empty = {"ok": True, "occurrences": [], "note": "按当前规则没有未来提醒"}
    if not isinstance(draft, dict):
        return empty
    repeat = str(draft.get("repeat") or "once").strip()
    if repeat not in ("once", "daily", "weekly", "monthly", "yearly"):
        return empty
    calendar_type = "lunar" if str(draft.get("calendar") or "solar") == "lunar" else "solar"
    if calendar_type == "lunar":
        repeat = "yearly"
    raw_date = draft.get("date")
    if raw_date is None or not str(raw_date).strip():
        return empty
    try:
        base_date = date.fromisoformat(str(raw_date).strip()[:10])
    except (ValueError, TypeError):
        return empty
    hh, mm = 9, 0
    try:
        parts = str(draft.get("time") or "09:00").split(":")
        h_tmp, m_tmp = int(parts[0]), int(parts[1])
        if 0 <= h_tmp <= 23 and 0 <= m_tmp <= 59:
            hh, mm = h_tmp, m_tmp
    except (ValueError, TypeError, IndexError):
        pass
    try:
        lead_minutes = int(draft.get("lead_minutes") or 0)
    except (ValueError, TypeError):
        lead_minutes = 0
    lead_minutes = max(0, min(60 * 24 * 365, lead_minutes))
    all_day = 1 if str(draft.get("all_day", 0)).lower() in ("1", "true", "on", "yes") else 0

    item = {
        "date": base_date.isoformat(),
        "time": f"{hh:02d}:{mm:02d}",
        "repeat": repeat,
        "calendar": calendar_type,
        "interval": draft.get("interval", 1),
        "weekdays": draft.get("weekdays") or "",
        "month_weekday": draft.get("month_weekday") or "",
        "monthly_day_mode": draft.get("monthly_day_mode") or "last_day",
        "end_date": draft.get("end_date") or "",
        "end_count": draft.get("end_count") or 0,
    }
    tzinfo_ = timezones.tz_for(draft.get("tz"))
    now = datetime.now(tzinfo_)
    today = now.date()
    horizon = today + timedelta(days=366 * 6)
    try:
        dates = cal.iter_occurrences(item, today, horizon, limit=cal.MAX_OCCURRENCES)
    except Exception:  # noqa: BLE001
        return empty
    lead_delta = timedelta(minutes=lead_minutes)
    occs = []
    for d in dates:
        try:
            due_dt = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tzinfo_)
            notify_dt = due_dt - lead_delta
        except (ValueError, OverflowError):
            continue
        if notify_dt < now:
            continue
        occs.append({
            "date": d.isoformat(),
            "weekday": templates.WEEKDAYS[d.weekday()],
            "due": due_dt.isoformat(timespec="minutes"),
            "notify": notify_dt.isoformat(timespec="minutes"),
            "notify_date": notify_dt.date().isoformat(),
            "notify_time": notify_dt.strftime("%H:%M"),
            "all_day": all_day,
            "lead_minutes": lead_minutes,
        })
        if len(occs) >= 3:
            break
    birthday_tip = None
    if draft.get("kind") == "birthday":
        birthday_item = {
            "date": base_date.isoformat(),
            "time": f"{hh:02d}:{mm:02d}",
            "repeat": "yearly",
            "calendar": calendar_type,
            "interval": 1,
        }
        try:
            next_birthday = cal.next_occurrence(birthday_item, today)
        except Exception:  # noqa: BLE001
            next_birthday = None
        if next_birthday is not None:
            birthday_tip = {
                "date": next_birthday.isoformat(),
                "weekday": templates.WEEKDAYS[next_birthday.weekday()],
                "days": (next_birthday - today).days,
            }
    return {
        "ok": True,
        "occurrences": occs,
        "note": "" if occs else "按当前规则没有未来提醒",
        "birthday_tip": birthday_tip,
    }


def _quickparse_fallback(text, warnings):
    fallback_fields = {
        "title": str(text or "")[:120].strip(), "kind": "todo", "calendar": "solar",
        "date": date.today().isoformat(), "time": "09:00", "all_day": 0, "repeat": "once",
        "interval": 1, "weekdays": "", "month_weekday": "", "monthly_day_mode": "last_day",
        "lead_minutes": 0, "enabled": 1, "tz": "", "note": "",
    }
    return {
        "fields": fallback_fields,
        "summary": f"仅一次 {fallback_fields['date']} · 09:00",
        "warnings": list(warnings or ["解析未完成，请手动确认表单字段"]),
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        print("[http] " + (fmt % args), flush=True)

    # ---------- 基础收发 ----------

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        self._resp_started = True
        self.close_connection = True
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # Unix Socket 网关反代下统一随响应关闭连接，避免长连接复用/管道错位导致网关偶发 501/断流
        self.send_header("Connection", "close")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        for k, v in (extra or {}).items():
            if k.lower() == "connection":
                continue
            self.send_header(k, v)
        self.end_headers()
        if not getattr(self, "_head_only", False):
            self.wfile.write(body)

    def _json_body(self, limit=MAX_BODY_NORMAL):
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self.close_connection = True
            return None
        if length < 0:
            self.close_connection = True
            return None
        if length > limit:
            # 必须排干未读请求体再关连接，否则 Windows TCP 会因未读缓冲触发 RST，客户端收不到 400
            self.close_connection = True
            remaining = min(length, MAX_BODY_BACKUP + 1024 * 1024)
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            return None
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else None
        except (ValueError, UnicodeDecodeError):
            return None

    def _path(self):
        path = urllib.parse.urlparse(self.path).path
        if GATEWAY_PREFIX and path.startswith(GATEWAY_PREFIX):
            path = path[len(GATEWAY_PREFIX):] or "/"
        return path

    def _query(self):
        return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}

    # ---------- 认证与上下文 ----------

    def _trim_trusted(self):
        return _gateway_security_active()

    def _cookie_token(self):
        raw = self.headers.get("Cookie") or ""
        try:
            c = http.cookies.SimpleCookie()
            c.load(raw)
            morsel = c.get(auth.SESSION_COOKIE)
            return morsel.value if morsel else ""
        except http.cookies.CookieError:
            return ""

    def _cookie_header(self, token=None, clear=False):
        path = (GATEWAY_PREFIX + "/") if _gateway_security_active() else "/"
        parts = [f"{auth.SESSION_COOKIE}={token or ''}", f"Path={path}", "HttpOnly", "SameSite=Lax"]
        if clear:
            parts.append("Max-Age=0")
        else:
            parts.append(f"Max-Age={auth.SESSION_TTL}")
        if str(self.headers.get("X-Forwarded-Proto") or "").lower() == "https":
            parts.append("Secure")
        return "; ".join(parts)

    def _client_ip(self):
        if isinstance(self.client_address, tuple) and self.client_address:
            return str(self.client_address[0])
        return "local"

    def _reset_auth_state(self):
        self._resp_started = False
        self._auth_row = None
        self._auth_user = None
        self._via_gateway = False
        self._tenant_ctx = None
        self._session_token = ""
        self._auth_resolved = False

    def _resolve_user(self):
        """解析当前请求的可信身份并绑定 self._tenant_ctx；返回 (ok, status, error_msg)。"""
        self._auth_resolved = True
        # 1. 飞牛统一网关注入的可信头（仅在 SOCKET 网关模式或显式模拟开关下信任）
        trim_uid = str(self.headers.get("X-Trim-Userid") or "").strip()
        if trim_uid and self._trim_trusted():
            try:
                is_admin = str(self.headers.get("X-Trim-Isadmin") or "").strip().lower() in ("true", "1", "yes")
                row, ctx = auth.gateway_login(trim_uid, self.headers.get("X-Trim-Username") or "", is_admin)
            except PermissionError as exc:
                return False, 403, str(exc)
            except ValueError as exc:
                return False, 400, str(exc)
            self._auth_row = row
            self._auth_user = auth.public_user(row)
            self._via_gateway = True
            self._tenant_ctx = ctx
            return True, 200, ""

        # 2. 本地会话 Cookie
        token = self._cookie_token()
        if token:
            row = auth.session_user(token)
            if row:
                self._auth_row = row
                self._auth_user = auth.public_user(row)
                self._session_token = token
                self._via_gateway = False
                self._tenant_ctx = auth.tenant_ctx_for_user(row)
                return True, 200, ""

        if GATEWAY_MODE:
            return False, 403, "需要通过飞牛统一网关访问（请先登录飞牛账号）"
        return False, 401, "请先登录小纸鹤账号"

    def _require_auth(self, admin_only=False):
        if not getattr(self, "_auth_resolved", False):
            ok, status, msg = self._resolve_user()
            if not ok:
                self._send(status, {"error": msg, "code": "auth_required" if status == 401 else "forbidden"})
                return False
        if admin_only and not (self._auth_user and self._auth_user.get("is_admin")):
            self._send(403, {"error": "此操作需要管理员权限"})
            return False
        return True

    def _authorized(self, admin_only=False):
        """内部路由/调试面板权限检查；兼容直接传入 headers 的单元测试 fake self。"""
        user = getattr(self, "_auth_user", None)
        if user is not None:
            if admin_only and not user.get("is_admin"):
                self._send(403, {"error": "此操作需要管理员权限"})
                return False
            return True
        if _gateway_security_active():
            uid = self.headers.get("X-Trim-Userid")
            if not uid:
                self._send(403, {"error": "需要通过飞牛统一网关访问"})
                return False
            is_admin = str(self.headers.get("X-Trim-Isadmin") or "").strip().lower() in ("true", "1", "yes")
            if admin_only and not is_admin:
                self._send(403, {"error": "此操作需要管理员权限"})
                return False
            return True
        self._send(401, {"error": "请先登录小纸鹤账号", "code": "auth_required"})
        return False

    def _csrf_ok(self, path):
        if not path.startswith("/api/"):
            return True
        if self.headers.get(CSRF_HEADER) != "1":
            self._send(403, {"error": "请求校验失败（缺少 X-Papercrane-Request 头），请刷新页面重试", "code": "csrf"})
            return False
        # 飞牛统一网关 / 反向代理常会把 Host 改写为内部地址（如 127.0.0.1），因此不能用 Origin.netloc == Host 判断跨站。
        # ① Sec-Fetch-Site 由浏览器底层生成、页面脚本无法伪造：明确为 cross-site 一律拒绝。
        sfs = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sfs == "cross-site":
            self._send(403, {"error": "跨站请求已被拒绝", "code": "bad_origin"})
            return False
        # ② 网关已鉴权（网关模式由网关注入身份）时，自定义头 X-Papercrane-Request 已足以防 CSRF，直接放行。
        if self._trim_trusted():
            return True
        # ③ 本地直连兜底：无 Sec-Fetch-Site 的旧客户端若带 Origin，允许 Host 或 X-Forwarded-Host 匹配（兼容端口映射）。
        origin = self.headers.get("Origin")
        if origin and sfs not in ("same-origin", "same-site", "none"):
            try:
                onet = urllib.parse.urlparse(origin).netloc.lower()
                candidates = [h.strip().lower() for h in (self.headers.get("X-Forwarded-Host") or "").split(",") if h.strip()]
                if self.headers.get("Host"):
                    candidates.append(self.headers["Host"].strip().lower())
                if onet and onet not in candidates:
                    # 再按主机名比对（忽略反代端口转换差异）；非同源主机名才拒绝
                    ohost = urllib.parse.urlparse(origin).hostname or ""
                    if not any((urllib.parse.urlparse("//" + c).hostname or "") == ohost for c in candidates):
                        self._send(403, {"error": "跨站请求已被拒绝", "code": "bad_origin"})
                        return False
            except ValueError:
                self._send(403, {"error": "非法 Origin", "code": "bad_origin"})
                return False
        return True

    def _serve_static(self, path):
        static_key = path if path in STATIC_FILES else (
            "/" + path.rsplit("/", 1)[-1]
            if path.rsplit("/", 1)[-1] in ("style.css", "app.js", "calendar.js", "skins.js", "index.html")
            else None
        )
        if static_key:
            name, ctype = STATIC_FILES[static_key]
            fpath = os.path.join(WWW_DIR, name)
            if os.path.isfile(fpath):
                with open(fpath, "rb") as f:
                    body = f.read()
                if name == "index.html":
                    base = (GATEWAY_PREFIX + "/") if SOCKET_PATH else "/"
                    body = body.replace(b"</head>", f'<base href="{base}" />\n</head>'.encode("utf-8"), 1)
                self._send(200, body, ctype, {"Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'"})
                return True
            self._send(404, {"error": "页面文件缺失"})
            return True
        return False

    # ---------- HTTP 入口包装（每个请求独立建立/清理租户上下文） ----------

    def do_GET(self):
        self._reset_auth_state()
        try:
            path = self._path()
            if path == "/api/health":
                self._send(200, {"ok": True, "version": ai.APP_VERSION})
                return
            if path == "/api/auth/config":
                self._send(200, auth.config_public(self._trim_trusted()))
                return
            if path == "/api/auth/me":
                ok, _, _ = self._resolve_user()
                self._send(200, {
                    "ok": True,
                    "authenticated": bool(ok and self._auth_user),
                    "user": self._auth_user if ok else None,
                    "mode": ("trim_sso" if self._via_gateway else "local") if (ok and self._auth_user) else "anonymous",
                    "gateway": self._trim_trusted(),
                    "allow_registration": auth.allow_registration(),
                    "csrf_header": CSRF_HEADER,
                })
                return
            # 静态页面资源可公开读取（不含任何用户数据）；登录页依赖它们渲染
            if self._serve_static(path):
                return
            if not self._require_auth():
                return
            with tenant.use(self._tenant_ctx):
                self._do_GET()
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            if not getattr(self, "_resp_started", False):
                try:
                    self._send(500, {"error": f"服务器处理异常：{type(exc).__name__}"})
                except Exception:
                    pass
        finally:
            tenant.clear()
            self._reset_auth_state()

    def do_HEAD(self):
        self._head_only = True
        try:
            self.do_GET()
        finally:
            self._head_only = False

    def do_OPTIONS(self):
        # 网关探测或浏览器预检请求不再落入 BaseHTTPRequestHandler 默认 501；
        # 不返回 Access-Control-Allow-Origin，跨源预检不会因此放行。
        self._send(204, b"", "application/json; charset=utf-8",
                   {"Allow": "GET, POST, DELETE, OPTIONS, HEAD"})

    def do_PUT(self):
        self._send(405, {"error": "不支持的请求方法"}, extra={"Allow": "GET, POST, DELETE"})

    do_PATCH = do_PUT

    def do_POST(self):
        self._reset_auth_state()
        try:
            path = self._path()
            if not self._csrf_ok(path):
                return
            limit = MAX_BODY_BACKUP if path.startswith("/api/backup/") else MAX_BODY_NORMAL
            data = self._json_body(limit=limit)
            if data is None:
                self._send(400, {"error": "请求体不是合法 JSON 或超出大小限制"})
                return

            if path in PUBLIC_POST_PATHS:
                self._handle_public_auth_post(path, data)
                return

            if not self._require_auth():
                return
            with tenant.use(self._tenant_ctx):
                # 登录/会话类接口
                if path == "/api/auth/logout":
                    auth.delete_session(self._session_token)
                    self._send(200, {"ok": True, "gateway": self._via_gateway},
                               extra={"Set-Cookie": self._cookie_header(clear=True)})
                    return
                if path == "/api/auth/password":
                    try:
                        auth.change_password(self._auth_user, data.get("old_password"), data.get("new_password"),
                                             keep_token=self._session_token or None)
                    except ValueError as exc:
                        self._send(400, {"error": str(exc)})
                        return
                    self._send(200, {"ok": True})
                    return
                self._do_POST(path, data)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            if not getattr(self, "_resp_started", False):
                try:
                    self._send(500, {"error": f"服务器处理异常：{type(exc).__name__}"})
                except Exception:
                    pass
        finally:
            tenant.clear()
            self._reset_auth_state()

    def do_DELETE(self):
        self._reset_auth_state()
        try:
            path = self._path()
            if not self._csrf_ok(path):
                return
            if not self._require_auth():
                return
            with tenant.use(self._tenant_ctx):
                self._do_DELETE(path)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            if not getattr(self, "_resp_started", False):
                try:
                    self._send(500, {"error": f"服务器处理异常：{type(exc).__name__}"})
                except Exception:
                    pass
        finally:
            tenant.clear()
            self._reset_auth_state()

    # ---------- 公开认证接口 ----------

    def _handle_public_auth_post(self, path, data):
        # 网关模式下已有可信身份时，登录/注册接口直接返回当前身份（避免误导用户换号）
        if self.headers.get("X-Trim-Userid") and self._trim_trusted():
            ok, status, msg = self._resolve_user()
            if not ok:
                self._send(status, {"error": msg})
                return
            self._send(200, {"ok": True, "authenticated": True, "mode": "trim_sso", "user": self._auth_user})
            return

        if _real_gateway_auth_only():
            self._send(403, {"error": "请通过飞牛统一网关访问"})
            return

        if path == "/api/auth/register":
            try:
                row, token, ctx = auth.register_local(
                    data.get("username"), data.get("password"), data.get("display_name") or "",
                )
            except (ValueError, PermissionError) as exc:
                code = 403 if isinstance(exc, PermissionError) else 400
                self._send(code, {"error": str(exc)})
                return
            db.ensure_tenant(ctx)
            self._send(200, {"ok": True, "authenticated": True, "mode": "local", "user": auth.public_user(row)},
                       extra={"Set-Cookie": self._cookie_header(token)})
            return

        # /api/auth/login
        try:
            row, token, ctx = auth.login_local(data.get("username"), data.get("password"), self._client_ip())
        except PermissionError as exc:
            self._send(429, {"error": str(exc)})
            return
        except ValueError as exc:
            self._send(401, {"error": str(exc)})
            return
        db.ensure_tenant(ctx)
        self._send(200, {"ok": True, "authenticated": True, "mode": "local", "user": auth.public_user(row)},
                   extra={"Set-Cookie": self._cookie_header(token)})

    # ---------- AI 草稿协议（租户上下文内执行） ----------

    def _handle_ai_post(self, path, data):
        """AI 操作接口（草稿协议 / 规则层时间换算），错误统一 {"ok": false, "error", "code"}。"""
        try:
            if path == "/api/ai/resolve-time":
                self._send(200, ai.resolve_time_api(data))
                return
            if path == "/api/ai/drafts":
                self._send(200, ai.create_drafts(data))
                return
            if path == "/api/ai/drafts/confirm":
                self._send(200, ai.confirm_batch(data))
                return
            if path.startswith("/api/ai/drafts/") and path.endswith("/confirm"):
                parts = path.split("/")
                if len(parts) != 6:
                    self._send(404, {"ok": False, "error": "not found", "code": "not_found"})
                    return
                self._send(200, ai.confirm_draft(parts[4], data))
                return
        except ai.AIError as exc:
            self._send(exc.status, exc.payload())
            return
        self._send(404, {"ok": False, "error": "not found", "code": "not_found"})

    # ---------- 业务 GET（已确保登录 + 已进入当前用户空间上下文） ----------

    def _do_GET(self):
        path = self._path()
        if path == "/api/ai/manifest":
            self._send(200, ai.manifest(GATEWAY_PREFIX if SOCKET_PATH else "/"))
            return
        if path == "/api/ai/openapi.json":
            self._send(200, ai.openapi(GATEWAY_PREFIX if SOCKET_PATH else "/"))
            return
        if path in ("/api/ai/drafts", "/api/ai/drafts/"):
            q = self._query()
            self._send(200, ai.list_drafts(q.get("status", "")))
            return
        if path.startswith("/api/ai/drafts/"):
            parts = path.split("/")
            did = parts[4] if len(parts) == 5 else ""
            try:
                self._send(200, ai.get_draft(did))
            except ai.AIError as exc:
                self._send(exc.status, exc.payload())
            return
        if path == "/api/state":
            today = date.today()
            items = [{**it, "countdown": cal.countdown(it, today),
                      "elapsed": cal.elapsed_anniversary(it, today)} for it in db.list_items()]
            self._send(200, {
                "now": db.now_iso(),
                "today": today.isoformat(),
                "user": self._auth_user,
                "prefs": db.get_prefs(),
                "items": items,
                "kinds": db.list_kinds(),
                "counters": db.list_counter_views(today),
                "timezones": timezones.list_zones(),
                "server_timezone": timezones.server_info(),
                "item_priorities": [{"value": k, "label": v} for k, v in db.ITEM_PRIORITIES.items()],
                "channels": [channel_view(c) for c in db.list_channels()],
                "templates": [templates.template_view(t) for t in db.list_templates()],
                "template_variables": TEMPLATE_VARIABLES,
                "capsules": capsule.list_views(),
                "daily": daily.public_state(),
                "smtp": secrets.smtp_public(),
                "upcoming": db.upcoming(),
                "logs": db.query_logs(limit=100),
                "log_stats": db.log_stats(),
                "channel_types": CHANNEL_TYPE_LABEL,
                "notice_years": list(holidays.NOTICE_YEARS),
            })
            return
        if path == "/api/prefs":
            self._send(200, {"ok": True, "prefs": db.get_prefs()})
            return
        if path == "/api/auth/users":
            if not self._require_auth(admin_only=True):
                return
            self._send(200, {"ok": True, "users": auth.list_users()})
            return
        if path == "/api/backup/snapshots":
            snap_dir = os.path.join(DATA_DIR, "backups")
            self._send(200, {"ok": True, "snapshots": backup.list_snapshots(snap_dir, self._auth_user["id"]),
                             "max_keep": backup.MAX_SNAPSHOT_FILES_KEPT})
            return
        if path == "/api/backup/snapshot-file":
            name = str(self._query().get("name") or "")
            snap_dir = os.path.join(DATA_DIR, "backups")
            try:
                bundle = backup.load_snapshot(snap_dir, self._auth_user["id"], name)
            except PermissionError as exc:
                self._send(403, {"ok": False, "error": str(exc)})
                return
            except ValueError as exc:
                self._send(400, {"ok": False, "error": str(exc)})
                return
            safe_fname = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
            self._send(200, bundle, "application/json; charset=utf-8",
                       extra={"Content-Disposition": f'attachment; filename="{safe_fname}"'})
            return
        if path == "/api/logs/export":
            # 诊断日志归属「日志」模块单独导出，不再混入备份包
            retention = db.log_retention_info()
            retention.update({"app_log_max_mb": APP_LOG_MAX_MB, "app_log_keep": APP_LOG_KEEP})
            payload = {
                "format": "papercrane-diagnostics",
                "exported_at": db.now_iso(),
                "app_version": ai.APP_VERSION,
                "source_user": self._auth_user.get("username", ""),
                "retention": retention,
                "stats": db.log_stats(),
                "logs": db.query_logs(limit=db.LOG_MAX_ROWS),
            }
            fname = f"papercrane-logs-{time.strftime('%Y%m%d-%H%M')}-{self._auth_user['username']}.json"
            safe_fname = re.sub(r"[^A-Za-z0-9_.-]", "_", fname)
            self._send(200, payload, extra={"Content-Disposition": f'attachment; filename="{safe_fname}"'})
            return
        if path == "/api/daily":
            self._send(200, {"ok": True, "daily": daily.public_state()})
            return
        if path == "/api/calendar":
            q = self._query()
            today = date.today()
            start_s = q.get("start") or today.replace(day=1).isoformat()
            end_s = q.get("end") or (today + timedelta(days=60)).isoformat()
            try:
                payload = build_calendar_view(start_s, end_s, today)
            except ValueError as exc:
                self._send(400, {"error": str(exc)})
                return
            self._send(200, payload)
            return
        if path == "/api/logs":
            q = self._query()
            try:
                raw_limit = q.get("limit")
                limit = int(raw_limit) if raw_limit not in (None, "") else 100
            except (TypeError, ValueError):
                self._send(400, {"error": "limit 参数无效"})
                return
            limit = max(1, min(limit, db.LOG_MAX_ROWS))
            retention = db.log_retention_info()
            retention.update({"app_log_max_mb": APP_LOG_MAX_MB, "app_log_keep": APP_LOG_KEEP})
            self._send(200, {
                "logs": db.query_logs(
                    limit=limit,
                    status=q.get("status", ""),
                    event=q.get("event", ""),
                    channel_id=q.get("channel_id", ""),
                    keyword=q.get("q", ""),
                ),
                "stats": db.log_stats(),
                "retention": retention,
            })
            return
        self._send(404, {"error": "not found"})

    # ---------- 业务 POST ----------

    def _do_POST(self, path, data):

        if path.startswith("/api/ai/"):
            self._handle_ai_post(path, data)
            return

        # ----- 用户偏好、账号设置、用户管理 -----
        if path == "/api/prefs":
            old_default = str(db.get_prefs().get("default_channel_id") or "")
            try:
                prefs = db.save_prefs(data)
            except ValueError as exc:
                self._send(400, {"error": str(exc)})
                return
            if str(prefs.get("default_channel_id") or "") != old_default:
                # 切换全局默认渠道：未指定渠道事项的旧待发实例已清掉，立即按新默认重建
                try:
                    schedule.materialize(days=60)
                except Exception as exc:  # noqa: BLE001
                    print("[prefs] materialize after default channel change failed:", exc, flush=True)
            self._send(200, {"ok": True, "prefs": prefs})
            return

        if path == "/api/auth/settings":
            if not self._require_auth(admin_only=True):
                return
            if "allow_registration" in data:
                auth.set_meta("allow_registration", "1" if data["allow_registration"] else "0")
            self._send(200, {"ok": True, "allow_registration": auth.allow_registration()})
            return

        if path.startswith("/api/auth/users/"):
            if not self._require_auth(admin_only=True):
                return
            target_id = path.rsplit("/", 1)[-1]
            try:
                u = auth.admin_update_user(target_id, data, self._auth_user)
            except ValueError as exc:
                self._send(400, {"error": str(exc)})
                return
            self._send(200, {"ok": True, "user": u})
            return

        # ----- 备份与还原（仅当前用户空间，不开放给 AI manifest） -----
        if path == "/api/backup/export":
            inc_sec = bool(data.get("include_secrets"))
            bundle = backup.build_bundle(include_secrets=inc_sec, include_logs=False,
                                         app_version=ai.APP_VERSION, owner=self._auth_user)
            fname = f"papercrane-backup-{time.strftime('%Y%m%d-%H%M')}-{self._auth_user['username']}.json"
            safe_fname = re.sub(r"[^A-Za-z0-9_.-]", "_", fname)
            self._send(200, bundle, extra={"Content-Disposition": f'attachment; filename="{safe_fname}"'})
            return

        if path == "/api/backup/preview":
            bundle = data.get("bundle") if "bundle" in data else data
            try:
                self._send(200, backup.preview_backup(bundle))
            except ValueError as exc:
                self._send(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/backup/local":
            # 用户点击「留存到本地」：在 NAS 本机应用数据目录 backups/ 留存一份，手动与自动快照各保留最近 3 份
            inc_sec = data.get("include_secrets", True) is not False
            snap_dir = os.path.join(DATA_DIR, "backups")
            try:
                name = backup.create_local_snapshot(
                    snap_dir, self._auth_user["id"], app_version=ai.APP_VERSION, include_secrets=inc_sec
                )
            except Exception as exc:  # noqa: BLE001
                self._send(500, {"ok": False, "error": f"备份失败：{type(exc).__name__}"})
                return
            if not name:
                self._send(400, {"ok": False, "error": "当前账号还没有可备份的数据（先添加事项、渠道或日子等再试）"})
                return
            db.add_log(event="config", status="ok",
                       detail=f"已将备份留存到 NAS 本地（{name}，{'含凭据' if inc_sec else '不含凭据'}，手动与还原前快照各自最多保留 {backup.MAX_SNAPSHOT_FILES_KEPT} 份）")
            self._send(200, {"ok": True, "snapshot": name})
            return

        if path == "/api/backup/restore":
            bundle = data.get("bundle")
            mode = str(data.get("mode") or "merge")
            restore_sec = data.get("restore_secrets", True) is not False
            snap_dir = os.path.join(DATA_DIR, "backups")
            try:
                res = backup.restore_backup(
                    bundle, mode, snap_dir, self._auth_user["id"],
                    app_version=ai.APP_VERSION, restore_secrets=restore_sec,
                )
            except backup.RestoreFailedError as exc:
                db.add_log(event="config", status="fail",
                           detail=f"备份还原失败：{exc}")
                self._send(500, {"ok": False, "error": str(exc)})
                return
            except ValueError as exc:
                self._send(400, {"ok": False, "error": str(exc)})
                return
            except Exception as exc:  # noqa: BLE001
                db.add_log(event="config", status="fail",
                           detail=f"备份还原失败，数据库事务未提交或已回滚（{type(exc).__name__}）")
                self._send(500, {"ok": False, "error": f"备份还原失败，数据库事务未提交或已回滚：{type(exc).__name__}"})
                return
            self._send(200, res)
            return

        if path == "/api/backup/restore-snapshot":
            name = str(data.get("name") or "")
            snap_dir = os.path.join(DATA_DIR, "backups")
            try:
                snap_bundle = backup.load_snapshot(snap_dir, self._auth_user["id"], name)
                res = backup.restore_backup(
                    snap_bundle, "overwrite", snap_dir, self._auth_user["id"],
                    app_version=ai.APP_VERSION, restore_secrets=True,
                )
            except PermissionError as exc:
                self._send(403, {"ok": False, "error": str(exc)})
                return
            except backup.RestoreFailedError as exc:
                db.add_log(event="config", status="fail",
                           detail=f"快照回滚失败：{exc}")
                self._send(500, {"ok": False, "error": str(exc)})
                return
            except ValueError as exc:
                self._send(400, {"ok": False, "error": str(exc)})
                return
            except Exception as exc:  # noqa: BLE001
                db.add_log(event="config", status="fail",
                           detail=f"快照回滚失败，数据库事务未提交或已回滚（{type(exc).__name__}）")
                self._send(500, {"ok": False, "error": f"快照回滚失败，数据库事务未提交或已回滚：{type(exc).__name__}"})
                return
            self._send(200, res)
            return

        if path == "/api/counters":
            existing = db.get_counter(str(data.get("id") or "")) if data.get("id") else None
            if data.get("id") and not existing:
                self._send(404, {"error": "日子不存在"})
                return
            row, err = db.normalize_counter(data, existing)
            if err:
                self._send(400, {"error": err})
                return
            db.save_counter(row)
            db.add_log(event="item", status="ok",
                       detail=f"{'更新' if existing else '新增'}日子「{row['title']}」（{row['date']} · {'倒数日' if row['mode'] == 'countdown' else '正数日'}）")
            self._send(200, {"ok": True, "counter": db.counter_view(row)})
            return

        if path == "/api/items/occurrences-preview":
            try:
                result = preview_item_occurrences(data)
            except Exception:  # noqa: BLE001
                result = {"ok": True, "occurrences": [], "note": "按当前规则没有未来提醒"}
            self._send(200, result)
            return

        if path == "/api/items/quick-parse":
            raw_text = data.get("text") if isinstance(data, dict) else None
            if not isinstance(raw_text, str) or not raw_text.strip():
                self._send(400, {"error": "请输入要添加的内容"})
                return
            try:
                parsed = quickparse.parse_item_text(raw_text)
            except ValueError as exc:
                if "请输入" in str(exc):
                    self._send(400, {"error": "请输入要添加的内容"})
                    return
                parsed = _quickparse_fallback(raw_text, [str(exc)])
            except Exception:  # noqa: BLE001
                parsed = _quickparse_fallback(raw_text, ["解析出现异常，请手动确认表单字段"])
            self._send(200, {"ok": True, **parsed})
            return

        if path == "/api/items":
            raw_id = data.get("id")
            if raw_id not in (None, ""):
                if isinstance(raw_id, bool) or not isinstance(raw_id, (str, int)) or len(str(raw_id)) > 64:
                    self._send(400, {"error": "事项 id 参数无效"})
                    return
                raw_id = str(raw_id)
            else:
                raw_id = ""
            existing = db.get_item(raw_id) if raw_id else None
            item, err = db.normalize_item(data, existing)
            if err:
                self._send(400, {"error": err})
                return
            if existing:
                db.clear_pending_occurrences(item["id"])
            db.save_item(item)
            schedule.materialize_item(item, days=60)
            self._send(200, {"ok": True, "item": item})
            return

        if path == "/api/items/complete":
            item_id = str(data.get("id") or "")
            item = db.get_item(item_id)
            if not item:
                self._send(404, {"error": "事项不存在"})
                return
            done = bool(data.get("completed"))
            db.set_completed(item_id, done)
            schedule.materialize_item(db.get_item(item_id), days=60)
            db.add_log(event="item", status="ok", item_id=item_id, item_title=item["title"],
                       detail=f"{'标记完成' if done else '取消完成'}「{item['title']}」")
            self._send(200, {"ok": True, "completed": done})
            return

        if path == "/api/items/test":
            item_id = str(data.get("id") or "")
            item = db.get_item(item_id)
            if not item:
                self._send(404, {"error": "事项不存在"})
                return
            self._send(200, send_item_test(item))
            return

        if path == "/api/run-due":
            result = run_due()
            cap = capsule.deliver_due()
            day_res = daily.run_due()
            self._send(200, {"ok": True, **result, "capsules": cap, "daily": day_res})
            return

        if path == "/api/templates/reset-builtin":
            n = templates.reset_builtin()
            db.add_log(event="config", status="ok", detail="恢复内置模板为出厂内容")
            self._send(200, {"ok": True, "reset": n})
            return

        if path == "/api/kinds/reset-builtin":
            n = db.reset_builtin_kinds()
            db.add_log(event="config", status="ok", detail="恢复内置事项类型为默认设置")
            self._send(200, {"ok": True, "reset": n})
            return

        if path == "/api/kinds":
            existing = db.get_kind(str(data.get("id") or "")) if data.get("id") else None
            if data.get("id") and not existing:
                self._send(404, {"error": "类型不存在"})
                return
            kind, err = db.normalize_kind(data, existing)
            if err:
                self._send(400, {"error": err})
                return
            db.save_kind(kind)
            db.add_log(event="config", status="ok",
                       detail=f"{'更新' if existing else '新增'}事项类型「{kind['name']}」")
            self._send(200, {"ok": True, "kind": kind})
            return

        if path == "/api/daily":
            view, err = daily.save_config(data)
            if err:
                self._send(400, {"error": err})
                return
            self._send(200, {"ok": True, "daily": view})
            return

        if path == "/api/daily/preview":
            res, err = daily.preview_api(data)
            if err:
                self._send(400, {"error": err})
                return
            self._send(200, {"ok": True, **res})
            return

        if path == "/api/daily/test":
            res, code = daily.send_test(data)
            self._send(200, res)
            return

        if path == "/api/templates/preview":
            result, err = templates.preview(data)
            if err:
                self._send(400, {"error": err})
                return
            self._send(200, {"ok": True, **result})
            return

        if path == "/api/templates":
            existing = db.get_template(str(data.get("id") or "")) if data.get("id") else None
            if data.get("id") and not existing:
                self._send(404, {"error": "模板不存在"})
                return
            tpl, err = db.normalize_template(data, existing)
            if err:
                self._send(400, {"error": err})
                return
            saved = db.save_template(tpl)
            db.add_log(event="config", status="ok",
                       detail=f"{'更新' if existing else '新增'}推送模板「{saved['name']}」")
            self._send(200, {"ok": True, "template": templates.template_view(saved)})
            return

        if path == "/api/smtp":
            err = validate_smtp(data)
            if err:
                self._send(400, {"error": err})
                return
            pub, err = secrets.smtp_save(data)
            if err:
                self._send(400, {"error": err})
                return
            db.add_log(event="config", status="ok", channel_name="发件邮箱", channel_type="email",
                       detail=f"保存发件邮箱（SMTP）配置 {notifier.mask_email(pub.get('from_addr', ''))}")
            self._send(200, {"ok": True, "smtp": pub})
            return

        if path == "/api/smtp/test":
            to_addr = str(data.get("to") or "").strip() or secrets.smtp_get().get("from_addr", "")
            if not notifier.valid_email(to_addr):
                self._send(400, {"error": "请填写用于接收测试邮件的邮箱地址"})
                return
            admin_ch = {"id": "", "name": "发件邮箱测试", "type": "email"}
            ok, detail, meta = send_smtp_test(to_addr)
            db.add_log(event="test", status="ok" if ok else "fail",
                       **log_fields(admin_ch, None, None, meta, detail, {"smtp_test": True}))
            self._send(200, {"ok": ok, "detail": detail, "meta": meta})
            return

        if path == "/api/capsules":
            view, err = capsule.create(data)
            if err:
                self._send(400, {"error": err})
                return
            self._send(200, {"ok": True, "capsule": view})
            return

        if path.startswith("/api/capsules/") and path.endswith("/retry"):
            cid = path.split("/")[3] if len(path.split("/")) > 3 else ""
            view, err = capsule.retry(cid)
            if err:
                self._send(400, {"error": err})
                return
            self._send(200, {"ok": True, "capsule": view})
            return

        # 保存前测试表单草稿：严格只读业务库/凭据存储，不落库、不改 secrets、不写日志
        if path == "/api/channels/test-draft":
            cid = str(data.get("id") or "").strip()
            existing = None
            if cid:
                existing = db.get_channel(cid)
                if not existing:
                    self._send(404, {"error": "渠道不存在"})
                    return
            data_test = dict(data)
            if not str(data_test.get("name") or "").strip():
                data_test["name"] = "测试渠道"
            ch, err = db.normalize_channel(data_test, existing if cid else None)
            if err:
                self._send(400, {"error": err})
                return
            webhook = _channel_url_field(data_test, ch["type"])
            if ch["type"] in ("feishu", "dingtalk", "webhook") and webhook:
                ok_url, reason = notifier.check_webhook_url(ch["type"], webhook)
                if not ok_url:
                    self._send(400, {"error": reason})
                    return
            to_err = validate_email_channel(data_test, ch["type"])
            if to_err:
                self._send(400, {"error": to_err})
                return

            fields = secrets.FIELDS_BY_TYPE.get(ch["type"], ())
            base = secrets.get(cid) if cid else {}
            draft_cfg = {k: str(v or "") for k, v in base.items() if k in fields}
            for k in fields:
                v = data_test.get(k)
                if isinstance(v, str) and v.strip():
                    draft_cfg[k] = v.strip()
            if ch["type"] in ("feishu", "dingtalk", "webhook"):
                eff_url = str(draft_cfg.get("url" if ch["type"] == "webhook" else "webhook") or "").strip()
                if eff_url:
                    ok_url, reason = notifier.check_webhook_url(ch["type"], eff_url)
                    if not ok_url:
                        self._send(400, {"error": reason})
                        return

            rendered = render_channel_test(ch, ch.get("template_id"))
            ok, detail, meta = notifier.send_draft(
                ch, draft_cfg, rendered["title"], rendered["body"], "",
                fmt=rendered["format"], accent=rendered["accent"])
            # 响应侧额外兜底脱敏：绝不向页面回显完整 Webhook URL / 密钥 / 收件人明文
            meta_out = dict(meta or {})
            secret_vals = [str(draft_cfg.get(f) or "").strip() for f in ("secret", "to")]
            url_vals = [str(draft_cfg.get(f) or "").strip() for f in ("webhook", "url")]
            for key in ("request_info", "response_info", "hint"):
                txt = str(meta_out.get(key) or "")
                for sval in url_vals:
                    if sval:
                        txt = txt.replace(sval, "***")
                for sval in secret_vals:
                    if len(sval) >= 4:
                        txt = txt.replace(sval, "***")
                meta_out[key] = txt
            detail_out = str(detail or "")
            for sval in url_vals:
                if sval:
                    detail_out = detail_out.replace(sval, "***")
            self._send(200, {"ok": ok, "detail": detail_out, "meta": meta_out, "rendered": rendered})
            return

        if path == "/api/channels":
            old_active_default = db.default_channel_id()
            ch, err = db.normalize_channel(data)
            if err:
                self._send(400, {"error": err})
                return
            webhook = _channel_url_field(data, ch["type"])
            if ch["type"] in ("feishu", "dingtalk", "webhook") and webhook:
                ok_url, reason = notifier.check_webhook_url(ch["type"], webhook)
                if not ok_url:
                    self._send(400, {"error": reason})
                    return
            to_err = validate_email_channel(data, ch["type"])
            if to_err:
                self._send(400, {"error": to_err})
                return
            db.save_channel(ch)
            state = secrets.update(ch["id"], ch["type"], data)
            notifier.invalidate_token(ch["id"], ch["type"])
            db.add_log(event="config", status="ok", channel_id=ch["id"],
                       channel_name=ch["name"], channel_type=ch["type"],
                       detail=f"新增推送渠道「{ch['name']}」（{CHANNEL_TYPE_LABEL.get(ch['type'], ch['type'])}）")
            if data.get("draft_test_ok") is True or data.get("draft_test_ok") is False:
                ok = data.get("draft_test_ok")
                detail = "保存前测试通过" if ok else str(data.get("draft_test_error") or "保存前测试失败")[:300]
                db.update_channel_test(ch["id"], ok, detail)
                db.add_log(event="test", status="ok" if ok else "fail",
                           **log_fields(ch, None, None, {}, detail, {"draft_test": True, "saved_with_channel": True}))
                ch = db.get_channel(ch["id"])
            _resync_after_default_channel_change(old_active_default)
            self._send(200, {"ok": True, "channel": channel_view(ch), "secret_state": state})
            return

        if path.startswith("/api/channels/") and path.endswith("/test"):
            cid = path.split("/")[3]
            ch = db.get_channel(cid)
            if not ch:
                self._send(404, {"error": "渠道不存在"})
                return
            # 用所选模板（支持表单里尚未保存的 template_id）+ 示例事项渲染真实推送
            rendered = render_channel_test(ch, data.get("template_id") if "template_id" in data else None)
            ok, detail, meta = notifier.send(
                ch, rendered["title"], rendered["body"], "",
                fmt=rendered["format"], accent=rendered["accent"])
            db.update_channel_test(cid, ok, detail)
            db.add_log(event="test", status="ok" if ok else "fail",
                       **log_fields(ch, None, None, meta, detail,
                                    {"test": True, "template": rendered.get("template_name", ""),
                                     "message_title": rendered["title"][:120]}))
            if not ok and (meta.get("http_status") in (401, 403) or "token.invalid" in meta.get("error_code", "")):
                notifier.invalidate_token(ch["id"], ch["type"])
            self._send(200, {"ok": ok, "detail": detail, "meta": meta, "rendered": rendered})
            return

        if path.startswith("/api/channels/"):
            cid = path.rsplit("/", 1)[-1]
            old_active_default = db.default_channel_id()
            existing = db.get_channel(cid)
            if not existing:
                self._send(404, {"error": "渠道不存在"})
                return
            ch, err = db.normalize_channel(data, existing)
            if err:
                self._send(400, {"error": err})
                return
            webhook = _channel_url_field(data, ch["type"])
            if ch["type"] in ("feishu", "dingtalk", "webhook") and webhook:
                ok_url, reason = notifier.check_webhook_url(ch["type"], webhook)
                if not ok_url:
                    self._send(400, {"error": reason})
                    return
            to_err = validate_email_channel(data, ch["type"])
            if to_err:
                self._send(400, {"error": to_err})
                return
            db.save_channel(ch)
            state = secrets.update(ch["id"], ch["type"], data)
            notifier.invalidate_token(ch["id"], ch["type"])
            db.add_log(event="config", status="ok", channel_id=ch["id"],
                       channel_name=ch["name"], channel_type=ch["type"],
                       detail=f"更新推送渠道「{ch['name']}」")
            if data.get("draft_test_ok") is True or data.get("draft_test_ok") is False:
                ok = data.get("draft_test_ok")
                detail = "保存前测试通过" if ok else str(data.get("draft_test_error") or "保存前测试失败")[:300]
                db.update_channel_test(ch["id"], ok, detail)
                db.add_log(event="test", status="ok" if ok else "fail",
                           **log_fields(ch, None, None, {}, detail, {"draft_test": True, "saved_with_channel": True}))
                ch = db.get_channel(ch["id"])
            _resync_after_default_channel_change(old_active_default)
            self._send(200, {"ok": True, "channel": channel_view(ch), "secret_state": state})
            return

        self._send(404, {"error": "not found"})

    # ---------- 业务 DELETE ----------

    def _do_DELETE(self, path):
        q = self._query()
        if path.startswith("/api/ai/drafts/"):
            parts = path.split("/")
            did = parts[4] if len(parts) == 5 else ""
            try:
                self._send(200, ai.discard_draft(did))
            except ai.AIError as exc:
                self._send(exc.status, exc.payload())
            return
        if path == "/api/counters":
            cid = q.get("id", "")
            row = db.get_counter(cid)
            if not row:
                self._send(404, {"error": "日子不存在"})
                return
            db.delete_counter(cid)
            db.add_log(event="item", status="ok",
                       detail=f"删除日子「{row['title']}」（{row['date']}）")
            self._send(200, {"ok": True})
            return
        if path == "/api/items":
            item_id = q.get("id", "")
            if not item_id:
                self._send(400, {"error": "缺少 id"})
                return
            db.delete_item(item_id)
            self._send(200, {"ok": True})
            return
        if path == "/api/kinds":
            ok, err = db.delete_kind(q.get("id", ""))
            if not ok:
                self._send(400, {"error": err})
                return
            self._send(200, {"ok": True})
            return
        if path == "/api/templates":
            ok, err = db.delete_template(q.get("id", ""))
            if not ok:
                self._send(400, {"error": err})
                return
            self._send(200, {"ok": True})
            return
        if path == "/api/capsules":
            ok, err = capsule.delete(q.get("id", ""))
            if not ok:
                self._send(404, {"error": err})
                return
            self._send(200, {"ok": True})
            return
        if path == "/api/smtp":
            if not secrets.smtp_delete():
                self._send(404, {"error": "发件邮箱不存在"})
                return
            db.add_log(event="config", status="ok", channel_name="发件邮箱", channel_type="email",
                       detail="删除发件邮箱（SMTP）")
            self._send(200, {"ok": True})
            return
        if path == "/api/channels":
            cid = q.get("id", "")
            old_active_default = db.default_channel_id()
            ch = db.get_channel(cid)
            if not ch:
                self._send(404, {"error": "渠道不存在"})
                return
            db.delete_channel(cid)
            secrets.delete(cid)
            notifier.invalidate_token(cid, ch["type"])
            db.add_log(event="config", status="ok", channel_id=cid,
                       channel_name=ch["name"], channel_type=ch["type"],
                       detail=f"删除推送渠道「{ch['name']}」")
            _resync_after_default_channel_change(old_active_default)
            self._send(200, {"ok": True})
            return
        self._send(404, {"error": "not found"})


class HttpServer(ThreadingHTTPServer):
    request_queue_size = 128
    daemon_threads = True


if UnixStreamServer is not None:
    class UnixHttpServer(ThreadingMixIn, UnixStreamServer):
        request_queue_size = 128
        daemon_threads = True
        allow_reuse_address = True

        def get_request(self):
            request, client_address = super().get_request()
            if not gateway_peer_allowed(request):
                print("[gateway] 拒绝未受信任的 Unix socket 对端", file=sys.stderr, flush=True)
                request.close()
                raise OSError("untrusted Unix socket peer")
            return request, client_address


def main():
    global GATEWAY_MODE
    socket_path = SOCKET_PATH
    rotate_app_log_if_needed()
    db.init(os.path.join(DATA_DIR, "reminders.db"))
    secrets.init(SECRETS_FILE)
    auth.init(DATA_DIR, SECRETS_FILE)

    # 启动时为所有已存在的用户空间补齐未来实例；停机期间到点的未来寄语立即补投
    for ctx in auth.iter_active_contexts():
        try:
            with tenant.use(ctx):
                db.ensure_tenant(ctx)
                schedule.materialize(days=60)
                try:
                    capsule.deliver_due()
                except Exception as exc:  # noqa: BLE001
                    print(f"[capsule] startup deliver failed ({ctx.get('key')}):", exc, flush=True)
                try:
                    info = notify_startup()
                    if info.get("notified"):
                        print(f"[lifecycle] startup notice ({ctx.get('key')}): {info.get('reason')} offline={info.get('offline_seconds')}s sent={info.get('sent')}", flush=True)
                except Exception as exc:  # noqa: BLE001
                    print(f"[lifecycle] startup notice failed ({ctx.get('key')}):", exc, flush=True)
                if ctx.get("is_root"):
                    db.add_log(event="scheduler", status="ok", detail="小纸鹤已启动，调度器开始运行")
        except Exception as exc:  # noqa: BLE001
            print(f"[startup] init tenant {ctx.get('key')} failed:", exc, flush=True)

    stop_event = threading.Event()
    t = threading.Thread(target=scheduler_loop, args=(stop_event,), daemon=True)
    t.start()

    if socket_path and UnixStreamServer is None:
        print("当前系统不支持 UnixStreamServer，回退到本地 TCP 调试模式", flush=True)
        socket_path = ""

    if socket_path:
        if os.path.exists(socket_path):
            os.unlink(socket_path)
        httpd = UnixHttpServer(socket_path, Handler)
        GATEWAY_MODE = True
        try:
            os.chmod(socket_path, 0o660)
        except OSError:
            pass
        print(f"papercrane listening on {socket_path}", flush=True)
    else:
        httpd = HttpServer(("127.0.0.1", PORT), Handler)
        print(f"papercrane listening on http://127.0.0.1:{PORT}", flush=True)

    def _stop(_sig, _frame):
        stop_event.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        httpd.serve_forever()
    finally:
        stop_event.set()
        try:
            t.join(timeout=2.0)
        except Exception:  # noqa: BLE001
            pass
        try:
            notify_graceful_stop()
        except Exception as exc:  # noqa: BLE001
            print("[lifecycle] graceful stop hook failed:", exc, flush=True)
        httpd.server_close()
        if socket_path and os.path.exists(socket_path):
            os.unlink(socket_path)


if __name__ == "__main__":
    main()
