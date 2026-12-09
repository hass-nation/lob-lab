"""Transaction-cost, portfolio, chart, and research-report analytics."""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from .code_provenance import code_label, code_provenance
from .market_data import EventType, MarketEvent
from .models import Side, as_decimal
from .replay import EquityMark, ReplayFill, ReplayResult
from .report_schema import SCHEMA_VERSION


@dataclass(frozen=True, slots=True)
class TransactionCostAnalysis:
    """Execution-cost measures for one side and target quantity."""

    target_quantity: Decimal
    filled_quantity: Decimal
    fill_rate: Decimal
    average_fill_price: Decimal | None
    benchmark_price: Decimal | None
    implementation_shortfall: Decimal | None
    implementation_shortfall_bps: Decimal | None
    slippage_bps: Decimal | None
    market_impact_proxy_bps: Decimal | None
    turnover: Decimal
    fees: Decimal


@dataclass(frozen=True, slots=True)
class PerformanceMetrics:
    """Mark-to-market summaries derived from replay equity marks."""

    total_pnl: Decimal
    max_drawdown: Decimal
    turnover: Decimal
    inventory_risk_rms: Decimal
    fees_paid: Decimal


@dataclass(frozen=True, slots=True)
class ExperimentAnalysis:
    """A replay result paired with TCA and performance summaries."""

    name: str
    result: ReplayResult
    tca: TransactionCostAnalysis
    performance: PerformanceMetrics

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("experiment name must be non-empty")


def compute_tca(
    result: ReplayResult,
    *,
    side: Side,
    target_quantity: Decimal | int | float | str,
    benchmark_price: Decimal | int | float | str | None = None,
    market_events: Iterable[MarketEvent] = (),
    impact_horizon_ms: int = 1000,
) -> TransactionCostAnalysis:
    """Compute side-aware execution costs from one replay.

    Slippage is measured against each fill's displayed reference price. Shortfall
    is measured against the initial benchmark and marks the unfilled remainder
    to the final midprice. The market-impact proxy is the signed midpoint move
    from decision-time mid (or displayed reference) to the first observed
    quote at least ``impact_horizon_ms`` after each fill. It is ex-post and is
    never fed back to an agent.
    """
    side = Side(side)
    target = as_decimal(target_quantity, name="target_quantity")
    if target <= 0:
        raise ValueError("target_quantity must be positive")
    if impact_horizon_ms < 0:
        raise ValueError("impact_horizon_ms must be non-negative")
    fills = [fill for fill in result.fills if fill.side is side]
    filled = sum((fill.quantity for fill in fills), Decimal("0"))
    turnover = sum((fill.price * fill.quantity for fill in fills), Decimal("0"))
    fees = sum((fill.fee for fill in fills), Decimal("0"))
    average = turnover / filled if filled else None
    benchmark = (
        as_decimal(benchmark_price, name="benchmark_price")
        if benchmark_price is not None
        else _initial_mid(result)
    )
    if benchmark is not None and benchmark <= 0:
        raise ValueError("benchmark_price must be positive")
    sign = Decimal("1") if side is Side.BUY else Decimal("-1")

    slip_cost = Decimal("0")
    slip_notional = Decimal("0")
    for fill in fills:
        slip_cost += sign * (fill.price - fill.reference_price) * fill.quantity
        slip_notional += fill.reference_price * fill.quantity
    slippage_bps = slip_cost / slip_notional * Decimal("10000") if slip_notional else None

    if benchmark is not None:
        shortfall = sum(
            (sign * (fill.price - benchmark) * fill.quantity + fill.fee for fill in fills),
            Decimal("0"),
        )
        unfilled = max(Decimal("0"), target - filled)
        terminal = result.final_midprice or benchmark
        shortfall += sign * (terminal - benchmark) * unfilled
        shortfall_bps = shortfall / (target * benchmark) * Decimal("10000") if benchmark else None
    else:
        shortfall = shortfall_bps = None

    impact = _market_impact_proxy(
        fills,
        side=side,
        events=tuple(market_events),
        horizon_ms=impact_horizon_ms,
    )
    return TransactionCostAnalysis(
        target_quantity=target,
        filled_quantity=filled,
        fill_rate=min(Decimal("1"), filled / target),
        average_fill_price=average,
        benchmark_price=benchmark,
        implementation_shortfall=shortfall,
        implementation_shortfall_bps=shortfall_bps,
        slippage_bps=slippage_bps,
        market_impact_proxy_bps=impact,
        turnover=turnover,
        fees=fees,
    )


