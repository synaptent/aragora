"""Real-entrypoint tests for ``scripts/check_factory_execution_instructions.py``.

Each case runs the actual script with argv in a credential-stripped child
process against synthetic JSON sources, retains raw stdout/stderr/exit under
the case directory and hashes the sources before and after. Findings cite both
sides of every contradiction; nothing here resolves a conflict, grants a
permission or edits a source.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.scripts import factory_execution_fixtures as fx

# --- VAL-INST-001: conflicts --------------------------------------------------


def test_conflicts_contradictory_read_cites_both_sides_json(tmp_path: Path) -> None:
    mission = fx.write_source(tmp_path, fx.mission_source())
    operator = fx.write_source(tmp_path, fx.operator_source())
    run = fx.run_cli(
        tmp_path,
        "contradictory-read",
        fx.CHECKER,
        [*fx.source_args(mission, operator), "--feature", fx.FEATURE, "--json"],
        sources=[mission, operator],
    )

    assert run.exit_code == 1, run.stderr
    assert run.sources_unchanged
    report = run.json
    assert report["schema"] == "aragora-factory-execution-instruction-check/1"
    assert report["banner"].startswith("READ-ONLY DIAGNOSTIC PROJECTION")
    assert report["authority_resolved"] is False and report["sources_modified"] is False

    by_code = fx.diagnostics_by_code(report)
    [read] = by_code["contradictory_read"]
    assert read["severity"] == "conflict"
    assert fx.SHARED_PATH in read["message"]
    assert fx.reference_keys(read) == {"mission:read-contract", "operator:deny-contract"}
    refs = {r["statement_id"]: r for r in read["references"]}
    assert refs["read-contract"]["ref"] == "mission-worker-base:1.1"
    assert refs["deny-contract"]["ref"] == "steering.md:3"
    assert refs["deny-contract"]["origin"] == "synthetic operator steering note"
    # The report describes the contradiction; it does not say which side wins.
    assert "neither side is overridden" in read["message"]


def test_conflicts_grants_budgets_owners_and_unknowns_are_all_reported(tmp_path: Path) -> None:
    mission = fx.write_source(tmp_path, fx.mission_source())
    operator = fx.write_source(tmp_path, fx.operator_source())
    run = fx.run_cli(
        tmp_path,
        "grant-budget-owner",
        fx.CHECKER,
        [*fx.source_args(mission, operator), "--feature", fx.FEATURE, "--json"],
        sources=[mission, operator],
    )
    assert run.exit_code == 1 and run.sources_unchanged
    by_code = fx.diagnostics_by_code(run.json)

    grant_conflicts = by_code["conflicting_grant"]
    route_conflict = next(d for d in grant_conflicts if "author_route" in d["message"])
    assert fx.reference_keys(route_conflict) == {"mission:route-grant", "operator:route-grant"}
    assert "no winner is chosen" in route_conflict["message"]
    collection_conflict = next(d for d in grant_conflicts if "collection" in d["message"])
    assert fx.reference_keys(collection_conflict) == {
        "operator:collection-grant",
        "operator:collection-denial",
    }
    assert "both granted and denied" in collection_conflict["message"]

    [budget] = by_code["conflicting_budget"]
    assert "factory-workers" in budget["message"] and "consumed" in budget["message"]
    assert fx.reference_keys(budget) == {"mission:workers-budget", "operator:workers-budget"}

    [owner] = by_code["ownership_conflict"]
    assert fx.reference_keys(owner) == {"mission:owner", "operator:other-owner"}
    assert "not shared exclusion proof" in owner["message"]

    [applicability] = by_code["unknown_applicability"]
    assert fx.reference_keys(applicability) == {"operator:collection-grant"}
    assert applicability["severity"] == "unknown"
    [authority] = by_code["unknown_authority"]
    assert fx.reference_keys(authority) == {"operator:collection-grant"}

    [ambiguous] = by_code["next_action_ambiguous"]
    assert fx.reference_keys(ambiguous) == {"mission:next", "operator:next"}
    assert "--next-action" in ambiguous["message"]

    summary = run.json["summary"]
    assert summary["conflict"] == 6 and summary["unknown"] == 2
    assert run.json["statement_partition"] == {
        "applicable": 19,
        "unknown_applicability": 1,
        "unrelated": 3,
        "history_excluded": 3,
    }


def test_conflicts_text_output_lists_references_on_both_sides(tmp_path: Path) -> None:
    mission = fx.write_source(tmp_path, fx.mission_source())
    operator = fx.write_source(tmp_path, fx.operator_source())
    run = fx.run_cli(
        tmp_path,
        "text-output",
        fx.CHECKER,
        [*fx.source_args(mission, operator), "--feature", fx.FEATURE],
        sources=[mission, operator],
    )
    assert run.exit_code == 1 and run.sources_unchanged
    text = run.text
    assert text.startswith("READ-ONLY DIAGNOSTIC PROJECTION")
    assert "[conflict] contradictory_read:" in text
    assert "<- mission:read-contract (mission-worker-base:1.1)" in text
    assert "<- operator:deny-contract (steering.md:3)" in text
    assert "findings: conflicts=6 unknown=2" in text
    assert text.rstrip().endswith("authority_resolved: false; sources_modified: false")
    assert fx.HISTORY_TEXT not in text


def test_conflicts_consistent_sources_exit_zero_without_findings(tmp_path: Path) -> None:
    mission = fx.write_source(tmp_path, fx.mission_source())
    run = fx.run_cli(
        tmp_path,
        "clean",
        fx.CHECKER,
        [*fx.source_args(mission), "--feature", fx.FEATURE, "--json"],
        sources=[mission],
    )
    assert run.exit_code == 0, run.stderr
    assert run.sources_unchanged
    assert run.json["diagnostics"] == []
    assert run.json["summary"] == {"conflict": 0, "unknown": 0}
    # A clean check is still not an authorization.
    assert run.json["authority_resolved"] is False


def test_conflicts_explicit_next_action_selection_is_recorded_not_inferred(
    tmp_path: Path,
) -> None:
    mission = fx.write_source(tmp_path, fx.mission_source())
    operator = fx.write_source(tmp_path, fx.operator_source())
    selected = fx.run_cli(
        tmp_path,
        "explicit-selection",
        fx.CHECKER,
        [
            *fx.source_args(mission, operator),
            "--feature",
            fx.FEATURE,
            "--next-action",
            "operator:next",
            "--json",
        ],
        sources=[mission, operator],
    )
    assert selected.exit_code == 1 and selected.sources_unchanged
    by_code = fx.diagnostics_by_code(selected.json)
    assert "next_action_ambiguous" not in by_code
    assert selected.json["selected_next_action"] == "operator:next"
    # The other conflicts are untouched by choosing a next action.
    assert "contradictory_read" in by_code and "conflicting_grant" in by_code

    unknown = fx.run_cli(
        tmp_path,
        "unknown-selection",
        fx.CHECKER,
        [
            *fx.source_args(mission, operator),
            "--feature",
            fx.FEATURE,
            "--next-action",
            "operator:does-not-exist",
            "--json",
        ],
        sources=[mission, operator],
    )
    assert unknown.exit_code == 1
    [missing] = fx.diagnostics_by_code(unknown.json)["next_action_selection_unknown"]
    assert "operator:does-not-exist" in missing["message"]


def test_conflicts_unknown_budget_balance_is_reported_not_derived(tmp_path: Path) -> None:
    document = fx.mission_source()
    document["statements"] = [
        s for s in document["statements"] if s["id"] not in {"workers-budget", "rescue-budget"}
    ] + [
        {
            "id": "opaque-budget",
            "type": "budget",
            "name": "one-shot-grant",
            "limit": 1,
            "authority": "operator",
            "applies_to": [fx.FEATURE],
        }
    ]
    mission = fx.write_source(tmp_path, document)
    run = fx.run_cli(
        tmp_path,
        "budget-unknown",
        fx.CHECKER,
        [*fx.source_args(mission), "--feature", fx.FEATURE, "--json"],
        sources=[mission],
    )
    assert run.exit_code == 1
    [balance] = fx.diagnostics_by_code(run.json)["budget_balance_not_supplied"]
    assert balance["severity"] == "unknown"
    assert fx.reference_keys(balance) == {"mission:opaque-budget"}


def test_conflicts_inconsistent_supplied_budget_arithmetic_is_flagged(tmp_path: Path) -> None:
    document = fx.mission_source()
    for statement in document["statements"]:
        if statement["id"] == "workers-budget":
            statement["remaining"] = 3  # limit 4 - consumed 2 != 3
    mission = fx.write_source(tmp_path, document)
    run = fx.run_cli(
        tmp_path,
        "budget-arithmetic",
        fx.CHECKER,
        [*fx.source_args(mission), "--feature", fx.FEATURE, "--json"],
        sources=[mission],
    )
    assert run.exit_code == 1
    [budget] = fx.diagnostics_by_code(run.json)["conflicting_budget"]
    assert "limit - consumed != remaining" in budget["message"]
    assert fx.reference_keys(budget) == {"mission:workers-budget"}


def _with_remaining_only_budget(remaining: int | float) -> dict:
    """mission_source plus a second factory-workers budget stated as a bare balance."""
    document = fx.mission_source()
    document["statements"].append(
        {
            "id": "workers-remaining",
            "type": "budget",
            "name": "factory-workers",
            "remaining": remaining,
            "authority": "operator",
            "applies_to": "*",
            "ref": "steering.md:capacity",
        }
    )
    return document


def test_conflicts_mixed_budget_representations_with_different_balances_are_flagged(
    tmp_path: Path,
) -> None:
    # limit=4/consumed=2 (derivable remaining 2) versus a supplied remaining=1:
    # no raw field is stated twice, but the effective balances disagree.
    mission = fx.write_source(tmp_path, _with_remaining_only_budget(1))
    run = fx.run_cli(
        tmp_path,
        "budget-mixed-conflict",
        fx.CHECKER,
        [*fx.source_args(mission), "--feature", fx.FEATURE, "--json"],
        sources=[mission],
    )
    assert run.exit_code == 1, run.stderr
    assert run.sources_unchanged
    by_code = fx.diagnostics_by_code(run.json)
    [budget] = by_code["conflicting_budget"]
    assert budget["severity"] == "conflict"
    assert fx.reference_keys(budget) == {"mission:workers-budget", "mission:workers-remaining"}
    assert "factory-workers" in budget["message"]
    assert "derived" in budget["message"] and "supplied" in budget["message"]
    assert "no balance is chosen" in budget["message"]
    assert "budget_balance_not_supplied" not in by_code
    assert run.json["summary"] == {"conflict": 1, "unknown": 0}

    text = fx.run_cli(
        tmp_path,
        "budget-mixed-conflict-text",
        fx.CHECKER,
        [*fx.source_args(mission), "--feature", fx.FEATURE],
        sources=[mission],
    )
    assert text.exit_code == 1
    assert "[conflict] conflicting_budget:" in text.text
    assert "<- mission:workers-budget (AGENTS.md:capacity)" in text.text
    assert "<- mission:workers-remaining (steering.md:capacity)" in text.text


def test_conflicts_mixed_budget_representations_with_equal_balances_are_consistent(
    tmp_path: Path,
) -> None:
    mission = fx.write_source(tmp_path, _with_remaining_only_budget(2))
    run = fx.run_cli(
        tmp_path,
        "budget-mixed-equal",
        fx.CHECKER,
        [*fx.source_args(mission), "--feature", fx.FEATURE, "--json"],
        sources=[mission],
    )
    assert run.exit_code == 0, run.stderr
    assert run.sources_unchanged
    assert run.json["diagnostics"] == []
    assert run.json["summary"] == {"conflict": 0, "unknown": 0}


def test_conflicts_mixed_budget_representations_with_equal_float_balance_are_consistent(
    tmp_path: Path,
) -> None:
    # limit=4/consumed=2 derives 2; a supplied remaining=2.0 states the same
    # balance and is only spelled differently in JSON.
    mission = fx.write_source(tmp_path, _with_remaining_only_budget(2.0))
    assert b"2.0" in mission.read_bytes()
    run = fx.run_cli(
        tmp_path,
        "budget-mixed-equal-float",
        fx.CHECKER,
        [*fx.source_args(mission), "--feature", fx.FEATURE, "--json"],
        sources=[mission],
    )
    assert run.exit_code == 0, run.stderr
    assert run.sources_unchanged
    assert run.json["diagnostics"] == []
    assert run.json["summary"] == {"conflict": 0, "unknown": 0}


def test_conflicts_same_budget_field_stated_as_equal_int_and_float_is_consistent(
    tmp_path: Path,
) -> None:
    # Both statements supply the raw remaining field: 2 and 2.0 are one value.
    document = _with_remaining_only_budget(2.0)
    document["statements"].append(
        {
            "id": "workers-remaining-int",
            "type": "budget",
            "name": "factory-workers",
            "remaining": 2,
            "authority": "operator",
            "applies_to": "*",
            "ref": "steering.md:capacity-restated",
        }
    )
    mission = fx.write_source(tmp_path, document)
    run = fx.run_cli(
        tmp_path,
        "budget-raw-equal-float",
        fx.CHECKER,
        [*fx.source_args(mission), "--feature", fx.FEATURE, "--json"],
        sources=[mission],
    )
    assert run.exit_code == 0, run.stderr
    assert run.sources_unchanged
    assert run.json["diagnostics"] == []

    # A genuinely different raw value still conflicts with every reference kept.
    document["statements"][-1]["remaining"] = 1
    differing = fx.write_source(tmp_path, document, name="mission-differing.json")
    run = fx.run_cli(
        tmp_path,
        "budget-raw-differing",
        fx.CHECKER,
        [*fx.source_args(differing), "--feature", fx.FEATURE, "--json"],
        sources=[differing],
    )
    assert run.exit_code == 1, run.stderr
    conflicts = fx.diagnostics_by_code(run.json)["conflicting_budget"]
    assert any("differing remaining values" in c["message"] for c in conflicts)
    assert all(
        fx.reference_keys(c)
        == {"mission:workers-budget", "mission:workers-remaining", "mission:workers-remaining-int"}
        for c in conflicts
    )


# --- failure paths ------------------------------------------------------------


def test_conflicts_unusable_sources_exit_two_with_reason(tmp_path: Path) -> None:
    missing = fx.run_cli(
        tmp_path,
        "missing-source",
        fx.CHECKER,
        ["--source", str(tmp_path / "absent.json"), "--feature", fx.FEATURE, "--json"],
    )
    assert missing.exit_code == 2 and missing.stdout == b""
    assert b"cannot read source" in missing.stderr

    no_sources = fx.run_cli(tmp_path, "no-source", fx.CHECKER, ["--feature", fx.FEATURE])
    assert no_sources.exit_code == 2
    assert b"at least one --source is required" in no_sources.stderr

    bad_json = tmp_path / "bad.json"
    bad_json.write_bytes(b"{not json")
    invalid = fx.run_cli(
        tmp_path,
        "bad-json",
        fx.CHECKER,
        ["--source", str(bad_json), "--feature", fx.FEATURE],
        sources=[bad_json],
    )
    assert invalid.exit_code == 2 and invalid.sources_unchanged
    assert b"not valid UTF-8 JSON" in invalid.stderr

    wrong_schema = fx.mission_source()
    wrong_schema["schema"] = "something-else/9"
    schema_path = fx.write_source(tmp_path, wrong_schema, name="wrong-schema")
    schema = fx.run_cli(
        tmp_path,
        "wrong-schema",
        fx.CHECKER,
        ["--source", str(schema_path), "--feature", fx.FEATURE],
        sources=[schema_path],
    )
    assert schema.exit_code == 2 and schema.sources_unchanged
    assert b"schema must be 'aragora-factory-execution-source/1'" in schema.stderr

    duplicate = fx.mission_source()
    duplicate["statements"].append(dict(duplicate["statements"][0]))
    duplicate_path = fx.write_source(tmp_path, duplicate, name="duplicate")
    dup = fx.run_cli(
        tmp_path,
        "duplicate-id",
        fx.CHECKER,
        ["--source", str(duplicate_path), "--feature", fx.FEATURE],
        sources=[duplicate_path],
    )
    assert dup.exit_code == 2
    assert b"duplicate statement id 'feature'" in dup.stderr

    bad_type = fx.mission_source()
    bad_type["statements"][0]["type"] = "authority"
    bad_type_path = fx.write_source(tmp_path, bad_type, name="bad-type")
    typed = fx.run_cli(
        tmp_path,
        "bad-type",
        fx.CHECKER,
        ["--source", str(bad_type_path), "--feature", fx.FEATURE],
        sources=[bad_type_path],
    )
    assert typed.exit_code == 2
    assert b"type must be one of" in typed.stderr

    same_id_twice = fx.run_cli(
        tmp_path,
        "duplicate-source-id",
        fx.CHECKER,
        [
            "--source",
            str(fx.write_source(tmp_path, fx.mission_source(), name="a")),
            "--source",
            str(fx.write_source(tmp_path, fx.mission_source(), name="b")),
            "--feature",
            fx.FEATURE,
        ],
    )
    assert same_id_twice.exit_code == 2
    assert b"duplicate source_id 'mission'" in same_id_twice.stderr


def test_conflicts_output_is_additive_and_never_overwrites(tmp_path: Path) -> None:
    mission = fx.write_source(tmp_path, fx.mission_source())
    operator = fx.write_source(tmp_path, fx.operator_source())
    output = tmp_path / "reports" / "check.json"
    first = fx.run_cli(
        tmp_path,
        "output-first",
        fx.CHECKER,
        [*fx.source_args(mission, operator), "--feature", fx.FEATURE, "--output", str(output)],
        sources=[mission, operator],
    )
    assert first.exit_code == 1 and first.sources_unchanged
    written = json.loads(output.read_text(encoding="utf-8"))
    assert written["feature_id"] == fx.FEATURE
    assert [s["source_id"] for s in written["sources"]] == ["mission", "operator"]
    assert written["sources"][0]["sha256"] == fx.sha256_of(mission)
    assert written["sources"][1]["sha256"] == fx.sha256_of(operator)
    original_bytes = output.read_bytes()

    second = fx.run_cli(
        tmp_path,
        "output-second",
        fx.CHECKER,
        [*fx.source_args(mission, operator), "--feature", fx.FEATURE, "--output", str(output)],
        sources=[mission, operator],
    )
    assert second.exit_code == 2
    assert b"refusing to overwrite existing" in second.stderr
    assert output.read_bytes() == original_bytes


def test_conflicts_help_exits_zero_and_describes_read_only_scope(tmp_path: Path) -> None:
    run = fx.run_cli(tmp_path, "help", fx.CHECKER, ["--help"])
    assert run.exit_code == 0
    assert b"--source" in run.stdout and b"--feature" in run.stdout
    assert b"never edits a source" in run.stdout
