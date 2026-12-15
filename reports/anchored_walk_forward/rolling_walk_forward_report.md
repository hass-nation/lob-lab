# Anchored walk-forward evaluation report

> Synthetic results exercise the software and its stated assumptions. They do not establish profitability, a real-market trading edge, or any expectation about live execution.

## Window recipe

- Data source: seeded synthetic LOBX top-of-book/trade stream, 1200 events per seed, identical timestamps across seeds
- Start: 2026-01-02 09:30:00 UTC
- Window shape: anchored (expanding); every fold trains from the start, so each training window contains all earlier ones
- Window lengths: train 0:00:30 in fold 0, growing by 0:00:30 per fold, validation 0:00:15, test 0:00:15
- Fold step: 0:00:30 (held-out test windows never overlap)
- Folds: 3
- Seeds: 17, 23, 29
- Seed policy: replay seeds vary execution paths; the bootstrap uses a fixed seed (20260101) and 2,000 resamples, so intervals regenerate identically. Identical fill-cost paths are counted once, because duplicated seeds are not independent evidence.
- Side and target quantity: buy 24
- Parameter selection metric: implementation_shortfall_bps (lower is better)

## Cost and latency assumptions

- Maker fee: 0 bps
- Taker fee: 2 bps
- Slippage: 1 bps plus 0 tick(s) of 0.01
- Latency (ms): market data 5, order 3, cancel 2, jitter 0..1

## Folds

| Fold | Train start | Train length | Validation start | Test window | Events tr / va / te |
|---|---|---|---|---|---:|
| 0 | 2026-01-02 09:30:00 | 0:00:30 | 2026-01-02 09:30:30 | 2026-01-02 09:30:45 - 2026-01-02 09:31:00 | 300 / 150 / 150 |
| 1 | 2026-01-02 09:30:00 | 0:01:00 | 2026-01-02 09:31:00 | 2026-01-02 09:31:15 - 2026-01-02 09:31:30 | 600 / 150 / 150 |
| 2 | 2026-01-02 09:30:00 | 0:01:30 | 2026-01-02 09:31:30 | 2026-01-02 09:31:45 - 2026-01-02 09:32:00 | 900 / 150 / 150 |

## Parameter selection per fold (validation segment only)

| Fold | Strategy | Selected | Validation score | Winner margin | Family-wise low | Verdict | Paths | CI overlap |
|---|---|---|---:|---:|---:|---|---:|---|
| 0 | TWAP | slices=5 | 6.8590 | 0.9169 | -1.8833 | not resolved | 3/3 | yes |
| 0 | VWAP (fixed ex-ante curve) | default | 7.6835 | n/a | n/a | not applicable | 3/3 | not applicable |
| 0 | VWAP (train volume profile) | buckets=5 | 6.7312 | 0.8768 | -1.5771 | not resolved | 3/3 | yes |
| 0 | Participation | rate=0.25 | 6.5480 | 0.2380 | -1.0072 | not resolved | 3/3 | yes |
| 1 | TWAP | slices=5 | 0.3162 | 1.9315 | -0.6102 | not resolved | 3/3 | yes |
| 1 | VWAP (fixed ex-ante curve) | default | 1.9745 | n/a | n/a | not applicable | 3/3 | not applicable |
| 1 | VWAP (train volume profile) | buckets=5 | 0.3282 | 1.8381 | -0.4068 | not resolved | 3/3 | yes |
| 1 | Participation | rate=0.25 | 4.6785 | 1.5023 | 0.4471 | resolved | 3/3 | yes |
| 2 | TWAP | slices=5 | 3.0066 | 2.7437 | -2.2043 | not resolved | 3/3 | yes |
| 2 | VWAP (fixed ex-ante curve) | default | 6.4528 | n/a | n/a | not applicable | 3/3 | not applicable |
| 2 | VWAP (train volume profile) | buckets=5 | 3.0615 | 2.6891 | -1.7858 | not resolved | 3/3 | yes |
| 2 | Participation | rate=0.25 | 5.9485 | 2.6208 | 0.8019 | resolved | 3/3 | no |

## Held-out test results by fold

_Each row averages that fold's seeds; test windows are disjoint across folds._

