# Walk-forward evaluation

`lob_lab.walkforward` runs a chronological train / validation / test evaluation
of replay strategies. It exists because a single in-sample comparison cannot
tell a reader whether a parameter choice was made with information the strategy
would not have had at decision time.

## Dataflow

```text
event_source(seed)            full, timestamp-sorted stream for one seed
        |
        v
partition_events(split)       every event must land in exactly one window
        |
        +-- train        -> selected-configuration reference only
        +-- validation   -> parameter selection (all candidates)
        +-- test         -> one replay per seed of the selected candidate
```

The split is three half-open windows, `[start, end)`. Windows must be ordered
and non-overlapping; contiguous windows and gaps are both accepted. A gap that
leaves events uncovered is not silent: `partition_events` raises, because
dropping rows would make the recorded boundaries wrong.

## Isolation guarantees

- Parameter selection reads only the validation tuple. The test tuple is not
  passed to any selection run, so changing test data cannot change a selected
  parameter set. `tests/test_walkforward.py` asserts this directly.
- The selected configuration is replayed on the test segment once per seed.
  Test results are never used to rank candidates.
- Each replay is wrapped in a guard that raises if an event outside its declared
  window is delivered, so a future refactor cannot quietly widen the feed.
- Strategy schedules receive the segment's **observed** first/last event
  timestamps rather than the declared boundary, so TWAP/VWAP finish inside the
  data instead of spilling past the window.
- `estimate_volume_profile` fits an ex-ante volume curve from the events handed
  to it. The example fits it on the train segment only and reuses it unchanged
  for validation and test.

## Reproducibility

A run records the data source, the three boundaries, the side, target quantity,
fee/slippage/price-tick settings, latency model, selection metric, every seed,
and the event counts plus a content fingerprint for each segment. Re-running the
same configuration and event source produces an identical `WalkForwardResult`
and identical reported numbers; the `code` block records the interpreter and
platform, plus the commit when `LOB_LAB_COMMIT` is set.

Seeds control the replay RNG (latency jitter) and, when the source is synthetic,
the generated price path. `WalkForwardConfig.seeds` is replayed in order, and
every per-seed record appears in the output.

Seeds are a sampling dimension, not a guarantee of different outcomes. When
jitter is small relative to event spacing and to schedule boundaries, every
seed can reproduce identical fills; the sample dataset report shows exactly
that at 1 ms jitter. That is expected, and the per-seed records make it visible
rather than hiding it behind an average. Widen the jitter or the event
density if you need seeds to probe execution-path variance.

## Metrics

Metrics come from the existing `analytics` module, so the workflow adds no new
cost model:

| Field | Meaning |
|---|---|
| `implementation_shortfall`, `implementation_shortfall_bps` | Signed cost versus the first visible midpoint, including fees and the unfilled remainder |
| `fill_rate`, `filled_quantity` | Filled versus requested target quantity |
| `fees`, `turnover` | Charged fees and traded notional |
| `inventory_risk_rms` | Root-mean-square inventory over equity marks |
| `total_pnl`, `max_drawdown` | Mark-to-market PnL and peak-to-trough loss |
| `slippage_bps`, `market_impact_proxy_bps` | Fill-versus-touch slippage and the ex-post impact diagnostic |

`selection_metric` picks the validation objective: `implementation_shortfall_bps`
(lower is better, default), `max_drawdown` (lower is better), `total_pnl` or
`fill_rate` (higher are better). Ties keep the first declared candidate, and a
metric that is unavailable for every seed sorts last.

## Outputs

`write_walk_forward_report(result, output_dir)` writes:

- `walk_forward.json` — schema-versioned, all provenance, per-strategy selected
  parameters and validation scores, mean metrics per segment, and every
  individual run.
- `walk_forward_report.md` — split table, assumptions, the selection table,
  and separate validation, held-out test, and train-reference tables.

Every JSON report is a `schema_version` 2 document. Its `code`
block records the package version, Python version, platform, and an optional
`LOB_LAB_COMMIT` revision; the environment fields are excluded from the
reproducibility check because CI regenerates on a different machine. The
committed artifacts validate against the published
[`schemas/report.schema.json`](../schemas/report.schema.json) in
`tests/test_report_schemas.py`. CSV tables such as `summary.csv` stay pure data;
the sibling JSON and Markdown reports carry the provenance.

## Rolling folds

A single split answers one question on one window. `RollingSpec` and
`run_rolling_walk_forward` repeat the select-then-test workflow across several
consecutive folds:

