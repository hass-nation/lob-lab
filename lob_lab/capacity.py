"""Capacity and size-sensitivity study over the walk-forward workflow.

The lab's committed walk-forward reports execute one fixed target size, which
cannot answer how far a strategy scales. This module repeats the existing
select-then-test workflow at several target quantities and reports the held-out
implementation-shortfall interval, fill rate, fees and PnL at each size. The
break-even point is the size where the interval's lower bound first crosses a
stated shortfall threshold, so the answer is a bracket between tested sizes
rather than a single extrapolated number.

The study reuses ``run_walk_forward`` unchanged. Parameters are selected once
on validation at the smallest size and then frozen, so every size replays the
same configuration; a per-size reselection would let a break-even bracket
straddle a parameter switch and stop measuring capacity. It measures this data
and these assumptions, not a venue capacity limit.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path

from .code_provenance import code_label, code_provenance
from .market_data import MarketEvent
from .models import as_decimal
from .report_schema import SCHEMA_VERSION
from .uncertainty import ShortfallInterval
from .walkforward import (
    DISCLAIMER,
    HIGHER_IS_BETTER,
    StrategyFamily,
    WalkForwardConfig,
    _cost_lines,
    _replay_dict,
    run_walk_forward,
)


@dataclass(frozen=True, slots=True)
class CapacityPoint:
    """One strategy's held-out result at one target size."""

    size: Decimal
    strategy: str
    selected: tuple[tuple[str, str], ...]
    validation_score: Decimal | None
    test_interval: ShortfallInterval | None
    fill_rate: Decimal
    fees: Decimal
    total_pnl: Decimal
    market_impact_proxy_bps: Decimal | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "size": str(self.size),
            "strategy": self.strategy,
            "selected_parameters": dict(self.selected),
            "validation_score": _text(self.validation_score),
            "test_interval": (
                None if self.test_interval is None else self.test_interval.to_dict()
            ),
            "fill_rate": _text(self.fill_rate),
            "fees": _text(self.fees),
            "total_pnl": _text(self.total_pnl),
            "market_impact_proxy_bps": _text(self.market_impact_proxy_bps),
        }


@dataclass(frozen=True, slots=True)
class BreakEven:
    """The tested sizes bracketing a shortfall threshold."""

    strategy: str
    threshold_bps: Decimal
    below_size: Decimal | None
    above_size: Decimal | None

    def to_dict(self) -> dict[str, object]:
        return {
            "strategy": self.strategy,
            "threshold_bps": str(self.threshold_bps),
            "below_size": _text(self.below_size),
            "above_size": _text(self.above_size),
        }


@dataclass(frozen=True, slots=True)
class CapacityStudy:
    """Every point and break-even bracket from one capacity sweep."""

    config: WalkForwardConfig
    sizes: tuple[Decimal, ...]
    reference_size: Decimal
    threshold_bps: Decimal
    points: tuple[CapacityPoint, ...]
    break_even: tuple[BreakEven, ...]
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        config = self.config
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "capacity_study",
            "disclaimer": DISCLAIMER,
            "code": code_provenance(),
            "data_source": config.data_source,
            "side": config.side.value,
            "seeds": list(config.seeds),
            "split": config.split.to_dict(),
            "assumptions": {
                "impact_horizon_ms": config.impact_horizon_ms,
                "replay": _replay_dict(config.replay),
            },
            "selection_metric": config.selection_metric,
            "selection_direction": (
                "higher_is_better"
                if config.selection_metric in HIGHER_IS_BETTER
                else "lower_is_better"
            ),
            "threshold_bps": str(self.threshold_bps),
            "sizes": [str(size) for size in self.sizes],
            "reference_size": str(self.reference_size),
            "points": [point.to_dict() for point in self.points],
            "break_even": [item.to_dict() for item in self.break_even],
            "notes": list(self.notes),
        }


