# Walk-forward evaluation report

> Synthetic results exercise the software and its stated assumptions. They do not establish profitability, a real-market trading edge, or any expectation about live execution.

## Data and split boundaries

- Data source: seeded synthetic LOBX top-of-book/trade stream, 900 events per seed, identical timestamps across seeds
- Seeds: 17, 23, 29
- Seed policy: replay seeds vary execution paths; the bootstrap uses a fixed seed (20260101) and 2,000 resamples, so intervals regenerate identically. Identical fill-cost paths are counted once, because duplicated seeds are not independent evidence.
- Side and target quantity: buy 24
- Parameter selection metric: implementation_shortfall_bps (lower is better)
- Impact horizon: 1000 ms (ex-post diagnostic only)

| Segment | Start (UTC) | End (UTC, exclusive) | Events |
|---|---|---|---:|
| train | 2026-01-02T09:30:00+00:00 | 2026-01-02T09:30:44.950000+00:00 | 450 |
| validation | 2026-01-02T09:30:44.950000+00:00 | 2026-01-02T09:31:07.425000+00:00 | 225 |
| test | 2026-01-02T09:31:07.425000+00:00 | 2026-01-02T09:31:30+00:00 | 225 |

## Cost and latency assumptions

- Maker fee: 0 bps
- Taker fee: 2 bps
- Slippage: 1 bps plus 0 tick(s) of 0.01
- Latency: market data 5, order 3, cancel 2, jitter 0..1 (ms)
- Passive queue: trades only (queue ahead falls only when trades print at the order's price)
- Pre-trade risk limits: none

## Parameter selection (validation segment only)

| Strategy | Candidate | Mean implementation_shortfall_bps | IS 95% CI (bps) | Paths | Selected |
|---|---|---:|---:|---:|---|
| TWAP | slices=5 | 6.9667 | 6.9667 [4.2000, 9.7334] | 3/3 | yes |
| TWAP | slices=10 | 7.9525 | 7.9525 [4.8685, 11.0365] | 3/3 | no |
| TWAP | slices=20 | 8.5861 | 8.5861 [5.7417, 11.4305] | 3/3 | no |
| VWAP (train volume profile) | buckets=5 | 7.0825 | 7.0825 [4.2079, 9.9571] | 3/3 | yes |
| VWAP (train volume profile) | buckets=10 | 8.1294 | 8.1294 [4.8276, 11.4311] | 3/3 | no |
| VWAP (train volume profile) | buckets=20 | 8.7247 | 8.7247 [5.6123, 11.8371] | 3/3 | no |
| Participation | rate=0.1 | 9.1218 | 9.1218 [7.6790, 10.5646] | 3/3 | no |
| Participation | rate=0.25 | 6.8594 | 6.8594 [5.6148, 8.1039] | 3/3 | yes |

### Selection uncertainty

- **TWAP**: winner margin 0.9858 on `implementation_shortfall_bps`; family-wise 95% lower bound -3.0242 over 2 comparison(s), so the selection is not resolved; 95% shortfall interval overlaps another candidate: yes; effective seed paths 3/3, seed SD 6.7187 bps.
- **VWAP (train volume profile)**: winner margin 1.0469 on `implementation_shortfall_bps`; family-wise 95% lower bound -3.1830 over 2 comparison(s), so the selection is not resolved; 95% shortfall interval overlaps another candidate: yes; effective seed paths 3/3, seed SD 6.8302 bps.
- **Participation**: winner margin 2.2624 on `implementation_shortfall_bps`; family-wise 95% lower bound 0.3854 over 1 comparison(s), so the selection is resolved; 95% shortfall interval overlaps another candidate: yes; effective seed paths 3/3, seed SD 1.1868 bps.

_The family-wise bound tests the difference between candidates directly; the overlap flag compares the two marginal intervals and is conservative, so a positive bound can coexist with overlapping intervals._

## Validation results (in-sample for parameter selection)

_Do not treat this table as out-of-sample evidence._

| Strategy | Filled / target | Fill rate | IS (bps) | Fees | Inventory RMS | PnL | Max drawdown |
|---|---:|---:|---:|---:|---:|---:|---:|
| TWAP (slices=5) | 19.73 / 24.00 | 82.22% | 6.9667 | 0.3955 | 13.38 | -0.7932 | 2.4593 |
| TWAP (slices=10) | 21.47 / 24.00 | 89.44% | 7.9525 | 0.4302 | 13.25 | -1.0300 | 2.4353 |
| TWAP (slices=20) | 23.47 / 24.00 | 97.78% | 8.5861 | 0.4703 | 13.95 | -1.1821 | 2.5667 |
| VWAP (train volume profile) (buckets=5) | 19.66 / 24.00 | 81.93% | 7.0825 | 0.3941 | 13.35 | -0.8210 | 2.4490 |
| VWAP (train volume profile) (buckets=10) | 21.52 / 24.00 | 89.66% | 8.1294 | 0.4312 | 13.26 | -1.0725 | 2.4391 |
| VWAP (train volume profile) (buckets=20) | 23.31 / 24.00 | 97.14% | 8.7247 | 0.4672 | 13.86 | -1.2154 | 2.5545 |
| Participation (rate=0.1) | 24.00 / 24.00 | 100.00% | 9.1218 | 0.4810 | 19.92 | -1.3115 | 3.7180 |
| Participation (rate=0.25) | 22.75 / 24.00 | 94.79% | 6.8594 | 0.4559 | 21.13 | -0.7688 | 3.7881 |

## Held-out test results

_The test segment was replayed only after parameters were fixed from the validation segment._

| Strategy | Filled / target | Fill rate | IS (bps) | Fees | Inventory RMS | PnL | Max drawdown |
|---|---:|---:|---:|---:|---:|---:|---:|
| TWAP (slices=5) | 17.07 / 24.00 | 71.11% | -10.8127 | 0.3417 | 10.22 | -2.1205 | 2.6130 |
| VWAP (train volume profile) (buckets=5) | 17.52 / 24.00 | 73.01% | -10.5266 | 0.3508 | 10.53 | -2.1893 | 2.6938 |
| Participation (rate=0.25) | 20.92 / 24.00 | 87.15% | -2.0693 | 0.4191 | 19.63 | -4.2228 | 5.2729 |

## Held-out shortfall uncertainty

_The interval resamples fills within each seed's test run (in blocks when serial dependence is detected) and holds the unfilled remainder fixed. It is conditional on this test window and the replay assumptions, not an interval for future profitability._

| Strategy | Test IS (bps) | 95% CI low | 95% CI high |
|---|---:|---:|---:|
| TWAP | -10.8127 | -15.2394 | -6.3861 |
| VWAP (train volume profile) | -10.5266 | -15.0978 | -5.9554 |
| Participation | -2.0693 | -3.0365 | -1.1021 |

## Train reference

_Selected configurations replayed on the train segment for an in-sample reference; no selection decision used these numbers._

| Strategy | Filled / target | Fill rate | IS (bps) | Fees | Inventory RMS | PnL | Max drawdown |
|---|---:|---:|---:|---:|---:|---:|---:|
| TWAP (slices=5) | 20.87 / 24.00 | 86.94% | 6.7288 | 0.4175 | 13.98 | 1.2650 | 2.5167 |
| VWAP (train volume profile) (buckets=5) | 20.52 / 24.00 | 85.51% | 6.9301 | 0.4106 | 13.69 | 1.2167 | 2.4585 |
| Participation (rate=0.25) | 22.92 / 24.00 | 95.49% | 6.2715 | 0.4586 | 22.17 | 1.3747 | 4.1968 |

## Reproducibility

| Seed | Train events | Validation events | Test events | Test fingerprint |
|---|---:|---:|---:|---|
| 17 | 450 | 225 | 225 | `5ccafecfb2413ec2` |
| 23 | 450 | 225 | 225 | `4a70de77014ce546` |
| 29 | 450 | 225 | 225 | `f846bb2efe5a1480` |

## Code provenance

Generated by `lob-lab 0.8.0`. The `code` block in `walk_forward.json` records the package version, Python version, and platform that produced these numbers, plus the commit when `LOB_LAB_COMMIT` is set.

## Interpretation limits

- Results come from a top-of-book replay with displayed-size fills and a queue-ahead estimate; full depth and cancellations are not reconstructed.
- Fees, slippage, and latency are configuration assumptions, not venue data.
- The 95% intervals use a moving-block bootstrap over fills with a fixed RNG seed; they measure fill-path sampling noise conditional on the data and model, not regime or model risk.
- Parameter selection uses the validation segment only; the reported test segment is replayed once per seed with the selected configuration.
- A single train/validation/test split is not a rolling walk-forward; regime change across windows is not modeled.
- Synthetic results exercise the software and its stated assumptions. They do not establish profitability, a real-market trading edge, or any expectation about live execution.
