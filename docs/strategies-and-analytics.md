# Baseline strategies and execution analytics

## Strategy interfaces

Every strategy implements `on_event(event, context)` and returns a sequence
of order or cancellation intents. It only receives events after the simulated
market-data delay. Its context contains the latest quote delivered so far,
account cash/inventory, and the visible event. Strategies keep any rolling
state themselves.

- **TWAP:** divides a requested quantity into equal time slices over a fixed
  interval. Missed schedule slices are submitted when the next quote arrives.
- **VWAP:** schedules quantities from a volume curve supplied before replay.
  The curve is ex-ante; it does not consult future realized volume.
- **Participation:** sizes each clip from the currently observed trade volume,
  capped by a participation rate, maximum clip, and remaining target.
- **Momentum / mean reversion:** compare the current midpoint with a rolling
  midpoint window and submit small market orders when a configured threshold
  is exceeded. These are teaching baselines, not validated signals.
- **Market making:** posts a bid and ask around the current midpoint, skews the
  quote center with inventory, cancels prior quotes on updates, and stops
  adding to a side at its inventory limit.

All market orders can fill only against displayed size at the best touch in
this top-of-book replay. Passive orders estimate quantity ahead from the
displayed same-side best size and fill from later eligible trade prints. Real
venues have richer queues and matching rules.

## Transaction-cost analysis

- **Implementation shortfall:** signed cost relative to the initial midpoint,
  including fees and marking unfilled quantity to the final midpoint.
- **Average fill price / fill rate / turnover / fees:** computed from recorded
  fills and requested target quantity.
- **Slippage:** signed fill-price difference from the displayed touch at order
  arrival.
- **Market-impact proxy:** signed midpoint change from decision midpoint to
  the first quote at least the requested horizon after a fill. This is an
  ex-post diagnostic, never an agent input.
- **Inventory risk:** root-mean-square inventory over replay equity marks.
- **PnL and drawdown:** mark-to-market equity from cash, inventory, and the
  currently available quote midpoint, including fees.

The comparison script runs all execution strategies over the same seeded
event stream and cost/latency configuration. Synthetic comparisons exercise
code and assumptions; they do not show that any strategy is profitable.
