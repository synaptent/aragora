# H1-02 Daily No-Rescue Scorecard — Contract Satisfaction

> **Roadmap:** [docs/plans/2026-04-18-3-horizon-roadmap.md](../plans/2026-04-18-3-horizon-roadmap.md) H1-02
> **Issue:** [#6228](https://github.com/synaptent/aragora/issues/6228)
> **Parent epic:** [#6226](https://github.com/synaptent/aragora/issues/6226)
> **Status:** IN PLACE — infrastructure satisfies acceptance criteria
> **Last verified:** 2026-04-18

This document pins the contract between the H1-02 deliverable and the existing scorecard infrastructure, so future reviewers can confirm the deliverable is satisfied without re-deriving the mapping from scratch.

## Acceptance criteria vs satisfaction

| Acceptance criterion (from #6228) | Satisfying surface | Evidence |
|---|---|---|
| scorecard file updates daily without manual trigger | [`.github/workflows/benchmark-truth-publication.yml`](../../.github/workflows/benchmark-truth-publication.yml) cron `20 13 * * *` | Successful daily runs observable via `gh run list --workflow "Benchmark Truth Publication"` |
| shows at least 7 days of trend history | [`docs/status/generated/benchmark_scorecards/`](generated/benchmark_scorecards/) tree (revision-scoped) | Historical scorecards accumulate per revision; trend deepens as the corpus runs |
| failure bucket classifications sum to 100% (no silent drops) | [`scripts/render_benchmark_truth_status.py`](../../scripts/render_benchmark_truth_status.py) `Failure Class Distribution` + `Total ticks` | The renderer emits counts per class plus `Total ticks`; summing the distribution equals `Total ticks` in the current and all historical snapshots |

## Publication surface

The daily-updated status page is [`docs/status/B0_BENCHMARK_TRUTH_STATUS.md`](B0_BENCHMARK_TRUTH_STATUS.md). It is regenerated each day by `scripts/render_benchmark_truth_status.py` and committed to the `benchmark-truth-publication/refresh` branch, which feeds one draft PR that every run brings up to date. Once that PR is marked ready for review, runs leave it alone until it is merged or closed.

Key fields emitted:
- **Verified truth success rate** — primary metric per `TW-02`
- **No-rescue truth success rate** — direct H1 progress signal
- **Merged-only rate** — strictest settlement proof
- **In-Flight Graduation Metrics** — visibility into expected issues
- **Failure Class Distribution** — canonical buckets (`blocked_auth_failure`, `blocked_not_dispatch_bounded`, `rescue_*`, etc.)
- **Deltas** — week-over-week delta per metric

## How H1-02 composes with H1-01

Once H1-01 rev-4 (PR #6257) graduates from STAGING to canonical per the promotion criteria in `docs/benchmarks/corpus_rev4_staging.md` (landing via PR #6257), the workflow cutover will consist of pointing `scripts/measure_b0_scorecard.py` and `scripts/render_benchmark_truth_status.py` at the new canonical manifest. Until then, rev-3 remains the canonical surface and the scorecard reflects its evidence. This preserves the rev-3 honesty audit invariants and avoids conflating staged candidate metrics with canonical reality.

## What H1-02 does not cover

- Multi-host soak publication (that is the H2-02 surface)
- Proof-carrying code unit truth map (that is DIC-13..20)
- Rescue-productization artifact (that lives in [`docs/status/TW03_RESCUE_PRODUCTIZATION_STATUS.md`](TW03_RESCUE_PRODUCTIZATION_STATUS.md), published by the same workflow)

## Regression test surface

- [`tests/scripts/test_render_benchmark_truth_status.py`](../../tests/scripts/test_render_benchmark_truth_status.py)
- [`tests/scripts/test_benchmark_truth_publication_workflow.py`](../../tests/scripts/test_benchmark_truth_publication_workflow.py)
- [`tests/scripts/test_build_benchmark_truth_artifact.py`](../../tests/scripts/test_build_benchmark_truth_artifact.py)
- [`tests/benchmarks/test_truth_surface_consistency.py`](../../tests/benchmarks/test_truth_surface_consistency.py)

## Closing contract

`H1-02` is satisfied by the in-place infrastructure above. Issue [#6228](https://github.com/synaptent/aragora/issues/6228) can be closed with this document as the receipt. The epic [#6226](https://github.com/synaptent/aragora/issues/6226) H1-02 checkbox may be marked complete.
