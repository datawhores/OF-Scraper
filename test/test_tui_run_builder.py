"""Tests for the Phase 2 Run Builder TUI (Click/preset integration, Pilot UI, and menu wiring)."""

from __future__ import annotations

import asyncio
import json

import pytest
from hypothesis import given, strategies as st
from hypothesis import settings as hyp_settings
from textual.widgets import Button, Checkbox, Input, OptionList, Select, Static

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.commands.run as run_cmd
import ofscraper.commands.scraper.utils.prepare as prepare_mod
import ofscraper.managers.manager as manager
import ofscraper.prompts.prompts as prompts
import ofscraper.utils.args.globals as global_args
import ofscraper.utils.menu as menu
import ofscraper.utils.paths.common as common_paths
import ofscraper.utils.settings as settings
from ofscraper.classes.of.models import Model
from ofscraper.classes.table.sections.table import DataTableExtended
from ofscraper.tui.run_builder import RunBuilderApp, RunBuilderResult, RunBuilderScreen
from ofscraper.tui.run_config import (
    CreatorFilterState,
    CreatorRow,
    RunConfig,
    apply_run_config_to_args,
    build_cli_argv,
    creator_row_from_model,
    filter_and_sort_creators,
    load_presets,
    run_config_from_preset,
    run_config_to_preset,
    save_preset,
    validate_run_config,
)
from ofscraper.tui.state import AUTH_OK, StatusSnapshot
from ofscraper.utils.args.main import AutoDotDict
from ofscraper.utils.args.parse.commands.main import program


def _sample_snapshot() -> StatusSnapshot:
    return StatusSnapshot(
        site="OnlyFans",
        profile="main_profile",
        db_backend="SQLite",
        version="3.20.0",
        dist_name="ofscraper",
        auth_status="OK",
        auth_level=AUTH_OK,
    )


def _sample_creators() -> list[CreatorRow]:
    return [
        CreatorRow(
            username="a_creator",
            active=True,
            price=0.0,
            renewal=True,
            restricted=False,
            lists=("favorites", "free"),
            model_id=101,
        ),
        CreatorRow(
            username="b_paid",
            active=True,
            price=9.99,
            renewal=True,
            restricted=False,
            lists=("vip",),
            model_id=102,
        ),
        CreatorRow(
            username="c_expired",
            active=False,
            price=4.99,
            renewal=False,
            restricted=True,
            lists=("archived",),
            model_id=103,
        ),
    ]


# --- Click parser, preset_argv, and before_callback contract tests ---


@pytest.mark.parametrize(
    "cfg",
    [
        RunConfig(
            mode="scrape",
            actions=("download",),
            areas=("Timeline", "Messages"),
            usernames=("a_creator",),
            mediatypes=("Images", "Videos"),
            block_ads=True,
            nfo=True,
            allow_dupes=True,
            force_all=True,
            self_media_only=True,
            dry_run=True,
            after="2025-01-01",
            before="2025-12-31",
            restricted="skip",
        ),
        RunConfig(
            mode="scrape",
            actions=(),
            areas=(),
            usernames=(),
            scrape_paid=True,
        ),
        RunConfig(
            mode="metadata",
            metadata_mode="update",
            areas=("Timeline", "Messages"),
            usernames=("a_creator",),
            mediatypes=("Videos",),
            force_all=True,
            after="2025-01-01",
            before="2025-06-01",
        ),
        RunConfig(
            mode="check",
            check_area="posts",
            usernames=("a_creator",),
        ),
        RunConfig(
            mode="check",
            check_area="paid",
            usernames=("a_creator", "b_paid"),
        ),
    ],
)
def test_build_cli_argv_parses_through_real_click_program(cfg):
    assert validate_run_config(cfg) == []
    argv = build_cli_argv(cfg)
    # Must parse cleanly through Click without ClickException / UsageError / NoSuchOption
    parsed, command = program.main(argv, standalone_mode=False, prog_name="OF-Scraper")
    assert parsed is not None
    assert command is not None


