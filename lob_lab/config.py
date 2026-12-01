"""Configuration for the matching engine."""

from dataclasses import dataclass
from decimal import Decimal

from .models import as_decimal


@dataclass(frozen=True, slots=True)
class EngineConfig:
    """Engine-wide fee schedule and optional price tick.

    Fees are basis points of traded notional and are charged to both parties.
    The tick is a validation constraint; set it to ``None`` to allow any
    positive Decimal price.
    """

    maker_fee_bps: Decimal = Decimal("0")
    taker_fee_bps: Decimal = Decimal("0")
    price_tick: Decimal | None = None

    def __post_init__(self) -> None:
        for name in ("maker_fee_bps", "taker_fee_bps"):
            value = as_decimal(getattr(self, name), name=name)
            if value < 0:
                raise ValueError(f"{name} must be a finite non-negative number")
            object.__setattr__(self, name, value)
        if self.price_tick is not None:
            tick = as_decimal(self.price_tick, name="price_tick")
            if tick <= 0:
                raise ValueError("price_tick must be a finite positive number")
            object.__setattr__(self, "price_tick", tick)
