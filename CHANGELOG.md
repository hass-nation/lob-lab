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
