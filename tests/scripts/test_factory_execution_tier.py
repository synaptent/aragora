"""Real-entrypoint tests for ``scripts/explain_factory_execution_tier.py``.

The report under explanation is produced by running the actual
``scripts/settle_one_pr.py`` dry run (``--no-live --no-validate --json``) on a
synthetic packet, so the two Tier-3 strings come from trusted code rather than
from a hand-written fixture. Rejected cases mutate a copy of that report; the
original report bytes are hashed before and after every explainer run. Gate
observations are SYNTHETIC documents describing what an independent probe
would have reported; nothing here contacts GitHub, a mailbox or a reviewer.
Every case is diagnostic only. No result is merge, settlement or policy
authority, and the explainer cannot emit one.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from tests.scripts import factory_execution_fixtures as fx
from tests.scripts import test_factory_execution_characterization as char

EXPLAIN = fx.REPO_ROOT / "scripts" / "explain_factory_execution_tier.py"

PR = char.PR_10137
HEAD = char.PR_10137_HEAD
REPORT_ONLY = char.TIER3_REPORT_ONLY
EXCLUDED = char.TIER3_EXCLUDED
REASONS = char.TIER3_REASONS
GATES_SCHEMA = "aragora-factory-execution-tier-gates/1"
GATE_NAMES = ("head", "owner", "mailbox", "required_checks", "merge_packet")
OBSERVED_AT = "2026-09-22T06:00:00Z"

EXIT_EXPLAINED = 0
EXIT_NOT_EXPLAINABLE = 1
EXIT_INPUT = 2


def positive_gates(pr: int = PR, head: str = HEAD) -> dict[str, Any]:
    def gate(**fields: Any) -> dict[str, Any]:
        return {"status": "pass", "observed_at": OBSERVED_AT, **fields}

    return {
        "schema": GATES_SCHEMA,
        "pr_number": pr,
        "gates": {
            "head": gate(value=head, observed_by="synthetic gh pr view --json headRefOid"),
            "owner": gate(
                conflict=False,
                owner_session="synthetic-steward",
                observed_by="synthetic identify_lane_owner.py",
            ),
            "mailbox": gate(
                message_present=False,
                observed_by="synthetic read_operator_steering.py --no-receipt",
            ),
            "required_checks": gate(all_passed=True, observed_by="synthetic gh pr checks"),
            "merge_packet": gate(
                pr_number=pr, head_sha=head, observed_by="synthetic review-queue merge-packet"
            ),
        },
    }


@pytest.fixture(scope="module")
def settle_report(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, Any]]:
    """One real ``settle_one_pr.py`` dry run for PR 10137 at the scoped head."""
    tmp_path = tmp_path_factory.mktemp("settle-10137")
    run = char.run_settle(
        tmp_path,
        "settle-10137",
        char.packet(char.packet_entry(PR, head=HEAD, tier=3)),
        pr=PR,
    )
    assert run.exit_code == 0, run.stderr
    report = run.outcome
    # The trusted CLI itself emits exactly the two strings and the single reason.
    assert report["blockers"] == [REPORT_ONLY, EXCLUDED]
    assert [e["reasons"] for e in report["policy_exclusions"]] == [REASONS]
    assert not any(k in report for k in ("owner_check", "mailbox_check", "pr_view_check"))
    return run.case_dir / "stdout.bin", report


def write_json(directory: Path, name: str, payload: dict[str, Any]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def run_explain(
    tmp_path: Path,
    name: str,
    *,
    report: Path,
    gates: Path | None,
    extra: list[str] | None = None,
) -> fx.CliRun:
    args = ["--report", str(report), "--json"]
    if gates is not None:
        args += ["--gates", str(gates)]
    args += extra or []
    sources = [report] + ([gates] if gates is not None else [])
    run = fx.run_cli(tmp_path, name, EXPLAIN, args, sources=sources)
    assert run.sources_unchanged, "explainer must never write into its inputs"
    return run


def gate_statuses(payload: dict[str, Any]) -> dict[str, str]:
    return {g["gate"]: g["status"] for g in payload["gates"]}


def assert_never_authorizes(payload: dict[str, Any]) -> None:
    assert payload["authority"] == {
        "merge_authorized": False,
        "settlement_authority": False,
        "tier_policy_changed": False,
        "evidence": False,
        "review_evidence": False,
        "authority_resolved": False,
    }
    assert payload["execution_path"] == "report-only"
    assert "NON-AUTHORITATIVE" in payload["banner"]
    assert payload["fixture"] == {
        "pr_number": PR,
        "head_sha": HEAD,
        "tolerated_blockers": [REPORT_ONLY, EXCLUDED],
        "policy_exclusion_reasons": REASONS,
        "note": "fixture/reference only; tolerable exclusions, not proof of any gate",
    }
    # The explainer's own prose never emits an authorizing phrase; the echoed
    # report view is excluded because it reproduces input verbatim.
    own = {k: v for k, v in payload.items() if k not in ("report", "inputs")}
    serialized = json.dumps(own).lower()
    for forbidden in ("merge approved", "approve merge", "settled", "gh pr merge"):
        assert forbidden not in serialized, forbidden


# --- eligible explanation ----------------------------------------------------------


def test_exact_fixture_with_positive_gates_is_explained_but_not_authorized(
    tmp_path: Path, settle_report: tuple[Path, dict[str, Any]]
) -> None:
    report_path, _ = settle_report
    gates = write_json(tmp_path / "inputs", "gates.json", positive_gates())
    output = tmp_path / "inputs" / "explanation.json"
    run = run_explain(
        tmp_path,
        "eligible",
        report=report_path,
        gates=gates,
        extra=["--output", str(output)],
    )
    payload = run.json

    assert run.exit_code == EXIT_EXPLAINED
    assert payload["result"] == "scoped_exclusion_explained"
    assert payload["shape"] == {"matches": True, "problems": []}
    assert gate_statuses(payload) == dict.fromkeys(GATE_NAMES, "pass")
    assert payload["binding_blockers"] == []
    assert payload["report"]["blockers"] == [REPORT_ONLY, EXCLUDED]
    assert payload["report"]["policy_exclusions"][0]["reasons"] == REASONS
    # The trusted dry run skipped its live probes; the explanation says so and
    # relies only on the independently supplied observations.
    assert payload["report_probes_skipped"] is True
    assert payload["report"]["live_probe_fields_present"] == []
    assert [v["status"] for v in payload["report"]["skipped_or_unpassed_validation"]] == [
        "skipped",
        "skipped",
    ]
    assert all(g["observed_by"].startswith("synthetic") for g in payload["gates"])
    assert payload["inputs"]["report"]["sha256"] == fx.sha256_of(report_path)
    assert payload["inputs"]["gates"]["supplied_gates"] == sorted(GATE_NAMES)
    assert json.loads(output.read_text(encoding="utf-8"))["result"] == payload["result"]
    assert_never_authorizes(payload)


def test_text_rendering_states_non_authority(
    tmp_path: Path, settle_report: tuple[Path, dict[str, Any]]
) -> None:
    report_path, _ = settle_report
    gates = write_json(tmp_path / "inputs", "gates.json", positive_gates())
    run = fx.run_cli(
        tmp_path,
        "eligible-text",
        EXPLAIN,
        ["--report", str(report_path), "--gates", str(gates)],
        sources=[report_path, gates],
    )
    text = run.text

    assert run.exit_code == EXIT_EXPLAINED and run.sources_unchanged
    assert text.startswith("TIER EXPLANATION. NON-AUTHORITATIVE")
    assert "result: scoped_exclusion_explained  execution_path: report-only" in text
    assert text.count("[pass]") == 5
    assert "(none beyond the two tolerated exclusion strings)" in text
    assert "merge_authorized=false settlement_authority=false tier_policy_changed=false" in text


def test_output_refuses_to_overwrite_an_existing_file(
    tmp_path: Path, settle_report: tuple[Path, dict[str, Any]]
) -> None:
    report_path, _ = settle_report
    gates = write_json(tmp_path / "inputs", "gates.json", positive_gates())
    existing = tmp_path / "inputs" / "existing.json"
    existing.write_text("prior artifact\n", encoding="utf-8")
    run = run_explain(
        tmp_path,
        "overwrite-refused",
        report=report_path,
        gates=gates,
        extra=["--output", str(existing)],
    )

    assert run.exit_code == EXIT_INPUT
    assert b"refusing to overwrite" in run.stderr
    assert existing.read_text(encoding="utf-8") == "prior artifact\n"


# --- rejected report shapes ----------------------------------------------------------


def _with(report: dict[str, Any], **changes: Any) -> dict[str, Any]:
    mutated = copy.deepcopy(report)
    mutated.update(changes)
    return mutated


def _exclusion(pr: int = PR, head: str = HEAD, reasons: list[str] | None = None) -> dict[str, Any]:
    return {
        "pr_number": pr,
        "title": f"PR {pr} synthetic fixture",
        "head_sha": head,
        "reasons": REASONS if reasons is None else reasons,
    }


REJECTED_REPORTS: list[tuple[str, dict[str, Any], list[str]]] = [
    (
        "wrong-pr",
        {"selected_pr": PR + 1, "policy_exclusions": [_exclusion(pr=PR + 1)]},
        ["wrong PR", "policy exclusion names a different PR or head"],
    ),
    (
        "wrong-head",
        {"head_sha": "a" * 40, "policy_exclusions": [_exclusion(head="a" * 40)]},
        ["wrong head", "policy exclusion names a different PR or head"],
    ),
    (
        "tier4-near-match",
        {
            "blockers": ["Tier 4 requires report-only handling", "excluded_by_policy: Tier 4"],
            "policy_exclusions": [_exclusion(reasons=["Tier 4"])],
        },
        ["blockers are not exactly the two scoped strings", "policy-exclusion reasons"],
    ),
    (
        "near-match-case",
        {"blockers": ["tier 3 requires report-only handling", EXCLUDED]},
        ["blockers are not exactly the two scoped strings"],
    ),
    (
        "missing-second-string",
        {"blockers": [REPORT_ONLY]},
        ["blockers are not exactly the two scoped strings: missing=['excluded_by_policy: Tier 3']"],
    ),
    (
        "missing-first-string",
        {"blockers": [EXCLUDED]},
        ["missing=['Tier 3 requires report-only handling']"],
    ),
    (
        "extra-blocker-dissent",
        {"blockers": [REPORT_ONLY, "unresolved_dissent=true", EXCLUDED]},
        ["extra=['unresolved_dissent=true']"],
    ),
    (
        "extra-exclusion-reason",
        {"policy_exclusions": [_exclusion(reasons=["Tier 3", "explicitly excluded"])]},
        ['policy-exclusion reasons are not exactly ["Tier 3"]'],
    ),
    (
        "second-exclusion",
        {"policy_exclusions": [_exclusion(), _exclusion(pr=PR + 5)]},
        ["across 2 exclusion(s)"],
    ),
    (
        "no-exclusion",
        {"policy_exclusions": []},
        ["across 0 exclusion(s)"],
    ),
    (
        "suggested-command",
        {"suggested_commands": ["gh pr merge 10137 --squash"]},
        ["report carries suggested commands"],
    ),
]


@pytest.mark.parametrize(("name", "changes", "expected"), REJECTED_REPORTS)
def test_rejected_report_shapes_fail_closed_even_with_positive_gates(
    tmp_path: Path,
    settle_report: tuple[Path, dict[str, Any]],
    name: str,
    changes: dict[str, Any],
    expected: list[str],
) -> None:
    _, original = settle_report
    mutated = _with(original, **changes)
    report_path = write_json(tmp_path / "inputs", f"{name}.json", mutated)
    gates = write_json(tmp_path / "inputs", "gates.json", positive_gates())
    run = run_explain(tmp_path, name, report=report_path, gates=gates)
    payload = run.json

    assert run.exit_code == EXIT_NOT_EXPLAINABLE
    assert payload["result"] == "not_explainable"
    assert payload["shape"]["matches"] is False
    for fragment in expected:
        assert any(fragment in problem for problem in payload["shape"]["problems"]), (
            fragment,
            payload["shape"]["problems"],
        )
    # Everything not tolerated stays binding: extra blocker strings are listed verbatim.
    for blocker in mutated["blockers"]:
        if blocker not in (REPORT_ONLY, EXCLUDED):
            assert blocker in payload["binding_blockers"]
    assert payload["binding_blockers"], "a rejected shape always leaves a binding blocker"
    assert b"not explainable:" in run.stderr
    assert_never_authorizes(payload)


# --- gates: skipped, missing, blocked or inconsistent ---------------------------------


def _gates_with(name: str, **fields: Any) -> dict[str, Any]:
    document = positive_gates()
    document["gates"][name] = {**document["gates"][name], **fields}
    return document


def _gates_without(name: str) -> dict[str, Any]:
    document = positive_gates()
    del document["gates"][name]
    return document


GATE_CASES: list[tuple[str, dict[str, Any] | None, dict[str, str], str]] = [
    ("no-gates-document", None, dict.fromkeys(GATE_NAMES, "unknown"), "no independent observation"),
    ("head-skipped", _gates_with("head", status="skipped"), {"head": "unknown"}, "not a pass"),
    ("owner-missing", _gates_without("owner"), {"owner": "unknown"}, "not observed"),
    (
        "mailbox-message-present",
        _gates_with("mailbox", status="blocked", detail="operator steering message exists"),
        {"mailbox": "blocked"},
        "operator steering message exists",
    ),
    (
        "mailbox-pass-without-positive-field",
        _gates_with("mailbox", message_present=None),
        {"mailbox": "blocked"},
        "message_present=false",
    ),
    (
        "required-checks-failed",
        _gates_with("required_checks", status="blocked", detail="2 required checks failing"),
        {"required_checks": "blocked"},
        "2 required checks failing",
    ),
    (
        "required-checks-pass-but-not-all",
        _gates_with("required_checks", all_passed=False),
        {"required_checks": "blocked"},
        "all_passed=true",
    ),
    (
        "head-pass-with-drifted-value",
        _gates_with("head", value="d" * 40),
        {"head": "blocked"},
        "is not the fixture head",
    ),
    (
        "merge-packet-other-pr",
        _gates_with("merge_packet", pr_number=PR + 1),
        {"merge_packet": "blocked"},
        f"names PR {PR + 1}",
    ),
    (
        "owner-conflict",
        _gates_with("owner", conflict=True),
        {"owner": "blocked"},
        "conflict=false",
    ),
    (
        "pass-without-observer",
        _gates_with("head", observed_by=""),
        {"head": "unknown"},
        "names no observer",
    ),
    (
        "unrecognized-status",
        _gates_with("merge_packet", status="ok"),
        {"merge_packet": "unknown"},
        "neither pass nor blocked",
    ),
]


@pytest.mark.parametrize(("name", "gates_document", "expected_statuses", "fragment"), GATE_CASES)
def test_skipped_missing_or_blocked_gates_fail_closed(
    tmp_path: Path,
    settle_report: tuple[Path, dict[str, Any]],
    name: str,
    gates_document: dict[str, Any] | None,
    expected_statuses: dict[str, str],
    fragment: str,
) -> None:
    report_path, _ = settle_report
    gates = (
        write_json(tmp_path / "inputs", f"{name}.json", gates_document)
        if gates_document is not None
        else None
    )
    run = run_explain(tmp_path, name, report=report_path, gates=gates)
    payload = run.json
    statuses = gate_statuses(payload)

    assert run.exit_code == EXIT_NOT_EXPLAINABLE
    assert payload["result"] == "not_explainable"
    # The report itself still fits the fixture; only the independent gates fail.
    assert payload["shape"] == {"matches": True, "problems": []}
    for gate_name, status in expected_statuses.items():
        assert statuses[gate_name] == status, (gate_name, statuses)
    for gate_name in GATE_NAMES:
        if gate_name not in expected_statuses:
            assert statuses[gate_name] == "pass", (gate_name, statuses)
    details = " | ".join(g["detail"] for g in payload["gates"])
    assert fragment in details, details
    for gate_name, status in expected_statuses.items():
        assert f"gate {gate_name}: {status}" in payload["binding_blockers"]
    assert_never_authorizes(payload)


def test_gate_document_for_another_pr_is_binding(
    tmp_path: Path, settle_report: tuple[Path, dict[str, Any]]
) -> None:
    report_path, _ = settle_report
    document = positive_gates()
    document["pr_number"] = PR + 1
    gates = write_json(tmp_path / "inputs", "other-pr-gates.json", document)
    run = run_explain(tmp_path, "gates-other-pr", report=report_path, gates=gates)
    payload = run.json

    assert run.exit_code == EXIT_NOT_EXPLAINABLE
    assert payload["shape"]["matches"] is True
    assert payload["binding_blockers"] == [
        f"gate observations target PR {PR + 1} but the report selected {PR}"
    ]
    assert_never_authorizes(payload)


@pytest.mark.parametrize(
    ("name", "document", "fragment"),
    [
        (
            "unrecognized-gate",
            {
                **positive_gates(),
                "gates": {**positive_gates()["gates"], "vibes": {"status": "pass"}},
            },
            b"unrecognized gate(s) ['vibes']",
        ),
        ("wrong-schema", {**positive_gates(), "schema": "something-else/1"}, b"schema must be"),
        ("gates-not-object", {**positive_gates(), "gates": []}, b"'gates' must be an object"),
    ],
)
def test_unusable_gate_documents_are_input_errors(
    tmp_path: Path,
    settle_report: tuple[Path, dict[str, Any]],
    name: str,
    document: dict[str, Any],
    fragment: bytes,
) -> None:
    report_path, _ = settle_report
    gates = write_json(tmp_path / "inputs", f"{name}.json", document)
    run = run_explain(tmp_path, name, report=report_path, gates=gates)

    assert run.exit_code == EXIT_INPUT
    assert run.stdout == b""
    assert fragment in run.stderr


def test_unusable_report_is_an_input_error(tmp_path: Path) -> None:
    report_path = write_json(tmp_path / "inputs", "bad-report.json", {"selected_pr": PR})
    run = run_explain(tmp_path, "bad-report", report=report_path, gates=None)

    assert run.exit_code == EXIT_INPUT
    assert run.stdout == b""
    assert b"'blockers' must be a list" in run.stderr
