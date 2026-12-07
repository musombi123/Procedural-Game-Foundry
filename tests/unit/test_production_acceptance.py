import hashlib
import json

from core.production_acceptance.gates import evaluate_release


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _valid_project(root):
    game = root / "game"
    game.mkdir(parents=True)
    (game / "project.godot").write_text("[application]\nconfig/name=\"Acceptance fixture\"\n", encoding="utf-8")
    (game / "main.tscn").write_text('[gd_scene format=3]\n[node name="Root" type="Node3D"]\n', encoding="utf-8")
    _write(root / "validation/production-validation.json", {
        "godot_import": "passed", "godot_project": "passed", "gameplay_tests": "passed",
        "checks": [{"id": "resource-integrity", "status": "passed"}],
    })
    _write(root / "playtest/playtest-report.json", {
        "status": "passed", "creator_approved": True,
        "scenarios": [{"id": "core-loop", "status": "passed"}],
    })


def test_compile_is_not_enough_for_export_approval(tmp_path):
    _valid_project(tmp_path)
    report = evaluate_release(tmp_path)
    assert report["state"] == "Playtest Passed"
    assert report["ready"] is False


def test_creator_approval_and_verified_artifact_are_required(tmp_path):
    _valid_project(tmp_path)
    artifact = tmp_path / "export/desktop/game.zip"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"real-build-artifact")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    _write(tmp_path / "export/desktop/release-manifest.json", {
        "artifacts": [{"path": "export/desktop/game.zip", "sha256": digest}]
    })
    report = evaluate_release(tmp_path, "desktop")
    assert report["state"] == "Approved for Export"
    assert report["ready"] is True
    assert report["artifacts"][0]["sha256"] == digest


def test_missing_creator_approval_blocks_export(tmp_path):
    _valid_project(tmp_path)
    _write(tmp_path / "playtest/playtest-report.json", {
        "status": "passed", "creator_approved": False,
        "scenarios": [{"id": "core-loop", "status": "passed"}],
    })
    report = evaluate_release(tmp_path)
    assert report["state"] == "Ready for Playtest"
    assert report["ready"] is False
    assert any(d["code"] == "PLAYTEST_NOT_ACCEPTED" for d in report["diagnostics"])


def test_artifact_path_traversal_and_checksum_tampering_are_rejected(tmp_path):
    _valid_project(tmp_path)
    outside = tmp_path.parent / "outside.zip"
    outside.write_bytes(b"outside")
    _write(tmp_path / "export/desktop/release-manifest.json", {
        "artifacts": [{"path": "../outside.zip", "sha256": hashlib.sha256(b"outside").hexdigest()}]
    })
    report = evaluate_release(tmp_path, "desktop")
    assert report["ready"] is False
    assert any(d["code"] == "EXPORT_ARTIFACT_MISSING_OR_UNSAFE" for d in report["diagnostics"])


def test_missing_evidence_fails_closed(tmp_path):
    (tmp_path / "game").mkdir(parents=True)
    report = evaluate_release(tmp_path)
    assert report["ready"] is False
    codes = {d["code"] for d in report["diagnostics"]}
    assert "VALIDATION_MISSING" in codes
    assert "PLAYTEST_MISSING" in codes
