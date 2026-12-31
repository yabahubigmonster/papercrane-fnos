"""用户注册 / 登录 / 会话与飞牛免登录（纯标准库）。

两种可信身份来源（严格按优先级，绝不信任客户端自报 user_id）：
1. 飞牛统一网关：请求带网关注入的 X-Trim-Userid（仅在 SOCKET_PATH 模式或显式模拟开关下信任），
   校验通过后按 trim_uid 自动建立 / 匹配应用账号，免登录、自动隔离数据；X-Trim-Isadmin 同步管理员标记。
2. 本地账号：用户名 + PBKDF2-SHA256 密码哈希，HttpOnly 会话 Cookie（会话令牌只存 SHA-256 哈希，不落明文）。

数据归属与「主空间」规则：
- 首个管理员（或升级后首位登录的管理员）绑定主空间：沿用 DATA_DIR/reminders.db 与原 secrets.json，
  因此从旧版升级数据零搬迁、调度器不间断；在归属确定前，调度器继续直接运行主空间。
- 其他所有账号各自使用 DATA_DIR/tenants/<user_id>/reminders.db 与 secrets.d/<user_id>.json，
  数据库、Webhook/加签、多份 SMTP 密码、未来寄语解密密钥全部物理分开。
"""

import hashlib
import hmac
import os
import re
import secrets as pysecrets
import sqlite3
import threading
import time
import urllib.parse
from datetime import datetime

_LOCK = threading.RLock()
_CONN = None
_DATA_DIR = None
_SECRETS_FILE = None
_AUTH_DB_PATH = None

SESSION_COOKIE = "pc_session"
SESSION_TTL = 7 * 24 * 3600
PBKDF2_ITERATIONS = 160000

AUTH_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL COLLATE NOCASE,
    display_name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL DEFAULT '',
    auth_type TEXT NOT NULL DEFAULT 'local',
    trim_uid TEXT NOT NULL DEFAULT '',
    is_admin INTEGER NOT NULL DEFAULT 0,
    disabled INTEGER NOT NULL DEFAULT 0,
    legacy_owner INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_login_at TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username ON users(username COLLATE NOCASE);
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_trim_uid ON users(trim_uid) WHERE trim_uid <> '';

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_exp ON sessions(expires_at);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# 登录防爆破：内存计数（按 来源IP|用户名 维度），连续失败 8 次锁 60 秒
_FAILS = {}
_FAIL_TOUCH = {}
_FAIL_LOCK = threading.Lock()
_FAILS_MAX = 2000
MAX_FAILS = 8
LOCK_SECONDS = 60

_USERNAME_RE = re.compile(r'^[^\s/\\:;"\'<>]{2,32}$')
_TRIM_UID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def _now_iso():
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def init(data_dir, secrets_file=None):
    global _CONN, _DATA_DIR, _SECRETS_FILE, _AUTH_DB_PATH
    with _LOCK:
        _DATA_DIR = data_dir
        _SECRETS_FILE = secrets_file or os.path.join(data_dir, "secrets.json")
        os.makedirs(data_dir, exist_ok=True)
        _AUTH_DB_PATH = os.path.join(data_dir, "auth.db")
        if _CONN is not None:
            try:
                _CONN.close()
            except Exception:
                pass
        _CONN = sqlite3.connect(_AUTH_DB_PATH, check_same_thread=False, timeout=15)
        _CONN.row_factory = sqlite3.Row
        _CONN.execute("PRAGMA journal_mode=WAL")
        _CONN.execute("PRAGMA busy_timeout=10000")
        _CONN.executescript(AUTH_SCHEMA)
        cols = {r["name"] for r in _CONN.execute("PRAGMA table_info(users)").fetchall()}
        if "legacy_owner" not in cols:
            _CONN.execute("ALTER TABLE users ADD COLUMN legacy_owner INTEGER NOT NULL DEFAULT 0")
        for k, v in (("allow_registration", "1"), ("legacy_owner_id", "")):
            if not _CONN.execute("SELECT 1 FROM meta WHERE key=?", (k,)).fetchone():
                _CONN.execute("INSERT INTO meta (key,value) VALUES (?,?)", (k, v))
        _CONN.commit()
    return _CONN


