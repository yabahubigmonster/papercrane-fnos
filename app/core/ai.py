"""AI 操作接口层（为二期「AI 协助设置」预留）。

设计原则（对应二期规划 2.2 / 2.3 / 2.4）：
- 能力可发现：GET /api/ai/manifest（机器可读清单）+ GET /api/ai/openapi.json（OpenAPI 3.1）
- 时间用规则算：自然语言日期/时刻/提前量交给 core.timeresolve，LLM 不自己算日期
- 草稿 → 确认门：AI 只能 POST /api/ai/drafts 生成草稿（不写真实数据表），
  必须由用户核对后以 confirm=true 调 /api/ai/drafts/<id>/confirm 才落库；
  缺字段的草稿会返回 missing_fields，AI 据此追问澄清
- 最小暴露：草稿只支持 item / kind / template（均不含凭据）；渠道与 SMTP 凭据仍需用户在页面填写；
  未来寄语（代码沿用 capsule 命名）封存后不可读不可改，AI 协议不提供读取其内容的任何入口
"""

import json
import re
from datetime import date, datetime, timedelta

from . import calendar as cal
from . import db, schedule, templates, timeresolve, timezones

APP_VERSION = "0.0.32"  # 与 manifest 的 version 保持一致（发版时同步修改）
API_VERSION = 1
DRAFT_TTL_HOURS = 24
MAX_DRAFTS_PER_REQUEST = 50
MAX_CONFIRM_BATCH = 50
DRAFT_TYPES = ("item", "kind", "template")
DRAFT_STATUSES = ("pending", "confirmed", "discarded", "expired")

MISSING_LABELS = {"title": "标题", "date": "日期", "name": "名称", "title_tpl": "标题模板"}


class AIError(Exception):
    """带错误码的协议错误，server 统一转成 {"ok": false, "error", "code", ...}。"""

    def __init__(self, message, code="bad_request", status=400, **extra):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.extra = extra

    def payload(self):
        return {"ok": False, "error": self.message, "code": self.code, **self.extra}


# ---------------- 通用小工具 ----------------

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_FIELD_HINTS = [
    ("标题模板", "title_tpl"), ("模板名称", "name"), ("模板格式", "format"), ("模板", "name"),
    ("事项类型", "kind"), ("类型", "kind"), ("渠道", "channel_id"),
    ("截止日期", "end_date"), ("截止", "end_date"),
    ("重复次数", "end_count"), ("间隔", "interval"), ("重复", "repeat"),
    ("历法", "calendar"), ("每月", "month_weekday"), ("提前", "lead_minutes"),
    ("置信度", "confidence"), ("名称", "name"), ("颜色", "color"),
    ("时区", "tz"), ("优先级", "priority"),
    ("时间", "time"), ("日期", "date"),
]


def _guess_field(message):
    for kw, field in _FIELD_HINTS:
        if kw in str(message):
            return field
    return ""


def _is_iso_date(s):
    return bool(_ISO_DATE_RE.match(str(s or "")))


def _check_real_date(s):
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise ValueError(f"日期不存在：{s}")


def _parse_confidence(value):
    if value in (None, ""):
        return None
    try:
        c = float(value)
    except (TypeError, ValueError):
        raise AIError("confidence 应为 0 到 1 之间的小数", "validation_error", field="confidence")
    if not 0 <= c <= 1:
        raise AIError("confidence 应为 0 到 1 之间的小数", "validation_error", field="confidence")
    return round(c, 3)


def _diff_fields(existing, new, labels):
    out = []
    if not existing:
        return out
    for field, label in labels.items():
        before, after = existing.get(field), new.get(field)
        if before != after:
            out.append({"field": field, "label": label, "before": before, "after": after})
    return out


ITEM_DIFF_LABELS = {
    "kind": "事项类型", "title": "标题", "note": "备注", "date": "日期", "time": "时间",
    "repeat": "重复规则", "lead_minutes": "提前提醒（分钟）", "channel_id": "推送渠道",
    "enabled": "启用", "calendar": "历法", "interval": "间隔", "weekdays": "每周星期",
    "month_weekday": "每月第几个星期", "end_date": "截止日期", "end_count": "重复次数",
    "all_day": "全天", "completed": "已完成", "template_id": "推送模板",
}
KIND_DIFF_LABELS = {"name": "名称", "color": "颜色"}
TPL_DIFF_LABELS = {
    "name": "模板名称", "format": "格式", "accent": "主题色",
    "title_tpl": "标题模板", "body_tpl": "正文模板", "is_default": "默认模板",
}


# ---------------- 草稿构建（只校验 + 预览，不写真实数据） ----------------

def _item_preview(item):
    today = date.today()
    try:
        hh, mm = (int(x) for x in str(item.get("time") or "09:00").split(":")[:2])
    except (ValueError, AttributeError):
        hh, mm = 9, 0
    try:
        lead_minutes = max(0, int(item.get("lead_minutes") or 0))
    except (TypeError, ValueError):
        lead_minutes = 0
    lead = timedelta(minutes=lead_minutes)
    tzinfo_ = timezones.tz_for(item.get("tz"))
    dates = cal.iter_occurrences(item, today, today + timedelta(days=366 * 6), limit=5)
    occs = []
    first_due = None
    for d in dates:
        due = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tzinfo_)
        notify = due - lead
        occs.append({
            "date": d.isoformat(),
            "weekday": templates.WEEKDAYS[d.weekday()],
            "due": due.isoformat(timespec="minutes"),
            "notify": notify.isoformat(timespec="minutes"),
            "notify_date": notify.date().isoformat(),
            "notify_time": notify.strftime("%H:%M"),
        })
        if first_due is None:
            first_due = due
    out = {
        "occurrences": occs,
        "next": occs[0]["due"] if occs else None,
        "countdown": cal.countdown(item, today),
        "lead_minutes": lead_minutes,
        "lead_text": templates.lead_text_of(lead_minutes),
    }
    channel = db.get_channel(item.get("channel_id")) if item.get("channel_id") else None
    if channel:
        out["channel_name"] = channel["name"]
    if first_due is not None:
        rendered = templates.render_for_channel(
            channel or {"name": "全局默认渠道", "template_id": ""},
            item, first_due, first_due - lead,
        )
        out["message_preview"] = {
            "title": rendered["title"],
            "body": rendered["body"],
            "format": rendered["format"],
            "template_id": rendered["template_id"],
            "template_name": rendered["template_name"],
        }
    return out


def _build_item_draft(data, confidence, now):
    data = dict(data)
    data.pop("source", None)
    data.pop("confidence", None)
    existing = None
    if data.get("id"):
        existing = db.get_item(str(data["id"]))
        if not existing:
            raise AIError("事项不存在", "not_found", 404, field="id")

    resolved = {}
    base = date.today()
    try:
        raw_date = data.get("date")
        if raw_date not in (None, ""):
            s = str(raw_date).strip()
            if _is_iso_date(s):
                _check_real_date(s)
                data["date"] = s
            else:
                r = timeresolve.resolve_datetime(s, base)
                data["date"] = r["date"]
                resolved["date"] = {"expr": s, **r}
                if r.get("time") and data.get("time") in (None, "") and data.get("time_expr") in (None, ""):
                    data["time"] = r["time"]
        elif data.get("date_expr") not in (None, ""):
            r = timeresolve.resolve_datetime(str(data["date_expr"]), base)
            data["date"] = r["date"]
            resolved["date"] = {"expr": str(data["date_expr"]), **r}
            if r.get("time") and data.get("time") in (None, "") and data.get("time_expr") in (None, ""):
                data["time"] = r["time"]
        if data.get("time_expr") not in (None, ""):
            rt = timeresolve.resolve_datetime(str(data["time_expr"]), base)
            if not rt.get("time"):
                raise ValueError(f"无法识别的时间表达：{data['time_expr']}")
            data["time"] = rt["time"]
            resolved["time"] = {"expr": str(data["time_expr"]), "time": rt["time"], "explanation": rt["explanation"]}
        if data.get("lead_expr") not in (None, "") and data.get("lead_minutes") in (None, ""):
            lm = timeresolve.resolve_lead(str(data["lead_expr"]))
            data["lead_minutes"] = lm
            resolved["lead"] = {"expr": str(data["lead_expr"]), "lead_minutes": lm, "lead_text": templates.lead_text_of(lm)}
    except ValueError as exc:
        msg = str(exc)
        code = "time_unresolved" if "无法识别" in msg else "validation_error"
        raise AIError(msg, code, 400, field=_guess_field(msg) or "date")
    for k in ("date_expr", "time_expr", "lead_expr"):
        data.pop(k, None)

    missing = []
    title = data.get("title") if "title" in data else (existing or {}).get("title")
    if not str(title or "").strip():
        missing.append("title")
    has_date = bool(str(data.get("date") or "").strip()) or bool((existing or {}).get("date"))
    if not has_date:
        missing.append("date")

    view = {
        "type": "item", "mode": "update" if existing else "create",
        "target_id": existing["id"] if existing else "",
        "confidence": confidence, "ready": False, "missing_fields": missing,
        "warnings": [], "resolved": resolved, "payload": data,
        "normalized": None, "diff": [], "preview": None,
    }
    if missing:
        view["warnings"].append("缺少必填字段：" + "、".join(MISSING_LABELS[m] for m in missing))
        return view, None

    item, err = db.normalize_item(data, existing)
    if err:
        raise AIError(err, "validation_error", 400, field=_guess_field(err))
    item["source"] = "ai"
    item["confidence"] = confidence

    try:
        preview = _item_preview(item)
    except Exception:  # noqa: BLE001 预览失败不影响草稿校验
        preview = {"occurrences": []}
    warnings = []
    if not preview.get("occurrences"):
        warnings.append("按当前规则未来没有可触发的日期（仅一次且日期已过，或已到截止日期/次数）")
    if item.get("channel_id"):
        ch = db.get_channel(item["channel_id"])
        if ch and not ch.get("enabled"):
            warnings.append(f"绑定的推送渠道「{ch['name']}」已停用，不会推送")
    elif not any(c.get("enabled") for c in db.list_channels()):
        warnings.append("当前没有启用的推送渠道，确认后只会出现在日历里，不会推送")
    view.update({
        "ready": True, "warnings": warnings, "normalized": item, "preview": preview,
        "diff": _diff_fields(existing, item, ITEM_DIFF_LABELS),
    })
    return view, item


