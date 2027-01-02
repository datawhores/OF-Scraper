"""Tests for the Phase 4 Tools, Diagnostics (Doctor), Verify, Maintenance, and Manual URLs TUI."""

from __future__ import annotations

import asyncio
import contextlib
import pathlib
import sqlite3
import threading
from contextlib import closing

import pytest
from textual.widgets import Button, Checkbox, Input, Select, Static, TextArea

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.commands.tools as tools_mod
from ofscraper.classes.table.sections.table import DataTableExtended
from ofscraper.db.operations_.media import mediaCreate
from ofscraper.db.operations_.posts import postCreate
from ofscraper.tui.state import AUTH_OK, StatusSnapshot
from ofscraper.tui.tools_model import (
    MAINTENANCE_TOOLS,
    DoctorResult,
    ToolRunResult,
    build_manual_cli_command,
    build_tool_cli_command,
    parse_manual_urls,
    run_verify_tool,
    run_verify_undo,
    validate_manual_urls,
)
from ofscraper.tui.tools_screen import ToolsDiagnosticsApp, ToolsDiagnosticsScreen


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


def _make_verify_db(tmp_path: pathlib.Path) -> pathlib.Path:
    """Create a real SQLite user_data.db with 1 ok file, 1 missing file, and 1 empty file."""
    db = tmp_path / ".data" / "5" / "user_data.db"
    db.parent.mkdir(parents=True)
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "ok.jpg").write_bytes(b"abc")
    (lib / "empty.jpg").write_bytes(b"")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(mediaCreate)
        conn.execute(postCreate)
        for media_id, post_id, name in (
            (1, 100, "ok.jpg"),
            (2, 101, "gone.jpg"),
            (3, 102, "empty.jpg"),
        ):
            conn.execute(
                "INSERT INTO medias (media_id, post_id, directory, filename, size, api_type, "
                "media_type, downloaded, model_id, unlocked, skip_permanent) "
                "VALUES (?,?,?,?,3,'Timeline','Images',1,5,1,0)",
                (media_id, post_id, str(lib), name),
            )
    return db


def _downloaded_flags(db: pathlib.Path) -> dict[int, int]:
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute("SELECT media_id, downloaded FROM medias").fetchall()
    return {int(mid): int(dl) for mid, dl in rows}


# --- Pure-Python tests ---


def test_manual_url_validation_uses_real_classifiers():
    accepted = [
        "onlyfans.com/12345/a_creator",
        "https://www.onlyfans.com/12345/a_creator",
        "fansly.com/post/999",
        "https://m.fansly.com/post/999",
        "https://fansly.com/messages/12345/67890",
        "https://onlyfans.com/my/chats/chat/12345/?firstId=67890",
        "987654321",
    ]
    rejected = [
        "https://notfansly.com/post/999",
        "https://onlyfans.com.evil.example/1",
        "not-a-url",
    ]
    valid, invalid = validate_manual_urls([*accepted, *rejected])
    assert valid == accepted
    assert invalid == rejected

    parsed = parse_manual_urls("onlyfans.com/12345/a_creator\nfansly.com/post/999, onlyfans.com/12345/a_creator")
    assert parsed == ["onlyfans.com/12345/a_creator", "fansly.com/post/999"]
    cmd = build_manual_cli_command(parsed, ("Images",))
    assert cmd.startswith("ofscraper manual onlyfans.com/12345/a_creator fansly.com/post/999 ")
    assert "--mediatype images" in cmd
    # the preview is a command the real CLI takes, with the same URLs
    import shlex

    from ofscraper.utils.args.parse.commands.main import program

    params, _name = program.main(shlex.split(cmd)[1:], standalone_mode=False)
    assert sorted(params["url"]) == sorted(parsed)


