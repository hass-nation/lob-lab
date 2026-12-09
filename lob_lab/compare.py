"""Compare two report documents leaf by leaf.

``python -m lob_lab.compare a.json b.json`` answers what changed between two
walk-forward, rolling, capacity, or experiment reports. It compares every leaf
path, including interval bounds, block sizes, family-wise bounds and overlap
flags, because those decide a conclusion even when every point estimate is
identical. The generating machine's ``code`` block is skipped: interpreter and
platform are not results.

Exit codes: 0 when the documents agree, 1 when they differ, 2 on a read or
shape error, so the tool is usable in a check script as well as by hand.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

#: Top-level keys that describe the generating machine, not the results.
IGNORED_ROOTS = frozenset({"code"})


@dataclass(frozen=True, slots=True)
class Change:
    """One leaf added, removed, or changed between two documents."""

    path: str
    before: object
    after: object
    kind: str

    def render(self) -> str:
        if self.kind == "added":
            return f"+ {self.path}: {_value(self.after)}"
        if self.kind == "removed":
            return f"- {self.path}: {_value(self.before)}"
        delta = _delta(self.before, self.after)
        suffix = "" if delta is None else f" (delta {delta})"
        return (
            f"~ {self.path}: {_value(self.before)} -> {_value(self.after)}{suffix}"
        )


def _value(value: object) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, sort_keys=True)


def _delta(before: object, after: object) -> str | None:
    """Numeric delta for decimal-like strings, including a leading sign."""
    if isinstance(before, bool) or isinstance(after, bool):
        return None
    if not isinstance(before, (str, int, float)) or not isinstance(
        after, (str, int, float)
    ):
        return None
    try:
        difference = Decimal(str(after)) - Decimal(str(before))
    except InvalidOperation:
        return None
    if not difference:
        # ``"1.0" -> "1.00"`` is a textual change, not a numeric one; a zero
        # delta would read as "no change" beside two different strings.
        return None if str(before) != str(after) else "0"
    return f"{difference:+}"


def flatten(document: Mapping[str, object], prefix: str = "") -> dict[str, object]:
    """Flatten a JSON document to dotted paths with ``[index]`` for lists."""
    leaves: dict[str, object] = {}
    for key in sorted(document):
        if not prefix and key in IGNORED_ROOTS:
            continue
        value = document[key]
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, Mapping):
            leaves.update(flatten(value, path))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                item_path = f"{path}[{index}]"
                if isinstance(item, Mapping):
                    leaves.update(flatten(item, item_path))
                else:
                    leaves[item_path] = item
        else:
            leaves[path] = value
    return leaves


def compare_documents(
    before: Mapping[str, object], after: Mapping[str, object]
) -> list[Change]:
    """Return every leaf difference between two report documents."""
    left = flatten(before)
    right = flatten(after)
    changes: list[Change] = []
    for path in sorted(set(left) | set(right)):
        if path not in left:
            changes.append(Change(path, None, right[path], "added"))
        elif path not in right:
            changes.append(Change(path, left[path], None, "removed"))
        elif left[path] != right[path]:
            changes.append(Change(path, left[path], right[path], "changed"))
    return changes


def _load(path: Path) -> Mapping[str, object]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return document


def main(argv: Sequence[str] | None = None) -> int:
    """Compare two report files and return a process exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m lob_lab.compare",
        description="Compare two lob-lab report JSON documents leaf by leaf.",
    )
    parser.add_argument("before", type=Path, help="baseline report JSON")
    parser.add_argument("after", type=Path, help="new report JSON")
    parser.add_argument(
        "--max-changes",
        type=int,
        default=200,
        help="print at most this many differences (default: 200)",
    )
    args = parser.parse_args(argv)
    try:
        changes = compare_documents(_load(args.before), _load(args.after))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not changes:
        print("no differences")
        return 0
    for change in changes[: args.max_changes]:
        print(change.render())
    if len(changes) > args.max_changes:
        print(f"... {len(changes) - args.max_changes} more difference(s)")
    print(f"\n{len(changes)} difference(s)")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())