def test_run_config_to_preset_passes_preset_argv_and_click():
    cfg = RunConfig(
        mode="scrape",
        actions=("download", "like"),
        areas=("Timeline", "Messages"),
        usernames=("a_creator",),
        mediatypes=("Images",),
        scrape_paid=True,
        block_ads=True,
        nfo=True,
        allow_dupes=True,
        force_all=True,
        self_media_only=True,
        after="2025-02-01",
        before="2025-08-01",
        restricted="skip",
    )
    preset = run_config_to_preset(cfg)
    argv = run_cmd.preset_argv("test", preset)
    parsed, command = program.main(argv, standalone_mode=False, prog_name="OF-Scraper")
    assert command == "OF-Scraper"
    assert parsed["nfo"] is True
    assert parsed["block_ads"] is True
    assert parsed["scrape_paid"] is True
    assert parsed["force_all"] is True

    # Non-scrape modes refuse preset serialization so invalid presets can never be written
    with pytest.raises(ValueError, match="Scrape mode"):
        run_config_to_preset(
            RunConfig(mode="metadata", areas=("Timeline",), usernames=("a_creator",))
        )


def test_apply_run_config_preserves_before_callback_contract():
    parsed, command = program.main([], standalone_mode=False, prog_name="OF-Scraper")
    base_args = AutoDotDict(parsed, command=command, profile="custom_prof")

    # Blank before -> shifted future Arrow timestamp, before_original is None
    blank_cfg = RunConfig(
        mode="scrape",
        actions=("download",),
        areas=("Timeline",),
        usernames=("a_creator",),
        before="",
    )
    updated_blank = apply_run_config_to_args(base_args, blank_cfg)
    assert updated_blank.before is not None
    assert updated_blank.before_original is None
    assert updated_blank.profile == "custom_prof"

    # Explicit before -> before_original is populated (required by fansly/scrape.py:start_before)
    explicit_cfg = RunConfig(
        mode="scrape",
        actions=("download",),
        areas=("Timeline",),
        usernames=("a_creator",),
        before="2025-06-01",
    )
    updated_explicit = apply_run_config_to_args(base_args, explicit_cfg)
    assert updated_explicit.before is not None
    assert updated_explicit.before_original is not None
    assert updated_explicit.before_original.format("YYYY-MM-DD") == "2025-06-01"


def test_two_consecutive_prebuilt_runs_never_prompt_and_use_new_selection(monkeypatch):
    parsed, command = program.main([], standalone_mode=False, prog_name="OF-Scraper")
    base_args = AutoDotDict(parsed, command=command)
    monkeypatch.setattr(global_args, "args", base_args)
    monkeypatch.setattr(settings, "settings", {})

    mm = manager.mainManager()
    mm.current_model_manager._update_all_subs(
        [
            Model({"id": 1, "username": "a_creator", "currentSubscribePrice": 0}),
            Model({"id": 2, "username": "b_creator", "currentSubscribePrice": 0}),
        ]
    )
    monkeypatch.setattr(manager, "Manager", mm)

    # Fail loudly if any InquirerPy prompt is touched during prebuilt runs
    def _forbid_prompt(*_a, **_k):
        raise AssertionError("InquirerPy prompt must not be called for prebuilt Run Builder runs")

    monkeypatch.setattr(prompts, "scrape_paid_prompt", _forbid_prompt)
    monkeypatch.setattr(prompts, "reset_username_prompt", _forbid_prompt)
    monkeypatch.setattr(prompts, "areas_prompt", _forbid_prompt)
    monkeypatch.setattr(prompts, "download_areas_prompt", _forbid_prompt)

    monkeypatch.setattr(prepare_mod, "unique_name_warning", lambda: None)
    monkeypatch.setattr(prepare_mod.profile_tools, "print_current_profile", lambda: None)
    monkeypatch.setattr(prepare_mod.init, "print_sign_status", lambda: None)
    monkeypatch.setattr(mm.session, "aget_ofsession", lambda **kw: object())

    processed_runs: list[list[str]] = []

    class _RealPrepareRunner:
        def runner(self, menu: bool = False, prebuilt: bool = False):
            userdata, _session = prepare_mod.prepare(menu=menu, prebuilt=prebuilt)
            processed_runs.append([m.name for m in userdata])

    runner = _RealPrepareRunner()
    run1 = RunBuilderResult(
        config=RunConfig(
            mode="scrape",
            actions=("download",),
            areas=("Timeline",),
            usernames=("a_creator",),
        )
    )
    run2 = RunBuilderResult(
        config=RunConfig(
            mode="scrape",
            actions=("download",),
            areas=("Messages",),
            usernames=("b_creator",),
        )
    )

    menu._execute_run_builder_result(runner, run1)
    menu._execute_run_builder_result(runner, run2)

    assert processed_runs == [["a_creator"], ["b_creator"]]


