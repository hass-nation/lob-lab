"""Small deterministic demonstration of one passive ask and an incoming buy."""

from datetime import datetime, timezone
from decimal import Decimal

from lob_lab import EngineConfig, MatchingEngine, Order, Side


def main() -> None:
    timestamp = datetime(2026, 1, 2, 9, 30, tzinfo=timezone.utc)
    engine = MatchingEngine(
        EngineConfig(maker_fee_bps=Decimal("1"), taker_fee_bps=Decimal("2"))
    )
    engine.submit(Order("ask-1", "maker", Side.SELL, "2", price="100"), timestamp)
    result = engine.submit(
        Order("buy-1", "researcher", Side.BUY, "1", price="101"), timestamp
    )
    print(f"fill price: {result.fills[0].price}")
    print(f"best ask after fill: {engine.snapshot(timestamp).best_ask}")
    print(f"researcher ledger: {engine.account('researcher').to_dict()}")


if __name__ == "__main__":
    main()
