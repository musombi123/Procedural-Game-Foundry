from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.nexora_workspace.commerce import register_commerce_routes


@pytest.fixture
def commerce_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("NEXORA_DATABASE_URL", raising=False)
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("NEXORA_ENV", raising=False)
    monkeypatch.setenv("NEXORA_COMMERCE_DIR", str(tmp_path / "commerce"))
    monkeypatch.setenv("NEXORA_POCHI_MERCHANT_NUMBER", "0742466828")
    monkeypatch.setenv("NEXORA_EXPORT_BUNDLE_PRICES_KES", '{"starter":499,"creator":799,"studio":1499}')
    monkeypatch.setenv("NEXORA_ADVANCED_SERVICE_PRICES_KES", '{"advanced_monetization":299,"analytics_plus":199,"publishing_assistance":249}')
    monkeypatch.setenv("NEXORA_PAYMENT_VERIFICATION_SECRET", "test-only-secret")
    manager = SimpleNamespace(root=tmp_path / "projects")
    manager.root.mkdir(parents=True)

    app = FastAPI()

    @app.middleware("http")
    async def attach_test_identity(request, call_next):
        request.state.nexora_user_id = "creator-1"
        response = await call_next(request)
        return response

    register_commerce_routes(app, manager)
    return TestClient(app)


def _buy_and_verify(client: TestClient, product_type: str, product_id: str, receipt: str, amount: int):
    checkout = client.post("/api/v1/commerce/checkout", json={
        "product_type": product_type,
        "product_id": product_id,
        "payer_phone": "0712345678",
    })
    assert checkout.status_code == 201, checkout.text
    payment = checkout.json()
    assert payment["amount_kes"] == amount
    claim = client.post(f"/api/v1/commerce/payments/{payment['payment_id']}/claim", json={
        "mpesa_receipt": receipt,
        "paid_amount_kes": amount,
        "payer_phone": "0712345678",
    })
    assert claim.status_code == 200, claim.text
    verify = client.post(
        f"/api/v1/commerce/payments/{payment['payment_id']}/verify",
        headers={"X-Nexora-Payment-Secret": "test-only-secret"},
        json={"mpesa_receipt": receipt, "paid_amount_kes": amount},
    )
    assert verify.status_code == 200, verify.text
    return payment


def test_verified_export_bundle_grants_exact_credit_count(commerce_client: TestClient):
    _buy_and_verify(commerce_client, "export_bundle", "starter", "QWE123456", 499)

    response = commerce_client.get("/api/v1/commerce/entitlements")
    assert response.status_code == 200
    assert response.json()["export_credits"] == {"available": 3, "purchased": 3, "consumed": 0}
    assert response.json()["projects_remain_owned"] is True


def test_export_reservation_consumes_only_after_success_and_refunds_on_failure(commerce_client: TestClient):
    _buy_and_verify(commerce_client, "export_bundle", "starter", "QWE123456", 499)

    first = commerce_client.post("/api/v1/commerce/exports/reserve", json={
        "project_id": "game-a", "target": "android", "idempotency_key": "build-job-0001",
    })
    assert first.status_code == 200
    reservation_id = first.json()["reservation_id"]
    assert first.json()["available_credits"] == 2

    complete = commerce_client.post(f"/api/v1/commerce/exports/{reservation_id}/complete")
    assert complete.status_code == 200
    assert complete.json()["state"] == "consumed"

    second = commerce_client.post("/api/v1/commerce/exports/reserve", json={
        "project_id": "game-b", "target": "web", "idempotency_key": "build-job-0002",
    })
    assert second.status_code == 200
    second_id = second.json()["reservation_id"]
    release = commerce_client.post(f"/api/v1/commerce/exports/{second_id}/release")
    assert release.status_code == 200
    assert release.json()["state"] == "released"

    balance = commerce_client.get("/api/v1/commerce/entitlements").json()["export_credits"]
    assert balance == {"available": 2, "purchased": 3, "consumed": 1}


def test_export_reservation_is_idempotent_and_does_not_double_charge(commerce_client: TestClient):
    _buy_and_verify(commerce_client, "export_bundle", "starter", "QWE123456", 499)
    payload = {"project_id": "game-a", "target": "web", "idempotency_key": "same-build-job-001"}
    first = commerce_client.post("/api/v1/commerce/exports/reserve", json=payload)
    second = commerce_client.post("/api/v1/commerce/exports/reserve", json=payload)
    assert first.status_code == second.status_code == 200
    assert first.json()["reservation_id"] == second.json()["reservation_id"]
    assert commerce_client.get("/api/v1/commerce/entitlements").json()["export_credits"]["available"] == 2


def test_export_fails_closed_when_no_credits_are_available(commerce_client: TestClient):
    response = commerce_client.post("/api/v1/commerce/exports/reserve", json={
        "project_id": "game-a", "target": "android", "idempotency_key": "build-job-no-credit",
    })
    assert response.status_code == 402
    assert response.json()["detail"]["code"] == "EXPORT_CREDITS_REQUIRED"


