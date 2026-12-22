"""Option on a Mac types a character, where Alt elsewhere sends Esc and the key (#152)."""

import importlib
import sys
from contextlib import nullcontext
from threading import Timer

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

import ofscraper.main.open.load  # noqa: F401 (import order, see conftest)
import ofscraper.prompts.prompt_strings as prompt_strings
import ofscraper.prompts.promptConvert as convert


@pytest.fixture
def terminal(monkeypatch):
    monkeypatch.setattr(convert.interactive, "require_console", lambda *a: None)
    monkeypatch.setattr(convert, "prompt_live", nullcontext)
    monkeypatch.setattr(convert, "clear", lambda: None)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        yield pipe


@pytest.mark.parametrize("sent", ["\x1b{key}", "{character}"], ids=["alt", "option"])
@pytest.mark.parametrize("key,character", [("x", "≈"), ("d", "∂"), ("v", "√"), ("b", "∫")])
def test_each_alt_key_works_both_ways(terminal, sent, key, character):
    pressed = []

    def note(name, prompt=None):
        pressed.append(name)
        # the answer to the question that is shown again
        Timer(0.2, terminal.send_text, ["\r"]).start()
        return prompt

    # without the key, this answers the question, so a failure doesn't hang
    fallback = Timer(3, terminal.send_text, ["\x15\r"])
    fallback.start()
    terminal.send_text(sent.format(key=key, character=character))
    answer = convert.getFuzzySelection(
        choices=["one", "two"],
        altx=lambda prompt: note("x", prompt),
        altd=lambda prompt: note("d", prompt),
        altv=lambda: note("v"),
        additional_keys={"Alt-B": lambda prompt: note("b", prompt)},
        message="pick",
    )
    fallback.cancel()
    assert pressed == [key]
    assert answer == "one"


@pytest.mark.parametrize("platform,name", [("darwin", "OPTION+"), ("linux", "ALT+"), ("win32", "ALT+")])
def test_the_help_names_the_key_as_the_keyboard_does(monkeypatch, platform, name):
    monkeypatch.setattr(sys, "platform", platform)
    try:
        strings = importlib.reload(prompt_strings)
        for text in (strings.MODEL_SELECT, strings.KEY_BOARD, strings.PRICE_DETAILS, strings.MODEL_FUZZY):
            assert name in text
            assert ("ALT+" in text) is (name == "ALT+")
    finally:
        monkeypatch.undo()
        importlib.reload(prompt_strings)
