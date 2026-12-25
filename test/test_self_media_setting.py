"""The FILTER_SELF_MEDIA setting decides whether the media in messages the
account sent is downloaded. It is on by default: that media is skipped. With
it off the media goes through like the creator's own. --self-media-only
downloads that media and nothing else, whatever the setting says."""

import asyncio
from types import SimpleNamespace

import arrow
import pytest

import ofscraper.data.api.common.after as after_mod
import ofscraper.data.api.messages as messages_api

import ofscraper.filters.media.filters as filters
import ofscraper.utils.me as me_util
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings
from ofscraper.classes.of.posts import Post

MODEL_ID = 1001
MY_ID = 2002
NAME = "a creator"


def message(post_id, sender, media_ids):
    item = {
        "id": post_id,
        "text": f"message {post_id}",
        "price": 0,
        "createdAt": "2024-08-01T10:00:00+00:00",
        "fromUser": {"id": sender},
        "media": [
            {
                "id": media_id,
                "type": "photo",
                "canView": True,
                "files": {"full": {"url": f"https://cdn.example/{media_id}.jpg"}},
            }
            for media_id in media_ids
        ],
    }
    return Post(item, MODEL_ID, NAME, "Messages")


def to_download(posts):
    """What the download run keeps of these posts' media: each post's own
    list, then the filter the run applies to the whole list."""
    media = [m for post in posts for m in post.media]
    return sorted(m.id for m in filters.seperate_self(media))


@pytest.fixture
def account(monkeypatch):
    monkeypatch.delenv("FILTER_SELF_MEDIA", raising=False)
    monkeypatch.setattr(me_util, "get_id", lambda: MY_ID)


def test_the_setting_is_on_by_default(account):
    assert of_env.getattr("FILTER_SELF_MEDIA") is True


def test_media_in_a_message_the_account_sent_is_skipped_by_default(account):
    posts = [message(1, MODEL_ID, [101, 102]), message(2, MY_ID, [201])]
    assert to_download(posts) == [101, 102]


@pytest.mark.parametrize("value", ["False", "false", "0"])
def test_with_the_setting_off_the_media_the_account_sent_is_kept(
    account, monkeypatch, value
):
    monkeypatch.setenv("FILTER_SELF_MEDIA", value)
    posts = [message(1, MODEL_ID, [101, 102]), message(2, MY_ID, [201])]
    assert to_download(posts) == [101, 102, 201]


def test_with_the_setting_off_a_sent_message_counts_as_having_media(
    account, monkeypatch
):
    # text files are written only for posts with media when a media type is
    # chosen (PostCollection.get_posts_for_text_download)
    sent = message(2, MY_ID, [201])
    assert len(sent.media) == 0
    monkeypatch.setenv("FILTER_SELF_MEDIA", "False")
    assert [m.id for m in sent.media] == [201]


def test_media_the_account_cannot_view_stays_out_with_the_setting_off(
    account, monkeypatch
):
    monkeypatch.setenv("FILTER_SELF_MEDIA", "False")
    sent = message(2, MY_ID, [201])
    sent.post["media"][0]["canView"] = False
    assert sent.media == []


@pytest.fixture
def only_mine(account, monkeypatch):
    monkeypatch.setattr(settings, "get_settings", lambda: SimpleNamespace(self_media_only=True))


@pytest.mark.parametrize("value", ["True", "False"])
@pytest.mark.parametrize("my_id", [MY_ID, str(MY_ID)])  # Fansly gives the account's id as text
def test_self_media_only_keeps_nothing_but_the_media_the_account_sent(only_mine, monkeypatch, value, my_id):
    monkeypatch.setattr(me_util, "get_id", lambda: my_id)
    monkeypatch.setenv("FILTER_SELF_MEDIA", value)
    posts = [message(1, MODEL_ID, [101, 102]), message(2, MY_ID, [201])]
    assert to_download(posts) == [201]


@pytest.fixture
def repeat_run(monkeypatch):
    """A creator scanned before, with nothing left to download as far as the
    database knows: an older one may not list the media the account sent."""
    options = SimpleNamespace(after=None, incremental_downloads=True, actions=["download"], self_media_only=False)
    monkeypatch.setattr(settings, "get_settings", lambda: options)
    monkeypatch.setattr(after_mod, "read_full_after_scan_check", lambda *a: False)

    def gives(value):
        async def read(*args, **kwargs):
            return value
        return read

    monkeypatch.setattr(messages_api, "get_messages_media", gives([{"media_id": 101}]))
    monkeypatch.setattr(messages_api, "get_deleted_messages_ids", gives([]))
    monkeypatch.setattr(messages_api.pending, "missing_rows", gives([]))
    monkeypatch.setattr(messages_api, "get_newest_message_date", gives(arrow.get("2024-08-01").float_timestamp))
    return options


def scan_start():
    return arrow.get(asyncio.run(messages_api.get_after(MODEL_ID, NAME))).format("YYYY-MM-DD")


def test_self_media_only_scans_the_older_messages_again(repeat_run):
    assert scan_start() == "2024-08-01"
    repeat_run.self_media_only = True
    assert after_mod.get_after_pre_checks(MODEL_ID, "Messages") == 0  # Fansly's scan asks this too
    assert scan_start() == "2000-01-01"


def test_a_chosen_start_date_wins_over_self_media_only(repeat_run):
    repeat_run.self_media_only = True
    repeat_run.after = arrow.get("2023-05-01")
    assert scan_start() == "2023-05-01"


def test_self_media_only_is_an_option():
    from ofscraper.utils.args.parse.commands.main import program

    def parse(*args):
        return program.main(args=list(args), standalone_mode=False, prog_name="OF-Scraper")[0]

    assert parse("--self-media-only")["self_media_only"] is True
    assert parse()["self_media_only"] is False
