"""Latency samplers and passive-queue models used by replay.

Two questions decide most of what a top-of-book replay reports for an
execution strategy: how long an order or observation takes to arrive, and how
much displayed size is ahead of a resting order. This module makes both
explicit, swappable assumptions.

Latency
    :class:`~lob_lab.replay.LatencyModel` (fixed base plus seeded uniform
    jitter) remains the default. :class:`EmpiricalLatency` is calibrated from
    measured latencies: each delay is drawn, with the replay's seeded RNG, from
    the measured sample for that kind. :func:`load_latency_samples` reads a
    ``kind,latency_ms`` CSV and records its SHA-256 and row counts, so a report
    can name the exact measurements it was calibrated on.

Queue
    :class:`QueueModel` with ``kind="trades_only"`` (the default) is the
    original replay rule: queue ahead starts at the displayed size at the
    order's price and falls only when trades print there. ``kind="probabilistic"``
    also attributes unexplained drops in displayed size (cancellations) to the
    queue ahead of the order, by a power rule, and refuses to assume a front-of
    -queue position at a price level that was not visible when the order
    arrived. It is a parameterized assumption, not a calibrated one: calibrating
    ``power`` needs order-level (L3) data or the user's own passive fills.
"""

from __future__ import annotations

import csv
import hashlib
import random
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Protocol, runtime_checkable

#: Latency kinds replay asks a sampler for.
LATENCY_KINDS = ("market_data", "order", "cancel")

#: Queue model kinds accepted by :class:`QueueModel`.
QUEUE_KINDS = ("trades_only", "probabilistic")

#: Quantiles reported for each empirical latency kind.
SUMMARY_QUANTILES = (("p50", Decimal("0.5")), ("p90", Decimal("0.9")), ("p99", Decimal("0.99")))

_MICROSECONDS_PER_MS = Decimal("1000")


@runtime_checkable
class LatencySampler(Protocol):
    """What replay needs from a latency assumption."""

    def sample_delay(self, kind: str, rng: random.Random) -> timedelta:
        """Return one delay for ``kind`` using only ``rng`` for randomness."""

    def to_dict(self) -> dict[str, object]:
        """Return the machine-readable assumption recorded in reports."""

    def describe(self) -> str:
        """Return a one-line human-readable summary for Markdown reports."""


def _require_kind(kind: str) -> None:
    if kind not in LATENCY_KINDS:
        raise ValueError(f"unknown latency kind {kind!r}")


def _ms_to_timedelta(value: Decimal) -> timedelta:
    """Milliseconds to a timedelta, rounded to the nearest microsecond."""
    microseconds = (value * _MICROSECONDS_PER_MS).to_integral_value()
    return timedelta(microseconds=int(microseconds))


def _text(value: Decimal) -> str:
    """Plain decimal text without exponent notation."""
    return format(value.normalize(), "f")


def _quantile(ordered: tuple[Decimal, ...], q: Decimal) -> Decimal:
    """Nearest-rank quantile of an ascending, non-empty tuple."""
    rank = int((q * len(ordered)).to_integral_value(rounding="ROUND_CEILING"))
    return ordered[min(len(ordered), max(1, rank)) - 1]


@dataclass(frozen=True, slots=True)
class LatencySampleSource:
    """Where a set of latency measurements came from."""

    path: str
    sha256: str
    size_bytes: int
    rows_read: int
    rows_accepted: int
    rows_rejected: int

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "rows_read": self.rows_read,
            "rows_accepted": self.rows_accepted,
            "rows_rejected": self.rows_rejected,
        }


@dataclass(frozen=True, slots=True)
class LatencySamples:
    """Measured latencies in milliseconds, grouped by kind."""

    samples: Mapping[str, tuple[Decimal, ...]]
    source: LatencySampleSource | None = None


def load_latency_samples(path: str | Path) -> LatencySamples:
    """Read measured latencies from a CSV with ``kind`` and ``latency_ms`` columns.

    ``kind`` must be one of ``market_data``, ``order`` or ``cancel``;
    ``latency_ms`` must be a finite, non-negative decimal. Rows that break
    either rule are rejected and counted, never silently coerced. The file's
    SHA-256, size and row counts are recorded as the source.
    """
    file_path = Path(path)
    raw = file_path.read_bytes()
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(text.splitlines())
    missing = {"kind", "latency_ms"} - set(reader.fieldnames or ())
    if missing:
        raise ValueError(
            f"{file_path.as_posix()}: missing column(s) {', '.join(sorted(missing))}"
        )
    grouped: dict[str, list[Decimal]] = {kind: [] for kind in LATENCY_KINDS}
    rows_read = 0
    rejected = 0
    for row in reader:
        rows_read += 1
        kind = (row.get("kind") or "").strip()
        try:
            value = Decimal((row.get("latency_ms") or "").strip())
        except InvalidOperation:
            rejected += 1
            continue
        if kind not in grouped or not value.is_finite() or value < 0:
            rejected += 1
            continue
        grouped[kind].append(value)
    source = LatencySampleSource(
        path=file_path.as_posix(),
        sha256=hashlib.sha256(raw).hexdigest(),
        size_bytes=len(raw),
        rows_read=rows_read,
        rows_accepted=rows_read - rejected,
        rows_rejected=rejected,
    )
    return LatencySamples(
        samples={kind: tuple(values) for kind, values in grouped.items()},
        source=source,
    )


