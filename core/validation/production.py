"""Production-readiness checks for assembled Godot game artifacts.

These checks are deliberately local and deterministic. They do not claim that a
game is production-ready merely because Python files were generated or because
Godot opened the project: the report records structural checks separately from
the engine import and gameplay smoke tests performed by the assembler.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from core.asset_registry.gltf_validator import validate_gltf


OBJECTIVE_TYPES = {"collect", "interact", "defeat", "reach", "survive"}
RESOURCE_REFERENCE = re.compile(r"""res://([^"'\s<>]+)""")
TEXT_EXTENSIONS = {".gd", ".tscn", ".tres", ".godot", ".json", ".cfg"}

REQUIRED_ARTIFACTS = (
    "project.godot",
    "main.tscn",
    "scripts/main.gd",
    "scripts/PlayerController.gd",
    "scripts/ActorBehaviour.gd",
    "scripts/InteractableProp.gd",
    "scripts/ActorHitbox.gd",
    "scripts/ObjectiveTrigger.gd",
    "scripts/runtime/GameplayDirector.gd",
    "assets/player-avatar.glb",
    "assets/environment.glb",
    "assets/actors-props.glb",
    "gameplay/gameplay.json",
    "gameplay/audio-events.json",
    "gameplay/audio-manifest.json",
    "gameplay/actors-props.json",
    "gameplay/world-spec.json",
)


class ProductionState(StrEnum):
    DRAFT = "Draft"
    GENERATING = "Generating"
    AWAITING_APPROVAL = "Awaiting Approval"
    ASSEMBLING = "Assembling"
    VALIDATING = "Validating"
    VALIDATION_FAILED = "Validation Failed"
    READY_FOR_PLAYTEST = "Ready for Playtest"
    PLAYTEST_PASSED = "Playtest Passed"
    APPROVED_FOR_EXPORT = "Approved for Export"
    EXPORTED = "Exported"


_ALLOWED_TRANSITIONS: dict[ProductionState, set[ProductionState]] = {
    ProductionState.DRAFT: {ProductionState.GENERATING},
    ProductionState.GENERATING: {
        ProductionState.AWAITING_APPROVAL,
        ProductionState.VALIDATION_FAILED,
    },
    ProductionState.AWAITING_APPROVAL: {
        ProductionState.ASSEMBLING,
        ProductionState.GENERATING,
        ProductionState.VALIDATION_FAILED,
    },
    ProductionState.ASSEMBLING: {
        ProductionState.VALIDATING,
        ProductionState.VALIDATION_FAILED,
    },
    ProductionState.VALIDATING: {
        ProductionState.READY_FOR_PLAYTEST,
        ProductionState.VALIDATION_FAILED,
    },
    ProductionState.VALIDATION_FAILED: {
        ProductionState.GENERATING,
        ProductionState.ASSEMBLING,
        ProductionState.VALIDATING,
    },
    ProductionState.READY_FOR_PLAYTEST: {
        ProductionState.PLAYTEST_PASSED,
        ProductionState.VALIDATION_FAILED,
    },
    ProductionState.PLAYTEST_PASSED: {
        ProductionState.APPROVED_FOR_EXPORT,
        ProductionState.VALIDATION_FAILED,
    },
    ProductionState.APPROVED_FOR_EXPORT: {ProductionState.EXPORTED},
    ProductionState.EXPORTED: {ProductionState.GENERATING},
}


