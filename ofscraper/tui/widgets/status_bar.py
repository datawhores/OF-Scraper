"""Persistent top status bar widget for OF-Scraper TUI screens."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.events import Resize
from textual.widgets import Static

from ofscraper.tui.state import AUTH_ERR, AUTH_OK, AUTH_WARN, StatusSnapshot
from ofscraper.tui.theme import COMPACT_WIDTH

_AUTH_PILL_CLASSES = {
    AUTH_OK: "ofsc_pill_ok",
    AUTH_WARN: "ofsc_pill_warn",
    AUTH_ERR: "ofsc_pill_err",
}
_ALL_PILL_CLASSES = ("ofsc_pill_ok", "ofsc_pill_warn", "ofsc_pill_err", "ofsc_pill_muted")


class StatusBar(Horizontal):
    """Top bar displaying Site, Profile, Auth status, DB backend, and Version."""

    def __init__(
        self,
        snapshot: StatusSnapshot,
        *,
        widget_id: str = "ofsc_status_bar",
    ) -> None:
        super().__init__(id=widget_id)
        self._snapshot = snapshot
        self._compact = False

    @property
    def snapshot(self) -> StatusSnapshot:
        return self._snapshot

    @property
    def is_compact(self) -> bool:
        return self._compact

    def compose(self) -> ComposeResult:
        yield Static("", id="ofsc_status_left", classes="ofsc_status_seg")
        yield Static("", id="ofsc_status_auth", classes="ofsc_pill ofsc_pill_muted")
        yield Static("", classes="ofsc_status_spacer")
        yield Static("", id="ofsc_status_right", classes="ofsc_status_seg")

    def on_mount(self) -> None:
        self._sync_compact(self.size.width or (self.app.size.width if self.app else COMPACT_WIDTH))
        self._render_snapshot()

    def on_resize(self, event: Resize) -> None:
        if self._sync_compact(event.size.width):
            self._render_snapshot()

    def update_snapshot(self, snapshot: StatusSnapshot) -> None:
        """Replace the displayed status snapshot and refresh labels."""
        self._snapshot = snapshot
        if self.is_mounted:
            self._render_snapshot()

    def _sync_compact(self, width: int) -> bool:
        compact = 0 < width < COMPACT_WIDTH
        if compact == self._compact:
            return False
        self._compact = compact
        self.set_class(compact, "-compact")
        return True

    def _render_snapshot(self) -> None:
        snap = self._snapshot
        left = self.query_one("#ofsc_status_left", Static)
        auth = self.query_one("#ofsc_status_auth", Static)
        right = self.query_one("#ofsc_status_right", Static)

        if self._compact:
            left.update(f"{snap.site} | {snap.profile}")
            auth.update(f"Auth: {snap.auth_status}")
            right.update(f"v{snap.version}")
        else:
            left.update(f"Site: {snap.site}  |  Profile: {snap.profile}  |  DB: {snap.db_backend}")
            auth.update(f"Auth: {snap.auth_status}")
            right.update(f"{snap.dist_name} {snap.version}")

        target_cls = _AUTH_PILL_CLASSES.get(snap.auth_level, "ofsc_pill_muted")
        for cls in _ALL_PILL_CLASSES:
            auth.set_class(cls == target_cls, cls)
