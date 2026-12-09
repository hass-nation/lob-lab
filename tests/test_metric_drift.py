"""Tests for the published-number drift gate."""

from __future__ import annotations

import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from lob_lab._metric_drift import (
    BASELINE_PATH,
    TOLERANCES,
    Baseline,
    BaselineError,
    Metric,
    ReportError,
    Tolerance,
    accept_metrics,
    collect_metrics,
    compare_metrics,
    extract_metrics,
    load_baseline,
    save_baseline,
)

ROOT = Path(__file__).resolve().parent.parent
WALK_FORWARD = "reports/walk_forward/walk_forward.json"
CAPACITY = "reports/capacity/capacity.json"


def metric(metric_id: str, value: str, tolerance: str = "shortfall_bps") -> Metric:
    return Metric(metric_id, value, tolerance)


def baseline(*metrics: Metric, tolerances=None) -> Baseline:
    return Baseline(
        tolerances or TOLERANCES,
        {item.metric_id: item for item in metrics},
        (),
    )


def walk_forward_document(
    *,
    lower_bound: str = "0.1",
    score: str = "6.0",
    parameters: dict[str, str] | None = None,
) -> dict:
    """Minimal walk-forward document with one strategy and one test mean."""
    return {
        "kind": "walk_forward_evaluation",
        "selection_metric": "implementation_shortfall_bps",
        "strategies": [
            {
                "name": "TWAP",
                "selected_parameters": parameters or {"slices": "5"},
                "validation_score": score,
                "winner_margin": "0.5",
                "winner_margin_lower_bound": lower_bound,
                "intervals_overlap": True,
                "test_shortfall_interval": {
                    "point": "6.0",
                    "low": "4.0",
                    "high": "8.0",
                    "effective_runs": 3,
                },
            }
        ],
        "results": {
            "test": [
                {
                    "strategy": "TWAP",
                    "mean": {
                        "implementation_shortfall_bps": "6.0",
                        "fill_rate": "0.9",
                        "total_pnl": "1.0",
                        "max_drawdown": "2.0",
                        "fees": "0.4",
                        "inventory_risk_rms": "13.0",
                    },
                }
            ]
        },
    }


def capacity_document(*, above: str | None = "80") -> dict:
    """Minimal capacity document with one point and one break-even bracket."""
    return {
        "kind": "capacity_study",
        "selection_metric": "implementation_shortfall_bps",
        "threshold_bps": "15",
        "reference_size": "20",
        "points": [
            {
                "size": "20",
                "strategy": "TWAP",
                "selected_parameters": {"slices": "20"},
                "validation_score": "6.0",
                "test_interval": {
                    "point": "14.0",
                    "low": "11.0",
                    "high": "18.0",
                    "effective_runs": 3,
                },
                "fill_rate": "0.9",
                "fees": "0.4",
                "total_pnl": "1.0",
                "market_impact_proxy_bps": "0.5",
            }
        ],
        "break_even": [
            {
                "strategy": "TWAP",
                "below_size": "60",
                "above_size": above,
            }
        ],
    }


def test_committed_reports_and_baseline_gate_the_same_key_set() -> None:
    metrics = collect_metrics(ROOT)
    by_id = {item.metric_id: item for item in metrics}
    assert len(metrics) > 400
    saved = load_baseline(ROOT / BASELINE_PATH)
    assert set(by_id) == set(saved.metrics)
    assert {item.tolerance for item in metrics} <= set(saved.tolerances)


def test_an_ungated_report_is_an_error(tmp_path: Path) -> None:
    extra = tmp_path / "reports" / "extra" / "new.json"
    extra.parent.mkdir(parents=True)
    extra.write_text('{"kind": "unknown"}', encoding="utf-8")
    with pytest.raises(ReportError, match="not covered"):
        collect_metrics(tmp_path)


def test_a_report_with_the_wrong_kind_is_an_error() -> None:
    document = walk_forward_document()
    document["kind"] = "capacity_study"
    with pytest.raises(ReportError, match="expected kind"):
        extract_metrics(WALK_FORWARD, document)


