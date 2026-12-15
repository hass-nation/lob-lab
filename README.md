# LOB Lab

LOB Lab is an open-source Python laboratory for limit-order-book research and
execution-agent experiments. It is being built in milestones, with transparent
assumptions and deterministic components before any strategy evaluation.

> **Current release: Milestone 7.** The repository includes a matching engine,
> market-data ingestion, replay simulator, baseline strategies, execution
> analytics, a chronological walk-forward evaluation workflow, an optional
> Gymnasium task, examples, and CI. The models remain
> simplified research tools; they do not model a specific venue faithfully.

LOB Lab is for education and research. It is not connected to a broker or venue
and must not be used to route live orders or make real-money decisions.

## What is implemented

- Limit and market orders; GTC and IOC handling.
- Buy and sell books with price priority and FIFO time priority at each level.
- Crossing, partial fills, multi-level market sweeps, cancellation, and expiry.
- Exact decimal prices, quantities, cash, inventory, fees, and realized PnL.
- Configurable maker/taker fees and optional price-tick validation.
- Quantity-ahead queue position; aggregated depth; best bid/ask, spread,
  midprice, microprice, and trade prints.
- Explicit timezone-aware event times and rejection of backwards timestamps.
- Trade and top-of-book quote loading from CSV; optional Parquet via Pandas.
- UTC timestamp normalization, decimal field validation, symbol/side
  normalization, duplicate handling, stable sorting, and data-quality counts.
- Seeded synthetic top-of-book and trade events for offline examples.
- A broad pytest suite across matching and market-data behavior.
- Separate event, observation, order-arrival, cancellation, and expiry times
  in deterministic replay, with no future events in agent context.
- TWAP, ex-ante VWAP, participation, momentum, mean-reversion, and
  inventory-limited market-making baselines.
- Implementation shortfall, fill/slippage/impact proxy, turnover, fees,
  inventory risk, PnL/drawdown analytics, plots, and report outputs.
- Chronological train/validation/test evaluation with validation-only parameter
  selection, a guarded held-out test replay, multi-seed reproducibility, and
  JSON/Markdown reports that separate validation from test results. Reports
  include a 95% bootstrap interval for implementation shortfall, the winner's
  margin and a family-wise lower bound on it, an overlap flag, and an effective
  path count so duplicated seeds cannot pass as independent evidence.
- A capacity and size-sensitivity study that sweeps target quantity through the
  same workflow and brackets the size where the shortfall interval clears a
  stated budget, plus a seeded coverage and block-rule calibration report for
  the interval itself.
- `python -m lob_lab.compare a.json b.json` diffs two report documents leaf by
  leaf, including interval bounds, margins, overlap flags and block sizes.
  Exit code 0 means identical, 1 means differences, 2 means unreadable input.
- Rolling folds repeat that workflow across several windows and aggregate
  disjoint held-out test results into one out-of-sample summary.
- `load_dataset` records provenance for recorded CSV/Parquet inputs: per-file
  SHA-256 and row/quality counts, normalization policies, column mapping, and a
  hash of the normalized event stream, all embedded in the JSON and reports.
- Swappable execution models for replay: latency calibrated from measured
  delays (`EmpiricalLatency`, with SHA-256 provenance for the measurement
  file) and a probabilistic passive-queue model that treats unexplained
  displayed-size drops as cancellations. Defaults are unchanged. An
  execution-model sensitivity study reports how far results move between
  these assumptions.
- Optional pre-trade risk limits in replay (`RiskLimits`): maximum order
  quantity and notional, worst-case position including working orders, order
  rate per window, and a loss kill switch that cancels working orders and
  then admits only position-reducing orders. Every rejection is recorded with
  its reason. All limits are off by default.
- Optional Gymnasium execution task and PPO training example.

## Architecture

```text
lob_lab/
  config.py          Engine fee/tick configuration
  engine.py          Matching, cancellation, expiry, queue, and snapshots
  logging_config.py  Opt-in standard-library logging setup
  models.py          Orders, fills, trade prints, levels, snapshots, accounts
  market_data.py     Normalized events, CSV/Parquet loaders, quality reports
  datasets.py        Recorded quote/trade datasets and provenance
  synthetic.py       Seeded synthetic quote/trade event generation
  replay.py          Latency-aware event replay and top-of-book execution model
  execution_models.py  Latency samplers (fixed, empirical) and queue models
  risk.py            Pre-trade risk limits and the replay risk gate
  sensitivity.py     Execution-model sensitivity study and reports
  strategies.py      Six configurable non-RL strategy baselines
  analytics.py       TCA, portfolio metrics, plots, CSV/JSON/Markdown reports
  walkforward.py     Split/rolling validation, isolated test replay, reports
  uncertainty.py     Shortfall bootstrap, effective paths, family-wise bound
  capacity.py        Target-size sweep and break-even bracketing
  calibration.py     Seeded coverage and block-rule sensitivity study
  compare.py         Leaf-by-leaf diff of two report documents
  rl_env.py          Optional Gymnasium execution environment and baseline
  _version.py        Package version single source
  code_provenance.py Package/interpreter/platform block embedded in reports
  report_schema.py   Machine-readable report contract version
tests/
  test_matching_engine.py
  test_market_data.py
  test_replay.py
  test_strategies.py
  test_analytics.py
  test_rl_env.py
  test_walkforward.py
  test_rolling_walkforward.py
  test_datasets.py
schemas/
  report.schema.json  Published JSON Schema for report documents
```

