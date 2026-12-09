"""Recorded quote/trade datasets with reproducible provenance.

The evaluation workflow needs more than an event stream: a reader has to know
which files produced the events, how they were normalized, and whether the
same inputs reproduce the same stream. ``load_dataset`` wraps the existing CSV
and Parquet loaders, merges quotes and trades into one ordered stream, and
records per-file hashes, row counts, quality counters, normalization options,
and a hash of the normalized stream.

Seeds are not used to vary recorded data. When a dataset is replayed, every
seed sees exactly the same events; seeds only vary seeded latency jitter.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path

from .market_data import (
    EventType,
    LoadOptions,
    MarketDataBatch,
    MarketEvent,
    QuoteColumns,
    TradeColumns,
    load_quotes,
    load_trades,
)

CHUNK_SIZE = 1 << 20

#: Tie-break for the merged stream: quotes update the venue before trades print.
_MERGE_PRIORITY = {EventType.QUOTE: 0, EventType.TRADE: 1}


@dataclass(frozen=True, slots=True)
class FileProvenance:
    """One input file plus the loader's audit counts for it."""

    role: str
    path: str
    format: str
    sha256: str
    size_bytes: int
    rows_read: int
    rows_accepted: int
    missing_rows_dropped: int = 0
    invalid_rows_dropped: int = 0
    duplicates_removed: int = 0
    out_of_order_rows: int = 0
    symbol_rows_filtered: int = 0

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class DatasetProvenance:
    """Everything needed to identify and re-derive one evaluated dataset."""

    files: tuple[FileProvenance, ...]
    symbol: str
    event_count: int
    first_timestamp: datetime
    last_timestamp: datetime
    events_sha256: str
    load_options: dict[str, object]
    column_mapping: tuple[tuple[str, tuple[tuple[str, str | None], ...]], ...]
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable provenance document."""
        return {
            "symbol": self.symbol,
            "event_count": self.event_count,
            "first_timestamp": self.first_timestamp.isoformat(),
            "last_timestamp": self.last_timestamp.isoformat(),
            "events_sha256": self.events_sha256,
            "files": [item.to_dict() for item in self.files],
            "load_options": dict(self.load_options),
            "column_mapping": {
                role: dict(columns) for role, columns in self.column_mapping
            },
            "notes": list(self.notes),
        }


@dataclass(frozen=True, slots=True)
class MarketDataset:
    """A merged, time-ordered event stream plus its provenance."""

    events: tuple[MarketEvent, ...]
    provenance: DatasetProvenance

    def __len__(self) -> int:
        return len(self.events)

    def event_source(self) -> Callable[[int], tuple[MarketEvent, ...]]:
        """Return a seed-agnostic source for ``run_walk_forward``.

        Recorded data is identical for every seed; seeds vary seeded replay
        latency jitter only, so multiple seeds measure execution-path variance
        rather than data variance.
        """
        return lambda seed: self.events


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


# The event fields covered by the provenance hash, in serialization order. The
# layout is documented in docs/market-data.md and pinned by a test, so a field
# added to MarketEvent fails the suite instead of silently dropping out.
_HASH_FIELDS = (
    "timestamp",
    "symbol",
    "event_type",
    "price",
    "quantity",
    "side",
    "bid_price",
    "ask_price",
    "bid_quantity",
    "ask_quantity",
    "sequence",
)


def _hash_field(name: str, event: MarketEvent) -> str:
    value = getattr(event, name)
    if name == "timestamp":
        return value.isoformat()
    if name == "event_type":
        return value.value
    if name == "side":
        return "" if value is None else value.value
    return str(value)


def _hash_events(events: Sequence[MarketEvent]) -> str:
    digest = hashlib.sha256()
    for event in events:
        row = "|".join(_hash_field(name, event) for name in _HASH_FIELDS)
        digest.update(row.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _file_format(path: Path) -> str:
    suffix = path.suffix.lower()
    return "parquet" if suffix in {".parquet", ".pq"} else suffix.lstrip(".")


def _file_provenance(role: str, path: str | Path, batch: MarketDataBatch) -> FileProvenance:
    file_path = Path(path)
    digest, size = _hash_file(file_path)
    report = batch.report
    return FileProvenance(
        role=role,
        # POSIX separators keep recorded paths identical across platforms.
        path=file_path.as_posix(),
        format=_file_format(file_path),
        sha256=digest,
        size_bytes=size,
        rows_read=report.rows_read,
        rows_accepted=report.rows_accepted,
        missing_rows_dropped=report.missing_rows_dropped,
        invalid_rows_dropped=report.invalid_rows_dropped,
        duplicates_removed=report.duplicates_removed,
        out_of_order_rows=report.out_of_order_rows,
        symbol_rows_filtered=report.symbol_rows_filtered,
    )


def _options_dict(options: LoadOptions) -> dict[str, object]:
    return {
        "missing": options.missing,
        "invalid": options.invalid,
        "duplicates": options.duplicates,
        "out_of_order": options.out_of_order,
        "naive_timezone": str(options.naive_timezone),
        "epoch_unit": options.epoch_unit,
        "symbol_filter": options.symbol_filter,
        "allow_crossed_quotes": options.allow_crossed_quotes,
    }


def _columns_tuple(**columns: str | None) -> tuple[tuple[str, str | None], ...]:
    return tuple(sorted(columns.items()))


def load_dataset(
    quotes: str | Path,
    trades: str | Path | None = None,
    *,
    symbol: str | None = None,
    options: LoadOptions | None = None,
    quote_columns: QuoteColumns | None = None,
    trade_columns: TradeColumns | None = None,
    notes: Sequence[str] = (),
) -> MarketDataset:
    """Load recorded quotes and optional trades into one ordered event stream.

    ``symbol`` filters both files and takes precedence over
    ``LoadOptions.symbol_filter``; without it the loaded files must already
    contain exactly one symbol. Paths are recorded exactly as supplied, so
    relative paths keep reports portable.

    At equal timestamps quotes are placed before trades, and each file's own
    row order is preserved. The merged stream is therefore deterministic.
    """
    base_options = options or LoadOptions()
    if symbol is not None:
        normalized_symbol = symbol.strip().upper()
        if not normalized_symbol:
            raise ValueError("symbol must be non-empty")
        base_options = replace(base_options, symbol_filter=normalized_symbol)

    quote_batch = load_quotes(quotes, columns=quote_columns, options=base_options)
    files = [_file_provenance("quotes", quotes, quote_batch)]
    events: list[MarketEvent] = list(quote_batch.events)

    if trades is not None:
        trade_batch = load_trades(trades, columns=trade_columns, options=base_options)
        files.append(_file_provenance("trades", trades, trade_batch))
        events.extend(trade_batch.events)

    if not events:
        raise ValueError("dataset contains no events after normalization and filtering")
    symbols = {event.symbol for event in events}
    if len(symbols) > 1:
        raise ValueError(
            "dataset contains multiple symbols "
            f"({', '.join(sorted(symbols))}); pass symbol=... to select one"
        )
    if not any(event.event_type is EventType.QUOTE for event in events):
        raise ValueError(
            "dataset requires at least one quote event; execution replay has no "
            "benchmark or touch without quotes"
        )

    events.sort(key=lambda event: (event.timestamp, _MERGE_PRIORITY[event.event_type]))
    ordered = tuple(events)
    dataset_notes = list(notes)
    if trades is None:
        dataset_notes.append(
            "No trade file was supplied; strategies that need trade prints "
            "(for example participation) will not receive any."
        )
    column_mapping = [
        ("quotes", _columns_tuple(**asdict(quote_columns or QuoteColumns())))
    ]
    if trades is not None:
        column_mapping.append(
            ("trades", _columns_tuple(**asdict(trade_columns or TradeColumns())))
        )
    provenance = DatasetProvenance(
        files=tuple(files),
        symbol=next(iter(symbols)),
        event_count=len(ordered),
        first_timestamp=ordered[0].timestamp,
        last_timestamp=ordered[-1].timestamp,
        events_sha256=_hash_events(ordered),
        load_options=_options_dict(base_options),
        column_mapping=tuple(column_mapping),
        notes=tuple(dataset_notes),
    )
    return MarketDataset(events=ordered, provenance=provenance)
