"""Run a rolling or anchored walk-forward evaluation across synthetic windows.

Each fold refits parameters on its own validation window and is then scored on
its own held-out test window, so the aggregate comes from several disjoint
out-of-sample windows rather than a single split. ``--window anchored`` keeps
every fold's training window starting at the first event (expanding window);
the default ``rolling`` slides a fixed-length training window forward.
"""

import argparse
from datetime import timedelta
from decimal import Decimal

from lob_lab import (
    LatencyModel,
    ParticipationConfig,
    ParticipationStrategy,
    ReplayConfig,
    RollingSpec,
    RollingWalkForwardConfig,
    Segment,
    Side,
    StrategyFamily,
    SyntheticConfig,
    TWAPConfig,
    TWAPStrategy,
    VWAPConfig,
    VWAPStrategy,
    estimate_volume_profile,
    generate_synthetic_events,
    run_rolling_walk_forward,
    write_rolling_walk_forward_report,
)

INTERVAL_MS = SyntheticConfig().interval_ms
START = SyntheticConfig().start
VOLUME_CURVE = ("0.7", "0.8", "1.0", "1.2", "1.3", "1.3", "1.2", "1.0", "0.8", "0.7")
BUCKETS = (5, 10)


def _fmt(value, places: int = 2) -> str:
    return "n/a" if value is None else f"{Decimal(value):.{places}f}"


def _pct(value) -> str:
    return "n/a" if value is None else f"{Decimal(value):.2%}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--window",
        choices=("rolling", "anchored"),
        default="rolling",
        help="training-window shape (default: rolling)",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="output directory (default: reports/<window>_walk_forward)",
    )
    parser.add_argument("--events", type=int, default=1200)
    parser.add_argument("--seeds", type=int, nargs="+", default=[17, 23, 29])
    parser.add_argument("--target", default="24")
    parser.add_argument("--folds", type=int, default=3)
    parser.add_argument("--taker-fee-bps", default="2")
    parser.add_argument("--slippage-bps", default="1")
    args = parser.parse_args()
    output = args.output or f"reports/{args.window}_walk_forward"

    target = Decimal(args.target)
    spec = RollingSpec(
        start=START,
        train=timedelta(seconds=30),
        validation=timedelta(seconds=15),
        test=timedelta(seconds=15),
        folds=args.folds,
        window=args.window,
    )

    def event_source(seed: int):
        return generate_synthetic_events(SyntheticConfig(n_events=args.events, seed=seed))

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
        # The volume curve is a fixed ex-ante assumption, never realized volume.
        return VWAPStrategy(
            VWAPConfig(Side.BUY, target, segment.start, segment.end, VOLUME_CURVE)
        )

    # Fitted once per fold and seed on that fold's training window only, so a
    # rolling and an anchored recipe fit the curve on different history.
    def fit_volume_curve(train_events, parameters, seed: int):
        return {"curve": estimate_volume_profile(train_events, int(parameters["buckets"]))}

    def fitted_vwap_factory(segment: Segment, parameters, seed: int):
        return VWAPStrategy(
            VWAPConfig(Side.BUY, target, segment.start, segment.end, parameters["curve"])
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
        StrategyFamily(name="VWAP (fixed ex-ante curve)", factory=vwap_factory),
        StrategyFamily(
            name="VWAP (train volume profile)",
            factory=fitted_vwap_factory,
            parameter_sets=tuple({"buckets": buckets} for buckets in BUCKETS),
            fit=fit_volume_curve,
        ),
        StrategyFamily(
            name="Participation",
            factory=participation_factory,
            parameter_sets=({"rate": "0.1"}, {"rate": "0.25"}),
        ),
    )

    config = RollingWalkForwardConfig(
        spec=spec,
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

    result = run_rolling_walk_forward(config, families, event_source)
    report_path = write_rolling_walk_forward_report(result, output)

    print(f"report: {report_path}")
    print(f"outputs: {report_path.parent.resolve()}")
    for item in result.out_of_sample():
        mean, low, high = item["mean"], item["min"], item["max"]
        print(
            f"{item['strategy']}: {item['fold_count']} folds, "
            f"mean test IS {_fmt(mean['implementation_shortfall_bps'])} bps "
            f"[{_fmt(low['implementation_shortfall_bps'])}, "
            f"{_fmt(high['implementation_shortfall_bps'])}], "
            f"mean fill rate {_pct(mean['fill_rate'])}"
        )


if __name__ == "__main__":
    main()
