"""渠道凭据独立存储：按渠道 ID 分开保存，不进数据库、不返回前端明文、不写日志。

本文件在磁盘上是明文 JSON（非加密文件），靠以下方式保护：
独立私有目录（0700）与 0600 文件权限、原子写入 + fsync、接口只返回脱敏状态、日志脱敏。
因此含凭据导出的备份 JSON 同样含明文凭据，用户须妥善保管。

飞书 / 钉钉：Webhook 地址 + 加签（签名校验）密钥；通用 Webhook：URL + 可选 Bearer 密钥；
邮箱渠道只保存收件人地址；全局唯一发件邮箱（SMTP）保存在固定键 `_smtp`。
旧版多份 `smtp_*` 键加载或导入时会自动迁移：首个（若尚无 `_smtp`）作为唯一发件邮箱，
其余移入 `_smtp_archive` 作数据保全，顶层不再保留 `smtp_*` 键。
未来寄语的内容密钥也存本文件（保留键 `_capsules`），与数据库分离——库单独泄露解不开信。

多用户隔离：文件路径按当前租户上下文（tenant.secrets_path()）动态解析；
每个 secrets 文件独立缓存与迁移状态，不同用户的凭据绝不共用内存字典。
"""

import copy
import json
import os
import re
import threading

from . import tenant

_PATH = None
_CACHE = None
_CACHES = {}
_LOADED = set()
_SLOCK = threading.RLock()

FIELDS_BY_TYPE = {
    "feishu": ("webhook", "secret"),
    "dingtalk": ("webhook", "secret"),
    "webhook": ("url", "secret"),
    "email": ("to",),
}
REQUIRED_BY_TYPE = {
    "feishu": ("webhook",),
    "dingtalk": ("webhook",),
    "webhook": ("url",),
    "email": ("to",),
}
LABELS_BY_TYPE = {
    "feishu": {"webhook": "飞书机器人 Webhook 地址", "secret": "签名校验密钥"},
    "dingtalk": {"webhook": "钉钉机器人 Webhook 地址", "secret": "加签密钥"},
    "webhook": {"url": "Webhook URL", "secret": "Bearer 密钥"},
    "email": {"to": "收件人邮箱"},
}

# 发件邮箱（SMTP）：全局单份保存在 `_smtp`；旧多份 `smtp_*` 迁移后余量归档在 `_smtp_archive`
SMTP_KEY = "_smtp"
SMTP_ARCHIVE_KEY = "_smtp_archive"
CAPSULE_KEY = "_capsules"
SMTP_FIELDS = ("host", "port", "security", "username", "password", "from_addr", "from_name")
SMTP_REQUIRED = ("host", "port", "username", "password", "from_addr")
SMTP_LABELS = {
    "host": "SMTP 服务器地址",
    "port": "端口",
    "security": "加密方式",
    "username": "登录账号",
    "password": "密码 / 授权码",
    "from_addr": "发件人地址",
    "from_name": "发件人名称（可选）",
}


def _norm(p):
    return os.path.abspath(p) if p else ""


def _cur_path():
    return tenant.secrets_path() or _PATH


def _read_file(p):
    if not p or not os.path.exists(p):
        return {}
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return _clean_dict(data)
    except (OSError, ValueError):
        pass
    return {}


def _clean_dict(data):
    out = {}
    for k, v in data.items():
        if not isinstance(v, dict):
            continue
        if str(k) == SMTP_ARCHIVE_KEY:
            archive = {}
            for ak, av in v.items():
                if isinstance(av, dict):
                    archive[str(ak)] = {str(kk): str(vv or "") for kk, vv in av.items()}
            out[str(k)] = archive
        else:
            out[str(k)] = {str(kk): str(vv or "") for kk, vv in v.items()}
    return out


def _write_file(p, cache):
    """私有原子写盘：0600 独占创建 tmp + fsync + os.replace，目录尽量 0700；异常清理残留 tmp。"""
    parent = os.path.dirname(os.path.abspath(p))
    os.makedirs(parent, exist_ok=True)
    try:
        os.chmod(parent, 0o700)
    except OSError:
        pass
    tmp = f"{p}.tmp.{os.getpid()}.{os.urandom(4).hex()}"
    fd = None
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        f = os.fdopen(fd, "w", encoding="utf-8")
        fd = None  # 文件描述符已移交 f
        with f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    except BaseException:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


