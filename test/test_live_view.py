"""--live-view: a recording is shown in VLC as it's written. A small Python program stands in for VLC."""

import datetime
import fractions
import sys
import threading
import time

import av
import pytest

import ofscraper.utils.events as events
import ofscraper.utils.live.runtime as runtime
import ofscraper.utils.live.view as view

COPY = "import sys; open(sys.argv[1], 'wb').write(sys.stdin.buffer.read())"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(view, "_players", {})
    monkeypatch.setattr(view, "_vlc", None)
    monkeypatch.setattr(view, "_every", False)
    monkeypatch.setattr(view, "WAIT", 0.01)
    yield
    events.unsubscribe("live_stream", view._on_stream)
    events.unsubscribe("live_chat", view._on_chat)
    for thread in threading.enumerate():  # none is left to write in another test's log
        if isinstance(thread, view.Player):
            thread.over.set()
            thread.join(10)


@pytest.fixture
def shown(monkeypatch, tmp_path):
    """Turns the view on; what the stand-in was given for a recording ends up beside it."""
    monkeypatch.setattr(view, "find_vlc", lambda: sys.executable)
    monkeypatch.setattr(view.Player, "command", lambda self, chat: [self.vlc, "-c", COPY, f"{self.path}.seen"])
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
    monkeypatch.setattr(view.Player, "command", lambda self, chat: [self.vlc, "-c", ""])
    path = tmp_path / "live.mkv"
    path.write_bytes(b"x" * 5_000_000)  # more than a pipe holds
    stream("recording", path)
    showing = player()
    showing.join(10)
    assert not showing.is_alive()
    view._on_chat(site="onlyfans", username="ann", sender="Bob", content="hi")
    assert not showing.said
    stream("ended")


def test_comments_wait_for_the_picture_and_only_their_own_streams_are_shown(monkeypatch, tmp_path):
    showing, chat = view.Player("vlc", tmp_path / "live.mkv", "ann", behind=12), tmp_path / "chat.txt"
    view._players["onlyfans", "ann"] = showing
    began = showing.began
    clock = [began]
    monkeypatch.setattr(view.time, "time", lambda: clock[0])

    def on_screen(second):
        """What the overlay says once the stream has been on for that long."""
        clock[0] = began + second
        looks = iter([False, True])
        monkeypatch.setattr(showing.closed, "wait", lambda timeout: next(looks))
        showing._show_chat(chat)
        return chat.read_text(encoding="utf-8") if chat.exists() else ""

    # read together, the newest first
    for name in ("cy", "ann"):
        for at in (8, 6, 4, 2):
            when = datetime.datetime.fromtimestamp(began + at, datetime.timezone.utc).isoformat()
            view._on_chat(site="onlyfans", username=name, sender="Bob", content=f"{name} {at}", received_at=when)
    assert on_screen(11) == "", "VLC isn't open yet"
    showing.late = 13
    assert on_screen(14.9) == ""
    assert on_screen(15.1) == "Bob: ann 2"
    assert on_screen(30) == "Bob: ann 4 • Bob: ann 6 • Bob: ann 8"


def test_with_the_chat_on_it_opens_with_enough_to_play_at_once(shown, monkeypatch, tmp_path):
    monkeypatch.setattr(view, "BEHIND", 0.4)
    view.start(chat=True)
    path = tmp_path / "live.mkv"
    path.write_bytes(b"all")
    stream("recording", path)
    showing = player()
    time.sleep(0.1)
    assert showing.late is None
    time.sleep(0.6)
    assert showing.late >= 0.4
    stream("ended")
    showing.join(10)
    assert (tmp_path / "live.mkv.seen").read_bytes() == b"all"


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
    monkeypatch.setattr(view, "start", lambda chat: started.append(chat))
    monkeypatch.setattr(runtime, "options", lambda s=None: {"view": on, "chat": True})

    async def nothing(watch, stop):
        pass

    thread = runtime.LiveThread(True, nothing, site="onlyfans")
    thread.start()
    thread.join(10)
    assert started == ([True] if on else [])


def test_vlc_is_looked_for_once(shown, monkeypatch, tmp_path):
    monkeypatch.setattr(view, "find_vlc", lambda: None)  # as when it's updated meanwhile
    path = tmp_path / "live.mkv"
    path.write_bytes(b"all")
    stream("recording", path)
    showing = player()
    stream("ended")
    showing.join(10)
    assert (tmp_path / "live.mkv.seen").read_bytes() == b"all"


