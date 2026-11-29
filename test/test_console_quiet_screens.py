"""Auth, setup and prompt messages show while a screen has quieted the shared console.

The check table, live_tui and a SUPRESS_*_DISPLAY screen set the shared
console's quiet, so plain prints don't draw over them. Auth, auth-repair and
merge messages print through the never-quiet console, so a missing or broken
auth file is still explained there. So does output a prompt follows (the
model list's info panels, the filter notes, the profile list, the config
summary): metadata mode asks those questions under a SUPRESS_API_DISPLAY
screen, and hidden they'd leave a bare prompt. Other messages honour quiet
(#872).
"""

import io
import sys
from types import SimpleNamespace

import pytest

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.utils.args.globals as global_args
import ofscraper.utils.console as console


@pytest.fixture
def screen(monkeypatch):
    """Normal output, both consoles sent to one buffer, shared console quiet."""
    monkeypatch.setattr(sys, "argv", ["ofscraper"])
    monkeypatch.setattr(global_args, "args", None)
    monkeypatch.setattr(console, "shared_console", None)
    monkeypatch.setattr(console, "other_console", None)
    buf = io.StringIO()
    shared = console.get_shared_console()
    for con in (shared, console.get_other_console()):
        con.file = buf
        con.width = 300
    assert console.get_console() is shared  # normal output uses the shared one
    shared.quiet = True  # what a quieting screen does
    return SimpleNamespace(buf=buf, shared=shared)


class _Stop(Exception):
    pass


def _auth_warning(monkeypatch):
    import ofscraper.utils.auth.utils.warning.warning as warning

    warning.authwarning("auth.json")
    return "For an example of how your auth file should look"


def _missing_auth_file(monkeypatch):
    import ofscraper.utils.auth.utils.error as error

    monkeypatch.setattr(error.make, "make_auth", lambda **k: (None, "quit"))
    assert error.handle_auth_errors(FileNotFoundError()) == "quit"
    return "You don't seem to have an `auth.json` file"


def _merge_needs_backup(monkeypatch):
    import ofscraper.utils.merge as merge

    monkeypatch.setattr(merge.postgres, "enabled", lambda: False)
    monkeypatch.setattr(merge.prompts, "backup_prompt_db", lambda: False)
    merge.merge_runner()
    return "waiting for backup confirmation"


def _active_profile(monkeypatch):
    import ofscraper.utils.profiles.tools as tools

    monkeypatch.setattr(tools.profile_data, "get_active_profile", lambda: "main")
    tools.print_current_profile()
    return "Active profile: main"


def _profile_list(monkeypatch):
    import ofscraper.utils.profiles.tools as tools

    monkeypatch.setattr(tools.profile_data, "get_profile_names", lambda: ["creator1"])
    monkeypatch.setattr(tools.profile_data, "get_active_profile", lambda: "creator1")
    monkeypatch.setattr(
        tools.profile_data, "get_current_config_profile", lambda: "creator1"
    )
    tools.print_profiles()
    # the active and default lines belong to the list, so they show with it
    return "Default config profile: creator1"


def _free_trial_note(monkeypatch):
    import ofscraper.prompts.prompt_groups.model as model

    def stop(*a, **k):
        raise _Stop  # the price question that follows the note

    monkeypatch.setattr(model.promptClasses, "batchConverter", stop)
    with pytest.raises(_Stop):
        model.modify_prices_prompt(SimpleNamespace(free_trial=True))
    return "Free trial is True"


def _promo_note(monkeypatch):
    import ofscraper.prompts.prompt_groups.model as model

    def stop(*a, **k):
        raise _Stop

    monkeypatch.setattr(model.promptClasses, "batchConverter", stop)
    args = SimpleNamespace(current_price="paid", promo_price=None, regular_price=None)
    with pytest.raises(_Stop):
        model.modify_promo_prompt(args)
    return "Please consider disabling price filters"


def _info_panel(name, text):
    """One of the model list's key-bound panels; ENTER returns to the list."""

    def show(monkeypatch):
        import ofscraper.prompts.utils.prompt_helpers as helpers

        monkeypatch.setattr(helpers, "prompt", lambda *a, **k: None)
        fields = (
            "name id renewed_string subscribed_string expired_string "
            "last_seen_formatted sub_price regular_price lowest_promo_claim "
            "lowest_promo_all final_current_price final_promo_price "
            "final_renewal_price final_regular_price"
        )
        model = SimpleNamespace(**{f: "x" for f in fields.split()})
        selection = SimpleNamespace(content_control=SimpleNamespace(selection={"value": model}))
        getattr(helpers, name)(selection)
        return text

    show.__name__ = name
    return show


def _zero_models(monkeypatch):
    import ofscraper.prompts.utils.prompt_helpers as helpers

    calls = iter([[]])

    def choices():
        try:
            return next(calls)
        except StopIteration:
            raise _Stop from None  # the filter menu would be shown again

    monkeypatch.setattr(helpers, "_get_choices", choices)
    with pytest.raises(_Stop):
        helpers.model_funct(SimpleNamespace())
    return "Current filters returned zero models"


def _size_refused(monkeypatch):
    import ofscraper.prompts.utils.size_prompt as size_prompt

    answers = iter([{"n": 5}, {"n_unit": 1}, {"n": 0}])
    monkeypatch.setattr(
        size_prompt.promptClasses, "batchConverter", lambda *a, **k: next(answers)
    )
    size_prompt.ask_size("n", "n: ", "help", 0, maximum=1000, minimum=100)
    return "Enter it again."


def _config_options(monkeypatch):
    import ofscraper.prompts.prompt_groups.config as config

    monkeypatch.setattr(config, "prompt", lambda *a, **k: None)
    config.funct(None)
    return "[General Options]"


@pytest.mark.parametrize(
    "show",
    [
        _auth_warning,
        _missing_auth_file,
        _merge_needs_backup,
        # prompt output: a prompt follows it, so hiding it leaves a bare prompt
        _profile_list,
        _free_trial_note,
        _promo_note,
        _info_panel("model_details", "Original Sub Price"),
        _info_panel("price_info", "current_price =>"),
        _info_panel("sort_info", "sorting by =>"),
        _info_panel("get_current_filters", "subscription =>"),
        _zero_models,
        _size_refused,
        _config_options,
    ],
)
def test_auth_setup_and_prompt_messages_show_while_quiet(monkeypatch, screen, show):
    text = show(monkeypatch)
    assert text in screen.buf.getvalue()


@pytest.mark.parametrize("show", [_active_profile])
def test_other_messages_stay_hidden_while_quiet(monkeypatch, screen, show):
    text = show(monkeypatch)
    assert screen.buf.getvalue() == ""
    # and they do print once the screen lets go of the console
    screen.shared.quiet = None
    show(monkeypatch)
    assert text in screen.buf.getvalue()
