"""Service-authenticated bridge for approved High Council work packages.

This is a control-plane register only. It never receives project files, media,
local filesystem paths, device metrics, signing keys, or build payloads.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core.nexora_workspace.db import get_connection, release_connection

router = APIRouter(prefix="/api/v1/council", tags=["high-council-integration"])
_REFERENCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,119}$")
_ALLOWED_EVENTS = {
    "work_started": "in_progress",
    "work_blocked": "blocked",
    "work_resumed": "in_progress",
    "work_submitted": "submitted",
    "work_reopened": "in_progress",
}

# Stable execution domains keep each protected Council seat tied to actual
# Foundry engineering work. Level 3 specialist assignments inherit the parent.
_EXECUTION_DOMAINS = {
    "engine": "runtime_engine_and_performance",
    "gameplay": "gameplay_systems_and_playtesting",
    "art-world": "art_assets_and_world_quality",
    "ai-npc": "npc_behaviour_and_dialogue",
    "platform": "creator_platform_and_release_pipeline",
    "research": "technical_research_and_validation",
}


def _execution_domain(payload: CouncilAssignment) -> str:
    return _EXECUTION_DOMAINS.get(payload.parent_seat_slug or "", "cross_functional_foundry_work")


class CouncilAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assignment_ref: str = Field(min_length=3, max_length=120)
    responsibility_ref: str = Field(min_length=3, max_length=80)
    responsibility_version: int = Field(ge=1)
    title: str = Field(min_length=3, max_length=180)
    purpose: str = Field(min_length=3, max_length=3000)
    deliverable: str = Field(min_length=3, max_length=6000)
    acceptance_criteria: str = Field(min_length=3, max_length=6000)
    scope_description: str = Field(min_length=3, max_length=6000)
    scope_reference: str | None = Field(default=None, max_length=160)
    organisational_level: int = Field(ge=1, le=5)
    responsibility_class: str = Field(min_length=2, max_length=32)
    parent_seat_slug: str | None = Field(default=None, max_length=64)
    accountable_owner_ref: str = Field(min_length=1, max_length=80)
    assignee_ref: str = Field(min_length=1, max_length=80)
    reviewer_ref: str = Field(min_length=1, max_length=80)
    due_at: datetime | None = None
    authority_basis_reference: str = Field(min_length=1, max_length=160)

    @field_validator("assignment_ref", "responsibility_ref")
    @classmethod
    def valid_reference(cls, value: str) -> str:
        value = value.strip()
        if not _REFERENCE.fullmatch(value):
            raise ValueError("Reference contains unsupported characters.")
        return value

    @field_validator("title", "purpose", "deliverable", "acceptance_criteria", "scope_description")
    @classmethod
    def clean_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Text fields cannot be blank.")
        return value


class FoundryWorkEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str = Field(default_factory=lambda: uuid4().hex, min_length=16, max_length=64)
    event_type: Literal["work_started", "work_blocked", "work_resumed", "work_submitted", "work_reopened"]
    note: str = Field(min_length=3, max_length=3000)
    evidence_refs: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("note")
    @classmethod
    def clean_note(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def submitted_work_must_include_evidence(self):
        if self.event_type == "work_submitted" and not self.evidence_refs:
            raise ValueError("A submitted work event requires at least one evidence reference.")
        return self


def _secret() -> bytes:
    value = os.environ.get("NEXORA_COUNCIL_INTEGRATION_SECRET", "").strip()
    if len(value) < 32:
        raise HTTPException(503, "High Council integration is not configured.")
    return value.encode("utf-8")


def _signature(method: str, path: str, timestamp: str, body: bytes, secret: bytes) -> str:
    canonical = b"\\n".join((method.upper().encode(), path.encode(), timestamp.encode(), body))
    return "sha256=" + hmac.new(secret, canonical, hashlib.sha256).hexdigest()


async def _require_service_signature(request: Request, body: bytes) -> None:
    secret = _secret()
    timestamp = request.headers.get("x-nexora-council-timestamp", "")
    supplied = request.headers.get("x-nexora-council-signature", "")
    try:
        stamp = int(timestamp)
    except (TypeError, ValueError):
        raise HTTPException(401, "Missing or invalid integration timestamp.") from None
    if abs(int(time.time()) - stamp) > 300:
        raise HTTPException(401, "Integration request timestamp is outside the allowed window.")
    expected = _signature(request.method, request.url.path, timestamp, body, secret)
    if not hmac.compare_digest(expected, supplied):
        raise HTTPException(401, "Invalid High Council integration signature.")


def _connect():
    url = os.environ.get("NEXORA_DATABASE_URL", "").strip()
    if not url:
        raise HTTPException(503, "Foundry control-plane database is not configured.")
    try:
        return get_connection(url)
    except Exception as exc:
        raise HTTPException(503, "Foundry control-plane database is unavailable.") from exc


def _ensure_schema(conn) -> None:
    with conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS nexora_council_assignments (
                assignment_ref TEXT PRIMARY KEY,
                responsibility_ref TEXT NOT NULL,
                responsibility_version INTEGER NOT NULL CHECK (responsibility_version > 0),
                status TEXT NOT NULL DEFAULT 'queued',
                payload JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute("""
            CREATE INDEX IF NOT EXISTS idx_nexora_council_assignments_updated
            ON nexora_council_assignments(updated_at)
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS nexora_council_work_events (
                id BIGSERIAL PRIMARY KEY,
                event_id TEXT NOT NULL UNIQUE,
                assignment_ref TEXT NOT NULL REFERENCES nexora_council_assignments(assignment_ref),
                event_type TEXT NOT NULL,
                resulting_status TEXT NOT NULL,
                note TEXT NOT NULL,
                evidence_refs JSONB NOT NULL DEFAULT '[]'::jsonb,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)