# --- Pure-Python unit & property tests ---


def test_creator_row_from_model_extracts_fields():
    model = Model(
        {
            "id": 42,
            "username": "a_creator",
            "currentSubscribePrice": 12.5,
            "isRestricted": True,
            "subscribedByData": {
                "status": "Set to Expire",
                "renewedAt": "2026-01-10T00:00:00+00:00",
            },
            "lists": [{"name": "vip"}, {"name": "vip"}],
        }
    )
    row = creator_row_from_model(model)
    assert row.username == "a_creator"
    assert row.active is True
    assert row.price == 12.5
    assert row.price_label == "$12.50"
    assert row.renewal is True
    assert row.restricted is True
    assert row.lists == ("vip",)
    assert row.model_id == 42


@given(
    rows=st.lists(
        st.builds(
            CreatorRow,
            username=st.text(
                alphabet=st.characters(
                    whitelist_categories=("Ll", "Nd"), min_codepoint=48, max_codepoint=122
                ),
                min_size=1,
                max_size=12,
            ),
            active=st.booleans(),
            price=st.floats(min_value=0.0, max_value=100.0, allow_nan=False, allow_infinity=False),
            renewal=st.booleans(),
            restricted=st.booleans(),
        ),
        max_size=25,
    )
)
@hyp_settings(deadline=None, max_examples=50)
def test_restricted_filter_partitions_creators(rows):
    skipped = filter_and_sort_creators(rows, CreatorFilterState(restricted_mode="skip"))
    only = filter_and_sort_creators(rows, CreatorFilterState(restricted_mode="only"))
    all_rows = filter_and_sort_creators(rows, CreatorFilterState(restricted_mode="any"))

    assert all(not r.restricted for r in skipped)
    assert all(r.restricted for r in only)
    assert len(skipped) + len(only) == len(all_rows)
    assert sorted(r.username for r in skipped + only) == sorted(r.username for r in all_rows)


def test_validate_run_config_catches_invalid_combinations():
    assert validate_run_config(RunConfig(actions=(), areas=("Timeline",), usernames=("a_creator",)))
    assert validate_run_config(RunConfig(actions=("like", "unlike"), areas=("Timeline",), usernames=("a_creator",)))
    assert validate_run_config(RunConfig(actions=("like",), areas=("Messages",), usernames=("a_creator",)))
    assert validate_run_config(RunConfig(actions=("download",), areas=(), usernames=("a_creator",)))
    assert validate_run_config(RunConfig(actions=("download",), areas=("Timeline",), usernames=()))
    assert validate_run_config(RunConfig(actions=("like",), areas=("Timeline",), usernames=("a_creator",), dry_run=True))
    assert validate_run_config(RunConfig(mode="check", check_area="posts", usernames=("a_creator",)), is_fansly=True)
    assert validate_run_config(
        RunConfig(actions=("download",), areas=("Timeline",), usernames=("a_creator",), after="not-a-date")
    )
    assert validate_run_config(
        RunConfig(
            actions=("download",),
            areas=("Timeline",),
            usernames=("a_creator",),
            after="2025-12-31",
            before="2025-01-01",
        )
    )
    assert validate_run_config(
        RunConfig(actions=("download",), areas=("Timeline",), usernames=("a_creator",))
    ) == []