def _migrate_cache_dict(cache):
    """把旧版顶层 `smtp_*` 收敛到单份 `_smtp`，其余移入 `_smtp_archive`（原地修改）。"""
    changed = False
    sender_keys = [k for k in list(cache) if str(k).startswith("smtp_")]
    if sender_keys:
        rest = sender_keys
        if SMTP_KEY not in cache and isinstance(cache.get(sender_keys[0]), dict):
            cache[SMTP_KEY] = {str(kk): str(vv or "") for kk, vv in cache[sender_keys[0]].items()}
            rest = sender_keys[1:]
        if rest:
            archive = cache.get(SMTP_ARCHIVE_KEY)
            if not isinstance(archive, dict):
                archive = {}
                cache[SMTP_ARCHIVE_KEY] = archive
            for key in rest:
                cfg = cache.get(key)
                if isinstance(cfg, dict):
                    clean_cfg = {str(kk): str(vv or "") for kk, vv in cfg.items()}
                    dest = key
                    n = 2
                    while dest in archive and archive[dest] != clean_cfg:
                        dest = f"{key}_{n}"
                        n += 1
                    archive[dest] = clean_cfg
        for key in sender_keys:
            cache.pop(key, None)
        changed = True
    cfg = cache.get(SMTP_KEY)
    if isinstance(cfg, dict) and cfg:
        if not str(cfg.get("username") or "").strip() and str(cfg.get("from_addr") or "").strip():
            cfg["username"] = cfg["from_addr"]
            changed = True
        if not str(cfg.get("security") or "").strip():
            cfg["security"] = "ssl"
            changed = True
    return changed


def ensure_path(path):
    """确保某个 secrets.json 已加载进缓存并完成一次旧 `_smtp` 迁移；返回该路径独立缓存字典。"""
    p = _norm(path)
    if not p:
        return {}
    with _SLOCK:
        if p not in _LOADED:
            cache = _read_file(p)
            _CACHES[p] = cache
            if _migrate_cache_dict(cache):
                _write_file(p, cache)
            _LOADED.add(p)
        return _CACHES[p]


def _cache():
    global _CACHE
    p = _cur_path()
    if not p:
        if _CACHE is None:
            _CACHE = {}
        return _CACHE
    c = ensure_path(p)
    if p == _norm(_PATH):
        _CACHE = c
    return c


def init(path):
    global _PATH, _CACHE
    with _SLOCK:
        _PATH = path
        p = _norm(path)
        if p:
            _CACHES.pop(p, None)
            _LOADED.discard(p)
            _CACHE = ensure_path(p)
        else:
            _CACHE = {}
        return _CACHE


def _persist():
    with _SLOCK:
        p = _cur_path()
        cache = _cache()
        if p:
            _write_file(p, cache)
        if p == _norm(_PATH) or not p:
            globals()["_CACHE"] = cache


def export_all():
    """导出当前用户空间完整凭据字典（仅供用户主动导出备份使用，绝不写日志）。"""
    with _SLOCK:
        return copy.deepcopy(_cache())


def clean_import_data(data):
    """按 import_all 的规则清洗待导入凭据：跳过非 dict 值、空/超长键，字段截断为安全字符串。"""
    if not isinstance(data, dict):
        raise ValueError("备份凭据格式不正确")
    clean = {}
    for k, v in data.items():
        k = str(k or "")
        if not k or len(k) > 128 or not isinstance(v, dict):
            continue
        if k == SMTP_ARCHIVE_KEY:
            archive = {}
            for ak, av in v.items():
                if str(ak) and isinstance(av, dict):
                    archive[str(ak)[:128]] = {str(kk)[:80]: str(vv or "")[:2048] for kk, vv in av.items()}
            clean[k] = archive
        else:
            clean[k] = {str(kk)[:80]: str(vv or "")[:2048] for kk, vv in v.items()}
    return clean


def _merge_import_entry(target, k, v):
    if k in (CAPSULE_KEY, SMTP_ARCHIVE_KEY):
        cur = target.get(k)
        if not isinstance(cur, dict):
            cur = {}
            target[k] = cur
        if k == SMTP_ARCHIVE_KEY:
            for ak, av in v.items():
                cur[ak] = dict(av)
        else:
            cur.update(v)
    else:
        target[k] = dict(v)


def merge_snapshot_data(current, incoming):
    """在内存计算「当前凭据 + 备份凭据」的合并结果：绝不删除当前已有键，_capsules 深合并。"""
    target = copy.deepcopy(current or {})
    for k, v in clean_import_data(incoming).items():
        _merge_import_entry(target, k, v)
    _migrate_cache_dict(target)
    return target


def import_all(data, merge=True):
    """从备份包恢复凭据到当前用户空间；merge=True 按键合并并合并 _capsules 子键。"""
    clean = clean_import_data(data)
    with _SLOCK:
        cache = _cache()
        if not merge:
            cache.clear()
        for k, v in clean.items():
            _merge_import_entry(cache, k, v)
        _migrate_cache_dict(cache)
        _persist()
    return len(clean)


def restore_all_snapshot(snapshot):
    """内部补偿/事务接口（不暴露 HTTP）：用给定字典快照原地替换当前缓存并原子写回磁盘。

    必须传入完整快照（含原 `_capsules`）；供备份事务落盘前应用合并结果、以及失败回滚原值使用。
    """
    if not isinstance(snapshot, dict):
        raise ValueError("凭据快照格式不正确")
    with _SLOCK:
        cache = _cache()
        snap = copy.deepcopy(snapshot)
        _migrate_cache_dict(snap)
        cache.clear()
        cache.update(snap)
        _persist()


