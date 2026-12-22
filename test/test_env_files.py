import json
import logging
import os

import pytest

import ofscraper.utils.of_env.load as load
from ofscraper.utils.of_env.load import load_env_files

KEYS = (
    "OFSC_TEST_OBJECT",
    "OFSC_TEST_LIST",
    "OFSC_TEST_STRING",
    "OFSC_TEST_INT",
    "OFSC_TEST_FLOAT",
    "OFSC_TEST_BOOL",
    "OFSC_TEST_NULL",
    "OFSC_TEST_DATE_MAP",
    "OFSC_TEST_DATETIME_LIST",
    "OFSC_TEST_SET_MAP",
    "OFSC_TEST_BINARY_LIST",
    "OFSC_TEST_SELF_LIST",
    "OFSC_TEST_DATE_KEY",
)


@pytest.fixture
def clean_env(tmp_path, monkeypatch):
    # load_env_files also reads a .env from the working directory
    monkeypatch.chdir(tmp_path)
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)
    # what an earlier test's files set isn't this test's to undo
    monkeypatch.setattr(load, "_overrides", {})
    # the local .env: the one in the test's folder, if it writes one
    local = tmp_path / ".env"
    monkeypatch.setattr(load, "find_dotenv", lambda: str(local) if local.exists() else "")
    return tmp_path


JSON_FILE = """{
  "OFSC_TEST_OBJECT": {"static_param": "abc", "checksum_indexes": [1, 2]},
  "OFSC_TEST_LIST": ["a", "b"],
  "OFSC_TEST_STRING": "plain",
  "OFSC_TEST_INT": 5,
  "OFSC_TEST_FLOAT": 1.5,
  "OFSC_TEST_BOOL": true,
  "OFSC_TEST_NULL": null
}
"""

YAML_FILE = """OFSC_TEST_OBJECT:
  static_param: abc
  checksum_indexes: [1, 2]
OFSC_TEST_LIST:
  - a
  - b
OFSC_TEST_STRING: plain
OFSC_TEST_INT: 5
OFSC_TEST_FLOAT: 1.5
OFSC_TEST_BOOL: true
OFSC_TEST_NULL: null
"""


@pytest.mark.parametrize("name,text", [("env.json", JSON_FILE), ("env.yaml", YAML_FILE)])
def test_objects_and_lists_are_stored_as_json(clean_env, name, text):
    path = clean_env / name
    path.write_text(text, encoding="utf-8")

    load_env_files([str(path)])

    assert json.loads(os.environ["OFSC_TEST_OBJECT"]) == {
        "static_param": "abc",
        "checksum_indexes": [1, 2],
    }
    assert json.loads(os.environ["OFSC_TEST_LIST"]) == ["a", "b"]


@pytest.mark.parametrize("name,text", [("env.json", JSON_FILE), ("env.yaml", YAML_FILE)])
def test_other_values_are_stored_as_before(clean_env, name, text):
    path = clean_env / name
    path.write_text(text, encoding="utf-8")

    load_env_files([str(path)])

    assert os.environ["OFSC_TEST_STRING"] == "plain"
    assert os.environ["OFSC_TEST_INT"] == "5"
    assert os.environ["OFSC_TEST_FLOAT"] == "1.5"
    assert os.environ["OFSC_TEST_BOOL"] == "True"
    assert os.environ["OFSC_TEST_NULL"] == "None"


# YAML types that JSON doesn't have, inside an object or list. They loaded
# (as Python text) before objects and lists were stored as JSON, and the
# rest of the file must still load.
def _date_map(text):
    assert json.loads(text) == {"since": "2024-01-02"}


def _datetime_list(text):
    assert json.loads(text) == ["2024-01-02 10:00:00"]


def _set_map(text):
    # a set has no order and no JSON form: it is stored as text in the object
    assert json.loads(text)["s"] in ("{'a', 'b'}", "{'b', 'a'}")


def _binary_list(text):
    assert len(json.loads(text)) == 1


def _self_list(text):
    # json can't write a list that contains itself; it keeps the str() form
    assert text == "[1, [...]]"


@pytest.mark.parametrize(
    "key,yaml_value,check",
    [
        ("OFSC_TEST_DATE_MAP", "{since: 2024-01-02}", _date_map),
        ("OFSC_TEST_DATETIME_LIST", "[2024-01-02 10:00:00]", _datetime_list),
        ("OFSC_TEST_SET_MAP", "{s: !!set {a, b}}", _set_map),
        ("OFSC_TEST_BINARY_LIST", "[!!binary aGVsbG8=]", _binary_list),
        ("OFSC_TEST_SELF_LIST", "&r [1, *r]", _self_list),
    ],
    ids=["nested-date", "datetime-list", "set", "binary", "circular-anchor"],
)
def test_yaml_only_types_inside_objects_still_load(clean_env, key, yaml_value, check):
    path = clean_env / "env.yaml"
    path.write_text(f"{key}: {yaml_value}\nOFSC_TEST_STRING: plain\n", encoding="utf-8")

    load_env_files([str(path)])

    check(os.environ[key])
    assert os.environ["OFSC_TEST_STRING"] == "plain"