def _require_init():
    if _CONN is None:
        raise RuntimeError("auth not initialized")
    return _CONN


def get_meta(key, default=""):
    c = _require_init()
    with _LOCK:
        row = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default


def set_meta(key, value):
    c = _require_init()
    with _LOCK:
        c.execute("INSERT INTO meta (key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, str(value)))
        c.commit()


def allow_registration():
    return get_meta("allow_registration", "1") == "1"


def legacy_owner_id():
    return get_meta("legacy_owner_id", "")


def root_db_path():
    return os.path.join(_DATA_DIR, "reminders.db")


def tenant_ctx_for_user(user):
    """根据用户行（sqlite3.Row 或 dict）计算其专属空间路径。主空间拥有者用根库与原密钥文件。"""
    uid = user["id"]
    if int(user["legacy_owner"] or 0) or (legacy_owner_id() and legacy_owner_id() == uid):
        return {"key": uid, "db_path": root_db_path(), "secrets_path": _SECRETS_FILE, "is_root": True}
    sub = os.path.join(_DATA_DIR, "tenants", uid)
    sec_dir = os.path.join(os.path.dirname(os.path.abspath(_SECRETS_FILE)), "secrets.d")
    return {
        "key": uid,
        "db_path": os.path.join(sub, "reminders.db"),
        "secrets_path": os.path.join(sec_dir, uid + ".json"),
        "is_root": False,
    }


def legacy_root_ctx():
    return {"key": "_root_legacy", "db_path": root_db_path(), "secrets_path": _SECRETS_FILE, "is_root": True}


def _claim_legacy_if_admin(c, row):
    """首个管理员认领主空间（root reminders.db + 原 secrets.json）。非管理员不能抢走主空间。"""
    if not row or not int(row["is_admin"] or 0):
        return
    owner = get_meta("legacy_owner_id", "")
    if owner:
        return
    set_meta("legacy_owner_id", row["id"])
    with _LOCK:
        c.execute("UPDATE users SET legacy_owner=1 WHERE id=?", (row["id"],))
        c.commit()


def public_user(row):
    if not row:
        return None
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"] or row["username"],
        "is_admin": bool(row["is_admin"]),
        "auth_type": row["auth_type"],
        "trim_bound": bool(row["trim_uid"]),
        "disabled": bool(row["disabled"]),
        "legacy_owner": bool(row["legacy_owner"]),
        "created_at": row["created_at"],
        "last_login_at": row["last_login_at"],
    }


def _hash_password(password):
    salt = pysecrets.token_bytes(16).hex()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def _verify_password(password, stored):
    try:
        algo, iters, salt, expected = str(stored or "").split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), int(iters))
        return hmac.compare_digest(dk.hex(), expected)
    except (ValueError, TypeError):
        return False


def _validate_username(username):
    u = str(username or "").strip()
    if not _USERNAME_RE.match(u):
        raise ValueError("用户名需为 2–32 个字符（可用中文、字母、数字及 _ . - @，不能含空格）")
    return u


def _validate_password(password):
    p = str(password or "")
    if len(p) < 6:
        raise ValueError("密码至少需要 6 位")
    if len(p) > 128:
        raise ValueError("密码不能超过 128 位")
    return p


def _unique_username(c, base):
    base = str(base or "").strip() or "user"
    if not _USERNAME_RE.match(base):
        base = re.sub(r'[\s/\\:;"\'<>]+', "_", base)[:24] or "user"
        if len(base) < 2:
            base = "u_" + base
    cand = base[:32]
    n = 1
    while c.execute("SELECT 1 FROM users WHERE username=? COLLATE NOCASE", (cand,)).fetchone():
        n += 1
        cand = f"{base[:26]}_{n}"
    return cand


def _get_user_by_id(user_id):
    c = _require_init()
    with _LOCK:
        return c.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()


