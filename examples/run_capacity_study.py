"""Sweep target quantity through the walk-forward workflow to measure capacity.

The committed study uses the sell side: on this synthetic path the midpoint
drifts down, so sell-side implementation shortfall is the side that pays, while
buy-side shortfall is negative across the sweep and a cost threshold cannot
bind there. The smallest size's validation winner is frozen and replayed at
every size; nothing is interpolated between tested sizes.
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
    WalkForwardConfig,
    WalkForwardSplit,
    generate_synthetic_events,
)
from lob_lab.capacity import run_capacity_study, write_capacity_report

INTERVAL_MS = SyntheticConfig().interval_ms
START = SyntheticConfig().start
SLICES = (5, 10, 20)
RATES = ("0.1", "0.25", "0.5")


def build_split(events: int) -> WalkForwardSplit:
    """Split the declared data window 50% train, 25% validation, 25% test."""
    total = timedelta(milliseconds=(events - 1) * INTERVAL_MS)
    train_end = START + total * 0.5
    validation_end = START + total * 0.75
    return WalkForwardSplit(
        train=Segment(START, train_end),
        validation=Segment(train_end, validation_end),
        test=Segment(
            validation_end, START + total + timedelta(milliseconds=INTERVAL_MS)
        ),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="reports/capacity")
    parser.add_argument("--events", type=int, default=900)
    parser.add_argument("--seeds", type=int, nargs="+", default=[17, 23, 29])
    parser.add_argument(
        "--sizes",
        nargs="+",
        default=["20", "40", "60", "80", "120", "160", "200"],
    )
    parser.add_argument("--threshold-bps", default="15")
    args = parser.parse_args()

    split = build_split(args.events)

    def event_source(seed: int):
        return generate_synthetic_events(
            SyntheticConfig(n_events=args.events, seed=seed)
        )

    def families_for_size(
        size: Decimal, frozen: dict[str, tuple[tuple[str, str], ...]]
    ) -> tuple[StrategyFamily, ...]:
        def twap_factory(segment: Segment, parameters, seed: int):
            return TWAPStrategy(
                TWAPConfig(
                    Side.SELL,
                    size,
                    segment.start,
                    segment.end,
                    slices=int(parameters["slices"]),
                )
            )

        def participation_factory(segment: Segment, parameters, seed: int):
            return ParticipationStrategy(
                ParticipationConfig(
                    Side.SELL,
                    size,
                    participation_rate=parameters["rate"],
                    max_clip="4",
                )
            )

        twap_sets = (
            (frozen["TWAP"],)
            if frozen
            else tuple({"slices": slices} for slices in SLICES)
        )
        participation_sets = (
            (frozen["Participation"],)
            if frozen
            else tuple({"rate": rate} for rate in RATES)
        )
        return (
            StrategyFamily(
                name="TWAP",
                factory=twap_factory,
                parameter_sets=twap_sets,
            ),
            StrategyFamily(
                name="Participation",
                factory=participation_factory,
                parameter_sets=participation_sets,
            ),
        )

    config = WalkForwardConfig(
        split=split,
        side=Side.SELL,
        target_quantity=Decimal(args.sizes[0]),
        seeds=tuple(args.seeds),
        replay=ReplayConfig(
            taker_fee_bps=Decimal("2"),
            slippage_bps=Decimal("1"),
            price_tick=Decimal("0.01"),
            latency=LatencyModel(market_data_ms=5, order_ms=3, cancel_ms=2, jitter_ms=1),
        ),
        data_source=(
            f"seeded synthetic LOBX top-of-book/trade stream, {args.events} events "
            "per seed, sell-side capacity sweep"
        ),
    )
    study = run_capacity_study(
        config,
        [Decimal(size) for size in args.sizes],
        families_for_size,
        event_source,
        threshold_bps=Decimal(args.threshold_bps),
        notes=(
            "Buy-side implementation shortfall is negative across this sweep on the "
            "same stream, so the cost threshold is only meaningful on the sell side.",
            "Each family's parameters are selected once at the smallest size and "
            "then frozen, so the curve compares one configuration rather than a "
            "different validation winner at every size.",
            "Fill rate falls as target size grows because the replay fills against "
            "displayed top-of-book size only.",
        ),
    )
    report_path = write_capacity_report(study, args.output)
    print(f"report: {report_path}")
    for item in study.break_even:
        if item.above_size is None:
            verdict = "not reached within the tested sizes"
        elif item.below_size is None:
            verdict = "already crossed at the smallest size"
        else:
            verdict = f"between {item.below_size} and {item.above_size} units"
        print(f"{item.strategy}: break-even {verdict} at {item.threshold_bps} bps")


if __name__ == "__main__":
    main()