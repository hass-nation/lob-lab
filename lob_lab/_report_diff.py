"""Normalized comparison of regenerated and committed report artifacts.

``scripts/check_reports.py`` supplies the git plumbing; this module decides what
counts as drift, so the three exclusions it promises can be unit-tested without
a repository:

* chart PNG bytes, excluded from the comparison by the caller (every declared
  chart must still exist);
* line-ending-only differences;
* the environment fields in each document's ``code`` block (interpreter,
  platform, commit), which describe the generating machine and cannot match
  across machines.

The package version and every reported number are still compared.
"""

from __future__ import annotations

import difflib
import json
from collections.abc import Iterable

#: Desktop file-manager metadata that is never a published report.
IGNORED_NAMES = frozenset({".DS_Store", "desktop.ini", "Thumbs.db"})

#: ``code`` fields that describe the generating machine, not the numbers.
ENVIRONMENT_FIELDS = ("python", "platform", "commit")

#: Cap a single artifact's diff so one broken report cannot flood the log.
MAX_DIFF_LINES = 60


def unexpected_reports(
    index_paths: Iterable[str], declared: Iterable[str]
) -> list[str]:
    """Return committed files under ``reports/`` that no report set declares.

    Without this reconciliation, removing an artifact from ``REPORT_SETS`` and
    from its generator would delete it from the working tree while the stale
    committed blob stayed in the index: the content comparison would never see
    it, because it only iterates declared artifacts.

    Generated demo inputs (``inputs/``) are gitignored and hidden files are
    metadata, so both are ignored, matching the regenerator's own scan. A
    committed chart or table that was dropped from the manifest is *not*
    ignored; that is the stale artifact this check exists to catch.
    """
    declared_set = set(declared)
    unexpected: list[str] = []
    for raw in index_paths:
        path = raw.replace("\\", "/")
        if path in declared_set:
            continue
        parts = path.split("/")
        if "inputs" in parts[:-1] or any(part.startswith(".") for part in parts):
            continue
        if parts[-1] in IGNORED_NAMES:
            continue
        unexpected.append(path)
    return sorted(unexpected)


def presence_problem(
    relative: str, staged: bytes | None, working_size: int | None
) -> str | None:
    """Return why a declared artifact fails the presence check, or None.

    Every published artifact, charts included, must exist in both the git index
    and the regenerated working tree. Only the byte comparison is skipped for
    charts: a deleted chart must not leave the gate green.
    """
    if staged is None:
        return f"{relative}: not in the git index"
    if staged == b"":
        return f"{relative}: empty in the git index"
    if working_size is None:
        return f"{relative}: missing from the working tree"
    if working_size == 0:
        return f"{relative}: empty in the working tree"
    return None


def normalize_json(data: bytes) -> str:
    """Canonicalize a report document, blanking environment-specific fields."""
    document = json.loads(data.decode("utf-8"))
    code = document.get("code") if isinstance(document, dict) else None
    if isinstance(code, dict):
        for field in ENVIRONMENT_FIELDS:
            if field in code:
                code[field] = None
    return json.dumps(document, indent=2, sort_keys=True)


def normalize_text(data: bytes) -> str:
    """Decode a text artifact with all newline styles normalized to LF."""
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def normalize(relative: str, data: bytes) -> str:
    """Normalize one artifact according to its file type."""
    if relative.endswith(".json"):
        return normalize_json(data)
    return normalize_text(data)


def diff_lines(relative: str, staged: bytes, current: bytes) -> list[str]:
    """Return a unified diff, or an empty list when the artifacts agree."""
    before = normalize(relative, staged).splitlines()
    after = normalize(relative, current).splitlines()
    if before == after:
        return []
    diff = list(
        difflib.unified_diff(
            before,
            after,
            fromfile=f"{relative} (staged)",
            tofile=f"{relative} (regenerated)",
            lineterm="",
            n=2,
        )
    )
    if len(diff) > MAX_DIFF_LINES:
        omitted = len(diff) - MAX_DIFF_LINES
        diff = [*diff[:MAX_DIFF_LINES], f"... {omitted} more diff line(s)"]
    return diff
