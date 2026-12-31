"""多渠道 Hook 推送层：飞书 / 钉钉群机器人（Webhook + 加签）/ 通用 Webhook / 邮箱（SMTP）。

飞书：POST 机器人 Webhook（可选「签名校验」secret，HMAC-SHA256）；文本或交互卡片（interactive）
钉钉：POST 机器人 Webhook（可选「加签」secret，HMAC-SHA256 + 毫秒时间戳）；文本或 Markdown 消息
邮箱：SMTP（SSL 465 / STARTTLS 587），纯文本或 HTML 卡片邮件；发件服务器为全局配置
所有请求与响应写入脱敏后的诊断信息，供「日志」页排查；邮件正文不写日志。
"""

import base64
import hashlib
import hmac
import html
import ipaddress
import json
import os
import re
import smtplib
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from . import secrets

_TIMEOUT = 12
_SMTP_TIMEOUT = 20

_EMAIL_RE = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[A-Za-z]{2,}$")

# 飞书卡片 header 支持的主题色；模板里的 accent 直接使用这些名字
FEISHU_ACCENTS = {
    "blue", "wathet", "turquoise", "green", "yellow", "orange",
    "red", "carmine", "violet", "purple", "indigo", "grey",
}
ACCENT_HEX = {
    "blue": "#3b82f6", "wathet": "#38bdf8", "turquoise": "#14b8a6", "green": "#22c55e",
    "yellow": "#eab308", "orange": "#f59e0b", "red": "#ef4444", "carmine": "#e11d48",
    "violet": "#8b5cf6", "purple": "#a855f7", "indigo": "#6366f1", "grey": "#64748b",
}

# 只允许官方机器人域名，避免把带 access_token 的地址误填到第三方造成泄露
OFFICIAL_HOSTS = {
    "feishu": ("open.feishu.cn", "www.feishu.cn", "open.larksuite.com"),
    "dingtalk": ("oapi.dingtalk.com",),
}

_SECRET_JSON = re.compile(
    r'("(?:secret|sign|app_secret|appSecret|token|accessToken|tenant_access_token|Authorization|password|pass|passwd|smtp_password)"\s*:\s*")[^"]*"',
    re.I,
)
_SECRET_QUERY = re.compile(r"((?:appSecret|app_secret|secret|sign|token|access_token|key)=)[^&\s\"']+", re.I)
_SECRET_PATH = re.compile(r"(/open-apis/bot/v2/hook/)[A-Za-z0-9_\-]+")
_SECRET_BEARER = re.compile(r"(Bearer\s+)[^\s\"']+", re.I)

HINTS = {
    "19021": "飞书签名校验失败：核对机器人「签名校验」密钥是否与渠道里填写的完全一致，并确认 NAS 系统时间准确",
    "19022": "飞书自定义关键词不匹配：消息标题或备注里必须包含机器人安全设置的关键词",
    "19024": "飞书 IP 白名单限制：把 NAS 出口 IP 加入白名单，或改用「签名校验」",
    "9499": "飞书请求不合法：检查 Webhook 地址是否完整（https://open.feishu.cn/open-apis/bot/v2/hook/...）",
    "310000": "钉钉安全设置未通过：核对加签密钥（SEC 开头）、自定义关键词或 IP 白名单（具体看响应 errmsg）",
    "300001": "钉钉 access_token 无效：重新复制机器人 Webhook 地址",
    "300002": "钉钉机器人不存在或已删除：重新创建机器人并复制 Webhook 地址",
    "11232": "飞书系统繁忙/限流：整点、半点等高峰时段较易触发，请求未送达，系统会自动延后重试；如频繁出现可把提醒时间错开整点/半点",
    "11233": "飞书群聊限流：同一群聊每秒最多约 5 条消息，本次请求未送达，系统会自动稍后重试；同一分钟多个事项发到同一个群时，建议错开提醒时间或拆分到不同机器人/群",
    "130101": "钉钉限流：每个机器人每分钟最多 20 条，超限会被限流约 10 分钟；系统会自动延后重试，建议错开提醒时间或拆分到多个机器人",
    "410100": "钉钉限流：发送速度太快被限流，稍后会自动重试（每个机器人每分钟最多 20 条，超限限流约 10 分钟）",
    "-1": "钉钉系统繁忙：稍后会自动重试",
    "400101": "钉钉 access_token 不存在：请重新复制机器人 Webhook 地址",
    "400102": "钉钉机器人已停用：在钉钉群机器人设置中重新启用或重新创建机器人",
    "400106": "钉钉机器人不存在：确认机器人在群中，并重新复制 Webhook 地址",
}

RATE_LIMIT_CODES = frozenset({"11232", "11233", "130101", "410100"})


def _blank_meta():
    return {
        "http_status": None, "duration_ms": None,
        "request_info": "", "response_info": "", "error_code": "", "hint": "",
    }


def _sanitize(text):
    s = str(text or "")
    s = _SECRET_JSON.sub(r'\1***"', s)
    s = _SECRET_PATH.sub(r"\1***", s)
    s = _SECRET_QUERY.sub(r"\1***", s)
    s = _SECRET_BEARER.sub(r"\1***", s)
    return s


def _extract_code(obj):
    if isinstance(obj, dict):
        for k in ("code", "errcode", "StatusCode", "status_code", "error_code"):
            if k in obj and obj[k] not in (0, "0", None, ""):
                return str(obj[k])
    return ""


