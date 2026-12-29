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
from ofscraper.tui.run_config import (
    CHECK_AREA_TO_COMMAND,
    CreatorFilterState,
    CreatorRow,
    RunConfig,
    apply_run_config_to_args,
    build_cli_argv,
    build_cli_command,
    creator_row_from_model,
    filter_and_sort_creators,
    validate_run_config,
)
from ofscraper.tui.state import StatusSnapshot, collect_status_snapshot

__all__ = [
    "CHECK_AREA_TO_COMMAND",
    "CreatorFilterState",
    "CreatorRow",
    "RunConfig",
    "StatusSnapshot",
    "TuiUnavailableError",
    "apply_run_config_to_args",
    "build_cli_argv",
    "build_cli_command",
    "can_run_tui",
    "classic_menu_requested",
    "collect_status_snapshot",
    "creator_row_from_model",
    "filter_and_sort_creators",
    "require_tui",
    "tui_unavailable_reason",
    "validate_run_config",
]
