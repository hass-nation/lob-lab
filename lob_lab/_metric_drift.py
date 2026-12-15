"""Baseline of published report numbers and the drift tolerance gate.

The reproducibility gate (``scripts/check_reports.py``) proves that a
regenerated report equals the committed one. It cannot tell whether the
committed number itself moved: a report and its commit can change together, so
a green build can carry a regression.

This module keeps a separate baseline of the headline numbers from every
committed report set, each with a stated tolerance. ``scripts/check_metric_drift.py``
compares the current reports with that baseline and fails when a number moves
past its tolerance, when a key disappears, or when a new key appears. An
intended change is accepted explicitly with ``--accept "reason"``; the reason
and the before/after values go into the baseline history, so the review diff
carries the justification.

Design rules:

* Values are compared as decimals, not bytes, so ``1.0`` and ``1.00`` agree.
* Tolerances are stated in the baseline itself (absolute, relative, or exact),
  so changing a tolerance is a reviewable baseline edit.
* A number inside its tolerance keeps the old baseline value. Small moves
  cannot accumulate until one more step crosses the line unseen.
* Conclusions that can flip while the numbers stay inside tolerance (a
  family-wise verdict, a capacity break-even bracket) are exact metrics.
* Every committed JSON report must be gated. An unknown report file is an
  error, not silence.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

#: Version of the baseline document format.
BASELINE_SCHEMA_VERSION = 1

#: Default location, relative to the repository root.
BASELINE_PATH = Path("baseline/published_metrics.json")

BASELINE_NOTE = (
    "Key published numbers from every committed report set, with the tolerance "
    "that CI applies. An intended change is recorded under 'history' by "
    "`python scripts/check_metric_drift.py --accept \"reason\"`."
)


class BaselineError(ValueError):
    """The baseline document is missing, malformed, or inconsistent."""


class ReportError(ValueError):
    """A report document has an unexpected shape or is not covered."""


@dataclass(frozen=True, slots=True)
class Tolerance:
    """How far one reported value may move before the gate fails."""

    kind: str
    value: Decimal | None = None
    description: str = ""

    def __post_init__(self) -> None:
        if self.kind not in {"absolute", "relative", "exact"}:
            raise BaselineError(f"unknown tolerance kind {self.kind!r}")
        if self.kind == "exact":
            if self.value is not None:
                raise BaselineError("an exact tolerance takes no value")
            return
        if self.value is None or not self.value.is_finite() or self.value < 0:
            raise BaselineError(
                f"{self.kind} tolerance needs a finite, non-negative value"
            )

    def allows(self, before: str, after: str) -> bool:
        """Return whether ``after`` stays inside this tolerance of ``before``."""
        if self.kind == "exact":
            return _canonical(before) == _canonical(after)
        before_value = _require_number(before)
        after_value = _require_number(after)
        delta = abs(after_value - before_value)
        if self.kind == "absolute":
            assert self.value is not None
            return delta <= self.value
        # A relative tolerance around zero would demand exact equality; state
        # that explicitly instead of dividing by zero.
        if before_value == 0:
            return delta == 0
        assert self.value is not None
        return delta <= self.value * abs(before_value)

    def describe(self) -> str:
        """Return a short phrase for gate output and the baseline."""
        if self.kind == "exact":
            return "exact match"
        return f"{self.kind} {self.value}"

    def to_json(self) -> dict[str, str]:
        """Return this tolerance as a baseline entry."""
        payload = {"kind": self.kind, "description": self.description}
        if self.value is not None:
            payload["value"] = str(self.value)
        return payload


#: Tolerances for a new baseline. A committed baseline is the source of truth;
#: changing one of these values does not affect CI until the baseline changes.
TOLERANCES: dict[str, Tolerance] = {
    "shortfall_bps": Tolerance(
        "absolute",
        Decimal("1"),
        "One basis point on a shortfall, interval bound, or score.",
    ),
    "fill_rate": Tolerance(
        "absolute",
        Decimal("0.01"),
        "One percentage point of fill rate.",
    ),
    "coverage": Tolerance(
        "absolute",
        Decimal("0.02"),
        "Two percentage points of measured interval coverage.",
    ),
    "width": Tolerance(
        "relative",
        Decimal("0.05"),
        "Five percent of a measured interval width.",
    ),
    "risk": Tolerance(
        "relative",
        Decimal("0.05"),
        "Five percent of an inventory-risk measure.",
    ),
    "pnl": Tolerance(
        "absolute",
        Decimal("0.25"),
        "A quarter currency unit of PnL or drawdown.",
    ),
    "cost": Tolerance(
        "absolute",
        Decimal("0.05"),
        "Five hundredths of a currency unit of fees.",
    ),
    "block_size": Tolerance(
        "absolute",
        Decimal("0.5"),
        "Half a fill per block, on average.",
    ),
    "exact": Tolerance(
        "exact",
        None,
        "No movement allowed: a count, size, verdict, or bracket.",
    ),
}


@dataclass(frozen=True, slots=True)
class Metric:
    """One gated number, stored as text so its precision is preserved."""

    metric_id: str
    value: str
    tolerance: str


@dataclass(frozen=True, slots=True)
class Baseline:
    """Stated tolerances, the last accepted values, and the acceptance log."""

    tolerances: Mapping[str, Tolerance]
    metrics: Mapping[str, Metric]
    history: tuple[Mapping[str, object], ...] = ()


@dataclass(frozen=True, slots=True)
class Drift:
    """One metric that failed the gate."""

    metric_id: str
    before: str | None
    after: str | None
    tolerance: Tolerance | None
    profile: str | None
    kind: str

    def render(self) -> str:
        """Return a one-line description of the drift."""
        if self.kind == "new":
            return (
                f"+ {self.metric_id}: {self.after} "
                "(new key; explicit acceptance required)"
            )
        if self.kind == "removed":
            return (
                f"- {self.metric_id}: {self.before} "
                "(no longer reported; explicit acceptance required)"
            )
        delta = _delta(self.before, self.after)
        assert self.tolerance is not None
        return (
            f"~ {self.metric_id}: {self.before} -> {self.after} "
            f"(delta {delta}; {self.profile} allows {self.tolerance.describe()})"
        )


# ---------------------------------------------------------------------------
# Report extraction
# ---------------------------------------------------------------------------


class _Collector:
    """Append metrics for one report with duplicate detection at the caller."""

    def __init__(self, relative: str) -> None:
        self.relative = relative
        self.metrics: list[Metric] = []

    def add(self, path: str, value: object, tolerance: str) -> None:
        if isinstance(value, bool):
            text = "true" if value else "false"
        elif isinstance(value, str):
            text = value
        elif isinstance(value, (int, float, Decimal)):
            text = str(value)
        else:
            raise ReportError(
                f"{self.relative}: metric {path!r} has a non-scalar value {value!r}"
            )
        self.metrics.append(
            Metric(f"{self.relative}#{path}", text, tolerance)
        )


def _require(mapping: object, key: str, context: str) -> object:
    if not isinstance(mapping, Mapping):
        raise ReportError(f"{context}: expected a JSON object")
    if key not in mapping:
        raise ReportError(f"{context}: missing {key!r}")
    return mapping[key]


def _require_mapping(value: object, context: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ReportError(f"{context}: expected a JSON object")
    return value


def _require_list(value: object, context: str) -> list[object]:
    if not isinstance(value, list):
        raise ReportError(f"{context}: expected a JSON array")
    return value


def _require_text(value: object, context: str) -> str:
    if not isinstance(value, str) or not value:
        raise ReportError(f"{context}: expected a non-empty string")
    return value


def _number(value: str, context: str) -> Decimal:
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ReportError(f"{context}: expected a number, found {value!r}") from exc
    if not parsed.is_finite():
        raise ReportError(f"{context}: expected a finite number, found {value!r}")
    return parsed


def _score_profile(selection_metric: str, context: str) -> str:
    if selection_metric == "implementation_shortfall_bps":
        return "shortfall_bps"
    if selection_metric == "fill_rate":
        return "fill_rate"
    if selection_metric in {"total_pnl", "max_drawdown"}:
        return "pnl"
    raise ReportError(
        f"{context}: unknown selection metric {selection_metric!r}"
    )


def _parameters(value: object, context: str) -> str:
    """Encode selected parameters compactly for an exact comparison."""
    mapping = _require_mapping(value, context)
    try:
        return json.dumps(mapping, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ReportError(f"{context}: cannot encode parameters: {exc}") from exc


def _verdict(bound: object, context: str) -> str:
    if bound is None:
        return "not applicable"
    return "resolved" if _number(_require_text(bound, context), context) > 0 else "not resolved"


def _add_shortfall_interval(
    collector: _Collector, base: str, interval: object, context: str
) -> None:
    mapping = _require_mapping(interval, context)
    for key in ("point", "low", "high"):
        collector.add(
            f"{base}.{key}",
            _require(mapping, key, context),
            "shortfall_bps",
        )
    collector.add(
        f"{base}.effective_runs",
        _require(mapping, "effective_runs", context),
        "exact",
    )


def _add_interval_summary(
    collector: _Collector, base: str, summary: object, context: str
) -> None:
    mapping = _require_mapping(summary, context)
    for key, profile in (
        ("implementation_shortfall_bps", "shortfall_bps"),
        ("fill_rate", "fill_rate"),
        ("total_pnl", "pnl"),
        ("max_drawdown", "pnl"),
        ("fees", "cost"),
        ("inventory_risk_rms", "risk"),
    ):
        collector.add(f"{base}.{key}", _require(mapping, key, context), profile)


def _walk_forward(relative: str, document: Mapping[str, object]) -> list[Metric]:
    collector = _Collector(relative)
    selection_metric = _require_text(
        _require(document, "selection_metric", relative),
        f"{relative}.selection_metric",
    )
    score_profile = _score_profile(selection_metric, relative)
    strategies = _require_list(
        _require(document, "strategies", relative), f"{relative}.strategies"
    )
    for position, raw in enumerate(strategies):
        context = f"{relative}.strategies[{position}]"
        strategy = _require_mapping(raw, context)
        name = _require_text(
            _require(strategy, "name", context), f"{context}.name"
        )
        base = f"strategies[{name}]"
        collector.add(
            f"{base}.selected_parameters",
            _parameters(
                _require(strategy, "selected_parameters", context),
                f"{context}.selected_parameters",
            ),
            "exact",
        )
        collector.add(
            f"{base}.validation_score",
            _require(strategy, "validation_score", context),
            score_profile,
        )
        _add_shortfall_interval(
            collector,
            f"{base}.test_shortfall_interval",
            _require(strategy, "test_shortfall_interval", context),
            f"{context}.test_shortfall_interval",
        )
        margin = strategy.get("winner_margin")
        if margin is not None:
            collector.add(f"{base}.winner_margin", margin, score_profile)
        bound = strategy.get("winner_margin_lower_bound")
        if bound is not None:
            collector.add(f"{base}.winner_margin_lower_bound", bound, score_profile)
        collector.add(
            f"{base}.winner_margin_verdict",
            _verdict(bound, context),
            "exact",
        )
        overlap = strategy.get("intervals_overlap")
        if overlap is not None:
            if not isinstance(overlap, bool):
                raise ReportError(f"{context}.intervals_overlap: expected a boolean")
            collector.add(
                f"{base}.intervals_overlap",
                "true" if overlap else "false",
                "exact",
            )
    results = _require_mapping(
        _require(document, "results", relative), f"{relative}.results"
    )
    test_results = _require_list(
        _require(results, "test", f"{relative}.results"),
        f"{relative}.results.test",
    )
    for position, raw in enumerate(test_results):
        context = f"{relative}.results.test[{position}]"
        entry = _require_mapping(raw, context)
        name = _require_text(
            _require(entry, "strategy", context), f"{context}.strategy"
        )
        _add_interval_summary(
            collector,
            f"results.test[{name}]",
            _require(entry, "mean", context),
            f"{context}.mean",
        )
    return collector.metrics


def _rolling(relative: str, document: Mapping[str, object]) -> list[Metric]:
    collector = _Collector(relative)
    selection_metric = _require_text(
        _require(document, "selection_metric", relative),
        f"{relative}.selection_metric",
    )
    score_profile = _score_profile(selection_metric, relative)
    folds = _require_list(
        _require(document, "folds", relative), f"{relative}.folds"
    )
    for position, raw_fold in enumerate(folds):
        context = f"{relative}.folds[{position}]"
        fold = _require_mapping(raw_fold, context)
        index = _require(fold, "index", context)
        if not isinstance(index, int) or isinstance(index, bool):
            raise ReportError(f"{context}.index: expected an integer")
        selections = _require_list(
            _require(fold, "selection", context), f"{context}.selection"
        )
        for selection_position, raw_selection in enumerate(selections):
            selection_context = f"{context}.selection[{selection_position}]"
            selection = _require_mapping(raw_selection, selection_context)
            name = _require_text(
                _require(selection, "strategy", selection_context),
                f"{selection_context}.strategy",
            )
            base = f"folds[{index}].selection[{name}]"
            collector.add(
                f"{base}.selected",
                _parameters(
                    _require(selection, "selected", selection_context),
                    f"{selection_context}.selected",
                ),
                "exact",
            )
            collector.add(
                f"{base}.validation_score",
                _require(selection, "validation_score", selection_context),
                score_profile,
            )
            _add_shortfall_interval(
                collector,
                f"{base}.test_shortfall_interval",
                _require(
                    selection,
                    "test_shortfall_interval",
                    selection_context,
                ),
                f"{selection_context}.test_shortfall_interval",
            )
            margin = selection.get("winner_margin")
            if margin is not None:
                collector.add(f"{base}.winner_margin", margin, score_profile)
            bound = selection.get("winner_margin_lower_bound")
            if bound is not None:
                collector.add(
                    f"{base}.winner_margin_lower_bound", bound, score_profile
                )
            collector.add(
                f"{base}.winner_margin_verdict",
                _verdict(bound, selection_context),
                "exact",
            )
            overlap = selection.get("intervals_overlap")
            if overlap is not None:
                if not isinstance(overlap, bool):
                    raise ReportError(
                        f"{selection_context}.intervals_overlap: expected a boolean"
                    )
                collector.add(
                    f"{base}.intervals_overlap",
                    "true" if overlap else "false",
                    "exact",
                )
    aggregates = _require_list(
        _require(document, "out_of_sample", relative),
        f"{relative}.out_of_sample",
    )
    for position, raw_aggregate in enumerate(aggregates):
        context = f"{relative}.out_of_sample[{position}]"
        aggregate = _require_mapping(raw_aggregate, context)
        name = _require_text(
            _require(aggregate, "strategy", context), f"{context}.strategy"
        )
        for summary_name in ("mean", "min", "max"):
            _add_interval_summary(
                collector,
                f"out_of_sample[{name}].{summary_name}",
                _require(aggregate, summary_name, context),
                f"{context}.{summary_name}",
            )
    return collector.metrics


def _capacity(relative: str, document: Mapping[str, object]) -> list[Metric]:
    collector = _Collector(relative)
    selection_metric = _require_text(
        _require(document, "selection_metric", relative),
        f"{relative}.selection_metric",
    )
    score_profile = _score_profile(selection_metric, relative)
    for key in ("threshold_bps", "reference_size"):
        collector.add(key, _require(document, key, relative), "exact")
    points = _require_list(
        _require(document, "points", relative), f"{relative}.points"
    )
    for position, raw_point in enumerate(points):
        context = f"{relative}.points[{position}]"
        point = _require_mapping(raw_point, context)
        size = _require_text(_require(point, "size", context), f"{context}.size")
        name = _require_text(
            _require(point, "strategy", context), f"{context}.strategy"
        )
        base = f"points[size={size},strategy={name}]"
        collector.add(
            f"{base}.selected_parameters",
            _parameters(
                _require(point, "selected_parameters", context),
                f"{context}.selected_parameters",
            ),
            "exact",
        )
        collector.add(
            f"{base}.validation_score",
            _require(point, "validation_score", context),
            score_profile,
        )
        _add_shortfall_interval(
            collector,
            f"{base}.test_interval",
            _require(point, "test_interval", context),
            f"{context}.test_interval",
        )
        for key, profile in (
            ("fill_rate", "fill_rate"),
            ("fees", "cost"),
            ("total_pnl", "pnl"),
            ("market_impact_proxy_bps", "shortfall_bps"),
        ):
            collector.add(f"{base}.{key}", _require(point, key, context), profile)
    break_even = _require_list(
        _require(document, "break_even", relative), f"{relative}.break_even"
    )
    for position, raw_item in enumerate(break_even):
        context = f"{relative}.break_even[{position}]"
        item = _require_mapping(raw_item, context)
        name = _require_text(
            _require(item, "strategy", context), f"{context}.strategy"
        )
        base = f"break_even[{name}]"
        for key in ("below_size", "above_size"):
            value = item.get(key)
            collector.add(
                f"{base}.{key}",
                "none" if value is None else value,
                "exact",
            )
    return collector.metrics


def _calibration(relative: str, document: Mapping[str, object]) -> list[Metric]:
    collector = _Collector(relative)
    coverage = _require_list(
        _require(document, "coverage", relative), f"{relative}.coverage"
    )
    for position, raw_row in enumerate(coverage):
        context = f"{relative}.coverage[{position}]"
        row = _require_mapping(raw_row, context)
        phi = _require_text(_require(row, "phi", context), f"{context}.phi")
        fills = _require(row, "fills", context)
        if not isinstance(fills, int) or isinstance(fills, bool):
            raise ReportError(f"{context}.fills: expected an integer")
        base = f"coverage[phi={phi},fills={fills}]"
        collector.add(
            f"{base}.coverage",
            _require(row, "coverage", context),
            "coverage",
        )
        collector.add(
            f"{base}.mean_width_bps",
            _require(row, "mean_width_bps", context),
            "width",
        )
    block_rule = _require_mapping(
        _require(document, "block_rule", relative), f"{relative}.block_rule"
    )
    cells = _require_list(
        _require(block_rule, "cells", f"{relative}.block_rule"),
        f"{relative}.block_rule.cells",
    )
    for position, raw_cell in enumerate(cells):
        context = f"{relative}.block_rule.cells[{position}]"
        cell = _require_mapping(raw_cell, context)
        threshold = _require_text(
            _require(cell, "threshold", context), f"{context}.threshold"
        )
        scale = _require(cell, "block_scale", context)
        if not isinstance(scale, int) or isinstance(scale, bool):
            raise ReportError(f"{context}.block_scale: expected an integer")
        base = f"block_rule[threshold={threshold},scale={scale}]"
        collector.add(
            f"{base}.mean_width_bps",
            _require(cell, "mean_width_bps", context),
            "width",
        )
        collector.add(
            f"{base}.mean_block_size",
            _require(cell, "mean_block_size", context),
            "block_size",
        )
    return collector.metrics


def _synthetic(relative: str, document: Mapping[str, object]) -> list[Metric]:
    collector = _Collector(relative)
    experiments = _require_list(
        _require(document, "experiments", relative), f"{relative}.experiments"
    )
    for position, raw_experiment in enumerate(experiments):
        context = f"{relative}.experiments[{position}]"
        experiment = _require_mapping(raw_experiment, context)
        name = _require_text(
            _require(experiment, "name", context), f"{context}.name"
        )
        base = f"experiments[{name}]"
        tca = _require_mapping(
            _require(experiment, "tca", context), f"{context}.tca"
        )
        performance = _require_mapping(
            _require(experiment, "performance", context),
            f"{context}.performance",
        )
        collector.add(
            f"{base}.implementation_shortfall_bps",
            _require(tca, "implementation_shortfall_bps", f"{context}.tca"),
            "shortfall_bps",
        )
        for key, profile in (
            ("fill_rate", "fill_rate"),
            ("fees", "cost"),
        ):
            collector.add(f"{base}.{key}", _require(tca, key, f"{context}.tca"), profile)
        collector.add(
            f"{base}.total_pnl",
            _require(performance, "total_pnl", f"{context}.performance"),
            "pnl",
        )
        collector.add(
            f"{base}.max_drawdown",
            _require(performance, "max_drawdown", f"{context}.performance"),
            "pnl",
        )
        collector.add(
            f"{base}.inventory_risk_rms",
            _require(performance, "inventory_risk_rms", f"{context}.performance"),
            "risk",
        )
    return collector.metrics


#: Tolerance profile per execution-sensitivity metric.
_SENSITIVITY_PROFILES = {
    "fills": "exact",
    "maker_quantity": "exact",
    "taker_quantity": "exact",
    "total_pnl": "pnl",
    "max_drawdown": "pnl",
    "inventory_risk_rms": "risk",
    "fees": "cost",
    "fill_rate": "fill_rate",
    "implementation_shortfall_bps": "shortfall_bps",
}


def _sensitivity(relative: str, document: Mapping[str, object]) -> list[Metric]:
    collector = _Collector(relative)
    strategies = _require_list(
        _require(document, "strategies", relative), f"{relative}.strategies"
    )
    for position, raw_strategy in enumerate(strategies):
        context = f"{relative}.strategies[{position}]"
        strategy = _require_mapping(raw_strategy, context)
        name = _require_text(_require(strategy, "name", context), f"{context}.name")
        cells = _require_list(_require(strategy, "cells", context), f"{context}.cells")
        for cell_position, raw_cell in enumerate(cells):
            cell_context = f"{context}.cells[{cell_position}]"
            cell = _require_mapping(raw_cell, cell_context)
            scenario = _require_text(
                _require(cell, "scenario", cell_context), f"{cell_context}.scenario"
            )
            mean = _require_mapping(_require(cell, "mean", cell_context), f"{cell_context}.mean")
            for metric, value in mean.items():
                profile = _SENSITIVITY_PROFILES.get(metric)
                if profile is None:
                    raise ReportError(f"{cell_context}.mean: unknown metric {metric!r}")
                collector.add(
                    f"strategies[{name}].scenarios[{scenario}].{metric}",
                    "none" if value is None else value,
                    "exact" if value is None else profile,
                )
        spreads = _require_list(_require(strategy, "spread", context), f"{context}.spread")
        for spread_position, raw_spread in enumerate(spreads):
            spread_context = f"{context}.spread[{spread_position}]"
            spread = _require_mapping(raw_spread, spread_context)
            metric = _require_text(
                _require(spread, "metric", spread_context), f"{spread_context}.metric"
            )
            value = _require(spread, "range", spread_context)
            collector.add(
                f"strategies[{name}].spread[{metric}].range",
                "none" if value is None else value,
                "exact" if value is None else _SENSITIVITY_PROFILES.get(metric, "exact"),
            )
    return collector.metrics


@dataclass(frozen=True, slots=True)
class ReportSpec:
    """One gated report: its path, its declared kind, and its extractor."""

    relative: str
    kind: str
    extractor: Callable[[str, Mapping[str, object]], list[Metric]]


#: Every report document the gate reads. A new JSON file under ``reports/``
#: must be added here, with its extractor, or the gate fails.
REPORTS = (
    ReportSpec(
        "reports/synthetic_comparison/results.json",
        "experiment_comparison",
        _synthetic,
    ),
    ReportSpec(
        "reports/walk_forward/walk_forward.json",
        "walk_forward_evaluation",
        _walk_forward,
    ),
    ReportSpec(
        "reports/rolling_walk_forward/rolling_walk_forward.json",
        "rolling_walk_forward_evaluation",
        _rolling,
    ),
    ReportSpec(
        "reports/dataset_walk_forward/rolling_walk_forward.json",
        "rolling_walk_forward_evaluation",
        _rolling,
    ),
    ReportSpec(
        "reports/capacity/capacity.json",
        "capacity_study",
        _capacity,
    ),
    ReportSpec(
        "reports/execution_sensitivity/execution_sensitivity.json",
        "execution_sensitivity",
        _sensitivity,
    ),
    ReportSpec(
        "reports/uncertainty_calibration/calibration.json",
        "uncertainty_calibration",
        _calibration,
    ),
)

REPORT_FILES = tuple(spec.relative for spec in REPORTS)
_SPECS = {spec.relative: spec for spec in REPORTS}


def extract_metrics(
    relative: str, document: Mapping[str, object]
) -> list[Metric]:
    """Extract the gated numbers from one report document."""
    spec = _SPECS.get(relative)
    if spec is None:
        raise ReportError(
            f"{relative}: no report spec; add it to REPORTS"
        )
    actual = document.get("kind")
    if actual != spec.kind:
        raise ReportError(
            f"{relative}: expected kind {spec.kind!r}, found {actual!r}"
        )
    return spec.extractor(relative, document)


def collect_metrics(root: Path) -> list[Metric]:
    """Read every gated report under ``root`` and return its key numbers."""
    reports_root = root / "reports"
    found = {
        path.relative_to(root).as_posix()
        for path in reports_root.rglob("*.json")
        if path.is_file()
        and "/inputs/" not in path.relative_to(root).as_posix()
        and not any(part.startswith(".") for part in path.relative_to(root).parts)
    }
    unexpected = sorted(found - set(REPORT_FILES))
    if unexpected:
        raise ReportError(
            "report(s) not covered by the drift gate: "
            f"{', '.join(unexpected)}; add them to REPORT_FILES"
        )
    metrics: list[Metric] = []
    seen: set[str] = set()
    for relative in REPORT_FILES:
        path = root / relative
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ReportError(f"{relative}: cannot read: {exc}") from exc
        try:
            document = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ReportError(f"{relative}: invalid JSON: {exc}") from exc
        if not isinstance(document, dict):
            raise ReportError(f"{relative}: expected a JSON object")
        for metric in extract_metrics(relative, document):
            if metric.metric_id in seen:
                raise ReportError(
                    f"{relative}: duplicate metric id {metric.metric_id!r}; "
                    "strategy or size labels must be unique"
                )
            seen.add(metric.metric_id)
            metrics.append(metric)
    return metrics


# ---------------------------------------------------------------------------
# Baseline comparison and acceptance
# ---------------------------------------------------------------------------


def _canonical(text: str) -> str:
    """Canonical text for exact comparisons: numbers by value, else verbatim."""
    stripped = text.strip()
    try:
        number = Decimal(stripped)
    except InvalidOperation:
        return stripped
    return str(number.normalize()) if number.is_finite() else stripped


def _require_number(text: str) -> Decimal:
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise BaselineError(f"expected a number in the baseline, found {text!r}") from exc
    if not number.is_finite():
        raise BaselineError(f"expected a finite number, found {text!r}")
    return number


def _delta(before: str | None, after: str | None) -> str:
    if before is None or after is None:
        return "n/a"
    return f"{_require_number(after) - _require_number(before):+.6f}"


def _metric_map(metrics: Iterable[Metric]) -> dict[str, Metric]:
    mapping: dict[str, Metric] = {}
    for metric in metrics:
        if metric.metric_id in mapping:
            raise ReportError(f"duplicate metric id {metric.metric_id!r}")
        mapping[metric.metric_id] = metric
    return mapping


def compare_metrics(baseline: Baseline, metrics: Iterable[Metric]) -> list[Drift]:
    """Return every metric that is new, gone, or outside its tolerance."""
    current = _metric_map(metrics)
    drifts: list[Drift] = []
    for metric_id in sorted(baseline.metrics):
        before = baseline.metrics[metric_id]
        after = current.get(metric_id)
        if after is None:
            drifts.append(
                Drift(metric_id, before.value, None, None, before.tolerance, "removed")
            )
            continue
        if after.tolerance != before.tolerance:
            raise BaselineError(
                f"{metric_id}: tolerance profile changed from "
                f"{before.tolerance!r} to {after.tolerance!r}; update the "
                "baseline deliberately instead of changing it in code"
            )
        tolerance = baseline.tolerances.get(before.tolerance)
        if tolerance is None:
            raise BaselineError(
                f"{metric_id}: tolerance profile {before.tolerance!r} is not "
                "defined in the baseline"
            )
        if not tolerance.allows(before.value, after.value):
            drifts.append(
                Drift(
                    metric_id,
                    before.value,
                    after.value,
                    tolerance,
                    before.tolerance,
                    "moved",
                )
            )
    for metric_id in sorted(set(current) - set(baseline.metrics)):
        metric = current[metric_id]
        if metric.tolerance not in baseline.tolerances:
            raise BaselineError(
                f"{metric_id}: new metric uses tolerance profile "
                f"{metric.tolerance!r}, which the baseline does not define"
            )
        drifts.append(
            Drift(metric_id, None, metric.value, None, metric.tolerance, "new")
        )
    return drifts


def accept_metrics(
    baseline: Baseline | None,
    metrics: Iterable[Metric],
    reason: str,
    today: str,
) -> Baseline:
    """Accept the current values and record why.

    Only metrics that failed the gate are updated. A value inside its tolerance
    keeps the older baseline value, so many small moves cannot add up to an
    unreviewed total.
    """
    reason = reason.strip()
    if not reason:
        raise BaselineError("acceptance needs a non-empty --accept reason")
    current = _metric_map(metrics)
    if baseline is None:
        for metric in current.values():
            if metric.tolerance not in TOLERANCES:
                raise BaselineError(
                    f"{metric.metric_id}: unknown tolerance profile "
                    f"{metric.tolerance!r}"
                )
        history = (
            {
                "date": today,
                "reason": reason,
                "initial": True,
                "metrics": len(current),
                "changes": [],
            },
        )
        return Baseline(dict(TOLERANCES), current, history)
    drifts = compare_metrics(baseline, metrics)
    if not drifts:
        return baseline
    updated = dict(baseline.metrics)
    changes: list[dict[str, object]] = []
    for drift in drifts:
        if drift.kind == "removed":
            del updated[drift.metric_id]
            changes.append(
                {
                    "metric": drift.metric_id,
                    "kind": "removed",
                    "before": drift.before,
                    "after": None,
                }
            )
            continue
        metric = current[drift.metric_id]
        updated[metric.metric_id] = metric
        changes.append(
            {
                "metric": metric.metric_id,
                "kind": drift.kind,
                "before": drift.before,
                "after": metric.value,
                "tolerance": metric.tolerance,
            }
        )
    history = (
        *baseline.history,
        {"date": today, "reason": reason, "changes": changes},
    )
    return Baseline(baseline.tolerances, updated, history)


def load_baseline(path: Path) -> Baseline:
    """Load and validate the committed baseline document."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise BaselineError(
            f"{path}: baseline not found; create one with "
            '`python scripts/check_metric_drift.py --accept "initial baseline"`'
        ) from exc
    except OSError as exc:
        raise BaselineError(f"{path}: cannot read: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BaselineError(f"{path}: invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise BaselineError(f"{path}: expected a JSON object")
    if data.get("schema_version") != BASELINE_SCHEMA_VERSION:
        raise BaselineError(
            f"{path}: expected schema_version {BASELINE_SCHEMA_VERSION}, "
            f"found {data.get('schema_version')!r}"
        )
    raw_tolerances = data.get("tolerances")
    if not isinstance(raw_tolerances, Mapping) or not raw_tolerances:
        raise BaselineError(f"{path}: 'tolerances' must be a non-empty object")
    tolerances: dict[str, Tolerance] = {}
    for name, entry in raw_tolerances.items():
        if not isinstance(name, str) or not isinstance(entry, Mapping):
            raise BaselineError(f"{path}: invalid tolerance entry {name!r}")
        kind = entry.get("kind")
        description = entry.get("description", "")
        value = entry.get("value")
        if not isinstance(kind, str) or not isinstance(description, str):
            raise BaselineError(f"{path}: tolerance {name!r}: invalid fields")
        decimal = None
        if value is not None:
            try:
                decimal = Decimal(str(value))
            except InvalidOperation as exc:
                raise BaselineError(
                    f"{path}: tolerance {name!r}: invalid value {value!r}"
                ) from exc
        try:
            tolerances[name] = Tolerance(kind, decimal, description)
        except BaselineError as exc:
            raise BaselineError(f"{path}: tolerance {name!r}: {exc}") from exc
    raw_reports = data.get("reports")
    if not isinstance(raw_reports, Mapping) or not raw_reports:
        raise BaselineError(f"{path}: 'reports' must be a non-empty object")
    metrics: dict[str, Metric] = {}
    for relative, entries in raw_reports.items():
        if relative not in REPORT_FILES:
            raise BaselineError(
                f"{path}: report {relative!r} is not covered by the gate; "
                "add it to REPORT_FILES or remove its baseline group"
            )
        if not isinstance(entries, Mapping):
            raise BaselineError(f"{path}: {relative}: expected an object")
        for metric_path, entry in entries.items():
            if not isinstance(metric_path, str) or not metric_path:
                raise BaselineError(
                    f"{path}: {relative}: invalid metric path {metric_path!r}"
                )
            if not isinstance(entry, Mapping):
                raise BaselineError(
                    f"{path}: {relative}: metric {metric_path!r}: invalid entry"
                )
            value = entry.get("value")
            profile = entry.get("tolerance")
            if not isinstance(value, str) or not isinstance(profile, str):
                raise BaselineError(
                    f"{path}: {relative}: metric {metric_path!r}: value and "
                    "tolerance must be strings"
                )
            if profile not in tolerances:
                raise BaselineError(
                    f"{path}: {relative}: metric {metric_path!r}: unknown "
                    f"tolerance profile {profile!r}"
                )
            metric_id = f"{relative}#{metric_path}"
            metrics[metric_id] = Metric(metric_id, value, profile)
    raw_history = data.get("history", [])
    if not isinstance(raw_history, list) or not all(
        isinstance(item, Mapping) for item in raw_history
    ):
        raise BaselineError(f"{path}: 'history' must be an array of objects")
    return Baseline(tolerances, metrics, tuple(raw_history))


def save_baseline(path: Path, baseline: Baseline) -> None:
    """Write the baseline deterministically, grouped by report file."""
    grouped: dict[str, dict[str, dict[str, str]]] = {}
    for metric in baseline.metrics.values():
        relative, separator, metric_path = metric.metric_id.partition("#")
        if not separator or relative not in REPORT_FILES:
            raise BaselineError(
                f"cannot save metric with unrecognized id {metric.metric_id!r}"
            )
        if metric.tolerance not in baseline.tolerances:
            raise BaselineError(
                f"{metric.metric_id}: tolerance profile {metric.tolerance!r} "
                "is not defined"
            )
        grouped.setdefault(relative, {})[metric_path] = {
            "value": metric.value,
            "tolerance": metric.tolerance,
        }
    payload = {
        "schema_version": BASELINE_SCHEMA_VERSION,
        "note": BASELINE_NOTE,
        "tolerances": {
            name: baseline.tolerances[name].to_json()
            for name in sorted(baseline.tolerances)
        },
        "reports": {
            relative: dict(sorted(grouped[relative].items()))
            for relative in sorted(grouped)
        },
        "history": list(baseline.history),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=True) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        raise BaselineError(f"{path}: cannot write: {exc}") from exc
