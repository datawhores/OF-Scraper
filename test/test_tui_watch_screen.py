"""Tests for the first-class Watch TUI config model and WatchScreen."""

from __future__ import annotations

import asyncio

from ofscraper.tui.run_config import CreatorRow
from ofscraper.tui.watch_config import (
    WatchConfig,
    apply_watch_config_to_args,
    build_watch_cli_argv,
    build_watch_cli_command,
    validate_watch_config,
)
from ofscraper.tui.watch_screen import WatchApp
from ofscraper.utils.args.main import AutoDotDict
from ofscraper.utils.args.parse.commands.main import program


def _sample_creators() -> list[CreatorRow]:
    return [
        CreatorRow(username="a_creator", active=True, price=0.0, lists=("VIP",)),
        CreatorRow(username="b_creator", active=True, price=9.99, lists=()),
        CreatorRow(username="c_creator", active=False, price=4.99, lists=()),
    ]


def test_watch_config_validation_and_cli_preview():
    default_cfg = WatchConfig()
    assert validate_watch_config(default_cfg) == []
    assert build_watch_cli_argv(default_cfg) == ["ofscraper", "watch", "--tui"]

    # Nothing selected to watch
    empty_areas = WatchConfig(watch_posts=False, watch_messages=False, watch_live=False)
    assert any("at least one thing" in e for e in validate_watch_config(empty_areas))

    # Selected scope with no creators
    no_creators = WatchConfig(creator_scope="selected", usernames=())
    assert any("at least one creator" in e for e in validate_watch_config(no_creators))

    # Posts/messages enabled with no media types
    no_media = WatchConfig(watch_posts=True, watch_messages=False, watch_live=False, mediatypes=())
    assert any("at least one media type" in e for e in validate_watch_config(no_media))

    # Livestreams only does NOT require media types
    live_only = WatchConfig(watch_posts=False, watch_messages=False, watch_live=True, mediatypes=())
    assert validate_watch_config(live_only) == []

    # Specific creators, messages only, videos only
    custom = WatchConfig(
        creator_scope="selected",
        usernames=("a_creator", "b_creator"),
        watch_posts=False,
        watch_messages=True,
        watch_live=False,
        mediatypes=("Videos",),
        mark_read=True,
    )
    cmd = build_watch_cli_command(custom)
    assert "ofscraper watch a_creator b_creator" in cmd
    assert "--areas messages" in cmd
    assert "--mediatype videos" in cmd
    assert "--mark-read a_creator,b_creator" in cmd


def test_apply_watch_config_to_args():
    parsed, command = program.main([], standalone_mode=False, prog_name="OF-Scraper")
    base = AutoDotDict(parsed, command=command)

    cfg = WatchConfig(
        creator_scope="selected",
        usernames=("a_creator",),
        watch_posts=True,
        watch_messages=False,
        watch_live=False,
        mediatypes=("Videos", "Images"),
        live_chat=True,  # ignored when watch_live is False
        mark_read=True,
    )
    applied = apply_watch_config_to_args(base, cfg)
    assert applied.live_tui is True
    assert applied.live_watch is True
    assert applied.live is False
    assert applied.watch_areas == ("posts",)
    assert applied.usernames == ["a_creator"]
    assert applied.download_new == ["a_creator"]
    assert applied.mediatypes == ["Videos", "Images"]
    assert applied.live_chat is False
    assert applied.mark_read == ["a_creator"]


def test_watch_screen_toggle_areas_mediatypes_and_creators():
    async def _run() -> WatchConfig | None:
        app = WatchApp(_sample_creators())
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            # Uncheck Livestreams and New Posts -> Messages only
            await pilot.click("#watch_area_live")
            await pilot.click("#watch_area_posts")
            await pilot.pause()
            # Uncheck Images and Audios -> Videos only
            await pilot.click("#watch_mt_images")
            await pilot.click("#watch_mt_audios")
            await pilot.pause()
            # Picking a creator in the table automatically switches to Selected creators
            app.screen._toggle_username("b_creator")
            await pilot.pause()
            await pilot.click("#watch_btn_start")
            await pilot.pause()
        return app.return_value

    result = asyncio.run(_run())
    assert result is not None
    assert result.creator_scope == "selected"
    assert result.usernames == ("b_creator",)
    assert result.watch_posts is False
    assert result.watch_messages is True
    assert result.watch_live is False
    assert result.mediatypes == ("Videos",)


def test_scan_command_forwards_explicit_mediatypes():
    from ofscraper.commands import verbs
    from ofscraper.sites.onlyfans import download_new

    cmd = download_new.scan_command(
        "a_creator",
        [download_new.MESSAGES],
        raw_argv=["--live-watch", "--mediatype", "Images", "--watch-areas", "messages"],
        mediatypes=("Videos", "Audios"),
    )
    assert "--mediatype" in cmd
    mt_idx = cmd.index("--mediatype")
    assert cmd[mt_idx + 1] == "Videos,Audios"
    assert cmd.count("--mediatype") == 1
    assert "--watch-areas" not in cmd

    # Under `ofscraper watch a_creator --tui`, `live_tui` subcommand must be stripped
    # so Click parses the child as a normal download run (no recursive live_tui).
    tui_parent = verbs.command_line("watch", ["a_creator", "--areas", "posts", "--tui"])
    child_cmd = download_new.scan_command(
        "a_creator",
        [download_new.TIMELINE],
        raw_argv=tui_parent,
        mediatypes=("Videos",),
        site="fansly",
        profile="alt_profile",
    )
    assert "live_tui" not in child_cmd
    # Strip leading `[python, "-m", "ofscraper"]` (or `[exe]`) to parse with Click
    cli_args = child_cmd[3:] if child_cmd[1:3] == ["-m", "ofscraper"] else child_cmd[1:]
    parsed, invoked = program.main(cli_args, standalone_mode=False, prog_name="OF-Scraper")
    assert invoked != "live_tui"
    assert "download" in (parsed.get("actions") or ())
    assert parsed.get("site") == "fansly"
    assert parsed.get("profile") == "alt_profile"
    assert not parsed.get("live_watch")
    assert not parsed.get("watch_areas")


def test_watch_screen_space_ignored_when_table_unfocused_and_fansly_interval():
    async def _run() -> WatchConfig | None:
        app = WatchApp(_sample_creators(), is_fansly=True)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            # Table is not focused initially; Space must not toggle row 0 or flip scope
            await pilot.press("space")
            await pilot.pause()
            assert app.screen._config.creator_scope == "all"
            assert app.screen._selected == set()
            # Update Fansly check interval
            interval_input = app.screen.query_one("#watch_fansly_interval")
            interval_input.value = "15"
            await pilot.pause()
            preview = build_watch_cli_command(app.screen._config, is_fansly=True)
            assert "--watch-interval 15" in preview
            await pilot.click("#watch_btn_start")
            await pilot.pause()
        return app.return_value

    result = asyncio.run(_run())
    assert result is not None
    assert result.creator_scope == "all"
    assert result.fansly_interval_minutes == 15


