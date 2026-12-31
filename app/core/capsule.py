"""未来寄语：给未来的一封信，写好即封存——不可修改、不可查看，到期由邮箱送达。

隐私模型（自我托管场景下能做到与做不到的，写清楚）：
- 抬头、正文与邮件标题在封存瞬间用随机 256 位密钥加密：ChaCha20 流加密 + HMAC-SHA256 认证
  （Encrypt-then-MAC），数据库里只有密文、认证标签与「承诺指纹」，不存任何明文；
- 解密密钥放在 secrets.json（TRIM_PKGETC，0600），与数据库（TRIM_PKGVAR）分开存放：
  单独拿到数据库文件解不开任何一封信；
- 送达成功后立即删除该密钥：此后连本应用也无法再解出这封信，只有收件邮箱里有；
- 没有任何接口返回已封存寄语的正文 / 标题 / 抬头，也没有修改接口；列表只展示开启时间、
  倒计时、打码收件人与指纹。删除（销毁）是唯一允许的操作；
- 说明：由于应用要在到期时自动解密发信，NAS 上同时拿到数据库与 secrets.json 的人仍可在
  到期前解开——这是自托管「时间锁」的边界；要做到连本机都解不开需依赖第三方时间锁服务。
"""

import base64
import hashlib
import hmac
import json
import os
import re
import struct
from datetime import datetime, timedelta

from . import db, notifier, secrets

MAX_ATTEMPTS = 5
MAX_BODY = 5000
MAX_SALUTATION = 40
DEFAULT_SALUTATION = "致未来的你"
_MASK = 0xFFFFFFFF


def clean_salutation(raw):
    """规范化信件抬头：压掉换行空白、去掉末尾冒号；留空回落到默认「致未来的你」。"""
    s = re.sub(r"\s+", " ", str(raw or "")).strip()
    s = s.rstrip(":： ").strip()
    return s or DEFAULT_SALUTATION


def _fmt(iso):
    s = str(iso or "")
    return s[:16].replace("T", " ") if "T" in s else s


# ---------- ChaCha20（RFC 8439）与信封加密 ----------

def _rotl(v, n):
    return ((v << n) & _MASK) | (v >> (32 - n))


def _quarter(s, a, b, c, d):
    s[a] = (s[a] + s[b]) & _MASK
    s[d] = _rotl(s[d] ^ s[a], 16)
    s[c] = (s[c] + s[d]) & _MASK
    s[b] = _rotl(s[b] ^ s[c], 12)
    s[a] = (s[a] + s[b]) & _MASK
    s[d] = _rotl(s[d] ^ s[a], 8)
    s[c] = (s[c] + s[d]) & _MASK
    s[b] = _rotl(s[b] ^ s[c], 7)


def chacha20_block(key, counter, nonce):
    """ChaCha20 单块密钥流（key 32B、nonce 12B、counter 32 位）。"""
    state = (
        list(struct.unpack("<4I", b"expand 32-byte k"))
        + list(struct.unpack("<8I", key))
        + [counter & _MASK]
        + list(struct.unpack("<3I", nonce))
    )
    work = list(state)
    for _ in range(10):
        _quarter(work, 0, 4, 8, 12)
        _quarter(work, 1, 5, 9, 13)
        _quarter(work, 2, 6, 10, 14)
        _quarter(work, 3, 7, 11, 15)
        _quarter(work, 0, 5, 10, 15)
        _quarter(work, 1, 6, 11, 12)
        _quarter(work, 2, 7, 8, 13)
        _quarter(work, 3, 4, 9, 14)
    out = [(work[i] + state[i]) & _MASK for i in range(16)]
    return struct.pack("<16I", *out)


def chacha20_xor(key, nonce, data):
    """ChaCha20 XOR 加解密（计数器从 1 开始，对应 RFC 8439 常规流加密）。"""
    out = bytearray()
    counter = 1
    for i in range(0, len(data), 64):
        block = chacha20_block(key, counter, nonce)
        chunk = data[i:i + 64]
        out.extend(bytes(b ^ k for b, k in zip(chunk, block)))
        counter += 1
    return bytes(out)


def _subkeys(master):
    enc = hmac.new(master, b"papercrane-capsule-enc", hashlib.sha256).digest()
    mac = hmac.new(master, b"papercrane-capsule-mac", hashlib.sha256).digest()
    return enc, mac


