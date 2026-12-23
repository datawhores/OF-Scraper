"""An OnlyFans livestream's chat, kept beside its recording (``--live-chat``).

OnlyFans' own socket (see ``site_socket``) sends a stream's comments, tips and viewer count to someone who has joined
it. The comments and tips are written to a subtitle file with the recording's name, so any player shows them at their
place in the video. Such a file names other people, so it's deleted after ``KEPT_DAYS`` days. The creator's database
keeps no names or comments, only each tip's amount and time, the creator's tip goal and its progress, and the number of
viewers each minute.

Nothing is posted. But OnlyFans sends the events only to someone who has joined, which puts the account on the stream's
list of viewers (seen on a real stream). Without ``--live-chat`` the channel that does that isn't opened.
"""

import asyncio
import contextlib
import dataclasses
import datetime
import html
import json
import logging
import pathlib
import re
import time
import uuid

import ofscraper.utils.events as events
import ofscraper.utils.paths.common as common_paths

log = logging.getLogger("shared")

EVENTS = ("stream_comment", "stream_tips", "stream_look", "stream_unlook", "stream_update")
KEPT_DAYS = 7
FILES = "live_chat_files.json"
SHOWN_SECONDS = 10  # how long a line stays on screen
SHOWN_LINES = 4
PING_EVERY = 10
_MARKUP = re.compile(r"</?[a-zA-Z][^>]*>")


@dataclasses.dataclass(frozen=True)
class Line:
    at: float  # when it came, in seconds since 1970
    name: str
    text: str
    amount: float | None = None  # a tip's, in dollars

    @property
    def said(self) -> str:
        """What it says after the name."""
        tip = f"tipped ${self.amount:,.2f}".removesuffix(".00") if self.amount is not None else ""
        return " ".join(part for part in (tip, self.text) if part)


def _plain(text) -> str:
    return " ".join(html.unescape(_MARKUP.sub(" ", str(text or ""))).split())


def _name(user) -> str:
    user = user if isinstance(user, dict) else {}
    return _plain(user.get("name")) or str(user.get("username") or "")


def _dollars(event: dict) -> float | None:
    """A tip's amount. The one the site shows ("$5.00") comes first, as its unit is certain."""
    return _amount(event.get("amount_human")) or _amount(event.get("amount"))


def _amount(value) -> float | None:
    with contextlib.suppress(ValueError):
        amount = round(float(re.sub(r"[^0-9.]", "", str(value or ""))), 2)
        if amount > 0:
            return amount
    return None


