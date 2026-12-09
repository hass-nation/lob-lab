# Capacity and size sensitivity

Every committed walk-forward report executes one fixed target quantity, so the
reports answer "what did this size cost" but not "how far does this strategy
scale". The capacity study freezes the validation winner at the smallest target size,
then replays that one configuration at several target sizes and publishes the
held-out curve.

## Command

```bash
python examples/run_capacity_study.py
```

This writes `capacity.json` and `capacity_report.md` to `reports/capacity/`.
`python scripts/regen_reports.py` regenerates them with the other report sets,
and the `reports` CI job fails when they drift.

## Method

Parameters are selected once, at the smallest size, on validation data with the
full candidate set. That configuration is then frozen: every later size builds
factories for the frozen parameters only and reruns `run_walk_forward` with the
same split, fees, latency and seeds. A capacity curve has to compare one
configuration at every size; reselecting per size would let the "break-even"
straddle a parameter switch. The reported interval is the held-out test
shortfall. Sizes are tested, not interpolated.

The committed sweep uses the **sell side**: on this synthetic path the midpoint
drifts down, so sell-side implementation shortfall is the side that pays, while
buy-side shortfall is negative across the sweep and a cost threshold cannot
bind there. The example states this in its report notes rather than hiding a
one-sided choice.

## Break-even

`threshold_bps` is a shortfall budget. For each strategy the study reports the
largest tested size whose 95% interval lower bound is at or below the budget,
and the first tested size whose lower bound clears it. The answer is a bracket:
"between 60 and 80 units at 15 bps" rather than a single extrapolated number.

The committed run freezes each family at its size-20 winner (`TWAP slices=20`,
`Participation rate=0.1`) and finds:

| Strategy | Largest size below 15 bps | First size above |
|---|---:|---:|
| TWAP | 200 | not reached by 200 |
| Participation | 60 | 80 |

TWAP's point estimate clears 15 bps from size 40 onward, but its interval lower
bound does not, so the report says the budget is not reached within the tested
sizes rather than inventing a crossing. Participation breaks even between 60
and 80 units, with a monotone shortfall curve and a fill rate still near 74% at
the first size above the budget.

Fill rate falls as size grows because the replay fills against displayed
top-of-book size only, so the curve measures a liquidity-limited simulator, not
a venue's capacity. The curve also reports the ex-post impact proxy at each
size; the shortfall identity and its limits are in
[docs/strategies-and-analytics.md](strategies-and-analytics.md).

## Reading the output

- `points[]` carries, per size and strategy, the frozen parameters, the
  validation score, the held-out shortfall interval (with effective path count
  and seed spread), mean fill rate, ex-post impact proxy, fees and PnL.
- `break_even[]` carries the bracket per strategy and the threshold used.
- `reference_size` names the size whose validation winner was frozen.
- `notes[]` records choices specific to the committed example.

The JSON document validates against the `capacity_study` branch of
[`schemas/report.schema.json`](../schemas/report.schema.json), so a field rename
fails the schema test rather than a reader's notebook.

## Limits

- The curve is specific to the synthetic stream, fee schedule and fill model.
- Break-even is not interpolated: a different size grid moves the bracket.
- The interval resamples fills and holds the unfilled remainder fixed; it
  measures fill-path noise, not model or regime risk.
- Freezing the smallest size's winner keeps validation noise out of the rest
  of the curve, at the cost of not testing whether another reference size would
  freeze a different configuration. The study does not measure that sensitivity.