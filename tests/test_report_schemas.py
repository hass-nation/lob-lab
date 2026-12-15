"""Validate committed report documents against the published report schema.

The reports under ``reports/`` are published output, so their shape is a
contract: a field rename or a dropped provenance block should fail here rather
than in a reader's notebook. The schema is ``schemas/report.schema.json``.
"""

from __future__ import annotations

import json
import platform
import tomllib
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from lob_lab import __version__
from lob_lab.code_provenance import code_provenance
from lob_lab.report_schema import SCHEMA_VERSION

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "schemas" / "report.schema.json"

#: Every committed JSON document under ``reports/`` is a report and must have a
#: branch below. Discovery instead of a hand-kept list means a new report set is
#: validated automatically.
COMMITTED_REPORTS = tuple(sorted((ROOT / "reports").rglob("*.json")))

#: ``kind`` value -> ``$defs`` entry describing that report document.
KIND_DEFS = {
    "walk_forward_evaluation": "walkForward",
    "rolling_walk_forward_evaluation": "rollingWalkForward",
    "experiment_comparison": "experimentComparison",
    "capacity_study": "capacityStudy",
    "uncertainty_calibration": "calibrationStudy",
    "execution_sensitivity": "executionSensitivity",
}


def load_schema() -> dict[str, object]:
    """Load the published report schema."""
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def load_document(path: Path) -> dict[str, object]:
    """Load one committed report document."""
    return json.loads(path.read_text(encoding="utf-8"))


def branch_schema(document: dict[str, object]) -> dict[str, object]:
    """Narrow the published schema to the branch named by ``document['kind']``.

    Validating against the whole ``oneOf`` works, but a single missing field
    makes every branch fail and the resulting message repeats the whole
    document. Selecting the declared branch keeps failures readable while still
    using the published ``$defs``.
    """
    kind = document.get("kind")
    if kind not in KIND_DEFS:
        pytest.fail(f"unknown report kind {kind!r}; update KIND_DEFS and the schema")
    root = load_schema()
    return {
        "$schema": root["$schema"],
        "$defs": root["$defs"],
        "$ref": f"#/$defs/{KIND_DEFS[kind]}",
    }


def test_schema_is_a_valid_draft_2020_12_schema() -> None:
    Draft202012Validator.check_schema(load_schema())


def test_discovery_covers_every_report_kind() -> None:
    """Discovery must not silently shrink when a committed report is deleted."""
    kinds = {load_document(path)["kind"] for path in COMMITTED_REPORTS}
    assert kinds == set(KIND_DEFS)


@pytest.mark.parametrize(
    "path",
    COMMITTED_REPORTS,
    ids=lambda path: path.relative_to(ROOT).as_posix(),
)
def test_committed_report_validates_against_its_published_branch(path: Path) -> None:
    document = load_document(path)
    validator = Draft202012Validator(
        branch_schema(document), format_checker=FormatChecker()
    )
    errors = sorted(
        validator.iter_errors(document), key=lambda error: list(error.absolute_path)
    )
    if errors:
        details = "\n".join(
            f"  {'/'.join(str(part) for part in error.absolute_path) or '<root>'}: "
            f"{error.message}"
            for error in errors
        )
        pytest.fail(
            f"{path.relative_to(ROOT)} does not match its report schema branch:\n"
            f"{details}"
        )


@pytest.mark.parametrize(
    "path",
    COMMITTED_REPORTS,
    ids=lambda path: path.relative_to(ROOT).as_posix(),
)
def test_published_schema_accepts_every_committed_report(path: Path) -> None:
    validator = Draft202012Validator(load_schema(), format_checker=FormatChecker())
    assert validator.is_valid(load_document(path)), (
        f"{path.relative_to(ROOT)} is rejected by the published oneOf schema; "
        "the kind branch and the document have drifted apart"
    )


@pytest.mark.parametrize(
    "path",
    COMMITTED_REPORTS,
    ids=lambda path: path.relative_to(ROOT).as_posix(),
)
def test_committed_report_names_its_code_provenance(path: Path) -> None:
    document = load_document(path)
    assert document["schema_version"] == SCHEMA_VERSION
    code = document["code"]
    assert isinstance(code, dict)
    assert code["package"] == "lob-lab"
    assert code["version"] == __version__
    assert code["python"]
    assert code["platform"]


def test_provenance_allows_an_unfiltered_symbol_default() -> None:
    """``load_dataset`` without ``symbol=`` records ``symbol_filter=None``."""
    path = ROOT / "reports" / "dataset_walk_forward" / "rolling_walk_forward.json"
    document = load_document(path)
    document["provenance"]["load_options"]["symbol_filter"] = None
    validator = Draft202012Validator(
        branch_schema(document), format_checker=FormatChecker()
    )
    assert validator.is_valid(document)


def _drop_code(document: dict[str, object]) -> None:
    document.pop("code")


def _stale_schema_version(document: dict[str, object]) -> None:
    document["schema_version"] = SCHEMA_VERSION - 1


def _add_unknown_field(document: dict[str, object]) -> None:
    document["unexpected"] = True


def _drop_fold_selection_margin(document: dict[str, object]) -> None:
    document["folds"][0]["selection"][0].pop("winner_margin")


@pytest.mark.parametrize(
    "mutate",
    (
        _drop_code,
        _stale_schema_version,
        _add_unknown_field,
        _drop_fold_selection_margin,
    ),
    ids=("missing-code", "stale-schema-version", "unknown-field", "missing-margin"),
)
def test_schema_rejects_contract_violations(mutate) -> None:
    document = load_document(
        ROOT / "reports" / "rolling_walk_forward" / "rolling_walk_forward.json"
    )
    mutate(document)
    validator = Draft202012Validator(
        branch_schema(document), format_checker=FormatChecker()
    )
    assert not validator.is_valid(document)


def test_schema_rejects_a_candidate_without_its_shortfall_interval() -> None:
    path = ROOT / "reports" / "walk_forward" / "walk_forward.json"
    document = load_document(path)
    document["strategies"][0]["candidates"][0].pop("shortfall_interval")
    validator = Draft202012Validator(
        branch_schema(document), format_checker=FormatChecker()
    )
    assert not validator.is_valid(document)


def test_package_version_matches_pyproject() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["version"] == __version__


def test_code_provenance_records_interpreter_platform_and_optional_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOB_LAB_COMMIT", "abc1234")
    assert code_provenance() == {
        "package": "lob-lab",
        "version": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "commit": "abc1234",
    }
    monkeypatch.delenv("LOB_LAB_COMMIT")
    assert code_provenance()["commit"] is None