class StreamChat:
    """What's said, tipped and watched during one creator's recording."""

    def __init__(self, account_id, username: str, own_id=None, clock=time.time):
        self.account_id, self.username = str(account_id), username
        self._own_id, self._clock = str(own_id or ""), clock
        self.lines = {}  # comments and tips that aren't private, by their own ids
        self.tips = {}  # every tip: (when, amount)
        self.viewers = {}  # the most in each minute since 1970
        self.goals = []  # (when, text, goal, progress), each time one of them changed; a goal of 0 is none
        self.goal_moved = asyncio.Event()  # a tip came while there's a goal
        self._listed = False

    def handlers(self) -> dict:
        return {"stream_comment": self._comment, "stream_tips": self._tip,
                "stream_look": self._watching, "stream_unlook": self._watching, "stream_update": self._update}

    def _mine(self, event) -> bool:
        return isinstance(event, dict) and str(event.get("stream_user_id")) == self.account_id

    def _comment(self, event):
        if not self._mine(event) or event.get("isPrivate"):
            return
        text = _plain(event.get("comment")) or ("GIF" if event.get("giphy_id") else "")
        name = _name(event.get("user"))
        if text and name:
            self._say(("comment", event.get("comment_id")), Line(self._clock(), name, text))

    def _tip(self, event):
        amount = _dollars(event) if self._mine(event) else None
        if amount is None:
            return
        now = self._clock()
        self.tips.setdefault(str(event.get("id") or now), (now, amount))
        if self.goals and self.goals[-1][2]:
            self.goal_moved.set()
        if not event.get("isPrivate"):
            line = Line(now, _name(event.get("from_user")) or "Someone", _plain(event.get("message")), amount)
            self._say(("tip", event.get("id")), line)

    def _say(self, key, line: Line):
        if key in self.lines:
            return
        self.lines[key] = line
        events.emit_sync("live_chat", site="onlyfans", username=self.username, sender=line.name, content=line.said,
                         received_at=datetime.datetime.fromtimestamp(line.at, datetime.timezone.utc).isoformat(),
                         total_received=len(self.lines))

    def _watching(self, event):
        if not self._mine(event) or not isinstance(event.get("total"), int):
            return
        minute = int(self._clock() // 60)
        self.viewers[minute] = max(event["total"], self.viewers.get(minute, 0))
        user = event.get("user")
        if self._own_id and not self._listed and isinstance(user, dict) and str(user.get("id")) == self._own_id:
            self._listed = True
            log.info(f"{self.username}: OnlyFans lists this account among the stream's viewers")

    def _update(self, stream):
        # the stream itself, with its creator in it
        user = stream.get("user") if isinstance(stream, dict) else None
        if isinstance(user, dict) and str(user.get("id")) == self.account_id:
            self.details(stream)

    def details(self, stream: dict):
        """The stream's details as OnlyFans gives them; its tip goal is kept."""
        if "tipsGoalSum" not in stream:
            return
        goal = (_plain(stream.get("tipsGoal")), _amount(stream["tipsGoalSum"]) or 0, _amount(stream.get("tipsGoalProgress")) or 0)
        if goal != (self.goals[-1][1:] if self.goals else ("", 0, 0)) and (goal[1] or self.goals):
            self.goals.append((self._clock(), *goal))

    def save(self, starts: dict, paths: list):
        """Write the chat beside each recorded file, which started at ``starts[file]``. Never raises."""
        log.info(f"{self.username}: stream chat: {self.summary()}")
        paths = [path for path in paths if path in starts]
        for path, after in zip(paths, [*paths[1:], None]):
            try:
                write_subtitles(self, path, starts[path], starts[after] - starts[path] if after else None)
            except OSError as e:
                log.warning(f"{self.username}: couldn't save the stream's chat: {e.strerror or type(e).__name__}")

    def records(self) -> tuple:
        """The tips, viewers and tip goals as the database keeps them, with the time as text."""
        def when(seconds):
            return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).isoformat(timespec="seconds")

        return ([(tip, amount, when(at)) for tip, (at, amount) in self.tips.items()],
                [(when(minute * 60), most) for minute, most in sorted(self.viewers.items())],
                # the last of each second
                [(at, *goal) for at, goal in {when(at): goal for at, *goal in self.goals}.items()])

    def summary(self) -> str:
        """What came in, for the log; only what was heard counts."""
        said = [f"{len(self.lines) - sum(1 for kind, _ in self.lines if kind == 'tip')} comments"]
        if self.tips:
            amounts = [amount for _, amount in self.tips.values()]
            said.append(f"{len(amounts)} tips of at least ${sum(amounts):,.2f}, the biggest ${max(amounts):,.2f}")
        if self.viewers:
            said.append(f"up to {max(self.viewers.values())} watching")
        goal = next((goal for goal in reversed(self.goals) if goal[2]), None)
        if goal:
            said.append(f"${goal[3]:,.2f} of a tip goal of ${goal[2]:,.2f}")
        return ", ".join(said)


# ------------------------------------------------------------------ the subtitle file


