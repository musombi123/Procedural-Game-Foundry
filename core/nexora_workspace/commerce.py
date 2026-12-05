"""NEXORA commerce control plane: export-credit bundles and optional services.

Projects remain creator-owned regardless of balance or subscription state. Export
credits are reserved before a local build and consumed only after it succeeds.
Payments are manually reconciled against the merchant's independent Pochi record.
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field


EXPORT_BUNDLES: dict[str, dict[str, Any]] = {
    "starter": {"id": "starter", "name": "Starter", "credits": 3, "description": "Three platform exports across your games."},
    "creator": {"id": "creator", "name": "Creator", "credits": 5, "description": "Five platform exports for active game makers."},
    "studio": {"id": "studio", "name": "Studio", "credits": 10, "description": "Ten platform exports across your studio projects."},
}

ADVANCED_SERVICES: dict[str, dict[str, Any]] = {
    "creator_flow_standard": {
        "id": "creator_flow_standard",
        "name": "Creator Flow Standard",
        "billing_period": "30 days",
        "description": "Extended story and movie workflows, more episodes and a larger production allowance.",
        "features": ["creator-flow-standard", "extended-media-duration", "expanded-production-capacity"],
    },
    "creator_flow_pro": {
        "id": "creator_flow_pro",
        "name": "Creator Flow Pro",
        "billing_period": "30 days",
        "description": "Advanced PC-target Creator Flow capacity for larger worlds, teams and production workflows.",
        "features": ["creator-flow-pro", "pc-target-workflows", "advanced-production-capacity"],
    },
    "creator_flow_studio": {
        "id": "creator_flow_studio",
        "name": "Creator Flow Studio",
        "billing_period": "30 days",
        "description": "Highest Creator Flow capacity for multi-episode and larger studio-scale projects.",
        "features": ["creator-flow-studio", "studio-production-capacity", "multi-episode-workflows"],
    },
    "advanced_monetization": {
        "id": "advanced_monetization",
        "name": "Advanced monetization",
        "billing_period": "30 days",
        "description": "Advanced advertising, in-game purchase and player-subscription integration services.",
        "features": ["ad-integration", "in-app-purchases", "player-subscriptions"],
    },
    "analytics_plus": {
        "id": "analytics_plus",
        "name": "Analytics Plus",
        "billing_period": "30 days",
        "description": "Advanced game analytics integration and reporting features as they become available.",
        "features": ["analytics", "retention-reporting"],
    },
    "publishing_assistance": {
        "id": "publishing_assistance",
        "name": "Publishing assistance",
        "billing_period": "30 days",
        "description": "Advanced release preparation, store metadata and publishing workflow assistance.",
        "features": ["release-preparation", "store-metadata"],
    },
}

_PLATFORM_CREDITS_DEFAULT = {"web": 1, "android": 1, "windows": 1, "linux": 1}
_JSON_LOCK = threading.RLock()


class CheckoutPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_type: Literal["export_bundle", "service_subscription"]
    product_id: str = Field(min_length=2, max_length=48, pattern=r"^[a-z][a-z0-9_]*$")
    payer_phone: str = Field(min_length=9, max_length=16, pattern=r"^\+?[0-9]{9,15}$")
    project_id: str | None = Field(default=None, max_length=96)


class PaymentClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mpesa_receipt: str = Field(min_length=8, max_length=24, pattern=r"^[A-Za-z0-9]+$")
    paid_amount_kes: int = Field(ge=1, le=250000)
    payer_phone: str = Field(min_length=9, max_length=16, pattern=r"^[+0-9]+$")


class MerchantPaymentVerification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mpesa_receipt: str = Field(min_length=8, max_length=24, pattern=r"^[A-Za-z0-9]+$")
    paid_amount_kes: int = Field(ge=1, le=250000)


class ExportReservationPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str = Field(min_length=1, max_length=96, pattern=r"^[A-Za-z0-9_-]+$")
    target: Literal["web", "android", "windows", "linux"]
    idempotency_key: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _database_url() -> str:
    return os.environ.get("NEXORA_DATABASE_URL", "").strip()


def _connect():
    if not _database_url():
        return None
    try:
        import psycopg
        return psycopg.connect(_database_url())
    except ImportError as exc:
        raise HTTPException(503, "The PostgreSQL driver is not installed on the NEXORA billing service.") from exc
    except Exception as exc:
        raise HTTPException(503, "The NEXORA commerce database is unavailable.") from exc


def _ensure_schema(conn) -> None:
    with conn.cursor() as cur:
        cur.execute("""
        CREATE TABLE IF NOT EXISTS nexora_commerce_payments (
          payment_id TEXT PRIMARY KEY,
          reference TEXT UNIQUE NOT NULL,
          user_id TEXT NOT NULL,
          product_type TEXT NOT NULL,
          product_id TEXT NOT NULL,
          project_id TEXT,
          amount_kes INTEGER NOT NULL,
          credits INTEGER NOT NULL DEFAULT 0,
          currency TEXT NOT NULL DEFAULT 'KES',
          status TEXT NOT NULL DEFAULT 'pending',
          payer_phone TEXT NOT NULL,
          receipt_code TEXT UNIQUE,
          paid_amount_kes INTEGER,
          merchant_receipt_code TEXT,
          merchant_paid_amount_kes INTEGER,
          created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          expires_at TIMESTAMPTZ NOT NULL,
          claimed_at TIMESTAMPTZ,
          verified_at TIMESTAMPTZ
        )
        """)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS nexora_export_balances (
          user_id TEXT PRIMARY KEY,
          available_credits INTEGER NOT NULL DEFAULT 0,
          purchased_credits INTEGER NOT NULL DEFAULT 0,
          consumed_credits INTEGER NOT NULL DEFAULT 0,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS nexora_export_reservations (
          reservation_id TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          project_id TEXT NOT NULL,
          target TEXT NOT NULL,
          credits INTEGER NOT NULL,
          idempotency_key TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'reserved',
          created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          expires_at TIMESTAMPTZ NOT NULL,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          UNIQUE(user_id, idempotency_key)
        )
        """)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS nexora_service_subscriptions (
          user_id TEXT NOT NULL,
          service_id TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'active',
          starts_at TIMESTAMPTZ NOT NULL,
          expires_at TIMESTAMPTZ NOT NULL,
          payment_reference TEXT NOT NULL,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          PRIMARY KEY(user_id, service_id)
        )
        """)
    conn.commit()


def _commerce_path(manager: Any) -> Path:
    root = Path(os.environ.get("NEXORA_COMMERCE_DIR", str(manager.root.parent / "nexora-commerce"))).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root / "commerce.json"


def _load_json(manager: Any) -> dict[str, Any]:
    path = _commerce_path(manager)
    if not path.is_file():
        return {"payments": [], "balances": {}, "reservations": [], "subscriptions": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Commerce data must be an object.")
        data.setdefault("payments", [])
        data.setdefault("balances", {})
        data.setdefault("reservations", [])
        data.setdefault("subscriptions", [])
        return data
    except (OSError, ValueError) as exc:
        raise HTTPException(500, "NEXORA local commerce ledger is unreadable.") from exc


def _save_json(manager: Any, data: dict[str, Any]) -> None:
    path = _commerce_path(manager)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(path)


def _production_without_database() -> bool:
    return bool(os.environ.get("RENDER")) or os.environ.get("NEXORA_ENV", "").lower() == "production"


def _price_map(env_name: str, valid_ids: set[str]) -> dict[str, int]:
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return {}
    try:
        values = json.loads(raw)
        if not isinstance(values, dict):
            raise ValueError("expected an object")
        return {key: int(value) for key, value in values.items()
                if key in valid_ids and not isinstance(value, bool) and int(value) > 0}
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(503, f"{env_name} must be a JSON object of positive KES prices.") from exc


def _merchant_number() -> str:
    raw = os.environ.get("NEXORA_POCHI_MERCHANT_NUMBER", "0742466828").strip()
    digits = re.sub(r"[^0-9]", "", raw)
    if digits.startswith("0") and len(digits) == 10:
        return digits
    if digits.startswith("254") and len(digits) == 12:
        return "0" + digits[3:]
    return ""


def _expired(raw: Any) -> bool:
    try:
        expiry = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) >= expiry
    except (TypeError, ValueError):
        return True


def _payment_from_row(row) -> dict[str, Any]:
    keys = [
        "payment_id", "reference", "user_id", "product_type", "product_id",
        "project_id", "amount_kes", "credits", "currency", "status", "payer_phone",
        "receipt_code", "paid_amount_kes", "merchant_receipt_code",
        "merchant_paid_amount_kes", "created_at", "expires_at", "claimed_at", "verified_at",
    ]
    return {key: (value.isoformat() if hasattr(value, "isoformat") else value)
            for key, value in zip(keys, row)}


def _get_payment(manager: Any, payment_id: str) -> dict[str, Any] | None:
    conn = _connect()
    if conn:
        _ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("""SELECT payment_id,reference,user_id,product_type,product_id,project_id,
                amount_kes,credits,currency,status,payer_phone,receipt_code,paid_amount_kes,
                merchant_receipt_code,merchant_paid_amount_kes,created_at,expires_at,claimed_at,verified_at
                FROM nexora_commerce_payments WHERE payment_id=%s""", (payment_id,))
            row = cur.fetchone()
        conn.close()
        return _payment_from_row(row) if row else None
    with _JSON_LOCK:
        return next((item for item in _load_json(manager)["payments"] if item["payment_id"] == payment_id), None)


def _account_snapshot(manager: Any, user_id: str) -> dict[str, Any]:
    conn = _connect()
    if conn:
        _ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT available_credits,purchased_credits,consumed_credits FROM nexora_export_balances WHERE user_id=%s", (user_id,))
            balance = cur.fetchone() or (0, 0, 0)
            cur.execute("""SELECT service_id,status,expires_at,payment_reference
                FROM nexora_service_subscriptions WHERE user_id=%s ORDER BY service_id""", (user_id,))
            services = cur.fetchall()
        conn.close()
        active = []
        for service_id, status, expiry, reference in services:
            expiry_text = expiry.isoformat() if hasattr(expiry, "isoformat") else str(expiry)
            if status == "active" and not _expired(expiry_text):
                active.append({"id": service_id, "status": status, "expires_at": expiry_text, "payment_reference": reference})
        return {"export_credits": {"available": balance[0], "purchased": balance[1], "consumed": balance[2]},
                "active_services": active, "projects_remain_owned": True}
    if _production_without_database():
        raise HTTPException(503, "Configure NEXORA_DATABASE_URL before enabling commerce in production.")
    with _JSON_LOCK:
        data = _load_json(manager)
        balance = data["balances"].get(user_id, {})
        active = []
        for item in data["subscriptions"]:
            if item.get("user_id") == user_id and item.get("status") == "active" and not _expired(item.get("expires_at")):
                active.append({key: item.get(key) for key in ("service_id", "status", "expires_at", "payment_reference")})
        return {"export_credits": {
            "available": int(balance.get("available_credits", 0)),
            "purchased": int(balance.get("purchased_credits", 0)),
            "consumed": int(balance.get("consumed_credits", 0)),
        }, "active_services": active, "projects_remain_owned": True}


def _price_quote(product_type: str, product_id: str) -> tuple[int, int]:
    if product_type == "export_bundle":
        if product_id not in EXPORT_BUNDLES:
            raise HTTPException(422, "Choose a valid export bundle.")
        prices = _price_map("NEXORA_EXPORT_BUNDLE_PRICES_KES", set(EXPORT_BUNDLES))
        credits = int(EXPORT_BUNDLES[product_id]["credits"])
    else:
        if product_id not in ADVANCED_SERVICES:
            raise HTTPException(422, "Choose a valid advanced service.")
        prices = _price_map("NEXORA_ADVANCED_SERVICE_PRICES_KES", set(ADVANCED_SERVICES))
        credits = 0
    if product_id not in prices:
        env = "NEXORA_EXPORT_BUNDLE_PRICES_KES" if product_type == "export_bundle" else "NEXORA_ADVANCED_SERVICE_PRICES_KES"
        raise HTTPException(503, f"The KES price for {product_id} has not been configured by NEXORA yet.")
    return prices[product_id], credits


def _create_payment(manager: Any, record: dict[str, Any]) -> None:
    conn = _connect()
    if conn:
        _ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO nexora_commerce_payments
                (payment_id,reference,user_id,product_type,product_id,project_id,amount_kes,credits,
                 currency,status,payer_phone,expires_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'KES','pending',%s,%s)""",
                (record["payment_id"], record["reference"], record["user_id"], record["product_type"],
                 record["product_id"], record.get("project_id"), record["amount_kes"], record["credits"],
                 record["payer_phone"], record["expires_at"]))
        conn.commit()
        conn.close()
        return
    if _production_without_database():
        raise HTTPException(503, "Configure NEXORA_DATABASE_URL for secure, durable NEXORA payment records.")
    with _JSON_LOCK:
        data = _load_json(manager)
        data["payments"].append(record)
        _save_json(manager, data)


