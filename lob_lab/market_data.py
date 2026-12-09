"""Normalized market-event models and CSV/Parquet loaders.

CSV support uses the standard library. Parquet support is optional and uses
Pandas with a Parquet engine such as PyArrow (install ``lob-lab[data]``).
"""

from __future__ import annotations

import csv
import math
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from .models import Side, as_decimal


class MarketDataError(ValueError):
    """Raised when a market-data file cannot be normalized safely."""


class EventType(StrEnum):
    """Normalized record type."""

    TRADE = "trade"
    QUOTE = "quote"


@dataclass(frozen=True, slots=True)
class MarketEvent:
    """One normalized trade print or top-of-book quote observation.

    Timestamps are normalized to UTC. A trade's ``side`` is the aggressor
    side when the source provides it; quote fields are present only for quote
    events. ``sequence`` retains source row order for deterministic ties.
    """

    timestamp: datetime
    symbol: str
    event_type: EventType
    price: Decimal | None = None
    quantity: Decimal | None = None
    side: Side | None = None
    bid_price: Decimal | None = None
    ask_price: Decimal | None = None
    bid_quantity: Decimal | None = None
    ask_quantity: Decimal | None = None
    sequence: int = field(default=0, compare=False)

    def __post_init__(self) -> None:
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            raise ValueError("MarketEvent timestamp must be timezone-aware")
        object.__setattr__(self, "timestamp", self.timestamp.astimezone(UTC))
        normalized_symbol = self.symbol.strip().upper()
        if not normalized_symbol:
            raise ValueError("MarketEvent symbol must be non-empty")
        object.__setattr__(self, "symbol", normalized_symbol)
        object.__setattr__(self, "event_type", EventType(self.event_type))
        if self.event_type is EventType.TRADE:
            if self.price is None or self.quantity is None:
                raise ValueError("trade events require price and quantity")
            price = as_decimal(self.price, name="price")
            quantity = as_decimal(self.quantity, name="quantity")
            if price <= 0 or quantity <= 0:
                raise ValueError("trade price and quantity must be positive")
            object.__setattr__(self, "price", price)
            object.__setattr__(self, "quantity", quantity)
            if self.side is not None:
                object.__setattr__(self, "side", Side(self.side))
        else:
            required = (self.bid_price, self.ask_price, self.bid_quantity, self.ask_quantity)
            if any(value is None for value in required):
                raise ValueError("quote events require bid/ask prices and quantities")
            bid = as_decimal(self.bid_price, name="bid_price")
            ask = as_decimal(self.ask_price, name="ask_price")
            bid_qty = as_decimal(self.bid_quantity, name="bid_quantity")
            ask_qty = as_decimal(self.ask_quantity, name="ask_quantity")
            if bid <= 0 or ask <= 0 or bid_qty < 0 or ask_qty < 0:
                raise ValueError("quote prices must be positive and sizes non-negative")
            object.__setattr__(self, "bid_price", bid)
            object.__setattr__(self, "ask_price", ask)
            object.__setattr__(self, "bid_quantity", bid_qty)
            object.__setattr__(self, "ask_quantity", ask_qty)


@dataclass(frozen=True, slots=True)
class DataQualityReport:
    """Counts that make normalization and cleanup visible to the caller."""

    rows_read: int = 0
    rows_accepted: int = 0
    missing_rows_dropped: int = 0
    invalid_rows_dropped: int = 0
    duplicates_removed: int = 0
    out_of_order_rows: int = 0
    symbol_rows_filtered: int = 0


@dataclass(frozen=True, slots=True)
class MarketDataBatch:
    """Events and an audit summary returned by a loader."""

    events: tuple[MarketEvent, ...]
    report: DataQualityReport

    def __iter__(self) -> Iterator[MarketEvent]:
        return iter(self.events)

    def __len__(self) -> int:
        return len(self.events)


