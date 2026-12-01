"""Seeded synthetic quote/trade event generator for examples and tests."""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .market_data import EventType, MarketEvent
from .models import Side, as_decimal


@dataclass(frozen=True, slots=True)
class SyntheticConfig:
    """Controls the reproducible synthetic event stream."""

    symbol: str = "LOBX"
    start: datetime = datetime(2026, 1, 2, 9, 30, tzinfo=timezone.utc)
    n_events: int = 200
    seed: int = 7
    start_price: Decimal | int | float | str = Decimal("100")
    tick_size: Decimal | int | float | str = Decimal("0.01")
    spread_ticks: int = 2
    volatility_ticks: int = 2
    min_quantity: int = 1
    max_quantity: int = 10
    interval_ms: int = 100

    def __post_init__(self) -> None:
        if not self.symbol.strip():
            raise ValueError("symbol must be non-empty")
        if self.start.tzinfo is None or self.start.utcoffset() is None:
            raise ValueError("start must be timezone-aware")
        if self.n_events <= 0:
            raise ValueError("n_events must be positive")
        if self.spread_ticks <= 0 or self.volatility_ticks < 0:
            raise ValueError("spread_ticks must be positive and volatility_ticks non-negative")
        if self.min_quantity <= 0 or self.max_quantity < self.min_quantity:
            raise ValueError("quantity bounds must be positive and ordered")
        if self.interval_ms <= 0:
            raise ValueError("interval_ms must be positive")
        price = as_decimal(self.start_price, name="start_price")
        tick = as_decimal(self.tick_size, name="tick_size")
        if price <= 0 or tick <= 0:
            raise ValueError("start_price and tick_size must be positive")
        if price % tick != 0:
            raise ValueError("start_price must align to tick_size")
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        object.__setattr__(self, "start", self.start.astimezone(timezone.utc))
        object.__setattr__(self, "start_price", price)
        object.__setattr__(self, "tick_size", tick)


def generate_synthetic_events(config: SyntheticConfig | None = None) -> tuple[MarketEvent, ...]:
    """Generate a stable alternating quote/trade stream using a local RNG.

    The generator is intentionally simple: the mid-price follows a bounded
    random walk on the configured tick grid; quote spread is fixed in ticks;
    trades execute at the displayed bid or ask according to aggressor side.
    It is software test data, not a calibrated market model.
    """
    cfg = config or SyntheticConfig()
    rng = random.Random(cfg.seed)
    tick = cfg.tick_size
    assert isinstance(tick, Decimal)
    start_price = cfg.start_price
    assert isinstance(start_price, Decimal)
    mid_ticks = int(start_price / tick)
    events: list[MarketEvent] = []
    bid = ask = start_price

    for index in range(cfg.n_events):
        timestamp = cfg.start + timedelta(milliseconds=index * cfg.interval_ms)
        if index % 2 == 0:
            half_ticks = cfg.spread_ticks // 2
            mid_ticks = max(
                half_ticks + 1,
                mid_ticks + rng.randint(-cfg.volatility_ticks, cfg.volatility_ticks),
            )
            bid_ticks = mid_ticks - half_ticks
            ask_ticks = bid_ticks + cfg.spread_ticks
            bid = Decimal(bid_ticks) * tick
            ask = Decimal(ask_ticks) * tick
            events.append(
                MarketEvent(
                    timestamp,
                    cfg.symbol,
                    EventType.QUOTE,
                    bid_price=bid,
                    ask_price=ask,
                    bid_quantity=Decimal(rng.randint(cfg.min_quantity, cfg.max_quantity)),
                    ask_quantity=Decimal(rng.randint(cfg.min_quantity, cfg.max_quantity)),
                    sequence=index,
                )
            )
        else:
            side = Side.BUY if rng.random() < 0.5 else Side.SELL
            events.append(
                MarketEvent(
                    timestamp,
                    cfg.symbol,
                    EventType.TRADE,
                    price=ask if side is Side.BUY else bid,
                    quantity=Decimal(rng.randint(cfg.min_quantity, cfg.max_quantity)),
                    side=side,
                    sequence=index,
                )
            )
    return tuple(events)
