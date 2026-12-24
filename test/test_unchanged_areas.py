"""Repeat runs leave out what hasn't changed: real scans, database and cache, a fake OnlyFans."""

import asyncio
import contextlib
import copy
import json
import time
from types import SimpleNamespace

import arrow
import pytest

import ofscraper.data.api.common.unchanged as unchanged
import ofscraper.data.posts.post as post
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.profiles.data as profile_data
import ofscraper.utils.settings as settings
from ofscraper.db.operations_ import media as media_db

NAME = "somecreator"
OLD = "2024-01-02T00:00:00+00:00"
ALL = ["Purchased", "Messages", "Pinned", "Timeline", "Archived", "Highlights", "Stories", "Labels", "Streams"]
QUIET = ["highlights", "labels", "messages", "paid", "profile", "timeline"]
_next_id = iter(range(9_000, 10_000))


class Site:
    """Answers OnlyFans' addresses and records which were asked for."""

    def __init__(self, model_id):
        self.id = model_id
        self.profile = dict(
            id=model_id, subscribedBy=True, archivedPostsCount=1, finishedStreamsCount=1,
            hasPinnedPosts=False, hasStories=False, hasLabels=True,
        )
        self.labels = [{"id": 8, "name": "A", "postsCount": 1}, {"id": 9, "name": "B", "postsCount": 1}]
        self.highlights = [{"id": 70, "storiesCount": 1}, {"id": 71, "storiesCount": 1}]
        self.stream_date = "2024-01-01T00:00:00+00:00"
        self.last_message = {"id": 50, "createdAt": OLD}
        self.bought = {"postPurchasesCount": 1, "messagePurchasesCount": 0}
        self.failing = set()
        self.more_chats = False
        self.calls = []

    def post(self, ident, date=OLD, **more):
        media = {"id": ident * 10, "type": "photo", "canView": True, "createdAt": date,
                 "files": {"full": {"url": f"https://cdn2.onlyfans.com/files/{ident}.jpg"}}}
        return {"id": ident, "text": "hi", "postedAt": date, "createdAt": date, "responseType": "post",
                "postedAtPrecise": str(arrow.get(date).float_timestamp), "isOpened": True, "price": 0,
                "author": {"id": self.id}, "fromUser": {"id": self.id}, "media": [media], **more}

    def answer(self, url):
        u = f"/users/{self.id}"
        listed = lambda *rows: {"list": list(rows), "hasMore": False}
        for part, name, body in (
            (f"{u}/posts/archived", "archived", listed(self.post(2, isArchived=True))),
            (f"{u}/posts/streams", "streams", listed(self.post(3, self.stream_date, streamId=1))),
            ("label=8", "label 8", listed(self.post(1))),
            ("label=9", "label 9", listed(self.post(1))),
            ("pinned=1", "pinned", listed()),
            (f"{u}/posts?", "timeline", listed(self.post(1))),
            (f"{u}/labels", "labels", listed(*self.labels)),
            (f"{u}/stories/highlights", "highlights", listed(*self.highlights)),
            ("/stories/highlights/70", "highlight 70", {"id": 70, "stories": [self.post(700)]}),
            ("/stories/highlights/71", "highlight 71", {"id": 71, "stories": [self.post(710)]}),
            (f"{u}/stories", "stories", []),
            ("/messages", "messages", listed()),
            ("/chats?", "chats", {"list": [{"withUser": {"id": self.id}, "lastMessage": self.last_message}],
                                  "hasMore": self.more_chats}),
            ("/lists/purchased/users", "buyers", listed({"id": self.id, **self.bought})),
            ("/posts/paid", "paid", listed()),
            (u, "profile", self.profile),
        ):
            if part in url:
                self.calls.append(name)
                return (404 if name in self.failing else 200), body
        raise AssertionError(url)

    @contextlib.asynccontextmanager
    async def requests_async(self, url=None, **kwargs):
        status, body = self.answer(url)

        async def json_():
            return json.loads(json.dumps(body))

        yield SimpleNamespace(status=status, ok=status < 300, json_=json_)