def get(channel_id):
    with _SLOCK:
        return dict(_cache().get(channel_id, {}))


def update(channel_id, channel_type, data):
    """只更新非空字段，留空表示保留原值；同时清理不属于该类型的旧字段。"""
    with _SLOCK:
        fields = FIELDS_BY_TYPE.get(channel_type, ())
        cache = _cache()
        cfg = cache.setdefault(channel_id, {})
        for old in list(cfg):
            if old not in fields:
                cfg.pop(old, None)
        for k in fields:
            v = data.get(k)
            if isinstance(v, str) and v.strip():
                cfg[k] = v.strip()
        _persist()
        return public_state(channel_id, channel_type)


def delete(channel_id):
    with _SLOCK:
        if _cache().pop(channel_id, None) is not None:
            _persist()


def missing_fields(channel_id, channel_type):
    with _SLOCK:
        cfg = _cache().get(channel_id, {})
        return [k for k in REQUIRED_BY_TYPE.get(channel_type, ()) if not cfg.get(k)]


def public_state(channel_id, channel_type):
    """返回给前端的脱敏状态，绝不包含任何明文密钥或 Webhook 地址。"""
    with _SLOCK:
        cfg = _cache().get(channel_id, {})
        fields = FIELDS_BY_TYPE.get(channel_type, ())
        return {
            "configured": len(missing_fields(channel_id, channel_type)) == 0,
            "fields": {k: bool(cfg.get(k)) for k in fields},
            "labels": LABELS_BY_TYPE.get(channel_type, {}),
            "required": list(REQUIRED_BY_TYPE.get(channel_type, ())),
        }


# ---------- 发件邮箱（SMTP）：全局唯一一份 ----------

def _missing_for(cfg):
    return [k for k in SMTP_REQUIRED if not str((cfg or {}).get(k) or "").strip()]


def smtp_get():
    with _SLOCK:
        return dict(_cache().get(SMTP_KEY) or {})


def smtp_missing():
    return _missing_for(smtp_get())


def smtp_public():
    """给前端的唯一发件邮箱状态：不回传密码，只告知是否已保存；连接参数可回显便于修改。"""
    with _SLOCK:
        cfg = dict(_cache().get(SMTP_KEY) or {})
        missing = _missing_for(cfg)
        return {
            "exists": bool(cfg),
            "configured": bool(cfg) and not missing,
            "missing": [SMTP_LABELS.get(k, k) for k in missing],
            "host": cfg.get("host", ""),
            "port": cfg.get("port", ""),
            "security": cfg.get("security") or "ssl",
            "username": cfg.get("username", ""),
            "from_addr": cfg.get("from_addr", ""),
            "from_name": re.sub(r"\s+", " ", re.sub(r"[\r\n\t]+", " ", str(cfg.get("from_name") or ""))).strip(),
            "password_configured": bool(cfg.get("password")),
        }


def _apply_smtp_fields(cfg, data):
    data = data or {}
    for k in SMTP_FIELDS:
        v = data.get(k)
        if k == "port" and isinstance(v, int) and not isinstance(v, bool):
            v = str(v)
        if isinstance(v, str) and v.strip():
            cfg[k] = v.strip()
            if k == "from_name":
                cfg[k] = re.sub(r"\s+", " ", re.sub(r"[\r\n\t]+", " ", cfg[k])).strip()
    if not str(cfg.get("security") or "").strip():
        cfg["security"] = "ssl"


def smtp_save(data):
    """保存唯一发件邮箱：非空字段覆盖（密码留空保持原值），保存前必须完整。返回 (public, error)。"""
    with _SLOCK:
        cache = _cache()
        cfg = dict(cache.get(SMTP_KEY) or {})
        _apply_smtp_fields(cfg, data)
        u_in = str((data or {}).get("username") or "").strip()
        cfg["username"] = u_in or str(cfg.get("from_addr") or "").strip()
        miss = [k for k in SMTP_REQUIRED if not str(cfg.get(k) or "").strip()]
        if miss:
            return None, "发件邮箱配置不完整，缺少：" + "、".join(SMTP_LABELS.get(k, k) for k in miss)
        cache[SMTP_KEY] = cfg
        _persist()
        return smtp_public(), ""


def smtp_delete():
    with _SLOCK:
        cache = _cache()
        if SMTP_KEY not in cache:
            return False
        cache.pop(SMTP_KEY, None)
        _persist()
        return True


# ---------- 未来寄语内容密钥（与数据库分开存放） ----------

def capsule_key_set(cid, key_hex):
    with _SLOCK:
        cache = _cache()
        cache.setdefault(CAPSULE_KEY, {})[cid] = key_hex
        _persist()


def capsule_key_get(cid):
    with _SLOCK:
        return (_cache().get(CAPSULE_KEY) or {}).get(cid)


def capsule_key_del(cid):
    with _SLOCK:
        obj = _cache().get(CAPSULE_KEY) or {}
        if cid in obj:
            obj.pop(cid, None)
            _persist()
            return True
        return False
