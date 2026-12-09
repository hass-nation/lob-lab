"""Readable baseline execution, signal, and market-making agents."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from .market_data import EventType, MarketEvent
from .models import Order, OrderType, Side, TimeInForce, as_decimal
from .replay import CancelRequest, Intent, ReplayContext


def _aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class TWAPConfig:
    """Equal-size execution slices over a known time interval."""

    side: Side
    quantity: Decimal | int | float | str
    start: datetime
    end: datetime
    slices: int = 10
    owner_id: str = "twap"

    def __post_init__(self) -> None:
        object.__setattr__(self, "side", Side(self.side))
        quantity = as_decimal(self.quantity, name="quantity")
        if quantity <= 0 or self.slices <= 0:
            raise ValueError("quantity and slices must be positive")
        _aware(self.start, "start")
        _aware(self.end, "end")
        if self.end <= self.start:
            raise ValueError("end must be after start")
        if not self.owner_id:
            raise ValueError("owner_id must be non-empty")
        object.__setattr__(self, "quantity", quantity)


class TWAPStrategy:
    """Time-weighted baseline that sends equal market-order slices."""

    def __init__(self, config: TWAPConfig) -> None:
        self.config = config
        self._sent = 0
        self._sent_quantity = Decimal("0")

    def on_event(self, event: MarketEvent, context: ReplayContext) -> Sequence[Intent]:
        if event.event_type is not EventType.QUOTE or context.timestamp < self.config.start:
            return ()
        duration = self.config.end - self.config.start
        if context.timestamp >= self.config.end:
            due = self.config.slices
        else:
            interval = duration / self.config.slices
            elapsed = (context.timestamp - self.config.start) / interval
            due = min(self.config.slices, int(elapsed) + 1)
        intents: list[Intent] = []
        while self._sent < due:
            self._sent += 1
            slice_qty = (
                self.config.quantity - self._sent_quantity
                if self._sent == self.config.slices
                else self.config.quantity / self.config.slices
            )
            self._sent_quantity += slice_qty
            intents.append(
                _market_order(
                    f"twap-{self._sent}", self.config.owner_id, self.config.side, slice_qty, context
                )
            )
        return tuple(intents)


@dataclass(frozen=True, slots=True)
class VWAPConfig:
    """Execution slices weighted by a pre-known, ex-ante volume curve."""

    side: Side
    quantity: Decimal | int | float | str
    start: datetime
    end: datetime
    volume_weights: tuple[Decimal | int | float | str, ...]
    owner_id: str = "vwap"

    def __post_init__(self) -> None:
        object.__setattr__(self, "side", Side(self.side))
        quantity = as_decimal(self.quantity, name="quantity")
        weights = tuple(as_decimal(value, name="volume weight") for value in self.volume_weights)
        if quantity <= 0 or not weights or any(weight < 0 for weight in weights):
            raise ValueError("quantity must be positive and volume weights non-negative/non-empty")
        if sum(weights, Decimal("0")) <= 0:
            raise ValueError("volume weights must sum to a positive value")
        _aware(self.start, "start")
        _aware(self.end, "end")
        if self.end <= self.start:
            raise ValueError("end must be after start")
        if not self.owner_id:
            raise ValueError("owner_id must be non-empty")
        object.__setattr__(self, "quantity", quantity)
        object.__setattr__(self, "volume_weights", weights)


class VWAPStrategy:
    """Ex-ante volume-profile schedule; never reads future realized volume."""

    def __init__(self, config: VWAPConfig) -> None:
        self.config = config
        self._next_bucket = 0
        self._sent_quantity = Decimal("0")
        self._prefix: list[Decimal] = []
        running = Decimal("0")
        for weight in config.volume_weights:
            running += weight
            self._prefix.append(running)

    def on_event(self, event: MarketEvent, context: ReplayContext) -> Sequence[Intent]:
        if event.event_type is not EventType.QUOTE or context.timestamp < self.config.start:
            return ()
        n = len(self.config.volume_weights)
        duration = self.config.end - self.config.start
        if context.timestamp >= self.config.end:
            due = n
        else:
            interval = duration / n
            due = min(n, int((context.timestamp - self.config.start) / interval) + 1)
        total_weight = self._prefix[-1]
        intents: list[Intent] = []
        while self._next_bucket < due:
            index = self._next_bucket
            self._next_bucket += 1
            target = self.config.quantity * self._prefix[index] / total_weight
            slice_qty = target - self._sent_quantity
            self._sent_quantity = target
            if slice_qty > 0:
                intents.append(
                    _market_order(
                        f"vwap-{self._next_bucket}",
                        self.config.owner_id,
                        self.config.side,
                        slice_qty,
                        context,
                    )
                )
        return tuple(intents)


@dataclass(frozen=True, slots=True)
class ParticipationConfig:
    """Trade-volume participation execution constraints."""

    side: Side
    quantity: Decimal | int | float | str
    participation_rate: Decimal | int | float | str = Decimal("0.1")
    max_clip: Decimal | int | float | str = Decimal("10")
    owner_id: str = "pov"

    def __post_init__(self) -> None:
        object.__setattr__(self, "side", Side(self.side))
        quantity = as_decimal(self.quantity, name="quantity")
        rate = as_decimal(self.participation_rate, name="participation_rate")
        clip = as_decimal(self.max_clip, name="max_clip")
        if quantity <= 0 or clip <= 0 or not 0 < rate <= 1 or not self.owner_id:
            raise ValueError("quantity/max_clip must be positive and participation_rate in (0, 1]")
        object.__setattr__(self, "quantity", quantity)
        object.__setattr__(self, "participation_rate", rate)
        object.__setattr__(self, "max_clip", clip)


class ParticipationStrategy:
    """Uses only each currently visible trade's volume to size its clip."""

    def __init__(self, config: ParticipationConfig) -> None:
        self.config = config
        self._sent = Decimal("0")
        self._counter = 0

    def on_event(self, event: MarketEvent, context: ReplayContext) -> Sequence[Intent]:
        if event.event_type is not EventType.TRADE or event.quantity is None:
            return ()
        remaining = self.config.quantity - self._sent
        clip = min(remaining, self.config.max_clip, event.quantity * self.config.participation_rate)
        if clip <= 0:
            return ()
        self._sent += clip
        self._counter += 1
        order = _market_order(
            f"pov-{self._counter}", self.config.owner_id, self.config.side, clip, context
        )
        return (order,)