def subtitles(lines, start: float, length: float | None = None) -> str:
    """The lines as an .srt for a video that starts at ``start``: the newest few, each for a few seconds."""
    said = sorted((line.at - start, line) for line in lines if line.at >= start - SHOWN_SECONDS)
    if length:
        said = [(at, line) for at, line in said if at < length]
    # what's on screen changes when a line comes and when one goes
    changes = sorted({max(0.0, round(at + more, 3)) for at, _ in said for more in (0, SHOWN_SECONDS)})
    out = []
    for begin, end in zip(changes, changes[1:]):
        shown = [line for at, line in said if at <= begin + 0.0005 and at + SHOWN_SECONDS > begin + 0.0005][-SHOWN_LINES:]
        if shown:
            text = "\n".join(f"<b>{_srt(line.name)}</b> {_srt(line.said)}" for line in shown)
            out.append(f"{len(out) + 1}\n{_stamp(begin)} --> {_stamp(end)}\n{text}\n")
    return "\n".join(out)


def _srt(text: str) -> str:
    """Players read < and { as styling."""
    return text.replace("<", "\uff1c").replace("{", "(").replace("}", ")")


def _stamp(seconds: float) -> str:
    ms = round(seconds * 1000)
    return f"{ms // 3_600_000:02d}:{ms // 60_000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def write_subtitles(chat: StreamChat, video: pathlib.Path, start: float, length: float | None = None) -> pathlib.Path | None:
    """Write the video's chat beside it, to be deleted in ``KEPT_DAYS`` days. None when nothing was said."""
    text = subtitles(chat.lines.values(), start, length)
    if not text:
        return None
    path = video.with_suffix(".srt")
    # noted first: a file that isn't would never be deleted
    kept = _kept()
    kept[str(path)] = time.time() + KEPT_DAYS * 86400
    _keep(kept)
    path.write_text(text, encoding="utf-8")
    return path


def _files() -> pathlib.Path:
    return common_paths.get_profile_path() / FILES


def _kept() -> dict:
    """The chat files that are still there, each with the time to delete it."""
    try:
        kept = json.loads(_files().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {path: due for path, due in kept.items() if isinstance(due, (int, float))} if isinstance(kept, dict) else {}


def _keep(kept: dict):
    _files().write_text(json.dumps(kept), encoding="utf-8")


def delete_old():
    """Delete the chat files whose time is up. One on a drive that isn't there now is tried again."""
    kept = _kept()
    due = [path for path, when in kept.items() if when <= time.time()]
    for name in due:
        path = pathlib.Path(name)
        if not path.exists() and not path.parent.exists():
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            log.debug(f"couldn't delete an old chat file: {type(e).__name__}")
            continue
        del kept[name]
        log.debug("deleted the chat of an old livestream recording")
    if due:
        _keep(kept)


# ------------------------------------------------------------------ the stream's control channel


async def stay_joined(http, control: dict, user_agent: str, proxy=None):
    """Keep the control channel open that the site opens beside the video, until cancelled. OnlyFans sends a stream's
    events to an account that's in the stream, which this tells it. The recording goes on without it."""
    try:
        async with http.ws_connect(control["endpoint"], headers={"User-Agent": user_agent, "Origin": "https://onlyfans.com"},
                                   proxy=proxy or None) as ws:
            await ws.send_json({"token": control["token"], "sbp_session": control["sbp_session"],
                                "request_id": str(uuid.uuid4()), "msg_type": "session.connect"})
            pings = asyncio.create_task(_ping(ws))
            try:
                async for message in ws:
                    with contextlib.suppress(ValueError, AttributeError):
                        if json.loads(message.data).get("msg_type") == "ping":
                            await ws.send_json({"msg_type": "pong"})
            finally:
                pings.cancel()
                await asyncio.gather(pings, return_exceptions=True)
                with contextlib.suppress(Exception):
                    await ws.send_json({"msg_type": "session.destroy"})
    except Exception as e:
        # the kind only: an error's text can hold the address
        log.debug(f"the stream's control channel failed: {type(e).__name__}")


@contextlib.asynccontextmanager
async def staying_joined(http, control: dict, user_agent: str, proxy=None):
    """``stay_joined`` beside the block."""
    task = asyncio.create_task(stay_joined(http, control, user_agent, proxy))
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _ping(ws):
    number = 0
    while True:
        await asyncio.sleep(PING_EVERY)
        number += 1
        await ws.send_json({"msg_type": "ping", "mover": "front", "number": number})
