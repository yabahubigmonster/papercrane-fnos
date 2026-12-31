"""用户数据备份与还原（纯标准库，按当前用户空间隔离）。

安全规则：
- 只导出当前上下文（当前登录账号）的表与该账号的 secrets.json，绝不跨用户。
- include_secrets=False（默认）时不导出任何 Webhook/SMTP 密码与密钥；同时跳过仍处于 sealed 状态
  的未来寄语（没有解密密钥的信件在新设备上永远无法送达）。
- 不导出 occurrences（触发实例），还原后由 schedule.materialize 重新生成未来实例；
  生成后把早于当前时间的 pending 实例标记 skipped，避免在新设备瞬间补发一堆历史提醒。
- 用户点击「留存到本地」时在当前账号的 snapshots_dir 写一份本地备份
  （local-<uid>-日期-时间-随机.json，是否含密钥由用户勾选，仅本人可见）；
  手动本地备份（local-）与还原前自动安全快照（pre-）各自保留最近 3 份，互不挤占淘汰。
- 诊断日志不再混入备份包，由「日志」模块单独导出。
- 还原在单个 SQLite 事务内完成，secrets 写盘与数据库同事务生命周期、失败双向回滚；账号管理密码、其他账号数据绝不受还原影响。
- 核心安全不变量：任何还原都不删除现有 secrets.json 中的键；备份内写入的 sealed 寄语必须有能通过
  capsule.open_cipher 校验的密钥（不恢复凭据时额外原样保护当前库全部 sealed 寄语，绝不清除当前 secrets）。
"""

import copy
import json
import os
import re
import sqlite3
import time
from datetime import date, datetime

from . import db, secrets

FORMAT_NAME = "papercrane-backup"
FORMAT_VERSION = 1

LIST_TABLES = ("kinds", "templates", "channels", "items", "day_counters", "capsules")
SINGLE_TABLES = ("daily_module", "user_prefs")
ALL_DATA_TABLES = LIST_TABLES + SINGLE_TABLES
MAX_ITEMS_PER_TABLE = 20000
MAX_LOG_ROWS = 50000
MAX_SNAPSHOT_FILES_KEPT = 3       # local- 与 pre- 各自独立保留份数（超出只淘汰同类最旧一份）
MAX_SEALED_VERIFY_PER_RESTORE = 500  # 单次还原最多做密钥密文匹配校验的封存寄语数（超出直接报错中止，不截断丢信）

SNAPSHOT_RE = re.compile(r"^(pre|local)-[A-Za-z0-9_-]+\.json$")
# 各表 NOT NULL 且无数据库默认值的必填列（与 db.py 建表一致）：校验阶段提前拦截，返回 400 而非事务内 500
_REQUIRED_COLS = {
    "channels": ("name", "type", "created_at", "updated_at"),
    "kinds": ("name", "created_at"),
    "templates": ("name", "created_at", "updated_at"),
    "day_counters": ("title", "date", "created_at", "updated_at"),
    "capsules": ("recipient", "deliver_at", "cipher", "commitment", "created_at"),
    "items": ("kind", "title", "date", "created_at", "updated_at"),
}
_SNAPSHOT_KINDS = ("pre", "local")


class RestoreFailedError(RuntimeError):
    """还原或补偿失败；rolled_back 如实标明是否已恢复到还原前状态。"""

    def __init__(self, message, rolled_back, snapshot_name=""):
        super().__init__(message)
        self.rolled_back = bool(rolled_back)
        self.snapshot_name = str(snapshot_name or "")


def _rollback_committed_restore(c, pre, occurrences, cur_sec_backup, restore_secrets_flag):
    """提交后收尾失败的补偿：只恢复 pre 与原 occurrences，不创建新快照、不递归还原。"""
    try:
        c.execute("BEGIN IMMEDIATE")
        _apply_tables(c, {"tables": pre["tables"]}, "overwrite")
        for row in occurrences:
            _upsert_row(c, "occurrences", row)
        if restore_secrets_flag:
            secrets.restore_all_snapshot(cur_sec_backup)
        c.commit()
    except Exception:
        try:
            c.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise


