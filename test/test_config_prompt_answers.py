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
