"""Bootstrap uncertainty for implementation shortfall.

A walk-forward selection picks the most extreme mean over several noisy seed
runs. That maximum is biased upward even when every candidate is equivalent,
and a bare point estimate hides the ambiguity. This module adds a bootstrap
standard-error interval for implementation shortfall: the per-fill signed price
cost plus fee is resampled against the run's benchmark while the unfilled
remainder is held fixed.

Fills can cluster in time and stop being independent draws, so resampling
single fills would understate the variance. The interval uses a moving-block
bootstrap when the pooled lag-one autocorrelation of fill costs is at least
``SERIAL_DEPENDENCE_THRESHOLD``; blocks of ``ceil(sqrt(n))`` fills preserve
that short-range dependence. When the fills show no material serial
dependence, the block length is one, which keeps the nominal coverage close to
the target on independent data. Each resample recomputes a run's shortfall and
averages the per-run shortfall across seeds. The unfilled remainder is held
fixed, so only the filled component is resampled and the reported point and
interval include the fixed unfilled term. The estimator is the same
per-run shortfall the report prints, so the interval and the selected score
describe the same quantity.

The bootstrap RNG seed is fixed and independent of the replay seeds. Replay
seeds vary execution paths; the bootstrap seed makes the reported interval
stable when the same result is regenerated.


Replay seeds are only independent evidence when they produce different fill
costs. A small jitter can leave every fill price, quantity and fee unchanged
while timestamps move, so identical runs are collapsed to one effective path
before the interval is computed; averaging copies would shrink the interval by
roughly the square root of the duplicate count. Reports carry both the supplied
run count and the effective path count.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from statistics import NormalDist

#: Fixed bootstrap RNG seed, independent of replay seeds.
BOOTSTRAP_SEED = 20260101

#: Number of resamples behind every reported interval.
RESAMPLES = 2000

#: Interval coverage.
CONFIDENCE = Decimal("0.95")

#: Pooled lag-one autocorrelation above which fills are resampled in blocks.
SERIAL_DEPENDENCE_THRESHOLD = 0.4

#: Method label stored in machine-readable reports.
METHOD = "moving-block bootstrap standard-error interval"

_BPS = Decimal("10000")
_QUANTUM = Decimal("0.0001")


@dataclass(frozen=True, slots=True)
class FillContribution:
    """One fill's signed price cost against the run's benchmark."""

    cost: Decimal


@dataclass(frozen=True, slots=True)
class RunShortfall:
    """Fill contributions plus the fixed unfilled term for one replay run.

    ``fixed_cost`` is the part of implementation shortfall that does not depend
    on which fills are sampled (the unfilled remainder marked to the terminal
    midpoint). ``denominator`` is ``target_quantity * benchmark``.
    """

    fills: tuple[FillContribution, ...]
    fixed_cost: Decimal
    denominator: Decimal

    def bps(self, fills: Sequence[FillContribution] | None = None) -> Decimal | None:
        """Return the run's shortfall in basis points, optionally resampled."""
        if self.denominator <= 0:
            return None
        used = self.fills if fills is None else fills
        cost = sum((item.cost for item in used), Decimal("0"))
        return (cost + self.fixed_cost) / self.denominator * _BPS


@dataclass(frozen=True, slots=True)
class ShortfallInterval:
    """Bootstrap interval for a shortfall estimator."""

    point: Decimal
    low: Decimal
    high: Decimal
    confidence: Decimal
    resamples: int
    block_size: int
    seed: int
    method: str = METHOD
    standard_error: Decimal = Decimal("0")
    runs: int = 0
    effective_runs: int = 0
    seed_sd_bps: Decimal | None = None

    def to_dict(self) -> dict[str, object]:
        """Return the interval as report-ready JSON values."""
        return {
            "point": str(self.point),
            "low": str(self.low),
            "high": str(self.high),
            "confidence": str(self.confidence),
            "resamples": self.resamples,
            "block_size": self.block_size,
            "seed": self.seed,
            "method": self.method,
            "standard_error": str(self.standard_error),
            "runs": self.runs,
            "effective_runs": self.effective_runs,
            "seed_sd_bps": (
                None if self.seed_sd_bps is None else str(self.seed_sd_bps)
            ),
        }


