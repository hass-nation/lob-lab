"""Measure how replay results depend on the latency and passive-queue models.

Replays a resting passive buyer, a cancel-and-replace market maker and an
aggressive TWAP buyer on the same seeded synthetic events under six
execution-model scenarios: the repository's fixed
latency or a latency distribution calibrated from measurements, crossed with
the trades-only queue or the probabilistic queue at several powers.

No real latency measurements ship with the repository. Unless ``--latency-csv``
names a file of your own (columns ``kind,latency_ms``), the example writes a
seeded *synthetic* measurement file to ``<output>/inputs/latency_samples.csv``
and calibrates from that; its SHA-256 is recorded in the report.
"""

from __future__ import annotations

import argparse
import math
import random
from decimal import Decimal
from pathlib import Path

from lob_lab import (
    LATENCY_KINDS,
    CancelRequest,
    EmpiricalLatency,
    EventType,
    LatencyModel,
    MarketMakingConfig,
    MarketMakingStrategy,
    Order,
    QueueModel,
    ReplayConfig,
    SensitivityConfig,
    SensitivityScenario,
    SensitivityStrategy,
    Side,
    SyntheticConfig,
    TWAPConfig,
    TWAPStrategy,
    generate_synthetic_events,
    run_execution_sensitivity,
    write_execution_sensitivity_report,
)

#: Denser and calmer than the default synthetic stream, so latency is comparable
#: to event spacing and a price level often survives several quotes.
INTERVAL_MS = 10
VOLATILITY_TICKS = 1
FIXED = LatencyModel(market_data_ms=5, order_ms=3, cancel_ms=2, jitter_ms=1)
#: Medians of the synthetic measurements, matching the fixed model's base.
MEDIAN_MS = {"market_data": 5.0, "order": 3.0, "cancel": 2.0}