`MatchingEngine` is the single-threaded coordinator. It stores a deque per
price level, selects the best contra price, and consumes orders FIFO. Incoming
crossing orders are takers and execute at the resting maker's price. Every fill
updates both participants' cash and inventory, charges configured fees, and
appends a fill and public trade print. Snapshot values are derived from current
displayed orders only.

See [docs/matching.md](docs/matching.md) for behavior and known simplifications.

## Requirements and installation

- Python 3.11 or newer
- Git (optional; useful for local version control)

From this directory:

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
# Optional Parquet, plotting, and Gymnasium support:
# python -m pip install -e ".[dev,data,research,rl]"
# Optional PPO training support:
# python -m pip install -e ".[rl-train]"
```

The matching engine itself uses only the Python standard library. Pytest is a
development dependency. Parquet ingestion uses optional Pandas and PyArrow;
CSV loading and synthetic events do not require them. Plotting uses optional
Matplotlib. Gymnasium and Stable-Baselines3 are optional RL dependencies.

## Quickstart

```python
from datetime import datetime, timezone
from decimal import Decimal

from lob_lab import EngineConfig, MatchingEngine, Order, Side

now = datetime.now(timezone.utc)
engine = MatchingEngine(EngineConfig(maker_fee_bps=Decimal("1"), taker_fee_bps=Decimal("2")))

engine.submit(Order("ask-1", "maker", Side.SELL, "2", price="100"), now)
result = engine.submit(
    Order("buy-1", "researcher", Side.BUY, "1", price="101"), now
)

print(result.fills[0].price)          # 100, the resting ask price
print(result.fills[0].quantity)       # 1
print(engine.snapshot(now).best_ask)   # 100; one unit remains offered
print(engine.account("researcher").to_dict())
```

Run the executable version of this demo with `python examples/quickstart.py`
from this directory. It prints the fill price, remaining ask, and buyer ledger.

For normalized events and deterministic synthetic data, run
`python examples/data_quickstart.py`.

For a one-order replay demonstration, run `python examples/replay_quickstart.py`.
To see pre-trade risk limits refuse orders, run
`python examples/risk_limits_quickstart.py`.

Run a same-data TWAP/VWAP/participation comparison and create its research
report with:

```bash
python examples/run_synthetic_comparison.py --seed 17
```

This writes CSV, JSON, Markdown, and PNG outputs to
`reports/synthetic_comparison/`. Run the optional PPO example after installing
the `rl-train` extra:

```bash
python scripts/train_ppo.py --timesteps 20000 --seed 17
```

For a chronological train/validation/test evaluation with validation-only
parameter selection, run:

```bash
python examples/run_walk_forward.py --seeds 17 23 29
```

This writes `walk_forward.json` and `walk_forward_report.md` to
`reports/walk_forward/`. The test segment is replayed only after parameters are
fixed, and every seed, boundary, fee, and latency assumption is recorded. See
[docs/walk-forward.md](docs/walk-forward.md).

To repeat the workflow across several rolling folds and aggregate disjoint
out-of-sample windows, run:

```bash
python examples/run_rolling_walk_forward.py --seeds 17 23 29 --folds 3
```

This writes `rolling_walk_forward.json` and `rolling_walk_forward_report.md` to
`reports/rolling_walk_forward/`, including the parameters selected in each fold
and the minimum, mean, and maximum fold result.

To sweep target quantity through the same workflow and bracket the size where
shortfall clears a budget, run:

```bash
python examples/run_capacity_study.py
```

This writes `capacity.json` and `capacity_report.md` to `reports/capacity/`.
See [docs/capacity.md](docs/capacity.md). The interval calibration study is
regenerated with `python scripts/calibrate_uncertainty.py` and writes
`reports/uncertainty_calibration/`; its coverage table is summarised in
[docs/walk-forward.md](docs/walk-forward.md).

To see how much results depend on the latency and passive-queue models, run:

```bash
python examples/run_execution_sensitivity.py
```

This writes `execution_sensitivity.json` and `execution_sensitivity_report.md`
to `reports/execution_sensitivity/`. Pass `--latency-csv` with your own
`kind,latency_ms` measurements; otherwise a seeded synthetic measurement file
is generated and labelled as such. See [docs/replay.md](docs/replay.md).

To evaluate recorded files instead of generated events, point the dataset
example at quote and optional trade data:

```bash
python examples/run_dataset_walk_forward.py \
    --quotes data/quotes.csv --trades data/trades.csv --symbol AAPL