def _build_kind_draft(data, confidence, now):
    data = dict(data)
    existing = None
    if data.get("id"):
        existing = db.get_kind(str(data["id"]))
        if not existing:
            raise AIError("类型不存在", "not_found", 404, field="id")
    missing = []
    name = data.get("name") if "name" in data else (existing or {}).get("name")
    if not str(name or "").strip():
        missing.append("name")
    view = {
        "type": "kind", "mode": "update" if existing else "create",
        "target_id": existing["id"] if existing else "",
        "confidence": confidence, "ready": False, "missing_fields": missing,
        "warnings": [], "resolved": {}, "payload": data,
        "normalized": None, "diff": [], "preview": None,
    }
    if missing:
        view["warnings"].append("缺少必填字段：" + "、".join(MISSING_LABELS[m] for m in missing))
        return view, None
    kind, err = db.normalize_kind(data, existing)
    if err:
        raise AIError(err, "validation_error", 400, field=_guess_field(err))
    view.update({
        "ready": True, "normalized": kind,
        "diff": _diff_fields(existing, kind, KIND_DIFF_LABELS),
        "preview": {"name": kind["name"], "color": kind["color"]},
    })
    return view, kind


def _build_template_draft(data, confidence, now):
    data = dict(data)
    existing = None
    if data.get("id"):
        existing = db.get_template(str(data["id"]))
        if not existing:
            raise AIError("模板不存在", "not_found", 404, field="id")
    missing = []
    for field in ("name", "title_tpl"):
        val = data.get(field) if field in data else (existing or {}).get(field)
        if not str(val or "").strip():
            missing.append(field)
    view = {
        "type": "template", "mode": "update" if existing else "create",
        "target_id": existing["id"] if existing else "",
        "confidence": confidence, "ready": False, "missing_fields": missing,
        "warnings": [], "resolved": {}, "payload": data,
        "normalized": None, "diff": [], "preview": None,
    }
    if missing:
        view["warnings"].append("缺少必填字段：" + "、".join(MISSING_LABELS[m] for m in missing))
        return view, None
    tpl, err = db.normalize_template(data, existing)
    if err:
        raise AIError(err, "validation_error", 400, field=_guess_field(err))
    pv, perr = templates.preview({
        "title_tpl": tpl["title_tpl"], "body_tpl": tpl["body_tpl"], "format": tpl["format"],
    })
    preview = {
        "title": (pv or {}).get("title", ""),
        "body": (pv or {}).get("body", ""),
        "format": tpl["format"],
        "accent": tpl["accent"],
        "template_name": tpl["name"],
        "using": "sample",
    }
    if perr:
        preview["error"] = perr
    view.update({
        "ready": True, "normalized": tpl, "preview": preview,
        "diff": _diff_fields(existing, tpl, TPL_DIFF_LABELS),
    })
    return view, tpl


def _build_draft(typ, data, confidence, now):
    if typ == "item":
        return _build_item_draft(data, confidence, now)
    if typ == "kind":
        return _build_kind_draft(data, confidence, now)
    if typ == "template":
        return _build_template_draft(data, confidence, now)
    raise AIError(f"不支持的草稿类型：{typ}", "validation_error", field="type")


# ---------------- 草稿协议：创建 / 查询 / 丢弃 / 确认 ----------------

def draft_request_types(body):
    """供 server 判断是否需要管理员权限：kind / template 草稿需管理员。"""
    types = set()
    if not isinstance(body, dict):
        return types
    specs = body.get("drafts") if isinstance(body.get("drafts"), list) else [body]
    for spec in specs:
        if isinstance(spec, dict) and spec.get("type"):
            types.add(str(spec.get("type")))
    return types


def draft_type(draft_id):
    row = db.get_ai_draft(str(draft_id or ""))
    return row["type"] if row else ""


def _row_view(row):
    try:
        pv = json.loads(row.get("preview") or "{}")
    except ValueError:
        pv = {}
    if not isinstance(pv, dict):
        pv = {}
    out = dict(pv)
    out.update({
        "id": row["id"], "type": row["type"], "status": row["status"],
        "created_at": row["created_at"], "expires_at": row["expires_at"],
    })
    if row.get("confidence") is not None:
        out["confidence"] = row["confidence"]
    if row.get("applied_at"):
        out["applied_at"] = row["applied_at"]
    if row.get("result_id"):
        out["result_id"] = row["result_id"]
    if row.get("error"):
        out["error"] = row["error"]
    return out


def create_drafts(body):
    body = body if isinstance(body, dict) else {}
    specs = body.get("drafts") if isinstance(body.get("drafts"), list) else [body]
    if not specs:
        raise AIError("drafts 不能为空", "validation_error", field="drafts")
    if len(specs) > MAX_DRAFTS_PER_REQUEST:
        raise AIError(f"单次最多创建 {MAX_DRAFTS_PER_REQUEST} 个草稿", "limit_exceeded")

    now_dt = datetime.now().astimezone().replace(microsecond=0)
    built = []
    for i, spec in enumerate(specs):
        try:
            if not isinstance(spec, dict):
                raise AIError("每个草稿应为对象", "validation_error")
            typ = str(spec.get("type") or "").strip()
            if typ not in DRAFT_TYPES:
                raise AIError(f"不支持的草稿类型：{typ or '（空）'}（可选 item / kind / template）",
                              "validation_error", field="type")
            data = spec.get("data")
            if data is None:
                data = {}
            if not isinstance(data, dict):
                raise AIError("草稿的 data 应为对象", "validation_error", field="data")
            conf = _parse_confidence(spec.get("confidence"))
            view, entity = _build_draft(typ, data, conf, now_dt)
            built.append((typ, conf, view, entity))
        except AIError as exc:
            exc.extra.setdefault("index", i)
            raise

    out = []
    for typ, conf, view, entity in built:
        clean = dict(view.get("payload") or {})
        entity_id = entity["id"] if entity else ""
        row = {
            "id": "d_" + db.new_id(),
            "type": typ,
            "payload": json.dumps({"data": clean, "confidence": conf, "entity_id": entity_id}, ensure_ascii=False),
            "preview": json.dumps(view, ensure_ascii=False),
            "confidence": conf,
            "status": "pending",
            "created_at": now_dt.isoformat(),
            "expires_at": (now_dt + timedelta(hours=DRAFT_TTL_HOURS)).isoformat(),
            "applied_at": None,
            "result_id": "",
            "error": "",
        }
        db.create_ai_draft(row)
        out.append(_row_view(row))
    return {"ok": True, "drafts": out}


def list_drafts(status=""):
    db.expire_ai_drafts(db.now_iso())
    rows = db.list_ai_drafts(status=status or "", limit=100)
    return {"ok": True, "drafts": [_row_view(r) for r in rows]}


def get_draft(draft_id):
    db.expire_ai_drafts(db.now_iso())
    row = db.get_ai_draft(str(draft_id or ""))
    if not row:
        raise AIError("草稿不存在", "not_found", 404)
    return {"ok": True, "draft": _row_view(row)}


