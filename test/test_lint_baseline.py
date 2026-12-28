"""The blind-except baseline in scripts/lint only lets counts go down."""

import importlib.util
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def check():
    spec = importlib.util.spec_from_file_location(
        "check_blind_except", ROOT / "scripts" / "lint" / "check_blind_except.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def finding(path, code):
    return {"filename": str(ROOT / path), "code": code}


def test_count_groups_by_file_and_rule(check):
    findings = [
        finding("ofscraper/db/a.py", "BLE001"),
        finding("ofscraper/db/a.py", "BLE001"),
        finding("ofscraper/db/a.py", "S110"),
        finding("ofscraper/data/api/b.py", "BLE001"),
    ]
    assert check.count(findings) == {
        "ofscraper/data/api/b.py:BLE001": 1,
        "ofscraper/db/a.py:BLE001": 2,
        "ofscraper/db/a.py:S110": 1,
    }


def test_matching_baseline_passes(check):
    assert check.compare({"a.py:BLE001": 2}, {"a.py:BLE001": 2}) == ([], [])


def test_new_finding_in_baselined_file_fails(check):
    more, fewer = check.compare({"a.py:BLE001": 2}, {"a.py:BLE001": 3})
    assert (more, fewer) == (["a.py:BLE001"], [])


def test_new_file_or_rule_fails(check):
    more, _ = check.compare(
        {"a.py:BLE001": 1}, {"a.py:BLE001": 1, "a.py:S110": 1, "b.py:BLE001": 1}
    )
    assert more == ["a.py:S110", "b.py:BLE001"]


def test_fixed_finding_asks_for_lower_baseline(check):
    more, fewer = check.compare({"a.py:BLE001": 2, "b.py:S110": 1}, {"a.py:BLE001": 1})
    assert (more, fewer) == ([], ["a.py:BLE001", "b.py:S110"])


def test_deleted_file_is_ignored_when_root_given(check, tmp_path):
    (tmp_path / "kept.py").write_text("x = 1\n", encoding="utf-8")
    more, fewer = check.compare(
        {"kept.py:BLE001": 2, "deleted.py:BLE001": 1},
        {"kept.py:BLE001": 1},
        root=tmp_path,
    )
    assert (more, fewer) == ([], ["kept.py:BLE001"])


def test_find_inspect_getsource_flags_runtime_source_checks(check, tmp_path):
    bad = tmp_path / "test_bad.py"
    bad.write_text(
        "import inspect\n\ndef test_src():\n    assert 'x' in inspect.getsource(test_src)\n",
        encoding="utf-8",
    )
    legacy = tmp_path / "legacy" / "test_old.py"
    legacy.parent.mkdir()
    legacy.write_text(
        "import inspect\n\ndef test_old():\n    inspect.getsource(test_old)\n",
        encoding="utf-8",
    )
    assert check.find_inspect_getsource(test_dir=tmp_path, root=tmp_path) == [
        ("test_bad.py", 4)
    ]
