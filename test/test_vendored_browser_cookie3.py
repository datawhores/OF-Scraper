"""What the copied browser_cookie3 does today, so a change to it is noticed.

Each test writes a made-up browser profile and checks the exact cookies that
come back. No browser, keychain or network is used. The library picks its way
by sys.platform, so most tests run every system's way on any system.
"""

import base64
import json
import os
import sqlite3
import struct
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest
from Cryptodome.Cipher import AES
from Cryptodome.Hash import SHA256
from Cryptodome.Protocol.KDF import PBKDF2
from Cryptodome.Util.Padding import pad

from ofscraper.vendor import browser_cookie3 as bc

SITE = ".onlyfans.com"
EXPIRES = 4102444800  # 2100-01-01
CHROME_EXPIRES = (EXPIRES + 11644473600) * 1000000  # microseconds since 1601
PASSWORD = b"from the keyring"
AES_KEY = bytes(range(32))


def rows(jar):
    return sorted(
        (c.name, c.value, c.domain, c.path, bool(c.secure), c.expires, c.has_nonstandard_attr("HTTPOnly"))
        for c in jar
    )


def values(jar):
    return {c.name: c.value for c in jar}


@pytest.fixture
def on(monkeypatch, tmp_path):
    """Make the library think it runs on this system, with an empty home."""

    def set_platform(name, password=PASSWORD):
        monkeypatch.setattr(bc, "sys", SimpleNamespace(platform=name))
        for variable in ("HOME", "USERPROFILE"):
            monkeypatch.setenv(variable, str(tmp_path))
        monkeypatch.setattr(bc, "USE_DBUS_LINUX", False, raising=False)
        monkeypatch.setattr(bc._LinuxPasswordManager, "get_password", lambda self, name: password)
        monkeypatch.setattr(bc, "_get_osx_keychain_password", lambda service, user: password)
        monkeypatch.setattr(bc, "_windows_group_policy_path", lambda: None)
        return tmp_path

    return set_platform


# ----------------------------------------------------------------- Chromium


def cbc(value, password, iterations=1, prefix=b"v10"):
    key = PBKDF2(password, b"saltysalt", 16, iterations)
    return prefix + AES.new(key, AES.MODE_CBC, b" " * 16).encrypt(pad(value, 16))


def gcm(value, key=AES_KEY):
    aes = AES.new(key, AES.MODE_GCM, nonce=b"n" * 12)
    data, tag = aes.encrypt_and_digest(value)
    return b"v10" + aes.nonce + data + tag


