"""Tests for recorded-dataset loading and provenance integration."""

import csv
import hashlib
import json
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from lob_lab import (
    DatasetProvenance,
    EventType,
    LoadOptions,
    QuoteColumns,
    ReplayAgent,
    ReplayConfig,
    RollingSpec,
    RollingWalkForwardConfig,
    Segment,
    Side,
    StrategyFamily,
    TWAPConfig,
    TWAPStrategy,
    WalkForwardConfig,
    WalkForwardSplit,
    datasets,
    load_dataset,
    run_rolling_walk_forward,
    run_walk_forward,
    write_rolling_walk_forward_report,
    write_walk_forward_report,
)
from lob_lab.report_schema import SCHEMA_VERSION

D = Decimal
T0 = datetime(2026, 1, 2, 9, 30, tzinfo=UTC)
QUOTE_HEADER = ("timestamp", "symbol", "bid_price", "ask_price", "bid_quantity", "ask_quantity")
TRADE_HEADER = ("timestamp", "symbol", "price", "quantity", "side")
ROOT = Path(__file__).resolve().parent.parent
KIND_DEFS = {
    "walk_forward_evaluation": "walkForward",
    "rolling_walk_forward_evaluation": "rollingWalkForward",
    "experiment_comparison": "experimentComparison",
}


def assert_matches_report_schema(document: dict[str, object]) -> None:
    """Validate one writer's document against its published schema branch."""
    schema = json.loads(
        (ROOT / "schemas" / "report.schema.json").read_text(encoding="utf-8")
    )
    branch = {
        "$schema": schema["$schema"],
        "$defs": schema["$defs"],
        "$ref": f"#/$defs/{KIND_DEFS[document['kind']]}",
    }
    validator = Draft202012Validator(branch, format_checker=FormatChecker())
    errors = list(validator.iter_errors(document))
    assert not errors, [error.message for error in errors]


def write_csv(path: Path, header, rows) -> Path:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def quote_rows(count=20, *, symbol="AAPL", start_ms=0, step_ms=200):
    rows = []
    for index in range(count):
        timestamp = T0 + timedelta(milliseconds=start_ms + index * step_ms)
        base = D("100") + index
        rows.append(
            (
                timestamp.isoformat(),
                symbol,
                str(base - 1),
                str(base + 1),
                "5",
                "5",
            )
        )
    return rows


def trade_rows(count=20, *, symbol="AAPL", start_ms=100, step_ms=200):
    rows = []
    for index in range(count):
        timestamp = T0 + timedelta(milliseconds=start_ms + index * step_ms)
        price = D("100") + index
        rows.append(
            (timestamp.isoformat(), symbol, str(price), "2", "buy" if index % 2 == 0 else "sell")
        )
    return rows


def make_dataset(tmp_path, **kwargs):
    quotes = write_csv(tmp_path / "quotes.csv", QUOTE_HEADER, quote_rows(**kwargs))
    trades = write_csv(tmp_path / "trades.csv", TRADE_HEADER, trade_rows(**kwargs))
    return load_dataset(quotes, trades)


def twap_family(target: str = "5") -> StrategyFamily:
    def factory(segment: Segment, parameters: dict, seed: int) -> ReplayAgent:
        return TWAPStrategy(
            TWAPConfig(
                Side.BUY,
                D(target),
                segment.start,
                segment.end,
                slices=int(parameters.get("slices", 2)),
            )
        )

    return StrategyFamily(name="TWAP", factory=factory)


# --------------------------------------------------------------------------
# Loading and ordering
# --------------------------------------------------------------------------


def test_dataset_merges_quotes_and_trades_in_time_order(tmp_path):
    dataset = make_dataset(tmp_path)
    timestamps = [event.timestamp for event in dataset.events]
    assert timestamps == sorted(timestamps)
    assert len(dataset.events) == 40
    assert len(dataset) == 40
    assert {event.event_type for event in dataset.events} == {EventType.QUOTE, EventType.TRADE}