def test_customer_receipt_claim_does_not_activate_bundle_until_merchant_verifies(commerce_client: TestClient):
    checkout = commerce_client.post("/api/v1/commerce/checkout", json={
        "product_type": "export_bundle", "product_id": "starter", "payer_phone": "0712345678",
    }).json()
    claim = commerce_client.post(f"/api/v1/commerce/payments/{checkout['payment_id']}/claim", json={
        "mpesa_receipt": "QWE123456", "paid_amount_kes": 499, "payer_phone": "0712345678",
    })
    assert claim.status_code == 200
    assert commerce_client.get("/api/v1/commerce/entitlements").json()["export_credits"]["available"] == 0

    invalid = commerce_client.post(
        f"/api/v1/commerce/payments/{checkout['payment_id']}/verify",
        headers={"X-Nexora-Payment-Secret": "test-only-secret"},
        json={"mpesa_receipt": "WRONG12345", "paid_amount_kes": 499},
    )
    assert invalid.status_code == 409
    assert commerce_client.get("/api/v1/commerce/entitlements").json()["export_credits"]["available"] == 0


def test_receipt_code_cannot_be_reused_for_another_payment(commerce_client: TestClient):
    first = commerce_client.post("/api/v1/commerce/checkout", json={
        "product_type": "export_bundle", "product_id": "starter", "payer_phone": "0712345678",
    }).json()
    second = commerce_client.post("/api/v1/commerce/checkout", json={
        "product_type": "export_bundle", "product_id": "creator", "payer_phone": "0712345678",
    }).json()
    claim_first = commerce_client.post(f"/api/v1/commerce/payments/{first['payment_id']}/claim", json={
        "mpesa_receipt": "QWE123456", "paid_amount_kes": 499, "payer_phone": "0712345678",
    })
    assert claim_first.status_code == 200
    claim_second = commerce_client.post(f"/api/v1/commerce/payments/{second['payment_id']}/claim", json={
        "mpesa_receipt": "QWE123456", "paid_amount_kes": 799, "payer_phone": "0712345678",
    })
    assert claim_second.status_code == 409


def test_verified_optional_service_is_separate_from_export_credit_balance(commerce_client: TestClient):
    _buy_and_verify(commerce_client, "service_subscription", "advanced_monetization", "ASD123456", 299)

    data = commerce_client.get("/api/v1/commerce/entitlements").json()
    assert data["export_credits"] == {"available": 0, "purchased": 0, "consumed": 0}
    assert data["projects_remain_owned"] is True
    assert any(item["id"] == "advanced_monetization" for item in data["active_services"])


def test_creator_flow_basic_is_permanent_without_a_subscription(monkeypatch: pytest.MonkeyPatch):
    from core.nexora_workspace import creator_workflow

    monkeypatch.setattr(creator_workflow, "_get_entitlement", lambda manager, user_id: None)
    monkeypatch.delenv("NEXORA_LOCAL_AGENT", raising=False)
    entitlement = creator_workflow._assert_entitled(object(), "creator-1", "basic")
    assert entitlement["plan"] == "basic"
    assert entitlement["source"] == "included_free_tier"
    assert entitlement["expires_at"] is None
    assert entitlement["projects_remain_owned"] is True


def test_advanced_creator_flow_tier_uses_its_optional_service_subscription(monkeypatch: pytest.MonkeyPatch):
    from core.nexora_workspace import creator_workflow
    from services.worker import commerce_client

    monkeypatch.setattr(creator_workflow, "_get_entitlement", lambda manager, user_id: None)
    monkeypatch.setenv("NEXORA_LOCAL_AGENT", "true")
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setattr(
        commerce_client,
        "has_service_access",
        lambda user_id, service_id: user_id == "creator-1" and service_id == "creator_flow_pro",
    )

    entitlement = creator_workflow._assert_entitled(object(), "creator-1", "pro")
    assert entitlement["plan"] == "pro"
    assert entitlement["source"] == "optional_service_subscription"
    assert entitlement["service_id"] == "creator_flow_pro"


def test_advanced_creator_flow_tier_remains_locked_without_optional_subscription(monkeypatch: pytest.MonkeyPatch):
    from core.nexora_workspace import creator_workflow
    from services.worker import commerce_client
    from fastapi import HTTPException

    monkeypatch.setattr(creator_workflow, "_get_entitlement", lambda manager, user_id: None)
    monkeypatch.setenv("NEXORA_LOCAL_AGENT", "true")
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setattr(commerce_client, "has_service_access", lambda user_id, service_id: False)

    with pytest.raises(HTTPException) as caught:
        creator_workflow._assert_entitled(object(), "creator-1", "studio")
    assert caught.value.status_code == 402


def test_payer_phone_accepts_optional_country_prefix(commerce_client: TestClient):
    response = commerce_client.post("/api/v1/commerce/checkout", json={
        "product_type": "export_bundle",
        "product_id": "starter",
        "payer_phone": "+254712345678",
    })
    assert response.status_code == 201
