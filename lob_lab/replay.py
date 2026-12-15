"""Timestamped historical replay with delayed observations and simulated fills."""

from __future__ import annotations

import heapq
import random
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Protocol, TypeAlias

from .execution_models import LatencySampler, QueueModel
from .market_data import EventType, MarketEvent
from .models import Account, Order, OrderType, Side, TimeInForce, as_decimal
from .risk import RiskExposure, RiskGate, RiskLimits, RiskRejection


@dataclass(frozen=True, slots=True)
class LatencyModel:
    """Non-negative fixed latency plus seeded uniform integer-millisecond jitter."""

    market_data_ms: int = 0
    order_ms: int = 0
    cancel_ms: int = 0
    jitter_ms: int = 0

    def __post_init__(self) -> None:
        if min(self.market_data_ms, self.order_ms, self.cancel_ms, self.jitter_ms) < 0:
            raise ValueError("latencies must be non-negative")

    def sample_ms(self, kind: str, rng: random.Random) -> int:
        base = {
            "market_data": self.market_data_ms,
            "order": self.order_ms,
            "cancel": self.cancel_ms,
        }.get(kind)
        if base is None:
            raise ValueError(f"unknown latency kind {kind!r}")
        return base + (rng.randint(0, self.jitter_ms) if self.jitter_ms else 0)

    def sample_delay(self, kind: str, rng: random.Random) -> timedelta:
        """One delay as a timedelta; draws from ``rng`` exactly as ``sample_ms``."""
        return timedelta(milliseconds=self.sample_ms(kind, rng))

    def to_dict(self) -> dict[str, object]:
        return {
            "market_data_ms": self.market_data_ms,
            "order_ms": self.order_ms,
            "cancel_ms": self.cancel_ms,
            "jitter_ms": self.jitter_ms,
        }

    def describe(self) -> str:
        return (
            f"market data {self.market_data_ms}, order {self.order_ms}, "
            f"cancel {self.cancel_ms}, jitter 0..{self.jitter_ms} (ms)"
        )


@dataclass(frozen=True, slots=True)
class ReplayConfig:
    """Execution assumptions for one deterministic replay run.

    ``latency`` is any :class:`~lob_lab.execution_models.LatencySampler`: the
    fixed-plus-jitter :class:`LatencyModel` (default) or a calibrated
    :class:`~lob_lab.execution_models.EmpiricalLatency`. ``queue`` chooses how a
    resting order's queue position is estimated; the default is the original
    trades-only rule. ``risk`` holds optional pre-trade limits; none are set
    by default.
    """

    maker_fee_bps: Decimal | int | float | str = Decimal("0")
    taker_fee_bps: Decimal | int | float | str = Decimal("0")
    slippage_bps: Decimal | int | float | str = Decimal("0")
    slippage_ticks: Decimal | int | float | str = Decimal("0")
    price_tick: Decimal | int | float | str = Decimal("0.01")
    seed: int = 7
    latency: LatencySampler = LatencyModel()
    queue: QueueModel = QueueModel()
    risk: RiskLimits = RiskLimits()

    def __post_init__(self) -> None:
        if not isinstance(self.latency, LatencySampler):
            raise ValueError("latency must provide sample_delay, to_dict and describe")
        if not isinstance(self.queue, QueueModel):
            raise ValueError("queue must be a QueueModel")
        if not isinstance(self.risk, RiskLimits):
            raise ValueError("risk must be a RiskLimits")
        for name in ("maker_fee_bps", "taker_fee_bps", "slippage_bps", "slippage_ticks"):
            value = as_decimal(getattr(self, name), name=name)
            if value < 0:
                raise ValueError(f"{name} must be non-negative")
            object.__setattr__(self, name, value)
        tick = as_decimal(self.price_tick, name="price_tick")
        if tick <= 0:
            raise ValueError("price_tick must be positive")
        object.__setattr__(self, "price_tick", tick)


@dataclass(frozen=True, slots=True)
class CancelRequest:
    """Agent request to cancel a previously submitted simulated order."""

    order_id: str


Intent: TypeAlias = Order | CancelRequest