def seal(plain_obj):
    """加密一个可 JSON 序列化对象。返回 (cipher_json, commit_hex, master_key_hex)。"""
    plain = json.dumps(plain_obj, ensure_ascii=False).encode("utf-8")
    master = os.urandom(32)
    enc_key, mac_key = _subkeys(master)
    nonce = os.urandom(12)
    ct = chacha20_xor(enc_key, nonce, plain)
    tag = hmac.new(mac_key, b"tag" + nonce + ct, hashlib.sha256).digest()
    commit = hmac.new(mac_key, b"commit" + plain, hashlib.sha256).hexdigest()
    env = {
        "v": 1,
        "n": base64.b64encode(nonce).decode(),
        "c": base64.b64encode(ct).decode(),
        "t": base64.b64encode(tag).decode(),
    }
    return json.dumps(env, separators=(",", ":")), commit, master.hex()


def open_cipher(cipher_json, key_hex, commit_expected=None):
    """校验认证标签与承诺指纹后解密；任何不符都抛 ValueError。"""
    master = bytes.fromhex(key_hex)
    enc_key, mac_key = _subkeys(master)
    env = json.loads(cipher_json)
    nonce = base64.b64decode(env["n"])
    ct = base64.b64decode(env["c"])
    tag = base64.b64decode(env["t"])
    expect = hmac.new(mac_key, b"tag" + nonce + ct, hashlib.sha256).digest()
    if len(nonce) != 12 or not hmac.compare_digest(tag, expect):
        raise ValueError("认证标签不匹配")
    plain = chacha20_xor(enc_key, nonce, ct)
    commit = hmac.new(mac_key, b"commit" + plain, hashlib.sha256).hexdigest()
    if commit_expected and not hmac.compare_digest(commit, commit_expected):
        raise ValueError("指纹不匹配")
    return json.loads(plain.decode("utf-8"))


# ---------- 寄语展示与创建 ----------

def public_view(row, now=None):
    now = now or datetime.now().astimezone()
    status = row.get("status") or "sealed"
    try:
        deliver_dt = datetime.fromisoformat(row["deliver_at"])
    except (ValueError, KeyError):
        deliver_dt = now
    if deliver_dt.tzinfo is None:
        deliver_dt = deliver_dt.astimezone()
    days = max(0, (deliver_dt.date() - now.date()).days)
    if status == "sent":
        countdown = "已送达"
    elif status == "failed":
        countdown = "投递失败"
    elif deliver_dt <= now:
        countdown = "等待投递"
    elif days >= 1:
        countdown = f"还有 {days} 天"
    else:
        secs = max(0, int((deliver_dt - now).total_seconds()))
        countdown = f"还有 {max(1, (secs + 3599) // 3600)} 小时"
    sender_cfg = secrets.smtp_get()
    return {
        "id": row["id"],
        "recipient_masked": notifier.mask_email(row.get("recipient", "")),
        "smtp_from": str(sender_cfg.get("from_addr") or ""),
        "deliver_at": _fmt(row.get("deliver_at")),
        "deliver_iso": row.get("deliver_at", ""),
        "status": status,
        "attempts": int(row.get("attempts") or 0),
        "last_error": row.get("last_error", "") if status == "failed" else "",
        "created_at": _fmt(row.get("created_at")),
        "sent_at": _fmt(row.get("sent_at")) if row.get("sent_at") else "",
        "fingerprint": str(row.get("commitment", ""))[:12],
        "countdown": countdown,
        "days": days,
        "can_retry": status == "failed",
    }


def list_views():
    return [public_view(r) for r in db.list_capsules()]


