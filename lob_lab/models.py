"""Typed domain models used by the order book and matching engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any


def as_decimal(value: Decimal | int | float | str, *, name: str) -> Decimal:
    """Convert a numeric input without importing binary-float artefacts."""
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be finite")
    return result


class Side(str, Enum):
    """Aggressor/order direction."""

    BUY = "buy"
    SELL = "sell"

    @property
    def opposite(self) -> Side:
        """Return the contra side."""
        return Side.SELL if self is Side.BUY else Side.BUY


class OrderType(str, Enum):
    """Supported order types."""

    LIMIT = "limit"
    MARKET = "market"


class TimeInForce(str, Enum):
    """How unfilled quantity is handled after the immediate match attempt."""

    GTC = "gtc"
    IOC = "ioc"


class OrderStatus(str, Enum):
    """Lifecycle status of an order submission/result."""

    NEW = "new"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    RESTING = "resting"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    REJECTED = "rejected"


@dataclass(slots=True)
class Order:
    """An order request.

    ``quantity`` and ``price`` are converted to Decimal on construction.
    Market orders have no price and are always immediate-or-cancel.
    ``expires_at`` is exclusive: an order is expired when ``now >= expires_at``.
    """

    order_id: str
    owner_id: str
    side: Side
    quantity: Decimal | int | float | str
    order_type: OrderType = OrderType.LIMIT
    price: Decimal | int | float | str | None = None
    time_in_force: TimeInForce = TimeInForce.GTC
    submitted_at: datetime | None = None
    expires_at: datetime | None = None
    remaining_quantity: Decimal = field(init=False)
    sequence: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        if not self.order_id or not self.owner_id:
            raise ValueError("order_id and owner_id must be non-empty")
        self.side = Side(self.side)
        self.order_type = OrderType(self.order_type)
        self.time_in_force = TimeInForce(self.time_in_force)
        self.quantity = as_decimal(self.quantity, name="quantity")
        if self.quantity <= 0:
            raise ValueError("quantity must be positive")
        if self.order_type is OrderType.LIMIT:
            if self.price is None:
                raise ValueError("limit orders require a price")
            self.price = as_decimal(self.price, name="price")
            if self.price <= 0:
                raise ValueError("price must be positive")
        elif self.price is not None:
            raise ValueError("market orders must not specify a price")
        elif self.time_in_force is not TimeInForce.IOC:
            self.time_in_force = TimeInForce.IOC
        if self.submitted_at is not None:
            _validate_datetime(self.submitted_at, "submitted_at")
        if self.expires_at is not None:
            _validate_datetime(self.expires_at, "expires_at")
            if self.submitted_at and self.expires_at <= self.submitted_at:
                raise ValueError("expires_at must be after submitted_at")
        self.remaining_quantity = self.quantity


def _validate_datetime(value: datetime, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")


@dataclass(frozen=True, slots=True)
class Fill:
    """One match between an incoming taker and a resting maker."""

    trade_id: int
    timestamp: datetime
    price: Decimal
    quantity: Decimal
    maker_order_id: str
    taker_order_id: str
    maker_owner_id: str
    taker_owner_id: str
    maker_side: Side
    taker_side: Side
    maker_fee: Decimal
    taker_fee: Decimal

    @property
    def notional(self) -> Decimal:
        """Gross traded notional."""
        return self.price * self.quantity


@dataclass(frozen=True, slots=True)
class TradePrint:
    """Public trade tape record derived from a fill."""

    trade_id: int
    timestamp: datetime
    price: Decimal
    quantity: Decimal
    aggressor_side: Side


@dataclass(frozen=True, slots=True)
class OrderResult:
    """Outcome returned for each submitted order."""

    order_id: str
    status: OrderStatus
    requested_quantity: Decimal
    filled_quantity: Decimal
    remaining_quantity: Decimal
    fills: tuple[Fill, ...]
    message: str = ""


@dataclass(frozen=True, slots=True)
class BookLevel:
    """Aggregated quantity and order count at one price."""

    price: Decimal
    quantity: Decimal
    order_count: int


@dataclass(frozen=True, slots=True)
class EngineSnapshot:
    """Point-in-time view derived only from currently resting orders."""

    timestamp: datetime
    best_bid: Decimal | None
    best_ask: Decimal | None
    bid_quantity: Decimal
    ask_quantity: Decimal
    spread: Decimal | None
    midprice: Decimal | None
    microprice: Decimal | None
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]


@dataclass(slots=True)
class Account:
    """Cash, inventory, and fee ledger for one simulated participant."""

    owner_id: str
    cash: Decimal = Decimal("0")
    inventory: Decimal = Decimal("0")
    fees_paid: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")
    _average_cost: Decimal = field(default=Decimal("0"), repr=False)

    def apply_fill(self, side: Side, price: Decimal, quantity: Decimal, fee: Decimal) -> None:
        """Apply cash/inventory changes and maintain realized PnL for longs/shorts."""
        signed = quantity if side is Side.BUY else -quantity
        old_inventory = self.inventory
        new_inventory = old_inventory + signed
        if old_inventory == 0 or (old_inventory > 0) == (signed > 0):
            total = abs(old_inventory) + abs(signed)
            if total:
                self._average_cost = (
                    abs(old_inventory) * self._average_cost + abs(signed) * price
                ) / total
        else:
            closed = min(abs(old_inventory), abs(signed))
            direction = Decimal("1") if old_inventory > 0 else Decimal("-1")
            self.realized_pnl += closed * (price - self._average_cost) * direction
            if new_inventory == 0:
                self._average_cost = Decimal("0")
            elif (new_inventory > 0) != (old_inventory > 0):
                self._average_cost = price
        self.inventory = new_inventory
        self.cash += (-signed * price) - fee
        self.fees_paid += fee

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly representation with exact decimal strings."""
        return {
            "owner_id": self.owner_id,
            "cash": str(self.cash),
            "inventory": str(self.inventory),
            "fees_paid": str(self.fees_paid),
            "realized_pnl": str(self.realized_pnl),
        }
