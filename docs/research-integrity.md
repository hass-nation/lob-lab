# Research integrity and limitations

Milestone 1 provides a deterministic local matching mechanism, not a realistic
market simulator. It has no historical data, latency, market impact, adverse
selection model, stochastic queue model, or exchange-specific order rules.
Later milestones will add data replay and explicit costs, but those choices
will still be models rather than observations of guaranteed future execution.

For any strategy result, record the source and transformation of data, event
ordering, fee and slippage settings, seed, and train/validation/test split.
Strategies must only consume data available by the current simulation time.
Parameter selection on the reported test segment invalidates that segment as
an out-of-sample estimate. Synthetic data is useful for exercising software
and controlled experiments; it cannot demonstrate profitability.

This project does not connect to a broker, create credentials, route orders,
or provide financial advice. Replay fills against aggressive orders are
limited to displayed size at the current best quote; passive fills use a
displayed-size queue-ahead estimate and subsequent eligible prints. The model
does not reconstruct full depth or cancellations from top-of-book data.

The post-trade market-impact proxy is ex-post: it compares the quote midpoint
at decision time with a future midpoint after a configured horizon. It must
not be used as a signal or observation during replay. Performance from
synthetic data does not establish a trading edge. A production trading system
would require separate review of venue protocols, risk controls, failure
recovery, security, observability, compliance, and operational testing.