def get_user(user_id):
    return _get_user_by_id(user_id)


# ---------- 会话 ----------


def _token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(user_id):
    c = _require_init()
    token = pysecrets.token_urlsafe(32)
    now = time.time()
    with _LOCK:
        c.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        c.execute("INSERT INTO sessions (token_hash,user_id,created_at,expires_at) VALUES (?,?,?,?)",
                  (_token_hash(token), user_id, now, now + SESSION_TTL))
        c.commit()
    return token


def session_user(token):
    if not token:
        return None
    c = _require_init()
    th = _token_hash(token)
    now = time.time()
    with _LOCK:
        row = c.execute(
            "SELECT u.*, s.expires_at AS sess_exp FROM sessions s JOIN users u ON u.id=s.user_id "
            "WHERE s.token_hash=?", (th,),
        ).fetchone()
        if not row or row["sess_exp"] <= now or row["disabled"]:
            if row and row["sess_exp"] <= now:
                c.execute("DELETE FROM sessions WHERE token_hash=?", (th,))
                c.commit()
            return None
        if row["sess_exp"] - now < SESSION_TTL / 2:
            c.execute("UPDATE sessions SET expires_at=? WHERE token_hash=?", (now + SESSION_TTL, th))
            c.commit()
        return _get_user_by_id(row["id"])


def delete_session(token):
    if not token:
        return
    with _LOCK:
        c = _require_init()
        c.execute("DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),))
        c.commit()


def delete_user_sessions_except(user_id, keep_token=None):
    keep_hash = _token_hash(keep_token) if keep_token else ""
    with _LOCK:
        c = _require_init()
        c.execute("DELETE FROM sessions WHERE user_id=? AND token_hash<>?", (user_id, keep_hash))
        c.commit()


# ---------- 飞牛免登录 ----------


def gateway_login(trim_uid, username, is_admin):
    """网关注入的可信身份 -> (user_row, tenant_ctx)。账号停用抛 PermissionError。"""
    uid = str(trim_uid or "").strip()
    if not _TRIM_UID_RE.match(uid):
        raise ValueError("网关用户标识不合法")
    raw_uname = str(username or "").strip()
    uname = (urllib.parse.unquote(raw_uname) if "%" in raw_uname else raw_uname).strip() or f"nas_{uid}"
    is_adm = 1 if is_admin else 0
    c = _require_init()
    now = _now_iso()
    with _LOCK:
        row = c.execute("SELECT * FROM users WHERE trim_uid=?", (uid,)).fetchone()
        if row is None:
            local_name = _unique_username(c, uname)
            user_id = "u_" + pysecrets.token_hex(6)
            c.execute(
                "INSERT INTO users (id,username,display_name,password_hash,auth_type,trim_uid,is_admin,created_at,last_login_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (user_id, local_name, uname[:40], "", "trim", uid, is_adm, now, now),
            )
            c.commit()
            row = c.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            _claim_legacy_if_admin(c, row)
            row = _get_user_by_id(user_id)
        else:
            c.execute("UPDATE users SET is_admin=?, display_name=?, last_login_at=? WHERE id=?",
                      (is_adm, uname[:40], now, row["id"]))
            c.commit()
            row = _get_user_by_id(row["id"])
    if row["disabled"]:
        raise PermissionError("该账号已被管理员停用，请联系管理员")
    # 确保主空间标记最新（比如首次以非管理员进入后，之后成为管理员可认领仍无主的主空间）
    _claim_legacy_if_admin(c, row)
    row = _get_user_by_id(row["id"])
    return row, tenant_ctx_for_user(row)


# ---------- 本地注册 / 登录 ----------


def has_users():
    c = _require_init()
    with _LOCK:
        return c.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"] > 0


def user_count():
    c = _require_init()
    with _LOCK:
        return c.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]


