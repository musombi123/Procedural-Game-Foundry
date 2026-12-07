"""Command-line entry point for Nexora's evidence-based release gate."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .gates import evaluate_release


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Evaluate local production evidence. Exit 0 only when the selected "
            "platform has passing validation, creator-approved playtest evidence, "
            "and at least one checksum-verified export artifact."
        )
    )
    parser.add_argument("project", type=Path, help="Path to the local Nexora project directory")
    parser.add_argument(
        "--platform",
        default="desktop",
        help="Export platform whose release manifest should be verified (default: desktop)",
    )
    args = parser.parse_args(argv)

    try:
        report = evaluate_release(args.project, platform=args.platform)
    except Exception as exc:  # A release gate must fail closed on unexpected evaluator errors.
        report = {
            "state": "Validation Failed",
            "ready": False,
            "platform": args.platform,
            "diagnostics": [{
                "code": "RELEASE_GATE_ERROR",
                "message": f"Release evaluation could not complete: {type(exc).__name__}",
                "severity": "error",
            }],
            "artifacts": [],
        }

    sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return 0 if report.get("ready") is True else 2


if __name__ == "__main__":
    raise SystemExit(main())