def _dry_run_materialization(parsed, mode):
    """在写 pre/开事务前，对还原后的全部待排期事项执行纯内存展开。"""
    from . import calendar, schedule

    final_items = {}
    if mode == "merge":
        for row in db.query("SELECT * FROM items"):
            final_items[row["id"]] = row
    for row in parsed["tables"]["items"]:
        final_items[row["id"]] = row
    now = datetime.now().astimezone().replace(second=0, microsecond=0)
    for item in final_items.values():
        if not item.get("enabled") or item.get("completed"):
            continue
        try:
            calendar.occurrence_times(item, now, schedule.effective_horizon_days(item, 60))
        except Exception as exc:  # noqa: BLE001
            raise ValueError(
                f"备份数据包含无法排期的事项，未执行还原（事项 {item.get('id', '')}：{type(exc).__name__}: {exc}）"
            ) from exc


def _row_counts(tables):
    return {t: len(tables.get(t) or []) for t in LIST_TABLES}


def build_bundle(include_secrets=False, include_logs=False, app_version="0.0.16", owner=None):
    tables = {}
    for t in LIST_TABLES:
        tables[t] = db.query(f"SELECT * FROM {t}")
    for t in SINGLE_TABLES:
        rows = db.query(f"SELECT * FROM {t} WHERE id = 1")
        tables[t] = rows[0] if rows else None

    skipped_sealed = 0
    if not include_secrets:
        before = tables["capsules"]
        tables["capsules"] = [c for c in before if c.get("status") != "sealed"]
        skipped_sealed = len(before) - len(tables["capsules"])

    bundle = {
        "format": FORMAT_NAME,
        "format_version": FORMAT_VERSION,
        "app_version": str(app_version or ""),
        "exported_at": db.now_iso(),
        "source_user": (owner or {}).get("username", "") if isinstance(owner, dict) else "",
        "includes_secrets": bool(include_secrets),
        "includes_logs": bool(include_logs),
        "skipped_sealed_capsules": skipped_sealed,
        "tables": tables,
    }
    if include_secrets:
        bundle["secrets"] = secrets.export_all()
    if include_logs:
        tables["event_logs"] = db.query("SELECT * FROM event_logs ORDER BY id LIMIT ?", (MAX_LOG_ROWS,))
    return bundle


def _validate_iso_date(s):
    date.fromisoformat(str(s))