@dataclass(frozen=True, slots=True)
class EmpiricalLatency:
    """Latency drawn from measured samples, one empirical distribution per kind.

    Each call draws one measured value uniformly at random with the replay's
    seeded RNG, so a run is reproducible and its delays follow the measured
    distribution, including its tail. It cannot produce a delay outside the
    measured range, and it treats successive delays as independent; bursts of
    correlated slowness in the measurements are not reproduced.
    """

    samples: Mapping[str, tuple[Decimal, ...]]
    source: LatencySampleSource | None = None
    _sorted: dict[str, tuple[Decimal, ...]] = field(
        init=False, repr=False, compare=False, default_factory=dict
    )

    def __post_init__(self) -> None:
        cleaned: dict[str, tuple[Decimal, ...]] = {}
        unknown = set(self.samples) - set(LATENCY_KINDS)
        if unknown:
            raise ValueError(f"unknown latency kind(s): {', '.join(sorted(unknown))}")
        for kind in LATENCY_KINDS:
            values = tuple(Decimal(str(value)) for value in self.samples.get(kind, ()))
            if not values:
                raise ValueError(f"empirical latency needs at least one {kind!r} sample")
            if any(not value.is_finite() or value < 0 for value in values):
                raise ValueError(f"{kind!r} latencies must be finite and non-negative")
            cleaned[kind] = values
        object.__setattr__(self, "samples", cleaned)
        object.__setattr__(
            self, "_sorted", {kind: tuple(sorted(values)) for kind, values in cleaned.items()}
        )

    @classmethod
    def from_samples(cls, samples: LatencySamples) -> EmpiricalLatency:
        """Calibrate from loaded measurements, keeping their source."""
        return cls(samples=samples.samples, source=samples.source)

    @classmethod
    def from_csv(cls, path: str | Path) -> EmpiricalLatency:
        """Calibrate from a ``kind,latency_ms`` CSV; see :func:`load_latency_samples`."""
        return cls.from_samples(load_latency_samples(path))

    def sample_delay(self, kind: str, rng: random.Random) -> timedelta:
        _require_kind(kind)
        return _ms_to_timedelta(rng.choice(self.samples[kind]))

    def summary(self, kind: str) -> dict[str, str | int]:
        """Count, mean, min, nearest-rank p50/p90/p99 and max, in milliseconds."""
        _require_kind(kind)
        ordered = self._sorted[kind]
        mean = sum(ordered, Decimal("0")) / len(ordered)
        result: dict[str, str | int] = {
            "count": len(ordered),
            "mean_ms": _text(mean.quantize(Decimal("0.001"))),
            "min_ms": _text(ordered[0]),
        }
        for name, q in SUMMARY_QUANTILES:
            result[f"{name}_ms"] = _text(_quantile(ordered, q))
        result["max_ms"] = _text(ordered[-1])
        return result

    def to_dict(self) -> dict[str, object]:
        return {
            "model": "empirical",
            "kinds": {kind: self.summary(kind) for kind in LATENCY_KINDS},
            "source": None if self.source is None else self.source.to_dict(),
        }

    def describe(self) -> str:
        parts = []
        for kind in LATENCY_KINDS:
            summary = self.summary(kind)
            parts.append(
                f"{kind.replace('_', ' ')} p50 {summary['p50_ms']} / "
                f"p99 {summary['p99_ms']} (n={summary['count']})"
            )
        origin = (
            f"; calibrated from `{self.source.path}` (sha256 {self.source.sha256[:12]})"
            if self.source is not None
            else ""
        )
        return "empirical, " + ", ".join(parts) + origin


@dataclass(frozen=True, slots=True)
class QueueModel:
    """How replay estimates the displayed quantity ahead of a resting order.

    ``trades_only`` (default) is the original rule: queue ahead starts at the
    displayed size at the order's price when it arrives (zero if that price is
    not the best on its side) and falls only when trades print there.

    ``probabilistic`` changes three things:

    - An order that arrives at a price that is not the visible best on its side
      has an unknown queue. It cannot fill from a print *at* its price until the
      level is first seen as the best, when the queue ahead is set to the
      displayed size. A print *through* its price still fills it, since that
      implies the level was exhausted.
    - Queue ahead never exceeds the displayed size at the order's price while
      that price is the visible best.
    - When the displayed size at an unchanged best price drops by more than the
      traded quantity at that price since the previous quote, the remainder is
      treated as cancellations. The share taken from ahead of the order is
      ``f(ahead) / (f(ahead) + f(behind))`` with ``f(x) = x ** power``: ``power``
      0 splits evenly, 1 is proportional to quantity, and larger values push
      cancellations toward the larger side.
    """

    kind: str = "trades_only"
    power: Decimal | int | float | str = Decimal("1")

    def __post_init__(self) -> None:
        if self.kind not in QUEUE_KINDS:
            raise ValueError(f"queue kind must be one of {', '.join(QUEUE_KINDS)}")
        try:
            power = Decimal(str(self.power))
        except InvalidOperation as exc:
            raise ValueError("queue power must be a number") from exc
        if not power.is_finite() or power < 0:
            raise ValueError("queue power must be finite and non-negative")
        object.__setattr__(self, "power", power)

    @property
    def probabilistic(self) -> bool:
        return self.kind == "probabilistic"

    def cancel_share_ahead(self, ahead: Decimal, behind: Decimal) -> Decimal:
        """Fraction of a cancellation attributed to quantity ahead of the order."""
        if ahead <= 0:
            return Decimal("0")
        if behind <= 0:
            return Decimal("1")
        power = Decimal(self.power)
        weight_ahead = ahead**power
        weight_behind = behind**power
        return weight_ahead / (weight_ahead + weight_behind)

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "power": _text(Decimal(self.power)) if self.probabilistic else None,
        }

    def describe(self) -> str:
        if not self.probabilistic:
            return "trades only (queue ahead falls only when trades print at the order's price)"
        return (
            f"probabilistic, power {_text(Decimal(self.power))} (unexplained size drops "
            "are cancellations, split between ahead and behind)"
        )

