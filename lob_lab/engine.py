"""Deterministic price-time-priority limit-order-book matching engine."""

from __future__ import annotations

import logging
from collections import defaultdict, deque
from datetime import datetime, timezone
from decimal import Decimal
from typing import Deque

from .config import EngineConfig
from .models import (
    Account,
    BookLevel,
    EngineSnapshot,
    Fill,
    Order,
    OrderResult,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
    TradePrint,
)

logger = logging.getLogger(__name__)


class MatchingEngine:
    """Single-symbol, in-memory continuous double-auction matching engine.

    The engine is intentionally single-threaded. It has no network gateway,
    clearing model, margin checks, hidden liquidity, or venue-specific rules.
    Prices and quantities use :class:`~decimal.Decimal`. At a price level,
    resting orders execute FIFO by acceptance sequence. Incoming crossing
    orders pay taker fees; resting orders pay maker fees.
    """

    def __init__(self, config: EngineConfig | None = None) -> None:
        self.config = config or EngineConfig()
        self._bids: dict[Decimal, Deque[Order]] = defaultdict(deque)
        self._asks: dict[Decimal, Deque[Order]] = defaultdict(deque)
        self._orders: dict[str, Order] = {}
        self._seen_order_ids: set[str] = set()
        self._accounts: dict[str, Account] = {}
        self._fills: list[Fill] = []
        self._prints: list[TradePrint] = []
        self._filled_by_order: dict[str, Decimal] = defaultdict(Decimal)
        self._sequence = 0
        self._trade_id = 0
        self._now: datetime | None = None

    @property
    def current_time(self) -> datetime | None:
        """Latest event time processed by the engine."""
        return self._now

    @property
    def fills(self) -> tuple[Fill, ...]:
        """All fills in chronological engine processing order."""
        return tuple(self._fills)

    @property
    def trade_prints(self) -> tuple[TradePrint, ...]:
        """Public tape records corresponding to executed trades."""
        return tuple(self._prints)

    @property
    def accounts(self) -> dict[str, Account]:
        """Read-only-by-convention account mapping, keyed by participant id."""
        return dict(self._accounts)

    def account(self, owner_id: str) -> Account:
        """Get or create a participant's simulated ledger."""
        if not owner_id:
            raise ValueError("owner_id must be non-empty")
        return self._accounts.setdefault(owner_id, Account(owner_id=owner_id))

    def submit(self, order: Order, now: datetime | None = None) -> OrderResult:
        """Accept and match an order at ``now``; return its outcome.

        Timestamp must be timezone-aware and cannot move backwards. A limit
        GTC remainder joins the back of its price queue. IOC and market
        remainders are cancelled immediately after matching.
        """
        timestamp = self._resolve_time(now, order.submitted_at)
        if order.submitted_at is not None and order.submitted_at > timestamp:
            raise ValueError("order submitted_at cannot be later than engine time")
        self._advance_time(timestamp)
        self._expire_due(timestamp)
        if order.order_id in self._seen_order_ids:
            return self._rejected(order, "duplicate order_id")
        self._seen_order_ids.add(order.order_id)
        if order.expires_at is not None and timestamp >= order.expires_at:
            return OrderResult(
                order.order_id,
                OrderStatus.EXPIRED,
                order.quantity,
                Decimal("0"),
                order.quantity,
                (),
                "order expired before acceptance",
            )
        if order.order_type is OrderType.LIMIT and self.config.price_tick is not None:
            if order.price % self.config.price_tick != 0:
                return self._rejected(order, "price is not aligned to configured tick")

        self._sequence += 1
        order.sequence = self._sequence
        self.account(order.owner_id)
        fills: list[Fill] = []
        contra = self._asks if order.side is Side.BUY else self._bids

        while order.remaining_quantity > 0:
            best_price = self._best_price(contra, order.side.opposite)
            if best_price is None or not self._crosses(order, best_price):
                break
            queue = contra[best_price]
            maker = queue[0]
            quantity = min(order.remaining_quantity, maker.remaining_quantity)
            fill = self._execute(maker, order, best_price, quantity, timestamp)
            fills.append(fill)
            if maker.remaining_quantity == 0:
                queue.popleft()
                self._orders.pop(maker.order_id, None)
                if not queue:
                    del contra[best_price]
            if order.remaining_quantity == 0:
                break

        filled = order.quantity - order.remaining_quantity
        if order.remaining_quantity == 0:
            status = OrderStatus.FILLED
        elif order.remaining_quantity < order.quantity:
            if order.order_type is OrderType.LIMIT and order.time_in_force is TimeInForce.GTC:
                self._rest(order)
                status = OrderStatus.PARTIALLY_FILLED
            else:
                status = OrderStatus.PARTIALLY_FILLED
        elif order.order_type is OrderType.LIMIT and order.time_in_force is TimeInForce.GTC:
            self._rest(order)
            status = OrderStatus.RESTING
        else:
            status = OrderStatus.CANCELLED
        logger.debug(
            "order=%s status=%s filled=%s remaining=%s",
            order.order_id,
            status.value,
            filled,
            order.remaining_quantity,
        )
        return OrderResult(
            order_id=order.order_id,
            status=status,
            requested_quantity=order.quantity,
            filled_quantity=filled,
            remaining_quantity=order.remaining_quantity,
            fills=tuple(fills),
        )

    def cancel(self, order_id: str, now: datetime | None = None) -> OrderResult | None:
        """Cancel an active resting order; return ``None`` if it is not active."""
        timestamp = self._resolve_time(now)
        self._advance_time(timestamp)
        self._expire_due(timestamp)
        order = self._orders.get(order_id)
        if order is None:
            return None
        book = self._bids if order.side is Side.BUY else self._asks
        assert order.price is not None
        queue = book[order.price]
        queue.remove(order)
        if not queue:
            del book[order.price]
        del self._orders[order_id]
        remaining = order.remaining_quantity
        order.remaining_quantity = Decimal("0")
        return OrderResult(
            order_id,
            OrderStatus.CANCELLED,
            order.quantity,
            self._filled_by_order[order_id],
            remaining,
            (),
            "cancelled by participant",
        )

    def expire_orders(self, now: datetime) -> tuple[OrderResult, ...]:
        """Remove every resting order whose exclusive expiry has arrived."""
        timestamp = self._resolve_time(now)
        self._advance_time(timestamp)
        return self._expire_due(timestamp)

    def _expire_due(self, timestamp: datetime) -> tuple[OrderResult, ...]:
        expiring = [
            order_id
            for order_id, order in self._orders.items()
            if order.expires_at is not None and timestamp >= order.expires_at
        ]
        results: list[OrderResult] = []
        for order_id in expiring:
            order = self._orders[order_id]
            book = self._bids if order.side is Side.BUY else self._asks
            assert order.price is not None
            queue = book[order.price]
            queue.remove(order)
            if not queue:
                del book[order.price]
            del self._orders[order_id]
            remaining = order.remaining_quantity
            order.remaining_quantity = Decimal("0")
            results.append(
                OrderResult(
                    order_id,
                    OrderStatus.EXPIRED,
                    order.quantity,
                    self._filled_by_order[order_id],
                    remaining,
                    (),
                    "expiry time reached",
                )
            )
        return tuple(results)

    def queue_position(self, order_id: str) -> Decimal | None:
        """Return displayed quantity ahead of an active order at its price.

        The result is quantity-ahead, not a count of orders. Returns ``None``
        when the order is not currently resting.
        """
        order = self._orders.get(order_id)
        if order is None or order.price is None:
            return None
        book = self._bids if order.side is Side.BUY else self._asks
        ahead = Decimal("0")
        for resting in book[order.price]:
            if resting.order_id == order_id:
                return ahead
            ahead += resting.remaining_quantity
        return None

    def depth(self, side: Side, levels: int | None = None) -> tuple[BookLevel, ...]:
        """Return aggregated displayed depth, best price first."""
        side = Side(side)
        if levels is not None and levels < 0:
            raise ValueError("levels must be non-negative or None")
        book = self._bids if side is Side.BUY else self._asks
        prices = sorted(book, reverse=side is Side.BUY)
        if levels is not None:
            prices = prices[:levels]
        return tuple(
            BookLevel(
                price=price,
                quantity=sum((order.remaining_quantity for order in book[price]), Decimal("0")),
                order_count=len(book[price]),
            )
            for price in prices
        )

    def snapshot(self, now: datetime | None = None, levels: int | None = 5) -> EngineSnapshot:
        """Expire due orders and return a top-of-book/depth snapshot."""
        timestamp = self._resolve_time(now)
        self._advance_time(timestamp)
        self.expire_orders(timestamp)
        bids = self.depth(Side.BUY, levels)
        asks = self.depth(Side.SELL, levels)
        bid = bids[0].price if bids else None
        ask = asks[0].price if asks else None
        bid_qty = self._quantity_at_best(Side.BUY)
        ask_qty = self._quantity_at_best(Side.SELL)
        spread = ask - bid if bid is not None and ask is not None else None
        mid = (ask + bid) / Decimal("2") if bid is not None and ask is not None else None
        total = bid_qty + ask_qty
        micro = (
            (ask * bid_qty + bid * ask_qty) / total
            if bid is not None and ask is not None and total > 0
            else None
        )
        return EngineSnapshot(
            timestamp=timestamp,
            best_bid=bid,
            best_ask=ask,
            bid_quantity=bid_qty,
            ask_quantity=ask_qty,
            spread=spread,
            midprice=mid,
            microprice=micro,
            bids=bids,
            asks=asks,
        )

    def _execute(
        self, maker: Order, taker: Order, price: Decimal, quantity: Decimal, timestamp: datetime
    ) -> Fill:
        notional = price * quantity
        maker_fee = notional * self.config.maker_fee_bps / Decimal("10000")
        taker_fee = notional * self.config.taker_fee_bps / Decimal("10000")
        maker.remaining_quantity -= quantity
        taker.remaining_quantity -= quantity
        self._filled_by_order[maker.order_id] += quantity
        self._filled_by_order[taker.order_id] += quantity
        self.account(maker.owner_id).apply_fill(maker.side, price, quantity, maker_fee)
        self.account(taker.owner_id).apply_fill(taker.side, price, quantity, taker_fee)
        self._trade_id += 1
        fill = Fill(
            trade_id=self._trade_id,
            timestamp=timestamp,
            price=price,
            quantity=quantity,
            maker_order_id=maker.order_id,
            taker_order_id=taker.order_id,
            maker_owner_id=maker.owner_id,
            taker_owner_id=taker.owner_id,
            maker_side=maker.side,
            taker_side=taker.side,
            maker_fee=maker_fee,
            taker_fee=taker_fee,
        )
        self._fills.append(fill)
        self._prints.append(
            TradePrint(self._trade_id, timestamp, price, quantity, taker.side)
        )
        return fill

    def _rest(self, order: Order) -> None:
        assert order.price is not None
        book = self._bids if order.side is Side.BUY else self._asks
        book[order.price].append(order)
        self._orders[order.order_id] = order

    @staticmethod
    def _best_price(book: dict[Decimal, Deque[Order]], side: Side) -> Decimal | None:
        if not book:
            return None
        return max(book) if side is Side.BUY else min(book)

    @staticmethod
    def _crosses(order: Order, contra_price: Decimal) -> bool:
        if order.order_type is OrderType.MARKET:
            return True
        assert order.price is not None
        return contra_price <= order.price if order.side is Side.BUY else contra_price >= order.price

    def _quantity_at_best(self, side: Side) -> Decimal:
        book = self._bids if side is Side.BUY else self._asks
        price = self._best_price(book, side)
        if price is None:
            return Decimal("0")
        return sum((order.remaining_quantity for order in book[price]), Decimal("0"))

    def _resolve_time(
        self, now: datetime | None = None, fallback: datetime | None = None
    ) -> datetime:
        timestamp = now or fallback or self._now or datetime.now(timezone.utc)
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("engine timestamps must be timezone-aware")
        return timestamp

    def _advance_time(self, timestamp: datetime) -> None:
        if self._now is not None and timestamp < self._now:
            raise ValueError("event timestamp cannot move backwards")
        self._now = timestamp

    @staticmethod
    def _rejected(order: Order, message: str) -> OrderResult:
        return OrderResult(
            order.order_id,
            OrderStatus.REJECTED,
            order.quantity,
            Decimal("0"),
            order.quantity,
            (),
            message,
        )
