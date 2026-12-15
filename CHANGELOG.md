# Changelog

## Unreleased

- Added optional pre-trade risk limits to replay (`RiskLimits`,
  `ReplayConfig.risk`): maximum order quantity and notional, worst-case
  position including working orders, order rate per trailing window, and a
  loss kill switch that cancels working orders and then admits only
  position-reducing orders. Limits are checked when the agent sends an order,
  using only agent-visible state; cancellations are never blocked. Rejected
  orders get status `rejected_risk` and are listed with their reason in
  `ReplayResult.risk_rejections`; `ReplayResult.risk_halted_at` and
  `ReplayContext.risk_halted` expose the kill switch. All limits are off by
  default and no published number moved.
- Report `assumptions.replay` objects now carry `risk`, an additive field
  within `schema_version` 4, and Markdown reports gain a "Pre-trade risk
  limits" line.
- Added `examples/risk_limits_quickstart.py`.

- Added calibrated latency: `EmpiricalLatency` draws each delay from measured
  samples per kind (`market_data`, `order`, `cancel`) with the replay's seeded
  RNG, at microsecond resolution. `load_latency_samples` /
  `EmpiricalLatency.from_csv` read a `kind,latency_ms` CSV, reject and count
  bad rows, and record the file's SHA-256, size and row counts. Reports show
  count, mean, min, p50/p90/p99 and max per kind.
- Added `QueueModel`. The default `trades_only` is the original replay rule.
  `probabilistic` (with a `power`) also treats displayed-size drops not
  explained by prints as cancellations split between ahead and behind, caps
  queue ahead at the visible size, and gives an order behind an unseen level an
  unknown queue until that level is visible. The power is an assumption;
  calibrating it needs order-level data or own passive fills.
- `ReplayConfig.latency` accepts any latency sampler, and `ReplayConfig.queue`
  selects the queue model. Defaults reproduce existing results exactly; no
  published number moved.
- Report `assumptions.replay` objects now carry `queue`, and `latency` may be
  the fixed shape or an empirical summary with source provenance. Both are
  additive within `schema_version` 4. Markdown reports gain a "Passive queue"
  line.
- Added an execution-model sensitivity study (`lob_lab.sensitivity`,
  `examples/run_execution_sensitivity.py`, `reports/execution_sensitivity/`)
  that replays a resting passive buyer, a cancel-and-replace market maker and
  an aggressive TWAP control under six latency and queue scenarios, and reports
  the spread per metric. The drift gate covers it.

- Added a published-number drift gate: `baseline/published_metrics.json` stores
  the headline numbers from all six report sets with a stated tolerance for
  each, and `scripts/check_metric_drift.py` fails when a number moves past its
  tolerance, a key disappears, or a new key appears. `--accept "<reason>"`
  updates the baseline and records the reason plus the before/after values, so
  a regenerated report cannot hide a regression inside a green build.
- Added shortfall uncertainty to walk-forward reports: a 95%
  moving-block bootstrap interval per candidate and for the selected held-out
  runs, the winner's margin over the runner-up, and an overlap flag when the
  selection metric is `implementation_shortfall_bps`. The bootstrap uses a
  fixed seed, 2,000 resamples, blocks only when fill costs show serial
  dependence, and is documented in `docs/walk-forward.md`.
- **Breaking (report contract):** every JSON report is now `schema_version` 4.
  Interval objects add `standard_error`, `runs`, `effective_runs` and
  `seed_sd_bps`; selection objects add `winner_margin_lower_bound` and
  `family_wise_comparisons`; documents add an `uncertainty` statement naming
  the interval metric and whether the selection metric carries an interval.
  Regenerated artifacts are committed; readers of v3 documents must update.
- Identical seed paths are no longer counted as independent evidence. The
  estimator fingerprints the cost contributions it resamples, collapses
  duplicate runs to one effective path, and reports `effective_runs` and the
  between-path standard deviation. The dataset report collapses from three
  seeds to one effective path, so its published interval widens; the old
  interval was roughly 47% too narrow.
- Added a Bonferroni family-wise lower bound on the winner's advantage over the
  best remaining candidate, beside the existing runner-up margin. It is a
  different question from interval overlap, which is conservative by
  construction.
- Non-shortfall selection metrics now state their limitation explicitly: a
  report selected on `total_pnl`, `max_drawdown` or `fill_rate` still carries
  shortfall intervals, but marks `uncertainty.selection_metric_interval` false
  and prints that no interval accompanies the selected metric.