def test_quote_precedes_trade_at_the_same_timestamp(tmp_path):
    quotes = write_csv(tmp_path / "quotes.csv", QUOTE_HEADER, quote_rows(count=1, start_ms=0))
    trades = write_csv(tmp_path / "trades.csv", TRADE_HEADER, trade_rows(count=1, start_ms=0))
    dataset = load_dataset(quotes, trades)
    assert [event.event_type for event in dataset.events] == [
        EventType.QUOTE,
        EventType.TRADE,
    ]


def test_quotes_only_dataset_is_allowed_with_a_note(tmp_path):
    quotes = write_csv(tmp_path / "quotes.csv", QUOTE_HEADER, quote_rows())
    dataset = load_dataset(quotes)
    assert all(event.event_type is EventType.QUOTE for event in dataset.events)
    assert any("No trade file" in note for note in dataset.provenance.notes)


def test_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_dataset(tmp_path / "absent.csv")


def test_parquet_inputs_are_loaded_and_hashed(tmp_path):
    pd = pytest.importorskip("pandas")
    pytest.importorskip("pyarrow")
    quotes_path = tmp_path / "quotes.parquet"
    trades_path = tmp_path / "trades.parquet"
    pd.DataFrame(quote_rows(), columns=list(QUOTE_HEADER)).to_parquet(
        quotes_path, index=False
    )
    pd.DataFrame(trade_rows(), columns=list(TRADE_HEADER)).to_parquet(
        trades_path, index=False
    )
    dataset = load_dataset(quotes_path, trades_path)
    assert dataset.provenance.event_count == 40
    assert dataset.provenance.files[0].format == "parquet"
    assert dataset.provenance.files[0].sha256 == hashlib.sha256(
        quotes_path.read_bytes()
    ).hexdigest()
    assert dataset.provenance.events_sha256



# --------------------------------------------------------------------------
# Provenance content
# --------------------------------------------------------------------------


def test_provenance_records_hashes_sizes_and_counts(tmp_path):
    quotes = write_csv(tmp_path / "quotes.csv", QUOTE_HEADER, quote_rows())
    trades = write_csv(tmp_path / "trades.csv", TRADE_HEADER, trade_rows())
    dataset = load_dataset(quotes, trades, notes=("from unit test",))

    raw = quotes.read_bytes()
    quote_file = dataset.provenance.files[0]
    assert quote_file.role == "quotes"
    assert quote_file.sha256 == hashlib.sha256(raw).hexdigest()
    assert quote_file.size_bytes == len(raw)
    assert quote_file.format == "csv"
    assert quote_file.rows_read == 20
    assert quote_file.rows_accepted == 20
    assert dataset.provenance.event_count == 40
    assert dataset.provenance.symbol == "AAPL"
    assert dataset.provenance.first_timestamp == T0
    assert dataset.provenance.last_timestamp == T0 + timedelta(milliseconds=3900)
    assert len(dataset.provenance.events_sha256) == 64
    assert "from unit test" in dataset.provenance.notes


def test_provenance_is_stable_and_content_sensitive(tmp_path):
    first = make_dataset(tmp_path)
    second = make_dataset(tmp_path)
    assert first.provenance == second.provenance

    changed = write_csv(tmp_path / "trades.csv", TRADE_HEADER, trade_rows(count=19))
    mutated = load_dataset(tmp_path / "quotes.csv", changed)
    assert mutated.provenance.events_sha256 != first.provenance.events_sha256
    assert mutated.provenance.files[1].sha256 != first.provenance.files[1].sha256


def test_provenance_hash_is_stable_for_a_fixed_stream(tmp_path):
    # Pins the field serialization behind published provenance hashes: changing
    # it silently invalidates hashes recorded outside this repository.
    dataset = make_dataset(tmp_path)
    assert dataset.provenance.events_sha256 == (
        "6448d66a2f4a27af6361d0c2908c5757146ff8b7d918cfc9ce7ae7c9c8f4bc0b"
    )


def test_provenance_hash_covers_every_market_event_field():
    hashed = set(datasets._HASH_FIELDS)
    assert hashed == {field.name for field in fields(datasets.MarketEvent)}