def point_shortfall_bps(runs: Sequence[RunShortfall]) -> Decimal | None:
    """Return the mean per-run shortfall in bps, or None without input."""
    values = [value for run in runs if (value := run.bps()) is not None]
    if not values:
        return None
    return sum(values, Decimal("0")) / Decimal(len(values))


def bootstrap_shortfall_interval(
    runs: Sequence[RunShortfall],
    *,
    seed: int = BOOTSTRAP_SEED,
    resamples: int = RESAMPLES,
    confidence: Decimal = CONFIDENCE,
    dependence_threshold: float = SERIAL_DEPENDENCE_THRESHOLD,
    block_scale: int = 1,
) -> ShortfallInterval | None:
    """Return a moving-block bootstrap interval for mean shortfall.

    Each run's unfilled term is held fixed, and each resample recomputes every
    run's shortfall from blocks of its own fills before averaging across runs.
    The interval is the point estimate plus or minus a Student-t critical value
    times the bootstrap standard error. That is wider than a raw percentile
    interval on these short runs and keeps coverage closer to nominal. Returns
    ``None`` without a positive denominator.
    """
    if resamples <= 0:
        raise ValueError("resamples must be positive")
    if not Decimal("0") < confidence < Decimal("1"):
        raise ValueError("confidence must be between 0 and 1")
    if not 0.0 <= dependence_threshold <= 1.0:
        raise ValueError("dependence_threshold must be between 0 and 1")
    if not isinstance(block_scale, int) or isinstance(block_scale, bool) or block_scale < 1:
        raise ValueError("block_scale must be a positive integer")
    supplied = [run for run in runs if run.denominator > 0]
    usable = _distinct_runs(supplied)
    if not usable:
        return None
    point = point_shortfall_bps(usable)
    assert point is not None
    dependent = abs(_lag_one_autocorrelation(usable)) >= dependence_threshold
    block_size = (
        max(1, max(math.ceil(math.sqrt(len(run.fills))) for run in usable))
        if dependent
        else 1
    ) * block_scale
    block_sizes = [block_size] * len(usable)
    rng = random.Random(seed)
    ratios: list[Decimal] = []
    zero = Decimal("0")
    for _ in range(resamples):
        values: list[Decimal] = []
        for run, block_size in zip(usable, block_sizes, strict=True):
            count = len(run.fills)
            if count == 0:
                value = run.bps(())
            else:
                sampled: list[FillContribution] = []
                while len(sampled) < count:
                    start = rng.randrange(count)
                    for offset in range(block_size):
                        sampled.append(run.fills[(start + offset) % count])
                        if len(sampled) == count:
                            break
                value = run.bps(sampled)
            assert value is not None
            values.append(value)
        ratios.append(sum(values, zero) / Decimal(len(values)))

    if len(ratios) > 1:
        mean_ratio = sum(ratios, zero) / Decimal(len(ratios))
        variance = sum(((ratio - mean_ratio) ** 2 for ratio in ratios), zero) / Decimal(
            len(ratios) - 1
        )
        bootstrap_error = variance.sqrt()
    else:
        bootstrap_error = zero
    if dependent:
        units = sum(
            max(1, math.ceil(len(run.fills) / block_size))
            for run, block_size in zip(usable, block_sizes, strict=True)
        )
    else:
        units = sum(len(run.fills) for run in usable)
    degrees_of_freedom = max(1, units - len(usable))
    critical = _student_t_critical(confidence, degrees_of_freedom)
    low = point - critical * bootstrap_error
    high = point + critical * bootstrap_error
    seed_sd = _sample_sd([run.bps() for run in usable])
    return ShortfallInterval(
        point=point,
        low=low.quantize(_QUANTUM),
        high=high.quantize(_QUANTUM),
        confidence=confidence,
        resamples=resamples,
        block_size=block_size,
        seed=seed,
        standard_error=bootstrap_error.quantize(_QUANTUM),
        runs=len(supplied),
        effective_runs=len(usable),
        seed_sd_bps=None if seed_sd is None else seed_sd.quantize(_QUANTUM),
    )


