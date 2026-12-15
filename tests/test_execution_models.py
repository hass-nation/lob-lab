"""Tests for calibrated latency samplers and passive-queue models."""

import random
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
    ReplaySimulator,
    Side,
    load_latency_samples,
)

D = Decimal
T0 = datetime(2026, 1, 2, 9, 30, tzinfo=UTC)


def quote(ms, bid="100", ask="102", bid_qty="5", ask_qty="5"):
    return MarketEvent(
        T0 + timedelta(milliseconds=ms),
        "X",
        EventType.QUOTE,
        bid_price=D(bid),
        ask_price=D(ask),
        bid_quantity=D(bid_qty),
        ask_quantity=D(ask_qty),
        sequence=ms,
    )


def trade(ms, price, qty, side="sell"):
    return MarketEvent(
        T0 + timedelta(milliseconds=ms),
        "X",
        EventType.TRADE,
        price=D(price),
        quantity=D(qty),
        side=Side(side),
        sequence=ms,
    )


class PlaceOnce:
    """Submit one passive buy on the first quote, then stay quiet."""

    def __init__(self, price="100", quantity="2"):
        self.price = price
        self.quantity = quantity
        self.sent = False

    def on_event(self, event, context):
        if self.sent or event.event_type is not EventType.QUOTE:
            return ()
        self.sent = True
        return [Order("passive", "agent", Side.BUY, self.quantity, price=self.price)]


def run(events, queue=None, agent=None, latency=None):
    config = ReplayConfig(
        queue=queue or QueueModel(),
        latency=latency or LatencyModel(),
    )
    return ReplaySimulator(config).run(events, agent or PlaceOnce())


def filled(result):
    return sum((fill.quantity for fill in result.fills), D("0"))


PROBABILISTIC = QueueModel("probabilistic", power=1)


# --------------------------------------------------------------------------
# Empirical latency
# --------------------------------------------------------------------------

SAMPLES = {
    "market_data": ("1.5", "2", "2", "40"),
    "order": ("0.25", "3"),
    "cancel": ("2",),
}


def test_empirical_latency_draws_only_measured_values():
    model = EmpiricalLatency(SAMPLES)
    rng = random.Random(3)
    drawn = {model.sample_delay("market_data", rng) for _ in range(200)}
    allowed = {timedelta(microseconds=1500), timedelta(milliseconds=2), timedelta(milliseconds=40)}
    assert drawn == allowed
    assert model.sample_delay("order", random.Random(1)) in {
        timedelta(microseconds=250),
        timedelta(milliseconds=3),
    }


def test_empirical_latency_is_reproducible_with_the_same_seed():
    model = EmpiricalLatency(SAMPLES)
    first = [model.sample_delay("order", random.Random(9)) for _ in range(5)]
    second = [model.sample_delay("order", random.Random(9)) for _ in range(5)]
    assert first == second


def test_empirical_latency_summary_uses_nearest_rank():
    summary = EmpiricalLatency(SAMPLES).summary("market_data")
    assert summary == {
        "count": 4,
        "mean_ms": "11.375",
        "min_ms": "1.5",
        "p50_ms": "2",
        "p90_ms": "40",
        "p99_ms": "40",
        "max_ms": "40",
    }


@pytest.mark.parametrize(
    "samples, message",
    [
        ({"market_data": ("1",), "order": ("1",)}, "'cancel' sample"),
        ({**SAMPLES, "order": ("-1",)}, "non-negative"),
        ({**SAMPLES, "fill": ("1",)}, "unknown latency kind"),
    ],
)
def test_empirical_latency_rejects_bad_samples(samples, message):
    with pytest.raises(ValueError, match=message):
        EmpiricalLatency(samples)


def test_unknown_latency_kind_is_rejected_by_both_models():
    with pytest.raises(ValueError, match="unknown latency kind"):
        EmpiricalLatency(SAMPLES).sample_delay("fill", random.Random(1))
    with pytest.raises(ValueError, match="unknown latency kind"):
        LatencyModel().sample_delay("fill", random.Random(1))


def test_fixed_latency_delay_matches_its_integer_samples():
    model = LatencyModel(market_data_ms=5, order_ms=3, cancel_ms=2, jitter_ms=4)
    ints_rng, delay_rng = random.Random(11), random.Random(11)
    ints = [model.sample_ms("order", ints_rng) for _ in range(20)]
    delays = [model.sample_delay("order", delay_rng) for _ in range(20)]
    assert delays == [timedelta(milliseconds=value) for value in ints]
    assert model.to_dict() == {
        "market_data_ms": 5,
        "order_ms": 3,
        "cancel_ms": 2,
        "jitter_ms": 4,
    }


def test_latency_csv_records_provenance_and_rejections(tmp_path):
    path = tmp_path / "latency.csv"
    path.write_text(
        "kind,latency_ms\n"
        "market_data,1.25\n"
        "order,3\n"
        "cancel,2\n"
        "order,not-a-number\n"
        "fill,4\n"
        "cancel,-1\n",
        encoding="utf-8",
    )
    samples = load_latency_samples(path)
    assert samples.samples == {
        "market_data": (D("1.25"),),
        "order": (D("3"),),
        "cancel": (D("2"),),
    }
    source = samples.source
    assert source is not None
    assert (source.rows_read, source.rows_accepted, source.rows_rejected) == (6, 3, 3)
    assert len(source.sha256) == 64
    model = EmpiricalLatency.from_csv(path)
    payload = model.to_dict()
    assert payload["model"] == "empirical"
    assert payload["source"]["sha256"] == source.sha256
    assert "calibrated from" in model.describe()


