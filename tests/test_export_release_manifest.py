import hashlib
import json

import pytest

from core.nexora_workspace.export_manifest import sha256_file, write_release_manifest


def test_release_manifest_records_project_relative_artifact_hashes_and_provenance(tmp_path):
    artifact = tmp_path / "artifacts" / "linux" / "Game.x86_64"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"nexora-linux-build")

    manifest_path = write_release_manifest(
        project_root=tmp_path,
        project_id="project-123",
        job_id="job-456",
        artifacts=[{
            "id": "linux",
            "filename": artifact.name,
            "path": artifact.relative_to(tmp_path).as_posix(),
            "content_type": "application/octet-stream",
        }],
        engine_version="4.6.1.stable",
        asset_provenance=[{
            "id": "asset-1",
            "filename": "tree.glb",
            "license": "CC0-1.0",
            "sha256": "a" * 64,
        }],
    )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    assert manifest_path.relative_to(tmp_path).as_posix() == "export/linux/release-manifest.json"
    assert manifest["project_id"] == "project-123"
    assert manifest["job_id"] == "job-456"
    assert manifest["engine_version"] == "4.6.1.stable"
    assert manifest["artifacts"] == [{
        "path": "artifacts/linux/Game.x86_64",
        "filename": "Game.x86_64",
        "content_type": "application/octet-stream",
        "size_bytes": len(b"nexora-linux-build"),
        "sha256": digest,
    }]
    assert manifest["asset_provenance"][0]["license"] == "CC0-1.0"
    assert sha256_file(artifact) == digest


def test_release_manifest_rejects_traversal_and_symlink_escape(tmp_path):
    outside = tmp_path.parent / "outside-build.zip"
    outside.write_bytes(b"outside")
    with pytest.raises(ValueError, match="inside the project"):
        write_release_manifest(
            project_root=tmp_path,
            project_id="project-123",
            job_id="job-456",
            artifacts=[{"id": "web", "path": "../outside-build.zip"}],
            engine_version="unknown",
        )

    link = tmp_path / "linked-build.zip"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable on this platform")
    with pytest.raises(ValueError, match="inside the project"):
        write_release_manifest(
            project_root=tmp_path,
            project_id="project-123",
            job_id="job-456",
            artifacts=[{"id": "web", "path": "linked-build.zip"}],
            engine_version="unknown",
        )