@dataclass(frozen=True, slots=True)
class ReplayContext:
    """Information visible to an agent at a delivered-event timestamp.

    The quote fields are updated only when the agent receives quote events.
    They are never populated from exchange events that are still in the future
    relative to the agent's feed. Working quantities include live and in-flight
    orders to support conservative inventory reservations. The agent receives
    no sequence of future events and should keep rolling state from callbacks.
    """

    timestamp: datetime
    visible_event: MarketEvent
    best_bid: Decimal | None
    best_ask: Decimal | None
    bid_quantity: Decimal
    ask_quantity: Decimal
    cash: Decimal
    inventory: Decimal
    observations_seen: int
    working_buy_quantity: Decimal = Decimal("0")
    working_sell_quantity: Decimal = Decimal("0")
    #: True once the risk kill switch has tripped; only reducing orders pass.
    risk_halted: bool = False

    @property
    def midprice(self) -> Decimal | None:
        """Midpoint from the latest quote delivered to the agent."""
        if self.best_bid is None or self.best_ask is None:
            return None
        return (self.best_bid + self.best_ask) / Decimal("2")


class ReplayAgent(Protocol):
    """Callback interface used by replay strategies."""

    def on_event(self, event: MarketEvent, context: ReplayContext) -> Iterable[Intent] | None:
        """Return orders/cancellations based only on the delivered event/context."""


@dataclass(frozen=True, slots=True)
class ReplayFill:
    """One simulated execution against a historical displayed touch or print."""

    order_id: str
    timestamp: datetime
    side: Side
    price: Decimal
    quantity: Decimal
    fee: Decimal
    maker: bool
    reference_price: Decimal
    decision_midprice: Decimal | None


@dataclass(frozen=True, slots=True)
class ReplayOrderSummary:
    """Final order state including any filled and unfilled quantities."""

    order_id: str
    side: Side
    requested_quantity: Decimal
    filled_quantity: Decimal
    remaining_quantity: Decimal
    status: str
    decision_time: datetime
    final_time: datetime
    decision_midprice: Decimal | None


@dataclass(frozen=True, slots=True)
class ObservationRecord:
    """Audit entry showing what event reached the agent and when."""

    event: MarketEvent
    received_at: datetime
    best_bid: Decimal | None
    best_ask: Decimal | None


@dataclass(frozen=True, slots=True)
class EquityMark:
    """Cash plus marked inventory at a quote midpoint."""

    timestamp: datetime
    cash: Decimal
    inventory: Decimal
    midprice: Decimal
    equity: Decimal


@dataclass(frozen=True, slots=True)
class ReplayResult:
    """Immutable outputs from a single simulator run."""

    fills: tuple[ReplayFill, ...]
    orders: tuple[ReplayOrderSummary, ...]
    observations: tuple[ObservationRecord, ...]
    equity_curve: tuple[EquityMark, ...]
    final_cash: Decimal
    final_inventory: Decimal
    fees_paid: Decimal
    final_midprice: Decimal | None
    #: Orders refused by the pre-trade risk gate, in decision order.
    risk_rejections: tuple[RiskRejection, ...] = ()
    #: When the loss kill switch tripped, if it did.
    risk_halted_at: datetime | None = None


@dataclass(slots=True)
class _LiveOrder:
    order: Order
    decision_time: datetime
    decision_midprice: Decimal | None
    queue_ahead: Decimal | None = Decimal("0")
    filled: Decimal = Decimal("0")
    status: str = "pending"
    final_time: datetime | None = None


