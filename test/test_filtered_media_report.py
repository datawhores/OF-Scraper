"""Media the post filters leave out is reported once per creator, by setting."""

import contextlib
import logging
from types import SimpleNamespace

import httpx
import pytest

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.classes.of.posts as posts_
import ofscraper.data.api.profile as profile
import ofscraper.filters.media.filters as filters
import ofscraper.managers.manager as manager_
import ofscraper.utils.settings as settings
from ofscraper.classes.of.models import Model
from ofscraper.managers.postcollection import PostCollection
from ofscraper.utils import ads
from ofscraper.utils.args.main import AutoDotDict
from ofscraper.utils.args.parse.commands.main import program

MODEL_ID, USERNAME = 123, "a_creator"


def item(item_id, text, kinds=("photo",)):
    return {
        "id": item_id, "text": text, "price": 0, "isOpened": True,
        "postedAt": "2024-05-01T10:00:00+00:00", "createdAt": "2024-05-01T10:00:00+00:00",
        "media": [
            {"id": item_id * 10 + n, "type": kind, "canView": True,
             "createdAt": "2024-05-01T10:00:00+00:00",
             "files": {"full": {"url": f"https://cdn.example/{item_id}/{n}"}}}
            for n, kind in enumerate(kinds)
        ],
    }


@pytest.fixture
def run_with(monkeypatch):
    """Real settings from these command-line options; nothing downloaded yet."""

    def build(*options):
        params, _ = program.main(args=list(options), standalone_mode=False, prog_name="OF-Scraper")
        args = AutoDotDict(params)
        args.command = "OF-Scraper"
        monkeypatch.setattr(settings.read_args, "retriveArgs", lambda *a, **k: args)
        merged = settings.merged_settings()
        monkeypatch.setattr(settings, "get_settings", lambda *a, **k: merged)
        monkeypatch.setattr(filters, "downloaded_media_ids", lambda **k: set())
        # the account running the scraper, which made none of these posts
        monkeypatch.setattr(filters.me_util, "get_id", lambda: 999)
        return merged

    return build


def collect(items):
    collection = PostCollection(model_id=MODEL_ID, username=USERNAME)
    collection.add_posts(
        [posts_.Post(i, MODEL_ID, USERNAME, "Timeline") for i in items], actions=["download"]
    )
    return collection


def skip_lines(caplog):
    return [r.getMessage() for r in caplog.records if "media left out" in r.getMessage()]


AGAIN = (
    " (Force All / --force-all downloads them again,"
    " Verify Library resets missing files, or manual --url for one post)"
)


OTHER = '<p>Say hi!<br /><a href="https://onlyfans.com/{0}/c88">https://onlyfans.com/{0}/c88</a></p>'


def message(item_id, text, price=0, files=1, date="2024-05-01T10:00:00+00:00"):
    return {**item(item_id, text, ("photo",) * files), "price": price, "createdAt": date, "postedAt": None}


def kept_messages(messages, responsetype="Messages"):
    collection = PostCollection(model_id=MODEL_ID, username=USERNAME)
    collection.add_posts([posts_.Post(m, MODEL_ID, USERNAME, responsetype) for m in messages], actions=["download"])
    return {m.post_id for m in collection.get_media_to_download()}


@pytest.fixture
def subscription(monkeypatch):
    """The creator as the subscription list has them."""

    def build(**data):
        model = Model({"id": MODEL_ID, "username": USERNAME, "subscribedByData": {"status": None, **data}})
        manager = SimpleNamespace(current_model_manager=SimpleNamespace(get_model={USERNAME: model}.get))
        monkeypatch.setattr(manager_, "Manager", manager)

    return build


