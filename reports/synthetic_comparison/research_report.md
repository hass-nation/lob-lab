# Execution research report

This report describes simulator output; it is not evidence of a tradable edge or future profitability.

| Strategy | Filled / target | Fill rate | Avg fill | IS (bps) | Slippage (bps) | Impact proxy (bps) | Turnover | Fees | PnL | Max drawdown |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| TWAP | 20 / 20 | 100.00% | 100.040003 | 4.00030000 | 1.0000 | -0.8998200359928014397120575885 | 2000.800060 | 0.4001600120 | -1.6002200120 | 2.3601920112 |
| VWAP (ex-ante curve) | 20.0 / 20 | 100.00% | 100.04340334 | 4.3403340000 | 1.0000 | -0.7098338988676649663978629001 | 2000.8680668 | 0.40017361336 | -1.66824041336 | 2.42022021300 |
| 10% participation | 20.0 / 20 | 100.00% | 100.022951295 | 2.29512950000 | 1.0000 | 1.099967550957246761220543994 | 2000.4590259 | 0.40009180518 | -1.25911770518 | 2.42001450090 |

## Assumptions

- Synthetic event seed: 17; 200 generated events.
- All three strategies use the same event stream, latency, taker fee, and slippage settings.
- VWAP weights are specified before the replay and do not use realized future volume.
- Aggressive orders can fill only displayed quantity at the current best ask.

## Interpretation limits

- Synthetic prices, spreads, sizes, and trades are not calibrated to a venue.
- Touch-only aggressive fills and displayed-size queue estimates simplify real execution.
- Fees, latency, and slippage are configuration assumptions, not broker quotes.
- The impact proxy uses future quotes only for ex-post analysis and is not an agent input.
- Parameters were not tuned on an independent out-of-sample dataset.

Charts and machine-readable outputs are saved alongside this report.