def _hint_for(code, detail=""):
    d = str(detail or "")
    dl = d.lower()
    if "sign not match" in dl or "sign match fail" in dl or "sign" in dl and ("not match" in dl or "fail" in dl):
        return "签名校验不通过：核对机器人「加签/签名校验」密钥是否与渠道里填写的完全一致，并确认 NAS 系统时间准确"
    if "keywords not in content" in dl or ("keyword" in dl and "not" in dl):
        return "机器人安全设置用了「自定义关键词」，消息标题或备注里必须包含该关键词"
    if "not in whitelist" in dl or "whitelist" in dl:
        return "机器人安全设置启用了 IP 白名单：把 NAS 出口 IP 加入白名单，或改用加签/签名校验"
    if "access_token" in dl and ("invalid" in dl or "not exist" in dl):
        return "Webhook 地址里的 access_token 无效或机器人已删除，请重新复制机器人 Webhook 地址"
    if "timed out" in dl or "timeout" in dl:
        return "网络超时：检查 NAS 出站网络、DNS 或代理设置"
    if code in HINTS:
        return HINTS[code]
    if "HTTP 401" in d or "HTTP 403" in d:
        return "请求被拒绝：核对 Webhook 地址与机器人安全设置"
    return ""


def _loopback_webhook_allowed():
    """回环地址仅放行：显式测试开关、网关模拟模式，或未启用飞牛网关的本地独立/开发模式。"""
    if os.environ.get("PAPERCRANE_ALLOW_LOOPBACK_WEBHOOK") == "1":
        return True
    if os.environ.get("PAPERCRANE_SIMULATE_GATEWAY") == "1":
        return True
    return not os.environ.get("SOCKET_PATH")


def _webhook_ip_blocked(ip):
    """仅拦截非单播本机/链路地址；私有 LAN 与公网地址均允许。"""
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if addr.is_loopback:
        return not (_loopback_webhook_allowed() and str(addr) in ("127.0.0.1", "::1"))
    return bool(
        addr.is_link_local or addr.is_unspecified or addr.is_multicast
        or (isinstance(addr, ipaddress.IPv4Address) and str(addr) == "255.255.255.255")
    )


def check_webhook_url(ctype, url):
    """官方渠道校验域名；通用 Webhook 校验协议与解析后的目标地址。"""
    try:
        parts = urllib.parse.urlsplit(str(url or "").strip())
        host = str(parts.hostname or "").strip().lower().rstrip(".")
        port = parts.port
    except (ValueError, TypeError):
        return False, "Webhook 地址格式不正确"
    if ctype == "webhook":
        if parts.scheme.lower() not in ("http", "https"):
            return False, "通用 Webhook 仅允许 http:// 或 https:// 地址"
        if not host:
            return False, "Webhook 地址必须包含主机名"
        if host == "localhost" or host.endswith(".localhost"):
            return False, "Webhook 不允许使用 localhost；本机测试请使用 127.0.0.1 并显式开启回环测试开关"
        try:
            infos = socket.getaddrinfo(host, port or (443 if parts.scheme.lower() == "https" else 80),
                                       type=socket.SOCK_STREAM)
        except OSError:
            # DNS 暂时不可用不阻止保存；发送阶段仍会得到明确的网络失败。
            return True, ""
        for info in infos:
            try:
                if _webhook_ip_blocked(info[4][0]):
                    return False, "Webhook 目标地址属于本机回环、链路本地、未指定或组播地址，已拒绝"
            except ValueError:
                return False, "Webhook 地址解析结果不正确"
        return True, ""
    hosts = OFFICIAL_HOSTS.get(ctype, ())
    if parts.scheme != "https" or host not in hosts:
        return False, "Webhook 地址需为官方域名：" + " / ".join(f"https://{h}/..." for h in hosts)
    if port not in (None, 443):
        return False, "Webhook 地址不应带非标准端口"
    return True, ""


def mask_email(addr):
    """日志与页面展示用的邮箱打码：ab***@qq.com。"""
    a = str(addr or "").strip()
    if "@" not in a:
        return (a[:2] + "***") if len(a) > 1 else "***"
    local, domain = a.split("@", 1)
    head = local[:2] if len(local) > 2 else local[:1]
    return f"{head}***@{domain}"


def valid_email(addr):
    return bool(_EMAIL_RE.match(str(addr or "").strip()))


_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")
_SAFE_URL_RE = re.compile(r"^(?:https?://[^\s\"'<>]+|mailto:[^\s\"'<>]+)$", re.I)
_MD_INLINE_RE = re.compile(
    r"`(?P<code>[^`\n]+)`"
    r"|\*\*(?P<bold1>[^*\n]+?)\*\*|__(?P<bold2>[^_\n]+?)__"
    r"|~~(?P<del>[^~\n]+?)~~"
    r"|\[(?P<link_text>[^\]\n]*)\]\((?P<link_url>[^)\n]+?)\)"
    r"|(?<!\*)\*(?P<em1>[^*\n]+?)\*(?!\*)"
    r"|(?<![\w_])_(?P<em2>[^_\n]+?)_(?![\w_])"
)
_MD_HR_RE = re.compile(r"(?:-{3,}|\*{3,}|_{3,})")


def _safe_accent_hex(value):
    v = str(value or "")
    return v if _HEX_COLOR_RE.fullmatch(v) else "#2563eb"


def _safe_href(url):
    u = str(url or "").strip()
    if not _SAFE_URL_RE.match(u) or re.search(r"[\x00-\x1f]", u):
        return None
    return u