def test_absolute_tolerance_is_two_sided_and_inclusive() -> None:
    tolerance = Tolerance("absolute", Decimal("1.0"))
    assert tolerance.allows("10", "11")
    assert tolerance.allows("10", "9")
    assert not tolerance.allows("10", "11.01")
    assert not tolerance.allows("10", "8.99")


def test_relative_tolerance_uses_the_baseline_value() -> None:
    tolerance = Tolerance("relative", Decimal("0.05"))
    assert tolerance.allows("100", "105")
    assert not tolerance.allows("100", "105.1")
    assert tolerance.allows("0", "0")
    assert not tolerance.allows("0", "0.1")


def test_exact_tolerance_compares_numbers_by_value() -> None:
    tolerance = Tolerance("exact")
    assert tolerance.allows("6.90", "6.9")
    assert not tolerance.allows("6.9", "6.91")
    assert tolerance.allows("resolved", "resolved")
    assert not tolerance.allows("resolved", "not resolved")


def test_values_inside_tolerance_are_not_drift() -> None:
    saved = baseline(metric("a", "10"))
    assert compare_metrics(saved, [metric("a", "10.9")]) == []


def test_moved_new_and_removed_metrics_are_drift() -> None:
    saved = baseline(metric("a", "10"), metric("b", "1"))
    drifts = compare_metrics(saved, [metric("a", "12"), metric("c", "3")])
    assert [(item.metric_id, item.kind) for item in drifts] == [
        ("a", "moved"),
        ("b", "removed"),
        ("c", "new"),
    ]
    assert "delta +2.000000" in drifts[0].render()
    assert drifts[1].render().startswith("- b:")
    assert drifts[2].render().startswith("+ c:")


def test_verdict_flip_is_caught_even_when_the_number_stays_in_tolerance() -> None:
    before = extract_metrics(WALK_FORWARD, walk_forward_document(lower_bound="0.1"))
    after = extract_metrics(WALK_FORWARD, walk_forward_document(lower_bound="-0.1"))
    saved = Baseline(TOLERANCES, {item.metric_id: item for item in before}, ())
    drifts = compare_metrics(saved, after)
    assert [
        item.metric_id.rsplit("#", 1)[1] for item in drifts
    ] == ["strategies[TWAP].winner_margin_verdict"]
    assert drifts[0].before == "resolved"
    assert drifts[0].after == "not resolved"


def test_pnl_and_selected_parameters_are_gated() -> None:
    before = extract_metrics(WALK_FORWARD, walk_forward_document())
    changed = walk_forward_document(parameters={"slices": "999"})
    changed["results"]["test"][0]["mean"]["total_pnl"] = "-999"
    after = extract_metrics(WALK_FORWARD, changed)
    saved = Baseline(TOLERANCES, {item.metric_id: item for item in before}, ())
    drifts = compare_metrics(saved, after)
    assert {item.metric_id.rsplit("#", 1)[1] for item in drifts} == {
        "results.test[TWAP].total_pnl",
        "strategies[TWAP].selected_parameters",
    }


def test_break_even_bracket_is_an_exact_metric() -> None:
    before = extract_metrics(CAPACITY, capacity_document(above="80"))
    after = extract_metrics(CAPACITY, capacity_document(above=None))
    saved = Baseline(TOLERANCES, {item.metric_id: item for item in before}, ())
    drifts = compare_metrics(saved, after)
    assert [item.metric_id.rsplit("#", 1)[1] for item in drifts] == [
        "break_even[TWAP].above_size"
    ]
    assert drifts[0].before == "80"
    assert drifts[0].after == "none"


def test_accepting_a_drift_updates_only_that_metric_and_records_history() -> None:
    saved = baseline(metric("a", "10"), metric("b", "1"))
    updated = accept_metrics(
        saved,
        [metric("a", "10.5"), metric("b", "2.5")],
        "fee assumption changed",
        "2026-12-09",
    )
    assert updated.metrics["a"].value == "10"
    assert updated.metrics["b"].value == "2.5"
    assert updated.history[-1]["reason"] == "fee assumption changed"
    assert compare_metrics(updated, [metric("a", "10.5"), metric("b", "2.5")]) == []


