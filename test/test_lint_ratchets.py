"""Unit tests for the scripts/lint/ ratchets: check_blind_except.py and
check_global_patches.py."""

import importlib.util
import pathlib

SCRIPT_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / "scripts"
    / "lint"
    / "check_blind_except.py"
)
GLOBAL_PATCH_SCRIPT = SCRIPT_PATH.with_name("check_global_patches.py")


def _load_lint_script():
    spec = importlib.util.spec_from_file_location("check_blind_except", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- check_global_patches.py: test patches that replace a shared stdlib function ---


def _load_global_patch_script():
    spec = importlib.util.spec_from_file_location("check_global_patches", GLOBAL_PATCH_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _hits(tmp_path, source, name="test_x.py"):
    test_dir = tmp_path / "test"
    test_dir.mkdir(exist_ok=True)
    (test_dir / name).write_text(source, encoding="utf-8")
    return _load_global_patch_script().find_global_patches(test_dir=test_dir, root=tmp_path).get(f"test/{name}", [])


def test_patches_of_a_shared_stdlib_module_are_found_in_every_form(tmp_path):
    source = (
        "import os\n"  # 1
        "import builtins\n"  # 2
        "from pathlib import Path\n"  # 3
        "from unittest import mock\n"  # 4
        "import ofscraper.x as tool\n"  # 5
        "def test_x(monkeypatch):\n"  # 6
        "    monkeypatch.setattr(tool.time, 'sleep', lambda s: None)\n"  # 7
        "    monkeypatch.setattr(tool.sqlite3, 'connect', None)\n"  # 8
        "    monkeypatch.setattr(os, 'replace', None)\n"  # 9
        "    monkeypatch.setattr(tool.os.path, 'exists', None)\n"  # 10
        "    monkeypatch.setattr(Path, 'home', None)\n"  # 11
        "    monkeypatch.setattr(builtins, 'input', None)\n"  # 12
        "    monkeypatch.setattr('time.sleep', None)\n"  # 13
        "    monkeypatch.delattr(tool.signal, 'SIGUSR1', raising=False)\n"  # 14
        "    with mock.patch('ofscraper.x.subprocess.run'):\n"  # 15
        "        pass\n"  # 16
        "    with mock.patch.object(tool.shutil, 'which'):\n"  # 17
        "        pass\n"  # 18
        "    with monkeypatch.context() as m:\n"  # 19
        "        m.setattr(\n"  # 20
        "            tool.asyncio, 'sleep', None)\n"  # 21
    )
    assert _hits(tmp_path, source) == [7, 8, 9, 10, 11, 12, 13, 14, 15, 17, 20]


def test_seams_owned_by_the_module_and_process_state_are_not_found(tmp_path):
    source = (
        "import sys\n"
        "from unittest import mock\n"
        "import ofscraper.x as tool\n"
        "def test_x(monkeypatch, client):\n"
        "    monkeypatch.setattr(tool, '_sleep', lambda s: None)\n"
        "    monkeypatch.setattr(tool._FileRows, 'lock_timeout', 0.05)\n"
        "    monkeypatch.setattr(sys, 'argv', ['ofscraper'])\n"
        "    monkeypatch.setattr(client.socket, 'send', None)\n"
        "    monkeypatch.setattr('ofscraper.x._connect', None)\n"
        "    monkeypatch.setenv('HOME', '/tmp')\n"
        "    with mock.patch('ofscraper.x.CLOSE_TIMEOUT', 1):\n"
        "        pass\n"
        "    monkeypatch.setattr(tool.time, 'sleep', None)  # allow-global-patch: whole process on purpose\n"
        "    monkeypatch.setattr(\n"
        "        tool.os, 'replace', None,  # allow-global-patch: every caller must fail\n"
        "    )\n"
    )
    assert _hits(tmp_path, source) == []


def test_legacy_tests_are_not_checked(tmp_path):
    (tmp_path / "test" / "legacy").mkdir(parents=True)
    (tmp_path / "test" / "legacy" / "test_old.py").write_text(
        "import os\ndef test_x(monkeypatch):\n    monkeypatch.setattr(os, 'replace', None)\n",
        encoding="utf-8",
    )
    assert _load_global_patch_script().find_global_patches(test_dir=tmp_path / "test", root=tmp_path) == {}


def test_the_baseline_only_goes_down_and_ignores_deleted_files(tmp_path):
    lint = _load_global_patch_script()
    (tmp_path / "test").mkdir()
    (tmp_path / "test" / "test_kept.py").write_text("", encoding="utf-8")

    baseline = {"test/test_kept.py": 3, "test/test_deleted.py": 2}
    current = {"test/test_kept.py": 2, "test/test_added.py": 1}
    assert lint.compare(baseline, current, root=tmp_path) == (["test/test_added.py"], ["test/test_kept.py"])


def test_the_repository_is_within_its_baseline():
    assert _load_global_patch_script().main([]) == 0


# --- check_blind_except.py ---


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


# --- check_types.py: pyright's errors ---


def _load_type_script():
    spec = importlib.util.spec_from_file_location("check_types", SCRIPT_PATH.with_name("check_types.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_new_type_errors_fail_per_file_and_rule_and_fixed_ones_only_remind(tmp_path, monkeypatch, capsys):
    check = _load_type_script()

    def report(*rules):
        return {
            "generalDiagnostics": [
                {
                    "file": str(tmp_path / "ofscraper" / "a.py"),
                    "severity": severity,
                    "rule": rule,
                    "message": f"about {rule}\n  more on it",
                    "range": {"start": {"line": line, "character": 0}},
                }
                for line, (severity, rule) in enumerate(rules)
            ]
        }

    def run(*rules, argv=()):
        found = check.find_errors
        with monkeypatch.context() as m:
            m.setattr(check, "run_pyright", lambda: report(*rules))
            m.setattr(check, "find_errors", lambda r: found(r, root=tmp_path))
            m.setattr(check, "BASELINE", tmp_path / "type_baseline.json")
            return check.main(list(argv)), capsys.readouterr().out

    call, index = ("error", "reportCallIssue"), ("error", "reportIndexIssue")
    assert run(call, ("warning", "reportIndexIssue"), argv=["--update"])[0] == 0
    assert run(call)[0] == 0
    # a second error of the rule, or one of another rule in its place
    status, out = run(call, call)
    assert status == 1 and "ofscraper/a.py:2: about reportCallIssue\n" in out
    assert run(index)[0] == 1
    status, out = run()
    assert status == 0 and "--update" in out
