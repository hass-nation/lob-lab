"""Tests for pre-trade risk limits enforced by replay."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from lob_lab import (
    CancelRequest,
    EventType,
    LatencyModel,
    MarketEvent,
    MarketMakingStrategy,
    Order,
    OrderType,
    ReplayConfig,
    ReplaySimulator,
    RiskLimits,
    Side,
    SyntheticConfig,
    TimeInForce,
    generate_synthetic_events,
)

D = Decimal
T0 = datetime(2026, 1, 2, 9, 30, tzinfo=UTC)


def quote(ms, bid="100", ask="101", size="10"):
    return MarketEvent(
        T0 + timedelta(milliseconds=ms),
        "X",
        EventType.QUOTE,
        bid_price=D(bid),
        ask_price=D(ask),
        bid_quantity=D(size),
        ask_quantity=D(size),
        sequence=ms,
    )


def market(order_id, side, quantity):
    return Order(order_id, "agent", side, quantity, OrderType.MARKET, time_in_force=TimeInForce.IOC)


def limit(order_id, side, quantity, price):
    return Order(order_id, "agent", side, quantity, price=price)


class Script:
    """Send a fixed list of intents on the n-th delivered quote."""

    def __init__(self, plan):
        self.plan = plan
        self.seen = 0
        self.contexts = []

    def on_event(self, event, context):
        if event.event_type is not EventType.QUOTE:
            return ()
        self.contexts.append(context)
        intents = self.plan.get(self.seen, ())
        self.seen += 1
        return intents


def run(plan, risk, events=None, latency=None):
    config = ReplayConfig(risk=risk, latency=latency or LatencyModel())
    agent = Script(plan)
    events = events or [quote(index * 10) for index in range(6)]
    return ReplaySimulator(config).run(events, agent), agent


def statuses(result):
    return {order.order_id: order.status for order in result.orders}


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------


def test_default_limits_are_inactive():
    limits = RiskLimits()
    assert not limits.active
    assert limits.describe() == "none"
    assert limits.to_dict() == {
        "max_order_quantity": None,
        "max_order_notional": None,
        "max_position": None,
        "max_loss": None,
        "max_orders": None,
        "order_window_ms": None,
    }


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"max_order_quantity": 0}, "max_order_quantity"),
        ({"max_position": "-1"}, "max_position"),
        ({"max_orders": 0}, "max_orders"),
        ({"max_orders": True}, "max_orders"),
        ({"order_window_ms": 0}, "order_window_ms"),
    ],
)
def test_invalid_limits_are_rejected(overrides, message):
    with pytest.raises(ValueError, match=message):
        RiskLimits(**overrides)


def test_replay_config_requires_risk_limits():
    with pytest.raises(ValueError, match="risk must be a RiskLimits"):
        ReplayConfig(risk={"max_position": 5})


def test_limits_serialize_and_describe():
    limits = RiskLimits(max_position="5.0", max_orders=3, order_window_ms=500, max_loss=2)
    assert limits.to_dict()["max_position"] == "5"
    assert limits.to_dict()["order_window_ms"] == 500
    text = limits.describe()
    assert "worst-case |position| <= 5" in text
    assert "<= 3 orders per 500 ms" in text
    assert "kill switch at loss 2" in text


# --------------------------------------------------------------------------
# Per-order limits
# --------------------------------------------------------------------------


def test_default_replay_is_unchanged_on_a_strategy_run():
    events = generate_synthetic_events(SyntheticConfig(n_events=300, seed=5))
    base = ReplaySimulator(ReplayConfig(seed=5)).run(events, MarketMakingStrategy())
    loose = ReplaySimulator(
        ReplayConfig(seed=5, risk=RiskLimits(max_order_quantity=1000))
    ).run(events, MarketMakingStrategy())
    assert base.fills == loose.fills
    assert base.risk_rejections == () and base.risk_halted_at is None
    assert loose.risk_rejections == ()


def test_order_quantity_limit():
    result, _ = run({0: [market("big", Side.BUY, 6), market("ok", Side.BUY, 5)]},
                    RiskLimits(max_order_quantity=5))
    assert statuses(result)["big"] == "rejected_risk"
    assert statuses(result)["ok"] == "filled"
    [rejection] = result.risk_rejections
    assert (rejection.order_id, rejection.reason) == ("big", "order_quantity")


def test_order_notional_uses_limit_price_or_visible_touch():
    risk = RiskLimits(max_order_notional=500)
    plan = {
        0: [
            limit("limit-ok", Side.BUY, 5, "99"),      # 495
            limit("limit-big", Side.BUY, 5, "101"),    # 505
            market("mkt-big", Side.BUY, 5),            # 5 x ask 101 = 505
            market("mkt-ok", Side.SELL, 5),            # 5 x bid 100 = 500
        ]
    }
    result, _ = run(plan, risk)
    reasons = {item.order_id: item.reason for item in result.risk_rejections}
    assert reasons == {"limit-big": "order_notional", "mkt-big": "order_notional"}


def test_market_order_without_a_visible_touch_is_rejected_under_notional_limit():
    class FirstEvent:
        def on_event(self, event, context):
            return [market("blind", Side.BUY, 1)] if context.observations_seen == 1 else ()

    trade = MarketEvent(T0, "X", EventType.TRADE, price=D("100"), quantity=D("1"), side=Side.BUY)
    config = ReplayConfig(risk=RiskLimits(max_order_notional=1000))
    result = ReplaySimulator(config).run([trade, quote(10)], FirstEvent())
    assert [item.reason for item in result.risk_rejections] == ["no_reference_price"]


def test_position_limit_counts_working_orders():
    risk = RiskLimits(max_position=5)
    plan = {
        0: [limit("rest-1", Side.BUY, 3, "99"), limit("rest-2", Side.BUY, 3, "99")],
        1: [limit("sell", Side.SELL, 5, "105")],
    }
    result, _ = run(plan, risk)
    assert [item.order_id for item in result.risk_rejections] == ["rest-2"]
    assert result.risk_rejections[0].reason == "position"
    # A resting sell of 5 is a worst-case short of 5: allowed.
    assert statuses(result)["sell"] == "cancelled_at_end"


def test_position_limit_allows_reducing_an_existing_position():
    risk = RiskLimits(max_position=5)
    plan = {0: [market("buy", Side.BUY, 5)], 2: [market("sell", Side.SELL, 10)]}
    result, _ = run(plan, risk)
    # Selling 10 from +5 reaches -5: allowed. Selling 11 would not be.
    assert result.risk_rejections == ()
    assert result.final_inventory == D("-5")


def test_order_rate_limit_uses_a_trailing_window():
    risk = RiskLimits(max_orders=2, order_window_ms=25)
    plan = {
        0: [limit("a", Side.BUY, 1, "90"), limit("b", Side.BUY, 1, "90"),
            limit("c", Side.BUY, 1, "90")],
        2: [limit("d", Side.BUY, 1, "90")],   # 20 ms later: window still full
        3: [limit("e", Side.BUY, 1, "90")],   # 30 ms after a and b: they aged out
    }
    result, _ = run(plan, risk)
    assert [(item.order_id, item.reason) for item in result.risk_rejections] == [
        ("c", "order_rate"),
        ("d", "order_rate"),
    ]
    assert "e" not in {item.order_id for item in result.risk_rejections}


def test_cancellations_are_never_blocked():
    risk = RiskLimits(max_orders=1, order_window_ms=10_000)
    plan = {0: [limit("rest", Side.BUY, 1, "90")], 1: [CancelRequest("rest")]}
    result, _ = run(plan, risk)
    assert statuses(result)["rest"] == "cancelled"


def test_rejected_order_ids_cannot_be_reused():
    plan = {0: [market("dup", Side.BUY, 9)], 1: [market("dup", Side.BUY, 1)]}
    with pytest.raises(ValueError, match="duplicate order_id"):
        run(plan, RiskLimits(max_order_quantity=5))


# --------------------------------------------------------------------------
# Loss kill switch
# --------------------------------------------------------------------------


def falling(count=8):
    """Quotes whose midpoint falls one unit per step."""
    return [
        quote(index * 10, bid=str(100 - index), ask=str(101 - index))
        for index in range(count)
    ]


def test_kill_switch_cancels_working_orders_and_blocks_new_risk():
    risk = RiskLimits(max_loss=2)
    plan = {
        0: [market("long", Side.BUY, 1), limit("resting", Side.BUY, 1, "50")],
        4: [market("more", Side.BUY, 1)],
        5: [market("flatten", Side.SELL, 1)],
    }
    result, agent = run(plan, risk, events=falling())
    assert result.risk_halted_at is not None
    status = statuses(result)
    assert status["resting"] == "cancelled"
    assert status["more"] == "rejected_risk"
    assert status["flatten"] == "filled"
    assert result.final_inventory == 0
    assert [item.reason for item in result.risk_rejections] == ["loss_limit"]
    assert agent.contexts[-1].risk_halted
    assert not agent.contexts[0].risk_halted


def test_kill_switch_does_not_trip_within_the_limit():
    result, _ = run({0: [market("long", Side.BUY, 1)]}, RiskLimits(max_loss=100),
                    events=falling())
    assert result.risk_halted_at is None


def test_reducing_order_may_not_flip_the_position_after_a_halt():
    risk = RiskLimits(max_loss=2)
    plan = {0: [market("long", Side.BUY, 1)], 5: [market("flip", Side.SELL, 2)]}
    result, _ = run(plan, risk, events=falling())
    assert statuses(result)["flip"] == "rejected_risk"