def test_latency_csv_requires_both_columns(tmp_path):
    path = tmp_path / "latency.csv"
    path.write_text("kind,ms\norder,1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing column"):
        load_latency_samples(path)


def test_replay_uses_sub_millisecond_empirical_delays():
    latency = EmpiricalLatency(
        {"market_data": ("0.5",), "order": ("0.25",), "cancel": ("0.25",)}
    )
    result = run([quote(0), quote(5)], latency=latency)
    assert result.observations[0].received_at - result.observations[0].event.timestamp == (
        timedelta(microseconds=500)
    )


def test_replay_config_rejects_a_non_sampler_latency():
    with pytest.raises(ValueError, match="latency must provide"):
        ReplayConfig(latency=5)
    with pytest.raises(ValueError, match="queue must be a QueueModel"):
        ReplayConfig(queue="probabilistic")


# --------------------------------------------------------------------------
# Queue models
# --------------------------------------------------------------------------


@pytest.mark.parametrize("power", ["-1", "nan", "abc"])
def test_queue_power_must_be_a_finite_non_negative_number(power):
    with pytest.raises(ValueError, match="power"):
        QueueModel("probabilistic", power=power)


def test_queue_kind_is_validated():
    with pytest.raises(ValueError, match="queue kind"):
        QueueModel("fifo")


@pytest.mark.parametrize(
    "power, ahead, behind, expected",
    [
        ("0", "3", "1", D("0.5")),
        ("1", "3", "1", D("0.75")),
        ("2", "3", "1", D("0.9")),
        ("1", "0", "4", D("0")),
        ("1", "4", "0", D("1")),
    ],
)
def test_cancel_share_ahead_follows_the_power_rule(power, ahead, behind, expected):
    model = QueueModel("probabilistic", power=power)
    assert model.cancel_share_ahead(D(ahead), D(behind)) == expected


def test_default_queue_ignores_cancellations_ahead():
    # Displayed bid size falls from 5 to 1 without trades; then 2 sell.
    events = [quote(0, bid_qty="5"), quote(10, bid_qty="1"), trade(20, "100", "2")]
    assert filled(run(events)) == 0


def test_probabilistic_queue_moves_forward_on_cancellations():
    # Queue ahead 5, behind 0: all 4 cancelled lots came from ahead, then the
    # visible-size cap leaves 1 ahead; a 2-lot print fills 1.
    events = [quote(0, bid_qty="5"), quote(10, bid_qty="1"), trade(20, "100", "2")]
    assert filled(run(events, queue=PROBABILISTIC)) == D("1")


def test_trades_explain_size_drops_before_cancellations():
    # 3 traded then size fell 5 -> 2: nothing is a cancellation, queue ahead 2.
    events = [
        quote(0, bid_qty="5"),
        trade(5, "100", "3"),
        quote(10, bid_qty="2"),
        trade(20, "100", "2"),
    ]
    result = run(events, queue=PROBABILISTIC)
    assert filled(result) == 0


def test_cancellations_split_between_ahead_and_behind():
    # Arrive with 4 ahead; 6 more join behind (size 10); 5 cancel (size 5).
    # power=1: share ahead = 4/10, so 2 leave from ahead and 2 remain.
    events = [
        quote(0, bid_qty="4"),
        quote(10, bid_qty="10"),
        quote(20, bid_qty="5"),
        trade(30, "100", "3"),
    ]
    assert filled(run(events, queue=PROBABILISTIC)) == D("1")
    assert filled(run(events)) == 0


def test_unknown_queue_needs_the_level_to_become_visible():
    # Buy at 99 while best bid is 100: a print at 99 cannot fill it yet.
    events = [quote(0, bid="100"), trade(10, "99", "3")]
    assert filled(run(events, queue=PROBABILISTIC, agent=PlaceOnce(price="99"))) == 0
    # The default model assumes the front of the queue and fills.
    assert filled(run(events, agent=PlaceOnce(price="99"))) == D("2")


def test_unknown_queue_starts_at_displayed_size_when_visible():
    events = [
        quote(0, bid="100"),
        quote(10, bid="99", bid_qty="3"),
        trade(20, "99", "4"),
    ]
    assert filled(run(events, queue=PROBABILISTIC, agent=PlaceOnce(price="99"))) == D("1")


def test_print_through_an_unknown_level_still_fills():
    events = [quote(0, bid="100"), trade(10, "98", "3")]
    assert filled(run(events, queue=PROBABILISTIC, agent=PlaceOnce(price="99"))) == D("2")


def test_improving_the_best_price_puts_the_order_first():
    events = [quote(0, bid="99", ask="102"), trade(10, "100", "2")]
    assert filled(run(events, queue=PROBABILISTIC, agent=PlaceOnce(price="100"))) == D("2")


def test_queue_models_are_serialized():
    assert QueueModel().to_dict() == {"kind": "trades_only", "power": None}
    assert QueueModel("probabilistic", power="2.0").to_dict() == {
        "kind": "probabilistic",
        "power": "2",
    }
    assert "trades only" in QueueModel().describe()
    assert "power 2" in QueueModel("probabilistic", power=2).describe()