def run_capacity_study(
    template: WalkForwardConfig,
    sizes: Sequence[Decimal | int | float | str],
    families_for_size: Callable[
        [Decimal, Mapping[str, tuple[tuple[str, str], ...]]],
        Sequence[StrategyFamily],
    ],
    event_source: Callable[[int], Iterable[MarketEvent]],
    *,
    threshold_bps: Decimal | int | float | str = Decimal("15"),
    notes: Sequence[str] = (),
) -> CapacityStudy:
    """Replay every target size and locate the shortfall break-even bracket.

    Parameters are selected once at the smallest size with the full candidate
    set, then frozen for the rest of the sweep: a capacity curve must compare
    the same configuration at every size, not a different validation winner at
    each one. ``families_for_size(size, frozen)`` receives that frozen mapping
    (``{}`` for the reference run) and must return families whose factories
    execute ``size``. Sizes are deduplicated and sorted; every size gets the
    same seeds and split from ``template``.
    """
    normalized = sorted({as_decimal(size, name="size") for size in sizes})
    if not normalized:
        raise ValueError("at least one size is required")
    threshold = as_decimal(threshold_bps, name="threshold_bps")
    if threshold <= 0:
        raise ValueError("threshold_bps must be positive")
    reference = normalized[0]
    reference_result = run_walk_forward(
        replace(
            template,
            target_quantity=reference,
            data_source=f"{template.data_source}; target {reference}",
        ),
        families_for_size(reference, {}),
        event_source,
    )
    frozen = {
        selection.strategy: selection.selected
        for selection in reference_result.selections
    }
    points: list[CapacityPoint] = []
    for size in normalized:
        config = replace(
            template,
            target_quantity=size,
            data_source=f"{template.data_source}; target {size}",
        )
        result = (
            reference_result
            if size == reference
            else run_walk_forward(
                config, families_for_size(size, frozen), event_source
            )
        )
        for selection in result.selections:
            test_runs = [
                run for run in result.test_runs if run.strategy == selection.strategy
            ]
            if not test_runs:
                continue
            count = Decimal(len(test_runs))
            impacts = [
                run.market_impact_proxy_bps
                for run in test_runs
                if run.market_impact_proxy_bps is not None
            ]
            points.append(
                CapacityPoint(
                    size=size,
                    strategy=selection.strategy,
                    selected=selection.selected,
                    validation_score=selection.selected_score,
                    test_interval=result.test_interval_for(selection.strategy),
                    fill_rate=sum((run.fill_rate for run in test_runs), Decimal("0"))
                    / count,
                    fees=sum((run.fees for run in test_runs), Decimal("0")),
                    total_pnl=sum((run.total_pnl for run in test_runs), Decimal("0")),
                    market_impact_proxy_bps=(
                        sum(impacts, Decimal("0")) / Decimal(len(impacts))
                        if impacts
                        else None
                    ),
                )
            )
    return CapacityStudy(
        config=template,
        sizes=tuple(normalized),
        reference_size=reference,
        threshold_bps=threshold,
        points=tuple(points),
        break_even=break_even_for(points, threshold),
        notes=tuple(notes),
    )


def break_even_for(
    points: Sequence[CapacityPoint], threshold: Decimal
) -> tuple[BreakEven, ...]:
    """Bracket the first tested size whose interval clears ``threshold``."""
    by_strategy: dict[str, list[CapacityPoint]] = {}
    for point in points:
        by_strategy.setdefault(point.strategy, []).append(point)
    brackets: list[BreakEven] = []
    for strategy, series in by_strategy.items():
        below: Decimal | None = None
        above: Decimal | None = None
        for point in sorted(series, key=lambda item: item.size):
            interval = point.test_interval
            if interval is None or above is not None:
                continue
            if interval.low <= threshold:
                below = point.size
            else:
                above = point.size
        brackets.append(
            BreakEven(
                strategy=strategy,
                threshold_bps=threshold,
                below_size=below,
                above_size=above,
            )
        )
    return tuple(brackets)


def _text(value: object) -> str | None:
    return None if value is None else str(value)


def _format(value: Decimal | None, *, percent: bool = False, places: int = 4) -> str:
    if value is None:
        return "n/a"
    return f"{value:.2%}" if percent else f"{value:.{places}f}"


def _size(value: Decimal | None) -> str:
    """Render a target size without trailing decimal zeros."""
    if value is None:
        return "n/a"
    return f"{value.normalize():f}"


def _interval_cell(interval: ShortfallInterval | None) -> str:
    if interval is None:
        return "n/a"
    return (
        f"{_format(interval.point)} "
        f"[{_format(interval.low)}, {_format(interval.high)}]"
    )


def _parameters_label(parameters: tuple[tuple[str, str], ...]) -> str:
    return ", ".join(f"{key}={value}" for key, value in parameters) or "default"