def compute_performance(result: ReplayResult) -> PerformanceMetrics:
    """Summarize PnL, drawdown, turnover, fees, and RMS observed inventory."""
    marks = list(result.equity_curve)
    if result.final_midprice is not None:
        final_equity = result.final_cash + result.final_inventory * result.final_midprice
        terminal = EquityMark(
            marks[-1].timestamp if marks else result.orders[-1].final_time,
            result.final_cash,
            result.final_inventory,
            result.final_midprice,
            final_equity,
        )
        last = marks[-1] if marks else None
        if last is None or last.equity != terminal.equity or last.timestamp != terminal.timestamp:
            marks.append(terminal)
    if marks:
        initial = marks[0].equity
        total_pnl = marks[-1].equity - initial
        peak = marks[0].equity
        drawdown = Decimal("0")
        for mark in marks:
            peak = max(peak, mark.equity)
            drawdown = max(drawdown, peak - mark.equity)
        inventory_rms = (
            sum((mark.inventory * mark.inventory for mark in marks), Decimal("0")) / len(marks)
        ).sqrt()
    else:
        total_pnl = drawdown = inventory_rms = Decimal("0")
    turnover = sum((fill.price * fill.quantity for fill in result.fills), Decimal("0"))
    return PerformanceMetrics(total_pnl, drawdown, turnover, inventory_rms, result.fees_paid)


def analyze_experiment(
    name: str,
    result: ReplayResult,
    *,
    side: Side,
    target_quantity: Decimal | int | float | str,
    benchmark_price: Decimal | int | float | str | None = None,
    market_events: Iterable[MarketEvent] = (),
    impact_horizon_ms: int = 1000,
) -> ExperimentAnalysis:
    """Create a named TCA/performance record from one replay run."""
    event_list = tuple(market_events)
    tca = compute_tca(
        result,
        side=side,
        target_quantity=target_quantity,
        benchmark_price=benchmark_price,
        market_events=event_list,
        impact_horizon_ms=impact_horizon_ms,
    )
    return ExperimentAnalysis(name, result, tca, compute_performance(result))


def write_experiment_report(
    experiments: Sequence[ExperimentAnalysis],
    output_dir: str | Path,
    *,
    assumptions: Sequence[str] = (),
    include_plots: bool = True,
) -> Path:
    """Write CSV/JSON outputs, a Markdown report, and optional PNG charts.

    Returns the path to ``research_report.md``. Chart generation requires the
    optional ``research`` dependency extra (Matplotlib).
    """
    if not experiments:
        raise ValueError("at least one experiment is required")
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    _write_csv(experiments, out / "summary.csv")
    document = {
        "schema_version": SCHEMA_VERSION,
        "kind": "experiment_comparison",
        "code": code_provenance(),
        "experiments": [_experiment_dict(item) for item in experiments],
    }
    (out / "results.json").write_text(
        json.dumps(document, indent=2),
        encoding="utf-8",
    )
    if include_plots:
        plot_experiments(experiments, out)
    report_path = out / "research_report.md"
    report_path.write_text(_markdown_report(experiments, assumptions), encoding="utf-8")
    return report_path


