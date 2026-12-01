"""Submit one market order through the latency-aware synthetic replay."""

from lob_lab import (
    EventType,
    LatencyModel,
    Order,
    OrderType,
    ReplayConfig,
    ReplaySimulator,
    Side,
    SyntheticConfig,
    generate_synthetic_events,
)


class BuyOnce:
    def __init__(self) -> None:
        self.sent = False

    def on_event(self, event, context):
        if event.event_type is EventType.QUOTE and not self.sent:
            self.sent = True
            return [Order("buy-1", "agent", Side.BUY, 1, OrderType.MARKET)]
        return ()


def main() -> None:
    events = generate_synthetic_events(SyntheticConfig(n_events=20, seed=17))
    config = ReplayConfig(
        taker_fee_bps=2,
        slippage_bps=1,
        seed=17,
        latency=LatencyModel(market_data_ms=5, order_ms=2, jitter_ms=1),
    )
    result = ReplaySimulator(config).run(events, BuyOnce())
    print(f"observations: {len(result.observations)}")
    print(f"fills: {len(result.fills)}")
    if result.fills:
        print(f"first fill: {result.fills[0]}")
    print(f"fees: {result.fees_paid}")
    print(f"ending inventory: {result.final_inventory}")


if __name__ == "__main__":
    main()
