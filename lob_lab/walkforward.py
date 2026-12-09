"""Chronological walk-forward evaluation with an untouched held-out test segment.

The workflow fixes three explicit, non-overlapping time windows (train,
validation, test), runs strategy parameter selection only on the validation
window, and then evaluates the single selected configuration on the test
window. Test events are never passed to a selection run, so test results are
not influenced by parameter choice.

Every run records its seed, data source, split boundaries, replay assumptions,
and metrics so a report can be reproduced from the machine-readable output.
Results from synthetic data exercise the software and its assumptions; they do
not establish profitability or a real-market trading edge.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from .analytics import analyze_experiment
from .datasets import DatasetProvenance
from .market_data import EventType, MarketEvent
from .models import Side, as_decimal
from .replay import ReplayAgent, ReplayConfig, ReplaySimulator

SCHEMA_VERSION = 1

DISCLAIMER = (
    "Synthetic results exercise the software and its stated assumptions. They do not "
    "establish profitability, a real-market trading edge, or any expectation about "
    "live execution."
)

SEGMENT_ORDER = ("train", "validation", "test")

#: Metrics copied from existing analytics into each run record.
METRIC_FIELDS = (
    "target_quantity",
    "filled_quantity",
    "fill_rate",
    "average_fill_price",
    "implementation_shortfall",
    "implementation_shortfall_bps",
    "slippage_bps",
    "market_impact_proxy_bps",
    "turnover",
    "fees",
    "total_pnl",
    "max_drawdown",
    "inventory_risk_rms",
)

#: Metrics that may drive validation-only parameter selection.
HIGHER_IS_BETTER = frozenset({"total_pnl", "fill_rate"})
SELECTION_METRICS = (
    "implementation_shortfall_bps",
    "total_pnl",
    "max_drawdown",
    "fill_rate",
)

def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class Segment:
    """A half-open evaluation window ``[start, end)``."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        _require_aware(self.start, "segment start")
        _require_aware(self.end, "segment end")
        if self.end <= self.start:
            raise ValueError("segment end must be after its start")

    def contains(self, timestamp: datetime) -> bool:
        """Return True when ``timestamp`` belongs to this half-open window."""
        return self.start <= timestamp < self.end

    def to_dict(self) -> dict[str, str]:
        return {"start": self.start.isoformat(), "end": self.end.isoformat()}


#: ``factory(observed_window, parameters, seed)`` returns a fresh replay agent.
AgentFactory = Callable[[Segment, Mapping[str, object], int], ReplayAgent]


@dataclass(frozen=True, slots=True)
class WalkForwardSplit:
    """Chronological train/validation/test boundaries.

    Segments must be strictly ordered and non-overlapping. Contiguous windows
    (``train.end == validation.start``) and gaps between windows are both
    allowed. The test window is the only segment whose results are treated as
    out-of-sample.
    """

    train: Segment
    validation: Segment
    test: Segment

    def __post_init__(self) -> None:
        if self.train.end > self.validation.start:
            raise ValueError(
                "train and validation segments overlap or are out of order; "
                "train must end at or before validation starts"
            )
        if self.validation.end > self.test.start:
            raise ValueError(
                "validation and test segments overlap or are out of order; "
                "validation must end at or before test starts"
            )

    def segments(self) -> tuple[tuple[str, Segment], ...]:
        """Return segments as ``(role, segment)`` pairs in chronological order."""
        return (
            ("train", self.train),
            ("validation", self.validation),
            ("test", self.test),
        )

    def to_dict(self) -> dict[str, dict[str, str]]:
        return {role: segment.to_dict() for role, segment in self.segments()}


def partition_events(
    events: Iterable[MarketEvent], split: WalkForwardSplit
) -> dict[str, tuple[MarketEvent, ...]]:
    """Split a timestamp-sorted event stream into train/validation/test tuples.

    Every event must fall inside exactly one declared window; events outside the
    declared range are rejected instead of silently dropped, because dropped
    data would make the recorded boundaries misleading.
    """
    ordered = tuple(events)
    if not ordered:
        raise ValueError("walk-forward evaluation requires at least one market event")
    for previous, current in zip(ordered, ordered[1:]):
        if current.timestamp < previous.timestamp:
            raise ValueError("walk-forward events must be sorted by timestamp")

    buckets: dict[str, list[MarketEvent]] = {role: [] for role in SEGMENT_ORDER}
    outside: list[MarketEvent] = []
    for event in ordered:
        for role, segment in split.segments():
            if segment.contains(event.timestamp):
                buckets[role].append(event)
                break
        else:
            outside.append(event)

    if outside:
        first, last = outside[0].timestamp, outside[-1].timestamp
        raise ValueError(
            f"{len(outside)} market event(s) fall outside the declared train/validation/test "
            f"windows (first {first.isoformat()}, last {last.isoformat()}); extend the split "
            "boundaries to cover the data"
        )
    for role in SEGMENT_ORDER:
        if not buckets[role]:
            raise ValueError(f"{role} segment contains no market events")
    return {role: tuple(events) for role, events in buckets.items()}


def _observed_window(events: Sequence[MarketEvent]) -> Segment:
    """Return the event span handed to strategy factories for one segment.

    Schedules (TWAP/VWAP) must end inside the available data, so they receive
    the observed first/last event timestamps rather than the declared boundary.
    """
    first = events[0].timestamp
    last = events[-1].timestamp
    if last <= first:
        last = first + timedelta(milliseconds=1)
    return Segment(first, last)


