"""Tests for scripts/receipt_first_scoreboard.py (hermetic: every subprocess is faked)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import scripts.receipt_first_scoreboard as sb

HEAD = "a" * 40
PIN = "8b600a3a8dbf076f4027ae27f3dcbbf48e75409f"
FLAGS = "--json --markdown --cache --offline --post --epic --parked-file --ref --quorum-runs"
FLAGS += " --run-vectors --check-guardrails"
UP = "upload_time_iso_8601"
REL = {"2.9.0": [{UP: "2026-07-06T15:15:14Z"}], "2.8.0": [{UP: "2026-06-01T00:00:00Z"}]}
PYPI = {"info": {"version": "2.9.0"}, "releases": REL}
VERIFY = {"info": {"version": "0.1.1"}, "releases": {"0.1.1": [{UP: "2026-07-04T03:28:01Z"}]}}
RATCHET = {"current": {"total_items": 398}, "target": {"max_open_items": 84}, "status": "fail"}
PARITY = {"gaps": {"missing_from_python_sdk": [1], "stale_python_sdk_paths": [1] * 92}}
GRAPH = {"mutual_import_cycles": 144, "handlers_flat_root": 187}
KEYS = {"ci_workflows": 97, "doc_files": 1119, "top_level_modules": 145, "openapi_operations": 3205}
REGEN = {"metrics": [{"key": k, "value": v} for k, v in KEYS.items()]}
LEDGER = "EPIC=#1\n## Awaiting operator settlement\n- [metric 10] batch 1 packet — PR #77 head "
LEDGER += "b" * 40 + "\n- [metric 8] receipts packet #78 head n/a\n- metric 7 foo #2\n"
LEDGER += "- [metric 2] bump #79 head n/a\n\n## Parked\n(none yet)\n"
GUARD = ["--check-guardrails", "--offline"]


MAIN_TREE = "rf-scoreboard-main-"  # tempdir prefix of the archived origin/main tree


class FakeCmds:
    """Routes run_cmd argv (optionally keyed on cwd) to canned results; records every call."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.routes: list[tuple[tuple[str, ...], str | None, sb.Cmd]] = []

    def on(self, *needles: str, out: str = "", rc: int = 0, err: str = "", cwd=None) -> None:
        self.routes.insert(0, (needles, cwd, sb.Cmd(rc, out, err)))

    def __call__(self, argv, **kwargs) -> sb.Cmd:
        self.calls.append(list(argv))
        joined, where = " ".join(argv), str(kwargs.get("cwd") or "")
        match = lambda n, c: all(x in joined for x in n) and (c is None or c in where)
        hit = next((r for n, c, r in self.routes if match(n, c)), None)
        return hit or sb.Cmd(1, "", f"unhandled: {joined}")

    def matching(self, *needles: str) -> list[list[str]]:
        return [c for c in self.calls if all(n in " ".join(c) for n in needles)]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    files = {
        "README.md": f"uses: synaptent/aragora@{PIN}\n",
        "docs/specs/OPEN_DECISION_RECEIPT.md": "# ODR\n\n**Status:** Draft v0.1 — Tier 2\n",
        "aragora-verify/pyproject.toml": '[project]\nversion = "0.1.2"\n',
        "scripts/baselines/contract_drift_inventory.json": '{"items": [{"status": "open"}]}',
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    return tmp_path


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, root: Path, tmp_path: Path) -> FakeCmds:
    f = FakeCmds()
    f.on("git rev-parse", out=HEAD + "\n")
    f.on("git log -1", out="2026-07-06T19:05:18-05:00\n")
    f.on("git ls-files", out="README.md\n")
    f.on("git show", rc=1, err="fatal: path does not exist")
    f.on("git archive origin/main", out="")
    f.on("curl", "pypi.org/pypi/aragora/json", out=json.dumps(PYPI))
    f.on("curl", "pypi.org/pypi/aragora-verify/json", out=json.dumps(VERIFY))
    f.on("curl", "api.aragora.ai/readyz", out="000")
    f.on("curl", "api-canary.aragora.ai/readyz", out="200")
    f.on("gh release list", out='[{"tagName": "v2.9.0", "publishedAt": "2026-07-06T00:00:00Z"}]')
    f.on("gh release view atlas-v1", rc=1, err="release not found")
    f.on("gh pr view 9951", out='{"state": "OPEN"}')
    f.on("gh pr list", "--label receipt-first", out="[]")
    f.on("gh api search/code", out='{"total_count": 0, "items": []}')
    f.on("gh repo view synaptent/aragora-receipt-demo", rc=1, err="Could not resolve")
    f.on("check_contract_drift_ratchet.py", out=json.dumps(RATCHET), rc=1)
    f.on("check_sdk_parity.py", out=json.dumps(PARITY))
    f.on("measure_import_graph.py", out=json.dumps(GRAPH))
    f.on("regenerate_metrics.py", out=json.dumps(REGEN))
    f.on("gh issue comment", out="https://github.com/synaptent/aragora/issues/9966#issuecomment-1")
    f.on("mypy aragora/", out="Found 1744 errors in 468 files (checked 4000 source files)\n")
    f.on("wc -l < .mypy-baseline", out="3115\n")
    monkeypatch.setattr(sb, "run_cmd", f)
    monkeypatch.setattr(sb, "repo_root", lambda: root)
    monkeypatch.setattr(sb, "ATLAS_DIR", tmp_path / "atlas-cache")
    monkeypatch.setattr(sb, "DEFAULT_CACHE", tmp_path / "c.json")
    return f


def run(capsys, *argv: str) -> tuple[int, str, str]:
    rc = sb.main(list(argv))
    return (rc, *capsys.readouterr())


def rows(capsys, *argv: str) -> tuple[dict, dict[int, dict]]:
    rc, out, err = run(capsys, "--json", *argv)
    assert rc == 0 and "Traceback" not in err
    doc = json.loads(out)
    return doc, {int(m["id"]): m for m in doc["metrics"]}


