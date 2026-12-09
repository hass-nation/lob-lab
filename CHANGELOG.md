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
- `EventType`, `Side`, `OrderType`, `TimeInForce`, and `OrderStatus` are now
  `StrEnum` subclasses, so `str()` and f-strings render the member value
  (`"buy"`) rather than `Side.BUY`. Comparison, hashing, `repr()`, and JSON
  output are unchanged. The recorded-dataset event hash formats the side
  through its value explicitly instead of relying on enum stringification.
- Tooling: `ruff` is now part of the `dev` extra and the walk-forward and
  dataset modules, tests, and examples are clean under the configured rule set.
  The tests workflow lints everything except the files with pre-existing
  findings, installs the `data` extra so the Parquet path runs instead of being
  skipped, and fails if any test skips.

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