- Added `lob_lab.compare` and `python -m lob_lab.compare a.json b.json`: a
  leaf-by-leaf diff that treats interval bounds, block sizes, margins and
  overlap flags as results. Exit code 0 means identical, 1 means differences,
  2 means unreadable input.
- Added a capacity and size-sensitivity study
  (`examples/run_capacity_study.py`, `lob_lab.capacity`, `docs/capacity.md`)
  that freezes each family's validation winner at the smallest size, sweeps
  target quantity through the walk-forward workflow, and brackets the
  break-even size where the shortfall interval clears a stated budget. The
  committed study puts Participation between 60 and 80 units at 15 bps; TWAP's
  interval lower bound does not reach the budget by 200 units.
- Added a seeded interval calibration study
  (`scripts/calibrate_uncertainty.py`, `reports/uncertainty_calibration/`):
  coverage over AR(1) fill costs, which shows severe undercoverage on short,
  persistent runs, and a block-rule sensitivity grid over the committed
  validation fills. Both new JSON documents have schema branches.
- Added `lob_lab.walkforward`: explicit chronological train/validation/test
  boundaries with overlap rejection, validation-only parameter selection, a
  guarded held-out test replay, fixed multi-seed runs, and JSON/Markdown reports
  that keep validation and test results separate.
- Added rolling walk-forward folds (`RollingSpec`, `run_rolling_walk_forward`,
  `write_rolling_walk_forward_report`): several consecutive windows that refit
  parameters per fold and aggregate disjoint held-out test windows into one
  out-of-sample summary.
- Added `lob_lab.datasets.load_dataset`: loads recorded quote/trade CSV or
  Parquet files, merges them into one ordered stream, and records per-file
  SHA-256, row and quality counts, normalization policies, and a normalized
  event-stream hash. Walk-forward and rolling configs accept `provenance=`, and
  both reports render it under "Data provenance".
- Added `estimate_volume_profile` for fitting an ex-ante volume curve on the
  train segment only.
- Added `examples/run_walk_forward.py`, `docs/walk-forward.md`, and
  `tests/test_walkforward.py`.
- **Breaking:** `EventType`, `Side`, `OrderType`, `TimeInForce`, and
  `OrderStatus` are now `StrEnum` subclasses, so `str()` and f-strings render the
  member value (`"buy"`) rather than `Side.BUY`. Comparison, hashing, `repr()`,
  and JSON output are unchanged. Code that parsed or compared `str()` output
  must use `.value`. The recorded-dataset event hash now formats the side
  through its value instead of relying on enum stringification, so the demo
  dataset hash in `reports/dataset_walk_forward/` changed from `bd58d411…` to
  `933bd04…`; the recorded events themselves are unchanged.
- Tooling: `ruff` is now part of the `dev` extra and the whole repository is
  clean under the configured rule set, so the tests workflow runs plain
  `ruff check .` with no exclusion list. CI also installs the `data` extra so
  the Parquet path runs instead of being skipped, and fails if any test skips.
- Added `scripts/regen_reports.py` and a `reports` CI job: the job regenerates
  every committed report set in place and fails when a JSON, Markdown, or CSV
  artifact's content differs from the committed version, so a change that moves
  a published number cannot land without its reports. The comparison ignores
  line-ending-only differences and ignores chart PNG bytes, which are binary
  and platform-dependent; every declared chart must still exist in the index
  and the regenerated tree. The charts also no longer embed the Matplotlib
  version (pixels are unchanged), so a plotting patch release does not rewrite
  them.
- Added a `code` provenance block to every JSON report (package
  version, Python, platform, and an optional `LOB_LAB_COMMIT` revision) and
  bumped `schema_version` to 2. The schema is published as
  `schemas/report.schema.json`, `tests/test_report_schemas.py` validates every
  committed report against it, and `scripts/check_reports.py` replaces the raw
  git-diff report gate so the recorded environment does not fail the check on a
  different machine. The schema test uses `jsonschema`, added to the `dev`
  extra.
- **Changed:** `write_experiment_report` now writes `results.json` as a
  `schema_version` 2 object with `code` and `experiments` keys instead of a bare
  array of experiments.

## 0.7.0 - 2026-12-01

- Completed the seven planned implementation milestones.
- Added deterministic price-time matching, CSV/Parquet normalization, and
  synthetic market events.
- Added latency-aware event replay with top-of-book execution assumptions.
- Added TWAP, ex-ante VWAP, participation, momentum, mean-reversion, and
  inventory-limited market-making baselines.
- Added transaction-cost/performance analytics, saved research reports and
  plots, and an optional Gymnasium execution environment with PPO example.
- Added tests, guides, examples, and CI configuration.

This release is educational research software and is not a live trading system.