def test_block_ads_leaves_out_free_messages_that_send_you_to_another_creator(run_with, profile_page):
    run_with("--block-ads")
    profile_page()
    messages = [
        message(1, OTHER.format("another_creator")),
        message(2, 'Go say hi to <a href="/another.one">@another.one</a>', files=3),
        message(3, "https://onlyfans.com/123/another_creator"),
        # ordinary messages: a paid collaboration, a big free set, the creator's own page, no page at all
        message(4, "New video with @another_creator", price=12),
        message(5, "Our whole weekend, with @another_creator", files=4),
        message(6, OTHER.format("A_Creator")),
        message(7, '<a href="https://onlyfans.com/a_creator/c1">https://onlyfans.com/a_crea...</a>'),
        message(8, "write to me@example.com or see https://onlyfans.com/my/chats and https://onlyfans.com/123456"),
        message(9, None),
    ]
    assert kept_messages(messages) == {4, 5, 6, 7, 8, 9}
    # a timeline post that tags someone is often a collaboration
    assert kept_messages(messages, "Timeline") == set(range(1, 10))


def test_other_creators_messages_stay_without_block_ads(run_with):
    run_with()
    assert kept_messages([message(1, OTHER.format("another_creator"))]) == {1}


def test_block_ads_keeps_free_messages_sent_after_the_subscription_ended(run_with, subscription):
    # a creator may still write to a fan whose subscription ended
    run_with("--block-ads")
    subscription(expiredAt="2024-05-02T00:00:00+00:00")
    later = "2024-05-03T10:00:00+00:00"
    assert kept_messages([message(1, "while subscribed"), message(2, "miss me?", date=later)]) == {1, 2}


def test_block_ads_leaves_out_free_messages_that_advertise_another_creator_without_a_name(run_with, profile_page):
    run_with("--block-ads")
    asked = profile_page(website=None)
    messages = [
        message(1, "her VIP is FREE for 24 hours"),
        message(2, "my college bestie just started an OF!!"),
        message(3, "Go say hi to my roommate, link in my bio"),
        message(4, "first to sub to <b>her new page</b> gets a surprise"),
        message(5, "the next 20 subs get a custom"),
        message(10, "DM her for a surprise"),
        message(11, "check out<br />her, you won't regret it"),
        # ordinary messages, and an ad with a price or a big set
        message(6, "do you like my new dress?"),
        message(7, "she made me finish on the first page of my book"),
        message(8, "her VIP is FREE for 24 hours", price=5),
        message(9, "her VIP is FREE for 24 hours", files=4),
    ]
    assert kept_messages(messages) == {6, 7, 8, 9}
    # judged as posts naming someone are
    assert kept_messages(messages, "Timeline") == set(range(1, 12))
    assert kept_messages(lasting(messages, "2024-05-02T09:00:00+00:00"), "Timeline") == {6, 7, 8, 9}
    # the lasting posts asked once whether the creator is in an ad network
    assert len(asked) == 1


@pytest.mark.parametrize("text", [
    # free vip promos and third-person "never make an OF" promo bait
    "free vip for the next 24h", "FREE VIP link below",
    "she said she'd never make an OF but here she is😭👇",
    "She said she’d never make an OnlyFans but here she is",
    "She swore she would never start an OF",
    "Never thought she'd make an OF!!",
    "She finally made an OnlyFans 😭👇",
    # tip-to-win bundle promo games
    "Tip $10 and pick a part of my body you would cum on and win a super sexy bundle!",
    "Or tip $20 if you could cum all over me and win an extra large special bundle with all!",
    "Video cock rates available!",
    "DM me for a cock rate",
    "If you unlock any video above bundle, I will send you a naughty video for FREE",
    "customs reviews ❤️",
    "ANAL MESSY MENU REVIEWS 🤭🍩😳",
])
def test_block_ads_judges_promo_wording_only_on_free_posts_with_a_few_files(run_with, profile_page, text):
    run_with("--block-ads")
    profile_page(website=None)
    # a creator selling their own content may say the same: "unlock it and get a bonus for free"
    messages = [message(1, text), message(2, text, files=3), message(3, text, price=12), message(4, text, files=4)]
    assert kept_messages(messages) == {3, 4}
    assert kept_messages(messages, "Timeline") == {3, 4}
    # a purchase may come without its price
    assert kept_messages(messages, "Paid") == {1, 2, 3, 4}


