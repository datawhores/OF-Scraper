import pathlib
import time
from collections import deque
from dataclasses import dataclass, field

from rich.text import Text

ACTIVE_STATUSES = frozenset({"recording", "joining", "retrying"})
RECORDING_STATUSES = frozenset({"recording", "joining", "retrying", "remuxing", "stopping"})
STOPPABLE_STATUSES = frozenset({"recording", "joining", "retrying", "queued", "online"})
RESUMABLE_STATUSES = frozenset({"stopped", "stopping"})
ONLINE_STATUSES = frozenset(
    {"recording", "joining", "retrying", "remuxing", "stopping", "queued", "online", "stopped"}
)
TICK_STATUSES = frozenset({"recording", "joining", "retrying", "remuxing", "queued", "stopped"})
MONITORED_STATUSES = frozenset(
    {"offline", "online", "queued", "recording", "joining", "retrying", "remuxing", "ended", "failed"}
)


@dataclass
class StreamRowState:
    key: str
    site: str
    account_id: str
    username: str
    status: str = "offline"
    is_online: bool = False
    user_stopped: bool = False
    explicit: bool = False
    looked_up_as: list[str] = field(default_factory=list)
    title: str = ""
    reason: str = ""
    started_epoch: float | None = None
    first_seen: float = field(default_factory=time.time)
    ended_at: float | None = None
    part_paths: list[pathlib.Path] = field(default_factory=list)
    part_num: int = 0
    chat_count: int = 0
    total_bytes: int = 0
    prev_bytes: int = 0
    prev_sample_mono: float = 0.0
    speed_bps: float = 0.0
    updated_at: float = field(default_factory=time.monotonic)

    def add_part(self, path: pathlib.Path | None, part_num: int | None = None) -> None:
        if path is not None:
            p = pathlib.Path(path)
            if p not in self.part_paths:
                self.part_paths.append(p)
        if part_num:
            self.part_num = max(self.part_num, int(part_num))
        elif self.part_paths:
            self.part_num = max(self.part_num, len(self.part_paths))

    def refresh_disk_metrics(self, now_mono: float) -> None:
        if not self.part_paths:
            return
        total = 0
        for p in self.part_paths:
            try:
                if p.exists():
                    total += p.stat().st_size
            except OSError:
                pass
        if self.prev_sample_mono > 0 and self.status == "recording":
            dt = now_mono - self.prev_sample_mono
            if dt >= 0.25:
                delta = max(0, total - self.prev_bytes)
                instant = delta / dt
                self.speed_bps = (
                    instant
                    if self.speed_bps <= 0
                    else (0.6 * instant + 0.4 * self.speed_bps)
                )
                self.prev_bytes = total
                self.prev_sample_mono = now_mono
        else:
            self.speed_bps = 0.0
            self.prev_bytes = total
            self.prev_sample_mono = now_mono
        self.total_bytes = max(self.total_bytes, total)

    def latest_existing_file(self) -> pathlib.Path | None:
        for p in reversed(self.part_paths):
            try:
                if p.is_file():
                    return p
            except OSError:
                continue
        return None

    def uptime_str(self, now_wall: float) -> str:
        anchor = self.started_epoch or self.first_seen
        end = (
            self.ended_at
            if self.status in {"ended", "failed"} and self.ended_at
            else now_wall
        )
        sec = max(0, int(end - anchor))
        h, rem = divmod(sec, 3600)
        m, s = divmod(rem, 60)
        return f"{h}:{m:02d}:{s:02d}"


def _site_display(site: str) -> str:
    return "Fansly" if site == "fansly" else "OnlyFans"


def normalize_search_query(value: str) -> str:
    """Search text as matched against rows: trimmed, no leading @, lowercase."""
    return value.strip().lstrip("@").lower()


def _normalize_aliases(raw) -> list[str]:
    if not raw:
        return []
    items = [raw] if isinstance(raw, str) else list(raw)
    out = []
    seen = set()
    for item in items:
        clean = str(item or "").strip().lstrip("@").lower()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def _merge_aliases(existing: list[str], incoming) -> list[str]:
    return _normalize_aliases([*(existing or ()), *_normalize_aliases(incoming)])