def test_help_lists_every_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        sb.main(["--help"])
    text = capsys.readouterr().out
    assert exc.value.code == 0 and all(flag in text for flag in FLAGS.split())


def test_post_without_epic_or_epic_zero_posts_nothing(fake, capsys):
    with pytest.raises(SystemExit) as exc:
        sb.main(["--post", "--offline"])
    assert exc.value.code == 2 and "--epic" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        sb.main(["--post", "--epic", "0", "--offline"])
    assert exc.value.code != 0 and "epic 0" in capsys.readouterr().err
    assert fake.matching("gh issue comment") == []


def test_json_shape_and_baseline_constants(fake, capsys):
    doc, r = rows(capsys)
    assert doc["baseline_ref"] == "23909906e8" and doc["baseline_date"] == "2026-09-02"
    assert doc["generated_at"].endswith("Z") and "parked" in doc and sorted(r) == list(range(1, 11))
    for m in doc["metrics"]:
        assert {"id", "name", "baseline", "now", "delta", "status", "measurement"} <= set(m)
        assert m["status"] in sb.STATUSES and m["delta"] is not None
    assert [g["ceiling"] for g in doc["guardrails"]] == [140, 187, 97, 1119, 145, 3206]
    for g in doc["guardrails"]:
        assert {"id", "name", "ceiling", "baseline", "now", "status", "main"} <= set(g)
    cycles = doc["guardrails"][0]
    assert cycles["now"] == 144 and cycles["main"] == 144 and cycles["status"] == "ok"


def test_row_details_match_definitions(fake, capsys):
    _, r = rows(capsys, "--ref", HEAD)
    assert r[1]["version"] == "2.9.0" and r[1]["upload_date"] == "2026-07-06"
    assert isinstance(r[1]["now"], int) and isinstance(r[1]["delta"], int)
    assert r[2]["sha"] == PIN and r[2]["commit_date"] == "2026-07-07" and r[2]["pin_count"] == 1
    assert "warning" not in r[2]
    assert r[3]["now"] == "Draft v0.1" and r[3]["vectors_present"] is False
    assert r[3]["vectors_pass"] is None
    assert r[4]["now"] == "0.1.1" and r[4]["local_version"] == "0.1.2"
    assert r[4]["local_ahead_of_pypi"] is True
    assert r[5]["atlas_v1_assets"] == [] and r[5]["pr_9951_merged"] is False
    assert r[5]["atlas_release_count"] == 0 and r[5]["status"] == "fail" and "record_count" in r[5]
    assert r[7]["now"] == "000" and r[7]["canary_code"] == "200" and r[7]["status"] == "fail"
    assert r[8]["now"] == 0 and r[8]["status"] == "fail" and r[8]["receipts_releases"] == {}
    assert r[9]["code_search_count"] == 0 and r[9]["demo_repo_exists"] is False
    assert "synaptent/aragora@" in r[9]["query"] and "-repo:synaptent/aragora" in r[9]["query"]
    assert r[10]["total_items"] == 398 and r[10]["target"] == 84
    assert r[10]["ratchet_status"] == "fail" and r[10]["ref"] == HEAD
    assert r[10]["inventory_open"] == 1 and r[10]["sdk_parity_gaps"] == 93
    assert r[10]["delta"] == 0 and r[10]["status"] == "fail"


def test_delta_numeric_when_both_numeric_else_arrow_string(fake, capsys):
    _, r = rows(capsys)
    assert r[8]["delta"] == 0 and r[10]["delta"] == 0 and isinstance(r[1]["delta"], int)
    assert r[3]["delta"] == "Draft v0.1 → Draft v0.1" and r[7]["delta"] == "000 → 000"
    assert sb.compute_delta(58, 60) == 2 and sb.compute_delta("a", None) == "a → null"


def test_hosted_probe_is_single_readyz_and_no_pytest(fake, capsys):
    rows(capsys)
    run(capsys, "--markdown")
    probes = fake.matching("api.aragora.ai")
    assert len(probes) == 2 and probes[0][-1] == "https://api.aragora.ai/readyz"
    assert probes[0][probes[0].index("--max-time") + 1] == "15"
    assert not any("/health" in " ".join(c) for c in fake.calls)
    assert fake.matching("pytest") == []


def test_run_vectors_sets_vectors_pass(fake, capsys, root):
    (root / "tests/verify").mkdir(parents=True)
    (root / "tests/verify/test_odr_vectors.py").write_text("")
    fake.on("pytest", "test_odr_vectors.py", out="1 passed")
    _, r = rows(capsys, "--run-vectors", "--offline")
    assert r[3]["vectors_present"] is True and r[3]["vectors_pass"] is True


def test_cache_written_then_offline_marks_unavailable(fake, capsys, tmp_path):
    cache = tmp_path / "other.json"
    online, on = rows(capsys, "--cache", str(cache))
    data = json.loads(cache.read_text())
    assert "cached_at" in data and {"1", "4", "5", "7", "8", "9"} <= set(data["metrics"])
    fake.calls.clear()
    off_doc, off = rows(capsys, "--offline", "--cache", str(cache))
    for i in (1, 4, 5, 7, 8, 9):
        assert off[i]["status"] == "unavailable" and off[i]["now"] == on[i]["now"]
        assert off[i]["delta"] == on[i]["delta"]
    for i in (2, 3, 10):
        assert off[i]["status"] == on[i]["status"] and off[i]["now"] == on[i]["now"]
    assert off_doc["guardrails"] == online["guardrails"]
    assert fake.matching("curl") == [] and fake.matching("gh ") == []
    _, r = rows(capsys, "--offline", "--cache", str(tmp_path / "missing" / "c.json"))
    assert (r[1]["now"], r[1]["status"], r[1]["delta"]) == (None, "unavailable", "58 → null")