def test_preset_round_trip_and_config_persistence(monkeypatch, tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"main_profile": "main_profile", "custom_keep": 123}), encoding="utf-8")
    monkeypatch.setattr(common_paths, "get_config_path", lambda: cfg_path)
    monkeypatch.setenv("OFSC_NFO", "true")

    original = RunConfig(
        mode="scrape",
        actions=("download",),
        areas=("Timeline", "Messages"),
        usernames=("a_creator",),
        mediatypes=("Videos",),
        block_ads=True,
        nfo=False,
        after="2025-03-01",
        restricted="skip",
    )
    save_preset("daily", original)
    loaded_map = load_presets()
    assert "daily" in loaded_map
    hydrated = run_config_from_preset(loaded_map["daily"])
    assert hydrated == original

    raw_written = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert raw_written["custom_keep"] == 123
    assert "nfo" not in raw_written["presets"]["daily"]


@pytest.mark.parametrize(
    ("date", "after", "before"),
    [
        ("2026-01-01..2026-02-01", "2026-01-01", "2026-02-01"),
        ("2026-01-01..", "2026-01-01", ""),
        ("..2026-02-01", "", "2026-02-01"),
    ],
)
def test_a_preset_date_range_fills_after_and_before(date, after, before):
    # the --date range a preset can hold, as ofscraper run reads it
    config = run_config_from_preset({"date": date})
    assert (config.after, config.before) == (after, before)


# --- Textual Pilot tests ---


def test_run_builder_filter_select_toggle_and_cli_preview():
    async def _exercise():
        app = RunBuilderApp(
            _sample_creators(),
            initial_config=RunConfig(actions=("download",), areas=("Timeline",)),
            snapshot=_sample_snapshot(),
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, RunBuilderScreen)
            table = screen.query_one("#rb_creator_table", DataTableExtended)
            assert table.row_count == 3

            await pilot.click("#rb_flt_active")
            await pilot.pause()
            assert table.row_count == 2

            await pilot.click("#rb_flt_paid")
            await pilot.pause()
            assert table.row_count == 1

            await pilot.click("#rb_sel_all")
            await pilot.pause()
            preview = str(screen.query_one("#rb_cmd_preview", Static).render())
            assert "b_paid" in preview

            await pilot.click("#rb_area_messages")
            screen.query_one("#rb_opt_nfo", Checkbox).toggle()
            await pilot.pause()
            preview = str(screen.query_one("#rb_cmd_preview", Static).render())
            assert "Messages" in preview or "messages" in preview
            assert "--nfo" in preview

            await pilot.click("#rb_btn_run")
            await pilot.pause()

        assert isinstance(app.return_value, RunBuilderResult)
        assert app.return_value.dry_run is False
        assert app.return_value.config.usernames == ("b_paid",)
        assert app.return_value.config.areas == ("Timeline", "Messages")
        assert app.return_value.config.nfo is True

    asyncio.run(_exercise())


