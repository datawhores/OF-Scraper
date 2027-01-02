"""Tests for the first-class Watch TUI config model and WatchScreen."""

from __future__ import annotations

import asyncio

import pytest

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


def test_watch_regressions_saved_filter_text_markup_lists_after_and_once():
    from click.testing import CliRunner
    from rich.text import Text

    from ofscraper.sites.onlyfans import download_new
    from ofscraper.tui.watch_config import default_watch_mediatypes
    from ofscraper.utils.args.parse.commands.live_tui import live_tui
    from ofscraper.utils.live import runtime

    # 2. Saved media filter seeds WatchScreen (ignoring Text)
    assert default_watch_mediatypes(["Images", "Text"]) == ("Images",)
    assert default_watch_mediatypes(["Text"]) == ("Images", "Videos", "Audios")

    # 6. Text in mediatypes is stripped before Click parsing so child scans never crash
    assert runtime._clean_cli_mediatypes(["Images", "Text", "Videos"]) == ["Images", "Videos"]
    cmd_mt = download_new.scan_command(
        "a_creator",
        [download_new.TIMELINE],
        raw_argv=[],
        mediatypes=("Images", "Text"),
    )
    assert cmd_mt[cmd_mt.index("--mediatype") + 1] == "Images"

    # 1 & 3. keep_creator_filters preserves --user-list / --black-list, and after= sets --after
    cmd_fansly = download_new.scan_command(
        "ALL",
        [download_new.TIMELINE],
        raw_argv=["--live-watch", "--user-list", "VIP", "--black-list", "Blocked", "-eu", "skip_me"],
        after="2026-12-30 22:00:00",
        keep_creator_filters=True,
    )
    assert "--user-list" in cmd_fansly and "VIP" in cmd_fansly
    assert "--black-list" in cmd_fansly and "Blocked" in cmd_fansly
    assert "-eu" in cmd_fansly and "skip_me" in cmd_fansly
    # the other choices of creators too, but not --username: ALL is given already
    filtered = download_new.scan_command(
        "ALL", [download_new.TIMELINE], raw_argv=["-u", "ALL", "--promo-price-max", "5"], keep_creator_filters=True,
    )
    assert filtered[-2:] == ["--promo-price-max", "5"]
    assert "-u" not in filtered
    assert "--after" in cmd_fansly and "2026-12-30 22:00:00" in cmd_fansly

    # 4. Selected scope sets watch_ignore_saved_list=True; all scope leaves it False
    parsed, command = program.main([], standalone_mode=False, prog_name="OF-Scraper")
    base = AutoDotDict(parsed, command=command)
    assert apply_watch_config_to_args(base, WatchConfig(creator_scope="selected", usernames=("a_creator",))).watch_ignore_saved_list is True
    assert apply_watch_config_to_args(base, WatchConfig(creator_scope="all")).watch_ignore_saved_list is False

    # 9. Selected creator cell uses Rich Text("[x]") so markup doesn't strip it to blank
    async def _check_cell():
        app = WatchApp(_sample_creators())
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            app.screen._toggle_username("a_creator")
            await pilot.pause()
            table = app.screen.query_one("#watch_creator_table")
            cell = table.get_cell("a_creator", "sel")
            assert isinstance(cell, Text)
            assert cell.plain == "[x]"

    asyncio.run(_check_cell())

    # 10. live_tui --once rejects --watch-areas / --download-new / --watch-interval
    runner = CliRunner()
    for bad_args in (
        ["--once", "--watch-areas", "posts"],
        ["--once", "--download-new", "a_creator"],
        ["--once", "--watch-interval", "15"],
    ):
        res = runner.invoke(live_tui, bad_args)
        assert res.exit_code == 2
        assert "cannot be used with --once / --live" in res.output





@pytest.mark.parametrize("starts_on_fansly", [True, False])
def test_switching_site_shows_that_sites_options(starts_on_fansly):
    async def _exercise():
        app = WatchApp(_sample_creators(), is_fansly=starts_on_fansly)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            for is_fansly in (starts_on_fansly, not starts_on_fansly, starts_on_fansly):
                screen.update_context(screen._snapshot, is_fansly=is_fansly)
                await pilot.pause()
                for onlyfans_only in ("#watch_live_view", "#watch_mark_read"):
                    box = screen.query_one(onlyfans_only)
                    assert all(w.display for w in box.ancestors_with_self) is not is_fansly
                assert screen.query_one("#watch_fansly_interval_row").display is is_fansly

    asyncio.run(_exercise())