def plot_experiments(experiments: Sequence[ExperimentAnalysis], output_dir: str | Path) -> None:
    """Save PnL, drawdown, execution metrics, inventory, and price charts."""
    try:
        import matplotlib.pyplot as plt
    except ImportError as exc:
        raise RuntimeError(
            "plot generation requires Matplotlib; install `lob-lab[research]`"
        ) from exc
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    # Strip Matplotlib's version chunk from every chart: it rewrites committed
    # PNGs on a patch release while their pixels are unchanged.

    fig, ax = plt.subplots(figsize=(9, 4.8))
    for item in experiments:
        marks = item.result.equity_curve
        if marks:
            base = marks[0].equity
            ax.plot(
                [m.timestamp for m in marks],
                [float(m.equity - base) for m in marks],
                label=item.name,
            )
    ax.set_title("Cumulative mark-to-market PnL")
    ax.set_ylabel("PnL (price × quantity)")
    ax.legend()
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(out / "cumulative_pnl.png", dpi=150, metadata={"Software": None})
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(9, 4.8))
    for item in experiments:
        marks = _with_terminal_mark(item.result)
        if marks:
            base = marks[0].equity
            peak = marks[0].equity
            dd: list[float] = []
            for mark in marks:
                peak = max(peak, mark.equity)
                dd.append(float(peak - mark.equity))
            ax.plot([m.timestamp for m in marks], dd, label=item.name)
    ax.set_title("Drawdown")
    ax.set_ylabel("Peak-to-trough loss")
    ax.legend()
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(out / "drawdown.png", dpi=150, metadata={"Software": None})
    plt.close(fig)

    fig, axes = plt.subplots(3, 1, figsize=(9, 8), constrained_layout=True)
    names = [item.name for item in experiments]
    axes[0].bar(names, [float(item.tca.fill_rate) for item in experiments])
    axes[0].set_title("Target fill rate")
    axes[1].bar(names, [float(item.tca.slippage_bps or 0) for item in experiments])
    axes[1].set_title("Slippage vs displayed touch (bps)")
    axes[2].bar(names, [float(item.tca.turnover) for item in experiments])
    axes[2].set_title("Turnover")
    for axis in axes:
        axis.tick_params(axis="x", rotation=15)
    fig.savefig(out / "execution_metrics.png", dpi=150, metadata={"Software": None})
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(9, 4.8))
    for item in experiments:
        marks = item.result.equity_curve
        if marks:
            ax.step(
                [m.timestamp for m in marks],
                [float(m.inventory) for m in marks],
                where="post",
                label=item.name,
            )
    ax.set_title("Inventory over replay time")
    ax.set_ylabel("Inventory")
    ax.legend()
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(out / "inventory.png", dpi=150, metadata={"Software": None})
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(9, 4.8))
    names = [item.name for item in experiments]
    avgs = [
        math.nan if item.tca.average_fill_price is None else float(item.tca.average_fill_price)
        for item in experiments
    ]
    benches = [
        math.nan if item.tca.benchmark_price is None else float(item.tca.benchmark_price)
        for item in experiments
    ]
    x = list(range(len(names)))
    width = 0.38
    ax.bar([i - width / 2 for i in x], avgs, width=width, label="Average fill")
    ax.bar([i + width / 2 for i in x], benches, width=width, label="Benchmark mid")
    ax.set_xticks(x, names, rotation=15)
    ax.set_title("Execution price comparison")
    ax.legend()
    fig.tight_layout()
    fig.savefig(out / "execution_price.png", dpi=150, metadata={"Software": None})
    plt.close(fig)


def _initial_mid(result: ReplayResult) -> Decimal | None:
    for observation in result.observations:
        if observation.best_bid is not None and observation.best_ask is not None:
            return (observation.best_bid + observation.best_ask) / Decimal("2")
    return None


def _market_impact_proxy(
    fills: Sequence[ReplayFill],
    *,
    side: Side,
    events: Sequence[MarketEvent],
    horizon_ms: int,
) -> Decimal | None:
    if not fills or not events:
        return None
    sign = Decimal("1") if side is Side.BUY else Decimal("-1")
    numerator = Decimal("0")
    denominator = Decimal("0")
    ordered_quotes = sorted(
        (event for event in events if event.event_type is EventType.QUOTE),
        key=lambda event: event.timestamp,
    )
    for fill in fills:
        threshold = fill.timestamp + timedelta(milliseconds=horizon_ms)
        future = next((event for event in ordered_quotes if event.timestamp >= threshold), None)
        start = fill.decision_midprice or fill.reference_price
        if future is None or future.bid_price is None or future.ask_price is None or start <= 0:
            continue
        post = (future.bid_price + future.ask_price) / Decimal("2")
        numerator += sign * (post - start) * fill.quantity
        denominator += start * fill.quantity
    return numerator / denominator * Decimal("10000") if denominator else None


