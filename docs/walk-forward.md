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

## Uncertainty and seed policy

The selection table reports a 95% moving-block bootstrap interval for
implementation shortfall beside every candidate, the winner's margin over the
runner-up, a family-wise lower bound on that margin, and a flag when the
winner's interval overlaps another candidate's. The held-out section reports the
same interval for the selected configuration's test runs. Overlap is defined
only when the selection metric is `implementation_shortfall_bps` and at least
two candidates are compared.

The interval resamples fills within each run and holds the unfilled remainder
fixed, so only the filled component varies; the reported point and interval are
therefore total implementation shortfall with the unfilled term at its realised
value. When the pooled lag-one autocorrelation of fill costs is at least 0.4,
contiguous blocks preserve short-range dependence; one block length, the largest
`ceil(sqrt(n))` across the runs, is used for every run. Otherwise fills are
resampled individually. The interval is the point estimate plus or minus a
Student-t critical value times the bootstrap standard error; its degrees of
freedom come from the number of fills, or blocks when blocks are used.

**Seeds are not independent evidence when they reproduce the same fills.** A
1 ms jitter can move fill timestamps while leaving every price, quantity and fee
unchanged. The estimator fingerprints the cost contributions it resamples and
counts an identical path once, so the interval does not shrink by roughly
`sqrt(k)` because `k` seeds replayed the same execution. Reports show `Paths` as
`effective/supplied` for every candidate; the JSON interval also carries
`seed_sd_bps` (the between-path standard deviation), and the walk-forward
selection bullet repeats it for the winner. The dataset report collapses to one
effective path, which is why its interval is wider than a naive three-seed
average would suggest. Where paths differ, the interval still measures fill-path
noise conditional on the data, seeds and model, not regime change or model risk.
It is not a confidence interval for future profitability.

The family-wise lower bound is Bonferroni-adjusted over the other candidates
and treats the two bootstrap standard errors as independent, an approximation
because candidates share the same market data. The report states a verdict from
its sign: a positive bound reads "resolved", a bound at or below zero reads
"not resolved", and a missing bound reads "not applicable". It answers a different
question from the overlap flag: overlap compares the two marginal intervals and
is deliberately conservative, while the bound tests the difference directly, so
a positive bound can coexist with overlapping marginal intervals.

Only `implementation_shortfall_bps` carries an interval. When another metric
selects the winner (`total_pnl`, `max_drawdown`, `fill_rate`), the interval
still describes shortfall, `intervals_overlap` is `None`, and both the JSON
(`uncertainty.selection_metric_interval`) and the Markdown report say that no
interval accompanies the selected metric.

The bootstrap uses a fixed RNG seed (`20260101`), 2,000 resamples, and a 95%
bootstrap standard-error interval, so regenerating the same result yields the
same interval. The defaults are `BOOTSTRAP_SEED` and `RESAMPLES` in
`lob_lab.uncertainty`. Replay seeds vary seeded latency jitter; the committed
examples use `[17, 23, 29]`. More replay seeds explore more execution paths but
do not add market evidence.

### Calibration

`python scripts/calibrate_uncertainty.py` regenerates
`reports/uncertainty_calibration/`, a seeded coverage and sensitivity study.
Each coverage row records its AR(1) panel `seed` (`20260102 + row index`);
together with the row's `phi`, `fills`, `trials` and the document's bootstrap
settings, that seed reproduces the row. Coverage is measured on AR(1) fill
costs with a known zero mean:

| Persistence (phi) | 5 fills | 20 fills | 100 fills |
|---|---:|---:|---:|
| 0.0 | 91.5% | 93.5% | 96.0% |
| 0.3 | 80.5% | 88.5% | 85.5% |
| 0.6 | 60.0% | 79.0% | 93.5% |
| 0.9 | 34.0% | 61.0% | 72.0% |

Coverage degrades with persistence and is worst on short runs: a block
bootstrap over a handful of fills cannot reconstruct the low-frequency
variation it is meant to preserve. Read intervals on short, strongly
autocorrelated runs as a lower bound on uncertainty, not a calibrated 95%
statement. The same document sweeps the dependence threshold (0.2/0.4/0.6) and
block-length scale (x1/x2) over the committed validation fills; mean width moves
between 4.73 and 5.79 bps, a ratio of 1.22, so the rule can flip a marginal
overlap flag but does not reverse a clear selection.

