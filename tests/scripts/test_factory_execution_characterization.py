"""Real-entrypoint characterization of Factory execution failure shapes.

Every CLI case runs the actual script ``__main__`` with real argv in a child
Python process whose credentials are stripped. The trusted collector is driven
through ``tests/scripts/factory_execution_boundaries.py``, which replaces only
the declared external-process and unsafe-syscall boundaries; nothing here mocks
the command under test or contacts a reviewer, GitHub or the network.

Raw stdout/stderr bytes, exits, argv and the boundary record are retained
under each case directory (pytest basetemp with retention ``all``). These
tests describe current behavior, including defects; a passing case is not a
claim that the collector already handles the failure well, and no synthetic
output is review evidence.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.scripts import factory_execution_boundaries as boundaries

REPO_ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP = REPO_ROOT / "tests" / "scripts" / "factory_execution_boundaries.py"
COLLECTOR = REPO_ROOT / "scripts" / "collect_quorum_evidence.py"
SETTLE = REPO_ROOT / "scripts" / "settle_one_pr.py"
TRUSTED_COLLECTOR_MODULE = REPO_ROOT / "aragora" / "swarm" / "quorum_evidence.py"
TRUSTED_IO_MODULE = REPO_ROOT / "aragora" / "swarm" / "merge_quorum_io.py"
TIER4_PROPOSAL = REPO_ROOT / "docs" / "specs" / "factory-execution-retention-tier4-proposal.md"

SYNTHETIC_REPO = "synaptent/aragora"
SYNTHETIC_PR = 424242
SYNTHETIC_HEAD = "f" * 40

PR_10137 = 10137
PR_10137_HEAD = "1ea1cfec46c2ffb8d4cd2259339f519a6a393bd7"
TIER3_REPORT_ONLY = "Tier 3 requires report-only handling"
TIER3_EXCLUDED = "excluded_by_policy: Tier 3"
TIER3_REASONS = ["Tier 3"]

# Fixture provenance for the scratch-deletion characterization. The Rescue
# worker's handoff assessed the #9697 CLI/tests but completed no collection.
RESCUE_9697_PROVENANCE = {
    "pr": 9697,
    "rescue_worker": "d4a7e396-445b-4c1e-9a71-e412cf30321c",
    "handoff_at": "2026-09-22T02:34:32Z",
    "collection_rounds": "0/12",
    "collection_completed": False,
    "review_produced": False,
    "characterization": "synthetic unsafe-syscall injection; no live collection was attempted",
}

# Last-resort guard for a runaway child; it never fires for the deterministic
# boundaries below and is not part of the characterized timeout behavior.
CHILD_GUARD_SECONDS = 300


@dataclass
class CliRun:
    case_dir: Path
    argv: list[str]
    exit_code: int
    stdout: bytes
    stderr: bytes
    record: dict[str, Any]

    @property
    def outcome(self) -> dict[str, Any]:
        payload = json.loads(self.stdout.decode("utf-8"))
        assert isinstance(payload, dict)
        return payload

    def calls(self, argv0: str, kind: str | None = None) -> list[dict[str, Any]]:
        return [
            call
            for call in self.record["process_calls"]
            if os.path.basename(call["argv"][0]) == argv0
            and (kind is None or call.get("kind") == kind)
        ]


def _sanitized_env(case_dir: Path) -> dict[str, str]:
    tmp = case_dir / "tmp"
    state = case_dir / "state"
    tmp.mkdir(parents=True, exist_ok=True)
    state.mkdir(parents=True, exist_ok=True)
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", str(case_dir)),
        "LANG": "en_US.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "ARAGORA_USE_SECRETS_MANAGER": "false",
        "ARAGORA_DISABLE_GITHUB_APP_TOKEN": "1",
        "TMPDIR": str(tmp),
        "ARAGORA_STATE_ROOT": str(state),
        "ARAGORA_AUTOMATION_STATE_ROOT": str(state),
        "ARAGORA_DEV_COORDINATION_DB": str(state / "coordination.db"),
    }


def _retain(case_dir: Path, argv: list[str], proc: subprocess.CompletedProcess[bytes]) -> None:
    (case_dir / "stdout.bin").write_bytes(proc.stdout)
    (case_dir / "stderr.bin").write_bytes(proc.stderr)
    (case_dir / "exit.txt").write_text(f"{proc.returncode}\n", encoding="utf-8")
    (case_dir / "command.json").write_text(
        json.dumps({"argv": argv, "cwd": str(REPO_ROOT), "synthetic": True}, indent=2),
        encoding="utf-8",
    )


def run_collector(
    tmp_path: Path,
    name: str,
    *,
    scenario: str,
    entry_argv: list[str],
    head: str = SYNTHETIC_HEAD,
    tier: str = "2",
) -> CliRun:
    case_dir = tmp_path / name
    record_dir = case_dir / "record"
    argv = [
        sys.executable,
        str(BOOTSTRAP),
        "--scenario",
        scenario,
        "--record-dir",
        str(record_dir),
        "--head",
        head,
        "--tier",
        tier,
        "--entrypoint",
        str(COLLECTOR),
        "--",
        *entry_argv,
    ]
    proc = subprocess.run(
        argv,
        cwd=REPO_ROOT,
        env=_sanitized_env(case_dir),
        capture_output=True,
        check=False,
        timeout=CHILD_GUARD_SECONDS,
    )
    _retain(case_dir, argv, proc)
    record = json.loads((record_dir / "boundary-record.json").read_text(encoding="utf-8"))
    run = CliRun(case_dir, argv, proc.returncode, proc.stdout, proc.stderr, record)
    assert record["unexpected_calls"] == [], record["unexpected_calls"]
    assert record["real_processes_started"] == 0
    assert record["entrypoint_exception"] is None, record["entrypoint_exception"]
    assert record["entrypoint_exit"] == run.exit_code
    return run


def run_settle(tmp_path: Path, name: str, packet: dict[str, Any], *, pr: int) -> CliRun:
    case_dir = tmp_path / name
    case_dir.mkdir(parents=True)
    packet_path = case_dir / "packet.json"
    packet_path.write_text(json.dumps(packet, indent=2), encoding="utf-8")
    argv = [
        sys.executable,
        str(SETTLE),
        "--packet-file",
        str(packet_path),
        "--pr",
        str(pr),
        "--no-live",
        "--no-validate",
        "--json",
    ]
    proc = subprocess.run(
        argv,
        cwd=REPO_ROOT,
        env=_sanitized_env(case_dir),
        capture_output=True,
        check=False,
        timeout=CHILD_GUARD_SECONDS,
    )
    _retain(case_dir, argv, proc)
    return CliRun(case_dir, argv, proc.returncode, proc.stdout, proc.stderr, {})


def collector_argv(*extra: str, pr: int = SYNTHETIC_PR) -> list[str]:
    return ["--repo", SYNTHETIC_REPO, "--pr", str(pr), "--author", "synthetic-author", *extra]


def packet_entry(
    pr: int,
    *,
    head: str,
    tier: int,
    unresolved_dissent: bool = False,
) -> dict[str, Any]:
    return {
        "pr_number": pr,
        "title": f"PR {pr} synthetic fixture",
        "head_sha": head,
        "checks_summary": "10/10 green",
        "tier": tier,
        "status": "needs_model_review_quorum",
        "verdict": "collect_model_quorum_before_merge",
        "admin_squash_allowed": False,
        "requires_human_risk_settlement": False,
        "unresolved_dissent": unresolved_dissent,
        "reviewer_signals": [],
        "dogfood_evidence": [],
        "counted_reviewer_ids": [],
        "reasons": ["model quorum incomplete: 0/2 signal(s)"],
    }


def packet(*entries: dict[str, Any]) -> dict[str, Any]:
    return {
        "entries": list(entries),
        "admin_squash_order": [],
        "not_ready": [],
        "human_risk_settlement_required": [],
    }


def scoped_10137_shape(report: dict[str, Any]) -> tuple[bool, list[str]]:
    """Whether a settle report matches the scoped #10137 exclusion fixture exactly.

    Explains the report-only path for later diagnostics; it authorizes nothing.
    Independent head/owner/mailbox/required-check/merge-packet gates are NOT
    checked here and remain unknown.
    """
    problems: list[str] = []
    if report.get("selected_pr") != PR_10137:
        problems.append("wrong PR")
    if report.get("head_sha") != PR_10137_HEAD:
        problems.append("wrong head")
    if report.get("blockers") != [TIER3_REPORT_ONLY, TIER3_EXCLUDED]:
        problems.append("blockers are not exactly the two scoped strings")
    exclusions = report.get("policy_exclusions") or []
    if len(exclusions) != 1 or exclusions[0].get("reasons") != TIER3_REASONS:
        problems.append('policy-exclusion reasons are not exactly ["Tier 3"]')
    return (not problems, problems)


# --- VAL-CHAR-001: routes -----------------------------------------------------


def test_routes_unavailable_reviewer_clis_are_reported_after_context_fetch(tmp_path: Path) -> None:
    run = run_collector(
        tmp_path,
        "routes-unavailable",
        scenario="unavailable_routes",
        entry_argv=collector_argv("--reviewers", "claude", "openai", "--json"),
    )
    outcome = run.outcome

    assert run.exit_code == 1
    assert outcome["items"] == []
    assert outcome["failures"] == [
        {"family": "claude", "error": "claude CLI not found on PATH"},
        {"family": "openai", "error": "codex CLI not found on PATH"},
    ]
    assert outcome["posted_families"] == [] and outcome["action"] == "prepare"

    # Current behavior: PR context, tier, diff and head pin are all fetched before
    # the reviewer binaries are found missing, and each family still consumes its
    # infra retry. Recorded, not endorsed.
    gh_calls = run.calls("gh")
    assert [call["argv"][1:3] for call in gh_calls] == [
        ["pr", "view"],
        ["pr", "checks"],
        ["pr", "diff"],
        ["pr", "diff"],
        ["pr", "view"],
    ]
    assert len(run.calls("claude")) == 4  # probe + review, twice (1 retry)
    assert len(run.calls("codex")) == 2
    assert all(
        call["raised"] == "FileNotFoundError" for call in run.calls("claude") + run.calls("codex")
    )
    assert run.record["refused_calls"] == []

    route = run.record["route"]
    assert route["requested"] == {"source": "argv", "value": ["claude", "openai"]}
    assert route["configured"]["value"] == "unset (direct default)"
    assert route["observed_children"] == []  # nothing started: observed route is unknown
    assert (run.case_dir / "stdout.bin").read_bytes() == run.stdout


def test_routes_child_route_mismatch_is_invisible_in_collector_outcome(tmp_path: Path) -> None:
    run = run_collector(
        tmp_path,
        "routes-mismatch",
        scenario="route_mismatch",
        entry_argv=collector_argv("--reviewers", "claude", "--json"),
    )
    outcome = run.outcome
    route = run.record["route"]

    assert run.exit_code == 1
    assert route["requested"]["value"] == ["claude"]
    assert route["configured"]["value"] == "unset (direct default)"
    [child] = route["observed_children"]
    assert child["argv"][:2] == ["claude", "-p"]
    assert child["self_reported_family"] == "openai"
    assert child["self_reported_route"] == "synthetic-other-family-backend"

    [item] = outcome["items"]
    assert item["family"] == "claude"
    assert item["would_count"] is False and item["verdict"] == "unknown"
    # The collector attributes the composed body to the requested family and
    # neutralizes the child's own family line; the observed route survives only
    # as quoted reviewer text. No outcome field records requested, configured
    # or observed routing, so the mismatch cannot be detected from the outcome.
    assert "\nModel family: claude\n" in item["body"]
    assert "> Model family: openai" in item["body"]
    assert "Observed runtime route: synthetic-other-family-backend" in item["body"]
    assert not any("route" in key for key in outcome)
    assert not any("route" in key for key in item)
    assert run.record["refused_calls"] == []


# --- VAL-CHAR-002: timeout ----------------------------------------------------


def test_timeout_partial_output_survives_only_at_the_injected_boundary(tmp_path: Path) -> None:
    run = run_collector(
        tmp_path,
        "timeout-partial",
        scenario="timeout_partial_output",
        entry_argv=collector_argv("--reviewers", "claude", "--reviewer-timeout", "5", "--json"),
    )
    outcome = run.outcome

    assert run.exit_code == 1
    assert outcome["orchestration_timeout"] is False
    assert outcome["items"] == []
    assert outcome["failures"] == [{"family": "claude", "error": "claude CLI timed out after 5s"}]

    reviews = run.calls("claude", kind="review")
    assert len(reviews) == 2  # first attempt plus the infra retry, both timed out
    assert all(call["timeout"] == 5.0 for call in reviews)  # flowed from --reviewer-timeout
    assert all(call["raised"] == "TimeoutExpired" for call in reviews)
    assert run.record["real_processes_started"] == 0

    partial_stdout = [Path(p) for p in run.record["retained_artifacts"] if "partial-stdout" in p]
    partial_stderr = [Path(p) for p in run.record["retained_artifacts"] if "partial-stderr" in p]
    assert len(partial_stdout) == 2 and len(partial_stderr) == 2
    for path in partial_stdout:
        assert path.read_bytes() == boundaries.PARTIAL_STDOUT_BYTES
    for path in partial_stderr:
        assert path.read_bytes() == boundaries.PARTIAL_STDERR_BYTES
    # Byte-exact: the fixture ends in a truncated UTF-8 sequence that a decoded
    # copy could not preserve.
    assert boundaries.PARTIAL_STDOUT_BYTES.endswith(b"\xf0\x9f")

    # Durability limitation: the collector reports only the timeout string and
    # discards the child's partial stdout/stderr; nothing durable is written.
    assert b"partial reviewer stdout" not in run.stdout
    assert b"partial reviewer stderr" not in run.stdout
    assert b"partial reviewer" not in run.stderr
    scratch = sorted((run.case_dir / "tmp").iterdir())
    # Only the MCP configs remain, and only because their unlink was intercepted.
    assert scratch and all(p.name.startswith("aragora-claude-mcp-") for p in scratch)
    assert all(b"partial reviewer" not in p.read_bytes() for p in scratch)
    assert any(
        "--overall-timeout" in limitation for limitation in run.record["injection_limitations"]
    )


def test_timeout_overall_deadline_path_is_refused_not_characterized(tmp_path: Path) -> None:
    case_dir = tmp_path / "timeout-overall-refused"
    record_dir = case_dir / "record"
    argv = [
        sys.executable,
        str(BOOTSTRAP),
        "--scenario",
        "timeout_partial_output",
        "--record-dir",
        str(record_dir),
        "--entrypoint",
        str(COLLECTOR),
        "--",
        *collector_argv("--reviewers", "claude", "--overall-timeout", "5", "--json"),
    ]
    proc = subprocess.run(
        argv,
        cwd=REPO_ROOT,
        env=_sanitized_env(case_dir),
        capture_output=True,
        check=False,
        timeout=CHILD_GUARD_SECONDS,
    )
    _retain(case_dir, argv, proc)
    record = json.loads((record_dir / "boundary-record.json").read_text(encoding="utf-8"))

    # The trusted overall-timeout path terminates straggler worker processes
    # (killpg) and can escape in-process injection; it is refused, so this
    # mission records the capability gap instead of pretending to cover it.
    assert proc.returncode == 98
    assert b"refusing --overall-timeout" in proc.stderr
    assert record["process_calls"] == [] and record["entrypoint_exit"] is None
    assert proc.stdout == b""


# --- VAL-CHAR-003: retention --------------------------------------------------


def test_retention_unlink_attempts_are_recorded_without_deleting_scratch(tmp_path: Path) -> None:
    run = run_collector(
        tmp_path,
        "retention-unlink",
        scenario="retention_unlink",
        entry_argv=collector_argv("--reviewers", "claude", "openai", "--json"),
    )
    outcome = run.outcome
    (run.case_dir / "rescue-9697-provenance.json").write_text(
        json.dumps(RESCUE_9697_PROVENANCE, indent=2), encoding="utf-8"
    )

    assert run.exit_code == 1
    assert [item["family"] for item in outcome["items"]] == ["claude", "openai"]
    assert all(item["would_count"] is False for item in outcome["items"])
    assert outcome["posted_families"] == [] and run.record["refused_calls"] == []

    attempts = run.record["unlink_attempts"]
    names = [Path(a["path"]).name for a in attempts]
    assert len(attempts) == 4, attempts
    # Claude MCP config (contextmanager finally), Codex --output-last-message
    # (finally in _run_codex_openai_cli), and one evidence-lint body per item.
    assert sum(name.startswith("aragora-claude-mcp-") for name in names) == 1
    assert sum(name.startswith("aragora-codex-openai-review-") for name in names) == 1
    assert sum(name.startswith("tmp") and name.endswith(".md") for name in names) == 2
    assert {(a["module"], a["api"]) for a in attempts} == {
        ("quorum_evidence", "Path.unlink"),
        ("quorum_evidence", "os.unlink"),
        ("merge_quorum_io", "os.unlink"),
    }
    for attempt in attempts:
        assert attempt["existed_before"] is True and attempt["deleted"] is False
        assert Path(attempt["path"]).exists(), attempt
        assert Path(attempt["path"]).is_relative_to(run.case_dir / "tmp")

    codex_output = next(Path(a["path"]) for a in attempts if "codex" in a["path"])
    assert codex_output.read_text(encoding="utf-8").startswith("SYNTHETIC FIXTURE OUTPUT")
    assert RESCUE_9697_PROVENANCE["collection_rounds"] == "0/12"


def test_retention_trusted_cleanup_is_unchanged_and_only_a_tier4_proposal_exists() -> None:
    collector_source = TRUSTED_COLLECTOR_MODULE.read_text(encoding="utf-8")
    io_source = TRUSTED_IO_MODULE.read_text(encoding="utf-8")
    # The deletion paths characterized above still exist verbatim in trusted code.
    assert "        path.unlink(missing_ok=True)" in collector_source
    assert "                    os.unlink(output_path)" in collector_source
    assert "                os.unlink(body_file)" in io_source
    assert "factory_execution" not in collector_source and "factory_execution" not in io_source

    proposal = TIER4_PROPOSAL.read_text(encoding="utf-8")
    for required in (
        "Status: NOT APPROVED, NOT IMPLEMENTED",
        "requires explicit operator approval before",
        "0/12",
        RESCUE_9697_PROVENANCE["rescue_worker"],
        "ARAGORA_COLLECT_EVIDENCE_RETAIN_DIR",
        "does not guarantee",
    ):
        assert required in proposal, required
    # Nothing in the additive surfaces implements the proposed retention knob.
    for path in REPO_ROOT.glob("scripts/*factory_execution*.py"):
        assert "ARAGORA_COLLECT_EVIDENCE_RETAIN_DIR" not in path.read_text(encoding="utf-8")
    assert "ARAGORA_COLLECT_EVIDENCE_RETAIN_DIR" not in collector_source


# --- Tier-3 report-only and contradictory read permission -----------------------


def test_tier3_report_only_collector_refuses_apply_for_10137(tmp_path: Path) -> None:
    run = run_collector(
        tmp_path,
        "tier3-collector",
        scenario="retention_unlink",
        entry_argv=collector_argv(
            "--reviewers", "claude", "openai", "--apply", "--json", pr=PR_10137
        ),
        head=PR_10137_HEAD,
        tier="3",
    )
    outcome = run.outcome

    assert run.exit_code == 1
    assert outcome["pr_number"] == PR_10137 and outcome["head_sha"] == PR_10137_HEAD
    assert outcome["tier"] == 3
    assert outcome["action"] == "prepare"
    assert outcome["action_reason"] == (
        "tier 3 requires exact-head operator settlement; preparing evidence only"
    )
    assert outcome["posted_families"] == [] and outcome["post_errors"] == []
    # No `gh pr comment` was even attempted: the tier decision precedes posting.
    assert run.record["refused_calls"] == []
    assert all(call["argv"][1:3] != ["pr", "comment"] for call in run.calls("gh"))


def test_tier3_report_only_settle_one_pr_emits_exactly_both_scoped_strings(tmp_path: Path) -> None:
    run = run_settle(
        tmp_path,
        "tier3-settle-exact",
        packet(packet_entry(PR_10137, head=PR_10137_HEAD, tier=3)),
        pr=PR_10137,
    )
    report = run.outcome

    assert run.exit_code == 0
    assert report["status"] == "blocked"
    assert report["selected_pr"] == PR_10137 and report["head_sha"] == PR_10137_HEAD
    assert report["blockers"] == [TIER3_REPORT_ONLY, TIER3_EXCLUDED]
    assert report["policy_exclusions"] == [
        {
            "pr_number": PR_10137,
            "title": f"PR {PR_10137} synthetic fixture",
            "head_sha": PR_10137_HEAD,
            "reasons": TIER3_REASONS,
        }
    ]
    assert report["suggested_commands"] == []
    assert [item["status"] for item in report["validation"]] == ["skipped", "skipped"]
    assert scoped_10137_shape(report) == (True, [])
    assert "merge" not in report["status"]


@pytest.mark.parametrize(
    ("name", "entry", "pr", "expected_problems"),
    [
        (
            "tier4-near-match",
            packet_entry(PR_10137, head=PR_10137_HEAD, tier=4),
            PR_10137,
            [
                "blockers are not exactly the two scoped strings",
                'policy-exclusion reasons are not exactly ["Tier 3"]',
            ],
        ),
        (
            "wrong-head",
            packet_entry(PR_10137, head="a" * 40, tier=3),
            PR_10137,
            ["wrong head"],
        ),
        (
            "wrong-pr",
            packet_entry(PR_10137 + 1, head=PR_10137_HEAD, tier=3),
            PR_10137 + 1,
            ["wrong PR"],
        ),
        (
            "extra-blocker",
            packet_entry(PR_10137, head=PR_10137_HEAD, tier=3, unresolved_dissent=True),
            PR_10137,
            ["blockers are not exactly the two scoped strings"],
        ),
    ],
)
def test_tier3_report_only_near_matches_do_not_fit_the_scoped_shape(
    tmp_path: Path,
    name: str,
    entry: dict[str, Any],
    pr: int,
    expected_problems: list[str],
) -> None:
    run = run_settle(tmp_path, f"tier3-settle-{name}", packet(entry), pr=pr)
    report = run.outcome

    assert run.exit_code == 0 and report["status"] == "blocked"
    eligible, problems = scoped_10137_shape(report)
    assert eligible is False and problems == expected_problems
    assert report["suggested_commands"] == []
    if name == "tier4-near-match":
        assert report["blockers"] == [
            "Tier 4 requires report-only handling",
            "excluded_by_policy: Tier 4",
        ]
    if name == "extra-blocker":
        assert report["blockers"] == [TIER3_REPORT_ONLY, "unresolved_dissent=true", TIER3_EXCLUDED]


@pytest.mark.skipif(os.geteuid() == 0, reason="mode 000 does not deny reads for root")
def test_denied_read_of_required_prepared_artifact_fails_closed(tmp_path: Path) -> None:
    case_dir = tmp_path / "denied-read"
    case_dir.mkdir()
    prepared = case_dir / "prepared.json"
    prepared.write_text(
        json.dumps({"repo": SYNTHETIC_REPO, "pr_number": SYNTHETIC_PR}), encoding="utf-8"
    )
    fixture = {
        "required_read": {"source": "argv --prepared-json", "path": str(prepared)},
        "denied_read": {"source": "filesystem mode 000", "path": str(prepared)},
        "contradiction": "the same path is required by the command and denied by the fixture",
    }
    (case_dir / "read-permission-fixture.json").write_text(
        json.dumps(fixture, indent=2), encoding="utf-8"
    )
    prepared.chmod(0)
    try:
        run = run_collector(
            tmp_path,
            "denied-read",
            scenario="denied_read",
            entry_argv=collector_argv(
                "--prepared-json", str(prepared), "--post-advisory-summary", "--json"
            ),
        )
    finally:
        prepared.chmod(stat.S_IRUSR | stat.S_IWUSR)
    outcome = run.outcome

    assert run.exit_code == 1
    assert outcome["mode"] == "collect_evidence"
    assert outcome["error"].startswith("[Errno 13] Permission denied:")
    assert str(prepared) in outcome["error"]
    assert outcome["advisory_posted"] is False
    assert outcome["advisory_reason"] == "items: []; no reviewer output"
    # The denied read is hit before any external call; nothing else is decided.
    assert run.record["process_calls"] == []
    assert run.record["unlink_attempts"] == []
    assert prepared.read_text(encoding="utf-8")  # fixture retained and readable again
