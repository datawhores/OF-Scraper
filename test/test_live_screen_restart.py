"""stop_live_screen() and the last frame of the live display (#420, #421).

The shared console here writes to a StringIO, so it isn't a terminal: rich
prints the live display only when it stops, and only if it isn't transient.
What lands in the StringIO is the frame that would be left on screen.
"""

import io

import pytest
from rich.console import Console, Group
from rich.panel import Panel
from rich.progress import Progress, TextColumn
from rich.text import Text

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.utils.console as console
import ofscraper.utils.live.empty as empty
import ofscraper.utils.live.live as live_mod
import ofscraper.utils.live.screens as screens


@pytest.fixture
def shared(monkeypatch):
    """A fresh shared console writing to a StringIO, and a live display on it."""
    monkeypatch.setattr(console, "shared_console", None)
    real = console.get_shared_console()
    real.file = io.StringIO()
    real.width = 60
    monkeypatch.setattr(live_mod, "live", None)
    live_mod.get_live()
    monkeypatch.setattr(empty.time, "sleep", lambda s: None)
    yield real
    live = live_mod.live
    if live is not None and live.is_started:
        live.stop()


def _activity_panel():
    """An "Activity Progress" panel like the menu's, with its own progress."""
    progress = Progress(TextColumn("{task.description}"))
    task = progress.add_task("Getting models", visible=False)
    return progress, task, Group(Panel(progress, title="Activity Progress"))


def _start(layout):
    live = live_mod.get_live()
    live.update(layout)
    live.start()
    return live


def _shown(live):
    """The text the live display draws now."""
    out = Console(file=io.StringIO(), width=60)
    out.print(live.get_renderable())
    return out.file.getvalue()


def _panel(text):
    progress = Progress(TextColumn("{task.description}"))
    progress.add_task(text)
    return Group(Panel(progress))


def _prompt_via_stop_live_screen():
    return screens.stop_live_screen()


def _prompt_via_prompt_live():
    return empty.prompt_live()


@pytest.mark.parametrize(
    "prompt", [_prompt_via_stop_live_screen, _prompt_via_prompt_live]
)
def test_a_prompt_inside_a_screen_then_the_screen_closes(shared, prompt):
    """Closing a screen puts the outer layout back on the running display.

    The prompt replaces the live display with a new one, so the screen has
    to put its layout back on that one, not on the display it opened on.
    """
    _start(_panel("outer layout"))
    with screens.ProgressLayoutManager(layout=_panel("inner layout")):
        with prompt():
            pass
        assert "inner layout" in _shown(live_mod.live)
    assert live_mod.live.is_started
    shown = _shown(live_mod.live)
    assert "outer layout" in shown
    assert "inner layout" not in shown


def test_live_display_runs_again_after_the_screen(shared):
    progress, task, layout = _activity_panel()
    progress.update(task, visible=True)
    _start(layout)
    with screens.stop_live_screen():
        # stopped while the prompt is shown
        assert live_mod.live is None or not live_mod.live.is_started
    assert live_mod.live is not None
    assert live_mod.live.is_started
    # with the same panels
    assert live_mod.live.get_renderable() is layout


def test_nested_screens_restart_the_live_display(shared):
    _, _, layout = _activity_panel()
    _start(layout)
    with screens.stop_live_screen():
        with screens.stop_live_screen():
            pass
    assert live_mod.live.is_started
    assert live_mod.live.get_renderable() is layout


def test_live_display_restarts_after_an_error(shared):
    _, _, layout = _activity_panel()
    _start(layout)
    with pytest.raises(ValueError):
        with screens.stop_live_screen():
            raise ValueError("the prompt failed")
    assert live_mod.live.is_started


def test_a_display_started_inside_is_kept(shared):
    _, _, layout = _activity_panel()
    _start(layout)
    with screens.stop_live_screen():
        inner = live_mod.get_live()
        inner.update("the run's own screen")
        inner.start()
    # the run's display is left running, not replaced
    assert live_mod.live is inner
    assert inner.is_started


def test_no_live_display_running(shared):
    with screens.stop_live_screen():
        pass
    assert not live_mod.get_live().is_started
    assert shared.file.getvalue() == ""


def test_no_empty_panel_before_a_prompt(shared):
    # every task hidden, as clear_tasks_by_name leaves it after a run
    _, _, layout = _activity_panel()
    _start(layout)
    with screens.stop_live_screen():
        assert "Activity Progress" not in shared.file.getvalue()
    assert "Activity Progress" not in shared.file.getvalue()


def test_no_empty_panel_before_a_menu_prompt(shared):
    _, _, layout = _activity_panel()
    _start(layout)
    with empty.prompt_live():
        assert "Activity Progress" not in shared.file.getvalue()


def test_progress_that_shows_something_is_kept(shared):
    progress, task, layout = _activity_panel()
    progress.update(task, visible=True)
    _start(layout)
    with screens.stop_live_screen():
        frame = shared.file.getvalue()
    assert "Activity Progress" in frame
    assert "Getting models" in frame


def test_menu_run_then_prompt_leaves_no_empty_panel(shared):
    """A run from the menu, then the next prompt (the #421 report)."""
    import ofscraper.utils.live.updater as updater

    with empty.prompt_live():  # the main menu prompt
        pass
    with screens.stop_live_screen(clear="all"):  # scraperManager.runner
        with screens.setup_live("main_activity"):
            updater.activity.update_task(description="Scraping", visible=True)
    with empty.prompt_live():  # back at the main menu
        pass
    assert "Activity Progress" not in shared.file.getvalue()
    assert live_mod.live.is_started


