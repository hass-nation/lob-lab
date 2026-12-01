"""Unit tests for order validation, matching, queueing, and accounting."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from lob_lab import (
    EngineConfig,
    MatchingEngine,
    Order,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

D = Decimal
T0 = datetime(2026, 1, 2, 9, 30, tzinfo=timezone.utc)


def order(
    order_id: str,
    side: Side,
    qty: str = "1",
    price: str | None = "100",
    *,
    owner: str | None = None,
    tif: TimeInForce = TimeInForce.GTC,
    kind: OrderType = OrderType.LIMIT,
    expires_at: datetime | None = None,
) -> Order:
    return Order(
        order_id=order_id,
        owner_id=owner or f"owner-{order_id}",
        side=side,
        quantity=qty,
        price=price,
        order_type=kind,
        time_in_force=tif,
        submitted_at=T0,
        expires_at=expires_at,
    )


def test_empty_book_has_no_quotes_or_midprice() -> None:
    snap = MatchingEngine().snapshot(T0)
    assert snap.best_bid is snap.best_ask is None
    assert snap.spread is snap.midprice is snap.microprice is None
    assert snap.bid_quantity == snap.ask_quantity == 0


def test_non_crossing_limit_order_rests() -> None:
    engine = MatchingEngine()
    result = engine.submit(order("b1", Side.BUY, price="99"), T0)
    assert result.status is OrderStatus.RESTING
    assert result.remaining_quantity == D("1")
    assert engine.snapshot(T0).best_bid == D("99")


def test_crossing_buy_executes_at_resting_ask_price() -> None:
    engine = MatchingEngine()
    engine.submit(order("ask", Side.SELL, price="100"), T0)
    result = engine.submit(order("buy", Side.BUY, price="101"), T0 + timedelta(seconds=1))
    assert result.status is OrderStatus.FILLED
    assert result.fills[0].price == D("100")
    assert result.fills[0].maker_order_id == "ask"


def test_crossing_sell_executes_at_resting_bid_price() -> None:
    engine = MatchingEngine()
    engine.submit(order("bid", Side.BUY, price="100"), T0)
    result = engine.submit(order("sell", Side.SELL, price="99"), T0 + timedelta(seconds=1))
    assert result.fills[0].price == D("100")
    assert result.fills[0].maker_side is Side.BUY


def test_partial_fill_rests_limit_remainder() -> None:
    engine = MatchingEngine()
    engine.submit(order("ask", Side.SELL, "2", "100"), T0)
    result = engine.submit(order("buy", Side.BUY, "5", "100"), T0 + timedelta(seconds=1))
    assert result.status is OrderStatus.PARTIALLY_FILLED
    assert result.filled_quantity == D("2")
    assert result.remaining_quantity == D("3")
    assert engine.queue_position("buy") == D("0")


def test_same_price_uses_fifo_priority() -> None:
    engine = MatchingEngine()
    engine.submit(order("ask-1", Side.SELL, "2", "100"), T0)
    engine.submit(order("ask-2", Side.SELL, "2", "100"), T0 + timedelta(seconds=1))
    result = engine.submit(order("buy", Side.BUY, "3", "100"), T0 + timedelta(seconds=2))
    assert [fill.maker_order_id for fill in result.fills] == ["ask-1", "ask-2"]
    assert [fill.quantity for fill in result.fills] == [D("2"), D("1")]


def test_better_price_precedes_older_worse_price() -> None:
    engine = MatchingEngine()
    engine.submit(order("ask-worse", Side.SELL, "1", "101"), T0)
    engine.submit(order("ask-better", Side.SELL, "1", "100"), T0 + timedelta(seconds=1))
    result = engine.submit(order("buy", Side.BUY, "1", "101"), T0 + timedelta(seconds=2))
    assert result.fills[0].maker_order_id == "ask-better"
    assert result.fills[0].price == D("100")


def test_market_order_sweeps_multiple_price_levels() -> None:
    engine = MatchingEngine()
    engine.submit(order("a1", Side.SELL, "2", "100"), T0)
    engine.submit(order("a2", Side.SELL, "3", "101"), T0 + timedelta(seconds=1))
    market = order("market-buy", Side.BUY, "4", None, kind=OrderType.MARKET)
    result = engine.submit(market, T0 + timedelta(seconds=2))
    assert [fill.price for fill in result.fills] == [D("100"), D("101")]
    assert result.filled_quantity == D("4")
    assert result.remaining_quantity == 0
    assert engine.snapshot(T0 + timedelta(seconds=3)).best_ask == D("101")


def test_market_order_without_liquidity_cancels_full_quantity() -> None:
    engine = MatchingEngine()
    market = order("m", Side.BUY, "3", None, kind=OrderType.MARKET)
    result = engine.submit(market, T0)
    assert result.status is OrderStatus.CANCELLED
    assert result.filled_quantity == 0
    assert result.remaining_quantity == D("3")
    assert engine.depth(Side.BUY) == ()


def test_ioc_partial_fill_reports_cancelled_residual() -> None:
    engine = MatchingEngine()
    engine.submit(order("ask", Side.SELL, "2", "100"), T0)
    incoming = order("ioc", Side.BUY, "5", "100", tif=TimeInForce.IOC)
    result = engine.submit(incoming, T0 + timedelta(seconds=1))
    assert result.status is OrderStatus.PARTIALLY_FILLED
    assert result.filled_quantity == D("2")
    assert result.remaining_quantity == D("3")
    assert engine.queue_position("ioc") is None


def test_cancel_removes_order_and_reports_unfilled_quantity() -> None:
    engine = MatchingEngine()
    engine.submit(order("b", Side.BUY, "4", "99"), T0)
    result = engine.cancel("b", T0 + timedelta(seconds=1))
    assert result is not None
    assert result.status is OrderStatus.CANCELLED
    assert result.remaining_quantity == D("4")
    assert engine.snapshot(T0 + timedelta(seconds=1)).best_bid is None


def test_cancel_unknown_order_returns_none() -> None:
    assert MatchingEngine().cancel("missing", T0) is None


def test_queue_position_is_quantity_ahead() -> None:
    engine = MatchingEngine()
    engine.submit(order("b1", Side.BUY, "2", "99"), T0)
    engine.submit(order("b2", Side.BUY, "3", "99"), T0 + timedelta(seconds=1))
    assert engine.queue_position("b1") == 0
    assert engine.queue_position("b2") == D("2")


def test_queue_position_updates_after_ahead_order_fills() -> None:
    engine = MatchingEngine()
    engine.submit(order("a1", Side.SELL, "2", "100"), T0)
    engine.submit(order("a2", Side.SELL, "3", "100"), T0 + timedelta(seconds=1))
    engine.submit(order("buy", Side.BUY, "2", "100"), T0 + timedelta(seconds=2))
    assert engine.queue_position("a2") == 0


def test_expiry_removes_order_at_exclusive_deadline() -> None:
    engine = MatchingEngine()
    deadline = T0 + timedelta(seconds=10)
    engine.submit(order("exp", Side.SELL, expires_at=deadline), T0)
    results = engine.expire_orders(deadline)
    assert len(results) == 1
    assert results[0].status is OrderStatus.EXPIRED
    assert engine.snapshot(deadline).best_ask is None


def test_expired_order_is_not_available_to_incoming_match() -> None:
    engine = MatchingEngine()
    deadline = T0 + timedelta(seconds=2)
    engine.submit(order("exp", Side.SELL, expires_at=deadline), T0)
    result = engine.submit(order("buy", Side.BUY, price="100"), deadline)
    assert result.status is OrderStatus.RESTING
    assert result.fills == ()


def test_order_expired_before_acceptance_is_not_resting() -> None:
    engine = MatchingEngine()
    expired = order("late", Side.BUY, expires_at=T0 + timedelta(seconds=1))
    result = engine.submit(expired, T0 + timedelta(seconds=1))
    assert result.status is OrderStatus.EXPIRED
    assert engine.depth(Side.BUY) == ()


def test_duplicate_order_id_is_rejected() -> None:
    engine = MatchingEngine()
    engine.submit(order("same", Side.BUY), T0)
    result = engine.submit(order("same", Side.SELL), T0 + timedelta(seconds=1))
    assert result.status is OrderStatus.REJECTED
    assert result.message == "duplicate order_id"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"quantity": "0"},
        {"quantity": "-1"},
        {"quantity": "NaN"},
        {"quantity": "Infinity"},
        {"price": "0"},
        {"price": "-2"},
        {"price": None},
    ],
)
def test_invalid_limit_order_values_are_rejected_at_construction(kwargs: dict[str, str]) -> None:
    values = {"quantity": "1", "price": "10"}
    values.update(kwargs)
    with pytest.raises(ValueError):
        Order("bad", "owner", Side.BUY, **values)


def test_market_order_cannot_have_price() -> None:
    with pytest.raises(ValueError, match="must not specify a price"):
        Order("m", "owner", Side.BUY, 1, OrderType.MARKET, 10)


def test_market_order_defaults_to_ioc() -> None:
    market = Order("m", "owner", Side.BUY, 1, OrderType.MARKET)
    assert market.time_in_force is TimeInForce.IOC


def test_fee_accounting_for_maker_and_taker() -> None:
    engine = MatchingEngine(EngineConfig(maker_fee_bps=D("1"), taker_fee_bps=D("2")))
    engine.submit(order("ask", Side.SELL, "2", "100", owner="maker"), T0)
    result = engine.submit(
        order("buy", Side.BUY, "2", "100", owner="taker"), T0 + timedelta(seconds=1)
    )
    fill = result.fills[0]
    assert fill.notional == D("200")
    assert fill.maker_fee == D("0.02")
    assert fill.taker_fee == D("0.04")
    assert engine.account("maker").cash == D("199.98")
    assert engine.account("taker").cash == D("-200.04")
    assert engine.account("maker").fees_paid == D("0.02")
    assert engine.account("taker").inventory == D("2")


def test_zero_fee_default_preserves_cash_conservation() -> None:
    engine = MatchingEngine()
    engine.submit(order("ask", Side.SELL, "3", "12", owner="s"), T0)
    engine.submit(order("buy", Side.BUY, "3", "12", owner="b"), T0 + timedelta(seconds=1))
    assert engine.account("s").cash + engine.account("b").cash == 0
    assert engine.account("s").inventory + engine.account("b").inventory == 0


def test_realized_pnl_when_long_position_is_closed() -> None:
    engine = MatchingEngine()
    engine.submit(order("ask1", Side.SELL, "2", "10", owner="seller"), T0)
    engine.submit(order("buy1", Side.BUY, "2", "10", owner="trader"), T0)
    engine.submit(order("bid2", Side.BUY, "2", "12", owner="buyer"), T0 + timedelta(seconds=1))
    engine.submit(order("sell2", Side.SELL, "2", "12", owner="trader"), T0 + timedelta(seconds=2))
    assert engine.account("trader").inventory == 0
    assert engine.account("trader").realized_pnl == D("4")


def test_trade_prints_match_fills_and_aggressor_side() -> None:
    engine = MatchingEngine()
    engine.submit(order("ask", Side.SELL), T0)
    result = engine.submit(order("buy", Side.BUY), T0 + timedelta(seconds=1))
    assert len(engine.trade_prints) == len(engine.fills) == 1
    assert engine.trade_prints[0].aggressor_side is Side.BUY
    assert engine.trade_prints[0].price == result.fills[0].price


def test_depth_aggregates_each_price_and_sorts_best_first() -> None:
    engine = MatchingEngine()
    engine.submit(order("b1", Side.BUY, "2", "99"), T0)
    engine.submit(order("b2", Side.BUY, "3", "99"), T0 + timedelta(seconds=1))
    engine.submit(order("b3", Side.BUY, "4", "98"), T0 + timedelta(seconds=2))
    depth = engine.depth(Side.BUY)
    assert [(x.price, x.quantity, x.order_count) for x in depth] == [
        (D("99"), D("5"), 2),
        (D("98"), D("4"), 1),
    ]


def test_depth_level_limit_and_zero_levels() -> None:
    engine = MatchingEngine()
    for idx, price in enumerate(("99", "98", "97")):
        engine.submit(order(f"b{idx}", Side.BUY, price=price), T0 + timedelta(seconds=idx))
    assert len(engine.depth(Side.BUY, 2)) == 2
    assert engine.depth(Side.BUY, 0) == ()


def test_negative_depth_limit_is_invalid() -> None:
    with pytest.raises(ValueError):
        MatchingEngine().depth(Side.BUY, -1)


def test_snapshot_calculates_spread_mid_and_microprice() -> None:
    engine = MatchingEngine()
    engine.submit(order("bid", Side.BUY, "3", "99"), T0)
    engine.submit(order("ask", Side.SELL, "1", "101"), T0)
    snap = engine.snapshot(T0)
    assert snap.spread == D("2")
    assert snap.midprice == D("100")
    assert snap.microprice == D("100.5")


def test_one_sided_book_has_no_spread_or_midprice() -> None:
    engine = MatchingEngine()
    engine.submit(order("bid", Side.BUY, price="99"), T0)
    snap = engine.snapshot(T0)
    assert snap.best_bid == D("99")
    assert snap.best_ask is None
    assert snap.spread is snap.midprice is None


def test_tick_size_rejects_misaligned_price() -> None:
    engine = MatchingEngine(EngineConfig(price_tick=D("0.05")))
    result = engine.submit(order("off-tick", Side.BUY, price="100.03"), T0)
    assert result.status is OrderStatus.REJECTED
    assert engine.depth(Side.BUY) == ()


def test_tick_size_accepts_aligned_price() -> None:
    engine = MatchingEngine(EngineConfig(price_tick=D("0.05")))
    result = engine.submit(order("on-tick", Side.BUY, price="100.05"), T0)
    assert result.status is OrderStatus.RESTING


@pytest.mark.parametrize("bps", ["-1", "NaN", "Infinity"])
def test_invalid_fee_config_is_rejected(bps: str) -> None:
    with pytest.raises(ValueError):
        EngineConfig(maker_fee_bps=D(bps))


def test_invalid_tick_config_is_rejected() -> None:
    with pytest.raises(ValueError):
        EngineConfig(price_tick=D("0"))


def test_naive_timestamp_is_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        MatchingEngine().submit(order("b", Side.BUY), datetime(2026, 1, 1))


def test_out_of_order_event_time_is_rejected() -> None:
    engine = MatchingEngine()
    engine.submit(order("b", Side.BUY), T0 + timedelta(seconds=2))
    with pytest.raises(ValueError, match="cannot move backwards"):
        engine.submit(order("a", Side.SELL), T0 + timedelta(seconds=1))


def test_order_timestamp_cannot_be_in_the_engine_future() -> None:
    engine = MatchingEngine()
    future = order("future", Side.BUY)
    future.submitted_at = T0 + timedelta(seconds=5)
    with pytest.raises(ValueError, match="later than engine time"):
        engine.submit(future, T0)


def test_expiry_must_be_after_submission_time() -> None:
    with pytest.raises(ValueError, match="after submitted_at"):
        order("bad-expiry", Side.BUY, expires_at=T0)


def test_order_requires_nonempty_identifiers() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        Order("", "owner", Side.BUY, 1, price=1)


def test_sell_market_sweeps_bids_best_to_worst() -> None:
    engine = MatchingEngine()
    engine.submit(order("b1", Side.BUY, "1", "100"), T0)
    engine.submit(order("b2", Side.BUY, "1", "99"), T0 + timedelta(seconds=1))
    result = engine.submit(
        order("market-sell", Side.SELL, "2", None, kind=OrderType.MARKET),
        T0 + timedelta(seconds=2),
    )
    assert [fill.price for fill in result.fills] == [D("100"), D("99")]


def test_partially_filled_resting_order_can_be_cancelled() -> None:
    engine = MatchingEngine()
    engine.submit(order("ask", Side.SELL, "2", "100"), T0)
    engine.submit(order("bid", Side.BUY, "5", "100"), T0 + timedelta(seconds=1))
    result = engine.cancel("bid", T0 + timedelta(seconds=2))
    assert result is not None
    assert result.filled_quantity == D("2")
    assert result.remaining_quantity == D("3")


def test_expiring_partially_filled_order_reports_remaining_quantity() -> None:
    engine = MatchingEngine()
    deadline = T0 + timedelta(seconds=10)
    engine.submit(order("ask", Side.SELL, "2", "100"), T0)
    engine.submit(order("bid", Side.BUY, "5", "100", expires_at=deadline), T0)
    expired = engine.expire_orders(deadline)[0]
    assert expired.filled_quantity == D("2")
    assert expired.remaining_quantity == D("3")
