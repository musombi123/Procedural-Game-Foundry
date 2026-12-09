import hashlib
import hmac
import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from core.nexora_workspace.council_gateway import (
    _require_service_signature,
    _execution_domain,
    _signature,
    CouncilAssignment,
    FoundryWorkEvent,
    router,
)


def test_signature_is_bound_to_method_path_timestamp_and_body(monkeypatch):
    secret = b"x" * 40
    monkeypatch.setenv("NEXORA_COUNCIL_INTEGRATION_SECRET", secret.decode())
    timestamp = str(int(time.time()))
    body = b'{"ok":true}'
    signature = _signature("POST", "/api/v1/council/assignments", timestamp, body, secret)
    assert signature.startswith("sha256=")
    assert signature != _signature("POST", "/api/v1/council/other", timestamp, body, secret)
    assert signature != _signature("POST", "/api/v1/council/assignments", timestamp, b"{}", secret)


def test_assignment_rejects_extra_fields():
    with pytest.raises(Exception):
        CouncilAssignment.model_validate({
            "assignment_ref": "NXC-001", "responsibility_ref": "RESP-001",
            "responsibility_version": 1, "title": "Build combat prototype",
            "purpose": "Deliver the gameplay slice", "deliverable": "Playable combat loop",
            "acceptance_criteria": "Creator playtest completed", "scope_description": "Gameplay",
            "organisational_level": 2, "responsibility_class": "permanent_seat",
            "accountable_owner_ref": "12", "assignee_ref": "13", "reviewer_ref": "14",
            "authority_basis_reference": "AUTH-1", "unapproved_permission": True,
        })


def test_event_types_never_allow_council_acceptance():
    for event_type in ("work_started", "work_blocked", "work_resumed", "work_submitted", "work_reopened"):
        payload = {"event_type": event_type, "note": "Evidence recorded"}
        if event_type == "work_submitted":
            payload["evidence_refs"] = ["https://github.com/musombi123/Procedural-Game-Foundry/pull/78"]
        assert FoundryWorkEvent(**payload)
    with pytest.raises(Exception):
        FoundryWorkEvent(event_type="work_accepted", note="Accepted")


def test_event_requires_a_long_shared_secret(monkeypatch):
    monkeypatch.setenv("NEXORA_COUNCIL_INTEGRATION_SECRET", "short")
    from fastapi import Request
    async def run():
        scope = {"type": "http", "method": "GET", "path": "/api/v1/council/assignments",
                 "headers": [], "query_string": b"", "server": ("test", 80),
                 "scheme": "http", "http_version": "1.1"}
        request = Request(scope)
        with pytest.raises(HTTPException) as error:
            await _require_service_signature(request, b"")
        assert error.value.status_code == 503
    import asyncio
    asyncio.run(run())

def test_submitted_work_requires_evidence_reference():
    with pytest.raises(Exception):
        FoundryWorkEvent(event_type="work_submitted", note="Ready for review")
    assert FoundryWorkEvent(
        event_type="work_submitted",
        note="Ready for review",
        evidence_refs=["https://github.com/musombi123/Procedural-Game-Foundry/pull/78"],
    )

def test_gateway_uses_service_auth_instead_of_nexora_end_user_auth(monkeypatch):
    import services.api.main as api

    monkeypatch.setattr(api, "AUTH_REQUIRED", True)
    monkeypatch.setenv("NEXORA_COUNCIL_INTEGRATION_SECRET", "too-short")
    response = TestClient(api.app).get("/api/v1/council/assignments")
    # 503 proves the request reached the HMAC route guard. A 401 would mean
    # the global NEXORA account middleware incorrectly blocked service auth.
    assert response.status_code == 503

@pytest.mark.parametrize("seat,domain", [
    ("engine","runtime_engine_and_performance"),
    ("gameplay","gameplay_systems_and_playtesting"),
    ("art-world","art_assets_and_world_quality"),
    ("ai-npc","npc_behaviour_and_dialogue"),
    ("platform","creator_platform_and_release_pipeline"),
    ("research","technical_research_and_validation"),
])
def test_permanent_seats_map_to_productive_foundry_domains(seat, domain):
    payload = CouncilAssignment(
        assignment_ref="NXC-001", responsibility_ref="RESP-001", responsibility_version=1,
        title="Deliver a scoped work package", purpose="Test the responsibility mapping.",
        deliverable="A reviewed engineering artifact", acceptance_criteria="Evidence is independently reviewed.",
        scope_description="A bounded Foundry workstream", organisational_level=2,
        responsibility_class="permanent_seat", parent_seat_slug=seat,
        accountable_owner_ref="1", assignee_ref="2", reviewer_ref="3",
        authority_basis_reference="CHAIR-RESOLUTION",
    )
    assert _execution_domain(payload) == domain