## Outputs

`write_walk_forward_report(result, output_dir)` writes:

- `walk_forward.json` — schema-versioned, all provenance, per-strategy selected
  parameters, validation scores and shortfall intervals, mean metrics per
  segment, and every individual run. Rolling JSON records the selected
  candidate's interval, margin, and overlap per fold, plus all candidate
  intervals.
- `walk_forward_report.md` — split table, assumptions, the selection table,
  and separate validation, held-out test, and train-reference tables.

Every JSON report is a `schema_version` 4 document. Its `code`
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

Each fold's event stream is sliced to `[train.start, test.end)` before
partitioning, so no fold receives events from after its own test window. A
later fold's training window can contain an earlier fold's validation and test
windows (with the default step it includes the previous test window whenever
`train` is at least as long as `test`); that data is in the past at the later
fold's decision time, so it is history, not leakage.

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

## Anchored (expanding-window) folds

`RollingSpec(window="anchored")` keeps every fold's training window starting
at `start` and lets it grow by `step` per fold. Validation and test windows
are the same as in the rolling recipe, so the two shapes are directly
comparable:

```text
rolling    fold 0  [train ][val][test]
           fold 1          [train ][val][test]
anchored   fold 0  [train ][val][test]
           fold 1  [train          ][val][test]
```

Fold `i` trains on `train + i * step`. The JSON `spec` records
`"window": "anchored"` (or `"rolling"`), the report title and window recipe
name the shape, and the fold table shows each training window's length.

**The window shape only matters if something is fitted on the training
window.** Parameter selection uses validation only, and the training segment
otherwise feeds the in-sample reference table. A family whose strategies use
nothing from training produces identical validation and test results under
both shapes; the committed TWAP, fixed-curve VWAP and Participation rows in
`reports/rolling_walk_forward/` and `reports/anchored_walk_forward/` show
exactly that.

### Fitting on the training window

`StrategyFamily(fit=...)` lets a family learn from each fold's training
window:

```python
def fit_volume_curve(train_events, parameters, seed):
    return {"curve": estimate_volume_profile(train_events, int(parameters["buckets"]))}

StrategyFamily(
    name="VWAP (train volume profile)",
    factory=lambda segment, parameters, seed: VWAPStrategy(
        VWAPConfig(Side.BUY, target, segment.start, segment.end, parameters["curve"])
    ),
    parameter_sets=({"buckets": 5}, {"buckets": 10}),
    fit=fit_volume_curve,
)
```

- `fit(train_events, candidate_parameters, seed)` receives the training
  partition for one seed only and runs once per fold, candidate and seed.
- The returned mapping is merged into the parameters the factory receives for
  validation, test and train-reference runs, so validation and test strategies
  use only what was learnt before the validation window.
- Fitted keys may not shadow candidate parameter keys, and fit must return a
  mapping; both raise `ValueError`.
- Fitted values are not recorded as selected parameters. They are a
  deterministic function of the training partition, whose event count and
  fingerprint are recorded per fold and seed.

The rolling example adds this family, so its train volume profile is the row
where the committed rolling and anchored reports differ. Anchored training
windows are nested, so anchored folds are even less independent than rolling
ones, and later folds weigh older history more heavily; a regime change can
make an expanding window worse, not better.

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

Outputs land in `reports/rolling_walk_forward/`. For expanding training
windows:

```bash
python examples/run_rolling_walk_forward.py --window anchored
```

Outputs land in `reports/anchored_walk_forward/` (the file names stay
`rolling_walk_forward.*`; the JSON `kind` is shared and `spec.window` tells the
shapes apart).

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
- Rolling and anchored folds refit per window and produce several disjoint
  test windows, but they still cover one instrument and one regime family, and
  their training windows overlap (anchored ones are nested); folds are not
  independent samples.
- This is top-of-book replay with displayed-size fills: no full depth,
  cancellations, queue position beyond a displayed-size estimate, or venue rules.
- Fees, slippage, and latency are configuration assumptions. Latency jitter is
  uniform and seeded, not calibrated.
- Synthetic data exercises the software. It does not show profitability, a
  real-market edge, or that any candidate will generalize to live trading.