def estimate_volume_profile(
    events: Iterable[MarketEvent], buckets: int = 10
) -> tuple[Decimal, ...]:
    """Estimate an ex-ante trade-volume profile from one event segment.

    Normal intended use is to fit this curve on the train segment only and pass
    it unchanged to validation and test strategies, so the curve cannot see
    later data. The returned weights are non-negative and sum to one.
    """
    if buckets <= 0:
        raise ValueError("buckets must be positive")
    ordered = tuple(events)
    trades = [
        event
        for event in ordered
        if event.event_type is EventType.TRADE and (event.quantity or Decimal("0")) > 0
    ]
    if not trades:
        raise ValueError("volume profile requires at least one trade with positive quantity")
    start = min(event.timestamp for event in ordered)
    end = max(event.timestamp for event in ordered)
    if end <= start:
        raise ValueError("volume profile requires a non-zero time span")
    bucket_width = (end - start) / buckets
    weights = [Decimal("0")] * buckets
    for trade in trades:
        index = int((trade.timestamp - start) / bucket_width)
        index = min(buckets - 1, max(0, index))
        weights[index] += trade.quantity or Decimal("0")
    total = sum(weights, Decimal("0"))
    if total <= 0:
        raise ValueError("volume profile requires positive trade volume")
    return tuple(weight / total for weight in weights)


def _parameters_tuple(parameters: Mapping[str, object]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((str(key), str(value)) for key, value in parameters.items()))


@dataclass(frozen=True, slots=True)
class StrategyFamily:
    """One comparable strategy plus the parameter sets allowed for selection.

    The factory receives the segment's observed event span, a copy of one
    candidate parameter mapping, and the run seed. It must return a fresh agent;
    replay agents carry mutable state and are never reused across runs.
    """

    name: str
    factory: AgentFactory
    parameter_sets: tuple[Mapping[str, object], ...] = ({},)

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("strategy name must be non-empty")
        if not callable(self.factory):
            raise ValueError("strategy factory must be callable")
        sets = tuple(dict(item) for item in self.parameter_sets)
        if not sets:
            raise ValueError("strategy requires at least one parameter set")
        keys = [_parameters_tuple(item) for item in sets]
        if len(set(keys)) != len(keys):
            raise ValueError(f"duplicate parameter sets for strategy {self.name!r}")
        object.__setattr__(self, "parameter_sets", sets)


def _normalize_evaluation_inputs(
    side: Side,
    target_quantity: Decimal | int | float | str,
    seeds: tuple[int, ...],
) -> tuple[Side, Decimal, tuple[int, ...]]:
    """Validate and normalize the fields shared by split and rolling configs."""
    side = Side(side)
    target = as_decimal(target_quantity, name="target_quantity")
    if target <= 0:
        raise ValueError("target_quantity must be positive")
    seeds = tuple(seeds)
    if not seeds:
        raise ValueError("at least one seed is required")
    if any(not isinstance(seed, int) or isinstance(seed, bool) for seed in seeds):
        raise ValueError("seeds must be integers")
    if len(set(seeds)) != len(seeds):
        raise ValueError("seeds must be distinct")
    return side, target, seeds


def _check_reporting_assumptions(
    impact_horizon_ms: int, selection_metric: str, data_source: str
) -> None:
    if impact_horizon_ms < 0:
        raise ValueError("impact_horizon_ms must be non-negative")
    if selection_metric not in SELECTION_METRICS:
        raise ValueError(f"selection_metric must be one of {sorted(SELECTION_METRICS)}")
    if not data_source or not data_source.strip():
        raise ValueError("data_source must describe the event source")


@dataclass(frozen=True, slots=True)
class WalkForwardConfig:
    """Evaluation assumptions shared by every strategy and seed."""

    split: WalkForwardSplit
    side: Side
    target_quantity: Decimal | int | float | str
    seeds: tuple[int, ...] = (7,)
    replay: ReplayConfig = field(default_factory=ReplayConfig)
    impact_horizon_ms: int = 1000
    selection_metric: str = "implementation_shortfall_bps"
    data_source: str = "unspecified market event source"
    provenance: DatasetProvenance | None = None

    def __post_init__(self) -> None:
        side, target, seeds = _normalize_evaluation_inputs(
            self.side, self.target_quantity, self.seeds
        )
        object.__setattr__(self, "side", side)
        object.__setattr__(self, "target_quantity", target)
        object.__setattr__(self, "seeds", seeds)
        _check_reporting_assumptions(
            self.impact_horizon_ms, self.selection_metric, self.data_source
        )
        if self.provenance is not None and not isinstance(
            self.provenance, DatasetProvenance
        ):
            raise ValueError("provenance must be a DatasetProvenance or None")


@dataclass(frozen=True, slots=True)
class RunRecord:
    """Metrics from one strategy, segment, and seed combination."""

    segment: str
    strategy: str
    parameters: tuple[tuple[str, str], ...]
    seed: int
    target_quantity: Decimal
    filled_quantity: Decimal
    fill_rate: Decimal
    average_fill_price: Decimal | None
    implementation_shortfall: Decimal | None
    implementation_shortfall_bps: Decimal | None
    slippage_bps: Decimal | None
    market_impact_proxy_bps: Decimal | None
    turnover: Decimal
    fees: Decimal
    total_pnl: Decimal
    max_drawdown: Decimal
    inventory_risk_rms: Decimal

    def metric(self, name: str) -> Decimal | None:
        """Return one recorded metric by name."""
        if name not in METRIC_FIELDS:
            raise KeyError(f"unknown metric {name!r}")
        return getattr(self, name)


@dataclass(frozen=True, slots=True)
class CandidateScore:
    """Validation-only score for one candidate parameter set."""

    parameters: tuple[tuple[str, str], ...]
    mean_score: Decimal | None


@dataclass(frozen=True, slots=True)
class SelectionRecord:
    """The candidate chosen from validation runs for one strategy."""

    strategy: str
    selected: tuple[tuple[str, str], ...]
    selected_score: Decimal | None
    candidates: tuple[CandidateScore, ...]


