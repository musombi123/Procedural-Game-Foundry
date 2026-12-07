"""Tests for the static release gate and guarded production state machine."""

import json
import struct
from pathlib import Path

import pytest

from core.validation.production import (
    ProductionState,
    transition_production_state,
    validate_assembled_game,
)


def _write_glb(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "asset": {"version": "2.0", "generator": "Nexora production gate test"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "Root"}],
    }
    payload = json.dumps(document, separators=(",", ":")).encode("utf-8")
    payload += b" " * ((4 - len(payload) % 4) % 4)
    total = 12 + 8 + len(payload)
    path.write_bytes(
        struct.pack("<III", 0x46546C67, 2, total)
        + struct.pack("<II", len(payload), 0x4E4F534A)
        + payload
    )


def _project(root: Path) -> Path:
    files = [
        "project.godot",
        "main.tscn",
        "scripts/main.gd",
        "scripts/PlayerController.gd",
        "scripts/ActorBehaviour.gd",
        "scripts/InteractableProp.gd",
        "scripts/ActorHitbox.gd",
        "scripts/ObjectiveTrigger.gd",
        "scripts/runtime/GameplayDirector.gd",
    ]
    for relative in files:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# valid fixture script\n", encoding="utf-8")

    (root / "project.godot").write_text(
        '[application]\nrun/main_scene="res://main.tscn"\n',
        encoding="utf-8",
    )
    (root / "main.tscn").write_text(
        '[gd_scene format=3]\n[ext_resource path="res://scripts/main.gd" type="Script" id="1"]\n',
        encoding="utf-8",
    )
    (root / "scripts/main.gd").write_text(
        'extends Node3D\nconst Director = preload("res://scripts/runtime/GameplayDirector.gd")\n',
        encoding="utf-8",
    )

    for name in ("player-avatar.glb", "environment.glb", "actors-props.glb"):
        _write_glb(root / "assets" / name)

    audio_dir = root / "assets" / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    (audio_dir / "pickup.wav").write_bytes(b"RIFF-test-audio")
    (root / "gameplay").mkdir(parents=True, exist_ok=True)
    (root / "gameplay" / "gameplay.json").write_text(json.dumps({
        "missions": [{
            "id": "mission-1",
            "sequential": True,
            "objectives": [
                {"id": "collect-key", "kind": "collect", "target_id": "key-1", "required_count": 1},
                {"id": "defeat-guard", "kind": "defeat", "target_id": "guard-1", "required_count": 1,
                 "optional": True, "dependencies": ["collect-key"]},
            ],
        }],
        "actor_behaviours": [{"actor_id": "guard-1", "behaviour": "chase"}],
        "interactions": [{"prop_id": "key-1", "action": "collect", "objective_id": "collect-key"}],
    }), encoding="utf-8")
    (root / "gameplay" / "actors-props.json").write_text(json.dumps({
        "actors": [{"id": "guard-1"}],
        "props": [{"id": "key-1"}],
    }), encoding="utf-8")
    (root / "gameplay" / "audio-manifest.json").write_text(json.dumps({
        "effects": [{"id": "pickup", "file": "pickup.wav"}],
        "music": None,
    }), encoding="utf-8")
    (root / "gameplay" / "audio-events.json").write_text(
        json.dumps({"objective_complete": "pickup"}), encoding="utf-8"
    )
    (root / "gameplay" / "world-spec.json").write_text(
        json.dumps({"dimensions": [64, 48, 64], "landmarks": [], "props": []}),
        encoding="utf-8",
    )
    return root


def test_complete_assembled_game_passes_static_release_gate(tmp_path):
    report = validate_assembled_game(_project(tmp_path / "game"))

    assert report["valid"] is True, json.dumps([c for c in report["checks"] if c["status"] != "passed"], indent=2)
    assert report["status"] == "passed"
    assert {item["id"] for item in report["checks"]} == {
        "required_artifacts",
        "godot_resource_references",
        "gltf_asset_integrity",
        "gameplay_contract",
        "audio_contract",
        "artifact_integrity",
    }
    assert report["artifact_count"] >= 15
    assert all(item["sha256"] for item in report["artifacts"])


def test_missing_resource_reference_fails_release_gate(tmp_path):
    root = _project(tmp_path / "game")
    (root / "scripts" / "main.gd").write_text(
        'extends Node3D\nconst Missing = preload("res://scripts/not-present.gd")\n',
        encoding="utf-8",
    )

    report = validate_assembled_game(root)
    refs = next(item for item in report["checks"] if item["id"] == "godot_resource_references")

    assert report["valid"] is False
    assert refs["status"] == "failed"
    assert any("not-present.gd" in detail for detail in refs["details"])


def test_invalid_objective_dependency_is_rejected(tmp_path):
    root = _project(tmp_path / "game")
    spec_path = root / "gameplay" / "gameplay.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["missions"][0]["objectives"][0]["dependencies"] = ["missing-objective"]
    spec_path.write_text(json.dumps(spec), encoding="utf-8")

    report = validate_assembled_game(root)
    contract = next(item for item in report["checks"] if item["id"] == "gameplay_contract")

    assert contract["status"] == "failed"
    assert any("missing-objective" in detail for detail in contract["details"])


def test_export_requires_validation_playtest_and_creator_approval():
    with pytest.raises(ValueError, match="automated tests"):
        transition_production_state(
            ProductionState.VALIDATING,
            ProductionState.READY_FOR_PLAYTEST,
            validation_passed=True,
            automated_tests_passed=False,
        )

    ready = transition_production_state(
        ProductionState.VALIDATING,
        ProductionState.READY_FOR_PLAYTEST,
        validation_passed=True,
        automated_tests_passed=True,
    )
    assert ready == ProductionState.READY_FOR_PLAYTEST

    with pytest.raises(ValueError, match="creator approval"):
        transition_production_state(
            ready,
            ProductionState.PLAYTEST_PASSED,
            automated_tests_passed=True,
            creator_approved=False,
        )


def test_exported_requires_verified_artifact():
    with pytest.raises(ValueError, match="verified"):
        transition_production_state(
            ProductionState.APPROVED_FOR_EXPORT,
            ProductionState.EXPORTED,
            artifact_verified=False,
        )

    assert transition_production_state(
        ProductionState.APPROVED_FOR_EXPORT,
        ProductionState.EXPORTED,
        artifact_verified=True,
    ) == ProductionState.EXPORTED


def test_invalid_state_transition_is_rejected():
    with pytest.raises(ValueError, match="Invalid production transition"):
        transition_production_state(ProductionState.DRAFT, ProductionState.EXPORTED)