def _distinct_runs(runs: Sequence[RunShortfall]) -> list[RunShortfall]:
    """Collapse runs whose fill costs are identical, preserving order."""
    seen: set[tuple[tuple[Decimal, ...], Decimal, Decimal]] = set()
    unique: list[RunShortfall] = []
    for run in runs:
        key = (
            tuple(item.cost for item in run.fills),
            run.fixed_cost,
            run.denominator,
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(run)
    return unique


def _sample_sd(values: Sequence[Decimal | None]) -> Decimal | None:
    """Sample standard deviation, or None with fewer than two values."""
    present = [value for value in values if value is not None]
    if len(present) < 2:
        return None
    mean = sum(present, Decimal("0")) / Decimal(len(present))
    variance = sum(((value - mean) ** 2 for value in present), Decimal("0")) / Decimal(
        len(present) - 1
    )
    return variance.sqrt()


def family_wise_lower_bound(
    selected_score: Decimal | None,
    selected_interval: ShortfallInterval | None,
    others: Sequence[tuple[Decimal | None, ShortfallInterval | None]],
    *,
    higher_is_better: bool,
    confidence: Decimal = CONFIDENCE,
) -> tuple[Decimal | None, int | None]:
    """Return a family-wise lower bound on the winner's advantage.

    The winner is the best of several noisy estimates, so a pairwise interval
    that clears the runner-up is not a family-wise statement. This applies a
    Bonferroni critical value for the number of other candidates and treats
    the two bootstrap standard errors as independent, which is an
    approximation: candidates share the same market data even when their fills
    differ. Returns ``(lower_bound, comparisons)``, or ``(None, None)`` when
    the inputs cannot support the calculation.
    """
    pairs = [
        (score, interval)
        for score, interval in others
        if score is not None and interval is not None
    ]
    if selected_score is None or selected_interval is None or not pairs:
        return None, None
    comparisons = len(pairs)
    alpha = Decimal(1) - confidence
    z = Decimal(
        str(NormalDist().inv_cdf(float(Decimal(1) - alpha / (2 * comparisons))))
    )
    bounds: list[Decimal] = []
    for score, interval in pairs:
        assert score is not None and interval is not None
        standard_error = (
            selected_interval.standard_error**2 + interval.standard_error**2
        ).sqrt()
        advantage = (
            selected_score - score if higher_is_better else score - selected_score
        )
        bounds.append(advantage - z * standard_error)
    return min(bounds).quantize(_QUANTUM), comparisons


def intervals_overlap(
    first: ShortfallInterval | None, second: ShortfallInterval | None
) -> bool | None:
    """Return whether two intervals overlap, or None when either is missing."""
    if first is None or second is None:
        return None
    return first.low <= second.high and second.low <= first.high


_T95_SMALL = {
    1: "12.706",
    2: "4.303",
    3: "3.182",
    4: "2.776",
    5: "2.571",
    6: "2.447",
    7: "2.365",
    8: "2.306",
    9: "2.262",
    10: "2.228",
}


def _student_t_critical(confidence: Decimal, degrees_of_freedom: int) -> Decimal:
    """Two-sided Student-t critical value, exact for small df at 95%."""
    if confidence == Decimal("0.95") and degrees_of_freedom in _T95_SMALL:
        return Decimal(_T95_SMALL[degrees_of_freedom])
    z = Decimal(
        str(NormalDist().inv_cdf(float((Decimal("1") + confidence) / Decimal("2"))))
    )
    z2 = z * z
    z3 = z2 * z
    z5 = z3 * z2
    z7 = z5 * z2
    z9 = z7 * z2
    df = Decimal(degrees_of_freedom)
    correction = (
        (z3 + z) / Decimal("4") / df
        + (5 * z5 + 16 * z3 + 3 * z) / Decimal("96") / df**2
        + (3 * z7 + 19 * z5 + 17 * z3 - 15 * z) / Decimal("384") / df**3
        + (79 * z9 + 776 * z7 + 1482 * z5 - 1920 * z3 - 945 * z)
        / Decimal("92160")
        / df**4
    )
    return z + correction


def _lag_one_autocorrelation(runs: Sequence[RunShortfall]) -> float:
    """Pooled within-run lag-one autocorrelation of fill costs."""
    numerator = 0.0
    denominator = 0.0
    for run in runs:
        values = [float(item.cost) for item in run.fills]
        if len(values) < 2:
            continue
        mean = sum(values) / len(values)
        denominator += sum((value - mean) ** 2 for value in values)
        numerator += sum(
            (values[index] - mean) * (values[index - 1] - mean)
            for index in range(1, len(values))
        )
    if denominator <= 0:
        return 0.0
    return numerator / denominator