def test_provenance_records_load_options_and_column_mapping(tmp_path):
    quotes = write_csv(tmp_path / "quotes.csv", QUOTE_HEADER, quote_rows())
    trades = write_csv(tmp_path / "trades.csv", TRADE_HEADER, trade_rows())
    dataset = load_dataset(
        quotes,
        trades,
        options=LoadOptions(epoch_unit="ms", duplicates="keep"),
        quote_columns=QuoteColumns(bid_price="bid_price"),
    )
    options = dataset.provenance.load_options
    assert options["epoch_unit"] == "ms"
    assert options["duplicates"] == "keep"
    assert options["missing"] == "drop"
    assert dict(dict(dataset.provenance.column_mapping)["quotes"])["bid_price"] == "bid_price"


def test_quality_counters_are_recorded(tmp_path):
    rows = trade_rows()
    rows.append(rows[0])
    trades = write_csv(tmp_path / "trades.csv", TRADE_HEADER, rows)
    quotes = write_csv(tmp_path / "quotes.csv", QUOTE_HEADER, quote_rows())
    dataset = load_dataset(quotes, trades)
    trade_file = dataset.provenance.files[1]
    assert trade_file.duplicates_removed == 1
    assert trade_file.rows_read == 21
    assert trade_file.rows_accepted == 20


def test_relative_paths_are_recorded_as_supplied(tmp_path, monkeypatch):
    write_csv(tmp_path / "quotes.csv", QUOTE_HEADER, quote_rows())
    write_csv(tmp_path / "trades.csv", TRADE_HEADER, trade_rows())
    monkeypatch.chdir(tmp_path)
    dataset = load_dataset("quotes.csv", "trades.csv")
    assert [item.path for item in dataset.provenance.files] == ["quotes.csv", "trades.csv"]


# --------------------------------------------------------------------------
# Symbol handling
# --------------------------------------------------------------------------


def test_multiple_symbols_are_rejected_without_a_filter(tmp_path):
    rows = quote_rows(count=5) + quote_rows(count=5, symbol="MSFT")
    quotes = write_csv(tmp_path / "quotes.csv", QUOTE_HEADER, rows)
    with pytest.raises(ValueError, match="multiple symbols"):
        load_dataset(quotes)


def test_symbol_argument_filters_both_files(tmp_path):
    quote_data = quote_rows(count=5) + quote_rows(count=5, symbol="MSFT")
    trade_data = trade_rows(count=5) + trade_rows(count=5, symbol="MSFT")
    quotes = write_csv(tmp_path / "quotes.csv", QUOTE_HEADER, quote_data)
    trades = write_csv(tmp_path / "trades.csv", TRADE_HEADER, trade_data)
    dataset = load_dataset(quotes, trades, symbol="msft")
    assert dataset.provenance.symbol == "MSFT"
    assert {event.symbol for event in dataset.events} == {"MSFT"}
    assert dataset.provenance.files[0].symbol_rows_filtered == 5


def test_dataset_without_quotes_is_rejected(tmp_path):
    trades = write_csv(tmp_path / "trades.csv", TRADE_HEADER, trade_rows())
    quotes = write_csv(tmp_path / "quotes.csv", QUOTE_HEADER, [])
    with pytest.raises(ValueError, match="at least one quote"):
        load_dataset(quotes, trades)


# --------------------------------------------------------------------------
# Event source semantics
# --------------------------------------------------------------------------


def test_event_source_is_identical_for_every_seed(tmp_path):
    dataset = make_dataset(tmp_path)
    source = dataset.event_source()
    assert source(1) == dataset.events
    assert source(1) == source(99)


# --------------------------------------------------------------------------
# Report integration
# --------------------------------------------------------------------------


