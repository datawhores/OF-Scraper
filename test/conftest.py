import asyncio
import atexit
import os
import shutil
import sys
import tempfile

# ofscraper parses sys.argv when settings are first read, so hide pytest's
# own command-line flags from it.
sys.argv = sys.argv[:1]

# Give every test session (one per xdist worker) its own empty home folder,
# set before ofscraper is imported, so no test can read or write the real
# ~/.config/ofscraper and every run starts like a fresh install. The app finds
# its config folder with Path.home() (HOME, or USERPROFILE on Windows) plus
# OFSC_CONFIG_DIR, so a user's own OFSC_CONFIG_DIR is dropped too.
_scratch_home = tempfile.mkdtemp(
    prefix=f"ofs-test-home-{os.environ.get('PYTEST_XDIST_WORKER', 'main')}-"
)
os.environ["HOME"] = _scratch_home
os.environ["USERPROFILE"] = _scratch_home
os.environ.pop("OFSC_CONFIG_DIR", None)
# Never pip install a missing optional extra (psycopg) during tests.
os.environ["OFSC_INSTALL_EXTRAS"] = "False"
atexit.register(shutil.rmtree, _scratch_home, ignore_errors=True)

# The app's entry module imports ofscraper's packages in an order that avoids
# their circular imports; importing a leaf module first fails.
import ofscraper.main.open.load  # noqa: E402,F401

import cloup  # noqa: E402
import pytest  # noqa: E402

import ofscraper.classes.of.fields as api_fields  # noqa: E402
import ofscraper.commands.scraper.actions.utils.globals as download_globals  # noqa: E402
import ofscraper.main.close.exit_status as exit_status  # noqa: E402
import ofscraper.utils.live.live as live_display  # noqa: E402
import ofscraper.utils.logs.utils.level as log_level  # noqa: E402
import ofscraper.utils.of_env as of_env_settings  # noqa: E402
from ofscraper.utils.args.parse.commands.main import program  # noqa: E402

# Real runs add the trace and traceback_ log levels when logging starts. Add
# them once here too, so an error path that calls log.traceback_() works in
# every test, not only after another test on the same worker has added them.
log_level.addtrace()
log_level.addtraceback()

# Read the settings once now, from the environment set up above, so no test's
# own variables are in them (see _restore_config_cache).
of_env_settings.get_all_configs(forced=True)


def _sections():
    """The program's cloup sections, found among its attributes rather than
    by cloup's private names (_default_section, _user_sections)."""
    found = []
    for value in vars(program).values():
        for item in value if isinstance(value, (list, set, tuple)) else [value]:
            if isinstance(item, cloup.Section) and item not in found:
                found.append(item)
    return found


_INITIAL_PROGRAM_STATE = {
    k: v.copy()
    for k, v in vars(program).items()
    if isinstance(v, (dict, list, set))
}
_INITIAL_SECTION_COMMANDS = [
    (section, dict(section.commands)) for section in _sections()
]


def _program_dirty():
    for key, initial in _INITIAL_PROGRAM_STATE.items():
        if getattr(program, key) != initial:
            return True
    return any(
        section.commands != commands
        for section, commands in _INITIAL_SECTION_COMMANDS
    )


@pytest.fixture(autouse=True)
def _restore_subcommands():
    # parse_args registers the subcommands on the shared program, and cloup
    # refuses to register one twice. A test that parses for real leaves them
    # registered, so a later test whose first settings read parses again fails
    # with 'command "manual" already exists' (#727). Snapshot once at import
    # time and restore only when a test actually mutated the program.
    yield
    if not _program_dirty():
        return
    for key, value in _INITIAL_PROGRAM_STATE.items():
        current = getattr(program, key)
        current.clear()
        if isinstance(current, list):
            current.extend(value)
        else:
            current.update(value)
    for section, commands in _INITIAL_SECTION_COMMANDS:
        section.commands.clear()
        section.commands.update(commands)


