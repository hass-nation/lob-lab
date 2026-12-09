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
and identical JSON.

Seeds control the replay RNG (latency jitter) and, when the source is synthetic,
the generated price path. `WalkForwardConfig.seeds` is replayed in order, and
every per-seed record appears in the output.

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

## Command

```bash
python examples/run_walk_forward.py --seeds 17 23 29
```

Outputs land in `reports/walk_forward/`. The example compares TWAP, a VWAP
curve fitted on the train segment, and a participation schedule across three
parameter candidates each.

## Limitations

- One instrument, one side, one target quantity per evaluation.
- A fixed three-way split is not a rolling walk-forward; regime change between
  windows and per-window refitting are out of scope.
- This is top-of-book replay with displayed-size fills: no full depth,
  cancellations, queue position beyond a displayed-size estimate, or venue rules.
- Fees, slippage, and latency are configuration assumptions. Latency jitter is
  uniform and seeded, not calibrated.
- Synthetic data exercises the software. It does not show profitability, a
  real-market edge, or that any candidate will generalize to live trading.