def register_local(username, password, display_name=""):
    u = _validate_username(username)
    p = _validate_password(password)
    c = _require_init()
    with _LOCK:
        total = user_count()
        if total > 0 and not allow_registration():
            raise PermissionError("管理员已关闭开放注册，请使用已有账号登录或联系管理员创建")
        if c.execute("SELECT 1 FROM users WHERE username=? COLLATE NOCASE", (u,)).fetchone():
            raise ValueError("该用户名已被注册")
        is_adm = 1 if total == 0 else 0
        user_id = "u_" + pysecrets.token_hex(6)
        now = _now_iso()
        c.execute(
            "INSERT INTO users (id,username,display_name,password_hash,auth_type,trim_uid,is_admin,created_at,last_login_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (user_id, u, str(display_name or "").strip()[:40] or u, _hash_password(p), "local", "", is_adm, now, now),
        )
        c.commit()
        row = _get_user_by_id(user_id)
        _claim_legacy_if_admin(c, row)
        row = _get_user_by_id(user_id)
    token = create_session(user_id)
    return row, token, tenant_ctx_for_user(row)


def _prune_fails(now):
    """在锁内清理冷却已结束的锁定条目，并给内存表设置硬上限（未到锁定的失败计数保留）。"""
    for key, (_cnt, until) in list(_FAILS.items()):
        if until and until <= now:
            _FAILS.pop(key, None)
            _FAIL_TOUCH.pop(key, None)
    if len(_FAILS) > _FAILS_MAX:
        oldest = sorted(_FAILS, key=lambda k: _FAIL_TOUCH.get(k, 0.0))
        for key in oldest[:len(_FAILS) - _FAILS_MAX]:
            _FAILS.pop(key, None)
            _FAIL_TOUCH.pop(key, None)


def _check_rate(key):
    with _FAIL_LOCK:
        now = time.time()
        if len(_FAILS) > _FAILS_MAX:
            _prune_fails(now)
        cnt, until = _FAILS.get(key, (0, 0.0))
        if until > now:
            raise PermissionError(f"尝试次数过多，请 {int(until - now) + 1} 秒后再试")
        if until and until <= now:
            _FAILS.pop(key, None)
            _FAIL_TOUCH.pop(key, None)


def _record_fail(key):
    with _FAIL_LOCK:
        now = time.time()
        _prune_fails(now)
        cnt, until = _FAILS.get(key, (0, 0.0))
        if until and until <= now:
            cnt = 0
        cnt += 1
        _FAILS[key] = (cnt, now + LOCK_SECONDS if cnt >= MAX_FAILS else 0.0)
        _FAIL_TOUCH[key] = now
        if len(_FAILS) > _FAILS_MAX:
            _prune_fails(now)


def _clear_fails(key):
    with _FAIL_LOCK:
        _FAILS.pop(key, None)
        _FAIL_TOUCH.pop(key, None)


def login_local(username, password, client_ip=""):
    key = f"{client_ip}|{str(username or '').strip().lower()}"
    _check_rate(key)
    c = _require_init()
    u = str(username or "").strip()
    with _LOCK:
        row = c.execute("SELECT * FROM users WHERE username=? COLLATE NOCASE", (u,)).fetchone()
    ok = bool(row and row["password_hash"] and _verify_password(str(password or ""), row["password_hash"]))
    if not ok:
        _record_fail(key)
        raise ValueError("用户名或密码不正确")
    if row["disabled"]:
        raise PermissionError("该账号已被管理员停用")
    _clear_fails(key)
    with _LOCK:
        c.execute("UPDATE users SET last_login_at=? WHERE id=?", (_now_iso(), row["id"]))
        c.commit()
    row = _get_user_by_id(row["id"])
    _claim_legacy_if_admin(c, row)
    row = _get_user_by_id(row["id"])
    token = create_session(row["id"])
    return row, token, tenant_ctx_for_user(row)


