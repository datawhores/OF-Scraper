"""The check table's controllers, driven with plain rows and no Textual app."""

from types import SimpleNamespace

import pytest

import ofscraper.classes.table.controllers.columns as columns
from ofscraper.classes.table.const import AMOUNT_PER_PAGE
from ofscraper.classes.table.controllers import filters, info
from ofscraper.classes.table.controllers.cart import (
    ELIGIBLE_CART_STATES,
    CartController,
    is_eligible_media,
)
from ofscraper.classes.table.controllers.pagination import Pager
from ofscraper.classes.table.controllers.sorting import (
    SortState,
    sort_media_rows,
    sort_post_rows,
)

ALL_STATES = sorted(ELIGIBLE_CART_STATES | {"[added]", "[downloading]"})


def _media(index, cart="[]", *, media_id=None, post_id=1, downloaded=False, unlocked=True, kind="normal"):
    return {
        "index": index,
        "media_id": index if media_id is None else media_id,
        "post_id": post_id,
        "username": "a_creator",
        "download_cart": cart,
        "downloaded": downloaded,
        "unlocked": unlocked,
        "download_type": kind,
    }


def _post(index, post_id, unlocked=True):
    return {"index": index, "post_id": post_id, "username": "A_Creator", "unlocked": unlocked}


def _cart(media, posts=()):
    posts = list(posts)
    return CartController(lambda: media, lambda: posts)


# --- cart: media rows ---


@pytest.mark.parametrize(
    "row,eligible",
    [
        (_media(1), True),
        (_media(1, unlocked=False), False),
        (_media(1, kind="unknown"), False),
    ],
)
def test_only_unlocked_media_of_a_known_type_is_eligible(row, eligible):
    assert is_eligible_media(row) is eligible


@pytest.mark.parametrize("state", ALL_STATES)
def test_add_moves_every_eligible_state_into_the_cart(state):
    rows = [_media(1, state), _media(2, state, unlocked=False)]
    assert _cart(rows).add(rows) is True
    expected = "[added]" if state in ELIGIBLE_CART_STATES else state
    assert [r["download_cart"] for r in rows] == [expected, state]


def test_add_with_no_rows_says_so():
    assert _cart([]).add([]) is False


def test_add_undownloaded_leaves_downloaded_rows_out():
    rows = [
        _media(1, "[downloaded]", downloaded=True),
        _media(2, "[failed]"),
        _media(3, "[skipped]"),
        _media(4, "[]", downloaded=True),
    ]
    _cart(rows).add_undownloaded(rows)
    assert [r["download_cart"] for r in rows] == ["[downloaded]", "[added]", "[added]", "[]"]


def test_add_unique_adds_each_media_id_once_and_skips_ids_in_the_cart():
    rows = [
        _media(1, "[downloading]", media_id=10),
        _media(2, media_id=10),
        _media(3, media_id=20),
        _media(4, media_id=20),
    ]
    assert _cart(rows).add_unique(rows[1:]) is True
    assert [r["download_cart"] for r in rows] == ["[downloading]", "[]", "[added]", "[]"]


def test_add_unique_with_nothing_eligible_says_so():
    rows = [_media(1, "[added]"), _media(2, unlocked=False)]
    assert _cart(rows).add_unique(rows) is False


def test_toggle_media_adds_removes_and_refuses_locked_rows():
    row, locked = _media(1), _media(2, unlocked=False)
    cart = _cart([row, locked])
    assert cart.toggle_media(row) is True and row["download_cart"] == "[added]"
    assert cart.toggle_media(row) is True and row["download_cart"] == "[]"
    assert cart.toggle_media(locked) is False and locked["download_cart"] == "[]"
    row["download_cart"] = "[downloading]"
    assert cart.toggle_media(row) is False and row["download_cart"] == "[downloading]"


def test_clear_only_takes_added_rows_out():
    rows = [_media(1, "[added]"), _media(2, "[downloading]"), _media(3, "[failed]")]
    _cart(rows).clear_all()
    assert [r["download_cart"] for r in rows] == ["[]", "[downloading]", "[failed]"]


