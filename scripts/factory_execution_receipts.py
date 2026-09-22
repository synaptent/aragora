#!/usr/bin/env python3
"""Additive, NON-EVIDENCE execution receipts and byte-preserving capture.

A receipt describes one attempt to run a command behind the Factory execution
preflight: which gates were checked and how they resolved, whether a child was
launched, the requested / configured / observed child route, the exact head
the dispatch was prepared for, the allowance source and named budget context,
the deadline, the result class, and references to the original stdout/stderr
bytes. Every receipt lives in its own new directory under the caller's receipt
root; nothing here ever overwrites or reads back a prior receipt.

Receipts are diagnostics only. They are not review evidence, cannot satisfy a
quorum, do not settle anything, refund no consumed attempt, substitute no
reviewer family and infer no provider/account isolation. The capture opens the
output files before the child starts and lets the kernel write the child's
bytes directly into them, so whatever the child emitted survives verbatim even
when it exits early; the wrapper never decodes, kills or signals the child.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

RECEIPT_SCHEMA = "aragora-factory-execution-receipt/1"
ROUTE_OBSERVATION_ENV = "ARAGORA_FACTORY_EXECUTION_ROUTE_OBSERVATION"
RECEIPT_DIR_ENV = "ARAGORA_FACTORY_EXECUTION_RECEIPT_DIR"

NON_EVIDENCE_BANNER = (
    "EXECUTION RECEIPT. NON-EVIDENCE: this record describes transport and capture only. "
    "It is not a review, not quorum evidence, not a settlement input and not an allowance. "
    "It refunds no consumed attempt, substitutes no reviewer family, infers no "
    "provider/account isolation and authorizes nothing."
)

RESULT_PREFLIGHT_BLOCKED = "preflight_blocked"
RESULT_SUCCESS = "success"
RESULT_PARTIAL_OUTPUT = "partial_output"
RESULT_TIMEOUT = "timeout"
RESULT_TRANSPORT_FAILURE = "transport_failure"
RESULT_CLASSES = (
    RESULT_PREFLIGHT_BLOCKED,
    RESULT_SUCCESS,
    RESULT_PARTIAL_OUTPUT,
    RESULT_TIMEOUT,
    RESULT_TRANSPORT_FAILURE,
)

ROUTE_MATCH = "match"
ROUTE_MISMATCH = "mismatch"
ROUTE_UNKNOWN = "unknown"

ACCOUNTING_NOTE = (
    "The wrapper neither consumes nor refunds named budget units; the budget owner "
    "accounts for this attempt. No fallback spending, family substitution, cleanup, "
    "signal, kill or restart was performed."
)


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def new_receipt_dir(root: Path) -> Path:
    """Create a unique directory under ``root``; existing directories are never reused."""
    root.mkdir(parents=True, exist_ok=True)
    for _ in range(16):
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
        candidate = root / f"{stamp}-{uuid.uuid4().hex[:8]}"
        try:
            candidate.mkdir(parents=False, exist_ok=False)
        except FileExistsError:
            continue
        return candidate
    raise OSError(f"could not allocate a fresh receipt directory under {root}")


@dataclass
class Capture:
    """Where the child's original bytes went, and what the wrapper observed about it."""

    stdout_path: Path
    stderr_path: Path
    route_observation_path: Path
    launched: bool = False
    pid: int | None = None
    returncode: int | None = None
    launch_error: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    elapsed_seconds: float | None = None

    def output_refs(self) -> dict[str, Any]:
        refs: dict[str, Any] = {}
        for name, path in (("stdout", self.stdout_path), ("stderr", self.stderr_path)):
            if path.exists():
                refs[name] = {
                    "path": str(path),
                    "bytes": path.stat().st_size,
                    "sha256": sha256_file(path),
                    "captured": "from child start; raw bytes, never decoded or rewritten",
                }
            else:
                refs[name] = {"path": str(path), "bytes": None, "sha256": None, "captured": "no"}
        return refs


def run_captured(
    argv: list[str],
    *,
    receipt_dir: Path,
    cwd: Path | None,
    env: dict[str, str],
) -> Capture:
    """Start ``argv`` with stdout/stderr bound to fresh files and wait for natural exit.

    The wrapper imposes no timeout and sends no signal: a child that never exits
    keeps the wrapper waiting, which is the honest capability limit under a
    no-termination charter. Callers that need a bounded wait must supply a
    naturally terminating child.
    """
    capture = Capture(
        stdout_path=receipt_dir / "stdout.bin",
        stderr_path=receipt_dir / "stderr.bin",
        route_observation_path=receipt_dir / "child-route-observation.json",
    )
    child_env = dict(env)
    child_env[ROUTE_OBSERVATION_ENV] = str(capture.route_observation_path)
    child_env[RECEIPT_DIR_ENV] = str(receipt_dir)
    with (
        capture.stdout_path.open("xb") as out_handle,
        capture.stderr_path.open("xb") as err_handle,
    ):
        capture.started_at = utc_now()
        clock_start = time.monotonic()
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=out_handle,
                stderr=err_handle,
                cwd=str(cwd) if cwd is not None else None,
                env=child_env,
            )
        except OSError as exc:
            capture.launch_error = f"{type(exc).__name__}: {exc}"
            capture.ended_at = utc_now()
            capture.elapsed_seconds = time.monotonic() - clock_start
            return capture
        capture.launched = True
        capture.pid = proc.pid
        capture.returncode = proc.wait()
        capture.elapsed_seconds = time.monotonic() - clock_start
        capture.ended_at = utc_now()
    return capture