def change_password(user, old_password, new_password, keep_token=None):
    p = _validate_password(new_password)
    user = _get_user_by_id(user["id"])
    if not user or not user["password_hash"]:
        raise ValueError("当前账号使用飞牛免登录，密码由飞牛系统管理，无需在应用内修改")
    if not _verify_password(str(old_password or ""), user["password_hash"]):
        raise ValueError("原密码不正确")
    c = _require_init()
    with _LOCK:
        c.execute("UPDATE users SET password_hash=? WHERE id=?", (_hash_password(p), user["id"]))
        c.commit()
    delete_user_sessions_except(user["id"], keep_token)


# ---------- 管理员用户管理 ----------


def list_users():
    c = _require_init()
    with _LOCK:
        rows = c.execute(
            "SELECT u.*, (SELECT COUNT(*) FROM sessions s WHERE s.user_id=u.id AND s.expires_at>?) AS active_sessions "
            "FROM users u ORDER BY u.is_admin DESC, u.created_at, u.username", (time.time(),),
        ).fetchall()
    out = []
    for r in rows:
        d = public_user(r)
        d["active_sessions"] = r["active_sessions"]
        out.append(d)
    return out


def _active_admin_count(exclude_id=""):
    c = _require_init()
    return c.execute("SELECT COUNT(*) AS n FROM users WHERE is_admin=1 AND disabled=0 AND id<>?", (exclude_id,)).fetchone()["n"]


def admin_update_user(target_id, data, actor):
    target_id = str(target_id or "")
    with _LOCK:
        c = _require_init()
        row = c.execute("SELECT * FROM users WHERE id=?", (target_id,)).fetchone()
        if not row:
            raise ValueError("用户不存在")
        new_disabled = int(bool(data["disabled"])) if "disabled" in data else int(row["disabled"])
        new_admin = int(bool(data["is_admin"])) if "is_admin" in data else int(row["is_admin"])
        new_pw = str(data.get("reset_password") or "")
        if new_pw:
            if row["auth_type"] != "local":
                raise ValueError("飞牛免登录账号的密码请在飞牛系统中修改")
            new_pw = _validate_password(new_pw)
        if target_id == actor["id"] and new_disabled:
            raise ValueError("不能停用自己当前登录的账号")
        if (row["is_admin"] and not row["disabled"]) and (not new_admin or new_disabled) and _active_admin_count(target_id) == 0:
            raise ValueError("至少需要保留一个可用的管理员账号")
        c.execute("UPDATE users SET disabled=?, is_admin=? WHERE id=?", (new_disabled, new_admin, target_id))
        if new_pw:
            c.execute("UPDATE users SET password_hash=? WHERE id=?", (_hash_password(new_pw), target_id))
            c.execute("DELETE FROM sessions WHERE user_id=?", (target_id,))
        elif new_disabled:
            c.execute("DELETE FROM sessions WHERE user_id=?", (target_id,))
        c.commit()
    return public_user(_get_user_by_id(target_id))


def iter_active_contexts():
    """供后台调度器遍历所有需要投递提醒的用户空间；按 db_path 去重。"""
    seen = set()
    out = []
    # 1. 主空间（归属确定前也持续运行，保证升级后未打开页面时提醒不中断）
    root_ctx = legacy_root_ctx()
    if os.path.isfile(root_ctx["db_path"]):
        seen.add(os.path.abspath(root_ctx["db_path"]))
        out.append(root_ctx)
    c = _require_init()
    with _LOCK:
        rows = c.execute("SELECT * FROM users WHERE disabled=0 ORDER BY created_at, id").fetchall()
    for r in rows:
        ctx = tenant_ctx_for_user(r)
        norm = os.path.abspath(ctx["db_path"])
        if norm in seen:
            continue
        # 非主空间只调度已经初始化过（登录过/注册过）的用户目录，避免凭空生成一堆空库
        if not ctx["is_root"] and not os.path.isfile(ctx["db_path"]) and not r["last_login_at"]:
            continue
        seen.add(norm)
        out.append(ctx)
    return out


def config_public(gateway):
    return {
        "gateway": bool(gateway),
        "allow_registration": allow_registration(),
        "has_accounts": has_users(),
        "session_cookie": SESSION_COOKIE,
    }