def test_take_for_download_marks_and_returns_the_cart():
    rows = [_media(1, "[added]"), _media(2), _media(3, "[added]")]
    cart = _cart(rows)
    assert cart.counts() == (2, 0)
    assert cart.take_for_download() == [("1", rows[0]), ("3", rows[2])]
    assert cart.counts() == (0, 2)
    assert cart.cart_rows() == []


@pytest.mark.parametrize(
    "state,downloaded", [("[downloaded]", True), ("[skipped]", False), ("[failed]", False)]
)
def test_set_state_marks_only_a_download_as_downloaded(state, downloaded):
    row = _media(1, "[downloading]")
    assert _cart([row]).set_state("1", state) is downloaded
    assert row["download_cart"] == state and row["downloaded"] is downloaded


def test_set_state_of_an_unknown_key_changes_nothing():
    row = _media(1)
    assert _cart([row]).set_state("9", "[downloaded]") is None
    assert row["download_cart"] == "[]"


# --- cart: post rows ---


def test_sync_posts_works_out_each_post_from_its_media():
    media = [
        _media(1, "[added]", post_id=1),
        _media(2, post_id=1),
        _media(3, "[downloading]", post_id=2),
        _media(4, "[downloaded]", post_id=3, downloaded=True),
        _media(5, post_id=4),
        _media(6, post_id=5, unlocked=False),
    ]
    posts = [_post(n, n) for n in range(1, 6)] + [_post(6, 6, unlocked=False)]
    posts[2]["new_media"] = 1
    _cart(media, posts).sync_posts()
    assert posts[2]["new_media"] == 0
    assert [p["download_cart"] for p in posts] == [
        "[added (1/2)]",
        "[downloading]",
        "[downloaded]",
        "[]",
        "Not Unlocked",
        "Not Unlocked",
    ]


def test_post_media_is_matched_on_post_id_and_username_in_any_case():
    other = dict(_media(2, post_id=1), username="someone_else")
    media = [_media(1, post_id=1), other]
    posts = [_post(1, 1)]
    _cart(media, posts).toggle_post(posts[0])
    assert media[0]["download_cart"] == "[added]"
    assert other["download_cart"] == "[]"


def test_toggle_post_clears_a_post_with_any_media_in_the_cart():
    media = [_media(1, "[added]", post_id=1), _media(2, "[failed]", post_id=1)]
    posts = [_post(1, 1)]
    cart = _cart(media, posts)
    cart.toggle_post(posts[0])
    assert [m["download_cart"] for m in media] == ["[]", "[failed]"]
    assert posts[0]["download_cart"] == "[]"
    cart.toggle_post(posts[0])
    assert [m["download_cart"] for m in media] == ["[added]", "[added]"]
    assert posts[0]["download_cart"] == "[added (2/2)]"


@pytest.mark.parametrize("new_only,expected", [(False, "[added]"), (True, "[downloaded]")])
def test_add_posts_new_only_leaves_downloaded_media_out(new_only, expected):
    media = [_media(1, "[downloaded]", post_id=1, downloaded=True), _media(2, post_id=1)]
    posts = [_post(1, 1)]
    cart = _cart(media, posts)
    cart.add_posts(posts, new_only=new_only)
    assert [m["download_cart"] for m in media] == [expected, "[added]"]
    cart.clear_posts(posts)
    assert media[1]["download_cart"] == "[]"


# --- pagination ---


@pytest.mark.parametrize(
    "start,action,target,page,jumped",
    [
        (2, "first", None, 1, False),
        (2, "prev", None, 1, False),
        (1, "prev", None, 1, False),
        (2, "next", None, 3, False),
        (3, "next", None, 3, False),
        (1, "last", None, 3, False),
        (1, "go", "2", 2, True),
        (1, "go", "99", 3, True),
        (2, "go", "", 2, False),
        (2, "go", "x", 2, False),
    ],
)
def test_pager_moves_within_the_pages(start, action, target, page, jumped):
    pager = Pager()
    pager.page = start
    # 5 rows at 2 a page: 3 pages
    assert pager.move(action, 5, 2, target) is jumped
    assert pager.page == page


