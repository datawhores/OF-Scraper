"""Lines of the log file that were garbled, doubled or without their level."""

import logging
import re
from types import SimpleNamespace

import pytest

import ofscraper.commands.scraper.actions.utils.log as action_log
import ofscraper.data.api.common.logs.logs as api_logs
import ofscraper.filters.models.utils.logs as user_logs
import ofscraper.main.open.load  # noqa: F401
import ofscraper.utils.config.data as config_data
import ofscraper.utils.logs.once as once
import ofscraper.utils.logs.other as other
import ofscraper.utils.logs.utils.level as level
import ofscraper.utils.logs.utils.sensitive as sensitive
import ofscraper.utils.paths.common as common_paths
import ofscraper.utils.settings as settings


@pytest.fixture(autouse=True)
def nothing_masked(monkeypatch):
    """Values other tests had masked, such as an account id "1", don't count here."""
    monkeypatch.setattr(sensitive, "getSenstiveDict", dict)


@pytest.fixture
def lines(monkeypatch):
    """What the trace helpers and the download log write, as given to the logger."""
    written = []
    log = SimpleNamespace(trace=written.append, debug=written.append)
    for module in (api_logs, user_logs):
        monkeypatch.setattr(module, "log", log)
        monkeypatch.setattr(module, "is_trace", lambda: True)
    monkeypatch.setattr(action_log.common_globals, "log", log, raising=False)
    return written


def test_a_line_of_the_file_says_its_level_and_where_it_is_from(monkeypatch, tmp_path):
    level.addtrace()
    monkeypatch.setattr(common_paths, "getlogpath", lambda: tmp_path / "a.log")
    monkeypatch.setattr(config_data, "get_discord", lambda *a, **k: "")
    monkeypatch.setattr(settings, "get_settings", lambda: SimpleNamespace(discord_level="OFF", log_level="TRACE"))
    monkeypatch.setattr(other, "log_queue_listener", None)
    log = logging.getLogger("test_log_lines")
    log.propagate = False
    try:
        other.add_other_handler(log)
        log.warning("careful")
        log.trace("[bold]small[/bold]")
    finally:
        listener = other.log_queue_listener
        listener.stop()
        for handler in listener.handlers:
            handler.close()
        log.handlers.clear()
    first, second = (tmp_path / "a.log").read_text(encoding="utf-8").splitlines()
    here = r"\[test_log_lines\.test_a_line_of_the_file_says_its_level_and_where_it_is_from:\d+\]"
    time = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d"
    assert re.fullmatch(rf"{time} WARNING    {here} careful", first)
    assert re.fullmatch(rf"{time} TRACE      {here} small", second)


def test_raw_items_of_a_page_are_logged_once_with_their_offset(lines):
    api_logs.trace_progress_log("Labels", ["x", "y"], offset=20)
    assert lines[1:] == [
        "[bold]\\[Labels In progress raw data][/bold] offset: 20 current item count: 0 data: x",
        "[bold]\\[Labels In progress raw data][/bold] offset: 20 current item count: 1 data: y",
    ]


def test_raw_items_without_an_offset(lines):
    api_logs.trace_progress_log("Labels", ["x"])
    assert lines[1:] == ["[bold]\\[Labels In progress raw data][/bold] current item count: 0 data: x"]


def test_a_title_is_text(lines):
    user_logs.trace_log_user([], " active ")
    assert lines == ["Active"]


def test_the_temp_file_is_named_as_it_is(lines):
    holder = SimpleNamespace(tempfilepath="/a b/c.d (1).part")
    log = SimpleNamespace(debug=lines.append)
    action_log.temp_file_logger(holder, None, innerlog=log, attempt=SimpleNamespace(get=lambda: 1))
    assert lines[0].endswith("temp file path /a b/c.d (1).part")


def test_the_download_progress_is_one_tidy_line(lines, monkeypatch):
    counts = {"photo_count": 1, "audio_count": 2, "video_count": 3, "forced_skipped": 4, "skipped": 5, "stopped": 5}
    for name, value in {**counts, "total_bytes": 1_000_000}.items():
        monkeypatch.setattr(action_log.common_globals, name, value, raising=False)
    action_log.log_download_progress("videos")
    assert lines == [
        "In progress -> 1 MB (6 downloads total \\[3 videos, 2 audios, 1 photos], 4 skipped, 5 failed, 5 stopped)"
    ]


def test_the_first_pages_offset_is_in_the_trace_log(monkeypatch):
    import ofscraper.data.api.common.logs.logs as page_logs

    lines = []
    monkeypatch.setattr(page_logs, "is_trace", lambda: True)
    monkeypatch.setattr(page_logs, "log", type("Log", (), {"trace": staticmethod(lines.append)}))
    for offset in (0, 10, None, False):
        page_logs.trace_progress_log("posts", ["entry"], offset=offset)
    pages = lines[1::2]
    assert "0" in pages[0] and pages[0] != pages[2]
    assert "10" in pages[1]
    assert pages[2] == pages[3]


# --- notes that repeated for every media item ---


@pytest.fixture
def shared_records():
    # the shared logger doesn't pass its lines on, so caplog can't see them
    records = []

    class _Keep(logging.Handler):
        def emit(self, record):
            records.append(record)

    logger = logging.getLogger("shared")
    handler, old_level = _Keep(level=1), logger.level
    logger.addHandler(handler)
    logger.setLevel(1)
    once.forget()
    try:
        yield records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        once.forget()


def _said(records, text):
    return [r.getMessage() for r in records if text in r.getMessage()]


def test_a_disabled_script_is_noted_once_per_run(shared_records):
    import ofscraper.scripts.runner as runner

    for _ in range(3):
        assert runner.script_ready(None, "naming script") is False
    assert _said(shared_records, "Naming script is disabled") == [
        "Naming script is disabled; skipping execution"
    ]


def test_args_are_logged_only_when_they_change(shared_records):
    import ofscraper.utils.args.globals as global_args
    import ofscraper.utils.args.mutators.write as write

    before = global_args.args
    try:
        write.setArgs(SimpleNamespace(metadata="update"))
        write.setArgs(SimpleNamespace(metadata="update"))
        write.setArgs(SimpleNamespace(metadata="check"))
    finally:
        global_args.args = before
    assert len(_said(shared_records, "args changing to")) == 2


def test_log_once_logs_a_note_once_until_forgotten(shared_records):
    logger = logging.getLogger("shared")
    for _ in range(3):
        once.log_once(logger, logging.INFO, "Metadata mode is on")
    once.forget()
    once.log_once(logger, logging.INFO, "Metadata mode is on")
    assert len(_said(shared_records, "Metadata mode is on")) == 2


def test_a_new_scrape_run_allows_once_notes_again(shared_records, monkeypatch, tmp_path):
    import ofscraper.main.close.status_file as status_file
    import ofscraper.scripts.runner as runner
    from ofscraper.commands.utils.scrape_context import scrape_context_manager

    monkeypatch.setenv("OFSC_STATUS_FILE", str(tmp_path / "status.json"))
    try:
        for _ in range(2):
            with scrape_context_manager():
                for _ in range(3):
                    assert runner.script_ready(None, "naming script") is False
    finally:
        status_file.reset()
    assert _said(shared_records, "Naming script is disabled") == [
        "Naming script is disabled; skipping execution",
        "Naming script is disabled; skipping execution",
    ]