def _md_inline(text, accent_hex="#2563eb", _depth=0):
    """行内 Markdown → 内联样式 HTML：先按原文切分匹配再逐段 html.escape，避免二次转义。"""
    raw = str(text or "")
    accent = _safe_accent_hex(accent_hex)
    out = []
    pos = 0
    for m in _MD_INLINE_RE.finditer(raw):
        out.append(html.escape(raw[pos:m.start()]))
        if m.group("code") is not None:
            inner = html.escape(m.group("code"))
            out.append(
                '<code class="pc-code" style="background:#f1f5f9;color:#0f172a;padding:2px 5px;'
                'border-radius:4px;font-family:Consolas,Monaco,monospace;font-size:13px">'
                f"{inner}</code>"
            )
        elif m.group("bold1") is not None or m.group("bold2") is not None:
            val = m.group("bold1") if m.group("bold1") is not None else m.group("bold2")
            inner = _md_inline(val, accent, _depth + 1) if _depth < 2 else html.escape(val)
            out.append(f"<strong>{inner}</strong>")
        elif m.group("del") is not None:
            val = m.group("del")
            inner = _md_inline(val, accent, _depth + 1) if _depth < 2 else html.escape(val)
            out.append(f"<s>{inner}</s>")
        elif m.group("link_text") is not None:
            label = m.group("link_text")
            href = _safe_href(m.group("link_url"))
            if href:
                inner = _md_inline(label, accent, _depth + 1) if (_depth < 2 and label) else html.escape(label)
                out.append(f'<a href="{html.escape(href, quote=True)}" style="color:{accent};text-decoration:underline">{inner}</a>')
            else:
                out.append(html.escape(m.group(0)))
        else:
            val = m.group("em1") if m.group("em1") is not None else m.group("em2")
            inner = _md_inline(val, accent, _depth + 1) if (_depth < 2 and val is not None) else html.escape(val or "")
            out.append(f"<em>{inner}</em>")
        pos = m.end()
    out.append(html.escape(raw[pos:]))
    return "".join(out)


def _md_to_html(body, accent_hex="#2563eb"):
    """Markdown → 内联样式 HTML：段落、ul/ol 分组、单块引用、标题、分隔线、围栏代码块与行内样式。"""
    accent = _safe_accent_hex(accent_hex)
    lines = str(body or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    parts = []
    mode = None
    buf = []
    in_fence = False
    code_buf = []

    def flush():
        nonlocal mode
        if mode and buf:
            if mode == "p":
                parts.append(
                    '<p style="margin:0 0 12px;line-height:1.75">'
                    + "<br>".join(_md_inline(x, accent) for x in buf) + "</p>"
                )
            elif mode == "ul":
                items = "".join(f'<li style="margin:0 0 4px;line-height:1.75">{_md_inline(x, accent)}</li>' for x in buf)
                parts.append(f'<ul style="margin:0 0 12px;padding-left:22px">{items}</ul>')
            elif mode == "ol":
                items = "".join(f'<li style="margin:0 0 4px;line-height:1.75">{_md_inline(x, accent)}</li>' for x in buf)
                parts.append(f'<ol style="margin:0 0 12px;padding-left:22px">{items}</ol>')
            elif mode == "quote":
                parts.append(
                    f'<blockquote class="pc-quote" style="margin:0 0 12px;padding:10px 14px;border-left:3px solid {accent};'
                    'background:#f8fafc;border-radius:0 8px 8px 0;color:#475569">'
                    + "<br>".join(_md_inline(x, accent) for x in buf) + "</blockquote>"
                )
        buf.clear()
        mode = None

    def flush_code():
        nonlocal in_fence
        in_fence = False
        parts.append(
            '<pre style="margin:0 0 12px;padding:12px 14px;background:#0f172a;color:#e2e8f0;'
            'border-radius:8px;overflow-x:auto;font-size:13px;line-height:1.6"><code>'
            + html.escape("\n".join(code_buf)) + "</code></pre>"
        )
        code_buf.clear()

    for raw in lines:
        s = raw.strip()
        if in_fence:
            if s.startswith("```"):
                flush_code()
            else:
                code_buf.append(raw)
            continue
        if s.startswith("```"):
            flush()
            in_fence = True
            code_buf.clear()
            continue
        if not s:
            flush()
            continue
        if _MD_HR_RE.fullmatch(s):
            flush()
            parts.append('<hr class="pc-hr" style="border:0;border-top:1px solid #e2e8f0;margin:16px 0">')
            continue
        hm = re.match(r"^(#{1,6})\s+(.+)$", s)
        if hm:
            flush()
            level = min(len(hm.group(1)), 3)
            size = {1: 22, 2: 18, 3: 16}[level]
            parts.append(
                f'<h{level} class="pc-h" style="margin:0 0 10px;font-size:{size}px;line-height:1.4;'
                f'font-weight:700;color:#0f172a">{_md_inline(hm.group(2).strip(), accent)}</h{level}>'
            )
            continue
        if s.startswith(">"):
            if mode != "quote":
                flush()
                mode = "quote"
            buf.append(re.sub(r"^>\s?", "", s))
            continue
        um = re.match(r"^[-*]\s+(.+)$", s)
        if um:
            if mode != "ul":
                flush()
                mode = "ul"
            buf.append(um.group(1))
            continue
        om = re.match(r"^\d+\.\s+(.+)$", s)
        if om:
            if mode != "ol":
                flush()
                mode = "ol"
            buf.append(om.group(1))
            continue
        if mode != "p":
            flush()
            mode = "p"
        buf.append(s)
    if in_fence:
        flush_code()
    flush()
    return "".join(parts) or "<p></p>"


def _email_html(title, body, accent="blue"):
    """卡片样式 HTML 邮件：600px 圆角白卡、主题色顶条/标签、块级排版与深浅色双模式适配。"""
    color = ACCENT_HEX.get(str(accent or "blue"), ACCENT_HEX["blue"])
    body_html = _md_to_html(body, color)
    safe_title = html.escape(str(title or ""))
    stamp = time.strftime("%Y-%m-%d %H:%M")
    style = (
        "body{margin:0;padding:0;-webkit-text-size-adjust:100%;}"
        ".pc-body p,.pc-body li,.pc-body strong{color:inherit;}"
        "@media (prefers-color-scheme: dark){"
        ".pc-bg{background:#0b1220 !important;}"
        ".pc-card{background:#111b2e !important;border-color:#22304a !important;}"
        ".pc-title{color:#e6eefc !important;}"
        ".pc-h{color:#e6eefc !important;}"
        ".pc-body{color:#c8d4e8 !important;}"
        ".pc-footer{background:#0d1626 !important;border-top-color:#22304a !important;color:#8291a8 !important;}"
        ".pc-quote{background:#16233a !important;color:#b8c7de !important;}"
        ".pc-code{background:#1b2a44 !important;color:#dbe7ff !important;}"
        ".pc-hr{border-top-color:#22304a !important;}"
        "}"
    )
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light dark">'
        '<meta name="supported-color-schemes" content="light dark">'
        f"<title>{safe_title}</title><style>{style}</style></head>"
        '<body class="pc-bg" style="margin:0;padding:24px 12px;background:#eef2f7;'
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','Microsoft YaHei',sans-serif\">"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="width:100%;border-collapse:collapse">'
        '<tr><td align="center">'
        '<table role="presentation" width="600" cellpadding="0" cellspacing="0" class="pc-card" '
        'style="max-width:600px;width:100%;background:#ffffff;border-radius:16px;overflow:hidden;'
        'border:1px solid #e2e8f0;box-shadow:0 8px 24px rgba(15,23,42,.06)">'
        f'<tr><td style="height:6px;background:{color};font-size:0;line-height:0">&nbsp;</td></tr>'
        f'<tr><td style="padding:22px 28px 8px"><div style="font-size:12px;font-weight:700;color:{color};'
        'letter-spacing:1px;margin:0 0 6px">小纸鹤 · 提醒</div>'
        f'<div class="pc-title" style="font-size:21px;font-weight:700;color:#0f172a;line-height:1.45">{safe_title}</div></td></tr>'
        '<tr><td class="pc-body" style="padding:12px 28px 24px;font-size:15px;line-height:1.75;color:#334155;'
        f'overflow-wrap:anywhere;word-break:break-word">{body_html}</td></tr>'
        '<tr><td class="pc-footer" style="padding:12px 28px;background:#f8fafc;border-top:1px solid #eef2f7;'
        f'font-size:12px;color:#94a3b8">由 小纸鹤 发送 · {stamp}</td></tr>'
        "</table></td></tr></table></body></html>"
    )


