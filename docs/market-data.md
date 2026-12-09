# Market data and synthetic events

## Normalized schema

The loader returns a `MarketDataBatch` containing `MarketEvent` records and a
`DataQualityReport`. Every timestamp is timezone-aware UTC; symbols are
trimmed and uppercased; prices and sizes are `Decimal`. Trade events contain a
price, positive quantity, and optional aggressor side. Quote events contain
bid/ask prices and displayed quantities. Quote sizes may be zero; prices must
be positive. Crossed quotes are rejected unless explicitly allowed.

## Loading CSV

CSV headers are case-insensitive and common aliases are recognized. Example
trade columns include `timestamp` (or `ts`), `symbol` (or `ticker`), `price`,
`quantity` (or `size`), and optional `side`. Quote inputs need time, symbol,
bid, ask, bid size, and ask size. A `TradeColumns` or `QuoteColumns` object can
map non-standard header names explicitly.

```python
from lob_lab import LoadOptions, load_trades

batch = load_trades("trades.csv", options=LoadOptions(symbol_filter="AAPL"))
print(batch.report)
for event in batch:
    print(event.timestamp, event.symbol, event.price, event.quantity, event.side)
```

Exact duplicate normalized events are dropped by default. Distinct events with
the same timestamp remain. Out-of-order rows are sorted stably by timestamp
and source row order; the report records how many input rows were out of
order. Missing required values are dropped and counted by default; malformed
values raise with file and row context. Both policies are configurable.

Numeric epochs are auto-detected by magnitude as seconds, milliseconds,
microseconds, or nanoseconds. When the source unit is known, set
`LoadOptions(epoch_unit="ms")` (or `s`, `us`, `ns`) to remove ambiguity.
Naive timestamps are assumed UTC by default; provide another aware timezone in
`LoadOptions(naive_timezone=...)` if the source documents local wall-clock
times. Daylight-saving ambiguity should be resolved before ingestion.

## Parquet

Parquet paths (`.parquet` and `.pq`) use `pandas.read_parquet`. Install the
optional extra with `python -m pip install -e ".[data]"`; PyArrow is included
as the default engine. CSV and synthetic generation have no third-party data
dependencies.

## Evaluation datasets and provenance

`load_dataset` combines a quote file with an optional trade file, applies the
same `LoadOptions` to both, and returns a `MarketDataset` with a merged,
time-ordered stream and a `DatasetProvenance` record:

```python
from lob_lab import load_dataset

dataset = load_dataset("quotes.csv", "trades.csv", symbol="AAPL")
print(dataset.provenance.to_dict())
result = run_walk_forward(config, families, dataset.event_source())
```

The provenance record holds the path as supplied (so relative paths keep
reports portable), format, SHA-256 and byte size, rows read and accepted, and
the loader's quality counters for each file, plus the symbol, event count, first
and last timestamp, normalization policies, column mapping, and a SHA-256 of the
normalized stream. Walk-forward configs accept `provenance=` so the JSON and
Markdown outputs carry this audit trail.

The stream hash is SHA-256 over one line per event, each line ending in a
newline. A line joins the event fields with `|` in this order: timestamp
(ISO-8601), symbol, event type, price, quantity, side, bid price, ask price, bid
quantity, ask quantity, sequence. Enum fields contribute their value, a missing
side contributes an empty field, and other missing fields contribute `None`.
The layout is pinned by a test, so changing it changes every recorded hash. See
[walk-forward.md](walk-forward.md#running-on-recorded-data) for the evaluation
side.

## Synthetic stream

`generate_synthetic_events(SyntheticConfig(...))` uses a local `random.Random`
instance and a fixed seed. It alternates quote observations and trades. Mid
price moves as a bounded random walk on the tick grid, spread is fixed in
ticks, and each trade executes at the displayed ask for a buy aggressor or
displayed bid for a sell aggressor. Every generated event has an increasing
UTC timestamp and stable source sequence.

This process is useful for tests, demos, and exercising downstream code. It is
not calibrated to real market distributions and cannot support claims about
trading performance.