def _claim_payment(manager: Any, payment_id: str, user_id: str, payload: PaymentClaim) -> dict[str, Any]:
    receipt = payload.mpesa_receipt.strip().upper()
    conn = _connect()
    if conn:
        _ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT status,amount_kes,expires_at FROM nexora_commerce_payments WHERE payment_id=%s AND user_id=%s FOR UPDATE", (payment_id, user_id))
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "Payment request not found.")
            status, amount, expires_at = row
            if status == "verified":
                return {"status": "verified"}
            if status not in {"pending", "claimed"} or _expired(expires_at):
                raise HTTPException(410, "This payment request has expired. Create a new checkout.")
            if payload.paid_amount_kes != int(amount):
                raise HTTPException(422, "The claimed amount does not match the invoice.")
            cur.execute("SELECT 1 FROM nexora_commerce_payments WHERE UPPER(receipt_code)=UPPER(%s) AND payment_id<>%s LIMIT 1", (receipt, payment_id))
            if cur.fetchone():
                raise HTTPException(409, "This M-PESA transaction code has already been claimed.")
            cur.execute("""UPDATE nexora_commerce_payments SET status='claimed',receipt_code=%s,
                paid_amount_kes=%s,payer_phone=%s,claimed_at=NOW() WHERE payment_id=%s""",
                (receipt, payload.paid_amount_kes, payload.payer_phone, payment_id))
        conn.commit()
        conn.close()
        return {"status": "claimed", "message": "Receipt submitted. Credits or service access remain locked until merchant reconciliation."}
    if _production_without_database():
        raise HTTPException(503, "Configure NEXORA_DATABASE_URL before accepting production payment claims.")
    with _JSON_LOCK:
        data = _load_json(manager)
        record = next((item for item in data["payments"] if item["payment_id"] == payment_id and item["user_id"] == user_id), None)
        if not record:
            raise HTTPException(404, "Payment request not found.")
        if record["status"] == "verified":
            return {"status": "verified"}
        if record["status"] not in {"pending", "claimed"} or _expired(record.get("expires_at")):
            raise HTTPException(410, "This payment request has expired. Create a new checkout.")
        if payload.paid_amount_kes != int(record["amount_kes"]):
            raise HTTPException(422, "The claimed amount does not match the invoice.")
        if any(str(item.get("receipt_code") or "").upper() == receipt and item["payment_id"] != payment_id for item in data["payments"]):
            raise HTTPException(409, "This M-PESA transaction code has already been claimed.")
        record.update({"status": "claimed", "receipt_code": receipt, "paid_amount_kes": payload.paid_amount_kes,
                       "payer_phone": payload.payer_phone, "claimed_at": _utc()})
        _save_json(manager, data)
        return {"status": "claimed", "message": "Receipt submitted. Credits or service access remain locked until merchant reconciliation."}