def chromium_file(path, cookies, version=23, secure="is_secure"):
    """cookies: (host, name, value, encrypted value) with optional (expires, secure, http only)"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as con:
        if version is not None:
            con.execute("create table meta (key text, value text)")
            con.execute("insert into meta values ('version', ?)", (str(version),))
        con.execute(
            f"create table cookies (host_key text, path text, {secure} int, expires_utc int,"
            " name text, value text, encrypted_value blob, is_httponly int)"
        )
        for host, name, value, encrypted, *rest in cookies:
            expires, is_secure, http_only = rest or (CHROME_EXPIRES, 1, 1)
            con.execute(
                "insert into cookies values (?, '/', ?, ?, ?, ?, ?, ?)",
                (host, is_secure, expires, name, value, encrypted, http_only),
            )
        con.commit()
    return str(path)


@pytest.mark.parametrize("secure", ["is_secure", "secure"])  # "secure" up to Chrome 55
def test_every_field_of_a_chromium_cookie(on, tmp_path, secure):
    on("linux")
    file = chromium_file(
        tmp_path / "Cookies",
        [
            (SITE, "sess", "", cbc(b"made-up", b"peanuts")),
            (SITE, "plain", "as it is", b"", 0, 0, 0),
            (".example.com", "other", "ignored", b""),
        ],
        secure=secure,
    )
    assert rows(bc.chrome(cookie_file=file, domain_name="onlyfans")) == [
        ("plain", "as it is", SITE, "/", False, None, False),
        ("sess", "made-up", SITE, "/", True, EXPIRES, True),
    ]
    assert set(values(bc.chrome(cookie_file=file))) == {"plain", "sess", "other"}


def test_linux_values_use_the_keyring_or_the_two_old_keys(on, tmp_path):
    on("linux")
    file = chromium_file(
        tmp_path / "Cookies",
        [
            (SITE, "keyring", "", cbc(b"one", PASSWORD, prefix=b"v11")),
            (SITE, "empty key", "", cbc(b"two", b"", prefix=b"v11")),
            (SITE, "default", "", cbc(b"three", b"peanuts")),
        ],
    )
    assert values(bc.chromium(cookie_file=file)) == {"keyring": "one", "empty key": "two", "default": "three"}


def test_mac_values_use_the_keychain(on, tmp_path):
    on("darwin")
    file = chromium_file(tmp_path / "Cookies", [(SITE, "sess", "", cbc(b"made-up", PASSWORD, 1003))])
    assert values(bc.brave(cookie_file=file)) == {"sess": "made-up"}


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
@pytest.mark.parametrize("version,hashed", [(None, False), ("x", False), (23, False), (24, True)])
def test_the_domain_hash_of_newer_files_is_left_out(on, monkeypatch, tmp_path, platform, version, hashed):
    on(platform)
    value = (SHA256.new(SITE.encode()).digest() if hashed else b"") + b"made-up"
    key_file = None
    if platform == "win32":
        encrypted, key_file = gcm(value), windows_key(monkeypatch, tmp_path)
    elif platform == "darwin":
        encrypted = cbc(value, PASSWORD, 1003)
    else:
        encrypted = cbc(value, b"peanuts")
    file = chromium_file(tmp_path / "Cookies", [(SITE, "sess", "", encrypted)], version)
    assert values(bc.edge(cookie_file=file, key_file=key_file)) == {"sess": "made-up"}


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_a_wrong_password_is_an_error_not_a_wrong_value(on, tmp_path, platform):
    on(platform, b"another password")
    encrypted = cbc(b"made-up", PASSWORD, 1003 if platform == "darwin" else 1, b"v10" if platform == "darwin" else b"v11")
    file = chromium_file(tmp_path / "Cookies", [(SITE, "sess", "", encrypted)])
    with pytest.raises(bc.BrowserCookieError, match="Unable to get key"):
        bc.chrome(cookie_file=file)


def windows_key(monkeypatch, folder, key=AES_KEY):
    """A Local State file, and a stand-in for Windows' own encryption (DPAPI)."""

    def unprotect(data, is_key=False):
        if not data.startswith(b"dpapi:"):
            raise RuntimeError("Failed to decrypt the cipher text with DPAPI")
        return "", data[6:]

    monkeypatch.setattr(bc, "_crypt_unprotect_data", unprotect)
    stored = base64.b64encode(b"DPAPI" + b"dpapi:" + key).decode()
    file = folder / "Local State"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps({"os_crypt": {"encrypted_key": stored}}), encoding="utf-8")
    return str(file)


def test_windows_values_use_the_local_state_key_or_dpapi(on, monkeypatch, tmp_path):
    on("win32")
    key_file = windows_key(monkeypatch, tmp_path)
    file = chromium_file(
        tmp_path / "Cookies",
        [
            (SITE, "new", "", gcm(b"one")),
            (SITE, "before chrome 80", "", b"dpapi:two"),
            (SITE, "plain", "three", b""),
            (SITE, "empty", "", b""),
        ],
    )
    assert values(bc.chrome(cookie_file=file, key_file=key_file)) == {
        "new": "one",
        "before chrome 80": "two",
        "plain": "three",
        "empty": "",
    }