def write_synthetic_latency_csv(path: Path, count: int, seed: int) -> None:
    """Seeded log-normal delays with a 2% slow tail, rounded to 0.01 ms.

    Synthetic stand-in for measured latencies: right-skewed around the fixed
    model's base, so the comparison isolates the effect of a realistic tail.
    """
    rng = random.Random(seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = ["kind,latency_ms"]
    for kind in LATENCY_KINDS:
        for _ in range(count):
            value = MEDIAN_MS[kind] * math.exp(rng.gauss(0.0, 0.5))
            if rng.random() < 0.02:
                value *= 10
            rows.append(f"{kind},{value:.2f}")
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


class PassiveBuyer:
    """Rest a buy at the best bid; re-peg only when the bid moves away.

    Keeps at most one order working, so its queue position persists across
    quotes for as long as the bid holds; that is what the queue model governs.
    """

    def __init__(self, target: Decimal, clip: Decimal) -> None:
        self.target = target
        self.clip = clip
        self.working: tuple[str, Decimal] | None = None
        self.count = 0

    def on_event(self, event, context):
        if event.event_type is not EventType.QUOTE or context.best_bid is None:
            return ()
        remaining = self.target - context.inventory - context.working_buy_quantity
        intents = []
        if self.working is not None:
            order_id, price = self.working
            if price == context.best_bid:
                return ()
            intents.append(CancelRequest(order_id))
            self.working = None
            remaining = self.target - context.inventory
        quantity = min(self.clip, remaining)
        if quantity > 0:
            self.count += 1
            order_id = f"passive-{self.count}"
            intents.append(
                Order(
                    order_id,
                    "passive-buyer",
                    Side.BUY,
                    quantity,
                    price=context.best_bid,
                    submitted_at=context.timestamp,
                )
            )
            self.working = (order_id, context.best_bid)
        return intents


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="reports/execution_sensitivity")
    parser.add_argument("--events", type=int, default=1200)
    parser.add_argument("--seeds", type=int, nargs="+", default=[17, 23, 29])
    parser.add_argument("--latency-csv", default=None)
    parser.add_argument("--latency-samples", type=int, default=500)
    args = parser.parse_args()

    output = Path(args.output)
    if args.latency_csv:
        latency_path = Path(args.latency_csv)
        latency_origin = f"measured latencies from {latency_path.as_posix()}"
    else:
        latency_path = output / "inputs" / "latency_samples.csv"
        write_synthetic_latency_csv(latency_path, args.latency_samples, seed=20260215)
        latency_origin = (
            f"SYNTHETIC latency measurements ({args.latency_samples} per kind, seeded "
            "log-normal with a 2% x10 tail), not venue data"
        )
    empirical = EmpiricalLatency.from_csv(latency_path)

    scenarios = (
        SensitivityScenario("fixed / trades-only (default)", FIXED),
        SensitivityScenario("fixed / prob p=0", FIXED, QueueModel("probabilistic", power=0)),
        SensitivityScenario("fixed / prob p=1", FIXED, QueueModel("probabilistic", power=1)),
        SensitivityScenario("fixed / prob p=2", FIXED, QueueModel("probabilistic", power=2)),
        SensitivityScenario("empirical / trades-only", empirical),
        SensitivityScenario(
            "empirical / prob p=1", empirical, QueueModel("probabilistic", power=1)
        ),
    )
    target = Decimal("24")

    def passive_buyer(events, seed):
        return PassiveBuyer(target, Decimal("2"))

    def market_maker(events, seed):
        return MarketMakingStrategy(MarketMakingConfig(order_quantity=1, inventory_limit=5))

    def twap(events, seed):
        return TWAPStrategy(
            TWAPConfig(Side.BUY, target, events[0].timestamp, events[-1].timestamp, slices=10)
        )

    strategies = (
        SensitivityStrategy(
            "Passive buyer (rests at bid)", passive_buyer, side=Side.BUY, target_quantity=target
        ),
        SensitivityStrategy("Market making (cancel-replace)", market_maker),
        SensitivityStrategy("TWAP buy (aggressive)", twap, side=Side.BUY, target_quantity=target),
    )
    config = SensitivityConfig(
        scenarios=scenarios,
        seeds=tuple(args.seeds),
        replay=ReplayConfig(
            taker_fee_bps=Decimal("2"),
            slippage_bps=Decimal("1"),
            price_tick=Decimal("0.01"),
        ),
        data_source=(
            f"seeded synthetic LOBX top-of-book/trade stream, {args.events} events per "
            f"seed, {INTERVAL_MS} ms apart, volatility {VOLATILITY_TICKS} tick"
        ),
        notes=(
            f"Empirical latency: {latency_origin}.",
            "The synthetic stream redraws displayed sizes on every quote, so it has "
            "many unexplained size drops; the probabilistic queue reacts to all of "
            "them. Real books change size less erratically.",
            "The queue power barely matters on this stream: the passive buyer joins "
            "at the back of the displayed queue, so almost nothing is behind it and "
            "a cancellation is attributed wholly to the queue ahead at any power. The "
            "difference from trades-only comes from the visible-size cap and the "
            "unknown-queue rule.",
            "The market maker cancels and replaces on every quote, so under fixed "
            "latency its queue position never outlives one quote and the queue model "
            "cannot move it. With heavy-tailed latency, slow cancels let some quotes "
            "rest longer, and the queue model starts to matter.",
            "TWAP sends marketable orders only, so the queue model cannot affect it; "
            "it is the control row for the queue dimension.",
        ),
    )

    def event_source(seed: int):
        return generate_synthetic_events(
            SyntheticConfig(
                n_events=args.events,
                seed=seed,
                interval_ms=INTERVAL_MS,
                volatility_ticks=VOLATILITY_TICKS,
            )
        )

    study = run_execution_sensitivity(config, strategies, event_source)
    report = write_execution_sensitivity_report(study, output)
    print(f"report: {report}")
    for strategy in strategies:
        for metric in ("total_pnl", "maker_quantity"):
            spread = study.spread(strategy, metric)
            print(
                f"{strategy.name}: {metric} {spread['low']} ({spread['low_scenario']}) "
                f"to {spread['high']} ({spread['high_scenario']})"
            )


if __name__ == "__main__":
    main()
