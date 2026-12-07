"""Regression tests for approval-preserving Godot assembly promotion."""

from types import SimpleNamespace

import pytest

from core.movie_pipeline import assembly


def _successful_manifest():
    return {
        "validation": {
            "editor_import": "passed",
            "headless_runtime": "passed",
            "gameplay_e2e": "passed",
        }
    }


def test_failed_rebuild_preserves_last_approved_game(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    approved = project / "game"
    approved.mkdir()
    (approved / "project.godot").write_text("approved project", encoding="utf-8")
    (approved / "release-marker.txt").write_text("known-good", encoding="utf-8")

    def fail_during_build(project_root, pipeline, godot, staging):
        staging.mkdir()
        (staging / "project.godot").write_text("incomplete", encoding="utf-8")
        raise RuntimeError("synthetic Godot import failure")

    monkeypatch.setattr(assembly, "_assemble_movie_game_into", fail_during_build)

    with pytest.raises(RuntimeError, match="synthetic Godot import failure"):
        assembly.assemble_movie_game(project, SimpleNamespace(), "godot")

    assert (approved / "project.godot").read_text(encoding="utf-8") == "approved project"
    assert (approved / "release-marker.txt").read_text(encoding="utf-8") == "known-good"
    assert not list(project.glob(".game-staging-*"))
    assert not list(project.glob(".game-previous-*"))


def test_failed_validation_does_not_promote_staging_game(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    approved = project / "game"
    approved.mkdir()
    (approved / "release-marker.txt").write_text("known-good", encoding="utf-8")

    def validation_failure(project_root, pipeline, godot, staging):
        staging.mkdir()
        for name in ("project.godot", "main.tscn", "assembly-manifest.json"):
            (staging / name).write_text("present", encoding="utf-8")
        return {
            "validation": {
                "editor_import": "passed",
                "headless_runtime": "passed",
                "gameplay_e2e": "failed",
            }
        }

    monkeypatch.setattr(assembly, "_assemble_movie_game_into", validation_failure)

    with pytest.raises(RuntimeError, match="gameplay_e2e"):
        assembly.assemble_movie_game(project, SimpleNamespace(), "godot")

    assert (approved / "release-marker.txt").read_text(encoding="utf-8") == "known-good"
    assert not list(project.glob(".game-staging-*"))


def test_successful_rebuild_promotes_only_validated_game(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    approved = project / "game"
    approved.mkdir()
    (approved / "release-marker.txt").write_text("old", encoding="utf-8")

    def successful_build(project_root, pipeline, godot, staging):
        staging.mkdir()
        for name in ("project.godot", "main.tscn", "assembly-manifest.json"):
            (staging / name).write_text("new", encoding="utf-8")
        return _successful_manifest()

    monkeypatch.setattr(assembly, "_assemble_movie_game_into", successful_build)

    result = assembly.assemble_movie_game(project, SimpleNamespace(), "godot")

    assert result["validation"]["gameplay_e2e"] == "passed"
    assert (approved / "project.godot").read_text(encoding="utf-8") == "new"
    assert not (approved / "release-marker.txt").exists()
    assert not list(project.glob(".game-staging-*"))
    assert not list(project.glob(".game-previous-*"))


def test_symlink_game_destination_is_rejected(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (project / "game").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        assembly.assemble_movie_game(project, SimpleNamespace(), "godot")