@dataclass(frozen=True, slots=True)
class SeedPartition:
    """Event counts and content fingerprints for one seed's data."""

    seed: int
    counts: tuple[tuple[str, int], ...]
    fingerprints: tuple[tuple[str, str], ...]

    @property
    def validation_fingerprint(self) -> str:
        """Content fingerprint of the validation events for this seed."""
        return dict(self.fingerprints)["validation"]

    @property
    def test_fingerprint(self) -> str:
        """Content fingerprint of the held-out test events for this seed."""
        return dict(self.fingerprints)["test"]

    def to_dict(self) -> dict[str, object]:
        return {
            "seed": self.seed,
            "events": dict(self.counts),
            "fingerprints": dict(self.fingerprints),
        }


@dataclass(frozen=True, slots=True)
class WalkForwardResult:
    """Complete, reproducible output of one walk-forward evaluation."""

    config: WalkForwardConfig
    partitions: tuple[SeedPartition, ...]
    selections: tuple[SelectionRecord, ...]
    train_runs: tuple[RunRecord, ...]
    validation_runs: tuple[RunRecord, ...]
    test_runs: tuple[RunRecord, ...]

    def runs_for(self, segment: str) -> tuple[RunRecord, ...]:
        """Return run records for ``train``, ``validation``, or ``test``."""
        mapping = {
            "train": self.train_runs,
            "validation": self.validation_runs,
            "test": self.test_runs,
        }
        if segment not in mapping:
            raise ValueError(f"unknown segment {segment!r}")
        return mapping[segment]

    def mean_metrics(self, segment: str) -> tuple[dict[str, object], ...]:
        """Mean metrics per strategy/parameter set for one segment."""
        summaries = []
        for (strategy, parameters), runs in _group(self.runs_for(segment)):
            summaries.append(
                {
                    "strategy": strategy,
                    "parameters": dict(parameters),
                    "seeds": [run.seed for run in runs],
                    "mean": _mean_metrics(runs),
                }
            )
        return tuple(summaries)

    def to_dict(self) -> dict[str, object]:
        """Return the machine-readable result, including all provenance."""
        config = self.config
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "walk_forward_evaluation",
            "disclaimer": DISCLAIMER,
            "data_source": config.data_source,
            "side": config.side.value,
            "target_quantity": _text(config.target_quantity),
            "seeds": list(config.seeds),
            "selection_metric": config.selection_metric,
            "selection_direction": (
                "higher_is_better"
                if config.selection_metric in HIGHER_IS_BETTER
                else "lower_is_better"
            ),
            "split": config.split.to_dict(),
            "assumptions": {
                "impact_horizon_ms": config.impact_horizon_ms,
                "replay": _replay_dict(config.replay),
            },
            "provenance": _provenance_dict(config.provenance),
            "partitions": [item.to_dict() for item in self.partitions],
            "strategies": [
                {
                    "name": selection.strategy,
                    "selected_parameters": dict(selection.selected),
                    "validation_score": _text(selection.selected_score),
                    "candidates": [
                        {
                            "parameters": dict(candidate.parameters),
                            "mean_validation_score": _text(candidate.mean_score),
                        }
                        for candidate in selection.candidates
                    ],
                }
                for selection in self.selections
            ],
            "results": {
                segment: list(self.mean_metrics(segment)) for segment in SEGMENT_ORDER
            },
            "runs": [
                _run_dict(run)
                for run in (*self.train_runs, *self.validation_runs, *self.test_runs)
            ],
        }


def _replay_dict(config: ReplayConfig) -> dict[str, object]:
    return {
        "maker_fee_bps": _text(config.maker_fee_bps),
        "taker_fee_bps": _text(config.taker_fee_bps),
        "slippage_bps": _text(config.slippage_bps),
        "slippage_ticks": _text(config.slippage_ticks),
        "price_tick": _text(config.price_tick),
        "latency": {
            "market_data_ms": config.latency.market_data_ms,
            "order_ms": config.latency.order_ms,
            "cancel_ms": config.latency.cancel_ms,
            "jitter_ms": config.latency.jitter_ms,
        },
    }


def _text(value: object) -> str | None:
    return None if value is None else str(value)


def _mean(values: Iterable[Decimal | None]) -> Decimal | None:
    present = [value for value in values if value is not None]
    if not present:
        return None
    return sum(present, Decimal("0")) / Decimal(len(present))


def _mean_metrics(runs: Sequence[RunRecord]) -> dict[str, str | None]:
    return {name: _text(_mean(run.metric(name) for run in runs)) for name in METRIC_FIELDS}


def _run_dict(run: RunRecord) -> dict[str, object]:
    return {
        "segment": run.segment,
        "strategy": run.strategy,
        "parameters": dict(run.parameters),
        "seed": run.seed,
        **{name: _text(run.metric(name)) for name in METRIC_FIELDS},
    }


def _group(
    runs: Sequence[RunRecord],
) -> list[tuple[tuple[str, tuple[tuple[str, str], ...]], list[RunRecord]]]:
    groups: dict[tuple[str, tuple[tuple[str, str], ...]], list[RunRecord]] = {}
    for run in runs:
        groups.setdefault((run.strategy, run.parameters), []).append(run)
    return list(groups.items())


def _fingerprint(events: Sequence[MarketEvent]) -> str:
    digest = hashlib.sha256()
    for event in events:
        digest.update(repr(event).encode("utf-8"))
        digest.update(b"|")
    return digest.hexdigest()[:16]


class _GuardedAgent:
    """Fail loudly if replay ever delivers an event outside the declared window."""

    def __init__(self, agent: ReplayAgent, segment: Segment, role: str) -> None:
        self._agent = agent
        self._segment = segment
        self._role = role

    def on_event(self, event: MarketEvent, context):  # noqa: ANN001 - protocol shape
        if not self._segment.contains(event.timestamp):
            raise RuntimeError(
                f"{self._role} strategy received an event outside its declared window; "
                "walk-forward isolation is broken"
            )
        return self._agent.on_event(event, context)


