"""Config and sort prompts: what they offer as defaults and what they save (#860)."""

import sys
from types import SimpleNamespace

import pytest

import ofscraper.main.open.load  # noqa: F401 (import order, see conftest)
import ofscraper.prompts.prompt_groups.config as config_prompts
import ofscraper.prompts.prompt_groups.model as model_prompts
import ofscraper.utils.config.config as config_
import ofscraper.utils.config.data as data
import ofscraper.utils.settings as settings


def _answer_with_defaults(asked, **answers):
    """a batchConverter that records each question and answers its default,
    or the given answer"""

    def batch(*questions, **kwargs):
        asked.update({q["name"]: q for q in questions})
        return {q["name"]: answers.get(q["name"], q.get("default")) for q in questions}

    return batch


def test_space_replacer_answer_is_saved_where_it_is_read(monkeypatch):
    asked = {}
    monkeypatch.setattr(config_prompts.config_file, "open_config", lambda: {})
    monkeypatch.setattr(
        config_prompts.promptClasses,
        "batchConverter",
        _answer_with_defaults(asked, space_replacer="+", **{"space-replacer": "+"}),
    )

    saved = config_prompts.file_config()

    assert data.get_spacereplacer(config=saved) == "+"


@pytest.mark.parametrize(
    "key,old,answer",
    [
        ("remove_hash_match", True, "off"),
        ("default_user_list", ["active"], []),
        ("default_black_list", ["old"], []),
        ("env_files", ["old.env"], []),
    ],
)
def test_advanced_menu_can_clear_existing_values(
    monkeypatch, tmp_path, key, old, answer
):
    config_file = config_prompts.config_file
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_file.common_paths, "get_config_path", lambda: path)
    config_file.make_config()
    saved = config_file.open_config()
    saved["advanced_options"][key] = old
    config_file.write_config(saved)
    monkeypatch.setattr(
        config_prompts.promptClasses, "batchConverter", lambda *a, **kw: {key: answer}
    )
    config_file.write_config(config_prompts.advanced_config())
    stored = config_file.open_config()["advanced_options"][key]
    if key == "default_user_list":
        # A blank answer may restore the default list.
        assert stored != old
    else:
        assert stored == answer


@pytest.fixture
def hash_config(monkeypatch, tmp_path):
    config_file = config_prompts.config_file
    monkeypatch.setattr(
        config_file.common_paths, "get_config_path", lambda: tmp_path / "config.json"
    )
    monkeypatch.setattr(settings, "settings", {})
    monkeypatch.delenv("HASHED_DEFAULT", raising=False)
    monkeypatch.setenv("OFSC_HASHED_DEFAULT", "true")
    config_file.make_config()
    assert config_file.open_config()["advanced_options"]["remove_hash_match"] is None
    return config_file


@pytest.mark.parametrize("env_at_save", [True, False])
def test_no_hash_choice_overrides_the_environment(monkeypatch, hash_config, env_at_save):
    from ofscraper.utils import hash as hash_util

    if not env_at_save:
        monkeypatch.delenv("OFSC_HASHED_DEFAULT")
    config_file = hash_config
    saved = config_file.open_config()
    saved["advanced_options"]["remove_hash_match"] = False
    config_file.write_config(saved)
    settings.update_settings()
    assert not hash_util.removes_duplicates()

    def select_no_hash(*questions, **kwargs):
        question = next(q for q in questions if q["name"] == "remove_hash_match")
        choice = next(c for c in question["choices"] if c.name == "Don't Hash Files")
        return {"remove_hash_match": choice.value}

    monkeypatch.setattr(config_prompts.promptClasses, "batchConverter", select_no_hash)
    config_file.write_config(config_prompts.advanced_config())
    monkeypatch.setenv("OFSC_HASHED_DEFAULT", "true")
    settings.update_settings()
    assert not hash_util.removes_duplicates()
    assert settings.get_settings().hash is None
    assert config_file.open_config()["advanced_options"]["remove_hash_match"] == "off"


@pytest.mark.parametrize("saved", [None, True, False, "off", "false", 1])
def test_advanced_menu_keeps_hash_choice_on_enter(monkeypatch, hash_config, saved):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    from ofscraper.utils import hash as hash_util

    config_file = hash_config
    config = config_file.open_config()
    config["advanced_options"]["remove_hash_match"] = saved
    config_file.write_config(config)
    settings.update_settings()

    prompts = config_prompts.promptClasses
    ask = prompts.batchConverter

    def ask_hash(*questions, **kwargs):
        question = next(q for q in questions if q["name"] == "remove_hash_match")
        return ask(question, **kwargs)

    monkeypatch.setattr(prompts.interactive, "require_console", lambda *a: None)
    monkeypatch.setattr(prompts, "batchConverter", ask_hash)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        pipe.send_text("\r")
        config_file.write_config(config_prompts.advanced_config())
    settings.update_settings()
    assert config_file.open_config()["advanced_options"]["remove_hash_match"] == saved
    assert hash_util.removes_duplicates() is (saved is None or saved is True)


