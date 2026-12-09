#!/usr/bin/env python3
"""Fail when regenerated reports differ from the staged artifacts.

This is the comparison half of the ``reports`` CI job: run
``scripts/regen_reports.py`` first, then this script. The git index is the
baseline because a CI checkout's index is the commit under test, while a local
run compares against whatever is staged.

The rules for what counts as drift live in ``lob_lab._report_diff``: chart PNG
bytes, line-ending-only differences, and the environment fields in each JSON
document's ``code`` block are excluded from the comparison; the package version
and every reported number are compared. Every declared artifact, charts
included, must still exist in both the index and the regenerated tree.
"""

from __future__ import annotations

import json
import subprocess
import sys

from regen_reports import REPORT_SETS, ROOT

from lob_lab._report_diff import diff_lines, presence_problem, unexpected_reports


def _staged(relative: str) -> bytes | None:
    """Return the index version of ``relative``, or None when it is unstaged."""
    result = subprocess.run(
        ["git", "show", f":{relative}"],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout


def _index_paths() -> list[str] | None:
    """Return every path committed under ``reports/``, or None on failure."""
    result = subprocess.run(
        ["git", "ls-files", "-z", "--", "reports"],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return [item.decode("utf-8") for item in result.stdout.split(b"\0") if item]


def main() -> int:
    """Verify every declared artifact exists and text artifacts match the index."""
    problems: list[str] = []
    declared = [
        f"{item.output}/{name}" for item in REPORT_SETS for name in item.artifacts
    ]
    index_paths = _index_paths()
    if index_paths is None:
        problems.append("reports: cannot list the git index")
    else:
        for relative in unexpected_reports(index_paths, declared):
            problems.append(
                f"{relative}: committed under reports/ but not declared by REPORT_SETS"
            )
    for item in REPORT_SETS:
        for name in item.artifacts:
            relative = f"{item.output}/{name}"
            staged = _staged(relative)
            path = ROOT / relative
            working_size = path.stat().st_size if path.is_file() else None
            problem = presence_problem(relative, staged, working_size)
            if problem:
                problems.append(problem)
                continue
            if name.endswith(".png"):
                # Chart bytes depend on the Matplotlib build and font stack;
                # only their presence is part of the gate.
                continue
            assert staged is not None
            try:
                diff = diff_lines(relative, staged, path.read_bytes())
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                problems.append(f"{relative}: cannot compare: {exc}")
                continue
            if diff:
                print("\n".join(diff), flush=True)
                problems.append(f"{relative}: differs from the staged artifact")
    if problems:
        print("", file=sys.stderr)
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        print(
            "error: reports are stale; run `python scripts/regen_reports.py` "
            "and commit the result",
            file=sys.stderr,
        )
        return 1
    print(
        f"reports match the staged artifacts ({len(REPORT_SETS)} sets; "
        "chart bytes and report environment fields excluded; presence checked)",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
