# Proposal: opt-in reviewer-output retention for the trusted evidence collector

**Status: NOT APPROVED, NOT IMPLEMENTED.** This is a separate Tier-4 proposal
prepared under the Factory Execution Reliability mission. It describes a
possible authority-adjacent change to trusted collector code and therefore
requires explicit operator approval before any implementation starts. Nothing
in this document grants permission, and no code on the mission branch
implements it. Drafting this proposal was authorized; implementing it was not.

## Why a proposal exists

The bounded Rescue worker `d4a7e396-445b-4c1e-9a71-e412cf30321c` handed off at
`2026-09-22T02:34:32Z` with a useful assessment of the #9697 CLI and tests but
**0/12 collection rounds** and no review. Its central finding, confirmed by
synthetic characterization on this branch
(`tests/scripts/test_factory_execution_characterization.py`, `-k retention`),
is that unchanged trusted helpers delete reviewer output as part of normal
operation:

| Trusted path | Deletion | Observed at the injected syscall boundary |
|---|---|---|
| `aragora/swarm/quorum_evidence.py` `_run_codex_openai_cli` | `os.unlink(output_path)` in `finally` | Codex `--output-last-message` file (`aragora-codex-openai-review-*.md`) |
| `aragora/swarm/quorum_evidence.py` `_claude_empty_mcp_config_file` | `path.unlink(missing_ok=True)` in `finally` | Claude MCP config (`aragora-claude-mcp-*.json`) |
| `aragora/swarm/merge_quorum_io.py` `lint_comment` | `os.unlink(body_file)` in `finally` | One evidence-lint body per composed item |

Two further durability gaps were characterized with the same real entrypoint:

- On a per-reviewer timeout, `_run_claude_cli` returns only the string
  `claude CLI timed out after <n>s`; the child's partial stdout/stderr bytes are
  dropped and nothing durable is written (`-k timeout`).
- The collector outcome has no field for the requested, configured or observed
  child route, so a child that resolved to a different backend is attributed to
  the requested family (`-k routes`).

Because deletion happens inside trusted `finally` blocks, an outer wrapper that
captures the collector's stdout/stderr **does not guarantee** literal all-scratch
retention. TMPDIR relocation, output polling, PATH interception, permission
tricks or production monkeypatching are not authorized substitutes and are not
proposed here.

## Proposed capability (for approval, not implementation)

Add one opt-in, off-by-default knob to the trusted collector:

- `ARAGORA_COLLECT_EVIDENCE_RETAIN_DIR=<owned directory>`: when set to an
  existing writable directory, the three cleanup sites above **copy** the file
  into a unique per-run subdirectory before the existing unlink runs, and the
  per-reviewer timeout handler writes the partial `output`/`stderr` bytes it
  already receives on `subprocess.TimeoutExpired` into the same subdirectory.
  When unset, behavior is byte-for-byte identical to today, including deletion.

Deliberate non-goals:

- No change to composition, evidence-lint, counting, quorum, independence,
  family identities, dissent, grounding, tier decisions, posting or settlement.
  Retained files are diagnostics, never evidence; they carry a `NON-EVIDENCE`
  marker file and are not read back by any authority-bearing path.
- No refund of consumed reviewer attempts, no fallback spending, no family
  substitution, no inferred account isolation, no new kill/signal behavior.
- No interception of the `--overall-timeout` worker termination path.

## Compatibility

- Existing argv, JSON outcome fields, exit codes (`0`, `1`, `2`) and prepared
  artifact interface are unchanged. The knob adds no CLI flag; it is env-only so
  `review-queue collect-evidence` and the script share it without new surface.
- Copy failures are logged and swallowed so retention can never turn a
  successful collection into a failure or change which family produced output.
- Retained paths are unique per run (`<retain-dir>/<utc-timestamp>-<pid>/`),
  never overwriting prior records.

## Tests that would accompany implementation

- Extend `tests/swarm/test_quorum_evidence.py` with the retain-dir set and
  unset, asserting identical outcomes and that the copy exists only when set.
- Extend `tests/scripts/test_factory_execution_characterization.py` so the
  existing synthetic unsafe-syscall record shows both the copy and the still
  attempted unlink, keeping the deletion characterization honest.
- A timeout case asserting the partial bytes written under the retain dir equal
  the `TimeoutExpired.output`/`stderr` payloads byte for byte.
- Negative cases: unset knob, unwritable directory, and a file that disappears
  before copy all leave today's behavior untouched.

## Approval and ownership

- Tier: 4 (trusted collector / reviewer transport code).
- Requires: explicit operator approval on the exact head that would carry the
  change, a separate PR with independent review, and the normal Tier-4 exact-head
  settlement. This document is not that approval.
- Until approved, the mission's outer preflight must keep refusing the known
  destructive route when literal retention is required, and characterization
  must keep injecting the deletion at a test-only boundary rather than patching
  trusted behavior.