def _record(
    *,
    role: str,
    family: StrategyFamily,
    parameters: tuple[tuple[str, str], ...],
    seed: int,
    analysis,
) -> RunRecord:
    tca, performance = analysis.tca, analysis.performance
    return RunRecord(
        segment=role,
        strategy=family.name,
        parameters=parameters,
        seed=seed,
        target_quantity=tca.target_quantity,
        filled_quantity=tca.filled_quantity,
        fill_rate=tca.fill_rate,
        average_fill_price=tca.average_fill_price,
        implementation_shortfall=tca.implementation_shortfall,
        implementation_shortfall_bps=tca.implementation_shortfall_bps,
        slippage_bps=tca.slippage_bps,
        market_impact_proxy_bps=tca.market_impact_proxy_bps,
        turnover=tca.turnover,
        fees=tca.fees,
        total_pnl=performance.total_pnl,
        max_drawdown=performance.max_drawdown,
        inventory_risk_rms=performance.inventory_risk_rms,
    )


def _execute(
    *,
    role: str,
    family: StrategyFamily,
    parameters: Mapping[str, object],
    seed: int,
    events: Sequence[MarketEvent],
    declared: Segment,
    config: WalkForwardConfig,
) -> RunRecord:
    window = _observed_window(events)
    agent = family.factory(window, dict(parameters), seed)
    guarded = _GuardedAgent(agent, declared, role)
    replay = ReplaySimulator(replace(config.replay, seed=seed))
    result = replay.run(events, guarded)
    analysis = analyze_experiment(
        family.name,
        result,
        side=config.side,
        target_quantity=config.target_quantity,
        market_events=events,
        impact_horizon_ms=config.impact_horizon_ms,
    )
    return _record(
        role=role,
        family=family,
        parameters=_parameters_tuple(parameters),
        seed=seed,
        analysis=analysis,
    )


def _rank_key(score: Decimal | None, higher_is_better: bool) -> tuple[int, Decimal]:
    if score is None:
        return (1, Decimal("0"))
    return (0, -score if higher_is_better else score)


def run_walk_forward(
    config: WalkForwardConfig,
    families: Sequence[StrategyFamily],
    event_source: Callable[[int], Iterable[MarketEvent]],
) -> WalkForwardResult:
    """Run one walk-forward evaluation.

    ``event_source(seed)`` must return the full, timestamp-sorted event stream
    for that seed. Parameter selection uses validation runs only; the selected
    configuration is then replayed once per seed on the test segment. Train runs
    of the selected configuration are reported as an in-sample reference.
    """
    if not families:
        raise ValueError("at least one strategy family is required")
    names = [family.name for family in families]
    if len(set(names)) != len(names):
        raise ValueError("strategy family names must be distinct")

    split = config.split
    prepared: list[tuple[int, dict[str, tuple[MarketEvent, ...]]]] = []
    partitions: list[SeedPartition] = []
    for seed in config.seeds:
        parts = partition_events(event_source(seed), split)
        prepared.append((seed, parts))
        partitions.append(
            SeedPartition(
                seed=seed,
                counts=tuple((role, len(parts[role])) for role in SEGMENT_ORDER),
                fingerprints=tuple(
                    (role, _fingerprint(parts[role])) for role in SEGMENT_ORDER
                ),
            )
        )

    validation_runs: list[RunRecord] = []
    selections: list[SelectionRecord] = []
    higher_is_better = config.selection_metric in HIGHER_IS_BETTER

    for family in families:
        scored: list[tuple[tuple[tuple[str, str], ...], list[RunRecord]]] = []
        for parameters in family.parameter_sets:
            runs: list[RunRecord] = []
            for seed, parts in prepared:
                runs.append(
                    _execute(
                        role="validation",
                        family=family,
                        parameters=parameters,
                        seed=seed,
                        events=parts["validation"],
                        declared=split.validation,
                        config=config,
                    )
                )
            validation_runs.extend(runs)
            scored.append((_parameters_tuple(parameters), runs))

        candidate_scores = tuple(
            CandidateScore(
                parameters=key,
                mean_score=_mean(run.metric(config.selection_metric) for run in runs),
            )
            for key, runs in scored
        )
        best_index = min(
            range(len(candidate_scores)),
            key=lambda index: _rank_key(
                candidate_scores[index].mean_score, higher_is_better
            ),
        )
        best = candidate_scores[best_index]
        selections.append(
            SelectionRecord(
                strategy=family.name,
                selected=best.parameters,
                selected_score=best.mean_score,
                candidates=candidate_scores,
            )
        )

    selected_by_name = {
        family.name: dict(selection.selected)
        for family, selection in zip(families, selections)
    }

    train_runs: list[RunRecord] = []
    test_runs: list[RunRecord] = []
    for family in families:
        parameters = selected_by_name[family.name]
        for seed, parts in prepared:
            test_runs.append(
                _execute(
                    role="test",
                    family=family,
                    parameters=parameters,
                    seed=seed,
                    events=parts["test"],
                    declared=split.test,
                    config=config,
                )
            )
            train_runs.append(
                _execute(
                    role="train",
                    family=family,
                    parameters=parameters,
                    seed=seed,
                    events=parts["train"],
                    declared=split.train,
                    config=config,
                )
            )

    return WalkForwardResult(
        config=config,
        partitions=tuple(partitions),
        selections=tuple(selections),
        train_runs=tuple(train_runs),
        validation_runs=tuple(validation_runs),
        test_runs=tuple(test_runs),
    )


def _format(value: Decimal | None, *, places: int = 4, percent: bool = False) -> str:
    """Format a report cell; the JSON keeps full-precision Decimal strings."""
    if value is None:
        return "n/a"
    return f"{value:.2%}" if percent else f"{value:.{places}f}"


