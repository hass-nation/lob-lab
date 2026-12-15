"""Tests for the execution-model sensitivity study."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from lob_lab import (
    EmpiricalLatency,
    EventType,
    LatencyModel,
    MarketEvent,
    Order,
    QueueModel,
    ReplayConfig,
    SensitivityConfig,
    SensitivityScenario,
    SensitivityStrategy,
    Side,
    TWAPConfig,
    TWAPStrategy,
    run_execution_sensitivity,
    write_execution_sensitivity_report,
)
from lob_lab.report_schema import SCHEMA_VERSION

D = Decimal
T0 = datetime(2026, 1, 2, 9, 30, tzinfo=UTC)


def stream(seed: int) -> tuple[MarketEvent, ...]:
    """Bid holds at 100 while its size drops without trades, then sells print."""
    events = []
    sizes = ("6", "5", "3", "2", "2", "2")
    for index, size in enumerate(sizes):
        events.append(
            MarketEvent(
                T0 + timedelta(milliseconds=20 * index),
                "X",
                EventType.QUOTE,
                bid_price=D("100"),
                ask_price=D("102"),
                bid_quantity=D(size),
                ask_quantity=D("5"),
                sequence=2 * index,
            )
        )
        if index >= 3:
            events.append(
                MarketEvent(
                    T0 + timedelta(milliseconds=20 * index + 10),
                    "X",
                    EventType.TRADE,
                    price=D("100"),
                    quantity=D("2"),
                    side=Side.SELL,
                    sequence=2 * index + 1,
                )
            )
    return tuple(events)


class RestOnce:
    def __init__(self):
        self.sent = False

    def on_event(self, event, context):
        if self.sent or event.event_type is not EventType.QUOTE:
            return ()
        self.sent = True
        return [Order("rest", "agent", Side.BUY, 2, price="100")]


SCENARIOS = (
    SensitivityScenario("trades-only", LatencyModel()),
    SensitivityScenario("probabilistic", LatencyModel(), QueueModel("probabilistic")),
)

STRATEGIES = (
    SensitivityStrategy(
        "rest", lambda events, seed: RestOnce(), side=Side.BUY, target_quantity=2
    ),
    SensitivityStrategy(
        "twap",
        lambda events, seed: TWAPStrategy(
            TWAPConfig(Side.BUY, 2, events[0].timestamp, events[-1].timestamp, slices=2)
        ),
        side=Side.BUY,
        target_quantity=2,
    ),
)


def config(**overrides) -> SensitivityConfig:
    values = dict(
        scenarios=SCENARIOS,
        seeds=(1, 2),
        replay=ReplayConfig(taker_fee_bps=2),
        data_source="handmade sensitivity stream",
        notes=("a note",),
    )
    values.update(overrides)
    return SensitivityConfig(**values)


def study():
    return run_execution_sensitivity(config(), STRATEGIES, stream)


def test_queue_model_moves_the_passive_strategy_only():
    result = study()
    trades_only = result.cell("rest", "trades-only").mean("maker_quantity")
    probabilistic = result.cell("rest", "probabilistic").mean("maker_quantity")
    assert trades_only == 0
    assert probabilistic == 2
    assert result.cell("twap", "trades-only").per_seed == result.cell(
        "twap", "probabilistic"
    ).per_seed


def test_spread_reports_low_and_high_scenarios():
    result = study()
    spread = result.spread(STRATEGIES[0], "maker_quantity")
    assert spread["low_scenario"] == "trades-only"
    assert spread["high_scenario"] == "probabilistic"
    assert D(spread["range"]) == 2


def test_every_seed_is_recorded_per_cell():
    result = study()
    for cell in result.cells:
        assert [seed for seed, _ in cell.per_seed] == [1, 2]


def test_scenarios_swap_only_latency_and_queue():
    seen = []

    def factory(events, seed):
        seen.append(seed)
        return RestOnce()

    slow = EmpiricalLatency({"market_data": ("50",), "order": ("50",), "cancel": ("1",)})
    queue = QueueModel("probabilistic")
    scenarios = (
        SensitivityScenario("fast", LatencyModel(), queue),
        SensitivityScenario("slow", slow, queue),
    )
    result = run_execution_sensitivity(
        config(scenarios=scenarios),
        (SensitivityStrategy("rest", factory),),
        stream,
    )
    assert seen == [1, 2, 1, 2]
    # The slow order arrives after the last print, so only the fast one fills.
    assert result.cell("rest", "fast").mean("maker_quantity") == 2
    assert result.cell("rest", "slow").mean("maker_quantity") == 0


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"scenarios": SCENARIOS[:1]}, "at least two scenarios"),
        ({"scenarios": (SCENARIOS[0], SCENARIOS[0])}, "distinct"),
        ({"seeds": ()}, "seeds"),
        ({"seeds": (1, 1)}, "seeds"),
        ({"data_source": " "}, "data_source"),
    ],
)
def test_invalid_config_is_rejected(overrides, message):
    with pytest.raises(ValueError, match=message):
        config(**overrides)


def test_strategy_needs_side_and_target_together():
    with pytest.raises(ValueError, match="together"):
        SensitivityStrategy("x", lambda events, seed: RestOnce(), side=Side.BUY)
    with pytest.raises(ValueError, match="positive"):
        SensitivityStrategy(
            "x", lambda events, seed: RestOnce(), side=Side.BUY, target_quantity=0
        )


def test_duplicate_strategy_names_are_rejected():
    with pytest.raises(ValueError, match="distinct"):
        run_execution_sensitivity(config(), (STRATEGIES[0], STRATEGIES[0]), stream)


def test_strategy_without_target_reports_base_metrics_only():
    strategy = SensitivityStrategy("plain", lambda events, seed: RestOnce())
    result = run_execution_sensitivity(config(), (strategy,), stream)
    payload = result.to_dict()["strategies"][0]
    assert "fill_rate" not in payload["metrics"]
    assert payload["side"] is None and payload["target_quantity"] is None


def test_report_writes_json_and_markdown(tmp_path):
    path = write_execution_sensitivity_report(study(), tmp_path)
    report = path.read_text(encoding="utf-8")
    assert report.startswith("# Execution-model sensitivity report")
    assert "| probabilistic |" in report
    assert "power is not calibrated here" in report
    assert "- a note" in report
    payload = json.loads((tmp_path / "execution_sensitivity.json").read_text(encoding="utf-8"))
    assert payload["schema_version"] == SCHEMA_VERSION
    assert payload["kind"] == "execution_sensitivity"
    assert [item["name"] for item in payload["scenarios"]] == ["trades-only", "probabilistic"]
    assert payload["scenarios"][1]["queue"] == {"kind": "probabilistic", "power": "1"}
    rest = payload["strategies"][0]
    assert rest["cells"][1]["mean"]["maker_quantity"] == "2"
    assert rest["cells"][1]["per_seed"][0]["seed"] == 1
