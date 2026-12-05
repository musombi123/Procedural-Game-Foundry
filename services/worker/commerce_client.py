"""Secure bridge from the paired Local Agent to the NEXORA commerce control plane.

Only the account credential already held by the Local Agent is used. It is
never returned to the browser, persisted in project files, or written to logs.
"""
from __future__ import annotations

import json
import os
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from fastapi import HTTPException


def _local_agent_mode() -> bool:
    return os.environ.get("NEXORA_LOCAL_AGENT", "false").strip().lower() in {"1", "true", "yes"} and not bool(os.environ.get("RENDER"))


def _cloud_url(path: str, user_id: str) -> tuple[str, str]:
    from services.worker.local_security import get_cloud_access_token

    token = get_cloud_access_token(str(user_id))
    if not token:
        raise HTTPException(401, "Your NEXORA account is no longer paired. Sign in again and reconnect this computer.")
    base = os.environ.get("NEXORA_CLOUD_API_URL", "https://nexora-foundry-api.onrender.com").strip().rstrip("/")
    parsed = urlparse(base)
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise HTTPException(503, "The NEXORA commerce service URL is invalid.")
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1"}:
        raise HTTPException(503, "NEXORA commerce requests require HTTPS.")
    return base + path, token


def _request(path: str, user_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    url, token = _cloud_url(path, user_id)
    request = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=20) as response:
            data = json.loads(response.read(256 * 1024).decode("utf-8"))
            return data if isinstance(data, dict) else {}
    except HTTPError as exc:
        try:
            detail = json.loads(exc.read(64 * 1024).decode("utf-8")).get("detail")
        except Exception:
            detail = None
        if isinstance(detail, dict):
            code = str(detail.get("code") or "COMMERCE_REQUEST_FAILED")
            message = str(detail.get("message") or "NEXORA could not authorize this export.")
            raise HTTPException(exc.code, {"code": code, "message": message, **{k: detail[k] for k in ("required_credits", "available_credits") if k in detail}}) from exc
        raise HTTPException(exc.code, str(detail or "NEXORA could not authorize this export.")) from exc
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        raise HTTPException(503, "NEXORA could not verify your export balance. Check your internet connection and try again.") from exc


def reserve_export_credit(user_id: str, project_id: str, target: str, idempotency_key: str) -> str | None:
    """Reserve one platform export credit before a paid export starts.

    A non-agent developer process keeps its existing local test/development
    behaviour. The installed Local Agent always checks the cloud ledger.
    """
    if not _local_agent_mode():
        return None
    result = _request("/api/v1/commerce/exports/reserve", user_id, {
        "project_id": project_id, "target": target, "idempotency_key": idempotency_key,
    })
    reservation_id = result.get("reservation_id")
    if not isinstance(reservation_id, str) or not reservation_id:
        raise HTTPException(503, "NEXORA did not return a valid export reservation.")
    return reservation_id


def _settle_export_credit(user_id: str, reservation_id: str, action: str) -> None:
    if not _local_agent_mode() or not reservation_id:
        return
    _request(f"/api/v1/commerce/exports/{reservation_id}/{action}", user_id, {})


def complete_export_credit(user_id: str, reservation_id: str | None) -> None:
    if reservation_id:
        _settle_export_credit(user_id, reservation_id, "complete")


def release_export_credit(user_id: str, reservation_id: str | None) -> None:
    if reservation_id:
        _settle_export_credit(user_id, reservation_id, "release")


def get_active_services(user_id: str) -> set[str]:
    """Return paid optional service IDs from cloud; fail closed in the Local Agent."""
    if not _local_agent_mode():
        return set()
    from urllib.error import HTTPError, URLError
    from urllib.request import Request, urlopen
    url, token = _cloud_url("/api/v1/commerce/entitlements", user_id)
    request = Request(url, headers={"Authorization": "Bearer " + token, "Accept": "application/json"}, method="GET")
    try:
        with urlopen(request, timeout=15) as response:
            payload = json.loads(response.read(256 * 1024).decode("utf-8"))
    except HTTPError as exc:
        if exc.code == 401:
            raise HTTPException(401, "Your NEXORA account session expired. Sign in again and reconnect this computer.") from exc
        raise HTTPException(503, "NEXORA could not verify your optional service subscriptions.") from exc
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        raise HTTPException(503, "NEXORA could not verify optional service access. Check your internet connection.") from exc
    services = payload.get("active_services", []) if isinstance(payload, dict) else []
    return {
        str(item.get("id") or item.get("service_id"))
        for item in services
        if isinstance(item, dict) and item.get("status") == "active"
    }


def require_service_access(user_id: str, service_id: str) -> None:
    if service_id not in get_active_services(user_id):
        raise HTTPException(402, {
            "code": "ADVANCED_SERVICE_SUBSCRIPTION_REQUIRED",
            "message": f"This feature requires the optional {service_id.replace('_', ' ')} service. Open Store & Exports to subscribe.",
            "service_id": service_id,
        })

def has_service_access(user_id: str, service_id: str) -> bool:
    return service_id in get_active_services(user_id)
