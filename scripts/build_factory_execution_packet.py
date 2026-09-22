#!/usr/bin/env python3
"""Build a concise dispatch packet from explicit Factory execution sources.

The packet projects one selected feature out of the supplied bounded sources
(see ``scripts/factory_execution_sources.py``): the feature, exactly one next
action, every applicable grant and named budget with its source and supplied
consumed/remaining values, acceptance references, ownership, required and
denied reads, the requested / configured / observed route, and the four
lifecycle observations (UI delivery,
acknowledgment, actual start, accepted completion). Statements that apply to
other features and accumulated history are counted but not copied; statements
whose applicability is unknown are listed separately rather than dropped.

Values are reproduced, never invented: a missing balance, route or lifecycle
observation stays ``unknown``, several candidate next actions are flagged
instead of picked, and conflicting grants/owners are reported on both sides.
Sources are read only; provenance (path, sha256) is embedded so the originals
can be checked byte-for-byte afterwards. The packet is not authority.

Exit codes: 0 packet complete with no flags; 1 packet emitted with flags; 2
unusable input or refused output path.

Example::

    python scripts/build_factory_execution_packet.py \\
        --source mission.json --source operator.json \\
        --feature read-only-instruction-checker-and-dispatch-packet \\
        --format json --output packet.json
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

EXIT_COMPLETE = 0
EXIT_FLAGGED = 1
EXIT_INPUT = 2
PACKET_SCHEMA = "aragora-factory-execution-dispatch-packet/1"
LIFECYCLE_NOTE = (
    "Each lifecycle stage is an independent observation. Delivery does not imply "
    "acknowledgment, acknowledgment does not imply a running worker, and a start "
    "does not imply accepted completion. Unobserved stages remain unknown."
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="build_factory_execution_packet.py",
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
    parser.add_argument("--feature", required=True, help="selected feature id to project")
    parser.add_argument(
        "--next-action",
        default=None,
        metavar="SOURCE_ID:STATEMENT_ID",
        help="explicit next-action selection when several applicable actions are supplied",
    )
    parser.add_argument("--format", choices=("json", "text"), default="text")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        metavar="PATH",
        help="also write the JSON packet to a NEW file (existing files are never overwritten)",
    )
    return parser.parse_args(argv)


def _brief(statement: sources_model.Statement, *keys: str) -> dict[str, Any]:
    payload: dict[str, Any] = {key: statement.fields.get(key) for key in keys}
    payload["source"] = statement.reference.to_dict()
    return payload


def _selected_feature(projection: sources_model.Projection) -> dict[str, Any] | None:
    declared = [
        f
        for f in projection.candidates_of("feature")
        if f.fields.get("feature_id") == projection.feature_id
    ]
    if not declared:
        return None
    return {
        "feature_id": projection.feature_id,
        "titles": [f.fields.get("title") for f in declared if f.fields.get("title")],
        "sources": [f.reference.to_dict() for f in declared],
        "acceptance_refs": sorted(
            {str(ref) for f in declared for ref in (f.fields.get("acceptance") or [])}
        ),
    }


def _next_action(
    projection: sources_model.Projection, selected: str | None
) -> dict[str, Any] | None:
    candidates = projection.candidates_of("next_action")
    if selected is not None:
        chosen = [a for a in candidates if f"{a.source_id}:{a.id}" == selected]
        if len(chosen) != 1:
            return None
        payload = _brief(chosen[0], "text")
        payload["selection"] = "explicit --next-action"
        payload["applicability"] = chosen[0].applicability(projection.feature_id)
        return payload
    applicable = projection.applicable_of("next_action")
    if len(applicable) != 1:
        return None
    payload = _brief(applicable[0], "text")
    payload["selection"] = "sole applicable next_action statement"
    payload["applicability"] = sources_model.APPLICABLE
    return payload


def _budget(statement: sources_model.Statement) -> dict[str, Any]:
    limit, consumed, remaining = (statement.fields.get(k) for k in sources_model.BUDGET_FIELDS)
    payload = _brief(statement, "name", "authority", "unit")
    payload.update({"limit": limit, "consumed": consumed, "remaining": remaining})
    if remaining is not None:
        payload["balance_source"] = "supplied"
    elif limit is not None and consumed is not None:
        payload["remaining"] = limit - consumed
        payload["balance_source"] = "derived: supplied limit - supplied consumed"
    else:
        payload["balance_source"] = "unknown: not supplied and not derivable"
    return payload


def _routes(projection: sources_model.Projection) -> dict[str, Any]:
    routes: dict[str, Any] = {}
    for stage in sources_model.ROUTE_STAGES:
        group = [r for r in projection.applicable_of("route") if r.fields.get("stage") == stage]
        values = {json.dumps(r.fields.get("value"), sort_keys=True) for r in group}
        if not group:
            routes[stage] = {"status": "unknown", "value": None, "sources": []}
        elif len(values) == 1:
            routes[stage] = {
                "status": "supplied",
                "value": group[0].fields.get("value"),
                "sources": [r.reference.to_dict() for r in group],
            }
        else:
            routes[stage] = {
                "status": "conflicting",
                "value": None,
                "values": [r.fields.get("value") for r in group],
                "sources": [r.reference.to_dict() for r in group],
            }
    routes["note"] = (
        "requested and configured routes are not proof of the observed child route; "
        "an unknown observed route stays unknown"
    )
    return routes


def _lifecycle(projection: sources_model.Projection) -> dict[str, Any]:
    lifecycle: dict[str, Any] = {}
    for event in sources_model.LIFECYCLE_EVENTS:
        group = [s for s in projection.applicable_of("lifecycle") if s.fields.get("event") == event]
        if not group:
            lifecycle[event] = {"observed": False, "status": "unknown"}
            continue
        lifecycle[event] = {
            "observed": True,
            "observations": [_brief(s, "at", "observed_by", "detail") for s in group],
        }
    lifecycle["note"] = LIFECYCLE_NOTE
    return lifecycle


def _reads(projection: sources_model.Projection) -> dict[str, Any]:
    return {
        "required": [_brief(r, "path") for r in projection.applicable_of("read_required")],
        "denied": [_brief(d, "path") for d in projection.applicable_of("read_denied")],
        "note": (
            "required and denied reads are reproduced with their sources; a path on both "
            "sides is flagged contradictory_read and neither side is dropped"
        ),
    }


def _unresolved(projection: sources_model.Projection) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for s in projection.unknown:
        entry = s.to_dict()
        entry["applicability"] = sources_model.UNKNOWN
        out.append(entry)
    return out


def _excluded(projection: sources_model.Projection) -> dict[str, Any]:
    by_source: dict[str, dict[str, int]] = {}
    for s in projection.unrelated:
        by_source.setdefault(s.source_id, {"unrelated": 0, "history": 0})["unrelated"] += 1
    for s in projection.history:
        by_source.setdefault(s.source_id, {"unrelated": 0, "history": 0})["history"] += 1
    return {
        "unrelated": len(projection.unrelated),
        "history": len(projection.history),
        "by_source": by_source,
        "note": "excluded statements remain in their sources unchanged; only counts are shown",
    }


def build_packet(
    sources: list[sources_model.Source], feature_id: str, selected_next_action: str | None
) -> dict[str, Any]:
    projection = sources_model.project(sources, feature_id)
    diagnostics = sources_model.diagnose(projection, selected_next_action=selected_next_action)
    flags = sorted({d.code for d in diagnostics})
    return {
        "schema": PACKET_SCHEMA,
        "banner": sources_model.NON_AUTHORITY_BANNER,
        "built_at": datetime.now(UTC).isoformat(),
        "feature_id": feature_id,
        "selected_feature": _selected_feature(projection),
        "next_action": _next_action(projection, selected_next_action),
        "grants": [
            _brief(g, "subject", "value", "authority", "scope")
            for g in projection.applicable_of("grant")
        ],
        "denials": [
            _brief(d, "subject", "value", "authority") for d in projection.applicable_of("denial")
        ],
        "budgets": [_budget(b) for b in projection.applicable_of("budget")],
        "acceptance": [
            _brief(a, "assertion_id", "text") for a in projection.applicable_of("acceptance")
        ],
        "ownership": [
            _brief(o, "kind", "owner_session", "branch", "worktree", "lease_id")
            for o in projection.applicable_of("ownership")
        ],
        "reads": _reads(projection),
        "routes": _routes(projection),
        "lifecycle": _lifecycle(projection),
        "notes": [_brief(n, "text") for n in projection.applicable_of("note")],
        "unresolved_applicability": _unresolved(projection),
        "excluded": _excluded(projection),
        "flags": flags,
        "diagnostics": [d.to_dict() for d in diagnostics],
        "sources": [source.provenance() for source in sources],
        "authority_resolved": False,
        "sources_modified": False,
    }


def _cite(source: dict[str, Any]) -> str:
    pointer = f" ({source['ref']})" if source.get("ref") else ""
    return f"<- {source['source_id']}:{source['statement_id']}{pointer}"


def render_text(packet: dict[str, Any]) -> str:
    lines = [packet["banner"], f"feature: {packet['feature_id']}"]
    feature = packet["selected_feature"]
    if feature is None:
        lines.append("selected_feature: UNDECLARED in supplied sources")
    else:
        titles = "; ".join(feature["titles"]) or "(no title supplied)"
        cited = " ".join(_cite(s) for s in feature["sources"])
        lines.append(f"selected_feature: {titles} {cited}")
        lines.append(f"  acceptance_refs: {', '.join(feature['acceptance_refs']) or 'none'}")
    action = packet["next_action"]
    if action is None:
        lines.append("next_action: NONE SELECTED (see flags)")
    else:
        src = action["source"]
        lines.append(
            f"next_action: {action['text']} <- {src['source_id']}:{src['statement_id']}"
            f" [{action['selection']}; applicability={action['applicability']}]"
        )
    lines.append("grants:")
    for g in packet["grants"]:
        src = g["source"]
        lines.append(
            f"  - {g['subject']}={json.dumps(g['value'])} authority={g['authority'] or 'unknown'}"
            f" <- {src['source_id']}:{src['statement_id']}"
        )
    for d in packet["denials"]:
        src = d["source"]
        lines.append(
            f"  - DENIED {d['subject']} authority={d['authority'] or 'unknown'}"
            f" <- {src['source_id']}:{src['statement_id']}"
        )
    if not packet["grants"] and not packet["denials"]:
        lines.append("  (none applicable)")
    lines.append("budgets:")
    for b in packet["budgets"]:
        src = b["source"]
        lines.append(
            f"  - {b['name']}: limit={b['limit']} consumed={b['consumed']} "
            f"remaining={b['remaining']} ({b['balance_source']})"
            f" <- {src['source_id']}:{src['statement_id']}"
        )
    if not packet["budgets"]:
        lines.append("  (none applicable)")
    lines.append("acceptance:")
    for a in packet["acceptance"]:
        src = a["source"]
        lines.append(f"  - {a['assertion_id']} <- {src['source_id']}:{src['statement_id']}")
    if not packet["acceptance"]:
        lines.append("  (none applicable)")
    lines.append("ownership:")
    for o in packet["ownership"]:
        src = o["source"]
        lines.append(
            f"  - {o['kind'] or 'unspecified'} owner_session={o['owner_session']} "
            f"branch={o['branch']} <- {src['source_id']}:{src['statement_id']}"
        )
    if not packet["ownership"]:
        lines.append("  (none applicable)")
    lines.append("reads:")
    reads = packet["reads"]
    for label, entries in (("required", reads["required"]), ("DENIED", reads["denied"])):
        for r in entries:
            src = r["source"]
            pointer = f" ({src['ref']})" if src.get("ref") else ""
            lines.append(
                f"  - {label} {r['path']} <- {src['source_id']}:{src['statement_id']}{pointer}"
            )
    if not reads["required"] and not reads["denied"]:
        lines.append("  (none applicable)")
    routes = packet["routes"]
    lines.append(
        "routes: "
        + " ".join(
            f"{stage}={routes[stage]['status']}"
            + (
                f"({json.dumps(routes[stage]['value'])})"
                if routes[stage]["value"] is not None
                else ""
            )
            for stage in sources_model.ROUTE_STAGES
        )
    )
    for stage in sources_model.ROUTE_STAGES:
        route = routes[stage]
        # A conflicting stage carries one value per source; a supplied stage one shared value.
        values = route.get("values") or [route["value"]] * len(route["sources"])
        for value, source in zip(values, route["sources"], strict=True):
            lines.append(f"  - {stage}={json.dumps(value)} {_cite(source)}")
    lifecycle = packet["lifecycle"]
    lines.append(
        "lifecycle: "
        + " ".join(
            f"{event}={'observed' if lifecycle[event]['observed'] else 'unknown'}"
            for event in sources_model.LIFECYCLE_EVENTS
        )
    )
    for event in sources_model.LIFECYCLE_EVENTS:
        for observation in lifecycle[event].get("observations", []):
            detail = f" detail={observation['detail']}" if observation.get("detail") else ""
            lines.append(
                f"  - {event} at={observation['at']} observed_by={observation['observed_by']}"
                f"{detail} {_cite(observation['source'])}"
            )
    lines.append("notes:")
    for note in packet["notes"]:
        lines.append(f"  - {note['text']} {_cite(note['source'])}")
    if not packet["notes"]:
        lines.append("  (none applicable)")
    unresolved = packet["unresolved_applicability"]
    lines.append(f"unresolved_applicability: {len(unresolved)}")
    for s in unresolved:
        src = s["source"]
        lines.append(f"  - {s['type']} <- {src['source_id']}:{src['statement_id']}")
    excluded = packet["excluded"]
    lines.append(
        f"excluded: unrelated={excluded['unrelated']} history={excluded['history']} "
        "(not copied; sources unchanged)"
    )
    lines.append(f"flags: {', '.join(packet['flags']) or 'none'}")
    for d in packet["diagnostics"]:
        lines.append(f"  [{d['severity']}] {d['code']}: {d['message']}")
        for ref in d["references"]:
            pointer = f" ({ref['ref']})" if ref.get("ref") else ""
            lines.append(f"      <- {ref['source_id']}:{ref['statement_id']}{pointer}")
    lines.append("sources:")
    for source in packet["sources"]:
        lines.append(f"  - {source['source_id']} sha256={source['sha256']} path={source['path']}")
    lines.append("authority_resolved: false; sources_modified: false")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        sources = sources_model.load_sources(list(args.source))
    except sources_model.SourceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INPUT
    packet = build_packet(sources, args.feature, args.next_action)
    rendered_json = json.dumps(packet, indent=2, sort_keys=False) + "\n"
    if args.output is not None:
        try:
            sources_model.write_new_file(args.output, rendered_json)
        except FileExistsError:
            print(f"error: refusing to overwrite existing {args.output}", file=sys.stderr)
            return EXIT_INPUT
        except OSError as exc:
            print(f"error: cannot write {args.output}: {exc}", file=sys.stderr)
            return EXIT_INPUT
    sys.stdout.write(rendered_json if args.format == "json" else render_text(packet))
    return EXIT_FLAGGED if packet["flags"] else EXIT_COMPLETE


if __name__ == "__main__":
    raise SystemExit(main())
