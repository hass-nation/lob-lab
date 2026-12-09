"""Tests for rolling walk-forward folds and out-of-sample aggregation."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from lob_lab import (
    EventType,
    MarketEvent,
    ParticipationConfig,
    ParticipationStrategy,
    ReplayAgent,
    ReplayConfig,
    RollingSpec,
    RollingWalkForwardConfig,
    Segment,
    Side,
    StrategyFamily,
    TWAPConfig,
    TWAPStrategy,
    build_rolling_splits,
    partition_events,
    run_rolling_walk_forward,
    write_rolling_walk_forward_report,
)
from lob_lab.report_schema import SCHEMA_VERSION

D = Decimal
T0 = datetime(2026, 1, 2, 9, 30, tzinfo=UTC)
STEP_MS = 100
COUNT = 80

SPEC = RollingSpec(
    start=T0,
    train=timedelta(seconds=2),
    validation=timedelta(seconds=1),
    test=timedelta(seconds=1),
    folds=3,
)


def stream(
    count: int = COUNT,
    *,
    shift_window: tuple[int, int] | None = None,
    shift: str = "0",
) -> tuple[MarketEvent, ...]:
    """Alternating quote/trade stream; ``shift_window`` moves only that span."""
    events: list[MarketEvent] = []
    price = D("100")
    for index in range(count):
        milliseconds = index * STEP_MS
        timestamp = T0 + timedelta(milliseconds=milliseconds)
        offset = D("0")
        if shift_window is not None and shift_window[0] <= milliseconds < shift_window[1]:
            offset = D(shift)
        base = price + offset
        if index % 2 == 0:
            events.append(
                MarketEvent(
                    timestamp,
                    "LOBX",
                    EventType.QUOTE,
                    bid_price=base - 1,
                    ask_price=base + 1,
                    bid_quantity=D("6"),
                    ask_quantity=D("6"),
                    sequence=index,
                )
            )
        else:
            side = Side.BUY if index % 4 == 1 else Side.SELL
            events.append(
                MarketEvent(
                    timestamp,
                    "LOBX",
                    EventType.TRADE,
                    price=base + 1 if side is Side.BUY else base - 1,
                    quantity=D("2"),
                    side=side,
                    sequence=index,
                )
            )
        price += D("0.5") if index % 6 == 0 else D("0")
    return tuple(events)


def quote_at(timestamp: datetime) -> MarketEvent:
    return MarketEvent(
        timestamp,
        "LOBX",
        EventType.QUOTE,
        bid_price=D("99"),
        ask_price=D("101"),
        bid_quantity=D("6"),
        ask_quantity=D("6"),
    )


def twap_family() -> StrategyFamily:
    def factory(segment: Segment, parameters: dict, seed: int) -> ReplayAgent:
        return TWAPStrategy(
            TWAPConfig(
                Side.BUY,
                D("12"),
                segment.start,
                segment.end,
                slices=int(parameters["slices"]),
            )
        )

    return StrategyFamily(
        name="TWAP",
        factory=factory,
        parameter_sets=({"slices": 5}, {"slices": 10}),
    )


def participation_family() -> StrategyFamily:
    def factory(segment: Segment, parameters: dict, seed: int) -> ReplayAgent:
        return ParticipationStrategy(
            ParticipationConfig(
                Side.BUY,
                D("12"),
                participation_rate=parameters["rate"],
                max_clip="4",
            )
        )

    return StrategyFamily(
        name="Participation",
        factory=factory,
        parameter_sets=({"rate": "0.25"}, {"rate": "0.5"}),
    )


def families() -> tuple[StrategyFamily, ...]:
    return (twap_family(), participation_family())


def config(**overrides) -> RollingWalkForwardConfig:
    base = dict(
        spec=SPEC,
        side=Side.BUY,
        target_quantity=D("12"),
        seeds=(7, 11),
        replay=ReplayConfig(taker_fee_bps="2", seed=1),
        data_source="synthetic rolling test stream",
    )
    base.update(overrides)
    return RollingWalkForwardConfig(**base)


def source(**kwargs):
    return lambda seed: stream(**kwargs)


# --------------------------------------------------------------------------
# Fold construction
# --------------------------------------------------------------------------


def test_default_step_covers_validation_and_test():
    assert SPEC.step == timedelta(seconds=2)


def test_folds_step_forward_with_disjoint_test_windows():
    splits = build_rolling_splits(SPEC)
    assert len(splits) == 3
    for earlier, later in zip(splits, splits[1:], strict=False):
        assert earlier.test.end <= later.test.start
    assert splits[1].train.start == splits[0].validation.start
    assert splits[0].test.start == T0 + timedelta(seconds=3)
    assert splits[2].test.end == T0 + timedelta(seconds=8)


@pytest.mark.parametrize(
    "overrides",
    [
        {"folds": 1},
        {"train": timedelta(0)},
        {"validation": timedelta(seconds=-1)},
        {"test": 1},
        {"start": datetime(2026, 1, 2, 9, 30)},
    ],
)
def test_invalid_spec_is_rejected(overrides):
    values = dict(
        start=T0,
        train=timedelta(seconds=2),
        validation=timedelta(seconds=1),
        test=timedelta(seconds=1),
        folds=3,
    )
    values.update(overrides)
    with pytest.raises(ValueError):
        RollingSpec(**values)


def test_step_below_test_duration_would_overlap_and_is_rejected():
    with pytest.raises(ValueError, match="never overlap"):
        RollingSpec(
            start=T0,
            train=timedelta(seconds=2),
            validation=timedelta(seconds=1),
            test=timedelta(seconds=1),
            folds=3,
            step=timedelta(milliseconds=500),
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"target_quantity": 0},
        {"seeds": ()},
        {"seeds": (1, 1)},
        {"selection_metric": "sharpe"},
        {"impact_horizon_ms": -1},
        {"data_source": ""},
    ],
)
def test_invalid_rolling_config_is_rejected(overrides):
    with pytest.raises(ValueError):
        config(**overrides)


# --------------------------------------------------------------------------
# Per-fold evaluation
# --------------------------------------------------------------------------


def test_rolling_run_creates_one_result_per_fold():
    result = run_rolling_walk_forward(config(), families(), source())
    splits = build_rolling_splits(SPEC)
    assert [fold.index for fold in result.folds] == [0, 1, 2]
    for fold, split in zip(result.folds, splits, strict=True):
        assert fold.split == split
        assert fold.result.config.split == split


def test_each_fold_selects_on_validation_and_tests_once_per_seed():
    result = run_rolling_walk_forward(config(), families(), source())
    for fold in result.folds:
        assert len(fold.result.test_runs) == len(families()) * len(config().seeds)
        assert all(run.segment == "test" for run in fold.result.test_runs)
        assert all(run.segment == "validation" for run in fold.result.validation_runs)
        selected = {item.strategy: item.selected for item in fold.result.selections}
        for run in fold.result.test_runs:
            assert run.parameters == selected[run.strategy]


def test_every_fold_reports_its_own_event_partition():
    result = run_rolling_walk_forward(config(), families(), source())
    for fold in result.folds:
        counts = dict(fold.result.partitions[0].counts)
        assert counts == {"train": 20, "validation": 10, "test": 10}
    fingerprints = {dict(fold.result.partitions[0].fingerprints)["test"] for fold in result.folds}
    assert len(fingerprints) == 3


def test_validation_stays_inside_each_fold_window():
    seen: list[tuple[datetime, datetime, datetime]] = []

    def spy_factory(segment: Segment, parameters: dict, seed: int) -> ReplayAgent:
        class Spy:
            def on_event(self, event, context):
                seen.append((segment.start, segment.end, event.timestamp))
                return ()

        return Spy()

    result = run_rolling_walk_forward(
        config(), (StrategyFamily(name="spy", factory=spy_factory),), source()
    )
    for fold in result.folds:
        # Match on the observed window pair; adjacent folds can share a start time.
        scoped = tuple(
            event
            for event in stream()
            if fold.split.train.start <= event.timestamp < fold.split.test.end
        )
        validation = partition_events(scoped, fold.split)["validation"]
        window = (validation[0].timestamp, validation[-1].timestamp)
        calls = [
            timestamp
            for start, end, timestamp in seen
            if (start, end) == window
        ]
        assert calls
        assert max(calls) < fold.split.test.start


def test_mutating_one_fold_test_window_leaves_other_folds_untouched():
    baseline = run_rolling_walk_forward(config(), families(), source())
    shifted = run_rolling_walk_forward(
        config(), families(), source(shift_window=(5000, 6000), shift="40")
    )

    # Fold 0 ends before the mutated span.
    assert shifted.folds[0].result == baseline.folds[0].result

    # Fold 1: only its held-out test window changed.
    assert shifted.folds[1].result.selections == baseline.folds[1].result.selections
    assert shifted.folds[1].result.validation_runs == baseline.folds[1].result.validation_runs
    assert shifted.folds[1].result.test_runs != baseline.folds[1].result.test_runs

    # Fold 2 trains on the mutated span, but its validation and selection are clean.
    assert shifted.folds[2].result.selections == baseline.folds[2].result.selections
    assert shifted.folds[2].result.validation_runs == baseline.folds[2].result.validation_runs
    assert shifted.folds[2].result.train_runs != baseline.folds[2].result.train_runs


def test_events_outside_every_fold_are_ignored():
    events = (
        (quote_at(T0 - timedelta(seconds=1)),)
        + stream()
        + (quote_at(T0 + timedelta(seconds=30)),)
    )
    result = run_rolling_walk_forward(config(), families(), lambda seed: events)
    assert len(result.folds) == 3


def test_missing_fold_data_names_the_fold():
    # Fold 1 is complete; fold 2 has no events in its validation window.
    with pytest.raises(ValueError, match="fold 2"):
        run_rolling_walk_forward(config(), families(), source(count=60))


def test_rolling_run_is_reproducible():
    first = run_rolling_walk_forward(config(), families(), source())
    second = run_rolling_walk_forward(config(), families(), source())
    assert first == second
    assert first.to_dict() == second.to_dict()


# --------------------------------------------------------------------------
# Out-of-sample aggregation
# --------------------------------------------------------------------------


def test_out_of_sample_aggregates_across_folds_and_seeds():
    result = run_rolling_walk_forward(config(), families(), source())
    summaries = result.out_of_sample()
    assert [item["strategy"] for item in summaries] == ["TWAP", "Participation"]
    for item in summaries:
        assert item["fold_count"] == 3
        assert item["seed_count"] == 2
        per_fold = item["per_fold"]
        assert [entry["fold"] for entry in per_fold] == [0, 1, 2]
        assert all(entry["parameters"] for entry in per_fold)
        fold_scores = [
            D(entry["metrics"]["implementation_shortfall_bps"]) for entry in per_fold
        ]
        expected = sum(fold_scores, D("0")) / D(len(fold_scores))
        assert D(item["mean"]["implementation_shortfall_bps"]) == expected
        assert D(item["min"]["implementation_shortfall_bps"]) == min(fold_scores)
        assert D(item["max"]["implementation_shortfall_bps"]) == max(fold_scores)


def test_out_of_sample_includes_every_test_run():
    result = run_rolling_walk_forward(config(), families(), source())
    assert len(result.test_runs()) == 3 * len(families()) * 2
    payload = result.to_dict()
    assert len(payload["runs"]) == len(result.test_runs())
    assert {run["fold"] for run in payload["runs"]} == {0, 1, 2}
    assert all(run["segment"] == "test" for run in payload["runs"])


# --------------------------------------------------------------------------
# Reports
# --------------------------------------------------------------------------


def test_rolling_report_writes_machine_and_human_outputs(tmp_path):
    result = run_rolling_walk_forward(config(), families(), source())
    path = write_rolling_walk_forward_report(result, tmp_path)
    assert path.name == "rolling_walk_forward_report.md"
    report = path.read_text(encoding="utf-8")
    assert "## Held-out test results by fold" in report
    assert "## Out-of-sample aggregate" in report
    assert "## Parameter selection per fold" in report
    assert "never overlap" in report
    assert "not establish profitability" in report
    assert "synthetic rolling test stream" in report

    payload = json.loads(
        (tmp_path / "rolling_walk_forward.json").read_text(encoding="utf-8")
    )
    assert payload["schema_version"] == SCHEMA_VERSION
    assert payload["kind"] == "rolling_walk_forward_evaluation"
    assert payload["code"]["package"] == "lob-lab"
    assert payload["spec"]["folds"] == 3
    assert payload["spec"]["step_seconds"] == 2.0
    assert payload["seeds"] == [7, 11]
    assert len(payload["folds"]) == 3
    assert len(payload["out_of_sample"]) == 2
    assert payload["disclaimer"].startswith("Synthetic results")


def test_rolling_json_records_fold_boundaries_and_selections(tmp_path):
    result = run_rolling_walk_forward(config(), families(), source())
    write_rolling_walk_forward_report(result, tmp_path)
    payload = json.loads(
        (tmp_path / "rolling_walk_forward.json").read_text(encoding="utf-8")
    )
    first = payload["folds"][0]
    assert first["split"]["test"]["start"] == (T0 + timedelta(seconds=3)).isoformat()
    assert first["selection"]
    assert first["partitions"][0]["events"]["test"] == 10
    assert "test" in first and first["test"]


def test_rolling_report_renders_fold_uncertainty(tmp_path):
    result = run_rolling_walk_forward(config(), families(), source())
    report = write_rolling_walk_forward_report(result, tmp_path).read_text(encoding="utf-8")
    assert "Winner margin" in report
    assert "IS 95% CI" in report
    assert "## Uncertainty" in report

    payload = json.loads(
        (tmp_path / "rolling_walk_forward.json").read_text(encoding="utf-8")
    )
    first = payload["folds"][0]["selection"][0]
    assert D(first["winner_margin"]) >= 0
    assert first["intervals_overlap"] in (True, False)
    interval = first["test_shortfall_interval"]
    assert interval is not None
    assert D(interval["low"]) <= D(interval["high"])