def promoter_posts():
    return [message(i, text) for i, text in enumerate(
        ("FREE rate when you sub", "BRAND NEW to OF", "she loves her fans", "free access tonight", "sub to me"), 1)]


@pytest.mark.parametrize("area", ["Messages", "Timeline"])
def test_block_ads_leaves_out_promoter_wording_only_from_an_ad_network_account(run_with, profile_page, area):
    run_with("--block-ads")
    profile_page(website="https://onlymybesties.com")
    assert kept_messages(promoter_posts(), area) == {5}
    # any creator may write this about their own page
    profile_page(website=None)
    assert kept_messages(promoter_posts(), area) == {1, 2, 3, 4, 5}
    assert kept_messages(lasting(promoter_posts(), "2024-05-02T09:00:00+00:00"), area) == {1, 2, 3, 4, 5}


@pytest.fixture
def profile_page(monkeypatch):
    """What OnlyFans answers when asked for the creator's profile; gives the list of requests."""
    asked = []

    def build(status=200, others=None, **fields):
        class Session:
            def requests(self, url):
                asked.append(url)
                if status >= 500:
                    raise httpx.ConnectError(f"HTTP {status}")
                name = url.rsplit("/", 1)[1]
                data = {"id": MODEL_ID, "username": USERNAME, **fields}
                if others is not None and name != str(MODEL_ID):
                    data = {"username": name, "website": others.get(name)}
                return contextlib.nullcontext(SimpleNamespace(status=status, json=lambda: data))

        session = SimpleNamespace(get_ofsession=lambda: contextlib.nullcontext(Session()))
        monkeypatch.setattr(manager_, "Manager", SimpleNamespace(session=session))
        # added to loggers when the app starts
        for name in ("trace", "traceback_"):
            monkeypatch.setattr(profile.log, name, lambda *a: None, raising=False)
        saved = {}
        monkeypatch.setattr(profile.cache, "get", lambda key, default=None: saved.get(key, default))
        monkeypatch.setattr(profile.cache, "set", lambda key, value, *a, **k: saved.update({key: value}))
        forget()
        return asked

    def forget():
        profile._todays_profile.cache_clear()
        profile._advertised.clear()

    yield build
    forget()


def promoting_posts():
    return [
        message(1, "Cutie @another_creator finally made an OF"),
        message(2, OTHER.format("another_creator"), files=3),
        # the creator's own: no one else named, a price, a big set
        message(3, "sweeter than sugar"),
        message(4, "with @another_creator", price=5),
        message(5, "our weekend, with @another_creator", files=4),
    ]


@pytest.mark.parametrize("fields", [
    {"website": "https://OnlyMyBesties.com"},
    {"website": None, "about": '<a href="/away?url=https%3A%2F%2Fwww.onlymybesties.com%2Fx">more</a>'},
    {"website": "https://findmybesties.com/"},
    {"website": "https://knowmybesties.com"},
    {"website": "https://meetmybesties.com"},
    {"website": "https://seemybesties.com"},
    {"website": "https://collegebesties.com"},
    {"website": "https://collegeclubb.com/"},
    {"website": "https://myfriendss.com"},
    {"website": "https://meetmygirls.com"},
    {"website": "https://findmybabes.com"},
])
@pytest.mark.parametrize("area", ["Timeline", "Archived", "Pinned", "Streams"])
def test_block_ads_leaves_out_posts_naming_others_when_the_profile_links_to_an_ad_network(
    run_with, profile_page, fields, area
):
    run_with("--block-ads")
    asked = profile_page(**fields)
    assert kept_messages(promoting_posts(), area) == {3, 4, 5}
    # one lookup, however many posts name someone
    assert len(asked) == 1