def test_windows_with_a_wrong_key_or_none(on, monkeypatch, tmp_path):
    on("win32")
    key_file = windows_key(monkeypatch, tmp_path, key=b"k" * 32)
    file = chromium_file(tmp_path / "Cookies", [(SITE, "sess", "", gcm(b"made-up"))])
    with pytest.raises(bc.BrowserCookieError, match="Unable to get key"):
        bc.chrome(cookie_file=file, key_file=key_file)
    monkeypatch.setattr(bc, "_expand_paths", lambda paths, name: None)
    with pytest.raises(RuntimeError, match="no AES key"):
        bc.chrome(cookie_file=file)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own encryption")
def test_dpapi_itself():
    import ctypes
    import ctypes.wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    raw = b"made-up\0key"
    given, protected = Blob(len(raw), ctypes.create_string_buffer(raw)), Blob()
    assert ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(given), None, None, None, None, 1, ctypes.byref(protected)
    )
    data = ctypes.string_at(protected.data, protected.size)
    assert bc._crypt_unprotect_data(data, is_key=True)[1] == raw
    assert bc._crypt_unprotect_data(data)[1] == b"made-up"  # a cookie ends at the zero
    with pytest.raises(RuntimeError):
        bc._crypt_unprotect_data(b"not encrypted")


# ------------------------------------------------- where each browser's file is

MAC = "Library/Application Support/"
FILES = [
    ("linux", "chrome", ".config/google-chrome/Default/Cookies"),
    ("linux", "chrome", ".config/google-chrome-beta/Profile 2/Cookies"),
    ("linux", "chrome", ".var/app/com.google.Chrome/config/google-chrome/Default/Cookies"),
    ("linux", "chromium", ".config/chromium/Default/Cookies"),
    ("linux", "opera", ".config/opera/Cookies"),
    ("linux", "brave", ".config/BraveSoftware/Brave-Browser/Default/Cookies"),
    ("linux", "edge", ".config/microsoft-edge/Default/Cookies"),
    ("linux", "vivaldi", ".config/vivaldi/Default/Cookies"),
    ("darwin", "chrome", MAC + "Google/Chrome/Default/Cookies"),
    ("darwin", "chrome", MAC + "Google/Chrome Beta/Profile 1/Cookies"),
    ("darwin", "arc", MAC + "Arc/User Data/Default/Cookies"),
    ("darwin", "chromium", MAC + "Chromium/Default/Cookies"),
    ("darwin", "opera", MAC + "com.operasoftware.Opera/Cookies"),
    ("darwin", "opera_gx", MAC + "com.operasoftware.OperaGX/Cookies"),
    ("darwin", "brave", MAC + "BraveSoftware/Brave-Browser/Default/Cookies"),
    ("darwin", "edge", MAC + "Microsoft Edge/Default/Cookies"),
    ("darwin", "vivaldi", MAC + "Vivaldi/Default/Cookies"),
]


@pytest.mark.parametrize("platform,browser,file", FILES)
def test_the_file_is_found(on, platform, browser, file):
    chromium_file(on(platform) / file, [(SITE, "sess", "made-up", b"")])
    assert values(getattr(bc, browser)(domain_name="onlyfans")) == {"sess": "made-up"}


WINDOWS_FILES = [
    ("chrome", "Local/Google/Chrome/User Data", "Default/Network/Cookies"),
    ("chrome", "Local/Google/Chrome Beta/User Data", "Profile 1/Network/Cookies"),
    ("chromium", "Local/Chromium/User Data", "Default/Network/Cookies"),
    ("opera", "Roaming/Opera Software/Opera Stable", "Network/Cookies"),
    ("opera_gx", "Roaming/Opera Software/Opera GX Stable", "Network/Cookies"),
    ("brave", "Local/BraveSoftware/Brave-Browser/User Data", "Default/Network/Cookies"),
    ("edge", "Local/Microsoft/Edge/User Data", "Default/Network/Cookies"),
    ("vivaldi", "Local/Vivaldi/User Data", "Default/Network/Cookies"),
]