def test_run_builder_modes_metadata_check_and_dry_run():
    async def _exercise():
        app = RunBuilderApp(
            _sample_creators(),
            initial_config=RunConfig(
                mode="scrape",
                actions=("download",),
                areas=("Timeline",),
                usernames=("a_creator",),
            ),
            snapshot=_sample_snapshot(),
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen

            # Like vs Unlike mutual exclusion
            await pilot.click("#rb_act_like")
            await pilot.pause()
            assert screen.query_one("#rb_act_like", Checkbox).value is True
            await pilot.click("#rb_act_unlike")
            await pilot.pause()
            assert screen.query_one("#rb_act_unlike", Checkbox).value is True
            assert screen.query_one("#rb_act_like", Checkbox).value is False

            # Switch to Metadata mode -> hides scrape options, disables Save Preset, emits valid metadata CLI
            screen.query_one("#rb_mode_select", Select).value = "metadata"
            await pilot.pause()
            assert screen.query_one("#rb_btn_save_preset", Button).disabled is True
            preview = str(screen.query_one("#rb_cmd_preview", Static).render())
            assert preview.startswith("ofscraper metadata --metadata update")

            # Switch to Check mode -> emits ofscraper check posts -u a_creator
            screen.query_one("#rb_mode_select", Select).value = "check"
            await pilot.pause()
            assert str(screen.query_one("#rb_cmd_preview", Static).render()) == (
                "ofscraper check posts -u a_creator"
            )

            # Switch back to Scrape and click Dry Run
            screen.query_one("#rb_mode_select", Select).value = "scrape"
            await pilot.pause()
            await pilot.click("#rb_btn_dry_run")
            await pilot.pause()

        assert isinstance(app.return_value, RunBuilderResult)
        assert app.return_value.dry_run is True
        assert app.return_value.config.dry_run is True

    asyncio.run(_exercise())


def test_hidden_scrape_paid_stays_out_of_metadata_runs():
    async def _exercise():
        app = RunBuilderApp(
            _sample_creators(),
            initial_config=RunConfig(
                mode="scrape",
                actions=("download",),
                areas=("Timeline",),
                usernames=("a_creator",),
                scrape_paid=True,
            ),
            snapshot=_sample_snapshot(),
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            screen.query_one("#rb_mode_select", Select).value = "metadata"
            await pilot.pause()
            config = screen.current_config()
            preview = str(screen.query_one("#rb_cmd_preview", Static).render())
        assert "--scrape-paid" not in preview
        parsed, _command = program.main(
            build_cli_argv(config), standalone_mode=False, prog_name="OF-Scraper"
        )
        assert not parsed["scrape_paid"]

    asyncio.run(_exercise())


def test_download_with_scrape_paid_still_needs_creators():
    # Without -u the CLI parses, but the run opens the interactive creator
    # picker, which the Run Builder never does
    cfg = RunConfig(actions=("download",), areas=("Timeline",), scrape_paid=True)
    parsed, _command = program.main(
        build_cli_argv(cfg), standalone_mode=False, prog_name="OF-Scraper"
    )
    assert parsed["scrape_paid"] and not parsed["usernames"]
    assert "Select at least one creator." in validate_run_config(cfg)
    only_paid = RunConfig(actions=(), scrape_paid=True)
    assert validate_run_config(only_paid) == []


def test_a_filter_that_is_on_stays_marked():
    async def _exercise():
        app = RunBuilderApp(_sample_creators(), snapshot=_sample_snapshot())
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            button = app.screen.query_one("#rb_flt_renew", Button)
            plain = button.styles.background
            for mark, colour_changed in (("✓ ", True), ("", False)):
                button.press()
                await pilot.pause()
                # Textual takes "-active" off 0.2s after a press; conftest
                # turns that off, so it's done here
                button.remove_class("-active")
                await pilot.pause()
                assert (button.styles.background != plain) is colour_changed
                assert str(button.label) == f"{mark}Auto-Renew"

    asyncio.run(_exercise())


def test_clear_puts_the_creator_list_back_to_its_defaults():
    async def _exercise():
        app = RunBuilderApp(_sample_creators(), snapshot=_sample_snapshot())
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            screen = app.screen
            await pilot.click("#rb_sel_all")
            for name in ("active", "paid", "renew"):
                await pilot.click(f"#rb_flt_{name}")
            screen.query_one("#rb_search", Input).value = "b_"
            await pilot.pause()
            assert [r.username for r in screen._visible_creators] == ["b_paid"]

            await pilot.click("#rb_sel_clear")
            await pilot.pause()
            assert screen.query_one("#rb_search", Input).value == ""
            assert [r.username for r in screen._visible_creators] == [
                "a_creator",
                "b_paid",
                "c_expired",
            ]
            # also the creators the filters were hiding
            assert screen.current_config().usernames == ()
            for name in ("active", "free", "paid", "renew"):
                assert not str(screen.query_one(f"#rb_flt_{name}", Button).label).startswith("✓")

    asyncio.run(_exercise())


def test_run_builder_save_and_load_presets_via_modals():
    stored: dict[str, dict] = {}

    def _save(name: str, cfg: RunConfig) -> None:
        stored[name] = run_config_to_preset(cfg)

    def _load() -> dict[str, dict]:
        return dict(stored)

    async def _exercise():
        app = RunBuilderApp(
            _sample_creators(),
            initial_config=RunConfig(
                mode="scrape",
                actions=("download",),
                areas=("Timeline", "Messages"),
                usernames=("a_creator",),
                nfo=True,
            ),
            snapshot=_sample_snapshot(),
            presets_loader=_load,
            preset_saver=_save,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen

            await pilot.click("#rb_btn_save_preset")
            await pilot.pause()
            app.screen.query_one("#modal_input", Input).value = "my_preset"
            await pilot.click("#modal_submit")
            await pilot.pause()
            assert "my_preset" in stored

            screen.query_one("#rb_opt_nfo", Checkbox).toggle()
            await pilot.click("#rb_sel_clear")
            await pilot.pause()
            assert screen.current_config().nfo is False
            assert screen.current_config().usernames == ()

            await pilot.click("#rb_btn_load_preset")
            await pilot.pause()
            option_list = app.screen.query_one("#modal_choices", OptionList)
            option_list.action_select()
            await pilot.pause()

            assert screen.current_config().nfo is True
            assert screen.current_config().usernames == ("a_creator",)
            assert screen.current_config().areas == ("Timeline", "Messages")

            await pilot.click("#rb_btn_cancel")
            await pilot.pause()

    asyncio.run(_exercise())


@pytest.mark.parametrize("mode", ["scrape", "metadata"])
def test_full_rescan_scans_from_the_first_post(mode, monkeypatch):
    from ofscraper.data.api.common.after import get_after_pre_checks

    async def _exercise():
        app = RunBuilderApp(
            _sample_creators(),
            initial_config=RunConfig(mode=mode, usernames=("a_creator",), before="2024-06-30"),
            snapshot=_sample_snapshot(),
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            box = screen.query_one("#rb_opt_full_rescan", Checkbox)
            after = screen.query_one("#rb_input_after", Input)
            before = screen.query_one("#rb_input_before", Input)
            assert box.value is False

            box.toggle()
            await pilot.pause()
            config = screen.current_config()
            assert (config.after, config.before) == ("2000-01-01", "")
            assert "--after" in str(screen.query_one("#rb_cmd_preview", Static).render())

            # another date range isn't a full rescan, and is kept
            before.value = "2024-06-30"
            await pilot.pause()
            assert box.value is False
            assert (after.value, before.value) == ("2000-01-01", "2024-06-30")

            box.toggle()
            await pilot.pause()
            box.toggle()
            await pilot.pause()
            assert (after.value, before.value) == ("", "")

            # a loaded preset with that date shows it
            screen.apply_config(config)
            await pilot.pause()
            assert box.value is True
            screen.apply_config(RunConfig(after="2025-01-01"))
            await pilot.pause()
            assert box.value is False
            assert after.value == "2025-01-01"
        return config

    args = apply_run_config_to_args(AutoDotDict({}), asyncio.run(_exercise()))
    monkeypatch.setattr(settings, "get_settings", lambda: args)
    assert get_after_pre_checks(101, "timeline") == args.after.float_timestamp
    assert args.after.year == 2000


def test_run_builder_compact_layout_and_restricted_select():
    async def _exercise():
        app = RunBuilderApp(
            _sample_creators(),
            snapshot=_sample_snapshot(),
        )
        async with app.run_test(size=(72, 22)) as pilot:
            await pilot.pause()
            screen = app.screen
            assert screen.query_one("#rb_body").has_class("-compact")

            screen.query_one("#rb_restricted_select", Select).value = "skip"
            await pilot.pause()
            table = screen.query_one("#rb_creator_table", DataTableExtended)
            assert table.row_count == 2
            assert "--restricted=skip" in str(
                screen.query_one("#rb_cmd_preview", Static).render()
            )

            await pilot.click("#rb_btn_cancel")
            await pilot.pause()

    asyncio.run(_exercise())


def test_format_cmd_preview_collapses_scrape_mode_usernames():
    from ofscraper.tui.run_builder import _format_cmd_preview

    cfg = RunConfig(
        mode="scrape",
        actions=("download",),
        areas=("Timeline",),
        usernames=("u1", "u2", "u3", "u4", "u5"),
    )
    preview = _format_cmd_preview(cfg)
    assert "--usernames=u1,u2,u3 (+2 more)" in preview
    assert "u4" not in preview and "u5" not in preview


def test_run_button_does_not_stick_preset_dry_run():
    async def _exercise():
        app = RunBuilderApp(
            _sample_creators(),
            initial_config=RunConfig(
                mode="scrape",
                actions=("download",),
                areas=("Timeline",),
                usernames=("a_creator",),
                dry_run=True,
            ),
            snapshot=_sample_snapshot(),
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            await pilot.click("#rb_btn_run")
            await pilot.pause()

        assert isinstance(app.return_value, RunBuilderResult)
        assert app.return_value.dry_run is False
        assert app.return_value.config.dry_run is False

    asyncio.run(_exercise())


def test_fansly_run_builder_disables_all_paid_checkbox():
    from textual.widgets import Checkbox

    async def _exercise():
        app = RunBuilderApp(
            _sample_creators(),
            initial_config=RunConfig(
                mode="scrape",
                actions=("download",),
                areas=("Purchased",),
                usernames=("a_creator",),
                scrape_paid=True,
            ),
            snapshot=_sample_snapshot(),
            is_fansly=True,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            cb = app.screen.query_one("#rb_opt_scrape_paid", Checkbox)
            assert cb.disabled is True
            assert cb.value is False
            assert cb.has_class("-hidden")
            assert cb.display is False
            cfg = app.screen.current_config()
            assert cfg.scrape_paid is False

    asyncio.run(_exercise())


def test_tui_errors_falls_back_when_logger_has_no_traceback_method(monkeypatch):
    from types import SimpleNamespace

    import ofscraper.tui.errors as tui_errors

    debug_calls = []
    plain = SimpleNamespace(error=lambda *_a, **_k: None, debug=debug_calls.append)
    monkeypatch.setattr(tui_errors, "log", plain)

    tui_errors._log_error("Boom", RuntimeError("early crash"))
    assert debug_calls and "RuntimeError: early crash" in debug_calls[0]


def test_scrape_paid_all_is_skipped_on_fansly(monkeypatch):
    import ofscraper.data.posts.scrape_paid as scrape_paid_mod

    monkeypatch.setattr(scrape_paid_mod.sites, "supports_scrape_paid", lambda site=None: False)
    called = []
    monkeypatch.setattr(
        scrape_paid_mod,
        "process_scrape_paid",
        lambda: called.append(True),
    )
    assert scrape_paid_mod.scrape_paid_all() == []
    assert called == []


def test_run_builder_shows_loading_state_until_creators_arrive():
    async def _exercise():
        app = RunBuilderApp([], snapshot=_sample_snapshot(), loading=True)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            table = screen.query_one("#rb_creator_table", DataTableExtended)
            count = screen.query_one("#rb_selection_count", Static)
            assert table.loading is True
            assert "Loading creators" in str(count.render())

            screen.set_load_progress(30, 76)
            await pilot.pause()
            assert "Loading creators... 30 / 76" in str(count.render())

            screen.set_creators(_sample_creators())
            await pilot.pause()
            assert table.loading is False
            assert f"Selected: 0 / {len(_sample_creators())}" in str(count.render())

            # Background refresh on cached creators appends a Refreshing indicator
            screen.set_load_progress(40, 76)
            await pilot.pause()
            assert "Refreshing 40 / 76..." in str(count.render())
            screen.set_creators(_sample_creators())
            await pilot.pause()
            assert "Refreshing" not in str(count.render())

    asyncio.run(_exercise())


def test_run_builder_responsive_footer_and_action_bar_on_small_terminals():
    from textual.widgets._footer import FooterKey

    from ofscraper.tui.widgets import ResponsiveFooter

    async def _exercise():
        app = RunBuilderApp(_sample_creators(), snapshot=_sample_snapshot())
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            screen = app.screen
            footer = screen.query_one(ResponsiveFooter)
            assert footer.compact is True
            assert footer.show_command_palette is False
            assert app.ENABLE_COMMAND_PALETTE is False
            actions = [k.action for k in footer.query(FooterKey)]
            assert "cancel" in actions and "choose_theme" in actions
            assert actions.index("choose_theme") > actions.index("cancel")
            assert screen.query_one("#rb_action_bar").has_class("-narrow")
            assert screen.query_one("#rb_cmd_preview").has_class("-short")

    asyncio.run(_exercise())


@pytest.mark.parametrize("mode", ["scrape", "metadata"])
def test_force_all_checkbox_in_scrape_and_metadata_modes(mode):
    async def _exercise():
        app = RunBuilderApp(
            _sample_creators(),
            initial_config=RunConfig(mode=mode, usernames=("a_creator",)),
            snapshot=_sample_snapshot(),
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            box = screen.query_one("#rb_opt_force_all", Checkbox)
            assert box.value is False
            assert "--force-all" not in str(
                screen.query_one("#rb_cmd_preview", Static).render()
            )

            box.toggle()
            await pilot.pause()
            cfg = screen.current_config()
            assert cfg.force_all is True
            assert "--force-all" in str(
                screen.query_one("#rb_cmd_preview", Static).render()
            )

            # Check mode hides #rb_grp_areas and must not carry force_all
            screen.query_one("#rb_mode_select", Select).value = "check"
            await pilot.pause()
            assert screen.current_config().force_all is False

            # apply_config restores Force All state
            screen.apply_config(cfg)
            await pilot.pause()
            assert box.value is True
            screen.apply_config(RunConfig(mode=mode, usernames=("a_creator",)))
            await pilot.pause()
            assert box.value is False
        return cfg

    cfg = asyncio.run(_exercise())
    args = apply_run_config_to_args(AutoDotDict({}), cfg)
    assert args.force_all is True


@pytest.mark.parametrize(
    "preset_key", ["force_all", "force-all", "dupe", "dupe_all", "dupe-all"]
)
def test_run_config_from_preset_hydrates_force_all_aliases(preset_key):
    cfg = run_config_from_preset({"actions": ["download"], preset_key: True})
    assert cfg.force_all is True
    assert run_config_to_preset(cfg)["force_all"] is True


def test_full_rescan_and_force_all_coexist_without_collision():
    async def _exercise():
        app = RunBuilderApp(
            _sample_creators(),
            initial_config=RunConfig(usernames=("a_creator",)),
            snapshot=_sample_snapshot(),
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            full_rescan = screen.query_one("#rb_opt_full_rescan", Checkbox)
            force_all = screen.query_one("#rb_opt_force_all", Checkbox)

            full_rescan.scroll_visible(animate=False)
            await pilot.pause()

            # Both checkboxes render cleanly side by side without overlapping
            assert full_rescan.region.area > 0
            assert force_all.region.area > 0
            assert full_rescan.region.right <= force_all.region.x

            # Arrow navigation moves cleanly between them
            full_rescan.focus()
            await pilot.pause()
            await pilot.press("right")
            await pilot.pause()
            assert app.focused is force_all
            await pilot.press("left")
            await pilot.pause()
            assert app.focused is full_rescan

            # Both can be enabled independently and coexist in config/CLI
            full_rescan.toggle()
            await pilot.pause()
            assert full_rescan.value is True
            assert force_all.value is False

            force_all.toggle()
            await pilot.pause()
            assert full_rescan.value is True
            assert force_all.value is True

            cfg = screen.current_config()
            preview = str(screen.query_one("#rb_cmd_preview", Static).render())
            assert cfg.after == "2000-01-01"
            assert cfg.force_all is True
            assert "--after=2000-01-01" in preview
            assert "--force-all" in preview
        return cfg

    cfg = asyncio.run(_exercise())
    args = apply_run_config_to_args(AutoDotDict({}), cfg)
    assert args.after.year == 2000
    assert args.force_all is True
