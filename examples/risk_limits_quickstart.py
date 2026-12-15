"""Run a market maker with and without pre-trade risk limits.

The limits are checked when the agent sends an order, before order latency.
The example prints how many orders each limit refused and the effect on fills,
inventory, and PnL. Results are synthetic and describe the simulator only.
"""

from collections import Counter
from decimal import Decimal

from lob_lab import (
    LatencyModel,
    MarketMakingConfig,
    MarketMakingStrategy,
    ReplayConfig,
    ReplaySimulator,
    RiskLimits,
    SyntheticConfig,
    compute_performance,
    generate_synthetic_events,
)


def main() -> None:
    events = generate_synthetic_events(SyntheticConfig(n_events=1200, seed=17))
    strategy_config = MarketMakingConfig(order_quantity=2, inventory_limit=10)
    limits = RiskLimits(
        max_position=4,
        max_orders=8,
        order_window_ms=1000,
        max_loss=Decimal("1.5"),
    )
    for label, risk in (("no limits", RiskLimits()), ("with limits", limits)):
        config = ReplayConfig(
            seed=17,
            latency=LatencyModel(market_data_ms=5, order_ms=3, cancel_ms=2, jitter_ms=1),
            risk=risk,
        )
        result = ReplaySimulator(config).run(events, MarketMakingStrategy(strategy_config))
        performance = compute_performance(result)
        reasons = Counter(item.reason for item in result.risk_rejections)
        print(f"== {label}: {risk.describe()}")
        print(f"   orders (incl. rejected): {len(result.orders)}, fills: {len(result.fills)}")
        print(f"   rejections: {dict(sorted(reasons.items())) or 'none'}")
        print(f"   kill switch tripped at: {result.risk_halted_at or 'never'}")
        print(
            f"   final inventory {result.final_inventory}, "
            f"PnL {performance.total_pnl:.4f}, max drawdown {performance.max_drawdown:.4f}"
        )


if __name__ == "__main__":
    main()