@pytest.fixture
def windows_home(on, monkeypatch, tmp_path):
    on("win32")
    for variable, folder in (("APPDATA", "Roaming"), ("LOCALAPPDATA", "Local")):
        (tmp_path / folder).mkdir()
        monkeypatch.setenv(variable, str(tmp_path / folder))
    return tmp_path


@pytest.mark.skipif(sys.platform != "win32", reason="the paths have backslashes")
@pytest.mark.parametrize("browser,folder,file", WINDOWS_FILES)
def test_the_file_and_its_key_are_found_on_windows(windows_home, monkeypatch, browser, folder, file):
    windows_key(monkeypatch, windows_home / folder)
    chromium_file(windows_home / folder / file, [(SITE, "sess", "", gcm(b"made-up"))])
    assert values(getattr(bc, browser)()) == {"sess": "made-up"}


def test_the_folder_a_windows_policy_sets_comes_first(on, monkeypatch, tmp_path):
    on("win32")
    file = chromium_file(tmp_path / "Cookies", [(SITE, "sess", "made-up", b"")])
    monkeypatch.setattr(bc, "_expand_paths", lambda paths, name: None)
    monkeypatch.setattr(bc, "_windows_group_policy_path", lambda: file)
    assert values(bc.chrome()) == {"sess": "made-up"}
    with pytest.raises(bc.BrowserCookieError, match="Failed to find cookies for Edge"):
        bc.edge()


@pytest.mark.parametrize("kind,found", [("text", True), ("number", False), ("missing", False)])
def test_the_windows_policy_is_read_from_the_registry(monkeypatch, kind, found):
    def query(key, name):
        assert (key, name) == (r"SOFTWARE\Policies\Google\Chrome", "UserDataDir")
        if kind == "missing":
            raise FileNotFoundError
        return "folder", 1 if kind == "text" else 4

    registry = SimpleNamespace(
        HKEY_LOCAL_MACHINE=0, REG_SZ=1, REG_EXPAND_SZ=2,
        ConnectRegistry=lambda *a: None, OpenKeyEx=lambda root, path: path, QueryValueEx=query,
    )
    monkeypatch.setitem(sys.modules, "winreg", registry)
    assert bc._windows_group_policy_path() == (os.path.join("folder", "Default", "Cookies") if found else None)


@pytest.mark.parametrize("platform", ["linux", "darwin", "sunos"])
def test_no_file_to_find(on, platform):
    on(platform)
    with pytest.raises(bc.BrowserCookieError, match="not recognized" if platform == "sunos" else "Failed to find cookies"):
        bc.chrome()
    with pytest.raises(bc.BrowserCookieError):
        bc.firefox()


# ----------------------------------------------------- where the password is


def test_the_mac_keychain_is_asked_for_the_browsers_password(monkeypatch):
    asked = []
    code = [0]

    def popen(command, **kwargs):
        asked.append(command)
        return SimpleNamespace(communicate=lambda: (b"the password\n", b""), returncode=code[0])

    monkeypatch.setattr(bc.subprocess, "Popen", popen)
    assert bc._get_osx_keychain_password("Chrome Safe Storage", "Chrome") == b"the password"
    assert asked == [
        ["/usr/bin/security", "-q", "find-generic-password", "-w", "-a", "Chrome", "-s", "Chrome Safe Storage"]
    ]
    code[0] = 44  # nothing saved there
    assert bc._get_osx_keychain_password("Chrome Safe Storage", "Chrome") == b"peanuts"