def validate_bundle(bundle):
    """全面预检（不写库），返回规范化后的 tables/secrets/logs 与统计信息；不合法抛 ValueError。"""
    if not isinstance(bundle, dict):
        raise ValueError("备份文件必须是 JSON 对象")
    if bundle.get("format") != FORMAT_NAME:
        raise ValueError("这不是小纸鹤备份文件（缺少 format 标识）")
    fv = bundle.get("format_version")
    if fv not in (1,):
        raise ValueError(f"不支持的备份格式版本：{fv}")
    raw_tables = bundle.get("tables")
    if not isinstance(raw_tables, dict):
        raise ValueError("备份缺少 tables 数据区")

    clean_tables = {}
    for t in LIST_TABLES:
        rows = raw_tables.get(t, [])
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            raise ValueError(f"备份字段 {t} 应为数组")
        if len(rows) > MAX_ITEMS_PER_TABLE:
            raise ValueError(f"备份字段 {t} 行数超出上限（{MAX_ITEMS_PER_TABLE}）")
        seen_ids = set()
        cleaned = []
        for r in rows:
            if not isinstance(r, dict):
                raise ValueError(f"备份字段 {t} 含非对象行")
            rid = str(r.get("id") or "").strip()
            if not rid or len(rid) > 80:
                raise ValueError(f"备份字段 {t} 存在缺失或过长的 id")
            if rid in seen_ids:
                raise ValueError(f"备份字段 {t} 存在重复 id：{rid}")
            seen_ids.add(rid)
            row = dict(r)
            row["id"] = rid
            if t == "items":
                # 与正常入库共用完整规范化，但备份阶段不校验外键（由 _apply_tables 统一兜底）。
                row["title"] = str(row.get("title") or "")[:120]
                normalized, err = db.normalize_item(row, check_refs=False)
                if err:
                    raise ValueError(f"事项 {rid} 数据不合法：{err}")
                normalized["id"] = rid
                normalized["created_at"] = row.get("created_at") or normalized["created_at"]
                normalized["updated_at"] = row.get("updated_at") or normalized["updated_at"]
                row = normalized
            elif t == "channels":
                if str(row.get("type") or "") not in db.VALID_CHANNEL_TYPES:
                    raise ValueError(f"渠道 {rid} 类型不受支持")
                row["name"] = str(row.get("name") or "未命名渠道")[:80]
            elif t == "templates":
                row["name"] = str(row.get("name") or "未命名模板")[:60]
                row["format"] = row.get("format") if row.get("format") in ("text", "card") else "text"
                row["title_tpl"] = db.clean_inline_text(row.get("title_tpl") or "{{title}}")[:200]
            elif t == "day_counters":
                _validate_iso_date(row.get("date"))
                if row.get("mode") not in ("countdown", "countup"):
                    row["mode"] = "countdown"
            elif t == "capsules":
                if not row.get("cipher") or not row.get("commitment") or not row.get("deliver_at"):
                    raise ValueError(f"未来寄语 {rid} 缺少密文或投递字段")
                row["status"] = str(row.get("status") or "sealed")
            elif t == "kinds":
                row["name"] = str(row.get("name") or "未命名类型")[:30]
            for req_col in _REQUIRED_COLS.get(t, ()):
                if row.get(req_col) is None:
                    raise ValueError(f"备份字段 {t} 行 {rid} 缺少必填列 {req_col}")
            cleaned.append(row)
        clean_tables[t] = cleaned

    for t in SINGLE_TABLES:
        row = raw_tables.get(t)
        if row is None:
            clean_tables[t] = None
        elif isinstance(row, dict):
            clean_tables[t] = dict(row)
            if t == "user_prefs":
                cfg = clean_tables[t].get("config")
                if cfg is not None and not isinstance(cfg, str):
                    if isinstance(cfg, (dict, list)):
                        clean_tables[t]["config"] = json.dumps(cfg, ensure_ascii=False)
                    else:
                        raise ValueError("备份字段 user_prefs.config 格式错误")
        else:
            raise ValueError(f"备份字段 {t} 格式错误")

    logs = bundle.get("tables", {}).get("event_logs")
    if logs is not None and not isinstance(logs, list):
        raise ValueError("备份字段 event_logs 格式错误")
    if logs and len(logs) > MAX_LOG_ROWS:
        raise ValueError("备份日志行数过多")

    sec = bundle.get("secrets")
    includes_sec = bool(bundle.get("includes_secrets")) and isinstance(sec, dict) and bool(sec)
    warnings = []
    tables = clean_tables
    if not includes_sec:
        warnings.append("此备份不含推送凭据与未来寄语解密密钥。用此类备份还原时，当前账号现有的推送凭据与已封存未送达的寄语会完整保留，不会被清除；备份中新增的渠道若没有对应凭据，需要事后在推送设置里补填。")
        if int(bundle.get("skipped_sealed_capsules") or 0) > 0:
            warnings.append(f"导出时因未勾选包含密钥，已跳过 {int(bundle['skipped_sealed_capsules'])} 封封存中的未来寄语。")
    if tables["daily_module"] and tables["daily_module"].get("config"):
        try:
            json.loads(tables["daily_module"]["config"])
        except (ValueError, TypeError):
            tables["daily_module"] = None
            warnings.append("备份里的每日推送配置 JSON 无效，已忽略该项。")
    overdue_sealed = sum(
        1 for c in tables["capsules"]
        if c.get("status") == "sealed" and str(c.get("deliver_at") or "")[:19] <= datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    )
    if overdue_sealed:
        warnings.append(f"有 {overdue_sealed} 封已封存寄语的约定送达时间早于当前时间，还原后调度器会按原设置投递。")
    if not tables["channels"]:
        warnings.append("备份中没有推送渠道；还原后新建的提醒需要先配置推送渠道才能送达。")

    summary = {
        "format_version": fv,
        "app_version": str(bundle.get("app_version") or ""),
        "exported_at": str(bundle.get("exported_at") or ""),
        "source_user": str(bundle.get("source_user") or ""),
        "includes_secrets": includes_sec,
        "includes_logs": bool(bundle.get("includes_logs")) and bool(logs),
        "counts": _row_counts(tables),
        "sealed_capsules": sum(1 for c in tables["capsules"] if c.get("status") == "sealed"),
        "overdue_sealed_capsules": overdue_sealed,
        "warnings": warnings,
    }
    logs_clean = logs if summary["includes_logs"] else None
    return {"tables": tables, "secrets": sec if includes_sec else None, "logs": logs_clean, "summary": summary}