@pytest.fixture
def run(monkeypatch):
    options = copy.copy(settings.get_settings())
    vars(options).update(command="main", actions=["download"], after=None, incremental_downloads=True, anon=False,
                         cached_disabled=False, force_all=False, text=False,
                         mediatypes=["Images", "Videos", "Audios"])
    monkeypatch.setattr(settings, "get_settings", lambda *a, **k: options)
    login = {"auth_id": "42"}
    monkeypatch.setattr(unchanged.auth_requests.auth_file, "read_auth", lambda: login)
    monkeypatch.setattr(profile_data, "get_my_info", lambda: {"id": 42, "name": "me", "username": "me"})
    monkeypatch.setattr(post, "get_final_posts_area", lambda: list(run.areas))
    monkeypatch.setattr(post, "get_like_area", lambda: [])
    monkeypatch.setattr(post, "get_download_area", lambda: ALL)
    for level in ("traceback_", "trace"):
        monkeypatch.setattr("logging.Logger." + level, lambda *a, **k: None, raising=False)
    site = Site(next(_next_id))
    ele = SimpleNamespace(id=site.id, name=NAME, active=True, model={})

    def scan(downloaded=True):
        site.calls = []
        unchanged._lists.clear()  # each run has its own session

        async def go():
            collection = await post.post_media_process(ele, c=site)
            if downloaded:
                await mark_downloaded(site.id)
            return collection

        run.collection = asyncio.run(go())
        assert run.collection is not None
        return sorted(set(site.calls))

    monkeypatch.setattr(unchanged, "_creators", lambda: run.creators)
    run = scan
    run.creators = 1
    run.site, run.options, run.login, run.areas = site, options, login, ALL
    return run


async def mark_downloaded(model_id):
    for row in await media_db.get_model_media_status(model_id=model_id, username=NAME):
        await execute("UPDATE medias SET downloaded=1 WHERE model_id=? AND media_id=?", model_id, row["media_id"])


@media_db.wrapper.operation_wrapper_async
def _execute(sql, args, model_id=None, username=None, conn=None, **kwargs):
    with contextlib.closing(conn.cursor()) as cur:
        cur.execute(sql, args)
        conn.commit()


async def execute(sql, model_id, *args):
    await _execute(sql, [model_id, *args], model_id=model_id, username=NAME)


def test_a_repeat_run_opens_only_what_changed(run):
    everything = run()
    assert {"archived", "streams", "pinned", "stories", "label 8", "highlight 70"} <= set(everything)
    assert run() == QUIET
    run.site.profile["archivedPostsCount"] = 2
    assert run() == sorted([*QUIET, "archived"])
    run.site.profile["finishedStreamsCount"] = 2
    assert run() == sorted([*QUIET, "streams"])
    run.site.labels[1]["postsCount"] = 2
    run.site.highlights[0]["storiesCount"] = 2
    assert run() == sorted([*QUIET, "label 9", "highlight 70"])
    run.site.profile.update(hasPinnedPosts=True, hasStories=True)
    for _ in range(2):
        assert run() == sorted([*QUIET, "pinned", "stories"])


def test_media_left_to_download_is_offered_again(run):
    everything = run(downloaded=False)
    assert run(downloaded=False) == everything
    assert {m.id for m in run.collection.all_unique_media} >= {20, 30, 7000, 7100}


def test_a_full_scan_comes_back_after_a_week(run, monkeypatch):
    everything = run()
    now = time.time()
    monkeypatch.setattr(unchanged.time, "time", lambda: now + 6 * 86400)
    assert run() == QUIET
    monkeypatch.setattr(unchanged.time, "time", lambda: now + 8 * 86400)
    assert run() == everything
    assert run() == QUIET


@pytest.mark.parametrize("change", [
    dict(after=arrow.get("2020")), dict(incremental_downloads=False), dict(force_all=True), dict(actions=["download", "like"]),
    dict(text=True), dict(before_original="2025"), dict(command="metadata"), dict(cached_disabled=True),
    dict(self_media_only=True),
])
def test_options_that_ask_for_more_scan_everything(run, change):
    run()
    vars(run.options).update(change)
    assert {"archived", "streams", "pinned", "stories"} <= set(run())


def test_zero_days_turns_it_off(run, monkeypatch):
    run()
    real = of_env.getattr
    monkeypatch.setattr(of_env, "getattr", lambda key, *a: 0 if key == "FULL_SCAN_DAYS" else real(key, *a))
    assert {"archived", "streams", "pinned", "stories"} <= set(run())