@router.post("/assignments", status_code=201)
async def receive_council_assignment(request: Request):
    raw = await request.body()
    await _require_service_signature(request, raw)
    try:
        payload = CouncilAssignment.model_validate_json(raw)
    except Exception as exc:
        raise HTTPException(422, "Invalid Council assignment payload.") from exc
    data = payload.model_dump(mode="json")
    data["execution_domain"] = _execution_domain(payload)
    conn = _connect()
    try:
        _ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT payload, status FROM nexora_council_assignments WHERE assignment_ref = %s",
                (payload.assignment_ref,),
            )
            existing = cur.fetchone()
            if existing:
                stored = existing[0]
                if isinstance(stored, str):
                    stored = json.loads(stored)
                if stored != data:
                    raise HTTPException(409, "Assignment reference already exists with different content.")
                conn.commit()
                return {"assignment_ref": payload.assignment_ref, "status": existing[1], "execution_domain": stored.get("execution_domain", "cross_functional_foundry_work"), "duplicate": True}
            cur.execute(
                """INSERT INTO nexora_council_assignments
                   (assignment_ref, responsibility_ref, responsibility_version, status, payload)
                   VALUES (%s, %s, %s, 'queued', %s::jsonb)""",
                (payload.assignment_ref, payload.responsibility_ref, payload.responsibility_version, json.dumps(data)),
            )
        conn.commit()
        return {"assignment_ref": payload.assignment_ref, "status": "queued", "execution_domain": data["execution_domain"], "duplicate": False}
    except HTTPException:
        conn.rollback()
        raise
    except Exception as exc:
        conn.rollback()
        raise HTTPException(503, "Could not persist the Council assignment.") from exc
    finally:
        release_connection(conn)