```

Without `--quotes` the example writes a synthetic CSV pair and evaluates that,
so the ingestion and provenance path is runnable copy-paste. That pair is
generated output, so it is not committed; the report pins its SHA-256 instead,
and re-running the example reproduces it byte for byte. The report records
input paths, file hashes, row counts, normalization policies, and the hash of
the normalized stream. Seeds cannot change recorded data: they vary replay
latency jitter only.

The committed [sample report](reports/synthetic_comparison/research_report.md)
and [summary CSV](reports/synthetic_comparison/summary.csv) were generated with
seed 17. The charts and raw fill output are in the same folder.

The committed reports are reproducible: `python scripts/regen_reports.py`
rewrites every report set in place, and `python scripts/check_reports.py` (the
CI gate) fails when a declared artifact is missing, or when a regenerated JSON,
Markdown, or CSV artifact's content differs from what is committed. Each JSON
report carries a `code` block with
the package version, Python, platform, and an optional `LOB_LAB_COMMIT`
revision, and validates
against [`schemas/report.schema.json`](schemas/report.schema.json); the check
excludes those environment fields, which cannot match across machines.

A second gate covers the case the reproducibility check cannot see: a report
and its commit changing together. `baseline/published_metrics.json` keeps the
headline numbers from every report set, each with a stated tolerance, and
`python scripts/check_metric_drift.py` (also part of the `reports` CI job) fails
when a number moves past its tolerance, when a key disappears, or when a new key
appears. If the movement is intended, run
`python scripts/check_metric_drift.py --accept "reason"` and commit the updated
baseline. The reason and the before/after values are recorded in the baseline
history, so the acceptance is visible in review.

Reviewing what a change did to a published report is a separate operation:

```bash
python -m lob_lab.compare reports/walk_forward/walk_forward.json new.json
```

It prints one line per changed leaf with a numeric delta where one exists, and
counts interval bounds, block sizes, family-wise bounds and overlap flags as
results, not metadata.

## Tests

```bash
python -m pytest
```

To include a coverage summary:

```bash
python -m pytest --cov=lob_lab --cov-report=term-missing
```

Linting uses `ruff` (installed with `.[dev]`). `ruff check .` covers the whole
repository and is what CI runs, so new files need no extra setup. Formatting is
not enforced.

Tests cover matching and accounting, data normalization and quality policies,
no-lookahead replay timing and costs, baseline strategy schedules and limits,
TCA/report output, walk-forward split validation, rolling-fold aggregation and
test-set isolation, and Gymnasium behavior when the `rl` extra is installed.

## Execution and accounting assumptions

- One instrument and one continuous book per `MatchingEngine` instance.
- All submitted orders are visible; there are no hidden or iceberg quantities.
- Market and IOC remainders cancel immediately. GTC limit remainders rest.
- Expiry is exclusive: an order is unavailable at `timestamp >= expires_at`.
- Fills occur at the resting order's limit price.
- Maker and taker fees are non-negative basis points applied to gross notional
  and charged separately to both sides.
- Replay can enforce optional pre-trade limits (`RiskLimits`), checked when the
  agent sends an order. The matching engine itself has no risk checks.
- Accounts may become short or have negative cash; there is no margin, credit,
  collateral, or buying-power control.
- There is no self-trade prevention, exchange auction, halt, queue-jump,
  matching latency, or network concurrency model.
- The matching engine account's realized PnL tracks position closures. Replay
  separately marks open inventory to the latest available quote midpoint.
- Historical replay has only top-of-book displayed size. Aggressive orders
  cannot sweep deeper levels; passive queue-ahead is estimated from displayed
  best-level size and public trade prints, and optionally from unexplained
  size drops (probabilistic queue model). The queue model's power is an
  assumption: calibrating it needs order-level data or your own passive fills.
- Market-data latency, order latency, fees, and slippage are user-configured
  assumptions. The default jitter is seeded and uniform; `EmpiricalLatency`
  resamples measured delays, independently, within the measured range.
- VWAP uses a preconfigured volume curve. It does not use future realized
  volume. The market-impact proxy is post-trade and excluded from agent input.
- The RL environment is a simplified synthetic execution task. PPO output can
  be unstable or overfit and must be compared with the supplied baseline.

These are simulation assumptions, not claims about any particular venue.

## Roadmap

The original seven milestones are implemented. Next steps include full-depth
order-event replay, queue-model calibration from order-level data or own
passive fills, exchange-specific
matching rules, margin and buying-power models, benchmarked performance optimization,
anchored (expanding-window) walk-forward studies, and expanded data provenance
tools.

## Research integrity

Later backtests must enforce event-time availability, account for fees and
execution assumptions, and report train/validation/test boundaries. A backtest
is not proof of future profitability; synthetic results cannot establish a
tradable edge. Any real-data study should document data provenance, venue rules,
survivorship/selection effects, and limitations. `lob_lab.walkforward` enforces
the split mechanically: parameter selection sees the validation segment only,
and the test segment is replayed once with the selected configuration.

The example report is a software demonstration on seeded synthetic events.
Its strategy metrics are not market evidence. Strategy parameters are not
optimized against a held-out real dataset in this repository.

## Contributing

Issues and pull requests are welcome. Please add a test for each behavioral
change and document any assumptions that affect fills or reported performance.
This project does not accept live brokerage credentials or real-money
execution features as part of the research simulator.

## License

MIT; see [LICENSE](LICENSE).