def _verify_payment(manager: Any, payment_id: str, merchant_receipt: str, merchant_amount: int) -> dict[str, Any]:
    receipt = merchant_receipt.strip().upper()
    conn = _connect()
    if conn:
        _ensure_schema(conn)
        try:
            with conn.cursor() as cur:
                cur.execute("""SELECT user_id,product_type,product_id,amount_kes,credits,status,
                    receipt_code,paid_amount_kes,expires_at,reference FROM nexora_commerce_payments
                    WHERE payment_id=%s FOR UPDATE""", (payment_id,))
                row = cur.fetchone()
                if not row:
                    raise HTTPException(404, "Payment request not found.")
                user_id, product_type, product_id, amount, credits, status, claim, claimed_amount, expires_at, reference = row
                if status == "verified":
                    conn.commit()
                    return {"verified": True, "already_verified": True}
                if status != "claimed" or _expired(expires_at):
                    raise HTTPException(410, "Only an unexpired claimed payment can be reconciled.")
                if receipt != str(claim or "").strip().upper():
                    raise HTTPException(409, "Merchant receipt does not match the customer's submitted receipt.")
                if int(claimed_amount or 0) != int(amount) or int(merchant_amount) != int(amount):
                    raise HTTPException(409, "The customer claim and merchant received-payment amount must exactly match the invoice.")
                cur.execute("SELECT 1 FROM nexora_commerce_payments WHERE UPPER(receipt_code)=UPPER(%s) AND payment_id<>%s LIMIT 1", (receipt, payment_id))
                if cur.fetchone():
                    raise HTTPException(409, "This M-PESA transaction code is already assigned to another payment.")
                cur.execute("""UPDATE nexora_commerce_payments SET status='verified',merchant_receipt_code=%s,
                    merchant_paid_amount_kes=%s,verified_at=NOW() WHERE payment_id=%s""", (receipt, merchant_amount, payment_id))
                if product_type == "export_bundle":
                    cur.execute("""INSERT INTO nexora_export_balances(user_id,available_credits,purchased_credits,consumed_credits)
                        VALUES(%s,%s,%s,0) ON CONFLICT(user_id) DO UPDATE SET
                        available_credits=nexora_export_balances.available_credits+EXCLUDED.available_credits,
                        purchased_credits=nexora_export_balances.purchased_credits+EXCLUDED.purchased_credits,updated_at=NOW()""",
                        (user_id, credits, credits))
                else:
                    days = max(1, min(365, int(os.environ.get("NEXORA_SERVICE_SUBSCRIPTION_DAYS", "30"))))
                    cur.execute("""INSERT INTO nexora_service_subscriptions(user_id,service_id,status,starts_at,expires_at,payment_reference)
                        VALUES(%s,%s,'active',NOW(),NOW()+(%s * INTERVAL '1 day'),%s)
                        ON CONFLICT(user_id,service_id) DO UPDATE SET status='active',
                        starts_at=GREATEST(NOW(),nexora_service_subscriptions.expires_at),
                        expires_at=GREATEST(NOW(),nexora_service_subscriptions.expires_at)+(%s * INTERVAL '1 day'),
                        payment_reference=EXCLUDED.payment_reference,updated_at=NOW()""",
                        (user_id, product_id, days, reference, days))
            conn.commit()
            return {"verified": True, "product_type": product_type, "product_id": product_id, "credits_added": credits}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    if _production_without_database():
        raise HTTPException(503, "Configure NEXORA_DATABASE_URL before verifying production payments.")
    with _JSON_LOCK:
        data = _load_json(manager)
        record = next((item for item in data["payments"] if item["payment_id"] == payment_id), None)
        if not record:
            raise HTTPException(404, "Payment request not found.")
        if record["status"] == "verified":
            return {"verified": True, "already_verified": True}
        if record["status"] != "claimed" or _expired(record.get("expires_at")):
            raise HTTPException(410, "Only an unexpired claimed payment can be reconciled.")
        if receipt != str(record.get("receipt_code") or "").strip().upper():
            raise HTTPException(409, "Merchant receipt does not match the customer's submitted receipt.")
        if int(record.get("paid_amount_kes") or 0) != int(record["amount_kes"]) or int(merchant_amount) != int(record["amount_kes"]):
            raise HTTPException(409, "The customer claim and merchant received-payment amount must exactly match the invoice.")
        if any(str(item.get("receipt_code") or "").upper() == receipt and item["payment_id"] != payment_id for item in data["payments"]):
            raise HTTPException(409, "This M-PESA transaction code is already assigned to another payment.")
        record.update({"status": "verified", "merchant_receipt_code": receipt, "merchant_paid_amount_kes": merchant_amount, "verified_at": _utc()})
        if record["product_type"] == "export_bundle":
            balance = data["balances"].setdefault(record["user_id"], {"available_credits": 0, "purchased_credits": 0, "consumed_credits": 0})
            balance["available_credits"] += int(record["credits"])
            balance["purchased_credits"] += int(record["credits"])
        else:
            days = max(1, min(365, int(os.environ.get("NEXORA_SERVICE_SUBSCRIPTION_DAYS", "30"))))
            existing = next((item for item in data["subscriptions"] if item["user_id"] == record["user_id"] and item["service_id"] == record["product_id"]), None)
            start = datetime.now(timezone.utc)
            if existing and not _expired(existing.get("expires_at")):
                start = datetime.fromisoformat(existing["expires_at"].replace("Z", "+00:00"))
            subscription = {"user_id": record["user_id"], "service_id": record["product_id"], "status": "active",
                            "starts_at": start.isoformat(), "expires_at": (start + timedelta(days=days)).isoformat(),
                            "payment_reference": record["reference"]}
            if existing:
                existing.update(subscription)
            else:
                data["subscriptions"].append(subscription)
        _save_json(manager, data)
        return {"verified": True, "product_type": record["product_type"], "product_id": record["product_id"], "credits_added": record["credits"]}


