"""Integration tests for event replay, information timing, and execution costs."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from lob_lab import (
    CancelRequest,
    EventType,
    LatencyModel,
    MarketEvent,
    Order,
    OrderType,
    ReplayConfig,
    ReplaySimulator,
    Side,
)

D = Decimal
T0 = datetime(2026, 1, 2, 9, 30, tzinfo=UTC)


def quote(ms=0, bid="99", ask="101", bid_qty="5", ask_qty="5", symbol="X"):
    return MarketEvent(
        T0 + timedelta(milliseconds=ms),
        symbol,
        EventType.QUOTE,
        bid_price=D(bid),
        ask_price=D(ask),
        bid_quantity=D(bid_qty),
        ask_quantity=D(ask_qty),
        sequence=ms,
    )


def trade(ms, price, qty, side):
    return MarketEvent(
        T0 + timedelta(milliseconds=ms),
        "X",
        EventType.TRADE,
        price=D(price),
        quantity=D(qty),
        side=Side(side),
        sequence=ms,
    )


class OneShotAgent:
    def __init__(self, factory):
        self.factory = factory
        self.done = False
        self.contexts = []

    def on_event(self, event, context):
        self.contexts.append(context)
        if self.done:
            return ()
        self.done = True
        return self.factory(event, context)


class CallbackAgent:
    def __init__(self, factory):
        self.factory = factory

    def on_event(self, event, context):
        return self.factory(event, context)


def test_empty_replay_is_invalid():
    with pytest.raises(ValueError, match="at least one"):
        ReplaySimulator().run([], OneShotAgent(lambda *_: ()))


def test_replay_rejects_out_of_order_events():
    with pytest.raises(ValueError, match="sorted"):
        ReplaySimulator().run([quote(2), quote(1)], OneShotAgent(lambda *_: ()))


def test_replay_supports_only_one_symbol_per_run():
    with pytest.raises(ValueError, match="one symbol"):
        ReplaySimulator().run(
            [quote(symbol="X"), quote(1, symbol="Y")], OneShotAgent(lambda *_: ())
        )


def test_delayed_feed_context_does_not_expose_later_quote():
    events = [quote(0, bid="99", ask="101"), quote(1, bid="199", ask="201")]
    agent = OneShotAgent(lambda *_: ())
    result = ReplaySimulator(
        ReplayConfig(latency=LatencyModel(market_data_ms=10))
    ).run(events, agent)
    assert [record.best_bid for record in result.observations] == [D("99"), D("199")]
    assert agent.contexts[0].timestamp == T0 + timedelta(milliseconds=10)
    assert agent.contexts[0].best_ask == D("101")


def test_context_reserves_limit_orders_that_are_still_in_flight():
    contexts = []

    class PendingOrderAgent:
        def on_event(self, event, context):
            contexts.append(context)
            if context.observations_seen == 1:
                return [Order("pending-limit", "agent", Side.BUY, 3, price="90")]
            return ()

    config = ReplayConfig(latency=LatencyModel(order_ms=10))
    ReplaySimulator(config).run([quote(0), quote(1)], PendingOrderAgent())
    assert contexts[1].working_buy_quantity == D("3")
    assert contexts[1].working_sell_quantity == 0


def test_market_order_executes_at_latest_exchange_quote_after_latency():
    events = [quote(0, ask="101"), quote(3, ask="105")]

    def action(_event, context):
        return [Order("latency-buy", "agent", Side.BUY, 1, OrderType.MARKET)]

    result = ReplaySimulator(ReplayConfig(latency=LatencyModel(order_ms=5))).run(
        events, OneShotAgent(action)
    )
    assert len(result.fills) == 1
    assert result.fills[0].timestamp == T0 + timedelta(milliseconds=5)
    assert result.fills[0].reference_price == D("105")
    assert result.fills[0].price == D("105")


def test_aggressive_order_is_limited_by_displayed_touch_size():
    def action(_event, context):
        return [Order("partial", "agent", Side.BUY, 5, OrderType.MARKET)]

    result = ReplaySimulator().run([quote(ask="101", ask_qty="2")], OneShotAgent(action))
    assert result.fills[0].quantity == D("2")
    assert result.orders[0].status == "partially_filled"
    assert result.orders[0].remaining_quantity == D("3")


def test_taker_fee_and_slippage_are_included_in_fill_and_ledger():
    config = ReplayConfig(taker_fee_bps="2", slippage_bps="10")

    def action(_event, context):
        return [Order("costed", "agent", Side.BUY, 1, OrderType.MARKET)]

    result = ReplaySimulator(config).run([quote(ask="100", ask_qty="2")], OneShotAgent(action))
    fill = result.fills[0]
    assert fill.reference_price == D("100")
    assert fill.price == D("100.1")
    assert fill.fee == D("0.02002")
    assert result.fees_paid == D("0.02002")
    assert result.final_cash == D("-100.12002")
    assert result.final_inventory == D("1")


def test_tick_slippage_is_applied_in_adverse_direction_for_buys_and_sells():
    config = ReplayConfig(slippage_ticks="1", price_tick="0.05")

    def buy(_event, _context):
        return [Order("buy", "agent", Side.BUY, 1, OrderType.MARKET)]

    buy_result = ReplaySimulator(config).run([quote(ask="100")], OneShotAgent(buy))
    assert buy_result.fills[0].price == D("100.05")

    def sell(_event, _context):
        return [Order("sell", "agent", Side.SELL, 1, OrderType.MARKET)]

    sell_result = ReplaySimulator(config).run([quote(bid="100")], OneShotAgent(sell))
    assert sell_result.fills[0].price == D("99.95")


def test_limit_order_does_not_fill_if_modeled_slippage_breaks_limit():
    def action(_event, _context):
        return [Order("limit", "agent", Side.BUY, 1, price="100")]

    result = ReplaySimulator(ReplayConfig(slippage_ticks=1, price_tick="0.05")).run(
        [quote(ask="100")], OneShotAgent(action)
    )
    assert result.fills == ()
    assert result.orders[0].status == "cancelled_at_end"


def test_resting_order_fills_only_after_queue_ahead_is_consumed():
    actions = {"placed": False}

    def agent_fn(event, context):
        if event.event_type is EventType.QUOTE and not actions["placed"]:
            actions["placed"] = True
            return [Order("passive", "agent", Side.BUY, 4, price="100")]
        return ()

    events = [
        quote(0, bid="100", ask="102", bid_qty="5"),
        trade(1, "100", "7", "sell"),
        trade(2, "100", "2", "sell"),
    ]
    result = ReplaySimulator().run(events, OneShotAgent(agent_fn))
    assert [fill.quantity for fill in result.fills] == [D("2"), D("2")]
    assert all(fill.maker for fill in result.fills)
    assert result.orders[0].status == "filled"


def test_passive_fill_charges_maker_fee():
    placed = {"value": False}

    def action(event, _context):
        if event.event_type is EventType.QUOTE and not placed["value"]:
            placed["value"] = True
            return [Order("maker", "agent", Side.BUY, 1, price="100")]
        return ()

    result = ReplaySimulator(ReplayConfig(maker_fee_bps=10)).run(
        [quote(0, bid="100", ask="102", bid_qty="0"), trade(1, "99", "1", "sell")],
        OneShotAgent(action),
    )
    assert result.fills[0].maker
    assert result.fills[0].fee == D("0.1")


def test_cancel_request_removes_resting_order():
    placed = {"value": False}

    def action(event, _context):
        if event.event_type is EventType.QUOTE and not placed["value"]:
            placed["value"] = True
            return [Order("rest", "agent", Side.BUY, 2, price="90")]
        if event.timestamp == T0 + timedelta(milliseconds=1):
            return [CancelRequest("rest")]
        return ()

    result = ReplaySimulator().run([quote(0), quote(1), quote(2)], CallbackAgent(action))
    assert result.orders[0].status == "cancelled"
    assert result.orders[0].remaining_quantity == D("2")


def test_order_expires_before_trade_at_deadline():
    expiry = T0 + timedelta(milliseconds=1)

    def action(event, _context):
        if event.event_type is EventType.QUOTE:
            return [Order("expiring", "agent", Side.BUY, 1, price="100", expires_at=expiry)]
        return ()

    result = ReplaySimulator().run(
        [quote(0, bid="100", ask="102", bid_qty="0"), trade(1, "99", "5", "sell")],
        OneShotAgent(action),
    )
    assert result.fills == ()
    assert result.orders[0].status == "expired"


def test_cancel_arriving_before_delayed_order_prevents_late_resting_order():
    count = {"events": 0}

    def action(event, _context):
        count["events"] += 1
        if count["events"] == 1:
            return [Order("delayed", "agent", Side.BUY, 1, price="90")]
        if count["events"] == 2:
            return [CancelRequest("delayed")]
        return ()

    config = ReplayConfig(latency=LatencyModel(order_ms=10, cancel_ms=0))
    result = ReplaySimulator(config).run([quote(0), quote(1), quote(20)], CallbackAgent(action))
    assert result.orders[0].status == "cancelled_before_arrival"


def test_seeded_latency_is_reproducible():
    config = ReplayConfig(latency=LatencyModel(order_ms=2, market_data_ms=3, jitter_ms=5), seed=9)

    def make_agent():
        return OneShotAgent(
            lambda _event, _context: [Order("seeded", "agent", Side.BUY, 1, OrderType.MARKET)]
        )

    first = ReplaySimulator(config).run([quote(i * 2) for i in range(5)], make_agent())
    second = ReplaySimulator(config).run([quote(i * 2) for i in range(5)], make_agent())
    assert first == second


@pytest.mark.parametrize(
    "kwargs",
    [
        {"maker_fee_bps": -1},
        {"taker_fee_bps": "NaN"},
        {"slippage_bps": -1},
        {"slippage_ticks": -1},
        {"price_tick": 0},
    ],
)
def test_invalid_replay_cost_config_is_rejected(kwargs):
    with pytest.raises(ValueError):
        ReplayConfig(**kwargs)


def test_negative_latency_is_rejected():
    with pytest.raises(ValueError, match="non-negative"):
        LatencyModel(order_ms=-1)


def test_replay_context_contains_only_current_visible_event():
    observed = []

    class InspectAgent:
        def on_event(self, event, context):
            observed.append(
                (event.timestamp, context.visible_event.timestamp, context.observations_seen)
            )
            return ()

    ReplaySimulator().run([quote(0), quote(1), quote(2)], InspectAgent())
    assert all(event_time == context_time for event_time, context_time, _ in observed)
    assert [n for _, _, n in observed] == [1, 2, 3]


def test_duplicate_agent_order_id_fails_loudly():
    class BadAgent:
        def on_event(self, event, context):
            return [Order("same", "agent", Side.BUY, 1, price="90")]

    with pytest.raises(ValueError, match="duplicate order_id"):
        ReplaySimulator().run([quote(0), quote(1)], BadAgent())