def test_missing_hash_option_uses_environment_without_saving_it(hash_config):
    from ofscraper.utils import hash as hash_util

    hash_config.write_config({})
    settings.update_settings()
    assert hash_util.removes_duplicates()
    normalized = config_prompts.schema.get_current_config_schema(hash_config.open_config())
    assert normalized["advanced_options"]["remove_hash_match"] is None


def test_cdm_menu_can_clear_a_saved_client_id(monkeypatch, tmp_path):
    config_file = config_prompts.config_file
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_file.common_paths, "get_config_path", lambda: path)
    config_file.make_config()
    saved = config_file.open_config()
    saved["cdm_options"]["client-id"] = "old_client_id.bin"
    config_file.write_config(saved)
    monkeypatch.setattr(
        config_prompts.promptClasses,
        "batchConverter",
        lambda *a, **kw: {"key-mode-default": "manual", "client-id": "", "private-key": ""},
    )
    config_file.write_config(config_prompts.cdm_config())
    assert not config_file.open_config()["cdm_options"]["client-id"]


@pytest.mark.parametrize("saved", ["OFF", " off "])
def test_a_saved_off_hash_mode_in_any_case_turns_hashing_off(monkeypatch, hash_config, saved):
    config_file = hash_config
    current = config_file.open_config()
    current["advanced_options"]["remove_hash_match"] = saved
    config_file.write_config(current)
    settings.update_settings()
    assert settings.get_settings().hash is None


def test_ffmpeg_prompt_offers_the_configured_path_not_the_runtime_fallback(monkeypatch):
    asked = {}
    monkeypatch.setattr(config_prompts.config_file, "open_config", lambda: {})
    monkeypatch.setattr(config_prompts.promptClasses, "batchConverter", _answer_with_defaults(asked))
    # config.json has no ffmpeg path; OFSC_FFMPEG_DEFAULT gives one at runtime
    monkeypatch.setattr(config_prompts.data, "get_ffmpeg", lambda config=None: "")
    monkeypatch.setattr(
        settings, "get_settings", lambda: SimpleNamespace(ffmpeg="/from/env/ffmpeg")
    )

    config_prompts.binary_config()

    assert asked["ffmpeg"]["default"] == ""


def test_file_menu_saves_live_overrides_separately(monkeypatch):
    asked = {}
    monkeypatch.setattr(config_prompts.config_file, "open_config", lambda: {})
    monkeypatch.setattr(
        config_prompts.promptClasses, "batchConverter",
        _answer_with_defaults(asked, live_dir_format="Live", filename_collision="overwrite"),
    )
    saved = config_prompts.file_config()
    assert saved["live_options"]["dir_format"] == "Live"
    assert saved["file_options"]["filename_collision"] == "overwrite"
    assert saved["file_options"]["dir_format"] != "Live"


def test_enter_keeps_mixed_case_collision_mode(monkeypatch, tmp_path):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    config_file = config_prompts.config_file
    monkeypatch.setattr(
        config_file.common_paths, "get_config_path", lambda: tmp_path / "config.json"
    )
    config_file.write_config({"file_options": {"filename_collision": "Overwrite"}})
    prompts = config_prompts.promptClasses
    monkeypatch.setattr(prompts.interactive, "require_console", lambda *a: None)
    ask = prompts.batchConverterHelper

    def ask_collision(question, kwargs):
        if question["name"] == "filename_collision":
            return ask(question, kwargs)
        return question["name"], question["default"]

    monkeypatch.setattr(prompts, "batchConverterHelper", ask_collision)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        pipe.send_text("\r")
        saved = config_prompts.file_config()
    assert saved["file_options"]["filename_collision"] == "overwrite"


def test_download_menu_caps_media_per_creator(monkeypatch):
    monkeypatch.setattr(config_prompts.config_file, "open_config", lambda: {})
    monkeypatch.setattr(
        config_prompts.promptClasses, "batchConverter",
        _answer_with_defaults({}, max_post_count=12),
    )
    assert config_prompts.download_config()["download_options"]["max_post_count"] == 12