@pytest.mark.parametrize("page,expected", [(0, 1), (1, 1), (3, 2), (9, 2)])
def test_layout_keeps_the_page_between_1_and_the_last(page, expected):
    pager = Pager()
    pager.page = page
    assert pager.layout(3, 2) == (expected, 2, (expected - 1) * 2)
    assert pager.shown_per_page == 2


def test_page_rows_uses_the_size_last_drawn():
    pager = Pager()
    rows = list(range(AMOUNT_PER_PAGE + 1))
    assert pager.page_rows(rows) == rows[:AMOUNT_PER_PAGE]
    pager.layout(len(rows), 2)
    pager.page = 2
    assert pager.page_rows(rows) == [2, 3]


# --- sorting ---


def test_sort_state_flips_the_same_column_and_starts_a_new_one_ascending():
    state = SortState()
    state.toggle("price")
    assert (state.key, state.reverse) == ("price", False)
    state.toggle("price")
    assert (state.key, state.reverse) == ("price", True)
    state.toggle("length")
    assert (state.key, state.reverse) == ("length", False)


@pytest.mark.parametrize("reverse", [False, True])
def test_empty_values_sort_last_both_ways(reverse):
    rows = [{"price": p} for p in ("$5.00", "Unlocked", "Free", "$12.50")]
    sort_media_rows(rows, "price", reverse)
    order = ["Free", "$5.00", "$12.50"]
    assert [r["price"] for r in rows] == (order[::-1] if reverse else order) + ["Unlocked"]


def test_post_rows_sort_by_their_precomputed_value():
    rows = [
        {"post_id": 1, "_sort_total_cost": 5.0},
        {"post_id": 2, "_sort_total_cost": float("inf")},
        {"post_id": 3, "_sort_total_cost": 1.0},
    ]
    sort_post_rows(rows, "total_cost", False)
    assert [r["post_id"] for r in rows] == [3, 1, 2]


# --- columns ---


@pytest.fixture
def store(monkeypatch):
    saved = {}
    monkeypatch.setattr(
        columns,
        "cache",
        SimpleNamespace(
            get=lambda k, default=None: saved.get(k, default),
            set=lambda k, v: saved.__setitem__(k, v),
        ),
    )
    return saved


@pytest.fixture
def profile_cache(monkeypatch, tmp_path_factory):
    from ofscraper.managers.profile import ProfileManager
    from ofscraper.utils import settings
    from ofscraper.utils.args import globals as args_globals
    from ofscraper.utils.cache import cache
    from ofscraper.utils.config import config
    from ofscraper.utils.config import file as config_file

    tmp_path = tmp_path_factory.mktemp("columns")
    monkeypatch.setattr(
        config_file.common_paths, "get_config_path", lambda: tmp_path / "config.json"
    )
    config_file.make_config()
    monkeypatch.setattr(config, "config", None)
    monkeypatch.setattr(cache, "cache", None)
    monkeypatch.setattr(cache, "_cache_settings", None)
    monkeypatch.setattr(settings, "settings", {})
    args = settings.get_args(copy=True)
    args.profile = None
    monkeypatch.setattr(args_globals, "args", args)
    yield ProfileManager(), cache
    cache.close()


def test_profile_change_rebinds_column_preferences(profile_cache):
    profile, cache = profile_cache
    profile.switch_profile("first_profile")
    first = cache.common_paths.getcachepath()
    columns.ColumnPrefs().apply(["username"], [], save=True)
    profile.switch_profile("second_profile")
    assert cache.common_paths.getcachepath() != first
    second = columns.ColumnPrefs()
    second.load()
    assert second.media == columns.ColumnPrefs().media


