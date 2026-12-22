"""The menus say on screen which key selects an item or submits pasted text."""

from contextlib import nullcontext
from threading import Timer
from types import SimpleNamespace

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.formatted_text import fragment_list_to_text, to_formatted_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.validation import ValidationError

import ofscraper.main.open.load  # noqa: F401 (import order, see conftest)
import ofscraper.prompts.prompt_validators as prompt_validators
import ofscraper.prompts.promptConvert as convert


@pytest.fixture
def terminal(monkeypatch):
    monkeypatch.setattr(convert.interactive, "require_console", lambda *a: None)
    monkeypatch.setattr(convert, "prompt_live", nullcontext)
    monkeypatch.setattr(convert, "clear", lambda: None)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        yield pipe


@pytest.fixture
def shown(monkeypatch):
    """the prompts that were opened"""
    prompts = []
    clear_on_resize = convert.clear_on_resize

    def note(prompt):
        prompts.append(prompt)
        clear_on_resize(prompt)

    monkeypatch.setattr(convert, "clear_on_resize", note)
    return prompts


def _ask(terminal, name, keys, **kwargs):
    # the second Enter lets a prompt that didn't take the keys end too
    fallback = Timer(3, terminal.send_text, ["\t\r \r"])
    fallback.start()
    terminal.send_text(keys)
    answer = getattr(convert, name)(message="pick", **kwargs)
    fallback.cancel()
    return answer


@pytest.mark.parametrize(
    "name,kwargs", [("getFuzzySelection", {"multiselect": True}), ("checkbox", {})]
)
def test_a_multiple_choice_names_the_select_key(terminal, shown, name, kwargs):
    answer = _ask(terminal, name, "\t\r", choices=["one", "two"], **kwargs)
    assert answer == ["one"]  # Tab, then Enter, as the hint says
    assert "TAB: SELECT" in shown[0]._long_instruction


def test_a_single_choice_does_not(terminal, shown):
    answer = _ask(terminal, "getFuzzySelection", "\r", choices=["one", "two"])
    assert answer == "one"
    assert "TAB: SELECT" not in shown[0]._long_instruction


def test_a_pasted_text_names_the_submit_keys(terminal, shown):
    answer = _ask(terminal, "multiline_input_prompt", '{"a":\r1} \r', multiline=True)
    assert answer.strip() == '{"a":\n1}'  # Enter alone is a new line
    toolbar = fragment_list_to_text(to_formatted_text(shown[0]._session.bottom_toolbar))
    assert "SPACE, THEN ENTER: SUBMIT" in toolbar


def test_selecting_nothing_says_which_key_selects():
    with pytest.raises(ValidationError, match="Tab.*Enter"):
        prompt_validators.emptyListValidator().validate(SimpleNamespace(text=[], cursor_position=0))