@pytest.mark.parametrize(
    "browser,linux,service,user",
    [
        ("chrome", "chrome", "Chrome Safe Storage", "Chrome"),
        ("arc", None, "Arc Safe Storage", "Arc"),
        ("chromium", "chromium", "Chromium Safe Storage", "Chromium"),
        ("opera", "chromium", "Opera Safe Storage", "Opera"),
        ("opera_gx", None, "Opera Safe Storage", "Opera"),
        ("brave", "brave", "Brave Safe Storage", "Brave"),
        ("edge", "chromium", "Microsoft Edge Safe Storage", "Microsoft Edge"),
        ("vivaldi", "chrome", "Vivaldi Safe Storage", "Vivaldi"),
    ],
)
def test_the_name_each_browsers_password_is_saved_under(on, monkeypatch, tmp_path, browser, linux, service, user):
    asked = []
    file = chromium_file(tmp_path / "Cookies", [(SITE, "sess", "made-up", b"")])
    on("darwin")
    monkeypatch.setattr(bc, "_get_osx_keychain_password", lambda *names: asked.append(names) or b"")
    getattr(bc, browser)(cookie_file=file)
    assert asked == [(service, user)]
    if linux:  # the other two have no Linux version
        on("linux")
        monkeypatch.setattr(bc._LinuxPasswordManager, "get_password", lambda self, name: asked.append(name) or b"")
        getattr(bc, browser)(cookie_file=file)
        assert asked[1:] == [linux]


@pytest.mark.parametrize(
    "secrets,wallet,password",
    [
        ({"v2": b"new", "v1": b"old"}, "kde", b"new"),
        ({"v1": b"old"}, "kde", b"old"),
        ({}, "kde", b"kde"),
        ({}, None, b"peanuts"),
    ],
)
def test_the_linux_keyrings_are_asked_in_order(monkeypatch, secrets, wallet, password):
    closed = []

    class Connection:
        def __init__(self, path, bus, interface):
            self.bus = bus

        def __enter__(self):
            return self

        def __exit__(self, *error):
            closed.append(self.bus)

        def call_method(self, method, signature=None, *args):
            if method == "SearchItems":
                assert args[0]["application"] == "chrome"
                schema = args[0]["xdg:schema"].removeprefix("chrome_libsecret_os_crypt_password_")
                return ([schema], []) if schema in secrets else ([], [])
            if method == "GetSecrets":
                return {args[0][0]: ("session", b"", secrets[args[0][0]], "text/plain")}
            if method == "hasFolder":
                assert args[1] == "Chrome Keys"
                return wallet is not None
            if method == "readPassword":
                assert args[1:3] == ("Chrome Keys", "Chrome Safe Storage")
                return wallet
            return {"OpenSession": ("", "session"), "networkWallet": "kdewallet", "open": 7}.get(method)

    monkeypatch.setattr(bc, "_JeepneyConnection", Connection)
    assert bc._LinuxPasswordManager(False).get_password("chrome") == password
    assert closed


def test_an_answer_over_dbus(monkeypatch):
    replies, closed = [], []
    bus = SimpleNamespace(send_and_get_reply=lambda message: replies.pop(0), close=lambda: closed.append(1))
    monkeypatch.setattr(bc, "open_dbus_connection", lambda: bus, raising=False)
    monkeypatch.setattr(
        bc, "jeepney",
        SimpleNamespace(
            DBusAddress=lambda *a: a, new_method_call=lambda *a: a, MessageType=SimpleNamespace(error="error")
        ),
        raising=False,
    )

    def reply(kind, *body):
        replies.append(SimpleNamespace(header=SimpleNamespace(message_type=kind), body=body))

    with bc._JeepneyConnection("/path", "bus", "interface") as connection:
        reply("ok", "one")
        assert connection.call_method("ask") == "one"
        reply("ok", "one", "two")
        assert connection.call_method("ask") == ("one", "two")
        reply("error", "no such service")
        with pytest.raises(RuntimeError, match="no such service"):
            connection.call_method("ask")
    assert closed == [1]


# ------------------------------------------------------------------ Firefox