def test_network_failure_falls_back_to_cache_without_traceback(fake, capsys):
    rows(capsys)
    for needle in ("curl", "gh release", "gh pr view", "gh api", "gh repo view"):
        fake.on(needle, rc=7, err="Failed to connect to 127.0.0.1 port 9")
    _, r = rows(capsys)
    assert r[1]["status"] == "unavailable" and r[1]["now"] == 58 + r[1]["delta"]
    assert r[7]["status"] == "unavailable" and r[7]["now"] == "000"
    assert len(fake.matching("api.aragora.ai")) == 1  # pre-probe failed: no second probe


def test_unexpected_row_error_marks_only_that_row_unavailable(fake, capsys):
    fake.on("gh api search/code", out="[]")
    _, r = rows(capsys)
    assert r[9]["status"] == "unavailable" and "AttributeError" in r[9]["reason"]
    assert r[1]["status"] == "fail" and r[7]["status"] == "fail"


def test_cache_entries_carry_per_row_stamp(fake, capsys, tmp_path, monkeypatch):
    stamps = iter(["2026-09-03T10:00:00Z", "2026-09-03T10:00:01Z"])
    monkeypatch.setattr(sb, "utc_stamp", lambda: next(stamps))
    rows(capsys)
    first = json.loads((tmp_path / "c.json").read_text())["metrics"]["9"]["cached_at"]
    fake.on("gh api search/code", rc=7, err="Failed to connect")
    _, r = rows(capsys)
    data = json.loads((tmp_path / "c.json").read_text())
    assert data["metrics"]["9"]["cached_at"] == first == r[9]["cached_at"]
    assert data["metrics"]["1"]["cached_at"] != first and data["cached_at"] != first


def test_parked_file_pending_operator_grammar(fake, capsys, tmp_path):
    parked = tmp_path / "parked.md"
    parked.write_text(LEDGER)
    doc, r = rows(capsys, "--offline", "--parked-file", str(parked))
    assert r[10]["status"] == "pending-operator" and r[10]["pending_ref"] == "#77"
    assert r[8]["status"] == "unavailable" and "pending_ref" not in r[8]
    assert r[7]["status"] == "unavailable" and "pending_ref" not in r[7]
    assert r[2]["status"] in ("fail", "pending-operator") and doc["parked"] == "(none yet)"
    doc2, _ = rows(capsys, "--offline")
    assert not any("pending_ref" in m for m in doc2["metrics"])


HISTORY_LEDGER = "\n".join(
    [
        "## Awaiting operator settlement",
        f"- [metric 8] settled 2026-09-23 merge {'1' * 40} — first-hour packet — PR #118 head "
        + "2" * 40,
        f"- [metric 8] merged 2026-09-22T07:51:02Z merge {'3' * 40} — PR #141 head " + "4" * 40,
        "- [metric 8] receipts re-publish packet — PR #200 head n/a",
        f"- [metric 10] settled 2026-09-27 merge {'5' * 40} — batch 4 — PR #138 head " + "6" * 40,
        f"- [metric 10] merged externally 2026-09-14 merge {'7' * 40} — PR #13 head " + "8" * 40,
        "- [metric 7] cutover packet — issue #9391 head n/a",
        f"- [metric 7] settled 2026-09-12 merge {'9' * 40} — deploy pack — PR #9882 head "
        + "a" * 40,
        "",
        "## Parked",
        "(none yet)",
        "",
    ]
)


def test_read_parked_skips_settled_and_merged_ledger_lines(fake, capsys, tmp_path):
    parked = tmp_path / "parked.md"
    parked.write_text(HISTORY_LEDGER)
    pending, text = sb.read_parked(parked)
    assert pending == {8: "#200", 7: "#9391"} and text == "(none yet)"
    _, r = rows(capsys, "--parked-file", str(parked))
    assert r[8]["status"] == "pending-operator" and r[8]["pending_ref"] == "#200"
    assert r[10]["status"] == "fail" and "pending_ref" not in r[10]


def test_markdown_tables_and_parked_block(fake, capsys, tmp_path):
    parked = tmp_path / "parked.md"
    parked.write_text(LEDGER.replace("(none yet)", "- park A: next action `cmd`\n\n## Other\nx"))
    rc, md, _ = run(capsys, "--markdown", "--offline", "--parked-file", str(parked))
    header = next(line for line in md.splitlines() if "Metric" in line and "|" in line)
    assert rc == 0 and all(c in header for c in ("Metric", "Baseline", "Now", "Delta", "Status"))
    data_rows = [line for line in md.splitlines() if sb.METRIC_ROW_RE.match(line)]
    assert len(data_rows) == 10 and "23909906e8" in md and HEAD in md
    assert "pending-operator #77" in data_rows[9]
    assert md.split("## Parked\n", 1)[1].strip() == "- park A: next action `cmd`"
    assert "## Other" not in md
    guard = [line for line in md.splitlines() if line.startswith(("| Mutual import", "| OpenAPI"))]
    assert len(guard) == 2
    _, md2, _ = run(capsys, "--markdown", "--offline")
    assert "## Parked" not in md2 and "pending-operator" not in md2


def test_markdown_deterministic_except_generated_at(fake, capsys, monkeypatch):
    stamps = iter(["2026-09-03T10:00:00Z", "2026-09-03T10:00:01Z"])
    monkeypatch.setattr(sb, "utc_stamp", lambda: next(stamps))
    _, a, _ = run(capsys, "--markdown", "--offline")
    _, b, _ = run(capsys, "--markdown", "--offline")
    diff = [(x, y) for x, y in zip(a.splitlines(), b.splitlines(), strict=True) if x != y]
    assert len(diff) == 1 and "generated_at" in diff[0][0]


