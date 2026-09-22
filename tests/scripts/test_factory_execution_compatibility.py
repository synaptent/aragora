"""Compatibility fixture: the additive Factory execution surfaces leave trusted
collector, prepared-evidence and review-body interfaces unchanged, and keep
execution receipts separate from evidence.

Every collector case runs the real ``scripts/collect_quorum_evidence.py``
``__main__`` with real argv through ``tests/scripts/factory_execution_boundaries.py``,
which replaces only the declared external-process and unsafe-syscall boundaries
(no reviewer, GitHub or network contact; no deletion). The preflight case runs
the real ``scripts/factory_execution_preflight.py`` around the naturally
terminating synthetic child. All outputs are SYNTHETIC and NON-EVIDENCE; a
passing case says the interfaces still line up, not that any review happened.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from tests.scripts import factory_execution_fixtures as fx
from tests.scripts import test_factory_execution_characterization as char

PREFLIGHT = fx.REPO_ROOT / "scripts" / "factory_execution_preflight.py"
CHILD = fx.REPO_ROOT / "tests" / "scripts" / "factory_execution_synthetic_child.py"
TRUSTED_SOURCES = (
    fx.REPO_ROOT / "aragora" / "swarm" / "quorum_evidence.py",
    fx.REPO_ROOT / "aragora" / "swarm" / "merge_quorum_io.py",
    fx.REPO_ROOT / "scripts" / "collect_quorum_evidence.py",
    fx.REPO_ROOT / "scripts" / "settle_one_pr.py",
)

# The collector's argv surface as shipped; the additive wrappers reuse it verbatim.
COLLECTOR_OPTIONS = {
    "--repo",
    "--pr",
    "--reviewers",
    "--author",
    "--apply",
    "--reviewer-timeout",
    "--overall-timeout",
    "--prepared-json",
    "--json",
    "--post-advisory-summary",
    "--help",
}

# Fields a prepared collect-evidence artifact carries, per CollectOutcome.to_dict.
OUTCOME_KEYS = {
    "action",
    "action_reason",
    "counting_families",
    "dissenting_families",
    "failures",
    "has_supportive_quorum",
    "head_committed_at",
    "head_sha",
    "items",
    "mode",
    "orchestration_timeout",
    "overall_timeout_seconds",
    "policy_version",
    "post_errors",
    "posted_families",
    "pr_number",
    "quorum_rerun",
    "repo",
    "supportive_families",
    "tier",
    "tiered_gate",
    "timed_out_families",
}
ADVISORY_KEYS = {
    "advisory_posted",
    "advisory_comment_url",
    "advisory_reason",
    "advisory_edited",
}
ITEM_KEYS = {
    "body",
    "counted_reviewer_ids",
    "family",
    "grounded",
    "problems",
    "prompt_grounded",
    "severity_gated",
    "verdict",
    "would_count",
}
EVIDENCE_ONLY_KEYS = {"items", "posted_families", "would_count", "counted_reviewer_ids", "verdict"}

SESSION = "synthetic-worker-session-40da"
HEAD = "c" * 40
ROUTE = "custom:VP:-Fable-5.1-0"
FEATURE = "tier-aware-diagnostics-and-preserved-interfaces"


def _collector_help(tmp_path: Path) -> subprocess.CompletedProcess[bytes]:
    case_dir = tmp_path / "collector-help"
    case_dir.mkdir(parents=True)
    argv = [sys.executable, str(char.COLLECTOR), "--help"]
    proc = subprocess.run(
        argv,
        cwd=fx.REPO_ROOT,
        env=fx.sanitized_env(case_dir),
        capture_output=True,
        check=False,
        timeout=fx.CHILD_GUARD_SECONDS,
    )
    (case_dir / "stdout.bin").write_bytes(proc.stdout)
    (case_dir / "stderr.bin").write_bytes(proc.stderr)
    (case_dir / "exit.txt").write_text(f"{proc.returncode}\n", encoding="utf-8")
    return proc


def test_collector_argv_surface_is_unchanged(tmp_path: Path) -> None:
    proc = _collector_help(tmp_path)
    text = proc.stdout.decode("utf-8")

    assert proc.returncode == 0, proc.stderr
    assert text.startswith("usage: collect_quorum_evidence.py [-h] --repo REPO --pr PR")
    # Declared options are the ones argparse lists at the start of a line in the
    # options section; prose wraps `--post-advisory-summary` and is ignored.
    options_section = text.split("\noptions:\n", 1)[1]
    options = set(re.findall(r"^\s+(?:-h, )?(--[a-z][a-z-]*[a-z])", options_section, re.M))
    assert options == COLLECTOR_OPTIONS
    # No additive option leaked into the trusted collector.
    assert not any("receipt" in option or "factory" in option for option in options)


def test_prepared_artifact_round_trips_through_the_unchanged_collector(tmp_path: Path) -> None:
    collected = char.run_collector(
        tmp_path,
        "collect",
        scenario="retention_unlink",
        entry_argv=char.collector_argv("--reviewers", "claude", "openai", "--json"),
    )
    outcome = collected.outcome
    prepared_path = collected.case_dir / "stdout.bin"

    assert collected.exit_code == 1
    assert set(outcome) == OUTCOME_KEYS | ADVISORY_KEYS
    assert outcome["mode"] == "collect_evidence"
    assert [item["family"] for item in outcome["items"]] == ["claude", "openai"]
    assert all(set(item) == ITEM_KEYS for item in outcome["items"])
    assert all(item["would_count"] is False for item in outcome["items"])

    replayed = char.run_collector(
        tmp_path,
        "prepared",
        scenario="retention_unlink",
        entry_argv=char.collector_argv("--prepared-json", str(prepared_path), "--json"),
    )
    replay = replayed.outcome

    assert replayed.exit_code == 1
    assert set(replay) == set(outcome)
    assert replay["items"] == outcome["items"]
    assert replay["failures"] == outcome["failures"] == []
    assert replay["head_sha"] == outcome["head_sha"] == char.SYNTHETIC_HEAD
    assert replay["tier"] == outcome["tier"] == 2
    assert replay["action"] == "prepare"
    assert replay["action_reason"] == "dry-run; re-run with --apply to post"
    assert replay["posted_families"] == [] and replay["post_errors"] == []
    # Prepared replay re-fetches context/tier and re-lints, but runs no reviewer.
    names = [call["argv"][0].rsplit("/", 1)[-1] for call in replayed.record["process_calls"]]
    assert "claude" not in names and "codex" not in names
    assert [call["argv"][1:3] for call in replayed.calls("gh")] == [
        ["pr", "view"],
        ["pr", "checks"],
    ]
    assert replayed.record["refused_calls"] == []
    assert replayed.record["real_processes_started"] == 0
    # The prepared artifact bytes were not modified by being replayed.
    assert prepared_path.read_bytes() == collected.stdout


def test_review_bodies_keep_their_identity_lines_and_carry_no_receipt_text(
    tmp_path: Path,
) -> None:
    run = char.run_collector(
        tmp_path,
        "bodies",
        scenario="retention_unlink",
        entry_argv=char.collector_argv("--reviewers", "claude", "openai", "--json"),
    )
    items = run.outcome["items"]

    assert run.exit_code == 1
    for item, heading, family in (
        (items[0], "## Claude independent model review", "claude"),
        (items[1], "## ", "openai"),
    ):
        body = item["body"]
        assert item["family"] == family
        assert body.startswith(heading)
        assert f"\nModel family: {family}\n" in body
        assert f"PR: #{char.SYNTHETIC_PR}." in body
        assert f"Head: {char.SYNTHETIC_HEAD[:7]} ({char.SYNTHETIC_HEAD})" in body
        assert "Observed runtime route: synthetic-child-route" in body
        assert item["verdict"] == "unknown" and item["would_count"] is False
        assert item["counted_reviewer_ids"] == []
        for receipt_marker in (
            "EXECUTION RECEIPT",
            "aragora-factory-execution-receipt",
            "accepted_as_authorized_execution",
        ):
            assert receipt_marker not in body


def _eligible_source() -> dict[str, Any]:
    return {
        "schema": fx.SCHEMA,
        "source_id": "mission",
        "origin": "synthetic mission projection for compatibility tests",
        "statements": [
            {
                "id": "feature",
                "type": "feature",
                "feature_id": FEATURE,
                "title": "Tier-aware diagnostics and preserved interfaces",
                "acceptance": ["VAL-CROSS-001"],
                "applies_to": [FEATURE],
            },
            {
                "id": "route-grant",
                "type": "grant",
                "subject": "child_route",
                "value": [ROUTE],
                "authority": "operator UI-saved model settings",
                "applies_to": "*",
            },
            {
                "id": "allowance",
                "type": "grant",
                "subject": "execution_allowance",
                "value": "synthetic compatibility allowance (no live proof)",
                "authority": "mission charter",
                "applies_to": [FEATURE],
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
            },
            {
                "id": "owner",
                "type": "ownership",
                "kind": "shared",
                "owner_session": SESSION,
                "applies_to": "*",
            },
            {"id": "rr", "type": "route", "stage": "requested", "value": ROUTE, "applies_to": "*"},
            {"id": "rc", "type": "route", "stage": "configured", "value": ROUTE, "applies_to": "*"},
        ],
    }


def _eligible_observations() -> dict[str, Any]:
    return {
        "schema": "aragora-factory-execution-observations/1",
        "observations": {
            "head": {"value": HEAD, "observed_by": "synthetic gh pr view"},
            "dissent": {"unresolved": False, "observed_by": "synthetic merge-packet"},
            "deadline": {
                "expires_at": "2026-09-22T18:00:00+00:00",
                "now": "2026-09-22T06:00:00+00:00",
            },
        },
    }


def _write_receipt(tmp_path: Path) -> tuple[fx.CliRun, Path]:
    inputs = tmp_path / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    source = fx.write_source(inputs, _eligible_source())
    observations = fx.write_source(inputs, _eligible_observations(), name="observations")
    receipt_root = tmp_path / "receipts"
    args = [
        "--source",
        str(source),
        "--feature",
        FEATURE,
        "--session",
        SESSION,
        "--expected-head",
        HEAD,
        "--observations",
        str(observations),
        "--receipt-dir",
        str(receipt_root),
        "--json",
        "--",
        sys.executable,
        str(CHILD),
        "--stdout-hex",
        b"synthetic child\n".hex(),
        "--stderr-hex",
        b"".hex(),
        "--exit",
        "0",
        "--route",
        ROUTE,
    ]
    run = fx.run_cli(tmp_path, "preflight", PREFLIGHT, args, sources=[source, observations])
    [receipt_dir] = [p for p in receipt_root.iterdir() if p.is_dir()]
    return run, receipt_dir / "receipt.json"


def test_execution_receipt_is_separate_from_prepared_evidence(tmp_path: Path) -> None:
    run, receipt_path = _write_receipt(tmp_path)
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))

    assert run.exit_code == 0 and run.sources_unchanged
    assert receipt["schema"] == "aragora-factory-execution-receipt/1"
    assert receipt["banner"].startswith("EXECUTION RECEIPT. NON-EVIDENCE")
    assert receipt["evidence"] is False and receipt["review_evidence"] is False
    assert receipt["authority_resolved"] is False
    # No evidence vocabulary in a receipt, and no receipt vocabulary in evidence.
    assert not (set(receipt) & EVIDENCE_ONLY_KEYS)
    assert not (set(receipt) & OUTCOME_KEYS)
    assert "repo" not in receipt and "pr_number" not in receipt

    rejected = char.run_collector(
        tmp_path,
        "receipt-as-prepared",
        scenario="retention_unlink",
        entry_argv=char.collector_argv("--prepared-json", str(receipt_path), "--json"),
    )
    outcome = rejected.outcome

    # The unchanged loader refuses the receipt before any context fetch or lint;
    # nothing is counted, posted or even looked up.
    assert rejected.exit_code == 1
    assert outcome["mode"] == "collect_evidence"
    assert outcome["error"] == "prepared evidence artifact missing repo"
    assert "items" not in outcome and "posted_families" not in outcome
    assert rejected.record["process_calls"] == []
    assert rejected.record["unlink_attempts"] == []
    assert receipt_path.read_text(encoding="utf-8") == json.dumps(receipt, indent=2) + "\n"


def test_additive_surfaces_neither_import_nor_patch_trusted_code() -> None:
    additive = sorted(fx.REPO_ROOT.glob("scripts/*factory_execution*.py"))
    assert len(additive) >= 6, [p.name for p in additive]
    for path in additive:
        source = path.read_text(encoding="utf-8")
        assert "aragora.swarm" not in source, path.name
        # The explainer documents settle_one_pr.py as its input format; it never
        # imports or executes it.
        assert not re.search(r"(import|from)\s+settle_one_pr", source), path.name
        assert "monkeypatch" not in source and "runpy" not in source, path.name
        assert "unlink(" not in source and ".kill(" not in source, path.name
        assert "send_signal" not in source and "terminate(" not in source, path.name
    for path in TRUSTED_SOURCES:
        source = path.read_text(encoding="utf-8")
        assert "factory_execution" not in source, path.name
        assert "EXECUTION RECEIPT" not in source, path.name
