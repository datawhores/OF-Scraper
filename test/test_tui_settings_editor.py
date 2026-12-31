"""Tests for the Phase 3 Tabbed Settings & Auth Editor TUI."""

from __future__ import annotations

import asyncio
import json

import pytest
from rich.text import Text
from textual.widgets import Checkbox, Input, OptionList, Select, Static, TabbedContent

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.utils.config.data as config_data
import ofscraper.utils.paths.common as common_paths
from ofscraper.tui.settings_editor import SettingsEditorApp, SettingsEditorScreen
from ofscraper.tui.settings_model import (
    SETTING_SPECS,
    SPECS_BY_KEY,
    AuthSummary,
    active_env_override,
    apply_draft_to_config,
    builtin_default_config,
    get_nested,
    hydrate_config_values,
    load_raw_config,
    mask_secret,
    older_config_keys,
    render_path_preview,
    save_raw_config,
    validate_setting_value,
)
from ofscraper.tui.state import AUTH_OK, StatusSnapshot


@pytest.fixture(autouse=True)
def _restore_cached_config(monkeypatch):
    """A save re-reads settings from a temp config.json; put back the cached
    config and settings so later tests in the worker don't see its values."""
    import ofscraper.utils.config.config as config_
    import ofscraper.utils.settings as app_settings

    monkeypatch.setattr(config_, "config", config_.config)
    monkeypatch.setattr(app_settings, "settings", app_settings.settings)


def _sample_snapshot() -> StatusSnapshot:
    return StatusSnapshot(
        site="OnlyFans",
        profile="main_profile",
        db_backend="SQLite",
        version="3.20.0",
        dist_name="ofscraper",
        auth_status="Configured",
        auth_level=AUTH_OK,
    )


def _sample_auth_summary(**overrides) -> AuthSummary:
    defaults = {
        "site": "OnlyFans",
        "site_key": "onlyfans",
        "profile": "main_profile",
        "default_profile": "main_profile",
        "profiles": ("main_profile", "alt_profile"),
        "auth_file": "~/.config/ofscraper/main_profile/auth.json",
        "present": True,
        "status_label": "Configured",
        "auth_level": AUTH_OK,
        "masked_fields": (
            ("sess", "abcd...wxyz"),
            ("auth_id", "123456"),
            ("user_agent", "Mozi...37.36"),
            ("x-bc", "1111...9999"),
        ),
    }
    defaults.update(overrides)
    return AuthSummary(**defaults)


def _base_config() -> dict:
    cfg = builtin_default_config()
    cfg["file_options"]["save_location"] = "/data/ofscraper"
    cfg["file_options"]["dir_format"] = "{model_username}/{responsetype}/{mediatype}"
    cfg["file_options"]["file_format"] = "{filename}_{text}.{ext}"
    cfg["file_options"]["forbidden_characters"] = "remove"
    cfg["file_options"]["space_replacer"] = "_"
    cfg["creator_options"] = {
        "vip_creator": {
            "save_location": "/vip/archive",
            "dir_format": "{model_username}/VIP",
        }
    }
    cfg["presets"] = {"daily": {"actions": ["download"]}}
    return cfg


# --- Schema contract & non-corruption tests ---


def _build_reference():
    """scripts/reference/build_reference.py, which reads the getters' code"""
    import importlib.util
    import pathlib

    spec = importlib.util.spec_from_file_location(
        "build_reference",
        pathlib.Path(__file__).parents[1] / "scripts" / "reference" / "build_reference.py",
    )
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    return build


# environment defaults a getter reads that aren't a value for its key: the
# key's own name in config.json, and the lists of allowed choices
_NOT_A_VALUE_DEFAULT = {"mainProfile", "KEY_OPTIONS", "DYNAMIC_OPTIONS_ALL"}


def test_every_setting_spec_matches_real_schema_defaults_and_env_vars():
    defaults = builtin_default_config()
    build = _build_reference()
    getters = build.config_getter_map()
    sources = build.env_sources()
    sentinel = object()
    seen_exceptions = set()
    for spec in SETTING_SPECS:
        val = get_nested(defaults, spec.key, default=sentinel)
        assert val is not sentinel, f"{spec.key} missing from schema.get_current_config_schema"
        parsed, err = validate_setting_value(spec, val)
        assert err is None, f"Default for {spec.key} ({val!r}) failed validation: {err}"
        # the env vars are the ones the key's getter falls back to, read
        # from data.py and of_env/values, so a badge is never missing
        getter, module = getters[spec.key]
        env_keys, older = build.getter_details(getter, module, spec.key)
        # every older name the getter reads is dropped when the key is saved
        dropped = {part for path in older_config_keys(spec.key) for part in path.split(".")}
        assert set(older) <= dropped, spec.key
        seen_exceptions |= _NOT_A_VALUE_DEFAULT & set(env_keys)
        expected = {
            name
            for key in env_keys
            if key not in _NOT_A_VALUE_DEFAULT
            for name in sources[key][2]
        }
        assert set(spec.env_vars) == expected, spec.key
    assert seen_exceptions == _NOT_A_VALUE_DEFAULT