class LiveStore:
    """Pure-Python state container for LiveStreamApp rows, removals, and chat."""

    def __init__(self) -> None:
        self.streams: dict[str, StreamRowState] = {}
        self.username_index: dict[tuple[str, str], str] = {}
        self.removed_keys: set[str] = set()
        self.removed_user_ids: dict[tuple[str, str], str] = {}
        self.explicit_names: set[tuple[str, str]] = set()
        self.chat_buffers: dict[str, deque[Text]] = {}
        self.lookup_backoffs: dict[str, dict] = {}

    def _is_removed(self, site: str, username: str, row_key: str, placeholder_key: str) -> bool:
        """Whether this creator was removed: by its row, its name-keyed row, or
        its name (a creator removed by account id may come back without one)."""
        return (
            row_key in self.removed_keys
            or placeholder_key in self.removed_keys
            or (site, username.lower()) in self.removed_user_ids
        )

    def get(self, row_key: str | None) -> StreamRowState | None:
        if not row_key:
            return None
        if row_key in self.lookup_backoffs:
            return self._lookup_row(self.lookup_backoffs[row_key])
        return self.streams.get(row_key)

    def _clear_lookup_rows(self, site: str, username: str, account_id=None, aliases=()) -> None:
        """A creator that turns up isn't missing any more under any of its names."""
        names = {str(username or "").strip().lstrip("@").lower(), *_normalize_aliases(aliases)}
        if account_id is not None:
            names.add(str(account_id).lower())
        for name in names:
            self.lookup_backoffs.pop(f"{site}:backoff:{name}", None)

    def prune_username_index(self) -> None:
        self.username_index = {
            uk: rk for uk, rk in self.username_index.items() if rk in self.streams
        }

    def should_show(
        self, entry: StreamRowState, filter_mode: str, search_query: str = ""
    ) -> bool:
        if filter_mode == "all":
            matches_mode = True
        elif entry.status in {"backoff", "missing"}:
            # lookup rows show only in the All filter
            return False
        elif filter_mode == "online":
            matches_mode = (
                entry.is_online
                or entry.status in ONLINE_STATUSES
                or entry.status == "failed"
            )
        elif filter_mode == "recording":
            matches_mode = entry.status in RECORDING_STATUSES
        else:
            return False
        if not matches_mode:
            return False
        q = normalize_search_query(search_query)
        # Ids match exactly: long numeric ids would otherwise match short queries.
        return not q or q in entry.username.lower() or q == str(entry.account_id).lower()

    def set_lookup_backoff(
        self,
        site: str,
        name: str,
        *,
        misses: int,
        poll: int,
        period: int = 10,
        backed_off: bool = True,
    ) -> None:
        clean = str(name or "").strip().lstrip("@").lower()
        if not clean:
            return
        key = f"{site}:backoff:{clean}"
        next_poll = ((poll // period) + 1) * period if period > 0 else poll + 1
        self.lookup_backoffs[key] = {
            "key": key,
            "site": site,
            "name": clean,
            "misses": int(misses),
            "poll": int(poll),
            "next_poll": int(next_poll),
            "period": int(period),
            "backed_off": bool(backed_off),
        }

    def clear_lookup_backoff(self, site: str, name: str) -> None:
        clean = str(name or "").strip().lstrip("@").lower()
        self.lookup_backoffs.pop(f"{site}:backoff:{clean}", None)

    def lookup_backoff_rows(self) -> list[StreamRowState]:
        return [self._lookup_row(info) for info in self.lookup_backoffs.values()]

    @staticmethod
    def _lookup_row(info: dict) -> StreamRowState:
        name = info["name"]
        misses = int(info["misses"])
        poll = int(info.get("poll", 0))
        next_poll = int(info["next_poll"])
        period = int(info.get("period", 10))
        backed_off = bool(info.get("backed_off", misses >= 3))
        if backed_off:
            status = "backoff"
            reason = f"Lookup backoff ({misses} misses; retry every {period} polls, next #{next_poll})"
        else:
            status = "missing"
            reason = f"Lookup miss ({misses}/3; backoff at 3 misses, next poll #{poll + 1})"
        return StreamRowState(
            key=info["key"],
            site=_site_display(info["site"]),
            account_id=name,
            username=name,
            status=status,
            is_online=False,
            reason=reason,
            # rebuilt on every redraw: a fixed time keeps them in name order
            updated_at=0.0,
        )
    def recording_count(self) -> int:
        return sum(1 for e in self.streams.values() if e.status in RECORDING_STATUSES)

    def monitored_count(self) -> int:
        return sum(1 for e in self.streams.values() if e.status in MONITORED_STATUSES)

    def mark_explicit(self, site: str, names) -> None:
        if isinstance(names, str):
            names = [names]
        for raw in names or ():
            clean = str(raw).strip().lstrip("@").lower()
            if clean and clean != "all":
                self.explicit_names.add((site, clean))

    def is_explicit(self, site: str, username: str, account_id=None, looked_up_as=None) -> bool:
        clean_user = str(username or "").strip().lstrip("@").lower()
        if clean_user and (site, clean_user) in self.explicit_names:
            return True
        if account_id is not None:
            if (site, str(account_id).strip().lstrip("@").lower()) in self.explicit_names:
                return True
        for alias in _normalize_aliases(looked_up_as):
            if (site, alias) in self.explicit_names:
                return True
        return False

    def telemetry_counts(self) -> tuple[int, int, int, int, float]:
        recording = 0
        online_cnt = 0
        queued = 0
        total_bytes = 0
        total_speed = 0.0
        for e in self.streams.values():
            if e.status in RECORDING_STATUSES:
                recording += 1
            if e.is_online or e.status in ONLINE_STATUSES:
                online_cnt += 1
            if e.status == "queued":
                queued += 1
            total_bytes += e.total_bytes
            if e.status == "recording":
                total_speed += e.speed_bps
        return recording, online_cnt, queued, total_bytes, total_speed

    def apply_targets(self, site: str, targets) -> None:
        for t in targets or ():
            raw_id = t.get("accountId")
            uname = str(t.get("username") or raw_id or "unknown")
            placeholder_key = f"{site}:{uname.lower()}"
            row_key = f"{site}:{raw_id}" if raw_id is not None else placeholder_key
            if self._is_removed(site, uname, row_key, placeholder_key):
                continue
            aliases = _normalize_aliases(t.get("looked_up_as"))
            self._clear_lookup_rows(site, uname, raw_id, aliases)
            is_exp = bool(t.get("explicit"))
            if is_exp:
                self.mark_explicit(site, [uname, *([raw_id] if raw_id is not None else []), *aliases])
            else:
                is_exp = self.is_explicit(site, uname, raw_id, aliases)
            self.username_index[(site, uname.lower())] = row_key
            if raw_id is not None and placeholder_key != row_key and placeholder_key in self.streams:
                moved = self.streams.pop(placeholder_key)
                if row_key not in self.streams:
                    moved.key = row_key
                    moved.account_id = str(raw_id)
                    moved.explicit = moved.explicit or is_exp
                    moved.looked_up_as = _merge_aliases(moved.looked_up_as, aliases)
                    self.streams[row_key] = moved
                    continue
            if row_key not in self.streams:
                self.streams[row_key] = StreamRowState(
                    key=row_key,
                    site=_site_display(site),
                    account_id=str(raw_id if raw_id is not None else uname),
                    username=uname,
                    status="offline",
                    is_online=False,
                    explicit=is_exp,
                    looked_up_as=aliases,
                    reason="Monitoring (offline)",
                )
            else:
                if aliases:
                    self.streams[row_key].looked_up_as = _merge_aliases(self.streams[row_key].looked_up_as, aliases)
                if is_exp:
                    self.streams[row_key].explicit = True

    def apply_poll_ok(
        self, site: str, online_list, parse_epoch=None, *, include_following: bool = True
    ) -> None:
        if parse_epoch is None:
            from ofscraper.classes.live_tui.formatters import _epoch_seconds

            parse_epoch = _epoch_seconds
        online_keys = set()
        for s in online_list or ():
            raw_id = s.get("accountId")
            uname = str(s.get("username") or raw_id or "unknown")
            placeholder_key = f"{site}:{uname.lower()}"
            row_key = f"{site}:{raw_id}" if raw_id is not None else placeholder_key
            if self._is_removed(site, uname, row_key, placeholder_key):
                continue
            self.username_index[(site, uname.lower())] = row_key
            online_keys.add(row_key)
            if raw_id is not None and placeholder_key != row_key and placeholder_key in self.streams:
                moved = self.streams.pop(placeholder_key)
                if row_key not in self.streams:
                    moved.key = row_key
                    moved.account_id = str(raw_id)
                    self.streams[row_key] = moved
            aliases = _normalize_aliases(s.get("looked_up_as"))
            self._clear_lookup_rows(site, uname, raw_id, aliases)
            is_exp = self.is_explicit(site, uname, raw_id, aliases)
            entry = self.streams.get(row_key)
            if entry is None:
                self.streams[row_key] = StreamRowState(
                    key=row_key,
                    site=_site_display(site),
                    account_id=str(raw_id if raw_id is not None else uname),
                    username=uname,
                    status="online",
                    is_online=True,
                    explicit=is_exp,
                    looked_up_as=aliases,
                    title=str(s.get("title") or ""),
                    started_epoch=parse_epoch(s.get("startedAt")),
                    reason="Live now",
                )
            else:
                entry.is_online = True
                if aliases:
                    entry.looked_up_as = _merge_aliases(entry.looked_up_as, aliases)
                if is_exp:
                    entry.explicit = True
                if s.get("title"):
                    entry.title = str(s["title"])
                if entry.user_stopped:
                    entry.status = "stopped"
                    entry.reason = "Stopped by user (click [Resume] or press r)"
                elif entry.status in {"offline", "ended", "failed"}:
                    entry.status = "online"
                    entry.reason = "Live now"

        prefix = f"{site}:"
        to_drop = []
        for row_key, entry in self.streams.items():
            if row_key.startswith(prefix) and row_key not in online_keys:
                if (
                    not include_following
                    and not entry.explicit
                    and not self.is_explicit(site, entry.username, entry.account_id, entry.looked_up_as)
                    and entry.status not in RECORDING_STATUSES
                ):
                    to_drop.append(row_key)
                    continue
                entry.is_online = False
                entry.user_stopped = False
                if entry.status in {"online", "queued", "stopped"}:
                    entry.status = "offline"
                    entry.reason = "Monitoring (offline)"
        if to_drop:
            for row_key in to_drop:
                self.streams.pop(row_key, None)
            self.prune_username_index()

    def apply_stream_event(
        self, site: str, kw: dict, parse_epoch=None
    ) -> tuple[StreamRowState | None, str | None, str | None]:
        if parse_epoch is None:
            from ofscraper.classes.live_tui.formatters import _epoch_seconds

            parse_epoch = _epoch_seconds
        username = str(kw.get("username") or "unknown")
        raw_id = kw.get("account_id")
        lookup = (site, username.lower())
        placeholder_key = f"{site}:{username.lower()}"

        if raw_id is not None:
            row_key = f"{site}:{raw_id}"
        else:
            row_key = self.username_index.get(lookup) or placeholder_key

        # Check removed_keys (including placeholder key) before mutating index or migrating rows
        if (
            row_key in self.removed_keys
            or placeholder_key in self.removed_keys
            or lookup in self.removed_user_ids
        ):
            return None, None, None

        self.username_index[lookup] = row_key

        if raw_id is not None and placeholder_key != row_key and placeholder_key in self.streams:
            moved = self.streams.pop(placeholder_key)
            if row_key not in self.streams:
                moved.key = row_key
                moved.account_id = str(raw_id)
                self.streams[row_key] = moved

        entry = self.streams.get(row_key)
        was_status = entry.status if entry else None
        aliases = _normalize_aliases(kw.get("looked_up_as"))
        self._clear_lookup_rows(site, username, raw_id, aliases)
        is_exp = bool(kw.get("explicit")) or self.is_explicit(site, username, raw_id, aliases)
        if entry is None:
            entry = StreamRowState(
                key=row_key,
                site=_site_display(site),
                account_id=str(raw_id if raw_id is not None else username),
                username=username,
                explicit=is_exp,
                looked_up_as=aliases,
            )
            self.streams[row_key] = entry
        elif raw_id is not None:
            entry.account_id = str(raw_id)
        if aliases:
            entry.looked_up_as = _merge_aliases(entry.looked_up_as, aliases)
        if is_exp:
            entry.explicit = True

        new_status = str(kw.get("status") or entry.status).lower()
        # Ignore a late "ended" or "stopped" from an exiting recorder when user already clicked Resume ("queued")
        if entry.status == "queued" and not entry.user_stopped and new_status in {"stopped", "ended"}:
            return None, None, None
        if entry.user_stopped and new_status == "ended":
            new_status = "stopped"
        if was_status in {"ended", "failed", "offline", "stopped"} and new_status in {
            "queued",
            "joining",
            "recording",
            "online",
        }:
            entry.ended_at = None
            entry.first_seen = time.time()

        entry.status = new_status
        if new_status in ONLINE_STATUSES:
            entry.is_online = True
        elif new_status in {"ended", "failed", "offline"}:
            entry.is_online = False

        if kw.get("title"):
            entry.title = str(kw["title"])
        if kw.get("reason") is not None:
            entry.reason = str(kw["reason"])
        started_ep = parse_epoch(kw.get("started_at"))
        if started_ep is not None:
            entry.started_epoch = started_ep
        entry.add_part(kw.get("part_path"), kw.get("part_num"))
        entry.updated_at = time.monotonic()

        if new_status in {"ended", "failed", "stopped"}:
            entry.refresh_disk_metrics(time.monotonic())
            entry.speed_bps = 0.0
            if new_status in {"ended", "failed"} and entry.ended_at is None:
                entry.ended_at = time.time()

        return entry, was_status, new_status

    def record_chat(
        self, username: str, total: int | None, line: Text | None
    ) -> StreamRowState | None:
        ukey = username.lower()
        updated_entry = None
        row_key = self.username_index.get(("fansly", ukey))
        if row_key and row_key in self.streams:
            entry = self.streams[row_key]
            entry.chat_count = int(total) if total is not None else (entry.chat_count + 1)
            updated_entry = entry
        if line is not None:
            buf = self.chat_buffers.setdefault(ukey, deque(maxlen=500))
            buf.append(line)
        return updated_entry

    def mark_stopped(
        self,
        entry: StreamRowState,
        *,
        stopped_reason: str = "Stopped by user (click [Resume] or press r)",
    ) -> bool:
        if entry.status not in STOPPABLE_STATUSES:
            return False
        was_rec = entry.status in ACTIVE_STATUSES
        entry.user_stopped = True
        entry.status = "stopping" if was_rec else "stopped"
        entry.reason = "Finalizing recording..." if was_rec else stopped_reason
        return True

    def mark_resumed(
        self,
        entry: StreamRowState,
        *,
        reason: str = "Resuming stream...",
    ) -> bool:
        if entry.status not in RESUMABLE_STATUSES:
            return False
        entry.user_stopped = False
        entry.status = "queued"
        entry.reason = reason
        return True

    def stoppable_entries(self) -> list[StreamRowState]:
        return [e for e in self.streams.values() if e.status in STOPPABLE_STATUSES]

    def stop_all(self) -> list[StreamRowState]:
        active_entries = self.stoppable_entries()
        for entry in active_entries:
            self.mark_stopped(
                entry,
                stopped_reason="Stopped all by user (press a to start all)",
            )
        return active_entries

    def resume_all(self) -> list[StreamRowState]:
        stopped_entries = [
            e for e in self.streams.values() if e.status in RESUMABLE_STATUSES
        ]
        for entry in stopped_entries:
            self.mark_resumed(entry, reason="Resuming on immediate check...")
        return stopped_entries

    def remove_entry(self, entry: StreamRowState) -> None:
        site = entry.key.split(":", 1)[0] if ":" in entry.key else entry.site.lower()
        self.removed_keys.add(entry.key)
        self.removed_user_ids[(site, entry.username.lower())] = entry.account_id
        # + Add User with a name it was looked up as brings it back too
        for alias in _normalize_aliases(entry.looked_up_as):
            self.removed_user_ids[(site, alias)] = entry.account_id
        self.explicit_names.discard((site, entry.username.strip().lstrip("@").lower()))
        self.explicit_names.discard((site, str(entry.account_id).strip().lstrip("@").lower()))
        for alias in _normalize_aliases(entry.looked_up_as):
            self.explicit_names.discard((site, alias))
        self.streams.pop(entry.key, None)
        self.prune_username_index()

    def restore_usernames(self, site: str, names: list[str]) -> None:
        for n in names:
            clean = n.lower()
            self.removed_keys.discard(f"{site}:{clean}")
            rk = self.username_index.get((site, clean))
            if rk:
                self.removed_keys.discard(rk)
            removed_id = self.removed_user_ids.pop((site, clean), None)
            if removed_id is not None:
                self.removed_keys.discard(f"{site}:{removed_id}")
                removed_id = str(removed_id).lower()
            # added back by account id or by one of its names: forget every
            # name it was removed under
            for removed_as in [
                k
                for k, v in self.removed_user_ids.items()
                if k[0] == site and str(v).lower() in {clean, removed_id}
            ]:
                del self.removed_user_ids[removed_as]

    def drop_offline_except(self, keep_usernames: set[str]) -> int:
        keep = {str(u).strip().lstrip("@").lower() for u in keep_usernames}

        def kept(key: str, entry: StreamRowState) -> bool:
            site = key.split(":", 1)[0]
            names = {entry.username.lower(), str(entry.account_id).lower()}
            names.update(_normalize_aliases(entry.looked_up_as))
            return (
                entry.explicit
                or not keep.isdisjoint(names)
                or self.is_explicit(site, entry.username, entry.account_id, entry.looked_up_as)
            )

        to_drop = [
            k for k, v in self.streams.items() if v.status == "offline" and not kept(k, v)
        ]
        for k in to_drop:
            self.streams.pop(k, None)
        if to_drop:
            self.prune_username_index()
        return len(to_drop)

    def clear_ended(self) -> int:
        to_drop = [
            k for k, v in self.streams.items() if v.status in {"ended", "failed"}
        ]
        for k in to_drop:
            self.streams.pop(k, None)
        if to_drop:
            self.prune_username_index()
        return len(to_drop)
