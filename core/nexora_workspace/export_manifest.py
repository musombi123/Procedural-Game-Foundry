"""Integrity manifests for locally produced NEXORA game exports."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Hash a file incrementally so large game packages are not loaded into RAM."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_release_manifest(
    *,
    project_root: Path,
    project_id: str,
    job_id: str,
    artifacts: list[dict[str, Any]],
    engine_version: str,
    asset_provenance: list[dict[str, Any]] | None = None,
    platform: str | None = None,
) -> Path:
    """Write a platform manifest containing project-relative artifact hashes.

    All artifact paths are resolved and constrained to the project root. The
    manifest is placed in export/<platform>/release-manifest.json so the
    production-acceptance evaluator can verify the exact output bytes.
    """
    root = Path(project_root).resolve()
    entries: list[dict[str, Any]] = []
    artifact_platforms = {str(item.get("id") or "") for item in artifacts}
    if platform is None:
        if len(artifact_platforms) != 1 or not next(iter(artifact_platforms), ""):
            raise ValueError("A release manifest must describe exactly one platform export.")
        platform = next(iter(artifact_platforms))
    platform = str(platform).strip()
    if not platform:
        raise ValueError("A release manifest must identify its export platform.")
    for item in artifacts:
        relative = Path(str(item.get("path") or ""))
        if relative.is_absolute() or not relative.parts or ".." in relative.parts:
            raise ValueError("Export artifact paths must remain inside the project.")
        artifact = (root / relative).resolve()
        try:
            artifact.relative_to(root)
        except ValueError as exc:
            raise ValueError("Export artifact paths must remain inside the project.") from exc
        if not artifact.is_file():
            raise ValueError(f"Export artifact is missing: {relative.as_posix()}")
        entries.append({
            "path": artifact.relative_to(root).as_posix(),
            "filename": artifact.name,
            "content_type": item.get("content_type") or "application/octet-stream",
            "size_bytes": artifact.stat().st_size,
            "sha256": sha256_file(artifact),
        })

    manifest = {
        "schema_version": 1,
        "project_id": str(project_id),
        "job_id": str(job_id),
        "platform": platform,
        "engine": "Godot",
        "engine_version": str(engine_version or "unknown")[:128],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "artifacts": entries,
        "asset_provenance": asset_provenance or [],
        "integrity": "sha256",
    }
    destination = root / "export" / platform / "release-manifest.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    temporary.replace(destination)
    return destination