def preview_backup(bundle):
    parsed = validate_bundle(bundle)
    return {"ok": True, **parsed["summary"]}


def _ensure_private_dir(path):
    os.makedirs(path, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _write_json_private(path, payload):
    """私有原子写 JSON：0600 独占创建临时文件 + fsync + os.replace；异常尽力清理 tmp。"""
    parent = os.path.dirname(os.path.abspath(path))
    _ensure_private_dir(parent)
    tmp = f"{path}.tmp.{os.getpid()}.{os.urandom(4).hex()}"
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
            json.dump(payload, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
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


def list_snapshots(snap_dir, owner_id):
    """列出当前账号的本地留存备份（local）与还原前自动安全快照（pre），按时间倒序。"""
    out = []
    if not os.path.isdir(snap_dir):
        return out
    prefixes = tuple(f"{k}-{owner_id}-" for k in _SNAPSHOT_KINDS)
    try:
        names = [n for n in os.listdir(snap_dir) if n.startswith(prefixes) and SNAPSHOT_RE.match(n)]
    except OSError:
        return out
    for name in names:
        p = os.path.join(snap_dir, name)
        try:
            st = os.stat(p)
            meta = {}
            with open(p, "r", encoding="utf-8") as f:
                # 快照文件可能较大，直接完整解析用于预览计数（自身生成的可信文件）
                meta = json.load(f)
            info = {
                "name": name,
                "kind": "local" if name.startswith("local-") else "pre",
                "size": st.st_size,
                "created_at": datetime.fromtimestamp(st.st_mtime).astimezone().replace(microsecond=0).isoformat(),
                "includes_secrets": bool((meta or {}).get("includes_secrets")),
                "counts": _row_counts((meta or {}).get("tables") or {}),
            }
            out.append((st.st_mtime, info))
        except (OSError, ValueError):
            continue
    out.sort(key=lambda item: item[0], reverse=True)
    return [info for _, info in out]


def load_snapshot(snap_dir, owner_id, name):
    name = str(name or "")
    if not SNAPSHOT_RE.match(name) or os.path.basename(name) != name:
        raise ValueError("快照文件名不合法")
    if not (name.startswith(f"pre-{owner_id}-") or name.startswith(f"local-{owner_id}-")):
        raise PermissionError("只能还原属于自己的备份或安全快照")
    p = os.path.join(snap_dir, name)
    if not os.path.isfile(p):
        raise ValueError("快照不存在或已被清理")
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def _prune_old_snapshots(snap_dir, owner_id, keep=None):
    """手动 local- 与还原前自动 pre- 各自独立保留最近 keep 份，超出只清理同类最旧一份，互不挤占。"""
    keep = int(keep if keep is not None else MAX_SNAPSHOT_FILES_KEPT)
    for kind in _SNAPSHOT_KINDS:
        prefix = f"{kind}-{owner_id}-"
        entries = []
        try:
            names = os.listdir(snap_dir)
        except OSError:
            return
        for n in names:
            if not (n.startswith(prefix) and SNAPSHOT_RE.match(n)):
                continue
            try:
                entries.append((os.stat(os.path.join(snap_dir, n)).st_mtime, n))
            except OSError:
                pass
        entries.sort(key=lambda item: (item[0], item[1]))
        while len(entries) > keep:
            _, victim = entries.pop(0)
            try:
                os.remove(os.path.join(snap_dir, victim))
            except OSError:
                pass


def _has_user_data():
    """是否有值得留存备份的个人数据（空账号不生成无意义的空备份）。"""
    try:
        rows = db.query(
            "SELECT (SELECT COUNT(*) FROM items) AS items, (SELECT COUNT(*) FROM day_counters) AS counters, "
            "(SELECT COUNT(*) FROM channels) AS channels, (SELECT COUNT(*) FROM capsules) AS capsules"
        )
        if rows and sum(int(rows[0].get(k) or 0) for k in ("items", "counters", "channels", "capsules")) > 0:
            return True
        try:
            if secrets.export_all():
                return True
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        return False
    return False


def _snapshot_name(kind, owner_id):
    # 毫秒 + 随机后缀确保同一秒内连续点击也不会重名，且文件名按时间单调递增便于识别
    ms = int((time.time() % 1) * 1000)
    return f"{kind}-{owner_id}-{time.strftime('%Y%m%d-%H%M%S')}-{ms:03d}-{os.urandom(2).hex()}.json"


def create_local_snapshot(snap_dir, owner_id, app_version="0.0.20", include_secrets=True):
    """用户点击「留存到本地」：把当前账号备份写入 NAS 应用数据目录 backups/。

    手动本地备份（local-）与还原前自动快照（pre-）各自保留最近 3 份，互不淘汰。
    返回新生成的文件名；账号无数据或 owner 不合法时返回 None。仅本地磁盘操作，不联网。
    """
    owner_id = str(owner_id or "").strip()
    if not owner_id or not re.match(r"^[A-Za-z0-9_-]+$", owner_id):
        return None
    if not _has_user_data():
        return None
    bundle = build_bundle(include_secrets=bool(include_secrets), include_logs=False,
                          app_version=app_version, owner={"username": owner_id})
    _ensure_private_dir(snap_dir)
    name = _snapshot_name("local", owner_id)
    _write_json_private(os.path.join(snap_dir, name), bundle)
    _prune_old_snapshots(snap_dir, owner_id)
    return name


def _filter_columns(c, table, row):
    cols = [r["name"] for r in c.execute(f"PRAGMA table_info({table})").fetchall()]
    return {k: row[k] for k in cols if k in row}


def _upsert_row(c, table, row):
    row = _filter_columns(c, table, row)
    cols = list(row.keys())
    if not cols:
        return
    col_sql = ",".join(cols)
    ph = ",".join("?" for _ in cols)
    updates = [f"{k}=excluded.{k}" for k in cols if k != "id"]
    sql = f"INSERT INTO {table} ({col_sql}) VALUES ({ph})"
    if updates:
        sql += f" ON CONFLICT(id) DO UPDATE SET {','.join(updates)}"
    c.execute(sql, [row[k] for k in cols])


def _apply_tables(c, parsed, mode):
    t = parsed["tables"]
    if mode == "overwrite":
        for tbl in LIST_TABLES:
            c.execute(f"DELETE FROM {tbl}")
        c.execute("DELETE FROM daily_module")
        c.execute("DELETE FROM user_prefs")
        for tbl in LIST_TABLES:
            for row in t[tbl]:
                _upsert_row(c, tbl, row)
        if t["daily_module"]:
            _upsert_row(c, "daily_module", t["daily_module"])
        if t["user_prefs"]:
            _upsert_row(c, "user_prefs", t["user_prefs"])
    else:
        # 合并模式：类型按名称对齐已有类型，避免同名类型重复；ID 冲突时映射新 ID 并同步引用
        existing_kinds = {r["name"]: r["id"] for r in c.execute("SELECT id,name FROM kinds").fetchall()}
        existing_ids = {r["id"] for r in c.execute("SELECT id FROM kinds").fetchall()}
        kind_map = {}
        for k in t["kinds"]:
            if k["name"] in existing_kinds:
                kind_map[k["id"]] = existing_kinds[k["name"]]
                continue
            target_id = k["id"]
            if target_id in existing_ids:
                target_id = "k_" + os.urandom(4).hex()
            kind_map[k["id"]] = target_id
            row = dict(k, id=target_id)
            _upsert_row(c, "kinds", row)
            existing_kinds[k["name"]] = target_id
            existing_ids.add(target_id)

        for tbl in ("templates", "channels", "items", "day_counters", "capsules"):
            for orig in t[tbl]:
                row = dict(orig)
                if tbl == "items":
                    row["kind"] = kind_map.get(row.get("kind"), row.get("kind") or "todo")
                elif tbl == "templates":
                    row["kind_id"] = kind_map.get(row.get("kind_id") or "", row.get("kind_id") or "")
                _upsert_row(c, tbl, row)
        if t["daily_module"] is not None:
            _upsert_row(c, "daily_module", t["daily_module"])
        if t["user_prefs"] is not None and t["user_prefs"].get("config"):
            try:
                incoming_cfg = json.loads(t["user_prefs"]["config"])
                if isinstance(incoming_cfg, dict):
                    cur = db.get_prefs()
                    cur.update({k: v for k, v in incoming_cfg.items() if k in db.DEFAULT_PREFS})
                    c.execute(
                        "INSERT INTO user_prefs (id, config, updated_at) VALUES (1, ?, ?) "
                        "ON CONFLICT(id) DO UPDATE SET config=excluded.config, updated_at=excluded.updated_at",
                        (json.dumps(cur, ensure_ascii=False), db.now_iso()),
                    )
            except (ValueError, TypeError):
                pass

    # 触发实例清空后统一重建（避免还原备份把旧已发状态或错位实例带回来）
    c.execute("DELETE FROM occurrences")

    # 引用完整性兜底：指向不存在渠道/类型/模板的外键字段清空或回退默认
    valid_kinds = {r[0] for r in c.execute("SELECT id FROM kinds").fetchall()}
    valid_channels = {r[0] for r in c.execute("SELECT id FROM channels").fetchall()}
    valid_tpls = {r[0] for r in c.execute("SELECT id FROM templates").fetchall()}
    fallback_kind = "todo" if "todo" in valid_kinds else (next(iter(valid_kinds)) if valid_kinds else "todo")
    for it in c.execute("SELECT id, kind, channel_id, template_id FROM items").fetchall():
        fix_kind = it[1] if it[1] in valid_kinds else fallback_kind
        fix_ch = it[2] if (it[2] in valid_channels or not it[2]) else ""
        fix_tid = it[3] if (it[3] in valid_tpls or not it[3]) else ""
        if fix_kind != it[1] or fix_ch != it[2] or fix_tid != it[3]:
            c.execute("UPDATE items SET kind=?, channel_id=?, template_id=? WHERE id=?",
                      (fix_kind, fix_ch, fix_tid, it[0]))
    for tp in c.execute("SELECT id, kind_id, is_default FROM templates").fetchall():
        fix_kid = tp[1] if tp[1] in valid_kinds else ""
        if fix_kid != tp[1]:
            c.execute("UPDATE templates SET kind_id=? WHERE id=?", (fix_kid, tp[0]))
    for ch in c.execute("SELECT id, template_id FROM channels").fetchall():
        fix_tid = ch[1] if ch[1] in valid_tpls else ""
        if fix_tid != ch[1]:
            c.execute("UPDATE channels SET template_id=? WHERE id=?", (fix_tid, ch[0]))


def _sealed_key_ok(row, key_hex):
    """校验密钥格式并用 capsule.open_cipher 实解验证；任何异常均返回 False。

    capsule 顶层依赖 db/notifier/secrets，这里延迟导入避免模块加载期循环依赖；纯本地计算不访问数据库。
    """
    if not isinstance(key_hex, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", key_hex):
        return False
    if not row.get("cipher") or not row.get("commitment"):
        return False
    try:
        from . import capsule
        return isinstance(capsule.open_cipher(row.get("cipher"), key_hex, row.get("commitment")), dict)
    except Exception:  # noqa: BLE001
        return False


def restore_backup(bundle, mode, snapshot_dir, owner_id, app_version="0.0.16", restore_secrets=True):
    if mode not in ("merge", "overwrite"):
        raise ValueError("还原模式只能是 merge（合并）或 overwrite（覆盖）")
    parsed = validate_bundle(bundle)
    t = parsed["tables"]
    effective_restore_secrets = bool(restore_secrets and parsed["secrets"] is not None)
    _dry_run_materialization(parsed, mode)

    # 1. 先给当前空间写一份含密钥的完整 pre- 安全快照；写盘失败直接抛异常，绝不在没留底时动库。
    pre = build_bundle(include_secrets=True, include_logs=False, app_version=app_version,
                       owner={"username": owner_id})
    _ensure_private_dir(snapshot_dir)
    snap_name = _snapshot_name("pre", owner_id)
    _write_json_private(os.path.join(snapshot_dir, snap_name), pre)
    _prune_old_snapshots(snapshot_dir, owner_id)

    # 2. 动库前内存预检：计算合并后的目标 secrets（只合并不清空），校验 sealed 行密钥可解性。
    cur_sec_backup = secrets.export_all()
    merged_sec = None
    if effective_restore_secrets:
        merged_sec = secrets.merge_snapshot_data(cur_sec_backup, parsed["secrets"])
        merged_keys = merged_sec.get(secrets.CAPSULE_KEY) or {}
    else:
        # 情形一（不恢复备份凭据）：secrets.json 完全不动，用当前 _capsules 判断备份额外 sealed 行是否有钥匙。
        merged_keys = cur_sec_backup.get(secrets.CAPSULE_KEY) or {}

    all_backup_sealed = [r for r in t["capsules"] if r.get("status") == "sealed"]
    if len(all_backup_sealed) > MAX_SEALED_VERIFY_PER_RESTORE:
        raise ValueError(
            f"单次还原包含 {len(all_backup_sealed)} 封封存中的寄语，超过单次安全校验上限 {MAX_SEALED_VERIFY_PER_RESTORE} 封，请拆分备份后重试"
        )

    skipped_unkeyed = 0
    kept_backup_capsules = []
    for row in t["capsules"]:
        if row.get("status") != "sealed":
            kept_backup_capsules.append(row)
            continue
        # 情形一的冲突跳过在事务内结合当前 sealed id 再判；非冲突 sealed 行必须通过密钥实解校验
        key_hex = (merged_keys or {}).get(row["id"]) if isinstance(merged_keys, dict) else None
        if _sealed_key_ok(row, key_hex):
            kept_backup_capsules.append(row)
        else:
            skipped_unkeyed += 1

    # 浅拷贝构造供 _apply_tables 使用的 parsed，绝不修改调用方原始 bundle 或 parsed["tables"]
    parsed_for_apply = dict(parsed)
    tables_for_apply = dict(parsed["tables"])
    parsed_for_apply["tables"] = tables_for_apply

    # 3. DB 单事务 + secrets 原子写入同事务生命周期。
    # 锁安全依据：db._LOCK 为 threading.RLock（本线程内 db.query/db.get_prefs 等可安全重入）；
    # secrets 仅使用独立的 _SLOCK（同为 RLock）且 secrets 模块从不反向获取 db._LOCK，
    # 因此本函数锁顺序严格单向 db._LOCK -> secrets._SLOCK，不存在交叉死锁。
    c = db.conn()  # 在 BEGIN 前解析/初始化当前租户连接，避免连接初始化内部 commit 干扰事务
    preserved_sealed = 0
    with db._LOCK:
        secrets_attempted = False
        original_occurrences = []
        try:
            c.execute("BEGIN IMMEDIATE")
            original_occurrences = [dict(r) for r in c.execute("SELECT * FROM occurrences").fetchall()]
            cur_sealed_rows = [dict(r) for r in c.execute("SELECT * FROM capsules WHERE status='sealed'").fetchall()]
            cur_sealed_ids = {r["id"] for r in cur_sealed_rows}

            if not effective_restore_secrets:
                # 情形一核心保护：当前库所有 sealed 活信全部原样保留，绝不因覆盖而丢失；
                # 备份里与当前 sealed 同 id 的行一律跳过（含伪造覆盖活信的行）。
                final_capsules = []
                if mode == "overwrite":
                    final_capsules.extend(cur_sealed_rows)
                for row in kept_backup_capsules:
                    # 跳过所有与当前 sealed 同 id 的备份 capsule 行，绝不覆盖当前活信
                    if row["id"] in cur_sealed_ids:
                        continue
                    final_capsules.append(row)
                preserved_sealed = len(cur_sealed_rows)
            else:
                # 情形二：合并后的 _capsules 只增不删，备份 sealed 已通过密钥匹配校验；当前多余 sealed 在 overwrite 下由 pre- 快照留底。
                final_capsules = kept_backup_capsules
                preserved_sealed = 0 if mode == "overwrite" else len(cur_sealed_rows)
            tables_for_apply["capsules"] = final_capsules

            _apply_tables(c, parsed_for_apply, mode)
            # 合并恢复日志（如有且用户勾选了导出日志）：直接追加原 id 不存在或冲突忽略
            if parsed["logs"]:
                for lr in parsed["logs"]:
                    if isinstance(lr, dict) and isinstance(lr.get("ts"), str):
                        row = _filter_columns(c, "event_logs", {k: v for k, v in lr.items() if k != "id"})
                        cols = list(row.keys())
                        if cols:
                            c.execute(
                                f"INSERT OR IGNORE INTO event_logs ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                                [row[k] for k in cols],
                            )
            if effective_restore_secrets:
                # 在 c.commit() 前原子写入合并后的 secrets；若写盘失败或随后 DB commit 失败，
                # 都会走 except 回滚 DB 并用 cur_sec_backup 强制回写 secrets，杜绝「库已改、凭据没改」半恢复。
                secrets_attempted = True
                secrets.restore_all_snapshot(merged_sec)
            c.commit()
        except Exception as exc:
            rollback_errors = []
            try:
                c.rollback()
            except Exception as rollback_exc:  # noqa: BLE001
                rollback_errors.append(f"数据库回滚失败：{type(rollback_exc).__name__}: {rollback_exc}")
            if secrets_attempted:
                try:
                    secrets.restore_all_snapshot(cur_sec_backup)
                except Exception as secrets_exc:  # noqa: BLE001
                    rollback_errors.append(f"凭据回滚失败：{type(secrets_exc).__name__}: {secrets_exc}")
            if rollback_errors:
                raise RestoreFailedError(
                    f"还原失败，且未能完整回滚；可在备份页使用安全快照 {snap_name} 恢复（{'；'.join(rollback_errors)}）",
                    rolled_back=False, snapshot_name=snap_name,
                ) from exc
            if isinstance(exc, sqlite3.IntegrityError):
                raise ValueError(f"备份数据不满足数据库约束：{exc}") from exc
            raise

    # 4. 提交后的收尾步骤整体受保护；任一步失败都用 pre 与原 occurrences 做真实补偿。
    skipped_past = 0
    try:
        db._seed_builtin()
        gen = db.query("SELECT id FROM templates WHERE kind_id = '' AND is_default = 1")
        if not gen:
            first = db.query("SELECT id FROM templates WHERE kind_id = '' ORDER BY created_at LIMIT 1")
            if first:
                db.execute("UPDATE templates SET is_default = 1 WHERE id = ?", (first[0]["id"],))
        elif len(gen) > 1:
            keep = gen[0]["id"]
            db.execute("UPDATE templates SET is_default = 0 WHERE kind_id = '' AND id <> ?", (keep,))

        # 重建未来触发实例；历史过期 pending 一律标记跳过，不在新设备上补发历史提醒。
        from . import schedule
        schedule.materialize(days=60)
        now_s = datetime.now().astimezone().isoformat(timespec="minutes")
        skipped_past = db.execute(
            "UPDATE occurrences SET status='skipped', last_error='还原备份前的历史触发，不自动补发' "
            "WHERE status='pending' AND notify_at < ?",
            (now_s,),
        ).rowcount

        restored_sec = effective_restore_secrets
        warnings = copy.deepcopy(parsed["summary"]["warnings"])
        if skipped_unkeyed > 0:
            warnings.append(f"{skipped_unkeyed} 封已封存寄语因缺少匹配密钥被安全跳过（未写入，避免产生无法送达的信件）")

        db.add_log(event="config", status="ok",
                   detail=f"从备份{'覆盖' if mode == 'overwrite' else '合并'}还原数据"
                          f"（事项 {len(t['items'])}、渠道 {len(t['channels'])}、模板 {len(t['templates'])}）"
                          f"{'，合入备份凭据（原有凭据键与密钥均保留）' if restored_sec else '（未恢复凭据，当前凭据完全保留）'}；"
                          f"保护保留当前已封存寄语 {preserved_sealed} 封，安全跳过缺密钥寄语 {skipped_unkeyed} 封；"
                          f"已拦截 {skipped_past} 条历史到期提醒补发")
    except Exception as exc:
        try:
            with db._LOCK:
                _rollback_committed_restore(
                    c, pre, original_occurrences, cur_sec_backup,
                    secrets_attempted or effective_restore_secrets,
                )
        except Exception as rollback_exc:  # noqa: BLE001
            raise RestoreFailedError(
                f"还原失败，自动回滚也未完成；可在备份页使用安全快照 {snap_name} 恢复"
                f"（收尾错误：{type(exc).__name__}: {exc}；回滚错误：{type(rollback_exc).__name__}: {rollback_exc}）",
                rolled_back=False, snapshot_name=snap_name,
            ) from exc
        raise RestoreFailedError(
            f"还原失败，已自动回滚到还原前状态（{type(exc).__name__}: {exc}）",
            rolled_back=True, snapshot_name=snap_name,
        ) from exc

    return {
        "ok": True,
        "mode": mode,
        "counts": _row_counts(t),
        "restored_secrets": restored_sec,
        "current_secrets_kept": True,
        "preserved_sealed_capsules": preserved_sealed,
        "skipped_unkeyed_capsules": skipped_unkeyed,
        "skipped_past_reminders": skipped_past,
        "pre_restore_snapshot": snap_name,
        "warnings": warnings,
    }