def transition_production_state(
    current: ProductionState | str,
    target: ProductionState | str,
    *,
    validation_passed: bool = False,
    automated_tests_passed: bool = False,
    creator_approved: bool = False,
    artifact_verified: bool = False,
) -> ProductionState:
    """Enforce release-state transitions and their evidence requirements."""
    current_state = ProductionState(current)
    target_state = ProductionState(target)
    if target_state not in _ALLOWED_TRANSITIONS[current_state]:
        raise ValueError(
            f"Invalid production transition: {current_state.value} -> {target_state.value}"
        )
    if target_state == ProductionState.READY_FOR_PLAYTEST:
        if not validation_passed or not automated_tests_passed:
            raise ValueError(
                "Ready for Playtest requires successful production validation and automated tests."
            )
    elif target_state == ProductionState.PLAYTEST_PASSED:
        if not automated_tests_passed or not creator_approved:
            raise ValueError(
                "Playtest Passed requires passing automated tests and explicit creator approval."
            )
    elif target_state == ProductionState.APPROVED_FOR_EXPORT:
        if current_state != ProductionState.PLAYTEST_PASSED or not creator_approved:
            raise ValueError(
                "Export approval requires a passed playtest and explicit creator approval."
            )
    elif target_state == ProductionState.EXPORTED:
        if not artifact_verified:
            raise ValueError("Exported requires a verified, registered output artifact.")
    return target_state


@dataclass(frozen=True)
class _Check:
    check_id: str
    passed: bool
    message: str
    details: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.check_id,
            "status": "passed" if self.passed else "failed",
            "message": self.message,
            "details": list(self.details),
        }


