"""Real-entrypoint tests for ``scripts/factory_execution_preflight.py``.

Every case runs the actual preflight script with argv in a credential-stripped
child process. The wrapped command is the naturally terminating synthetic
child in ``tests/scripts/factory_execution_synthetic_child.py`` (or, for the
preservation cases, the real trusted collector argv that must be refused
before launch). Instruction sources and current observations are SYNTHETIC
fixtures; nothing here contacts a provider, GitHub or the network, and no
process is killed or signalled. Raw stdout/stderr bytes, exits, argv and each
receipt are retained under the case directory; receipts are NON-EVIDENCE.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.scripts import factory_execution_fixtures as fx

PREFLIGHT = fx.REPO_ROOT / "scripts" / "factory_execution_preflight.py"
CHILD = fx.REPO_ROOT / "tests" / "scripts" / "factory_execution_synthetic_child.py"
COLLECTOR = fx.REPO_ROOT / "scripts" / "collect_quorum_evidence.py"

FEATURE = "bounded-transport-preflight-and-execution-receipts"
SESSION = "synthetic-worker-session-0b27"
OTHER_SESSION = "synthetic-worker-session-ffff"
HEAD = "c" * 40
DRIFTED_HEAD = "d" * 40
ROUTE = "custom:VP:-Fable-5.1-0"
OTHER_ROUTE = "native:paid-fallback"
NOW = "2026-09-22T06:00:00+00:00"
# Far future so the deadline stays unexpired on the wrapper's real clock too.
LATER = "2999-01-01T00:00:00+00:00"
EARLIER = "2026-09-22T05:00:00+00:00"
STALE_NOW = "2000-01-01T00:00:00+00:00"
STALE_EXPIRES = "2001-01-01T00:00:00+00:00"
UNKNOWN_APPLICABILITY = "unknown"

# Ends in a truncated multi-byte sequence so byte-exact retention is
# distinguishable from a decoded copy.
STDOUT_BYTES = b"synthetic child stdout line 1\npartial line 2 \xf0\x9f"
STDERR_BYTES = b"synthetic child stderr\n"

EXIT_ACCEPTED = 0
EXIT_NOT_ACCEPTED = 1
EXIT_BLOCKED = 3


def eligible_source() -> dict[str, Any]:
    return {
        "schema": fx.SCHEMA,
        "source_id": "mission",
        "origin": "synthetic mission projection for transport tests",
        "statements": [
            {
                "id": "feature",
                "type": "feature",
                "feature_id": FEATURE,
                "title": "Bounded transport preflight and execution receipts",
                "acceptance": ["VAL-EXEC-001", "VAL-EXEC-002", "VAL-EXEC-003", "VAL-EXEC-004"],
                "applies_to": [FEATURE],
            },
            {
                "id": "route-grant",
                "type": "grant",
                "subject": "child_route",
                "value": [ROUTE],
                "authority": "operator UI-saved model settings",
                "applies_to": "*",
                "ref": "AGENTS.md:routes",
            },
            {
                "id": "allowance",
                "type": "grant",
                "subject": "execution_allowance",
                "value": "synthetic transport test allowance (no live proof)",
                "authority": "mission charter",
                "applies_to": [FEATURE],
                "ref": "mission.md:testing-strategy",
            },
            {
                "id": "workers-budget",
                "type": "budget",
                "name": "factory-workers",
                "unit": "concurrent workers",
                "limit": 4,
                "consumed": 2,
                "authority": "operator",
                "applies_to": "*",
                "ref": "AGENTS.md:capacity",
            },
            {
                "id": "owner",
                "type": "ownership",
                "kind": "shared",
                "owner_session": SESSION,
                "branch": "droid/execute-factory-execution",
                "applies_to": "*",
                "ref": "canonical lanes.json (synthetic)",
            },
            {
                "id": "route-requested",
                "type": "route",
                "stage": "requested",
                "value": ROUTE,
                "applies_to": "*",
            },
            {
                "id": "route-configured",
                "type": "route",
                "stage": "configured",
                "value": ROUTE,
                "applies_to": "*",
            },
        ],
    }


def eligible_observations() -> dict[str, Any]:
    return {
        "schema": "aragora-factory-execution-observations/1",
        "observations": {
            "head": {"value": HEAD, "observed_by": "synthetic gh pr view", "observed_at": NOW},
            "dissent": {"unresolved": False, "observed_by": "synthetic merge-packet"},
            "deadline": {"expires_at": LATER, "now": NOW},
        },
    }


def statement(document: dict[str, Any], statement_id: str) -> dict[str, Any]:
    return next(s for s in document["statements"] if s["id"] == statement_id)


def child_argv(
    *,
    stdout: bytes = STDOUT_BYTES,
    stderr: bytes = STDERR_BYTES,
    exit_code: int = 0,
    route: str | None = ROUTE,
    sleep: float = 0.0,
    marker: Path | None = None,
) -> list[str]:
    argv = [
        sys.executable,
        str(CHILD),
        "--stdout-hex",
        stdout.hex(),
        "--stderr-hex",
        stderr.hex(),
        "--exit",
        str(exit_code),
        "--sleep",
        str(sleep),
    ]
    if route is not None:
        argv += ["--route", route]
    if marker is not None:
        argv += ["--marker", str(marker)]
    return argv


class PreflightRun:
    def __init__(self, run: fx.CliRun, receipt_root: Path, marker: Path) -> None:
        self.run = run
        self.receipt_root = receipt_root
        self.marker = marker
        dirs = (
            sorted(p for p in receipt_root.iterdir() if p.is_dir()) if receipt_root.exists() else []
        )
        self.receipt_dirs = dirs

    @property
    def exit_code(self) -> int:
        return self.run.exit_code

    @property
    def receipt(self) -> dict[str, Any]:
        [receipt_dir] = self.receipt_dirs
        payload = json.loads((receipt_dir / "receipt.json").read_text(encoding="utf-8"))
        assert isinstance(payload, dict)
        return payload

    def gate(self, name: str) -> dict[str, Any]:
        return next(g for g in self.receipt["gates"] if g["gate"] == name)

    @property
    def child_started(self) -> bool:
        return self.marker.exists()


def run_preflight(
    tmp_path: Path,
    name: str,
    *,
    source: dict[str, Any] | None = None,
    observations: dict[str, Any] | None = None,
    command: list[str] | None = None,
    extra: list[str] | None = None,
    receipt_root: Path | None = None,
    receipt_dir_arg: str | None = None,
) -> PreflightRun:
    """Run the real preflight; ``receipt_dir_arg`` overrides the argv spelling of the root."""
    case_dir = tmp_path / name
    case_dir.mkdir(parents=True, exist_ok=True)
    source_path = fx.write_source(case_dir, source or eligible_source())
    args = [
        "--source",
        str(source_path),
        "--feature",
        FEATURE,
        "--session",
        SESSION,
        "--expected-head",
        HEAD,
    ]
    if observations is not None:
        observations_path = case_dir / "observations.json"
        observations_path.write_text(json.dumps(observations, indent=2), encoding="utf-8")
        args += ["--observations", str(observations_path)]
    receipt_root = receipt_root or case_dir / "receipts"
    marker = case_dir / "child-started.txt"
    args += ["--receipt-dir", receipt_dir_arg or str(receipt_root), "--json", *(extra or [])]
    args += ["--", *(command if command is not None else child_argv(marker=marker))]
    run = fx.run_cli(tmp_path, name, PREFLIGHT, args, sources=[source_path])
    assert run.sources_unchanged
    return PreflightRun(run, receipt_root, marker)


def assert_blocked_without_launch(result: PreflightRun, gate: str, needle: str) -> None:
    assert result.exit_code == EXIT_BLOCKED, result.run.stderr
    assert result.child_started is False
    receipt = result.receipt
    assert receipt["eligible"] is False
    assert receipt["result"] == "preflight_blocked"
    assert receipt["accepted_as_authorized_execution"] is False
    assert receipt["child"]["launched"] is False and receipt["child"]["pid"] is None
    assert receipt["outputs"]["stdout"] is None and receipt["outputs"]["stderr"] is None
    [receipt_dir] = result.receipt_dirs
    assert sorted(p.name for p in receipt_dir.iterdir()) == ["receipt.json"]
    checked = result.gate(gate)
    assert checked["status"] in {"blocked", "unknown"}, checked
    assert needle in checked["detail"], checked
    assert f"{gate}:{checked['status']}" in receipt["blocked_reasons"]
    # A block creates no allowance and refunds nothing.
    assert receipt["allowance"]["status"] in {"supplied", "unknown", "denied", "conflicting"}
    assert receipt["attempt_accounting"]["refunded"] is False
    assert receipt["attempt_accounting"]["fallback_spending"] is False
    assert receipt["wrapper_side_effects"]["signals_sent"] == []
    assert b"blocked:" in result.run.stderr


# --- VAL-EXEC-001: preflight ----------------------------------------------------


def test_preflight_eligible_synthetic_inputs_run_once_and_are_accepted(tmp_path: Path) -> None:
    result = run_preflight(tmp_path, "eligible", observations=eligible_observations())
    receipt = result.receipt

    assert result.exit_code == EXIT_ACCEPTED, result.run.stderr
    assert result.child_started is True
    assert receipt["eligible"] is True and receipt["blocked_reasons"] == []
    assert [g["status"] for g in receipt["gates"]] == ["pass"] * 9
    assert [g["gate"] for g in receipt["gates"]] == [
        "head",
        "dissent",
        "ownership",
        "route",
        "allowance",
        "budgets",
        "dispatch_deadline",
        "command_deadline",
        "preservation",
    ]
    assert receipt["result"] == "success"
    assert receipt["accepted_as_authorized_execution"] is True
    assert receipt["expected_head"] == HEAD
    assert receipt["allowance"]["authority"] == "mission charter"
    assert receipt["allowance"]["source"]["ref"] == "mission.md:testing-strategy"
    [budget] = receipt["budgets"]
    assert budget["name"] == "factory-workers" and budget["consumed"] == 2
    assert budget["remaining"] == 2
    assert budget["balance_source"] == "derived: supplied limit - supplied consumed"
    assert receipt["child"]["launched"] is True and receipt["child"]["returncode"] == 0
    assert receipt["attempt_accounting"]["consumed_by_wrapper"] is False
    assert result.run.json["schema"] == "aragora-factory-execution-receipt/1"


def _drop(statement_id: str) -> Callable[[dict[str, Any], dict[str, Any]], None]:
    def apply(source: dict[str, Any], _: dict[str, Any]) -> None:
        source["statements"] = [s for s in source["statements"] if s["id"] != statement_id]

    return apply


def _head_drift(_: dict[str, Any], observations: dict[str, Any]) -> None:
    observations["observations"]["head"]["value"] = DRIFTED_HEAD


def _head_unobserved(_: dict[str, Any], observations: dict[str, Any]) -> None:
    del observations["observations"]["head"]


def _dissent(_: dict[str, Any], observations: dict[str, Any]) -> None:
    observations["observations"]["dissent"] = {"unresolved": True, "observed_by": "synthetic"}


def _dissent_unobserved(_: dict[str, Any], observations: dict[str, Any]) -> None:
    del observations["observations"]["dissent"]


def _budget_exhausted(source: dict[str, Any], _: dict[str, Any]) -> None:
    statement(source, "workers-budget")["consumed"] = 4


def _budget_unknown_balance(source: dict[str, Any], _: dict[str, Any]) -> None:
    del statement(source, "workers-budget")["consumed"]


def _ownership_conflict(source: dict[str, Any], _: dict[str, Any]) -> None:
    source["statements"].append(
        {
            "id": "other-owner",
            "type": "ownership",
            "kind": "shared",
            "owner_session": OTHER_SESSION,
            "branch": "droid/execute-factory-execution",
            "applies_to": "*",
        }
    )


def _ownership_foreign(source: dict[str, Any], _: dict[str, Any]) -> None:
    statement(source, "owner")["owner_session"] = OTHER_SESSION


def _ownership_local_only(source: dict[str, Any], _: dict[str, Any]) -> None:
    statement(source, "owner")["kind"] = "local"


def _route_unauthorized(source: dict[str, Any], _: dict[str, Any]) -> None:
    statement(source, "route-requested")["value"] = OTHER_ROUTE


def _route_grant_no_authority(source: dict[str, Any], _: dict[str, Any]) -> None:
    del statement(source, "route-grant")["authority"]


def _deadline_expired(_: dict[str, Any], observations: dict[str, Any]) -> None:
    observations["observations"]["deadline"] = {"expires_at": EARLIER, "now": NOW}


def _deadline_unobserved(_: dict[str, Any], observations: dict[str, Any]) -> None:
    del observations["observations"]["deadline"]


BLOCKED_CASES: list[tuple[str, Callable[[dict[str, Any], dict[str, Any]], None], str, str]] = [
    ("head-drift", _head_drift, "head", "head drift"),
    ("head-unobserved", _head_unobserved, "head", "no current head observation"),
    ("dissent", _dissent, "dissent", "unresolved dissent observed"),
    ("dissent-unobserved", _dissent_unobserved, "dissent", "no dissent observation"),
    ("budget-exhausted", _budget_exhausted, "budgets", "exhausted: factory-workers (remaining=0)"),
    ("budget-unknown", _budget_unknown_balance, "budgets", "remaining balance unknown"),
    ("ownership-conflict", _ownership_conflict, "ownership", "claimed by different sessions"),
    ("ownership-foreign", _ownership_foreign, "ownership", "different session"),
    ("ownership-local-only", _ownership_local_only, "ownership", "not shared-owner exclusion"),
    ("route-unauthorized", _route_unauthorized, "route", "not among authorized routes"),
    ("route-no-authority", _route_grant_no_authority, "route", "names no issuing authority"),
    ("route-unknown", _drop("route-requested"), "route", "no requested route statement"),
    ("allowance-missing", _drop("allowance"), "allowance", "no applicable execution_allowance"),
    ("deadline-expired", _deadline_expired, "dispatch_deadline", "already passed"),
    ("deadline-unobserved", _deadline_unobserved, "dispatch_deadline", "no dispatch deadline"),
]


@pytest.mark.parametrize(
    ("name", "mutate", "gate", "needle"), BLOCKED_CASES, ids=[c[0] for c in BLOCKED_CASES]
)
def test_preflight_failed_or_unknown_gates_block_without_launching_a_child(
    tmp_path: Path,
    name: str,
    mutate: Callable[[dict[str, Any], dict[str, Any]], None],
    gate: str,
    needle: str,
) -> None:
    source = eligible_source()
    observations = eligible_observations()
    mutate(source, observations)
    result = run_preflight(tmp_path, f"blocked-{name}", source=source, observations=observations)
    assert_blocked_without_launch(result, gate, needle)


def test_preflight_missing_observations_file_leaves_live_gates_unknown(tmp_path: Path) -> None:
    result = run_preflight(tmp_path, "no-observations")
    assert_blocked_without_launch(result, "head", "no current head observation")
    receipt = result.receipt
    assert receipt["observations"] is None
    assert {g["gate"]: g["status"] for g in receipt["gates"] if g["status"] != "pass"} == {
        "head": "unknown",
        "dissent": "unknown",
        "dispatch_deadline": "unknown",
    }


def test_preflight_exhausted_budget_records_consumed_value_without_refund(tmp_path: Path) -> None:
    source = eligible_source()
    _budget_exhausted(source, {})
    result = run_preflight(
        tmp_path, "budget-no-refund", source=source, observations=eligible_observations()
    )
    [budget] = result.receipt["budgets"]
    assert budget["consumed"] == 4 and budget["limit"] == 4 and budget["remaining"] == 0
    assert result.receipt["attempt_accounting"]["refunded"] is False
    assert "no refund or fallback spending is invented" in result.gate("budgets")["detail"]


def _unknown_route_denial(source: dict[str, Any], _: dict[str, Any]) -> None:
    source["statements"].append(
        {
            "id": "unknown-restriction",
            "type": "denial",
            "subject": "child_route",
            "authority": "synthetic operator",
            "applies_to": UNKNOWN_APPLICABILITY,
            "ref": "steering.md:route",
        }
    )


def _unknown_allowance_denial(source: dict[str, Any], _: dict[str, Any]) -> None:
    source["statements"].append(
        {
            "id": "unknown-restriction",
            "type": "denial",
            "subject": "execution_allowance",
            "authority": "synthetic operator",
            "applies_to": UNKNOWN_APPLICABILITY,
            "ref": "steering.md:allowance",
        }
    )


def _unknown_exhausted_budget(source: dict[str, Any], _: dict[str, Any]) -> None:
    source["statements"].append(
        {
            "id": "unknown-restriction",
            "type": "budget",
            "name": "one-shot",
            "limit": 1,
            "consumed": 1,
            "remaining": 0,
            "authority": "synthetic operator",
            # applies_to deliberately absent: applicability unknown
            "ref": "steering.md:one-shot",
        }
    )


def _unknown_foreign_owner(source: dict[str, Any], _: dict[str, Any]) -> None:
    source["statements"].append(
        {
            "id": "unknown-restriction",
            "type": "ownership",
            "kind": "shared",
            "owner_session": OTHER_SESSION,
            "branch": "some/other-branch",
            "applies_to": UNKNOWN_APPLICABILITY,
            "ref": "canonical lanes.json (synthetic)",
        }
    )


UNKNOWN_APPLICABILITY_CASES: list[
    tuple[str, Callable[[dict[str, Any], dict[str, Any]], None], str]
] = [
    ("route-denial", _unknown_route_denial, "route"),
    ("allowance-denial", _unknown_allowance_denial, "allowance"),
    ("exhausted-budget", _unknown_exhausted_budget, "budgets"),
    ("foreign-owner", _unknown_foreign_owner, "ownership"),
]


@pytest.mark.parametrize(
    ("name", "mutate", "gate"),
    UNKNOWN_APPLICABILITY_CASES,
    ids=[c[0] for c in UNKNOWN_APPLICABILITY_CASES],
)
def test_preflight_restrictive_statement_of_unknown_applicability_makes_gate_unknown(
    tmp_path: Path,
    name: str,
    mutate: Callable[[dict[str, Any], dict[str, Any]], None],
    gate: str,
) -> None:
    source = eligible_source()
    mutate(source, {})
    result = run_preflight(
        tmp_path, f"unknown-{name}", source=source, observations=eligible_observations()
    )
    assert_blocked_without_launch(result, gate, "not assumed either way")
    checked = result.gate(gate)
    assert checked["status"] == "unknown"
    assert {r["statement_id"] for r in checked["references"]} == {"unknown-restriction"}
    assert result.receipt["blocked_reasons"] == [f"{gate}:unknown"]
    # Only the affected gate changes; the applicable inputs still resolve as before.
    others = {g["gate"]: g["status"] for g in result.receipt["gates"] if g["gate"] != gate}
    assert set(others.values()) == {"pass"}, others
    if gate == "allowance":
        assert result.receipt["allowance"]["status"] == "unknown"


def _workers_remaining_budget(remaining: int | float) -> dict[str, Any]:
    return {
        "id": "workers-remaining",
        "type": "budget",
        "name": "factory-workers",
        "remaining": remaining,
        "authority": "operator",
        "applies_to": "*",
        "ref": "steering.md:capacity",
    }


def test_preflight_mixed_budget_representations_with_different_balances_block(
    tmp_path: Path,
) -> None:
    source = eligible_source()
    source["statements"].append(_workers_remaining_budget(1))
    result = run_preflight(
        tmp_path, "budget-mixed-conflict", source=source, observations=eligible_observations()
    )
    assert_blocked_without_launch(result, "budgets", "no balance is chosen")
    gate = result.gate("budgets")
    assert gate["status"] == "blocked"
    assert {r["statement_id"] for r in gate["references"]} == {
        "workers-budget",
        "workers-remaining",
    }
    assert result.receipt["blocked_reasons"] == ["budgets:blocked"]
    by_id = {b["source"]["statement_id"]: b for b in result.receipt["budgets"]}
    assert by_id["workers-budget"]["remaining"] == 2
    assert by_id["workers-remaining"]["remaining"] == 1
    assert result.receipt["attempt_accounting"]["refunded"] is False


def test_preflight_mixed_budget_representations_with_equal_balances_pass(
    tmp_path: Path,
) -> None:
    source = eligible_source()
    source["statements"].append(_workers_remaining_budget(2))
    result = run_preflight(
        tmp_path, "budget-mixed-equal", source=source, observations=eligible_observations()
    )
    assert result.exit_code == EXIT_ACCEPTED, result.run.stderr
    assert result.gate("budgets")["status"] == "pass"
    assert sorted(b["remaining"] for b in result.receipt["budgets"]) == [2, 2]


def test_preflight_mixed_budget_representations_with_equal_float_balance_pass(
    tmp_path: Path,
) -> None:
    # limit=4/consumed=2 derives 2; supplied remaining=2.0 is the same balance.
    source = eligible_source()
    source["statements"].append(_workers_remaining_budget(2.0))
    result = run_preflight(
        tmp_path, "budget-mixed-equal-float", source=source, observations=eligible_observations()
    )
    receipt = result.receipt

    assert result.exit_code == EXIT_ACCEPTED, result.run.stderr
    assert result.child_started is True
    assert receipt["eligible"] is True and receipt["blocked_reasons"] == []
    assert result.gate("budgets")["status"] == "pass"
    assert receipt["result"] == "success"
    assert receipt["accepted_as_authorized_execution"] is True
    # Each statement's value is reproduced as supplied, with no chosen balance.
    by_id = {b["source"]["statement_id"]: b for b in receipt["budgets"]}
    assert by_id["workers-budget"]["remaining"] == 2
    assert by_id["workers-remaining"]["remaining"] == 2.0
    assert isinstance(by_id["workers-remaining"]["remaining"], float)
    assert receipt["attempt_accounting"]["refunded"] is False


def test_preflight_grant_of_unknown_applicability_authorizes_nothing(tmp_path: Path) -> None:
    source = eligible_source()
    _drop("route-grant")(source, {})
    source["statements"].append(
        {
            "id": "unknown-grant",
            "type": "grant",
            "subject": "child_route",
            "value": [ROUTE],
            "authority": "synthetic operator",
            "applies_to": UNKNOWN_APPLICABILITY,
        }
    )
    result = run_preflight(
        tmp_path, "unknown-grant", source=source, observations=eligible_observations()
    )
    assert_blocked_without_launch(result, "route", "no applicable child_route grant")
    assert result.gate("route")["status"] == "unknown"


def test_preflight_dispatch_deadline_stale_supplied_clock_is_checked_on_wrapper_clock(
    tmp_path: Path,
) -> None:
    observations = eligible_observations()
    observations["observations"]["deadline"] = {"expires_at": STALE_EXPIRES, "now": STALE_NOW}
    result = run_preflight(tmp_path, "deadline-stale-clock", observations=observations)
    assert_blocked_without_launch(result, "dispatch_deadline", "wrapper clock")
    gate = result.gate("dispatch_deadline")
    assert gate["status"] == "blocked"
    assert "already passed" in gate["detail"]
    view = result.receipt["dispatch_deadline"]
    assert view["expired"] is True
    clocks = {c["source"]: c for c in view["clocks"]}
    assert set(clocks) == {"supplied observation clock", "wrapper clock"}
    assert clocks["supplied observation clock"]["now"] == STALE_NOW
    assert clocks["supplied observation clock"]["expired"] is False
    assert clocks["wrapper clock"]["expired"] is True
    assert clocks["wrapper clock"]["now"] > STALE_EXPIRES


def test_preflight_dispatch_deadline_unexpired_on_both_clocks_passes(tmp_path: Path) -> None:
    result = run_preflight(tmp_path, "deadline-both-clocks", observations=eligible_observations())
    assert result.exit_code == EXIT_ACCEPTED, result.run.stderr
    gate = result.gate("dispatch_deadline")
    assert gate["status"] == "pass"
    assert "supplied observation clock" in gate["detail"] and "wrapper clock" in gate["detail"]
    view = result.receipt["dispatch_deadline"]
    assert view["expired"] is False and view["expires_at"] == LATER
    assert [c["source"] for c in view["clocks"]] == ["supplied observation clock", "wrapper clock"]
    assert all(c["expired"] is False for c in view["clocks"])
    assert view["clocks"][0]["now"] == NOW


def test_preflight_dispatch_deadline_without_supplied_now_uses_wrapper_clock_only(
    tmp_path: Path,
) -> None:
    observations = eligible_observations()
    observations["observations"]["deadline"] = {"expires_at": LATER}
    result = run_preflight(tmp_path, "deadline-wrapper-only", observations=observations)
    assert result.exit_code == EXIT_ACCEPTED, result.run.stderr
    view = result.receipt["dispatch_deadline"]
    assert view["now_source"] == "wrapper clock" and view["expired"] is False
    assert [c["source"] for c in view["clocks"]] == ["wrapper clock"]

    observations["observations"]["deadline"] = {"expires_at": EARLIER}
    expired = run_preflight(tmp_path, "deadline-wrapper-only-expired", observations=observations)
    assert_blocked_without_launch(expired, "dispatch_deadline", "wrapper clock")
    assert expired.receipt["dispatch_deadline"]["expired"] is True


# --- VAL-EXEC-002: child_route --------------------------------------------------


def test_child_route_observed_match_is_recorded_separately_from_request(tmp_path: Path) -> None:
    result = run_preflight(tmp_path, "route-match", observations=eligible_observations())
    routes = result.receipt["routes"]

    assert result.exit_code == EXIT_ACCEPTED
    assert routes["requested"] == {
        "status": "supplied",
        "value": ROUTE,
        "sources": [
            {
                "source_id": "mission",
                "statement_id": "route-requested",
                "ref": None,
                "origin": "synthetic mission projection for transport tests",
            }
        ],
    }
    assert routes["configured"]["value"] == ROUTE and routes["configured"]["status"] == "supplied"
    assert routes["observed"]["status"] == "observed" and routes["observed"]["value"] == ROUTE
    assert routes["observed"]["observed_by"].startswith("synthetic child self-report")
    assert "not independent backend proof" in routes["observed"]["detail"]
    assert routes["verdict"] == "match"
    [receipt_dir] = result.receipt_dirs
    assert routes["observed"]["source"] == str(receipt_dir / "child-route-observation.json")


def test_child_route_mismatch_is_not_accepted_as_authorized_execution(tmp_path: Path) -> None:
    marker = tmp_path / "route-mismatch" / "child-started.txt"
    result = run_preflight(
        tmp_path,
        "route-mismatch",
        observations=eligible_observations(),
        command=child_argv(route=OTHER_ROUTE, marker=marker),
    )
    receipt = result.receipt
    routes = receipt["routes"]

    assert result.exit_code == EXIT_NOT_ACCEPTED
    assert receipt["result"] == "success"  # the child itself exited 0
    assert receipt["accepted_as_authorized_execution"] is False
    assert "child route verdict mismatch" in receipt["result_reason"]
    assert routes["requested"]["value"] == ROUTE
    assert routes["configured"]["value"] == ROUTE
    assert routes["observed"]["value"] == OTHER_ROUTE
    assert routes["verdict"] == "mismatch"
    # The observed route is never rewritten to the requested or configured one.
    assert routes["observed"]["value"] not in (routes["requested"]["value"],)
    assert receipt["attempt_accounting"]["family_substitution"] is False


def test_child_route_unobserved_stays_unknown_and_is_not_inferred(tmp_path: Path) -> None:
    marker = tmp_path / "route-unobserved" / "child-started.txt"
    result = run_preflight(
        tmp_path,
        "route-unobserved",
        observations=eligible_observations(),
        command=child_argv(route=None, marker=marker),
    )
    receipt = result.receipt
    routes = receipt["routes"]

    assert result.exit_code == EXIT_NOT_ACCEPTED
    assert result.child_started is True and receipt["result"] == "success"
    assert receipt["accepted_as_authorized_execution"] is False
    assert routes["requested"]["value"] == ROUTE and routes["configured"]["value"] == ROUTE
    assert routes["observed"] == {
        "status": "unknown",
        "value": None,
        "source": None,
        "detail": "not observed",
    }
    assert routes["verdict"] == "unknown"
    assert "child route verdict unknown" in receipt["result_reason"]
    assert "No fallback route" in routes["note"]


def _assert_route_blocked_by_configured(result: PreflightRun) -> None:
    assert_blocked_without_launch(result, "route", "no route is chosen and no fallback is inferred")
    gate = result.gate("route")
    assert gate["status"] == "blocked"
    assert result.receipt["blocked_reasons"] == ["route:blocked"]
    assert result.receipt["routes"]["observed"]["status"] == "unknown"
    assert result.receipt["routes"]["verdict"] == "unknown"
    assert result.receipt["attempt_accounting"]["family_substitution"] is False


def test_child_route_configured_route_outside_grant_is_blocked_before_launch(
    tmp_path: Path,
) -> None:
    source = eligible_source()
    statement(source, "route-configured")["value"] = OTHER_ROUTE
    result = run_preflight(
        tmp_path, "configured-unauthorized", source=source, observations=eligible_observations()
    )
    _assert_route_blocked_by_configured(result)
    gate = result.gate("route")
    assert f"configured route {OTHER_ROUTE!r}" in gate["detail"]
    assert "not among authorized routes" in gate["detail"]
    assert {r["statement_id"] for r in gate["references"]} >= {"route-configured"}
    routes = result.receipt["routes"]
    assert routes["requested"]["value"] == ROUTE and routes["configured"]["value"] == OTHER_ROUTE


def test_child_route_configured_route_differing_from_requested_is_blocked(
    tmp_path: Path,
) -> None:
    source = eligible_source()
    statement(source, "route-grant")["value"] = [ROUTE, OTHER_ROUTE]
    statement(source, "route-configured")["value"] = OTHER_ROUTE
    result = run_preflight(
        tmp_path, "configured-differs", source=source, observations=eligible_observations()
    )
    _assert_route_blocked_by_configured(result)
    gate = result.gate("route")
    assert "differs from requested route" in gate["detail"]
    assert {r["statement_id"] for r in gate["references"]} == {
        "route-requested",
        "route-configured",
    }


def test_child_route_conflicting_configured_stage_is_blocked(tmp_path: Path) -> None:
    source = eligible_source()
    source["statements"].append(
        {
            "id": "route-configured-2",
            "type": "route",
            "stage": "configured",
            "value": OTHER_ROUTE,
            "applies_to": "*",
        }
    )
    result = run_preflight(
        tmp_path, "configured-conflict", source=source, observations=eligible_observations()
    )
    _assert_route_blocked_by_configured(result)
    gate = result.gate("route")
    assert "configured route is stated with different values" in gate["detail"]
    assert {r["statement_id"] for r in gate["references"]} == {
        "route-configured",
        "route-configured-2",
    }
    assert result.receipt["routes"]["configured"]["status"] == "conflicting"


def test_child_route_requested_configured_and_granted_agree_and_self_report_matches(
    tmp_path: Path,
) -> None:
    result = run_preflight(tmp_path, "configured-agrees", observations=eligible_observations())
    assert result.exit_code == EXIT_ACCEPTED, result.run.stderr
    gate = result.gate("route")
    assert gate["status"] == "pass"
    assert "configured route equals the requested route" in gate["detail"]
    routes = result.receipt["routes"]
    assert routes["requested"]["value"] == routes["configured"]["value"] == ROUTE
    assert routes["observed"]["value"] == ROUTE and routes["verdict"] == "match"
    assert result.receipt["accepted_as_authorized_execution"] is True


def test_child_route_conflicting_grants_are_not_unioned_into_permission(tmp_path: Path) -> None:
    # Two applicable, authority-backed child_route grants disagree; the request
    # names the route only the second one carries. A union would authorize it.
    source = eligible_source()
    source["statements"].append(
        {
            "id": "route-grant-2",
            "type": "grant",
            "subject": "child_route",
            "value": [OTHER_ROUTE],
            "authority": "synthetic operator steering",
            "applies_to": "*",
            "ref": "steering.md:route",
        }
    )
    statement(source, "route-requested")["value"] = OTHER_ROUTE
    statement(source, "route-configured")["value"] = OTHER_ROUTE
    result = run_preflight(
        tmp_path, "route-grant-conflict", source=source, observations=eligible_observations()
    )
    assert_blocked_without_launch(result, "route", "no winner is chosen")
    gate = result.gate("route")
    assert gate["status"] == "blocked"
    assert "child_route" in gate["detail"] and "not unioned" in gate["detail"]
    assert {r["statement_id"] for r in gate["references"]} == {"route-grant", "route-grant-2"}
    assert result.receipt["blocked_reasons"] == ["route:blocked"]
    assert result.receipt["routes"]["observed"]["status"] == "unknown"
    assert result.receipt["routes"]["verdict"] == "unknown"
    assert result.receipt["attempt_accounting"]["family_substitution"] is False


def test_child_route_grant_conflict_on_another_subject_does_not_block_the_route(
    tmp_path: Path,
) -> None:
    source = eligible_source()
    source["statements"] += [
        {
            "id": "author-route-a",
            "type": "grant",
            "subject": "author_route",
            "value": ROUTE,
            "authority": "operator",
            "applies_to": "*",
        },
        {
            "id": "author-route-b",
            "type": "grant",
            "subject": "author_route",
            "value": OTHER_ROUTE,
            "authority": "operator",
            "applies_to": "*",
        },
    ]
    result = run_preflight(
        tmp_path, "unrelated-grant-conflict", source=source, observations=eligible_observations()
    )
    assert result.exit_code == EXIT_ACCEPTED, result.run.stderr
    gate = result.gate("route")
    assert gate["status"] == "pass"
    assert {r["statement_id"] for r in gate["references"]} == {"route-grant"}


UNUSABLE_ALLOWANCE_VALUES: list[tuple[str, Any]] = [
    ("missing", "<absent>"),
    ("null", None),
    ("empty-string", ""),
    ("whitespace", "   "),
    ("empty-list", []),
    ("empty-object", {}),
]


@pytest.mark.parametrize(
    ("name", "value"), UNUSABLE_ALLOWANCE_VALUES, ids=[c[0] for c in UNUSABLE_ALLOWANCE_VALUES]
)
def test_preflight_allowance_without_a_usable_value_stays_unknown(
    tmp_path: Path, name: str, value: Any
) -> None:
    source = eligible_source()
    allowance = statement(source, "allowance")
    if value == "<absent>":
        del allowance["value"]
    else:
        allowance["value"] = value
    result = run_preflight(
        tmp_path, f"allowance-{name}", source=source, observations=eligible_observations()
    )
    assert_blocked_without_launch(result, "allowance", "no usable value")
    gate = result.gate("allowance")
    assert gate["status"] == "unknown"
    assert "none is invented" in gate["detail"]
    assert [r["statement_id"] for r in gate["references"]] == ["allowance"]
    assert result.receipt["blocked_reasons"] == ["allowance:unknown"]
    view = result.receipt["allowance"]
    assert view["status"] == "unknown"
    assert view["source"]["statement_id"] == "allowance"
    assert view["source"]["ref"] == "mission.md:testing-strategy"
    assert view["authority"] == "mission charter"
    assert view["value"] == (None if value == "<absent>" else value)
    # Nothing else changes: the ordinary supplied allowance still passes.
    others = {g["gate"]: g["status"] for g in result.receipt["gates"] if g["gate"] != "allowance"}
    assert set(others.values()) == {"pass"}, others


def test_child_route_absent_configured_stage_keeps_requested_only_behaviour(
    tmp_path: Path,
) -> None:
    source = eligible_source()
    _drop("route-configured")(source, {})
    result = run_preflight(
        tmp_path, "configured-absent", source=source, observations=eligible_observations()
    )
    assert result.exit_code == EXIT_ACCEPTED, result.run.stderr
    gate = result.gate("route")
    assert gate["status"] == "pass"
    assert "configured route is not stated" in gate["detail"]
    routes = result.receipt["routes"]
    assert routes["configured"] == {"status": "unknown", "value": None, "sources": []}
    assert routes["verdict"] == "match"


# --- VAL-EXEC-003: receipts -----------------------------------------------------


def _assert_non_evidence_receipt(receipt: dict[str, Any]) -> None:
    assert receipt["schema"] == "aragora-factory-execution-receipt/1"
    assert receipt["banner"].startswith("EXECUTION RECEIPT. NON-EVIDENCE")
    assert receipt["evidence"] is False and receipt["review_evidence"] is False
    assert receipt["authority_resolved"] is False
    assert receipt["expected_head"] == HEAD
    assert receipt["session"] == SESSION and receipt["feature_id"] == FEATURE
    for key in ("requested", "configured", "observed", "verdict"):
        assert key in receipt["routes"]
    assert "source" in receipt["allowance"] and "authority" in receipt["allowance"]
    assert isinstance(receipt["budgets"], list)
    assert "expires_at" in receipt["dispatch_deadline"]
    assert {"seconds", "mode", "exceeded"} <= set(receipt["command_deadline"])
    assert receipt["result"] in {
        "preflight_blocked",
        "success",
        "partial_output",
        "timeout",
        "transport_failure",
    }


def _assert_raw_bytes(result: PreflightRun, stdout: bytes, stderr: bytes) -> None:
    outputs = result.receipt["outputs"]
    [receipt_dir] = result.receipt_dirs
    for name, expected in (("stdout", stdout), ("stderr", stderr)):
        ref = outputs[name]
        assert ref["path"] == str(receipt_dir / f"{name}.bin")
        assert Path(ref["path"]).read_bytes() == expected
        assert ref["bytes"] == len(expected)
        assert ref["captured"].startswith("from child start")


def test_receipts_success_preserves_original_bytes(tmp_path: Path) -> None:
    result = run_preflight(tmp_path, "receipt-success", observations=eligible_observations())
    receipt = result.receipt
    _assert_non_evidence_receipt(receipt)
    assert receipt["result"] == "success" and result.exit_code == EXIT_ACCEPTED
    _assert_raw_bytes(result, STDOUT_BYTES, STDERR_BYTES)
    assert STDOUT_BYTES.endswith(b"\xf0\x9f")


def test_receipts_partial_output_keeps_bytes_emitted_before_early_exit(tmp_path: Path) -> None:
    marker = tmp_path / "receipt-partial" / "child-started.txt"
    result = run_preflight(
        tmp_path,
        "receipt-partial",
        observations=eligible_observations(),
        command=child_argv(exit_code=7, marker=marker),
    )
    receipt = result.receipt
    _assert_non_evidence_receipt(receipt)
    assert result.exit_code == EXIT_NOT_ACCEPTED
    assert receipt["result"] == "partial_output"
    assert receipt["child"]["returncode"] == 7
    assert "retained" in receipt["result_reason"]
    _assert_raw_bytes(result, STDOUT_BYTES, STDERR_BYTES)


def test_receipts_timeout_is_observed_after_natural_exit(tmp_path: Path) -> None:
    marker = tmp_path / "receipt-timeout" / "child-started.txt"
    result = run_preflight(
        tmp_path,
        "receipt-timeout",
        observations=eligible_observations(),
        command=child_argv(sleep=0.3, marker=marker),
        extra=["--deadline-seconds", "0.1"],
    )
    receipt = result.receipt
    _assert_non_evidence_receipt(receipt)
    assert result.exit_code == EXIT_NOT_ACCEPTED
    assert receipt["result"] == "timeout"
    assert receipt["command_deadline"] == {
        "seconds": 0.1,
        "mode": "observe",
        "enforcement": "none: overrun is observed after natural exit; no signal is sent",
        "exceeded": True,
    }
    assert receipt["child"]["returncode"] == 0  # exited on its own, never signalled
    assert receipt["child"]["elapsed_seconds"] >= 0.3
    assert receipt["wrapper_side_effects"] == {
        "signals_sent": [],
        "kills": 0,
        "restarts": 0,
        "cleanup": "none; every artifact in receipt_dir is retained",
    }
    _assert_raw_bytes(result, STDOUT_BYTES, STDERR_BYTES)


def test_receipts_transport_failure_when_child_cannot_start(tmp_path: Path) -> None:
    missing = tmp_path / "receipt-transport" / "no-such-executable"
    result = run_preflight(
        tmp_path,
        "receipt-transport",
        observations=eligible_observations(),
        command=[str(missing), "--anything"],
    )
    receipt = result.receipt
    _assert_non_evidence_receipt(receipt)
    assert result.exit_code == EXIT_NOT_ACCEPTED
    assert receipt["result"] == "transport_failure"
    assert receipt["child"]["launched"] is False
    assert receipt["child"]["launch_error"].startswith("FileNotFoundError")
    assert receipt["routes"]["observed"]["status"] == "unknown"
    # Output files were opened before the launch attempt and are retained empty.
    _assert_raw_bytes(result, b"", b"")


def test_receipts_preflight_block_is_recorded_with_context(tmp_path: Path) -> None:
    observations = eligible_observations()
    _head_drift({}, observations)
    result = run_preflight(tmp_path, "receipt-block", observations=observations)
    receipt = result.receipt
    _assert_non_evidence_receipt(receipt)
    assert receipt["result"] == "preflight_blocked"
    assert receipt["blocked_reasons"] == ["head:blocked"]
    assert receipt["allowance"]["status"] == "supplied"  # reproduced, not created
    assert receipt["observations"]["observed_keys"] == ["deadline", "dissent", "head"]


def test_receipts_two_invocations_are_additive_and_never_replace(tmp_path: Path) -> None:
    receipt_root = tmp_path / "shared-receipts"
    first = run_preflight(
        tmp_path, "additive-1", observations=eligible_observations(), receipt_root=receipt_root
    )
    [first_dir] = first.receipt_dirs
    first_hashes = {p.name: fx.sha256_of(p) for p in first_dir.iterdir()}

    marker = tmp_path / "additive-2" / "child-started.txt"
    second = run_preflight(
        tmp_path,
        "additive-2",
        observations=eligible_observations(),
        receipt_root=receipt_root,
        command=child_argv(stdout=b"second run\n", exit_code=2, marker=marker),
    )
    assert len(second.receipt_dirs) == 2
    [second_dir] = [d for d in second.receipt_dirs if d != first_dir]
    assert {p.name: fx.sha256_of(p) for p in first_dir.iterdir()} == first_hashes
    assert (first_dir / "stdout.bin").read_bytes() == STDOUT_BYTES
    assert (second_dir / "stdout.bin").read_bytes() == b"second run\n"
    second_receipt = json.loads((second_dir / "receipt.json").read_text(encoding="utf-8"))
    assert second_receipt["result"] == "partial_output"
    assert second_receipt["receipt_dir"] == str(second_dir)


def test_receipts_relative_receipt_dir_with_other_cwd_resolves_absolute_paths(
    tmp_path: Path,
) -> None:
    case_dir = tmp_path / "receipt-relative"
    case_dir.mkdir()
    other_cwd = case_dir / "elsewhere"
    other_cwd.mkdir()
    receipt_root = case_dir / "receipts"
    # The preflight process runs in REPO_ROOT, so this relative spelling names
    # receipt_root only from there; the child runs in other_cwd.
    relative_root = os.path.relpath(receipt_root, fx.REPO_ROOT)
    assert not Path(relative_root).is_absolute()
    result = run_preflight(
        tmp_path,
        "receipt-relative",
        observations=eligible_observations(),
        receipt_root=receipt_root,
        receipt_dir_arg=relative_root,
        extra=["--cwd", os.path.relpath(other_cwd, fx.REPO_ROOT)],
    )
    receipt = result.receipt
    _assert_non_evidence_receipt(receipt)
    assert result.exit_code == EXIT_ACCEPTED, result.run.stderr
    assert result.child_started is True
    assert receipt["result"] == "success"
    assert receipt["routes"]["verdict"] == "match"
    assert receipt["accepted_as_authorized_execution"] is True
    [receipt_dir] = result.receipt_dirs
    assert Path(receipt["receipt_dir"]).is_absolute()
    assert receipt["receipt_dir"] == str(receipt_dir)
    assert receipt["cwd"] == str(other_cwd) and Path(receipt["cwd"]).is_absolute()
    observed_source = receipt["routes"]["observed"]["source"]
    assert Path(observed_source).is_absolute()
    assert observed_source == str(receipt_dir / "child-route-observation.json")
    for name in ("stdout", "stderr"):
        assert Path(receipt["outputs"][name]["path"]).is_absolute()
    _assert_raw_bytes(result, STDOUT_BYTES, STDERR_BYTES)
    # Nothing was written relative to the child's working directory.
    assert sorted(p.name for p in other_cwd.iterdir()) == []


def test_receipts_text_output_names_the_receipt_and_non_evidence(tmp_path: Path) -> None:
    case_dir = tmp_path / "text"
    case_dir.mkdir()
    source_path = fx.write_source(case_dir, eligible_source())
    observations_path = case_dir / "observations.json"
    observations_path.write_text(json.dumps(eligible_observations()), encoding="utf-8")
    run = fx.run_cli(
        tmp_path,
        "text",
        PREFLIGHT,
        [
            "--source",
            str(source_path),
            "--feature",
            FEATURE,
            "--session",
            SESSION,
            "--expected-head",
            HEAD,
            "--observations",
            str(observations_path),
            "--receipt-dir",
            str(case_dir / "receipts"),
            "--",
            *child_argv(),
        ],
        sources=[source_path],
    )
    assert run.exit_code == EXIT_ACCEPTED, run.stderr
    text = run.text
    assert text.startswith("EXECUTION RECEIPT. NON-EVIDENCE")
    assert "result: success  accepted_as_authorized_execution: True" in text
    assert "verdict=match" in text
    assert "evidence: false; authority_resolved: false" in text


# --- VAL-EXEC-004: preservation -------------------------------------------------


@pytest.mark.parametrize(
    ("name", "command"),
    [
        (
            "collector-script",
            [
                sys.executable,
                str(COLLECTOR),
                "--repo",
                "synaptent/aragora",
                "--pr",
                "424242",
                "--reviewers",
                "claude",
                "openai",
                "--json",
            ],
        ),
        (
            "collector-subcommand",
            [
                sys.executable,
                "-m",
                "aragora.cli.main",
                "review-queue",
                "collect-evidence",
                "--pr",
                "424242",
            ],
        ),
        (
            "collector-module",
            [
                sys.executable,
                "-m",
                "scripts.collect_quorum_evidence",
                "--repo",
                "synaptent/aragora",
                "--pr",
                "424242",
            ],
        ),
        (
            "collector-module-attached",
            [
                sys.executable,
                "-mscripts.collect_quorum_evidence",
                "--repo",
                "synaptent/aragora",
                "--pr",
                "424242",
            ],
        ),
    ],
)
def test_preservation_destructive_trusted_collector_is_refused_before_launch(
    tmp_path: Path, name: str, command: list[str]
) -> None:
    result = run_preflight(
        tmp_path, f"preservation-{name}", observations=eligible_observations(), command=command
    )
    assert_blocked_without_launch(result, "preservation", "trusted collector")
    detail = result.gate("preservation")["detail"]
    assert "finally" in detail
    assert "TMPDIR relocation, polling and interception do not preserve" in detail
    assert "NOT approved or implemented" in detail
    receipt = result.receipt
    assert receipt["blocked_reasons"] == ["preservation:blocked"]
    assert receipt["command"] == command
    # Nothing under the case dir looks like collector scratch or reviewer output.
    case_dir = result.run.case_dir
    assert not list((case_dir / "tmp").iterdir())


def test_preservation_terminating_deadline_mode_is_refused(tmp_path: Path) -> None:
    result = run_preflight(
        tmp_path,
        "preservation-terminate",
        observations=eligible_observations(),
        extra=["--deadline-seconds", "5", "--deadline-mode", "terminate"],
    )
    assert_blocked_without_launch(result, "command_deadline", "cannot impose a hard deadline")
    assert result.receipt["command_deadline"]["enforcement"] == "refused"
    assert result.receipt["blocked_reasons"] == ["command_deadline:blocked"]


@pytest.mark.parametrize(
    ("name", "flag_tokens"),
    [("separate", ["--overall-timeout", "5"]), ("equals", ["--overall-timeout=5"])],
)
def test_preservation_overall_timeout_flag_is_refused_as_unsafe_deadline(
    tmp_path: Path, name: str, flag_tokens: list[str]
) -> None:
    marker = tmp_path / f"preservation-overall-{name}" / "child-started.txt"
    result = run_preflight(
        tmp_path,
        f"preservation-overall-{name}",
        observations=eligible_observations(),
        command=[*child_argv(marker=marker), *flag_tokens],
    )
    assert_blocked_without_launch(result, "command_deadline", "--overall-timeout")
    assert result.receipt["command_deadline"]["enforcement"] == "refused"
    assert "killpg" in result.gate("command_deadline")["detail"]


def test_preservation_safe_timeout_keeps_bytes_and_sends_no_signal(tmp_path: Path) -> None:
    marker = tmp_path / "preservation-safe-timeout" / "child-started.txt"
    result = run_preflight(
        tmp_path,
        "preservation-safe-timeout",
        observations=eligible_observations(),
        command=child_argv(sleep=0.3, marker=marker),
        extra=["--deadline-seconds", "0.1", "--deadline-mode", "observe"],
    )
    receipt = result.receipt
    assert result.exit_code == EXIT_NOT_ACCEPTED
    assert receipt["result"] == "timeout" and receipt["child"]["returncode"] == 0
    assert receipt["wrapper_side_effects"]["signals_sent"] == []
    assert receipt["wrapper_side_effects"]["kills"] == 0
    assert receipt["wrapper_side_effects"]["restarts"] == 0
    assert "sent no signal" in receipt["result_reason"]
    _assert_raw_bytes(result, STDOUT_BYTES, STDERR_BYTES)
    assert result.gate("preservation")["status"] == "pass"
    assert (
        "guarantees retention only of what it captures itself"
        in (result.gate("preservation")["detail"])
    )
