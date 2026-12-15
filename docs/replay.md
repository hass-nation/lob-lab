# Replay simulator

## Event timeline

Replay consumes one timestamp-sorted symbol stream. Exchange events update
venue-visible top-of-book state at their historical timestamps. Market-data
observations arrive after configured feed latency. The agent receives one
event and a context containing only quotes it has already received. Orders
and cancellations are scheduled after their own latency; an order uses the
latest exchange quote as of its arrival time, not the quote that the agent
will see in the future.

Latency comes from `ReplayConfig.latency`, any sampler with
`sample_delay(kind, rng)`, `to_dict()` and `describe()`; see
[Latency models](#latency-models). Events with equal simulated times are processed in a
stable priority: historical exchange update, order/cancel arrival, then agent
observation. This is an explicit simulator convention for timestamp ties.

## Execution model

Aggressive orders execute against the current best touch, capped by its
displayed size. Slippage is adverse basis points plus an optional tick
adjustment. Limit orders do not execute if the modeled price would violate
their limit. IOC and market residuals cancel. GTC limit residuals rest and can
fill against later eligible public trades after a queue-ahead estimate based
on displayed size at the same best price. Expiry is checked before an event at
the same deadline. Cancellation takes effect when its configured latency
elapses.

This is not a reconstructed full-depth book. Top-of-book quotes cannot reveal
the complete order queue or how much of a trade executed at each level.

## Latency models

All randomness comes from the replay's seeded RNG, so a run is reproducible.

| Model | Delay per request | Reported as |
|---|---|---|
| `LatencyModel` (default) | fixed base per kind plus uniform integer jitter `0..jitter_ms` | the four millisecond settings |
| `EmpiricalLatency` | one measured value for that kind, drawn uniformly; microsecond resolution | count, mean, min, p50/p90/p99, max per kind, and the measurement file's path, SHA-256 and row counts |

Calibrate an empirical model from a CSV with `kind` (`market_data`, `order`,
`cancel`) and `latency_ms` columns:

```python
latency = EmpiricalLatency.from_csv("measurements/latency.csv")
config = ReplayConfig(latency=latency)
```

Rows with an unknown kind or a negative, non-numeric or non-finite latency are
rejected and counted, never coerced. Every kind needs at least one sample.
Draws are independent, so bursts of correlated slowness in the measurements are
not reproduced, and no delay outside the measured range can occur. The default
model's draws are unchanged by this interface, so existing results reproduce
exactly.

## Queue models

`ReplayConfig.queue` decides how a resting GTC order's queue position is
estimated.

- `QueueModel()` (`trades_only`, default): the original rule. Queue ahead
  starts at the displayed size at the order's price when it arrives (zero if
  that price is not the best on its side) and falls only when trades print at
  or through the price.
- `QueueModel("probabilistic", power=p)` adds three rules:
  1. An order arriving at a price that is not the visible best has an
     **unknown** queue. A print at its price cannot fill it until the level is
     first seen as the best, when queue ahead becomes the displayed size. A
     print through its price still fills it.
  2. While its price is the visible best, queue ahead never exceeds the
     displayed size.
  3. When displayed size at an unchanged best price falls by more than the
     quantity printed there since the previous quote, the rest is treated as
     cancellations. The share taken from ahead is
     `f(ahead) / (f(ahead) + f(behind))` with `f(x) = x ** p`: `p = 0` splits
     evenly, `p = 1` is proportional to quantity, and larger `p` pushes
     cancellations toward the larger side. When nothing is behind the order,
     every cancellation comes from ahead, whatever `p` is.

The probabilistic model is a parameterized assumption, not a calibrated one.
Top-of-book data cannot say where in the queue a cancellation happened, so `p`
can only be calibrated against order-level (L3) data or the strategy's own
passive fills, neither of which ships with this repository.

## Pre-trade risk limits

`ReplayConfig.risk` takes a `RiskLimits`. Every limit is optional and off by
default, so a default replay is unchanged. The gate checks each order when the
agent sends it, before order latency, as a firm's own gateway would. It uses
only what the agent could know at that moment: its account, its resting and
in-flight orders, and the latest quote delivered to it.

| Limit | Rejects an order when | Reason |
|---|---|---|
| `max_order_quantity` | its quantity exceeds the limit | `order_quantity` |
| `max_order_notional` | quantity x limit price (or, for a market order, the visible opposite touch) exceeds the limit | `order_notional` |
| `max_order_notional` | it is a market order and no touch has been delivered | `no_reference_price` |
| `max_position` | the position if it and every working order on its side filled would exceed the limit in absolute value | `position` |
| `max_orders` per `order_window_ms` | that many orders were already accepted in the trailing window | `order_rate` |
| `max_loss` | the kill switch has tripped and the order would not reduce the position | `loss_limit` |

The kill switch trips the first time the marked PnL (cash plus inventory at the
delivered midpoint, fees included) is at or below `-max_loss`. It then cancels
every working order (each cancel has cancel latency), sets
`ReplayContext.risk_halted`, and for the rest of the run accepts only orders
that, together with working orders on the same side, cannot grow or flip the
position. It is checked on every delivered event, so it trips even if the
agent sends nothing. Without a delivered midpoint, open inventory cannot be
marked and the check waits.

Cancellations are never blocked. A rejected order keeps its id (reusing it
raises) and appears in `ReplayResult.orders` with status `rejected_risk`. The
reason and details are in `ReplayResult.risk_rejections`, and the kill switch
time is `ReplayResult.risk_halted_at`. Rejected orders do not count toward the
rate limit.

Every report records the limits under `assumptions.replay.risk` and prints a
"Pre-trade risk limits" line. `python examples/risk_limits_quickstart.py`
runs a market maker with and without limits.

## Sensitivity study

`run_execution_sensitivity` replays the same strategies on the same events and
seeds under several `SensitivityScenario`s, each a latency sampler plus a
queue model, and reports every scenario next to the spread between the least
and most favourable one. `examples/run_execution_sensitivity.py` writes the
committed study in `reports/execution_sensitivity/`: a passive buyer resting
at the bid, a cancel-and-replace market maker and an aggressive TWAP control,
under fixed or empirical latency and the trades-only or probabilistic queue.

The committed study shows:

- The passive buyer's shortfall moves by about 0.4 bps between queue models:
  the visible-size cap and the unknown-queue rule matter, but the power does
  not, because the buyer joins at the back of the visible queue.
- The market maker replaces its quotes on every update. Under fixed latency
  the queue model leaves it untouched. Heavy-tailed latency changes its fills
  and raises its inventory risk by up to about 70%, and because slow cancels
  let some quotes outlive an update, the queue model then matters too.
- TWAP only sends marketable orders, so the queue model cannot affect it, and
  latency barely does.

Its empirical latency comes from a seeded **synthetic** measurement file unless
`--latency-csv` names real measurements. The file is generated under
`reports/execution_sensitivity/inputs/` (not committed), and its SHA-256 is
recorded in the report.

## Example

```python
class BuyOnce:
    def __init__(self):
        self.sent = False

    def on_event(self, event, context):
        if event.event_type.value == "quote" and not self.sent:
            self.sent = True
            return [Order("buy-1", "agent", Side.BUY, 1, OrderType.MARKET)]
        return []

result = ReplaySimulator(ReplayConfig(taker_fee_bps=2)).run(events, BuyOnce())
```

Each result records observations, orders, fills, fees, and mark-to-market
equity. Replay rejects decreasing event timestamps and mixed-symbol streams.
