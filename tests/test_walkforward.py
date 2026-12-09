"""Tests for chronological walk-forward splits, isolation, and reporting."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from lob_lab import (
    EventType,
    LatencyModel,
    MarketEvent,
    ReplayAgent,
    ReplayConfig,
    Segment,
    Side,
    StrategyFamily,
    TWAPConfig,
    TWAPStrategy,
    WalkForwardConfig,
    WalkForwardSplit,
    estimate_volume_profile,
    partition_events,
    run_walk_forward,
    write_walk_forward_report,
)
from lob_lab.report_schema import SCHEMA_VERSION

D = Decimal
T0 = datetime(2026, 1, 2, 9, 30, tzinfo=UTC)
STEP_MS = 100
COUNT = 48

SPLIT = WalkForwardSplit(
    train=Segment(T0, T0 + timedelta(milliseconds=2000)),
    validation=Segment(T0 + timedelta(milliseconds=2000), T0 + timedelta(milliseconds=3400)),
    test=Segment(T0 + timedelta(milliseconds=3400), T0 + timedelta(milliseconds=4800)),
)


def stream(*, test_offset: str = "0", count: int = COUNT) -> tuple[MarketEvent, ...]:
    """Alternating quote/trade stream; ``test_offset`` only moves test-window prices."""
    events: list[MarketEvent] = []
    price = D("100")
    for index in range(count):
        timestamp = T0 + timedelta(milliseconds=index * STEP_MS)
        offset = D(test_offset) if SPLIT.test.contains(timestamp) else D("0")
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


def twap_factory(slices: int):
    def factory(segment: Segment, parameters: dict, seed: int) -> ReplayAgent:
        return TWAPStrategy(
            TWAPConfig(
                Side.BUY,
                D("10"),
                segment.start,
                segment.end,
                slices=int(parameters.get("slices", slices)),
            )
        )

    return factory


def families() -> tuple[StrategyFamily, ...]:
    return (
        StrategyFamily(
            name="TWAP",
            factory=twap_factory(10),
            parameter_sets=({"slices": 4}, {"slices": 10}),
        ),
        StrategyFamily(
            name="TWAP-aggressive",
            factory=twap_factory(10),
            parameter_sets=({"slices": 20},),
        ),
    )


def config(**overrides) -> WalkForwardConfig:
    base = dict(
        split=SPLIT,
        side=Side.BUY,
        target_quantity=D("10"),
        seeds=(7, 11),
        replay=ReplayConfig(taker_fee_bps="2", slippage_bps="1", seed=1),
        data_source="synthetic LOBX test stream",
    )
    base.update(overrides)
    return WalkForwardConfig(**base)


def source(*, test_offset: str = "0"):
    return lambda seed: stream(test_offset=test_offset)


# --------------------------------------------------------------------------
# Split validation
# --------------------------------------------------------------------------


def test_contiguous_split_is_accepted_and_segments_are_half_open():
    partition = partition_events(stream(), SPLIT)
    assert set(partition) == {"train", "validation", "test"}
    boundary = T0 + timedelta(milliseconds=2000)
    assert any(event.timestamp == boundary for event in partition["validation"])
    assert all(event.timestamp < boundary for event in partition["train"])
    assert not any(event.timestamp == boundary for event in partition["train"])


def test_gaps_are_allowed_but_uncovered_events_are_rejected():
    split = WalkForwardSplit(
        train=Segment(T0, T0 + timedelta(milliseconds=1000)),
        validation=Segment(T0 + timedelta(milliseconds=2000), T0 + timedelta(milliseconds=3000)),
        test=Segment(T0 + timedelta(milliseconds=4000), T0 + timedelta(milliseconds=4800)),
    )
    with pytest.raises(ValueError, match="outside the declared"):
        partition_events(stream(), split)


def test_overlapping_train_and_validation_is_rejected():
    with pytest.raises(ValueError, match="overlap"):
        WalkForwardSplit(
            train=Segment(T0, T0 + timedelta(milliseconds=2000)),
            validation=Segment(
                T0 + timedelta(milliseconds=1500), T0 + timedelta(milliseconds=3000)
            ),
            test=Segment(T0 + timedelta(milliseconds=3000), T0 + timedelta(milliseconds=4000)),
        )


def test_validation_after_test_is_rejected():
    with pytest.raises(ValueError, match="overlap|out of order"):
        WalkForwardSplit(
            train=Segment(T0, T0 + timedelta(milliseconds=1000)),
            validation=Segment(
                T0 + timedelta(milliseconds=3000), T0 + timedelta(milliseconds=4000)
            ),
            test=Segment(T0 + timedelta(milliseconds=2000), T0 + timedelta(milliseconds=3000)),
        )


def test_empty_segment_is_rejected():
    with pytest.raises(ValueError, match="end must be after"):
        Segment(T0, T0)


def test_naive_segment_timestamps_are_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        Segment(datetime(2026, 1, 2, 9, 30), T0 + timedelta(seconds=1))


def test_events_outside_declared_windows_are_rejected_not_dropped():
    with pytest.raises(ValueError, match="outside the declared"):
        partition_events(stream(count=COUNT + 20), SPLIT)


def test_unsorted_events_are_rejected():
    events = list(stream()[:5])
    events.reverse()
    with pytest.raises(ValueError, match="sorted"):
        partition_events(events, SPLIT)


def test_empty_event_stream_is_rejected():
    with pytest.raises(ValueError, match="at least one"):
        partition_events((), SPLIT)


def test_segment_without_events_is_rejected():
    # Validation sits strictly between the events at 2000 ms and 2100 ms.
    narrow = WalkForwardSplit(
        train=Segment(T0, T0 + timedelta(milliseconds=2050)),
        validation=Segment(T0 + timedelta(milliseconds=2050), T0 + timedelta(milliseconds=2090)),
        test=Segment(T0 + timedelta(milliseconds=2090), T0 + timedelta(milliseconds=4800)),
    )
    with pytest.raises(ValueError, match="validation segment contains no"):
        partition_events(stream(), narrow)


# --------------------------------------------------------------------------
# Configuration validation
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"target_quantity": 0},
        {"seeds": ()},
        {"seeds": (1, 1)},
        {"selection_metric": "sharpe"},
        {"impact_horizon_ms": -1},
        {"data_source": "  "},
    ],
)
def test_invalid_config_is_rejected(overrides):
    with pytest.raises(ValueError):
        config(**overrides)


def test_duplicate_family_names_are_rejected():
    duplicated = (families()[0], families()[0])
    with pytest.raises(ValueError, match="distinct"):
        run_walk_forward(config(), duplicated, source())


def test_duplicate_parameter_sets_are_rejected():
    with pytest.raises(ValueError, match="duplicate parameter"):
        StrategyFamily(
            name="TWAP",
            factory=twap_factory(4),
            parameter_sets=({"slices": 4}, {"slices": 4}),
        )


def test_empty_family_list_is_rejected():
    with pytest.raises(ValueError, match="at least one strategy"):
        run_walk_forward(config(), (), source())


# --------------------------------------------------------------------------
# Selection, isolation, and reproducibility
# --------------------------------------------------------------------------


def test_selection_records_all_candidates_and_uses_validation_only():
    result = run_walk_forward(config(), families(), source())
    assert len(result.selections) == 2
    twap = result.selections[0]
    assert {candidate.parameters for candidate in twap.candidates} == {
        (("slices", "4"),),
        (("slices", "10"),),
    }
    assert twap.selected in {candidate.parameters for candidate in twap.candidates}
    assert all(run.segment == "validation" for run in result.validation_runs)
    assert len(result.validation_runs) == 2 * 2 + 1 * 2


def test_test_runs_use_only_the_selected_parameters():
    result = run_walk_forward(config(), families(), source())
    selected = {item.strategy: item.selected for item in result.selections}
    assert len(result.test_runs) == len(families()) * len(config().seeds)
    for run in result.test_runs:
        assert run.segment == "test"
        assert run.parameters == selected[run.strategy]


def test_changing_the_test_segment_does_not_change_validation_or_selection():
    baseline = run_walk_forward(config(), families(), source())
    mutated = run_walk_forward(config(), families(), source(test_offset="40"))

    assert mutated.selections == baseline.selections
    assert mutated.validation_runs == baseline.validation_runs
    baseline_test = dict(baseline.partitions[0].fingerprints)["test"]
    mutated_test = dict(mutated.partitions[0].fingerprints)["test"]
    assert mutated_test != baseline_test
    assert mutated.test_runs != baseline.test_runs


def test_strategy_factories_never_receive_test_events_during_selection():
    seen: list[tuple[str, datetime]] = []

    def spy_factory(segment: Segment, parameters: dict, seed: int) -> ReplayAgent:
        class Spy:
            def on_event(self, event, context):
                seen.append((segment.start.isoformat(), event.timestamp))
                return ()

        return Spy()

    observed = run_walk_forward(
        config(),
        (StrategyFamily(name="spy", factory=spy_factory),),
        source(),
    )
    validation_start = observed.config.split.validation.start.isoformat()
    validation_times = [timestamp for origin, timestamp in seen if origin == validation_start]
    assert validation_times
    assert max(validation_times) < observed.config.split.test.start


def test_same_seed_set_reproduces_an_identical_result():
    first = run_walk_forward(config(), families(), source())
    second = run_walk_forward(config(), families(), source())
    assert first == second
    assert first.to_dict() == second.to_dict()


def test_every_seed_is_recorded_and_replayed():
    result = run_walk_forward(config(seeds=(3, 5, 9)), families(), source())
    assert [partition.seed for partition in result.partitions] == [3, 5, 9]
    seeds = [run.seed for run in result.test_runs if run.strategy == "TWAP"]
    assert seeds == [3, 5, 9]


def test_seed_changes_latency_jitter_and_is_reflected_in_results():
    replay = ReplayConfig(
        taker_fee_bps="2",
        seed=1,
        latency=LatencyModel(order_ms=0, jitter_ms=40),
    )
    first = run_walk_forward(config(seeds=(1,), replay=replay), families(), source())
    second = run_walk_forward(config(seeds=(2,), replay=replay), families(), source())
    assert first.partitions[0].test_fingerprint == second.partitions[0].test_fingerprint
    assert first.test_runs != second.test_runs


def test_selection_metric_direction_is_respected():
    result = run_walk_forward(config(selection_metric="total_pnl"), families(), source())
    payload = result.to_dict()
    assert payload["selection_direction"] == "higher_is_better"
    for selection in result.selections:
        scores = [
            candidate.mean_score
            for candidate in selection.candidates
            if candidate.mean_score is not None
        ]
        if scores:
            assert selection.selected_score == max(scores)


def test_strategy_that_never_trades_still_reports_metrics():
    def idle_factory(segment: Segment, parameters: dict, seed: int) -> ReplayAgent:
        class Idle:
            def on_event(self, event, context):
                return ()

        return Idle()

    result = run_walk_forward(
        config(),
        (StrategyFamily(name="idle", factory=idle_factory),),
        source(),
    )
    run = result.test_runs[0]
    assert run.fill_rate == 0
    assert run.average_fill_price is None
    assert run.fees == 0
    assert run.total_pnl == 0


def test_partial_fills_are_reflected_in_fill_rate():
    result = run_walk_forward(config(target_quantity=D("50")), families(), source())
    assert all(run.fill_rate <= 1 for run in result.test_runs)
    assert any(run.fill_rate < 1 for run in result.test_runs)


# --------------------------------------------------------------------------
# Machine-readable output and report
# --------------------------------------------------------------------------


def test_machine_readable_output_records_full_provenance():
    payload = run_walk_forward(config(), families(), source()).to_dict()
    assert payload["schema_version"] == SCHEMA_VERSION
    assert payload["kind"] == "walk_forward_evaluation"
    assert payload["code"]["package"] == "lob-lab"
    assert payload["data_source"] == "synthetic LOBX test stream"
    assert payload["seeds"] == [7, 11]
    assert payload["side"] == "buy"
    assert payload["split"]["validation"]["start"] == SPLIT.validation.start.isoformat()
    assert payload["assumptions"]["replay"]["taker_fee_bps"] == "2"
    assert payload["assumptions"]["replay"]["latency"]["order_ms"] == 0
    assert {run["seed"] for run in payload["runs"]} == {7, 11}
    assert payload["disclaimer"].startswith("Synthetic results")


def test_report_separates_validation_from_held_out_test(tmp_path):
    result = run_walk_forward(config(), families(), source())
    path = write_walk_forward_report(result, tmp_path)
    assert path.name == "walk_forward_report.md"
    report = path.read_text(encoding="utf-8")
    assert "## Validation results" in report
    assert "## Held-out test results" in report
    assert report.index("## Validation results") < report.index("## Held-out test results")
    assert "not establish profitability" in report
    assert "synthetic LOBX test stream" in report
    assert "IS (bps)" in report

    payload = json.loads((tmp_path / "walk_forward.json").read_text(encoding="utf-8"))
    assert set(payload["results"]) == {"train", "validation", "test"}
    assert payload["results"]["validation"]
    assert payload["results"]["test"]


def test_report_includes_selection_and_assumptions(tmp_path):
    result = run_walk_forward(config(), families(), source())
    report = write_walk_forward_report(result, tmp_path).read_text(encoding="utf-8")
    assert "Parameter selection (validation segment only)" in report
    assert "slices=4" in report
    assert "Taker fee: 2 bps" in report
    assert "jitter 0..0" in report
    assert "## Reproducibility" in report
    assert "## Code provenance" in report


# --------------------------------------------------------------------------
# Train-only strategy inputs
# --------------------------------------------------------------------------


def test_volume_profile_is_normalized():
    weights = estimate_volume_profile(stream()[:20], buckets=4)
    assert len(weights) == 4
    assert sum(weights, D("0")) == D("1")
    assert all(weight >= 0 for weight in weights)


def test_volume_profile_ignores_events_outside_the_supplied_segment():
    train = partition_events(stream(), SPLIT)["train"]
    baseline = estimate_volume_profile(train, buckets=4)
    mutated = partition_events(stream(test_offset="40"), SPLIT)["train"]
    assert estimate_volume_profile(mutated, buckets=4) == baseline


@pytest.mark.parametrize("buckets", [0, -1])
def test_volume_profile_rejects_invalid_bucket_count(buckets):
    with pytest.raises(ValueError, match="buckets"):
        estimate_volume_profile(stream()[:20], buckets=buckets)


def test_volume_profile_requires_trades():
    quotes = [event for event in stream()[:20] if event.event_type is EventType.QUOTE]
    with pytest.raises(ValueError, match="at least one trade"):
        estimate_volume_profile(quotes, buckets=4)


def test_train_derived_vwap_weights_are_fixed_before_test_replay():
    from lob_lab import VWAPConfig, VWAPStrategy

    weights = estimate_volume_profile(partition_events(stream(), SPLIT)["train"], buckets=4)
    built: list[tuple[Segment, tuple]] = []

    def factory(segment: Segment, parameters: dict, seed: int) -> ReplayAgent:
        built.append((segment, weights))
        return VWAPStrategy(
            VWAPConfig(Side.BUY, D("10"), segment.start, segment.end, weights)
        )

    run_walk_forward(
        config(seeds=(7,)), (StrategyFamily(name="vwap", factory=factory),), source()
    )
    assert built
    assert all(item[1] == weights for item in built)
    assert all(sum(item[1], D("0")) == D("1") for item in built)


def test_fills_respect_the_evaluation_target():
    result = run_walk_forward(config(seeds=(7,)), families(), source())
    for run in result.test_runs:
        assert run.filled_quantity <= run.target_quantity
        assert run.target_quantity == D("10")


def test_run_records_include_required_evaluation_metrics():
    result = run_walk_forward(config(), families(), source())
    run = result.test_runs[0]
    for field in (
        "implementation_shortfall",
        "implementation_shortfall_bps",
        "fill_rate",
        "fees",
        "inventory_risk_rms",
        "total_pnl",
        "max_drawdown",
    ):
        assert run.metric(field) is not None
    with pytest.raises(KeyError):
        run.metric("sharpe")