def test_rename_default_profile_keeps_its_cache(profile_cache):
    profile, cache = profile_cache
    first = cache.common_paths.getcachepath()
    cache.set("saved", "before")
    profile.rename_profile(profile.active_profile, "renamed_profile")

    assert cache.common_paths.getcachepath() != first
    assert cache.get("saved") == "before"
    cache.set("saved", "after")
    assert cache.get("saved") == "after"
    assert not first.exists()


def test_delete_profile_closes_previous_cache_before_removal(profile_cache, monkeypatch):
    import shutil
    from unittest.mock import Mock

    profile, cache = profile_cache
    profile.switch_profile("first_profile")
    folder = cache.common_paths.getcachepath().parent
    cache.set("saved", "first", auto_close=False)
    close = Mock(wraps=cache.cache.close)
    monkeypatch.setattr(cache.cache, "close", close)
    profile.switch_profile("second_profile")

    # Windows cannot remove cache.db while the previous profile holds it open.
    remove = shutil.rmtree

    def remove_after_close(path):
        assert path == folder
        close.assert_called_once()
        assert cache.cache is None
        remove(path)

    monkeypatch.setattr(shutil, "rmtree", remove_after_close)
    profile.delete_profile("first_profile")
    assert not folder.exists()
    assert cache.get("saved") is None


def test_load_with_nothing_saved_hides_the_extra_columns(store):
    prefs = columns.ColumnPrefs()
    prefs.load()
    assert prefs.show_extra is False
    assert not columns.EXTRA_COLUMNS & set(prefs.media)


def test_toggle_preserves_saved_custom_columns(store):
    prefs = columns.ColumnPrefs()
    prefs.apply(["username"], [], save=True)
    prefs.apply(["text"], [])
    prefs.toggle_extra()
    loaded = columns.ColumnPrefs()
    loaded.load()
    assert loaded.show_extra
    assert "username" in loaded.media
    assert "text" not in loaded.media


def test_extra_columns_toggle_and_the_flag_is_saved(store):
    prefs = columns.ColumnPrefs()
    prefs.load()
    prefs.toggle_extra()
    assert columns.EXTRA_COLUMNS <= set(prefs.media)
    assert store[columns.EXTRA_COLUMNS_CACHE_KEY] is True
    prefs.toggle_extra()
    assert not columns.EXTRA_COLUMNS & set(prefs.media)


def test_saved_columns_load_with_the_pinned_ones_first(store):
    all_media = columns.get_col_names(show_extra=True)
    store[columns.MEDIA_COLS_CACHE_KEY] = ["text", *columns.EXTRA_COLUMNS]
    prefs = columns.ColumnPrefs()
    prefs.load()
    assert prefs.media[: len(columns.PINNED_COLUMNS)] == [
        c for c in columns.PINNED_COLUMNS if c in all_media
    ]
    assert "text" in prefs.media
    # the saved columns include the extras, so h hides them next
    assert prefs.show_extra is True


def test_apply_saves_only_when_asked_and_reset_forgets(store):
    prefs = columns.ColumnPrefs()
    prefs.apply(["text"], [], save=False)
    assert columns.MEDIA_COLS_CACHE_KEY not in store
    prefs.apply(["text"], [], save=True)
    assert "text" in store[columns.MEDIA_COLS_CACHE_KEY]
    prefs.reset()
    assert store[columns.MEDIA_COLS_CACHE_KEY] is None
    assert prefs.media == columns.normalize(
        [c for c in columns.get_col_names(show_extra=True) if c not in columns.EXTRA_COLUMNS],
        list(columns.get_col_names(show_extra=True)),
    )


# --- filters and info bars ---


def _query(nodes):
    def query_one(selector):
        if selector not in nodes:
            raise LookupError(selector)
        return nodes[selector]

    return query_one


def test_media_filters_apply_each_column_found():
    rows = [{"username": "a", "mediatype": "images"}, {"username": "b", "mediatype": "videos"}]
    only_b = SimpleNamespace(compare=lambda value: value == "b")
    assert filters.filter_media_rows(rows, _query({"#username": only_b})) == [rows[1]]
    # no filters found: the same list back
    assert filters.filter_media_rows(rows, _query({})) is rows


