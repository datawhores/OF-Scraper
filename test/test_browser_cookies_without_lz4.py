"""Reading a login from the browser works without the lz4 package."""

import json
import pathlib
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from ofscraper.vendor import browser_cookie3, mozlz4

ROOT = pathlib.Path(__file__).resolve().parents[1]
# packed with lz4 4.4.5: lz4.block.compress(REPEATED)
REPEATED = b"abc" * 100 + b"the end"
PACKED = bytes.fromhex("330100003f6162630300ff177074686520656e64")


def stored(raw):
    """A Firefox session file that holds ``raw`` as it is, in one literal run."""
    length = len(raw)
    if length < 15:
        head = bytes([length << 4])
    else:
        head = b"\xf0" + b"\xff" * ((length - 15) // 255) + bytes([(length - 15) % 255])
    return mozlz4.MARKER + length.to_bytes(4, "little") + head + raw


def test_a_repeating_file_is_unpacked():
    assert mozlz4.decompress(mozlz4.MARKER + PACKED) == REPEATED


@pytest.mark.parametrize("size", [0, 1, 14, 15, 16, 269, 270, 271, 5000])
def test_a_stored_file_is_unpacked(size):
    raw = bytes(i % 251 for i in range(size))
    assert mozlz4.decompress(stored(raw)) == raw


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"mozLz40\0",
        b"something else entirely",
        # a repeat that starts before the beginning, or has no distance
        mozlz4.MARKER + (20).to_bytes(4, "little") + b"\x10a\x09\x00\x00",
        mozlz4.MARKER + (20).to_bytes(4, "little") + b"\x10a\x00\x00\x00",
        # more or less than the size it gives
        mozlz4.MARKER + (3).to_bytes(4, "little") + b"\x20ab",
        mozlz4.MARKER + (1).to_bytes(4, "little") + b"\x20ab",
        mozlz4.MARKER + (0xFFFFFFFF).to_bytes(4, "little") + b"\x20ab",
        *[mozlz4.MARKER + PACKED[:n] for n in range(len(PACKED))],
    ],
)
def test_a_damaged_file_is_refused(data):
    with pytest.raises(ValueError):
        mozlz4.decompress(data)


@pytest.fixture
def firefox_profile(tmp_path):
    con = sqlite3.connect(tmp_path / "cookies.sqlite")
    con.execute(
        "create table moz_cookies (host text, path text, isSecure int, expiry int, name text, value text, isHttpOnly int)"
    )
    con.executemany(
        "insert into moz_cookies values (?, '/', 1, 4102444800, ?, ?, 1)",
        [(".onlyfans.com", "auth_id", "424242"), (".example.com", "other", "ignored")],
    )
    con.commit()
    con.close()
    session = {
        "cookies": [
            {"host": ".onlyfans.com", "path": "/", "name": "sess", "value": "made-up", "secure": True},
            {"host": ".example.com", "path": "/", "name": "other", "value": "ignored"},
        ]
    }
    (tmp_path / "sessionstore-backups").mkdir()
    (tmp_path / "sessionstore-backups" / "recovery.jsonlz4").write_bytes(stored(json.dumps(session).encode()))
    return tmp_path


def test_firefox_session_cookies_are_read(firefox_profile):
    jar = browser_cookie3.firefox(cookie_file=str(firefox_profile / "cookies.sqlite"), domain_name="onlyfans")
    assert {c.name: c.value for c in jar} == {"auth_id": "424242", "sess": "made-up"}


def test_a_damaged_session_file_keeps_the_saved_cookies(firefox_profile, capsys):
    session = firefox_profile / "sessionstore-backups" / "recovery.jsonlz4"
    session.write_bytes(session.read_bytes()[:40])
    jar = browser_cookie3.firefox(cookie_file=str(firefox_profile / "cookies.sqlite"), domain_name="onlyfans")
    assert {c.name: c.value for c in jar} == {"auth_id": "424242"}
    assert "Error parsing Firefox session" in capsys.readouterr().out


@pytest.mark.slow
def test_the_app_loads_without_lz4_or_wmi():
    # wmi prints SyntaxWarnings the first time it's loaded
    code = (
        "import sys; sys.modules['lz4'] = None; "
        "import ofscraper.main.open.load, ofscraper.utils.auth.utils.prompt; "
        "sys.exit('wmi' in sys.modules)"
    )
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True, timeout=120)


@pytest.mark.skipif(sys.platform != "win32", reason="shadowcopy is for Windows")
def test_a_locked_cookie_file_is_read_through_shadowcopy(firefox_profile, monkeypatch):
    def locked(*args, **kwargs):
        raise PermissionError

    copied = []

    def shadow_copy(src, dst):
        copied.append(src)
        pathlib.Path(dst).write_bytes(pathlib.Path(src).read_bytes())

    database = browser_cookie3._DatabaseConnetion
    monkeypatch.setattr(browser_cookie3.shutil, "copyfile", locked)
    monkeypatch.setattr(database, "_DatabaseConnetion__sqlite3_connect_readonly", lambda self: None)
    monkeypatch.setitem(sys.modules, "shadowcopy", SimpleNamespace(shadow_copy=shadow_copy))
    path = str(firefox_profile / "cookies.sqlite")
    jar = browser_cookie3.firefox(cookie_file=path, domain_name="onlyfans")
    assert copied == [path]
    assert {c.name for c in jar} == {"auth_id", "sess"}


@pytest.mark.parametrize("browser,name", [("firefox", "Firefox"), ("chrome", "Chromium-based browser")])
def test_a_file_without_cookies_is_named_in_the_error(monkeypatch, tmp_path, browser, name):
    monkeypatch.setattr(browser_cookie3, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(browser_cookie3, "_get_osx_keychain_password", lambda service, user: b"")
    file = tmp_path / "cookies.sqlite"
    file.touch()
    with pytest.raises(browser_cookie3.BrowserCookieError, match=f"cookies.sqlite is not a {name} cookie file"):
        getattr(browser_cookie3, browser)(cookie_file=str(file))


@pytest.mark.parametrize("browser,name", [("opera_gx", "Opera GX"), ("arc", "Arc")])
def test_a_browser_without_a_linux_version_isnt_found_there(monkeypatch, browser, name):
    monkeypatch.setattr(browser_cookie3, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(browser_cookie3, "USE_DBUS_LINUX", False, raising=False)
    monkeypatch.setattr(browser_cookie3._LinuxPasswordManager, "get_password", lambda self, name: b"")
    with pytest.raises(browser_cookie3.BrowserCookieError, match=f"Failed to find cookies for {name} browser"):
        getattr(browser_cookie3, browser)()
