"""Shared bounded PostgreSQL connection pool for the NEXORA cloud control plane.

The local creator agent normally reaches account and commerce services over HTTPS;
this pool is used by the hosted account/billing API. Pool size is per process, so
deployment worker counts must be budgeted against the Neon connection limit.
"""
from __future__ import annotations

import os
from threading import RLock
from typing import Any

_POOL_LOCK = RLock()
_POOL: Any | None = None
_POOL_URL: str | None = None
_LEASED: dict[int, Any] = {}


def _pool_limits() -> tuple[int, float, int]:
    try:
        maximum = max(2, min(20, int(os.environ.get("NEXORA_DB_POOL_MAX", "4"))))
    except (TypeError, ValueError):
        maximum = 8
    try:
        timeout = max(1.0, min(20.0, float(os.environ.get("NEXORA_DB_POOL_TIMEOUT_SECONDS", "5"))))
    except (TypeError, ValueError):
        timeout = 5.0
    try:
        max_waiting = max(1, min(1000, int(os.environ.get("NEXORA_DB_POOL_MAX_WAITING", "100"))))
    except (TypeError, ValueError):
        max_waiting = 100
    return maximum, timeout, max_waiting


def get_connection(database_url: str):
    """Lease a connection from the process-wide pool for the configured NEXORA DB."""
    global _POOL, _POOL_URL
    url = str(database_url or "").strip()
    if not url:
        raise RuntimeError("NEXORA_DATABASE_URL is not configured.")
    with _POOL_LOCK:
        if _POOL is None or _POOL_URL != url:
            if _POOL is not None:
                try:
                    _POOL.close()
                except Exception:
                    pass
            try:
                from psycopg_pool import ConnectionPool
            except ImportError as exc:
                raise RuntimeError("psycopg-pool is required for the NEXORA database connection pool.") from exc
            maximum, timeout, max_waiting = _pool_limits()
            _POOL = ConnectionPool(
                conninfo=url,
                min_size=1,
                max_size=maximum,
                max_waiting=max_waiting,
                timeout=timeout,
                max_lifetime=1800,
                max_idle=300,
                open=False,
                name="nexora-control-plane",
            )
            _POOL.open(wait=False)
            _POOL_URL = url
        pool = _POOL
    _, timeout, _ = _pool_limits()
    connection = pool.getconn(timeout=timeout)
    with _POOL_LOCK:
        _LEASED[id(connection)] = pool
    return connection


def release_connection(connection: Any | None) -> None:
    """Return a pooled connection; close test doubles or non-pooled connections safely."""
    if connection is None:
        return
    with _POOL_LOCK:
        pool = _LEASED.pop(id(connection), None)
    if pool is not None:
        try:
            pool.putconn(connection)
            return
        except Exception:
            pass
    try:
        connection.close()
    except Exception:
        pass


def close_pool() -> None:
    """Close the process pool during orderly application shutdown."""
    global _POOL, _POOL_URL
    with _POOL_LOCK:
        pool, _POOL = _POOL, None
        _POOL_URL = None
        _LEASED.clear()
    if pool is not None:
        pool.close()