def test_post_min_new_media_filter():
    rows = [{"new_media": 0}, {"new_media": 3}]
    nodes = {"#post_min_new_media_input": SimpleNamespace(value="1")}
    assert filters.filter_post_rows(rows, _query(nodes)) == [rows[1]]


def test_post_minimum_strips_whitespace_and_rejects_non_decimal():
    minimum = SimpleNamespace(value=" 2 ")
    query = _query({"#post_min_new_media_input": minimum})
    rows = [{"new_media": 1}, {"new_media": 2}]
    assert filters.filter_post_rows(rows, query) == [rows[1]]
    minimum.value = "  "
    assert filters.filter_post_rows(rows, query) == rows
    minimum.value = "1.5"
    with pytest.raises(filters.InvalidFilter, match="whole number"):
        filters.filter_post_rows([], query)


def test_post_id_error_uses_the_field_name_once():
    def compare(value):
        raise ValueError("invalid")

    query = _query({"#post_post_id": SimpleNamespace(compare=compare)})
    with pytest.raises(filters.InvalidFilter, match="Check the post id filter"):
        filters.filter_post_rows([{"post_id": 1}], query)


def test_media_info_counts_and_flags_an_empty_filter():
    rows = [
        {"unlocked": True, "downloaded": True, "media_id": 1, "mediatype": "images"},
        {"unlocked": True, "downloaded": False, "media_id": 2, "mediatype": "videos"},
        {"unlocked": True, "downloaded": False, "media_id": 2, "mediatype": "videos"},
    ]
    db, view = info.media_info(rows, rows, 1, 50, "mediatype", True)
    assert "1 dl'd" in db and "2 missing" in db and "1 unique" in db
    assert "Media Type (Desc)" in view and "2 vids" in view
    _, empty = info.media_info(rows, [], 1, 50, None, False)
    assert "Number (Asc)" in empty and "All items filtered out" in empty
    _, unloaded = info.media_info([], [], 1, 50, None, False)
    assert "No items loaded" in unloaded


def test_cart_info_line():
    text = info.cart_info(2, 1)
    assert "2 queued" in text and "1 active" in text


@pytest.mark.parametrize("failure", ["false", "error"])
def test_toggle_reports_a_save_that_failed(monkeypatch, failure):
    def refuse(key, value):
        if failure == "error":
            raise OSError("cache is read-only")
        return False

    monkeypatch.setattr(
        columns, "cache", SimpleNamespace(get=lambda k, default=None: None, set=refuse)
    )
    prefs = columns.ColumnPrefs()
    prefs.load()
    assert prefs.toggle_extra() is False
    # the columns still change for this session
    assert prefs.show_extra and columns.EXTRA_COLUMNS <= set(prefs.media)


def test_toggle_reports_a_save_that_worked(store):
    prefs = columns.ColumnPrefs()
    prefs.load()
    assert prefs.toggle_extra() is True


def test_header_selected_uses_column_key_for_renamed_labels():
    from rich.text import Text
    import ofscraper.classes.table.app as table_app

    app = table_app.InputApp()
    sorted_keys = []
    app.update_table_sort = lambda key: sorted_keys.append(("media", key))
    app.update_search_info = lambda: None
    app.update_post_table_sort = lambda key: sorted_keys.append(("post", key))

    media_ev = SimpleNamespace(
        column_key=SimpleNamespace(value="mediatype"),
        label=Text("Media Type"),
        control=SimpleNamespace(id="media_table"),
    )
    post_ev = SimpleNamespace(
        column_key=SimpleNamespace(value="cost_per_vid_sec"),
        label=Text("$/Vid Sec ▼"),
        control=SimpleNamespace(id="post_table"),
    )
    app.on_data_table_header_selected(media_ev)
    app.on_data_table_header_selected(post_ev)
    assert sorted_keys == [("media", "mediatype"), ("post", "cost_per_vid_sec")]