def test_row2_warns_on_multiple_distinct_pins(fake, capsys, root):
    (root / "docs/guides").mkdir(parents=True, exist_ok=True)
    (root / "docs/guides/GITHUB_ACTION_SETUP.md").write_text(
        "uses: synaptent/aragora@" + "c" * 40 + "\n"
    )
    fake.on("git ls-files", out="README.md\ndocs/guides/GITHUB_ACTION_SETUP.md\n")
    _, r = rows(capsys, "--offline")
    assert r[2]["pin_count"] == 2 and "2" in r[2]["warning"] and len(r[2]["distinct_shas"]) == 2


def test_row5_ok_after_merge_and_release(fake, capsys):
    fake.on("gh pr view 9951", out='{"state": "MERGED"}')
    fake.on("gh release list", out='[{"tagName": "atlas-v1"}, {"tagName": "atlas-2026-09-10"}]')
    fake.on("gh release view atlas-v1", out='{"assets": [{"name": "atlas-v1.jsonl"}]}')
    _, r = rows(capsys)
    assert r[5]["atlas_v1_assets"] == ["atlas-v1.jsonl"] and r[5]["atlas_release_count"] == 2
    assert r[5]["pr_9951_merged"] is True and r[5]["status"] == "ok"


def test_row8_counts_odr_assets_on_receipts_releases(fake, capsys):
    tag = "receipts-2026-10-01"
    fake.on("gh release list", out=json.dumps([{"tagName": tag, "publishedAt": "2026-10-01"}]))
    assets = [{"name": f"pr{i}.odr.json"} for i in range(3)] + [{"name": "k.pem"}]
    fake.on(f"gh release view {tag}", out=json.dumps({"assets": assets}))
    fake.on("gh run list", out="[]")
    _, r = rows(capsys)
    assert r[8]["now"] == 3 and r[8]["delta"] == 3 and r[8]["receipts_releases"] == {tag: 3}
    assert r[8]["first_hour_run_ok"] is False and r[8]["status"] == "fail"


ATLAS_SAMPLE = Path(sb.__file__).resolve().parents[1] / "docs/atlas/atlas-v1.sample.jsonl"


def write_atlas(root: Path, recs: list[dict]) -> None:
    (root / "docs/atlas").mkdir(parents=True, exist_ok=True)
    (root / "docs/atlas/atlas-v1.jsonl").write_text("".join(json.dumps(x) + "\n" for x in recs))


@pytest.mark.parametrize("limit", [None, 60])
def test_row6_counts_atlas_jsonl(fake, capsys, root, limit):
    recs = [json.loads(x) for x in ATLAS_SAMPLE.read_text().splitlines() if x.strip()][:limit]
    assert recs and all(
        isinstance(x["pr"], dict) and isinstance(x["pr"]["number"], int) for x in recs
    )
    write_atlas(root, recs)
    cr = sum(x["verdict"] == "changes_requested" for x in recs)
    posted = sum(bool(x["posted_to_thread"]) for x in recs)
    rounds = len({(x["pr"]["number"], x["head_sha"]) for x in recs})
    if limit is None:
        assert (cr, posted, rounds, len(recs)) == (18, 187, 189, 200)
    _, r = rows(capsys, "--offline", "--quorum-runs", "4")
    assert r[6]["status"] == "unavailable" and r[6]["reason"] == "offline"
    got = (r[6]["changes_requested"], r[6]["posted"], r[6]["rounds"], r[6]["records"])
    assert got == (cr, posted, rounds, len(recs))
    assert r[6]["upper_bound"] == f"{cr} / {posted} / {rounds}" and r[6]["quorum_runs"] == 4
    assert r[6]["marker_comments"] is None and "ratio" not in r[6]
    assert r[6]["now"] == f"? aragora-advisory-summary comments; upper bound {r[6]['upper_bound']}"
    assert r[6]["delta"] == f"53 → {r[6]['now']}"


def test_row6_accepts_legacy_scalar_pr(fake, capsys, root):
    recs = [
        {"pr": 1, "head_sha": "x", "verdict": "changes_requested", "posted_to_thread": True},
        {"pr": 1, "head_sha": "x", "verdict": "pass", "posted_to_thread": False},
        {"pr": {"number": 1}, "head_sha": "x", "verdict": "pass", "posted_to_thread": True},
        {"pr": 2, "head_sha": "y", "verdict": "pass", "posted_to_thread": True},
    ]
    write_atlas(root, recs)
    _, r = rows(capsys, "--offline")
    got = (r[6]["changes_requested"], r[6]["posted"], r[6]["rounds"], r[6]["records"])
    assert got == (1, 3, 2, 4) and r[6]["upper_bound"] == "1 / 3 / 2"


MARK = sb.MARKER + "%s -->\n**Advisory summary**"
NOT_MARK = "quoting <!-- aragora-advisory-summary head=zzz --> mid-body does not count"
PR_COMMENTS = {
    1: [[]],
    2: [[{"body": MARK % "a1"}, {"body": "LGTM"}]],
    3: [[{"body": MARK % "b1"}, {"body": NOT_MARK}], [{"body": MARK % "b2"}]],
}


def markers(fake: FakeCmds, root: Path) -> None:
    """Fake three receipt-first PRs whose paginated comment pages hold 0/1/2 marker comments."""
    write_atlas(root, [{"pr": 1, "head_sha": "x", "verdict": "changes_requested"}] * 2)
    fake.on(
        "gh pr list", "--label receipt-first", out=json.dumps([{"number": n} for n in PR_COMMENTS])
    )
    for n, pages in PR_COMMENTS.items():
        fake.on(f"gh api repos/synaptent/aragora/issues/{n}/comments", out=json.dumps(pages))


