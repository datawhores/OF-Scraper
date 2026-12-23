"""--live-view: a recording is shown in VLC as it's written. A small Python program stands in for VLC."""

import sys
import time

import pytest

import ofscraper.utils.events as events
import ofscraper.utils.live.runtime as runtime
import ofscraper.utils.live.view as view

COPY = "import sys; open(sys.argv[1], 'wb').write(sys.stdin.buffer.read())"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(view, "_players", {})
    monkeypatch.setattr(view, "WAIT", 0.01)
    yield
    events.unsubscribe("live_stream", view._on_stream)
    events.unsubscribe("live_chat", view._on_chat)


@pytest.fixture
def shown(monkeypatch, tmp_path):
    """Turns the view on; what the stand-in was given for a recording ends up beside it."""
    monkeypatch.setattr(view, "find_vlc", lambda: sys.executable)
    monkeypatch.setattr(view.Player, "command", lambda self: [self.vlc, "-c", COPY, f"{self.path}.seen"])
    view.start()


def stream(status, path=None, username="ann"):
    events.emit_sync("live_stream", site="onlyfans", username=username, status=status, part_path=path)


def player(username="ann"):
    return view._players["onlyfans", username]


def test_all_of_a_growing_file_is_shown_also_after_a_pause(shown, tmp_path):
    path = tmp_path / "live.mkv"
    stream("joining", path)
    assert not view._players
    stream("recording", path)
    showing = player()
    time.sleep(0.05)  # the file isn't there yet
    with path.open("wb", buffering=0) as file:
        for piece in (b"one ", b"two ", b"three"):
            file.write(piece)
            time.sleep(0.05)
            assert showing.is_alive()
    stream("remuxing", path)
    stream("ended", path)
    showing.join(10)
    assert not showing.is_alive()
    assert (tmp_path / "live.mkv.seen").read_bytes() == b"one two three"
    assert not view._players


def test_the_file_can_be_deleted_while_its_shown(shown, tmp_path):
    path = tmp_path / "live.mkv"
    path.write_bytes(b"all")
    stream("recording", path)
    showing = player()
    time.sleep(0.2)
    path.unlink()  # as converting it to MP4 does
    stream("ended")
    showing.join(10)
    assert not showing.is_alive()


def test_the_next_file_gets_its_own_player_and_the_same_one_doesnt(shown, tmp_path):
    first, second = tmp_path / "a.mkv", tmp_path / "b.mkv"
    first.write_bytes(b"a")
    second.write_bytes(b"b")
    stream("recording", first)
    one = player()
    stream("recording", first)
    assert player() is one
    stream("recording", second)
    two = player()
    assert two is not one
    one.join(10)
    stream("stopped")
    two.join(10)
    assert [(tmp_path / f"{name}.mkv.seen").read_bytes() for name in "ab"] == [b"a", b"b"]


def test_closing_the_player_ends_only_the_player(shown, monkeypatch, tmp_path):
    monkeypatch.setattr(view.Player, "command", lambda self: [self.vlc, "-c", ""])
    path = tmp_path / "live.mkv"
    path.write_bytes(b"x" * 5_000_000)  # more than a pipe holds
    stream("recording", path)
    showing = player()
    showing.join(10)
    assert not showing.is_alive()
    events.emit_sync("live_chat", site="onlyfans", username="ann", sender="Bob", content="hi")
    stream("ended")


def test_the_newest_chat_lines_are_shown_for_their_own_stream(tmp_path):
    showing = view.Player("vlc", tmp_path / "live.mkv", "ann")
    showing.chat = tmp_path / "chat.txt"
    view._players["onlyfans", "ann"] = showing
    for name in ("ann", "cy"):
        for n in range(5):
            view._on_chat(site="onlyfans", username=name, sender="Bob", content=f"{name} {n}", total_received=n)
    assert showing.chat.read_text(encoding="utf-8") == "Bob: ann 2 • Bob: ann 3 • Bob: ann 4"


def test_chat_text_cant_hang_vlc():
    # VLC hangs on a % it can't read as a time code, and reads only the first line
    assert view.overlay(["Ann: 100% sure\nreally"]) == "Ann: 100\uff05 sure really"
    assert view.overlay([]) == " "


def test_without_vlc_its_said_and_nothing_is_shown(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(view, "find_vlc", lambda: None)
    with caplog.at_level("WARNING", logger="shared"):
        monkeypatch.setattr(view.log, "propagate", True)
        view.start()
    assert "needs VLC" in caplog.text
    stream("recording", tmp_path / "live.mkv")
    assert not view._players


@pytest.mark.parametrize("on", [True, False])
def test_watching_starts_it_only_when_asked(monkeypatch, on):
    started = []
    monkeypatch.setattr(view, "start", lambda: started.append(True))
    monkeypatch.setattr(runtime, "options", lambda s=None: {"view": on})

    async def nothing(watch, stop):
        pass

    thread = runtime.LiveThread(True, nothing, site="onlyfans")
    thread.start()
    thread.join(10)
    assert started == ([True] if on else [])
