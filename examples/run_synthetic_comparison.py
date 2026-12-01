"""Compare TWAP, ex-ante VWAP, and participation execution on seeded data."""

import argparse
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from lob_lab import (
    LatencyModel,
    ParticipationConfig,
    ParticipationStrategy,
    ReplayConfig,
    ReplaySimulator,
    Side,
    SyntheticConfig,
    TWAPConfig,
    TWAPStrategy,
    VWAPConfig,
    VWAPStrategy,
    analyze_experiment,
    generate_synthetic_events,
    write_experiment_report,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="reports/synthetic_comparison")
    parser.add_argument("--seed", type=int, default=17)
    args = parser.parse_args()

    events = generate_synthetic_events(SyntheticConfig(n_events=200, seed=args.seed))
    start, end = events[0].timestamp, events[-1].timestamp
    target = Decimal("20")
    replay_config = ReplayConfig(
        taker_fee_bps=Decimal("2"),
        slippage_bps=Decimal("1"),
        price_tick=Decimal("0.01"),
        seed=args.seed,
        latency=LatencyModel(market_data_ms=5, order_ms=3, cancel_ms=2, jitter_ms=1),
    )
    weights = ("0.7", "0.8", "1.0", "1.2", "1.3", "1.3", "1.2", "1.0", "0.8", "0.7")
    agents = {
        "TWAP": TWAPStrategy(TWAPConfig(Side.BUY, target, start, end, slices=10)),
        "VWAP (ex-ante curve)": VWAPStrategy(VWAPConfig(Side.BUY, target, start, end, weights)),
        "10% participation": ParticipationStrategy(
            ParticipationConfig(Side.BUY, target, participation_rate="0.1", max_clip="2")
        ),
    }
    analyses = []
    for name, agent in agents.items():
        replay = ReplaySimulator(replay_config).run(events, agent)
        analyses.append(
            analyze_experiment(
                name,
                replay,
                side=Side.BUY,
                target_quantity=target,
                market_events=events,
                impact_horizon_ms=1000,
            )
        )
    report_path = write_experiment_report(
        analyses,
        Path(args.output),
        assumptions=(
            f"Synthetic event seed: {args.seed}; {len(events)} generated events.",
            "All three strategies use the same event stream, latency, taker fee, and slippage settings.",
            "VWAP weights are specified before the replay and do not use realized future volume.",
            "Aggressive orders can fill only displayed quantity at the current best ask.",
        ),
    )
    print(f"report: {report_path}")
    print(f"outputs: {Path(args.output).resolve()}")


if __name__ == "__main__":
    main()