@dataclass(frozen=True, slots=True)
class SignalConfig:
    """Common rolling-midpoint signal settings."""

    lookback: int = 5
    threshold_bps: Decimal | int | float | str = Decimal("5")
    order_quantity: Decimal | int | float | str = Decimal("1")
    max_signals: int = 10
    cooldown_ms: int = 0
    owner_id: str = "signal"

    def __post_init__(self) -> None:
        threshold = as_decimal(self.threshold_bps, name="threshold_bps")
        quantity = as_decimal(self.order_quantity, name="order_quantity")
        if self.lookback <= 0 or self.max_signals <= 0 or self.cooldown_ms < 0:
            raise ValueError("lookback/max_signals must be positive and cooldown non-negative")
        if threshold < 0 or quantity <= 0 or not self.owner_id:
            raise ValueError("threshold must be non-negative, quantity positive, owner non-empty")
        object.__setattr__(self, "threshold_bps", threshold)
        object.__setattr__(self, "order_quantity", quantity)


class _RollingSignal:
    def __init__(self, config: SignalConfig) -> None:
        self.config = config
        self._mids: deque[Decimal] = deque(maxlen=config.lookback + 1)
        self._counter = 0
        self._last_action: datetime | None = None

    def on_event(
        self, event: MarketEvent, context: ReplayContext, *, reverse: bool
    ) -> Sequence[Intent]:
        if event.event_type is not EventType.QUOTE or context.midprice is None:
            return ()
        self._mids.append(context.midprice)
        if len(self._mids) < self.config.lookback + 1 or self._counter >= self.config.max_signals:
            return ()
        if self._last_action is not None and (
            context.timestamp - self._last_action
        ).total_seconds() * 1000 < self.config.cooldown_ms:
            return ()
        start, end = self._mids[0], self._mids[-1]
        change_bps = (end - start) / start * Decimal("10000")
        threshold = self.config.threshold_bps
        if abs(change_bps) <= threshold:
            side = None
        elif (change_bps > 0) != reverse:
            side = Side.BUY
        else:
            side = Side.SELL
        if side is None:
            return ()
        self._counter += 1
        self._last_action = context.timestamp
        return (
            _market_order(
                f"signal-{self._counter}",
                self.config.owner_id,
                side,
                self.config.order_quantity,
                context,
            ),
        )


class MomentumStrategy:
    """Buys positive and sells negative rolling midpoint moves."""

    def __init__(self, config: SignalConfig | None = None) -> None:
        self._signal = _RollingSignal(config or SignalConfig(owner_id="momentum"))

    def on_event(self, event: MarketEvent, context: ReplayContext) -> Sequence[Intent]:
        return self._signal.on_event(event, context, reverse=False)