def _read_json(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, str(exc)
    if not isinstance(value, dict):
        return None, "JSON document root must be an object"
    return value, None


def _safe_resource(root: Path, relative: str) -> Path:
    resolved_root = root.resolve()
    candidate = (root / relative).resolve()
    if candidate != resolved_root and resolved_root not in candidate.parents:
        raise ValueError(f"Resource path escapes the Godot project: res://{relative}")
    return candidate


def _validate_gameplay(root: Path) -> list[str]:
    errors: list[str] = []
    gameplay_path = root / "gameplay" / "gameplay.json"
    actors_path = root / "gameplay" / "actors-props.json"
    spec, error = _read_json(gameplay_path)
    if error:
        return [f"gameplay.json: {error}"]

    actor_spec, actor_error = _read_json(actors_path)
    if actor_error:
        errors.append(f"actors-props.json: {actor_error}")
        actor_spec = {}

    missions = spec.get("missions", [])
    if not isinstance(missions, list) or not missions:
        errors.append("Gameplay must declare at least one mission")
        missions = []

    objective_ids: set[str] = set()
    objectives: list[dict[str, Any]] = []
    for mission_index, mission in enumerate(missions):
        if not isinstance(mission, dict):
            errors.append(f"Mission {mission_index} must be an object")
            continue
        mission_id = str(mission.get("id") or "").strip()
        if not mission_id:
            errors.append(f"Mission {mission_index} has no id")
        mission_objectives = mission.get("objectives", [])
        if not isinstance(mission_objectives, list) or not mission_objectives:
            errors.append(f"Mission {mission_id or mission_index} has no objectives")
            continue
        for objective_index, objective in enumerate(mission_objectives):
            if not isinstance(objective, dict):
                errors.append(
                    f"Mission {mission_id or mission_index} objective {objective_index} must be an object"
                )
                continue
            objective_id = str(objective.get("id") or "").strip()
            if not objective_id:
                errors.append(f"Mission {mission_id or mission_index} has an objective without an id")
            elif objective_id in objective_ids:
                errors.append(f"Duplicate objective id: {objective_id}")
            else:
                objective_ids.add(objective_id)
            kind = str(objective.get("kind") or "").lower()
            if kind not in OBJECTIVE_TYPES:
                errors.append(
                    f"Objective {objective_id or objective_index} has unsupported kind: {kind or '(missing)'}"
                )
            try:
                required_count = int(objective.get("required_count", 1))
                if required_count < 1:
                    errors.append(f"Objective {objective_id or objective_index} requires a positive count")
            except (TypeError, ValueError):
                errors.append(f"Objective {objective_id or objective_index} has an invalid required_count")
            objectives.append(objective)

    graph: dict[str, list[str]] = {}
    for objective in objectives:
        objective_id = str(objective.get("id") or "")
        dependencies = objective.get("dependencies", objective.get("depends_on", []))
        if isinstance(dependencies, str):
            dependencies = [dependencies]
        if not isinstance(dependencies, list):
            errors.append(f"Objective {objective_id} dependencies must be an array")
            dependencies = []
        graph[objective_id] = []
        for dependency in dependencies:
            dependency_id = str(dependency)
            if dependency_id not in objective_ids:
                errors.append(f"Objective {objective_id} depends on missing objective {dependency_id}")
            else:
                graph[objective_id].append(dependency_id)

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> None:
        if node in visiting:
            errors.append("Gameplay objective dependency cycle detected")
            return
        if node in visited:
            return
        visiting.add(node)
        for dependency in graph.get(node, []):
            visit(dependency)
        visiting.remove(node)
        visited.add(node)

    for objective_id in graph:
        visit(objective_id)

    actor_ids = {
        str(item.get("id"))
        for item in actor_spec.get("actors", [])
        if isinstance(item, dict) and item.get("id")
    }
    prop_ids = {
        str(item.get("id"))
        for item in actor_spec.get("props", [])
        if isinstance(item, dict) and item.get("id")
    }

    for actor in spec.get("actor_behaviours", []):
        if not isinstance(actor, dict):
            errors.append("Actor behaviour entries must be objects")
            continue
        actor_id = str(actor.get("actor_id") or "")
        if not actor_id or actor_id not in actor_ids:
            errors.append(f"Actor behaviour references missing actor: {actor_id or '(missing id)'}")

    for interaction in spec.get("interactions", []):
        if not isinstance(interaction, dict):
            errors.append("Interaction entries must be objects")
            continue
        prop_id = str(interaction.get("prop_id") or "")
        if not prop_id or prop_id not in prop_ids:
            errors.append(f"Interaction references missing prop: {prop_id or '(missing id)'}")

    return errors


def _validate_audio(root: Path) -> list[str]:
    errors: list[str] = []
    manifest, error = _read_json(root / "gameplay" / "audio-manifest.json")
    if error:
        return [f"audio-manifest.json: {error}"]

    events, event_error = _read_json(root / "gameplay" / "audio-events.json")
    if event_error:
        return [f"audio-events.json: {event_error}"]

    effect_ids: set[str] = set()
    effects = manifest.get("effects", [])
    if not isinstance(effects, list):
        return ["Audio effects must be an array"]
    audio_root = root / "assets" / "audio"
    for index, effect in enumerate(effects):
        if not isinstance(effect, dict):
            errors.append(f"Audio effect {index} must be an object")
            continue
        cue_id = str(effect.get("id") or "").strip()
        file_name = str(effect.get("file") or "").strip()
        if not cue_id or not file_name:
            errors.append(f"Audio effect {index} needs both id and file")
            continue
        effect_ids.add(cue_id)
        try:
            path = _safe_resource(audio_root, file_name)
            if not path.is_file() or path.stat().st_size == 0:
                errors.append(f"Audio resource is missing or empty: {file_name}")
        except (ValueError, OSError) as exc:
            errors.append(f"Audio resource {file_name}: {exc}")

    music = manifest.get("music")
    if isinstance(music, dict):
        music_id = str(music.get("id") or "music")
        music_file = str(music.get("file") or "").strip()
        if not music_file:
            errors.append("Music entry is missing its file")
        else:
            effect_ids.add(music_id)
            try:
                path = _safe_resource(audio_root, music_file)
                if not path.is_file() or path.stat().st_size == 0:
                    errors.append(f"Music resource is missing or empty: {music_file}")
            except (ValueError, OSError) as exc:
                errors.append(f"Music resource {music_file}: {exc}")
    elif music not in (None, False, ""):
        errors.append("Music must be an object or null")

    for event_name, cue_id in events.items():
        if str(cue_id) not in effect_ids:
            errors.append(
                f"Audio event {event_name} references missing cue {cue_id}; add a valid cue or fallback"
            )
    return errors


def validate_assembled_game(project_dir: Path) -> dict[str, Any]:
    """Return a machine-readable static report for a complete assembled game."""
    root = Path(project_dir).resolve()
    checks: list[_Check] = []

    required_missing = [
        relative for relative in REQUIRED_ARTIFACTS
        if not (root / relative).is_file() or (root / relative).stat().st_size == 0
    ]
    checks.append(_Check(
        "required_artifacts",
        root.is_dir() and not required_missing,
        "All required Godot, gameplay, script, and asset artifacts are present."
        if root.is_dir() and not required_missing
        else "The assembled project is incomplete.",
        tuple(required_missing or ([] if root.is_dir() else ["project directory is missing"])),
    ))

    resource_errors: list[str] = []
    if root.is_dir():
        for source in root.rglob("*"):
            if not source.is_file() or source.suffix.lower() not in TEXT_EXTENSIONS:
                continue
            if ".godot" in source.parts:
                continue
            try:
                content = source.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for reference in RESOURCE_REFERENCE.findall(content):
                reference = reference.rstrip(".,;:")
                try:
                    resolved = _safe_resource(root, reference)
                    if not resolved.exists():
                        resource_errors.append(f"{source.relative_to(root)} -> res://{reference}")
                except ValueError as exc:
                    resource_errors.append(f"{source.relative_to(root)} -> {exc}")
    checks.append(_Check(
        "godot_resource_references",
        not resource_errors,
        "Every static res:// reference resolves within the assembled project."
        if not resource_errors
        else "One or more static Godot resource references are missing or unsafe.",
        tuple(sorted(set(resource_errors))),
    ))

    gltf_errors: list[str] = []
    if root.is_dir():
        for asset in sorted(root.rglob("*")):
            if asset.is_file() and asset.suffix.lower() in {".glb", ".gltf"}:
                result = validate_gltf(asset)
                if not result.get("valid"):
                    gltf_errors.extend(
                        f"{asset.relative_to(root)}: {error}"
                        for error in result.get("errors", ["glTF validation failed"])
                    )
    checks.append(_Check(
        "gltf_asset_integrity",
        not gltf_errors,
        "Every GLB/glTF asset passed structural validation."
        if not gltf_errors
        else "One or more 3D assets failed structural validation.",
        tuple(gltf_errors),
    ))

    gameplay_errors = _validate_gameplay(root) if root.is_dir() else ["Project directory is missing"]
    checks.append(_Check(
        "gameplay_contract",
        not gameplay_errors,
        "Mission objectives, dependency references, actor behaviours, and interactions are consistent."
        if not gameplay_errors
        else "Gameplay contract validation failed.",
        tuple(gameplay_errors),
    ))

    audio_errors = _validate_audio(root) if root.is_dir() else ["Project directory is missing"]
    checks.append(_Check(
        "audio_contract",
        not audio_errors,
        "Every declared audio event resolves to a non-empty resource."
        if not audio_errors
        else "Audio resources or event bindings are incomplete.",
        tuple(audio_errors),
    ))

    artifacts: list[dict[str, Any]] = []
    artifact_errors: list[str] = []
    if root.is_dir():
        for artifact in sorted(root.rglob("*")):
            if ".godot" in artifact.parts or artifact.name == "assembly-manifest.json":
                continue
            if artifact.is_symlink():
                artifact_errors.append(f"Artifact is a symlink: {artifact.relative_to(root).as_posix()}")
                continue
            if not artifact.is_file():
                continue
            relative = artifact.relative_to(root).as_posix()
            digest = hashlib.sha256()
            with artifact.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            artifacts.append({
                "path": relative,
                "size_bytes": artifact.stat().st_size,
                "sha256": digest.hexdigest(),
            })

    checks.append(_Check(
        "artifact_integrity",
        not artifact_errors,
        "All project artifacts are regular files with SHA-256 checksums."
        if not artifact_errors
        else "Unsafe symbolic-link artifacts were found.",
        tuple(artifact_errors),
    ))

    return {
        "schema_version": "1.0",
        "validator": "Nexora Production Gate",
        "valid": all(check.passed for check in checks),
        "status": "passed" if all(check.passed for check in checks) else "failed",
        "checks": [check.as_dict() for check in checks],
        "artifact_count": len(artifacts),
        "artifacts": artifacts,
    }