def _with_terminal_mark(result: ReplayResult) -> list[EquityMark]:
    marks = list(result.equity_curve)
    if result.final_midprice is not None:
        if marks:
            timestamp = marks[-1].timestamp
        else:
            timestamp = result.orders[-1].final_time if result.orders else None
        if timestamp is not None:
            equity = result.final_cash + result.final_inventory * result.final_midprice
            terminal = EquityMark(
                timestamp,
                result.final_cash,
                result.final_inventory,
                result.final_midprice,
                equity,
            )
            if not marks or marks[-1] != terminal:
                marks.append(terminal)
    return marks


def _write_csv(experiments: Sequence[ExperimentAnalysis], path: Path) -> None:
    fields = (
        "strategy",
        "target_quantity",
        "filled_quantity",
        "fill_rate",
        "average_fill_price",
        "benchmark_price",
        "implementation_shortfall",
        "implementation_shortfall_bps",
        "slippage_bps",
        "market_impact_proxy_bps",
        "turnover",
        "fees",
        "total_pnl",
        "max_drawdown",
        "inventory_risk_rms",
    )
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for item in experiments:
            row = {
                "strategy": item.name,
                **{key: _string(getattr(item.tca, key)) for key in fields[1:12]},
                **{key: _string(getattr(item.performance, key)) for key in fields[12:]},
            }
            writer.writerow(row)


def _experiment_dict(item: ExperimentAnalysis) -> dict[str, object]:
    return {
        "name": item.name,
        "tca": {key: _string(value) for key, value in asdict(item.tca).items()},
        "performance": {key: _string(value) for key, value in asdict(item.performance).items()},
        "fills": [
            {
                "order_id": fill.order_id,
                "timestamp": fill.timestamp.isoformat(),
                "side": fill.side.value,
                "price": str(fill.price),
                "quantity": str(fill.quantity),
                "fee": str(fill.fee),
                "maker": fill.maker,
                "reference_price": str(fill.reference_price),
                "decision_midprice": _string(fill.decision_midprice),
            }
            for fill in item.result.fills
        ],
    }


def _string(value: object) -> str | None:
    return None if value is None else str(value)


def _markdown_report(experiments: Sequence[ExperimentAnalysis], assumptions: Sequence[str]) -> str:
    lines = [
        "# Execution research report",
        "",
        "This report describes simulator output; it is not evidence of a tradable edge "
        "or future profitability.",
        "",
        "| Strategy | Filled / target | Fill rate | Avg fill | IS (bps) | Slippage (bps) "
        "| Impact proxy (bps) | Turnover | Fees | PnL | Max drawdown |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for item in experiments:
        tca, perf = item.tca, item.performance
        lines.append(
            f"| {item.name} | {tca.filled_quantity} / {tca.target_quantity} | "
            f"{tca.fill_rate:.2%} | "
            f"{_string(tca.average_fill_price) or 'n/a'} | "
            f"{_string(tca.implementation_shortfall_bps) or 'n/a'} | "
            f"{_string(tca.slippage_bps) or 'n/a'} | "
            f"{_string(tca.market_impact_proxy_bps) or 'n/a'} | "
            f"{tca.turnover} | {tca.fees} | {perf.total_pnl} | {perf.max_drawdown} |"
        )
    lines.extend(
        [
            "",
            "## Code provenance",
            "",
            f"Generated by `{code_label()}`. The `code` block in `results.json` records "
            "the package version, Python version, and platform that produced these "
            "numbers, plus the commit when `LOB_LAB_COMMIT` is set.",
            "",
            "## Assumptions",
            "",
        ]
    )
    lines.extend(f"- {assumption}" for assumption in assumptions)
    lines.extend(
        [
            "",
            "## Interpretation limits",
            "",
            "- Synthetic prices, spreads, sizes, and trades are not calibrated to a venue.",
            "- Touch-only aggressive fills and displayed-size queue estimates simplify "
            "real execution.",
            "- Fees, latency, and slippage are configuration assumptions, not broker quotes.",
            "- The impact proxy uses future quotes only for ex-post analysis and is not an "
            "agent input.",
            "- Parameters were not tuned on an independent out-of-sample dataset.",
            "",
            "Charts and machine-readable outputs are saved alongside this report.",
            "",
        ]
    )
    return "\n".join(lines)
