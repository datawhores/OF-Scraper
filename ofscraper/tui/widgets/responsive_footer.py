"""Responsive Textual Footer that compacts and adapts to narrow terminals."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.events import Resize
from textual.widgets import Footer
from textual.widgets._footer import FooterKey

COMPACT_FOOTER_WIDTH = 120
HIDE_NUMBER_KEYS_WIDTH = 104
_NUMBER_KEYS = frozenset({"1", "2", "3", "4", "5", "6"})


class ResponsiveFooter(Footer):
    """A :class:`~textual.widgets.Footer` that:

    - omits Textual's generic command palette hint;
    - switches to compact spacing below ``COMPACT_FOOTER_WIDTH``;
    - drops redundant ``1``–``6`` workspace hints below ``HIDE_NUMBER_KEYS_WIDTH`` (the keys still work).
    """

    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("show_command_palette", False)
        super().__init__(*args, **kwargs)
        self._hide_number_keys: bool = False

    def on_mount(self) -> None:
        width = self.size.width or (self.app.size.width if self.app else 0)
        self._sync_width(width)

    def on_resize(self, event: Resize) -> None:
        self._sync_width(event.size.width)

    def _sync_width(self, width: int) -> None:
        if width <= 0:
            return
        self.compact = width < COMPACT_FOOTER_WIDTH
        want_hide_numbers = width < HIDE_NUMBER_KEYS_WIDTH
        if want_hide_numbers != self._hide_number_keys:
            self._hide_number_keys = want_hide_numbers
            if self.is_mounted:
                self.refresh(recompose=True)

    def compose(self) -> ComposeResult:
        for widget in super().compose():
            if (
                self._hide_number_keys
                and isinstance(widget, FooterKey)
                and widget.key in _NUMBER_KEYS
            ):
                continue
            yield widget
