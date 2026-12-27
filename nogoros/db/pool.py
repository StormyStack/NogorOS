from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, List, Optional

import asyncpg

from nogoros.config import settings

WiretapCallback = Callable[[dict], Any]

_pool: Optional[asyncpg.Pool] = None
_listener_conn: Optional[asyncpg.Connection] = None
_db_backend: str = "uninitialized"  # 'postgresql_19' | 'memory_fallback'
_wiretap_subscribers: List[WiretapCallback] = []


def subscribe_wiretap(callback: WiretapCallback) -> None:
    if callback not in _wiretap_subscribers:
        _wiretap_subscribers.append(callback)


def emit_wiretap_event(payload: dict) -> None:
    for cb in list(_wiretap_subscribers):
        try:
            res = cb(payload)
            if asyncio.iscoroutine(res):
                asyncio.create_task(res)
        except Exception:
            pass


def _on_pg_notify(
    connection: asyncpg.Connection,
    pid: int,
    channel: str,
    payload: str,
) -> None:
    if channel == "hamza_wiretap" and payload:
        try:
            emit_wiretap_event(json.loads(payload))
        except Exception:
            pass


async def init_pg_pool() -> dict:
    global _pool, _listener_conn, _db_backend

    try:
        candidate = await asyncpg.create_pool(
            dsn=settings.database_url,
            min_size=1,
            max_size=settings.pg_pool_max,
            timeout=4.5,
            command_timeout=15.0,
        )
        migration_file = (
            settings.root_dir / "database" / "migrations" / "001_init_pg19.sql"
        )
        ddl = migration_file.read_text(encoding="utf-8")
        async with candidate.acquire() as conn:
            await conn.execute(ddl)

        _pool = candidate
        _db_backend = "postgresql_19"

        try:
            _listener_conn = await asyncpg.connect(dsn=settings.database_url, timeout=4.5)
            await _listener_conn.add_listener("hamza_wiretap", _on_pg_notify)
        except Exception as listen_exc:
            print(f"[DB Wiretap Warning] {listen_exc}")

        return {"backend": _db_backend}
    except Exception as exc:
        _db_backend = "memory_fallback"
        masked_dsn = settings.database_url
        if "@" in masked_dsn and ":" in masked_dsn.split("@")[0]:
            prefix, rest = masked_dsn.split("@", 1)
            scheme_user = prefix.rsplit(":", 1)[0]
            masked_dsn = f"{scheme_user}:****@{rest}"
        print(
            f"[DB] PostgreSQL 19.0 unreachable at {masked_dsn} ({exc}). "
            "Using PG19-compatible in-memory fallback until postgres19 container is started."
        )
        return {"backend": _db_backend, "warning": str(exc)}


def get_pool() -> Optional[asyncpg.Pool]:
    return _pool


def get_db_backend() -> str:
    return _db_backend


async def close_db() -> None:
    global _pool, _listener_conn
    if _listener_conn is not None:
        try:
            await _listener_conn.remove_listener("hamza_wiretap", _on_pg_notify)
        except Exception:
            pass
        await _listener_conn.close()
        _listener_conn = None
    if _pool is not None:
        await _pool.close()
        _pool = None