def discard_draft(draft_id):
    db.expire_ai_drafts(db.now_iso())
    row = db.get_ai_draft(str(draft_id or ""))
    if not row:
        raise AIError("草稿不存在", "not_found", 404)
    if row["status"] == "confirmed":
        raise AIError("草稿已确认并落库，不能丢弃", "already_confirmed", 400)
    if row["status"] != "discarded":
        db.update_ai_draft(row["id"], status="discarded")
    row = db.get_ai_draft(row["id"])
    return {"ok": True, "draft": _row_view(row)}


def confirm_draft(draft_id, body):
    body = body if isinstance(body, dict) else {}
    if body.get("confirm") is not True:
        raise AIError("需要用户确认后才能写入：请在请求体传入 confirm: true",
                      "confirmation_required", 400)
    db.expire_ai_drafts(db.now_iso())
    row = db.get_ai_draft(str(draft_id or ""))
    if not row:
        raise AIError("草稿不存在", "not_found", 404)
    if row["status"] == "confirmed":
        return {"ok": True, "applied": True, "already_applied": True, "draft": _row_view(row)}
    if row["status"] == "discarded":
        raise AIError("草稿已丢弃，无法确认", "draft_discarded", 400)
    if row["status"] == "expired":
        raise AIError("草稿已过期，请重新生成", "draft_expired", 400)

    overrides = body.get("data")
    if overrides is not None and not isinstance(overrides, dict):
        raise AIError("data 应为对象（用于确认前修改草稿字段）", "validation_error", field="data")
    try:
        payload = json.loads(row["payload"] or "{}")
    except ValueError:
        payload = {}
    data = dict(payload.get("data") or {})
    if overrides:
        data.update(overrides)
    conf = payload.get("confidence")
    now_dt = datetime.now().astimezone().replace(microsecond=0)
    view, entity = _build_draft(row["type"], data, conf, now_dt)
    if not view.get("ready"):
        labels = "、".join(MISSING_LABELS.get(m, m) for m in view.get("missing_fields") or [])
        raise AIError(f"草稿信息不完整，缺少：{labels}", "needs_info", 400,
                      missing_fields=view.get("missing_fields") or [])

    # 新建草稿沿用创建时预览里的 id，保证「预览看到的 id」=「确认后落库的 id」
    entity_id = str(payload.get("entity_id") or "")
    if entity is not None and view.get("mode") == "create" and entity_id:
        getter = {"item": db.get_item, "kind": db.get_kind, "template": db.get_template}[row["type"]]
        if not getter(entity_id):
            entity["id"] = entity_id
            if isinstance(view.get("normalized"), dict):
                view["normalized"]["id"] = entity_id

    is_update = view.get("mode") == "update"
    if row["type"] == "item":
        item = entity
        if is_update:
            db.clear_pending_occurrences(item["id"])
        db.save_item(item)
        schedule.materialize(days=60)
        db.add_log(event="item", status="ok", item_id=item["id"], item_title=item["title"],
                   detail=f"AI 草稿确认：{'更新' if is_update else '新增'}事项「{item['title']}」",
                   extra={"ai_draft": row["id"], "confidence": conf, "source": "ai"})
        result, result_id = {"item": item}, item["id"]
    elif row["type"] == "kind":
        kind = entity
        db.save_kind(kind)
        db.add_log(event="config", status="ok",
                   detail=f"AI 草稿确认：{'更新' if is_update else '新增'}事项类型「{kind['name']}」",
                   extra={"ai_draft": row["id"], "confidence": conf})
        result, result_id = {"kind": kind}, kind["id"]
    else:
        saved = db.save_template(entity)
        db.add_log(event="config", status="ok",
                   detail=f"AI 草稿确认：{'更新' if is_update else '新增'}推送模板「{saved['name']}」",
                   extra={"ai_draft": row["id"], "confidence": conf})
        result, result_id = {"template": templates.template_view(saved)}, saved["id"]

    view["result"] = result
    view["applied_at"] = now_dt.isoformat()
    db.update_ai_draft(
        row["id"], status="confirmed", applied_at=now_dt.isoformat(), result_id=result_id, error="",
        payload=json.dumps({"data": dict(view.get("payload") or data), "confidence": conf,
                            "entity_id": entity_id}, ensure_ascii=False),
        preview=json.dumps(view, ensure_ascii=False),
    )
    return {"ok": True, "applied": True, "draft": _row_view(db.get_ai_draft(row["id"]))}


def confirm_batch(body):
    body = body if isinstance(body, dict) else {}
    if body.get("confirm") is not True:
        raise AIError("需要用户确认后才能写入：请在请求体传入 confirm: true",
                      "confirmation_required", 400)
    ids = body.get("ids")
    if not isinstance(ids, list) or not ids:
        raise AIError("ids 应为非空数组", "validation_error", field="ids")
    if len(ids) > MAX_CONFIRM_BATCH:
        raise AIError(f"单次最多确认 {MAX_CONFIRM_BATCH} 个草稿", "limit_exceeded")
    edits = body.get("data") if isinstance(body.get("data"), dict) else {}
    results = []
    for raw_id in ids:
        did = str(raw_id)
        sub = {"confirm": True}
        if isinstance(edits.get(did), dict):
            sub["data"] = edits[did]
        try:
            res = confirm_draft(did, sub)
            results.append({"id": did, "ok": True, "draft": res["draft"]})
        except AIError as exc:
            results.append({"id": did, "ok": False, "error": exc.message, "code": exc.code})
    return {"ok": all(r["ok"] for r in results), "results": results}


# ---------------- 规则层时间换算接口 ----------------

def resolve_time_api(body):
    body = body if isinstance(body, dict) else {}
    base_raw = body.get("base")
    try:
        base = date.fromisoformat(str(base_raw)[:10]) if base_raw not in (None, "") else date.today()
    except ValueError:
        raise AIError("base 应为 YYYY-MM-DD", "validation_error", field="base")
    out = {"ok": True, "base": base.isoformat(), "today": date.today().isoformat()}
    try:
        if body.get("expr") not in (None, ""):
            r = timeresolve.resolve_datetime(str(body["expr"]), base)
            out.update({
                "date": r["date"], "time": r.get("time"), "weekday": r["weekday"],
                "explanation": r["explanation"],
            })
            if r.get("datetime"):
                out["datetime"] = r["datetime"]
        if body.get("time_expr") not in (None, ""):
            r = timeresolve.resolve_datetime(str(body["time_expr"]), base)
            if not r.get("time"):
                raise ValueError(f"无法识别的时间表达：{body['time_expr']}")
            out["time"] = r["time"]
            if out.get("date"):
                out["datetime"] = f"{out['date']}T{r['time']}"
            out.setdefault("explanation", r["explanation"])
        if body.get("lead_expr") not in (None, ""):
            lm = timeresolve.resolve_lead(str(body["lead_expr"]))
            out["lead_minutes"] = lm
            out["lead_text"] = templates.lead_text_of(lm)
    except ValueError as exc:
        msg = str(exc)
        code = "time_unresolved" if "无法识别" in msg else "validation_error"
        raise AIError(msg, code, 400)
    if not any(body.get(k) not in (None, "") for k in ("expr", "time_expr", "lead_expr")):
        raise AIError("请提供 expr（日期/时刻）、time_expr 或 lead_expr", "validation_error")
    return out


# ---------------- 能力清单（GET /api/ai/manifest） ----------------