def test_non_corruption_round_trip_preserves_all_untouched_values(monkeypatch, tmp_path):
    cfg_path = tmp_path / "config.json"
    tricky = _base_config()
    tricky["advanced_options"]["remove_hash_match"] = "off"
    tricky["file_options"]["filename_collision"] = "overwrite"
    tricky["download_options"]["system_free_min"] = "10GB"
    tricky["content_filter_options"]["file_size_max"] = "500MB"
    tricky["performance_options"]["download_limit"] = "10MB"
    tricky["advanced_options"]["logs_expire_time"] = 12.5
    tricky["cdm_options"]["private-key"] = None
    tricky["dir_format"] = "{model_username}"  # legacy top-level key
    cfg_path.write_text(json.dumps(tricky, indent=4), encoding="utf-8")
    monkeypatch.setattr(common_paths, "get_config_path", lambda: cfg_path)

    async def _exercise():
        app = SettingsEditorApp(
            initial_tab="tab_downloads",
            snapshot=_sample_snapshot(),
            auth_loader=_sample_auth_summary,
            env={},
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            sems_spec = SPECS_BY_KEY["performance_options.download_sems"]
            screen.query_one(f"#{sems_spec.widget_id}", Input).value = "8"
            await pilot.pause()
            await pilot.click("#se_btn_save")
            await pilot.pause()
            await pilot.click("#se_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())

    saved = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert saved["performance_options"]["download_sems"] == 8
    assert saved["advanced_options"]["remove_hash_match"] == "off"
    assert saved["file_options"]["filename_collision"] == "overwrite"
    assert saved["download_options"]["system_free_min"] == "10GB"
    assert saved["content_filter_options"]["file_size_max"] == "500MB"
    assert saved["performance_options"]["download_limit"] == "10MB"
    assert saved["advanced_options"]["logs_expire_time"] == 12.5
    assert saved["cdm_options"]["private-key"] is None
    assert saved["dir_format"] == "{model_username}"


# --- Pure-Python unit tests ---


def _real_auth_summary(monkeypatch, patch_settings, tmp_path, site, filename, content):
    """collect_auth_summary on a real auth file, with only paths and site set"""
    import ofscraper.sites.fansly.constants as fansly_constants
    from ofscraper.tui.settings_model import collect_auth_summary

    patch_settings(site=site)
    monkeypatch.setattr(common_paths, "get_profile_path", lambda *a, **k: tmp_path)
    monkeypatch.setattr(common_paths, "get_auth_file", lambda *a, **k: tmp_path / "auth.json")
    monkeypatch.setattr(fansly_constants, "AUTH_FILE", "fansly_auth.json")
    (tmp_path / filename).write_text(json.dumps(content), encoding="utf-8")
    return collect_auth_summary()


def test_auth_summary_reads_a_wrapped_onlyfans_auth_file(monkeypatch, patch_settings, tmp_path):
    full = {"sess": "s" * 20, "auth_id": "123", "user_agent": "Mozilla/5.0 " + "x" * 40, "x-bc": "b" * 20}
    summary = _real_auth_summary(monkeypatch, patch_settings, tmp_path, "onlyfans", "auth.json", {"auth": full})
    assert summary.status_label == "Configured"
    assert dict(summary.masked_fields)["auth_id"] == "123"


def test_auth_summary_reads_the_fansly_auth_file_the_app_writes(monkeypatch, patch_settings, tmp_path):
    auth = {"authorization_token": "t" * 60, "user_agent": "Mozilla/5.0 " + "x" * 40}
    summary = _real_auth_summary(monkeypatch, patch_settings, tmp_path, "fansly", "fansly_auth.json", auth)
    assert summary.status_label == "Configured"
    assert [key for key, _ in summary.masked_fields] == ["authorization_token", "user_agent"]


def test_the_status_bar_shows_the_login_state_on_every_screen(monkeypatch, patch_settings, tmp_path):
    # screens other than Settings > Auth built the bar without it: "Auth: Unknown"
    from ofscraper.tui.state import AUTH_OK, AUTH_WARN, collect_status_snapshot

    full = {"sess": "s" * 20, "auth_id": "123", "user_agent": "Mozilla/5.0 " + "x" * 40, "x-bc": "b" * 20}
    _real_auth_summary(monkeypatch, patch_settings, tmp_path, "onlyfans", "auth.json", full)
    snap = collect_status_snapshot()
    assert (snap.auth_status, snap.auth_level) == ("Configured", AUTH_OK)
    assert "Auth: Configured" in snap.full_text()

    (tmp_path / "auth.json").unlink()
    snap = collect_status_snapshot()
    assert (snap.auth_status, snap.auth_level) == ("Missing", AUTH_WARN)


def test_incomplete_auth_is_not_ready_to_scrape(monkeypatch, patch_settings, tmp_path):
    from ofscraper.tui.settings_model import auth_ready

    summary = _real_auth_summary(monkeypatch, patch_settings, tmp_path, "onlyfans", "auth.json", {"sess": "s" * 20})
    assert summary.status_label == "Incomplete"
    assert not auth_ready(summary)


def test_browser_login_runs_the_classic_login_with_the_saved_values(monkeypatch, patch_settings, tmp_path):
    from unittest.mock import create_autospec

    import ofscraper.utils.auth.make as auth_make
    from ofscraper.tui.settings_editor import _default_browser_login

    patch_settings(site="onlyfans")
    monkeypatch.setattr(common_paths, "get_auth_file", lambda *a, **k: tmp_path / "auth.json")
    saved = {"sess": "s", "auth_id": "1", "auth_uid": "", "user_agent": "ua", "x-bc": "b"}
    (tmp_path / "auth.json").write_text(json.dumps({"auth": saved}), encoding="utf-8")
    make_auth = create_autospec(auth_make.make_auth, spec_set=True, return_value=(saved, None))
    monkeypatch.setattr(auth_make, "make_auth", make_auth)

    _default_browser_login()

    make_auth.assert_called_once()
    assert make_auth.call_args.args[0] == saved


def test_mask_secret_never_exposes_full_token():
    secret = "super_secret_cookie_value_123456"
    masked = mask_secret(secret)
    assert secret not in masked
    assert masked == "supe...3456"
    assert mask_secret("short") == "****"
    assert mask_secret("") == "(not set)"


def test_render_path_preview_handles_forbidden_modes_and_creator_options():
    removed, err = render_path_preview(
        save_location="/data/ofscraper",
        dir_format="{model_username}/{responsetype}",
        file_format="{filename}_{text}.{ext}",
        forbidden_characters="remove",
        space_replacer="_",
    )
    assert err is None
    assert removed == "/data/ofscraper/a_creator/Posts/clip_01_Behind_the_scenes_clip.mp4"

    replaced, err2 = render_path_preview(
        save_location="/data/ofscraper",
        dir_format="{model_username}/{responsetype}",
        file_format="{filename}_{text}.{ext}",
        forbidden_characters="replace",
        space_replacer="_",
    )
    assert err2 is None
    assert "：" in replaced and "？" in replaced

    vip_path, err3 = render_path_preview(
        save_location="/data/ofscraper",
        dir_format="{model_username}/{responsetype}",
        file_format="{filename}.{ext}",
        creator_options={
            "vip_creator": {"save_location": "/vip/archive", "dir_format": "{model_username}/VIP"}
        },
        sample_creator="vip_creator",
    )
    assert err3 is None
    assert vip_path == "/vip/archive/vip_creator/VIP/clip_01.mp4"

    bad_path, bad_err = render_path_preview(
        save_location="/data/ofscraper",
        dir_format="{unknown_placeholder}",
        file_format="{filename}.{ext}",
    )
    assert bad_path == ""
    assert bad_err is not None and "Template error" in bad_err


def test_validate_setting_value_sizes_hash_modes_and_env_override():
    sems_spec = SPECS_BY_KEY["performance_options.download_sems"]
    assert validate_setting_value(sems_spec, "8") == (8, None)
    assert validate_setting_value(sems_spec, "0")[1] is not None
    assert validate_setting_value(sems_spec, "abc")[1] is not None

    size_spec = SPECS_BY_KEY["download_options.system_free_min"]
    assert validate_setting_value(size_spec, "10GB") == ("10GB", None)
    assert validate_setting_value(size_spec, "0") == (0, None)
    assert validate_setting_value(size_spec, "not-a-size")[1] is not None

    hash_spec = SPECS_BY_KEY["advanced_options.remove_hash_match"]
    assert validate_setting_value(hash_spec, "off") == ("off", None)
    assert validate_setting_value(hash_spec, "null") == (None, None)
    assert validate_setting_value(hash_spec, "false") == (False, None)
    assert validate_setting_value(hash_spec, "true") == (True, None)

    space_spec = SPECS_BY_KEY["file_options.space_replacer"]
    assert validate_setting_value(space_spec, "_")[1] is None
    assert validate_setting_value(space_spec, "/")[1] is not None

    assert active_env_override(sems_spec, env={"OFSC_DOWNLOAD_SEM_DEFAULT": "12"}) == (
        "OFSC_DOWNLOAD_SEM_DEFAULT",
        "12",
    )
    assert active_env_override(sems_spec, env={}) is None

    # Hydrating legacy flat dir_format works under builtin_defaults without leaking env
    hydrated = hydrate_config_values({"dir_format": "{model_username}/legacy"})
    assert hydrated["file_options"]["dir_format"] == "{model_username}/legacy"


def test_apply_draft_preserves_unrelated_keys_and_ignores_env(monkeypatch, tmp_path):
    cfg_path = tmp_path / "config.json"
    base = _base_config()
    cfg_path.write_text(json.dumps(base, indent=4), encoding="utf-8")
    monkeypatch.setattr(common_paths, "get_config_path", lambda: cfg_path)
    monkeypatch.setenv("OFSC_DOWNLOAD_SEM_DEFAULT", "99")

    loaded = load_raw_config()
    updated, errors = apply_draft_to_config(
        loaded,
        {"performance_options.download_sems": "4"},
        dirty_keys={"performance_options.download_sems"},
    )
    assert errors == {}
    save_raw_config(updated)

    persisted = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert persisted["performance_options"]["download_sems"] == 4
    assert persisted["presets"] == {"daily": {"actions": ["download"]}}
    assert "vip_creator" in persisted["creator_options"]


# --- Textual Pilot tests ---


def test_settings_editor_save_discard_and_env_badge(monkeypatch, tmp_path):
    cfg_path = tmp_path / "config.json"
    initial = _base_config()
    initial["performance_options"]["download_sems"] = 6
    initial["download_options"]["nfo"] = False
    cfg_path.write_text(json.dumps(initial, indent=4), encoding="utf-8")
    monkeypatch.setattr(common_paths, "get_config_path", lambda: cfg_path)

    fake_env = {"OFSC_DOWNLOAD_SEM_DEFAULT": "99"}

    async def _exercise():
        app = SettingsEditorApp(
            initial_tab="tab_downloads",
            snapshot=_sample_snapshot(),
            auth_loader=_sample_auth_summary,
            env=fake_env,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, SettingsEditorScreen)

            sems_spec = SPECS_BY_KEY["performance_options.download_sems"]
            badge = screen.query_one(f"#env_{sems_spec.widget_id}", Static)
            assert "OFSC_DOWNLOAD_SEM_DEFAULT" in str(badge.render())

            sems_input = screen.query_one(f"#{sems_spec.widget_id}", Input)
            assert sems_input.value == "6"

            # Edit and Discard -> reverts to 6
            sems_input.value = "10"
            await pilot.pause()
            await pilot.click("#se_btn_discard")
            await pilot.pause()
            assert sems_input.value == "6"

            # Edit to invalid value and click Save -> rejected, not written
            sems_input.value = "not-a-number"
            await pilot.pause()
            await pilot.click("#se_btn_save")
            await pilot.pause()
            err_widget = screen.query_one(f"#err_{sems_spec.widget_id}", Static)
            assert not err_widget.has_class("-hidden")
            assert json.loads(cfg_path.read_text(encoding="utf-8"))["performance_options"]["download_sems"] == 6

            # Fix to valid value (8) and save via Ctrl+S
            sems_input.value = "8"
            await pilot.pause()
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert err_widget.has_class("-hidden")

            await pilot.click("#se_btn_close")
            await pilot.pause()

        assert app.return_value is True
        saved = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert saved["performance_options"]["download_sems"] == 8
        assert saved["download_options"]["nfo"] is False
        assert saved["presets"] == {"daily": {"actions": ["download"]}}

    asyncio.run(_exercise())


def test_settings_editor_live_path_preview_overrides_and_search():
    base = _base_config()
    saved_configs: list[dict] = []

    async def _exercise():
        app = SettingsEditorApp(
            initial_tab="tab_paths",
            snapshot=_sample_snapshot(),
            config_loader=lambda: base,
            config_saver=lambda cfg: saved_configs.append(dict(cfg)),
            auth_loader=_sample_auth_summary,
            env={},
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            preview = screen.query_one("#se_path_preview", Static)
            assert "/data/ofscraper/a_creator/Posts/Videos/" in str(preview.render())

            save_input = screen.query_one(
                f"#{SPECS_BY_KEY['file_options.save_location'].widget_id}", Input
            )
            save_input.value = "/custom/media"
            await pilot.pause()
            assert str(preview.render()).startswith("/custom/media/a_creator/")

            # Add a per-creator override and save
            screen.query_one("#se_ovr_name", Input).value = "new_creator"
            screen.query_one("#se_ovr_save", Input).value = "/special/dir"
            await pilot.pause()
            screen.query_one("#se_btn_ovr_save").press()
            await pilot.pause()
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert saved_configs[-1]["creator_options"]["new_creator"] == {"save_location": "/special/dir"}

            # Switch sample creator to vip_creator -> creator_options override applied
            screen.query_one("#se_preview_creator", Select).value = "vip_creator"
            await pilot.pause()
            assert str(preview.render()).startswith("/vip/archive/vip_creator/VIP/")

            # Search jumps to matching tab (e.g. "rotate_logs" -> tab_logging)
            search = screen.query_one("#se_search", Input)
            search.value = "rotate_logs"
            await pilot.pause()
            assert screen.query_one("#se_tabs", TabbedContent).active == "tab_logging"

            await pilot.click("#se_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())


def test_settings_editor_auth_and_profiles_tab():
    state = {
        "site": "OnlyFans",
        "site_key": "onlyfans",
        "site_scope": None,
        "profile": "main_profile",
        "default_profile": "main_profile",
        "profiles": ["main_profile", "alt_profile"],
        "browser_called": 0,
        "manual_called": 0,
    }

    def _load_auth() -> AuthSummary:
        return _sample_auth_summary(
            site=state["site"],
            site_key=state["site_key"],
            profile=state["profile"],
            default_profile=state["default_profile"],
            profiles=tuple(state["profiles"]),
        )

    def _switch_site(site_key: str, scope: str = "session") -> None:
        state["site_key"] = site_key
        state["site_scope"] = scope
        state["site"] = "Fansly" if site_key == "fansly" else "OnlyFans"

    def _switch_profile(name: str, permanent: bool) -> None:
        if permanent:
            state["default_profile"] = name
        else:
            state["profile"] = name

    def _create_profile(name: str) -> None:
        if name not in state["profiles"]:
            state["profiles"].append(name)

    def _rename_profile(old: str, new: str) -> None:
        state["profiles"] = [new if p == old else p for p in state["profiles"]]
        if state["profile"] == old:
            state["profile"] = new

    def _delete_profile(name: str) -> None:
        state["profiles"] = [p for p in state["profiles"] if p != name]

    def _test_conn(_online: bool) -> list[dict[str, str]]:
        return [
            {"status": "PASS", "check": "OnlyFans login", "detail": "authenticated"},
            {"status": "WARN", "check": "ffmpeg", "detail": "not configured"},
        ]

    async def _exercise():
        app = SettingsEditorApp(
            initial_tab="tab_auth",
            snapshot=_sample_snapshot(),
            config_loader=_base_config,
            config_saver=lambda _cfg: None,
            auth_loader=_load_auth,
            connection_tester=_test_conn,
            browser_login_runner=lambda: state.__setitem__("browser_called", state["browser_called"] + 1),
            manual_auth_runner=lambda: state.__setitem__("manual_called", state["manual_called"] + 1),
            profile_switcher=_switch_profile,
            profile_creator=_create_profile,
            profile_renamer=_rename_profile,
            profile_deleter=_delete_profile,
            site_switcher=_switch_site,
            env={},
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen

            fields_text = str(screen.query_one("#se_auth_fields", Static).render())
            assert "abcd...wxyz" in fields_text

            await pilot.click("#se_btn_browser_login")
            await pilot.click("#se_btn_manual_auth")
            await pilot.pause()
            assert state["browser_called"] == 1
            assert state["manual_called"] == 1

            # Test Connection runs in background worker and updates results
            await pilot.click("#se_btn_test_conn")
            await app.workers.wait_for_complete()
            await pilot.pause()
            conn_text = str(screen.query_one("#se_conn_results", Static).render())
            assert "PASS" in conn_text and "OnlyFans login" in conn_text
            assert "WARN" in conn_text and "ffmpeg" in conn_text
            # the box is tall enough to show it, with the warning first
            assert screen.query_one("#se_conn_results", Static).content_size.height == 2
            assert conn_text.index("ffmpeg") < conn_text.index("OnlyFans login")
            status = str(screen.query_one("#se_status_msg", Static).render())
            assert status == "The login works. Warnings: ffmpeg. Details are above."

            # Create a new profile via TextInputModal
            await pilot.click("#se_btn_create_profile")
            await pilot.pause()
            app.screen.query_one("#modal_input", Input).value = "work_profile"
            await pilot.click("#modal_submit")
            await pilot.pause()
            assert "work_profile" in state["profiles"]

            # Rename active profile
            await pilot.click("#se_btn_rename_profile")
            await pilot.pause()
            app.screen.query_one("#modal_input", Input).value = "renamed_profile"
            await pilot.click("#modal_submit")
            await pilot.pause()
            assert state["profile"] == "renamed_profile"

            # Switch Site via SiteSwitchModal -> pick Fansly profile default (index 3)
            await pilot.click("#se_btn_switch_site")
            await pilot.pause()
            opt_list = app.screen.query_one("#modal_choices", OptionList)
            opt_list.highlighted = 3
            opt_list.action_select()
            await pilot.pause()
            assert state["site_key"] == "fansly"
            assert state["site_scope"] == "profile"

            # Reset Defaults confirmation modal
            await pilot.click("#se_btn_reset")
            await pilot.pause()
            await pilot.click("#modal_confirm")
            await pilot.pause()
            nfo_cb = screen.query_one(
                f"#{SPECS_BY_KEY['download_options.nfo'].widget_id}", Checkbox
            )
            assert nfo_cb.value is False

            await pilot.click("#se_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())


@pytest.mark.parametrize("button", ["#se_btn_browser_login", "#se_btn_manual_auth"])
def test_login_buttons_can_show_the_classic_terminal_prompts(button):
    # the login flows ask with InquirerPy, a prompt_toolkit app that starts
    # its own event loop; inside the TUI's loop that failed, so no browser
    # window or question ever appeared
    from prompt_toolkit.application import Application
    from prompt_toolkit.input import DummyInput
    from prompt_toolkit.output import DummyOutput

    answers: list[str] = []

    def _runner() -> None:
        prompt = Application(input=DummyInput(), output=DummyOutput())
        answers.append(prompt.run(pre_run=lambda: prompt.exit(result="picked")))

    async def _exercise():
        app = SettingsEditorApp(
            initial_tab="tab_auth",
            snapshot=_sample_snapshot(),
            config_loader=_base_config,
            config_saver=lambda _cfg: None,
            auth_loader=_sample_auth_summary,
            browser_login_runner=_runner,
            manual_auth_runner=_runner,
            env={},
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            await pilot.click(button)
            await pilot.pause()
            status = app.screen.query_one("#se_status_msg", Static)
            assert answers == ["picked"]
            assert not status.has_class("-error")

    asyncio.run(_exercise())


def test_login_error_still_resumes_suspend_context_cleanly(monkeypatch):
    # Textual's App.suspend() only calls resume_application_mode() after yield
    # when the `with` block exits normally (exc_type is None); catching outside
    # the `with` block would leave a real terminal wedged.
    exit_exc_types: list[type[BaseException] | None] = []
    resumed = False

    class _RealLikeSuspend:
        def __enter__(self) -> None:
            return None

        def __exit__(self, exc_type, exc_val, exc_tb) -> None:
            nonlocal resumed
            exit_exc_types.append(exc_type)
            if exc_type is None:
                resumed = True

    def _failing_runner() -> None:
        raise RuntimeError("browser launch failed")

    async def _exercise():
        app = SettingsEditorApp(
            initial_tab="tab_auth",
            snapshot=_sample_snapshot(),
            config_loader=_base_config,
            config_saver=lambda _cfg: None,
            auth_loader=_sample_auth_summary,
            browser_login_runner=_failing_runner,
            env={},
        )
        monkeypatch.setattr(SettingsEditorApp, "is_headless", property(lambda _self: False))
        monkeypatch.setattr(app, "suspend", _RealLikeSuspend)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            await pilot.click("#se_btn_browser_login")
            await pilot.pause()
            status = app.screen.query_one("#se_status_msg", Static)
            assert status.has_class("-error")
            assert "browser launch failed" in str(status.render())

    asyncio.run(_exercise())
    assert exit_exc_types == [None]
    assert resumed is True


@pytest.fixture
def shared_log_records():
    # the shared logger doesn't propagate, so caplog can't see it
    import logging

    records: list[logging.LogRecord] = []

    class _Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Keep(level=logging.DEBUG)
    logger = logging.getLogger("shared")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)


def _logged_traceback(records, error_name: str) -> bool:
    # an error line naming the error, and its traceback at TRACEBACK_
    import logging

    lines = [(r.levelno, r.getMessage()) for r in records]
    return any(level == logging.ERROR and error_name in text for level, text in lines) and any(
        level == logging.TRACEBACK_ and "Traceback" in text and error_name in text
        for level, text in lines
    )


def test_an_unexpected_login_error_is_logged_and_the_screen_stays_open(shared_log_records):
    def _runner() -> None:
        raise AttributeError("'dict' object has no attribute 'strip'")

    async def _exercise():
        app = SettingsEditorApp(
            initial_tab="tab_auth",
            snapshot=_sample_snapshot(),
            config_loader=_base_config,
            config_saver=lambda _cfg: None,
            auth_loader=_sample_auth_summary,
            browser_login_runner=_runner,
            env={},
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            await pilot.click("#se_btn_browser_login")
            await pilot.pause()
            assert app.is_running
            status = app.screen.query_one("#se_status_msg", Static)
            assert status.has_class("-error")
            assert "AttributeError" in str(status.render())

    asyncio.run(_exercise())
    assert _logged_traceback(shared_log_records, "AttributeError")


def test_a_crash_inside_the_app_reaches_the_log(shared_log_records):
    def _broken_loader() -> dict:
        raise KeyError("config_value")

    async def _exercise():
        app = SettingsEditorApp(
            snapshot=_sample_snapshot(),
            config_loader=_broken_loader,
            config_saver=lambda _cfg: None,
            auth_loader=_sample_auth_summary,
            env={},
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()

    # Textual raises the crash again when a test's run ends
    with pytest.raises(KeyError):
        asyncio.run(_exercise())
    assert _logged_traceback(shared_log_records, "KeyError")


@pytest.mark.parametrize(
    "exc",
    [
        ValueError("bad [/red] [unclosed"),
        AttributeError("bad [/red] [unclosed"),
    ],
)
def test_login_errors_resume_suspend_cleanly_and_escape_markup(monkeypatch, exc):
    exit_exc_types: list[type[BaseException] | None] = []
    resumed = False

    class _RealLikeSuspend:
        def __enter__(self) -> None:
            return None

        def __exit__(self, exc_type, exc_val, exc_tb) -> None:
            nonlocal resumed
            exit_exc_types.append(exc_type)
            if exc_type is None:
                resumed = True

    def _failing_runner() -> None:
        raise exc

    async def _exercise():
        app = SettingsEditorApp(
            initial_tab="tab_auth",
            snapshot=_sample_snapshot(),
            config_loader=_base_config,
            config_saver=lambda _cfg: None,
            auth_loader=_sample_auth_summary,
            browser_login_runner=_failing_runner,
            env={},
        )
        monkeypatch.setattr(SettingsEditorApp, "is_headless", property(lambda _self: False))
        monkeypatch.setattr(app, "suspend", _RealLikeSuspend)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            await pilot.click("#se_btn_browser_login")
            await pilot.pause()
            assert app.is_running
            status = app.screen.query_one("#se_status_msg", Static)
            assert status.has_class("-error")
            assert "bad [/red] [unclosed" in str(status.render())

    asyncio.run(_exercise())
    assert exit_exc_types == [None]
    assert resumed is True


# --- Review fixes: profile writes, legacy keys, failed profile actions, preview list ---


def _pick_choice(app, index: int) -> None:
    opt_list = app.screen.query_one("#modal_choices", OptionList)
    opt_list.highlighted = index
    opt_list.action_select()


def test_a_profile_change_on_disk_survives_a_later_save(monkeypatch, tmp_path):
    import ofscraper.utils.config.config as config_

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(_base_config(), indent=4), encoding="utf-8")
    monkeypatch.setattr(common_paths, "get_config_path", lambda: cfg_path)
    monkeypatch.setattr(config_, "config", None)

    # what ProfileManager.switch_profile(permanent=True) and rename_profile
    # do to config.json
    def _switch(name: str, permanent: bool) -> None:
        if permanent:
            config_.update_config("main_profile", name)

    def _rename(_old: str, new: str) -> None:
        config_.update_config("main_profile", new)

    async def _exercise():
        app = SettingsEditorApp(
            initial_tab="tab_auth",
            snapshot=_sample_snapshot(),
            auth_loader=_sample_auth_summary,
            profile_switcher=_switch,
            profile_renamer=_rename,
            env={},
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            profile_input = screen.query_one(f"#{SPECS_BY_KEY['main_profile'].widget_id}", Input)
            sems_input = screen.query_one(
                f"#{SPECS_BY_KEY['performance_options.download_sems'].widget_id}", Input
            )
            sems_input.value = "8"  # an unsaved edit the profile change must keep
            await pilot.pause()

            await pilot.click("#se_btn_default_profile")
            await pilot.pause()
            _pick_choice(app, 1)  # alt_profile
            await pilot.pause()
            assert profile_input.value == "alt_profile"
            assert sems_input.value == "8"

            await pilot.press("ctrl+s")
            await pilot.pause()
            saved = json.loads(cfg_path.read_text(encoding="utf-8"))
            assert saved["main_profile"] == "alt_profile"
            assert saved["performance_options"]["download_sems"] == 8

            await pilot.click("#se_btn_rename_profile")
            await pilot.pause()
            app.screen.query_one("#modal_input", Input).value = "renamed_profile"
            await pilot.click("#modal_submit")
            await pilot.pause()
            assert profile_input.value == "renamed_profile"

            sems_input.value = "9"
            await pilot.pause()
            await pilot.press("ctrl+s")
            await pilot.pause()
            await pilot.click("#se_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())

    saved = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert saved["main_profile"] == "renamed_profile"
    assert saved["performance_options"]["download_sems"] == 9


def test_editing_a_nested_key_drops_the_older_top_level_key_that_would_win(monkeypatch, tmp_path):
    cfg_path = tmp_path / "config.json"
    legacy = _base_config()
    legacy["dir_format"] = "{model_username}/legacy"  # read before file_options.dir_format
    legacy["textlength"] = 5  # not edited: stays
    cfg_path.write_text(json.dumps(legacy, indent=4), encoding="utf-8")
    monkeypatch.setattr(common_paths, "get_config_path", lambda: cfg_path)

    async def _exercise():
        app = SettingsEditorApp(
            initial_tab="tab_paths",
            snapshot=_sample_snapshot(),
            auth_loader=_sample_auth_summary,
            env={},
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            dir_input = app.screen.query_one(
                f"#{SPECS_BY_KEY['file_options.dir_format'].widget_id}", Input
            )
            assert dir_input.value == "{model_username}/legacy"
            dir_input.value = "{model_username}/edited"
            await pilot.pause()
            await pilot.press("ctrl+s")
            await pilot.pause()
            await pilot.click("#se_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())

    saved = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert config_data.get_dirformat(config=saved) == "{model_username}/edited"
    assert "dir_format" not in saved
    assert saved["textlength"] == 5


def test_older_key_names_of_an_edited_setting_are_removed_wherever_they_are():
    base = _base_config()
    base["cache-mode"] = "json"  # top-level, read first
    base["scripts"] = {"post_script": "/old/post.sh"}  # older section, read first
    base["file_options"]["space-replacer"] = "-"  # read after, when the new one is empty
    updated, errors = apply_draft_to_config(
        base,
        {
            "advanced_options.cache-mode": "disabled",
            "script_options.post_script": "/new/post.sh",
            "file_options.space_replacer": "_",
        },
        dirty_keys={
            "advanced_options.cache-mode",
            "script_options.post_script",
            "file_options.space_replacer",
        },
    )
    assert errors == {}
    assert config_data.cache_mode_helper(config=updated) == "disabled"
    assert config_data.get_post_script(config=updated) == "/new/post.sh"
    assert "cache-mode" not in updated
    assert "post_script" not in updated["scripts"]
    assert "space-replacer" not in updated["file_options"]
    # current keys of other settings are never taken for older names
    assert updated["metadata"] == base["metadata"]
    assert updated["responsetype"] == base["responsetype"]


def _real_profile_manager(monkeypatch, tmp_path):
    """the real ProfileManager on a temp config folder holding main_profile
    (active and default) and other_profile"""
    import ofscraper.managers.manager as manager
    from ofscraper.managers import profile

    monkeypatch.setattr(profile.common_paths, "get_config_home", lambda: tmp_path)
    monkeypatch.setattr(profile.profile_data, "get_active_profile", lambda: "main_profile")
    monkeypatch.setattr(profile.profile_data, "get_current_config_profile", lambda: "main_profile")
    (tmp_path / "main_profile").mkdir()
    (tmp_path / "other_profile").mkdir()
    main = manager.mainManager()
    main._profile_manager = profile.ProfileManager()
    monkeypatch.setattr(manager, "Manager", main)


def test_a_refused_profile_delete_or_rename_is_reported_as_an_error(monkeypatch, tmp_path):
    _real_profile_manager(monkeypatch, tmp_path)

    async def _exercise():
        app = SettingsEditorApp(
            initial_tab="tab_auth",
            snapshot=_sample_snapshot(),
            config_loader=_base_config,
            config_saver=lambda _cfg: None,
            auth_loader=lambda: _sample_auth_summary(profiles=("main_profile", "other_profile")),
            env={},
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            status = app.screen.query_one("#se_status_msg", Static)

            # the active profile can't be deleted
            await pilot.click("#se_btn_delete_profile")
            await pilot.pause()
            _pick_choice(app, 0)
            await pilot.pause()
            await pilot.click("#modal_confirm")
            await pilot.pause()
            assert status.has_class("-error")
            assert "Deleted" not in str(status.render())
            assert (tmp_path / "main_profile").is_dir()

            # nor renamed onto a profile that exists
            await pilot.click("#se_btn_rename_profile")
            await pilot.pause()
            app.screen.query_one("#modal_input", Input).value = "other"
            await pilot.click("#modal_submit")
            await pilot.pause()
            assert status.has_class("-error")
            assert "Renamed" not in str(status.render())
            assert (tmp_path / "main_profile").is_dir()

            await pilot.click("#se_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())


def test_preview_creator_list_follows_added_and_removed_overrides():
    async def _exercise():
        app = SettingsEditorApp(
            initial_tab="tab_paths",
            snapshot=_sample_snapshot(),
            config_loader=_base_config,
            config_saver=lambda _cfg: None,
            auth_loader=_sample_auth_summary,
            env={},
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            preview_select = screen.query_one("#se_preview_creator", Select)

            def _names() -> list[str]:
                return [str(value) for _label, value in preview_select._options]

            assert _names() == ["a_creator", "vip_creator"]

            screen.query_one("#se_ovr_name", Input).value = "new_creator"
            screen.query_one("#se_ovr_dir", Input).value = "{model_username}/NEW"
            await pilot.pause()
            screen.query_one("#se_btn_ovr_save").press()
            await pilot.pause()
            assert _names() == ["a_creator", "new_creator", "vip_creator"]

            preview_select.value = "new_creator"
            await pilot.pause()
            preview = screen.query_one("#se_path_preview", Static)
            assert "/new_creator/NEW/" in str(preview.render())

            screen.query_one("#se_btn_ovr_remove").press()
            await pilot.pause()
            assert _names() == ["a_creator", "vip_creator"]
            assert preview_select.value == "a_creator"
            assert "/new_creator/" not in str(preview.render())

            await pilot.click("#se_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())


def test_a_placeholder_fansly_login_is_not_ready_to_scrape(monkeypatch, patch_settings, tmp_path):
    from ofscraper.tui.settings_model import auth_ready

    # every value is set, but the token is the kind the Fansly client refuses
    auth = {"authorization_token": "ReplaceMe", "user_agent": "Mozilla/5.0 " + "x" * 40}
    summary = _real_auth_summary(monkeypatch, patch_settings, tmp_path, "fansly", "fansly_auth.json", auth)
    assert summary.status_label != "Configured"
    assert not auth_ready(summary)


def test_esc_can_leave_a_login_opened_from_settings():
    """The login asks on a thread of its own, which has to know that it can be left."""
    from ofscraper.prompts.cancel import _can_cancel, cancel_scope
    from ofscraper.tui.settings_editor import _run_outside_event_loop

    seen = []
    with cancel_scope():
        _run_outside_event_loop(lambda: seen.append(_can_cancel.get()))
    assert seen == [True]


@pytest.mark.parametrize("size", [(80, 24), (120, 30), (150, 45)])
def test_the_warnings_of_test_connection_can_be_seen_and_are_logged(size, shared_log_records):
    folder = "D:\\[red]\\[2026]"
    results = [{"status": "PASS", "check": f"check {n}", "detail": "fine"} for n in range(20)]
    results.append({"status": "WARN", "check": "save folder", "detail": f"{folder} isn't there"})

    async def _exercise():
        app = SettingsEditorApp(
            initial_tab="tab_auth",
            snapshot=_sample_snapshot(),
            config_loader=_base_config,
            config_saver=lambda _cfg: None,
            auth_loader=_sample_auth_summary,
            connection_tester=lambda _online: results,
            env={},
        )
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            app.screen._start_test_connection()
            await app.workers.wait_for_complete()
            await pilot.pause()
            box = app.screen.query_one("#se_conn_results", Static)
            # its first line, the warning, is on screen
            assert app.screen.find_widget(box).visible_region.contains(*box.content_region.offset)
            assert "save folder" in str(box.render()).splitlines()[0]

    asyncio.run(_exercise())
    # the log's handlers read markup: the folder has to come out as it is
    logged = [Text.from_markup(r.getMessage()).plain for r in shared_log_records if "Test Connection" in r.getMessage()]
    assert logged == [f"Test Connection: WARN save folder: {folder} isn't there"]


def test_test_connection_puts_failures_before_warnings_and_names_them(shared_log_records):
    results = [
        {"status": "PASS", "check": "config file", "detail": "fine"},
        {"status": "WARN", "check": "ffprobe", "detail": "not found"},
        {"status": "FAIL", "check": "OnlyFans login", "detail": "rejected"},
        {"status": "FAIL", "detail": "a check with no name"},
        {"status": "FAIL", "check": "ffmpeg", "detail": "not found"},
    ]

    async def _exercise():
        app = SettingsEditorApp(
            initial_tab="tab_auth",
            snapshot=_sample_snapshot(),
            config_loader=_base_config,
            config_saver=lambda _cfg: None,
            auth_loader=_sample_auth_summary,
            connection_tester=lambda _online: results,
            env={},
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            app.screen._start_test_connection()
            await app.workers.wait_for_complete()
            await pilot.pause()
            lines = str(app.screen.query_one("#se_conn_results", Static).render()).splitlines()
            assert [line[1:5] for line in lines] == ["FAIL", "FAIL", "FAIL", "WARN", "PASS"]
            status = app.screen.query_one("#se_status_msg", Static)
            assert status.has_class("-error")
            assert str(status.render()) == "Problems found: OnlyFans login, ffmpeg. Details are above."

    asyncio.run(_exercise())
    levels = [r.levelname for r in shared_log_records if "Test Connection" in r.getMessage()]
    assert levels == ["ERROR", "ERROR", "ERROR", "WARNING"]