def firefox_file(folder, name="sess"):
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / "cookies.sqlite")) as con:
        con.execute(
            "create table moz_cookies (host text, path text, isSecure int, expiry int,"
            " name text, value text, isHttpOnly int)"
        )
        con.execute("insert into moz_cookies values (?, '/', 1, ?, ?, 'made-up', 1)", (SITE, EXPIRES, name))
        con.execute("insert into moz_cookies values ('.example.com', '/a', 0, ?, 'other', 'x', 0)", (EXPIRES,))
        con.commit()
    return str(folder / "cookies.sqlite")


def test_every_field_of_a_firefox_cookie(tmp_path):
    file = firefox_file(tmp_path)
    # the session file from before Firefox packed it
    session = [
        {"host": SITE, "path": "/", "name": "session", "value": "s", "secure": True, "httponly": True},
        {"host": ".example.com", "path": "/", "name": "elsewhere", "value": "x"},
    ]
    (tmp_path / "sessionstore.js").write_text(json.dumps({"windows": [{"cookies": session}]}), encoding="utf-8")
    assert rows(bc.firefox(cookie_file=file, domain_name="onlyfans")) == [
        ("sess", "made-up", SITE, "/", True, EXPIRES, True),
        ("session", "s", SITE, "/", True, None, True),
    ]
    assert set(values(bc.firefox(cookie_file=file))) == {"sess", "session", "other", "elsewhere"}


def test_a_damaged_old_session_file_keeps_the_saved_cookies(tmp_path, capsys):
    file = firefox_file(tmp_path)
    (tmp_path / "sessionstore.js").write_text("{", encoding="utf-8")
    assert values(bc.firefox(cookie_file=file, domain_name="onlyfans")) == {"sess": "made-up"}
    assert "Error parsing Firefox session JSON" in capsys.readouterr().out


INSTALL = "[Install1]\nDefault=Profiles/right\n"
PROFILES = "[Profile0]\nPath=Profiles/wrong\nIsRelative=1\n{0}\n[Profile1]\nPath=Profiles/right\nIsRelative=1\n{1}\n"


@pytest.mark.parametrize(
    "ini",
    [
        PROFILES.format("", "Default=1"),
        # the profile this installation uses goes before the general default
        PROFILES.format("Default=1", "") + INSTALL,
        INSTALL + PROFILES.format("Default=1", ""),
    ],
)
@pytest.mark.parametrize(
    "platform,browser,folder",
    [
        ("linux", "firefox", ".mozilla/firefox"),
        ("linux", "firefox", "snap/firefox/common/.mozilla/firefox"),
        ("linux", "librewolf", ".librewolf"),
        ("darwin", "firefox", MAC + "Firefox"),
        ("darwin", "librewolf", MAC + "librewolf"),
        ("win32", "firefox", "Roaming/Mozilla/Firefox"),
        ("win32", "librewolf", "Roaming/librewolf"),
    ],
)
def test_the_default_firefox_profile_is_used(on, monkeypatch, platform, browser, folder, ini):
    if platform == "win32" and sys.platform != "win32":
        pytest.skip("the paths have backslashes")
    home = on(platform)
    monkeypatch.setenv("APPDATA", str(home / "Roaming"))
    firefox_file(home / folder / "Profiles/right", "right")
    firefox_file(home / folder / "Profiles/wrong", "wrong")
    (home / folder / "profiles.ini").write_text(ini, encoding="utf-8")
    assert values(getattr(bc, browser)(domain_name="onlyfans")) == {"right": "made-up"}


def test_a_firefox_profile_kept_elsewhere(on, tmp_path):
    firefox = on("linux") / ".mozilla/firefox"
    firefox.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    firefox_file(elsewhere)
    ini = f"[Profile0]\nPath={elsewhere}\nIsRelative=0\nDefault=1\n"
    (firefox / "profiles.ini").write_text(ini, encoding="utf-8")
    assert values(bc.firefox(domain_name="onlyfans")) == {"sess": "made-up"}


