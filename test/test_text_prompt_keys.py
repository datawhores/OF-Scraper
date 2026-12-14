"""Typing into a text prompt: only Enter answers it.

Text prompts used the select keys, where space (and Home, End, Page Up,
Page Down) answers. Typing a User-Agent stopped at its first space,
"Mozilla/5.0", and the rest of the typing went on into the next prompts:
the auth flow seemed to skip the User-Agent question and the saved login
failed. A paste the terminal sends as one block (bracketed paste) wasn't
affected, which is why it was hard to reproduce.
"""

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.prompts.promptConvert as promptConvert
import ofscraper.utils.interactive as interactive

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"
HOME = "\x1b[H"
END = "\x1b[F"


@pytest.fixture(autouse=True)
def console(monkeypatch):
    monkeypatch.setattr(interactive, "require_console", lambda *a, **k: None)


def answer(prompt, keys, **kwargs):
    with create_pipe_input() as inp, create_app_session(
        input=inp, output=DummyOutput()
    ):
        inp.send_text(keys)
        return prompt(message="question", **kwargs)


@pytest.mark.parametrize("secret", [False, True])
def test_a_typed_user_agent_is_kept_whole(secret):
    assert answer(promptConvert.input_prompt, UA + "\r", secret=secret) == UA


def test_a_pasted_user_agent_is_kept_whole():
    assert answer(promptConvert.input_prompt, f"\x1b[200~{UA}\x1b[201~\r") == UA


def test_home_and_end_move_the_cursor():
    assert answer(promptConvert.input_prompt, "bc" + HOME + "a" + END + "d\r") == "abcd"


def test_a_typed_path_with_a_space_is_kept_whole():
    assert answer(promptConvert.file_type, "/media/My Videos\r") == "/media/My Videos"


def test_the_help_says_only_enter_submits_text():
    # Alt+V shows it; number prompts still answer with the select keys
    text_help = promptConvert.get_default_instructions(promptConvert.input_prompt)
    assert "SPACE" not in text_help and "PAGEDOWN" not in text_help
    assert "HIT ENTER to submit text" in text_help
    number_help = promptConvert.get_default_instructions(promptConvert.number_type)
    assert "SPACE" in number_help