def _markdown_report(result: WalkForwardResult) -> str:
    config = result.config
    split = config.split
    first = result.partitions[0]
    counts = dict(first.counts)
    variable = any(
        dict(partition.counts) != counts for partition in result.partitions[1:]
    )
    lines = [
        "# Walk-forward evaluation report",
        "",
        f"> {DISCLAIMER}",
        "",
        "## Data and split boundaries",
        "",
        f"- Data source: {config.data_source}",
        f"- Seeds: {', '.join(str(seed) for seed in config.seeds)}",
        f"- Side and target quantity: {config.side.value} {config.target_quantity}",
        f"- Parameter selection metric: {config.selection_metric} "
        f"({'higher' if config.selection_metric in HIGHER_IS_BETTER else 'lower'} is better)",
        f"- Impact horizon: {config.impact_horizon_ms} ms (ex-post diagnostic only)",
        "",
        "| Segment | Start (UTC) | End (UTC, exclusive) | Events |",
        "|---|---|---|---:|",
    ]
    for role, segment in split.segments():
        lines.append(
            f"| {role} | {segment.start.isoformat()} | {segment.end.isoformat()} | "
            f"{counts[role]}{'*' if variable else ''} |"
        )
    if variable:
        lines.append("")
        lines.append("*Event counts vary by seed for at least one segment.")
    if config.provenance is not None:
        lines.extend(_provenance_section(config.provenance))
    lines.extend(
        [
            "",
            "## Cost and latency assumptions",
            "",
            *_cost_lines(config.replay),
            "",
            "## Parameter selection (validation segment only)",
            "",
            f"| Strategy | Candidate | Mean {config.selection_metric} | Selected |",
            "|---|---|---:|---|",
        ]
    )
    for selection in result.selections:
        for candidate in selection.candidates:
            chosen = candidate.parameters == selection.selected
            lines.append(
                f"| {selection.strategy} | {_parameters_label(candidate.parameters)} | "
                f"{_format(candidate.mean_score)} | {'yes' if chosen else 'no'} |"
            )
    lines.extend(
        [
            "",
            "## Validation results (in-sample for parameter selection)",
            "",
            "_Do not treat this table as out-of-sample evidence._",
            "",
            _results_header(),
            _results_separator(),
        ]
    )
    lines.extend(_results_rows(result.mean_metrics("validation")))
    lines.extend(
        [
            "",
            "## Held-out test results",
            "",
            "_The test segment was replayed only after parameters were fixed from the "
            "validation segment._",
            "",
            _results_header(),
            _results_separator(),
        ]
    )
    lines.extend(_results_rows(result.mean_metrics("test")))
    lines.extend(
        [
            "",
            "## Train reference",
            "",
            "_Selected configurations replayed on the train segment for an in-sample "
            "reference; no selection decision used these numbers._",
            "",
            _results_header(),
            _results_separator(),
        ]
    )
    lines.extend(_results_rows(result.mean_metrics("train")))
    lines.extend(
        [
            "",
            "## Reproducibility",
            "",
            "| Seed | Train events | Validation events | Test events | Test fingerprint |",
            "|---|---:|---:|---:|---|",
        ]
    )
    for partition in result.partitions:
        by_role = dict(partition.counts)
        lines.append(
            f"| {partition.seed} | {by_role['train']} | {by_role['validation']} | "
            f"{by_role['test']} | `{partition.test_fingerprint}` |"
        )
    lines.extend(
        [
            "",
            "## Interpretation limits",
            "",
            "- Results come from a top-of-book replay with displayed-size fills and a "
            "queue-ahead estimate; full depth and cancellations are not reconstructed.",
            "- Fees, slippage, and latency are configuration assumptions, not venue data.",
            "- Parameter selection uses the validation segment only; the reported test "
            "segment is replayed once per seed with the selected configuration.",
            "- A single train/validation/test split is not a rolling walk-forward; regime "
            "change across windows is not modeled.",
            f"- {DISCLAIMER}",
            "",
        ]
    )
    return "\n".join(lines)


def _parameters_label(parameters: tuple[tuple[str, str], ...]) -> str:
    if not parameters:
        return "default"
    return ", ".join(f"{key}={value}" for key, value in parameters)


def _results_header() -> str:
    return (
        "| Strategy | Filled / target | Fill rate | IS (bps) | Fees | Inventory RMS | "
        "PnL | Max drawdown |"
    )


def _results_separator() -> str:
    return "|---|---:|---:|---:|---:|---:|---:|---:|"


def _provenance_dict(
    provenance: DatasetProvenance | None,
) -> dict[str, object] | None:
    return None if provenance is None else provenance.to_dict()


def _provenance_section(provenance: DatasetProvenance) -> list[str]:
    """Render the recorded-input audit trail shared by both reports."""
    policies = provenance.load_options
    lines = [
        "",
        "## Data provenance",
        "",
        f"- Symbol: {provenance.symbol}",
        f"- Normalized events: {provenance.event_count}",
        f"- Event window: {provenance.first_timestamp.isoformat()} to "
        f"{provenance.last_timestamp.isoformat()}",
        f"- Event stream SHA-256: `{provenance.events_sha256}`",
        f"- Load policies: missing={policies.get('missing')}, "
        f"invalid={policies.get('invalid')}, duplicates={policies.get('duplicates')}, "
        f"out_of_order={policies.get('out_of_order')}, "
        f"epoch_unit={policies.get('epoch_unit')}, "
        f"symbol_filter={policies.get('symbol_filter')}",
        "- Recorded events are identical for every seed; seeds vary seeded replay "
        "latency jitter only, so runs coincide when jitter cannot change a fill.",
        "",
        "| Role | Path | Format | SHA-256 | Rows read | Rows accepted | "
        "Dropped missing / invalid / duplicate |",
        "|---|---|---|---|---:|---:|---:|",
    ]
    for item in provenance.files:
        lines.append(
            f"| {item.role} | {item.path} | {item.format} | `{item.sha256[:16]}` | "
            f"{item.rows_read} | {item.rows_accepted} | {item.missing_rows_dropped} / "
            f"{item.invalid_rows_dropped} / {item.duplicates_removed} |"
        )
    if provenance.notes:
        lines.append("")
        lines.extend(f"- {note}" for note in provenance.notes)
    return lines