@pytest.mark.parametrize(
    "key,yaml_value,stored",
    [
        ("OFSC_TEST_SELF_LIST", "&r [1, *r]", "[1, [...]]"),
        # JSON keys must be text, and default=str doesn't apply to keys
        ("OFSC_TEST_DATE_KEY", "{2024-01-02: a}", "{datetime.date(2024, 1, 2): 'a'}"),
    ],
    ids=["circular-anchor", "date-key"],
)
def test_python_text_fallback_warns_with_the_key(
    clean_env, caplog, key, yaml_value, stored
):
    path = clean_env / "env.yaml"
    path.write_text(f"{key}: {yaml_value}\nOFSC_TEST_STRING: plain\n", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="shared"):
        load_env_files([str(path)])

    assert os.environ[key] == stored
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].startswith(f"{key}: couldn't store the value as JSON")


def test_removed_files_restore_environment_and_drop_absent_keys(clean_env, monkeypatch):
    monkeypatch.setenv("OFSC_TEST_STRING", "original")
    first = clean_env / "first.env"
    last = clean_env / "last.json"
    first.write_text("OFSC_TEST_STRING=one\nOFSC_TEST_INT=18\n")
    last.write_text('{"OFSC_TEST_STRING": "two"}')
    load_env_files([first, last])
    assert os.environ["OFSC_TEST_STRING"] == "two"
    load_env_files([last, first])
    assert os.environ["OFSC_TEST_STRING"] == "one"
    load_env_files([last])
    assert "OFSC_TEST_INT" not in os.environ
    load_env_files([])
    assert os.environ["OFSC_TEST_STRING"] == "original"


def test_failed_reload_keeps_last_successful_values(clean_env):
    first = clean_env / "first.env"
    broken = clean_env / "broken.json"
    first.write_text("OFSC_TEST_STRING=one\n")
    load_env_files([first])
    first.write_text("OFSC_TEST_STRING=two\n")
    broken.write_text("{")
    with pytest.raises(ValueError):
        load_env_files([first, broken])
    assert os.environ["OFSC_TEST_STRING"] == "one"
    load_env_files([])
    assert "OFSC_TEST_STRING" not in os.environ


def test_a_removed_local_env_value_goes_away(clean_env):
    local = clean_env / ".env"
    local.write_text("OFSC_TEST_STRING=local\n")
    load_env_files([])
    assert os.environ["OFSC_TEST_STRING"] == "local"
    local.unlink()
    load_env_files([])
    assert "OFSC_TEST_STRING" not in os.environ


def test_a_failed_reload_changes_nothing(clean_env):
    local = clean_env / ".env"
    local.write_text("OFSC_TEST_STRING=local\n")
    load_env_files([])
    local.write_text("OFSC_TEST_STRING=changed\nOFSC_TEST_INT=3\n")
    broken = clean_env / "broken.json"
    broken.write_text("{")
    with pytest.raises(ValueError):
        load_env_files([broken])
    assert os.environ["OFSC_TEST_STRING"] == "local"
    assert "OFSC_TEST_INT" not in os.environ


def test_a_later_env_file_can_use_an_earlier_ones_values(clean_env):
    first = clean_env / "first.env"
    second = clean_env / "second.env"
    first.write_text("OFSC_TEST_STRING=base\n")
    second.write_text("OFSC_TEST_LIST=${OFSC_TEST_STRING}/more\n")
    load_env_files([first, second])
    assert os.environ["OFSC_TEST_LIST"] == "base/more"


def test_a_removed_files_value_isnt_used_to_fill_in_another(clean_env):
    first = clean_env / "first.env"
    second = clean_env / "second.env"
    first.write_text("OFSC_TEST_STRING=from_first\n")
    second.write_text("OFSC_TEST_LIST=${OFSC_TEST_STRING}/sub\n")
    load_env_files([first, second])
    assert os.environ["OFSC_TEST_LIST"] == "from_first/sub"

    load_env_files([second])
    assert "OFSC_TEST_STRING" not in os.environ
    assert os.environ["OFSC_TEST_LIST"] == "/sub"


def test_reloading_the_same_files_gives_the_same_values(clean_env, monkeypatch):
    monkeypatch.setenv("OFSC_TEST_STRING", "original")
    first = clean_env / "first.env"
    second = clean_env / "second.env"
    # a value that extends itself, and one that uses a later file's value
    first.write_text(
        "OFSC_TEST_STRING=${OFSC_TEST_STRING}:more\nOFSC_TEST_LIST=${OFSC_TEST_INT}\n"
    )
    second.write_text("OFSC_TEST_INT=7\n")
    load_env_files([first, second])
    expected = {key: os.environ.get(key) for key in KEYS}
    assert expected["OFSC_TEST_STRING"] == "original:more"
    assert expected["OFSC_TEST_LIST"] == ""

    load_env_files([first, second])
    assert {key: os.environ.get(key) for key in KEYS} == expected