def create(payload):
    """封存一封新寄语。返回 (view, error)；之后没有任何读取内容的接口。"""
    payload = payload or {}
    if payload.get("id"):
        return None, "未来寄语一旦封存不可修改"
    recipient = str(payload.get("recipient") or "").strip()
    if not notifier.valid_email(recipient):
        return None, "收件邮箱格式不正确，请填写完整邮箱地址"
    raw = str(payload.get("deliver_at") or "").strip()
    try:
        deliver_dt = datetime.fromisoformat(raw.replace("Z", ""))
    except ValueError:
        return None, "开启时间格式应为 YYYY-MM-DDTHH:MM"
    now = datetime.now().astimezone()
    if deliver_dt.tzinfo is None:
        deliver_dt = deliver_dt.astimezone()
    min_dt = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    if deliver_dt < min_dt:
        return None, "开启时间需晚于当前时间：请选择当前时间的下一个整分钟或更晚"
    if deliver_dt > now + timedelta(days=365 * 100):
        return None, "开启时间过于遥远（最多 100 年）"
    salutation = clean_salutation(payload.get("salutation"))
    if len(salutation) > MAX_SALUTATION:
        return None, f"信件抬头不能超过 {MAX_SALUTATION} 字"
    sender_from = secrets.smtp_get().get("from_addr", "")
    subject = db.clean_inline_text(payload.get("subject"))[:120]
    body = str(payload.get("body") or "").strip()
    if not body:
        return None, "信件正文不能为空"
    if len(body) > MAX_BODY:
        return None, f"信件正文不能超过 {MAX_BODY} 字"

    cipher_json, commit, key_hex = seal({"salutation": salutation, "subject": subject, "body": body})
    cid = db.new_id()
    row = {
        "id": cid,
        "recipient": recipient,
        "deliver_at": deliver_dt.replace(microsecond=0).isoformat(),
        "status": "sealed",
        "attempts": 0,
        "last_error": "",
        "cipher": cipher_json,
        "commitment": commit,
        "created_at": now.replace(microsecond=0).isoformat(),
        "sent_at": None,
    }
    secrets.capsule_key_set(cid, key_hex)
    db.insert_capsule(row)
    db.add_log(
        event="capsule", status="ok", channel_name="未来寄语", channel_type="email",
        detail=f"封存一封未来寄语，约定 {_fmt(row['deliver_at'])} 送达（收件人 {notifier.mask_email(recipient)}，发件 {notifier.mask_email(sender_from)}）",
        extra={"capsule": True, "capsule_id": cid, "fingerprint": commit[:12]},
    )
    return public_view(row, now), None


def delete(cid):
    row = db.list_capsules()
    found = next((r for r in row if r["id"] == cid), None)
    full = db.get_capsule_full(cid)
    if not full:
        return False, "未来寄语不存在"
    db.delete_capsule_row(cid)
    secrets.capsule_key_del(cid)
    status_txt = "已送达的" if (found or {}).get("status") == "sent" else "未送达的"
    db.add_log(event="capsule", status="ok", channel_name="未来寄语", channel_type="email",
               detail=f"销毁了{status_txt}未来寄语记录（指纹 {str(full.get('commitment', ''))[:12]}）",
               extra={"capsule": True, "capsule_id": cid, "fingerprint": str(full.get("commitment", ""))[:12]})
    return True, ""


def retry(cid):
    full = db.get_capsule_full(cid)
    if not full:
        return None, "未来寄语不存在"
    if full.get("status") != "failed":
        return None, "只有投递失败的未来寄语可以重试"
    db.mark_capsule(cid, "sealed", 0, "", None)
    db.add_log(event="capsule", status="ok", channel_name="未来寄语", channel_type="email",
               detail="重新排队投递一封未来寄语",
               extra={"capsule": True, "capsule_id": cid, "fingerprint": str(full.get("commitment", ""))[:12]})
    return public_view(db.get_capsule_full(cid)), None


# ---------- 到期送达 ----------

def _letter_text(created, deliver, body, salutation=DEFAULT_SALUTATION):
    return (
        f"{salutation}：\n\n"
        f"这封信封存于 {created}，约定在今天（{deliver}）交到你手上。\n\n"
        f"{body}\n\n"
        "——\n"
        f"封存于 {created} · 送达于 {deliver}\n"
        "小纸鹤 · 未来寄语\n"
    )