| Fold | Strategy | Filled / target | Fill rate | IS (bps) | Fees | Inventory RMS | PnL | Max drawdown | IS 95% CI (bps) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 0 | TWAP (slices=5) | 19.73 / 24.00 | 82.22% | 7.1198 | 0.3955 | 13.06 | -1.0699 | 2.2112 | 7.1198 [4.2542, 9.9854] |
| 0 | VWAP (fixed ex-ante curve) | 22.81 / 24.00 | 95.06% | 8.7878 | 0.4572 | 14.34 | -1.4707 | 2.5761 | 8.7878 [4.9049, 12.6707] |
| 0 | VWAP (train volume profile) (buckets=5) | 19.58 / 24.00 | 81.58% | 7.1437 | 0.3924 | 13.10 | -1.0756 | 2.2389 | 7.1437 [4.2285, 10.0590] |
| 0 | Participation (rate=0.25) | 22.75 / 24.00 | 94.79% | 6.7866 | 0.4559 | 20.32 | -0.9913 | 3.3981 | 6.7866 [5.5421, 8.0312] |
| 1 | TWAP (slices=5) | 18.67 / 24.00 | 77.78% | -3.1782 | 0.3736 | 12.88 | -1.7178 | 2.3876 | -3.1782 [-6.0008, -0.3557] |
| 1 | VWAP (fixed ex-ante curve) | 21.12 / 24.00 | 88.00% | -1.8214 | 0.4227 | 13.07 | -2.0435 | 2.6364 | -1.8214 [-5.3001, 1.6574] |
| 1 | VWAP (train volume profile) (buckets=5) | 18.78 / 24.00 | 78.23% | -3.1754 | 0.3758 | 12.97 | -1.7184 | 2.4043 | -3.1754 [-6.0694, -0.2813] |
| 1 | Participation (rate=0.25) | 22.50 / 24.00 | 93.75% | 2.0810 | 0.4505 | 20.02 | -2.9807 | 3.9992 | 2.0810 [1.0041, 3.1579] |
| 2 | TWAP (slices=5) | 19.13 / 24.00 | 79.72% | 4.0863 | 0.3824 | 12.87 | -0.4210 | 1.9485 | 4.0863 [1.3720, 6.8006] |
| 2 | VWAP (fixed ex-ante curve) | 21.79 / 24.00 | 90.78% | 4.9333 | 0.4355 | 13.81 | -0.6240 | 2.1191 | 4.9333 [2.8888, 6.9778] |
| 2 | VWAP (train volume profile) (buckets=5) | 19.27 / 24.00 | 80.30% | 3.9337 | 0.3852 | 13.00 | -0.3844 | 1.9548 | 3.9337 [1.2158, 6.6516] |
| 2 | Participation (rate=0.25) | 23.17 / 24.00 | 96.53% | 5.1896 | 0.4631 | 21.23 | -0.6846 | 3.3844 | 5.1896 [3.2210, 7.1582] |

## Out-of-sample aggregate (3 folds x 3 seeds)

| Strategy | Folds | Fill rate | IS (bps) | IS min | IS max | Fees | Inventory RMS | PnL | Max drawdown |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| TWAP | 3 | 79.91% | 2.6760 | -3.1782 | 7.1198 | 0.3838 | 12.94 | -1.0695 | 2.1824 |
| VWAP (fixed ex-ante curve) | 3 | 91.28% | 3.9666 | -1.8214 | 8.7878 | 0.4385 | 13.74 | -1.3794 | 2.4438 |
| VWAP (train volume profile) | 3 | 80.04% | 2.6340 | -3.1754 | 7.1437 | 0.3845 | 13.02 | -1.0595 | 2.1993 |
| Participation | 3 | 95.02% | 4.6858 | 2.0810 | 6.7866 | 0.4565 | 20.53 | -1.5522 | 3.5939 |

## Uncertainty

- The 95% intervals bootstrap each fold's fills (in blocks only when serial dependence is detected) with a fixed RNG seed and 2,000 resamples; they measure fill-path sampling noise conditional on the data and model, not regime or model risk.
- Identical fill-cost paths across seeds are counted once, so the interval does not shrink when replay jitter leaves every fill unchanged.
- The family-wise lower bound is Bonferroni-adjusted over the other candidates and treats the two bootstrap standard errors as independent, which is an approximation.
- Overlap flags are reported only when the selection metric is `implementation_shortfall_bps`; otherwise the flag is not applicable.

## Code provenance

Generated by `lob-lab 0.8.0`. The `code` block in `rolling_walk_forward.json` records the package version, Python version, and platform that produced these numbers, plus the commit when `LOB_LAB_COMMIT` is set.

## Interpretation limits

- Each fold selects parameters on its own validation window, so the aggregate measures the select-then-test workflow rather than one frozen configuration.
- Test windows are disjoint, but training windows are nested: each fold trains on every earlier fold's training data, so folds are strongly dependent and later folds weigh older history more.
- Window lengths, fold count, and step are analyst choices that change the result.
- Fills use displayed top-of-book size only; fees, slippage, and latency are configuration assumptions.
- Synthetic results exercise the software and its stated assumptions. They do not establish profitability, a real-market trading edge, or any expectation about live execution.
