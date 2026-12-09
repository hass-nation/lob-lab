"""Tests for transaction-cost and performance reporting."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from lob_lab import (
    EventType,
    MarketEvent,
    Order,
    OrderType,
    ReplayConfig,
    ReplaySimulator,
    Side,
    analyze_experiment,
    compute_performance,
    compute_tca,
    write_experiment_report,
)
from lob_lab.report_schema import SCHEMA_VERSION

D = Decimal
T0 = datetime(2026, 1, 2, 9, 30, tzinfo=UTC)


def quote(ms, bid, ask, size="10"):
    return MarketEvent(
        T0 + timedelta(milliseconds=ms),
        "X",
        EventType.QUOTE,
        bid_price=D(bid),
        ask_price=D(ask),
        bid_quantity=D(size),
        ask_quantity=D(size),
    )


class BuyOnce:
    def on_event(self, event, context):
        if context.observations_seen == 1:
            return [Order("buy", "agent", Side.BUY, 1, OrderType.MARKET)]
        return ()


def sample_result():
    events = [quote(0, "99", "101"), quote(1000, "101", "103")]
    result = ReplaySimulator(ReplayConfig(taker_fee_bps=2)).run(events, BuyOnce())
    return result, events


def test_tca_reports_fill_rate_turnover_fees_and_shortfall():
    result, events = sample_result()
    tca = compute_tca(result, side=Side.BUY, target_quantity=2, market_events=events)
    assert tca.filled_quantity == D("1")
    assert tca.fill_rate == D("0.5")
    assert tca.average_fill_price == D("101")
    assert tca.turnover == D("101")
    assert tca.fees == D("0.0202")
    assert tca.implementation_shortfall == D("3.0202")
    assert tca.implementation_shortfall_bps == D("151.01")


def test_tca_market_impact_proxy_uses_post_fill_quote_for_ex_post_measure():
    result, events = sample_result()
    tca = compute_tca(
        result,
        side=Side.BUY,
        target_quantity=1,
        market_events=events,
        impact_horizon_ms=1000,
    )
    assert tca.market_impact_proxy_bps == D("200")


def test_tca_slippage_is_signed_against_displayed_touch():
    result, _ = sample_result()
    tca = compute_tca(result, side=Side.BUY, target_quantity=1)
    assert tca.slippage_bps == 0


def test_tca_no_fills_has_zero_fill_rate_and_missing_average():
    result, _ = sample_result()
    tca = compute_tca(result, side=Side.SELL, target_quantity=1)
    assert tca.filled_quantity == 0
    assert tca.fill_rate == 0
    assert tca.average_fill_price is None
    assert tca.slippage_bps is None


def test_performance_reports_equity_pnl_and_drawdown():
    result, _ = sample_result()
    metrics = compute_performance(result)
    assert metrics.total_pnl == D("0.9798")
    assert metrics.max_drawdown == D("1.0202")
    assert metrics.turnover == D("101")
    assert metrics.fees_paid == D("0.0202")


def test_tca_rejects_non_positive_target_and_negative_horizon():
    result, _ = sample_result()
    with pytest.raises(ValueError):
        compute_tca(result, side=Side.BUY, target_quantity=0)
    with pytest.raises(ValueError):
        compute_tca(result, side=Side.BUY, target_quantity=1, impact_horizon_ms=-1)


def test_report_writes_csv_json_and_markdown(tmp_path):
    result, events = sample_result()
    analysis = analyze_experiment(
        "baseline", result, side=Side.BUY, target_quantity=2, market_events=events
    )
    path = write_experiment_report(
        [analysis], tmp_path, assumptions=("seed=1",), include_plots=False
    )
    assert path.name == "research_report.md"
    assert (tmp_path / "summary.csv").exists()
    data = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert data["schema_version"] == SCHEMA_VERSION
    assert data["code"]["package"] == "lob-lab"
    assert data["experiments"][0]["name"] == "baseline"
    report = path.read_text(encoding="utf-8")
    assert "Fill rate" in report
    assert "## Code provenance" in report
    assert "seed=1" in report
    assert "not evidence of a tradable edge" in report


def test_empty_report_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="at least one"):
        write_experiment_report([], tmp_path)


def test_empty_experiment_name_is_rejected():
    result, events = sample_result()
    with pytest.raises(ValueError, match="experiment name"):
        analyze_experiment(
            "  ", result, side=Side.BUY, target_quantity=1, market_events=events
        )


def test_plotting_requires_optional_matplotlib_when_missing(monkeypatch, tmp_path):
    import builtins

    result, events = sample_result()
    analysis = analyze_experiment(
        "baseline", result, side=Side.BUY, target_quantity=1, market_events=events
    )
    original_import = builtins.__import__

    def without_matplotlib(name, *args, **kwargs):
        if name.startswith("matplotlib"):
            raise ImportError("not installed")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_matplotlib)
    from lob_lab.analytics import plot_experiments

    with pytest.raises(RuntimeError, match="Matplotlib"):
        plot_experiments([analysis], tmp_path)


def test_plot_report_writes_all_required_pngs(tmp_path):
    pytest.importorskip("matplotlib")
    result, events = sample_result()
    analysis = analyze_experiment(
        "baseline", result, side=Side.BUY, target_quantity=1, market_events=events
    )
    write_experiment_report([analysis], tmp_path)
    assert {
        "cumulative_pnl.png",
        "drawdown.png",
        "execution_metrics.png",
        "inventory.png",
        "execution_price.png",
    }.issubset({path.name for path in tmp_path.iterdir()})
