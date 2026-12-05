import pytest
from fastapi import HTTPException

from core.orchestration.jobs import Job, JobRegistry


def test_local_job_registry_rejects_workload_overcommit(monkeypatch):
    monkeypatch.setenv("NEXORA_MAX_ACTIVE_LOCAL_JOBS", "1")
    registry = JobRegistry()
    registry.add(Job.create("project-one", kind="scene.generate"))

    with pytest.raises(HTTPException) as raised:
        registry.add(Job.create("project-two", kind="build.export"))

    assert raised.value.status_code == 429
    assert raised.value.detail["code"] == "LOCAL_JOB_CAPACITY_REACHED"


def test_local_job_registry_accepts_new_work_after_job_finishes(monkeypatch):
    monkeypatch.setenv("NEXORA_MAX_ACTIVE_LOCAL_JOBS", "1")
    registry = JobRegistry()
    first = registry.add(Job.create("project-one", kind="scene.generate"))
    registry.update(first.id, state=__import__("core.orchestration.jobs", fromlist=["JobState"]).JobState.COMPLETED)

    second = registry.add(Job.create("project-two", kind="build.export"))
    assert second.state.value == "QUEUED"