@pytest.mark.parametrize("answer", [
    {"website": "https://notonlymybesties.com", "about": "see onlymybesties.community"},
    {"website": "https://mybesties.com", "about": "see dontfindmybesties.com"},
    {"website": None, "about": None}, {"status": 404}, {"status": 500},
])
def test_block_ads_keeps_posts_naming_others_from_any_other_account(run_with, profile_page, answer):
    run_with("--block-ads")
    asked = profile_page(**answer)
    assert kept_messages(promoting_posts(), "Timeline") == {1, 2, 3, 4, 5}
    # a profile that can't be read isn't asked for again for every post
    assert len(asked) == 1


def advertising(*names):
    return [message(i, f"say hi to @{name}") for i, name in enumerate(names, 1)] + [message(50, "sweeter than sugar")]


SITE = "https://our-girls.example"


@pytest.mark.parametrize("own, others, ads_found", [
    # two of those advertised link to the creator's own site
    ({"website": SITE}, {"bee": "https://www.our-girls.example/bee", "cat": None, "dot": SITE}, True),
    ({"website": None, "about": f'<a href="{SITE}">more</a>'}, {"bee": SITE, "cat": SITE}, True),
    # only one does, or none
    ({"website": SITE}, {"bee": SITE, "cat": "https://cat.example", "dot": None}, False),
    # sites that anyone may link to
    ({"website": "https://www.instagram.com/a"}, dict.fromkeys(("bee", "cat"), "https://instagram.com/b"), False),
    ({"website": "https://linktr.ee/a"}, dict.fromkeys(("bee", "cat"), "https://linktr.ee/b"), False),
    ({"website": "https://www.amazon.co.uk/a"}, dict.fromkeys(("bee", "cat"), "https://amazon.co.uk/b"), False),
    ({"website": None}, {"bee": SITE, "cat": SITE}, False),
])
def test_block_ads_finds_an_unknown_network_by_the_site_its_accounts_share(
    run_with, profile_page, own, others, ads_found
):
    run_with("--block-ads")
    asked = profile_page(others=others, **own)
    everything = set(range(1, len(others) + 1)) | {50}
    assert kept_messages(advertising(*others), "Timeline") == ({50} if ads_found else everything)
    assert len(asked) == len(set(asked))


def test_only_a_few_of_those_advertised_are_looked_up(run_with, profile_page):
    run_with("--block-ads")
    names = [f"girl{i}" for i in range(20)]
    asked = profile_page(website=SITE, others={})
    kept_messages(advertising(*names), "Timeline")
    assert len(asked) == 1 + ads.NETWORK_LOOKUPS


def test_names_in_messages_help_to_judge_the_posts(run_with, profile_page):
    run_with("--block-ads")
    profile_page(website=SITE, others={"bee": SITE, "cat": SITE})
    collection = PostCollection(model_id=MODEL_ID, username=USERNAME)
    for i, (text, area) in enumerate((("with @bee", "Timeline"), ("meet @cat", "Messages")), 1):
        collection.add_posts([posts_.Post(message(i, text), MODEL_ID, USERNAME, area)], actions=["download"])
    assert not collection.get_media_to_download()


def lasting(messages, expires, key="expiredAt"):
    return [{**m, key: expires} for m in messages]


@pytest.mark.parametrize("area", ["Timeline", "Archived", "Pinned", "Streams"])
@pytest.mark.parametrize("key", ["expiredAt", "expiresAt"])
def test_block_ads_leaves_out_posts_naming_others_that_disappear_within_a_day(run_with, profile_page, area, key):
    asked = profile_page(website=None)
    posts = lasting(promoting_posts(), "2024-05-02T10:00:00+00:00", key)
    run_with()
    assert kept_messages(posts, area) == {1, 2, 3, 4, 5}
    run_with("--block-ads")
    assert kept_messages(posts, area) == {3, 4, 5}
    # no need to look at the profile
    assert not asked