ENDPOINTS = [
    {"method": "GET", "path": "/api/ai/manifest", "group": "ai",
     "summary": "读取本能力清单（AI 首个调用；含字段说明、枚举、时间规则、错误码与流程）"},
    {"method": "GET", "path": "/api/ai/openapi.json", "group": "ai",
     "summary": "OpenAPI 3.1 文档，可直接生成函数/工具调用"},
    {"method": "POST", "path": "/api/ai/resolve-time", "group": "ai",
     "summary": "规则层时间换算：自然语言日期/时刻/提前量 → 具体值（不要自己算日期）",
     "body": {"expr": "日期或日期+时刻，如 下周三下午三点", "time_expr": "单独的时刻，如 下午3点",
              "lead_expr": "提前提醒，如 提前3天", "base": "基准日 YYYY-MM-DD，默认今天（三者至少给一个）"}},
    {"method": "POST", "path": "/api/ai/drafts", "group": "ai",
     "summary": "创建草稿（单条或批量）；只校验并生成预览/缺失字段，不写任何真实数据表",
     "body": {"drafts": "[{type: item|kind|template, data: {...}, confidence: 0~1}]；省略 drafts 可直接传单个草稿对象"},
     "note": "kind / template 草稿需要管理员"},
    {"method": "GET", "path": "/api/ai/drafts", "group": "ai",
     "summary": "列出草稿（?status=pending|confirmed|discarded|expired 过滤）"},
    {"method": "GET", "path": "/api/ai/drafts/{id}", "group": "ai",
     "summary": "查看单个草稿：normalized / preview / missing_fields / warnings / diff"},
    {"method": "POST", "path": "/api/ai/drafts/{id}/confirm", "group": "ai",
     "summary": "用户确认后落库（confirm 必须严格为 true）",
     "body": {"confirm": "必须为布尔 true", "data": "可选：用户核对时修改的字段（合并后重新校验）"},
     "note": "kind / template 草稿需要管理员；已确认的草稿重复确认幂等"},
    {"method": "POST", "path": "/api/ai/drafts/confirm", "group": "ai",
     "summary": "批量确认草稿（逐条返回结果）",
     "body": {"ids": ["d_..."], "confirm": True, "data": "{草稿ID: 修改字段} 可选"}},
    {"method": "DELETE", "path": "/api/ai/drafts/{id}", "group": "ai",
     "summary": "丢弃草稿（已确认落库的不能丢弃）"},

    {"method": "GET", "path": "/api/state", "group": "core",
     "summary": "全量状态：事项 / 类型（内置含域名到期）/ 日子卡片（倒数日与正数日）/ 时区清单 / 渠道（凭据脱敏）/ 模板（含适用类型）/ 未来寄语（不含密文与正文）/ 发件邮箱（smtp，脱敏）/ 日志 / 即将触发"},
    {"method": "GET", "path": "/api/calendar", "group": "core",
     "summary": "按 ?start=&end= 展开日历（事项实例 + 农历/节气/节日），范围 ≤ 400 天"},
    {"method": "GET", "path": "/api/logs", "group": "core",
     "summary": "查询日志 ?limit=&status=&event=&channel_id=&q="},
    {"method": "POST", "path": "/api/items", "group": "core",
     "summary": "直接新建/更新事项（页面表单用；AI 应改走草稿协议，避免绕过确认门）",
     "body": {"id": "更新时必填", "kind": "类型 id", "title": "≤120 字", "date": "YYYY-MM-DD",
              "time": "HH:MM", "repeat": "once|daily|weekly|monthly|yearly", "lead_minutes": "分钟",
              "priority": "0 普通（缺省，不显示徽标）/ 1 重要（可选）",
              "tz": "IANA 时区，如 Asia/Shanghai；留空跟随服务器（可选）",
              "channel_id": "留空 = 跟随全局默认渠道（未设置时发到所有启用渠道）",
              "template_id": "可选，事项专用模板 id（优先级最高；留空自动匹配；先看 GET /api/state 的 templates[].id）",
              "note": "≤2000 字",
              "其他": "calendar/interval/weekdays/month_weekday/end_date/end_count/all_day/enabled/completed/source/confidence"}},
    {"method": "POST", "path": "/api/counters", "group": "core",
     "summary": "新建/更新日子卡片（倒数日或正数日，钉在日历右下角）",
     "body": {"id": "更新时必填", "title": "≤40 字", "date": "YYYY-MM-DD", "mode": "countdown（倒数日）| countup（正数日）", "color": "#RRGGBB 可选"}},
    {"method": "DELETE", "path": "/api/counters?id=", "group": "core", "summary": "删除日子卡片"},
    {"method": "POST", "path": "/api/items/complete", "group": "core",
     "summary": "标记事项完成 / 取消完成", "body": {"id": "事项 id", "completed": True}},
    {"method": "DELETE", "path": "/api/items?id=", "group": "core", "summary": "删除事项"},
    {"method": "POST", "path": "/api/kinds", "group": "core", "summary": "新建/更新当前用户空间的事项类型（个人资源，无需管理员）",
     "admin": False, "body": {"id": "更新时必填", "name": "≤20 字，唯一", "color": "#RRGGBB"}},
    {"method": "DELETE", "path": "/api/kinds?id=", "group": "core",
     "summary": "删除当前用户空间的事项类型（内置或被事项引用时不可删）", "admin": False},
    {"method": "POST", "path": "/api/templates", "group": "core", "summary": "新建/更新当前用户空间的推送模板（个人资源，无需管理员）",
     "admin": False, "body": {"id": "更新时必填", "name": "≤30 字", "format": "text|card",
                              "accent": "主题色 key", "title_tpl": "≤200 字，必填", "body_tpl": "≤2000 字",
                              "is_default": "布尔（全局默认）", "kind_id": "可选：适用事项类型 id（留空为通用）；事项专用与渠道绑定均未指定时优先用该类型专属模板"}},
    {"method": "POST", "path": "/api/templates/preview", "group": "core",
     "summary": "渲染模板预览（当前用户空间，无需管理员）", "admin": False,
     "body": {"title_tpl": "...", "body_tpl": "...", "format": "text|card", "item_id": "可选：用真实事项渲染", "kind_id": "可选：示例数据按该类型切换"}},
    {"method": "DELETE", "path": "/api/templates?id=", "group": "core",
     "summary": "删除当前用户空间的推送模板（内置模板不可删）", "admin": False},
    {"method": "POST", "path": "/api/channels", "group": "core",
     "summary": "新建推送渠道（当前用户空间；Webhook/密钥/邮箱授权码等凭据请由用户在页面填写，不要写入对话）",
     "admin": False,
     "body": {"name": "≤60 字", "type": "feishu|dingtalk|webhook|email", "enabled": "1/0",
              "template_id": "可选，绑定模板", "webhook": "飞书/钉钉机器人地址（写）", "secret": "加签密钥（写）",
              "url": "通用 webhook 地址（写）", "to": "邮箱渠道收件人（写）"}},
    {"method": "POST", "path": "/api/channels/{id}", "group": "core",
     "summary": "更新当前用户空间的推送渠道（secret 留空表示保留原值）", "admin": False},
    {"method": "POST", "path": "/api/channels/{id}/test", "group": "core",
     "summary": "向当前用户空间的渠道发送测试消息", "admin": False},
    {"method": "DELETE", "path": "/api/channels?id=", "group": "core",
     "summary": "删除当前用户空间的推送渠道及其凭据", "admin": False},
    {"method": "POST", "path": "/api/smtp", "group": "core",
     "summary": "保存发件邮箱（SMTP）配置（单份；密码/授权码留空保持原值，绝不回显）", "admin": False,
     "body": {"host": "smtp 主机名", "port": "1-65535", "security": "ssl|starttls|none",
              "username": "登录账号（缺省取发件地址）", "password": "密码/授权码（写）", "from_addr": "发件人地址", "from_name": "可选"}},
    {"method": "DELETE", "path": "/api/smtp", "group": "core",
     "summary": "删除发件邮箱（SMTP）配置", "admin": False},
    {"method": "POST", "path": "/api/smtp/test", "group": "core",
     "summary": "用发件邮箱发送测试邮件（当前用户空间）", "admin": False, "body": {"to": "收件邮箱，缺省用发件人地址"}},
    {"method": "POST", "path": "/api/run-due", "group": "core",
     "summary": "立即执行一次到期检查（投递到期提醒、未来寄语与每日推送）"},
    {"method": "POST", "path": "/api/capsules", "group": "core",
     "summary": "封存一封未来寄语：封存后不可读不可改，到期邮件送达；AI 不得代用户自动确认封存",
     "body": {"recipient": "收件邮箱", "deliver_at": "YYYY-MM-DDTHH:MM（晚于当前时间的整分钟，至少下一分钟；最多 100 年）",
              "salutation": "信件抬头，可选 ≤40 字，默认「致未来的你」",
              "subject": "可选 ≤120 字", "body": "正文（封存后任何接口都不再返回）"}},
    {"method": "POST", "path": "/api/capsules/{id}/retry", "group": "core",
     "summary": "重试投递失败的未来寄语"},
    {"method": "DELETE", "path": "/api/capsules?id=", "group": "core",
     "summary": "销毁未来寄语（未送达会同时删除密钥；不可恢复）"},
    {"method": "GET", "path": "/api/daily", "group": "core",
     "summary": "读取每日推送模块配置与预览（天气数据源暂未接入，温馨小文案可用）"},
    {"method": "POST", "path": "/api/daily", "group": "core",
     "summary": "保存每日推送模块配置（凭据仍走渠道，不在此接口传 webhook/密码）",
     "body": {"enabled": "0 或 1", "time": "HH:MM", "tz": "可选 IANA 时区", "channel_id": "目标推送渠道 id",
              "content_mode": "quote（温馨小文案）或 weather（天气，预留）", "quotes": "自定义文案数组或换行文本（可空）",
              "weather_city": "城市名（预留字段）", "format": "card|text", "accent": "主题色"}},
    {"method": "POST", "path": "/api/daily/preview", "group": "core",
     "summary": "按给定草稿配置预览每日推送内容（不写库不发送）", "body": {"fields": "同 /api/daily，部分字段即可"}},
    {"method": "POST", "path": "/api/daily/test", "group": "core",
     "summary": "立即向指定渠道发送一次每日推送测试", "body": {"channel_id": "目标渠道 id（可带其它配置字段）"}},
]


