"""请求 / 调度任务的「当前用户空间」上下文（ContextVar，线程安全且协程隔离）。

每个账号对应一组独立的：
  - db_path：SQLite 数据库文件（主账号沿用原库，其余账号在 DATA_DIR/tenants/<uid>/reminders.db）
  - secrets_path：凭据与密钥 JSON（主账号沿用原 secrets.json，其余账号在 secrets.d/<uid>.json）

业务代码（db / secrets / capsule / daily / ai）无需改动函数签名：
只要处于 `with tenant.use(ctx):` 块内，db.conn() 与 secrets 自动读写当前账号的文件。
"""

import contextvars
from contextlib import contextmanager

_CURRENT = contextvars.ContextVar("papercrane_tenant", default=None)


def current():
    return _CURRENT.get()


def set_ctx(ctx):
    return _CURRENT.set(ctx)


def reset(token):
    _CURRENT.reset(token)


def clear():
    _CURRENT.set(None)


@contextmanager
def use(ctx):
    token = _CURRENT.set(ctx)
    try:
        yield ctx
    finally:
        _CURRENT.reset(token)


def db_path():
    ctx = _CURRENT.get()
    return ctx.get("db_path") if ctx else None


def secrets_path():
    ctx = _CURRENT.get()
    return ctx.get("secrets_path") if ctx else None