def test_row6_counts_marker_comments_over_labelled_prs(fake, capsys, root):
    markers(fake, root)
    _, r = rows(capsys, "--quorum-runs", "2")
    assert r[6]["marker_comments"] == 3 and r[6]["ratio"] == 1.5 and r[6]["status"] == "ok"
    assert r[6]["upper_bound"] == "2 / 0 / 1" and r[6]["quorum_runs"] == 2
    assert r[6]["now"] == "3 aragora-advisory-summary comments; upper bound 2 / 0 / 1"
    assert r[6]["delta"] == f"53 → {r[6]['now']}" and "reason" not in r[6]
    calls = [fake.matching(f"issues/{n}/comments?per_page=100", "--paginate") for n in (1, 2, 3)]
    assert [len(c) for c in calls] == [1, 1, 1]
    assert fake.matching("gh pr list", "--state all", "--limit 500")


def test_row6_status_ok_iff_count_reaches_quorum_runs(fake, capsys, root):
    markers(fake, root)
    for n, status in ((1, "ok"), (3, "ok"), (4, "fail")):
        _, r = rows(capsys, "--quorum-runs", str(n))
        assert (r[6]["status"], r[6]["ratio"]) == (status, round(3 / n, 3))
    # Without the override the Atlas decides N; these records predate #10016 and carry no
    # receipt-first label, so there is no denominator and the row stays undecided.
    _, r = rows(capsys)
    assert r[6]["status"] == "unavailable" and "ratio" not in r[6] and r[6]["quorum_runs"] is None
    assert r[6]["summary_rounds"] == 0 and "no receipt-first rounds since #10016" in r[6]["reason"]
    _, r = rows(capsys, "--quorum-runs", "0")
    assert r[6]["status"] == "fail" and "ratio" not in r[6]


def test_row6_note_and_measurement_literals(fake, capsys, root):
    markers(fake, root)
    _, r = rows(capsys)
    words = ("aragora-advisory-summary", "upper bound", "informational")
    assert all(w in r[6]["note"] for w in words) and "posted/rounds" not in r[6]["note"]
    assert (
        r[6]["measurement"] == sb.MEASUREMENTS[6] and "(pr.number, head_sha)" in sb.MEASUREMENTS[6]
    )


def test_row6_offline_keeps_cached_count_and_upper_bound_without_ratio(
    fake, capsys, tmp_path, root
):
    markers(fake, root)
    rows(capsys)
    data = json.loads((tmp_path / "c.json").read_text())["metrics"]
    assert {"1", "4", "5", "6", "7", "8", "9"} <= set(data) and data["6"]["marker_comments"] == 3
    fake.calls.clear()
    _, r = rows(capsys, "--offline")
    assert r[6]["status"] == "unavailable" and r[6]["marker_comments"] == 3 and "ratio" not in r[6]
    assert r[6]["cached_at"] == data["6"]["cached_at"] and r[6]["upper_bound"] == "2 / 0 / 1"
    assert r[6]["now"] == "3 aragora-advisory-summary comments; upper bound 2 / 0 / 1"
    assert fake.matching("gh ") == []
    _, r = rows(capsys, "--offline", "--quorum-runs", "2")
    assert r[6]["status"] == "unavailable" and r[6]["ratio"] == 1.5


def test_row6_network_failure_and_ledger_line_never_pending_operator(fake, capsys, root, tmp_path):
    markers(fake, root)
    parked = tmp_path / "parked.md"
    parked.write_text(LEDGER.replace("## Parked", "- [metric 6] x #80 head n/a\n\n## Parked"))
    _, r = rows(capsys, "--parked-file", str(parked), "--quorum-runs", "4")
    assert r[6]["status"] == "fail" and "pending_ref" not in r[6]
    fake.on("gh api repos/synaptent/aragora/issues/2/comments", rc=7, err="Failed to connect")
    _, r = rows(capsys, "--parked-file", str(parked), "--quorum-runs", "1")
    assert r[6]["status"] == "unavailable" and "Failed to connect" in r[6]["reason"]
    assert r[6]["marker_comments"] == 3 and r[6]["cached_at"] and "pending_ref" not in r[6]


def test_row6_unavailable_without_atlas_even_when_count_is_live(fake, capsys, root):
    markers(fake, root)
    (root / "docs/atlas/atlas-v1.jsonl").unlink()
    _, r = rows(capsys, "--quorum-runs", "2")
    assert r[6]["status"] == "unavailable" and "no Atlas JSONL" in r[6]["reason"]
    assert r[6]["marker_comments"] == 3 and r[6]["ratio"] == 1.5 and "upper_bound" not in r[6]
    assert r[6]["now"] == "3 aragora-advisory-summary comments; upper bound ?"
    _, r = rows(capsys, "--offline", "--cache", "/nonexistent/c.json")
    assert r[6]["reason"].startswith("no Atlas JSONL") and r[6]["reason"].endswith("; offline")


AFTER, BEFORE = "2026-09-20T00:00:00Z", "2026-09-01T00:00:00Z"
A, B, C, D, E = ("a" * 40, "b" * 40, "c" * 40, "d" * 40, "e" * 40)


def rec(pr: int, head: str, posted_at: str, labels=("receipt-first",)) -> dict:
    labelled = {"number": pr, "labels": list(labels)}
    return {"pr": labelled, "head_sha": head, "posted_at": posted_at, "verdict": "pass"}


# Counted rounds: (1, A), (1, B) and (4, E). (2, C) predates #10016; (3, D) is unlabelled.
SUMMARY_ATLAS = [
    rec(1, A, AFTER),
    rec(1, B, AFTER),
    rec(1, B, AFTER),
    rec(2, C, BEFORE),
    rec(3, D, AFTER, labels=()),
    rec(4, E, AFTER),
]


def summary_markers(fake: FakeCmds, root: Path, pages: dict[int, list]) -> None:
    write_atlas(root, SUMMARY_ATLAS)
    fake.on("gh pr list", "--label receipt-first", out=json.dumps([{"number": n} for n in pages]))
    for n, page in pages.items():
        fake.on(f"gh api repos/synaptent/aragora/issues/{n}/comments", out=json.dumps([page]))


