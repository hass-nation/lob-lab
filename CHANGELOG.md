# Changelog

## Unreleased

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
