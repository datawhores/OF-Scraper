"""Reusable Textual widgets for OF-Scraper TUI screens."""

from __future__ import annotations

from ofscraper.tui.widgets.modals import (
    ChoiceModal,
    ConfirmModal,
    SiteSwitchModal,
    TextInputModal,
)
from ofscraper.tui.widgets.responsive_footer import ResponsiveFooter
from ofscraper.tui.widgets.status_bar import StatusBar

__all__ = [
    "ChoiceModal",
    "ConfirmModal",
    "ResponsiveFooter",
    "SiteSwitchModal",
    "StatusBar",
    "TextInputModal",
]
