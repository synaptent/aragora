#!/usr/bin/env python3
"""Bounded transport preflight and outer capture for one Factory execution command.

Before launching anything, the preflight resolves each eligibility gate from
explicit inputs only: instruction sources (grants, named budgets, ownership,
requested/configured routes; see ``scripts/factory_execution_sources.py``) and
a current-observation document (exact head, dissent, dispatch deadline). A
gate that is contradicted blocks; a gate that is not observed stays unknown
and also blocks. Restrictive statements whose applicability is unknown (a
denial, an exhausted budget, a foreign shared owner without a usable
``applies_to``) also leave their gate unknown, while grants of unknown
applicability authorize nothing. A configured route, when stated, must equal
the requested route and be authorized itself. A supplied deadline clock is
checked alongside the wrapper's own clock. Blocked commands never start a
child and never create a spending allowance. Known preservation conflicts
(the unchanged trusted collector deletes reviewer output in ``finally``) and
deadline enforcement that would require the wrapper to terminate a process
are refused explicitly.

Eligible commands run once, with their original stdout/stderr bytes written to
fresh files from startup. The receipt written afterwards is NON-EVIDENCE: it
records requested, configured and observed child routes separately (unknown
when unobserved), the exact head, the allowance source, named budget context,
deadline and result class. Success plus an observed matching route is the only
accepted outcome; a mismatched or unobserved route is never promoted to
authorized execution.

Exit codes: 0 accepted (success with observed matching route); 1 executed but
not accepted (partial output, timeout, transport failure, unobserved or
mismatched route); 2 unusable input; 3 blocked by preflight, no child launched.

Example::

    python scripts/factory_execution_preflight.py \\
        --source mission.json --feature <feature-id> --session <worker-session> \\
        --expected-head <sha> --observations current.json \\
        --receipt-dir .aragora/factory-execution/receipts \\
        -- python tests/scripts/factory_execution_synthetic_child.py --exit 0
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import factory_execution_receipts as receipts
import factory_execution_sources as sources_model

EXIT_ACCEPTED = 0
EXIT_NOT_ACCEPTED = 1
EXIT_INPUT = 2
EXIT_BLOCKED = 3

OBSERVATIONS_SCHEMA = "aragora-factory-execution-observations/1"
GATE_PASS = "pass"
GATE_BLOCKED = "blocked"
GATE_UNKNOWN = "unknown"

DEADLINE_MODE_OBSERVE = "observe"
DEADLINE_MODE_TERMINATE = "terminate"

ROUTE_GRANT_SUBJECT = "child_route"
ALLOWANCE_GRANT_SUBJECT = "execution_allowance"
SHARED_OWNERSHIP_KIND = "shared"

# Command shapes that reach the unchanged trusted collector. Its cleanup runs in
# ``finally`` blocks, so no outer capture, TMPDIR relocation, polling or
# interception preserves the scratch it deletes; see
# docs/specs/factory-execution-retention-tier4-proposal.md. This is a known-route
# detector over argv tokens: script path, ``-m`` module (separate or attached)
# and CLI subcommand forms. Routes that hide the collector behind ``-c``, a
# shell wrapper or an import are outside it, as are argparse prefix
# abbreviations of the unsafe deadline flag.
KNOWN_DESTRUCTIVE_BASENAMES = frozenset({"collect_quorum_evidence.py"})
KNOWN_DESTRUCTIVE_MODULES = frozenset({"collect_quorum_evidence"})
KNOWN_DESTRUCTIVE_SUBCOMMANDS = (("review-queue", "collect-evidence"),)
UNSAFE_DEADLINE_FLAGS = frozenset({"--overall-timeout"})

PRESERVATION_EXPLANATION = (
    "the unchanged trusted collector unlinks reviewer output, MCP config and lint bodies "
    "inside finally blocks; outer capture, TMPDIR relocation, polling and interception "
    "do not preserve that scratch, and live collection is outside this charter. A separate "
    "Tier-4 retention proposal exists and is NOT approved or implemented."
)
TERMINATION_EXPLANATION = (
    "the wrapper cannot impose a hard deadline without killing or signalling the child, "
    "which this charter forbids; use --deadline-mode observe with a naturally terminating "
    "child, or obtain a separate approval for termination"
)


class InputError(ValueError):
    """The preflight cannot evaluate its gates from the supplied inputs."""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="factory_execution_preflight.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--source",
        action="append",
        default=[],
        type=Path,
        metavar="PATH",
        help="explicit instruction source JSON (repeatable; grants/budgets/ownership/routes)",
    )
    parser.add_argument("--feature", required=True, help="selected feature id")
    parser.add_argument("--session", required=True, help="actual worker session id running this")
    parser.add_argument(
        "--expected-head",
        required=True,
        metavar="SHA",
        help="exact head the dispatch was prepared for (compared with the observed head)",
    )
    parser.add_argument(
        "--observations",
        type=Path,
        default=None,
        metavar="PATH",
        help="current observation JSON (head, dissent, dispatch deadline); omit => unknown",
    )
    parser.add_argument(
        "--receipt-dir",
        required=True,
        type=Path,
        metavar="DIR",
        help="root under which a NEW per-run directory is created for receipt and raw bytes",
    )
    parser.add_argument(
        "--deadline-seconds",
        type=float,
        default=None,
        help="command deadline; with --deadline-mode observe an overrun is recorded, not enforced",
    )
    parser.add_argument(
        "--deadline-mode",
        choices=(DEADLINE_MODE_OBSERVE, DEADLINE_MODE_TERMINATE),
        default=DEADLINE_MODE_OBSERVE,
        help="'observe' records overruns; 'terminate' is refused (no kill/signal under charter)",
    )
    parser.add_argument(
        "--cwd", type=Path, default=None, help="working directory for the child (default: current)"
    )
    parser.add_argument("--json", action="store_true", help="print the receipt JSON on stdout")
    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="command to run after '--' when every gate passes",
    )
    return parser.parse_args(argv)


# --- observations --------------------------------------------------------------


def load_observations(path: Path | None) -> tuple[dict[str, Any], dict[str, Any] | None]:
    if path is None:
        return {}, None
    try:
        raw = path.read_bytes()
        document = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InputError(f"observations {path} unreadable: {exc}") from exc
    if not isinstance(document, dict) or document.get("schema") != OBSERVATIONS_SCHEMA:
        raise InputError(f"observations {path}: schema must be {OBSERVATIONS_SCHEMA!r}")
    observations = document.get("observations")
    if not isinstance(observations, dict):
        raise InputError(f"observations {path}: 'observations' must be an object")
    provenance = {
        "path": str(path),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "observed_keys": sorted(observations),
    }
    return observations, provenance


def _parse_iso(value: Any, *, what: str) -> datetime:
    if not isinstance(value, str):
        raise InputError(f"{what} must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InputError(f"{what} is not ISO-8601: {value!r}") from exc
    if parsed.tzinfo is None:
        raise InputError(f"{what} must carry a timezone: {value!r}")
    return parsed


# --- gates -----------------------------------------------------------------------


def _gate(
    name: str, status: str, detail: str, *, references: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {"gate": name, "status": status, "detail": detail, "references": references or []}


def _unknown_applicability_gate(
    name: str, what: str, statements: list[sources_model.Statement]
) -> dict[str, Any]:
    """Gate result for restrictive statements whose applicability is unknown.

    A statement without a usable ``applies_to`` may or may not apply to the
    selected feature. A grant in that bucket authorizes nothing, and a
    restriction in it cannot be ignored either, so the gate stays unknown.
    """
    return _gate(
        name,
        GATE_UNKNOWN,
        f"{what} with unknown applicability was supplied; applicability was not assumed "
        "either way, so the gate cannot pass",
        references=[s.reference.to_dict() for s in statements],
    )


def _unknown_denials(projection: sources_model.Projection, subject: str) -> list:
    return [d for d in projection.unknown_of("denial") if d.fields.get("subject") == subject]


def gate_head(expected: str, observations: dict[str, Any]) -> dict[str, Any]:
    observed = observations.get("head")
    if not isinstance(observed, dict) or not isinstance(observed.get("value"), str):
        return _gate("head", GATE_UNKNOWN, "no current head observation supplied")
    if observed["value"] != expected:
        return _gate(
            "head",
            GATE_BLOCKED,
            f"head drift: expected {expected}, observed {observed['value']} "
            f"(observed_by={observed.get('observed_by')})",
        )
    return _gate(
        "head",
        GATE_PASS,
        f"observed head equals expected {expected} (observed_by={observed.get('observed_by')})",
    )


def gate_dissent(observations: dict[str, Any]) -> dict[str, Any]:
    observed = observations.get("dissent")
    if not isinstance(observed, dict) or not isinstance(observed.get("unresolved"), bool):
        return _gate("dissent", GATE_UNKNOWN, "no dissent observation supplied")
    if observed["unresolved"]:
        return _gate(
            "dissent",
            GATE_BLOCKED,
            f"unresolved dissent observed (observed_by={observed.get('observed_by')})",
        )
    return _gate(
        "dissent",
        GATE_PASS,
        f"no unresolved dissent observed (observed_by={observed.get('observed_by')})",
    )


def gate_ownership(
    projection: sources_model.Projection,
    diagnostics: list[sources_model.Diagnostic],
    session: str,
) -> dict[str, Any]:
    conflicts = [d for d in diagnostics if d.code == "ownership_conflict"]
    if conflicts:
        return _gate(
            "ownership",
            GATE_BLOCKED,
            "; ".join(d.message for d in conflicts),
            references=[r.to_dict() for d in conflicts for r in d.references],
        )
    owners = projection.applicable_of("ownership")
    shared = [o for o in owners if o.fields.get("kind") == SHARED_OWNERSHIP_KIND]
    foreign = [o for o in shared if o.fields.get("owner_session") != session]
    if foreign:
        return _gate(
            "ownership",
            GATE_BLOCKED,
            f"shared ownership names a different session than {session!r}",
            references=[o.reference.to_dict() for o in foreign],
        )
    unknown_foreign = [
        o
        for o in projection.unknown_of("ownership")
        if o.fields.get("kind") == SHARED_OWNERSHIP_KIND
        and o.fields.get("owner_session") != session
    ]
    if unknown_foreign:
        return _unknown_applicability_gate(
            "ownership", "a shared ownership statement naming another session", unknown_foreign
        )
    if not shared:
        detail = "no shared (canonical) ownership statement applies; " + (
            "local custody is not shared-owner exclusion proof"
            if owners
            else "no ownership statement applies"
        )
        return _gate(
            "ownership",
            GATE_UNKNOWN,
            detail,
            references=[o.reference.to_dict() for o in owners],
        )
    return _gate(
        "ownership",
        GATE_PASS,
        f"shared ownership names this session {session!r}",
        references=[o.reference.to_dict() for o in shared],
    )


def _stage_route(projection: sources_model.Projection, stage: str) -> dict[str, Any]:
    group = [r for r in projection.applicable_of("route") if r.fields.get("stage") == stage]
    values = {json.dumps(r.fields.get("value"), sort_keys=True) for r in group}
    if not group:
        return {"status": "unknown", "value": None, "sources": []}
    if len(values) > 1:
        return {
            "status": "conflicting",
            "value": None,
            "values": [r.fields.get("value") for r in group],
            "sources": [r.reference.to_dict() for r in group],
        }
    return {
        "status": "supplied",
        "value": group[0].fields.get("value"),
        "sources": [r.reference.to_dict() for r in group],
    }


def _authorized_grants(projection: sources_model.Projection, subject: str) -> tuple[list, list]:
    """Applicable grants for ``subject`` split into (with authority, without)."""
    grants = [g for g in projection.applicable_of("grant") if g.fields.get("subject") == subject]
    with_authority = [g for g in grants if g.fields.get("authority")]
    without = [g for g in grants if not g.fields.get("authority")]
    return with_authority, without


def gate_route(
    projection: sources_model.Projection,
    diagnostics: list[sources_model.Diagnostic],
    requested: dict[str, Any],
    configured: dict[str, Any],
) -> dict[str, Any]:
    if requested["status"] == "conflicting":
        return _gate(
            "route",
            GATE_BLOCKED,
            "requested route is stated with different values; none is chosen",
            references=list(requested.get("sources", [])),
        )
    if configured["status"] == "conflicting":
        return _gate(
            "route",
            GATE_BLOCKED,
            "configured route is stated with different values; no route is chosen and no "
            "fallback is inferred",
            references=list(configured.get("sources", [])),
        )
    route_conflicts = [d for d in diagnostics if d.code == "route_conflict"]
    if route_conflicts:
        return _gate(
            "route",
            GATE_BLOCKED,
            "; ".join(d.message for d in route_conflicts) + "; none is chosen",
            references=[r.to_dict() for d in route_conflicts for r in d.references],
        )
    if requested["status"] != "supplied" or not isinstance(requested["value"], str):
        return _gate("route", GATE_UNKNOWN, "no requested route statement applies")
    denials = [
        d
        for d in projection.applicable_of("denial")
        if d.fields.get("subject") == ROUTE_GRANT_SUBJECT
    ]
    if denials:
        return _gate(
            "route",
            GATE_BLOCKED,
            f"{ROUTE_GRANT_SUBJECT} is denied by an applicable statement",
            references=[d.reference.to_dict() for d in denials],
        )
    unknown_denials = _unknown_denials(projection, ROUTE_GRANT_SUBJECT)
    if unknown_denials:
        return _unknown_applicability_gate(
            "route", f"a denial of {ROUTE_GRANT_SUBJECT}", unknown_denials
        )
    with_authority, without = _authorized_grants(projection, ROUTE_GRANT_SUBJECT)
    if not with_authority:
        detail = (
            "route grant names no issuing authority; treated as unknown"
            if without
            else f"no applicable {ROUTE_GRANT_SUBJECT} grant authorizes any route"
        )
        return _gate(
            "route", GATE_UNKNOWN, detail, references=[g.reference.to_dict() for g in without]
        )
    grant_values = {json.dumps(g.fields.get("value"), sort_keys=True) for g in with_authority}
    if len(grant_values) > 1:
        return _gate(
            "route",
            GATE_BLOCKED,
            f"applicable {ROUTE_GRANT_SUBJECT} grants disagree on value; they are not unioned "
            "into permission and no winner is chosen",
            references=[g.reference.to_dict() for g in with_authority],
        )
    authorized: list[str] = []
    for grant in with_authority:
        value = grant.fields.get("value")
        if isinstance(value, str):
            authorized.append(value)
        elif isinstance(value, list):
            authorized.extend(str(v) for v in value)
    if requested["value"] not in authorized:
        return _gate(
            "route",
            GATE_BLOCKED,
            f"requested route {requested['value']!r} is not among authorized routes "
            f"{sorted(set(authorized))}; no fallback route is substituted",
            references=[g.reference.to_dict() for g in with_authority],
        )
    grant_refs = [g.reference.to_dict() for g in with_authority]
    if configured["status"] == "supplied":
        configured_value = configured["value"]
        stage_refs = list(requested.get("sources", [])) + list(configured.get("sources", []))
        if configured_value not in authorized:
            return _gate(
                "route",
                GATE_BLOCKED,
                f"configured route {configured_value!r} is not among authorized routes "
                f"{sorted(set(authorized))}; no route is chosen and no fallback is inferred",
                references=stage_refs + grant_refs,
            )
        if configured_value != requested["value"]:
            return _gate(
                "route",
                GATE_BLOCKED,
                f"configured route {configured_value!r} differs from requested route "
                f"{requested['value']!r}; no route is chosen and no fallback is inferred",
                references=stage_refs,
            )
        configured_note = "configured route equals the requested route"
    else:
        configured_note = "configured route is not stated (requested-only check)"
    return _gate(
        "route",
        GATE_PASS,
        f"requested route {requested['value']!r} is authorized by a source-backed grant; "
        f"{configured_note}",
        references=grant_refs,
    )


def gate_allowance(projection: sources_model.Projection) -> tuple[dict[str, Any], dict[str, Any]]:
    denials = [
        d
        for d in projection.applicable_of("denial")
        if d.fields.get("subject") == ALLOWANCE_GRANT_SUBJECT
    ]
    with_authority, without = _authorized_grants(projection, ALLOWANCE_GRANT_SUBJECT)
    allowance: dict[str, Any] = {
        "status": "unknown",
        "source": None,
        "authority": None,
        "value": None,
        "note": "an allowance is reproduced from a supplied grant only; none is created here",
    }
    if denials:
        gate = _gate(
            "allowance",
            GATE_BLOCKED,
            f"{ALLOWANCE_GRANT_SUBJECT} is denied by an applicable statement",
            references=[d.reference.to_dict() for d in denials],
        )
        allowance["status"] = "denied"
        return gate, allowance
    unknown_denials = _unknown_denials(projection, ALLOWANCE_GRANT_SUBJECT)
    if unknown_denials:
        gate = _unknown_applicability_gate(
            "allowance", f"a denial of {ALLOWANCE_GRANT_SUBJECT}", unknown_denials
        )
        return gate, allowance
    if not with_authority:
        detail = (
            "allowance grant names no issuing authority; treated as unknown"
            if without
            else f"no applicable {ALLOWANCE_GRANT_SUBJECT} grant was supplied"
        )
        gate = _gate(
            "allowance", GATE_UNKNOWN, detail, references=[g.reference.to_dict() for g in without]
        )
        return gate, allowance
    if len(with_authority) > 1:
        values = {json.dumps(g.fields.get("value"), sort_keys=True) for g in with_authority}
        if len(values) > 1:
            gate = _gate(
                "allowance",
                GATE_BLOCKED,
                "allowance grants disagree; none is chosen",
                references=[g.reference.to_dict() for g in with_authority],
            )
            allowance["status"] = "conflicting"
            return gate, allowance
    grant = with_authority[0]
    allowance.update(
        {
            "source": grant.reference.to_dict(),
            "authority": grant.fields.get("authority"),
            "value": grant.fields.get("value"),
        }
    )
    if not sources_model.usable_grant_value(grant.fields):
        gate = _gate(
            "allowance",
            GATE_UNKNOWN,
            f"{ALLOWANCE_GRANT_SUBJECT} grant states no usable value; the allowance stays "
            "unknown and none is invented",
            references=[grant.reference.to_dict()],
        )
        return gate, allowance
    allowance["status"] = "supplied"
    gate = _gate(
        "allowance",
        GATE_PASS,
        f"allowance supplied by {grant.fields.get('authority')!r}",
        references=[grant.reference.to_dict()],
    )
    return gate, allowance


def _budget_view(statement: sources_model.Statement) -> dict[str, Any]:
    limit, consumed, remaining = (statement.fields.get(k) for k in sources_model.BUDGET_FIELDS)
    view: dict[str, Any] = {
        "name": statement.fields.get("name"),
        "authority": statement.fields.get("authority"),
        "unit": statement.fields.get("unit"),
        "limit": limit,
        "consumed": consumed,
        "remaining": remaining,
        "source": statement.reference.to_dict(),
    }
    if remaining is not None:
        view["balance_source"] = "supplied"
    elif limit is not None and consumed is not None:
        view["remaining"] = limit - consumed
        view["balance_source"] = "derived: supplied limit - supplied consumed"
    else:
        view["balance_source"] = "unknown: not supplied and not derivable"
    return view


def _budget_passes(view: dict[str, Any]) -> bool:
    """True only when a budget, taken alone, would let the budgets gate pass."""
    remaining = view["remaining"]
    return (
        bool(view["name"]) and bool(view["authority"]) and remaining is not None and remaining > 0
    )


def gate_budgets(
    projection: sources_model.Projection, diagnostics: list[sources_model.Diagnostic]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    views = [_budget_view(b) for b in projection.applicable_of("budget")]
    conflicts = [d for d in diagnostics if d.code == "conflicting_budget"]
    if conflicts:
        gate = _gate(
            "budgets",
            GATE_BLOCKED,
            "; ".join(d.message for d in conflicts),
            references=[r.to_dict() for d in conflicts for r in d.references],
        )
        return gate, views
    if not views:
        return _gate("budgets", GATE_UNKNOWN, "no applicable named budget was supplied"), views
    unnamed = [v for v in views if not v["name"]]
    if unnamed:
        gate = _gate(
            "budgets",
            GATE_UNKNOWN,
            "an applicable budget has no name",
            references=[v["source"] for v in unnamed],
        )
        return gate, views
    unauthorized = [v for v in views if not v["authority"]]
    if unauthorized:
        gate = _gate(
            "budgets",
            GATE_UNKNOWN,
            "a named budget names no issuing authority; its balance is not trusted",
            references=[v["source"] for v in unauthorized],
        )
        return gate, views
    unknown = [v for v in views if v["remaining"] is None]
    if unknown:
        gate = _gate(
            "budgets",
            GATE_UNKNOWN,
            "remaining balance unknown for: " + ", ".join(v["name"] for v in unknown),
            references=[v["source"] for v in unknown],
        )
        return gate, views
    exhausted = [v for v in views if v["remaining"] <= 0]
    if exhausted:
        gate = _gate(
            "budgets",
            GATE_BLOCKED,
            "exhausted: "
            + ", ".join(f"{v['name']} (remaining={v['remaining']})" for v in exhausted)
            + "; no refund or fallback spending is invented",
            references=[v["source"] for v in exhausted],
        )
        return gate, views
    unknown_restrictive = [
        b for b in projection.unknown_of("budget") if not _budget_passes(_budget_view(b))
    ]
    if unknown_restrictive:
        gate = _unknown_applicability_gate(
            "budgets", "a named budget that would not pass this gate", unknown_restrictive
        )
        return gate, views
    gate = _gate(
        "budgets",
        GATE_PASS,
        "every applicable named budget has remaining > 0: "
        + ", ".join(f"{v['name']}={v['remaining']}" for v in views),
        references=[v["source"] for v in views],
    )
    return gate, views


def gate_dispatch_deadline(observations: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    observed = observations.get("deadline")
    view: dict[str, Any] = {
        "expires_at": None,
        "now": None,
        "now_source": None,
        "expired": None,
        "clocks": [],
    }
    if not isinstance(observed, dict) or observed.get("expires_at") is None:
        return _gate("dispatch_deadline", GATE_UNKNOWN, "no dispatch deadline observation"), view
    expires_at = _parse_iso(observed.get("expires_at"), what="deadline.expires_at")
    # A supplied clock is an observation, not a substitute for the wrapper's own
    # clock: a stale observation must not revive an expired deadline, so both are
    # evaluated and either one expiring blocks.
    clocks: list[tuple[str, datetime]] = []
    if observed.get("now") is not None:
        clocks.append(
            ("supplied observation clock", _parse_iso(observed.get("now"), what="deadline.now"))
        )
    clocks.append(("wrapper clock", datetime.now(UTC)))
    readings = [
        {"source": source, "now": now.isoformat(), "expired": now >= expires_at}
        for source, now in clocks
    ]
    primary = readings[0]
    view.update(
        {
            "expires_at": expires_at.isoformat(),
            "now": primary["now"],
            "now_source": primary["source"],
            "expired": any(r["expired"] for r in readings),
            "clocks": readings,
        }
    )
    expired = [r for r in readings if r["expired"]]
    if expired:
        gate = _gate(
            "dispatch_deadline",
            GATE_BLOCKED,
            f"dispatch deadline {view['expires_at']} already passed on "
            + "; ".join(f"{r['source']} at {r['now']}" for r in expired),
        )
        return gate, view
    gate = _gate(
        "dispatch_deadline",
        GATE_PASS,
        f"dispatch deadline {view['expires_at']} not yet reached on "
        + "; ".join(f"{r['source']} at {r['now']}" for r in readings),
    )
    return gate, view


def gate_command_deadline(
    deadline_seconds: float | None, mode: str, command: list[str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    view = {
        "seconds": deadline_seconds,
        "mode": mode,
        "enforcement": "none: overrun is observed after natural exit; no signal is sent",
        "exceeded": None,
    }
    if mode == DEADLINE_MODE_TERMINATE:
        view["enforcement"] = "refused"
        return _gate("command_deadline", GATE_BLOCKED, TERMINATION_EXPLANATION), view
    unsafe = unsafe_deadline_flags(command)
    if unsafe:
        view["enforcement"] = "refused"
        gate = _gate(
            "command_deadline",
            GATE_BLOCKED,
            f"command carries {unsafe}: that path terminates straggler workers (killpg) "
            "inside trusted code and cannot be supported without prohibited termination",
        )
        return gate, view
    if deadline_seconds is not None and deadline_seconds <= 0:
        return _gate("command_deadline", GATE_BLOCKED, "deadline must be positive"), view
    return _gate("command_deadline", GATE_PASS, "observe-only deadline handling"), view


def unsafe_deadline_flags(command: list[str]) -> list[str]:
    """Return argv tokens that carry an unsafe deadline flag, bare or ``--flag=value``."""
    return sorted(
        token
        for token in command
        if any(token == flag or token.startswith(f"{flag}=") for flag in UNSAFE_DEADLINE_FLAGS)
    )


def _module_argument(command: list[str], index: int) -> str | None:
    """Return the module named by ``-m`` at ``index`` (``-m mod`` or ``-mmod``), if any."""
    token = command[index]
    if token == "-m":
        return command[index + 1] if index + 1 < len(command) else None
    if token.startswith("-m") and not token.startswith("--"):
        return token[2:] or None
    return None


def known_destructive_route(command: list[str]) -> str | None:
    for token in command:
        if os.path.basename(token) in KNOWN_DESTRUCTIVE_BASENAMES:
            return f"command invokes trusted collector {os.path.basename(token)}"
    for index in range(len(command)):
        module = _module_argument(command, index)
        if module is not None and module.rpartition(".")[2] in KNOWN_DESTRUCTIVE_MODULES:
            return f"command invokes trusted collector module {module}"
    for first, second in KNOWN_DESTRUCTIVE_SUBCOMMANDS:
        for index in range(len(command) - 1):
            if command[index] == first and command[index + 1] == second:
                return f"command invokes trusted collector subcommand {first} {second}"
    return None


def gate_preservation(command: list[str]) -> dict[str, Any]:
    if not command:
        return _gate("preservation", GATE_BLOCKED, "no command supplied after '--'")
    reason = known_destructive_route(command)
    if reason is not None:
        return _gate("preservation", GATE_BLOCKED, f"{reason}: {PRESERVATION_EXPLANATION}")
    return _gate(
        "preservation",
        GATE_PASS,
        "command is not a known destructive trusted route; the wrapper still guarantees "
        "retention only of what it captures itself (stdout/stderr and receipt)",
    )


# --- main ----------------------------------------------------------------------


def evaluate(args: argparse.Namespace, command: list[str]) -> receipts.Receipt:
    sources = sources_model.load_sources(list(args.source))
    projection = sources_model.project(sources, args.feature)
    diagnostics = sources_model.diagnose(projection)
    observations, observations_provenance = load_observations(args.observations)

    requested = _stage_route(projection, "requested")
    configured = _stage_route(projection, "configured")
    allowance_gate, allowance = gate_allowance(projection)
    budgets_gate, budgets = gate_budgets(projection, diagnostics)
    dispatch_gate, dispatch_deadline = gate_dispatch_deadline(observations)
    command_gate, command_deadline = gate_command_deadline(
        args.deadline_seconds, args.deadline_mode, command
    )
    gates = [
        gate_head(args.expected_head, observations),
        gate_dissent(observations),
        gate_ownership(projection, diagnostics, args.session),
        gate_route(projection, diagnostics, requested, configured),
        allowance_gate,
        budgets_gate,
        dispatch_gate,
        command_gate,
        gate_preservation(command),
    ]
    blocked = [f"{g['gate']}:{g['status']}" for g in gates if g["status"] != GATE_PASS]
    receipt_dir = receipts.new_receipt_dir(args.receipt_dir)
    return receipts.Receipt(
        session=args.session,
        feature_id=args.feature,
        expected_head=args.expected_head,
        command=command,
        cwd=str(args.cwd) if args.cwd is not None else None,
        gates=gates,
        eligible=not blocked,
        blocked_reasons=blocked,
        routes={
            "requested": requested,
            "configured": configured,
            "observed": {"status": receipts.ROUTE_UNKNOWN, "value": None, "source": None},
            "verdict": receipts.ROUTE_UNKNOWN,
            "note": (
                "requested and configured routes come from supplied sources; the observed "
                "route comes only from the child's own report and stays unknown otherwise. "
                "No fallback route and no account/provider isolation is inferred."
            ),
        },
        allowance=allowance,
        budgets=budgets,
        dispatch_deadline=dispatch_deadline,
        command_deadline=command_deadline,
        sources=[s.provenance() for s in sources],
        observations_provenance=observations_provenance,
        receipt_dir=receipt_dir,
        child=receipts.unlaunched_child(),
        outputs={"stdout": None, "stderr": None, "note": "no child launched; nothing captured"},
    )


def execute(receipt: receipts.Receipt, args: argparse.Namespace, command: list[str]) -> None:
    capture = receipts.run_captured(
        command,
        receipt_dir=receipt.receipt_dir,
        cwd=args.cwd,
        env=receipts.default_child_env(),
    )
    result, reason = receipts.classify_result(capture, args.deadline_seconds)
    observed = receipts.read_route_observation(capture.route_observation_path)
    requested_value = receipt.routes["requested"].get("value")
    verdict = receipts.route_verdict(
        requested_value if isinstance(requested_value, str) else None, observed
    )
    receipt.result = result
    receipt.result_reason = reason
    receipt.child = receipts.child_summary(capture)
    receipt.outputs = capture.output_refs()
    receipt.routes["observed"] = observed
    receipt.routes["verdict"] = verdict
    receipt.command_deadline["exceeded"] = result == receipts.RESULT_TIMEOUT
    receipt.accepted_as_authorized_execution = (
        result == receipts.RESULT_SUCCESS and verdict == receipts.ROUTE_MATCH
    )
    if result == receipts.RESULT_SUCCESS and verdict != receipts.ROUTE_MATCH:
        receipt.result_reason += (
            f"; child route verdict {verdict}: not accepted as authorized execution"
        )


def render_text(payload: dict[str, Any]) -> str:
    lines = [
        payload["banner"],
        f"receipt: {payload['receipt_dir']}/receipt.json",
        f"feature: {payload['feature_id']}  session: {payload['session']}",
        f"expected_head: {payload['expected_head']}",
        f"eligible: {payload['eligible']}  result: {payload['result']}  "
        f"accepted_as_authorized_execution: {payload['accepted_as_authorized_execution']}",
        f"result_reason: {payload['result_reason']}",
        "gates:",
    ]
    for gate in payload["gates"]:
        lines.append(f"  [{gate['status']}] {gate['gate']}: {gate['detail']}")
    routes = payload["routes"]
    lines.append(
        "routes: "
        f"requested={routes['requested']['status']}({json.dumps(routes['requested']['value'])}) "
        f"configured={routes['configured']['status']}"
        f"({json.dumps(routes['configured']['value'])}) "
        f"observed={routes['observed']['status']}({json.dumps(routes['observed']['value'])}) "
        f"verdict={routes['verdict']}"
    )
    allowance = payload["allowance"]
    lines.append(f"allowance: {allowance['status']} authority={allowance['authority']!r}")
    for budget in payload["budgets"]:
        lines.append(
            f"budget: {budget['name']} remaining={budget['remaining']} ({budget['balance_source']})"
        )
    clocks = " ".join(
        f"{c['source'].replace(' ', '_')}={c['now']}({'expired' if c['expired'] else 'ok'})"
        for c in payload["dispatch_deadline"].get("clocks", [])
    )
    lines.append(
        f"deadline: dispatch expires_at={payload['dispatch_deadline']['expires_at']} "
        f"{clocks + ' ' if clocks else ''}"
        f"command seconds={payload['command_deadline']['seconds']} "
        f"mode={payload['command_deadline']['mode']} "
        f"exceeded={payload['command_deadline']['exceeded']}"
    )
    child = payload["child"]
    lines.append(f"child: launched={child['launched']} returncode={child['returncode']}")
    for name in ("stdout", "stderr"):
        ref = payload["outputs"].get(name)
        if isinstance(ref, dict):
            lines.append(f"{name}: {ref['path']} ({ref['bytes']} bytes, sha256 {ref['sha256']})")
    lines.append("evidence: false; authority_resolved: false")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    # The child receives the receipt dir through its environment and may run
    # in another working directory, so both paths must be absolute before launch.
    args.receipt_dir = Path(os.path.abspath(args.receipt_dir))
    if args.cwd is not None:
        args.cwd = Path(os.path.abspath(args.cwd))
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    try:
        receipt = evaluate(args, command)
    except (sources_model.SourceError, InputError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INPUT

    if receipt.eligible:
        execute(receipt, args, command)

    receipt_path = receipts.write_receipt(receipt)
    payload = receipt.to_dict()
    sys.stdout.write(json.dumps(payload, indent=2) + "\n" if args.json else render_text(payload))
    if not receipt.eligible:
        print(f"blocked: {', '.join(receipt.blocked_reasons)} ({receipt_path})", file=sys.stderr)
        return EXIT_BLOCKED
    return EXIT_ACCEPTED if receipt.accepted_as_authorized_execution else EXIT_NOT_ACCEPTED


if __name__ == "__main__":
    raise SystemExit(main())
