import json
import zipfile

import pytest

from core.nexora_workspace.export_optimization import audit_export_artifact, write_optimization_report


def test_web_export_audit_reports_package_and_large_resource_metadata(tmp_path):
    package = tmp_path / "game-web.zip"
    with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("index.html", "<html></html>")
        archive.writestr("game.wasm", b"w" * 1024)
        archive.writestr("assets/world/large.png", b"p" * (3 * 1024 * 1024))
        archive.writestr("assets/audio/theme.ogg", b"a" * (9 * 1024 * 1024))

    report = audit_export_artifact(package, "web")
    assert report["archive"] is True
    assert report["file_count"] == 4
    assert report["uncompressed_payload_bytes"] > report["compressed_payload_bytes"]
    assert {warning["kind"] for warning in report["resource_warnings"]} == {"texture", "audio"}
    assert report["status"] == "review-recommended"
    assert len(report["largest_files"]) <= 10


def test_export_audit_writes_project_local_report_and_rejects_external_artifact(tmp_path):
    artifact = tmp_path / "artifacts" / "windows" / "Game.exe"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"binary-build")
    report_path = write_optimization_report(
        artifact_path=artifact,
        project_root=tmp_path,
        platform="windows",
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report_path.relative_to(tmp_path).as_posix() == "export/windows/optimization-report.json"
    assert report["artifact"] == "Game.exe"
    assert report["inspection"] == "package-level"

    outside = tmp_path.parent / "outside-build.exe"
    outside.write_bytes(b"outside")
    with pytest.raises(ValueError, match="inside the project"):
        write_optimization_report(artifact_path=outside, project_root=tmp_path, platform="windows")


def test_missing_export_artifact_fails_audit(tmp_path):
    with pytest.raises(FileNotFoundError, match="missing"):
        audit_export_artifact(tmp_path / "missing.zip", "web")