def _credit_cost(target: str) -> int:
    costs = _price_map("NEXORA_EXPORT_CREDIT_COSTS", {"web", "android", "windows", "linux"})
    value = costs.get(target, _PLATFORM_CREDITS_DEFAULT[target])
    if value < 1:
        raise HTTPException(503, "Export credit costs must be positive integers.")
    return value


def _expire_reservations_db(conn, user_id: str) -> None:
    with conn.cursor() as cur:
        cur.execute("""SELECT COALESCE(SUM(credits),0) FROM nexora_export_reservations
            WHERE user_id=%s AND state='reserved' AND expires_at<=NOW()""", (user_id,))
        expired_credits = int(cur.fetchone()[0] or 0)
        if expired_credits:
            cur.execute("""UPDATE nexora_export_reservations SET state='released',updated_at=NOW()
                WHERE user_id=%s AND state='reserved' AND expires_at<=NOW()""", (user_id,))
            cur.execute("""UPDATE nexora_export_balances SET available_credits=available_credits+%s,updated_at=NOW()
                WHERE user_id=%s""", (expired_credits, user_id))


def _reserve_export(manager: Any, user_id: str, payload: ExportReservationPayload) -> dict[str, Any]:
    cost = _credit_cost(payload.target)
    reservation_id = uuid4().hex
    conn = _connect()
    if conn:
        _ensure_schema(conn)
        try:
            with conn.cursor() as cur:
                cur.execute("""INSERT INTO nexora_export_balances(user_id) VALUES(%s)
                    ON CONFLICT(user_id) DO NOTHING""", (user_id,))
                cur.execute("SELECT available_credits FROM nexora_export_balances WHERE user_id=%s FOR UPDATE", (user_id,))
                _expire_reservations_db(conn, user_id)
                cur.execute("SELECT available_credits FROM nexora_export_balances WHERE user_id=%s FOR UPDATE", (user_id,))
                available = int(cur.fetchone()[0])
                cur.execute("""SELECT reservation_id,credits,state FROM nexora_export_reservations
                    WHERE user_id=%s AND idempotency_key=%s""", (user_id, payload.idempotency_key))
                existing = cur.fetchone()
                if existing:
                    if existing[2] != "reserved":
                        raise HTTPException(409, "This export authorization was already settled. Start a new export job to request a fresh reservation.")
                    conn.commit()
                    return {"reservation_id": existing[0], "credits_reserved": existing[1], "state": existing[2], "available_credits": available}
                if available < cost:
                    raise HTTPException(402, {"code": "EXPORT_CREDITS_REQUIRED", "message": f"This {payload.target} export requires {cost} credit(s); your available balance is {available}. Purchase an export bundle to continue.", "required_credits": cost, "available_credits": available})
                cur.execute("UPDATE nexora_export_balances SET available_credits=available_credits-%s,updated_at=NOW() WHERE user_id=%s", (cost, user_id))
                cur.execute("""INSERT INTO nexora_export_reservations(reservation_id,user_id,project_id,target,credits,idempotency_key,state,expires_at)
                    VALUES(%s,%s,%s,%s,%s,%s,'reserved',NOW()+INTERVAL '24 hours')""",
                    (reservation_id, user_id, payload.project_id, payload.target, cost, payload.idempotency_key))
                cur.execute("SELECT available_credits FROM nexora_export_balances WHERE user_id=%s", (user_id,))
                available_after = int(cur.fetchone()[0])
            conn.commit()
            return {"reservation_id": reservation_id, "credits_reserved": cost, "state": "reserved", "available_credits": available_after}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    if _production_without_database():
        raise HTTPException(503, "Configure NEXORA_DATABASE_URL before authorizing paid exports in production.")
    with _JSON_LOCK:
        data = _load_json(manager)
        for item in data["reservations"]:
            if item["user_id"] == user_id and item["idempotency_key"] == payload.idempotency_key:
                if item["state"] != "reserved":
                    raise HTTPException(409, "This export authorization was already settled. Start a new export job to request a fresh reservation.")
                return {"reservation_id": item["reservation_id"], "credits_reserved": item["credits"], "state": item["state"], "available_credits": int(data["balances"].get(user_id, {}).get("available_credits", 0))}
        balance = data["balances"].setdefault(user_id, {"available_credits": 0, "purchased_credits": 0, "consumed_credits": 0})
        now = datetime.now(timezone.utc)
        for item in data["reservations"]:
            if item["user_id"] == user_id and item["state"] == "reserved" and _expired(item.get("expires_at")):
                item["state"] = "released"
                balance["available_credits"] += int(item["credits"])
        available = int(balance["available_credits"])
        if available < cost:
            raise HTTPException(402, {"code": "EXPORT_CREDITS_REQUIRED", "message": f"This {payload.target} export requires {cost} credit(s); your available balance is {available}. Purchase an export bundle to continue.", "required_credits": cost, "available_credits": available})
        balance["available_credits"] -= cost
        reservation = {"reservation_id": reservation_id, "user_id": user_id, "project_id": payload.project_id,
                       "target": payload.target, "credits": cost, "idempotency_key": payload.idempotency_key,
                       "state": "reserved", "created_at": _utc(), "expires_at": (now + timedelta(hours=24)).isoformat()}
        data["reservations"].append(reservation)
        _save_json(manager, data)
        return {"reservation_id": reservation_id, "credits_reserved": cost, "state": "reserved", "available_credits": balance["available_credits"]}