@pytest.mark.parametrize(
    "renderable, expected",
    [
        (None, False),
        ("", False),
        ("  ", False),
        ("text", True),
        (Panel(""), False),
        (Group(Panel(Group("")), Panel("")), False),
        (Group(Panel(""), Panel("text")), True),
        (object(), True),
    ],
)
def test_shows_something(renderable, expected):
    assert live_mod.shows_something(renderable) is expected


def test_shows_something_follows_the_tasks():
    progress, task, layout = _activity_panel()
    assert not live_mod.shows_something(layout)
    progress.update(task, visible=True)
    assert live_mod.shows_something(layout)


def _depth(renderable):
    """How many Groups and Panels are nested around the innermost content."""
    depth = 0
    while isinstance(renderable, (Group, Panel)):
        if isinstance(renderable, Panel):
            renderable = renderable.renderable
        elif len(renderable.renderables) == 1:
            renderable = renderable.renderables[0]
        else:
            break
        depth += 1
    return depth


def test_screens_do_not_nest_the_layout_they_revert_to(shared):
    """Each screen and prompt restored the live display wrapped in one more
    Group (rich's Live.renderable wraps a started display's content), so a
    long daemon run built a tower thousands deep and stop_live() hit
    RecursionError walking it."""
    _, _, layout = _activity_panel()
    live = _start(layout)
    before = _depth(live.get_renderable())
    for _ in range(3000):
        with screens.setup_live("api"):
            pass
        with empty.prompt_live():
            pass
    live = live_mod.get_live()
    assert _depth(live.get_renderable()) == before
    with screens.stop_live_screen(clear="all"):
        pass


def test_shows_something_handles_a_deep_tree():
    """A tree deeper than the recursion limit doesn't raise."""
    renderable = Panel(Text(""))
    for _ in range(5000):
        renderable = Group(renderable)
    assert live_mod.shows_something(renderable) is False
    assert live_mod.shows_something(Group(renderable, "x")) is True


@pytest.mark.parametrize("exc_type", [KeyboardInterrupt, SystemExit])
def test_prompt_live_does_not_restart_on_interrupt(shared, exc_type):
    _, _, layout = _activity_panel()
    _start(layout)
    with pytest.raises(exc_type):
        with empty.prompt_live():
            raise exc_type()
    assert live_mod.live is None or not live_mod.live.is_started


@pytest.mark.parametrize("exc_type", [KeyboardInterrupt, SystemExit])
def test_stop_live_screen_does_not_restart_on_interrupt(shared, exc_type):
    _, _, layout = _activity_panel()
    _start(layout)
    with pytest.raises(exc_type):
        with screens.stop_live_screen():
            raise exc_type()
    assert live_mod.live is None or not live_mod.live.is_started


@pytest.mark.parametrize("method", ["shutdown", "forcedShutDown"])
def test_exit_shutdown_stops_live_and_restores_cursor(shared, monkeypatch, method):
    import ofscraper.main.close.exit as exit_manager

    monkeypatch.setattr(exit_manager.time, "sleep", lambda s: None)
    monkeypatch.setattr(exit_manager.close_log, "gracefulClose", lambda: None)
    monkeypatch.setattr(exit_manager, "closeThreadExecutor", lambda: None)
    monkeypatch.setattr(exit_manager, "closeCache", lambda: None)

    cursor_calls = []
    real_show = shared.show_cursor

    def record_show(show=True):
        cursor_calls.append(show)
        return real_show(show)

    monkeypatch.setattr(shared, "show_cursor", record_show)

    _, _, layout = _activity_panel()
    _start(layout)
    assert live_mod.live.is_started

    getattr(exit_manager, method)()

    assert live_mod.live is None or not live_mod.live.is_started
    assert cursor_calls and cursor_calls[-1] is True


# ----------------------------------------------------------------------
# quiet_while_tui_runs: app code run while a Textual screen owns the terminal
# ----------------------------------------------------------------------


def test_a_live_display_started_inside_the_tui_block_is_stopped(shared):
    assert not live_mod.get_live().is_started
    with screens.quiet_while_tui_runs():
        assert shared.quiet
        # what sync_models() and the scraper do: start the live display
        with screens.ProgressLayoutManager(Group(Text("x"))):
            pass
        assert live_mod.get_live().is_started
    # its refresh thread must not keep drawing over the TUI
    assert live_mod.live is None or not live_mod.live.is_started


def test_the_tui_block_puts_back_quiet_as_it_was(shared):
    # unset: quiet follows the output options
    assert shared._quiet_override is None
    with screens.quiet_while_tui_runs():
        pass
    assert shared._quiet_override is None
    shared.quiet = True
    with screens.quiet_while_tui_runs():
        pass
    assert shared._quiet_override is True


def test_the_tui_block_cleans_up_when_the_body_fails(shared):
    with pytest.raises(RuntimeError):
        with screens.quiet_while_tui_runs():
            live_mod.get_live().start()
            raise RuntimeError("boom")
    assert live_mod.live is None or not live_mod.live.is_started
    assert shared._quiet_override is None


def test_no_prompt_is_asked_while_a_tui_screen_owns_the_terminal(shared, monkeypatch):
    import ofscraper.utils.interactive as interactive

    class _Terminal(io.StringIO):
        def isatty(self):
            return True

    # a real terminal on both streams, so only the TUI can make it refuse
    monkeypatch.setattr("sys.stdin", _Terminal())
    monkeypatch.setattr("sys.stdout", _Terminal())
    assert interactive.is_interactive()
    with screens.quiet_while_tui_runs():
        assert not interactive.is_interactive()
        with pytest.raises(interactive.NoConsoleError):
            interactive.require_console("Is the auth information correct")
    # a suspended TUI (quiet=False) hands the terminal back, so prompts follow
    # the terminal as usual
    with screens.quiet_while_tui_runs(quiet=False):
        assert interactive.is_interactive()
    assert interactive.is_interactive()
