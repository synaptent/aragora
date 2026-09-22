#!/usr/bin/env python3
"""Explain, without authorizing, why one settlement report is report-only or blocked.

The explainer reads a ``scripts/settle_one_pr.py --json`` dry-run report and an
optional document of independently observed gates, then says whether the report
matches the single scoped fixture this mission is allowed to *explain*: PR 10137
at head ``1ea1cfec46c2ffb8d4cd2259339f519a6a393bd7`` whose blockers are exactly
BOTH ``Tier 3 requires report-only handling`` and ``excluded_by_policy: Tier 3``
and whose policy-exclusion reasons are exactly ``["Tier 3"]``.

That policy exclusion skips the settlement CLI's live probes, so the current
head, lane owner, operator mailbox, required checks and merge packet must each
be observed independently and supplied here. A gate that was skipped, missing
or contradicted stays unknown or blocked; nothing is promoted to pass. Every
other blocker in the report remains binding. Any other PR, head, near-match
text, extra exclusion or extra blocker does not fit the fixture.

Exit 0 means only "the scoped exclusion is explained and every independent
gate was positively observed". It is never merge, settlement or policy
authority, and this tool cannot approve, merge, settle or change tier policy.
Exit 1: not explainable (fail closed). Exit 2: unusable input.

Example::

    python scripts/explain_factory_execution_tier.py \\
        --report settle-10137.json --gates gates-10137.json --json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from factory_execution_sources import write_new_file

EXIT_EXPLAINED = 0
EXIT_NOT_EXPLAINABLE = 1
EXIT_INPUT = 2

EXPLANATION_SCHEMA = "aragora-factory-execution-tier-explanation/1"
GATES_SCHEMA = "aragora-factory-execution-tier-gates/1"

SCOPED_PR = 10137
SCOPED_HEAD = "1ea1cfec46c2ffb8d4cd2259339f519a6a393bd7"
TOLERATED_BLOCKERS = (
    "Tier 3 requires report-only handling",
    "excluded_by_policy: Tier 3",
)
TOLERATED_REASONS = ["Tier 3"]

GATE_PASS = "pass"
GATE_BLOCKED = "blocked"
GATE_UNKNOWN = "unknown"
GATE_NAMES = ("head", "owner", "mailbox", "required_checks", "merge_packet")

RESULT_EXPLAINED = "scoped_exclusion_explained"
RESULT_NOT_EXPLAINABLE = "not_explainable"

NON_AUTHORITY_BANNER = (
    "TIER EXPLANATION. NON-AUTHORITATIVE: this record explains why an execution path is "
    "report-only or blocked. It is not a merge approval, not a settlement, not review or "
    "quorum evidence, and it changes no tier policy. The scoped #10137 fixture is a "
    "reference only; no general policy or merge grant results from it."
)


class InputError(ValueError):
    """The explanation cannot be built from the supplied inputs."""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="explain_factory_execution_tier.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--report",
        required=True,
        type=Path,
        metavar="PATH",
        help="settle_one_pr.py --json dry-run report to explain (read-only)",
    )
    parser.add_argument(
        "--gates",
        type=Path,
        default=None,
        metavar="PATH",
        help=(
            f"independent gate observations ({GATES_SCHEMA}); omit => every gate unknown. "
            "Skipped probes are not passes."
        ),
    )
    parser.add_argument("--json", action="store_true", help="print the explanation as JSON")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        metavar="NEW.json",
        help="also write the JSON explanation to a path that must not already exist",
    )
    return parser.parse_args(argv)


# --- inputs ----------------------------------------------------------------------


def _read_json(path: Path, *, what: str) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        raw = path.read_bytes()
        document = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InputError(f"{what} {path} unreadable: {exc}") from exc
    if not isinstance(document, dict):
        raise InputError(f"{what} {path}: expected a JSON object")
    provenance = {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
    return document, provenance


def load_report(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    report, provenance = _read_json(path, what="report")
    for key, kind in (("blockers", list), ("policy_exclusions", list)):
        if not isinstance(report.get(key), kind):
            raise InputError(f"report {path}: {key!r} must be a {kind.__name__}")
    if "selected_pr" not in report or "head_sha" not in report:
        raise InputError(f"report {path}: 'selected_pr' and 'head_sha' are required")
    return report, provenance


def load_gates(path: Path | None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if path is None:
        return None, None
    document, provenance = _read_json(path, what="gates")
    if document.get("schema") != GATES_SCHEMA:
        raise InputError(f"gates {path}: schema must be {GATES_SCHEMA!r}")
    gates = document.get("gates")
    if not isinstance(gates, dict):
        raise InputError(f"gates {path}: 'gates' must be an object")
    unrecognized = sorted(set(gates) - set(GATE_NAMES))
    if unrecognized:
        raise InputError(
            f"gates {path}: unrecognized gate(s) {unrecognized}; known gates are {list(GATE_NAMES)}"
        )
    for name, gate in gates.items():
        if not isinstance(gate, dict):
            raise InputError(f"gates {path}: gate {name!r} must be an object")
    provenance["supplied_gates"] = sorted(gates)
    provenance["pr_number"] = document.get("pr_number")
    return document, provenance


# --- fixture shape -------------------------------------------------------------------


def report_view(report: dict[str, Any]) -> dict[str, Any]:
    validation = report.get("validation")
    skipped = (
        [
            {
                "command": item.get("command"),
                "status": item.get("status"),
                "reason": item.get("reason"),
            }
            for item in validation
            if isinstance(item, dict) and item.get("status") != "passed"
        ]
        if isinstance(validation, list)
        else []
    )
    return {
        "selected_pr": report.get("selected_pr"),
        "head_sha": report.get("head_sha"),
        "status": report.get("status"),
        "dry_run": report.get("dry_run"),
        "blockers": list(report["blockers"]),
        "policy_exclusions": list(report["policy_exclusions"]),
        "suggested_commands": list(report.get("suggested_commands") or []),
        "skipped_or_unpassed_validation": skipped,
        "live_probe_fields_present": sorted(
            key for key in ("owner_check", "mailbox_check", "pr_view_check") if key in report
        ),
    }


def fixture_shape(report: dict[str, Any]) -> tuple[bool, list[str]]:
    """Exact-match the report against the scoped fixture; every mismatch is a problem."""
    problems: list[str] = []
    if report.get("selected_pr") != SCOPED_PR:
        problems.append(
            f"wrong PR: fixture is {SCOPED_PR}, report selected {report.get('selected_pr')!r}"
        )
    if report.get("head_sha") != SCOPED_HEAD:
        problems.append(
            f"wrong head: fixture is {SCOPED_HEAD}, report has {report.get('head_sha')!r}"
        )
    blockers = list(report["blockers"])
    if blockers != list(TOLERATED_BLOCKERS):
        missing = [b for b in TOLERATED_BLOCKERS if b not in blockers]
        extra = [b for b in blockers if b not in TOLERATED_BLOCKERS]
        detail = (
            f"blockers are not exactly the two scoped strings: missing={missing} extra={extra}"
            if missing or extra
            else "blockers are the two scoped strings in a different order or duplicated"
        )
        problems.append(detail)
    exclusions = list(report["policy_exclusions"])
    reasons = [e.get("reasons") for e in exclusions if isinstance(e, dict)]
    if len(exclusions) != 1 or reasons != [TOLERATED_REASONS]:
        problems.append(
            f"policy-exclusion reasons are not exactly {json.dumps(TOLERATED_REASONS)}: "
            f"observed {json.dumps(reasons)} across {len(exclusions)} exclusion(s)"
        )
    else:
        exclusion = exclusions[0]
        if exclusion.get("pr_number") != SCOPED_PR or exclusion.get("head_sha") != SCOPED_HEAD:
            problems.append("policy exclusion names a different PR or head than the fixture")
    if report.get("suggested_commands"):
        problems.append("report carries suggested commands; a report-only path suggests none")
    return (not problems, problems)


# --- independent gates -------------------------------------------------------------


def _gate(name: str, status: str, detail: str, gate: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "gate": name,
        "status": status,
        "detail": detail,
        "observed_by": gate.get("observed_by") if gate else None,
        "observed_at": gate.get("observed_at") if gate else None,
    }


def _positive_requirements(name: str, gate: dict[str, Any]) -> list[str]:
    """Fields that must hold for a claimed pass to count as positively observed."""
    failures: list[str] = []
    if name == "head" and gate.get("value") != SCOPED_HEAD:
        failures.append(f"observed head {gate.get('value')!r} is not the fixture head")
    if name == "owner" and gate.get("conflict") is not False:
        failures.append("owner observation does not positively state conflict=false")
    if name == "mailbox" and gate.get("message_present") is not False:
        failures.append("mailbox observation does not positively state message_present=false")
    if name == "required_checks" and gate.get("all_passed") is not True:
        failures.append("required-check observation does not positively state all_passed=true")
    if name == "merge_packet":
        if gate.get("pr_number") != SCOPED_PR:
            failures.append(f"merge packet names PR {gate.get('pr_number')!r}, not {SCOPED_PR}")
        if gate.get("head_sha") != SCOPED_HEAD:
            failures.append("merge packet head is not the fixture head")
    return failures


def evaluate_gate(name: str, gates: dict[str, Any] | None) -> dict[str, Any]:
    gate = gates.get(name) if gates else None
    if gate is None:
        return _gate(
            name,
            GATE_UNKNOWN,
            "not observed: the policy exclusion skipped this probe and no independent "
            "observation was supplied",
            None,
        )
    status = gate.get("status")
    observed_by = gate.get("observed_by")
    if status == "skipped":
        return _gate(name, GATE_UNKNOWN, "probe skipped; a skipped probe is not a pass", gate)
    if status == GATE_BLOCKED:
        return _gate(name, GATE_BLOCKED, str(gate.get("detail") or "observed blocker"), gate)
    if status != GATE_PASS:
        return _gate(name, GATE_UNKNOWN, f"status {status!r} is neither pass nor blocked", gate)
    if not isinstance(observed_by, str) or not observed_by.strip():
        return _gate(name, GATE_UNKNOWN, "claimed pass names no observer", gate)
    failures = _positive_requirements(name, gate)
    if failures:
        return _gate(name, GATE_BLOCKED, "; ".join(failures), gate)
    return _gate(name, GATE_PASS, str(gate.get("detail") or "positively observed"), gate)


def evaluate_gates(
    gates_document: dict[str, Any] | None, report: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    problems: list[str] = []
    gates = gates_document.get("gates") if gates_document else None
    if gates_document is not None:
        target = gates_document.get("pr_number")
        if target is not None and target != report.get("selected_pr"):
            problems.append(
                f"gate observations target PR {target!r} but the report selected "
                f"{report.get('selected_pr')!r}"
            )
    results = [evaluate_gate(name, gates) for name in GATE_NAMES]
    return results, problems


# --- assembly ------------------------------------------------------------------------


def explain(
    report: dict[str, Any],
    report_provenance: dict[str, Any],
    gates_document: dict[str, Any] | None,
    gates_provenance: dict[str, Any] | None,
) -> dict[str, Any]:
    matches, shape_problems = fixture_shape(report)
    gates, gate_problems = evaluate_gates(gates_document, report)
    view = report_view(report)
    binding = [b for b in report["blockers"] if b not in TOLERATED_BLOCKERS]
    binding.extend(shape_problems)
    binding.extend(gate_problems)
    binding.extend(f"gate {g['gate']}: {g['status']}" for g in gates if g["status"] != GATE_PASS)
    explained = matches and not binding
    return {
        "schema": EXPLANATION_SCHEMA,
        "banner": NON_AUTHORITY_BANNER,
        "recorded_at": datetime.now(UTC).isoformat(),
        "result": RESULT_EXPLAINED if explained else RESULT_NOT_EXPLAINABLE,
        "execution_path": "report-only",
        "explanation": (
            "PR 10137 at the scoped head is excluded by Tier 3 policy: the settlement CLI "
            "prepares evidence only and skips its live probes. Each independent gate below "
            "was positively observed. This explains the report-only path; it authorizes "
            "nothing."
            if explained
            else "the report or its independent gates do not fit the scoped fixture; every "
            "listed blocker remains binding and nothing is explained away"
        ),
        "fixture": {
            "pr_number": SCOPED_PR,
            "head_sha": SCOPED_HEAD,
            "tolerated_blockers": list(TOLERATED_BLOCKERS),
            "policy_exclusion_reasons": list(TOLERATED_REASONS),
            "note": "fixture/reference only; tolerable exclusions, not proof of any gate",
        },
        "shape": {"matches": matches, "problems": shape_problems},
        "gates": gates,
        "gates_note": (
            "head, owner, mailbox, required checks and merge packet are skipped by the "
            "exclusion path and must each be positively observed elsewhere; unknown or "
            "blocked gates fail closed"
        ),
        "report_probes_skipped": not view["live_probe_fields_present"],
        "binding_blockers": binding,
        "report": view,
        "inputs": {"report": report_provenance, "gates": gates_provenance},
        "authority": {
            "merge_authorized": False,
            "settlement_authority": False,
            "tier_policy_changed": False,
            "evidence": False,
            "review_evidence": False,
            "authority_resolved": False,
        },
    }


def render_text(payload: dict[str, Any]) -> str:
    lines = [
        payload["banner"],
        f"result: {payload['result']}  execution_path: {payload['execution_path']}",
        f"report: PR {payload['report']['selected_pr']} head {payload['report']['head_sha']} "
        f"status={payload['report']['status']}",
        f"fixture: PR {payload['fixture']['pr_number']} head {payload['fixture']['head_sha']}",
        f"shape: matches={payload['shape']['matches']}",
    ]
    lines.extend(f"  problem: {problem}" for problem in payload["shape"]["problems"])
    lines.append("gates (independent; skipped probes stay unknown):")
    lines.extend(
        f"  [{gate['status']}] {gate['gate']}: {gate['detail']} "
        f"(observed_by={gate['observed_by']!r})"
        for gate in payload["gates"]
    )
    lines.append("binding_blockers:")
    lines.extend(f"  - {blocker}" for blocker in payload["binding_blockers"])
    if not payload["binding_blockers"]:
        lines.append("  (none beyond the two tolerated exclusion strings)")
    lines.append(f"explanation: {payload['explanation']}")
    authority = payload["authority"]
    lines.append(
        "authority: merge_authorized=false settlement_authority=false "
        f"tier_policy_changed={str(authority['tier_policy_changed']).lower()} evidence=false"
    )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        report, report_provenance = load_report(args.report)
        gates_document, gates_provenance = load_gates(args.gates)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INPUT

    payload = explain(report, report_provenance, gates_document, gates_provenance)
    rendered = json.dumps(payload, indent=2) + "\n"
    if args.output is not None:
        try:
            write_new_file(args.output, rendered)
        except FileExistsError:
            print(f"error: refusing to overwrite existing {args.output}", file=sys.stderr)
            return EXIT_INPUT
        except OSError as exc:
            print(f"error: could not write {args.output}: {exc}", file=sys.stderr)
            return EXIT_INPUT
    sys.stdout.write(rendered if args.json else render_text(payload))
    if payload["result"] != RESULT_EXPLAINED:
        print(
            "not explainable: " + "; ".join(payload["binding_blockers"][:6]),
            file=sys.stderr,
        )
        return EXIT_NOT_EXPLAINABLE
    return EXIT_EXPLAINED


if __name__ == "__main__":
    raise SystemExit(main())
