"""Tests for the capacity sweep's break-even bracketing and report shape."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from lob_lab import capacity as capacity_module
from lob_lab.capacity import (
    BreakEven,
    CapacityPoint,
    CapacityStudy,
    break_even_for,
    markdown_report,
    run_capacity_study,
)
from lob_lab.uncertainty import ShortfallInterval
from lob_lab.walkforward import (
    Segment,
    Side,
    StrategyFamily,
    WalkForwardConfig,
    WalkForwardSplit,
)

D = Decimal


def interval(point: str, low: str, high: str) -> ShortfallInterval:
    return ShortfallInterval(
        point=D(point),
        low=D(low),
        high=D(high),
        confidence=D("0.95"),
        resamples=100,
        block_size=1,
        seed=1,
        standard_error=D("1"),
        runs=3,
        effective_runs=3,
    )


def point(size: str, low: str, strategy: str = "TWAP") -> CapacityPoint:
    return CapacityPoint(
        size=D(size),
        strategy=strategy,
        selected=(("slices", "5"),),
        validation_score=D("7"),
        test_interval=interval(low, low, str(D(low) + 2)),
        fill_rate=D("0.8"),
        fees=D("1"),
        total_pnl=D("2"),
    )


def test_break_even_brackets_the_first_crossing() -> None:
    points = [point("20", "5"), point("40", "12"), point("60", "16")]
    bracket = break_even_for(points, D("15"))[0]
    assert bracket.below_size == D("40")
    assert bracket.above_size == D("60")


def test_break_even_handles_no_crossing_and_an_early_crossing() -> None:
    never = break_even_for([point("20", "5"), point("40", "6")], D("15"))[0]
    assert never.below_size == D("40")
    assert never.above_size is None
    early = break_even_for([point("20", "20"), point("40", "22")], D("15"))[0]
    assert early.below_size is None
    assert early.above_size == D("20")


def test_break_even_ignores_missing_intervals_and_sorts_by_size() -> None:
    missing = CapacityPoint(
        size=D("30"),
        strategy="TWAP",
        selected=(("slices", "5"),),
        validation_score=None,
        test_interval=None,
        fill_rate=D("0.5"),
        fees=D("0"),
        total_pnl=D("0"),
    )
    bracket = break_even_for(
        [point("60", "16"), missing, point("40", "12")], D("15")
    )[0]
    assert bracket.below_size == D("40")
    assert bracket.above_size == D("60")


def study() -> CapacityStudy:
    split = WalkForwardSplit(
        train=Segment(datetime(2026, 1, 2, tzinfo=UTC), datetime(2026, 1, 2, 0, 10, tzinfo=UTC)),
        validation=Segment(
            datetime(2026, 1, 2, 0, 10, tzinfo=UTC),
            datetime(2026, 1, 2, 0, 20, tzinfo=UTC),
        ),
        test=Segment(
            datetime(2026, 1, 2, 0, 20, tzinfo=UTC),
            datetime(2026, 1, 2, 0, 30, tzinfo=UTC),
        ),
    )
    config = WalkForwardConfig(
        split=split,
        side=Side.SELL,
        target_quantity=D("20"),
        seeds=(7, 11),
        data_source="capacity test stream",
    )
    points = (point("20", "5"), point("40", "12"), point("60", "16"))
    return CapacityStudy(
        config=config,
        sizes=(D("20"), D("40"), D("60")),
        reference_size=D("20"),
        threshold_bps=D("15"),
        points=points,
        break_even=break_even_for(points, D("15")),
        notes=("test note",),
    )


def test_run_capacity_study_freezes_the_reference_selection(monkeypatch) -> None:
    start = datetime(2026, 1, 2, 9, 30, tzinfo=UTC)
    split = WalkForwardSplit(
        train=Segment(start, start + timedelta(seconds=30)),
        validation=Segment(
            start + timedelta(seconds=30), start + timedelta(seconds=60)
        ),
        test=Segment(start + timedelta(seconds=60), start + timedelta(seconds=90)),
    )
    config = WalkForwardConfig(
        split=split,
        side=Side.SELL,
        target_quantity=D("20"),
        seeds=(7,),
        data_source="fake stream",
    )

    def fake_run(config, families, source):
        return SimpleNamespace(
            selections=[
                SimpleNamespace(
                    strategy="TWAP",
                    selected=(("slices", "20"),),
                    selected_score=D("1"),
                )
            ],
            test_runs=[
                SimpleNamespace(
                    strategy="TWAP",
                    market_impact_proxy_bps=D("1"),
                    fill_rate=D("0.5"),
                    fees=D("1"),
                    total_pnl=D("2"),
                )
            ],
            test_interval_for=lambda strategy: None,
        )

    monkeypatch.setattr(capacity_module, "run_walk_forward", fake_run)
    seen: list[tuple[Decimal, dict[str, tuple[tuple[str, str], ...]]]] = []

    def families_for_size(size, frozen):
        seen.append((size, dict(frozen)))
        sets = (
            ({"slices": "20"},)
            if frozen
            else ({"slices": "5"}, {"slices": "20"})
        )
        return (StrategyFamily(name="TWAP", factory=lambda *a: None, parameter_sets=sets),)

    study = run_capacity_study(config, [20, 40, 60], families_for_size, lambda seed: [])

    assert seen[0] == (D("20"), {})
    assert all(frozen == {"TWAP": (("slices", "20"),)} for _, frozen in seen[1:])
    assert [size for size, _ in seen] == [D("20"), D("40"), D("60")]
    assert study.reference_size == D("20")
    assert [point.size for point in study.points] == [D("20"), D("40"), D("60")]


def test_committed_curve_freezes_one_configuration_per_strategy() -> None:
    path = Path(__file__).resolve().parents[1] / "reports/capacity/capacity.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["reference_size"] == document["sizes"][0]
    assert document["split"]["train"]["start"]
    assert document["assumptions"]["impact_horizon_ms"] > 0
    by_strategy: dict[str, list[dict[str, object]]] = {}
    for item in document["points"]:
        by_strategy.setdefault(item["strategy"], []).append(item)
    for points in by_strategy.values():
        parameters = {
            tuple(sorted(item["selected_parameters"].items())) for item in points
        }
        assert len(parameters) == 1
        scores = [D(item["test_interval"]["point"]) for item in points]
        assert scores == sorted(scores)


def test_study_document_and_markdown_are_self_describing() -> None:
    document = study().to_dict()
    assert document["kind"] == "capacity_study"
    assert document["side"] == "sell"
    assert document["threshold_bps"] == "15"
    assert document["reference_size"] == "20"
    assert document["points"][0]["market_impact_proxy_bps"] is None
    report = markdown_report(study())
    assert "Capacity and size-sensitivity study" in report
    assert "between 40 and 60" in report
    assert "test note" in report


def test_break_even_serializes_null_brackets() -> None:
    bracket = BreakEven(
        strategy="TWAP", threshold_bps=D("15"), below_size=D("40"), above_size=None
    )
    assert bracket.to_dict()["above_size"] is None
    assert bracket.to_dict()["below_size"] == "40"