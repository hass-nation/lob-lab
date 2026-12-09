"""Tests for the normalized comparison behind the ``reports`` CI job."""

from __future__ import annotations

import json

from lob_lab._report_diff import diff_lines, presence_problem, unexpected_reports
from lob_lab.report_schema import SCHEMA_VERSION


def report(
    *,
    python: str = "3.12.10",
    platform: str = "Windows-11",
    commit: str | None = None,
    version: str = "0.8.0",
    value: str = "1",
) -> bytes:
    """Build a minimal report document with overridable environment fields."""
    return json.dumps(
        {
            "schema_version": SCHEMA_VERSION,
            "kind": "test_report",
            "code": {
                "package": "lob-lab",
                "version": version,
                "python": python,
                "platform": platform,
                "commit": commit,
            },
            "value": value,
        }
    ).encode("utf-8")


def test_environment_fields_do_not_count_as_drift() -> None:
    staged = report()
    regenerated = report(python="3.11.9", platform="Linux-6.8", commit="abc1234")
    assert diff_lines("report.json", staged, regenerated) == []


def test_package_version_is_drift() -> None:
    assert diff_lines("report.json", report(), report(version="0.7.0"))


def test_changed_number_is_drift() -> None:
    assert diff_lines("report.json", report(), report(value="2"))


def test_key_order_is_not_drift() -> None:
    assert diff_lines("report.json", b'{"b": 2, "a": 1}', b'{"a": 1, "b": 2}') == []


def test_line_endings_are_not_drift() -> None:
    assert diff_lines("report.md", b"a\r\nb\r\n", b"a\nb\n") == []


def test_committed_but_undeclared_artifact_is_flagged() -> None:
    declared = {"reports/walk_forward/walk_forward.json"}
    index = [
        "reports/walk_forward/walk_forward.json",
        "reports/synthetic_comparison/summary.csv",
        "reports/.DS_Store",
        "reports/dataset_walk_forward/inputs/quotes.csv",
    ]
    assert unexpected_reports(index, declared) == [
        "reports/synthetic_comparison/summary.csv"
    ]


def test_declared_chart_is_not_flagged() -> None:
    declared = {"reports/synthetic_comparison/cumulative_pnl.png"}
    index = ["reports/synthetic_comparison/cumulative_pnl.png"]
    assert unexpected_reports(index, declared) == []


def test_chart_must_still_exist_in_the_index() -> None:
    relative = "reports/synthetic_comparison/cumulative_pnl.png"
    assert presence_problem(relative, None, 10) == (
        f"{relative}: not in the git index"
    )


def test_chart_must_still_exist_in_the_working_tree() -> None:
    relative = "reports/synthetic_comparison/cumulative_pnl.png"
    assert presence_problem(relative, b"png", None) == (
        f"{relative}: missing from the working tree"
    )


def test_empty_staged_blob_is_flagged() -> None:
    relative = "reports/synthetic_comparison/cumulative_pnl.png"
    assert presence_problem(relative, b"", 1234) == (
        f"{relative}: empty in the git index"
    )


def test_empty_working_tree_artifact_is_flagged() -> None:
    relative = "reports/walk_forward/walk_forward.json"
    assert presence_problem(relative, b"{}", 0) == (
        f"{relative}: empty in the working tree"
    )


def test_present_artifact_passes_the_presence_check() -> None:
    relative = "reports/walk_forward/walk_forward.json"
    assert presence_problem(relative, b"{}", 2) is None
