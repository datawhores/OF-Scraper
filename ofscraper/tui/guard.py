"""TTY and flag guards for launching Textual TUI screens safely."""

from __future__ import annotations

import sys

import ofscraper.utils.interactive as interactive


class TuiUnavailableError(RuntimeError):
    """Raised when a Textual TUI cannot run in the current environment."""


def classic_menu_requested() -> bool:
    """Return True when ``OFSC_CLASSIC_MENU`` opts out of the Textual shell."""
    import ofscraper.utils.of_env.of_env as of_env

    return bool(of_env.getattr("CLASSIC_MENU"))


def _stream_is_tty(stream) -> bool:
    try:
        return stream is not None and bool(stream.isatty())
    except (AttributeError, ValueError):
        return False


def tui_unavailable_reason(
    *,
    no_rich: bool | None = None,
    no_live_screen: bool | None = None,
    classic_menu: bool | None = None,
    stdin_tty: bool | None = None,
    stdout_tty: bool | None = None,
) -> str | None:
    """Return a plain-English reason if Textual cannot run, else ``None``.

    Explicit keyword arguments override environment/settings lookups so callers
    and tests can check availability without triggering settings initialization.
    """
    if classic_menu is None:
        classic_menu = classic_menu_requested()
    if classic_menu:
        return "OFSC_CLASSIC_MENU is enabled"

    if no_rich is None or no_live_screen is None:
        import ofscraper.utils.settings as settings

        current = settings.get_settings()
        if no_rich is None:
            no_rich = bool(getattr(current, "no_rich", False))
        if no_live_screen is None:
            no_live_screen = bool(getattr(current, "no_live_screen", False))

    if no_rich:
        return "--no-rich is active"
    if no_live_screen:
        return "--no-live-screen is active"

    if stdin_tty is None:
        stdin_tty = interactive.is_interactive()
    if not stdin_tty:
        return "stdin is not an interactive terminal"

    if stdout_tty is None:
        stdout_tty = _stream_is_tty(sys.stdout)
    if not stdout_tty:
        return "stdout is not an interactive terminal"

    return None


def can_run_tui(
    *,
    no_rich: bool | None = None,
    no_live_screen: bool | None = None,
    classic_menu: bool | None = None,
    stdin_tty: bool | None = None,
    stdout_tty: bool | None = None,
) -> bool:
    """Return True when the current terminal and options allow a Textual TUI."""
    return (
        tui_unavailable_reason(
            no_rich=no_rich,
            no_live_screen=no_live_screen,
            classic_menu=classic_menu,
            stdin_tty=stdin_tty,
            stdout_tty=stdout_tty,
        )
        is None
    )


def require_tui(
    feature: str = "Interactive TUI",
    *,
    no_rich: bool | None = None,
    no_live_screen: bool | None = None,
    classic_menu: bool | None = None,
    stdin_tty: bool | None = None,
    stdout_tty: bool | None = None,
) -> None:
    """Raise :class:`TuiUnavailableError` if Textual cannot run."""
    reason = tui_unavailable_reason(
        no_rich=no_rich,
        no_live_screen=no_live_screen,
        classic_menu=classic_menu,
        stdin_tty=stdin_tty,
        stdout_tty=stdout_tty,
    )
    if reason is not None:
        raise TuiUnavailableError(f"{feature} is unavailable because {reason}.")
