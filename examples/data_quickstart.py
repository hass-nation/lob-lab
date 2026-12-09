"""Generate a reproducible event stream and show normalized CSV ingestion."""

import csv
import tempfile
from pathlib import Path

from lob_lab import SyntheticConfig, generate_synthetic_events, load_trades


def main() -> None:
    events = generate_synthetic_events(SyntheticConfig(n_events=10, seed=17))
    print(f"synthetic events: {len(events)}")
    print(f"first event: {events[0]}")

    trade_rows = [event for event in events if event.event_type.value == "trade"]
    with tempfile.TemporaryDirectory() as temp_dir:
        path = Path(temp_dir) / "synthetic_trades.csv"
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=("timestamp", "symbol", "price", "quantity", "side"),
            )
            writer.writeheader()
            for event in trade_rows:
                writer.writerow(
                    {
                        "timestamp": event.timestamp.isoformat(),
                        "symbol": event.symbol,
                        "price": str(event.price),
                        "quantity": str(event.quantity),
                        "side": event.side.value,
                    }
                )
        loaded = load_trades(path)
        print(f"trades loaded: {len(loaded)}")
        print(f"quality report: {loaded.report}")


if __name__ == "__main__":
    main()
