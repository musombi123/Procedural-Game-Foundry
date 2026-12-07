"""Evidence-based production acceptance.

This module deliberately does not execute customer scripts. It inspects local
artifacts and machine-generated test evidence, and refuses to infer playability
from the existence of a compiled Godot project.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import hashlib
import json
from pathlib import Path
from typing import Any


class ReleaseState(StrEnum):
    DRAFT = "Draft"
    VALIDATION_FAILED = "Validation Failed"
    READY_FOR_PLAYTEST = "Ready for Playtest"
    PLAYTEST_PASSED = "Playtest Passed"
    APPROVED_FOR_EXPORT = "Approved for Export"


@dataclass(frozen=True)
class Diagnostic:
    code: str
    message: str
    severity: str = "error"

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "severity": self.severity}


def _read_json(path: Path, diagnostics: list[Diagnostic], code: str) -> dict[str, Any]:
    if not path.is_file():
        diagnostics.append(Diagnostic(code + "_MISSING", f"Required evidence file is missing: {path.name}"))
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        diagnostics.append(Diagnostic(code + "_INVALID", f"{path.name} is not valid readable JSON: {type(exc).__name__}"))
        return {}
    if not isinstance(value, dict):
        diagnostics.append(Diagnostic(code + "_SHAPE", f"{path.name} must contain a JSON object"))
        return {}
    return value


def _safe_file(root: Path, relative: str) -> Path | None:
    if not isinstance(relative, str) or not relative or "\x00" in relative:
        return None
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def evaluate_release(project_root: Path, platform: str = "desktop") -> dict[str, Any]:
    """Evaluate a local Godot project and its explicit validation/playtest evidence.

    Expected optional evidence:
      validation/production-validation.json:
        {"godot_import":"passed","godot_project":"passed",
         "gameplay_tests":"passed","checks":[{"id":"...","status":"passed"}]}
      playtest/playtest-report.json:
        {"status":"passed","creator_approved":true,
         "scenarios":[{"id":"...","status":"passed"}]}
      export/<platform>/release-manifest.json:
        {"artifacts":[{"path":"game.zip","sha256":"..."}]}

    Missing evidence is a blocking diagnostic, never an implicit pass.
    """
    root = Path(project_root).resolve()
    diagnostics: list[Diagnostic] = []
    if not root.is_dir():
        return {"state": ReleaseState.DRAFT.value, "ready": False,
                "diagnostics": [Diagnostic("PROJECT_ROOT_MISSING", "Project directory does not exist").as_dict()],
                "artifacts": []}

    # Validate the assembled game without requiring a particular legacy FPD shape.
    game = root / "game"
    if not (game / "project.godot").is_file():
        diagnostics.append(Diagnostic("GODOT_PROJECT_MISSING", "Assembled game/project.godot is missing"))
    if not (game / "project.godot").is_file() or not any(
        p.is_file() and p.suffix == ".tscn" for p in game.rglob("*.tscn")
    ):
        diagnostics.append(Diagnostic("GODOT_SCENE_MISSING", "No Godot scene resource was found in the assembled game"))

    validation = _read_json(root / "validation" / "production-validation.json", diagnostics, "VALIDATION")
    required_validation = ("godot_import", "godot_project", "gameplay_tests")
    validation_ok = bool(validation) and all(validation.get(k) == "passed" for k in required_validation)
    for key in required_validation:
        if validation and validation.get(key) != "passed":
            diagnostics.append(Diagnostic("VALIDATION_" + key.upper(), f"Required validation '{key}' has not passed"))
    checks = validation.get("checks", [])
    if not isinstance(checks, list):
        diagnostics.append(Diagnostic("VALIDATION_CHECKS_INVALID", "Validation checks must be an array"))
        validation_ok = False
    elif any(not isinstance(c, dict) or c.get("status") != "passed" for c in checks):
        diagnostics.append(Diagnostic("VALIDATION_CHECK_FAILED", "One or more detailed validation checks did not pass"))
        validation_ok = False

    state = ReleaseState.VALIDATION_FAILED if any(d.severity == "error" for d in diagnostics) else ReleaseState.READY_FOR_PLAYTEST
    if validation_ok and not any(d.code.startswith("GODOT_") for d in diagnostics):
        state = ReleaseState.READY_FOR_PLAYTEST

    playtest = _read_json(root / "playtest" / "playtest-report.json", diagnostics, "PLAYTEST")
    scenarios = playtest.get("scenarios", [])
    playtest_ok = (
        playtest.get("status") == "passed"
        and playtest.get("creator_approved") is True
        and isinstance(scenarios, list) and len(scenarios) > 0
        and all(isinstance(s, dict) and s.get("status") == "passed" for s in scenarios)
    )
    if playtest and not playtest_ok:
        diagnostics.append(Diagnostic("PLAYTEST_NOT_ACCEPTED", "Playtest requires passing scenarios and explicit creator approval"))
    if validation_ok and playtest_ok and not any(d.severity == "error" for d in diagnostics):
        state = ReleaseState.PLAYTEST_PASSED

    artifacts: list[dict[str, str]] = []
    export_manifest_path = root / "export" / platform / "release-manifest.json"
    if export_manifest_path.is_file():
        export_manifest = _read_json(export_manifest_path, diagnostics, "EXPORT_MANIFEST")
        entries = export_manifest.get("artifacts", [])
        if not isinstance(entries, list) or not entries:
            diagnostics.append(Diagnostic("EXPORT_ARTIFACTS_EMPTY", "Release manifest must list at least one artifact"))
        else:
            for entry in entries:
                if not isinstance(entry, dict):
                    diagnostics.append(Diagnostic("EXPORT_ARTIFACT_INVALID", "Artifact entry must be an object"))
                    continue
                rel = entry.get("path")
                expected = str(entry.get("sha256") or "").lower()
                artifact = _safe_file(root, rel)
                if artifact is None:
                    diagnostics.append(Diagnostic("EXPORT_ARTIFACT_MISSING_OR_UNSAFE", "Artifact path is missing or escapes the project directory"))
                    continue
                digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
                if len(expected) != 64 or digest != expected:
                    diagnostics.append(Diagnostic("EXPORT_CHECKSUM_MISMATCH", f"Artifact checksum verification failed: {Path(rel).name}"))
                    continue
                artifacts.append({"path": str(rel), "sha256": digest})

    if state == ReleaseState.PLAYTEST_PASSED and artifacts and not any(d.severity == "error" for d in diagnostics):
        state = ReleaseState.APPROVED_FOR_EXPORT

    return {
        "state": state.value,
        "ready": state == ReleaseState.APPROVED_FOR_EXPORT,
        "platform": platform,
        "diagnostics": [d.as_dict() for d in diagnostics],
        "artifacts": artifacts,
        "evidence": {
            "godot_import": validation.get("godot_import"),
            "godot_project": validation.get("godot_project"),
            "gameplay_tests": validation.get("gameplay_tests"),
            "playtest_status": playtest.get("status"),
            "creator_approved": playtest.get("creator_approved") is True,
        },
        "ownership_policy": "Exported games remain creator-owned and are not gated by recurring Nexora subscriptions.",
    }