def _cost_lines(replay: ReplayConfig) -> list[str]:
    return [
        f"- Maker fee: {replay.maker_fee_bps} bps",
        f"- Taker fee: {replay.taker_fee_bps} bps",
        f"- Slippage: {replay.slippage_bps} bps plus "
        f"{replay.slippage_ticks} tick(s) of {replay.price_tick}",
        f"- Latency (ms): market data {replay.latency.market_data_ms}, "
        f"order {replay.latency.order_ms}, cancel {replay.latency.cancel_ms}, "
        f"jitter 0..{replay.latency.jitter_ms}",
    ]


def _summary_label(summary: dict[str, object]) -> str:
    label = str(summary["strategy"])
    parameters = summary["parameters"]
    if isinstance(parameters, dict) and parameters:
        label = f"{label} ({_parameters_label(tuple(sorted(parameters.items()))) })"
    return label


def _metric_cells(mean: dict[str, object]) -> str:
    return (
        f"{_format(_decimal(mean['filled_quantity']), places=2)} / "
        f"{_format(_decimal(mean['target_quantity']), places=2)} | "
        f"{_format(_decimal(mean['fill_rate']), percent=True)} | "
        f"{_format(_decimal(mean['implementation_shortfall_bps']))} | "
        f"{_format(_decimal(mean['fees']))} | "
        f"{_format(_decimal(mean['inventory_risk_rms']), places=2)} | "
        f"{_format(_decimal(mean['total_pnl']))} | "
        f"{_format(_decimal(mean['max_drawdown']))} |"
    )


def _results_rows(summaries: Sequence[dict[str, object]]) -> list[str]:
    rows = []
    for summary in summaries:
        mean = summary["mean"]
        assert isinstance(mean, dict)
        rows.append(f"| {_summary_label(summary)} | {_metric_cells(mean)}")
    return rows


def _decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def write_walk_forward_report(
    result: WalkForwardResult, output_dir: str | Path
) -> Path:
    """Write ``walk_forward.json`` and ``walk_forward_report.md``.

    Returns the Markdown report path. The JSON document contains every run so
    the report can be regenerated and audited.
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "walk_forward.json").write_text(
        json.dumps(result.to_dict(), indent=2), encoding="utf-8"
    )
    report_path = out / "walk_forward_report.md"
    report_path.write_text(_markdown_report(result), encoding="utf-8")
    return report_path


# ---------------------------------------------------------------------------
# Rolling folds
# ---------------------------------------------------------------------------


def _ts(value: datetime) -> str:
    """Compact UTC timestamp for report tables."""
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


@dataclass(frozen=True, slots=True)
class RollingSpec:
    """Window recipe for several consecutive walk-forward folds.

    Each fold shifts by ``step`` (default: validation plus test duration), so
    held-out test windows never overlap. Training windows may overlap between
    folds, which is normal for a rolling evaluation but means folds are not
    independent samples of a stationary process.
    """

    start: datetime
    train: timedelta
    validation: timedelta
    test: timedelta
    folds: int = 2
    step: timedelta | None = None

    def __post_init__(self) -> None:
        _require_aware(self.start, "rolling start")
        for name in ("train", "validation", "test"):
            value = getattr(self, name)
            if not isinstance(value, timedelta):
                raise ValueError(f"{name} must be a timedelta")
            if value <= timedelta(0):
                raise ValueError(f"{name} duration must be positive")
        if not isinstance(self.folds, int) or isinstance(self.folds, bool) or self.folds < 2:
            raise ValueError("rolling evaluation requires at least two folds")
        step = self.validation + self.test if self.step is None else self.step
        if not isinstance(step, timedelta) or step <= timedelta(0):
            raise ValueError("step must be a positive timedelta")
        if step < self.test:
            raise ValueError(
                "step must be at least the test duration so held-out test windows "
                "never overlap"
            )
        object.__setattr__(self, "step", step)

    def to_dict(self) -> dict[str, object]:
        return {
            "start": self.start.isoformat(),
            "train_seconds": self.train.total_seconds(),
            "validation_seconds": self.validation.total_seconds(),
            "test_seconds": self.test.total_seconds(),
            "step_seconds": self.step.total_seconds() if self.step is not None else None,
            "folds": self.folds,
        }


def build_rolling_splits(spec: RollingSpec) -> tuple[WalkForwardSplit, ...]:
    """Materialize one ordered walk-forward split per fold."""
    splits: list[WalkForwardSplit] = []
    for index in range(spec.folds):
        start = spec.start + spec.step * index  # type: ignore[operator]
        train_end = start + spec.train
        validation_end = train_end + spec.validation
        test_end = validation_end + spec.test
        splits.append(
            WalkForwardSplit(
                train=Segment(start, train_end),
                validation=Segment(train_end, validation_end),
                test=Segment(validation_end, test_end),
            )
        )
    return tuple(splits)


@dataclass(frozen=True, slots=True)
class RollingWalkForwardConfig:
    """Rolling window recipe plus the assumptions shared by every fold."""

    spec: RollingSpec
    side: Side
    target_quantity: Decimal | int | float | str
    seeds: tuple[int, ...] = (7,)
    replay: ReplayConfig = field(default_factory=ReplayConfig)
    impact_horizon_ms: int = 1000
    selection_metric: str = "implementation_shortfall_bps"
    data_source: str = "unspecified market event source"
    provenance: DatasetProvenance | None = None

    def __post_init__(self) -> None:
        side, target, seeds = _normalize_evaluation_inputs(
            self.side, self.target_quantity, self.seeds
        )
        object.__setattr__(self, "side", side)
        object.__setattr__(self, "target_quantity", target)
        object.__setattr__(self, "seeds", seeds)
        _check_reporting_assumptions(
            self.impact_horizon_ms, self.selection_metric, self.data_source
        )
        if self.provenance is not None and not isinstance(
            self.provenance, DatasetProvenance
        ):
            raise ValueError("provenance must be a DatasetProvenance or None")

    def for_split(self, split: WalkForwardSplit) -> WalkForwardConfig:
        """Build the single-split configuration used for one fold."""
        return WalkForwardConfig(
            split=split,
            side=self.side,
            target_quantity=self.target_quantity,
            seeds=self.seeds,
            replay=self.replay,
            impact_horizon_ms=self.impact_horizon_ms,
            selection_metric=self.selection_metric,
            data_source=self.data_source,
            provenance=self.provenance,
        )


@dataclass(frozen=True, slots=True)
class FoldRecord:
    """One fold's split and its complete single-split evaluation."""

    index: int
    split: WalkForwardSplit
    result: WalkForwardResult