def _smtp_hint(code="", detail=""):
    d = str(detail or "")
    dl = d.lower()
    c = str(code or "")
    if c == "535" or "auth" in dl or "认证" in d:
        return ("SMTP 登录失败：QQ / 163 / 126 等邮箱必须填「授权码」（在网页版邮箱设置里开启 SMTP 后生成），"
                "不是邮箱登录密码；同时核对账号是否为完整邮箱地址")
    if ("certificate" in dl or "ssl" in dl or "wrong version number" in dl
            or "unknown protocol" in dl or "handshake" in dl):
        return "TLS / SSL 握手失败：核对端口与加密方式是否匹配（SSL 通常 465，STARTTLS 通常 587）"
    if "timed out" in dl or "timeout" in dl:
        return "连接 SMTP 服务器超时：检查 NAS 出站网络、DNS，或确认服务器地址与端口正确"
    if "refused" in dl or "unreachable" in dl or "name or service" in dl or "getaddrinfo" in dl:
        return "连不上 SMTP 服务器：核对服务器地址、端口与加密方式，确认 NAS 能出站访问该端口"
    if c in ("550", "553", "554") or "reject" in dl or "拒收" in d:
        return "邮件被拒收：确认收件地址正确；内容或发件人可能被判定为垃圾邮件，可尝试更换标题或稍后重试"
    if c in ("454", "421", "450", "451") or "too many" in dl or "limit" in dl:
        return "SMTP 服务暂时不可用或触发限流：稍后重试（免费邮箱通常有每日发信上限）"
    return "检查 SMTP 服务器地址、端口、加密方式、账号与授权码；QQ / 163 邮箱需开启 SMTP 并使用授权码"


