"""NEXORA export-credit commerce and optional advanced-services subscriptions.

All game files and builds remain on the creator's paired computer. This module
stores commerce records and entitlements only; publisher credentials never
enter this service.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request as UrlRequest, urlopen
from uuid import uuid4

from core.nexora_workspace.db import get_connection, release_connection

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

EXPORT_BUNDLES: dict[str, dict[str, Any]] = {
    "starter": {"id": "starter", "name": "Starter", "export_credits": 3, "description": "Three platform exports for a small game or first release"},
    "creator": {"id": "creator", "name": "Creator", "export_credits": 5, "description": "Five platform exports for iterative development"},
    "studio": {"id": "studio", "name": "Studio", "export_credits": 10, "description": "Ten platform exports for multi-platform production"},
}
ADVANCED_PRODUCT = {
    "id": "advanced_services",
    "name": "Advanced Services",
    "period_days": 30,
    "description": "Optional advanced monetization, analytics and publishing integrations for 30 days",
}
COMMERCE_LOCK = RLock()


class CommerceCheckout(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_type: Literal["export_bundle", "advanced_service"]
    product_id: str = Field(min_length=2, max_length=40, pattern=r"^[a-z0-9_]+$")
    payer_phone: str = Field(min_length=9, max_length=16, pattern=r"^\+?[0-9]{9,15}$")


class PaymentClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mpesa_receipt: str = Field(min_length=8, max_length=24, pattern=r"^[A-Za-z0-9]+$")
    paid_amount_kes: int = Field(ge=1, le=250000)
    payer_phone: str = Field(min_length=9, max_length=16, pattern=r"^\+?[0-9]{9,15}$")


class MerchantVerification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mpesa_receipt: str = Field(min_length=8, max_length=24, pattern=r"^[A-Za-z0-9]+$")
    paid_amount_kes: int = Field(ge=1, le=250000)


class ExportReservation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(min_length=1, max_length=100)
    project_id: str = Field(min_length=1, max_length=100)
    platform: Literal["android", "web", "windows", "linux"]


class ExportSettlement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["consume", "refund"]


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _database_url() -> str:
    return os.environ.get("NEXORA_DATABASE_URL", "").strip()


def _connect():
    if not _database_url():
        return None
    try:
        return get_connection(_database_url())
    except Exception as exc:
        raise HTTPException(503, "NEXORA commerce database is unavailable or its connection pool is exhausted.") from exc


_COMMERCE_SCHEMA_LOCK = RLock()
_COMMERCE_SCHEMA_READY = False


def _ensure_schema(conn) -> None:
    """Initialize commerce tables once per process, not on every billing request."""
    global _COMMERCE_SCHEMA_READY
    if _COMMERCE_SCHEMA_READY:
        return
    with _COMMERCE_SCHEMA_LOCK:
        if _COMMERCE_SCHEMA_READY:
            return
        try:
            with conn.cursor() as cur:
                # The advisory lock prevents simultaneous first requests on
                # separate API workers from racing through schema creation.
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("nexora-commerce-schema-v1",))
                cur.execute("""
                CREATE TABLE IF NOT EXISTS nexora_commerce_payments (
                  payment_id TEXT PRIMARY KEY, reference TEXT UNIQUE NOT NULL, user_id TEXT NOT NULL,
                  product_type TEXT NOT NULL, product_id TEXT NOT NULL, amount_kes INTEGER NOT NULL,
                  payer_phone TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                  receipt_code TEXT UNIQUE, paid_amount_kes INTEGER, expires_at TIMESTAMPTZ NOT NULL,
                  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), claimed_at TIMESTAMPTZ, verified_at TIMESTAMPTZ
                )
                """)
                cur.execute("""
                CREATE TABLE IF NOT EXISTS nexora_export_balances (
                  user_id TEXT PRIMARY KEY, credits INTEGER NOT NULL DEFAULT 0 CHECK (credits >= 0),
                  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """)
                cur.execute("""
                CREATE TABLE IF NOT EXISTS nexora_export_ledger (
                  entry_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, delta INTEGER NOT NULL,
                  entry_type TEXT NOT NULL, reference TEXT NOT NULL, project_id TEXT, platform TEXT,
                  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """)
                cur.execute("""
                CREATE TABLE IF NOT EXISTS nexora_advanced_subscriptions (
                  user_id TEXT PRIMARY KEY, status TEXT NOT NULL, expires_at TIMESTAMPTZ NOT NULL,
                  payment_reference TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """)
                cur.execute("""
                CREATE TABLE IF NOT EXISTS nexora_export_reservations (
                  reservation_id TEXT PRIMARY KEY, job_id TEXT UNIQUE NOT NULL, user_id TEXT NOT NULL,
                  project_id TEXT NOT NULL, platform TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'reserved',
                  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), settled_at TIMESTAMPTZ
                )
                """)
                cur.execute("CREATE INDEX IF NOT EXISTS idx_nexora_payments_user_status ON nexora_commerce_payments(user_id,status)")
                cur.execute("CREATE INDEX IF NOT EXISTS idx_nexora_ledger_user_created ON nexora_export_ledger(user_id,created_at DESC)")
                cur.execute("CREATE INDEX IF NOT EXISTS idx_nexora_reservations_user_status ON nexora_export_reservations(user_id,status)")
            # Commit DDL independently. A later request failure must not leave
            # the process believing an uncommitted schema exists.
            conn.commit()
            _COMMERCE_SCHEMA_READY = True
        except Exception:
            conn.rollback()
            raise

def _prices(env_key: str, allowed: set[str]) -> dict[str, int]:
    raw = os.environ.get(env_key, "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("must be an object")
        values = {}
        for key, value in parsed.items():
            if key in allowed:
                amount = int(value)
                if amount < 1 or amount > 250000:
                    raise ValueError("price is outside the accepted KES range")
                values[key] = amount
        return values
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(503, f"{env_key} must be a JSON object containing positive KES prices.") from exc


def _merchant_number() -> str:
    raw = os.environ.get("NEXORA_POCHI_MERCHANT_NUMBER", "").strip()
    digits = re.sub(r"[^0-9]", "", raw)
    if digits.startswith("0") and len(digits) == 10:
        return digits
    if digits.startswith("254") and len(digits) == 12:
        return "0" + digits[3:]
    return ""


def _payments_dir() -> Path:
    root = Path(os.environ.get("NEXORA_COMMERCE_DIR", str(Path.home() / ".nexora-commerce"))).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _json_path() -> Path:
    if os.environ.get("RENDER") or os.environ.get("NEXORA_ENV", "").lower() == "production":
        raise HTTPException(503, "Configure NEXORA_DATABASE_URL before enabling production commerce.")
    return _payments_dir() / "commerce.json"


def _json_read() -> dict[str, Any]:
    path = _json_path()
    if not path.is_file():
        return {"payments": [], "balances": {}, "subscriptions": {}, "reservations": {}, "ledger": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("invalid store")
        for key, default in (("payments", []), ("balances", {}), ("subscriptions", {}), ("reservations", {}), ("ledger", [])):
            if key not in data:
                data[key] = default
        return data
    except (OSError, ValueError, TypeError) as exc:
        raise HTTPException(500, "The local NEXORA commerce store is unreadable.") from exc


def _json_write(data: dict[str, Any]) -> None:
    path = _json_path()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def _user(request: Request) -> str:
    value = getattr(request.state, "nexora_user_id", None)
    if not value:
        raise HTTPException(401, "Sign in to your NEXORA account.")
    return str(value)


def _payment_expired(record: dict[str, Any]) -> bool:
    try:
        expires = datetime.fromisoformat(str(record["expires_at"]).replace("Z", "+00:00"))
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) >= expires
    except (KeyError, TypeError, ValueError):
        return True


def _local_agent_mode() -> bool:
    return os.environ.get("NEXORA_LOCAL_AGENT", "false").strip().lower() in {"1", "true", "yes"} and not bool(os.environ.get("RENDER"))


def _cloud_billing_request(user_id: str, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    from services.worker.local_security import get_cloud_access_token
    token = get_cloud_access_token(user_id)
    if not token:
        raise HTTPException(401, "The paired NEXORA account session has expired. Sign in and reconnect this computer.")
    base = os.environ.get("NEXORA_CLOUD_API_URL", "https://nexora-foundry-api.onrender.com").rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1"}:
        raise HTTPException(503, "Commerce requests require a secure NEXORA cloud connection.")
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = UrlRequest(base + path, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=15) as response:
            result = json.loads(response.read(1024 * 1024).decode("utf-8"))
            return result if isinstance(result, dict) else {}
    except HTTPError as exc:
        try:
            detail = json.loads(exc.read(64 * 1024).decode("utf-8")).get("detail")
        except Exception:
            detail = None
        raise HTTPException(exc.code, detail or "The NEXORA cloud commerce request failed.") from exc
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        raise HTTPException(503, "NEXORA could not reach the cloud billing service. Check your internet connection.") from exc


def reserve_export_credit(user_id: str, project_id: str, platform: str, job_id: str) -> dict[str, Any]:
    """Reserve one credit before a local export; a failed job can return it."""
    if _local_agent_mode():
        return _cloud_billing_request(user_id, "POST", "/api/v1/billing/exports/reserve",
                                       {"project_id": project_id, "platform": platform, "job_id": job_id})
    conn = _connect()
    if conn:
        try:
            _ensure_schema(conn)
            with conn.cursor() as cur:
                cur.execute("SELECT reservation_id,user_id,status FROM nexora_export_reservations WHERE job_id=%s FOR UPDATE", (job_id,))
                prior = cur.fetchone()
                if prior:
                    if str(prior[1]) != str(user_id):
                        raise HTTPException(409, "This export job already has a reservation for another account.")
                    conn.commit()
                    return {"reservation_id": prior[0], "status": prior[2], "idempotent": True}
                cur.execute("SELECT credits FROM nexora_export_balances WHERE user_id=%s FOR UPDATE", (user_id,))
                row = cur.fetchone()
                credits = int(row[0]) if row else 0
                if credits < 1:
                    raise HTTPException(402, "No export credits are available. Purchase an export bundle; your projects remain accessible.")
                cur.execute("UPDATE nexora_export_balances SET credits=credits-1,updated_at=NOW() WHERE user_id=%s", (user_id,))
                reservation_id = uuid4().hex
                cur.execute("INSERT INTO nexora_export_reservations(reservation_id,job_id,user_id,project_id,platform,status) VALUES(%s,%s,%s,%s,%s,'reserved')",
                            (reservation_id, job_id, user_id, project_id, platform))
                cur.execute("INSERT INTO nexora_export_ledger(entry_id,user_id,delta,entry_type,reference,project_id,platform) VALUES(%s,%s,-1,'export_reserved',%s,%s,%s)",
                            (uuid4().hex, user_id, reservation_id, project_id, platform))
            conn.commit()
            return {"reservation_id": reservation_id, "status": "reserved", "credits_remaining": credits - 1}
        except HTTPException:
            conn.rollback()
            raise
        except Exception as exc:
            conn.rollback()
            raise HTTPException(503, "Could not reserve an export credit. Retry after checking your billing connection.") from exc
        finally:
            release_connection(conn)
    with COMMERCE_LOCK:
        data = _json_read()
        prior = next((item for item in data["reservations"].values() if item["job_id"] == job_id), None)
        if prior:
            if prior["user_id"] != user_id:
                raise HTTPException(409, "This export job already has a reservation for another account.")
            return {"reservation_id": prior["reservation_id"], "status": prior["status"], "idempotent": True}
        credits = int(data["balances"].get(user_id, 0))
        if credits < 1:
            raise HTTPException(402, "No export credits are available. Purchase an export bundle; your projects remain accessible.")
        reservation_id = uuid4().hex
        data["balances"][user_id] = credits - 1
        data["reservations"][reservation_id] = {"reservation_id": reservation_id, "job_id": job_id, "user_id": user_id,
                                                  "project_id": project_id, "platform": platform, "status": "reserved", "created_at": _utc()}
        data["ledger"].append({"user_id": user_id, "delta": -1, "entry_type": "export_reserved", "reference": reservation_id,
                               "project_id": project_id, "platform": platform, "created_at": _utc()})
        _json_write(data)
        return {"reservation_id": reservation_id, "status": "reserved", "credits_remaining": credits - 1}


def settle_export_credit(user_id: str, reservation_id: str, outcome: str) -> dict[str, Any]:
    if outcome not in {"consume", "refund"}:
        raise ValueError("Unsupported export settlement outcome.")
    if _local_agent_mode():
        return _cloud_billing_request(user_id, "POST", f"/api/v1/billing/exports/{reservation_id}/settle", {"outcome": outcome})
    final_status = "consumed" if outcome == "consume" else "refunded"
    conn = _connect()
    if conn:
        try:
            _ensure_schema(conn)
            with conn.cursor() as cur:
                cur.execute("SELECT user_id,status,project_id,platform FROM nexora_export_reservations WHERE reservation_id=%s FOR UPDATE", (reservation_id,))
                row = cur.fetchone()
                if not row or str(row[0]) != str(user_id):
                    raise HTTPException(404, "Export credit reservation not found.")
                if row[1] == final_status:
                    conn.commit()
                    return {"status": final_status, "idempotent": True}
                if row[1] != "reserved":
                    raise HTTPException(409, "This export credit reservation has already been settled.")
                cur.execute("UPDATE nexora_export_reservations SET status=%s,settled_at=NOW() WHERE reservation_id=%s", (final_status, reservation_id))
                if outcome == "refund":
                    cur.execute("INSERT INTO nexora_export_balances(user_id,credits) VALUES(%s,1) ON CONFLICT(user_id) DO UPDATE SET credits=nexora_export_balances.credits+1,updated_at=NOW()", (user_id,))
                    cur.execute("INSERT INTO nexora_export_ledger(entry_id,user_id,delta,entry_type,reference,project_id,platform) VALUES(%s,%s,1,'export_refund',%s,%s,%s)",
                                (uuid4().hex, user_id, reservation_id, row[2], row[3]))
                cur.execute("SELECT credits FROM nexora_export_balances WHERE user_id=%s", (user_id,))
                credits = int(cur.fetchone()[0])
            conn.commit()
            return {"status": final_status, "credits_remaining": credits}
        except HTTPException:
            conn.rollback()
            raise
        except Exception as exc:
            conn.rollback()
            raise HTTPException(503, "Could not settle the export credit. The reservation is held safely for reconciliation.") from exc
        finally:
            release_connection(conn)
    with COMMERCE_LOCK:
        data = _json_read()
        item = data["reservations"].get(reservation_id)
        if not item or item["user_id"] != user_id:
            raise HTTPException(404, "Export credit reservation not found.")
        if item["status"] == final_status:
            return {"status": final_status, "idempotent": True}
        if item["status"] != "reserved":
            raise HTTPException(409, "This export credit reservation has already been settled.")
        item["status"] = final_status
        item["settled_at"] = _utc()
        if outcome == "refund":
            data["balances"][user_id] = int(data["balances"].get(user_id, 0)) + 1
            data["ledger"].append({"user_id": user_id, "delta": 1, "entry_type": "export_refund", "reference": reservation_id,
                                   "project_id": item["project_id"], "platform": item["platform"], "created_at": _utc()})
        _json_write(data)
        return {"status": final_status, "credits_remaining": int(data["balances"].get(user_id, 0))}


def _catalog() -> dict[str, Any]:
    bundle_prices = _prices("NEXORA_EXPORT_BUNDLE_PRICES_KES", set(EXPORT_BUNDLES))
    service_prices = _prices("NEXORA_ADVANCED_SERVICE_PRICES_KES", {ADVANCED_PRODUCT["id"]})
    return {
        "export_bundles": [{**item, "price_kes": bundle_prices.get(key), "price_configured": key in bundle_prices}
                           for key, item in EXPORT_BUNDLES.items()],
        "advanced_services": [{**ADVANCED_PRODUCT, "price_kes": service_prices.get(ADVANCED_PRODUCT["id"]),
                               "price_configured": ADVANCED_PRODUCT["id"] in service_prices}],
        "payment": {"method": "Pochi la Biashara", "merchant_number": _merchant_number() or None,
                    "merchant_number_configured": bool(_merchant_number()), "automatic_confirmation": False,
                    "instructions": "Payments are unlocked only after the merchant's received-payment record is reconciled with the submitted M-PESA receipt."},
        "policy": {"projects_owned_by_creator": True, "projects_expire_with_subscription": False,
                   "export_credit_cost": 1, "credit_consumed_when": "platform export completes successfully",
                   "failed_exports_refunded": True, "advanced_subscription_days": ADVANCED_PRODUCT["period_days"],
                   "automatic_renewal": False},
    }


def _account(user_id: str) -> dict[str, Any]:
    conn = _connect()
    if conn:
        try:
            _ensure_schema(conn)
            with conn.cursor() as cur:
                cur.execute("SELECT credits FROM nexora_export_balances WHERE user_id=%s", (user_id,))
                row = cur.fetchone()
                credits = int(row[0]) if row else 0
                cur.execute("SELECT status,expires_at,payment_reference FROM nexora_advanced_subscriptions WHERE user_id=%s", (user_id,))
                sub = cur.fetchone()
            subscription = None
            if sub:
                expiry = sub[1].isoformat() if hasattr(sub[1], "isoformat") else str(sub[1])
                active = sub[0] == "active" and not _payment_expired({"expires_at": expiry})
                subscription = {"status": "active" if active else "expired", "expires_at": expiry, "payment_reference": sub[2]}
            conn.commit()
            return {"export_credits": credits, "advanced_services": subscription}
        finally:
            release_connection(conn)
    data = _json_read()
    credits = int(data["balances"].get(user_id, 0))
    sub = data["subscriptions"].get(user_id)
    if sub:
        active = sub.get("status") == "active" and not _payment_expired(sub)
        subscription = {**sub, "status": "active" if active else "expired"}
    else:
        subscription = None
    return {"export_credits": credits, "advanced_services": subscription}


def has_advanced_subscription(user_id: str) -> bool:
    if _local_agent_mode():
        result = _cloud_billing_request(user_id, "GET", "/api/v1/billing/account")
        return bool((result.get("advanced_services") or {}).get("status") == "active")
    return bool((_account(user_id).get("advanced_services") or {}).get("status") == "active")


def _payment_create(user_id: str, payload: CommerceCheckout) -> dict[str, Any]:
    if not _merchant_number():
        raise HTTPException(503, "Configure NEXORA_POCHI_MERCHANT_NUMBER with the enrolled Pochi la Biashara number.")
    catalog = _catalog()
    if payload.product_type == "export_bundle":
        item = next((row for row in catalog["export_bundles"] if row["id"] == payload.product_id), None)
    else:
        item = next((row for row in catalog["advanced_services"] if row["id"] == payload.product_id), None)
    if not item:
        raise HTTPException(404, "Commerce product not found.")
    if not item["price_configured"]:
        raise HTTPException(503, "The approved KES price for this product has not been configured.")
    if not _database_url() and (os.environ.get("RENDER") or os.environ.get("NEXORA_ENV", "").lower() == "production"):
        raise HTTPException(503, "Configure NEXORA_DATABASE_URL for secure, durable commerce records.")
    payment_id, reference = uuid4().hex, "NX" + uuid4().hex[:10].upper()
    expires_at = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
    record = {"payment_id": payment_id, "reference": reference, "user_id": user_id, "product_type": payload.product_type,
              "product_id": payload.product_id, "amount_kes": int(item["price_kes"]), "payer_phone": payload.payer_phone,
              "status": "pending", "receipt_code": None, "paid_amount_kes": None, "expires_at": expires_at, "created_at": _utc()}
    conn = _connect()
    if conn:
        try:
            _ensure_schema(conn)
            with conn.cursor() as cur:
                cur.execute("""INSERT INTO nexora_commerce_payments(payment_id,reference,user_id,product_type,product_id,amount_kes,payer_phone,status,expires_at)
                               VALUES(%s,%s,%s,%s,%s,%s,%s,'pending',%s)""",
                            (payment_id, reference, user_id, payload.product_type, payload.product_id, record["amount_kes"], payload.payer_phone, expires_at))
            conn.commit()
        finally:
            release_connection(conn)
    else:
        with COMMERCE_LOCK:
            data = _json_read()
            data["payments"].append(record)
            _json_write(data)
    return {key: record[key] for key in ("payment_id", "reference", "product_type", "product_id", "amount_kes", "status", "expires_at")} | {
        "currency": "KES", "merchant_number": _merchant_number(),
        "instructions": ["Open M-PESA and choose Pochi la Biashara, or dial *334#.", 
                         "Pay the exact amount to the NEXORA merchant number shown here.",
                         "Keep the M-PESA receipt and submit its transaction code below.",
                         "Credits or advanced services activate only after merchant reconciliation."]}


def _payment_get(payment_id: str) -> dict[str, Any] | None:
    conn = _connect()
    if conn:
        try:
            _ensure_schema(conn)
            with conn.cursor() as cur:
                cur.execute("""SELECT payment_id,reference,user_id,product_type,product_id,amount_kes,payer_phone,status,receipt_code,paid_amount_kes,expires_at,created_at
                               FROM nexora_commerce_payments WHERE payment_id=%s""", (payment_id,))
                row = cur.fetchone()
            conn.commit()
            if not row:
                return None
            keys = ["payment_id","reference","user_id","product_type","product_id","amount_kes","payer_phone","status","receipt_code","paid_amount_kes","expires_at","created_at"]
            return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in zip(keys, row)}
        finally:
            release_connection(conn)
    data = _json_read()
    return next((item for item in data["payments"] if item["payment_id"] == payment_id), None)


def _payment_claim(user_id: str, payment_id: str, payload: PaymentClaim) -> dict[str, Any]:
    conn = _connect()
    if conn:
        try:
            _ensure_schema(conn)
            with conn.cursor() as cur:
                cur.execute("SELECT user_id,status,amount_kes,expires_at FROM nexora_commerce_payments WHERE payment_id=%s FOR UPDATE", (payment_id,))
                row = cur.fetchone()
                if not row or str(row[0]) != user_id:
                    raise HTTPException(404, "Payment request not found.")
                if row[1] == "verified":
                    return {"status": "verified"}
                if row[3] and datetime.now(timezone.utc) >= row[3].replace(tzinfo=row[3].tzinfo or timezone.utc):
                    raise HTTPException(410, "This checkout has expired. Create a new payment request.")
                if int(row[2]) != payload.paid_amount_kes:
                    raise HTTPException(422, "The claimed amount does not match this payment request.")
                cur.execute("SELECT 1 FROM nexora_commerce_payments WHERE UPPER(receipt_code)=UPPER(%s) AND payment_id<>%s LIMIT 1", (payload.mpesa_receipt, payment_id))
                if cur.fetchone():
                    raise HTTPException(409, "This M-PESA receipt has already been used.")
                cur.execute("UPDATE nexora_commerce_payments SET status='claimed',receipt_code=%s,paid_amount_kes=%s,payer_phone=%s,claimed_at=NOW() WHERE payment_id=%s",
                            (payload.mpesa_receipt.upper(), payload.paid_amount_kes, payload.payer_phone, payment_id))
            conn.commit()
            return {"status": "claimed", "message": "Receipt submitted. Payment remains pending until merchant reconciliation."}
        except HTTPException:
            conn.rollback()
            raise
        finally:
            release_connection(conn)
    with COMMERCE_LOCK:
        data = _json_read()
        record = next((item for item in data["payments"] if item["payment_id"] == payment_id and item["user_id"] == user_id), None)
        if not record:
            raise HTTPException(404, "Payment request not found.")
        if record["status"] == "verified":
            return {"status": "verified"}
        if _payment_expired(record):
            raise HTTPException(410, "This checkout has expired. Create a new payment request.")
        if int(record["amount_kes"]) != payload.paid_amount_kes:
            raise HTTPException(422, "The claimed amount does not match this payment request.")
        if any(str(item.get("receipt_code") or "").upper() == payload.mpesa_receipt.upper() and item["payment_id"] != payment_id for item in data["payments"]):
            raise HTTPException(409, "This M-PESA receipt has already been used.")
        record.update({"status": "claimed", "receipt_code": payload.mpesa_receipt.upper(), "paid_amount_kes": payload.paid_amount_kes,
                       "payer_phone": payload.payer_phone, "claimed_at": _utc()})
        _json_write(data)
        return {"status": "claimed", "message": "Receipt submitted. Payment remains pending until merchant reconciliation."}


def _payment_verify(payment_id: str, payload: MerchantVerification) -> dict[str, Any]:
    secret = os.environ.get("NEXORA_PAYMENT_VERIFICATION_SECRET", "")
    # Merchant verification is an administrative reconciliation operation, not a customer action.
    if not secret:
        raise HTTPException(503, "NEXORA_PAYMENT_VERIFICATION_SECRET is not configured.")
    merchant_receipt = payload.mpesa_receipt.strip().upper()
    conn = _connect()
    if conn:
        try:
            _ensure_schema(conn)
            with conn.cursor() as cur:
                cur.execute("""SELECT user_id,product_type,product_id,amount_kes,status,receipt_code,paid_amount_kes,expires_at
                               FROM nexora_commerce_payments WHERE payment_id=%s FOR UPDATE""", (payment_id,))
                row = cur.fetchone()
                if not row:
                    raise HTTPException(404, "Payment request not found.")
                user_id, product_type, product_id, amount, status, claimed_receipt, claimed_amount, expiry = row
                if status == "verified":
                    conn.commit()
                    return {"verified": True, "already_verified": True}
                if status != "claimed" or str(claimed_receipt or "").upper() != merchant_receipt:
                    raise HTTPException(409, "Merchant receipt does not match the customer's submitted receipt.")
                if int(amount) != payload.paid_amount_kes or int(claimed_amount or 0) != int(amount):
                    raise HTTPException(409, "Merchant amount does not match the verified checkout amount.")
                if expiry and datetime.now(timezone.utc) >= expiry.replace(tzinfo=expiry.tzinfo or timezone.utc):
                    raise HTTPException(410, "This payment request has expired.")
                cur.execute("SELECT 1 FROM nexora_commerce_payments WHERE UPPER(receipt_code)=UPPER(%s) AND payment_id<>%s LIMIT 1", (merchant_receipt, payment_id))
                if cur.fetchone():
                    raise HTTPException(409, "This M-PESA receipt is assigned to another checkout.")
                cur.execute("UPDATE nexora_commerce_payments SET status='verified',verified_at=NOW() WHERE payment_id=%s", (payment_id,))
                if product_type == "export_bundle":
                    credits = int(EXPORT_BUNDLES[product_id]["export_credits"])
                    cur.execute("INSERT INTO nexora_export_balances(user_id,credits) VALUES(%s,%s) ON CONFLICT(user_id) DO UPDATE SET credits=nexora_export_balances.credits+EXCLUDED.credits,updated_at=NOW()", (user_id, credits))
                    cur.execute("INSERT INTO nexora_export_ledger(entry_id,user_id,delta,entry_type,reference) VALUES(%s,%s,%s,'bundle_purchase',%s)",
                                (uuid4().hex, user_id, credits, payment_id))
                elif product_type == "advanced_service" and product_id == ADVANCED_PRODUCT["id"]:
                    cur.execute("SELECT expires_at FROM nexora_advanced_subscriptions WHERE user_id=%s FOR UPDATE", (user_id,))
                    existing = cur.fetchone()
                    now = datetime.now(timezone.utc)
                    expiry_base = existing[0] if existing and existing[0] and existing[0] > now else now
                    new_expiry = expiry_base + timedelta(days=ADVANCED_PRODUCT["period_days"])
                    cur.execute("""INSERT INTO nexora_advanced_subscriptions(user_id,status,expires_at,payment_reference,updated_at)
                                   VALUES(%s,'active',%s,%s,NOW()) ON CONFLICT(user_id) DO UPDATE SET status='active',expires_at=EXCLUDED.expires_at,payment_reference=EXCLUDED.payment_reference,updated_at=NOW()""",
                                (user_id, new_expiry, payment_id))
                else:
                    raise HTTPException(422, "This commerce product is no longer supported.")
            conn.commit()
            return {"verified": True, "product_type": product_type, "product_id": product_id}
        except HTTPException:
            conn.rollback()
            raise
        finally:
            release_connection(conn)
    with COMMERCE_LOCK:
        data = _json_read()
        record = next((item for item in data["payments"] if item["payment_id"] == payment_id), None)
        if not record:
            raise HTTPException(404, "Payment request not found.")
        if record["status"] == "verified":
            return {"verified": True, "already_verified": True}
        if record["status"] != "claimed" or str(record.get("receipt_code") or "").upper() != merchant_receipt:
            raise HTTPException(409, "Merchant receipt does not match the customer's submitted receipt.")
        if int(record["amount_kes"]) != payload.paid_amount_kes or int(record.get("paid_amount_kes") or 0) != int(record["amount_kes"]):
            raise HTTPException(409, "Merchant amount does not match the verified checkout amount.")
        if _payment_expired(record):
            raise HTTPException(410, "This payment request has expired.")
        record["status"] = "verified"
        record["verified_at"] = _utc()
        user_id = record["user_id"]
        if record["product_type"] == "export_bundle":
            credits = int(EXPORT_BUNDLES[record["product_id"]]["export_credits"])
            data["balances"][user_id] = int(data["balances"].get(user_id, 0)) + credits
            data["ledger"].append({"user_id": user_id, "delta": credits, "entry_type": "bundle_purchase", "reference": payment_id, "created_at": _utc()})
        else:
            existing = data["subscriptions"].get(user_id)
            now = datetime.now(timezone.utc)
            expiry_base = datetime.fromisoformat(existing["expires_at"].replace("Z", "+00:00")) if existing and existing.get("status") == "active" else now
            if expiry_base.tzinfo is None:
                expiry_base = expiry_base.replace(tzinfo=timezone.utc)
            expiry = max(expiry_base, now) + timedelta(days=ADVANCED_PRODUCT["period_days"])
            data["subscriptions"][user_id] = {"status": "active", "expires_at": expiry.isoformat(), "payment_reference": payment_id}
        _json_write(data)
        return {"verified": True, "product_type": record["product_type"], "product_id": record["product_id"]}


def register_commerce_routes(app: Any) -> None:
    router = APIRouter()

    @router.get("/api/v1/billing/catalog")
    def get_catalog(request: Request):
        _user(request)
        return _catalog()

    @router.get("/api/v1/billing/account")
    def get_account(request: Request):
        user_id = _user(request)
        return _account(user_id)

    @router.post("/api/v1/billing/checkout", status_code=201)
    def create_checkout(payload: CommerceCheckout, request: Request):
        return _payment_create(_user(request), payload)

    @router.post("/api/v1/billing/payments/{payment_id}/claim")
    def claim_payment(payment_id: str, payload: PaymentClaim, request: Request):
        return _payment_claim(_user(request), payment_id, payload)

    @router.get("/api/v1/billing/payments/{payment_id}")
    def get_payment(payment_id: str, request: Request):
        user_id = _user(request)
        record = _payment_get(payment_id)
        if not record or record["user_id"] != user_id:
            raise HTTPException(404, "Payment request not found.")
        return {key: value for key, value in record.items() if key != "user_id"}

    @router.post("/api/v1/billing/payments/{payment_id}/verify")
    def verify_payment(payment_id: str, payload: MerchantVerification, request: Request,
                       x_nexora_payment_secret: str = Header(default="")):
        secret = os.environ.get("NEXORA_PAYMENT_VERIFICATION_SECRET", "")
        if not secret or x_nexora_payment_secret != secret:
            raise HTTPException(403, "Payment reconciliation authority is required.")
        return _payment_verify(payment_id, payload)

    @router.post("/api/v1/billing/exports/reserve")
    def reserve_export(payload: ExportReservation, request: Request):
        user_id = _user(request)
        return reserve_export_credit(user_id, payload.project_id, payload.platform, payload.job_id)

    @router.post("/api/v1/billing/exports/{reservation_id}/settle")
    def settle_export(reservation_id: str, payload: ExportSettlement, request: Request):
        user_id = _user(request)
        return settle_export_credit(user_id, reservation_id, payload.outcome)

    app.include_router(router)
