# Rolling walk-forward evaluation report

> Synthetic results exercise the software and its stated assumptions. They do not establish profitability, a real-market trading edge, or any expectation about live execution.

## Window recipe

- Data source: seeded synthetic LOBX top-of-book/trade stream, 1200 events per seed, identical timestamps across seeds
- Start: 2026-01-02 09:30:00 UTC
- Window lengths: train 0:00:30, validation 0:00:15, test 0:00:15
- Fold step: 0:00:30 (held-out test windows never overlap)
- Folds: 3
- Seeds: 17, 23, 29
- Side and target quantity: buy 24
- Parameter selection metric: implementation_shortfall_bps (lower is better)

## Cost and latency assumptions

- Maker fee: 0 bps
- Taker fee: 2 bps
- Slippage: 1 bps plus 0 tick(s) of 0.01
- Latency (ms): market data 5, order 3, cancel 2, jitter 0..1

## Folds

| Fold | Train start | Validation start | Test window | Events tr / va / te |
|---|---|---|---|---:|
| 0 | 2026-01-02 09:30:00 | 2026-01-02 09:30:30 | 2026-01-02 09:30:45 - 2026-01-02 09:31:00 | 300 / 150 / 150 |
| 1 | 2026-01-02 09:30:30 | 2026-01-02 09:31:00 | 2026-01-02 09:31:15 - 2026-01-02 09:31:30 | 300 / 150 / 150 |
| 2 | 2026-01-02 09:31:00 | 2026-01-02 09:31:30 | 2026-01-02 09:31:45 - 2026-01-02 09:32:00 | 300 / 150 / 150 |

## Parameter selection per fold (validation segment only)

| Fold | Strategy | Selected | Validation score |
|---|---|---|---:|
| 0 | TWAP | slices=5 | 6.8590 |
| 0 | VWAP (fixed ex-ante curve) | default | 7.6835 |
| 0 | Participation | rate=0.25 | 6.5480 |
| 1 | TWAP | slices=5 | 0.3162 |
| 1 | VWAP (fixed ex-ante curve) | default | 1.9745 |
| 1 | Participation | rate=0.25 | 4.6785 |
| 2 | TWAP | slices=5 | 3.0066 |
| 2 | VWAP (fixed ex-ante curve) | default | 6.4528 |
| 2 | Participation | rate=0.25 | 5.9485 |

## Held-out test results by fold

_Each row averages that fold's seeds; test windows are disjoint across folds._

| Fold | Strategy | Filled / target | Fill rate | IS (bps) | Fees | Inventory RMS | PnL | Max drawdown |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 0 | TWAP (slices=5) | 19.73 / 24.00 | 82.22% | 7.1198 | 0.3955 | 13.06 | -1.0699 | 2.2112 |
| 0 | VWAP (fixed ex-ante curve) | 22.81 / 24.00 | 95.06% | 8.7878 | 0.4572 | 14.34 | -1.4707 | 2.5761 |
| 0 | Participation (rate=0.25) | 22.75 / 24.00 | 94.79% | 6.7866 | 0.4559 | 20.32 | -0.9913 | 3.3981 |
| 1 | TWAP (slices=5) | 18.67 / 24.00 | 77.78% | -3.1782 | 0.3736 | 12.88 | -1.7178 | 2.3876 |
| 1 | VWAP (fixed ex-ante curve) | 21.12 / 24.00 | 88.00% | -1.8214 | 0.4227 | 13.07 | -2.0435 | 2.6364 |
| 1 | Participation (rate=0.25) | 22.50 / 24.00 | 93.75% | 2.0810 | 0.4505 | 20.02 | -2.9807 | 3.9992 |
| 2 | TWAP (slices=5) | 19.13 / 24.00 | 79.72% | 4.0863 | 0.3824 | 12.87 | -0.4210 | 1.9485 |
| 2 | VWAP (fixed ex-ante curve) | 21.79 / 24.00 | 90.78% | 4.9333 | 0.4355 | 13.81 | -0.6240 | 2.1191 |
| 2 | Participation (rate=0.25) | 23.17 / 24.00 | 96.53% | 5.1896 | 0.4631 | 21.23 | -0.6846 | 3.3844 |

## Out-of-sample aggregate (3 folds x 3 seeds)

| Strategy | Folds | Fill rate | IS (bps) | IS min | IS max | Fees | Inventory RMS | PnL | Max drawdown |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| TWAP | 3 | 79.91% | 2.6760 | -3.1782 | 7.1198 | 0.3838 | 12.94 | -1.0695 | 2.1824 |
| VWAP (fixed ex-ante curve) | 3 | 91.28% | 3.9666 | -1.8214 | 8.7878 | 0.4385 | 13.74 | -1.3794 | 2.4438 |
| Participation | 3 | 95.02% | 4.6858 | 2.0810 | 6.7866 | 0.4565 | 20.53 | -1.5522 | 3.5939 |

## Interpretation limits

- Each fold selects parameters on its own validation window, so the aggregate measures the select-then-test workflow rather than one frozen configuration.
- Test windows are disjoint, but training windows overlap and share market regime; folds are not independent samples.
- Window lengths, fold count, and step are analyst choices that change the result.
- Fills use displayed top-of-book size only; fees, slippage, and latency are configuration assumptions.
- Synthetic results exercise the software and its stated assumptions. They do not establish profitability, a real-market trading edge, or any expectation about live execution.
