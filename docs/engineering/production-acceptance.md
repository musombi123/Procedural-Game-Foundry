# Evidence-based production acceptance

Nexora now has a local release-gate evaluator in `core.production_acceptance`.
It is intentionally separate from the FPD schema and existing API contracts.

## Evidence layout

A project may provide:

- `game/project.godot` and at least one `.tscn` scene.
- `validation/production-validation.json` with passing `godot_import`,
  `godot_project`, and `gameplay_tests` fields plus detailed passing checks.
- `playtest/playtest-report.json` with at least one passing scenario and
  `creator_approved: true`.
- `export/<platform>/release-manifest.json` listing artifacts by project-relative
  path and SHA-256 checksum.

Run the evaluator from local tooling:

```python
from pathlib import Path
from core.production_acceptance import evaluate_release

report = evaluate_release(Path("/path/to/project"), platform="desktop")
```

## Gate semantics

- Missing evidence is a failure, not a pass.
- A successful compile/import does not imply playability.
- Playtest Passed requires machine validation, passing scenarios, and explicit
  creator approval.
- Approved for Export additionally requires at least one existing artifact with
  a matching SHA-256 digest.
- Artifact paths must remain inside the project directory.
- The evaluator reads evidence only. It does not execute customer-generated code,
  sign binaries, install games, or claim a physical-device test occurred.

This is an additive release-quality primitive. It does not replace the existing
FPD, routes, job registry, compiler, or assembler.