def test_a_renewed_subscription_scans_everything(run):
    everything = run()
    run.site.profile["subscribedBy"] = False
    assert run() == everything
    assert run() == QUIET


def test_another_account_scans_everything(run):
    everything = run()
    run.login["auth_id"] = "43"
    assert run() == everything


def test_a_reset_database_scans_everything(run):
    everything = run()
    asyncio.run(execute("DELETE FROM medias WHERE model_id=?", run.site.id))
    assert set(everything) - {"label 8", "label 9"} <= set(run())


@pytest.mark.parametrize("area", ["archived", "highlight 70", "labels"])
def test_an_area_that_stopped_early_is_scanned_again(run, area):
    run.site.failing = {area}
    run()
    run.site.failing = set()
    assert area in run()
    assert run() == QUIET


def test_a_new_stream_is_scanned_until_its_a_day_old(run):
    run.site.stream_date = arrow.now().shift(hours=-1).isoformat()
    run()
    assert "streams" in run()


def test_an_area_not_asked_for_keeps_what_was_seen(run):
    run()
    run.areas = ["Timeline", "Archived"]
    assert run() == ["profile", "timeline"]
    run.areas = ALL
    assert run() == QUIET


def test_without_the_profile_everything_is_scanned(run):
    everything = run()
    run.site.failing = {"profile"}
    assert set(everything) - {"label 8", "label 9"} <= set(run())


def test_nothing_is_remembered_when_saving_fails(run, monkeypatch):
    everything = run()

    async def fail(*args, **kwargs):
        raise RuntimeError("database is locked")

    run.site.profile["archivedPostsCount"] = 2
    with monkeypatch.context() as m:
        m.setattr(post, "batch_mediainsert", fail)

        async def go():
            return await post.process_areas(SimpleNamespace(name=NAME, active=True), run.site.id, NAME, c=run.site)

        assert asyncio.run(go()) is None
    assert "archived" in everything and "archived" in run()


SEVERAL = ["buyers", "chats", "highlights", "labels", "profile", "timeline"]


def test_with_several_creators_messages_and_purchases_are_left_out_too(run):
    run.creators = 4
    assert {"messages", "paid"} <= set(run())
    assert run() == SEVERAL
    run.site.last_message["id"] = 51
    assert run() == sorted([*SEVERAL, "messages"])
    run.site.bought["messagePurchasesCount"] = 1
    assert run() == sorted([*SEVERAL, "paid"])
    assert run() == SEVERAL


def test_the_lists_are_read_once_for_all_creators(run):
    async def twice():
        return [await unchanged._account_lists(run.site) for _ in range(2)]

    run.creators = 4
    first, second = asyncio.run(twice())
    assert first is second and run.site.calls == ["chats", "buyers"]


def test_a_new_message_is_read_until_its_a_day_old(run):
    run.creators = 4
    run.site.last_message["createdAt"] = arrow.get(time.time() - 3600).isoformat()
    for _ in range(3):
        assert "messages" in run()


@pytest.mark.parametrize("name, area", [("chats", "messages"), ("buyers", "paid")])
def test_a_list_that_cant_be_read_leaves_nothing_out(run, name, area):
    run.creators = 4
    run()
    run.site.failing = {name}
    found = run()
    assert area in found and len({"messages", "paid"} & set(found)) == 1


def test_a_long_list_of_chats_is_cut_off(run):
    run.creators = 6
    run.site.more_chats = True
    asyncio.run(unchanged._account_lists(run.site))
    assert run.site.calls == ["chats"] * 3 + ["buyers"]


def test_a_creator_nothing_was_bought_from(run):
    run.creators = 4
    run.site.bought = {"id": 1}
    run()
    assert run() == SEVERAL


def test_purchases_that_stopped_early_are_scanned_again(run):
    run.creators = 9  # with this many, unchanged purchases are left out
    run.site.failing = {"paid"}
    run()
    run.site.failing = set()
    assert "paid" in run()
    assert "paid" not in run()


def test_a_message_with_an_unreadable_date_is_read(run):
    run.creators = 9
    run.site.last_message = {"id": 50, "createdAt": "soon"}
    run()
    assert "messages" in run()