@pytest.mark.parametrize("scope", ["all", "selected"])
def test_the_mark_read_box_decides_not_the_saved_list(scope):
    from ofscraper.utils.live import runtime

    parsed, command = program.main([], standalone_mode=False, prog_name="OF-Scraper")
    base = AutoDotDict(parsed, command=command)
    assert runtime.options(base)["mark_read_only_named"] is False
    applied = apply_watch_config_to_args(base, WatchConfig(creator_scope=scope, usernames=("a_creator",)))
    opts = runtime.options(applied)
    assert opts["mark_read"] == []
    assert opts["mark_read_only_named"] is True


@pytest.mark.parametrize("size", [(120, 30), (150, 45), (80, 24)])
def test_the_arrow_keys_work_as_soon_as_the_watch_screen_opens(size):
    async def _exercise():
        app = WatchApp(_sample_creators())
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            assert app.focused.id == "watch_area_posts"
            await pilot.press("down")
            assert app.focused.id == "watch_area_messages"
            await pilot.press("up", "up")
            assert app.focused.id == "watch_scope_select"
            pane = app.screen.query_one("#watch_left_pane").content_region
            audios = app.screen.query_one("#watch_mt_audios").region
            assert audios.right <= pane.right

    asyncio.run(_exercise())


@pytest.mark.parametrize("is_fansly", [False, True])
@pytest.mark.parametrize("size", [(150, 45), (120, 36), (120, 30), (80, 24)])
def test_every_option_can_be_reached_and_none_covers_another(size, is_fansly):
    async def _exercise():
        app = WatchApp(_sample_creators(), is_fansly=is_fansly)
        async with app.run_test(size=size) as pilot:
            # a scroll to the focused option would come after the first layout
            for _ in range(3):
                await pilot.pause()
            screen = app.screen
            pane = screen.query_one("#watch_left_pane")
            assert pane.scroll_target_y == 0
            options = [
                w for w in pane.query("Select, Checkbox, Button, Input")
                if all(parent.display for parent in w.ancestors_with_self)
            ]
            assert "watch_mt_none" in [w.id for w in options]
            for option in options:
                pane.scroll_to_widget(option, animate=False, force=True, immediate=True)
                await pilot.pause()
                x, y = option.region.offset + (option.region.width // 2, option.region.height // 2)
                there, _ = screen.get_widget_at(x, y)
                assert option in there.ancestors_with_self, f"{there} is where {option} should be"

    asyncio.run(_exercise())


def test_hidden_fansly_interval_does_not_block_onlyfans_or_live_only():
    # Pure validation only enforces fansly_interval_minutes when is_fansly and watches_content
    assert validate_watch_config(WatchConfig(fansly_interval_minutes=0), is_fansly=False) == []
    assert validate_watch_config(
        WatchConfig(watch_posts=False, watch_messages=False, watch_live=True, fansly_interval_minutes=0),
        is_fansly=True,
    ) == []
    assert any(
        "at least 1 minute" in e
        for e in validate_watch_config(WatchConfig(fansly_interval_minutes=0), is_fansly=True)
    )

    async def _exercise():
        app = WatchApp(_sample_creators(), is_fansly=True)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            interval = screen.query_one("#watch_fansly_interval")
            interval.value = "0"
            await pilot.pause()
            start_btn = screen.query_one("#watch_btn_start")
            assert start_btn.disabled is True

            # Switching to OnlyFans hides the interval input and re-enables Start
            screen.update_context(screen._snapshot, is_fansly=False)
            await pilot.pause()
            assert start_btn.disabled is False
            assert screen._current_config().fansly_interval_minutes == 30

            # Switching back to Fansly flags it again
            screen.update_context(screen._snapshot, is_fansly=True)
            await pilot.pause()
            assert start_btn.disabled is True

            # Switching to livestream-only hides the interval input and re-enables Start
            await pilot.click("#watch_area_posts")
            await pilot.click("#watch_area_messages")
            await pilot.pause()
            assert start_btn.disabled is False
            assert screen._current_config().fansly_interval_minutes == 30

    asyncio.run(_exercise())


def _on_screen(exercise, **kwargs):
    """Run ``exercise(app, screen, pilot)`` on an open Watch screen; returns what the app returns."""
    async def _run():
        app = WatchApp(_sample_creators(), **kwargs)
        # tall enough to show every option at once
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            await exercise(app, app.screen, pilot)
            await pilot.pause()
        return app.return_value

    return asyncio.run(_run())


def _marked(screen):
    table = screen.query_one("#watch_creator_table")
    return {
        row.username: table.get_cell(row.username, "sel").plain == "[x]"
        for row in screen._visible_rows
    }


def _summary(screen):
    return str(screen.query_one("#watch_summary_label").render())


def test_select_visible_picks_only_the_creators_shown_and_clear_unpicks_them():
    async def exercise(app, screen, pilot):
        assert _summary(screen) == "All active creators (2 active)"
        screen.query_one("#watch_status_filter").value = "active"
        await pilot.pause()
        assert _marked(screen) == {"a_creator": False, "b_creator": False}

        await pilot.click("#watch_select_all")
        await pilot.pause()
        assert screen.query_one("#watch_scope_select").value == "selected"
        assert _summary(screen) == "2 creators selected"

        # a creator hidden by the filter wasn't picked
        screen.query_one("#watch_status_filter").value = "all"
        await pilot.pause()
        assert _marked(screen) == {"a_creator": True, "b_creator": True, "c_creator": False}

        await pilot.click("#watch_clear_all")
        await pilot.pause()
        assert not any(_marked(screen).values())
        # Selected creators with none picked can't start
        assert screen.query_one("#watch_btn_start").disabled is True

    _on_screen(exercise)


def test_search_and_the_expired_filter_narrow_the_table():
    async def exercise(app, screen, pilot):
        await pilot.press("slash")
        assert app.focused.id == "watch_search"
        await pilot.press("b", "_")
        await pilot.pause()
        assert list(_marked(screen)) == ["b_creator"]

        screen.query_one("#watch_search").value = ""
        screen.query_one("#watch_status_filter").value = "expired"
        await pilot.pause()
        assert list(_marked(screen)) == ["c_creator"]

    _on_screen(exercise)


@pytest.mark.parametrize("key", ["space", "enter"])
def test_a_key_on_the_table_picks_and_unpicks_the_creator_under_the_cursor(key):
    async def exercise(app, screen, pilot):
        table = screen.query_one("#watch_creator_table")
        table.focus()
        table.move_cursor(row=1)
        await pilot.pause()
        name = screen._visible_rows[1].username

        await pilot.press(key)
        await pilot.pause()
        assert screen._current_config().usernames == (name,)
        assert screen._current_config().creator_scope == "selected"
        assert table.cursor_row == 1

        await pilot.press(key)
        await pilot.pause()
        assert screen._current_config().usernames == ()

    _on_screen(exercise)


def test_all_media_and_clear_set_every_media_type():
    async def exercise(app, screen, pilot):
        await pilot.click("#watch_mt_none")
        await pilot.pause()
        assert screen._current_config().mediatypes == ()
        assert screen.query_one("#watch_btn_start").disabled is True
        # Ctrl+R isn't stopped by the disabled button, so it checks for itself
        await pilot.press("ctrl+r")
        await pilot.pause()
        assert app.screen is screen

        await pilot.click("#watch_mt_all")
        await pilot.pause()
        assert screen._current_config().mediatypes == ("Images", "Videos", "Audios")
        assert screen.query_one("#watch_btn_start").disabled is False

    _on_screen(exercise)


@pytest.mark.parametrize("leave", ["button", "escape"])
def test_back_starts_nothing(leave):
    async def exercise(app, screen, pilot):
        if leave == "button":
            await pilot.click("#watch_btn_back")
        else:
            await pilot.press("escape")

    assert _on_screen(exercise) is None


def test_ctrl_r_starts_with_the_choices_shown():
    async def exercise(app, screen, pilot):
        await pilot.press("ctrl+r")

    result = _on_screen(exercise)
    assert result is not None
    assert result.creator_scope == "all"


def test_a_fansly_interval_that_is_not_a_number_cannot_start():
    async def exercise(app, screen, pilot):
        interval = screen.query_one("#watch_fansly_interval")
        interval.value = "soon"
        await pilot.pause()
        assert screen.query_one("#watch_btn_start").disabled is True
        # empty means the default
        interval.value = ""
        await pilot.pause()
        assert screen.query_one("#watch_btn_start").disabled is False
        assert screen._current_config().fansly_interval_minutes == 30

    _on_screen(exercise, is_fansly=True)


def test_loading_creators_shows_progress_until_it_ends():
    async def exercise(app, screen, pilot):
        screen.set_loading(True)
        assert _summary(screen) == "Loading creators..."
        screen.set_load_progress(5, 0)
        assert _summary(screen) == "Loading creators... 5"
        screen.set_load_progress(20, 80)
        assert _summary(screen) == "Loading creators... 20/80"
        # another change redraws the line; the progress stays
        await pilot.click("#watch_area_live")
        await pilot.pause()
        assert _summary(screen) == "Loading creators... 20/80"
        # a failed load
        screen.set_loading(False)
        assert _summary(screen) == "All active creators (2 active)"

    _on_screen(exercise)