def send_smtp(smtp_cfg, recipients, msg, timeout=_SMTP_TIMEOUT):
    """通过 SMTP 发送一封 EmailMessage。返回 (ok, detail, meta)；日志不记录正文与密码。"""
    meta = _blank_meta()
    cfg = smtp_cfg or {}
    host = str(cfg.get("host") or "").strip()
    sec = str(cfg.get("security") or "ssl").lower()
    try:
        port = int(cfg.get("port") or (465 if sec == "ssl" else 587))
    except (TypeError, ValueError):
        port = 465 if sec == "ssl" else 587
    meta["request_info"] = f"SMTP {host}:{port} ({sec}) → " + ", ".join(mask_email(r) for r in recipients)
    t0 = time.monotonic()
    server = None
    try:
        if sec == "ssl":
            server = smtplib.SMTP_SSL(host, port, timeout=timeout, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(host, port, timeout=timeout)
            server.ehlo()
            if sec == "starttls":
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
        if cfg.get("username"):
            server.login(str(cfg["username"]), str(cfg.get("password") or ""))
        refused = server.send_message(msg, from_addr=str(cfg.get("from_addr") or "") or None, to_addrs=list(recipients))
        try:
            server.quit()
        except Exception:  # noqa: BLE001
            pass
        meta["duration_ms"] = int((time.monotonic() - t0) * 1000)
        if refused:
            detail = "部分收件地址被拒收：" + ", ".join(mask_email(r) for r in list(refused)[:3])
            meta["response_info"] = detail
            meta["hint"] = _smtp_hint("", detail)
            return False, detail, meta
        meta["response_info"] = "250 SMTP 服务器已接受投递"
        return True, "投递成功", meta
    except smtplib.SMTPAuthenticationError as e:
        meta["duration_ms"] = int((time.monotonic() - t0) * 1000)
        code = str(getattr(e, "smtp_code", "") or 535)
        meta["error_code"] = code
        detail = f"SMTP 认证失败（{code}）"
        meta["response_info"] = detail
        meta["hint"] = _smtp_hint(code, detail)
        return False, detail, meta
    except smtplib.SMTPResponseException as e:
        meta["duration_ms"] = int((time.monotonic() - t0) * 1000)
        code = str(getattr(e, "smtp_code", "") or "")
        raw = getattr(e, "smtp_error", b"") or b""
        reason = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        meta["error_code"] = code
        detail = f"SMTP 错误（{code}）：{reason[:200]}"
        meta["response_info"] = detail
        meta["hint"] = _smtp_hint(code, detail)
        return False, detail, meta
    except (smtplib.SMTPException, ssl.SSLError, OSError, TimeoutError, ValueError) as e:
        meta["duration_ms"] = int((time.monotonic() - t0) * 1000)
        detail = f"{type(e).__name__}: {str(e)[:200]}"
        meta["response_info"] = detail
        meta["hint"] = _smtp_hint("", detail)
        return False, detail, meta
    finally:
        if server is not None:
            try:
                server.close()
            except Exception:  # noqa: BLE001
                pass


def sign_dingtalk(secret, timestamp_ms=None):
    """钉钉加签：HMAC-SHA256(key=secret, msg=timestamp+"\\n"+secret) → Base64。返回 (timestamp, sign)。"""
    ts = str(timestamp_ms if timestamp_ms is not None else int(time.time() * 1000))
    digest = hmac.new(secret.encode("utf-8"), f"{ts}\n{secret}".encode("utf-8"), hashlib.sha256).digest()
    return ts, base64.b64encode(digest).decode("utf-8")


def sign_feishu(secret, timestamp_s=None):
    """飞书签名校验：HMAC-SHA256(key=timestamp+"\\n"+secret, msg=空) → Base64。返回 (timestamp, sign)。"""
    ts = str(timestamp_s if timestamp_s is not None else int(time.time()))
    digest = hmac.new(f"{ts}\n{secret}".encode("utf-8"), b"", hashlib.sha256).digest()
    return ts, base64.b64encode(digest).decode("utf-8")


def _append_query(url, **params):
    sep = "&" if urllib.parse.urlsplit(url).query else "?"
    return url + sep + urllib.parse.urlencode(params)


_MAX_RESPONSE_BYTES = 256 * 1024


def _origin(url):
    parts = urllib.parse.urlsplit(str(url or ""))
    try:
        port = parts.port
    except ValueError:
        port = None
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    default = 443 if parts.scheme.lower() == "https" else 80
    return f"{parts.scheme.lower()}://{host}" + (f":{port}" if port and port != default else "")


def _same_origin(a, b):
    try:
        pa, pb = urllib.parse.urlsplit(a), urllib.parse.urlsplit(b)
        return (pa.scheme.lower(), (pa.hostname or "").lower(), pa.port or (443 if pa.scheme.lower() == "https" else 80)) == \
               (pb.scheme.lower(), (pb.hostname or "").lower(), pb.port or (443 if pb.scheme.lower() == "https" else 80))
    except (ValueError, TypeError):
        return False


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    """通用 Webhook 最多三次同源重定向，方法、请求体与 Authorization 不跨源。"""

    max_redirections = 3
    max_repeats = 3

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _same_origin(req.full_url, newurl):
            raise urllib.error.HTTPError(req.full_url, code, "已拒绝跨源重定向", headers, fp)
        ok, reason = check_webhook_url("webhook", newurl)
        if not ok:
            raise urllib.error.HTTPError(req.full_url, code, reason, headers, fp)
        return urllib.request.Request(
            newurl, data=req.data, headers=dict(req.header_items()),
            origin_req_host=req.origin_req_host, unverifiable=True, method=req.get_method(),
        )


def _webhook_opener():
    """不注册 File/FTP/Data 等 handler；仅通用 Webhook 使用此受限 opener。"""
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.HTTPDefaultErrorHandler(),
        _SameOriginRedirectHandler(),
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


def _read_response(resp):
    if getattr(resp, "fp", True) is None:
        return "", False
    raw_bytes = resp.read(_MAX_RESPONSE_BYTES + 1)
    truncated = len(raw_bytes) > _MAX_RESPONSE_BYTES
    if truncated:
        raw_bytes = raw_bytes[:_MAX_RESPONSE_BYTES]
    return raw_bytes.decode("utf-8", errors="replace"), truncated


def _http_json(url, payload=None, headers=None, method=None, echo_response=True):
    """发起一次 HTTP JSON 请求，返回 (ok, parsed, meta)。meta 已脱敏。"""
    meta = _blank_meta()
    data = None
    hdrs = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json; charset=utf-8")
    verb = method or ("POST" if payload is not None else "GET")
    log_url = url if echo_response else _origin(url)
    meta["request_info"] = _sanitize(f"{verb} {log_url}")
    if payload is not None:
        meta["request_info"] += " | body " + _sanitize(json.dumps(payload, ensure_ascii=False)[:400])
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(url, data=data, headers=hdrs, method=verb)
        if echo_response:
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                meta["http_status"] = resp.status
                raw, truncated = _read_response(resp)
                meta["response_info"] = _sanitize(raw[:600]) + ("（响应已截断）" if truncated else "")
                try:
                    parsed = json.loads(raw) if raw else {}
                except ValueError:
                    parsed = {"raw": raw[:400]}
                meta["error_code"] = _extract_code(parsed)
                meta["duration_ms"] = int((time.monotonic() - t0) * 1000)
                return True, parsed, meta
        else:
            with _webhook_opener().open(req, timeout=_TIMEOUT) as resp:
                meta["http_status"] = resp.status
                raw, truncated = _read_response(resp)
                meta["response_info"] = f"HTTP {resp.status}（响应内容不回显" + ("，已截断）" if truncated else "）")
                try:
                    parsed = json.loads(raw) if raw else {}
                except ValueError:
                    parsed = {}
                meta["duration_ms"] = int((time.monotonic() - t0) * 1000)
                return True, parsed, meta
    except urllib.error.HTTPError as e:
        meta["http_status"] = e.code
        raw, truncated = _read_response(e)
        if echo_response:
            meta["response_info"] = _sanitize(raw[:600]) + ("（响应已截断）" if truncated else "")
            try:
                parsed = json.loads(raw) if raw else {}
                meta["error_code"] = _extract_code(parsed)
            except ValueError:
                parsed = {}
            detail = f"HTTP {e.code}: {meta['response_info'][:300]}"
        else:
            meta["response_info"] = f"HTTP {e.code}（响应内容不回显" + ("，已截断）" if truncated else "）")
            detail = f"HTTP {e.code}（响应内容不回显）"
        meta["duration_ms"] = int((time.monotonic() - t0) * 1000)
        meta["hint"] = _hint_for(meta["error_code"], detail)
        return False, detail, meta
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
        if echo_response:
            detail = f"{type(e).__name__}: {e}"
            meta["response_info"] = _sanitize(detail[:400])
        else:
            detail = f"{type(e).__name__}: 请求失败（通用 Webhook 不记录目标路径或响应）"
            meta["response_info"] = detail
        meta["duration_ms"] = int((time.monotonic() - t0) * 1000)
        meta["hint"] = _hint_for("", detail)
        return False, detail, meta


def _compose_text(title, body):
    return f"{title}\n{body}" if body else str(title)


def _prepare_url(ctype, channel, cfg):
    """校验 Webhook 地址；不合格返回 (None, err_detail, meta)。"""
    meta = _blank_meta()
    url = str(cfg.get("webhook") or "").strip()
    ok, reason = check_webhook_url(ctype, url)
    if not ok:
        meta["response_info"] = reason
        meta["hint"] = "在「推送渠道」中粘贴机器人给出的完整 Webhook 地址（不要填错域名或漏掉路径）"
        return None, reason, meta
    return url, "", meta


_FEISHU_LEAD_RE = re.compile(r"^\*\*[^*\n]+\*\*")
_FEISHU_KV_RE = re.compile(r"^(.+?)[：:]\s*(.+)$")
_FEISHU_BULLET_RE = re.compile(r"^[-*]\s+(.+)$")


def _feishu_plain(text):
    """note 的 plain_text 不解析 markdown，去掉常见标记但保留文字。"""
    return str(text or "").replace("**", "").replace("`", "").strip()


def _feishu_note(text):
    return {
        "tag": "note",
        "elements": [{"tag": "plain_text", "content": _feishu_plain(text)[:500]}],
    }


def _feishu_field(item):
    """把 '- k：v' 的条目体解析为 field；非键值返回 None。"""
    m = _FEISHU_KV_RE.match(item)
    if not m:
        return None
    key = m.group(1).strip()
    if key.startswith("**") and key.endswith("**") and len(key) >= 4:
        key = key[2:-2].strip()
    value = m.group(2).strip()
    if not key or not value:
        return None
    is_short = len(key) <= 10 and len(value) <= 22
    return {
        "is_short": is_short,
        "text": {"tag": "lark_md", "content": f"**{key}**\n{value}"},
    }


def _feishu_blocks(body):
    """把正文解析为旧版飞书通用元素（div/fields、div/lark_md、hr、note）。"""
    raw = str(body or "")[:4000]
    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lead_idx = None
    for i, ln in enumerate(lines):
        if ln.strip():
            if _FEISHU_LEAD_RE.match(ln.strip()):
                lead_idx = i
            break

    blocks = []
    fields_buf, bullets_buf, quote_buf, para_buf = [], [], [], []

    def flush_fields():
        if fields_buf:
            blocks.append({"kind": "fields", "fields": list(fields_buf)})
            fields_buf.clear()

    def flush_bullets():
        if bullets_buf:
            blocks.append({"kind": "bullets", "items": list(bullets_buf)})
            bullets_buf.clear()

    def flush_quote():
        if quote_buf:
            blocks.append({"kind": "quote", "lines": list(quote_buf)})
            quote_buf.clear()

    def flush_para():
        if para_buf:
            blocks.append({"kind": "p", "lines": list(para_buf)})
            para_buf.clear()

    def flush_all():
        flush_fields()
        flush_bullets()
        flush_quote()
        flush_para()

    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s:
            flush_all()
            continue
        if i == lead_idx:
            flush_all()
            blocks.append({"kind": "lead", "content": ln})
            continue
        if s.startswith(">"):
            flush_fields()
            flush_bullets()
            flush_para()
            q = re.sub(r"^>\s?", "", s)
            quote_buf.append(_feishu_plain(q))
            continue
        bm = _FEISHU_BULLET_RE.match(s)
        if bm:
            flush_quote()
            flush_para()
            item = bm.group(1).strip()
            fld = _feishu_field(item)
            if fld is not None:
                flush_bullets()
                fields_buf.append(fld)
            else:
                flush_fields()
                bullets_buf.append(item)
            continue
        flush_fields()
        flush_bullets()
        flush_quote()
        para_buf.append(ln)
    flush_all()

    elements = []
    for idx, blk in enumerate(blocks):
        kind = blk["kind"]
        if kind == "lead":
            elements.append({"tag": "div", "text": {"tag": "lark_md", "content": blk["content"]}})
        elif kind == "fields":
            elements.append({"tag": "div", "fields": blk["fields"]})
        elif kind == "bullets":
            content = "\n".join("• " + item for item in blk["items"])
            elements.append({"tag": "div", "text": {"tag": "lark_md", "content": content}})
        elif kind == "quote":
            elements.append(_feishu_note("\n".join(blk["lines"])))
        elif kind == "p":
            text = "\n".join(blk["lines"]).strip()
            is_footer = (
                idx == len(blocks) - 1 and len(text) <= 60
                and (text.startswith(("来自", "——", "—")) or "小纸鹤" in text)
            )
            if is_footer:
                if elements:
                    elements.append({"tag": "hr"})
                elements.append(_feishu_note(text))
            else:
                elements.append({
                    "tag": "div",
                    "text": {"tag": "lark_md", "content": "\n".join(blk["lines"])},
                })

    if not elements:
        return [{"tag": "div", "text": {"tag": "lark_md", "content": raw}}]
    return elements


def build_feishu_card(title, body, accent="blue") -> dict:
    """构造飞书 interactive 卡片的 card 字典（不含 msg_type 与签名）。"""
    theme = accent if isinstance(accent, str) and accent in FEISHU_ACCENTS else "blue"
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": str(title or "小纸鹤提醒")[:120]},
            "template": theme,
        },
        "elements": _feishu_blocks(body),
    }


