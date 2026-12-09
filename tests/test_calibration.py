"""Tests for the seeded interval calibration study."""

import random
from decimal import Decimal

from lob_lab.calibration import (
    CalibrationStudy,
    ar1_costs,
    block_rule_cells,
    coverage_row,
    markdown_report,
)
from lob_lab.uncertainty import FillContribution, RunShortfall

D = Decimal


def run(costs: list[Decimal]) -> RunShortfall:
    return RunShortfall(
        fills=tuple(FillContribution(cost) for cost in costs),
        fixed_cost=D("0"),
        denominator=D("1000"),
    )


def test_ar1_costs_are_deterministic_and_rounded() -> None:
    first = ar1_costs(random.Random(7), 10, 0.6)
    second = ar1_costs(random.Random(7), 10, 0.6)
    assert first == second
    assert len(first) == 10
    assert all(isinstance(value, Decimal) for value in first)


def test_coverage_row_is_deterministic_and_bounded() -> None:
    kwargs = dict(
        phi=0.3, fills=5, runs=2, trials=20, resamples=50, seed=20260102
    )
    first = coverage_row(**kwargs)
    second = coverage_row(**kwargs)
    assert first == second
    assert D("0") <= first.coverage <= D("1")
    assert first.mean_width_bps > 0
    assert first.to_dict()["fills"] == 5


def test_block_rule_cells_measure_each_setting() -> None:
    rng = random.Random(11)
    groups = [
        [run(ar1_costs(rng, 20, 0.7)) for _ in range(2)],
        [run(ar1_costs(rng, 20, 0.7)) for _ in range(2)],
    ]
    cells = block_rule_cells(
        groups,
        thresholds=(D("0.2"), D("0.8")),
        scales=(1, 2),
        resamples=50,
    )
    assert len(cells) == 4
    assert {cell.block_scale for cell in cells} == {1, 2}
    assert all(cell.mean_width_bps > 0 for cell in cells)


def test_markdown_names_the_worst_coverage_cell() -> None:
    rows = (
        coverage_row(
            phi=0.0, fills=20, runs=2, trials=20, resamples=50, seed=1
        ),
        coverage_row(
            phi=0.9, fills=20, runs=2, trials=20, resamples=50, seed=2
        ),
    )
    study = CalibrationStudy(
        coverage=rows,
        cells=block_rule_cells(
            [[run(ar1_costs(random.Random(3), 20, 0.6))]],
            thresholds=(D("0.4"),),
            scales=(1,),
            resamples=50,
        ),
        source="test fixture",
        trials=20,
        resamples=50,
    )
    report = markdown_report(study)
    assert "## Coverage" in report
    assert "phi=0.9" in report
    assert "block-rule sensitivity" in report.lower()
    assert study.to_dict()["kind"] == "uncertainty_calibration"