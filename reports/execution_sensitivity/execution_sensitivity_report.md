# Execution-model sensitivity report

> Synthetic results exercise the software and its stated assumptions. They do not establish profitability, a real-market trading edge, or any expectation about live execution.

Every row replays the same strategy on the same events and seeds; only the latency sampler and the passive-queue model change. The spread table shows how far each metric moves between the least and most favourable scenario.

## Inputs

- Data source: seeded synthetic LOBX top-of-book/trade stream, 1200 events per seed, 10 ms apart, volatility 1 tick
- Seeds: 17, 23, 29
- Costs: maker fee 0 bps, taker fee 2 bps, slippage 1 bps plus 0 tick(s) of 0.01

## Scenarios

| Scenario | Latency | Passive queue |
|---|---|---|
| fixed / trades-only (default) | market data 5, order 3, cancel 2, jitter 0..1 (ms) | trades only (queue ahead falls only when trades print at the order's price) |
| fixed / prob p=0 | market data 5, order 3, cancel 2, jitter 0..1 (ms) | probabilistic, power 0 (unexplained size drops are cancellations, split between ahead and behind) |
| fixed / prob p=1 | market data 5, order 3, cancel 2, jitter 0..1 (ms) | probabilistic, power 1 (unexplained size drops are cancellations, split between ahead and behind) |
| fixed / prob p=2 | market data 5, order 3, cancel 2, jitter 0..1 (ms) | probabilistic, power 2 (unexplained size drops are cancellations, split between ahead and behind) |
| empirical / trades-only | empirical, market data p50 5.13 / p99 36.58 (n=500), order p50 3.12 / p99 29.65 (n=500), cancel p50 1.96 / p99 9.44 (n=500); calibrated from `reports/execution_sensitivity/inputs/latency_samples.csv` (sha256 7ba8064e648c) | trades only (queue ahead falls only when trades print at the order's price) |
| empirical / prob p=1 | empirical, market data p50 5.13 / p99 36.58 (n=500), order p50 3.12 / p99 29.65 (n=500), cancel p50 1.96 / p99 9.44 (n=500); calibrated from `reports/execution_sensitivity/inputs/latency_samples.csv` (sha256 7ba8064e648c) | probabilistic, power 1 (unexplained size drops are cancellations, split between ahead and behind) |

## Passive buyer (rests at bid)

_Means across seeds._

| Scenario | Fills | Maker qty | Taker qty | PnL | Max drawdown | Inventory RMS | Fees | Fill rate | IS (bps) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fixed / trades-only (default) | 14.33 | 24.00 | 0.00 | -3.6500 | 6.5233 | 22.65 | 0.0000 | 100.00% | -0.12 |
| fixed / prob p=0 | 14.00 | 24.00 | 0.00 | -3.7467 | 6.6500 | 22.84 | 0.0000 | 100.00% | 0.28 |
| fixed / prob p=1 | 14.00 | 24.00 | 0.00 | -3.7467 | 6.6500 | 22.84 | 0.0000 | 100.00% | 0.28 |
| fixed / prob p=2 | 14.00 | 24.00 | 0.00 | -3.7467 | 6.6500 | 22.84 | 0.0000 | 100.00% | 0.28 |
| empirical / trades-only | 13.67 | 24.00 | 0.00 | -3.6533 | 6.5233 | 22.60 | 0.0000 | 100.00% | -0.11 |
| empirical / prob p=1 | 13.67 | 24.00 | 0.00 | -3.7433 | 6.6433 | 22.81 | 0.0000 | 100.00% | 0.26 |

| Metric | Low | Scenario | High | Scenario | Range |
|---|---:|---|---:|---|---:|
| Fills | 13.67 | empirical / trades-only | 14.33 | fixed / trades-only (default) | 0.67 |
| Maker qty | 24.00 | fixed / trades-only (default) | 24.00 | fixed / trades-only (default) | 0.00 |
| Taker qty | 0.00 | fixed / trades-only (default) | 0.00 | fixed / trades-only (default) | 0.00 |
| PnL | -3.7467 | fixed / prob p=0 | -3.6500 | fixed / trades-only (default) | 0.0967 |
| Max drawdown | 6.5233 | fixed / trades-only (default) | 6.6500 | fixed / prob p=0 | 0.1267 |
| Inventory RMS | 22.60 | empirical / trades-only | 22.84 | fixed / prob p=0 | 0.24 |
| Fees | 0.0000 | fixed / trades-only (default) | 0.0000 | fixed / trades-only (default) | 0.0000 |
| Fill rate | 100.00% | fixed / trades-only (default) | 100.00% | fixed / trades-only (default) | 0.00% |
| IS (bps) | -0.12 | fixed / trades-only (default) | 0.28 | fixed / prob p=0 | 0.40 |

## Market making (cancel-replace)

_Means across seeds._

| Scenario | Fills | Maker qty | Taker qty | PnL | Max drawdown | Inventory RMS | Fees |
|---|---:|---:|---:|---:|---:|---:|---:|
| fixed / trades-only (default) | 130.33 | 130.33 | 0.00 | 1.2667 | 0.0800 | 0.82 | 0.0000 |
| fixed / prob p=0 | 130.33 | 130.33 | 0.00 | 1.2667 | 0.0800 | 0.82 | 0.0000 |
| fixed / prob p=1 | 130.33 | 130.33 | 0.00 | 1.2667 | 0.0800 | 0.82 | 0.0000 |
| fixed / prob p=2 | 130.33 | 130.33 | 0.00 | 1.2667 | 0.0800 | 0.82 | 0.0000 |
| empirical / trades-only | 149.00 | 149.00 | 0.00 | 1.3200 | 0.2300 | 1.40 | 0.0000 |
| empirical / prob p=1 | 142.00 | 142.00 | 0.00 | 1.3433 | 0.1633 | 1.06 | 0.0000 |

| Metric | Low | Scenario | High | Scenario | Range |
|---|---:|---|---:|---|---:|
| Fills | 130.33 | fixed / trades-only (default) | 149.00 | empirical / trades-only | 18.67 |
| Maker qty | 130.33 | fixed / trades-only (default) | 149.00 | empirical / trades-only | 18.67 |
| Taker qty | 0.00 | fixed / trades-only (default) | 0.00 | fixed / trades-only (default) | 0.00 |
| PnL | 1.2667 | fixed / trades-only (default) | 1.3433 | empirical / prob p=1 | 0.0767 |
| Max drawdown | 0.0800 | fixed / trades-only (default) | 0.2300 | empirical / trades-only | 0.1500 |
| Inventory RMS | 0.82 | fixed / trades-only (default) | 1.40 | empirical / trades-only | 0.58 |
| Fees | 0.0000 | fixed / trades-only (default) | 0.0000 | fixed / trades-only (default) | 0.0000 |

## TWAP buy (aggressive)

_Means across seeds._

| Scenario | Fills | Maker qty | Taker qty | PnL | Max drawdown | Inventory RMS | Fees | Fill rate | IS (bps) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fixed / trades-only (default) | 10.00 | 0.00 | 22.67 | -3.0537 | 4.5857 | 13.97 | 0.4532 | 94.44% | -2.61 |
| fixed / prob p=0 | 10.00 | 0.00 | 22.67 | -3.0537 | 4.5857 | 13.97 | 0.4532 | 94.44% | -2.61 |
| fixed / prob p=1 | 10.00 | 0.00 | 22.67 | -3.0537 | 4.5857 | 13.97 | 0.4532 | 94.44% | -2.61 |
| fixed / prob p=2 | 10.00 | 0.00 | 22.67 | -3.0537 | 4.5857 | 13.97 | 0.4532 | 94.44% | -2.61 |
| empirical / trades-only | 10.00 | 0.00 | 22.67 | -3.0617 | 4.5937 | 13.96 | 0.4532 | 94.44% | -2.58 |
| empirical / prob p=1 | 10.00 | 0.00 | 22.67 | -3.0617 | 4.5937 | 13.96 | 0.4532 | 94.44% | -2.58 |

| Metric | Low | Scenario | High | Scenario | Range |
|---|---:|---|---:|---|---:|
| Fills | 10.00 | fixed / trades-only (default) | 10.00 | fixed / trades-only (default) | 0.00 |
| Maker qty | 0.00 | fixed / trades-only (default) | 0.00 | fixed / trades-only (default) | 0.00 |
| Taker qty | 22.67 | fixed / trades-only (default) | 22.67 | fixed / trades-only (default) | 0.00 |
| PnL | -3.0617 | empirical / trades-only | -3.0537 | fixed / trades-only (default) | 0.0080 |
| Max drawdown | 4.5857 | fixed / trades-only (default) | 4.5937 | empirical / trades-only | 0.0080 |
| Inventory RMS | 13.96 | empirical / trades-only | 13.97 | fixed / trades-only (default) | 0.00 |
| Fees | 0.4532 | fixed / trades-only (default) | 0.4532 | empirical / trades-only | 0.0000 |
| Fill rate | 94.44% | fixed / trades-only (default) | 94.44% | fixed / trades-only (default) | 0.00% |
| IS (bps) | -2.61 | fixed / trades-only (default) | -2.58 | empirical / trades-only | 0.03 |

## Notes

- Empirical latency: SYNTHETIC latency measurements (500 per kind, seeded log-normal with a 2% x10 tail), not venue data.
- The synthetic stream redraws displayed sizes on every quote, so it has many unexplained size drops; the probabilistic queue reacts to all of them. Real books change size less erratically.
- The queue power barely matters on this stream: the passive buyer joins at the back of the displayed queue, so almost nothing is behind it and a cancellation is attributed wholly to the queue ahead at any power. The difference from trades-only comes from the visible-size cap and the unknown-queue rule.
- The market maker cancels and replaces on every quote, so under fixed latency its queue position never outlives one quote and the queue model cannot move it. With heavy-tailed latency, slow cancels let some quotes rest longer, and the queue model starts to matter.
- TWAP sends marketable orders only, so the queue model cannot affect it; it is the control row for the queue dimension.

## Interpretation limits

- The probabilistic queue model is a parameterized assumption. Its power is not calibrated here: that needs order-level (L3) data or the strategy's own passive fills.
- Empirical latency resamples measured delays independently; it does not reproduce bursts of correlated slowness or delays outside the measured range.
- Top-of-book replay with displayed-size fills; no full depth or venue rules.
- Synthetic results exercise the software and its stated assumptions. They do not establish profitability, a real-market trading edge, or any expectation about live execution.

## Code provenance

Generated by `lob-lab 0.8.0`. The `code` block in `execution_sensitivity.json` records the package version, Python version, and platform, plus the commit when `LOB_LAB_COMMIT` is set.