def test_walk_forward_output_records_provenance(tmp_path):
    dataset = make_dataset(tmp_path)
    split = WalkForwardSplit(
        train=Segment(T0, T0 + timedelta(seconds=2)),
        validation=Segment(T0 + timedelta(seconds=2), T0 + timedelta(seconds=3)),
        test=Segment(T0 + timedelta(seconds=3), T0 + timedelta(seconds=4)),
    )
    config = WalkForwardConfig(
        split=split,
        side=Side.BUY,
        target_quantity=D("5"),
        seeds=(7,),
        replay=ReplayConfig(taker_fee_bps="1"),
        data_source="recorded AAPL test sample",
        provenance=dataset.provenance,
    )
    result = run_walk_forward(config, (twap_family(),), dataset.event_source())
    payload = result.to_dict()
    provenance = payload["provenance"]
    assert provenance["symbol"] == "AAPL"
    assert provenance["event_count"] == 40
    assert len(provenance["files"]) == 2
    assert provenance["files"][0]["sha256"] == dataset.provenance.files[0].sha256
    assert provenance["events_sha256"] == dataset.provenance.events_sha256
    # ``make_dataset`` loads without ``symbol=``, so the recorded filter is None.
    assert payload["schema_version"] == SCHEMA_VERSION
    assert provenance["load_options"]["symbol_filter"] is None
    assert_matches_report_schema(payload)

    report = write_walk_forward_report(result, tmp_path / "out").read_text(encoding="utf-8")
    assert "## Data provenance" in report
    assert "Event stream SHA-256" in report
    assert "quotes.csv" in report
    assert "Recorded events are identical for every seed" in report


def test_rolling_output_records_provenance(tmp_path):
    dataset = make_dataset(tmp_path)
    spec = RollingSpec(
        start=T0,
        train=timedelta(seconds=1),
        validation=timedelta(milliseconds=500),
        test=timedelta(milliseconds=500),
        folds=2,
    )
    config = RollingWalkForwardConfig(
        spec=spec,
        side=Side.BUY,
        target_quantity=D("5"),
        seeds=(7, 11),
        replay=ReplayConfig(taker_fee_bps="1"),
        data_source="recorded AAPL test sample",
        provenance=dataset.provenance,
    )
    result = run_rolling_walk_forward(config, (twap_family(),), dataset.event_source())
    payload = result.to_dict()
    assert payload["provenance"]["symbol"] == "AAPL"
    # Provenance must survive the per-fold config rebuild.
    assert result.folds[0].result.config.provenance == dataset.provenance

    report = write_rolling_walk_forward_report(result, tmp_path / "out").read_text(
        encoding="utf-8"
    )
    assert "## Data provenance" in report
    assert "quotes.csv" in report


def test_json_serializes_provenance(tmp_path):
    dataset = make_dataset(tmp_path)
    text = json.dumps(dataset.provenance.to_dict())
    assert "AAPL" in text
    assert dataset.provenance.events_sha256 in text


def test_invalid_provenance_value_is_rejected(tmp_path):
    split = WalkForwardSplit(
        train=Segment(T0, T0 + timedelta(seconds=1)),
        validation=Segment(T0 + timedelta(seconds=1), T0 + timedelta(seconds=2)),
        test=Segment(T0 + timedelta(seconds=2), T0 + timedelta(seconds=3)),
    )
    with pytest.raises(ValueError, match="DatasetProvenance"):
        WalkForwardConfig(
            split=split,
            side=Side.BUY,
            target_quantity=1,
            provenance="not a provenance",
        )


def test_dataset_run_is_reproducible(tmp_path):
    dataset = make_dataset(tmp_path)
    spec = RollingSpec(
        start=T0,
        train=timedelta(seconds=1),
        validation=timedelta(milliseconds=500),
        test=timedelta(milliseconds=500),
        folds=2,
    )

    def build():
        return run_rolling_walk_forward(
            RollingWalkForwardConfig(
                spec=spec,
                side=Side.BUY,
                target_quantity=D("5"),
                seeds=(7,),
                replay=ReplayConfig(taker_fee_bps="1"),
                data_source="recorded AAPL test sample",
                provenance=dataset.provenance,
            ),
            (twap_family(),),
            dataset.event_source(),
        )

    assert build().to_dict() == build().to_dict()
    assert isinstance(dataset.provenance, DatasetProvenance)