@pytest.mark.parametrize("expires", ["2024-05-04T10:00:00+00:00", None, "soon"])
def test_block_ads_keeps_posts_naming_others_that_stay_longer(run_with, profile_page, expires):
    run_with("--block-ads")
    profile_page(website=None)
    assert kept_messages(lasting(promoting_posts(), expires), "Timeline") == {1, 2, 3, 4, 5}


def test_the_profile_is_only_read_when_a_post_names_someone(run_with, profile_page):
    asked = profile_page(website="https://onlymybesties.com")
    run_with()
    assert kept_messages(promoting_posts(), "Timeline") == {1, 2, 3, 4, 5}
    run_with("--block-ads")
    assert kept_messages([message(3, "sweeter than sugar")], "Timeline") == {3}
    # stories and purchases are never judged by it
    assert kept_messages(promoting_posts(), "Stories") == {1, 2, 3, 4, 5}
    assert kept_messages(promoting_posts(), "Paid") == {1, 2, 3, 4, 5}
    assert not asked


def test_fansly_profiles_are_not_asked_about_the_ad_network(run_with, profile_page, monkeypatch):
    run_with("--block-ads")
    asked = profile_page(website="https://onlymybesties.com")
    monkeypatch.setattr(profile.sites, "is_fansly", lambda: True)
    assert kept_messages(promoting_posts(), "Timeline") == {1, 2, 3, 4, 5}
    assert not asked


def test_a_post_id_given_as_text_or_number_is_one_post(run_with):
    run_with("--text", "--force-all")
    numeric = posts_.Post(item(8, "numeric"), MODEL_ID, USERNAME, "Timeline")
    text = posts_.Post(item(8, "text"), MODEL_ID, USERNAME, "Timeline")
    text.post["id"] = "8"
    collection = PostCollection(MODEL_ID, USERNAME)
    collection.add_post(numeric, actions=["download"])
    collection.add_post(text, actions=["download"])
    assert len(collection.posts) == 1


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("overwrite", [False, True])
@pytest.mark.parametrize("other_area", ["Messages", "Stories", "Profile"])
def test_same_id_in_different_areas_keeps_independent_actions(
    run_with, reverse, other_area, overwrite
):
    opts = run_with("--text", "--force-all")
    opts.actions = ["like", "download"]
    post = posts_.Post(item(8, "post"), MODEL_ID, USERNAME, "Timeline")
    other = posts_.Post(item(8, "other"), MODEL_ID, USERNAME, other_area)
    other.post["media"][0]["id"] = 81
    collection = PostCollection(MODEL_ID, USERNAME)
    for candidate in ([other, post] if reverse else [post, other]):
        actions = ["download", "text"]
        if candidate is post:
            actions.append("like")
        collection.add_post(candidate, actions=actions, overwrite=overwrite)

    assert sorted(m.id for m in collection.get_media_to_download()) == [80, 81]
    assert collection.find_media_item(80).post is post
    assert collection.find_media_item(81).post is other
    assert collection.get_posts_to_like() == [post]
    assert {p.text for p in collection.get_posts_for_text_download()} == {"post", "other"}


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("area, kind", [("Timeline", "post"), ("Messages", "message")])
@pytest.mark.parametrize("locked", [False, True])
def test_real_copies_keep_the_viewable_media_and_both_actions(
    run_with, reverse, area, kind, locked
):
    opts = run_with("--text", "--force-all")
    opts.actions = ["like", "download"]
    original = posts_.Post(item(8, "original"), MODEL_ID, USERNAME, area)
    original.post["isOpened"] = not locked
    original.post["media"][0]["canView"] = not locked
    purchase = posts_.Post(item(8, "purchase"), MODEL_ID, USERNAME, "Paid")
    purchase.post["responseType"] = kind
    collection = PostCollection(MODEL_ID, USERNAME)
    for candidate in ([purchase, original] if reverse else [original, purchase]):
        actions = ["download"] if candidate is purchase else ["text", "metadata", "like"]
        collection.add_post(candidate, actions=actions)

    expected = purchase if locked else original
    assert collection.posts == [expected]
    assert [m.post for m in collection.get_media_to_download()] == [expected]
    assert [m.post for m in collection.get_media_for_metadata()] == [expected]
    assert collection.get_posts_for_text_download() == [expected]
    assert collection.get_posts_to_like() == ([original] if area == "Timeline" and not locked else [])
    assert not filters.is_purchased_copy(expected.all_media[0])


