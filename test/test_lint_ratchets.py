"""Unit tests for scripts/lint/check_blind_except.py ratchets."""

import importlib.util
import pathlib

SCRIPT_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / "scripts"
    / "lint"
    / "check_blind_except.py"
)


def _load_lint_script():
    spec = importlib.util.spec_from_file_location("check_blind_except", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_compare_ignores_deleted_files_in_fewer_but_flags_existing_files(tmp_path):
    lint = _load_lint_script()
    kept = tmp_path / "ofscraper" / "kept.py"
    kept.parent.mkdir(parents=True)
    kept.write_text("x = 1\n", encoding="utf-8")

    baseline = {
        "ofscraper/kept.py:BLE001": 2,
        "ofscraper/deleted.py:BLE001": 1,
    }
    current = {
        "ofscraper/kept.py:BLE001": 1,
        "ofscraper/added.py:S110": 1,
    }
    more, fewer = lint.compare(baseline, current, root=tmp_path)
    assert more == ["ofscraper/added.py:S110"]
    assert fewer == ["ofscraper/kept.py:BLE001"]


def test_find_inspect_getsource_catches_direct_and_aliased_calls(tmp_path):
    lint = _load_lint_script()
    test_dir = tmp_path / "test"
    legacy_dir = test_dir / "legacy"
    legacy_dir.mkdir(parents=True)

    (test_dir / "test_bad_attr.py").write_text(
        "import inspect as ins\n"
        "def test_x():\n"
        "    assert 'a' in ins.getsource(test_x)\n",
        encoding="utf-8",
    )
    (test_dir / "test_bad_from.py").write_text(
        "from inspect import getsource as gs\n"
        "def test_y():\n"
        "    assert 'a' in gs(test_y)\n",
        encoding="utf-8",
    )
    # getsourcelines (used for sys.settrace line hooks) and test/legacy/ are allowed
    (test_dir / "test_ok_lines.py").write_text(
        "import inspect\n"
        "def test_z():\n"
        "    inspect.getsourcelines(test_z)\n",
        encoding="utf-8",
    )
    (legacy_dir / "test_legacy_ignored.py").write_text(
        "import inspect\ninspect.getsource(int)\n",
        encoding="utf-8",
    )

    hits = lint.find_inspect_getsource(test_dir=test_dir, root=tmp_path)
    assert hits == [
        ("test/test_bad_attr.py", 3),
        ("test/test_bad_from.py", 3),
    ]



def test_find_permissive_getattr_none_flags_none_stubs_only(tmp_path):
    lint = _load_lint_script()
    test_dir = tmp_path / "test"
    test_dir.mkdir()
    (test_dir / "test_stubs.py").write_text(
        "class BadSettings:\n"
        "    def __getattr__(self, name):\n"
        "        return None\n\n"
        "class DelegatingStat:\n"
        "    def __getattr__(self, name):\n"
        "        return getattr(self._info, name)\n",
        encoding="utf-8",
    )
    assert lint.find_permissive_getattr_none(test_dir=test_dir, root=tmp_path) == [
        ("test/test_stubs.py", 2, "BadSettings")
    ]


def test_find_unspecced_mocks_flags_only_mocks_without_spec_or_wraps(tmp_path):
    lint = _load_lint_script()
    test_dir = tmp_path / "test"
    test_dir.mkdir()
    (test_dir / "test_mocks.py").write_text(
        "from unittest.mock import AsyncMock, MagicMock, Mock\n"
        "a = Mock()\n"
        "b = AsyncMock(return_value=1)\n"
        "c = MagicMock(spec=dict)\n"
        "d = Mock(spec_set=list)\n"
        "e = Mock(wraps=len)\n"
        "f = Mock(dict)\n",
        encoding="utf-8",
    )
    counts, details = lint.find_unspecced_mocks(test_dir=test_dir, root=tmp_path)
    assert counts == {"test/test_mocks.py": 2}
    assert details["test/test_mocks.py"] == [(2, "Mock"), (3, "AsyncMock")]