@router.get("/assignments")
async def list_council_assignments(request: Request, updated_after: datetime | None = None, limit: int = 100):
    await _require_service_signature(request, b"")
    limit = max(1, min(250, limit))
    conn = _connect()
    try:
        _ensure_schema(conn)
        with conn.cursor() as cur:
            if updated_after:
                cur.execute(
                    """SELECT assignment_ref, responsibility_ref, responsibility_version, status,
                              payload, created_at, updated_at
                       FROM nexora_council_assignments WHERE updated_at > %s
                       ORDER BY updated_at ASC LIMIT %s""",
                    (updated_after, limit),
                )
            else:
                cur.execute(
                    """SELECT assignment_ref, responsibility_ref, responsibility_version, status,
                              payload, created_at, updated_at
                       FROM nexora_council_assignments ORDER BY updated_at ASC LIMIT %s""",
                    (limit,),
                )
            rows = cur.fetchall()
        conn.commit()
        return {"assignments": [{
            "assignment_ref": row[0], "responsibility_ref": row[1],
            "responsibility_version": row[2], "status": row[3],
            "payload": row[4], "created_at": row[5].isoformat(),
            "updated_at": row[6].isoformat(),
        } for row in rows]}
    except Exception as exc:
        conn.rollback()
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(503, "Could not read the Council assignment register.") from exc
    finally:
        release_connection(conn)


@router.post("/assignments/{assignment_ref}/events", status_code=201)
async def record_foundry_work_event(assignment_ref: str, request: Request):
    raw = await request.body()
    await _require_service_signature(request, raw)
    try:
        event = FoundryWorkEvent.model_validate_json(raw)
    except Exception as exc:
        raise HTTPException(422, "Invalid Foundry work event.") from exc
    conn = _connect()
    try:
        _ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM nexora_council_assignments WHERE assignment_ref = %s FOR UPDATE", (assignment_ref,))
            assignment = cur.fetchone()
            if not assignment:
                raise HTTPException(404, "Council assignment not found.")
            resulting_status = _ALLOWED_EVENTS[event.event_type]
            cur.execute(
                "SELECT assignment_ref FROM nexora_council_work_events WHERE event_id = %s",
                (event.event_id,),
            )
            prior = cur.fetchone()
            if prior and prior[0] != assignment_ref:
                raise HTTPException(409, "Event ID was already used for a different assignment.")
            cur.execute(
                """INSERT INTO nexora_council_work_events
                   (event_id, assignment_ref, event_type, resulting_status, note, evidence_refs)
                   VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                   ON CONFLICT (event_id) DO NOTHING RETURNING id""",
                (event.event_id, assignment_ref, event.event_type, resulting_status, event.note, json.dumps(event.evidence_refs)),
            )
            inserted = cur.fetchone()
            if inserted:
                cur.execute(
                    "UPDATE nexora_council_assignments SET status = %s, updated_at = NOW() WHERE assignment_ref = %s",
                    (resulting_status, assignment_ref),
                )
        conn.commit()
        return {"assignment_ref": assignment_ref, "event_id": event.event_id,
                "event_sequence": inserted[0] if inserted else None,
                "status": resulting_status if inserted else assignment[0],
                "duplicate": inserted is None,
                "acceptance_decision": "reserved_to_high_council"}
    except HTTPException:
        conn.rollback()
        raise
    except Exception as exc:
        conn.rollback()
        raise HTTPException(503, "Could not persist the Foundry work event.") from exc
    finally:
        release_connection(conn)



@router.get("/events")
async def list_foundry_events(request: Request, after_id: int = 0, limit: int = 100):
    """Return append-only execution events for Council reconciliation."""
    await _require_service_signature(request, b"")
    limit = max(1, min(250, limit))
    conn = _connect()
    try:
        _ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(
                """SELECT id, event_id, assignment_ref, event_type, resulting_status,
                          note, evidence_refs, created_at
                   FROM nexora_council_work_events WHERE id > %s ORDER BY id ASC LIMIT %s""",
                (max(0, after_id), limit),
            )
            rows = cur.fetchall()
        conn.commit()
        return {"events": [{
            "id": row[0], "event_id": row[1], "assignment_ref": row[2],
            "event_type": row[3], "status": row[4], "note": row[5],
            "evidence_refs": row[6], "created_at": row[7].isoformat(),
        } for row in rows]}
    except Exception as exc:
        conn.rollback()
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(503, "Could not read the Foundry event journal.") from exc
    finally:
        release_connection(conn)