def _aggregate_fold_metrics(
    fold_means: Sequence[Mapping[str, str | None]], mode: str
) -> dict[str, str | None]:
    summary: dict[str, str | None] = {}
    for name in METRIC_FIELDS:
        values = [_decimal(item[name]) for item in fold_means]
        present = [value for value in values if value is not None]
        if not present:
            summary[name] = None
        elif mode == "min":
            summary[name] = _text(min(present))
        elif mode == "max":
            summary[name] = _text(max(present))
        else:
            summary[name] = _text(_mean(present))
    return summary


@dataclass(frozen=True, slots=True)
class RollingWalkForwardResult:
    """Out-of-sample evidence assembled from several consecutive folds."""

    config: RollingWalkForwardConfig
    folds: tuple[FoldRecord, ...]

    def test_runs(self) -> tuple[RunRecord, ...]:
        """Every held-out test run across all folds and seeds."""
        return tuple(run for fold in self.folds for run in fold.result.test_runs)

    def out_of_sample(self) -> tuple[dict[str, object], ...]:
        """Per-strategy aggregate of held-out test results across folds.

        Each fold selects its own parameters on its own validation window, so
        this summary measures the select-then-test workflow rather than a
        single frozen configuration.
        """
        summaries: list[dict[str, object]] = []
        for selection in self.folds[0].result.selections:
            name = selection.strategy
            per_fold: list[dict[str, object]] = []
            fold_means: list[dict[str, str | None]] = []
            for fold in self.folds:
                runs = [run for run in fold.result.test_runs if run.strategy == name]
                if not runs:
                    continue
                mean = _mean_metrics(runs)
                fold_means.append(mean)
                chosen = next(
                    (
                        item.selected
                        for item in fold.result.selections
                        if item.strategy == name
                    ),
                    (),
                )
                per_fold.append(
                    {
                        "fold": fold.index,
                        "parameters": dict(chosen),
                        "metrics": mean,
                    }
                )
            summaries.append(
                {
                    "strategy": name,
                    "fold_count": len(fold_means),
                    "seed_count": len(self.config.seeds),
                    "per_fold": per_fold,
                    "mean": _aggregate_fold_metrics(fold_means, "mean"),
                    "min": _aggregate_fold_metrics(fold_means, "min"),
                    "max": _aggregate_fold_metrics(fold_means, "max"),
                }
            )
        return tuple(summaries)

    def to_dict(self) -> dict[str, object]:
        """Return the machine-readable rolling result with all provenance."""
        config = self.config
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "rolling_walk_forward_evaluation",
            "disclaimer": DISCLAIMER,
            "data_source": config.data_source,
            "side": config.side.value,
            "target_quantity": _text(config.target_quantity),
            "seeds": list(config.seeds),
            "selection_metric": config.selection_metric,
            "selection_direction": (
                "higher_is_better"
                if config.selection_metric in HIGHER_IS_BETTER
                else "lower_is_better"
            ),
            "spec": config.spec.to_dict(),
            "assumptions": {
                "impact_horizon_ms": config.impact_horizon_ms,
                "replay": _replay_dict(config.replay),
            },
            "provenance": _provenance_dict(config.provenance),
            "folds": [_fold_dict(fold) for fold in self.folds],
            "out_of_sample": [dict(item) for item in self.out_of_sample()],
            "runs": [
                {"fold": fold.index, **_run_dict(run)}
                for fold in self.folds
                for run in fold.result.test_runs
            ],
        }


def _fold_dict(fold: FoldRecord) -> dict[str, object]:
    result = fold.result
    return {
        "index": fold.index,
        "split": fold.split.to_dict(),
        "partitions": [item.to_dict() for item in result.partitions],
        "selection": [
            {
                "strategy": selection.strategy,
                "selected": dict(selection.selected),
                "validation_score": _text(selection.selected_score),
            }
            for selection in result.selections
        ],
        "train": list(result.mean_metrics("train")),
        "validation": list(result.mean_metrics("validation")),
        "test": list(result.mean_metrics("test")),
    }