def test_row6_derives_denominator_from_atlas_rounds_since_10016(fake, capsys, root):
    # A full head, a short head, and E's head on the wrong PR (which must not count).
    pages = {1: [{"body": MARK % A}, {"body": MARK % B[:7]}], 2: [{"body": MARK % E}], 4: []}
    summary_markers(fake, root, pages)
    _, r = rows(capsys)
    assert r[6]["summary_rounds"] == 3 and r[6]["rounds_with_summary"] == 2
    assert r[6]["marker_comments"] == 3 and r[6]["quorum_runs"] is None
    assert r[6]["ratio"] == 0.667 and r[6]["status"] == "fail" and "reason" not in r[6]
    assert r[6]["denominator"] == "atlas rounds since #10016"
    assert r[6]["atlas_newest_posted_at"] == AFTER
    _, md, _ = run(capsys, "--markdown")
    row6 = next(line for line in md.splitlines() if line.startswith("| 6 |"))
    assert "(informational 2/3 rounds since #10016 summarised)" in row6 and row6.endswith(
        "| fail |"
    )
    pages[4] = [{"body": MARK % E}]
    summary_markers(fake, root, pages)
    _, r = rows(capsys)
    assert (r[6]["rounds_with_summary"], r[6]["ratio"], r[6]["status"]) == (3, 1.0, "ok")


def test_row6_quorum_runs_overrides_the_derived_denominator(fake, capsys, root):
    summary_markers(fake, root, {1: [{"body": MARK % A}], 4: []})
    _, r = rows(capsys, "--quorum-runs", "1")
    assert r[6]["denominator"] == "--quorum-runs" and r[6]["summary_rounds"] == 3
    assert (r[6]["ratio"], r[6]["status"]) == (1.0, "ok")
    _, md, _ = run(capsys, "--markdown", "--quorum-runs", "1")
    assert "(informational 1/1)" in next(x for x in md.splitlines() if x.startswith("| 6 |"))


def test_row6_offline_keeps_cached_rounds_with_summary(fake, capsys, tmp_path, root):
    summary_markers(fake, root, {1: [{"body": MARK % A}], 4: []})
    rows(capsys)
    assert json.loads((tmp_path / "c.json").read_text())["metrics"]["6"]["rounds_with_summary"] == 1
    fake.calls.clear()
    _, r = rows(capsys, "--offline")
    assert r[6]["status"] == "unavailable" and r[6]["rounds_with_summary"] == 1
    assert r[6]["ratio"] == 0.333 and fake.matching("gh ") == []


def test_row6_reads_the_newest_atlas_release_once_per_tag(fake, capsys, root, monkeypatch):
    listed = [
        {"tagName": "atlas-v1", "publishedAt": "2026-09-04T04:04:32Z"},
        {"tagName": "atlas-2026-09-25", "publishedAt": "2026-09-25T07:58:02Z"},
        {"tagName": "atlas-2026-09-21", "publishedAt": "2026-09-21T05:42:45Z"},
    ]
    fake.on("gh release list", out=json.dumps(listed))
    fake.on("gh release view atlas-v1", out=json.dumps({"assets": [{"name": "atlas-v1.jsonl"}]}))
    fake.on("gh pr list", "--label receipt-first", out=json.dumps([{"number": 1}]))
    fake.on("gh api repos/synaptent/aragora/issues/1/comments", out=json.dumps([[]]))
    downloads: list[str] = []

    def run_cmd(argv, **kwargs):
        if argv[:3] == ["gh", "release", "download"]:
            downloads.append(argv[3])
            data = "".join(json.dumps(x) + "\n" for x in SUMMARY_ATLAS)
            (Path(kwargs["cwd"]) / "atlas-v1.jsonl").write_text(data)
            (Path(kwargs["cwd"]) / "atlas-v1.sample.jsonl").write_text("{}\n")
        return fake(argv, **kwargs)

    monkeypatch.setattr(sb, "run_cmd", run_cmd)
    _, r = rows(capsys)
    source = sb.ATLAS_DIR / "atlas-2026-09-25" / "atlas-v1.jsonl"
    assert downloads == ["atlas-2026-09-25"] and r[6]["source"] == str(source)
    assert r[6]["summary_rounds"] == 3 and r[6]["records"] == len(SUMMARY_ATLAS)
    rows(capsys)
    assert downloads == ["atlas-2026-09-25"]
    _, r = rows(capsys, "--offline")
    assert r[6]["source"] == str(source) and r[6]["summary_rounds"] == 3
    # A local v1 build in the repo must not shadow the downloaded release, online or offline.
    write_atlas(root, [rec(9, "f" * 40, BEFORE)])
    for argv in ((), ("--offline",)):
        _, r = rows(capsys, *argv)
        assert r[6]["source"] == str(source) and r[6]["summary_rounds"] == 3
    assert downloads == ["atlas-2026-09-25"]


def test_markdown_row6_baseline_cell_unchanged_and_informational_ratio(fake, capsys, root):
    markers(fake, root)
    row6 = lambda md: next(line for line in md.splitlines() if line.startswith("| 6 |"))
    _, md, _ = run(capsys, "--markdown", "--offline")
    cell = (
        "| 53 CHANGES-REQUESTED / 1659 records | ? aragora-advisory-summary comments; upper bound"
    )
    assert cell in row6(md) and "informational" not in row6(md) and "unavailable" in row6(md)
    _, md, _ = run(capsys, "--markdown", "--quorum-runs", "2")
    assert cell.replace("| ?", "| 3") in row6(md) and "(informational 3/2)" in row6(md)
    assert row6(md).endswith("| ok |")


