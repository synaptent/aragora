#!/usr/bin/env python3
"""Read-only checker for explicit Factory execution instruction sources.

Reads one or more bounded JSON source documents (see
``scripts/factory_execution_sources.py`` for the shape), projects them onto one
selected feature and reports contradictory read requirements, conflicting or
ambiguous grants, budget disagreements, ownership and route conflicts, and
statements whose applicability or authority is unknown. Every finding cites
the statements on each side.

The checker never edits a source, never chooses a winning statement and never
manufactures a grant, a budget balance or an owner. A clean exit means no
contradiction was found among the supplied inputs, not that execution is
authorized.

Exit codes: 0 no findings; 1 findings reported; 2 unusable input or refused
output path.

Example::

    python scripts/check_factory_execution_instructions.py \\
        --source mission.json --source operator.json \\
        --feature read-only-instruction-checker-and-dispatch-packet --json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import factory_execution_sources as sources_model

EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_INPUT = 2
REPORT_SCHEMA = "aragora-factory-execution-instruction-check/1"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="check_factory_execution_instructions.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--source",
        action="append",
        default=[],
        type=Path,
        metavar="PATH",
        help="explicit instruction source JSON (repeatable; no other input is consulted)",
    )
    parser.add_argument("--feature", required=True, help="selected feature id to check against")
    parser.add_argument(
        "--next-action",
        default=None,
        metavar="SOURCE_ID:STATEMENT_ID",
        help="explicit next-action selection when several applicable actions are supplied",
    )
    parser.add_argument("--json", action="store_true", help="emit the JSON report on stdout")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        metavar="PATH",
        help="also write the JSON report to a NEW file (existing files are never overwritten)",
    )
    return parser.parse_args(argv)


def build_report(
    sources: list[sources_model.Source], feature_id: str, selected_next_action: str | None
) -> dict[str, Any]:
    projection = sources_model.project(sources, feature_id)
    diagnostics = sources_model.diagnose(projection, selected_next_action=selected_next_action)
    return {
        "schema": REPORT_SCHEMA,
        "banner": sources_model.NON_AUTHORITY_BANNER,
        "checked_at": datetime.now(UTC).isoformat(),
        "feature_id": feature_id,
        "selected_next_action": selected_next_action,
        "sources": [source.provenance() for source in sources],
        "statement_partition": {
            "applicable": len(projection.applicable),
            "unknown_applicability": len(projection.unknown),
            "unrelated": len(projection.unrelated),
            "history_excluded": len(projection.history),
        },
        "summary": sources_model.diagnostics_summary(diagnostics),
        "diagnostics": [d.to_dict() for d in diagnostics],
        "authority_resolved": False,
        "sources_modified": False,
    }


def render_text(report: dict[str, Any]) -> str:
    lines = [
        report["banner"],
        f"feature: {report['feature_id']}",
        "sources:",
    ]
    for source in report["sources"]:
        lines.append(
            f"  - {source['source_id']} ({source['statement_count']} statements, "
            f"sha256 {source['sha256'][:12]}) origin={source['origin'] or 'unspecified'}"
        )
    partition = report["statement_partition"]
    lines.append(
        "partition: "
        f"applicable={partition['applicable']} unknown={partition['unknown_applicability']} "
        f"unrelated={partition['unrelated']} history_excluded={partition['history_excluded']}"
    )
    summary = report["summary"]
    lines.append(f"findings: conflicts={summary['conflict']} unknown={summary['unknown']}")
    for d in report["diagnostics"]:
        lines.append(f"  [{d['severity']}] {d['code']}: {d['message']}")
        for ref in d["references"]:
            pointer = f" ({ref['ref']})" if ref.get("ref") else ""
            lines.append(f"      <- {ref['source_id']}:{ref['statement_id']}{pointer}")
    lines.append("authority_resolved: false; sources_modified: false")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        sources = sources_model.load_sources(list(args.source))
    except sources_model.SourceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INPUT
    report = build_report(sources, args.feature, args.next_action)
    rendered = json.dumps(report, indent=2, sort_keys=False) + "\n"
    if args.output is not None:
        try:
            sources_model.write_new_file(args.output, rendered)
        except FileExistsError:
            print(f"error: refusing to overwrite existing {args.output}", file=sys.stderr)
            return EXIT_INPUT
        except OSError as exc:
            print(f"error: cannot write {args.output}: {exc}", file=sys.stderr)
            return EXIT_INPUT
    sys.stdout.write(rendered if args.json else render_text(report))
    return EXIT_FINDINGS if report["diagnostics"] else EXIT_CLEAN


if __name__ == "__main__":
    raise SystemExit(main())
