"""Execution-model sensitivity: how much results move with latency and queue rules.

A replay result is conditional on its execution model. This study replays the
same strategies on the same events under several latency samplers and queue
models and reports every scenario side by side, plus the spread between the
most and least favourable scenario per metric. A wide spread means a headline
number is driven by an assumption rather than by the strategy.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path

from .analytics import compute_performance, compute_tca
from .code_provenance import code_label, code_provenance
from .execution_models import LatencySampler, QueueModel
from .market_data import MarketEvent
from .models import Side, as_decimal
from .replay import ReplayAgent, ReplayConfig, ReplayResult, ReplaySimulator
from .report_schema import SCHEMA_VERSION
from .walkforward import DISCLAIMER

#: Metrics reported for every strategy, in table order.
BASE_METRICS = (
    "fills",
    "maker_quantity",
    "taker_quantity",
    "total_pnl",
    "max_drawdown",
    "inventory_risk_rms",
    "fees",
)
#: Extra metrics for strategies with a side and target quantity.
TCA_METRICS = ("fill_rate", "implementation_shortfall_bps")


@dataclass(frozen=True, slots=True)
class SensitivityScenario:
    """One execution-model assumption set."""

    name: str
    latency: LatencySampler
    queue: QueueModel = field(default_factory=QueueModel)

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("scenario name must be non-empty")

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "latency": self.latency.to_dict(),
            "queue": self.queue.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class SensitivityStrategy:
    """A strategy to replay under every scenario.

    ``factory(events, seed)`` must return a fresh agent. ``side`` and
    ``target_quantity`` are optional; with both, the study adds fill rate and
    implementation shortfall.
    """

    name: str
    factory: Callable[[tuple[MarketEvent, ...], int], ReplayAgent]
    side: Side | None = None
    target_quantity: Decimal | int | float | str | None = None

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("strategy name must be non-empty")
        if (self.side is None) != (self.target_quantity is None):
            raise ValueError("side and target_quantity must be given together")
        if self.target_quantity is not None:
            quantity = as_decimal(self.target_quantity, name="target_quantity")
            if quantity <= 0:
                raise ValueError("target_quantity must be positive")
            object.__setattr__(self, "target_quantity", quantity)

    @property
    def metrics(self) -> tuple[str, ...]:
        return BASE_METRICS + (TCA_METRICS if self.side is not None else ())


@dataclass(frozen=True, slots=True)
class SensitivityConfig:
    """Shared costs, seeds and scenarios for one study."""

    scenarios: tuple[SensitivityScenario, ...]
    seeds: tuple[int, ...]
    replay: ReplayConfig = field(default_factory=ReplayConfig)
    impact_horizon_ms: int = 1000
    data_source: str = "unspecified market event source"
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        scenarios = tuple(self.scenarios)
        if len(scenarios) < 2:
            raise ValueError("a sensitivity study needs at least two scenarios")
        names = [scenario.name for scenario in scenarios]
        if len(set(names)) != len(names):
            raise ValueError("scenario names must be distinct")
        seeds = tuple(self.seeds)
        if not seeds or len(set(seeds)) != len(seeds):
            raise ValueError("seeds must be non-empty and distinct")
        if not self.data_source.strip():
            raise ValueError("data_source must be non-empty")
        object.__setattr__(self, "scenarios", scenarios)
        object.__setattr__(self, "seeds", seeds)


@dataclass(frozen=True, slots=True)
class SensitivityCell:
    """One strategy under one scenario: per-seed and mean metrics."""

    strategy: str
    scenario: str
    per_seed: tuple[tuple[int, dict[str, Decimal | None]], ...]

    def mean(self, metric: str) -> Decimal | None:
        values = [metrics[metric] for _, metrics in self.per_seed if metrics[metric] is not None]
        if not values:
            return None
        return sum(values, Decimal("0")) / len(values)


@dataclass(frozen=True, slots=True)
class SensitivityStudy:
    """Every cell of a study plus the configuration that produced it."""

    config: SensitivityConfig
    strategies: tuple[SensitivityStrategy, ...]
    cells: tuple[SensitivityCell, ...]

    def cell(self, strategy: str, scenario: str) -> SensitivityCell:
        for cell in self.cells:
            if cell.strategy == strategy and cell.scenario == scenario:
                return cell
        raise KeyError((strategy, scenario))

    def spread(self, strategy: SensitivityStrategy, metric: str) -> dict[str, object]:
        """Lowest and highest scenario mean for one metric, and their difference."""
        values = [
            (self.cell(strategy.name, scenario.name).mean(metric), scenario.name)
            for scenario in self.config.scenarios
        ]
        present = [(value, name) for value, name in values if value is not None]
        if not present:
            return {"metric": metric, "low": None, "high": None, "range": None,
                    "low_scenario": None, "high_scenario": None}
        low = min(present, key=lambda item: item[0])
        high = max(present, key=lambda item: item[0])
        return {
            "metric": metric,
            "low": _text(low[0]),
            "low_scenario": low[1],
            "high": _text(high[0]),
            "high_scenario": high[1],
            "range": _text(high[0] - low[0]),
        }

    def to_dict(self) -> dict[str, object]:
        config = self.config
        replay = config.replay
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "execution_sensitivity",
            "disclaimer": DISCLAIMER,
            "code": code_provenance(),
            "data_source": config.data_source,
            "seeds": list(config.seeds),
            "costs": {
                "maker_fee_bps": _text(replay.maker_fee_bps),
                "taker_fee_bps": _text(replay.taker_fee_bps),
                "slippage_bps": _text(replay.slippage_bps),
                "slippage_ticks": _text(replay.slippage_ticks),
                "price_tick": _text(replay.price_tick),
                "impact_horizon_ms": config.impact_horizon_ms,
            },
            "scenarios": [scenario.to_dict() for scenario in config.scenarios],
            "strategies": [
                {
                    "name": strategy.name,
                    "side": None if strategy.side is None else strategy.side.value,
                    "target_quantity": _text(strategy.target_quantity),
                    "metrics": list(strategy.metrics),
                    "cells": [
                        _cell_dict(self.cell(strategy.name, scenario.name), strategy)
                        for scenario in config.scenarios
                    ],
                    "spread": [self.spread(strategy, metric) for metric in strategy.metrics],
                }
                for strategy in self.strategies
            ],
            "notes": list(config.notes),
        }


def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _cell_dict(cell: SensitivityCell, strategy: SensitivityStrategy) -> dict[str, object]:
    return {
        "scenario": cell.scenario,
        "mean": {metric: _text(cell.mean(metric)) for metric in strategy.metrics},
        "per_seed": [
            {"seed": seed, **{metric: _text(metrics[metric]) for metric in strategy.metrics}}
            for seed, metrics in cell.per_seed
        ],
    }


def _measure(
    strategy: SensitivityStrategy,
    result: ReplayResult,
    events: tuple[MarketEvent, ...],
    impact_horizon_ms: int,
) -> dict[str, Decimal | None]:
    performance = compute_performance(result)
    maker = sum((fill.quantity for fill in result.fills if fill.maker), Decimal("0"))
    taker = sum((fill.quantity for fill in result.fills if not fill.maker), Decimal("0"))
    metrics: dict[str, Decimal | None] = {
        "fills": Decimal(len(result.fills)),
        "maker_quantity": maker,
        "taker_quantity": taker,
        "total_pnl": performance.total_pnl,
        "max_drawdown": performance.max_drawdown,
        "inventory_risk_rms": performance.inventory_risk_rms,
        "fees": performance.fees_paid,
    }
    if strategy.side is not None and strategy.target_quantity is not None:
        tca = compute_tca(
            result,
            side=strategy.side,
            target_quantity=strategy.target_quantity,
            market_events=events,
            impact_horizon_ms=impact_horizon_ms,
        )
        metrics["fill_rate"] = tca.fill_rate
        metrics["implementation_shortfall_bps"] = tca.implementation_shortfall_bps
    return metrics


def run_execution_sensitivity(
    config: SensitivityConfig,
    strategies: Sequence[SensitivityStrategy],
    event_source: Callable[[int], Iterable[MarketEvent]],
) -> SensitivityStudy:
    """Replay every strategy under every scenario for every seed.

    Each scenario uses ``config.replay`` with only its latency and queue model
    swapped in, and the run seed as the replay seed, so scenarios differ in the
    execution model alone.
    """
    if not strategies:
        raise ValueError("at least one strategy is required")
    names = [strategy.name for strategy in strategies]
    if len(set(names)) != len(names):
        raise ValueError("strategy names must be distinct")
    streams = {seed: tuple(event_source(seed)) for seed in config.seeds}
    cells: list[SensitivityCell] = []
    for strategy in strategies:
        for scenario in config.scenarios:
            per_seed: list[tuple[int, dict[str, Decimal | None]]] = []
            for seed in config.seeds:
                events = streams[seed]
                replay_config = replace(
                    config.replay, latency=scenario.latency, queue=scenario.queue, seed=seed
                )
                result = ReplaySimulator(replay_config).run(
                    events, strategy.factory(events, seed)
                )
                per_seed.append(
                    (seed, _measure(strategy, result, events, config.impact_horizon_ms))
                )
            cells.append(SensitivityCell(strategy.name, scenario.name, tuple(per_seed)))
    return SensitivityStudy(config=config, strategies=tuple(strategies), cells=tuple(cells))


_LABELS = {
    "fills": ("Fills", 2),
    "maker_quantity": ("Maker qty", 2),
    "taker_quantity": ("Taker qty", 2),
    "total_pnl": ("PnL", 4),
    "max_drawdown": ("Max drawdown", 4),
    "inventory_risk_rms": ("Inventory RMS", 2),
    "fees": ("Fees", 4),
    "fill_rate": ("Fill rate", 2),
    "implementation_shortfall_bps": ("IS (bps)", 2),
}


def _cell(value: Decimal | None, metric: str) -> str:
    if value is None:
        return "n/a"
    if metric == "fill_rate":
        return f"{value:.2%}"
    return f"{value:.{_LABELS[metric][1]}f}"


def _markdown(study: SensitivityStudy) -> str:
    config = study.config
    replay = config.replay
    lines = [
        "# Execution-model sensitivity report",
        "",
        f"> {DISCLAIMER}",
        "",
        "Every row replays the same strategy on the same events and seeds; only "
        "the latency sampler and the passive-queue model change. The spread table "
        "shows how far each metric moves between the least and most favourable "
        "scenario.",
        "",
        "## Inputs",
        "",
        f"- Data source: {config.data_source}",
        f"- Seeds: {', '.join(str(seed) for seed in config.seeds)}",
        f"- Costs: maker fee {replay.maker_fee_bps} bps, taker fee {replay.taker_fee_bps} "
        f"bps, slippage {replay.slippage_bps} bps plus {replay.slippage_ticks} tick(s) "
        f"of {replay.price_tick}",
        "",
        "## Scenarios",
        "",
        "| Scenario | Latency | Passive queue |",
        "|---|---|---|",
    ]
    for scenario in config.scenarios:
        lines.append(
            f"| {scenario.name} | {scenario.latency.describe()} | "
            f"{scenario.queue.describe()} |"
        )
    for strategy in study.strategies:
        metrics = strategy.metrics
        header = " | ".join(_LABELS[metric][0] for metric in metrics)
        lines.extend(
            [
                "",
                f"## {strategy.name}",
                "",
                "_Means across seeds._",
                "",
                f"| Scenario | {header} |",
                "|---|" + "---:|" * len(metrics),
            ]
        )
        for scenario in config.scenarios:
            cell = study.cell(strategy.name, scenario.name)
            values = " | ".join(_cell(cell.mean(metric), metric) for metric in metrics)
            lines.append(f"| {scenario.name} | {values} |")
        lines.extend(
            [
                "",
                "| Metric | Low | Scenario | High | Scenario | Range |",
                "|---|---:|---|---:|---|---:|",
            ]
        )
        for metric in metrics:
            spread = study.spread(strategy, metric)
            low = None if spread["low"] is None else Decimal(str(spread["low"]))
            high = None if spread["high"] is None else Decimal(str(spread["high"]))
            width = None if spread["range"] is None else Decimal(str(spread["range"]))
            lines.append(
                f"| {_LABELS[metric][0]} | {_cell(low, metric)} | "
                f"{spread['low_scenario'] or 'n/a'} | {_cell(high, metric)} | "
                f"{spread['high_scenario'] or 'n/a'} | {_cell(width, metric)} |"
            )
    if config.notes:
        lines.extend(["", "## Notes", ""])
        lines.extend(f"- {note}" for note in config.notes)
    lines.extend(
        [
            "",
            "## Interpretation limits",
            "",
            "- The probabilistic queue model is a parameterized assumption. Its "
            "power is not calibrated here: that needs order-level (L3) data or "
            "the strategy's own passive fills.",
            "- Empirical latency resamples measured delays independently; it does "
            "not reproduce bursts of correlated slowness or delays outside the "
            "measured range.",
            "- Top-of-book replay with displayed-size fills; no full depth or "
            "venue rules.",
            f"- {DISCLAIMER}",
            "",
            "## Code provenance",
            "",
            f"Generated by `{code_label()}`. The `code` block in "
            "`execution_sensitivity.json` records the package version, Python "
            "version, and platform, plus the commit when `LOB_LAB_COMMIT` is set.",
            "",
        ]
    )
    return "\n".join(lines)


def write_execution_sensitivity_report(
    study: SensitivityStudy, output_dir: str | Path
) -> Path:
    """Write ``execution_sensitivity.json`` and its Markdown report."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "execution_sensitivity.json").write_text(
        json.dumps(study.to_dict(), indent=2), encoding="utf-8"
    )
    path = out / "execution_sensitivity_report.md"
    path.write_text(_markdown(study), encoding="utf-8")
    return path