def test_row8_first_hour_threshold_uses_target_commit_date(fake, capsys):
    tag, sha, url = "receipts-2026-10-01", "d" * 40, "https://github.com/synaptent/aragora/runs/7"
    fake.on(
        "gh release list", out=json.dumps([{"tagName": tag, "publishedAt": "2026-10-01T12:00:00Z"}])
    )
    assets = [{"name": f"pr{i}.odr.json"} for i in range(3)]
    fake.on(f"gh release view {tag}", out=json.dumps({"assets": assets, "targetCommitish": sha}))
    fake.on(f"gh api repos/synaptent/aragora/commits/{sha}", out="2026-10-01T10:00:00Z\n")
    run_row = {"databaseId": 7, "createdAt": "2026-10-01T11:00:00Z", "url": url}
    run_row["event"] = "workflow_dispatch"
    fake.on("gh run list", out=json.dumps([run_row]))
    fake.on("gh api repos/synaptent/aragora/actions/runs/7/jobs", out="1\n")
    _, r = rows(capsys)
    assert r[8]["first_hour_since"] == "2026-10-01T10:00:00Z" and r[8]["first_hour_run_ok"] is True
    assert r[8]["first_hour_run_url"] == url and r[8]["status"] == "ok" and r[8]["now"] == 3
    assert fake.matching("gh run list", "--json databaseId,createdAt,url,event")
    _, md, _ = run(capsys, "--markdown")
    assert f"| 3 ({url}) |" in md
    fake.on(f"gh api repos/synaptent/aragora/commits/{sha}", rc=1, err="HTTP 404")
    _, r = rows(capsys)
    assert r[8]["first_hour_since"] == "2026-10-01T12:00:00Z" and r[8]["first_hour_run_ok"] is False
    assert r[8]["first_hour_run_url"] is None and r[8]["status"] == "fail"


def test_row8_branch_target_commitish_resolves_through_the_tag(fake, capsys):
    tag = "receipts-2026-10-01"
    fake.on("gh release list", out=json.dumps([{"tagName": tag, "publishedAt": "2026-10-01"}]))
    view = {"assets": [{"name": f"pr{i}.odr.json"} for i in range(3)], "targetCommitish": "main"}
    fake.on(f"gh release view {tag}", out=json.dumps(view))
    fake.on(f"gh api repos/synaptent/aragora/commits/{tag}", out="2026-09-30T00:00:00Z\n")
    fake.on("gh api repos/synaptent/aragora/commits/main", out="2026-12-31T00:00:00Z\n")
    fake.on("gh run list", out="[]")
    _, r = rows(capsys)
    assert r[8]["first_hour_since"] == "2026-09-30T00:00:00Z"
    assert fake.matching("gh api repos/synaptent/aragora/commits/main") == []
    fake.on("gh release list", out=json.dumps([{"tagName": tag, "publishedAt": None}]))
    fake.on(f"gh api repos/synaptent/aragora/commits/{tag}", rc=1, err="HTTP 404")
    _, r = rows(capsys)
    assert r[8]["first_hour_since"] is None and r[8]["status"] == "fail" and "reason" not in r[8]


def regen(**over: int) -> str:
    return json.dumps({"metrics": [{"key": k, "value": v} for k, v in (KEYS | over).items()]})


def test_check_guardrails_limit_is_max_of_ceiling_and_origin_main(fake, capsys):
    fake.on("regenerate_metrics.py", out=regen(doc_files=1120))
    fake.on("regenerate_metrics.py", out=regen(doc_files=1120), cwd=MAIN_TREE)
    assert sb.main(GUARD) == 0
    out = capsys.readouterr().out
    assert "doc_files: 1120 (limit 1120) ok" in out and "guardrails ok" in out
    assert "origin/main mutual_import_cycles: 144 (aaaaaaa" in out and "(limit 144) ok" in out
    fake.on("regenerate_metrics.py", out=regen(doc_files=1121))
    fake.on("regenerate_metrics.py", out=regen(doc_files=1120), cwd=MAIN_TREE)
    assert sb.main(GUARD) == 1
    out = capsys.readouterr().out
    assert (
        "doc_files: 1121 (limit 1120) OVER" in out
        and "FAIL: guardrail regression: doc_files" in out
    )


def test_check_guardrails_falls_back_to_ceiling_when_main_unmeasurable(fake, capsys):
    fake.on("regenerate_metrics.py", out=regen(doc_files=1120))
    fake.on("regenerate_metrics.py", rc=1, err="boom", cwd=MAIN_TREE)
    fake.on("measure_import_graph.py", rc=1, err="boom", cwd=MAIN_TREE)
    assert sb.main(GUARD) == 1
    out = capsys.readouterr().out
    assert "origin/main mutual_import_cycles: unknown (aaaaaaa" in out
    assert "mutual_import_cycles: 144 (limit 140) OVER" in out
    assert "doc_files: 1120 (limit 1119) OVER" in out and "mypy_errors: 1744 (limit 1744) ok" in out


@pytest.mark.parametrize("now, rc, status", [(3206, 0, "ok"), (3207, 1, "OVER")])
def test_check_guardrails_openapi_ceiling_is_3206(fake, capsys, now, rc, status):
    fake.on("regenerate_metrics.py", out=regen(openapi_operations=now))
    fake.on("regenerate_metrics.py", out=regen(openapi_operations=3205), cwd=MAIN_TREE)
    assert sb.main(GUARD) == rc
    assert f"openapi_operations: {now} (limit 3206) {status}" in capsys.readouterr().out


