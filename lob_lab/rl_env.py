"""Optional Gymnasium execution environment and non-RL TWAP baseline.

Install Gymnasium with ``pip install -e '.[rl]'``. This module is deliberately
not imported by ``lob_lab`` unless the user explicitly imports it.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

try:
    import gymnasium as gym
    import numpy as np
    from gymnasium import spaces
except ImportError as exc:  # pragma: no cover - depends on optional environment
    raise ImportError("RL support requires Gymnasium and NumPy; install `lob-lab[rl]`") from exc

from .market_data import EventType
from .models import Side
from .synthetic import SyntheticConfig, generate_synthetic_events


class ExecutionEnv(gym.Env):
    """Simplified single-agent execution task over synthetic top-of-book data.

    Actions are ``0=wait``, ``1=small clip``, ``2=medium clip``, and
    ``3=execute all remaining``. Every clip is capped by the displayed size at
    the current touch and by remaining target quantity. Reward is negative
    signed implementation shortfall including fees. At episode end, remaining
    quantity is marked at the final midpoint and receives an additional
    unfilled penalty. Observations contain only the current and past state.
    """

    metadata = {"render_modes": []}

    def __init__(
        self,
        *,
        side: Side = Side.BUY,
        target_quantity: float = 20.0,
        steps: int = 100,
        seed: int = 7,
        fee_bps: float = 2.0,
        slippage_bps: float = 1.0,
        unfilled_penalty_bps: float = 25.0,
        tick_size: float = 0.01,
    ) -> None:
        super().__init__()
        if target_quantity <= 0 or steps < 2:
            raise ValueError("target_quantity must be positive and steps at least 2")
        if min(fee_bps, slippage_bps, unfilled_penalty_bps) < 0 or tick_size <= 0:
            raise ValueError("cost rates must be non-negative and tick_size positive")
        if slippage_bps >= 10000:
            raise ValueError("slippage_bps must be below 10000 so sell prices stay positive")
        self.side = Side(side)
        self.target = Decimal(str(target_quantity))
        self.steps = steps
        self.seed_value = seed
        self._has_reset = False
        self.fee_bps = Decimal(str(fee_bps))
        self.slippage_bps = Decimal(str(slippage_bps))
        self.unfilled_penalty_bps = Decimal(str(unfilled_penalty_bps))
        self.tick_size = Decimal(str(tick_size))
        self.action_space = spaces.Discrete(4)
        limit = np.finfo(np.float32).max
        low = np.array([0.0, 0.0, 0.0, -1.0, -limit, 0.0], dtype=np.float32)
        high = np.array([1.0, 1.0, limit, 1.0, limit, limit], dtype=np.float32)
        self.observation_space = spaces.Box(low=low, high=high, dtype=np.float32)
        self._quotes = ()
        self._index = 0
        self._remaining = self.target
        self._filled = Decimal("0")
        self._total_cost = Decimal("0")
        self._benchmark = Decimal("1")
        self._mid_history: list[Decimal] = []

    def reset(self, *, seed: int | None = None, options: dict[str, Any] | None = None):
        if seed is None and not self._has_reset:
            seed = self.seed_value
        self._has_reset = True
        super().reset(seed=seed)
        effective_seed = int(self.np_random.integers(0, 2**32 - 1))
        events = generate_synthetic_events(
            SyntheticConfig(
                n_events=2 * self.steps - 1,
                seed=effective_seed,
                tick_size=self.tick_size,
            )
        )
        self._quotes = tuple(event for event in events if event.event_type is EventType.QUOTE)
        self._index = 0
        self._remaining = self.target
        self._filled = Decimal("0")
        self._total_cost = Decimal("0")
        self._mid_history = []
        self._benchmark = self._mid(self._quotes[0])
        observation = self._observation()
        return observation, {"benchmark_midprice": float(self._benchmark), "seed": effective_seed}

    def step(self, action: int):
        if not self.action_space.contains(action):
            raise ValueError(f"action must be in [0, 3], got {action!r}")
        if self._remaining <= 0:
            raise RuntimeError("episode is finished; call reset() before step()")

        quote = self._quotes[self._index]
        mid = self._mid(quote)
        self._mid_history.append(mid)
        requested = self._action_quantity(action)
        touch_size = quote.ask_quantity if self.side is Side.BUY else quote.bid_quantity
        quantity = min(requested, touch_size, self._remaining)
        fill_price: Decimal | None = None
        fee = Decimal("0")
        reward = Decimal("0")
        if quantity > 0:
            reference = quote.ask_price if self.side is Side.BUY else quote.bid_price
            sign = Decimal("1") if self.side is Side.BUY else Decimal("-1")
            adjustment = reference * self.slippage_bps / Decimal("10000")
            fill_price = reference + adjustment if self.side is Side.BUY else reference - adjustment
            fee = fill_price * quantity * self.fee_bps / Decimal("10000")
            cost = sign * (fill_price - self._benchmark) * quantity + fee
            reward -= cost / (self.target * self._benchmark) * Decimal("10000")
            self._total_cost += cost
            self._filled += quantity
            self._remaining -= quantity

        self._index += 1
        terminated = self._remaining <= 0 or self._index >= len(self._quotes)
        terminal_cost = Decimal("0")
        if terminated and self._remaining > 0:
            final_quote = self._quotes[min(self._index - 1, len(self._quotes) - 1)]
            final_mid = self._mid(final_quote)
            sign = Decimal("1") if self.side is Side.BUY else Decimal("-1")
            terminal_cost = sign * (final_mid - self._benchmark) * self._remaining
            terminal_cost += (
                final_mid * self._remaining * self.unfilled_penalty_bps / Decimal("10000")
            )
            reward -= terminal_cost / (self.target * self._benchmark) * Decimal("10000")
            self._total_cost += terminal_cost
        observation = self._observation()
        info = {
            "filled_this_step": float(quantity),
            "fill_price": float(fill_price) if fill_price is not None else None,
            "fee": float(fee),
            "remaining_quantity": float(self._remaining),
            "cumulative_filled": float(self._filled),
            "terminal_cost": float(terminal_cost),
            "implementation_shortfall": float(self._total_cost),
        }
        return observation, float(reward), terminated, False, info

    def action_masks(self) -> np.ndarray:
        """Mask all quantity actions after completion for mask-aware agents."""
        if self._remaining <= 0:
            return np.array([True, False, False, False], dtype=bool)
        return np.ones(4, dtype=bool)

    def _action_quantity(self, action: int) -> Decimal:
        fractions = (Decimal("0"), Decimal("0.05"), Decimal("0.20"), Decimal("1"))
        return min(self._remaining, self.target * fractions[action])

    def _observation(self) -> np.ndarray:
        quote = self._quotes[min(self._index, len(self._quotes) - 1)]
        mid = self._mid(quote)
        spread_bps = (quote.ask_price - quote.bid_price) / mid * Decimal("10000")
        size_sum = quote.bid_quantity + quote.ask_quantity
        imbalance = (
            (quote.bid_quantity - quote.ask_quantity) / size_sum if size_sum else Decimal("0")
        )
        previous = self._mid_history[-2] if len(self._mid_history) >= 2 else mid
        return_bps = (mid - previous) / previous * Decimal("10000") if previous else Decimal("0")
        returns = [
            float((b - a) / a * Decimal("10000"))
            # The slices are offset by one, so the shorter one ends the pairing.
            for a, b in zip(self._mid_history[-10:-1], self._mid_history[-9:], strict=False)
            if a > 0
        ]
        volatility = float(np.std(returns)) if returns else 0.0
        time_left = max(0, len(self._quotes) - self._index) / len(self._quotes)
        return np.array(
            [
                float(self._remaining / self.target),
                float(time_left),
                float(spread_bps),
                float(imbalance),
                float(return_bps),
                volatility,
            ],
            dtype=np.float32,
        )

    @staticmethod
    def _mid(quote) -> Decimal:
        return (quote.bid_price + quote.ask_price) / Decimal("2")


class TWAPExecutionBaseline:
    """Four-clip deterministic baseline for comparing against a learned policy."""

    def __init__(self, steps: int) -> None:
        if steps < 2:
            raise ValueError("steps must be at least 2")
        self.steps = steps
        self._last_clip_step = -1

    def action(self, observation: np.ndarray) -> int:
        """Return a small scheduled clip, or finish urgently near the horizon."""
        remaining = float(observation[0])
        time_remaining = float(observation[1])
        if remaining <= 0:
            return 0
        step = int(round((1.0 - time_remaining) * self.steps))
        interval = max(1, self.steps // 4)
        if time_remaining <= 1.0 / self.steps or step >= self.steps - 1:
            return 3
        if step % interval == 0 and step != self._last_clip_step:
            self._last_clip_step = step
            return 2
        return 0
