"""Pure-Python state, validation, CLI command builder, and args mapper for the Watch TUI.

This module intentionally does NOT import ``textual`` so it remains
cold-import-safe and easy to unit-test directly.
"""

from __future__ import annotations

import copy
import shlex
from dataclasses import dataclass
from typing import Any, Literal

from ofscraper.tui.run_config import MEDIATYPE_CHOICES

WATCH_AREA_CHOICES: tuple[str, ...] = ("posts", "messages", "live")
WATCH_SCOPE_CHOICES: tuple[str, ...] = ("all", "selected")
_MEDIATYPE_BY_LOWER: dict[str, str] = {mt.lower(): mt for mt in MEDIATYPE_CHOICES}


def default_watch_mediatypes(saved_filter: Any = None) -> tuple[str, ...]:
    """Return initial Watch media types seeded from ``download_options.filter``."""
    if saved_filter is None:
        import ofscraper.utils.config.data as config_data

        saved_filter = config_data.get_filter()
    if isinstance(saved_filter, (list, tuple, set)):
        picked = tuple(
            _MEDIATYPE_BY_LOWER[str(item).strip().lower()]
            for item in saved_filter
            if str(item).strip().lower() in _MEDIATYPE_BY_LOWER
        )
        # Deduplicate while preserving canonical order
        if picked:
            return tuple(mt for mt in MEDIATYPE_CHOICES if mt in picked)
    return MEDIATYPE_CHOICES


def default_watch_config() -> WatchConfig:
    """Build a :class:`WatchConfig` initialized from saved config defaults."""
    return WatchConfig(mediatypes=default_watch_mediatypes())


@dataclass(frozen=True, slots=True)
class WatchConfig:
    """User-selected options for a first-class Watch session."""

    creator_scope: Literal["all", "selected"] = "all"
    usernames: tuple[str, ...] = ()
    watch_posts: bool = True
    watch_messages: bool = True
    watch_live: bool = True
    mediatypes: tuple[str, ...] = MEDIATYPE_CHOICES
    live_chat: bool = False
    live_view: bool = False
    mark_read: bool = False
    fansly_interval_minutes: int = 30

    @property
    def selected_areas(self) -> tuple[str, ...]:
        out: list[str] = []
        if self.watch_posts:
            out.append("posts")
        if self.watch_messages:
            out.append("messages")
        if self.watch_live:
            out.append("live")
        return tuple(out)

    @property
    def watches_content(self) -> bool:
        return self.watch_posts or self.watch_messages


def validate_watch_config(config: WatchConfig, *, is_fansly: bool = False) -> list[str]:
    """Return human-readable validation errors for ``config`` (empty when valid)."""
    errors: list[str] = []
    if not config.selected_areas:
        errors.append("Select at least one thing to watch (New Posts, New Messages, or Livestreams).")
    if config.creator_scope == "selected" and not config.usernames:
        errors.append("Select at least one creator, or switch to All active creators.")
    if config.watches_content and not config.mediatypes:
        errors.append("Select at least one media type (Images, Videos, or Audios).")
    if is_fansly and config.watches_content and config.fansly_interval_minutes < 1:
        errors.append("Check interval must be at least 1 minute.")
    return errors


def build_watch_cli_argv(
    config: WatchConfig,
    *,
    is_fansly: bool = False,
) -> list[str]:
    """Build the equivalent ``ofscraper watch ...`` CLI argv list for preview."""
    argv: list[str] = ["ofscraper", "watch"]
    if config.creator_scope == "selected" and config.usernames:
        argv.extend(config.usernames)
    areas = config.selected_areas
    if areas and set(areas) != set(WATCH_AREA_CHOICES):
        argv.extend(["--areas", ",".join(areas)])
    if config.watches_content and config.mediatypes and set(config.mediatypes) != set(MEDIATYPE_CHOICES):
        argv.extend(["--mediatype", ",".join(m.lower() for m in config.mediatypes)])
    if config.watch_live:
        if config.live_chat:
            argv.append("--live-chat")
        if config.live_view and not is_fansly:
            argv.append("--live-view")
    if config.mark_read and not is_fansly:
        targets = "all" if config.creator_scope == "all" else ",".join(config.usernames)
        if targets:
            argv.extend(["--mark-read", targets])
    if is_fansly and config.watches_content and config.fansly_interval_minutes != 30:
        argv.extend(["--watch-interval", str(config.fansly_interval_minutes)])
    argv.append("--tui")
    return argv


def build_watch_cli_command(
    config: WatchConfig,
    *,
    is_fansly: bool = False,
) -> str:
    """Return a shell-quoted preview of the equivalent ``ofscraper watch`` command."""
    return shlex.join(build_watch_cli_argv(config, is_fansly=is_fansly))


def apply_watch_config_to_args(base_args: Any, config: WatchConfig) -> Any:
    """Return a copy of Click-parsed ``base_args`` configured for ``config``."""
    args = copy.deepcopy(base_args)
    args.live_tui = True
    args.live_watch = True
    args.live = False
    args.actions = []
    args.watch_areas = config.selected_areas

    if config.creator_scope == "all":
        args.usernames = ["ALL"]
        dl_targets = ["all"]
        args.watch_ignore_saved_list = False
    else:
        names = list(config.usernames)
        args.usernames = names
        dl_targets = names
        args.watch_ignore_saved_list = True

    args.download_new = dl_targets if config.watches_content else []
    args.mediatypes = list(config.mediatypes) if config.watches_content else []
    args.live_chat = bool(config.watch_live and config.live_chat)
    args.live_view = bool(config.watch_live and config.live_view)
    args.mark_read = dl_targets if config.mark_read else []
    # the box on the screen decides, not the list in config.json
    args.watch_ignore_saved_mark_read = True
    args.watch_interval = max(1, int(config.fansly_interval_minutes))
    return args