def _deliver_one(row, now=None):
    now = now or datetime.now().astimezone()
    cid = row["id"]
    attempts = int(row.get("attempts") or 0) + 1
    created = _fmt(row.get("created_at"))
    deliver = _fmt(row.get("deliver_at"))

    def fail(detail, hint="", meta=None):
        meta = meta or {}
        status = "failed" if attempts >= MAX_ATTEMPTS else "sealed"
        db.mark_capsule(cid, status, attempts, detail)
        extra = {
            "capsule": True, "capsule_id": cid, "fingerprint": str(row.get("commitment", ""))[:12],
            "attempt": attempts, "max_attempts": MAX_ATTEMPTS,
        }
        if hint:
            extra["hint"] = hint
        db.add_log(
            event="capsule", status="fail", channel_name="未来寄语", channel_type="email",
            detail=f"第 {attempts}/{MAX_ATTEMPTS} 次投递失败：{detail}",
            request_info=meta.get("request_info", ""),
            response_info=meta.get("response_info", detail),
            duration_ms=meta.get("duration_ms"),
            extra=extra,
        )
        return False

    key_hex = secrets.capsule_key_get(cid)
    if not key_hex:
        return fail("找不到解密密钥（secrets.json 可能被清理或未随数据一起迁移），无法送达",
                    "从备份恢复 secrets.json；若已丢失只能销毁后重写一封")
    try:
        data = open_cipher(row["cipher"], key_hex, row["commitment"])
    except Exception as exc:  # noqa: BLE001
        return fail(f"内容完整性校验失败（{type(exc).__name__}）：密文或指纹与封存时不符，已拒绝送达",
                    "数据库可能被改动或密钥不匹配，请检查 NAS 存储完整性")
    subject = db.clean_inline_text(data.get("subject")) or f"来自 {created[:10]} 的一封信"
    body = str(data.get("body") or "")
    salutation = clean_salutation(data.get("salutation"))  # 旧密文没有抬头字段时回落到默认

    smtp_cfg = secrets.smtp_get()
    missing = secrets.smtp_missing()
    if missing:
        labels = ", ".join(secrets.SMTP_LABELS.get(k, k) for k in missing)
        return fail(f"发件邮箱（SMTP）配置不完整，缺少：{labels}",
                    "在「推送设置 → 发件邮箱（SMTP）」补全并保存后，调度器会自动重试")
    mail = notifier.build_email(
        str(smtp_cfg.get("from_addr") or "").strip(), "小纸鹤 · 未来寄语",
        [row["recipient"]], subject,
        _letter_text(created, deliver, body, salutation),
        notifier._email_html(subject, f"{salutation}：\n\n{body}", "violet"),
    )
    ok, detail, meta = notifier.send_smtp(smtp_cfg, [row["recipient"]], mail)
    if not ok:
        return fail(detail, meta.get("hint", ""), meta)

    db.mark_capsule(cid, "sent", attempts, "", db.now_iso())
    secrets.capsule_key_del(cid)  # 送达即删除密钥，之后本应用也无法再解密
    db.add_log(
        event="capsule", status="ok", channel_name="未来寄语", channel_type="email",
        detail=f"未来寄语到期送达（收件人 {notifier.mask_email(row['recipient'])}）",
        request_info=meta.get("request_info", ""),
        response_info=meta.get("response_info", ""),
        duration_ms=meta.get("duration_ms"),
        extra={
            "capsule": True, "capsule_id": cid, "fingerprint": str(row.get("commitment", ""))[:12],
            "attempt": attempts, "max_attempts": MAX_ATTEMPTS,
            "delivered_to": notifier.mask_email(row["recipient"]),
            "smtp_from": smtp_cfg.get("from_addr", ""),
        },
    )
    return True


def deliver_due(now=None):
    """投递已到开启时间的寄语，返回 {"sent": n, "failed": n}。"""
    now = now or datetime.now().astimezone()
    sent = failed = 0
    for row in db.due_capsules(now.replace(microsecond=0).isoformat()):
        try:
            if _deliver_one(row, now):
                sent += 1
            else:
                failed += 1
        except Exception as exc:  # noqa: BLE001
            # 单封坏数据/邮件头/渲染异常只计本次失败，不阻塞同批后续寄语。
            failed += 1
            attempts = int(row.get("attempts") or 0) + 1
            status = "failed" if attempts >= MAX_ATTEMPTS else "sealed"
            last_error = f"{type(exc).__name__}: {exc}"[:500]
            try:
                db.mark_capsule(row["id"], status, attempts, last_error, db.now_iso())
                db.add_log(event="capsule", status="fail", channel_name="未来寄语", channel_type="email",
                           detail=f"未来寄语投递异常：{last_error}",
                           extra={"capsule": True, "capsule_id": row["id"],
                                  "attempt": attempts, "max_attempts": MAX_ATTEMPTS})
            except Exception:  # noqa: BLE001
                # 记录失败不能再次中断整批；下一封仍须继续处理。
                pass
    return {"sent": sent, "failed": failed}
