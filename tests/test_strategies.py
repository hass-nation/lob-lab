"""Tests for baseline strategy schedules, signals, and inventory constraints."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from lob_lab import (
    CancelRequest,
    EventType,
    MarketEvent,
    MarketMakingConfig,
    MarketMakingStrategy,
    MeanReversionStrategy,
    MomentumStrategy,
    Order,
    OrderType,
    ParticipationConfig,
    ParticipationStrategy,
    ReplayConfig,
    ReplayContext,
    ReplaySimulator,
    Side,
    SignalConfig,
    SyntheticConfig,
    TWAPConfig,
    TWAPStrategy,
    TimeInForce,
    VWAPConfig,
    VWAPStrategy,
    generate_synthetic_events,
)

D = Decimal
T0 = datetime(2026, 1, 2, 9, 30, tzinfo=timezone.utc)


def quote(ms, bid="99", ask="101", bid_qty="100", ask_qty="100"):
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


def context(event, *, timestamp=None, inventory="0"):
    return ReplayContext(
        timestamp=timestamp or event.timestamp,
        visible_event=event,
        best_bid=event.bid_price,
        best_ask=event.ask_price,
        bid_quantity=event.bid_quantity,
        ask_quantity=event.ask_quantity,
        cash=D("0"),
        inventory=D(inventory),
        observations_seen=1,
    )


class RecordAgent:
    def __init__(self, strategy):
        self.strategy = strategy

    def on_event(self, event, ctx):
        return self.strategy.on_event(event, ctx)


def test_twap_emits_equal_slices_and_exact_total_quantity():
    config = TWAPConfig(Side.BUY, 10, T0, T0 + timedelta(seconds=4), slices=4)
    strategy = TWAPStrategy(config)
    emitted = []
    for second in range(5):
        event = quote(second * 1000)
        emitted.extend(strategy.on_event(event, context(event)))
    assert len(emitted) == 4
    assert [order.quantity for order in emitted] == [D("2.5")] * 4
    assert sum((order.quantity for order in emitted), D("0")) == D("10")
    assert all(order.order_type is OrderType.MARKET for order in emitted)


def test_twap_does_not_send_before_start_or_on_trade_events():
    strategy = TWAPStrategy(TWAPConfig(Side.SELL, 2, T0, T0 + timedelta(seconds=2), slices=2))
    event = quote(-1)
    assert strategy.on_event(event, context(event)) == ()
    trade = MarketEvent(T0, "X", EventType.TRADE, price=100, quantity=1, side=Side.BUY)
    assert strategy.on_event(trade, context(quote(0))) == ()


def test_vwap_uses_only_configured_ex_ante_weights():
    strategy = VWAPStrategy(
        VWAPConfig(Side.BUY, 8, T0, T0 + timedelta(seconds=2), (1, 2, 1))
    )
    emitted = []
    for second in range(3):
        event = quote(second * 1000)
        emitted.extend(strategy.on_event(event, context(event)))
    assert [order.quantity for order in emitted] == [D("2"), D("4"), D("2")]
    assert strategy.config.volume_weights == (D("1"), D("2"), D("1"))


def test_vwap_zero_weight_bucket_does_not_emit_zero_quantity_order():
    strategy = VWAPStrategy(
        VWAPConfig(Side.SELL, 5, T0, T0 + timedelta(seconds=2), (0, 1, 0))
    )
    emitted = []
    for second in range(3):
        event = quote(second * 1000)
        emitted.extend(strategy.on_event(event, context(event)))
    assert len(emitted) == 1
    assert emitted[0].quantity == D("5")


def test_participation_strategy_caps_clip_and_total_target():
    strategy = ParticipationStrategy(
        ParticipationConfig(Side.BUY, quantity=5, participation_rate="0.5", max_clip=2)
    )
    events = generate_synthetic_events(SyntheticConfig(n_events=1))
    trade = MarketEvent(T0, "X", EventType.TRADE, price=100, quantity=10, side=Side.BUY)
    ctx = context(quote(0))
    first = strategy.on_event(trade, ctx)[0]
    second = strategy.on_event(trade, ctx)[0]
    third = strategy.on_event(trade, ctx)[0]
    fourth = strategy.on_event(trade, ctx)
    assert [first.quantity, second.quantity, third.quantity] == [D("2"), D("2"), D("1")]
    assert fourth == ()
    assert events[0].event_type is EventType.QUOTE


def test_momentum_and_mean_reversion_take_opposite_sides():
    up = [quote(0, "99", "101"), quote(1, "100", "102")]
    momentum = ReplaySimulator().run(
        up,
        RecordAgent(MomentumStrategy(SignalConfig(lookback=1, threshold_bps=1, max_signals=1))),
    )
    mean_reversion = ReplaySimulator().run(
        up,
        RecordAgent(MeanReversionStrategy(SignalConfig(lookback=1, threshold_bps=1, max_signals=1))),
    )
    assert momentum.fills[0].side is Side.BUY
    assert mean_reversion.fills[0].side is Side.SELL


def test_signal_strategies_wait_for_full_lookback():
    strategy = MomentumStrategy(SignalConfig(lookback=3, threshold_bps=0, max_signals=1))
    for index in range(3):
        event = quote(index, str(99 + index), str(101 + index))
        assert strategy.on_event(event, context(event)) == ()


def test_market_maker_posts_both_sides_away_from_crossing_quote():
    strategy = MarketMakingStrategy(
        MarketMakingConfig(order_quantity=2, tick_size="0.01", half_spread_ticks=1)
    )
    event = quote(0, "99", "101")
    intents = strategy.on_event(event, context(event))
    orders = [item for item in intents if isinstance(item, Order)]
    assert len(orders) == 2
    buy = next(item for item in orders if item.side is Side.BUY)
    sell = next(item for item in orders if item.side is Side.SELL)
    assert buy.price == D("99.99")
    assert sell.price == D("100.01")
    assert buy.price < event.ask_price
    assert sell.price > event.bid_price
    assert buy.expires_at == T0 + timedelta(milliseconds=1000)


def test_market_maker_respects_inventory_limit_by_only_quoting_reducing_side():
    strategy = MarketMakingStrategy(MarketMakingConfig(inventory_limit=2))
    event = quote(0)
    intents = strategy.on_event(event, context(event, inventory="2"))
    orders = [item for item in intents if isinstance(item, Order)]
    assert [item.side for item in orders] == [Side.SELL]


def test_market_maker_clips_order_size_to_remaining_inventory_capacity():
    strategy = MarketMakingStrategy(MarketMakingConfig(order_quantity=2, inventory_limit=5))
    event = quote(0)
    intents = strategy.on_event(event, context(event, inventory="4.5"))
    buy = next(item for item in intents if isinstance(item, Order) and item.side is Side.BUY)
    assert buy.quantity == D("0.5")


def test_market_maker_reserves_quantity_already_working_in_book():
    strategy = MarketMakingStrategy(MarketMakingConfig(order_quantity=2, inventory_limit=5))
    event = quote(0)
    ctx = context(event, inventory="4")
    ctx = ReplayContext(
        timestamp=ctx.timestamp,
        visible_event=ctx.visible_event,
        best_bid=ctx.best_bid,
        best_ask=ctx.best_ask,
        bid_quantity=ctx.bid_quantity,
        ask_quantity=ctx.ask_quantity,
        cash=ctx.cash,
        inventory=ctx.inventory,
        observations_seen=ctx.observations_seen,
        working_buy_quantity=D("0.75"),
    )
    intents = strategy.on_event(event, ctx)
    buy = next(item for item in intents if isinstance(item, Order) and item.side is Side.BUY)
    assert buy.quantity == D("0.25")


def test_market_maker_cancels_previous_quotes_before_replacing():
    strategy = MarketMakingStrategy()
    first = quote(0)
    first_intents = strategy.on_event(first, context(first))
    second = quote(1, bid="99.1", ask="101.1")
    second_intents = strategy.on_event(second, context(second))
    cancels = [item for item in second_intents if isinstance(item, CancelRequest)]
    new_orders = [item for item in second_intents if isinstance(item, Order)]
    assert {item.order_id for item in cancels} == {
        item.order_id for item in first_intents if isinstance(item, Order)
    }
    assert len(new_orders) == 2


def test_execution_strategy_replay_includes_fees_and_partial_fills():
    start, end = T0, T0 + timedelta(seconds=2)
    strategy = TWAPStrategy(TWAPConfig(Side.BUY, 4, start, end, slices=2))
    events = [quote(0, ask_qty="1"), quote(1000, ask_qty="1"), quote(2000, ask_qty="1")]
    result = ReplaySimulator(ReplayConfig(taker_fee_bps=5)).run(events, RecordAgent(strategy))
    assert result.fees_paid > 0
    assert sum((fill.quantity for fill in result.fills), D("0")) <= D("3")
    assert result.final_inventory <= D("3")


@pytest.mark.parametrize(
    "factory",
    [
        lambda: TWAPConfig(Side.BUY, 1, T0, T0),
        lambda: VWAPConfig(Side.BUY, 1, T0, T0 + timedelta(seconds=1), (0, 0)),
        lambda: ParticipationConfig(Side.BUY, 1, participation_rate=0),
        lambda: SignalConfig(lookback=0),
        lambda: MarketMakingConfig(inventory_limit=0),
    ],
)
def test_invalid_strategy_configuration_is_rejected(factory):
    with pytest.raises(ValueError):
        factory()


def test_twap_requires_aware_times():
    with pytest.raises(ValueError, match="timezone-aware"):
        TWAPConfig(Side.BUY, 1, datetime(2026, 1, 2), T0 + timedelta(seconds=1))
