# Evidence-based production acceptance

Nexora has a local release-gate evaluator in `core.production_acceptance`.
It is intentionally separate from the FPD schema and existing API contracts.

## Run the release gate

From the repository root, run:

```bash
python -m core.production_acceptance /path/to/project --platform desktop
```

The command writes a machine-readable JSON report to standard output.

- Exit code `0`: **Approved for Export**. Validation, creator-approved playtest evidence and at least one checksum-verified artifact are present.
- Exit code `2`: release is blocked. Inspect the JSON `diagnostics` array and resolve each missing or failed evidence item.
- The platform defaults to `desktop`; pass `--platform android`, `--platform web`, or another manifest platform when evaluating a different export target.

The command never signs, installs, publishes or executes the exported game. A successful result means the supplied local evidence satisfies the repository's release policy; it does not replace human review or physical-device acceptance.

## Evidence layout

A project must provide:

- `game/project.godot` and at least one `.tscn` scene.
- `validation/production-validation.json` with passing `godot_import`, `godot_project`, and `gameplay_tests` fields plus detailed passing checks.
- `playtest/playtest-report.json` with at least one passing scenario and `creator_approved: true`.
- `export/<platform>/release-manifest.json` listing artifacts by project-relative path and SHA-256 checksum.

Example validation evidence:

```json
{
  "godot_import": "passed",
  "godot_project": "passed",
  "gameplay_tests": "passed",
  "checks": [{"id": "resource-integrity", "status": "passed"}]
}
```

Example playtest evidence:

```json
{
  "status": "passed",
  "creator_approved": true,
  "scenarios": [{"id": "core-loop", "status": "passed"}]
}
```

## Gate semantics

- Missing evidence is a failure, not a pass.
- A successful compile/import does not imply playability.
- Playtest Passed requires machine validation, passing scenarios, and explicit creator approval.
- Approved for Export additionally requires at least one existing artifact with a matching SHA-256 digest.
- Artifact paths must remain inside the project directory; path traversal and symlink escapes are rejected.
- The evaluator reads evidence only. It does not execute customer-generated code, sign binaries, install games, publish releases, or claim a physical-device test occurred.

This is an additive release-quality primitive. It does not replace the existing FPD, routes, job registry, compiler, or assembler.