@pytest.fixture(autouse=True)
def _no_fansly_live_socket(request, monkeypatch):
    # Fansly --live-watch opens Fansly's real event socket; a watch-mode test
    # would reach it. Only the socket's own tests, with a fake socket, run it.
    if request.module.__name__.rsplit(".", 1)[-1] == "test_fansly_live_socket":
        yield
        return
    from ofscraper.sites.fansly import live_socket

    async def idle(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(live_socket, "listen", idle)
    yield


@pytest.fixture(autouse=True)
def _no_onlyfans_socket(request, monkeypatch):
    # OnlyFans --live-watch opens the site's real socket; a watch-mode test
    # would reach it. Only the socket's own tests, with a local server, run it.
    if request.module.__name__.rsplit(".", 1)[-1] == "test_onlyfans_site_socket":
        yield
        return
    from ofscraper.sites.onlyfans import site_socket

    async def idle(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(site_socket, "listen", idle)
    yield


@pytest.fixture(autouse=True)
def _settled_pilot_pause(monkeypatch):
    # A bare pilot.pause() handles the messages already queued, then waits
    # until the process looks idle by comparing CPU time with wall time. On
    # Windows the CPU clock moves in ~16 ms steps, so a short burst of work
    # reads as idle and pause() returned while the messages those first ones
    # posted (an Input or Select change reaching the screen) were still
    # queued: Textual tests failed now and then on Windows only. Keep
    # handling messages until every queue is empty.
    if "textual" not in sys.modules:
        yield
        return
    from textual.pilot import Pilot

    original = Pilot.pause

    async def pause(self, delay=None):
        await original(self, delay)
        if delay is not None:
            return
        for _ in range(50):
            try:
                nodes = [self.app, *self.app.screen.walk_children(with_self=True)]
            except Exception:  # noqa: BLE001 - no screen yet or the app is closing; nothing to wait for
                return
            if not any(node.message_queue_size for node in nodes):
                return
            await original(self)

    monkeypatch.setattr(Pilot, "pause", pause)
    yield


@pytest.fixture(autouse=True)
def _stop_live_display():
    # A prompt leaves the live display running, and its thread keeps drawing.
    # In a later test in the worker it then read that test's stand-in settings
    # and failed it.
    yield
    live_display.stop_live()


@pytest.fixture(autouse=True)
def _reset_exit_status():
    # exit_status holds process-wide state (e.g. PARTIAL from an incomplete scan
    # or failed creator); reset it around every test so one test can't leak its
    # status into the next test in the same worker (#853).
    exit_status.reset()
    try:
        yield
    finally:
        exit_status.reset()


@pytest.fixture(scope="session", autouse=True)
def _config_made_before_any_test():
    # config.json is made at the first read, from what the getters say then.
    # Made inside a test that replaces a getter, it kept that test's value and
    # the next test in the worker read it.
    import ofscraper.utils.config.file as config_file

    config_file.open_config()


@pytest.fixture(autouse=True)
def _restore_config_cache():
    # of_env keeps the settings it read, environment values included, until a
    # forced reload. Read for the first time inside a test that has set a
    # variable (OFSC_DATABASE_URL) with monkeypatch, or reloaded there, the
    # cache keeps that value after the variable is gone, and a later test in
    # the worker reads it: it picked PostgreSQL and tried a real server. Put
    # back the cache the test started with.
    saved = of_env_settings.get_all_configs()
    yield
    of_env_settings._cached_settings = saved


@pytest.fixture(autouse=True)
def _fresh_run_state(monkeypatch):
    # The downloads of a run share one process-wide context, and a run closes
    # its thread pool when it ends. A test that ran one left the closed pool
    # there, and a later test in the worker failed with "cannot schedule new
    # futures after shutdown". A missing API field is also warned about once a
    # run, so which test got the warning depended on the order. monkeypatch
    # puts back the first value it saw, whatever the test replaced since.
    context = download_globals.current()
    for name, value in vars(context).copy().items():
        monkeypatch.setattr(context, name, value)
    monkeypatch.setattr(api_fields, "_warned", set())


@pytest.fixture(autouse=True)
def _no_button_active_cooldown(monkeypatch):
    # Textual's Button._on_click ignores clicks while CSS class "-active" is
    # set by _start_active_affect (a 200 ms real-clock timer). Fast runners
    # (notably Linux Python 3.15) can click the same button twice within
    # 200 ms after bare pilot.pause(), silently dropping the second click.
    from textual.widgets import Button

    monkeypatch.setattr(Button, "_start_active_affect", lambda self: None)


@pytest.fixture(autouse=True)
def _isolate_event_loop():
    # On Python 3.11-3.13 without uvloop (Windows/macOS), calling
    # asyncio.get_event_loop() on a fresh worker before set_event_loop() emits
    # DeprecationWarning instead of raising RuntimeError (#853). Detaching the
    # loop before each test and closing any loop left behind after prevents
    # both that warning and ResourceWarning on 3.14+.
    asyncio.set_event_loop(None)
    try:
        yield
    finally:
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = None
        asyncio.set_event_loop(None)
        if loop is not None and not loop.is_closed():
            loop.close()


@pytest.fixture
def make_settings():
    from settings_helpers import build_settings

    return build_settings


@pytest.fixture
def patch_settings(monkeypatch):
    import ofscraper.utils.settings as app_settings
    from settings_helpers import build_settings

    def _apply(**overrides):
        stub = build_settings(**overrides)
        monkeypatch.setattr(app_settings, "get_settings", lambda *a, **k: stub)
        return stub

    return _apply