@pytest.mark.parametrize("desc", [True, False])
def test_sort_prompt_offers_the_current_sort_and_direction(monkeypatch, desc):
    asked = {}
    monkeypatch.setattr(model_prompts.promptClasses, "batchConverter", _answer_with_defaults(asked))
    args = SimpleNamespace(sort="expired", desc=desc)

    result = model_prompts.modify_sort_prompt(args)

    assert asked["type"]["default"] == "expired"
    assert asked["order"]["default"] is (not desc)
    # pressing enter keeps both
    assert (result.sort, result.desc) == ("expired", desc)


@pytest.mark.parametrize("current", [{"a": 1, "b": 2}, {"config": {"a": 1, "b": 2}}])
def test_update_config_full_merges_into_the_config_it_is_given(monkeypatch, current):
    written = []
    monkeypatch.setattr(config_.config_file, "write_config", written.append)
    # read at startup; config.json has changed since
    monkeypatch.setattr(config_, "config", {"stale": True})

    result = config_.update_config_full(current, {"config": {"b": 3}})

    assert result == {"a": 1, "b": 3}
    assert written == [{"a": 1, "b": 3}]
    assert config_.config == {"a": 1, "b": 3}


def test_config_serialization_failure_preserves_file(monkeypatch, tmp_path):
    config_file = config_prompts.config_file
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_file.common_paths, "get_config_path", lambda: path)
    config_file.make_config()
    before = path.read_bytes()
    with pytest.raises(TypeError):
        config_file.write_config({"invalid": object()})
    assert path.read_bytes() == before


def test_read_only_config_cannot_be_replaced(monkeypatch, tmp_path):
    import os

    config_file = config_prompts.config_file
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_file.common_paths, "get_config_path", lambda: path)
    config_file.make_config()
    before = path.read_bytes()
    path.chmod(0o444)
    try:
        if os.access(path, os.W_OK):
            pytest.skip("Current user can write to read-only files")
        with pytest.raises(PermissionError):
            config_file.write_config({"main_profile": "new_profile"})
        assert path.read_bytes() == before
        assert list(tmp_path.iterdir()) == [path]
    finally:
        path.chmod(0o600)


def test_failed_replace_preserves_config(monkeypatch, tmp_path):
    import os

    path = tmp_path / "config.json"
    monkeypatch.setattr(config_.config_file.common_paths, "get_config_path", lambda: path)
    config_.config_file.make_config()
    before = path.read_bytes()
    monkeypatch.setattr(config_, "config", {"old": True})

    def fail(*args):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        config_.update_config_full({}, {"new": True})
    assert config_.config == {"old": True}
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_update_config_full_before_any_read(monkeypatch):
    monkeypatch.setattr(config_.config_file, "write_config", lambda c: None)
    monkeypatch.setattr(config_, "config", None)

    assert config_.update_config_full({"a": 1}, {"a": 2}) == {"a": 2}
    assert config_.config == {"a": 2}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_new_config_follows_the_umask(monkeypatch, tmp_path):
    import os

    config_file = config_prompts.config_file
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_file.common_paths, "get_config_path", lambda: path)
    previous = os.umask(0o022)
    try:
        config_file.make_config()
    finally:
        os.umask(previous)
    # health and Docker checks may read it as another user
    assert path.stat().st_mode & 0o777 == 0o644


def test_a_config_mounted_as_a_single_file_is_still_saved(monkeypatch, tmp_path):
    import errno
    import os

    config_file = config_prompts.config_file
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_file.common_paths, "get_config_path", lambda: path)
    config_file.make_config()

    def replace(src, dst):
        # what Linux says about replacing a mount point
        raise OSError(errno.EBUSY, "Device or resource busy")

    monkeypatch.setattr(os, "replace", replace)
    config_file.write_config({"main_profile": "other_profile"})
    assert '"other_profile"' in path.read_text(encoding="utf-8")
    assert list(tmp_path.iterdir()) == [path]


def test_config_is_synced_and_retries_a_busy_replace(monkeypatch, tmp_path):
    import os

    config_file = config_prompts.config_file
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_file.common_paths, "get_config_path", lambda: path)
    config_file.make_config()
    synced, attempts = [], []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd):
        synced.append(fd)
        real_fsync(fd)

    def replace(src, dst):
        # a reader holding the file open on Windows
        attempts.append(src)
        if len(attempts) < 3:
            raise PermissionError("in use")
        real_replace(src, dst)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    config_file.write_config({"main_profile": "other_profile"})
    assert synced and len(attempts) == 3
    assert '"other_profile"' in path.read_text(encoding="utf-8")
    assert list(tmp_path.iterdir()) == [path]