def _update_reservation(manager: Any, user_id: str, reservation_id: str, action: str) -> dict[str, Any]:
    conn = _connect()
    if conn:
        _ensure_schema(conn)
        try:
            with conn.cursor() as cur:
                cur.execute("""SELECT credits,state FROM nexora_export_reservations
                    WHERE reservation_id=%s AND user_id=%s FOR UPDATE""", (reservation_id, user_id))
                row = cur.fetchone()
                if not row:
                    raise HTTPException(404, "Export reservation not found.")
                credits, state = int(row[0]), row[1]
                if state != "reserved":
                    conn.commit()
                    return {"reservation_id": reservation_id, "state": state, "credits": credits}
                if action == "complete":
                    cur.execute("""UPDATE nexora_export_reservations SET state='consumed',updated_at=NOW()
                        WHERE reservation_id=%s""", (reservation_id,))
                    cur.execute("""UPDATE nexora_export_balances SET consumed_credits=consumed_credits+%s,updated_at=NOW()
                        WHERE user_id=%s""", (credits, user_id))
                else:
                    cur.execute("""UPDATE nexora_export_reservations SET state='released',updated_at=NOW()
                        WHERE reservation_id=%s""", (reservation_id,))
                    cur.execute("""UPDATE nexora_export_balances SET available_credits=available_credits+%s,updated_at=NOW()
                        WHERE user_id=%s""", (credits, user_id))
            conn.commit()
            return {"reservation_id": reservation_id, "state": "consumed" if action == "complete" else "released", "credits": credits}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    if _production_without_database():
        raise HTTPException(503, "Configure NEXORA_DATABASE_URL before updating export reservations.")
    with _JSON_LOCK:
        data = _load_json(manager)
        row = next((item for item in data["reservations"] if item["reservation_id"] == reservation_id and item["user_id"] == user_id), None)
        if not row:
            raise HTTPException(404, "Export reservation not found.")
        if row["state"] == "reserved":
            balance = data["balances"].setdefault(user_id, {"available_credits": 0, "purchased_credits": 0, "consumed_credits": 0})
            if action == "complete":
                row["state"] = "consumed"
                balance["consumed_credits"] += int(row["credits"])
            else:
                row["state"] = "released"
                balance["available_credits"] += int(row["credits"])
            row["updated_at"] = _utc()
            _save_json(manager, data)
        return {"reservation_id": reservation_id, "state": row["state"], "credits": int(row["credits"])}