```python
spec = RollingSpec(
    start=T0,
    train=timedelta(seconds=30),
    validation=timedelta(seconds=15),
    test=timedelta(seconds=15),
    folds=3,          # step defaults to validation + test
)
result = run_rolling_walk_forward(config, families, event_source)
write_rolling_walk_forward_report(result, "reports/rolling_walk_forward")
```

Each fold shifts forward by `step`. The default step (validation + test
duration) tiles the data so held-out test windows are adjacent and disjoint,
while training windows roll forward and may overlap. A step shorter than the
test duration would overlap test windows and is rejected, because overlapping
windows would not be separate out-of-sample evidence.

Fold isolation is stronger than the single-split case: the event stream is
sliced to `[train.start, test.end)` before partitioning, so an earlier fold's
test window never appears in a later fold's training data.

Per fold, `WalkForwardResult` is produced exactly as above, so each fold has its
own validation-only selection and its own test replay. The rolling aggregate
reports, for each strategy:

- `fold_count` and `seed_count`;
- the parameters selected in each fold, so instability is visible;
- the mean of per-fold test means, plus the minimum and maximum fold mean, for
every metric.

The aggregate therefore measures the **select-then-test workflow**, not one
frozen configuration. Folds still share a regime and overlapping training data,
so they are not independent samples.

`write_rolling_walk_forward_report` writes `rolling_walk_forward.json` and
`rolling_walk_forward_report.md` with a fold table, per-fold selections,
per-fold held-out results, and the aggregate table.

## Running on recorded data

`lob_lab.datasets.load_dataset` wraps the CSV/Parquet loaders, merges quotes and
trades into one ordered stream, and records provenance:

```python
from lob_lab import WalkForwardConfig, load_dataset, run_walk_forward

dataset = load_dataset("data/quotes.csv", "data/trades.csv", symbol="AAPL")
config = WalkForwardConfig(
    split=split,
    side=Side.BUY,
    target_quantity=100,
    seeds=(1, 2, 3),
    data_source="AAPL recorded sample",
    provenance=dataset.provenance,
)
result = run_walk_forward(config, families, dataset.event_source())
```

Recorded per file: the path exactly as supplied, format, SHA-256 and byte size,
rows read and accepted, and missing/invalid/duplicate/out-of-order/symbol-filter
counts. Recorded per dataset: symbol, event count, first and last timestamp, the
normalization policies and column mapping, and a SHA-256 of the normalized
stream. Both report writers render this as a "Data provenance" section and both
JSON documents store it under `provenance`.

Rules worth knowing:

- Files containing multiple symbols are rejected unless `symbol=` selects one.
  `symbol` takes precedence over `LoadOptions.symbol_filter`.
- A dataset needs at least one quote event; replay has no benchmark or touch
  without quotes.
- At equal timestamps quotes are ordered before trades, and each file's row
  order is otherwise preserved, so the merged stream is deterministic.
- `event_source()` ignores the seed. With recorded data, seeds vary seeded
  replay latency jitter only, so multi-seed runs measure execution-path
  variance rather than data variance. This is stated in the report.

## Command

```bash
python examples/run_walk_forward.py --seeds 17 23 29
```

Outputs land in `reports/walk_forward/`. The example compares TWAP (three slice
counts), a VWAP curve fitted on the train segment (three bucket counts), and a
participation schedule (two rates).

For rolling folds:

```bash
python examples/run_rolling_walk_forward.py --seeds 17 23 29 --folds 3
```

Outputs land in `reports/rolling_walk_forward/`.

For recorded inputs (or a generated CSV pair when `--quotes` is omitted):

```bash
python examples/run_dataset_walk_forward.py \
    --quotes data/quotes.csv --trades data/trades.csv --symbol AAPL
```

Outputs land in `reports/dataset_walk_forward/`. The generated CSV pair is
written on every run and is deliberately not committed: it is derived output,
so the report pins its SHA-256 and the example reproduces the same bytes.

## Limitations

- One instrument, one side, one target quantity per evaluation.
- Rolling folds refit per window and produce several disjoint test windows, but
  they still cover one instrument and one regime family, and their training
  windows overlap; folds are not independent samples.
- This is top-of-book replay with displayed-size fills: no full depth,
  cancellations, queue position beyond a displayed-size estimate, or venue rules.
- Fees, slippage, and latency are configuration assumptions. Latency jitter is
  uniform and seeded, not calibrated.
- Synthetic data exercises the software. It does not show profitability, a
  real-market edge, or that any candidate will generalize to live trading.
