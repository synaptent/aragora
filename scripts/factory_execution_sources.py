#!/usr/bin/env python3
"""Bounded instruction-source model shared by the Factory execution diagnostics.

Sources are explicit JSON documents whose statements already carry their
applicability, provenance and authority fields. Nothing here parses prose,
infers a grant from history, decides between contradictory statements or
computes a lifecycle transition. The loader validates shape, the projection
partitions statements into applicable / unknown / unrelated for one selected
feature, and the diagnostics list contradictions and gaps with references to
both sides. Callers that need a decision must obtain it from the source
owner, not from this module.

Source document shape::

    {
      "schema": "aragora-factory-execution-source/1",
      "source_id": "mission-agents",
      "origin": "/path/or/description (provenance only)",
      "statements": [
        {"id": "s1", "type": "grant", "subject": "route", "value": "...",
         "authority": "operator", "applies_to": ["feature-id"], "ref": "AGENTS.md:12"},
        ...
      ]
    }

``applies_to`` is a list of feature ids or ``"*"``; a missing or ``"unknown"``
value is reported as unknown applicability rather than dropped.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = "aragora-factory-execution-source/1"

STATEMENT_TYPES = frozenset(
    {
        "feature",
        "next_action",
        "grant",
        "denial",
        "budget",
        "read_required",
        "read_denied",
        "acceptance",
        "ownership",
        "route",
        "lifecycle",
        "history",
        "note",
    }
)
AUTHORITY_BEARING_TYPES = frozenset({"grant", "denial", "budget"})
ROUTE_STAGES = ("requested", "configured", "observed")
LIFECYCLE_EVENTS = ("delivered", "acknowledged", "started", "accepted_completion")
BUDGET_FIELDS = ("limit", "consumed", "remaining")

APPLICABLE = "applicable"
UNKNOWN = "unknown"
UNRELATED = "unrelated"

NON_AUTHORITY_BANNER = (
    "READ-ONLY DIAGNOSTIC PROJECTION. Grants, budgets, ownership, routes and lifecycle "
    "facts are reproduced from the supplied sources only. This output grants nothing, "
    "resolves no conflict and is not review, spending or settlement authority."
)


class SourceError(ValueError):
    """A supplied source cannot be used as a bounded input."""


@dataclass(frozen=True)
class Reference:
    source_id: str
    statement_id: str
    ref: str | None
    origin: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "statement_id": self.statement_id,
            "ref": self.ref,
            "origin": self.origin,
        }


@dataclass(frozen=True)
class Statement:
    source_id: str
    origin: str | None
    id: str
    type: str
    applies_to: list[str] | str | None
    ref: str | None
    fields: dict[str, Any]

    @property
    def reference(self) -> Reference:
        return Reference(self.source_id, self.id, self.ref, self.origin)

    def applicability(self, feature_id: str) -> str:
        scope = self.applies_to
        if scope == "*":
            return APPLICABLE
        if scope is None or scope == UNKNOWN:
            return UNKNOWN
        if isinstance(scope, list):
            return APPLICABLE if feature_id in scope else UNRELATED
        return UNKNOWN

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"id": self.id, "type": self.type, "applies_to": self.applies_to}
        payload.update(self.fields)
        payload["source"] = self.reference.to_dict()
        return payload


@dataclass(frozen=True)
class Source:
    source_id: str
    origin: str | None
    path: Path
    sha256: str
    byte_length: int
    statements: list[Statement]

    def provenance(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "origin": self.origin,
            "path": str(self.path),
            "sha256": self.sha256,
            "bytes": self.byte_length,
            "statement_count": len(self.statements),
        }


@dataclass
class Diagnostic:
    code: str
    severity: str  # "conflict" | "unknown"
    message: str
    references: list[Reference] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "references": [ref.to_dict() for ref in self.references],
        }


@dataclass
class Projection:
    feature_id: str
    sources: list[Source]
    applicable: list[Statement]
    unknown: list[Statement]
    unrelated: list[Statement]
    history: list[Statement]

    def applicable_of(self, statement_type: str) -> list[Statement]:
        return [s for s in self.applicable if s.type == statement_type]

    def unknown_of(self, statement_type: str) -> list[Statement]:
        return [s for s in self.unknown if s.type == statement_type]

    def candidates_of(self, statement_type: str) -> list[Statement]:
        """Applicable plus unknown-applicability statements of one type.

        Unknown applicability may still apply, so conflict detection must not
        ignore it; the packet reports these separately from applicable ones.
        """
        return self.applicable_of(statement_type) + self.unknown_of(statement_type)


# --- loading -------------------------------------------------------------------


def load_source(path: Path) -> Source:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise SourceError(f"cannot read source {path}: {exc}") from exc
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SourceError(f"source {path} is not valid UTF-8 JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise SourceError(f"source {path}: top level must be an object")
    if document.get("schema") != SCHEMA:
        raise SourceError(
            f"source {path}: schema must be {SCHEMA!r}, got {document.get('schema')!r}"
        )
    source_id = document.get("source_id")
    if not isinstance(source_id, str) or not source_id:
        raise SourceError(f"source {path}: source_id must be a non-empty string")
    origin = document.get("origin")
    if origin is not None and not isinstance(origin, str):
        raise SourceError(f"source {path}: origin must be a string when present")
    raw_statements = document.get("statements")
    if not isinstance(raw_statements, list):
        raise SourceError(f"source {path}: statements must be a list")

    statements: list[Statement] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_statements):
        statement = _parse_statement(item, index, source_id=source_id, origin=origin, path=path)
        if statement.id in seen:
            raise SourceError(f"source {path}: duplicate statement id {statement.id!r}")
        seen.add(statement.id)
        statements.append(statement)
    return Source(
        source_id=source_id,
        origin=origin,
        path=path,
        sha256=hashlib.sha256(raw).hexdigest(),
        byte_length=len(raw),
        statements=statements,
    )


def _parse_statement(
    item: Any, index: int, *, source_id: str, origin: str | None, path: Path
) -> Statement:
    where = f"source {path} statement[{index}]"
    if not isinstance(item, dict):
        raise SourceError(f"{where}: must be an object")
    statement_id = item.get("id")
    if not isinstance(statement_id, str) or not statement_id:
        raise SourceError(f"{where}: id must be a non-empty string")
    statement_type = item.get("type")
    if statement_type not in STATEMENT_TYPES:
        raise SourceError(
            f"{where} ({statement_id}): type must be one of {sorted(STATEMENT_TYPES)}, "
            f"got {statement_type!r}"
        )
    applies_to = item.get("applies_to")
    if applies_to is not None and applies_to not in ("*", UNKNOWN):
        if not isinstance(applies_to, list) or not all(isinstance(f, str) for f in applies_to):
            raise SourceError(
                f"{where} ({statement_id}): applies_to must be a list of feature ids, "
                f"'*' or 'unknown'"
            )
    ref = item.get("ref")
    if ref is not None and not isinstance(ref, str):
        raise SourceError(f"{where} ({statement_id}): ref must be a string when present")
    for name in BUDGET_FIELDS:
        if statement_type == "budget" and name in item and item[name] is not None:
            if isinstance(item[name], bool) or not isinstance(item[name], (int, float)):
                raise SourceError(f"{where} ({statement_id}): budget {name} must be a number")
    if statement_type == "route" and item.get("stage") not in ROUTE_STAGES:
        raise SourceError(f"{where} ({statement_id}): route stage must be one of {ROUTE_STAGES}")
    if statement_type == "lifecycle" and item.get("event") not in LIFECYCLE_EVENTS:
        raise SourceError(
            f"{where} ({statement_id}): lifecycle event must be one of {LIFECYCLE_EVENTS}"
        )
    fields = {
        key: value for key, value in item.items() if key not in {"id", "type", "applies_to", "ref"}
    }
    return Statement(
        source_id=source_id,
        origin=origin,
        id=statement_id,
        type=statement_type,
        applies_to=applies_to,
        ref=ref,
        fields=fields,
    )


def load_sources(paths: list[Path]) -> list[Source]:
    if not paths:
        raise SourceError("at least one --source is required")
    sources: list[Source] = []
    seen: dict[str, Path] = {}
    for path in paths:
        source = load_source(path)
        if source.source_id in seen:
            raise SourceError(
                f"duplicate source_id {source.source_id!r} in {path} and {seen[source.source_id]}"
            )
        seen[source.source_id] = path
        sources.append(source)
    return sources


# --- projection ----------------------------------------------------------------


def project(sources: list[Source], feature_id: str) -> Projection:
    applicable: list[Statement] = []
    unknown: list[Statement] = []
    unrelated: list[Statement] = []
    history: list[Statement] = []
    for source in sources:
        for statement in source.statements:
            if statement.type == "history":
                history.append(statement)
                continue
            bucket = statement.applicability(feature_id)
            if bucket == APPLICABLE:
                applicable.append(statement)
            elif bucket == UNKNOWN:
                unknown.append(statement)
            else:
                unrelated.append(statement)
    return Projection(feature_id, sources, applicable, unknown, unrelated, history)


# --- diagnostics ---------------------------------------------------------------


def diagnose(
    projection: Projection, *, selected_next_action: str | None = None
) -> list[Diagnostic]:
    """List contradictions and gaps. Never picks a side."""
    found: list[Diagnostic] = []
    found.extend(_unknown_applicability(projection))
    found.extend(_unknown_authority(projection))
    found.extend(_contradictory_reads(projection))
    found.extend(_grant_conflicts(projection))
    found.extend(_budget_conflicts(projection))
    found.extend(_ownership_conflicts(projection))
    found.extend(_route_conflicts(projection))
    found.extend(_feature_and_next_action(projection, selected_next_action))
    return found


def _unknown_applicability(projection: Projection) -> list[Diagnostic]:
    return [
        Diagnostic(
            "unknown_applicability",
            "unknown",
            f"{s.type} statement has no applies_to; it may or may not apply to "
            f"{projection.feature_id!r} and was not assumed either way",
            [s.reference],
        )
        for s in projection.unknown
    ]


def _unknown_authority(projection: Projection) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    for s in projection.applicable + projection.unknown:
        if s.type in AUTHORITY_BEARING_TYPES and not s.fields.get("authority"):
            out.append(
                Diagnostic(
                    "unknown_authority",
                    "unknown",
                    f"{s.type} statement names no issuing authority; it is reported, not trusted",
                    [s.reference],
                )
            )
    return out


def _contradictory_reads(projection: Projection) -> list[Diagnostic]:
    required = projection.candidates_of("read_required")
    denied = projection.candidates_of("read_denied")
    out: list[Diagnostic] = []
    for req in required:
        for den in denied:
            if req.fields.get("path") and req.fields.get("path") == den.fields.get("path"):
                out.append(
                    Diagnostic(
                        "contradictory_read",
                        "conflict",
                        f"path {req.fields['path']!r} is required by one statement and denied "
                        "by another; neither side is overridden here",
                        [req.reference, den.reference],
                    )
                )
    return out


def usable_grant_value(fields: dict[str, Any]) -> bool:
    """True when a grant states a value that can be applied as written.

    The loader accepts any JSON for ``value``; a missing key, ``null``, blank
    text or an empty collection names no grant at all and must not be read as
    one.
    """
    if "value" not in fields:
        return False
    value = fields["value"]
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return True


def effective_budget_balance(fields: dict[str, Any]) -> tuple[Any, str] | None:
    """(remaining, how) for one budget statement, or None when not derivable.

    A supplied ``remaining`` is reproduced as stated; otherwise the balance is
    derived from supplied ``limit`` and ``consumed``. Nothing else is inferred.
    """
    limit, consumed, remaining = (fields.get(k) for k in BUDGET_FIELDS)
    if remaining is not None:
        return remaining, f"supplied remaining={remaining}"
    if limit is not None and consumed is not None:
        return limit - consumed, f"derived limit={limit} - consumed={consumed}"
    return None


def _budget_numbers_differ(values: Iterable[Any]) -> bool:
    """True when supplied budget numbers are not all one value.

    Budget fields are loaded as int or float, so ``2`` and ``2.0`` state the
    same balance even though they serialize to different JSON text. Exact
    numeric equality is the only comparison made; nothing is rounded.
    """
    return len(set(values)) > 1


def _grant_conflicts(projection: Projection) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    grants = projection.candidates_of("grant")
    denials = projection.candidates_of("denial")
    for g in grants:
        if "subject" not in g.fields or not usable_grant_value(g.fields):
            out.append(
                Diagnostic(
                    "ambiguous_grant",
                    "unknown",
                    "grant lacks a subject or a usable value and cannot be applied as written",
                    [g.reference],
                )
            )
    by_subject: dict[str, list[Statement]] = {}
    for g in grants:
        subject = g.fields.get("subject")
        if isinstance(subject, str):
            by_subject.setdefault(subject, []).append(g)
    for subject, group in sorted(by_subject.items()):
        values = {json.dumps(g.fields.get("value"), sort_keys=True) for g in group}
        if len(values) > 1:
            out.append(
                Diagnostic(
                    "conflicting_grant",
                    "conflict",
                    f"grants for subject {subject!r} disagree on value; no winner is chosen",
                    [g.reference for g in group],
                )
            )
        opposing = [d for d in denials if d.fields.get("subject") == subject]
        if opposing:
            out.append(
                Diagnostic(
                    "conflicting_grant",
                    "conflict",
                    f"subject {subject!r} is both granted and denied; no winner is chosen",
                    [g.reference for g in group] + [d.reference for d in opposing],
                )
            )
    return out


def _budget_conflicts(projection: Projection) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    by_name: dict[str, list[Statement]] = {}
    for b in projection.candidates_of("budget"):
        name = b.fields.get("name")
        if not isinstance(name, str) or not name:
            out.append(
                Diagnostic("ambiguous_budget", "unknown", "budget has no name", [b.reference])
            )
            continue
        by_name.setdefault(name, []).append(b)
        limit, consumed, remaining = (b.fields.get(k) for k in BUDGET_FIELDS)
        if limit is not None and consumed is not None and remaining is not None:
            if limit - consumed != remaining:
                out.append(
                    Diagnostic(
                        "conflicting_budget",
                        "conflict",
                        f"budget {name!r} supplies limit={limit}, consumed={consumed}, "
                        f"remaining={remaining}; limit - consumed != remaining",
                        [b.reference],
                    )
                )
        if remaining is None and (limit is None or consumed is None):
            out.append(
                Diagnostic(
                    "budget_balance_not_supplied",
                    "unknown",
                    f"budget {name!r} supplies no remaining balance and it cannot be "
                    "derived from supplied limit/consumed; it is reported as unknown",
                    [b.reference],
                )
            )
    for name, group in sorted(by_name.items()):
        if len(group) < 2:
            continue
        raw_conflict = False
        for key in BUDGET_FIELDS:
            supplied = [b.fields.get(key) for b in group if b.fields.get(key) is not None]
            if _budget_numbers_differ(supplied):
                raw_conflict = True
                out.append(
                    Diagnostic(
                        "conflicting_budget",
                        "conflict",
                        f"budget {name!r} has differing {key} values across statements",
                        [b.reference for b in group],
                    )
                )
        if raw_conflict:
            continue
        # Statements may state the same budget in different shapes (a bare
        # remaining versus limit/consumed). Each raw field then appears once,
        # so the balances each statement stands for are compared as well.
        balances: list[tuple[Statement, Any, str]] = []
        for b in group:
            balance = effective_budget_balance(b.fields)
            if balance is not None:
                balances.append((b, balance[0], balance[1]))
        if _budget_numbers_differ(value for _, value, _ in balances):
            described = "; ".join(f"{b.source_id}:{b.id} {how}" for b, _, how in balances)
            out.append(
                Diagnostic(
                    "conflicting_budget",
                    "conflict",
                    f"budget {name!r} states different effective remaining balances "
                    f"({described}); no balance is chosen",
                    [b.reference for b, _, _ in balances],
                )
            )
    return out


def _ownership_conflicts(projection: Projection) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    by_scope: dict[tuple[str, str], list[Statement]] = {}
    for o in projection.candidates_of("ownership"):
        key = (str(o.fields.get("kind") or "unspecified"), str(o.fields.get("branch") or ""))
        by_scope.setdefault(key, []).append(o)
    for (kind, branch), group in sorted(by_scope.items()):
        owners = {str(o.fields.get("owner_session")) for o in group}
        if len(owners) > 1:
            out.append(
                Diagnostic(
                    "ownership_conflict",
                    "conflict",
                    f"{kind} ownership of branch {branch!r} is claimed by different sessions; "
                    "local custody is not shared exclusion proof and no owner is chosen here",
                    [o.reference for o in group],
                )
            )
    return out


def _route_conflicts(projection: Projection) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    by_stage: dict[str, list[Statement]] = {}
    for r in projection.candidates_of("route"):
        by_stage.setdefault(str(r.fields.get("stage")), []).append(r)
    for stage, group in sorted(by_stage.items()):
        values = {json.dumps(r.fields.get("value"), sort_keys=True) for r in group}
        if len(values) > 1:
            out.append(
                Diagnostic(
                    "route_conflict",
                    "conflict",
                    f"{stage} route is stated with different values",
                    [r.reference for r in group],
                )
            )
    return out


def _feature_and_next_action(
    projection: Projection, selected_next_action: str | None
) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    features = [
        f
        for f in projection.candidates_of("feature")
        if f.fields.get("feature_id") == projection.feature_id
    ]
    if not features:
        out.append(
            Diagnostic(
                "selected_feature_undeclared",
                "unknown",
                f"no feature statement declares {projection.feature_id!r}",
                [],
            )
        )
    actions = projection.applicable_of("next_action")
    if selected_next_action is not None:
        matches = [
            a
            for a in projection.candidates_of("next_action")
            if f"{a.source_id}:{a.id}" == selected_next_action
        ]
        if not matches:
            out.append(
                Diagnostic(
                    "next_action_selection_unknown",
                    "unknown",
                    f"selected next action {selected_next_action!r} is not a supplied "
                    "next_action statement",
                    [],
                )
            )
        return out
    if len(actions) == 0:
        out.append(
            Diagnostic(
                "next_action_missing",
                "unknown",
                "no applicable next_action statement was supplied",
                [a.reference for a in projection.unknown_of("next_action")],
            )
        )
    elif len(actions) > 1:
        out.append(
            Diagnostic(
                "next_action_ambiguous",
                "conflict",
                f"{len(actions)} applicable next_action statements; select exactly one "
                "explicitly with --next-action <source_id>:<statement_id>",
                [a.reference for a in actions],
            )
        )
    return out


def diagnostics_summary(diagnostics: list[Diagnostic]) -> dict[str, int]:
    summary: dict[str, int] = {"conflict": 0, "unknown": 0}
    for d in diagnostics:
        summary[d.severity] = summary.get(d.severity, 0) + 1
    return summary


def write_new_file(path: Path, payload: str) -> None:
    """Write to a path that must not already exist; prior artifacts are never replaced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        handle.write(payload)