def register_commerce_routes(app: Any, manager: Any) -> None:
    router = APIRouter(tags=["NEXORA Commerce"])

    def current_user(request: Request) -> str:
        user = getattr(request.state, "nexora_user_id", None)
        if not user:
            raise HTTPException(401, "Sign in to your NEXORA account.")
        return str(user)

    @router.get("/api/v1/commerce/catalog")
    def commerce_catalog(request: Request):
        user = current_user(request)
        bundle_prices = _price_map("NEXORA_EXPORT_BUNDLE_PRICES_KES", set(EXPORT_BUNDLES))
        service_prices = _price_map("NEXORA_ADVANCED_SERVICE_PRICES_KES", set(ADVANCED_SERVICES))
        snapshot = _account_snapshot(manager, user)
        return {
            "export_bundles": [{**item, "price_kes": bundle_prices.get(key), "price_configured": key in bundle_prices}
                               for key, item in EXPORT_BUNDLES.items()],
            "advanced_services": [{**item, "price_kes": service_prices.get(key), "price_configured": key in service_prices}
                                  for key, item in ADVANCED_SERVICES.items()],
            "export_credit_costs": {target: _credit_cost(target) for target in _PLATFORM_CREDITS_DEFAULT},
            "payment": {"method": "Pochi la Biashara", "merchant_number": _merchant_number() or None,
                        "merchant_number_configured": bool(_merchant_number()), "automatic_confirmation": False,
                        "verification": "Manual merchant-side reconciliation; customer receipt claims alone do not unlock purchases."},
            **snapshot,
        }

    @router.get("/api/v1/commerce/entitlements")
    def commerce_entitlements(request: Request):
        return _account_snapshot(manager, current_user(request))

    @router.post("/api/v1/commerce/checkout", status_code=201)
    def commerce_checkout(payload: CheckoutPayload, request: Request):
        user = current_user(request)
        merchant = _merchant_number()
        if not merchant:
            raise HTTPException(503, "NEXORA's Pochi merchant number is not configured.")
        amount, credits = _price_quote(payload.product_type, payload.product_id)
        if payload.project_id and not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", payload.project_id):
            raise HTTPException(422, "Invalid project reference.")
        if _production_without_database() and not _database_url():
            raise HTTPException(503, "Configure NEXORA_DATABASE_URL before accepting production payments.")
        reference = "NX" + uuid4().hex[:10].upper()
        payment_id = uuid4().hex
        expires_at = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
        record = {"payment_id": payment_id, "reference": reference, "user_id": user,
                  "product_type": payload.product_type, "product_id": payload.product_id,
                  "project_id": payload.project_id, "amount_kes": amount, "credits": credits,
                  "currency": "KES", "status": "pending", "payer_phone": payload.payer_phone,
                  "created_at": _utc(), "expires_at": expires_at, "receipt_code": None,
                  "paid_amount_kes": None, "claimed_at": None, "verified_at": None}
        _create_payment(manager, record)
        return {"payment_id": payment_id, "reference": reference, "product_type": payload.product_type,
                "product_id": payload.product_id, "amount_kes": amount, "currency": "KES",
                "credits": credits, "status": "pending", "merchant_number": merchant,
                "instructions": ["Pay the exact invoice amount to the NEXORA Pochi la Biashara number.",
                                 "Keep the M-PESA receipt and submit its transaction code in NEXORA.",
                                 "Purchases are activated only after independent merchant-side verification."],
                "expires_at": expires_at}

    @router.get("/api/v1/commerce/payments/{payment_id}")
    def commerce_payment_status(payment_id: str, request: Request):
        record = _get_payment(manager, payment_id)
        if not record or record["user_id"] != current_user(request):
            raise HTTPException(404, "Payment request not found.")
        return {key: value for key, value in record.items() if key != "user_id"}

    @router.post("/api/v1/commerce/payments/{payment_id}/claim")
    def commerce_payment_claim(payment_id: str, payload: PaymentClaim, request: Request):
        return _claim_payment(manager, payment_id, current_user(request), payload)

    @router.post("/api/v1/commerce/payments/{payment_id}/verify")
    def commerce_payment_verify(payment_id: str, payload: MerchantPaymentVerification,
                                x_nexora_payment_secret: str = Header(default="")):
        secret = os.environ.get("NEXORA_PAYMENT_VERIFICATION_SECRET", "")
        if not secret or x_nexora_payment_secret != secret:
            raise HTTPException(403, "Payment reconciliation authority is required.")
        return _verify_payment(manager, payment_id, payload.mpesa_receipt, payload.paid_amount_kes)

    @router.post("/api/v1/commerce/exports/reserve")
    def reserve_export(payload: ExportReservationPayload, request: Request):
        return _reserve_export(manager, current_user(request), payload)

    @router.post("/api/v1/commerce/exports/{reservation_id}/complete")
    def complete_export(reservation_id: str, request: Request):
        return _update_reservation(manager, current_user(request), reservation_id, "complete")

    @router.post("/api/v1/commerce/exports/{reservation_id}/release")
    def release_export(reservation_id: str, request: Request):
        return _update_reservation(manager, current_user(request), reservation_id, "release")

    app.include_router(router)
