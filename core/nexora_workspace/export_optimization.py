"""Non-destructive export size and resource audits for NEXORA builds."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any


MIB = 1024 * 1024
TEXTURE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".ktx", ".ktx2", ".dds"}
AUDIO_SUFFIXES = {".wav", ".mp3", ".ogg", ".flac", ".opus", ".aac", ".m4a"}
VIDEO_SUFFIXES = {".mp4", ".webm", ".mov", ".mkv"}


def audit_export_artifact(artifact_path: Path, platform: str) -> dict[str, Any]:
    """Inspect package metadata without extracting or rewriting the user's build."""
    artifact = Path(artifact_path)
    if not artifact.is_file():
        raise FileNotFoundError("Export artifact is missing; optimization audit cannot run.")

    report: dict[str, Any] = {
        "schema_version": 1,
        "platform": str(platform),
        "artifact": artifact.name,
        "artifact_size_bytes": artifact.stat().st_size,
        "archive": False,
        "compressed_payload_bytes": artifact.stat().st_size,
        "uncompressed_payload_bytes": artifact.stat().st_size,
        "compression_ratio": 1.0,
        "file_count": 1,
        "largest_files": [],
        "resource_warnings": [],
        "recommendations": [],
        "inspection": "package-level",
    }

    if zipfile.is_zipfile(artifact):
        with zipfile.ZipFile(artifact, "r") as archive:
            entries = [
                info for info in archive.infolist()
                if not info.is_dir()
            ]
        total_compressed = sum(info.compress_size for info in entries)
        total_uncompressed = sum(info.file_size for info in entries)
        report.update({
            "archive": True,
            "compressed_payload_bytes": total_compressed,
            "uncompressed_payload_bytes": total_uncompressed,
            "compression_ratio": round(total_compressed / total_uncompressed, 4) if total_uncompressed else 1.0,
            "file_count": len(entries),
            "inspection": "archive-entry-metadata",
        })
        largest = sorted(entries, key=lambda info: (info.file_size, info.filename), reverse=True)[:10]
        report["largest_files"] = [
            {
                "path": PurePosixPath(info.filename).as_posix(),
                "size_bytes": info.file_size,
                "compressed_size_bytes": info.compress_size,
                "compression_ratio": round(info.compress_size / info.file_size, 4) if info.file_size else 1.0,
            }
            for info in largest
        ]
        for info in entries:
            suffix = PurePosixPath(info.filename).suffix.lower()
            if suffix in TEXTURE_SUFFIXES and info.file_size > 2 * MIB:
                report["resource_warnings"].append({
                    "path": PurePosixPath(info.filename).as_posix(),
                    "kind": "texture",
                    "size_bytes": info.file_size,
                    "threshold_bytes": 2 * MIB,
                    "message": "Large texture: review resolution, mipmaps and platform-appropriate compression.",
                })
            elif suffix in AUDIO_SUFFIXES and info.file_size > 8 * MIB:
                report["resource_warnings"].append({
                    "path": PurePosixPath(info.filename).as_posix(),
                    "kind": "audio",
                    "size_bytes": info.file_size,
                    "threshold_bytes": 8 * MIB,
                    "message": "Large audio asset: review bitrate, duration and streaming versus in-memory playback.",
                })
            elif suffix in VIDEO_SUFFIXES and info.file_size > 20 * MIB:
                report["resource_warnings"].append({
                    "path": PurePosixPath(info.filename).as_posix(),
                    "kind": "video",
                    "size_bytes": info.file_size,
                    "threshold_bytes": 20 * MIB,
                    "message": "Large video asset: review codec, resolution and whether it should be streamed.",
                })

        if total_compressed and total_uncompressed and total_compressed / total_uncompressed > 0.95:
            report["recommendations"].append(
                "Archive compression is providing little reduction; inspect already-compressed media and package composition."
            )
    else:
        report["recommendations"].append(
            "This platform artifact is a single opaque package; inspect its project resources before changing compression settings."
        )

    if report["artifact_size_bytes"] > 100 * MIB:
        report["recommendations"].append(
            "Package exceeds 100 MiB; review the largest resources and consider optional downloadable content or platform-specific asset variants."
        )
    if report["resource_warnings"]:
        report["recommendations"].append(
            "Review flagged resources before release. The audit is advisory and does not modify source assets."
        )
    if not report["resource_warnings"] and report["artifact_size_bytes"] <= 100 * MIB:
        report["recommendations"].append(
            "No configured package or resource thresholds were exceeded; still validate visual and audio quality on target devices."
        )
    report["status"] = "review-recommended" if report["resource_warnings"] or report["artifact_size_bytes"] > 100 * MIB else "within-guidance"
    return report


def write_optimization_report(*, artifact_path: Path, project_root: Path, platform: str) -> Path:
    """Write an export-local JSON audit, keeping all output within project_root."""
    root = Path(project_root).resolve()
    artifact = Path(artifact_path).resolve()
    try:
        artifact.relative_to(root)
    except ValueError as exc:
        raise ValueError("Export artifact must remain inside the project.") from exc

    report = audit_export_artifact(artifact, platform)
    destination = root / "export" / str(platform) / "optimization-report.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    temporary.replace(destination)
    return destination
