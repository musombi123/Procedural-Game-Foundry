import hashlib
import json
from pathlib import Path
import subprocess
import sys


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _accepted_project(root: Path) -> None:
    game = root / "game"
    game.mkdir(parents=True)
    (game / "project.godot").write_text("[application]\n", encoding="utf-8")
    (game / "main.tscn").write_text('[gd_scene format=3]\n[node name="Root" type="Node3D"]\n', encoding="utf-8")
    _write(root / "validation/production-validation.json", {
        "godot_import": "passed",
        "godot_project": "passed",
        "gameplay_tests": "passed",
        "checks": [{"id": "resource-integrity", "status": "passed"}],
    })
    _write(root / "playtest/playtest-report.json", {
        "status": "passed",
        "creator_approved": True,
        "scenarios": [{"id": "core-loop", "status": "passed"}],
    })
    artifact = root / "export/desktop/game.zip"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"verified-release-candidate")
    _write(root / "export/desktop/release-manifest.json", {
        "artifacts": [{
            "path": "export/desktop/game.zip",
            "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
        }],
    })


def _run_gate(project: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "core.production_acceptance", str(project), *extra],
        cwd=REPOSITORY_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )


def test_cli_fails_closed_when_release_evidence_is_missing(tmp_path):
    result = _run_gate(tmp_path)

    assert result.returncode == 2
    report = json.loads(result.stdout)
    assert report["ready"] is False
    assert any(item["code"] == "VALIDATION_MISSING" for item in report["diagnostics"])


def test_cli_returns_success_only_for_fully_approved_export(tmp_path):
    _accepted_project(tmp_path)

    result = _run_gate(tmp_path, "--platform", "desktop")

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["ready"] is True
    assert report["state"] == "Approved for Export"
    assert report["artifacts"][0]["path"] == "export/desktop/game.zip"
