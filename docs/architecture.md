# Architecture

LOB Lab separates exchange mechanics, historical observations, decisions, and
analysis so assumptions can be reviewed independently.

1. `models.py` and `engine.py` implement a deterministic local continuous
   double auction.
2. `market_data.py` turns CSV/Parquet rows into UTC `MarketEvent` objects and
   attaches a quality report. `synthetic.py` creates seeded test events.
3. `replay.py` schedules exchange events, delayed observations, order
   arrivals, cancellations, and expiries on one simulated timeline. Agents
   receive only delivered events and their own state. Its latency sampler and
   passive-queue model come from `execution_models.py`, and its optional
   pre-trade risk gate from `risk.py`; `sensitivity.py` replays the same
   strategies under several execution models.
4. `strategies.py` provides callback agents. Each strategy owns its own
   rolling state and configuration.
5. `analytics.py` calculates post-run metrics and writes human/machine-readable
   research outputs. Ex-post impact calculations do not flow back into agents.
6. `walkforward.py` fixes chronological evaluation windows, selects parameters
   on validation only, and reports held-out test results for a single split or
   several rolling folds.
7. `rl_env.py` is isolated behind optional Gymnasium dependencies.

The simulator is single-process and single-symbol per run. It aims for
readability and deterministic experiments rather than exchange throughput.