def test_all_db_tools_and_health_are_surfaced_with_db_cli_commands():
    surfaced_keys = {key for key, _label in MAINTENANCE_TOOLS}
    for db_short, tool_name in tools_mod.DB_TOOLS.items():
        if tool_name == "verify":
            continue  # Verify has its own dedicated tab
        assert tool_name in surfaced_keys
        assert build_tool_cli_command(tool_name) == f"ofscraper db {db_short}"
    assert "health" in surfaced_keys
    assert build_tool_cli_command("health") == "ofscraper health"


def test_verify_preview_non_mutation_and_apply_undo_round_trip(tmp_path):
    db = _make_verify_db(tmp_path)
    before = _downloaded_flags(db)
    assert before == {1: 1, 2: 1, 3: 1}

    preview = run_verify_tool(str(db), apply=False, allow_missing=True)
    assert preview.ok is True
    assert preview.mode == "preview"
    assert len(preview.verify_rows) == 1
    assert preview.verify_rows[0].missing == 1
    assert preview.verify_rows[0].empty == 1
    assert _downloaded_flags(db) == before

    applied = run_verify_tool(str(db), apply=True, allow_missing=True)
    assert applied.ok is True
    assert applied.undo_files
    after_apply = _downloaded_flags(db)
    assert after_apply[1] == 1
    assert after_apply[2] == 0
    assert after_apply[3] == 0

    undone = run_verify_undo(applied.undo_files[0], apply=True)
    assert undone.ok is True
    assert _downloaded_flags(db) == before


# --- Textual Pilot tests ---


