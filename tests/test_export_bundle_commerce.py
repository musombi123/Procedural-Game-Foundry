from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from core.nexora_workspace import commerce
from core.nexora_workspace.creator_workflow import CreatorWorkflowDocument, _assert_entitled, _validate_plan
from core.nexora_workspace.desktop_factory import validate_monetization_manifest, get_android_release_signing_environment


@pytest.fixture
def local_commerce(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("NEXORA_DATABASE_URL", raising=False)
    monkeypatch.setattr(commerce, "_local_agent_mode", lambda: False)
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("NEXORA_ENV", raising=False)
    monkeypatch.setenv("NEXORA_COMMERCE_DIR", str(tmp_path / "commerce"))
    monkeypatch.setenv("NEXORA_POCHI_MERCHANT_NUMBER", "0712345678")
    monkeypatch.setenv("NEXORA_EXPORT_BUNDLE_PRICES_KES", '{"starter":499,"creator":799,"studio":1499}')
    monkeypatch.setenv("NEXORA_ADVANCED_SERVICE_PRICES_KES", '{"advanced_services":399}')
    monkeypatch.setenv("NEXORA_PAYMENT_VERIFICATION_SECRET", "test-merchant-secret")
    return tmp_path / "commerce"


def test_export_bundle_catalog_has_credits_and_optional_service_prices(local_commerce):
    catalog = commerce._catalog()
    assert [item["export_credits"] for item in catalog["export_bundles"]] == [3, 5, 10]
    assert [item["price_kes"] for item in catalog["export_bundles"]] == [499, 799, 1499]
    assert catalog["advanced_services"][0]["price_kes"] == 399
    assert catalog["policy"]["projects_expire_with_subscription"] is False
    assert catalog["policy"]["credit_consumed_when"] == "platform export completes successfully"


def test_pochi_purchase_is_not_unlocked_by_customer_receipt_alone(local_commerce):
    checkout = commerce._payment_create("creator-1", commerce.CommerceCheckout(
        product_type="export_bundle", product_id="starter", payer_phone="0712345678"
    ))
    claimed = commerce._payment_claim("creator-1", checkout["payment_id"], commerce.PaymentClaim(
        mpesa_receipt="QWE123456", paid_amount_kes=499, payer_phone="0712345678"
    ))
    assert claimed["status"] == "claimed"
    assert commerce._account("creator-1")["export_credits"] == 0

    verified = commerce._payment_verify(checkout["payment_id"], commerce.MerchantVerification(
        mpesa_receipt="QWE123456", paid_amount_kes=499
    ))
    assert verified["verified"] is True
    assert commerce._account("creator-1")["export_credits"] == 3


def test_export_credit_is_reserved_consumed_once_and_idempotently(local_commerce):
    checkout = commerce._payment_create("creator-1", commerce.CommerceCheckout(
        product_type="export_bundle", product_id="starter", payer_phone="0712345678"
    ))
    commerce._payment_claim("creator-1", checkout["payment_id"], commerce.PaymentClaim(
        mpesa_receipt="QWE123456", paid_amount_kes=499, payer_phone="0712345678"
    ))
    commerce._payment_verify(checkout["payment_id"], commerce.MerchantVerification(
        mpesa_receipt="QWE123456", paid_amount_kes=499
    ))

    reservation = commerce.reserve_export_credit("creator-1", "game-1", "android", "job-1")
    assert reservation["credits_remaining"] == 2
    assert commerce.reserve_export_credit("creator-1", "game-1", "android", "job-1")["idempotent"] is True
    settled = commerce.settle_export_credit("creator-1", reservation["reservation_id"], "consume")
    assert settled["status"] == "consumed"
    assert commerce._account("creator-1")["export_credits"] == 2
    assert commerce.settle_export_credit("creator-1", reservation["reservation_id"], "consume")["idempotent"] is True


def test_failed_export_refunds_reserved_credit_and_unpaid_creator_is_blocked(local_commerce):
    with pytest.raises(HTTPException) as blocked:
        commerce.reserve_export_credit("creator-1", "game-1", "web", "job-blocked")
    assert blocked.value.status_code == 402

    checkout = commerce._payment_create("creator-1", commerce.CommerceCheckout(
        product_type="export_bundle", product_id="starter", payer_phone="0712345678"
    ))
    commerce._payment_claim("creator-1", checkout["payment_id"], commerce.PaymentClaim(
        mpesa_receipt="QWE123456", paid_amount_kes=499, payer_phone="0712345678"
    ))
    commerce._payment_verify(checkout["payment_id"], commerce.MerchantVerification(
        mpesa_receipt="QWE123456", paid_amount_kes=499
    ))
    reservation = commerce.reserve_export_credit("creator-1", "game-1", "web", "job-2")
    refunded = commerce.settle_export_credit("creator-1", reservation["reservation_id"], "refund")
    assert refunded["status"] == "refunded"
    assert refunded["credits_remaining"] == 3


def test_advanced_service_starts_only_after_merchant_verification(local_commerce):
    checkout = commerce._payment_create("creator-1", commerce.CommerceCheckout(
        product_type="advanced_service", product_id="advanced_services", payer_phone="0712345678"
    ))
    commerce._payment_claim("creator-1", checkout["payment_id"], commerce.PaymentClaim(
        mpesa_receipt="ASD123456", paid_amount_kes=399, payer_phone="0712345678"
    ))
    assert commerce.has_advanced_subscription("creator-1") is False
    commerce._payment_verify(checkout["payment_id"], commerce.MerchantVerification(
        mpesa_receipt="ASD123456", paid_amount_kes=399
    ))
    assert commerce.has_advanced_subscription("creator-1") is True


def test_creator_flow_workload_presets_no_longer_require_a_subscription():
    assert _assert_entitled(None, "creator-1", "basic") == {
        "status": "included", "plan": "basic", "billing_model": "export_bundle"
    }


def test_player_subscription_manifest_validates_owned_products():
    manifest = validate_monetization_manifest({
        "addons": {"in_app_purchases": True},
        "player_subscriptions": [
            {"product_id": "com.studio.game.premium", "display_name": "Premium Player",
             "billing_period": "monthly", "price_label": "KES 199 / month"}
        ],
    })
    assert manifest["player_subscriptions"][0]["product_id"] == "com.studio.game.premium"
    assert manifest["integrations"]["player_subscriptions"] == "store_billing_sdk_required"


def test_player_subscription_products_require_in_app_purchase_addon():
    with pytest.raises(ValueError, match="Enable in-app purchases"):
        validate_monetization_manifest({
            "player_subscriptions": [
                {"product_id": "com.studio.game.premium", "display_name": "Premium Player"}
            ]
        })



@pytest.mark.parametrize(
    ("plan", "platform", "target_class"),
    [
        ("basic", "windows", "pc"),
        ("basic", "web", "mobile"),
        ("standard", "linux", "pc"),
        ("pro", "android", "mobile"),
        ("studio", "web", "pc"),
    ],
)
def test_capacity_presets_do_not_restrict_export_platform(plan, platform, target_class):
    document = CreatorWorkflowDocument(
        plan=plan,
        platform=platform,
        target_class=target_class,
        title="Cross-platform game",
        episodes=[{"id": "episode-1", "title": "Opening"}],
    )
    result = _validate_plan(document)
    assert result["plan"] == plan
    assert document.platform == platform


def test_platform_game_class_is_validated_independently_of_capacity():
    document = CreatorWorkflowDocument(
        plan="basic",
        platform="windows",
        target_class="mobile",
        title="Desktop game",
        episodes=[{"id": "episode-1", "title": "Opening"}],
    )
    with pytest.raises(HTTPException, match="Desktop games must use the PC"):
        _validate_plan(document)


def test_android_signing_helper_rejects_paths_outside_private_credential_directory(tmp_path, monkeypatch):
    import sys

    project_id = "game-project-1"
    owner_id = "creator-1"
    agent_root = tmp_path / "agent-data"
    project = tmp_path / "project"
    metadata_dir = project / ".nexora"
    metadata_dir.mkdir(parents=True)
    arbitrary_file = tmp_path / "private-key.jks"
    arbitrary_file.write_bytes(b"not-a-real-keystore")
    (metadata_dir / "publishing.json").write_text(
        __import__("json").dumps({
            "android_signing": {
                "configured": True,
                "keystore_path": str(arbitrary_file),
                "key_alias": "release",
            }
        }),
        encoding="utf-8",
    )
    fake_keyring = SimpleNamespace(
        get_keyring=lambda: SimpleNamespace(priority=1),
        get_password=lambda *args: "not-used",
    )
    monkeypatch.setitem(sys.modules, "keyring", fake_keyring)
    monkeypatch.setenv("NEXORA_LOCAL_AGENT_DATA", str(agent_root))

    assert get_android_release_signing_environment(project, owner_id, project_id) is None
    assert arbitrary_file.exists()


def test_android_signing_helper_uses_project_bound_os_vault_entry(tmp_path, monkeypatch):
    import hashlib
    import json
    import sys

    project_id = "game-project-2"
    owner_id = "creator-2"
    agent_root = tmp_path / "agent-data"
    owner_key = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()[:24]
    project_key = hashlib.sha256(project_id.encode("utf-8")).hexdigest()[:24]
    credential_root = agent_root / "credentials" / owner_key
    credential_root.mkdir(parents=True)
    keystore = credential_root / (project_key + ".jks")
    keystore_bytes = b"keystore-placeholder"
    keystore.write_bytes(keystore_bytes)
    project = tmp_path / "project"
    metadata_dir = project / ".nexora"
    metadata_dir.mkdir(parents=True)
    (metadata_dir / "publishing.json").write_text(json.dumps({
        "android_signing": {
            "configured": True,
            "keystore_path": str(keystore),
            "key_alias": "release",
            "sha256": hashlib.sha256(keystore_bytes).hexdigest(),
        }
    }), encoding="utf-8")
    requested = {}
    fake_keyring = SimpleNamespace(
        get_keyring=lambda: SimpleNamespace(priority=1),
        get_password=lambda service, username: requested.update({"service": service, "username": username}) or "vault-password",
    )
    monkeypatch.setitem(sys.modules, "keyring", fake_keyring)
    monkeypatch.setenv("NEXORA_LOCAL_AGENT_DATA", str(agent_root))

    environment = get_android_release_signing_environment(project, owner_id, project_id)
    assert environment is not None
    assert environment["GODOT_ANDROID_KEYSTORE_RELEASE_PATH"] == str(keystore.resolve())
    assert environment["GODOT_ANDROID_KEYSTORE_RELEASE_USER"] == "release"
    assert environment["GODOT_ANDROID_KEYSTORE_RELEASE_PASSWORD"] == "vault-password"
    assert requested["username"] == owner_id + ":" + project_id + ":android"
