#!/usr/bin/env python3
"""Fail when a key published number moves beyond its stated tolerance.

``scripts/check_reports.py`` proves that a regenerated report equals the
committed one. That gate is blind to a number that moves *and* is committed:
the report and its commit change together. This gate keeps a separate baseline
of the headline numbers under ``baseline/published_metrics.json`` and compares
every committed report with it.

An intended movement is accepted explicitly::

    python scripts/check_metric_drift.py --accept "raise fee assumption to 3 bps"

The baseline then stores the new values and appends the reason, the old values
and the new values to its ``history``. Commit the baseline with the reports, so
the review shows what was accepted and why.

Exit codes: 0 when every number is inside its tolerance, 1 when a number
moved, appeared, or disappeared without acceptance, 2 when a report or the
baseline cannot be read or has an unexpected shape. The ``reports`` CI job runs
this script after ``check_reports.py``.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from lob_lab._metric_drift import (
    BASELINE_PATH,
    BaselineError,
    Drift,
    ReportError,
    accept_metrics,
    collect_metrics,
    compare_metrics,
    load_baseline,
    save_baseline,
)

ROOT = Path(__file__).resolve().parent.parent

#: Keep one failure readable when a shape change moves many numbers at once.
MAX_PRINTED_DRIFTS = 60


def _print_drifts(drifts: list[Drift]) -> None:
    for drift in drifts[:MAX_PRINTED_DRIFTS]:
        print(drift.render())
    if len(drifts) > MAX_PRINTED_DRIFTS:
        omitted = len(drifts) - MAX_PRINTED_DRIFTS
        print(f"... {omitted} more drifted metric(s)")


def _display_path(path: Path) -> Path:
    """Return a path relative to the repository when it is inside it."""
    try:
        return path.relative_to(ROOT)
    except ValueError:
        return path


def main(argv: list[str] | None = None) -> int:
    """Run the gate, or accept the current numbers with a reason."""
    parser = argparse.ArgumentParser(
        prog="python scripts/check_metric_drift.py",
        description=(
            "Compare key published report numbers with the committed baseline."
        ),
    )
    parser.add_argument(
        "--accept",
        metavar="REASON",
        help="accept the current numbers, record REASON, and update the baseline",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help=f"baseline path (default: {BASELINE_PATH})",
    )
    args = parser.parse_args(argv)
    baseline_path = args.baseline or (ROOT / BASELINE_PATH)
    today = datetime.now(UTC).date().isoformat()
    try:
        metrics = collect_metrics(ROOT)
        baseline = load_baseline(baseline_path) if baseline_path.is_file() else None
        if args.accept is not None:
            if baseline is None:
                updated = accept_metrics(None, metrics, args.accept, today)
                save_baseline(baseline_path, updated)
                print(
                    f"created {_display_path(baseline_path)} with "
                    f"{len(metrics)} key numbers; review and commit it"
                )
                return 0
            drifts = compare_metrics(baseline, metrics)
            if not drifts:
                print(
                    f"no drift to accept: {len(metrics)} key numbers match "
                    f"{_display_path(baseline_path)}"
                )
                return 0
            updated = accept_metrics(baseline, metrics, args.accept, today)
            save_baseline(baseline_path, updated)
            _print_drifts(drifts)
            print(
                f"accepted {len(drifts)} change(s); updated "
                f"{_display_path(baseline_path)} and recorded the reason; "
                "review and commit it with the reports"
            )
            return 0
        if baseline is None:
            raise BaselineError(
                f"{baseline_path}: baseline not found; create one with "
                '`python scripts/check_metric_drift.py --accept "initial baseline"`'
            )
        drifts = compare_metrics(baseline, metrics)
    except (BaselineError, ReportError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if drifts:
        _print_drifts(drifts)
        print(
            f"\nerror: {len(drifts)} published number(s) moved past the stated "
            "tolerance or changed key set",
            file=sys.stderr,
        )
        print(
            "error: review the movement, then accept it deliberately with "
            '`python scripts/check_metric_drift.py --accept "reason"`',
            file=sys.stderr,
        )
        return 1
    print(
        f"published numbers match the baseline ({len(metrics)} key numbers; "
        f"{len(baseline.tolerances)} stated tolerances)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