@dataclass(frozen=True, slots=True)
class LoadOptions:
    """Policies for incomplete, duplicated, or unordered input data."""

    missing: Literal["drop", "raise"] = "drop"
    invalid: Literal["drop", "raise"] = "raise"
    duplicates: Literal["drop", "keep", "raise"] = "drop"
    out_of_order: Literal["sort", "raise"] = "sort"
    naive_timezone: tzinfo = UTC
    epoch_unit: Literal["auto", "s", "ms", "us", "ns"] = "auto"
    symbol_filter: str | None = None
    allow_crossed_quotes: bool = False

    def __post_init__(self) -> None:
        if self.missing not in {"drop", "raise"}:
            raise ValueError("missing must be 'drop' or 'raise'")
        if self.invalid not in {"drop", "raise"}:
            raise ValueError("invalid must be 'drop' or 'raise'")
        if self.duplicates not in {"drop", "keep", "raise"}:
            raise ValueError("duplicates must be 'drop', 'keep', or 'raise'")
        if self.out_of_order not in {"sort", "raise"}:
            raise ValueError("out_of_order must be 'sort' or 'raise'")
        if self.epoch_unit not in {"auto", "s", "ms", "us", "ns"}:
            raise ValueError("epoch_unit must be 'auto', 's', 'ms', 'us', or 'ns'")
        if self.naive_timezone is None or self.naive_timezone.utcoffset(datetime.now()) is None:
            raise ValueError("naive_timezone must be timezone-aware")


@dataclass(frozen=True, slots=True)
class TradeColumns:
    """Optional explicit source column names for trade data."""

    timestamp: str | None = None
    symbol: str | None = None
    price: str | None = None
    quantity: str | None = None
    side: str | None = None


@dataclass(frozen=True, slots=True)
class QuoteColumns:
    """Optional explicit source column names for quote data."""

    timestamp: str | None = None
    symbol: str | None = None
    bid_price: str | None = None
    ask_price: str | None = None
    bid_quantity: str | None = None
    ask_quantity: str | None = None


_ALIASES: dict[str, tuple[str, ...]] = {
    "timestamp": ("timestamp", "time", "ts", "datetime", "event_time"),
    "symbol": ("symbol", "ticker", "instrument", "asset"),
    "price": ("price", "trade_price", "last_price"),
    "quantity": ("quantity", "qty", "size", "volume", "trade_size"),
    "side": ("side", "aggressor_side", "trade_side", "direction"),
    "bid_price": ("bid_price", "bid", "best_bid"),
    "ask_price": ("ask_price", "ask", "best_ask"),
    "bid_quantity": ("bid_quantity", "bid_size", "bid_qty", "bidsize"),
    "ask_quantity": ("ask_quantity", "ask_size", "ask_qty", "asksize"),
}


