#!/usr/bin/env python3
"""Regenerate the shortfall-interval calibration and sensitivity study.

Two seeded experiments back the numbers in ``reports/uncertainty_calibration``:
a coverage grid on simulated AR(1) fill costs, and a block-rule sensitivity
grid on the validation fills of the walk-forward example. Both are deterministic
and cheap enough to regenerate with the other reports.
"""

from __future__ import annotations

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
)
from lob_lab.calibration import (
    CalibrationStudy,
    block_rule_cells,
    coverage_row,
    write_calibration_report,
)

EVENTS = 900
SEEDS = (17, 23, 29)
BUCKETS = (5, 10, 20)
TARGET = Decimal("24")
INTERVAL_MS = SyntheticConfig().interval_ms
START = SyntheticConfig().start

#: (persistence, fills per run) cells; three replay runs per trial.
COVERAGE_CELLS = tuple(
    (phi, fills)
    for phi in (0.0, 0.3, 0.6, 0.9)
    for fills in (5, 20, 100)
)


def build_split() -> WalkForwardSplit:
    """Use the same 50/25/25 split as the committed walk-forward example."""
    total = timedelta(milliseconds=(EVENTS - 1) * INTERVAL_MS)
    train_end = START + total * 0.5
    validation_end = START + total * 0.75
    return WalkForwardSplit(
        train=Segment(START, train_end),
        validation=Segment(train_end, validation_end),
        test=Segment(
            validation_end, START + total + timedelta(milliseconds=INTERVAL_MS)
        ),
    )


def validation_samples():
    """Return the walk-forward example's validation runs, grouped per candidate."""
    split = build_split()

    def event_source(seed: int):
        return generate_synthetic_events(SyntheticConfig(n_events=EVENTS, seed=seed))

    profiles = {
        (seed, buckets): estimate_volume_profile(
            partition_events(event_source(seed), split)["train"], buckets
        )
        for seed in SEEDS
        for buckets in BUCKETS
    }

    def twap_factory(segment: Segment, parameters, seed: int):
        return TWAPStrategy(
            TWAPConfig(
                Side.BUY,
                TARGET,
                segment.start,
                segment.end,
                slices=int(parameters["slices"]),
            )
        )

    def vwap_factory(segment: Segment, parameters, seed: int):
        return VWAPStrategy(
            VWAPConfig(
                Side.BUY,
                TARGET,
                segment.start,
                segment.end,
                profiles[(seed, int(parameters["buckets"]))],
            )
        )

    def participation_factory(segment: Segment, parameters, seed: int):
        return ParticipationStrategy(
            ParticipationConfig(
                Side.BUY,
                TARGET,
                participation_rate=parameters["rate"],
                max_clip="4",
            )
        )

    families = (
        StrategyFamily(
            name="TWAP",
            factory=twap_factory,
            parameter_sets=tuple({"slices": slices} for slices in BUCKETS),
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
        target_quantity=TARGET,
        seeds=SEEDS,
        replay=ReplayConfig(
            taker_fee_bps=Decimal("2"),
            slippage_bps=Decimal("1"),
            price_tick=Decimal("0.01"),
            latency=LatencyModel(market_data_ms=5, order_ms=3, cancel_ms=2, jitter_ms=1),
        ),
        data_source="calibration fixture matching the walk-forward example",
        collect_shortfalls=True,
    )
    result = run_walk_forward(config, families, event_source)
    groups: dict[tuple[str, tuple[tuple[str, str], ...]], list] = {}
    for sample in result.validation_shortfalls:
        groups.setdefault((sample.strategy, sample.parameters), []).append(
            sample.shortfall
        )
    return tuple(groups.values())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="reports/uncertainty_calibration")
    parser.add_argument("--trials", type=int, default=200)
    parser.add_argument("--resamples", type=int, default=400)
    args = parser.parse_args()

    coverage = tuple(
        coverage_row(
            phi=phi,
            fills=fills,
            runs=3,
            trials=args.trials,
            resamples=args.resamples,
            seed=20260102 + index,
        )
        for index, (phi, fills) in enumerate(COVERAGE_CELLS)
    )
    samples = validation_samples()
    cells = block_rule_cells(
        samples,
        thresholds=(Decimal("0.2"), Decimal("0.4"), Decimal("0.6")),
        scales=(1, 2),
        resamples=args.resamples,
    )
    study = CalibrationStudy(
        coverage=coverage,
        cells=cells,
        source=(
            "validation fills of the walk-forward example (8 candidate pools, "
            "900 events, seeds 17/23/29)"
        ),
        trials=args.trials,
        resamples=args.resamples,
    )
    path = write_calibration_report(study, args.output)
    print(f"report: {path}")
    for row in coverage:
        print(
            f"phi={row.phi} fills={row.fills}: coverage {row.coverage} "
            f"width {row.mean_width_bps} bps"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())