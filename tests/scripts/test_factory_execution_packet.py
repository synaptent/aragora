"""Real-entrypoint tests for ``scripts/build_factory_execution_packet.py``.

Each case runs the actual script with argv in a credential-stripped child
process against synthetic JSON sources, retains raw stdout/stderr/exit under
the case directory and hashes the sources before and after. The packet must
carry every applicable supplied reference, flag what it cannot resolve, leave
unrelated history out, and keep lifecycle stages as separate observations.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.scripts import factory_execution_fixtures as fx


def _build(tmp_path: Path, name: str, *sources: Path, extra: list[str] | None = None) -> fx.CliRun:
    return fx.run_cli(
        tmp_path,
        name,
        fx.PACKET,
        [*fx.source_args(*sources), "--feature", fx.FEATURE, *(extra or [])],
        sources=list(sources),
    )


def _refs(items: list[dict]) -> set[str]:
    return {f"{i['source']['source_id']}:{i['source']['statement_id']}" for i in items}


# --- VAL-INST-002: completeness -----------------------------------------------


def test_completeness_packet_carries_every_applicable_reference(tmp_path: Path) -> None:
    mission = fx.write_source(tmp_path, fx.mission_source())
    run = _build(tmp_path, "complete", mission, extra=["--format", "json"])

    assert run.exit_code == 0, run.stderr
    assert run.sources_unchanged
    packet = run.json
    assert packet["schema"] == "aragora-factory-execution-dispatch-packet/1"
    assert packet["banner"].startswith("READ-ONLY DIAGNOSTIC PROJECTION")
    assert packet["flags"] == [] and packet["diagnostics"] == []

    feature = packet["selected_feature"]
    assert feature["feature_id"] == fx.FEATURE
    assert feature["titles"] == ["Read-only instruction checker and dispatch packet"]
    assert feature["acceptance_refs"] == ["VAL-INST-001", "VAL-INST-002", "VAL-INST-003"]
    assert _refs([{"source": s} for s in feature["sources"]]) == {"mission:feature"}

    action = packet["next_action"]
    assert action["text"] == "Add checker and packet scripts with tests; commit; no release"
    assert action["source"]["ref"] == "AGENTS.md:mission-directives"
    assert action["selection"] == "sole applicable next_action statement"

    [grant] = packet["grants"]
    assert grant["subject"] == "author_route" and grant["value"] == fx.AUTHOR_ROUTE
    assert grant["authority"] == "operator UI-saved model settings"
    assert grant["source"]["ref"] == "AGENTS.md:routes"
    assert packet["denials"] == []

    [budget] = packet["budgets"]
    assert budget["name"] == "factory-workers"
    assert budget["limit"] == 4 and budget["consumed"] == 2 and budget["remaining"] == 2
    assert budget["balance_source"] == "derived: supplied limit - supplied consumed"
    assert budget["source"]["ref"] == "AGENTS.md:capacity"

    assert [a["assertion_id"] for a in packet["acceptance"]] == [
        "VAL-INST-001",
        "VAL-INST-002",
        "VAL-INST-003",
    ]
    assert _refs(packet["acceptance"]) == {"mission:val-1", "mission:val-2", "mission:val-3"}

    [owner] = packet["ownership"]
    assert owner["owner_session"] == fx.OWNER_SESSION and owner["kind"] == "local"
    assert owner["lease_id"] == "synthetic-lease"

    routes = packet["routes"]
    assert routes["requested"] == {
        "status": "supplied",
        "value": fx.AUTHOR_ROUTE,
        "sources": [
            {
                "source_id": "mission",
                "statement_id": "route-requested",
                "ref": None,
                "origin": "synthetic mission AGENTS.md / features.json projection",
            }
        ],
    }
    assert routes["configured"]["status"] == "supplied"
    assert routes["observed"] == {"status": "unknown", "value": None, "sources": []}

    reads = packet["reads"]
    [required] = reads["required"]
    assert required["path"] == fx.SHARED_PATH
    assert required["source"] == {
        "source_id": "mission",
        "statement_id": "read-contract",
        "ref": "mission-worker-base:1.1",
        "origin": "synthetic mission AGENTS.md / features.json projection",
    }
    assert reads["denied"] == []

    assert packet["unresolved_applicability"] == []
    assert packet["authority_resolved"] is False and packet["sources_modified"] is False
    [provenance] = packet["sources"]
    assert provenance["sha256"] == fx.sha256_of(mission) and provenance["path"] == str(mission)


def test_completeness_applicable_read_statements_are_projected_not_dropped(
    tmp_path: Path,
) -> None:
    document = fx.mission_source()
    document["statements"].append(
        {
            "id": "deny-scratch",
            "type": "read_denied",
            "path": "/other/mission/scratch",
            "applies_to": "*",
            "ref": "AGENTS.md:boundaries",
        }
    )
    document["statements"].append(
        {
            "id": "unrelated-read",
            "type": "read_required",
            "path": "/other/feature/only.md",
            "applies_to": [fx.OTHER_FEATURE],
        }
    )
    mission = fx.write_source(tmp_path, document)
    run = _build(tmp_path, "reads", mission, extra=["--format", "json"])

    assert run.exit_code == 0, run.stderr
    assert run.sources_unchanged
    packet = run.json
    assert packet["flags"] == []
    assert _refs(packet["reads"]["required"]) == {"mission:read-contract"}
    assert _refs(packet["reads"]["denied"]) == {"mission:deny-scratch"}
    [denied] = packet["reads"]["denied"]
    assert denied["path"] == "/other/mission/scratch"
    assert denied["source"]["ref"] == "AGENTS.md:boundaries"
    assert "/other/feature/only.md" not in json.dumps(packet)
    assert packet["excluded"]["unrelated"] == 4

    text = _build(tmp_path, "reads-text", mission).text
    assert "reads:" in text
    assert (
        f"  - required {fx.SHARED_PATH} <- mission:read-contract (mission-worker-base:1.1)" in text
    )
    assert (
        "  - DENIED /other/mission/scratch <- mission:deny-scratch (AGENTS.md:boundaries)" in text
    )
    assert "/other/feature/only.md" not in text


def test_completeness_unknown_applicability_is_flagged_not_dropped(tmp_path: Path) -> None:
    document = fx.mission_source()
    document["statements"].append(
        {
            "id": "one-shot",
            "type": "budget",
            "name": "one-shot-collection-grant",
            "limit": 1,
            "consumed": 0,
            "remaining": 1,
            "authority": "operator",
            "ref": "steering.md:20",
            # applies_to deliberately absent
        }
    )
    mission = fx.write_source(tmp_path, document)
    run = _build(tmp_path, "unknown-applicability", mission, extra=["--format", "json"])

    assert run.exit_code == 1 and run.sources_unchanged
    packet = run.json
    assert packet["flags"] == ["unknown_applicability"]
    assert [b["name"] for b in packet["budgets"]] == ["factory-workers"]
    [unresolved] = packet["unresolved_applicability"]
    assert unresolved["id"] == "one-shot" and unresolved["type"] == "budget"
    assert unresolved["applicability"] == "unknown"
    assert unresolved["remaining"] == 1 and unresolved["source"]["ref"] == "steering.md:20"
    [diag] = packet["diagnostics"]
    assert diag["code"] == "unknown_applicability"
    assert fx.reference_keys(diag) == {"mission:one-shot"}


def test_completeness_budget_balance_is_unknown_when_not_supplied(tmp_path: Path) -> None:
    document = fx.mission_source()
    for statement in document["statements"]:
        if statement["id"] == "workers-budget":
            del statement["consumed"]
    mission = fx.write_source(tmp_path, document)
    run = _build(tmp_path, "budget-unknown", mission, extra=["--format", "json"])

    assert run.exit_code == 1
    [budget] = run.json["budgets"]
    assert budget["limit"] == 4 and budget["consumed"] is None and budget["remaining"] is None
    assert budget["balance_source"] == "unknown: not supplied and not derivable"
    assert run.json["flags"] == ["budget_balance_not_supplied"]


def test_completeness_conflicting_sources_are_carried_with_both_sides(tmp_path: Path) -> None:
    mission = fx.write_source(tmp_path, fx.mission_source())
    operator = fx.write_source(tmp_path, fx.operator_source())
    run = _build(tmp_path, "conflicting", mission, operator, extra=["--format", "json"])

    assert run.exit_code == 1 and run.sources_unchanged
    packet = run.json
    # Both route grants are reproduced; the packet does not pick one.
    assert _refs(packet["grants"]) == {"mission:route-grant", "operator:route-grant"}
    assert {g["value"] for g in packet["grants"]} == {fx.AUTHOR_ROUTE, fx.VALIDATOR_ROUTE}
    assert _refs(packet["denials"]) == {"operator:collection-denial"}
    assert _refs(packet["budgets"]) == {"mission:workers-budget", "operator:workers-budget"}
    assert {b["remaining"] for b in packet["budgets"]} == {2, 1}
    assert _refs(packet["ownership"]) == {"mission:owner", "operator:other-owner"}
    # A contradictory read is carried on both sides, never resolved by dropping one.
    assert _refs(packet["reads"]["required"]) == {"mission:read-contract"}
    assert _refs(packet["reads"]["denied"]) == {"operator:deny-contract"}
    assert packet["next_action"] is None
    assert set(packet["flags"]) == {
        "contradictory_read",
        "conflicting_grant",
        "conflicting_budget",
        "ownership_conflict",
        "unknown_applicability",
        "unknown_authority",
        "next_action_ambiguous",
    }
    assert [u["id"] for u in packet["unresolved_applicability"]] == ["collection-grant"]


def test_completeness_text_output_is_concise_and_sourced(tmp_path: Path) -> None:
    mission = fx.write_source(tmp_path, fx.mission_source())
    run = _build(tmp_path, "text", mission)

    assert run.exit_code == 0 and run.sources_unchanged
    text = run.text
    assert text.startswith("READ-ONLY DIAGNOSTIC PROJECTION")
    assert f"feature: {fx.FEATURE}" in text
    assert (
        "next_action: Add checker and packet scripts with tests; commit; no release <- mission:next"
        in text
    )
    assert (
        f'author_route="{fx.AUTHOR_ROUTE}" authority=operator UI-saved model settings <- mission:route-grant'
        in text
    )
    assert (
        "factory-workers: limit=4 consumed=2 remaining=2 (derived: supplied limit - supplied consumed)"
        in text
    )
    assert "VAL-INST-002 <- mission:val-2" in text
    assert f"owner_session={fx.OWNER_SESSION}" in text
    assert (
        f'routes: requested=supplied("{fx.AUTHOR_ROUTE}") configured=supplied("{fx.AUTHOR_ROUTE}") observed=unknown'
        in text
    )
    assert (
        "lifecycle: delivered=observed acknowledged=observed started=unknown accepted_completion=unknown"
        in text
    )
    assert "excluded: unrelated=3 history=3 (not copied; sources unchanged)" in text
    assert "flags: none" in text
    assert f"sha256={fx.sha256_of(mission)}" in text
    assert fx.HISTORY_TEXT not in text


def test_completeness_mixed_budget_representations_are_carried_and_flagged(
    tmp_path: Path,
) -> None:
    document = fx.mission_source()
    document["statements"].append(
        {
            "id": "workers-remaining",
            "type": "budget",
            "name": "factory-workers",
            "remaining": 1,
            "authority": "operator",
            "applies_to": "*",
            "ref": "steering.md:capacity",
        }
    )
    mission = fx.write_source(tmp_path, document)
    run = _build(tmp_path, "budget-mixed", mission, extra=["--format", "json"])

    assert run.exit_code == 1, run.stderr
    packet = run.json
    assert packet["flags"] == ["conflicting_budget"]
    [diag] = packet["diagnostics"]
    assert fx.reference_keys(diag) == {"mission:workers-budget", "mission:workers-remaining"}
    # Both balances are reproduced with their own derivation; neither is picked.
    by_id = {b["source"]["statement_id"]: b for b in packet["budgets"]}
    assert by_id["workers-budget"]["remaining"] == 2
    assert by_id["workers-budget"]["balance_source"].startswith("derived")
    assert by_id["workers-remaining"]["remaining"] == 1
    assert by_id["workers-remaining"]["balance_source"] == "supplied"

    text = _build(tmp_path, "budget-mixed-text", mission).text
    assert "factory-workers: limit=4 consumed=2 remaining=2" in text
    assert "factory-workers: limit=None consumed=None remaining=1 (supplied)" in text
    assert "[conflict] conflicting_budget:" in text
    assert "<- mission:workers-remaining (steering.md:capacity)" in text


def test_completeness_equal_int_and_float_budget_balances_are_carried_without_flag(
    tmp_path: Path,
) -> None:
    document = fx.mission_source()
    document["statements"].append(
        {
            "id": "workers-remaining",
            "type": "budget",
            "name": "factory-workers",
            "remaining": 2.0,
            "authority": "operator",
            "applies_to": "*",
            "ref": "steering.md:capacity",
        }
    )
    mission = fx.write_source(tmp_path, document)
    run = _build(tmp_path, "budget-mixed-equal-float", mission, extra=["--format", "json"])

    assert run.exit_code == 0, run.stderr
    assert run.sources_unchanged
    packet = run.json
    assert packet["flags"] == [] and packet["diagnostics"] == []
    # Each statement keeps its own supplied value and derivation; 2.0 is not
    # rewritten to 2 and neither balance is chosen over the other.
    by_id = {b["source"]["statement_id"]: b for b in packet["budgets"]}
    assert by_id["workers-budget"]["remaining"] == 2
    assert by_id["workers-budget"]["balance_source"].startswith("derived")
    assert by_id["workers-remaining"]["remaining"] == 2.0
    assert by_id["workers-remaining"]["balance_source"] == "supplied"
    assert b'"remaining": 2.0' in run.stdout
    assert _refs(packet["budgets"]) == {"mission:workers-budget", "mission:workers-remaining"}

    text = _build(tmp_path, "budget-mixed-equal-float-text", mission).text
    assert "factory-workers: limit=4 consumed=2 remaining=2" in text
    assert "factory-workers: limit=None consumed=None remaining=2.0 (supplied)" in text
    assert "conflicting_budget" not in text
    assert "flags: none" in text


def _applicable_keys(document: dict) -> set[str]:
    keys: set[str] = set()
    for s in document["statements"]:
        scope = s.get("applies_to")
        if s["type"] == "history":
            continue
        if scope == "*" or (isinstance(scope, list) and fx.FEATURE in scope):
            keys.add(f"{document['source_id']}:{s['id']}")
    return keys


def test_completeness_text_output_keeps_route_lifecycle_and_note_references(
    tmp_path: Path,
) -> None:
    document = fx.mission_source()
    document["statements"] += [
        {
            "id": "constraint-note",
            "type": "note",
            "text": "Use the owner-provided bounded inputs",
            "applies_to": "*",
            "ref": "steering.md:12",
        },
        {
            "id": "started",
            "type": "lifecycle",
            "event": "started",
            "at": "2026-09-22T05:40:25Z",
            "observed_by": "worker_started progress event",
            "detail": "modelId observed at start; backend route not independently observed",
            "applies_to": [fx.FEATURE],
        },
        {
            "id": "unrelated-note",
            "type": "note",
            "text": "OTHER FEATURE NOTE THAT MUST NOT BE COPIED",
            "applies_to": [fx.OTHER_FEATURE],
        },
    ]
    mission = fx.write_source(tmp_path, document)
    as_json = _build(tmp_path, "refs-json", mission, extra=["--format", "json"])
    assert as_json.exit_code == 0, as_json.stderr
    [note] = as_json.json["notes"]
    assert note["text"] == "Use the owner-provided bounded inputs"
    assert note["source"]["ref"] == "steering.md:12"

    run = _build(tmp_path, "refs-text", mission)
    assert run.exit_code == 0, run.stderr
    assert run.sources_unchanged
    text = run.text
    # Every applicable statement reference the JSON carries is also in the text.
    missing = {key for key in _applicable_keys(document) if key not in text}
    assert missing == set(), missing
    # Routes and lifecycle keep their summary lines and now cite their statements.
    assert (
        f'routes: requested=supplied("{fx.AUTHOR_ROUTE}") configured=supplied("{fx.AUTHOR_ROUTE}") observed=unknown'
        in text
    )
    assert f'  - requested="{fx.AUTHOR_ROUTE}" <- mission:route-requested' in text
    assert f'  - configured="{fx.AUTHOR_ROUTE}" <- mission:route-configured' in text
    assert (
        "lifecycle: delivered=observed acknowledged=observed started=observed accepted_completion=unknown"
        in text
    )
    assert (
        "  - delivered at=2026-09-22T05:40:23Z observed_by=factory UI <- mission:delivered" in text
    )
    assert (
        "  - acknowledged at=2026-09-22T05:40:24Z observed_by=factory UI <- mission:acknowledged"
        in text
    )
    assert (
        "  - started at=2026-09-22T05:40:25Z observed_by=worker_started progress event"
        " detail=modelId observed at start; backend route not independently observed"
        " <- mission:started" in text
    )
    assert "accepted_completion" in text and "accepted_completion=unknown" in text
    assert "notes:" in text
    assert (
        "  - Use the owner-provided bounded inputs <- mission:constraint-note (steering.md:12)"
        in text
    )
    assert "OTHER FEATURE NOTE" not in text
    assert fx.HISTORY_TEXT not in text
    assert "flags: none" in text


def test_completeness_undeclared_feature_is_flagged(tmp_path: Path) -> None:
    mission = fx.write_source(tmp_path, fx.mission_source())
    run = fx.run_cli(
        tmp_path,
        "undeclared",
        fx.PACKET,
        [*fx.source_args(mission), "--feature", "no-such-feature", "--format", "json"],
        sources=[mission],
    )
    assert run.exit_code == 1
    packet = run.json
    assert packet["selected_feature"] is None
    assert packet["next_action"] is None
    assert set(packet["flags"]) == {"selected_feature_undeclared", "next_action_missing"}
    # Wildcard statements still apply; feature-scoped ones do not.
    assert _refs(packet["grants"]) == {"mission:route-grant"}
    assert packet["acceptance"] == []


def test_completeness_unusable_input_exits_two(tmp_path: Path) -> None:
    missing = fx.run_cli(
        tmp_path,
        "missing",
        fx.PACKET,
        ["--source", str(tmp_path / "absent.json"), "--feature", fx.FEATURE],
    )
    assert missing.exit_code == 2 and missing.stdout == b""
    assert b"cannot read source" in missing.stderr

    bad_route = fx.mission_source()
    bad_route["statements"].append(
        {"id": "bad-route", "type": "route", "stage": "actual", "value": "x", "applies_to": "*"}
    )
    path = fx.write_source(tmp_path, bad_route, name="bad-route")
    run = fx.run_cli(
        tmp_path,
        "bad-route",
        fx.PACKET,
        ["--source", str(path), "--feature", fx.FEATURE],
        sources=[path],
    )
    assert run.exit_code == 2 and run.sources_unchanged
    assert b"route stage must be one of" in run.stderr

    bad_event = fx.mission_source()
    bad_event["statements"].append(
        {"id": "bad-event", "type": "lifecycle", "event": "running", "applies_to": "*"}
    )
    path = fx.write_source(tmp_path, bad_event, name="bad-event")
    run = fx.run_cli(
        tmp_path,
        "bad-event",
        fx.PACKET,
        ["--source", str(path), "--feature", fx.FEATURE],
        sources=[path],
    )
    assert run.exit_code == 2
    assert b"lifecycle event must be one of" in run.stderr


# --- VAL-INST-003: projection -------------------------------------------------


def test_projection_omits_history_and_unrelated_while_sources_stay_byte_identical(
    tmp_path: Path,
) -> None:
    mission = fx.write_source(tmp_path, fx.mission_source())
    operator = fx.write_source(tmp_path, fx.operator_source())
    before = {mission: mission.read_bytes(), operator: operator.read_bytes()}
    output = tmp_path / "packets" / "packet.json"

    run = _build(
        tmp_path,
        "projection",
        mission,
        operator,
        extra=["--format", "json", "--output", str(output)],
    )

    assert run.exit_code == 1 and run.sources_unchanged
    for path, original in before.items():
        assert path.read_bytes() == original
    packet = run.json
    rendered = json.dumps(packet)
    assert fx.HISTORY_TEXT not in rendered
    assert "Add preflight wrapper" not in rendered  # other feature's next action
    assert "collection-attempts-9697" not in rendered  # other feature's budget
    assert fx.OTHER_FEATURE not in rendered
    assert packet["excluded"] == {
        "unrelated": 3,
        "history": 3,
        "by_source": {"mission": {"unrelated": 3, "history": 3}},
        "note": "excluded statements remain in their sources unchanged; only counts are shown",
    }
    # Provenance stays reachable: source path and hash identify the untouched originals.
    assert [s["path"] for s in packet["sources"]] == [str(mission), str(operator)]
    assert packet["sources"][0]["sha256"] == fx.sha256_of(mission)
    assert packet["sources"][0]["statement_count"] == len(fx.mission_source()["statements"])
    assert json.loads(output.read_text(encoding="utf-8"))["excluded"] == packet["excluded"]
    # History is still in the original file, so the source was not rewritten.
    assert fx.HISTORY_TEXT in mission.read_text(encoding="utf-8")


def test_projection_lifecycle_stages_are_independent_observations(tmp_path: Path) -> None:
    mission = fx.write_source(tmp_path, fx.mission_source())
    run = _build(tmp_path, "lifecycle-ack-only", mission, extra=["--format", "json"])
    assert run.exit_code == 0
    lifecycle = run.json["lifecycle"]
    assert lifecycle["delivered"]["observed"] is True
    assert lifecycle["delivered"]["observations"][0]["observed_by"] == "factory UI"
    assert lifecycle["acknowledged"]["observed"] is True
    # Acknowledgment is not promoted to a running or completed worker.
    assert lifecycle["started"] == {"observed": False, "status": "unknown"}
    assert lifecycle["accepted_completion"] == {"observed": False, "status": "unknown"}
    assert "does not imply a running worker" in lifecycle["note"]

    with_start = fx.mission_source()
    with_start["statements"].append(
        {
            "id": "started",
            "type": "lifecycle",
            "event": "started",
            "at": "2026-09-22T05:40:25Z",
            "observed_by": "worker_started progress event",
            "detail": "modelId observed at start; backend route not independently observed",
            "applies_to": [fx.FEATURE],
        }
    )
    started_path = fx.write_source(tmp_path, with_start, name="mission-started")
    run = fx.run_cli(
        tmp_path,
        "lifecycle-started",
        fx.PACKET,
        [*fx.source_args(started_path), "--feature", fx.FEATURE, "--format", "json"],
        sources=[started_path],
    )
    assert run.exit_code == 0
    lifecycle = run.json["lifecycle"]
    assert lifecycle["started"]["observed"] is True
    [observation] = lifecycle["started"]["observations"]
    assert observation["source"]["statement_id"] == "started"
    assert "backend route not independently observed" in observation["detail"]
    # A start does not become an accepted completion either.
    assert lifecycle["accepted_completion"] == {"observed": False, "status": "unknown"}
    assert run.json["routes"]["observed"]["status"] == "unknown"


def test_projection_next_action_is_flagged_when_ambiguous_and_only_chosen_explicitly(
    tmp_path: Path,
) -> None:
    mission = fx.write_source(tmp_path, fx.mission_source())
    operator = fx.write_source(tmp_path, fx.operator_source())
    ambiguous = _build(tmp_path, "next-ambiguous", mission, operator, extra=["--format", "json"])
    assert ambiguous.exit_code == 1
    assert ambiguous.json["next_action"] is None
    assert "next_action_ambiguous" in ambiguous.json["flags"]
    assert (
        "next_action: NONE SELECTED (see flags)"
        in _build(tmp_path, "next-ambiguous-text", mission, operator).text
    )

    explicit = _build(
        tmp_path,
        "next-explicit",
        mission,
        operator,
        extra=["--format", "json", "--next-action", "mission:next"],
    )
    assert explicit.exit_code == 1  # other conflicts still flagged
    action = explicit.json["next_action"]
    assert action["source"]["statement_id"] == "next" and action["source"]["source_id"] == "mission"
    assert action["selection"] == "explicit --next-action"
    assert "next_action_ambiguous" not in explicit.json["flags"]

    unknown = _build(
        tmp_path,
        "next-unknown-selection",
        mission,
        operator,
        extra=["--format", "json", "--next-action", "mission:nope"],
    )
    assert unknown.exit_code == 1 and unknown.json["next_action"] is None
    assert "next_action_selection_unknown" in unknown.json["flags"]


def test_projection_output_is_additive_and_never_overwrites(tmp_path: Path) -> None:
    mission = fx.write_source(tmp_path, fx.mission_source())
    output = tmp_path / "packets" / "first.json"
    first = _build(tmp_path, "output-first", mission, extra=["--output", str(output)])
    assert first.exit_code == 0
    original = output.read_bytes()
    assert json.loads(original)["feature_id"] == fx.FEATURE

    second = _build(tmp_path, "output-second", mission, extra=["--output", str(output)])
    assert second.exit_code == 2
    assert b"refusing to overwrite existing" in second.stderr
    assert output.read_bytes() == original


def test_projection_help_exits_zero(tmp_path: Path) -> None:
    run = fx.run_cli(tmp_path, "help", fx.PACKET, ["--help"])
    assert run.exit_code == 0
    assert b"--format" in run.stdout and b"--next-action" in run.stdout
    assert b"The packet is not authority" in run.stdout