def test_media_left_out_by_block_ads_is_reported(run_with, caplog):
    run_with("--block-ads")
    collection = collect([
        item(1, "new set"),
        item(2, "huge giveaway", kinds=("photo", "video")),
        item(3, "#ad go follow her"),
    ])
    with caplog.at_level(logging.INFO):
        media = collection.get_media_to_download()
    assert [m.id for m in media] == [10]
    assert skip_lines(caplog) == [
        "[a_creator] 3 media left out: 3 by block_ads"
    ]


def test_ads_and_your_own_words_are_counted_apart_and_the_ads_are_listed_for_checking(run_with, caplog):
    run_with("--block-ads", "--neg-filter", "boring")
    collection = collect([item(1, "a boring giveaway"), item(2, "huge giveaway", kinds=("photo", "video")), item(3, "new")])
    with caplog.at_level(logging.DEBUG):
        assert [m.id for m in collection.get_media_to_download()] == [30]
    assert skip_lines(caplog) == ["[a_creator] 3 media left out: 1 by --neg-filter, 2 by block_ads"]
    listed = [r for r in caplog.records if "posts left out by block_ads" in r.getMessage()]
    assert [(r.levelname, r.getMessage()) for r in listed] == [
        ("DEBUG", "[a_creator] posts left out by block_ads: Timeline 2")
    ]


def test_each_setting_is_named_with_its_own_count(run_with, caplog):
    run_with("--mediatype", "Images", "--filter", "keep")
    collection = collect([
        item(1, "keep this", kinds=("photo", "video")),  # the video: --mediatype
        item(2, "not this"),  # --filter
        item(3, "keep too"),
    ])
    with caplog.at_level(logging.INFO):
        media = collection.get_media_to_download()
    assert sorted(m.id for m in media) == [10, 30]
    assert skip_lines(caplog) == [
        "[a_creator] 2 media left out: "
        "1 by --media-type or download_options.filter, 1 by --filter"
    ]


def test_with_self_media_only_the_creators_media_isnt_counted(run_with, monkeypatch, caplog):
    run_with("--self-media-only", "--mediatype", "Images")
    monkeypatch.setattr(filters.me_util, "get_id", lambda: 999)
    collection = PostCollection(model_id=MODEL_ID, username=USERNAME)
    creators = {**message(1, "from the creator"), "fromUser": {"id": MODEL_ID}}
    mine = {**message(2, "from me", files=2), "fromUser": {"id": 999}}
    creators["media"][0]["type"] = mine["media"][0]["type"] = "video"
    collection.add_posts([posts_.Post(m, MODEL_ID, USERNAME, "Messages") for m in (creators, mine)], actions=["download"])
    with caplog.at_level(logging.INFO):
        assert [m.id for m in collection.get_media_to_download()] == [21]
    assert skip_lines(caplog) == ["[a_creator] 1 media left out: 1 by --media-type or download_options.filter"]


def test_nothing_is_reported_when_nothing_is_left_out(run_with, caplog):
    run_with()
    with caplog.at_level(logging.INFO):
        assert len(collect([item(1, "a"), item(2, "b")]).get_media_to_download()) == 2
    assert skip_lines(caplog) == []