class ReplaySimulator:
    """Replay market events without allowing strategy access to future data.

    Historical quotes update the simulated venue at their event timestamps.
    Delayed market-data observations are delivered on a separate timeline.
    Orders execute only when their sampled arrival timestamp is reached and
    use the latest exchange quote available at that timestamp. Aggressive
    orders consume only displayed size at the best touch. Passive orders use
    subsequent eligible trade prints to reduce an estimated queue-ahead value.
    """

    def __init__(self, config: ReplayConfig | None = None) -> None:
        self.config = config or ReplayConfig()

    def run(self, events: Iterable[MarketEvent], agent: ReplayAgent) -> ReplayResult:
        """Run an agent over sorted market events and return fills/ledger marks."""
        event_list = tuple(events)
        if not event_list:
            raise ValueError("replay requires at least one market event")
        for previous, current in zip(event_list, event_list[1:], strict=False):
            if current.timestamp < previous.timestamp:
                raise ValueError("replay events must be sorted by timestamp")
        symbols = {event.symbol for event in event_list}
        if len(symbols) != 1:
            raise ValueError("one replay run supports exactly one symbol")

        rng = random.Random(self.config.seed)
        timeline: list[tuple[datetime, int, int, str, object]] = []
        counter = 0

        def schedule(at: datetime, priority: int, kind: str, payload: object) -> None:
            nonlocal counter
            counter += 1
            heapq.heappush(timeline, (at, priority, counter, kind, payload))

        for event in event_list:
            schedule(event.timestamp, 0, "market", event)

        exchange_quote: MarketEvent | None = None
        gate = RiskGate(self.config.risk) if self.config.risk.active else None
        risk_rejections: list[RiskRejection] = []
        queue_model = self.config.queue
        # Probabilistic queue: quantity printed against each (resting side,
        # price) since the last exchange quote, to separate trades from
        # cancellations when displayed size drops.
        level_trades: dict[tuple[Side, Decimal], Decimal] = {}
        agent_quote: MarketEvent | None = None
        account = Account(owner_id="replay-agent")
        live: dict[str, _LiveOrder] = {}
        records: dict[str, _LiveOrder] = {}
        pending_orders: dict[str, Order] = {}
        cancelled_before_arrival: set[str] = set()
        fills: list[ReplayFill] = []
        observations: list[ObservationRecord] = []
        equity_curve: list[EquityMark] = []
        order_sequence = 0
        observations_seen = 0
        last_time = event_list[0].timestamp

        def best(quote: MarketEvent | None, side: Side) -> tuple[Decimal | None, Decimal]:
            if quote is None:
                return None, Decimal("0")
            if side is Side.BUY:
                return quote.bid_price, quote.bid_quantity or Decimal("0")
            return quote.ask_price, quote.ask_quantity or Decimal("0")

        def emit_fill(
            record: _LiveOrder,
            now: datetime,
            price: Decimal,
            quantity: Decimal,
            reference: Decimal,
            maker: bool,
        ) -> None:
            fee_bps = self.config.maker_fee_bps if maker else self.config.taker_fee_bps
            fee = price * quantity * fee_bps / Decimal("10000")
            record.order.remaining_quantity -= quantity
            record.filled += quantity
            account.apply_fill(record.order.side, price, quantity, fee)
            fills.append(
                ReplayFill(
                    record.order.order_id,
                    now,
                    record.order.side,
                    price,
                    quantity,
                    fee,
                    maker,
                    reference,
                    record.decision_midprice,
                )
            )
            if record.order.remaining_quantity == 0:
                record.status = "filled"
                record.final_time = now

        def effective_price(reference: Decimal, side: Side) -> Decimal:
            bps_adjustment = reference * self.config.slippage_bps / Decimal("10000")
            tick_adjustment = self.config.price_tick * self.config.slippage_ticks
            price = reference + bps_adjustment + tick_adjustment
            if side is Side.SELL:
                price = reference - bps_adjustment - tick_adjustment
            if price <= 0:
                raise ValueError("configured slippage produces a non-positive execution price")
            return price

        def expire(now: datetime) -> None:
            for record in live.values():
                expiry = record.order.expires_at
                if expiry is not None and now >= expiry:
                    record.status = "expired"
                    record.final_time = now
            expired = [key for key, value in live.items() if value.status == "expired"]
            for key in expired:
                del live[key]

        def working(side: Side) -> Decimal:
            """Remaining quantity of resting plus in-flight orders on one side."""
            resting = sum(
                (r.order.remaining_quantity for r in live.values() if r.order.side is side),
                Decimal("0"),
            )
            in_flight = sum(
                (o.remaining_quantity for o in pending_orders.values() if o.side is side),
                Decimal("0"),
            )
            return resting + in_flight

        def exposure(bid: Decimal | None, ask: Decimal | None) -> RiskExposure:
            return RiskExposure(
                inventory=account.inventory,
                cash=account.cash,
                working_buy=working(Side.BUY),
                working_sell=working(Side.SELL),
                best_bid=bid,
                best_ask=ask,
            )

        def reject(
            order: Order,
            now: datetime,
            decision_mid: Decimal | None,
            rejection: RiskRejection,
        ) -> None:
            if order.order_id in records or order.order_id in pending_orders:
                raise ValueError(
                    f"duplicate order_id {order.order_id!r} in replay agent intents"
                )
            record = _LiveOrder(order, now, decision_mid)
            record.status = "rejected_risk"
            record.final_time = now
            records[order.order_id] = record
            risk_rejections.append(rejection)

        def improves_best(order: Order, best_price: Decimal | None) -> bool:
            """True when a resting order sets a new best price on its side."""
            if best_price is None or order.price is None:
                return True
            if order.side is Side.BUY:
                return order.price > best_price
            return order.price < best_price

        def update_queues(previous: MarketEvent | None, current: MarketEvent) -> None:
            """Probabilistic queue update when a new exchange quote arrives."""
            for record in live.values():
                order = record.order
                if order.price is None:
                    continue
                new_price, new_size = best(current, order.side)
                if new_price != order.price:
                    continue
                if record.queue_ahead is None:
                    record.queue_ahead = new_size
                    continue
                old_price, old_size = best(previous, order.side)
                if old_price == order.price:
                    after_trades = max(
                        Decimal("0"),
                        old_size - level_trades.get((order.side, order.price), Decimal("0")),
                    )
                    cancelled = after_trades - new_size
                    if cancelled > 0:
                        ahead = record.queue_ahead
                        behind = max(Decimal("0"), after_trades - ahead)
                        share = queue_model.cancel_share_ahead(ahead, behind)
                        record.queue_ahead = max(Decimal("0"), ahead - cancelled * share)
                record.queue_ahead = min(record.queue_ahead, new_size)
            level_trades.clear()

        def arrive_order(
            order: Order,
            now: datetime,
            decision_time: datetime,
            decision_mid: Decimal | None,
        ) -> None:
            nonlocal order_sequence
            pending_orders.pop(order.order_id, None)
            if order.order_id in records:
                raise ValueError(f"duplicate order_id {order.order_id!r} in replay agent intents")
            order_sequence += 1
            order.sequence = order_sequence
            record = _LiveOrder(order, decision_time, decision_mid)
            records[order.order_id] = record
            if order.order_id in cancelled_before_arrival:
                record.status = "cancelled_before_arrival"
                record.final_time = now
                return
            if order.expires_at is not None and now >= order.expires_at:
                record.status = "expired"
                record.final_time = now
                return
            contra_price, contra_size = best(exchange_quote, order.side.opposite)
            crossing = False
            reference = contra_price
            if contra_price is not None:
                market = order.order_type is OrderType.MARKET
                price = order.price
                if order.side is Side.BUY:
                    crossing = market or (price is not None and price >= contra_price)
                else:
                    crossing = market or (price is not None and price <= contra_price)
            if crossing and reference is not None and contra_size > 0:
                executed_price = effective_price(reference, order.side)
                within_limit = (
                    order.order_type is OrderType.MARKET
                    or (order.side is Side.BUY and executed_price <= order.price)
                    or (order.side is Side.SELL and executed_price >= order.price)
                )
                if within_limit:
                    quantity = min(order.remaining_quantity, contra_size)
                    emit_fill(record, now, executed_price, quantity, reference, maker=False)
            if record.order.remaining_quantity == 0:
                return
            if order.order_type is OrderType.LIMIT and order.time_in_force is TimeInForce.GTC:
                same_side_price, same_side_size = best(exchange_quote, order.side)
                at_best = same_side_price is not None and same_side_price == order.price
                if at_best:
                    record.queue_ahead = same_side_size
                elif queue_model.probabilistic and not improves_best(
                    order, same_side_price
                ):
                    # Behind an unseen level: unknown until it becomes the best.
                    record.queue_ahead = None
                else:
                    record.queue_ahead = Decimal("0")
                record.status = "resting"
                live[order.order_id] = record
            else:
                record.status = "partially_filled" if record.filled else "cancelled"
                record.final_time = now

        while timeline:
            now, _, _, kind, payload = heapq.heappop(timeline)
            last_time = now
            expire(now)
            if kind == "market":
                event = payload
                assert isinstance(event, MarketEvent)
                if event.event_type is EventType.QUOTE:
                    if queue_model.probabilistic:
                        update_queues(exchange_quote, event)
                    exchange_quote = event
                elif event.event_type is EventType.TRADE and event.side is not None:
                    traded = event.quantity or Decimal("0")
                    if queue_model.probabilistic and event.price is not None:
                        key = (event.side.opposite, event.price)
                        level_trades[key] = level_trades.get(key, Decimal("0")) + traded
                    eligible = sorted(live.values(), key=lambda item: item.order.sequence)
                    for record in eligible:
                        order = record.order
                        if traded <= 0 or order.price is None:
                            break
                        if order.side is Side.BUY:
                            can_fill = event.side is Side.SELL and event.price <= order.price
                        else:
                            can_fill = event.side is Side.BUY and event.price >= order.price
                        if not can_fill:
                            continue
                        if record.queue_ahead is None:
                            # Unknown queue: only a print through the price fills.
                            if event.price == order.price:
                                continue
                            record.queue_ahead = Decimal("0")
                        if record.queue_ahead > 0:
                            consumed = min(record.queue_ahead, traded)
                            record.queue_ahead -= consumed
                            traded -= consumed
                        if traded > 0:
                            quantity = min(order.remaining_quantity, traded)
                            reference_price = event.price or order.price
                            emit_fill(
                                record, now, order.price, quantity, reference_price, maker=True
                            )
                            traded -= quantity
                    for key in [key for key, value in live.items() if value.status == "filled"]:
                        del live[key]
                delay = self.config.latency.sample_delay("market_data", rng)
                schedule(now + delay, 2, "observe", event)
            elif kind == "order":
                order, decision_time, decision_mid = payload
                assert isinstance(order, Order)
                arrive_order(order, now, decision_time, decision_mid)
            elif kind == "cancel":
                request, = payload
                assert isinstance(request, CancelRequest)
                record = live.pop(request.order_id, None)
                pending_orders.pop(request.order_id, None)
                if record is not None:
                    record.status = "cancelled"
                    record.final_time = now
                elif request.order_id not in records:
                    cancelled_before_arrival.add(request.order_id)
            elif kind == "observe":
                event = payload
                assert isinstance(event, MarketEvent)
                if event.event_type is EventType.QUOTE and (
                    agent_quote is None or event.timestamp >= agent_quote.timestamp
                ):
                    agent_quote = event
                observations_seen += 1
                bid, bid_qty = best(agent_quote, Side.BUY)
                ask, ask_qty = best(agent_quote, Side.SELL)
                if gate is not None and gate.update_loss(now, exposure(bid, ask)):
                    # Kill switch: cancel every resting and in-flight order.
                    for order_id in (*live, *pending_orders):
                        delay = self.config.latency.sample_delay("cancel", rng)
                        schedule(now + delay, 1, "cancel", (CancelRequest(order_id),))
                context = ReplayContext(
                    timestamp=now,
                    visible_event=event,
                    best_bid=bid,
                    best_ask=ask,
                    bid_quantity=bid_qty,
                    ask_quantity=ask_qty,
                    cash=account.cash,
                    inventory=account.inventory,
                    observations_seen=observations_seen,
                    working_buy_quantity=working(Side.BUY),
                    working_sell_quantity=working(Side.SELL),
                    risk_halted=gate is not None and gate.halted_at is not None,
                )
                observations.append(ObservationRecord(event, now, bid, ask))
                intents = agent.on_event(event, context) or ()
                decision_mid = context.midprice
                for intent in intents:
                    if isinstance(intent, Order):
                        if gate is not None:
                            rejection = gate.check(intent, now, exposure(bid, ask))
                            if rejection is not None:
                                reject(intent, now, decision_mid, rejection)
                                continue
                        delay = self.config.latency.sample_delay("order", rng)
                        pending_orders[intent.order_id] = intent
                        schedule(
                            now + delay,
                            1,
                            "order",
                            (intent, now, decision_mid),
                        )
                    elif isinstance(intent, CancelRequest):
                        delay = self.config.latency.sample_delay("cancel", rng)
                        schedule(now + delay, 1, "cancel", (intent,))
                    else:
                        raise TypeError(
                            f"agent returned unsupported intent {type(intent).__name__}"
                        )

            if (
                exchange_quote is not None
                and exchange_quote.bid_price is not None
                and exchange_quote.ask_price is not None
            ):
                mid = (exchange_quote.bid_price + exchange_quote.ask_price) / Decimal("2")
                equity_curve.append(
                    EquityMark(
                        now,
                        account.cash,
                        account.inventory,
                        mid,
                        account.cash + account.inventory * mid,
                    )
                )

        for record in live.values():
            if record.status == "resting":
                record.status = "cancelled_at_end"
                record.final_time = last_time
        live.clear()
        summaries = tuple(
            ReplayOrderSummary(
                order_id=record.order.order_id,
                side=record.order.side,
                requested_quantity=record.order.quantity,
                filled_quantity=record.filled,
                remaining_quantity=record.order.remaining_quantity,
                status=record.status,
                decision_time=record.decision_time,
                final_time=record.final_time or last_time,
                decision_midprice=record.decision_midprice,
            )
            for record in records.values()
        )
        final_mid = None
        if (
            exchange_quote is not None
            and exchange_quote.bid_price is not None
            and exchange_quote.ask_price is not None
        ):
            final_mid = (exchange_quote.bid_price + exchange_quote.ask_price) / Decimal("2")
        return ReplayResult(
            tuple(fills),
            summaries,
            tuple(observations),
            tuple(equity_curve),
            account.cash,
            account.inventory,
            account.fees_paid,
            final_mid,
            tuple(risk_rejections),
            gate.halted_at if gate is not None else None,
        )
