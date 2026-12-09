"""Tests for the report comparison CLI."""

import json

from lob_lab.compare import compare_documents, flatten, main


def document(**overrides) -> dict:
    """Minimal report document with one selection and one interval."""
    base = {
        "schema_version": 4,
        "kind": "walk_forward_evaluation",
        "code": {"package": "lob-lab", "python": "3.12.10"},
        "strategies": [
            {
                "name": "TWAP",
                "winner_margin": "0.9858",
                "intervals_overlap": True,
                "candidates": [
                    {
                        "parameters": {"slices": "5"},
                        "shortfall_interval": {
                            "point": "6.9667",
                            "low": "4.2",
                            "high": "9.7334",
                            "block_size": 1,
                        },
                    }
                ],
            }
        ],
    }
    base.update(overrides)
    return base


def test_flatten_skips_code_and_indexes_lists() -> None:
    leaves = flatten(document())
    assert "code" not in " ".join(leaves)
    assert leaves["strategies[0].name"] == "TWAP"
    assert leaves["strategies[0].candidates[0].shortfall_interval.block_size"] == 1


def test_identical_documents_have_no_changes() -> None:
    assert compare_documents(document(), document()) == []


def test_environment_only_change_is_ignored() -> None:
    other = document(code={"package": "lob-lab", "python": "3.11.9"})
    assert compare_documents(document(), other) == []


def test_interval_only_change_is_flagged() -> None:
    changed = document()
    changed["strategies"][0]["candidates"][0]["shortfall_interval"]["block_size"] = 4
    changes = compare_documents(document(), changed)
    assert len(changes) == 1
    assert changes[0].path.endswith("shortfall_interval.block_size")
    assert "(delta +3)" in changes[0].render()


def test_overlap_flag_change_is_flagged_without_a_numeric_delta() -> None:
    changed = document()
    changed["strategies"][0]["intervals_overlap"] = False
    changes = compare_documents(document(), changed)
    assert len(changes) == 1
    rendered = changes[0].render()
    assert rendered.startswith("~")
    assert "true -> false" in rendered
    assert "delta" not in rendered


def test_textual_numeric_rewrite_is_not_a_numeric_delta() -> None:
    changed = document()
    changed["strategies"][0]["winner_margin"] = "0.98580"
    changes = compare_documents(document(), changed)
    assert len(changes) == 1
    assert "delta" not in changes[0].render()


def test_added_and_removed_leaves_are_reported() -> None:
    changed = document()
    changed["strategies"][0]["winner_margin_lower_bound"] = "-3.02"
    del changed["strategies"][0]["winner_margin"]
    changes = {change.kind: change for change in compare_documents(document(), changed)}
    assert set(changes) == {"added", "removed"}
    assert changes["added"].render().startswith("+")
    assert changes["removed"].render().startswith("-")


def _write(path, payload) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_main_returns_exit_codes_for_same_changed_and_missing(tmp_path, capsys) -> None:
    before = tmp_path / "before.json"
    after = tmp_path / "after.json"
    _write(before, document())
    _write(after, document())
    assert main([str(before), str(after)]) == 0
    assert "no differences" in capsys.readouterr().out

    after.write_text(json.dumps(document(extra=True)), encoding="utf-8")
    assert main([str(before), str(after)]) == 1
    assert "1 difference" in capsys.readouterr().out

    assert main([str(before), str(tmp_path / "missing.json")]) == 2
    assert "error:" in capsys.readouterr().err


def test_main_rejects_a_non_object_document(tmp_path, capsys) -> None:
    before = tmp_path / "before.json"
    after = tmp_path / "after.json"
    _write(before, document())
    after.write_text("[]", encoding="utf-8")
    assert main([str(before), str(after)]) == 2
    assert "expected a JSON object" in capsys.readouterr().err