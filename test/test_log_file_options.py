"""The log file as JSON, in parts of a given size, and with the ID of the run."""

import copy
import json
import logging

import pytest

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.utils.config.data as config_data
import ofscraper.utils.logs.close as close
import ofscraper.utils.logs.logger as logger
import ofscraper.utils.logs.other as other
import ofscraper.utils.logs.utils.sensitive as sensitive
import ofscraper.utils.settings as settings


@pytest.fixture
def start(monkeypatch, tmp_path):
    """start(LOG_FORMAT=..., rotate=...) sets up the log and gives back its logger."""
    shared = logging.getLogger("shared")
    before = shared.level, shared.propagate, shared.handlers[:]
    shared.handlers.clear()
    values = copy.copy(settings.get_settings())
    values.discord_level, values.log_level, values.output_level = "OFF", "DEBUG", "PROMPT"
    values.profile = "second"
    real = other.of_env.getattr
    monkeypatch.setattr(settings, "get_settings", lambda: values)
    monkeypatch.setattr(sensitive, "_USER_ADDED_PATTERNS", {})
    monkeypatch.setattr(sensitive.paths, "get_username", lambda: None)
    monkeypatch.setattr(other.common_paths, "getlogpath", lambda: tmp_path / "ofscraper_1.2.log")
    monkeypatch.setattr(other, "log_queue_listener", None)

    def start(rotate=True, **env):
        monkeypatch.setattr(other.of_env, "getattr", lambda key: env.get(key, real(key)))
        monkeypatch.setattr(config_data, "get_rotate_logs", lambda *a, **k: rotate)
        return logger.get_shared_logger()

    yield start
    close.gracefulClose()
    shared.setLevel(before[0])
    shared.propagate, shared.handlers[:] = before[1], before[2]


def _files(folder):
    close.gracefulClose()
    return {p.name: p.read_text(encoding="utf-8").splitlines() for p in folder.glob("*.log")}


def _only(folder):
    return next(iter(_files(folder).values()))


def test_json_has_one_object_per_line(start, tmp_path):
    log = start(LOG_FORMAT=" JSON ")
    log.warning('[bold]Failed[/bold] é "x"\nsecond line sess=abcdef')
    line = json.loads(_only(tmp_path)[0])
    assert line.pop("time")[10] == "T"
    assert isinstance(line.pop("pid"), int) and len(line.pop("run")) == 6 and line.pop("line") > 0
    assert line == {
        "profile": "second_profile",
        "level": "WARNING",
        "logger": "shared",
        "module": "test_log_file_options",
        "function": "test_json_has_one_object_per_line",
        "message": 'Failed é "x"\nsecond line sess={sess}',
    }


def test_json_holds_the_traceback(start, tmp_path):
    log = start(LOG_FORMAT="json")
    try:
        raise ValueError("no answer")
    except ValueError:
        log.exception("Failed")
    message = json.loads(_only(tmp_path)[0])["message"]
    assert message.startswith("Failed\nTraceback") and message.endswith("ValueError: no answer")


def test_the_log_goes_on_in_a_new_file_at_the_size(start, tmp_path):
    log = start(LOG_MAX_SIZE="1KB")
    for number in range(40):
        log.info(f"line {number} " + "x" * 100)
    files = _files(tmp_path)
    names = ["ofscraper_1.2.log"] + [f"ofscraper_1.2.{n}.log" for n in range(2, len(files) + 1)]
    assert len(files) > 3 and set(files) == set(names)
    lines = [line for name in names for line in files[name]]
    numbers = [int(line.split("line ")[1].split()[0]) for line in lines if "line " in line and "xxx" in line]
    assert numbers == list(range(40))  # in order, none lost or doubled
    assert all(p.stat().st_size < 1300 for p in tmp_path.glob("*.log"))


def test_a_later_run_goes_on_in_the_last_part(start, tmp_path):
    for name in ("ofscraper_1.2.log", "ofscraper_1.2.2.log"):
        (tmp_path / name).write_text("y" * 2000 + "\n", encoding="utf-8")
    (tmp_path / "ofscraper_1.2.3.log").write_text("some room\n", encoding="utf-8")
    start(LOG_MAX_SIZE="1KB").info("next")
    files = _files(tmp_path)
    assert files["ofscraper_1.2.3.log"][0] == "some room" and "next" in files["ofscraper_1.2.3.log"][1]
    assert len(files) == 3


@pytest.mark.parametrize("size", ["0", "", "lots"])
def test_no_size_or_a_wrong_one_means_no_limit(start, tmp_path, size):
    log = start(LOG_MAX_SIZE=size)
    for _ in range(50):
        log.info("x" * 100)
    lines = _only(tmp_path)
    assert sum("xxx" in line for line in lines) == 50
    assert any("isn't a size" in line for line in lines) == (size == "lots")


def test_runs_that_share_a_file_are_told_apart(start, tmp_path):
    log = start(rotate=False)
    log.info("first")
    logger.resetLogger()
    log.info("second")
    runs = {line.split()[-1]: line.split()[2] for line in _only(tmp_path)}
    assert len(runs["first"]) == len(runs["second"]) == 6
    assert runs["first"] != runs["second"]


def test_a_run_with_its_own_file_has_no_id_on_its_lines(start, tmp_path):
    start().info("first")
    assert _only(tmp_path)[0].split()[2] == "INFO"


def test_it_goes_on_in_the_full_file_until_the_next_one_can_be_made(start, tmp_path, monkeypatch, capsys):
    log = start(LOG_MAX_SIZE="1KB")
    handler = other.log_queue_listener.handlers[0]
    real, refused = handler._open, []

    def refuse():
        if len(refused) < 3:
            refused.append(1)
            raise PermissionError("locked")
        return real()

    monkeypatch.setattr(handler, "_open", refuse)
    for number in range(20):
        log.info(f"line {number} " + "x" * 100)
    files = _files(tmp_path)
    assert len(refused) == 3 and len(files) > 1
    text = "\n".join(line for lines in files.values() for line in lines)
    assert all(f"line {number} " in text for number in range(20))


def test_json_has_no_other_line_ends(start, tmp_path):
    start(LOG_FORMAT="json").info("a\u2028b\u2029c\x85d")
    assert json.loads(_only(tmp_path)[0])["message"] == "a\u2028b\u2029c\x85d"