def test_firefox_without_a_cookie_file(on):
    (on("linux") / ".mozilla/firefox").mkdir(parents=True)
    with pytest.raises(bc.BrowserCookieError, match="Failed to find Firefox cookie file"):
        bc.firefox()


# ------------------------------------------------------- a file that's in use


def test_a_file_that_cant_be_copied_is_opened_in_place(tmp_path, monkeypatch):
    def locked(*args):
        raise PermissionError

    file = firefox_file(tmp_path)
    monkeypatch.setattr(bc.shutil, "copyfile", locked)
    assert values(bc.firefox(cookie_file=file, domain_name="onlyfans")) == {"sess": "made-up"}


def test_a_file_that_cant_be_opened_in_place_is_copied(on, tmp_path, monkeypatch):
    on("linux")
    file = chromium_file(tmp_path / "Cookies", [(SITE, "sess", "made-up", b"")])
    copies, copy = [], bc.shutil.copyfile
    monkeypatch.setattr(bc.shutil, "copyfile", lambda src, dst: copies.append(dst) or copy(src, dst))
    monkeypatch.setattr(bc._DatabaseConnetion, "_DatabaseConnetion__sqlite3_connect_readonly", lambda self: None)
    assert values(bc.chrome(cookie_file=file)) == {"sess": "made-up"}
    # the copy holds the login, so it mustn't stay behind
    assert len(copies) == 1 and not os.path.exists(copies[0])


def test_a_file_that_cant_be_read_at_all(on, tmp_path, monkeypatch):
    on("linux")
    file = chromium_file(tmp_path / "Cookies", [])
    for way in ("sqlite3_connect_readonly", "get_connection_legacy"):
        monkeypatch.setattr(bc._DatabaseConnetion, f"_DatabaseConnetion__{way}", lambda self: None)
    with pytest.raises(bc.BrowserCookieError, match="Unable to read database file"):
        bc.chrome(cookie_file=file)


# --------------------------------------------------------- Safari, Lynx, w3m


def safari_cookie(host, name, path, value, flags, comment=b""):
    texts = [t + b"\0" for t in (host, name, path, value)]
    starts = [56 + sum(map(len, texts[:i])) for i in range(4)]
    body = b"".join(texts) + (comment + b"\0" if comment else b"")
    comment_start = 56 + sum(map(len, texts)) if comment else 0
    apple = EXPIRES - 978307200.0  # seconds since 2001
    head = struct.pack("<IIII", 56 + len(body), 0, flags, 0)
    return head + struct.pack("<IIIII", *starts, comment_start) + b"\0" * 4 + struct.pack("<dd", apple, apple) + body


def safari_file(path, *pages):
    packed = []
    for cookies in pages:
        start = 12 + 4 * len(cookies)
        starts = [start + sum(map(len, cookies[:i])) for i in range(len(cookies))]
        head = b"\0\0\1\0" + struct.pack(f"<I{len(cookies)}I", len(cookies), *starts) + b"\0" * 4
        packed.append(head + b"".join(cookies))
    sizes = struct.pack(f">I{len(packed)}I", len(packed), *map(len, packed))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"cook" + sizes + b"".join(packed))
    return str(path)


def test_safari(on):
    home = on("darwin")
    with pytest.raises(bc.BrowserCookieError, match="Can not find Safari cookie file"):
        bc.safari()
    host = SITE.encode()
    safari_file(
        home / "Library/Cookies/Cookies.binarycookies",
        [safari_cookie(host, b"sess", b"/", b"made-up", 5), safari_cookie(b".example.com", b"other", b"/", b"x", 0)],
        [safari_cookie(host, b"auth_id", b"/a", b"424242", 0, b"a comment")],
    )
    assert rows(bc.safari(domain_name="onlyfans")) == [
        ("auth_id", "424242", SITE, "/a", False, EXPIRES, False),
        ("sess", "made-up", SITE, "/", True, EXPIRES, True),
    ]
    assert set(values(bc.safari())) == {"auth_id", "sess", "other"}