def test_accepting_new_and_removed_metrics_updates_the_key_set() -> None:
    saved = baseline(metric("a", "10"))
    updated = accept_metrics(
        saved,
        [metric("b", "2")],
        "new report key",
        "2026-12-09",
    )
    assert set(updated.metrics) == {"b"}
    changes = updated.history[-1]["changes"]
    assert [item["kind"] for item in changes] == ["removed", "new"]


def test_initial_acceptance_creates_a_baseline_and_history() -> None:
    updated = accept_metrics(None, [metric("a", "10")], "initial", "2026-12-09")
    assert updated.metrics["a"].value == "10"
    assert updated.history[0]["initial"] is True
    assert updated.history[0]["metrics"] == 1


def test_acceptance_requires_a_reason() -> None:
    with pytest.raises(BaselineError, match="reason"):
        accept_metrics(None, [metric("a", "10")], "  ", "2026-12-09")


def test_baseline_round_trips_through_disk(tmp_path: Path) -> None:
    updated = accept_metrics(
        None,
        [
            metric(f"{WALK_FORWARD}#alpha", "10"),
            metric(f"{WALK_FORWARD}#beta", "0.9", "fill_rate"),
        ],
        "initial",
        "2026-12-09",
    )
    path = tmp_path / "baseline.json"
    save_baseline(path, updated)
    loaded = load_baseline(path)
    assert loaded.metrics == updated.metrics
    assert loaded.tolerances["shortfall_bps"].kind == "absolute"
    assert loaded.history == updated.history


def test_missing_baseline_names_the_accept_command(tmp_path: Path) -> None:
    with pytest.raises(BaselineError, match="--accept"):
        load_baseline(tmp_path / "missing.json")


def test_changing_a_tolerance_profile_in_code_is_an_error() -> None:
    saved = baseline(metric("a", "10"))
    with pytest.raises(BaselineError, match="tolerance profile"):
        compare_metrics(saved, [metric("a", "10", "exact")])


def test_baseline_must_only_name_gated_reports(tmp_path: Path) -> None:
    path = tmp_path / "baseline.json"
    path.write_text(
        '{"schema_version": 1, "tolerances": {"shortfall_bps": '
        '{"kind": "absolute", "value": "1.0", "description": ""}}, '
        '"reports": {"reports/nope.json": {}}, "history": []}',
        encoding="utf-8",
    )
    with pytest.raises(BaselineError, match="not covered"):
        load_baseline(path)


def _run_gate(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_metric_drift.py"), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_fails_on_drift_and_accepts_it_with_a_reason(tmp_path: Path) -> None:
    baseline_path = tmp_path / "baseline.json"
    missing = _run_gate("--baseline", str(baseline_path))
    assert missing.returncode == 2
    assert "--accept" in missing.stderr

    created = _run_gate("--baseline", str(baseline_path), "--accept", "initial")
    assert created.returncode == 0, created.stderr
    assert _run_gate("--baseline", str(baseline_path)).returncode == 0

    payload = json.loads(baseline_path.read_text(encoding="utf-8"))
    key = "points[size=20,strategy=TWAP].test_interval.point"
    payload["reports"][CAPACITY][key]["value"] = "99.0"
    baseline_path.write_text(json.dumps(payload), encoding="utf-8")

    drift = _run_gate("--baseline", str(baseline_path))
    assert drift.returncode == 1
    assert key in drift.stdout
    assert "delta" in drift.stdout

    accepted = _run_gate(
        "--baseline", str(baseline_path), "--accept", "temporary test reason"
    )
    assert accepted.returncode == 0, accepted.stderr
    assert "recorded the reason" in accepted.stdout
    assert _run_gate("--baseline", str(baseline_path)).returncode == 0
    payload = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert payload["history"][-1]["reason"] == "temporary test reason"
