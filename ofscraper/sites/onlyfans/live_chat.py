"""An OnlyFans livestream's chat, kept beside its recording (``--live-chat``).

While a stream is recorded, its comments, the total of its tips, its tip goal and its viewers are read from OnlyFans every
``LOOK_EVERY`` seconds (comments sooner while they're shown), as its site reads them for a page that shows them. Nothing is posted, and nothing says that this
account is watching: the connection the site opens beside the video would, and puts the account on the stream's list of
viewers, which the creator sees. So who gave which tip isn't known. Should OnlyFans' own socket (see ``site_socket``) send
the stream's events all the same, they're kept too, each once.

The comments and tips are written to a subtitle file with the recording's name, so any player shows them at their place in
the video. Such a file names other people, so it's deleted after ``KEPT_DAYS`` days. The creator's database keeps no names
or comments, only the tips' amounts and times, the creator's tip goal and its progress, and the number of viewers each
minute.
"""

import asyncio
import contextlib
import dataclasses
import datetime
import html
import json
import logging
import os
import pathlib
import re
import secrets
import time

import ofscraper.utils.events as events
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.paths.common as common_paths

log = logging.getLogger("shared")

KEPT_DAYS = 7
FILES = "live_chat_files.json"
SHOWN_SECONDS = 10  # how long a line stays on screen
SHOWN_LINES = 4
LOOK_EVERY = 30
LOOK_EVERY_SHOWN = 10  # while the chat is shown as it comes (--live-view, or the live screen)
VIEWERS_EVERY = 60  # for each page of them
LONGEST_WAIT = 300  # between two looks while OnlyFans doesn't answer
PAGE = 100
MOST_PAGES = 10
LAST_LOOK_SECONDS = 10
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
        tip = f"tipped {_money(self.amount)}" if self.amount is not None else ""
        return " ".join(part for part in (tip, self.text) if part)


def _plain(text) -> str:
    return " ".join(html.unescape(_MARKUP.sub(" ", str(text or ""))).split())


def _name(user) -> str:
    user = user if isinstance(user, dict) else {}
    return _plain(user.get("name")) or str(user.get("username") or "")