def test_json_guardrails_carry_main_and_tolerant_status(fake, capsys):
    fake.on("regenerate_metrics.py", out=regen(doc_files=1120))
    fake.on("regenerate_metrics.py", out=regen(doc_files=1120), cwd=MAIN_TREE)
    doc, _ = rows(capsys, "--offline")
    docs = next(g for g in doc["guardrails"] if g["id"] == "doc_files")
    assert (docs["ceiling"], docs["now"], docs["main"], docs["status"]) == (1119, 1120, 1120, "ok")
    _, md, _ = run(capsys, "--markdown", "--offline")
    assert "| Docs pages | 1119 | 1119 | 1120 | ok (main 1120) |" in md
    fake.on("regenerate_metrics.py", out=regen(doc_files=1119), cwd=MAIN_TREE)
    doc, _ = rows(capsys, "--offline")
    docs = next(g for g in doc["guardrails"] if g["id"] == "doc_files")
    assert (docs["main"], docs["status"]) == (1119, "over")
    fake.on("regenerate_metrics.py", rc=1, err="boom", cwd=MAIN_TREE)
    doc, _ = rows(capsys, "--offline")
    docs = next(g for g in doc["guardrails"] if g["id"] == "doc_files")
    assert (docs["main"], docs["status"]) == (None, "over")
    assert [g["ceiling"] for g in doc["guardrails"]] == [140, 187, 97, 1119, 145, 3206]


def test_post_creates_new_comment_with_refs(fake, capsys):
    rc, out, _ = run(capsys, "--post", "--epic", "9966", "--offline")
    posts = fake.matching("gh issue comment")
    assert rc == 0 and "issuecomment-1" in out and len(posts) == 1 and posts[0][3] == "9966"
    body = Path(posts[0][posts[0].index("--body-file") + 1]).read_text()
    assert "23909906e8" in body and HEAD in body and "| Metric" in body


def test_check_guardrails_exit_codes(fake, capsys):
    assert sb.main(GUARD) == 0
    out = capsys.readouterr().out
    assert "origin/main mutual_import_cycles: 144 (aaaaaaa" in out and "(limit 144) ok" in out
    assert fake.matching("git fetch") == []
    fake.on("mypy aragora/", out="Found 1745 errors in 468 files\n")
    assert sb.main(GUARD) == 1
    assert "mypy_errors" in capsys.readouterr().out


def test_check_guardrails_mypy_fails_closed(fake, capsys):
    fake.on("mypy aragora/", out="", rc=124, err="timeout")
    assert sb.main(GUARD) == 1
    assert "mypy_errors: None (limit 1744) OVER" in capsys.readouterr().out
    fake.on("mypy aragora/", out="Success: no issues found in 4000 source files\n")
    assert sb.main(GUARD) == 0
    assert "mypy_errors: 0 (limit 1744) ok" in capsys.readouterr().out
    fake.on("measure_import_graph.py", out="", rc=1, err="boom")
    assert sb.main(GUARD) == 1
    assert "guardrail measurement failed" in capsys.readouterr().err


def test_row8_pull_request_runs_do_not_hide_a_green_first_hour_run(fake, capsys):
    """receipt-first-hour is skipped on pull_request runs; three newer PR runs
    must not push the green dispatch run out of the rows checked."""
    tag, sha, url = "receipts-2026-10-01", "e" * 40, "https://github.com/synaptent/aragora/runs/9"
    fake.on(
        "gh release list", out=json.dumps([{"tagName": tag, "publishedAt": "2026-10-01T12:00:00Z"}])
    )
    assets = [{"name": f"pr{i}.odr.json"} for i in range(3)]
    fake.on(f"gh release view {tag}", out=json.dumps({"assets": assets, "targetCommitish": sha}))
    fake.on(f"gh api repos/synaptent/aragora/commits/{sha}", out="2026-10-01T10:00:00Z\n")
    pr_runs = [
        {
            "databaseId": 20 + i,
            "createdAt": f"2026-10-02T0{i}:00:00Z",
            "url": "u",
            "event": "pull_request",
        }
        for i in range(3)
    ]
    dispatch = {
        "databaseId": 9,
        "createdAt": "2026-10-01T11:00:00Z",
        "url": url,
        "event": "workflow_dispatch",
    }
    fake.on("gh run list", out=json.dumps([*pr_runs, dispatch]))
    for i in range(3):
        fake.on(f"gh api repos/synaptent/aragora/actions/runs/{20 + i}/jobs", out="0\n")
    fake.on("gh api repos/synaptent/aragora/actions/runs/9/jobs", out="1\n")
    _, r = rows(capsys)
    assert r[8]["first_hour_run_url"] == url and r[8]["status"] == "ok"
    assert fake.matching("gh api repos/synaptent/aragora/actions/runs/20/jobs") == []


def test_row8_event_filter_runs_before_the_run_list_limit(fake, capsys):
    """gh applies --limit before any client-side filter, so 30 newer pull_request runs
    must not push the only green dispatch run out of the listed window."""
    tag, sha, url = "receipts-2026-10-01", "f" * 40, "https://github.com/synaptent/aragora/runs/5"
    fake.on(
        "gh release list", out=json.dumps([{"tagName": tag, "publishedAt": "2026-10-01T12:00:00Z"}])
    )
    assets = [{"name": f"pr{i}.odr.json"} for i in range(3)]
    fake.on(f"gh release view {tag}", out=json.dumps({"assets": assets, "targetCommitish": sha}))
    fake.on(f"gh api repos/synaptent/aragora/commits/{sha}", out="2026-10-01T10:00:00Z\n")
    pr_runs = [
        {"databaseId": 100 + i, "createdAt": f"2026-10-03T{i % 24:02d}:00:00Z", "url": "u"}
        | {"event": "pull_request"}
        for i in range(30)
    ]
    dispatch = {"databaseId": 5, "createdAt": "2026-10-01T11:00:00Z", "url": url}
    dispatch["event"] = "workflow_dispatch"
    fake.on("gh run list", out=json.dumps(pr_runs))
    fake.on("gh run list", "--event workflow_dispatch", out=json.dumps([dispatch]))
    fake.on("gh run list", "--event schedule", out="[]")
    fake.on("gh api repos/synaptent/aragora/actions/runs/5/jobs", out="1\n")
    _, r = rows(capsys)
    assert r[8]["first_hour_run_ok"] is True and r[8]["first_hour_run_url"] == url
    assert r[8]["status"] == "ok"
    listed = fake.matching("gh run list")
    assert listed and all("--event" in call for call in listed)
