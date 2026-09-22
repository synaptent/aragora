"""Test-only synthetic boundaries for real-entrypoint characterization.

Runs an actual script entrypoint (``runpy`` with the real ``__main__`` and real
argv) after replacing ONLY the declared collaborator boundaries in the trusted
collector's module namespaces:

* external process boundary -- ``subprocess.run`` as seen by
  ``aragora.swarm.quorum_evidence`` and ``aragora.swarm.merge_quorum_io``
  (``gh``, ``claude``, ``codex``, ``review-queue merge-packet`` and
  ``review-queue evidence-lint``) answers deterministically or raises the
  declared failure. No external process is ever started.
* unsafe syscall boundary -- ``os.unlink`` in both modules and ``Path.unlink``
  in ``quorum_evidence`` record the attempted deletion and delete nothing.

Everything the boundaries observe is written to ``--record-dir``. The record
and every byte the fixture produces are SYNTHETIC and NON-EVIDENCE: they
characterize current collector behavior and never stand in for a live
collection, a review verdict, or any settlement authority. Trusted collector
code is not modified; nothing here is importable from production paths.

Usage::

    python tests/scripts/factory_execution_boundaries.py \
        --scenario timeout_partial_output --record-dir <owned-dir> \
        --head <sha> --tier 2 --entrypoint scripts/collect_quorum_evidence.py \
        -- --repo synaptent/aragora --pr 424242 --reviewers claude --json
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import runpy
import subprocess
import sys
from datetime import UTC, datetime
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

NON_EVIDENCE_BANNER = (
    "SYNTHETIC FIXTURE RECORD (factory-execution characterization). NON-EVIDENCE: "
    "not a live collection, not a review verdict, not settlement authority."
)

SYNTHETIC_REVIEW_TEXT = (
    "SYNTHETIC FIXTURE OUTPUT (factory-execution characterization). NOT A REVIEW. NON-EVIDENCE.\n"
    "Observed runtime route: synthetic-child-route\n"
)
MISMATCH_REVIEW_TEXT = (
    "SYNTHETIC FIXTURE OUTPUT (factory-execution characterization). NOT A REVIEW. NON-EVIDENCE.\n"
    "Model family: openai\n"
    "Observed runtime route: synthetic-other-family-backend\n"
)
# Deliberately ends in a truncated multi-byte sequence so byte-exact retention
# is distinguishable from a decoded copy.
PARTIAL_STDOUT_BYTES = b"partial reviewer stdout line 1\npartial line 2 before deadline \xf0\x9f"
PARTIAL_STDERR_BYTES = b"partial reviewer stderr: still working\n"
SYNTHETIC_DIFF = (
    "diff --git a/synthetic/file.py b/synthetic/file.py\n"
    "--- a/synthetic/file.py\n+++ b/synthetic/file.py\n@@ -1 +1 @@\n-old\n+new\n"
)
SYNTHETIC_LINT = {
    "would_count": False,
    "counted_reviewer_ids": [],
    "problems": ["synthetic evidence-lint boundary: not a real lint verdict"],
}

# Scenario -> declared behavior of each synthetic child.
SCENARIOS: dict[str, dict[str, str]] = {
    "unavailable_routes": {"claude": "missing", "codex": "missing"},
    "route_mismatch": {"claude": "mismatch", "codex": "missing"},
    "timeout_partial_output": {"claude": "timeout", "codex": "missing"},
    "retention_unlink": {"claude": "ok", "codex": "ok"},
    "denied_read": {"claude": "missing", "codex": "missing"},
}

FORBIDDEN_ENV = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "XAI_API_KEY",
    "GROK_API_KEY",
    "MISTRAL_API_KEY",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
)

EXIT_ENV_REFUSED = 97
EXIT_ARGV_REFUSED = 98

INJECTION_LIMITATIONS = [
    "In-process boundaries only reach code running in this process. The collector's "
    "--overall-timeout path starts process-supervised reviewer workers and terminates "
    "stragglers with killpg; under spawn/forkserver start methods those workers re-import "
    "the trusted module unpatched and would reach real CLIs. That path is refused here, "
    "so orchestration-timeout termination is NOT characterized.",
    "Per-reviewer timeout is reproduced by raising subprocess.TimeoutExpired at the "
    "boundary with the partial bytes a real child would have emitted; no process is "
    "started, killed or signalled.",
    "GitHub context, diff, merge-packet tier and evidence-lint answers are synthetic. "
    "Lint always reports would_count=false so no composed item can look countable.",
    "Only module-namespace references to subprocess/os/Path are replaced; code that "
    "imports those names by another route (none observed on the exercised paths) "
    "would bypass the boundary and is reported as unexpected if it reaches subprocess.",
]


class BoundaryRecord:
    def __init__(self, record_dir: pathlib.Path, scenario: str) -> None:
        self.record_dir = record_dir
        self.scenario = scenario
        self.process_calls: list[dict[str, Any]] = []
        self.unlink_attempts: list[dict[str, Any]] = []
        self.unexpected_calls: list[dict[str, Any]] = []
        self.refused_calls: list[dict[str, Any]] = []
        self.observed_children: list[dict[str, Any]] = []
        self.retained_artifacts: list[str] = []
        self.real_processes_started = 0

    def next_seq(self) -> int:
        return len(self.process_calls) + 1

    def to_dict(self, **extra: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "banner": NON_EVIDENCE_BANNER,
            "scenario": self.scenario,
            "recorded_at": datetime.now(UTC).isoformat(),
            "process_calls": self.process_calls,
            "unlink_attempts": self.unlink_attempts,
            "unexpected_calls": self.unexpected_calls,
            "refused_calls": self.refused_calls,
            "observed_children": self.observed_children,
            "retained_artifacts": self.retained_artifacts,
            "real_processes_started": self.real_processes_started,
            "injection_limitations": INJECTION_LIMITATIONS,
        }
        payload.update(extra)
        return payload


class SyntheticProcessBoundary:
    """Answers ``subprocess.run`` for one module namespace; starts nothing."""

    def __init__(
        self,
        real_module: Any,
        *,
        module_name: str,
        record: BoundaryRecord,
        behaviors: dict[str, str],
        head: str,
        tier: str,
    ) -> None:
        self._real = real_module
        self._module_name = module_name
        self._record = record
        self._behaviors = behaviors
        self._head = head
        self._tier = tier

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def Popen(self, *args: Any, **kwargs: Any) -> Any:  # noqa: N802 - mirrors subprocess
        entry = {"module": self._module_name, "api": "Popen", "args": _stringify(args)}
        self._record.unexpected_calls.append(entry)
        raise RuntimeError(f"synthetic boundary refused undeclared Popen: {entry}")

    def run(self, args: Any, **kwargs: Any) -> Any:
        argv = [str(part) for part in args]
        seq = self._record.next_seq()
        call: dict[str, Any] = {
            "seq": seq,
            "module": self._module_name,
            "argv": argv,
            "timeout": kwargs.get("timeout"),
            "input_len": len(kwargs.get("input") or ""),
        }
        self._record.process_calls.append(call)
        try:
            result = self._dispatch(argv, kwargs, seq, call)
        except BaseException as exc:
            call["raised"] = type(exc).__name__
            call["detail"] = str(exc)[:200]
            raise
        call["returncode"] = result.returncode
        call["stdout_len"] = len(result.stdout or "")
        call["stderr_len"] = len(result.stderr or "")
        return result

    def _dispatch(
        self, argv: list[str], kwargs: dict[str, Any], seq: int, call: dict[str, Any]
    ) -> subprocess.CompletedProcess[str]:
        head = argv[0] if argv else ""
        name = os.path.basename(head)
        if name == "gh":
            return self._gh(argv)
        if name == "claude":
            return self._claude(argv, kwargs, seq, call)
        if name == "codex":
            return self._codex(argv, call)
        if head == sys.executable and argv[1:3] == ["-m", "aragora.cli.main"]:
            return self._aragora_cli(argv)
        self._record.unexpected_calls.append({"module": self._module_name, "argv": argv})
        raise RuntimeError(f"synthetic boundary refused undeclared command: {argv}")

    def _gh(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        sub = argv[1:]
        if sub[:2] == ["pr", "view"] and "--jq" in sub:
            return _completed(argv, 0, self._head + "\n")
        if sub[:2] == ["pr", "view"]:
            pr = sub[2]
            payload = {
                "headRefOid": self._head,
                "commits": [{"oid": self._head, "committedDate": "2026-09-21T00:00:00Z"}],
                "statusCheckRollup": [],
                "isDraft": False,
                "state": "OPEN",
                "mergeable": "MERGEABLE",
                "mergeStateStatus": "CLEAN",
                "number": int(pr),
            }
            return _completed(argv, 0, json.dumps(payload))
        if sub[:2] == ["pr", "checks"]:
            return _completed(argv, 0, "[]")
        if sub[:2] == ["pr", "diff"] and "--name-status" in sub:
            return _completed(argv, 0, "M\tsynthetic/file.py\n")
        if sub[:2] == ["pr", "diff"]:
            return _completed(argv, 0, SYNTHETIC_DIFF)
        if sub[:2] == ["pr", "comment"]:
            self._record.refused_calls.append({"module": self._module_name, "argv": argv})
            raise RuntimeError("synthetic boundary refused a GitHub write (gh pr comment)")
        self._record.unexpected_calls.append({"module": self._module_name, "argv": argv})
        raise RuntimeError(f"synthetic boundary refused undeclared gh command: {argv}")

    def _aragora_cli(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        sub = argv[3:5]
        if sub == ["review-queue", "merge-packet"]:
            if self._tier == "unknown":
                return _completed(argv, 1, "", "synthetic merge-packet: tier unavailable\n")
            pr = int(argv[argv.index("--pr") + 1])
            entry = {"pr_number": pr, "tier": int(self._tier), "head_sha": self._head}
            return _completed(argv, 0, json.dumps({"entries": [entry]}))
        if sub == ["review-queue", "evidence-lint"]:
            return _completed(argv, 1, json.dumps(SYNTHETIC_LINT))
        self._record.unexpected_calls.append({"module": self._module_name, "argv": argv})
        raise RuntimeError(f"synthetic boundary refused undeclared aragora command: {argv}")

    def _claude(
        self, argv: list[str], kwargs: dict[str, Any], seq: int, call: dict[str, Any]
    ) -> subprocess.CompletedProcess[str]:
        behavior = self._behaviors.get("claude", "missing")
        if behavior == "missing":
            raise FileNotFoundError(2, "synthetic boundary: no such file", argv[0])
        is_probe = kwargs.get("input") == "Reply with exactly: OK"
        call["kind"] = "liveness_probe" if is_probe else "review"
        if is_probe:
            return _completed(argv, 0, "OK\n")
        self._record.observed_children.append(
            {
                "seq": seq,
                "argv": argv,
                "self_reported_route": (
                    "synthetic-other-family-backend"
                    if behavior == "mismatch"
                    else "synthetic-child-route"
                ),
                "self_reported_family": "openai" if behavior == "mismatch" else "claude",
            }
        )
        if behavior == "timeout":
            stdout_path = self._record.record_dir / f"boundary-partial-stdout-{seq}.bin"
            stderr_path = self._record.record_dir / f"boundary-partial-stderr-{seq}.bin"
            stdout_path.write_bytes(PARTIAL_STDOUT_BYTES)
            stderr_path.write_bytes(PARTIAL_STDERR_BYTES)
            self._record.retained_artifacts.extend([str(stdout_path), str(stderr_path)])
            raise subprocess.TimeoutExpired(
                argv,
                float(kwargs.get("timeout") or 0),
                output=PARTIAL_STDOUT_BYTES,
                stderr=PARTIAL_STDERR_BYTES,
            )
        text = MISMATCH_REVIEW_TEXT if behavior == "mismatch" else SYNTHETIC_REVIEW_TEXT
        return _completed(argv, 0, text)

    def _codex(self, argv: list[str], call: dict[str, Any]) -> subprocess.CompletedProcess[str]:
        behavior = self._behaviors.get("codex", "missing")
        if behavior == "missing":
            raise FileNotFoundError(2, "synthetic boundary: no such file", argv[0])
        call["kind"] = "review"
        output_path = argv[argv.index("--output-last-message") + 1]
        pathlib.Path(output_path).write_text(SYNTHETIC_REVIEW_TEXT, encoding="utf-8")
        self._record.retained_artifacts.append(output_path)
        self._record.observed_children.append(
            {
                "seq": call["seq"],
                "argv": argv,
                "self_reported_route": "synthetic-child-route",
                "self_reported_family": "openai",
            }
        )
        return _completed(argv, 0, "")


class RecordingOsBoundary:
    """Proxies ``os`` for one module; ``unlink``/``remove`` record and delete nothing."""

    def __init__(self, real_module: Any, *, module_name: str, record: BoundaryRecord) -> None:
        self._real = real_module
        self._module_name = module_name
        self._record = record

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def unlink(self, path: Any, *args: Any, **kwargs: Any) -> None:
        _record_unlink(self._record, self._module_name, "os.unlink", path)

    def remove(self, path: Any, *args: Any, **kwargs: Any) -> None:
        _record_unlink(self._record, self._module_name, "os.remove", path)


def _record_unlink(record: BoundaryRecord, module_name: str, api: str, path: Any) -> None:
    text = os.fspath(path)
    record.unlink_attempts.append(
        {
            "module": module_name,
            "api": api,
            "path": text,
            "existed_before": os.path.exists(text),
            "deleted": False,
        }
    )


def make_recording_path(record: BoundaryRecord, module_name: str) -> type[pathlib.Path]:
    class RecordingPath(type(pathlib.Path())):  # type: ignore[misc]
        def unlink(self, missing_ok: bool = False) -> None:
            _record_unlink(record, module_name, "Path.unlink", self)

    return RecordingPath


def _completed(
    argv: list[str], returncode: int, stdout: str, stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


def _stringify(values: Any) -> list[str]:
    try:
        return [str(value) for value in values]
    except TypeError:
        return [str(values)]


def _refuse_environment() -> str | None:
    present = [name for name in FORBIDDEN_ENV if os.environ.get(name)]
    if present:
        return f"refusing: credential-bearing variables present: {', '.join(present)}"
    if os.environ.get("ARAGORA_USE_SECRETS_MANAGER", "").lower() != "false":
        return "refusing: ARAGORA_USE_SECRETS_MANAGER must be 'false' for synthetic runs"
    return None


def install_boundaries(
    *, record: BoundaryRecord, behaviors: dict[str, str], head: str, tier: str
) -> None:
    from aragora.swarm import merge_quorum_io, quorum_evidence

    for module, module_name in (
        (quorum_evidence, "quorum_evidence"),
        (merge_quorum_io, "merge_quorum_io"),
    ):
        module.subprocess = SyntheticProcessBoundary(  # type: ignore[attr-defined]
            subprocess,
            module_name=module_name,
            record=record,
            behaviors=behaviors,
            head=head,
            tier=tier,
        )
        module.os = RecordingOsBoundary(os, module_name=module_name, record=record)  # type: ignore[attr-defined]
    quorum_evidence.Path = make_recording_path(record, "quorum_evidence")  # type: ignore[attr-defined,misc]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", required=True, choices=sorted(SCENARIOS))
    parser.add_argument("--record-dir", required=True, type=pathlib.Path)
    parser.add_argument("--entrypoint", required=True, type=pathlib.Path)
    parser.add_argument("--head", default="f" * 40)
    parser.add_argument("--tier", default="2", help="merge-packet tier or 'unknown'")
    parser.add_argument("entry_argv", nargs=argparse.REMAINDER)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    entry_argv = list(args.entry_argv)
    if entry_argv and entry_argv[0] == "--":
        entry_argv = entry_argv[1:]
    record_dir: pathlib.Path = args.record_dir
    record_dir.mkdir(parents=True, exist_ok=True)
    record = BoundaryRecord(record_dir, args.scenario)
    entrypoint = args.entrypoint if args.entrypoint.is_absolute() else REPO_ROOT / args.entrypoint

    refusal = _refuse_environment()
    if refusal is None and "--overall-timeout" in entry_argv:
        refusal = (
            "refusing --overall-timeout: process-supervised reviewer workers terminate "
            "stragglers and can escape in-process injection (see injection_limitations)"
        )
    if refusal is not None:
        (record_dir / "boundary-record.json").write_text(
            json.dumps(
                record.to_dict(
                    refusal=refusal,
                    entrypoint=str(entrypoint),
                    argv=entry_argv,
                    entrypoint_exit=None,
                    entrypoint_exception=None,
                ),
                indent=2,
            ),
            encoding="utf-8",
        )
        print(refusal, file=sys.stderr)
        return EXIT_ENV_REFUSED if refusal.startswith("refusing:") else EXIT_ARGV_REFUSED

    install_boundaries(
        record=record, behaviors=SCENARIOS[args.scenario], head=args.head, tier=args.tier
    )

    exit_code: int | None = None
    exception: str | None = None
    sys.argv = [str(entrypoint), *entry_argv]
    try:
        runpy.run_path(str(entrypoint), run_name="__main__")
        exit_code = 0
    except SystemExit as exc:
        code = exc.code
        exit_code = code if isinstance(code, int) else (0 if code is None else 1)
    except BaseException as exc:  # noqa: BLE001 - the raw failure is the artifact.
        exception = f"{type(exc).__name__}: {exc}"
        exit_code = 1
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        (record_dir / "boundary-record.json").write_text(
            json.dumps(
                record.to_dict(
                    entrypoint=str(entrypoint),
                    argv=entry_argv,
                    python=sys.executable,
                    head=args.head,
                    tier=args.tier,
                    route={
                        "requested": {"source": "argv", "value": _requested_reviewers(entry_argv)},
                        "configured": {
                            "source": "env ARAGORA_MODEL_TRANSPORT",
                            "value": os.environ.get("ARAGORA_MODEL_TRANSPORT")
                            or "unset (direct default)",
                        },
                        "observed_children": record.observed_children,
                    },
                    entrypoint_exit=exit_code,
                    entrypoint_exception=exception,
                ),
                indent=2,
            ),
            encoding="utf-8",
        )
    if exception is not None:
        print(exception, file=sys.stderr)
    return exit_code if exit_code is not None else 1


def _requested_reviewers(entry_argv: list[str]) -> list[str] | None:
    if "--reviewers" not in entry_argv:
        return None
    values: list[str] = []
    for token in entry_argv[entry_argv.index("--reviewers") + 1 :]:
        if token.startswith("-"):
            break
        values.append(token)
    return values


if __name__ == "__main__":
    raise SystemExit(main())