@pytest.fixture
def recorded(tmp_path):
    """20 seconds of video with a key picture every second, as a recorder writes it."""
    path = tmp_path / "whole.mkv"
    with av.open(str(path), "w", options={"cluster_time_limit": "500"}) as file:
        video = file.add_stream("mpeg4", rate=10, options={"g": "10", "sc_threshold": "1000000000"})
        video.codec_context.width = video.codec_context.height = 32
        for number in range(200):
            picture = av.VideoFrame(32, 32, "yuv420p")
            for plane in picture.planes:
                plane.update(bytes(plane.buffer_size))  # a new one holds whatever was in memory
            picture.pts, picture.time_base = number, fractions.Fraction(1, 10)
            file.mux(video.encode(picture))
        file.mux(video.encode())
    return path.read_bytes()


@pytest.fixture
def chosen(shown, monkeypatch):
    """The view is off, as without --live-view: only what Watch is chosen for is shown."""
    monkeypatch.setattr(view, "_every", False)


def seen(path):
    with av.open(f"{path}.seen") as file:
        return [(round(float(p.pts * p.time_base), 1), p.is_keyframe) for p in file.demux(video=0) if p.pts is not None]


def until(true):
    for _ in range(500):
        if true():
            return
        time.sleep(0.01)
    raise AssertionError("it never came")


def test_watch_begins_near_the_newest_picture_and_goes_on(chosen, monkeypatch, recorded, tmp_path):
    waited = []  # False when it's made and once it's open, True each time there's no more to read

    class Growing(view._Growing):
        def __setattr__(self, name, value):
            super().__setattr__(name, value)
            if name == "waited":
                waited.append(value)

    monkeypatch.setattr(view, "_Growing", Growing)
    path = tmp_path / "live.mkv"
    path.write_bytes(recorded[: len(recorded) * 3 // 4])  # 15 seconds
    assert view.watch("onlyfans", "ann", path)
    until(lambda: waited.count(False) == 2 and waited[-1])
    with path.open("ab") as file:
        file.write(recorded[len(recorded) * 3 // 4:])
    until(lambda: player().late is not None)
    showing = player()
    stream("ended", path)
    showing.join(10)
    assert not showing.is_alive()
    pictures = seen(path)
    assert pictures[0] == (0.0, True)
    assert 7 <= pictures[-1][0] <= 11, "the last few seconds that were there, and those that came after"
    assert view.JOIN <= showing.late <= view.JOIN + 1.5 + view.READY


def test_watch_shows_a_recording_that_just_began_from_its_start(chosen, recorded, tmp_path):
    path = tmp_path / "live.mkv"
    view.watch("onlyfans", "ann", path)  # the file isn't there yet
    time.sleep(0.05)
    path.write_bytes(recorded)
    showing = player()
    until(lambda: showing.given == len(recorded))
    stream("stopped", path)
    showing.join(10)
    assert seen(path)[0] == (0.0, True)


def test_watch_shows_only_the_stream_its_chosen_for(chosen, tmp_path):
    first, second = tmp_path / "a.mkv", tmp_path / "b.mkv"
    first.write_bytes(b"")
    second.write_bytes(b"b")
    assert view.watch("onlyfans", "ann", first)
    assert not view.watch("onlyfans", "ann", first), "it's on screen already"
    stream("recording", tmp_path / "cy.mkv", username="cy")
    assert list(view._players) == [("onlyfans", "ann")]
    stream("recording", second)  # the creator's next file
    assert player().path == second
    stream("ended")
    assert not view._players


def test_watch_takes_the_path_as_text_too(chosen, tmp_path):
    path = tmp_path / "a.mkv"
    path.write_bytes(b"a")
    assert view.watch("onlyfans", "ann", str(path))
    first = player()
    stream("recording", path)
    assert player() is first
    assert not view.watch("onlyfans", "ann", path)


def test_watching_another_file_of_the_same_creator_ends_the_first_window(chosen, tmp_path):
    first, second = tmp_path / "a.mkv", tmp_path / "b.mkv"
    first.write_bytes(b"a")
    second.write_bytes(b"b")
    view.watch("onlyfans", "ann", first)
    before = player()
    assert view.watch("onlyfans", "ann", second)
    assert player().path == second
    assert before.over.is_set()
    before.join(10)
    assert not before.is_alive()


def test_a_closed_window_stays_closed_until_watch_is_chosen_again(chosen, monkeypatch, tmp_path):
    monkeypatch.setattr(view.Player, "command", lambda self, chat: [self.vlc, "-c", ""])
    first, second = tmp_path / "a.mkv", tmp_path / "b.mkv"
    view.watch("onlyfans", "ann", first)
    closed = player()
    closed.join(10)
    stream("recording", second)
    assert player() is closed
    assert view.watch("onlyfans", "ann", second)
    stream("ended")


def test_watch_without_vlc_says_so(monkeypatch, tmp_path):
    monkeypatch.setattr(view, "find_vlc", lambda: None)
    with pytest.raises(FileNotFoundError, match="VLC"):
        view.watch("onlyfans", "ann", tmp_path / "live.mkv")
    assert not view._players
