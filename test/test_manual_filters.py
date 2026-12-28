"""manual downloads only the media the filters named on its command line keep."""

from types import SimpleNamespace

import pytest

import ofscraper.commands.manual as manual
import ofscraper.main.open.load  # noqa: F401
import ofscraper.utils.args.accessors.read as read_args
import ofscraper.utils.args.globals as global_args
import ofscraper.utils.settings as settings


def item(kind, duration=None):
    return SimpleNamespace(mediatype=kind, duration=duration, id=f"{kind}{duration or ''}")


PICTURE, SHORT, LONG = item("Images"), item("Videos", 10), item("Videos", 300)


@pytest.fixture
def downloaded(monkeypatch):
    """Runs manual for one post with three media: the ids that are downloaded, and those written to the database."""
    seen = {}
    collection = SimpleNamespace(model_id=1, username="creator", posts=["post"], all_unique_media=[PICTURE, SHORT, LONG])
    monkeypatch.setattr(manual, "process_urls", lambda urls: {1: {"collection": collection}})
    for name in ("check_site_urls", "check_auth", "set_user_data", "make_changes_to_content_tables",
                 "after_download_action_script", "final_action"):
        monkeypatch.setattr(manual, name, lambda *a, **k: True)
    monkeypatch.setattr(manual.network, "check_cdm", lambda: None)
    monkeypatch.setattr(manual.operations, "table_init_create", lambda **k: None)
    monkeypatch.setattr(manual, "batch_mediainsert", lambda rows, **k: seen.update(saved=len(rows)))
    monkeypatch.setattr(manual.download, "download_process", lambda name, uid, media, posts: seen.update(
        ids=[m.id for m in media]))
    monkeypatch.setattr(manual.manager, "Manager", SimpleNamespace(
        current_model_manager=SimpleNamespace(mark_as_processed=lambda *a, **k: None),
        stats_manager=SimpleNamespace(update_and_print_stats=lambda *a, **k: None)))

    def run(*options, config=("Images", "Audios", "Videos"), lengths=(0, 0)):
        monkeypatch.setattr("sys.argv", ["ofscraper", "manual", "-u", "123", *options])
        monkeypatch.setattr(global_args, "args", None)
        args = read_args.retriveArgs()
        monkeypatch.setattr(settings, "get_args", lambda *a, **k: args)
        monkeypatch.setattr(settings, "get_settings", lambda *a, **k: SimpleNamespace(
            mediatypes=args.mediatypes or list(config), length_min=args.length_min or lengths[0],
            length_max=args.length_max or lengths[1]))
        manual._manual_download(["123"])
        assert seen["saved"] == 3  # the database still gets every media of the post
        return seen["ids"]

    return run


@pytest.mark.parametrize("options, expected", [
    ((), ["Images", "Videos10", "Videos300"]),
    (("-mt", "Videos"), ["Videos10", "Videos300"]),
    (("-mt", "images"), ["Images"]),
    (("-mt", "Videos", "--length-min", "60"), ["Videos300"]),
    (("--length-max", "60"), ["Images", "Videos10"]),
    (("-mt", "Audios"), []),
])
def test_only_what_the_options_keep_is_downloaded(downloaded, options, expected):
    assert downloaded(*options) == expected


def test_a_default_in_the_config_doesnt_hold_back_a_link(downloaded):
    assert downloaded(config=("Images",)) == ["Images", "Videos10", "Videos300"]


@pytest.mark.parametrize("lengths", [(60, 0), (0, 60)])
def test_a_length_in_the_config_doesnt_hold_back_a_link(downloaded, lengths):
    assert downloaded(lengths=lengths) == ["Images", "Videos10", "Videos300"]
    assert downloaded("-mt", "Videos", lengths=lengths) == ["Videos10", "Videos300"]


def test_manual_download_passes_posts_to_after_download_action_script(
    downloaded, monkeypatch
):
    recorded = []

    def record_action(username, media, posts=None, action=None):
        recorded.append((username, media, posts))

    monkeypatch.setattr(manual, "after_download_action_script", record_action)
    downloaded()
    assert len(recorded) == 1
    username, media, posts = recorded[0]
    assert username == "creator"
    assert [m.id for m in media] == ["Images", "Videos10", "Videos300"]
    assert posts == ["post"]
