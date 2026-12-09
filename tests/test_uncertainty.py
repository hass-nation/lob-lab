"""Tests for the shortfall bootstrap behind report uncertainty."""

import random
from decimal import Decimal

import pytest

from lob_lab.uncertainty import (
    BOOTSTRAP_SEED,
    RESAMPLES,
    FillContribution,
    RunShortfall,
    _student_t_critical,
    bootstrap_shortfall_interval,
    family_wise_lower_bound,
    intervals_overlap,
    point_shortfall_bps,
)

D = Decimal


def run(
    costs: list[str],
    *,
    fixed: str = "0",
    denominator: str = "1000",
) -> RunShortfall:
    """Build one run with the given per-fill costs and a fixed denominator."""
    return RunShortfall(
        fills=tuple(FillContribution(D(cost)) for cost in costs),
        fixed_cost=D(fixed),
        denominator=D(denominator),
    )


def test_point_is_the_mean_per_run_shortfall() -> None:
    first = run(["1", "-2", "0.5"])  # -0.5 / 1000 * 10000 = -5 bps
    second = run(["0.25", "0.25"])  # +0.5 / 1000 * 10000 = +5 bps
    assert point_shortfall_bps([first, second]) == D("0")
    assert point_shortfall_bps([first]) == D("-5")
    assert point_shortfall_bps([]) is None


def test_fixed_unfilled_term_is_held_constant() -> None:
    with_no_fills = run([], fixed="2")
    assert point_shortfall_bps([with_no_fills]) == D("20")
    interval = bootstrap_shortfall_interval([with_no_fills], resamples=50)
    assert interval is not None
    assert interval.low == interval.high == interval.point == D("20")


def test_interval_is_ordered_metadata_complete_and_reproducible() -> None:
    runs = [run(["1", "-2", "0.5", "0.25", "-0.75"]), run(["-1", "1", "0.5"])]
    first = bootstrap_shortfall_interval(runs, resamples=200)
    second = bootstrap_shortfall_interval(runs, resamples=200)
    assert first is not None and second is not None
    assert first == second
    assert first.low <= first.high
    assert first.point == point_shortfall_bps(runs)
    assert first.confidence == D("0.95")
    assert first.resamples == 200
    assert first.block_size >= 1
    assert first.seed == 20260101
    assert first.method == "moving-block bootstrap standard-error interval"
    assert first.to_dict()["low"] == str(first.low)


def test_small_degrees_of_freedom_use_exact_t_values() -> None:
    assert _student_t_critical(D("0.95"), 1) == D("12.706")
    assert _student_t_critical(D("0.95"), 10) == D("2.228")


def test_zero_denominator_or_empty_runs_return_none() -> None:
    assert bootstrap_shortfall_interval([]) is None
    assert bootstrap_shortfall_interval([run(["1"], denominator="0")]) is None


def test_invalid_bootstrap_parameters_are_rejected() -> None:
    with pytest.raises(ValueError, match="resamples"):
        bootstrap_shortfall_interval([run(["1"])], resamples=0)
    with pytest.raises(ValueError, match="confidence"):
        bootstrap_shortfall_interval([run(["1"])], confidence=D("1"))


def test_overlap_requires_both_intervals() -> None:
    first = bootstrap_shortfall_interval([run(["1", "1"])], resamples=50)
    second = bootstrap_shortfall_interval([run(["1", "1"])], resamples=50)
    assert first is not None and second is not None
    assert intervals_overlap(first, second) is True
    assert intervals_overlap(first, None) is None


def test_serially_dependent_fills_are_resampled_in_blocks() -> None:
    rng = random.Random(99)
    values: list[str] = []
    previous = 0.0
    for _ in range(60):
        previous = 0.8 * previous + rng.gauss(0.0, 0.2)
        values.append(str(round(previous, 6)))
    runs = [run(values[:10]), run(values[10:30]), run(values[30:])]
    interval = bootstrap_shortfall_interval(runs, resamples=100)
    assert interval is not None
    assert interval.block_size == 6  # largest ceil(sqrt(n)) across the runs


def test_seeded_iid_coverage_is_within_tolerance() -> None:
    """A 95% interval should cover a known i.i.d. mean near its nominal rate."""
    assert RESAMPLES == 2000
    assert BOOTSTRAP_SEED == 20260101
    rng = random.Random(24680)
    covered = 0
    trials = 200
    for _ in range(trials):
        runs = [
            run([str(round(rng.gauss(0.0, 1.0), 6)) for _ in range(20)])
            for _ in range(3)
        ]
        interval = bootstrap_shortfall_interval(runs, resamples=300)
        assert interval is not None
        covered += interval.low <= D("0") <= interval.high
    rate = covered / trials
    assert 0.91 <= rate <= 0.98