def markdown_report(study: CapacityStudy) -> str:
    """Render the capacity study as Markdown."""
    config = study.config
    interval = next(
        (point.test_interval for point in study.points if point.test_interval),
        None,
    )
    confidence = (
        "95%"
        if interval is None
        else f"{(interval.confidence * Decimal('100')).normalize():f}%"
    )
    lines = [
        "# Capacity and size-sensitivity study",
        "",
        f"> {DISCLAIMER}",
        "",
        "## Setup",
        "",
        f"- Data source: {config.data_source}",
        f"- Side: {config.side.value}",
        f"- Seeds: {', '.join(str(seed) for seed in config.seeds)}",
        f"- Split: train {config.split.train.start.isoformat()} to "
        f"{config.split.train.end.isoformat()}; validation "
        f"{config.split.validation.start.isoformat()} to "
        f"{config.split.validation.end.isoformat()}; test "
        f"{config.split.test.start.isoformat()} to "
        f"{config.split.test.end.isoformat()}",
        *_cost_lines(config.replay),
        f"- Impact horizon: {config.impact_horizon_ms} ms (ex-post diagnostic only)",
        f"- Target sizes: {', '.join(_size(size) for size in study.sizes)}",
        f"- Parameters frozen from the reference size: {_size(study.reference_size)} "
        "(selected on validation, then replayed unchanged at every size)",
        f"- Break-even threshold: {study.threshold_bps} bps of implementation "
        "shortfall, judged on the interval's lower bound",
        f"- Parameter selection metric: {config.selection_metric}",
        "",
        "## Break-even",
        "",
        "| Strategy | Threshold (bps) | Largest size below | First size above | Verdict |",
        "|---|---:|---:|---:|---|",
    ]
    for item in study.break_even:
        if item.above_size is None:
            verdict = "not reached within the tested sizes"
        elif item.below_size is None:
            verdict = "threshold already crossed at the smallest size"
        else:
            verdict = f"between {item.below_size} and {item.above_size}"
        lines.append(
            f"| {item.strategy} | {_format(item.threshold_bps)} | "
            f"{_size(item.below_size)} | {_size(item.above_size)} | {verdict} |"
        )
    lines.extend(
        [
            "",
            f"## Held-out curve ({confidence} shortfall intervals)",
            "",
            "_Each row is the selected configuration replayed on that size's test "
            "segment; parameter selection used validation only._",
            "",
            "| Strategy | Target | Selected | IS (bps) | IS interval | Fill rate | "
            "Impact (bps) | Fees | PnL |",
            "|---|---:|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for point in sorted(study.points, key=lambda item: (item.strategy, item.size)):
        lines.append(
            f"| {point.strategy} | {_size(point.size)} | "
            f"{_parameters_label(point.selected)} | "
            f"{_format(point.test_interval.point if point.test_interval else None)} | "
            f"{_interval_cell(point.test_interval)} | "
            f"{_format(point.fill_rate, percent=True)} | "
            f"{_format(point.market_impact_proxy_bps, places=2)} | "
            f"{_format(point.fees, places=2)} | {_format(point.total_pnl, places=2)} |"
        )
    lines.extend(
        [
            "",
            "## Interpretation limits",
            "",
            "- The curve measures this synthetic stream, fee schedule and replay "
            "model. It is not a venue capacity estimate.",
            "- Break-even is a bracket between tested sizes; it is not interpolated, "
            "because the fill model is discrete.",
            "- The interval resamples fills and holds the unfilled remainder fixed, "
            "so it measures fill-path noise, not model or regime risk.",
        ]
    )
    lines.extend(f"- {note}" for note in study.notes)
    lines.extend(
        [
            "",
            "## Code provenance",
            "",
            f"Generated by `{code_label()}`. The `code` block records the package "
            "version, Python version, and platform, plus the commit when "
            "`LOB_LAB_COMMIT` is set.",
            "",
        ]
    )
    return "\n".join(lines)


def write_capacity_report(study: CapacityStudy, output_dir: str | Path) -> Path:
    """Write ``capacity.json`` and ``capacity_report.md``."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "capacity.json").write_text(
        json.dumps(study.to_dict(), indent=2), encoding="utf-8"
    )
    report_path = out / "capacity_report.md"
    report_path.write_text(markdown_report(study), encoding="utf-8")
    return report_path