def normalize_timestamp(
    value: Any,
    *,
    naive_timezone: tzinfo = UTC,
    epoch_unit: Literal["auto", "s", "ms", "us", "ns"] = "auto",
) -> datetime:
    """Parse ISO timestamps or numeric Unix epochs and return UTC datetime.

    Naive timestamps are interpreted in ``naive_timezone`` (UTC by default).
    Numeric epochs are auto-detected as seconds, milliseconds, microseconds,
    or nanoseconds by magnitude. Sub-microsecond precision is truncated to
    Python datetime's microsecond resolution.
    """
    if epoch_unit not in {"auto", "s", "ms", "us", "ns"}:
        raise ValueError("epoch_unit must be 'auto', 's', 'ms', 'us', or 'ns'")
    if _is_missing(value):
        raise MarketDataError("timestamp is missing")
    converter = getattr(value, "to_pydatetime", None)
    if callable(converter):
        value = converter()
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        parsed = _epoch_datetime(Decimal(str(value)), epoch_unit)
    else:
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed = _epoch_datetime(Decimal(text), epoch_unit)
            except (InvalidOperation, ValueError, OverflowError) as exc:
                raise MarketDataError(f"unrecognized timestamp {value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        if naive_timezone is None or naive_timezone.utcoffset(parsed) is None:
            raise MarketDataError("naive_timezone must be a timezone-aware zone")
        parsed = parsed.replace(tzinfo=naive_timezone)
    return parsed.astimezone(UTC)


def load_trades(
    path: str | Path,
    *,
    columns: TradeColumns | None = None,
    options: LoadOptions | None = None,
) -> MarketDataBatch:
    """Load and normalize historical trade rows from CSV or Parquet."""
    column_map = columns or TradeColumns()
    opts = options or LoadOptions()
    return _load(path, EventType.TRADE, column_map, opts)


def load_quotes(
    path: str | Path,
    *,
    columns: QuoteColumns | None = None,
    options: LoadOptions | None = None,
) -> MarketDataBatch:
    """Load and normalize historical best bid/ask quote rows."""
    column_map = columns or QuoteColumns()
    opts = options or LoadOptions()
    return _load(path, EventType.QUOTE, column_map, opts)


def _load(
    path: str | Path,
    event_type: EventType,
    columns: TradeColumns | QuoteColumns,
    options: LoadOptions,
) -> MarketDataBatch:
    file_path = Path(path)
    rows = _read_rows(file_path)
    events: list[MarketEvent] = []
    seen: set[tuple[Any, ...]] = set()
    missing_count = invalid_count = duplicate_count = out_of_order_count = filtered_count = 0
    previous_timestamp: datetime | None = None

    for row_number, row in enumerate(rows, start=2):
        try:
            if event_type is EventType.TRADE:
                event = _parse_trade(row, row_number, columns, options)
            else:
                event = _parse_quote(row, row_number, columns, options)
        except _MissingRow as exc:
            if options.missing == "raise":
                raise MarketDataError(f"{file_path}, row {row_number}: {exc}") from exc
            missing_count += 1
            continue
        except (MarketDataError, ValueError, TypeError, InvalidOperation) as exc:
            if options.invalid == "raise":
                raise MarketDataError(f"{file_path}, row {row_number}: {exc}") from exc
            invalid_count += 1
            continue

        if options.symbol_filter and event.symbol != options.symbol_filter.strip().upper():
            filtered_count += 1
            continue
        if previous_timestamp is not None and event.timestamp < previous_timestamp:
            out_of_order_count += 1
            if options.out_of_order == "raise":
                raise MarketDataError(
                    f"{file_path}, row {row_number}: event timestamp is out of order"
                )
        previous_timestamp = event.timestamp

        fingerprint = _fingerprint(event)
        if fingerprint in seen:
            if options.duplicates == "raise":
                raise MarketDataError(f"{file_path}, row {row_number}: duplicate event")
            if options.duplicates == "drop":
                duplicate_count += 1
                continue
        seen.add(fingerprint)
        events.append(event)

    if options.out_of_order == "sort":
        events.sort(key=lambda event: (event.timestamp, event.sequence))
    report = DataQualityReport(
        rows_read=len(rows),
        rows_accepted=len(events),
        missing_rows_dropped=missing_count,
        invalid_rows_dropped=invalid_count,
        duplicates_removed=duplicate_count,
        out_of_order_rows=out_of_order_count,
        symbol_rows_filtered=filtered_count,
    )
    return MarketDataBatch(tuple(events), report)


def _parse_trade(
    row: dict[str, Any], row_number: int, columns: TradeColumns, options: LoadOptions
) -> MarketEvent:
    values = {
        key: _value(row, key, getattr(columns, key), required=key != "side")
        for key in ("timestamp", "symbol", "price", "quantity", "side")
    }
    _require_values(values, ("timestamp", "symbol", "price", "quantity"))
    return MarketEvent(
        timestamp=normalize_timestamp(
            values["timestamp"],
            naive_timezone=options.naive_timezone,
            epoch_unit=options.epoch_unit,
        ),
        symbol=str(values["symbol"]),
        event_type=EventType.TRADE,
        price=_decimal(values["price"], "price"),
        quantity=_decimal(values["quantity"], "quantity"),
        side=_normalize_side(values["side"]) if not _is_missing(values["side"]) else None,
        sequence=row_number - 2,
    )


def _parse_quote(
    row: dict[str, Any], row_number: int, columns: QuoteColumns, options: LoadOptions
) -> MarketEvent:
    names = ("timestamp", "symbol", "bid_price", "ask_price", "bid_quantity", "ask_quantity")
    values = {key: _value(row, key, getattr(columns, key)) for key in names}
    _require_values(values, names)
    event = MarketEvent(
        timestamp=normalize_timestamp(
            values["timestamp"],
            naive_timezone=options.naive_timezone,
            epoch_unit=options.epoch_unit,
        ),
        symbol=str(values["symbol"]),
        event_type=EventType.QUOTE,
        bid_price=_decimal(values["bid_price"], "bid_price"),
        ask_price=_decimal(values["ask_price"], "ask_price"),
        bid_quantity=_decimal(values["bid_quantity"], "bid_quantity"),
        ask_quantity=_decimal(values["ask_quantity"], "ask_quantity"),
        sequence=row_number - 2,
    )
    if event.bid_price > event.ask_price and not options.allow_crossed_quotes:
        raise MarketDataError("crossed quote has bid_price greater than ask_price")
    return event


def _value(row: dict[str, Any], key: str, explicit: str | None, *, required: bool = True) -> Any:
    lowered = {str(name).strip().lower(): value for name, value in row.items()}
    names = (explicit,) if explicit else _ALIASES[key]
    for name in names:
        if name is not None and name.strip().lower() in lowered:
            return lowered[name.strip().lower()]
    if required:
        raise _MissingRow(f"required column {explicit or key!r} is absent")
    return None


def _require_values(values: dict[str, Any], keys: tuple[str, ...]) -> None:
    missing = [key for key in keys if _is_missing(values[key])]
    if missing:
        raise _MissingRow(f"missing required value(s): {', '.join(missing)}")


def _normalize_side(value: Any) -> Side:
    normalized = str(value).strip().lower()
    if normalized in {"b", "buy", "bid", "buyer", "+1", "1", "buy_initiated"}:
        return Side.BUY
    if normalized in {"s", "sell", "ask", "seller", "-1", "sell_initiated"}:
        return Side.SELL
    raise MarketDataError(f"unrecognized trade side {value!r}")


def _decimal(value: Any, name: str) -> Decimal:
    if _is_missing(value):
        raise _MissingRow(f"{name} is missing")
    return as_decimal(value, name=name)


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() in {"", "na", "nan", "nat", "null", "none"}
    if isinstance(value, float):
        return math.isnan(value)
    return value.__class__.__name__ in {"NAType", "NaTType"}


def _epoch_datetime(value: Decimal, unit: str = "auto") -> datetime:
    if not value.is_finite():
        raise MarketDataError("epoch timestamp must be finite")
    magnitude = abs(value)
    divisors = {"s": Decimal("1"), "ms": Decimal("1e3"), "us": Decimal("1e6"), "ns": Decimal("1e9")}
    if unit != "auto":
        divisor = divisors[unit]
    elif magnitude >= Decimal("1e17"):
        divisor = divisors["ns"]
    elif magnitude >= Decimal("1e14"):
        divisor = divisors["us"]
    elif magnitude >= Decimal("1e11"):
        divisor = divisors["ms"]
    else:
        divisor = divisors["s"]
    microseconds = int(value * Decimal("1000000") / divisor)
    try:
        return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=microseconds)
    except OverflowError as exc:
        raise MarketDataError("epoch timestamp is outside datetime range") from exc


def _fingerprint(event: MarketEvent) -> tuple[Any, ...]:
    return (
        event.timestamp,
        event.symbol,
        event.event_type,
        event.price,
        event.quantity,
        event.side,
        event.bid_price,
        event.ask_price,
        event.bid_quantity,
        event.ask_quantity,
    )


def _read_rows(path: Path) -> list[dict[str, Any]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return [dict(row) for row in csv.DictReader(handle)]
    if suffix in {".parquet", ".pq"}:
        try:
            import pandas as pd
        except ImportError as exc:
            raise MarketDataError(
                "Parquet input requires optional dependencies; install with "
                "`pip install -e '.[data]'`"
            ) from exc
        frame = pd.read_parquet(path)
        return frame.to_dict(orient="records")
    raise MarketDataError(f"unsupported market-data format {suffix!r}; expected CSV or Parquet")


class _MissingRow(Exception):
    """Internal signal used to apply the configured missing-data policy."""