class MeanReversionStrategy:
    """Fades sufficiently large rolling midpoint moves."""

    def __init__(self, config: SignalConfig | None = None) -> None:
        self._signal = _RollingSignal(config or SignalConfig(owner_id="mean-reversion"))

    def on_event(self, event: MarketEvent, context: ReplayContext) -> Sequence[Intent]:
        return self._signal.on_event(event, context, reverse=True)


_MM_FIELDS = (
    "order_quantity",
    "inventory_limit",
    "half_spread_ticks",
    "inventory_skew_ticks",
    "tick_size",
)
_POSITIVE_ONLY = frozenset(
    {"order_quantity", "inventory_limit", "half_spread_ticks", "tick_size"}
)


@dataclass(frozen=True, slots=True)
class MarketMakingConfig:
    """Inventory-bounded two-sided quoting parameters."""

    order_quantity: Decimal | int | float | str = Decimal("1")
    inventory_limit: Decimal | int | float | str = Decimal("5")
    half_spread_ticks: Decimal | int | float | str = Decimal("1")
    inventory_skew_ticks: Decimal | int | float | str = Decimal("0.1")
    tick_size: Decimal | int | float | str = Decimal("0.01")
    quote_ttl_ms: int = 1000
    owner_id: str = "market-maker"

    def __post_init__(self) -> None:
        for name in _MM_FIELDS:
            value = as_decimal(getattr(self, name), name=name)
            if value < 0 or (name in _POSITIVE_ONLY and value == 0):
                raise ValueError(f"{name} must be positive")
            object.__setattr__(self, name, value)
        if self.quote_ttl_ms <= 0 or not self.owner_id:
            raise ValueError("quote_ttl_ms and owner_id must be positive/non-empty")


class MarketMakingStrategy:
    """Basic inventory-skewed quoting agent with a hard inventory limit."""

    def __init__(self, config: MarketMakingConfig | None = None) -> None:
        self.config = config or MarketMakingConfig()
        self._active_ids: tuple[str, ...] = ()
        self._counter = 0

    def on_event(self, event: MarketEvent, context: ReplayContext) -> Sequence[Intent]:
        if event.event_type is not EventType.QUOTE or context.midprice is None:
            return ()
        cfg = self.config
        intents: list[Intent] = [CancelRequest(order_id) for order_id in self._active_ids]
        self._counter += 1
        mid = context.midprice
        fair = mid - context.inventory * cfg.inventory_skew_ticks * cfg.tick_size
        offset = cfg.half_spread_ticks * cfg.tick_size
        bid = _round_to_tick(fair - offset, cfg.tick_size, ROUND_FLOOR)
        ask = _round_to_tick(fair + offset, cfg.tick_size, ROUND_CEILING)
        if context.best_ask is not None and bid >= context.best_ask:
            bid = context.best_ask - cfg.tick_size
        if context.best_bid is not None and ask <= context.best_bid:
            ask = context.best_bid + cfg.tick_size
        if bid <= 0:
            bid = cfg.tick_size
        if ask <= 0:
            ask = cfg.tick_size
        expires = context.timestamp + timedelta(milliseconds=cfg.quote_ttl_ms)
        active: list[str] = []
        buy_capacity = max(
            Decimal("0"),
            cfg.inventory_limit - context.inventory - context.working_buy_quantity,
        )
        sell_capacity = max(
            Decimal("0"),
            cfg.inventory_limit + context.inventory - context.working_sell_quantity,
        )
        buy_quantity = min(cfg.order_quantity, buy_capacity)
        sell_quantity = min(cfg.order_quantity, sell_capacity)
        if buy_quantity > 0:
            order_id = f"mm-bid-{self._counter}"
            intents.append(
                Order(
                    order_id,
                    cfg.owner_id,
                    Side.BUY,
                    buy_quantity,
                    price=bid,
                    submitted_at=context.timestamp,
                    expires_at=expires,
                )
            )
            active.append(order_id)
        if sell_quantity > 0:
            order_id = f"mm-ask-{self._counter}"
            intents.append(
                Order(
                    order_id,
                    cfg.owner_id,
                    Side.SELL,
                    sell_quantity,
                    price=ask,
                    submitted_at=context.timestamp,
                    expires_at=expires,
                )
            )
            active.append(order_id)
        self._active_ids = tuple(active)
        return tuple(intents)


def _market_order(
    order_id: str,
    owner_id: str,
    side: Side,
    quantity: Decimal,
    context: ReplayContext,
) -> Order:
    return Order(
        order_id,
        owner_id,
        side,
        quantity,
        OrderType.MARKET,
        submitted_at=context.timestamp,
        time_in_force=TimeInForce.IOC,
    )


def _round_to_tick(value: Decimal, tick: Decimal, rounding: str) -> Decimal:
    return (value / tick).to_integral_value(rounding=rounding) * tick
