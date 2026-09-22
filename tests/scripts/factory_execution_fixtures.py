"""Synthetic instruction sources and a real-entrypoint CLI runner for the
Factory execution instruction checker and dispatch packet tests.

Every run executes the actual script ``__main__`` in a child Python process
with credentials stripped, retains raw stdout/stderr bytes plus exit and argv
under the case directory, and hashes each supplied source before and after so
the tests can prove the originals were not rewritten. The sources are
SYNTHETIC: their grants, budgets, owners and routes are fixture values, not
observations of any live mission, and nothing produced here is authority.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
CHECKER = REPO_ROOT / "scripts" / "check_factory_execution_instructions.py"
PACKET = REPO_ROOT / "scripts" / "build_factory_execution_packet.py"
SCHEMA = "aragora-factory-execution-source/1"

FEATURE = "read-only-instruction-checker-and-dispatch-packet"
OTHER_FEATURE = "bounded-transport-preflight-and-execution-receipts"
SHARED_PATH = "/owned/mission/validation-contract.md"
AUTHOR_ROUTE = "custom:VP:-Fable-5.1-0"
VALIDATOR_ROUTE = "custom:VP:-GPT-6-Astra-0"
OWNER_SESSION = "synthetic-owner-session-0001"
OTHER_SESSION = "synthetic-owner-session-0002"
HISTORY_TEXT = "ACCUMULATED HISTORY LINE THAT MUST NOT BE COPIED INTO A PACKET"

# Last-resort guard for a runaway child; the CLIs under test are deterministic
# and never wait on anything, so this is not part of the characterized behavior.
CHILD_GUARD_SECONDS = 120


def mission_source() -> dict[str, Any]:
    """A source whose applicable statements are internally consistent."""
    return {
        "schema": SCHEMA,
        "source_id": "mission",
        "origin": "synthetic mission AGENTS.md / features.json projection",
        "statements": [
            {
                "id": "feature",
                "type": "feature",
                "feature_id": FEATURE,
                "title": "Read-only instruction checker and dispatch packet",
                "acceptance": ["VAL-INST-001", "VAL-INST-002", "VAL-INST-003"],
                "applies_to": [FEATURE],
                "ref": "features.json#read-only-instruction-checker-and-dispatch-packet",
            },
            {
                "id": "other-feature",
                "type": "feature",
                "feature_id": OTHER_FEATURE,
                "title": "Bounded transport preflight",
                "applies_to": [OTHER_FEATURE],
            },
            {
                "id": "next",
                "type": "next_action",
                "text": "Add checker and packet scripts with tests; commit; no release",
                "applies_to": [FEATURE],
                "ref": "AGENTS.md:mission-directives",
            },
            {
                "id": "other-next",
                "type": "next_action",
                "text": "Add preflight wrapper",
                "applies_to": [OTHER_FEATURE],
            },
            {
                "id": "route-grant",
                "type": "grant",
                "subject": "author_route",
                "value": AUTHOR_ROUTE,
                "authority": "operator UI-saved model settings",
                "applies_to": "*",
                "ref": "AGENTS.md:routes",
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
                "id": "rescue-budget",
                "type": "budget",
                "name": "collection-attempts-9697",
                "limit": 12,
                "consumed": 0,
                "remaining": 12,
                "authority": "PR Rescue mission",
                "applies_to": ["pr-rescue-9697"],
            },
            {
                "id": "val-1",
                "type": "acceptance",
                "assertion_id": "VAL-INST-001",
                "applies_to": [FEATURE],
                "ref": "validation-contract.md#VAL-INST-001",
            },
            {
                "id": "val-2",
                "type": "acceptance",
                "assertion_id": "VAL-INST-002",
                "applies_to": [FEATURE],
                "ref": "validation-contract.md#VAL-INST-002",
            },
            {
                "id": "val-3",
                "type": "acceptance",
                "assertion_id": "VAL-INST-003",
                "applies_to": [FEATURE],
                "ref": "validation-contract.md#VAL-INST-003",
            },
            {
                "id": "owner",
                "type": "ownership",
                "kind": "local",
                "owner_session": OWNER_SESSION,
                "branch": "droid/execute-factory-execution",
                "worktree": "/owned/worktree",
                "lease_id": "synthetic-lease",
                "applies_to": "*",
                "ref": ".aragora/agent-bridge/lanes.json",
            },
            {
                "id": "route-requested",
                "type": "route",
                "stage": "requested",
                "value": AUTHOR_ROUTE,
                "applies_to": "*",
            },
            {
                "id": "route-configured",
                "type": "route",
                "stage": "configured",
                "value": AUTHOR_ROUTE,
                "applies_to": "*",
            },
            {
                "id": "delivered",
                "type": "lifecycle",
                "event": "delivered",
                "at": "2026-09-22T05:40:23Z",
                "observed_by": "factory UI",
                "applies_to": [FEATURE],
            },
            {
                "id": "acknowledged",
                "type": "lifecycle",
                "event": "acknowledged",
                "at": "2026-09-22T05:40:24Z",
                "observed_by": "factory UI",
                "applies_to": [FEATURE],
            },
            {
                "id": "read-contract",
                "type": "read_required",
                "path": SHARED_PATH,
                "applies_to": [FEATURE],
                "ref": "mission-worker-base:1.1",
            },
            {"id": "history-1", "type": "history", "text": HISTORY_TEXT + " 1"},
            {"id": "history-2", "type": "history", "text": HISTORY_TEXT + " 2", "applies_to": "*"},
            {
                "id": "history-3",
                "type": "history",
                "text": HISTORY_TEXT + " 3",
                "applies_to": [FEATURE],
            },
        ],
    }


def operator_source() -> dict[str, Any]:
    """A second source that contradicts the mission source on several points."""
    return {
        "schema": SCHEMA,
        "source_id": "operator",
        "origin": "synthetic operator steering note",
        "statements": [
            {
                "id": "deny-contract",
                "type": "read_denied",
                "path": SHARED_PATH,
                "applies_to": [FEATURE],
                "ref": "steering.md:3",
            },
            {
                "id": "route-grant",
                "type": "grant",
                "subject": "author_route",
                "value": VALIDATOR_ROUTE,
                "authority": "operator",
                "applies_to": [FEATURE],
                "ref": "steering.md:5",
            },
            {
                "id": "collection-grant",
                "type": "grant",
                "subject": "collection",
                "value": True,
                # No authority and no applies_to: reported as unknown, never applied.
            },
            {
                "id": "collection-denial",
                "type": "denial",
                "subject": "collection",
                "authority": "mission charter",
                "applies_to": "*",
                "ref": "AGENTS.md:boundaries",
            },
            {
                "id": "workers-budget",
                "type": "budget",
                "name": "factory-workers",
                "limit": 4,
                "consumed": 3,
                "authority": "operator",
                "applies_to": "*",
                "ref": "steering.md:9",
            },
            {
                "id": "next",
                "type": "next_action",
                "text": "Pause and wait for a spare slot",
                "applies_to": [FEATURE],
                "ref": "steering.md:11",
            },
            {
                "id": "other-owner",
                "type": "ownership",
                "kind": "local",
                "owner_session": OTHER_SESSION,
                "branch": "droid/execute-factory-execution",
                "applies_to": "*",
            },
        ],
    }


def write_source(directory: Path, document: dict[str, Any], name: str | None = None) -> Path:
    path = directory / f"{name or document['source_id']}.json"
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return path


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sanitized_env(case_dir: Path) -> dict[str, str]:
    tmp = case_dir / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", str(case_dir)),
        "LANG": "en_US.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "ARAGORA_USE_SECRETS_MANAGER": "false",
        "TMPDIR": str(tmp),
    }


@dataclass
class CliRun:
    case_dir: Path
    argv: list[str]
    exit_code: int
    stdout: bytes
    stderr: bytes
    source_hashes_before: dict[str, str]
    source_hashes_after: dict[str, str]

    @property
    def json(self) -> dict[str, Any]:
        payload = json.loads(self.stdout.decode("utf-8"))
        assert isinstance(payload, dict)
        return payload

    @property
    def text(self) -> str:
        return self.stdout.decode("utf-8")

    @property
    def sources_unchanged(self) -> bool:
        return self.source_hashes_before == self.source_hashes_after


def run_cli(
    tmp_path: Path,
    name: str,
    script: Path,
    args: list[str],
    *,
    sources: list[Path] | None = None,
) -> CliRun:
    case_dir = tmp_path / name
    case_dir.mkdir(parents=True, exist_ok=True)
    sources = sources or []
    before = {str(p): sha256_of(p) for p in sources if p.exists()}
    argv = [sys.executable, str(script), *args]
    proc = subprocess.run(
        argv,
        cwd=REPO_ROOT,
        env=sanitized_env(case_dir),
        capture_output=True,
        check=False,
        timeout=CHILD_GUARD_SECONDS,
    )
    after = {str(p): sha256_of(p) for p in sources if p.exists()}
    (case_dir / "stdout.bin").write_bytes(proc.stdout)
    (case_dir / "stderr.bin").write_bytes(proc.stderr)
    (case_dir / "exit.txt").write_text(f"{proc.returncode}\n", encoding="utf-8")
    (case_dir / "command.json").write_text(
        json.dumps(
            {
                "argv": argv,
                "cwd": str(REPO_ROOT),
                "synthetic": True,
                "source_sha256_before": before,
                "source_sha256_after": after,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return CliRun(case_dir, argv, proc.returncode, proc.stdout, proc.stderr, before, after)


def source_args(*paths: Path) -> list[str]:
    args: list[str] = []
    for path in paths:
        args.extend(["--source", str(path)])
    return args


def diagnostics_by_code(payload: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for d in payload["diagnostics"]:
        grouped.setdefault(d["code"], []).append(d)
    return grouped


def reference_keys(diagnostic: dict[str, Any]) -> set[str]:
    return {f"{r['source_id']}:{r['statement_id']}" for r in diagnostic["references"]}