def test_identical_runs_collapse_to_one_effective_path() -> None:
    """Three seeds with the same fills are one path, not three independent ones."""
    costs = ["1", "-2", "0.5", "0.25", "-0.75"]
    one = bootstrap_shortfall_interval([run(costs)], resamples=200)
    three = bootstrap_shortfall_interval(
        [run(costs), run(costs), run(costs)], resamples=200
    )
    assert one is not None and three is not None
    assert three.runs == 3
    assert three.effective_runs == 1
    assert three.seed_sd_bps is None
    assert three.low == one.low
    assert three.high == one.high
    assert three.standard_error == one.standard_error
    assert three.block_size == one.block_size


def test_distinct_runs_report_effective_paths_and_seed_spread() -> None:
    runs = [run(["1", "-2"]), run(["-1", "0.5"]), run(["2", "0.25"])]
    interval = bootstrap_shortfall_interval(runs, resamples=200)
    assert interval is not None
    assert interval.runs == 3
    assert interval.effective_runs == 3
    assert interval.seed_sd_bps is not None
    assert interval.seed_sd_bps > 0


def test_block_rule_overrides_are_honoured() -> None:
    rng = random.Random(99)
    values: list[str] = []
    previous = 0.0
    for _ in range(60):
        previous = 0.8 * previous + rng.gauss(0.0, 0.2)
        values.append(str(round(previous, 6)))
    runs = [run(values[:10]), run(values[10:30]), run(values[30:])]
    plain = bootstrap_shortfall_interval(runs, resamples=100)
    iid = bootstrap_shortfall_interval(
        runs, resamples=100, dependence_threshold=1.0
    )
    doubled = bootstrap_shortfall_interval(runs, resamples=100, block_scale=2)
    assert plain is not None and iid is not None and doubled is not None
    assert plain.block_size == 6
    assert iid.block_size == 1
    assert doubled.block_size == 12
    with pytest.raises(ValueError, match="dependence_threshold"):
        bootstrap_shortfall_interval(runs, dependence_threshold=1.5)
    with pytest.raises(ValueError, match="block_scale"):
        bootstrap_shortfall_interval(runs, block_scale=0)


def interval(point: str, low: str, high: str, error: str):
    """Build an interval directly for family-wise bound tests."""
    from lob_lab.uncertainty import ShortfallInterval

    return ShortfallInterval(
        point=D(point),
        low=D(low),
        high=D(high),
        confidence=D("0.95"),
        resamples=100,
        block_size=1,
        seed=1,
        standard_error=D(error),
        runs=3,
        effective_runs=3,
    )


def test_family_wise_bound_accounts_for_the_number_of_comparisons() -> None:
    selected = interval("10", "9", "11", "0.5")
    near = (D("11"), interval("11", "10", "12", "0.5"))
    bound, comparisons = family_wise_lower_bound(
        D("10"), selected, [near], higher_is_better=False
    )
    assert comparisons == 1
    assert bound is not None and bound < 0
    two_comparisons, count = family_wise_lower_bound(
        D("10"),
        selected,
        [near, (D("14"), interval("14", "13", "15", "0.5"))],
        higher_is_better=False,
    )
    assert count == 2
    assert two_comparisons is not None
    assert two_comparisons < bound


def test_family_wise_bound_is_positive_for_a_clear_winner() -> None:
    selected = interval("10", "9", "11", "0.2")
    bound, comparisons = family_wise_lower_bound(
        D("10"),
        selected,
        [(D("14"), interval("14", "13", "15", "0.2"))],
        higher_is_better=False,
    )
    assert comparisons == 1
    assert bound is not None and bound > 0
    higher, _ = family_wise_lower_bound(
        D("14"),
        interval("14", "13", "15", "0.2"),
        [(D("10"), selected)],
        higher_is_better=True,
    )
    assert higher is not None and higher > 0


def test_family_wise_bound_needs_scores_and_intervals() -> None:
    selected = interval("10", "9", "11", "0.5")
    assert family_wise_lower_bound(None, selected, [], higher_is_better=False) == (
        None,
        None,
    )
    assert family_wise_lower_bound(D("10"), None, [], higher_is_better=False) == (
        None,
        None,
    )
    assert family_wise_lower_bound(
        D("10"), selected, [(None, None)], higher_is_better=False
    ) == (None, None)