def _money(amount: float) -> str:
    return f"${amount:,.2f}".removesuffix(".00")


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

    def __init__(self, account_id, username: str, own_id=None, clock=time.time, shown=False):
        self.account_id, self.username = str(account_id), username
        self._own_id, self._clock = str(own_id or ""), clock
        self._look_every = LOOK_EVERY_SHOWN if shown else LOOK_EVERY
        self.lines = {}  # comments and tips that aren't private, by their own ids
        self.tips = {}  # every tip: (when, amount)
        self.viewers = {}  # the most in each minute since 1970
        self.goals = []  # (when, text, goal, progress), each time one of them changed; a goal of 0 is none
        self.ended = None  # when the last picture or sound came, once the recording is over
        self._listed = False
        self._tipped = None  # the stream's total at the last look
        self._heard = 0.0  # of the tips the socket told about, what that total didn't have yet
        self._source = None
        self._read = None  # the ids of the comments that were read; None before the first look
        self._reading = asyncio.Lock()  # the last look can come during another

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
            now, said = self._clock(), event.get("timestamp")
            # one that was read says when it was posted
            at = min(float(said), now) if isinstance(said, (int, float)) and said > 0 else now
            self._say(("comment", str(event.get("comment_id") or (at, name, text))), Line(at, name, text))

    def _tip(self, event):
        amount = _dollars(event) if self._mine(event) else None
        if amount is None:
            return
        now = self._clock()
        number = str(event.get("id") or now)
        if number in self.tips:
            return
        self.tips[number] = (now, amount)
        self._heard += amount
        if not event.get("isPrivate"):
            line = Line(now, _name(event.get("from_user")) or "Someone", _plain(event.get("message")), amount)
            self._say(("tip", number), line)

    def _say(self, key, line: Line):
        if key in self.lines:
            return
        self.lines[key] = line
        events.emit_sync("live_chat", site="onlyfans", username=self.username, sender=line.name, content=line.said,
                         received_at=datetime.datetime.fromtimestamp(line.at, datetime.timezone.utc).isoformat(),
                         total_received=len(self.lines))

    def _watching(self, event):
        if self._mine(event) and isinstance(event.get("total"), int):
            self._count(event["total"], [event.get("user")])

    def _count(self, total: int, users: list):
        minute = int(self._clock() // 60)
        self.viewers[minute] = max(total, self.viewers.get(minute, 0))
        if self._own_id and not self._listed and any(isinstance(u, dict) and str(u.get("id")) == self._own_id for u in users):
            self._listed = True
            log.info(f"{self.username}: OnlyFans lists this account among the stream's viewers")

    def _update(self, stream):
        # the stream itself, with its creator in it
        user = stream.get("user") if isinstance(stream, dict) else None
        if isinstance(user, dict) and str(user.get("id")) == self.account_id:
            self.details(stream)

    def details(self, stream: dict):
        """The stream's details as OnlyFans gives them; its tip goal and what was tipped since the last ones are kept."""
        if stream.get("tipsSumm") is not None:  # not known isn't $0: the next total would all count as new
            self._total(_amount(stream["tipsSumm"]) or 0.0)
        if "tipsGoalSum" not in stream:
            return
        goal = (_plain(stream.get("tipsGoal")), _amount(stream["tipsGoalSum"]) or 0, _amount(stream.get("tipsGoalProgress")) or 0)
        if goal != (self.goals[-1][1:] if self.goals else ("", 0, 0)) and (goal[1] or self.goals):
            self.goals.append((self._clock(), *goal))

    def _total(self, total: float):
        """What came in since the last look, without the tips the socket told about. What was there at the first look came
        before the recording."""
        if self._tipped is None:
            self._tipped = total
            return
        more = round(total - self._tipped - self._heard, 2)
        # a tip OnlyFans hasn't added to its total yet is left for the next look
        self._heard = max(0.0, -more)
        self._tipped = total
        if more > 0:
            now, key = self._clock(), f"total:{total:.2f}"
            self.tips[key] = (now, more)
            self._say(("tip", key), Line(now, "Tips", f"+{_money(more)}, {_money(total)} in all"))

    async def follow(self, c, stream_id):
        """Read the stream's comments and viewers until cancelled. ``c`` is a session; the stream's details come through
        ``details``."""
        self._source = (c, stream_id)
        wait, viewers_due = self._look_every, 0.0
        while True:
            answered = await self._read_comments()
            if answered and time.monotonic() >= viewers_due:
                viewers_due = time.monotonic() + VIEWERS_EVERY * await self._read_viewers()
            wait = self._look_every if answered else min(wait * 2, LONGEST_WAIT)
            await asyncio.sleep(wait)

    async def last_look(self):
        """Read once more what was said just before the recording stopped."""
        if self._source:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._read_comments(), LAST_LOOK_SECONDS)

    async def _page(self, url: str, offset: int) -> tuple:
        """One page's entries and whether there are more; None for the entries when OnlyFans doesn't answer."""
        c, stream_id = self._source
        try:
            async with c.requests_async(url=of_env.getattr(url).format(stream_id, PAGE, offset)) as r:
                data = await r.json_() if 200 <= r.status < 300 else None
        except Exception as e:
            # as when the stream is over
            log.debug(f"{self.username}: couldn't read the stream's chat: {type(e).__name__}")
            data = None
        rows = data.get("list") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return None, False
        return [row for row in rows if isinstance(row, dict)], bool(data.get("hasMore"))

    async def _read_comments(self) -> bool:
        """Keep the comments that weren't there at the last look. Whether OnlyFans answered."""
        async with self._reading:
            return await self._new_comments()

    async def _new_comments(self) -> bool:
        first, found, offset = self._read is None, [], 0
        for _ in range(MOST_PAGES):
            rows, more = await self._page("STREAM_COMMENTS_URL", offset)
            if rows is None:
                break
            new = [row for row in rows if row.get("comment_id") not in (self._read or ())]
            found += new
            offset += len(rows)
            # the newest come first; the ones before the recording aren't needed
            if first or not more or len(new) < len(rows) or not rows:
                break
        if found or rows is not None:
            self._read = (self._read or set()) | {row.get("comment_id") for row in found} - {None}
        for row in reversed(found):
            self._comment(row)
        return rows is not None

    async def _read_viewers(self) -> int:
        """Count who's watching. How many pages that took: a long list is read less often."""
        users, pages, more = [], 0, True
        while more and pages < MOST_PAGES:
            rows, more = await self._page("STREAM_VIEWERS_URL", len(users))
            if rows is None:
                return pages + 1
            pages += 1
            users += rows
            more = more and bool(rows)
        self._count(len({str(user.get("id")) for user in users}), users)
        return pages

    def save(self, starts: dict, paths: list):
        """Write the chat beside each recorded file, which started at ``starts[file]``. One that can't be written is only
        logged."""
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
                [(when(minute * 60), most) for minute, most in sorted(self.viewers.items()) if not self._after(minute, most)],
                # the last of each second
                [(at, *goal) for at, goal in {when(at): goal for at, *goal in self.goals}.items()])

    def _after(self, minute: int, most: int) -> bool:
        """Whether a minute came after the stream, while the recorder waited for it to come back."""
        last = self.ended // 60 if self.ended else minute
        return minute > last or (self.ended is not None and minute == last and not most)

    def summary(self) -> str:
        """What came in, for the log; only what was heard counts."""
        said = [f"{len(self.lines) - sum(1 for kind, _ in self.lines if kind == 'tip')} comments"]
        if self.tips:
            amounts = [amount for _, amount in self.tips.values()]
            said.append(f"at least {_money(sum(amounts))} in tips, the most at once {_money(max(amounts))}")
        if self.viewers:
            said.append(f"up to {max(self.viewers.values())} watching")
        goal = next((goal for goal in reversed(self.goals) if goal[2]), None)
        if goal:
            said.append(f"${goal[3]:,.2f} of a tip goal of ${goal[2]:,.2f}")
        return ", ".join(said)


# ------------------------------------------------------------------ the subtitle file


def subtitles(lines, start: float, length: float | None = None) -> str:
    """The lines as an .srt for a video that starts at ``start``: the newest few, each for a few seconds."""
    # by time only: several can come at the same moment, and stay in the order they came in
    said = sorted(((line.at - start, line) for line in lines if line.at >= start - SHOWN_SECONDS), key=lambda one: one[0])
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
    # all of it or nothing: a file that isn't in the list would never be deleted
    new = _files().with_name(f".{FILES}.{secrets.token_hex(6)}.tmp")
    try:
        new.write_text(json.dumps(kept), encoding="utf-8")
        os.replace(new, _files())
    finally:
        new.unlink(missing_ok=True)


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
