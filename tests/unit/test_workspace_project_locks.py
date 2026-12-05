from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

from core.nexora_workspace.api import _project_lock


def test_same_project_reuses_lock(tmp_path):
    project = tmp_path / "project-a"
    project.mkdir()
    assert _project_lock(project) is _project_lock(project)


def test_different_projects_have_independent_locks(tmp_path):
    first = tmp_path / "project-a"
    second = tmp_path / "project-b"
    first.mkdir()
    second.mkdir()
    first_lock = _project_lock(first)
    second_lock = _project_lock(second)
    assert first_lock is not second_lock

    entered = Event()
    release = Event()

    def hold_first():
        with first_lock:
            entered.set()
            release.wait(timeout=2)

    def acquire_second():
        assert entered.wait(timeout=2)
        with second_lock:
            return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(hold_first)
        independent = pool.submit(acquire_second)
        assert independent.result(timeout=2) is True
        release.set()
        holder.result(timeout=2)