def test_tools_screen_doctor_offline_online_runs_in_worker_and_auth_button():
    calls: list[bool] = []
    auth_opened: list[bool] = []

    def _doctor(online: bool):
        calls.append(online)
        return (
            [
                DoctorResult("PASS", "config file", "ok"),
                DoctorResult("WARN", "OnlyFans login", "online check" if online else "offline"),
            ],
            "PASS  config file  ok",
        )

    async def _exercise():
        app = ToolsDiagnosticsApp(
            initial_tab="tab_doctor",
            snapshot=_sample_snapshot(),
            doctor_runner=_doctor,
            open_auth_callback=lambda: auth_opened.append(True),
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, ToolsDiagnosticsScreen)
            assert calls == [False]
            assert "PASS" in str(screen.query_one("#td_doctor_results", Static).render())

            await pilot.click("#td_btn_doc_online")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert calls == [False, True]
            assert "online check" in str(screen.query_one("#td_doctor_results", Static).render())

            await pilot.click("#td_btn_doc_copy")
            await pilot.click("#td_btn_doc_auth")
            await pilot.pause()
            assert auth_opened == [True]

            await pilot.click("#td_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())


def test_doctor_arrow_keys_go_to_the_control_that_way():
    # from Copy Redacted Report, left went to the tab bar and down to the
    # results panel (nothing to scroll, so nothing looked selected): both
    # were judged by their middles, which for something that wide is far off
    async def _exercise():
        app = ToolsDiagnosticsApp(
            initial_tab="tab_doctor",
            snapshot=_sample_snapshot(),
            doctor_runner=lambda online: ([], ""),
            auto_run_doctor=False,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            went = {}
            for key in ("left", "right", "up", "down"):
                screen.query_one("#td_btn_doc_copy").focus()
                await pilot.pause()
                await pilot.press(key)
                await pilot.pause()
                went[key] = app.focused.id or type(app.focused).__name__
            assert went == {
                "left": "td_btn_doc_auth",
                "right": "td_btn_doc_copy",  # nothing that way: it stays
                "up": "ContentTabs",
                "down": "td_btn_close",
            }

    asyncio.run(_exercise())


def test_tools_screen_verify_preview_apply_and_undo_with_real_sqlite(tmp_path):
    db = _make_verify_db(tmp_path)

    async def _exercise():
        app = ToolsDiagnosticsApp(
            initial_tab="tab_verify",
            snapshot=_sample_snapshot(),
            auto_run_doctor=False,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            screen.query_one("#td_verify_path", Input).value = str(db)
            screen.query_one("#td_verify_allow_missing", Checkbox).value = True
            await pilot.pause()

            await pilot.click("#td_btn_verify_preview")
            await app.workers.wait_for_complete()
            await pilot.pause()
            table = screen.query_one("#td_verify_table", DataTableExtended)
            assert table.row_count == 1
            assert _downloaded_flags(db) == {1: 1, 2: 1, 3: 1}
            assert screen.query_one("#td_btn_verify_undo", Button).disabled is True

            await pilot.click("#td_btn_verify_apply")
            await pilot.pause()
            await pilot.click("#modal_confirm")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert _downloaded_flags(db) == {1: 1, 2: 0, 3: 0}
            assert screen.query_one("#td_btn_verify_undo", Button).disabled is False

            await pilot.click("#td_btn_verify_undo")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert _downloaded_flags(db) == {1: 1, 2: 1, 3: 1}

            await pilot.click("#td_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())


def test_tools_screen_maintenance_and_merge_suspends_cleanly():
    maint_calls: list[tuple[str, str, str, bool]] = []
    merge_events: list[str] = []
    ui_thread = threading.get_ident()

    def _maint(tool: str, path: str, extra: str, apply: bool) -> ToolRunResult:
        maint_calls.append((tool, path, extra, apply))
        return ToolRunResult(
            tool=tool,
            mode="apply" if apply else "preview",
            ok=True,
            summary=f"{tool} {'applied' if apply else 'previewed'}",
            output="sample report output",
        )

    def _merge() -> None:
        # Must run on the UI thread inside suspend_context, never in a worker thread
        assert threading.get_ident() == ui_thread
        merge_events.append("merge_ran")

    async def _exercise():
        app = ToolsDiagnosticsApp(
            initial_tab="tab_maintenance",
            snapshot=_sample_snapshot(),
            maint_runner=_maint,
            merge_runner=_merge,
            auto_run_doctor=False,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen

            # Spy on _suspend_context to prove merge enters it
            @contextlib.contextmanager
            def _tracked_suspend():
                merge_events.append("suspend_enter")
                yield
                merge_events.append("suspend_exit")

            screen._suspend_context = _tracked_suspend

            screen.query_one("#td_maint_path", Input).value = "/tmp/ofdl"
            await pilot.click("#td_btn_maint_preview")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert maint_calls[-1] == ("import_ofdl", "/tmp/ofdl", "", False)
            assert "ofscraper db import-ofdl" in str(
                screen.query_one("#td_maint_preview", Static).render()
            )

            # Switch to merge and Apply -> suspends cleanly and runs merge on main thread
            screen.query_one("#td_tool_select", Select).value = "merge"
            await pilot.pause()
            await pilot.click("#td_btn_maint_apply")
            await pilot.pause()
            await pilot.click("#modal_confirm")
            await pilot.pause()
            assert merge_events == ["suspend_enter", "merge_ran", "suspend_exit"]

            await pilot.click("#td_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())


def test_tools_screen_health_runs_in_process_against_the_session_config(monkeypatch, tmp_path):
    # The session's --config folder holds the status file; the default
    # config folder (the scratch home) has none
    import ofscraper.commands.health as health
    import ofscraper.utils.paths.common as common_paths

    config_home = tmp_path / "cfg"
    config_home.mkdir()
    status = config_home / "status.json"
    status.write_text('{"mode": "daemon", "state": "stopped"}', encoding="utf-8")
    monkeypatch.setattr(common_paths, "get_config_path", lambda: config_home / "config.json")
    _healthy, expected = health.check_file(status, max_quiet_minutes=health.DEFAULT_MAX_QUIET_MINUTES)

    async def _exercise():
        app = ToolsDiagnosticsApp(
            initial_tab="tab_maintenance",
            snapshot=_sample_snapshot(),
            auto_run_doctor=False,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            screen.query_one("#td_tool_select", Select).value = "health"
            await pilot.pause()
            await pilot.click("#td_btn_maint_preview")
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.pause()
            output = str(screen.query_one("#td_maint_output", Static).render())
            await pilot.click("#td_btn_close")
            await pilot.pause()
        return output

    output = asyncio.run(_exercise())
    assert expected in output


def test_maintenance_tool_usage_error_is_a_failed_result(capsys):
    from ofscraper.tui.tools_model import run_maintenance_tool

    result = run_maintenance_tool("health", extra_args="--no-such-option")
    assert result.ok is False
    assert "status 2" in result.summary
    assert "--no-such-option" in capsys.readouterr().err


def test_tools_screen_manual_urls_download():
    manual_calls: list[tuple[list[str], list[str]]] = []

    def _manual(urls, mts):
        manual_calls.append((list(urls), list(mts)))

    async def _exercise():
        app = ToolsDiagnosticsApp(
            initial_tab="tab_manual",
            snapshot=_sample_snapshot(),
            manual_runner=_manual,
            auto_run_doctor=False,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            screen.query_one("#td_manual_urls", TextArea).load_text(
                "onlyfans.com/111/a_creator\nm.fansly.com/post/222"
            )
            await pilot.click("#td_mt_audios")
            await pilot.pause()
            assert "--mediatype images,videos" in str(
                screen.query_one("#td_manual_preview", Static).render()
            )
            await pilot.click("#td_btn_manual_download")
            await pilot.pause()
            assert manual_calls == [
                (
                    ["onlyfans.com/111/a_creator", "m.fansly.com/post/222"],
                    ["Images", "Videos"],
                )
            ]

            await pilot.click("#td_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())


@pytest.mark.parametrize(
    "exc",
    [
        ValueError("bad [/red] [unclosed"),
        AttributeError("bad [/red] [unclosed"),
    ],
)
def test_tools_screen_merge_and_manual_errors_resume_suspend_and_escape_markup(monkeypatch, exc):
    exit_exc_types: list[type[BaseException] | None] = []
    resumes = 0

    class _RealLikeSuspend:
        def __enter__(self) -> None:
            return None

        def __exit__(self, exc_type, exc_val, exc_tb) -> None:
            nonlocal resumes
            exit_exc_types.append(exc_type)
            if exc_type is None:
                resumes += 1

    def _failing_merge() -> None:
        raise exc

    def _failing_manual(_urls, _mts) -> None:
        raise exc

    async def _exercise():
        app = ToolsDiagnosticsApp(
            initial_tab="tab_maintenance",
            snapshot=_sample_snapshot(),
            merge_runner=_failing_merge,
            manual_runner=_failing_manual,
            auto_run_doctor=False,
        )
        monkeypatch.setattr(ToolsDiagnosticsApp, "is_headless", property(lambda _self: False))
        monkeypatch.setattr(app, "suspend", _RealLikeSuspend)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen

            # Merge failure: resumes suspend cleanly and displays raw markup safely
            screen.query_one("#td_tool_select", Select).value = "merge"
            await pilot.pause()
            await pilot.click("#td_btn_maint_apply")
            await pilot.pause()
            await pilot.click("#modal_confirm")
            await pilot.pause()
            assert app.is_running
            maint_status = screen.query_one("#td_maint_status", Static)
            assert maint_status.has_class("-error")
            assert "bad [/red] [unclosed" in str(maint_status.render())

            # Manual download failure: resumes suspend cleanly and displays raw markup safely
            screen.query_one("#td_tabs").active = "tab_manual"
            await pilot.pause()
            screen.query_one("#td_manual_urls", TextArea).load_text("onlyfans.com/111/a_creator")
            await pilot.click("#td_btn_manual_download")
            await pilot.pause()
            assert app.is_running
            manual_status = screen.query_one("#td_manual_status", Static)
            assert manual_status.has_class("-error")
            assert "bad [/red] [unclosed" in str(manual_status.render())

            await pilot.click("#td_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())
    assert exit_exc_types == [None, None]
    assert resumes == 2


def test_tools_screen_merge_runs_the_real_merge(monkeypatch, tmp_path):
    """The merge and its prompts start event loops, which can't be done on Textual's."""
    import ofscraper.utils.merge as merge_utils

    old = tmp_path / "old"
    old.mkdir()
    finished = []

    def _backup_prompt() -> bool:
        # what every InquirerPy prompt does
        asyncio.run(asyncio.sleep(0))
        return True

    monkeypatch.setattr(merge_utils.prompts, "backup_prompt_db", _backup_prompt)
    monkeypatch.setattr(merge_utils.prompts, "folder_prompt_db", lambda: str(old))
    monkeypatch.setattr(merge_utils.prompts, "new_db_prompt", lambda: str(tmp_path / "new"))
    monkeypatch.setattr(merge_utils.prompts, "confirm_prompt_db", lambda *_a: True)
    monkeypatch.setattr(
        merge_utils.prompts, "confirm_db_continue", lambda *result: finished.append(result)
    )

    async def _exercise():
        app = ToolsDiagnosticsApp(
            initial_tab="tab_maintenance", snapshot=_sample_snapshot(), auto_run_doctor=False
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            app.screen.query_one("#td_tool_select", Select).value = "merge"
            await pilot.pause()
            await pilot.click("#td_btn_maint_apply")
            await pilot.pause()
            await pilot.click("#modal_confirm")
            await pilot.pause()
            return str(app.screen.query_one("#td_maint_status", Static).render())

    assert asyncio.run(_exercise()) == "Merge Databases completed."
    assert len(finished) == 1


def test_esc_leaves_a_merge_opened_from_the_tools_screen(monkeypatch):
    import ofscraper.utils.merge as merge_utils
    from ofscraper.prompts.cancel import PromptCancelled, _can_cancel

    def _esc() -> bool:
        # what prompts.cancel.cancel does for the Esc key
        if _can_cancel.get():
            raise PromptCancelled
        return False

    monkeypatch.setattr(merge_utils.prompts, "backup_prompt_db", _esc)

    async def _exercise():
        app = ToolsDiagnosticsApp(
            initial_tab="tab_maintenance", snapshot=_sample_snapshot(), auto_run_doctor=False
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            app.screen.query_one("#td_tool_select", Select).value = "merge"
            await pilot.pause()
            await pilot.click("#td_btn_maint_apply")
            await pilot.pause()
            await pilot.click("#modal_confirm")
            await pilot.pause()
            assert app.is_running
            return str(app.screen.query_one("#td_maint_status", Static).render())

    assert asyncio.run(_exercise()) == "Left Merge Databases."


def test_outside_loop_cleans_up_its_event_loop():
    from ofscraper.tui.outside_loop import run_outside_event_loop
    from ofscraper.utils.context.run_async import run

    closed = []
    kept = []

    async def _pages():
        try:
            yield 1
        finally:
            await asyncio.sleep(0)
            closed.append("pages")

    async def _waits():
        try:
            await asyncio.Event().wait()
        finally:
            closed.append("task")

    @run
    async def _runner():
        pages = _pages()
        await anext(pages)
        task = asyncio.create_task(_waits())
        await asyncio.sleep(0)
        kept.extend([asyncio.get_running_loop(), pages, task])

    run_outside_event_loop(_runner)
    assert sorted(closed) == ["pages", "task"]
    assert kept[0].is_closed()


def test_outside_loop_cleanup_error_is_logged_and_doesnt_hide_the_runners(caplog):
    from ofscraper.tui.outside_loop import run_outside_event_loop
    from ofscraper.utils.context.run_async import run

    loops = []

    @run
    async def _runner():
        loop = asyncio.get_running_loop()
        loops.append(loop)

        def _broken():
            raise OSError("cleanup broke")

        loop.shutdown_asyncgens = _broken
        raise ValueError("the real error")

    with caplog.at_level("ERROR", logger="shared"), pytest.raises(ValueError, match="the real error"):
        run_outside_event_loop(_runner)
    assert loops[0].is_closed()
    assert "cleanup broke" in caplog.text
