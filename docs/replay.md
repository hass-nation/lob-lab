# Replay simulator

## Event timeline

Replay consumes one timestamp-sorted symbol stream. Exchange events update
venue-visible top-of-book state at their historical timestamps. Market-data
observations arrive after configured feed latency. The agent receives one
event and a context containing only quotes it has already received. Orders
and cancellations are scheduled after their own latency; an order uses the
latest exchange quote as of its arrival time, not the quote that the agent
will see in the future.

Latency jitter is a seeded uniform integer number of milliseconds added to
the configured base. Events with equal simulated times are processed in a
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
