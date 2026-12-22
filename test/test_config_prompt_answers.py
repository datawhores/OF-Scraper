"""Config and sort prompts: what they offer as defaults and what they save (#860)."""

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


def test_update_config_full_before_any_read(monkeypatch):
    monkeypatch.setattr(config_.config_file, "write_config", lambda c: None)
    monkeypatch.setattr(config_, "config", None)

    assert config_.update_config_full({"a": 1}, {"a": 2}) == {"a": 2}
    assert config_.config == {"a": 2}