def run_rolling_walk_forward(
    config: RollingWalkForwardConfig,
    families: Sequence[StrategyFamily],
    event_source: Callable[[int], Iterable[MarketEvent]],
) -> RollingWalkForwardResult:
    """Run the select-then-test workflow across several rolling folds.

    Each fold sees only its own history: the event stream is sliced to
    ``[train.start, test.end)`` before partitioning, so earlier folds' test
    windows never leak into a later fold's training data.
    """
    if not families:
        raise ValueError("at least one strategy family is required")
    names = [family.name for family in families]
    if len(set(names)) != len(names):
        raise ValueError("strategy family names must be distinct")

    splits = build_rolling_splits(config.spec)
    streams = {seed: tuple(event_source(seed)) for seed in config.seeds}
    folds: list[FoldRecord] = []
    for index, split in enumerate(splits):
        lower, upper = split.train.start, split.test.end
        sliced = {
            seed: tuple(event for event in events if lower <= event.timestamp < upper)
            for seed, events in streams.items()
        }
        try:
            result = run_walk_forward(
                config.for_split(split), families, lambda seed: sliced[seed]
            )
        except ValueError as exc:
            raise ValueError(f"fold {index}: {exc}") from exc
        folds.append(FoldRecord(index=index, split=split, result=result))
    return RollingWalkForwardResult(config=config, folds=tuple(folds))


def _rolling_markdown_report(result: RollingWalkForwardResult) -> str:
    config = result.config
    spec = config.spec
    lines = [
        "# Rolling walk-forward evaluation report",
        "",
        f"> {DISCLAIMER}",
        "",
        "## Window recipe",
        "",
        f"- Data source: {config.data_source}",
        f"- Start: {_ts(spec.start)} UTC",
        f"- Window lengths: train {spec.train}, validation {spec.validation}, "
        f"test {spec.test}",
        f"- Fold step: {spec.step} (held-out test windows never overlap)",
        f"- Folds: {spec.folds}",
        f"- Seeds: {', '.join(str(seed) for seed in config.seeds)}",
        f"- Side and target quantity: {config.side.value} {config.target_quantity}",
        f"- Parameter selection metric: {config.selection_metric} "
        f"({'higher' if config.selection_metric in HIGHER_IS_BETTER else 'lower'} is better)",
        "",
        "## Cost and latency assumptions",
        "",
        *_cost_lines(config.replay),
        "",
        "## Folds",
        "",
        "| Fold | Train start | Validation start | Test window | Events tr / va / te |",
        "|---|---|---|---|---:|",
    ]
    for fold in result.folds:
        counts = dict(fold.result.partitions[0].counts)
        lines.append(
            f"| {fold.index} | {_ts(fold.split.train.start)} | "
            f"{_ts(fold.split.validation.start)} | "
            f"{_ts(fold.split.test.start)} - {_ts(fold.split.test.end)} | "
            f"{counts['train']} / {counts['validation']} / {counts['test']} |"
        )
    if config.provenance is not None:
        lines.extend(_provenance_section(config.provenance))
    lines.extend(
        [
            "",
            "## Parameter selection per fold (validation segment only)",
            "",
            "| Fold | Strategy | Selected | Validation score |",
            "|---|---|---|---:|",
        ]
    )
    for fold in result.folds:
        for selection in fold.result.selections:
            lines.append(
                f"| {fold.index} | {selection.strategy} | "
                f"{_parameters_label(selection.selected)} | "
                f"{_format(selection.selected_score)} |"
            )
    lines.extend(
        [
            "",
            "## Held-out test results by fold",
            "",
            "_Each row averages that fold's seeds; test windows are disjoint across folds._",
            "",
            "| Fold | Strategy | Filled / target | Fill rate | IS (bps) | Fees | "
            "Inventory RMS | PnL | Max drawdown |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for fold in result.folds:
        for summary in fold.result.mean_metrics("test"):
            mean = summary["mean"]
            assert isinstance(mean, dict)
            lines.append(
                f"| {fold.index} | {_summary_label(summary)} | {_metric_cells(mean)}"
            )
    lines.extend(
        [
            "",
            f"## Out-of-sample aggregate ({spec.folds} folds x "
            f"{len(config.seeds)} seeds)",
            "",
            "| Strategy | Folds | Fill rate | IS (bps) | IS min | IS max | Fees | "
            "Inventory RMS | PnL | Max drawdown |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for item in result.out_of_sample():
        mean = item["mean"]
        low = item["min"]
        high = item["max"]
        assert isinstance(mean, dict) and isinstance(low, dict) and isinstance(high, dict)
        lines.append(
            f"| {item['strategy']} | {item['fold_count']} | "
            f"{_format(_decimal(mean['fill_rate']), percent=True)} | "
            f"{_format(_decimal(mean['implementation_shortfall_bps']))} | "
            f"{_format(_decimal(low['implementation_shortfall_bps']))} | "
            f"{_format(_decimal(high['implementation_shortfall_bps']))} | "
            f"{_format(_decimal(mean['fees']))} | "
            f"{_format(_decimal(mean['inventory_risk_rms']), places=2)} | "
            f"{_format(_decimal(mean['total_pnl']))} | "
            f"{_format(_decimal(mean['max_drawdown']))} |"
        )
    lines.extend(
        [
            "",
            "## Interpretation limits",
            "",
            "- Each fold selects parameters on its own validation window, so the aggregate "
            "measures the select-then-test workflow rather than one frozen configuration.",
            "- Test windows are disjoint, but training windows overlap and share market "
            "regime; folds are not independent samples.",
            "- Window lengths, fold count, and step are analyst choices that change the result.",
            "- Fills use displayed top-of-book size only; fees, slippage, and latency are "
            "configuration assumptions.",
            f"- {DISCLAIMER}",
            "",
        ]
    )
    return "\n".join(lines)


def write_rolling_walk_forward_report(
    result: RollingWalkForwardResult, output_dir: str | Path
) -> Path:
    """Write ``rolling_walk_forward.json`` and its Markdown report."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "rolling_walk_forward.json").write_text(
        json.dumps(result.to_dict(), indent=2), encoding="utf-8"
    )
    report_path = out / "rolling_walk_forward_report.md"
    report_path.write_text(_rolling_markdown_report(result), encoding="utf-8")
    return report_path