def classify_result(capture: Capture, deadline_seconds: float | None) -> tuple[str, str]:
    """Map a finished capture onto one result class with a one-line reason."""
    if not capture.launched:
        return RESULT_TRANSPORT_FAILURE, f"child could not be started: {capture.launch_error}"
    elapsed = capture.elapsed_seconds or 0.0
    if deadline_seconds is not None and elapsed > deadline_seconds:
        return (
            RESULT_TIMEOUT,
            f"child exited naturally after {elapsed:.3f}s, past the {deadline_seconds}s "
            "command deadline; the wrapper observed the overrun and sent no signal",
        )
    if capture.returncode == 0:
        return RESULT_SUCCESS, "child exited 0 within the observed deadline"
    if capture.returncode is not None and capture.returncode < 0:
        return (
            RESULT_PARTIAL_OUTPUT,
            f"child ended by signal {-capture.returncode} (not sent by the wrapper); "
            "emitted bytes retained",
        )
    return (
        RESULT_PARTIAL_OUTPUT,
        f"child exited {capture.returncode}; whatever it emitted before exiting is retained",
    )


def read_route_observation(path: Path) -> dict[str, Any]:
    """Return the child's self-reported route, or ``unknown`` when it reported nothing.

    The observation is whatever the child wrote at ``ROUTE_OBSERVATION_ENV``. It is
    a self-report, not independent backend proof; a missing or unreadable file
    stays unknown rather than being inferred from the requested route.
    """
    if not path.exists():
        return {"status": ROUTE_UNKNOWN, "value": None, "source": None, "detail": "not observed"}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {
            "status": ROUTE_UNKNOWN,
            "value": None,
            "source": str(path),
            "detail": f"observation unreadable: {type(exc).__name__}",
        }
    if not isinstance(payload, dict) or not isinstance(payload.get("observed_route"), str):
        return {
            "status": ROUTE_UNKNOWN,
            "value": None,
            "source": str(path),
            "detail": "observation lacks a string observed_route",
        }
    return {
        "status": "observed",
        "value": payload["observed_route"],
        "source": str(path),
        "observed_by": payload.get("observed_by"),
        "detail": "self-reported by the child; not independent backend proof",
    }


def route_verdict(requested: str | None, observed: dict[str, Any]) -> str:
    if observed["status"] != "observed" or requested is None:
        return ROUTE_UNKNOWN
    return ROUTE_MATCH if observed["value"] == requested else ROUTE_MISMATCH


@dataclass
class Receipt:
    session: str
    feature_id: str
    expected_head: str
    command: list[str]
    cwd: str | None
    gates: list[dict[str, Any]]
    eligible: bool
    blocked_reasons: list[str]
    routes: dict[str, Any]
    allowance: dict[str, Any]
    budgets: list[dict[str, Any]]
    dispatch_deadline: dict[str, Any]
    command_deadline: dict[str, Any]
    sources: list[dict[str, Any]]
    observations_provenance: dict[str, Any] | None
    receipt_dir: Path
    result: str = RESULT_PREFLIGHT_BLOCKED
    result_reason: str = "preflight did not pass; no child was launched"
    child: dict[str, Any] = field(default_factory=dict)
    outputs: dict[str, Any] = field(default_factory=dict)
    accepted_as_authorized_execution: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": RECEIPT_SCHEMA,
            "banner": NON_EVIDENCE_BANNER,
            "evidence": False,
            "review_evidence": False,
            "recorded_at": utc_now(),
            "receipt_dir": str(self.receipt_dir),
            "session": self.session,
            "feature_id": self.feature_id,
            "expected_head": self.expected_head,
            "command": self.command,
            "cwd": self.cwd,
            "gates": self.gates,
            "eligible": self.eligible,
            "blocked_reasons": self.blocked_reasons,
            "result": self.result,
            "result_reason": self.result_reason,
            "accepted_as_authorized_execution": self.accepted_as_authorized_execution,
            "child": self.child,
            "routes": self.routes,
            "allowance": self.allowance,
            "budgets": self.budgets,
            "dispatch_deadline": self.dispatch_deadline,
            "command_deadline": self.command_deadline,
            "outputs": self.outputs,
            "attempt_accounting": {
                "consumed_by_wrapper": False,
                "refunded": False,
                "fallback_spending": False,
                "family_substitution": False,
                "note": ACCOUNTING_NOTE,
            },
            "wrapper_side_effects": {
                "signals_sent": [],
                "kills": 0,
                "restarts": 0,
                "cleanup": "none; every artifact in receipt_dir is retained",
            },
            "sources": self.sources,
            "observations": self.observations_provenance,
            "authority_resolved": False,
        }


def write_receipt(receipt: Receipt) -> Path:
    path = receipt.receipt_dir / "receipt.json"
    payload = json.dumps(receipt.to_dict(), indent=2) + "\n"
    with path.open("x", encoding="utf-8") as handle:
        handle.write(payload)
    return path


def child_summary(capture: Capture) -> dict[str, Any]:
    return {
        "launched": capture.launched,
        "pid": capture.pid,
        "returncode": capture.returncode,
        "launch_error": capture.launch_error,
        "started_at": capture.started_at,
        "ended_at": capture.ended_at,
        "elapsed_seconds": capture.elapsed_seconds,
        "route_observation_env": ROUTE_OBSERVATION_ENV,
    }


def unlaunched_child() -> dict[str, Any]:
    return {
        "launched": False,
        "pid": None,
        "returncode": None,
        "launch_error": None,
        "started_at": None,
        "ended_at": None,
        "elapsed_seconds": None,
        "route_observation_env": ROUTE_OBSERVATION_ENV,
    }


def default_child_env() -> dict[str, str]:
    return dict(os.environ)