def manifest(base_path="/"):
    """返回机器可读的能力清单（AI / Agent 的操作协议）。"""
    base = str(base_path or "/").rstrip("/") or "/"
    return {
        "app": "papercrane",
        "display_name": "小纸鹤",
        "version": APP_VERSION,
        "api_version": API_VERSION,
        "audience": "AI 助手 / Agent —— 二期「AI 协助设置」的接口契约与工具清单",
        "base_path": base,
        "content_type": "application/json; charset=utf-8",
        "auth": {
            "gateway": "通过飞牛统一网关访问时由网关校验飞牛登录态并注入 X-Trim-Userid / X-Trim-Isadmin；应用按该账号自动免登录，数据按用户隔离",
            "local": "本地直连必须先 POST /api/auth/login（或 /api/auth/register）获取 HttpOnly 会话 Cookie（pc_session），并在所有 POST/DELETE 请求携带自定义头 X-Papercrane-Request: 1",
            "scope": "所有 AI 接口仅在当前已认证用户自己的数据库与凭据空间内读写；忽略请求体里任何 user_id 字段，绝不跨用户操作",
            "admin": "类型、模板、渠道、SMTP 均为当前用户空间内的个人资源，各用户可管理自己的资源（无需系统管理员）；用户与注册管理接口不开放给 AI",
        },
        "principles": [
            "时间只由规则层计算：把用户说的相对时间原样放进 date_expr / time_expr / lead_expr，或先调 /api/ai/resolve-time；LLM 不要自己算日期、星期与农历",
            "AI 不能静默写库：一切写入先创建草稿（POST /api/ai/drafts），把 normalized / preview / missing_fields / warnings 展示给用户核对，用户确认后才以 confirm=true 落库",
            "缺字段不猜测：草稿返回 missing_fields 时，先向用户追问并把答案写进 data 再重新创建或确认时用 data 覆盖",
            "一次只做一件事：更新已有事项时把 id 放进 data，只写要改的字段；批量需求用 drafts 数组，逐条确认或批量确认",
            "凭据不进对话：Webhook 地址、加签密钥、SMTP 授权码、模型 API Key 一律不要让用户发在对话里，也不要写进日志；渠道与 SMTP 由用户在页面填写",
            "未来寄语封存后不可读不可改：AI 接口不提供任何读取寄语抬头/标题/正文的能力，也不得替用户自动确认封存",
            "多用户隔离与敏感边界：AI 只操作当前登录用户自己的数据空间；备份导出/还原（可能含 SMTP 授权码与 Webhook 密钥）、注册登录与用户权限管理不在 AI 端点清单内，须由用户在网页本人操作",
        ],
        "workflow": [
            {"step": 1, "do": "GET /api/ai/manifest 读本清单；需要了解现状时 GET /api/state（类型、渠道、模板、事项）"},
            {"step": 2, "do": "把用户自然语言解析成语义字段：type、data、confidence；相对时间原样写入 date_expr / time_expr / lead_expr（不要换算）"},
            {"step": 3, "do": "POST /api/ai/drafts 创建草稿；拿到 id、ready、missing_fields、warnings、normalized、preview（含触发时刻与消息样式）"},
            {"step": 4, "do": "把预览用自然语言复述给用户核对；missing_fields 非空就先追问，补齐后重建草稿"},
            {"step": 5, "do": "用户明确确认后 POST /api/ai/drafts/{id}/confirm，body 至少 {\"confirm\": true}；用户当场改的字段放进 data"},
            {"step": 6, "do": "返回 applied=true 与 result；需要时可 GET /api/state 复核。不要跳过第 4 步"},
        ],
        "draft_protocol": {
            "create": "POST /api/ai/drafts",
            "single_example": {"type": "item", "confidence": 0.93, "data": {"title": "交房租", "kind": "todo", "date_expr": "下周三", "time_expr": "上午10点", "lead_expr": "提前1天"}},
            "batch_example": {"drafts": [
                {"type": "item", "confidence": 0.9, "data": {"title": "交房租", "date_expr": "下周三", "time_expr": "上午10点"}},
                {"type": "item", "confidence": 0.85, "data": {"title": "妈妈生日", "kind": "birthday", "date": "1970-08-15", "calendar": "lunar", "repeat": "yearly", "lead_expr": "提前7天"}},
            ]},
            "confirm": "POST /api/ai/drafts/{id}/confirm  body: {\"confirm\": true, \"data\": {可选：用户修改的字段}}",
            "batch_confirm": "POST /api/ai/drafts/confirm  body: {\"ids\": [\"d_...\"], \"confirm\": true, \"data\": {\"d_...\": {可选修改}}}",
            "discard": "DELETE /api/ai/drafts/{id}",
            "ttl_hours": DRAFT_TTL_HOURS,
            "statuses": list(DRAFT_STATUSES),
            "rules": [
                "创建草稿不写 items / kinds / templates 任何真实数据表",
                "confirm 必须严格为布尔 true，否则返回 code=confirmation_required",
                "确认前可传 data 覆盖草稿字段（等同用户在确认卡片上修改），合并后会重新校验",
                "已确认草稿重复确认幂等（already_applied=true），不会重复创建；已确认不可丢弃",
                "草稿 24 小时过期，过期后需重新创建；相对时间在创建草稿时已按当天换算并冻结",
                "确认成功会写入诊断日志（事项变更 / 渠道配置），extra 带 ai_draft 与 confidence",
            ],
        },
        "draft_types": {
            "item": {
                "description": "日程 / 日常待办 / 会员到期 / 域名到期 / 生日提醒 / 纪念日（或自定义类型）；data 里带 id 表示更新已有事项（只写要改的字段）",
                "fields": {
                    "id": "可选；带 id 为更新，否则新建",
                    "title": "必填，≤120 字",
                    "kind": "事项类型 id，缺省 todo；先看 GET /api/state 的 kinds[].id，或用 kind 草稿新建",
                    "date": "YYYY-MM-DD；也可直接写自然语言（交给规则层换算）",
                    "date_expr": "自然语言日期/时刻，如 下周三 / 明天下午三点 / 2027年1月15日；由规则层换算",
                    "time": "HH:MM，缺省 09:00",
                    "time_expr": "自然语言时刻，如 下午三点 / 9:30",
                    "repeat": "once | daily | weekly | monthly | yearly，缺省 once",
                    "calendar": "solar | lunar；lunar 仅支持 repeat=yearly（按农历生日/纪念日）",
                    "interval": "重复间隔 1–100，缺省 1",
                    "weekdays": "repeat=weekly 时生效：1=周一…7=周日，逗号分隔，如 '1,3,5'；缺省取起始日的星期",
                    "month_weekday": "repeat=monthly 时生效：'第几个,星期几'，如 '3,1' 每月第 3 个周一、'-1,5' 每月最后一个周五；缺省用起始日号数",
                    "end_date": "重复截止日期 YYYY-MM-DD，不能早于 date",
                    "end_count": "重复总次数（含首次）0–10000，0 表示不限",
                    "lead_minutes": "提前提醒分钟数 0–525600（365 天），0 为准点",
                    "lead_expr": "自然语言提前量：提前3天 / 提前2小时 / 30分钟 / 半小时",
                    "priority": "0 普通（缺省，不显示徽标）/ 1 重要（显示「重要」徽标，模板变量 {{priority}} 输出「重要」）",
                    "tz": "IANA 时区 id（见 GET /api/state 的 timezones[].id，如 Asia/Shanghai / America/New_York）；留空跟随服务器时区。日期与时间按该时区的墙上时间解释并按此时区推送",
                    "channel_id": "绑定渠道 id；留空 = 跟随全局默认渠道（未设置时发到所有启用渠道）",
                    "template_id": "可选，事项专用模板 id（优先级最高；留空 = 自动匹配，可先看 GET /api/state 的 templates[].id）",
                    "enabled": "1/0，缺省 1",
                    "all_day": "1/0，缺省 0",
                    "completed": "1/0，缺省 0",
                    "note": "备注 ≤2000 字",
                },
                "computed_by_rule_layer": ["date_expr", "time_expr", "lead_expr"] ,
                "draft_includes": ["normalized（规范化后的事项，source=ai、confidence 已写入）", "preview.occurrences（未来最多 5 次触发：due / notify）", "preview.message_preview（按绑定或默认模板渲染的真实消息样式）", "preview.countdown / lead_text", "diff（更新时字段前后对比）", "warnings（无触发日期、渠道停用、无启用渠道等）"],
                "example": {"type": "item", "confidence": 0.93, "data": {"title": "交房租", "kind": "todo", "date_expr": "下周三", "time_expr": "上午10点", "lead_expr": "提前1天"}},
            },
            "kind": {
                "description": "自定义事项类型；带 id 为改名/改色（内置类型也可改名改色，但不可删除）",
                "fields": {"id": "可选；带 id 为更新", "name": "必填，≤20 字，唯一", "color": "必填新建议 #RRGGBB，缺省 #60a5fa"},
                "example": {"type": "kind", "confidence": 0.95, "data": {"name": "还款日", "color": "#22c55e"}},
            },
            "template": {
                "description": "推送模板（文本/卡片）；带 id 为更新。内置模板可改不可删",
                "fields": {
                    "id": "可选；带 id 为更新",
                    "name": "必填，≤30 字",
                    "format": "text | card，缺省 text",
                    "accent": "主题色：" + " | ".join(db.TEMPLATE_ACCENTS),
                    "title_tpl": "必填，≤200 字，可用 {{变量}}",
                    "body_tpl": "≤2000 字，可用 {{变量}} 与 {{#if 变量}}…{{/if}}",
                    "is_default": "是否设为全局默认模板（true/false）",
                    "kind_id": "适用事项类型 id（留空=通用）；事项专用模板与渠道显式绑定都未指定时，优先用该类型专属模板",
                },
                "syntax": ["{{变量}} 替换；未知变量原样保留", "{{#if 变量}}…{{/if}}：变量为空/空白时隐藏整段"],
                "example": {"type": "template", "confidence": 0.9, "data": {"name": "房租提醒", "format": "card", "accent": "green", "title_tpl": "{{title}}", "body_tpl": "**{{kind}}** · {{days_text}}\n\n时间：{{due}}{{#if note}}\n备注：{{note}}{{/if}}"}},
            },
        },
        "enums": {
            "item.kind": "来自 GET /api/state 的 kinds[].id（内置：todo 日常待办 / subscription 会员到期 / domain 域名到期 / birthday 生日提醒 / anniversary 纪念日；可自定义）",
            "item.priority": {"0": "普通（不显示徽标，模板变量为空）", "1": "重要（显示徽标，模板变量为「重要」）"},
            "item.tz": "IANA 时区 id，或留空（跟随服务器）；可用值见 GET /api/state 的 timezones",
            "counter_mode": {"countdown": "倒数日（目标日还有几天）", "countup": "正数日（起始日已经几天）"},
            "template_resolution": ["事项专用模板（items.template_id）", "渠道显式绑定 template_id", "事项类型专属模板（kind_id = item.kind）", "全局默认模板（is_default）", "内置简洁文本兜底"],
            "repeat": {"once": "仅一次", "daily": "每天", "weekly": "每周", "monthly": "每月", "yearly": "每年"},
            "calendar": {"solar": "公历", "lunar": "农历（仅 yearly）"},
            "weekdays": "1=周一 … 7=周日，逗号分隔",
            "month_weekday": "'第几个,星期几'，第几个取 1–5 或 -1（最后一个）",
            "channel_types": {"feishu": "飞书机器人 Webhook + 加签", "dingtalk": "钉钉机器人 Webhook + 加签", "webhook": "通用 Webhook（JSON）", "email": "邮箱（SMTP 直连）"},
            "template_formats": ["text", "card"],
            "template_accents": list(db.TEMPLATE_ACCENTS),
            "template_variables": [v[0] for v in templates.VARIABLES],
            "item_source": sorted(db.VALID_ITEM_SOURCES),
        },
        "time_resolution": {
            "endpoint": "POST /api/ai/resolve-time",
            "why": "LLM 算日期容易幻觉：把用户原话里的时间表达原样交给规则层，得到确定的公历日期与时刻",
            "request": {"expr": "日期或日期+时刻", "time_expr": "单独的时刻", "lead_expr": "提前量", "base": "基准日 YYYY-MM-DD，默认今天"},
            "supported": [
                "绝对日期：2026-12-31 / 2026/12/31 / 2026年12月31日 / 12月31日（今年已过自动取明年）/ 31日（本月已过取下月）",
                "相对日：今天 明天 后天 大后天 昨天 前天",
                "星期：周三 / 星期三 / 礼拜三（最近一次）；本周三 / 这周三；下周三；下下周三；上周三",
                "偏移：3天后 / 两周后 / 1个月后 / 1年后（支持中文数字）",
                "时刻：15:00 / 15点 / 15点30分 / 下午三点半 / 晚上8点 / 上午9点一刻 / 凌晨12点 / 中午1点",
                "提前量：提前3天 / 提前2小时 / 提前30分钟 / 半小时 / 1周 / 纯数字按分钟",
            ],
            "examples": [
                {"request": {"expr": "下周三下午三点", "base": "2026-12-26"}, "result": {"date": "2026-12-30", "time": "15:00", "weekday": "周三"}},
                {"request": {"expr": "明天", "base": "2026-12-26"}, "result": {"date": "2026-12-27"}},
                {"request": {"lead_expr": "提前3天"}, "result": {"lead_minutes": 4320, "lead_text": "提前 3 天"}},
                {"request": {"expr": "1月15日", "base": "2026-12-26"}, "result": {"date": "2027-01-15"}},
            ],
            "draft_shorthand": "item 草稿的 data 也可直接写 date_expr / time_expr / lead_expr，创建草稿时规则层自动换算并冻结，结果在 draft.resolved",
            "limits": "范围外表达返回 400 code=time_unresolved；规则层不做农历换算（农历请用 calendar=lunar + repeat=yearly）",
        },
        "endpoints": ENDPOINTS,
        "errors": {
            "shape": {"ok": False, "error": "中文错误说明", "code": "错误码", "field": "可选：出错的字段名"},
            "codes": {
                "confirmation_required": "未传 confirm: true，拒绝写入",
                "validation_error": "字段校验失败（field 指出字段）",
                "time_unresolved": "时间表达无法被规则层识别",
                "needs_info": "草稿缺少必填字段（missing_fields 列出）",
                "not_found": "事项/类型/模板/草稿不存在",
                "already_confirmed": "草稿已确认落库，不能丢弃",
                "draft_discarded": "草稿已丢弃",
                "draft_expired": "草稿已过期，请重新创建",
                "limit_exceeded": "超过单次数量限制",
            },
        },
        "limits": {
            "max_drafts_per_request": MAX_DRAFTS_PER_REQUEST,
            "max_confirm_batch": MAX_CONFIRM_BATCH,
            "draft_ttl_hours": DRAFT_TTL_HOURS,
            "calendar_range_days": 400,
            "title_max": 120, "note_max": 2000, "kind_name_max": 20, "template_name_max": 30,
            "template_title_max": 200, "template_body_max": 2000,
        },
        "phase2_reserved": {
            "note": "二期「AI 协助设置」的模型配置与对话入口将基于本清单实现；下列为规划预留，当前版本未提供",
            "planned": [
                "POST /api/ai/provider：通用大模型 API 配置（base_url / api_key / model，兼容主流对话补全协议，密钥独立存于私有凭据文件）",
                "POST /api/ai/chat：自然语言 → 结构化草稿（内部走与 /api/ai/drafts 相同的校验与确认门）",
                "MCP Server / 机器人入口：复用本清单的 endpoints 与草稿协议",
            ],
            "secrets_reserved_key": "_llm",
        },
    }


