import json

from services.api import main


def test_hosted_readiness_fails_closed_without_nexora_database(monkeypatch):
    monkeypatch.setattr(main, "LOCAL_AGENT_MODE", False)
    monkeypatch.delenv("NEXORA_DATABASE_URL", raising=False)

    response = main.readiness()

    assert response.status_code == 503
    assert json.loads(response.body)["status"] == "not_ready"


def test_local_agent_readiness_does_not_require_cloud_database(monkeypatch):
    monkeypatch.setattr(main, "LOCAL_AGENT_MODE", True)

    response = main.readiness()

    assert response["status"] == "ready"
    assert response["execution_location"] == "creator_device"