def test_the_report_counts_each_media_once(run_with, caplog):
    run_with("--block-ads")
    collection = collect([item(1, "#ad"), item(2, "fine")])
    with caplog.at_level(logging.INFO):
        collection.get_media_to_download()
        collection.get_media_to_download()  # e.g. the ordered Fansly path asks again
        collection.log_left_out()
    assert skip_lines(caplog) == [
        "[a_creator] 1 media left out: 1 by block_ads"
    ]


def test_media_left_out_as_already_downloaded_is_counted(run_with, monkeypatch, caplog):
    run_with("--block-ads")
    # the database says the first post's photo is downloaded
    monkeypatch.setattr(filters, "downloaded_media_ids", lambda **k: {10})
    collection = collect([item(1, "new set"), item(2, "#ad"), item(3, "more")])
    with caplog.at_level(logging.INFO):
        media = collection.get_media_to_download()
    assert [m.id for m in media] == [30]
    assert skip_lines(caplog) == [
        "[a_creator] 2 media left out: 1 already downloaded, 1 by block_ads"
        + AGAIN
    ]


def test_already_downloaded_alone_is_reported(run_with, monkeypatch, caplog):
    run_with()
    monkeypatch.setattr(filters, "downloaded_media_ids", lambda **k: {10, 20})
    with caplog.at_level(logging.INFO):
        assert collect([item(1, "a"), item(2, "b")]).get_media_to_download() == []
    assert skip_lines(caplog) == ["[a_creator] 2 media left out: 2 already downloaded" + AGAIN]


def test_force_all_leaves_nothing_out_as_downloaded(run_with, monkeypatch, caplog):
    run_with("--force-all")
    # --force-all: downloaded_media_ids skips the database
    monkeypatch.setattr(filters, "downloaded_media_ids", lambda **k: None)
    with caplog.at_level(logging.INFO):
        assert len(collect([item(1, "a")]).get_media_to_download()) == 1
    assert skip_lines(caplog) == []


def test_metadata_run_hint_says_force_all_checks_them_again(run_with, monkeypatch, caplog):
    merged = run_with()
    merged.command = "metadata"  # the metadata command downloads nothing
    monkeypatch.setattr(filters, "downloaded_media_ids", lambda **k: {10})
    collection = PostCollection(model_id=MODEL_ID, username=USERNAME)
    collection.add_posts(
        [posts_.Post(i, MODEL_ID, USERNAME, "Timeline") for i in [item(1, "a"), item(2, "b")]],
        actions=["metadata"],
    )
    with caplog.at_level(logging.INFO):
        assert [m.id for m in collection.get_media_for_processing()] == [20]
    assert skip_lines(caplog) == [
        "[a_creator] 1 media left out: 1 already downloaded"
        " (Force All / --force-all updates their metadata too)"
    ]


@pytest.mark.parametrize("action", ["like", "unlike"])
@pytest.mark.parametrize("selection, expected", [
    (["--post-id", "2"], [2]),
    (["--after", "2024-05-02", "--before", "2024-05-03"], [2, 3]),
    (["--post-id", "1", "--after", "2024-05-02"], []),
])
def test_pinned_actions_respect_post_scope(run_with, action, selection, expected):
    opts = run_with("--text", *selection)
    opts.actions = [action, "download"]
    collection = PostCollection(model_id=MODEL_ID, username=USERNAME)
    for i in (1, 2, 3, 4):
        row = item(i, "caption")
        row.update(postedAt=f"2024-05-0{i}T00:00:00Z", isFavorite=action == "unlike")
        collection.add_post(
            posts_.Post(row, MODEL_ID, USERNAME, "Pinned"), actions=["like", "text"]
        )
    assert sorted(p.id for p in collection.get_posts_to_like()) == expected
    assert sorted(p.id for p in collection.get_posts_for_text_download()) == expected