# ---------------- OpenAPI 3.1（GET /api/ai/openapi.json） ----------------

_ITEM_PROPS = {
    "id": {"type": "string", "description": "带 id 表示更新已有事项"},
    "kind": {"type": "string", "default": "todo", "description": "事项类型 id"},
    "title": {"type": "string", "maxLength": 120},
    "note": {"type": "string", "maxLength": 2000},
    "date": {"type": "string", "description": "YYYY-MM-DD，或自然语言日期（规则层换算）"},
    "date_expr": {"type": "string", "description": "自然语言日期/时刻，仅草稿；由规则层换算"},
    "time": {"type": "string", "default": "09:00"},
    "time_expr": {"type": "string", "description": "自然语言时刻，仅草稿"},
    "repeat": {"type": "string", "enum": ["once", "daily", "weekly", "monthly", "yearly"], "default": "once"},
    "calendar": {"type": "string", "enum": ["solar", "lunar"], "default": "solar"},
    "interval": {"type": "integer", "minimum": 1, "maximum": 100, "default": 1},
    "weekdays": {"type": "string", "description": "1=周一…7=周日，逗号分隔"},
    "month_weekday": {"type": "string", "description": "第几个,星期几，如 3,1 或 -1,5"},
    "end_date": {"type": "string", "description": "YYYY-MM-DD"},
    "end_count": {"type": "integer", "minimum": 0, "maximum": 10000},
    "lead_minutes": {"type": "integer", "minimum": 0, "maximum": 525600},
    "lead_expr": {"type": "string", "description": "自然语言提前量，如 提前3天"},
    "channel_id": {"type": "string", "description": "留空 = 跟随全局默认渠道（未设置时发到所有启用渠道）"},
    "template_id": {"type": "string", "description": "可选，事项专用模板 id；留空 = 按渠道/类型/默认自动匹配"},
    "enabled": {"type": "integer", "enum": [0, 1]},
    "all_day": {"type": "integer", "enum": [0, 1]},
    "completed": {"type": "integer", "enum": [0, 1]},
    "source": {"type": "string", "enum": ["manual", "ai"]},
    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
}


