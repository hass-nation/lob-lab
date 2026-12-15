#!/usr/bin/env python3
"""Regenerate the committed report artifacts under ``reports/`` in place.

``reports/`` holds this project's published output, and the ``reports`` CI job
regenerates it on every push and pull request. ``scripts/check_reports.py`` then
fails when a text artifact's content differs from the committed version, so a
change that moves a published number cannot land without its reports. That
check ignores the environment fields in each report's ``code`` block, which
cannot match across machines.

Each generator runs from the repository root with its example's defaults plus
the set's declared ``arguments`` (usually none): together they are the recipe
for the committed artifacts, so changing a default is itself a report change
the diff gate will catch. Each report directory is
cleared first, so the artifact checks prove this run wrote the files. A failed
run leaves its directory incomplete or absent until a successful rerun;
``git restore reports/`` restores committed files but not the generated
``inputs/`` CSVs.

Charts are regenerated but their bytes are excluded from that comparison. Their
pixels depend on the Matplotlib build and the platform font stack, and they no
longer embed the Matplotlib version, so an unchanged figure does not churn on a
patch release. The gate still requires every declared chart to exist.

Install the extras first::

    python -m pip install -e ".[dev,research,data]"
    python scripts/regen_reports.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: Files a desktop file manager drops into a directory; never report output.
_OS_METADATA = {".DS_Store", "desktop.ini", "Thumbs.db"}


@dataclass(frozen=True, slots=True)
class ReportSet:
    """One example script, its output directory, and its published files."""

    example: str
    output: str
    artifacts: tuple[str, ...]
    #: Extra command-line arguments; the example's defaults plus these are the
    #: recipe for the committed artifacts.
    arguments: tuple[str, ...] = ()


REPORT_SETS = (
    ReportSet(
        example="examples/run_synthetic_comparison.py",
        output="reports/synthetic_comparison",
        artifacts=(
            "research_report.md",
            "results.json",
            "summary.csv",
            "cumulative_pnl.png",
            "drawdown.png",
            "execution_metrics.png",
            "execution_price.png",
            "inventory.png",
        ),
    ),
    ReportSet(
        example="examples/run_walk_forward.py",
        output="reports/walk_forward",
        artifacts=("walk_forward.json", "walk_forward_report.md"),
    ),
    ReportSet(
        example="examples/run_rolling_walk_forward.py",
        output="reports/rolling_walk_forward",
        artifacts=("rolling_walk_forward.json", "rolling_walk_forward_report.md"),
    ),
    ReportSet(
        example="examples/run_rolling_walk_forward.py",
        output="reports/anchored_walk_forward",
        artifacts=("rolling_walk_forward.json", "rolling_walk_forward_report.md"),
        arguments=("--window", "anchored"),
    ),
    ReportSet(
        example="examples/run_dataset_walk_forward.py",
        output="reports/dataset_walk_forward",
        artifacts=("rolling_walk_forward.json", "rolling_walk_forward_report.md"),
    ),
    ReportSet(
        example="examples/run_capacity_study.py",
        output="reports/capacity",
        artifacts=("capacity.json", "capacity_report.md"),
    ),
    ReportSet(
        example="scripts/calibrate_uncertainty.py",
        output="reports/uncertainty_calibration",
        artifacts=("calibration.json", "calibration.md"),
    ),
)


def _run(item: ReportSet, env: dict[str, str]) -> int:
    """Run one generator from a clean directory and verify its artifacts."""
    print(f"== {item.example}", flush=True)
    output = ROOT / item.output
    try:
        if output.exists():
            shutil.rmtree(output)
    except OSError as exc:
        print(f"error: cannot clear {output}: {exc}", file=sys.stderr)
        return 1
    try:
        subprocess.run(
            [sys.executable, item.example, *item.arguments], cwd=ROOT, env=env, check=True
        )
    except subprocess.CalledProcessError as exc:
        print(f"error: {item.example} failed with exit code {exc.returncode}", file=sys.stderr)
        return exc.returncode or 1
    for name in item.artifacts:
        artifact = output / name
        if not artifact.is_file() or artifact.stat().st_size == 0:
            print(f"error: {item.example} did not write {artifact}", file=sys.stderr)
            return 1
    return 0


def _undeclared_reports() -> list[str]:
    """Return files under ``reports/`` that no report set declares."""
    declared = {f"{item.output}/{name}" for item in REPORT_SETS for name in item.artifacts}
    undeclared: list[str] = []
    for path in (ROOT / "reports").rglob("*"):
        if not path.is_file():
            continue
        if path.name in _OS_METADATA:
            continue
        parts = path.relative_to(ROOT).parts
        relative = path.relative_to(ROOT).as_posix()
        # Demo inputs are generated and gitignored; hidden paths are metadata.
        if "/inputs/" in relative or any(part.startswith(".") for part in parts):
            continue
        if relative not in declared:
            undeclared.append(relative)
    return sorted(undeclared)


def main() -> int:
    """Regenerate every report set, stopping at the first failure."""
    missing = [item.example for item in REPORT_SETS if not (ROOT / item.example).is_file()]
    if missing:
        print(f"error: missing generator(s): {', '.join(missing)}", file=sys.stderr)
        return 1
    # Headless rendering keeps chart generation independent of the caller's
    # display; Matplotlib imports lazily, so the child process picks this up.
    env = dict(os.environ)
    env.setdefault("MPLBACKEND", "Agg")
    # Import this checkout's package even when the interpreter has an editable
    # install of another copy on its path.
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT), *([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])]
    )
    print(f"regenerating {len(REPORT_SETS)} report sets under {ROOT / 'reports'}", flush=True)
    for item in REPORT_SETS:
        status = _run(item, env)
        if status:
            return status
    undeclared = _undeclared_reports()
    if undeclared:
        print(
            "error: reports/ contains undeclared file(s): "
            f"{', '.join(undeclared)}; declare them in REPORT_SETS or remove them",
            file=sys.stderr,
        )
        return 1
    print(
        "\nall report sets regenerated; run `python scripts/check_reports.py` "
        "to compare against the staged artifacts",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
