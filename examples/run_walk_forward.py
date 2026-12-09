"""Run a chronological walk-forward evaluation on seeded synthetic data.

Shows the intended research workflow: fix train/validation/test boundaries,
select strategy parameters on validation only, then replay the selected
configuration on the held-out test segment for several fixed seeds.
"""

import argparse
from datetime import timedelta
from decimal import Decimal

from lob_lab import (
    LatencyModel,
    ParticipationConfig,
    ParticipationStrategy,
    ReplayConfig,
    Segment,
    Side,
    StrategyFamily,
    SyntheticConfig,
    TWAPConfig,
    TWAPStrategy,
    VWAPConfig,
    VWAPStrategy,
    WalkForwardConfig,
    WalkForwardSplit,
    estimate_volume_profile,
    generate_synthetic_events,
    partition_events,
    run_walk_forward,
    write_walk_forward_report,
)

INTERVAL_MS = SyntheticConfig().interval_ms
START = SyntheticConfig().start
BUCKETS = (5, 10, 20)


def build_split(events: int) -> WalkForwardSplit:
    """Split the declared data window 50% train, 25% validation, 25% test."""
    total = timedelta(milliseconds=(events - 1) * INTERVAL_MS)
    train_end = START + total * 0.5
    validation_end = START + total * 0.75
    return WalkForwardSplit(
        train=Segment(START, train_end),
        validation=Segment(train_end, validation_end),
        test=Segment(validation_end, START + total + timedelta(milliseconds=INTERVAL_MS)),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="reports/walk_forward")
    parser.add_argument("--events", type=int, default=900)
    parser.add_argument("--seeds", type=int, nargs="+", default=[17, 23, 29])
    parser.add_argument("--target", default="24")
    parser.add_argument("--taker-fee-bps", default="2")
    parser.add_argument("--slippage-bps", default="1")
    args = parser.parse_args()

    target = Decimal(args.target)
    split = build_split(args.events)

    def event_source(seed: int):
        return generate_synthetic_events(SyntheticConfig(n_events=args.events, seed=seed))

    # Fit the VWAP curve on each seed's train segment only, then reuse it
    # unchanged on validation and test so it cannot see later data.
    profiles = {
        (seed, buckets): estimate_volume_profile(
            partition_events(event_source(seed), split)["train"], buckets
        )
        for seed in args.seeds
        for buckets in BUCKETS
    }

    def twap_factory(segment: Segment, parameters, seed: int):
        return TWAPStrategy(
            TWAPConfig(
                Side.BUY,
                target,
                segment.start,
                segment.end,
                slices=int(parameters["slices"]),
            )
        )

    def vwap_factory(segment: Segment, parameters, seed: int):
        curve = profiles[(seed, int(parameters["buckets"]))]
        return VWAPStrategy(
            VWAPConfig(Side.BUY, target, segment.start, segment.end, curve)
        )

    def participation_factory(segment: Segment, parameters, seed: int):
        return ParticipationStrategy(
            ParticipationConfig(
                Side.BUY,
                target,
                participation_rate=parameters["rate"],
                max_clip="4",
            )
        )

    families = (
        StrategyFamily(
            name="TWAP",
            factory=twap_factory,
            parameter_sets=tuple({"slices": slices} for slices in (5, 10, 20)),
        ),
        StrategyFamily(
            name="VWAP (train volume profile)",
            factory=vwap_factory,
            parameter_sets=tuple({"buckets": buckets} for buckets in BUCKETS),
        ),
        StrategyFamily(
            name="Participation",
            factory=participation_factory,
            parameter_sets=({"rate": "0.1"}, {"rate": "0.25"}),
        ),
    )

    config = WalkForwardConfig(
        split=split,
        side=Side.BUY,
        target_quantity=target,
        seeds=tuple(args.seeds),
        replay=ReplayConfig(
            taker_fee_bps=Decimal(args.taker_fee_bps),
            slippage_bps=Decimal(args.slippage_bps),
            price_tick=Decimal("0.01"),
            latency=LatencyModel(market_data_ms=5, order_ms=3, cancel_ms=2, jitter_ms=1),
        ),
        data_source=(
            f"seeded synthetic LOBX top-of-book/trade stream, {args.events} events "
            "per seed, identical timestamps across seeds"
        ),
    )

    result = run_walk_forward(config, families, event_source)
    report_path = write_walk_forward_report(result, args.output)

    print(f"report: {report_path}")
    print(f"outputs: {report_path.parent.resolve()}")
    for selection in result.selections:
        chosen = ", ".join(f"{key}={value}" for key, value in selection.selected) or "default"
        test_runs = [run for run in result.test_runs if run.strategy == selection.strategy]
        mean_is = sum(
            (run.implementation_shortfall_bps or Decimal("0") for run in test_runs),
            Decimal("0"),
        ) / Decimal(len(test_runs))
        mean_fill = sum((run.fill_rate for run in test_runs), Decimal("0")) / Decimal(
            len(test_runs)
        )
        print(
            f"{selection.strategy}: selected {chosen}; "
            f"test mean IS {mean_is:.2f} bps, mean fill rate {mean_fill:.2%}"
        )


if __name__ == "__main__":
    main()