def openapi(base_path="/"):
    """生成 OpenAPI 3.1 文档（覆盖 AI 草稿协议与核心业务接口）。"""
    prefix = "" if str(base_path or "/") in ("", "/") else str(base_path).rstrip("/")

    def ref(name):
        return {"$ref": f"#/components/schemas/{name}"}

    def resp(desc="成功", schema=None):
        return {"description": desc, "content": {"application/json": {"schema": schema or {"type": "object"}}}}

    err_resp = {"$ref": "#/components/responses/Error"}

    def op(summary, description="", *, params=None, body=None, schema=None, admin=False, tags=None):
        o = {"summary": summary, "tags": tags or ["ai"]}
        if description:
            o["description"] = description
        if params:
            o["parameters"] = params
        if body is not None:
            o["requestBody"] = {"required": True, "content": {"application/json": {"schema": body}}}
        o["x-admin-required"] = bool(admin)
        responses = {"200": resp("成功", schema), "400": err_resp, "403": err_resp, "404": err_resp}
        o["responses"] = responses
        return o

    def qparam(name, desc, required=False):
        return {"name": name, "in": "query", "required": required, "schema": {"type": "string"}, "description": desc}

    def id_param(name="id", desc="草稿 id"):
        return {"name": name, "in": "path", "required": True, "schema": {"type": "string"}, "description": desc}

    paths = {
        "/api/ai/manifest": {"get": op("读取 AI 能力清单", "机器可读的工具清单：字段说明、枚举、时间规则、错误码与操作流程。", schema={"type": "object"})},
        "/api/ai/openapi.json": {"get": op("读取 OpenAPI 3.1 文档", schema={"type": "object"})},
        "/api/ai/resolve-time": {"post": op(
            "规则层时间换算",
            "把自然语言日期/时刻/提前量换算为确定值；LLM 不要自己算日期。",
            body=ref("ResolveTimeRequest"), schema=ref("ResolveTimeResult"))},
        "/api/ai/drafts": {
            "post": op(
                "创建草稿（单条或批量）",
                "只校验并生成预览，不写入真实数据表；kind/template 草稿需要管理员。返回 draft.ready / missing_fields / normalized / preview / warnings / diff。",
                body=ref("DraftRequest"), schema=ref("DraftCreateResult")),
            "get": op("列出草稿", params=[qparam("status", "pending | confirmed | discarded | expired")], schema=ref("DraftListResult")),
        },
        "/api/ai/drafts/{id}": {
            "get": op("查看单个草稿", params=[id_param()], schema=ref("DraftResult")),
            "delete": op("丢弃草稿", params=[id_param()], schema=ref("DraftResult")),
        },
        "/api/ai/drafts/{id}/confirm": {"post": op(
            "确认草稿并落库",
            "必须 confirm: true；可在 data 里传用户在确认卡片上修改的字段。已确认草稿重复确认幂等。kind/template 需要管理员。",
            params=[id_param()], body=ref("ConfirmRequest"), schema=ref("DraftConfirmResult"))},
        "/api/ai/drafts/confirm": {"post": op(
            "批量确认草稿", body=ref("BatchConfirmRequest"), schema=ref("BatchConfirmResult"))},
        "/api/state": {"get": op("读取全量状态", "事项 / 类型 / 渠道（脱敏）/ 模板 / 未来寄语（脱敏）/ 发件邮箱（smtp，脱敏）/ 日志 / 即将触发。", schema={"type": "object"}, tags=["core"])},
        "/api/calendar": {"get": op("展开日历", "事项实例 + 农历/节气/节日；范围 ≤ 400 天。",
                                    params=[qparam("start", "YYYY-MM-DD"), qparam("end", "YYYY-MM-DD")], schema={"type": "object"}, tags=["core"])},
        "/api/logs": {"get": op("查询日志", params=[qparam("limit", "默认 100"), qparam("status", "ok|fail|skip|pending"),
                                                   qparam("event", "deliver|test|config|item|scheduler|capsule"), qparam("channel_id", ""), qparam("q", "关键字")],
                                schema={"type": "object"}, tags=["core"])},
        "/api/items": {
            "post": op("直接新建/更新事项", "页面表单接口；AI 请改用 /api/ai/drafts 草稿协议。", body=ref("ItemInput"), schema={"type": "object"}, tags=["core"]),
            "delete": op("删除事项", params=[qparam("id", "事项 id", True)], schema={"type": "object"}, tags=["core"]),
        },
        "/api/items/complete": {"post": op("标记完成/取消完成", tags=["core"], body={"type": "object", "properties": {
            "id": {"type": "string"}, "completed": {"type": "boolean"}}})},
        "/api/kinds": {
            "post": op("新建/更新事项类型", admin=False, tags=["core"], body=ref("KindInput"), schema={"type": "object"}),
            "delete": op("删除事项类型", admin=False, tags=["core"], params=[qparam("id", "类型 id", True)], schema={"type": "object"}),
        },
        "/api/templates": {
            "post": op("新建/更新推送模板", admin=False, tags=["core"], body=ref("TemplateInput"), schema={"type": "object"}),
            "delete": op("删除推送模板", admin=False, tags=["core"], params=[qparam("id", "模板 id", True)], schema={"type": "object"}),
        },
        "/api/templates/preview": {"post": op("渲染模板预览", admin=False, tags=["core"], body={
            "type": "object", "required": ["title_tpl"], "properties": {
                "title_tpl": {"type": "string"}, "body_tpl": {"type": "string"},
                "format": {"type": "string", "enum": ["text", "card"]}, "item_id": {"type": "string"}}}, schema={"type": "object"})},
        "/api/channels": {
            "post": op("新建推送渠道", "凭据请由用户在页面填写；AI 不要把 Webhook/密钥写入对话。", admin=False, tags=["core"], body=ref("ChannelInput"), schema={"type": "object"}),
            "delete": op("删除推送渠道", admin=False, tags=["core"], params=[qparam("id", "渠道 id", True)], schema={"type": "object"}),
        },
        "/api/channels/{id}": {"post": op("更新推送渠道", "secret 留空表示保留原值。", admin=False, tags=["core"],
                                          params=[id_param("id", "渠道 id")], body=ref("ChannelInput"), schema={"type": "object"})},
        "/api/channels/{id}/test": {"post": op("发送渠道测试消息", admin=False, tags=["core"], params=[id_param("id", "渠道 id")], schema={"type": "object"})},
        "/api/smtp": {
            "post": op("保存发件邮箱（SMTP）配置", "单份；密码/授权码留空保持原值，绝不回显。", admin=False, tags=["core"], body=ref("SmtpInput"), schema={"type": "object"}),
            "delete": op("删除发件邮箱（SMTP）配置", admin=False, tags=["core"], schema={"type": "object"}),
        },
        "/api/smtp/test": {"post": op("用发件邮箱发送测试邮件", admin=False, tags=["core"], body={"type": "object", "properties": {"to": {"type": "string", "format": "email"}}}, schema={"type": "object"})},
        "/api/run-due": {"post": op("立即执行到期检查", tags=["core"], body={"type": "object"}, schema={"type": "object"})},
        "/api/capsules": {
            "post": op("封存未来寄语", "封存后不可读不可改；AI 不得替用户自动确认封存；使用唯一发件邮箱投递。", tags=["core"], body=ref("CapsuleInput"), schema={"type": "object"}),
            "delete": op("销毁未来寄语", tags=["core"], params=[qparam("id", "寄语 id", True)], schema={"type": "object"}),
        },
        "/api/daily": {
            "get": op("读取每日推送配置与预览", tags=["core"], schema={"type": "object"}),
            "post": op("保存每日推送配置", "content_mode=quote 温馨文案已可用；weather 数据源待接入", tags=["core"], body={"type": "object"}, schema={"type": "object"}),
        },
        "/api/daily/preview": {"post": op("预览每日推送草稿", tags=["core"], body={"type": "object"}, schema={"type": "object"})},
        "/api/daily/test": {"post": op("立即发送每日推送测试", tags=["core"], body={"type": "object"}, schema={"type": "object"})},
        "/api/capsules/{id}/retry": {"post": op("重试投递失败的未来寄语", tags=["core"], params=[id_param("id", "寄语 id")], schema={"type": "object"})},
    }

    for _p, _item in paths.items():
        for _m in ("post", "delete"):
            if _m in _item:
                _item[_m].setdefault("parameters", []).append({
                    "name": "X-Papercrane-Request", "in": "header", "required": True,
                    "schema": {"type": "string", "enum": ["1"]},
                    "description": "CSRF 防护头，值固定为 1（本地 Cookie 会话与网关请求均需携带）",
                })

    schemas = {
        "Error": {"type": "object", "required": ["error"], "properties": {
            "ok": {"type": "boolean", "const": False},
            "error": {"type": "string", "description": "中文错误说明"},
            "code": {"type": "string", "description": "confirmation_required | validation_error | time_unresolved | needs_info | not_found | already_confirmed | draft_discarded | draft_expired | limit_exceeded"},
            "field": {"type": "string"},
        }},
        "ItemInput": {"type": "object", "properties": _ITEM_PROPS, "additionalProperties": True},
        "DraftSpec": {"type": "object", "required": ["type", "data"], "properties": {
            "type": {"type": "string", "enum": list(DRAFT_TYPES)},
            "data": {"oneOf": [ref("ItemInput"), ref("KindInput"), ref("TemplateInput")]},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        }},
        "DraftRequest": {"type": "object", "properties": {
            "type": {"type": "string", "enum": list(DRAFT_TYPES), "description": "单个草稿的简写"},
            "data": {"type": "object", "description": "单个草稿的简写"},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "drafts": {"type": "array", "maxItems": MAX_DRAFTS_PER_REQUEST, "items": ref("DraftSpec")},
        }, "description": "传 drafts 数组为批量；或省略 drafts 直接传 {type, data, confidence} 单个草稿"},
        "Draft": {"type": "object", "properties": {
            "id": {"type": "string"}, "type": {"type": "string", "enum": list(DRAFT_TYPES)},
            "status": {"type": "string", "enum": list(DRAFT_STATUSES)},
            "mode": {"type": "string", "enum": ["create", "update"]},
            "target_id": {"type": "string"},
            "confidence": {"type": ["number", "null"]},
            "ready": {"type": "boolean", "description": "false 表示缺必填字段，不能确认"},
            "missing_fields": {"type": "array", "items": {"type": "string"}},
            "warnings": {"type": "array", "items": {"type": "string"}},
            "resolved": {"type": "object", "description": "规则层换算结果（date_expr/time_expr/lead_expr）"},
            "payload": {"type": "object"},
            "normalized": {"type": ["object", "null"], "description": "规范化后的实体（item/kind/template）"},
            "diff": {"type": "array", "items": {"type": "object"}},
            "preview": {"type": ["object", "null"], "description": "item: occurrences/message_preview/countdown；template: 示例渲染"},
            "created_at": {"type": "string"}, "expires_at": {"type": "string"},
            "applied_at": {"type": "string"}, "result_id": {"type": "string"},
            "result": {"type": "object", "description": "确认后的写入结果"},
        }},
        "DraftCreateResult": {"type": "object", "properties": {"ok": {"type": "boolean"}, "drafts": {"type": "array", "items": ref("Draft")}}},
        "DraftListResult": {"type": "object", "properties": {"ok": {"type": "boolean"}, "drafts": {"type": "array", "items": ref("Draft")}}},
        "DraftResult": {"type": "object", "properties": {"ok": {"type": "boolean"}, "draft": ref("Draft")}},
        "ConfirmRequest": {"type": "object", "required": ["confirm"], "properties": {
            "confirm": {"type": "boolean", "const": True, "description": "必须严格为 true，代表用户已确认"},
            "data": {"type": "object", "description": "可选：用户核对后修改的字段，覆盖草稿原值并重新校验"},
        }},
        "DraftConfirmResult": {"type": "object", "properties": {
            "ok": {"type": "boolean"}, "applied": {"type": "boolean"},
            "already_applied": {"type": "boolean"}, "draft": ref("Draft")}},
        "BatchConfirmRequest": {"type": "object", "required": ["confirm", "ids"], "properties": {
            "confirm": {"type": "boolean", "const": True},
            "ids": {"type": "array", "maxItems": MAX_CONFIRM_BATCH, "items": {"type": "string"}},
            "data": {"type": "object", "additionalProperties": {"type": "object"}, "description": "{草稿 id: 修改字段}"},
        }},
        "BatchConfirmResult": {"type": "object", "properties": {
            "ok": {"type": "boolean"}, "results": {"type": "array", "items": {"type": "object"}}}},
        "ResolveTimeRequest": {"type": "object", "properties": {
            "expr": {"type": "string", "description": "日期或日期+时刻，如 下周三下午三点"},
            "time_expr": {"type": "string", "description": "单独的时刻，如 下午3点"},
            "lead_expr": {"type": "string", "description": "提前量，如 提前3天"},
            "base": {"type": "string", "description": "基准日 YYYY-MM-DD，默认今天"},
        }},
        "ResolveTimeResult": {"type": "object", "properties": {
            "ok": {"type": "boolean"}, "base": {"type": "string"}, "today": {"type": "string"},
            "date": {"type": "string"}, "time": {"type": ["string", "null"]}, "datetime": {"type": "string"},
            "weekday": {"type": "string"}, "explanation": {"type": "string"},
            "lead_minutes": {"type": "integer"}, "lead_text": {"type": "string"},
        }},
        "KindInput": {"type": "object", "properties": {
            "id": {"type": "string"}, "name": {"type": "string", "maxLength": 20},
            "color": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$"},
        }},
        "TemplateInput": {"type": "object", "properties": {
            "id": {"type": "string"}, "name": {"type": "string", "maxLength": 30},
            "format": {"type": "string", "enum": ["text", "card"]},
            "accent": {"type": "string", "enum": list(db.TEMPLATE_ACCENTS)},
            "title_tpl": {"type": "string", "maxLength": 200},
            "body_tpl": {"type": "string", "maxLength": 2000},
            "is_default": {"type": "boolean"},
            "kind_id": {"type": "string", "description": "适用事项类型 id，留空为通用模板"},
        }},
        "ChannelInput": {"type": "object", "required": ["name", "type"], "properties": {
            "name": {"type": "string", "maxLength": 60},
            "type": {"type": "string", "enum": ["feishu", "dingtalk", "webhook", "email"]},
            "enabled": {"type": ["boolean", "integer"]},
            "template_id": {"type": "string"},
            "webhook": {"type": "string", "writeOnly": True, "description": "飞书/钉钉机器人地址"},
            "secret": {"type": "string", "writeOnly": True, "description": "加签密钥；留空保留原值"},
            "url": {"type": "string", "writeOnly": True, "description": "通用 Webhook 地址"},
            "to": {"type": "string", "description": "邮箱渠道收件人，逗号分隔"},
        }},
        "SmtpInput": {"type": "object", "properties": {
            "host": {"type": "string"}, "port": {"type": "integer", "minimum": 1, "maximum": 65535},
            "security": {"type": "string", "enum": ["ssl", "starttls", "none"]},
            "username": {"type": "string"}, "password": {"type": "string", "writeOnly": True},
            "from_addr": {"type": "string", "format": "email"}, "from_name": {"type": "string"},
        }},
        "CapsuleInput": {"type": "object", "required": ["recipient", "deliver_at", "body"], "properties": {
            "recipient": {"type": "string", "format": "email"},
            "deliver_at": {"type": "string", "description": "YYYY-MM-DDTHH:MM（晚于当前时间的整分钟，至少下一分钟；最多 100 年）"},
            "salutation": {"type": "string", "maxLength": 40, "description": "信件抬头（如「致未来的你」「致二十岁的自己」），留空用默认「致未来的你」；随正文一起加密，封存后不可再查看"},
            "subject": {"type": "string", "maxLength": 120},
            "body": {"type": "string", "description": "正文，封存后不可再查看"},
        }},
    }

    return {
        "openapi": "3.1.0",
        "info": {
            "title": "小纸鹤 Papercrane API",
            "version": APP_VERSION,
            "description": "飞牛 fnOS 本地优先待办提醒应用（多用户隔离）。AI 请先读 GET /api/ai/manifest；写入请走草稿协议（创建草稿 → 用户确认 → confirm=true 落库）。所有请求需在已认证用户会话或网关注入头下进行，本地 Cookie 会话的写请求需携带 X-Papercrane-Request: 1。",
        },
        "servers": [{"url": prefix or "/"}],
        "tags": [{"name": "ai", "description": "AI 草稿协议与规则层时间换算"}, {"name": "core", "description": "核心业务接口"}],
        "paths": paths,
        "components": {
            "schemas": schemas,
            "responses": {"Error": {"description": "协议错误", "content": {"application/json": {"schema": ref("Error")}}}},
            "securitySchemes": {
                "TrimGatewayUser": {"type": "apiKey", "in": "header", "name": "X-Trim-Userid", "description": "飞牛统一网关注入的用户标识（仅网关模式可信）"},
                "SessionCookie": {"type": "apiKey", "in": "cookie", "name": "pc_session", "description": "本地登录后获得的会话 Cookie；写请求还需携带 X-Papercrane-Request: 1"},
            },
        },
        "security": [{"TrimGatewayUser": []}, {"SessionCookie": []}],
    }