def _send_feishu(channel, cfg, title, body, dedupe_key, fmt="text", accent="blue"):
    url, err, meta = _prepare_url("feishu", channel, cfg)
    if err:
        return False, err, meta
    if fmt == "card":
        payload = {"msg_type": "interactive", "card": build_feishu_card(title, body, accent)}
    else:
        payload = {"msg_type": "text", "content": {"text": _compose_text(title, body)}}
    if cfg.get("secret"):
        ts, sign = sign_feishu(cfg["secret"])
        payload["timestamp"] = ts
        payload["sign"] = sign
    ok, res, meta = _http_json(url, payload)
    if not ok:
        return False, res, meta
    code = res.get("code", res.get("StatusCode")) if isinstance(res, dict) else None
    if code not in (0, "0", None):
        msg = f"code={res.get('code', code)} msg={res.get('msg') or res.get('StatusMessage') or ''}".strip()
        meta["error_code"] = _extract_code(res) or str(code)
        meta["hint"] = _hint_for(meta["error_code"], msg)
        return False, msg, meta
    return True, "投递成功", meta


def build_dingtalk_markdown(title, body) -> str:
    """钉钉 Markdown 正文整理：加粗标题置顶、硬换行两空格、统一无序列表、去反引号、制表线、5000 字截断。

    钉钉 markdown.title 只用于会话列表预览，正文必须自带标题；不转义 HTML、保留行内 Markdown 样式。
    """
    t = re.sub(r"[\r\n]+", " ", "" if title is None else str(title)).replace("`", "").strip()[:100] or "小纸鹤提醒"
    head = f"**{t}**"
    raw_body = str(body or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw_body.strip():
        return head
    out_lines = []
    for raw in raw_body.split("\n"):
        s = raw.strip()
        if not s:
            out_lines.append("")
            continue
        s = s.replace("`", "")
        if _MD_HR_RE.fullmatch(s):
            out_lines.append("────────")
        else:
            um = re.match(r"^[*-]\s+(.*)$", s)
            if um:
                s = "- " + um.group(1)
            out_lines.append(s)
    while out_lines and not out_lines[0]:
        out_lines.pop(0)
    text = head + "\n\n" + "\n".join(line + "  " if line else "" for line in out_lines)
    return text[:5000].rstrip()


def _send_dingtalk(channel, cfg, title, body, dedupe_key, fmt="text", accent="blue"):
    url, err, meta = _prepare_url("dingtalk", channel, cfg)
    if err:
        return False, err, meta
    if cfg.get("secret"):
        ts, sign = sign_dingtalk(cfg["secret"])
        url = _append_query(url, timestamp=ts, sign=sign)
    if fmt == "card":
        payload = {"msgtype": "markdown", "markdown": {
            "title": str(title or "小纸鹤提醒")[:100],
            "text": build_dingtalk_markdown(title, body),
        }}
    else:
        payload = {"msgtype": "text", "text": {"content": _compose_text(title, body)}}
    ok, res, meta = _http_json(url, payload)
    if not ok:
        return False, res, meta
    errcode = res.get("errcode", 0) if isinstance(res, dict) else 0
    if errcode not in (0, "0", None):
        msg = f"errcode={errcode} errmsg={res.get('errmsg', '')}".strip()
        meta["error_code"] = str(errcode)
        meta["hint"] = _hint_for(str(errcode), msg)
        return False, msg, meta
    return True, "投递成功", meta


def _send_webhook(channel, cfg, title, body, dedupe_key, fmt="text", accent="blue"):
    url = str(cfg.get("url") or "").strip()
    ok_url, reason = check_webhook_url("webhook", url)
    if not ok_url:
        meta = _blank_meta()
        meta["response_info"] = reason
        return False, reason, meta
    headers = {}
    if cfg.get("secret"):
        headers["Authorization"] = f"Bearer {cfg['secret']}"
    payload = {
        "title": title,
        "text": _compose_text(title, body),
        "content": _compose_text(title, body),
        "msgtype": "markdown" if fmt == "card" else "text",
    }
    if fmt == "card":
        payload["markdown"] = body
    if dedupe_key:
        payload["dedupe_key"] = dedupe_key
    ok, res, meta = _http_json(url, payload, headers, echo_response=False)
    if not ok:
        return False, res, meta
    if isinstance(res, dict) and (res.get("code") not in (0, "0", None) or res.get("errcode") not in (0, "0", None)):
        code = _extract_code(res) or "未知"
        msg = f"Webhook 返回业务错误（code={code}；响应内容不回显）"
        meta["error_code"] = _extract_code(res)
        meta["hint"] = _hint_for(meta["error_code"], msg)
        return False, msg, meta
    return True, "投递成功", meta


def build_email(from_addr, from_name, recipients, subject, text_body, html_body=None):
    """构造 EmailMessage（纯文本 + 可选 HTML 替代版本），邮件渠道与未来寄语共用。"""
    mail = EmailMessage()
    mail["Subject"] = re.sub(r"[\r\n]+", " ", str(subject or "小纸鹤提醒"))[:200]
    clean_from_name = re.sub(r"[\r\n]+", " ", str(from_name or "小纸鹤")).strip() or "小纸鹤"
    mail["From"] = formataddr((clean_from_name, from_addr))
    mail["To"] = ", ".join(recipients)
    mail["Date"] = formatdate(localtime=True)
    domain = from_addr.split("@")[-1] if "@" in from_addr else None
    try:
        mail["Message-ID"] = make_msgid(domain=domain)
    except Exception:  # noqa: BLE001
        pass
    mail.set_content(str(text_body or ""))
    if html_body:
        mail.add_alternative(html_body, subtype="html")
    return mail


def _send_email(channel, cfg, title, body, dedupe_key, fmt="text", accent="blue"):
    meta = _blank_meta()
    to_raw = str(cfg.get("to") or "")
    recipients = [x.strip() for x in re.split(r"[,;\s]+", to_raw) if x.strip()]
    if not recipients:
        msg = "未填写收件人邮箱"
        meta["response_info"] = msg
        meta["hint"] = "在渠道编辑里填写收件人邮箱（多个用逗号分隔）"
        return False, msg, meta
    bad = [r for r in recipients if not valid_email(r)]
    if bad:
        msg = "收件人邮箱格式不正确：" + ", ".join(bad[:3])
        meta["response_info"] = msg
        meta["hint"] = "收件人请填写完整邮箱地址，例如 name@example.com"
        return False, msg, meta
    smtp_cfg = secrets.smtp_get()
    missing = secrets.smtp_missing()
    if missing:
        labels = ", ".join(secrets.SMTP_LABELS.get(k, k) for k in missing)
        msg = f"发件邮箱（SMTP）配置不完整，缺少：{labels}"
        meta["response_info"] = msg
        meta["hint"] = "在「推送设置 → 发件邮箱（SMTP）」里补全并保存后再试"
        return False, msg, meta
    from_addr = str(smtp_cfg.get("from_addr") or "").strip()
    from_name = str(smtp_cfg.get("from_name") or "").strip() or "小纸鹤"
    mail = build_email(
        from_addr, from_name, recipients,
        str(title or "小纸鹤提醒")[:200], str(body or ""),
        _email_html(title, body, accent) if fmt == "card" else None,
    )
    return send_smtp(smtp_cfg, recipients, mail)


def _missing_config_meta(channel, ctype, missing):
    meta = _blank_meta()
    labels = secrets.LABELS_BY_TYPE.get(ctype, {})
    names = ", ".join(labels.get(k, k) for k in missing)
    msg = f"渠道「{channel['name']}」配置不完整，缺少：{names}"
    meta["response_info"] = msg
    meta["hint"] = "在「推送设置」中补全后点「测试」验证"
    return False, msg, meta


def _smtp_missing_meta(missing):
    meta = _blank_meta()
    labels = ", ".join(secrets.SMTP_LABELS.get(k, k) for k in missing)
    msg = f"发件邮箱（SMTP）配置不完整，缺少：{labels}"
    meta["response_info"] = msg
    meta["hint"] = "在「推送设置 → 发件邮箱（SMTP）」里补全并保存后再试"
    return False, msg, meta


def _dispatch(channel, cfg, title, body, dedupe_key="", fmt="text", accent="blue"):
    handlers = {
        "feishu": _send_feishu,
        "dingtalk": _send_dingtalk,
        "webhook": _send_webhook,
        "email": _send_email,
    }
    return handlers[channel["type"]](channel, cfg, title, body, dedupe_key, fmt=fmt, accent=accent)


def send(channel, title, body, dedupe_key="", fmt="text", accent="blue"):
    """统一推送入口。channel 为 channels 表的一行 dict。
    返回 (ok, detail, meta)。fmt=text 纯文本 / fmt=card 卡片（飞书交互卡片、钉钉 Markdown、HTML 邮件）。
    """
    ctype = channel["type"]
    cfg = secrets.get(channel["id"])
    missing = secrets.missing_fields(channel["id"], ctype)
    if missing:
        return _missing_config_meta(channel, ctype, missing)
    if ctype == "email":
        smtp_missing = secrets.smtp_missing()
        if smtp_missing:
            return _smtp_missing_meta(smtp_missing)
    return _dispatch(channel, cfg, title, body, dedupe_key, fmt=fmt, accent=accent)


def send_draft(channel, draft_cfg, title, body, dedupe_key="", fmt="text", accent="blue"):
    """用内存中的草稿凭据发送测试消息：不读写渠道凭据 secrets 缓存/文件（全局 SMTP 配置仍只读查询）。"""
    cfg = dict(draft_cfg or {})
    ctype = channel["type"]
    missing = [k for k in secrets.REQUIRED_BY_TYPE.get(ctype, ()) if not cfg.get(k)]
    if missing:
        return _missing_config_meta(channel, ctype, missing)
    if ctype == "email":
        smtp_missing = secrets.smtp_missing()
        if smtp_missing:
            return _smtp_missing_meta(smtp_missing)
    return _dispatch(channel, cfg, title, body, dedupe_key, fmt=fmt, accent=accent)


def invalidate_token(channel_id, channel_type):
    """保留接口：Webhook 模式无需缓存 token。"""
    return None
