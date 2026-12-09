"""Tests for timestamp normalization, ingestion policies, and synthetic events."""

import csv
import sys
import types
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from lob_lab import (
    EventType,
    LoadOptions,
    MarketDataError,
    QuoteColumns,
    Side,
    SyntheticConfig,
    TradeColumns,
    generate_synthetic_events,
    load_quotes,
    load_trades,
    normalize_timestamp,
)

D = Decimal


def write_csv(path, headers, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path


def trade_row(timestamp="2026-01-02T09:30:00Z", **updates):
    row = {
        "timestamp": timestamp,
        "symbol": " aapl ",
        "price": "100.25",
        "quantity": "4",
        "side": "B",
    }
    row.update(updates)
    return row


def quote_row(timestamp="2026-01-02T09:30:00Z", **updates):
    row = {
        "timestamp": timestamp,
        "symbol": "aapl",
        "bid": "100.24",
        "ask": "100.26",
        "bid_size": "10",
        "ask_size": "12",
    }
    row.update(updates)
    return row


def test_normalizes_iso_utc_z_timestamp() -> None:
    result = normalize_timestamp("2026-01-02T09:30:00Z")
    assert result == datetime(2026, 1, 2, 9, 30, tzinfo=UTC)


def test_converts_offset_timestamp_to_utc() -> None:
    result = normalize_timestamp("2026-01-02T10:30:00+01:00")
    assert result == datetime(2026, 1, 2, 9, 30, tzinfo=UTC)


def test_naive_timestamp_defaults_to_utc() -> None:
    result = normalize_timestamp("2026-01-02 09:30:00")
    assert result.tzinfo is UTC


@pytest.mark.parametrize(
    "epoch",
    [1767346200, 1767346200000, 1767346200000000, 1767346200000000000],
)
def test_auto_detects_unix_epoch_units(epoch) -> None:
    expected = datetime(2026, 1, 2, 9, 30, tzinfo=UTC)
    assert normalize_timestamp(epoch) == expected


@pytest.mark.parametrize("value", [None, "", "not-a-timestamp", float("nan"), float("inf")])
def test_invalid_timestamps_raise(value) -> None:
    with pytest.raises(MarketDataError):
        normalize_timestamp(value)


def test_trade_loader_normalizes_aliases_decimal_fields_and_side(tmp_path) -> None:
    row = {
        "ts": "2026-01-02T09:30:00Z",
        "ticker": " msft ",
        "trade_price": "12.50",
        "qty": "3",
        "aggressor_side": "buyer",
    }
    path = write_csv(
        tmp_path / "trades.csv",
        ["ts", "ticker", "trade_price", "qty", "aggressor_side"],
        [row],
    )
    batch = load_trades(path)
    event = batch.events[0]
    assert event.event_type is EventType.TRADE
    assert event.symbol == "MSFT"
    assert event.price == D("12.50")
    assert event.quantity == D("3")
    assert event.side is Side.BUY


def test_trade_loader_accepts_explicit_column_mapping(tmp_path) -> None:
    row = {
        "when": "2026-01-02T09:30:00Z",
        "asset_code": "x",
        "px": "3",
        "amount": "2",
        "direction": "S",
    }
    path = write_csv(
        tmp_path / "mapped.csv",
        ["when", "asset_code", "px", "amount", "direction"],
        [row],
    )
    batch = load_trades(
        path,
        columns=TradeColumns("when", "asset_code", "px", "amount", "direction"),
    )
    assert batch.events[0].side is Side.SELL
    assert batch.events[0].symbol == "X"


def test_missing_required_trade_row_is_dropped_and_reported(tmp_path) -> None:
    path = write_csv(
        tmp_path / "missing.csv",
        ["timestamp", "symbol", "price", "quantity", "side"],
        [trade_row(), trade_row(timestamp="", symbol="AAPL")],
    )
    batch = load_trades(path)
    assert len(batch) == 1
    assert batch.report.rows_read == 2
    assert batch.report.missing_rows_dropped == 1
    assert batch.report.rows_accepted == 1


def test_missing_policy_can_raise_with_file_row_context(tmp_path) -> None:
    path = write_csv(
        tmp_path / "missing.csv",
        ["timestamp", "symbol", "price", "quantity"],
        [{"timestamp": "", "symbol": "A", "price": "10", "quantity": "1"}],
    )
    with pytest.raises(MarketDataError, match="row 2.*missing"):
        load_trades(path, options=LoadOptions(missing="raise"))


def test_malformed_numeric_value_raises_by_default(tmp_path) -> None:
    path = write_csv(
        tmp_path / "bad.csv",
        ["timestamp", "symbol", "price", "quantity"],
        [trade_row(price="oops")],
    )
    with pytest.raises(MarketDataError, match="price must be numeric"):
        load_trades(path)


def test_invalid_policy_can_drop_malformed_rows_and_count_them(tmp_path) -> None:
    path = write_csv(
        tmp_path / "bad.csv",
        ["timestamp", "symbol", "price", "quantity"],
        [trade_row(price="oops"), trade_row()],
    )
    batch = load_trades(path, options=LoadOptions(invalid="drop"))
    assert len(batch) == 1
    assert batch.report.invalid_rows_dropped == 1


def test_missing_trade_side_is_optional(tmp_path) -> None:
    path = write_csv(
        tmp_path / "no-side.csv",
        ["timestamp", "symbol", "price", "quantity"],
        [{"timestamp": "2026-01-02T09:30:00Z", "symbol": "X", "price": "2", "quantity": "1"}],
    )
    assert load_trades(path).events[0].side is None


def test_exact_duplicate_events_are_dropped_and_counted(tmp_path) -> None:
    row = trade_row()
    path = write_csv(tmp_path / "dupes.csv", list(row), [row, row])
    batch = load_trades(path)
    assert len(batch) == 1
    assert batch.report.duplicates_removed == 1


def test_duplicate_events_can_raise(tmp_path) -> None:
    row = trade_row()
    path = write_csv(tmp_path / "dupes.csv", list(row), [row, row])
    with pytest.raises(MarketDataError, match="duplicate event"):
        load_trades(path, options=LoadOptions(duplicates="raise"))


def test_distinct_events_with_same_timestamp_are_preserved(tmp_path) -> None:
    path = write_csv(
        tmp_path / "same-time.csv",
        ["timestamp", "symbol", "price", "quantity"],
        [trade_row(price="100"), trade_row(price="101")],
    )
    batch = load_trades(path)
    assert len(batch) == 2
    assert batch.events[0].timestamp == batch.events[1].timestamp


def test_out_of_order_rows_are_sorted_stably_and_reported(tmp_path) -> None:
    path = write_csv(
        tmp_path / "unordered.csv",
        ["timestamp", "symbol", "price", "quantity"],
        [trade_row("2026-01-02T09:30:02Z"), trade_row("2026-01-02T09:30:01Z")],
    )
    batch = load_trades(path)
    assert [event.price for event in batch.events] == [D("100.25"), D("100.25")]
    assert batch.events[0].timestamp < batch.events[1].timestamp
    assert batch.report.out_of_order_rows == 1


def test_out_of_order_policy_can_raise(tmp_path) -> None:
    path = write_csv(
        tmp_path / "unordered.csv",
        ["timestamp", "symbol", "price", "quantity"],
        [trade_row("2026-01-02T09:30:02Z"), trade_row("2026-01-02T09:30:01Z")],
    )
    with pytest.raises(MarketDataError, match="out of order"):
        load_trades(path, options=LoadOptions(out_of_order="raise"))


def test_symbol_filter_is_case_insensitive_and_reported(tmp_path) -> None:
    path = write_csv(
        tmp_path / "symbols.csv",
        ["timestamp", "symbol", "price", "quantity"],
        [trade_row(symbol="AAPL"), trade_row(symbol="MSFT")],
    )
    batch = load_trades(path, options=LoadOptions(symbol_filter="aapl"))
    assert len(batch) == 1
    assert batch.events[0].symbol == "AAPL"
    assert batch.report.symbol_rows_filtered == 1


def test_quote_loader_normalizes_best_quotes(tmp_path) -> None:
    row = quote_row()
    path = write_csv(tmp_path / "quotes.csv", list(row), [row])
    event = load_quotes(path).events[0]
    assert event.event_type is EventType.QUOTE
    assert event.bid_price == D("100.24")
    assert event.ask_price == D("100.26")
    assert event.bid_quantity == D("10")


def test_quote_loader_supports_explicit_column_mapping(tmp_path) -> None:
    row = {"t": "2026-01-02T09:30:00Z", "s": "x", "bp": "10", "ap": "11", "bq": "2", "aq": "3"}
    path = write_csv(tmp_path / "mapped.csv", list(row), [row])
    mapping = QuoteColumns("t", "s", "bp", "ap", "bq", "aq")
    assert load_quotes(path, columns=mapping).events[0].ask_price == D("11")


def test_crossed_quote_is_invalid_by_default(tmp_path) -> None:
    row = quote_row(bid="101", ask="100")
    path = write_csv(tmp_path / "crossed.csv", list(row), [row])
    with pytest.raises(MarketDataError, match="crossed quote"):
        load_quotes(path)


def test_crossed_quote_can_be_allowed_explicitly(tmp_path) -> None:
    row = quote_row(bid="101", ask="100")
    path = write_csv(tmp_path / "crossed.csv", list(row), [row])
    event = load_quotes(path, options=LoadOptions(allow_crossed_quotes=True)).events[0]
    assert event.bid_price > event.ask_price


def test_negative_quote_size_is_invalid(tmp_path) -> None:
    row = quote_row(bid_size="-1")
    path = write_csv(tmp_path / "negative.csv", list(row), [row])
    with pytest.raises(MarketDataError, match="non-negative"):
        load_quotes(path)


def test_unsupported_file_extension_raises(tmp_path) -> None:
    path = tmp_path / "data.json"
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(MarketDataError, match="CSV or Parquet"):
        load_trades(path)


def test_parquet_loader_uses_optional_pandas_reader(tmp_path, monkeypatch) -> None:
    path = tmp_path / "trades.parquet"
    path.touch()
    fake_pandas = types.ModuleType("pandas")

    class FakeFrame:
        def to_dict(self, orient):
            assert orient == "records"
            return [trade_row()]

    fake_pandas.read_parquet = lambda requested_path: FakeFrame()
    monkeypatch.setitem(sys.modules, "pandas", fake_pandas)
    assert len(load_trades(path)) == 1


def test_parquet_round_trip_with_optional_data_dependencies(tmp_path) -> None:
    pandas = pytest.importorskip("pandas")
    pytest.importorskip("pyarrow")
    path = tmp_path / "real-trades.parquet"
    frame = pandas.DataFrame(
        [
            {
                "timestamp": "2026-01-02T09:30:00Z",
                "symbol": "AAPL",
                "price": 100.25,
                "quantity": 3,
                "side": "buy",
            }
        ]
    )
    frame.to_parquet(path, index=False)
    event = load_trades(path).events[0]
    assert event.symbol == "AAPL"
    assert event.price == D("100.25")
    assert event.quantity == D("3")


def test_synthetic_generation_is_seed_reproducible() -> None:
    config = SyntheticConfig(n_events=20, seed=21)
    first = generate_synthetic_events(config)
    second = generate_synthetic_events(config)
    assert first == second


def test_synthetic_generator_alternates_quotes_and_trades() -> None:
    events = generate_synthetic_events(SyntheticConfig(n_events=6, seed=3))
    assert [event.event_type for event in events] == [
        EventType.QUOTE,
        EventType.TRADE,
        EventType.QUOTE,
        EventType.TRADE,
        EventType.QUOTE,
        EventType.TRADE,
    ]


def test_synthetic_trades_execute_at_current_displayed_touch() -> None:
    events = generate_synthetic_events(SyntheticConfig(n_events=8, seed=12))
    for quote, trade in zip(events[::2], events[1::2], strict=True):
        assert quote.event_type is EventType.QUOTE
        assert trade.event_type is EventType.TRADE
        assert trade.price == (quote.ask_price if trade.side is Side.BUY else quote.bid_price)


def test_synthetic_events_have_increasing_utc_timestamps_and_sequence() -> None:
    events = generate_synthetic_events(SyntheticConfig(n_events=10))
    assert all(a.timestamp < b.timestamp for a, b in zip(events, events[1:], strict=False))
    assert [event.sequence for event in events] == list(range(10))
    assert all(event.timestamp.utcoffset().total_seconds() == 0 for event in events)


def test_synthetic_generator_respects_tick_grid_and_positive_values() -> None:
    tick = D("0.25")
    events = generate_synthetic_events(
        SyntheticConfig(n_events=20, start_price="5", tick_size=tick, volatility_ticks=30)
    )
    for event in events:
        if event.event_type is EventType.QUOTE:
            assert event.bid_price > 0 and event.ask_price > 0
            assert event.bid_price % tick == event.ask_price % tick == 0
        else:
            assert event.price > 0 and event.quantity > 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"n_events": 0},
        {"spread_ticks": 0},
        {"volatility_ticks": -1},
        {"min_quantity": 0},
        {"min_quantity": 5, "max_quantity": 4},
        {"interval_ms": 0},
        {"start_price": "0"},
        {"start_price": "100.01", "tick_size": "0.05"},
    ],
)
def test_invalid_synthetic_config_is_rejected(kwargs) -> None:
    with pytest.raises(ValueError):
        SyntheticConfig(**kwargs)


def test_naive_synthetic_start_is_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        SyntheticConfig(start=datetime(2026, 1, 2, 9, 30))


def test_invalid_load_policy_is_rejected() -> None:
    with pytest.raises(ValueError, match="duplicates"):
        LoadOptions(duplicates="guess")


def test_market_and_model_enums_stringify_to_their_values() -> None:
    assert str(EventType.QUOTE) == "quote"
    assert f"{EventType.TRADE}" == "trade"
    assert str(Side.BUY) == "buy"