def test_lynx_and_w3m(on):
    home = on("linux")
    for browser in (bc.lynx, bc.w3m):
        with pytest.raises(bc.BrowserCookieError, match="Cannot find"):
            browser()
    lynx = [f"{SITE}\tTRUE\t/\tTRUE\t{EXPIRES}\tsess\tmade-up", f".example.com\tTRUE\t/\tFALSE\t{EXPIRES}\tother\tx"]
    (home / ".lynx_cookies").write_text("\n".join(lynx), encoding="utf-8")
    w3m = [
        f"https://onlyfans.com/\tsess\tmade-up\t{EXPIRES}\t{SITE}\t/\t15\t0\t\t\t",
        f"https://example.com/\tother\tx\t{EXPIRES}\t.example.com\t/\t13\t0\t\t\t",
    ]
    (home / ".w3m").mkdir()
    (home / ".w3m" / "cookie").write_text("\n".join(w3m), encoding="utf-8")
    for browser in (bc.lynx, bc.w3m):
        (cookie,) = browser(domain_name="onlyfans")
        assert (cookie.name, cookie.value, cookie.domain, cookie.path) == ("sess", "made-up", SITE, "/")
        assert cookie.secure and int(cookie.expires) == EXPIRES
        assert set(values(browser())) == {"sess", "other"}


def test_all_browsers_together_skip_the_ones_that_arent_there(on):
    home = on("darwin")
    chromium_file(home / MAC / "Chromium/Default/Cookies", [(SITE, "chromium", "1", b"")])
    firefox_file(home / MAC / "librewolf", "librewolf")
    (home / MAC / "librewolf/profiles.ini").write_text("[Profile0]\nPath=.\nDefault=1\n", encoding="utf-8")
    assert values(bc.load(domain_name="onlyfans")) == {"chromium": "1", "librewolf": "made-up"}


@pytest.mark.parametrize("problem", ["busy", "not a database"])
def test_a_copy_that_cant_be_used_is_deleted_too(on, tmp_path, monkeypatch, problem):
    on("linux")
    if problem == "busy":
        file = chromium_file(tmp_path / "Cookies", [])
        monkeypatch.setattr(bc._DatabaseConnetion, "_DatabaseConnetion__check_connection_ok", lambda self, con: False)
        expected = bc.BrowserCookieError
    else:
        file = str(tmp_path / "Cookies")
        (tmp_path / "Cookies").write_bytes(b"no database, but as long as one's first page would be" * 100)
        expected = Exception
    copies, copy = [], bc.shutil.copyfile
    monkeypatch.setattr(bc.shutil, "copyfile", lambda src, dst: copies.append(dst) or copy(src, dst))
    monkeypatch.setattr(bc._DatabaseConnetion, "_DatabaseConnetion__sqlite3_connect_readonly", lambda self: None)
    with pytest.raises(expected):
        bc.chrome(cookie_file=file)
    assert len(copies) == 1 and not os.path.exists(copies[0])


def test_the_copy_is_in_a_folder_only_this_user_can_open(on, tmp_path, monkeypatch):
    on("linux")
    file = chromium_file(tmp_path / "Cookies", [(SITE, "sess", "made-up", b"")])
    folders, copy = [], bc.shutil.copyfile

    def note(src, dst):
        folder = os.path.dirname(dst)
        folders.append((folder, os.stat(folder).st_mode & 0o777))
        return copy(src, dst)

    monkeypatch.setattr(bc.shutil, "copyfile", note)
    monkeypatch.setattr(bc._DatabaseConnetion, "_DatabaseConnetion__sqlite3_connect_readonly", lambda self: None)
    bc.chrome(cookie_file=file)
    folder, mode = folders[0]
    assert folder != bc.tempfile.gettempdir() and not os.path.exists(folder)
    if os.name == "posix":
        assert mode == 0o700
