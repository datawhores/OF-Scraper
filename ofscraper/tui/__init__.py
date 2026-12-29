"""Shared Textual TUI shell primitives for OF-Scraper.

Importing this package is cold-import-safe and does not import ``textual`` or
parse CLI arguments. Textual widgets live under :mod:`ofscraper.tui.widgets`
and :mod:`ofscraper.tui.theme` and should be imported lazily when launching a
TUI screen.
"""

from __future__ import annotations

from ofscraper.tui.guard import (
    TuiUnavailableError,
    can_run_tui,
    classic_menu_requested,
    require_tui,
    tui_unavailable_reason,
)
from ofscraper.tui.state import StatusSnapshot, collect_status_snapshot

__all__ = [
    "StatusSnapshot",
    "TuiUnavailableError",
    "can_run_tui",
    "classic_menu_requested",
    "collect_status_snapshot",
    "require_tui",
    "tui_unavailable_reason",
]
