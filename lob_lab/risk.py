"""Pre-trade risk limits enforced by replay.

Limits are checked when the agent sends an order, before order latency, which
is where a firm's own gateway would check them. The gate sees only what the
agent could know at that moment: its account, its working (resting and
in-flight) orders, and the latest quote delivered to it. Cancellations are
never blocked.

Every limit is optional and off by default, so a default replay is unchanged.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from .models import Order, OrderType, Side, as_decimal

#: Rejection reasons, in the order the gate checks them.
RISK_REASONS = (
    "loss_limit",
    "order_quantity",
    "no_reference_price",
    "order_notional",
    "position",
    "order_rate",
)


def _optional_positive(value: object, name: str) -> Decimal | None:
    if value is None:
        return None
    number = as_decimal(value, name=name)
    if number <= 0:
        raise ValueError(f"{name} must be positive when set")
    return number


def _text(value: Decimal | None) -> str | None:
    return None if value is None else format(value.normalize(), "f")


@dataclass(frozen=True, slots=True)
class RiskLimits:
    """Optional pre-trade limits; ``None`` disables a limit.

    - ``max_order_quantity``: largest quantity in one order.
    - ``max_order_notional``: largest ``quantity x reference price`` in one
      order. The reference is the limit price, or for a market order the
      agent-visible opposite touch; a market order with no visible touch is
      rejected while this limit is set.
    - ``max_position``: largest absolute position the account could reach if
      every working order on that side and the new order filled.
    - ``max_orders`` per ``order_window_ms``: accepted orders in any trailing
      window of that length; rejected orders do not count.
    - ``max_loss``: kill switch. When the agent-visible mark-to-market PnL
      (cash plus inventory at the delivered midpoint, fees included) is at or
      below ``-max_loss``, every working order is cancelled (with cancel
      latency) and only orders that reduce the position are accepted for the
      rest of the run. Without a delivered midpoint, open inventory cannot be
      marked and the check waits.
    """

    max_order_quantity: Decimal | int | float | str | None = None
    max_order_notional: Decimal | int | float | str | None = None
    max_position: Decimal | int | float | str | None = None
    max_loss: Decimal | int | float | str | None = None
    max_orders: int | None = None
    order_window_ms: int = 1000

    def __post_init__(self) -> None:
        for name in ("max_order_quantity", "max_order_notional", "max_position", "max_loss"):
            object.__setattr__(self, name, _optional_positive(getattr(self, name), name))
        if self.max_orders is not None and (
            not isinstance(self.max_orders, int)
            or isinstance(self.max_orders, bool)
            or self.max_orders <= 0
        ):
            raise ValueError("max_orders must be a positive integer when set")
        if (
            not isinstance(self.order_window_ms, int)
            or isinstance(self.order_window_ms, bool)
            or self.order_window_ms <= 0
        ):
            raise ValueError("order_window_ms must be a positive integer")

    @property
    def active(self) -> bool:
        """True when at least one limit is set."""
        return any(
            value is not None
            for value in (
                self.max_order_quantity,
                self.max_order_notional,
                self.max_position,
                self.max_loss,
                self.max_orders,
            )
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "max_order_quantity": _text(self.max_order_quantity),  # type: ignore[arg-type]
            "max_order_notional": _text(self.max_order_notional),  # type: ignore[arg-type]
            "max_position": _text(self.max_position),  # type: ignore[arg-type]
            "max_loss": _text(self.max_loss),  # type: ignore[arg-type]
            "max_orders": self.max_orders,
            "order_window_ms": self.order_window_ms if self.max_orders is not None else None,
        }

    def describe(self) -> str:
        if not self.active:
            return "none"
        parts = []
        if self.max_order_quantity is not None:
            parts.append(f"order quantity <= {_text(self.max_order_quantity)}")  # type: ignore[arg-type]
        if self.max_order_notional is not None:
            parts.append(f"order notional <= {_text(self.max_order_notional)}")  # type: ignore[arg-type]
        if self.max_position is not None:
            parts.append(f"worst-case |position| <= {_text(self.max_position)}")  # type: ignore[arg-type]
        if self.max_orders is not None:
            parts.append(f"<= {self.max_orders} orders per {self.order_window_ms} ms")
        if self.max_loss is not None:
            parts.append(f"kill switch at loss {_text(self.max_loss)}")  # type: ignore[arg-type]
        return "; ".join(parts)


@dataclass(frozen=True, slots=True)
class RiskRejection:
    """One order the gate refused, with the limit that refused it."""

    order_id: str
    time: datetime
    side: Side
    quantity: Decimal
    reason: str
    detail: str


@dataclass(frozen=True, slots=True)
class RiskExposure:
    """What the gate knows about the account when an order is sent."""

    inventory: Decimal
    cash: Decimal
    working_buy: Decimal
    working_sell: Decimal
    best_bid: Decimal | None
    best_ask: Decimal | None

    @property
    def midprice(self) -> Decimal | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return (self.best_bid + self.best_ask) / Decimal("2")


class RiskGate:
    """Per-run state for :class:`RiskLimits`: order-rate window and kill switch."""

    def __init__(self, limits: RiskLimits) -> None:
        self.limits = limits
        self._accepted: deque[datetime] = deque()
        self.halted_at: datetime | None = None

    def update_loss(self, now: datetime, exposure: RiskExposure) -> bool:
        """Evaluate the kill switch; return True only on the call that trips it."""
        limit = self.limits.max_loss
        if limit is None or self.halted_at is not None:
            return False
        mid = exposure.midprice
        if mid is None and exposure.inventory != 0:
            return False
        pnl = exposure.cash + exposure.inventory * (mid or Decimal("0"))
        if pnl <= -limit:  # type: ignore[operator]
            self.halted_at = now
            return True
        return False

    def check(self, order: Order, now: datetime, exposure: RiskExposure) -> RiskRejection | None:
        """Return a rejection, or ``None`` and count the order as accepted."""
        limits = self.limits
        quantity = order.remaining_quantity

        def reject(reason: str, detail: str) -> RiskRejection:
            return RiskRejection(order.order_id, now, order.side, quantity, reason, detail)

        if self.halted_at is not None and not _reduces(order, quantity, exposure):
            return reject("loss_limit", "kill switch tripped; only reducing orders accepted")
        if limits.max_order_quantity is not None and quantity > limits.max_order_quantity:
            return reject("order_quantity", f"{quantity} > {_text(limits.max_order_quantity)}")  # type: ignore[arg-type]
        if limits.max_order_notional is not None:
            reference = _reference_price(order, exposure)
            if reference is None:
                return reject("no_reference_price", "market order with no visible touch")
            notional = quantity * reference
            if notional > limits.max_order_notional:
                return reject(
                    "order_notional",
                    f"{notional} > {_text(limits.max_order_notional)}",  # type: ignore[arg-type]
                )
        if limits.max_position is not None:
            if order.side is Side.BUY:
                worst = exposure.inventory + exposure.working_buy + quantity
            else:
                worst = -(exposure.inventory - exposure.working_sell - quantity)
            if worst > limits.max_position:
                return reject(
                    "position",
                    f"worst-case |position| {worst} > {_text(limits.max_position)}",  # type: ignore[arg-type]
                )
        if limits.max_orders is not None:
            horizon = now - timedelta(milliseconds=limits.order_window_ms)
            while self._accepted and self._accepted[0] <= horizon:
                self._accepted.popleft()
            if len(self._accepted) >= limits.max_orders:
                return reject(
                    "order_rate",
                    f"{limits.max_orders} orders already accepted in "
                    f"{limits.order_window_ms} ms",
                )
        self._accepted.append(now)
        return None


def _reference_price(order: Order, exposure: RiskExposure) -> Decimal | None:
    if order.order_type is OrderType.LIMIT and order.price is not None:
        return order.price
    return exposure.best_ask if order.side is Side.BUY else exposure.best_bid


def _reduces(order: Order, quantity: Decimal, exposure: RiskExposure) -> bool:
    """True when the order, with same-side working orders, cannot flip or grow the position."""
    if exposure.inventory > 0 and order.side is Side.SELL:
        return exposure.working_sell + quantity <= exposure.inventory
    if exposure.inventory < 0 and order.side is Side.BUY:
        return exposure.working_buy + quantity <= -exposure.inventory
    return False
