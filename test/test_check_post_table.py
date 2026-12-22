import asyncio
import queue
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from textual.coordinate import Coordinate
from textual.widgets import ContentSwitcher, Input

import ofscraper.classes.table.app as table_app
import ofscraper.classes.table.controllers.columns as columns
from ofscraper.classes.table.controllers.sorting import sort_post_rows
import ofscraper.classes.table.utils.post_metrics as post_metrics


class _Settings(SimpleNamespace):
    def __getattr__(self, name):
        return None


def _media_obj(mid, pid, mtype, duration=None, canview=None):
    return SimpleNamespace(
        id=mid,
        post_id=pid,
        mediatype=mtype,
        numeric_duration=duration,
        duration=duration,
        canview=canview,
    )


def _post_obj(pid, price, opened, items, date="2024-05-01 12:00:00", text="bundle"):
    # unless a test says otherwise, an item can be viewed when its post is
    # bought or free, as OnlyFans reports it for a current subscription
    for m in items:
        if m.canview is None:
            m.canview = bool(opened) or price == 0
    return SimpleNamespace(
        id=pid,
        price=price,
        opened=opened,
        all_media=items,
        responsetype="timeline",
        formatted_date=date,
        db_sanitized_text=text,
    )


def test_build_post_centric_rows_all_vs_new_metrics(monkeypatch):
    # Media 1 is already downloaded in DB; Media 2 is in a free unlocked post
    monkeypatch.setattr(
        post_metrics,
        "get_media_ids_downloaded_model_sync",
        lambda **k: {1},
    )

    free_post = _post_obj(
        10,
        price=0,
        opened=1,
        items=[_media_obj(2, 10, "images")],
        text="free teaser",
    )
    # Mixed locked bundle: $20 for 2 photos (one is media 2 dupe) + 2 videos (60s dupe media 1 + 40s new media 3)
    bundle_post = _post_obj(
        20,
        price=20.0,
        opened=0,
        items=[
            _media_obj(1, 20, "videos", "0:01:00"),
            _media_obj(2, 20, "images"),
            _media_obj(3, 20, "videos", "0:00:40"),
            _media_obj(4, 20, "images"),
        ],
        text="mixed bundle",
    )
    # Re-send bundle where all media are already downloaded/free
    dupe_post = _post_obj(
        30,
        price=15.0,
        opened=0,
        items=[_media_obj(1, 30, "videos", "0:01:00"), _media_obj(2, 30, "images")],
        text="all dupes",
    )

    rows = post_metrics.build_post_centric_rows(
        [free_post, bundle_post, dupe_post], username="creator_a", model_id=99
    )
    assert len(rows) == 3

    # Photo-only free post
    r0 = rows[0]
    assert r0["video_length"] == "0:00:00"
    assert r0["new_video_length"] == "0:00:00"
    assert r0["cost_per_vid_sec"] == "N/A"
    assert r0["new_cost_per_vid_sec"] == "N/A"
    assert r0["cost_per_photo"] == "$0.00"
    assert r0["new_cost_per_photo"] == "Free"

    # Mixed $20 bundle: All = 4 media (2 photos, 100s video); New = 2 media (1 photo, 40s video)
    r1 = rows[1]
    assert (r1["total_media"], r1["new_media"]) == (4, 2)
    assert (r1["photos"], r1["new_photos"]) == (2, 1)
    assert (r1["videos"], r1["new_videos"]) == (2, 1)
    assert (r1["video_length"], r1["new_video_length"]) == ("0:01:40", "0:00:40")
    assert (r1["cost_per_vid_sec"], r1["new_cost_per_vid_sec"]) == ("$0.20/s", "$0.50/s")
    assert (r1["cost_per_photo"], r1["new_cost_per_photo"]) == ("$10.00", "$20.00")
    assert (r1["cost_per_media"], r1["new_cost_per_media"]) == ("$5.00", "$10.00")

    # All-dupes $15 bundle
    r2 = rows[2]
    assert r2["new_media"] == 0
    assert r2["new_video_length"] == "0:00:00"
    assert r2["new_cost_per_vid_sec"] == "All Dupes"
    assert r2["new_cost_per_photo"] == "All Dupes"
    assert r2["new_cost_per_media"] == "All Dupes"


@pytest.fixture
def stub_env(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(
        table_app.settings,
        "get_settings",
        lambda *a, **k: _Settings(db_sort="number", desc=False),
    )
    monkeypatch.setattr(
        table_app.settings,
        "get_args",
        lambda *a, **k: SimpleNamespace(text=False, text_only=False),
    )
    monkeypatch.setattr(table_app.settings, "update_args", lambda *a, **k: None)
    monkeypatch.setattr(table_app, "row_queue", queue.Queue())


def _media_row(index, post_id, media_id, unlocked=True):
    return {
        "index": index,
        "number": index,
        "download_cart": "[]" if unlocked else "Not Unlocked",
        "username": "creator_a",
        "downloaded": False,
        "unlocked": unlocked,
        "download_type": "normal",
        "other_posts_with_media": [],
        "post_media_count": 2,
        "mediatype": "Videos",
        "post_date": "2024-05-01",
        "media": 2,
        "length": "0:01:00",
        "responsetype": "Timeline",
        "price": "Free",
        "post_id": post_id,
        "media_id": media_id,
        "text": f"post {post_id}",
    }


def test_post_table_cart_sync_filters_and_inspect(stub_env, monkeypatch):
    monkeypatch.setattr(
        post_metrics, "get_media_ids_downloaded_model_sync", lambda **k: set()
    )
    p1 = _post_obj(101, 0, 1, [_media_obj(1, 101, "videos", "0:01:00"), _media_obj(2, 101, "images")], text="unlocked bundle")
    p2 = _post_obj(102, 10, 0, [_media_obj(3, 102, "videos", "0:02:00")], text="locked ppv")
    p_rows = post_metrics.build_post_centric_rows([p1, p2], "creator_a", 1)
    m_rows = [
        _media_row(1, 101, 1, unlocked=True),
        _media_row(2, 101, 2, unlocked=True),
        _media_row(3, 102, 3, unlocked=False),
    ]

    async def drive():
        app = table_app.InputApp()
        app.table_data = m_rows
        app.post_data = p_rows
        async with app.run_test(size=(250, 60)) as pilot:
            await pilot.pause()
            # Switch to PostTable tab
            await pilot.click("#post_tab")
            await pilot.pause()
            assert app.query_one(ContentSwitcher).current == "post_table_page"
            assert app.post_table.row_count == 2

            # Toggle unlocked post 101 into cart via Enter on Number cell
            app.post_table.focus()
            app.post_table.cursor_coordinate = Coordinate(0, 0)
            await pilot.press("enter")
            await pilot.pause()
            assert [r["download_cart"] for r in m_rows] == ["[added]", "[added]", "Not Unlocked"]
            assert p_rows[0]["download_cart"] == "[added (2/2)]"

            # Locked post 102 cannot be added
            app.post_table.cursor_coordinate = Coordinate(1, 0)
            await pilot.press("enter")
            await pilot.pause()
            assert m_rows[2]["download_cart"] == "Not Unlocked"

            # Post-only sidebar filter: filter to unlocked only
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert app.query_one("#post_options_sidebar").has_class("-show")
            app.query_one("#post_unlocked").select_true()
            await pilot.click("#post_filter")
            await pilot.pause()
            assert len(app._filtered_post_rows) == 1
            assert app._filtered_post_rows[0]["post_id"] == 101

            # Press f to inspect post 101 media in MediaTable
            app.post_table.focus()
            app.post_table.cursor_coordinate = Coordinate(0, 0)
            await pilot.press("f")
            await pilot.pause()
            assert app.query_one(ContentSwitcher).current == "media_table_page"
            assert app.query_one("#post_id_input", Input).value == "101"
            assert [r["post_id"] for r in app._filtered_rows] == [101, 101]

    asyncio.run(drive())


def _posts_app(monkeypatch, count):
    monkeypatch.setattr(post_metrics, "get_media_ids_downloaded_model_sync", lambda **kw: set())
    app = table_app.InputApp()
    posts = [
        _post_obj(n, 0, 1, [_media_obj(n, n, "images")])
        for n in range(1, count + 1)
    ]
    app.post_data = post_metrics.build_post_centric_rows(posts, "creator_a", 1)
    app.table_data = [_media_row(n, n, n) for n in range(1, count + 1)]
    app.table_data[0]["download_cart"] = "[downloading]"
    return app


def test_worker_updates_posts_on_the_ui_thread_and_locks_sorting(stub_env, monkeypatch):
    async def drive():
        app = _posts_app(monkeypatch, 2)
        async with app.run_test(size=(200, 40)) as pilot:
            await pilot.click("#post_tab")
            await pilot.pause()
            calls = []

            def track(name):
                original = getattr(app, name)

                def wrapped():
                    calls.append((name, threading.get_ident(), table_app.mutex.locked()))
                    return original()

                monkeypatch.setattr(app, name, wrapped)

            for method in ("sync_post_cart_states", "_sort_posts", "set_post_page"):
                track(method)
            # A plain worker, like the CLI, starts without Textual's app context.
            worker = threading.Thread(target=app.update_cell_state, args=("1", "[downloaded]"))
            worker.start()
            await asyncio.to_thread(worker.join, 5)
            assert not worker.is_alive()
            await pilot.pause()
            ui_thread = threading.get_ident()
            assert {name for name, _, _ in calls} == {
                "sync_post_cart_states", "_sort_posts", "set_post_page"
            }
            assert all(tid == ui_thread for _, tid, _ in calls)
            assert all(locked for name, _, locked in calls if name == "_sort_posts")
            assert app.post_table.get_cell("1", "new_media").plain == "0"

    asyncio.run(drive())


def test_post_updates_coalesce_and_only_rebuild_for_new_downloads(stub_env, monkeypatch):
    async def drive():
        app = _posts_app(monkeypatch, 4)
        for row in app.table_data:
            row["download_cart"] = "[downloading]"
        async with app.run_test(size=(200, 40)) as pilot:
            await pilot.click("#post_tab")
            await pilot.pause()
            table = app.post_table
            redraw = Mock(wraps=table.clear)
            monkeypatch.setattr(table, "clear", redraw)
            app.update_cell_state("1", "[failed]")
            app.update_cell_state("2", "[skipped]")
            await pilot.pause()
            assert table.get_cell("1", "download_cart").plain == "[]"
            assert table.get_cell("2", "download_cart").plain == "[]"
            redraw.assert_not_called()
            app.update_cell_state("3", "[downloaded]")
            app.update_cell_state("4", "[downloaded]")
            await pilot.pause()
            redraw.assert_called_once()
            assert [p["new_media"] for p in app.post_data] == [1, 1, 0, 0]

    asyncio.run(drive())


def test_post_updates_ignore_filter_edits_until_applied(stub_env, monkeypatch):
    async def drive():
        app = _posts_app(monkeypatch, 2)
        async with app.run_test(size=(200, 40)) as pilot:
            await pilot.click("#post_tab")
            await pilot.press("ctrl+s")
            sidebar = app.query_one("#post_options_sidebar")
            assert sidebar.has_class("-show")
            app.query_one("#post_username").value = "unfinished"
            app.update_cell_state("1", "[downloaded]")
            await pilot.pause()
            assert app.post_table.row_count == 2
            assert app.post_table.get_cell("1", "new_media").plain == "0"
            assert app.query_one("#post_username").value == "unfinished"
            app.query_one("#post_filter").press()
            await pilot.pause()
            assert not sidebar.has_class("-show")
            assert app.post_table.row_count == 0

    asyncio.run(drive())


def test_background_completion_keeps_the_selected_post_and_scroll(stub_env, monkeypatch):
    async def drive():
        app = _posts_app(monkeypatch, 60)
        async with app.run_test(size=(200, 40)) as pilot:
            await pilot.click("#post_tab")
            table = app.post_table
            table.focus()
            table.move_cursor(row=42, column=1)
            await pilot.pause()
            offset = table.scroll_offset
            assert offset.y > 0
            app.update_cell_state("1", "[downloaded]")
            await pilot.pause()
            assert table.cursor_coordinate == Coordinate(42, 1)
            assert table.scroll_offset == offset
            await pilot.press("enter")
            assert app.cart.cart_rows() == [app.table_data[42]]

    asyncio.run(drive())


def test_background_completion_follows_a_post_across_pages(stub_env, monkeypatch):
    async def drive():
        app = _posts_app(monkeypatch, 5)
        async with app.run_test(size=(200, 50)) as pilot:
            await pilot.click("#post_tab")
            app.query_one("#post_per_page_input").value = "2"
            app.query_one("#post_min_new_media_input").value = "1"
            app.filter_post_table()
            app.handle_pagination("post", "post_next")
            table = app.post_table
            table.move_cursor(row=0, column=1)
            app.update_cell_state("1", "[downloaded]")
            await pilot.pause()
            assert app.pagers["post"].page == 1
            assert table.cursor_coordinate == Coordinate(1, 1)
            assert table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value == "3"
            # The selected post itself now leaves the filtered results.
            app.update_cell_state("3", "[downloaded]")
            await pilot.pause()
            assert table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value == "4"

    asyncio.run(drive())


def test_post_rows_reuse_the_check_tables_downloaded_rows(monkeypatch):
    def query(**kw):
        raise AssertionError("downloaded media were already read")

    monkeypatch.setattr(post_metrics, "get_media_ids_downloaded_model_sync", query)
    posts = [_post_obj(1, 0, 1, [_media_obj(7, 1, "images"), _media_obj(8, 1, "images")])]
    (row,) = post_metrics.build_post_centric_rows(
        posts, "creator_a", 1, downloaded_copies={(7, 99): ("dir", "f.jpg")}
    )
    # the default mode counts a media once, whichever post saved it
    assert row["new_media"] == 1 and not row["_per_post"]
    (row,) = post_metrics.build_post_centric_rows(
        posts, "creator_a", 1, downloaded_copies={(7, 99): ("dir", "f.jpg")}, per_post=True
    )
    assert row["new_media"] == 2 and row["_per_post"]


def test_a_refresh_that_changes_page_does_not_restore_the_old_scroll(stub_env, monkeypatch):
    async def drive():
        app = _posts_app(monkeypatch, 5)
        async with app.run_test(size=(200, 50)) as pilot:
            await pilot.click("#post_tab")
            app.query_one("#post_per_page_input").value = "2"
            app.query_one("#post_min_new_media_input").value = "1"
            app.filter_post_table()
            app.handle_pagination("post", "post_next")
            table = app.post_table
            table.move_cursor(row=1, column=1)
            scrolled = []
            monkeypatch.setattr(table, "scroll_to", lambda *a, **k: scrolled.append(a))
            app.table_data[1]["download_cart"] = "[downloading]"
            # posts 1 and 2 leave the results together: post 4 moves from row 1
            # of page 2 to row 1 of page 1, a page with another scroll position
            app.update_cell_state("1", "[downloaded]")
            app.update_cell_state("2", "[downloaded]")
            await pilot.pause()
            assert app.pagers["post"].page == 1
            assert table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value == "4"
            assert scrolled == []

    asyncio.run(drive())


def test_a_refresh_survives_an_unreadable_cursor(stub_env, monkeypatch):
    async def drive():
        app = _posts_app(monkeypatch, 2)
        async with app.run_test(size=(200, 40)) as pilot:
            await pilot.click("#post_tab")

            real = app.post_table.coordinate_to_cell_key
            calls = []

            def broken(*a):
                # the refresh's own read fails; Textual's redraw reads still work
                calls.append(a)
                if len(calls) == 1:
                    raise KeyError("row went away")
                return real(*a)

            monkeypatch.setattr(app.post_table, "coordinate_to_cell_key", broken)
            app._refresh_post_results()
            assert app.post_data[0]["new_media"] == 1

    asyncio.run(drive())


def test_background_refreshes_do_not_repeat_a_filter_warning(stub_env, monkeypatch):
    async def drive():
        app = _posts_app(monkeypatch, 3)
        async with app.run_test(size=(200, 40)) as pilot:
            await pilot.click("#post_tab")
            notices = []
            app.notify = lambda msg, **kw: notices.append(msg)
            # left in the closed sidebar, not applied
            app.query_one("#post_min_new_media_input").value = "x"
            app.update_cell_state("1", "[downloaded]")
            await pilot.pause()
            app.update_cell_state("2", "[downloaded]")
            await pilot.pause()
            assert notices == []
            assert app.post_table.row_count == 3

    asyncio.run(drive())


def test_applying_columns_refreshes_hidden_post_results(stub_env, monkeypatch):
    async def drive():
        app = _posts_app(monkeypatch, 2)
        async with app.run_test(size=(250, 60)) as pilot:
            await pilot.click("#post_tab")
            app.query_one("#post_min_new_media_input").value = "1"
            app.filter_post_table()
            await pilot.press("v")
            assert app.query_one(ContentSwitcher).current == "columns_page"
            app.update_cell_state("1", "[downloaded]")
            app.query_one("#apply_columns").press()
            await pilot.pause()
            assert app.query_one(ContentSwitcher).current == "post_table_page"
            assert [p["post_id"] for p in app._filtered_post_rows] == [2]
            assert app.post_table.row_count == 1
            assert app.post_data[0]["new_media"] == 0

    asyncio.run(drive())


@pytest.mark.parametrize("per_post", [False, True])
@pytest.mark.parametrize("already_saved", [False, True])
def test_add_new_agrees_with_shared_media_counts(stub_env, monkeypatch, per_post, already_saved):
    import ofscraper.commands.check as check
    from ofscraper.classes.of.posts import Post
    from ofscraper.managers.postcollection import PostCollection

    monkeypatch.setattr(
        table_app.settings, "get_settings",
        lambda: _Settings(allow_dupe_downloads=per_post, force_all=True),
    )
    files = {(7, 1): ("dir", "pic.jpg")} if already_saved else {}
    monkeypatch.setattr(check, "media_type_keys", lambda item: ())
    monkeypatch.setattr(check, "get_media_post_files_downloaded", lambda **kw: files)
    monkeypatch.setattr(
        post_metrics, "get_media_ids_downloaded_model_sync", lambda **kw: {7} if files else set()
    )
    collection = PostCollection()
    for pid in (1, 2):
        collection.add_post(Post({
            "id": pid, "postedAt": "2024-01-01", "price": 0,
            "media": [{"id": 7, "type": "photo", "canView": True, "files": {"full": {"url": "url"}}}],
        }, 1, "creator_a", "timeline"))
    monkeypatch.setattr(check, "check_user_dict", {"1": {"collection": collection}})
    monkeypatch.setattr(check, "ROWS", [])
    monkeypatch.setattr(check, "POST_ROWS", [])
    asyncio.run(check.row_gather("creator_a", 1))
    app = table_app.InputApp()
    app.table_data = check.ROWS + [dict(_media_row(3, 1, 7), username="creator_b")]
    app.post_data = check.POST_ROWS + [dict(index=3, post_id=1, username="creator_b", unlocked=True)]
    expected = [2, 3] if per_post else [3]
    if not already_saved:
        app.cart.add_posts(app.post_data, new_only=True)
        assert [r["index"] for r in app.cart.cart_rows()] == [1, *expected]
        app.cart.clear_all()
        app.cart.set_state("1", "[downloaded]")
    app.sync_post_cart_states()
    assert [p["new_media"] for p in check.POST_ROWS] == [0, int(per_post)]
    app.cart.add_posts(app.post_data, new_only=True)
    assert [r["index"] for r in app.cart.cart_rows()] == expected
    # Manual adds may still intentionally request the other copy.
    app.cart.add_posts([app.post_data[1]])
    assert app.table_data[1]["download_cart"] == "[added]"


def test_post_media_filter_and_header_widths(stub_env, monkeypatch):
    from textual.widgets import SelectionList

    monkeypatch.setattr(
        post_metrics, "get_media_ids_downloaded_model_sync", lambda **k: set()
    )
    p_vid = _post_obj(201, 5, 1, [_media_obj(11, 201, "videos", "0:01:00")], text="video only")
    p_pic = _post_obj(202, 5, 1, [_media_obj(12, 202, "images")], text="photo only")
    p_mix = _post_obj(
        203, 10, 1,
        [_media_obj(13, 203, "videos", "0:02:00"), _media_obj(14, 203, "images")],
        text="mixed video + photo",
    )
    p_rows = post_metrics.build_post_centric_rows([p_vid, p_pic, p_mix], "creator_a", 1)

    async def drive():
        app = table_app.InputApp()
        app.table_data = []
        app.post_data = p_rows
        async with app.run_test(size=(250, 60)) as pilot:
            await pilot.pause()
            await pilot.click("#post_tab")
            await pilot.pause()

            # 1. Column widths fit every header including sort indicator
            for col in app.post_table.ordered_columns:
                assert col.width >= max(len(line) for line in col.label.plain.splitlines()) + 2

            # 2. Default: nothing selected -> all 3 posts shown
            sel = app.query_one("#post_mediatype").query_one(SelectionList)
            assert list(sel.selected) == []
            assert [r["post_id"] for r in app._filtered_post_rows] == [201, 202, 203]

            # 3. Select Videos -> posts with >= 1 video (201 and 203)
            await pilot.press("ctrl+s")
            await pilot.pause()
            sel.select("Videos")
            await pilot.click("#post_filter")
            await pilot.pause()
            assert [r["post_id"] for r in app._filtered_post_rows] == [201, 203]

            # 4. Select Videos + Images -> posts with >= 1 video AND >= 1 image (only 203)
            await pilot.press("ctrl+s")
            await pilot.pause()
            sel.select("Images")
            await pilot.click("#post_filter")
            await pilot.pause()
            assert [r["post_id"] for r in app._filtered_post_rows] == [203]

            # 5. Select all 3 (Videos + Images + Audios) -> nets 0 posts
            await pilot.press("ctrl+s")
            await pilot.pause()
            sel.select("Audios")
            await pilot.click("#post_filter")
            await pilot.pause()
            assert app._filtered_post_rows == []

            # 6. Clear Filters resets selection to empty and restores all 3 posts
            await pilot.press("ctrl+s")
            await pilot.pause()
            await pilot.click("#post_clear_filters")
            await pilot.pause()
            assert list(sel.selected) == []
            assert [r["post_id"] for r in app._filtered_post_rows] == [201, 202, 203]

    asyncio.run(drive())


def test_post_audio_columns_hidden_by_default_and_columns_tab_v(stub_env, monkeypatch):
    from types import SimpleNamespace
    cache_store = {}
    monkeypatch.setattr(
        columns,
        "cache",
        SimpleNamespace(
            get=lambda k, default=None: cache_store.get(k, default),
            set=lambda k, v: cache_store.__setitem__(k, v),
        ),
    )
    monkeypatch.setattr(
        post_metrics, "get_media_ids_downloaded_model_sync", lambda **k: set()
    )
    p_aud = _post_obj(301, 12.0, 0, [_media_obj(21, 301, "audios", "0:02:00")], text="audio track")
    p_rows = post_metrics.build_post_centric_rows([p_aud], "creator_a", 1)
    assert p_rows[0]["audios"] == 1
    assert p_rows[0]["new_audios"] == 1
    assert p_rows[0]["audio_length"] == "0:02:00"
    assert p_rows[0]["cost_per_audio"] == "$12.00"
    assert p_rows[0]["new_cost_per_audio_sec"] == "$0.10/s"

    async def drive():
        app = table_app.InputApp()
        app.table_data = []
        app.post_data = p_rows
        async with app.run_test(size=(250, 60)) as pilot:
            await pilot.pause()
            await pilot.click("#post_tab")
            await pilot.pause()

            hidden_cols = {"audios", "new_audios", "audio_length", "new_audio_length", "cost_per_audio", "new_cost_per_audio"}
            assert set(app.post_table.ordered_columns_keys) & hidden_cols == set()
            assert "post_id" not in app.table.ordered_columns_keys

            # Pressing h reveals extra columns on MediaTable (including post_id)
            # without adding audio columns to PostTable
            await pilot.press("h")
            await pilot.pause()
            assert "post_id" in app.table.ordered_columns_keys
            assert set(app.post_table.ordered_columns_keys) & hidden_cols == set()

            # Click Columns (v) button on PostTable to open picker, enable Post Audio columns, and press v to return (session-only)
            await pilot.click("#open_columns_post")
            await pilot.pause()
            assert app.query_one(ContentSwitcher).current == "columns_page"
            await pilot.click("#toggle_post_audio_cols")
            await pilot.pause()
            await pilot.press("v")
            await pilot.pause()
            assert app.query_one(ContentSwitcher).current == "post_table_page"
            assert hidden_cols <= set(app.post_table.ordered_columns_keys)
            assert app.post_table.get_cell("1", "audios").plain == "1"
            assert app.post_table.get_cell("1", "audio_length").plain == "0:02:00"
            assert columns.cache.get(columns.POST_COLS_CACHE_KEY, default=None) is None

            # Save as Default persists the selection to cache
            await pilot.click("#columns_tab")
            await pilot.pause()
            await pilot.click("#save_default_columns")
            await pilot.pause()
            saved_post = columns.cache.get(columns.POST_COLS_CACHE_KEY, default=None)
            assert saved_post is not None and hidden_cols <= set(saved_post)

            # Reset Defaults in Columns tab clears saved default and removes audio columns again
            await pilot.click("#reset_columns")
            await pilot.pause()
            assert columns.cache.get(columns.POST_COLS_CACHE_KEY, default=None) is None
            await pilot.click("#apply_columns")
            await pilot.pause()
            assert set(app.post_table.ordered_columns_keys) & hidden_cols == set()

    asyncio.run(drive())


def test_media_default_columns_and_protected_download_type(stub_env):
    # a locked item with no link shows "protected", but only on screen: the
    # row keeps "unknown", which the filters and the cart guards test for
    sample_row = {
        "index": 1,
        "number": 1,
        "download_cart": "Not Unlocked",
        "username": "creator_a",
        "downloaded": False,
        "unlocked": False,
        "download_type": "unknown",
        "other_posts_with_media": [],
        "length": "0:01:00",
        "mediatype": "videos",
        "post_date": "2026-01-01",
        "post_media_count": 1,
        "responsetype": "Timeline",
        "price": "$10.00",
        "post_id": 501,
        "media_id": 901,
        "text": "locked video",
    }

    # an unlocked item with no link is not protected, just unknown
    open_row = dict(
        sample_row,
        index=2,
        number=2,
        download_cart="Unknown",
        unlocked=True,
        media_id=902,
    )

    async def drive():
        app = table_app.InputApp()
        app.table_data = [sample_row, open_row]
        app.post_data = []
        async with app.run_test(size=(250, 60)) as pilot:
            await pilot.pause()

            # this fork's defaults (#470): ids and details hidden, type shown
            visible_default = set(app.table.ordered_columns_keys)
            assert not {"post_id", "media_id", "responsetype"} & visible_default
            assert "download_type" in visible_default

            assert app.table.get_cell("1", "download_type").plain == "protected"
            assert app.table.get_cell("2", "download_type").plain == "unknown"
            assert sample_row["download_type"] == "unknown"
            assert open_row["download_type"] == "unknown"

    asyncio.run(drive())


def test_post_table_latest_date_filter_visible_and_works(stub_env, monkeypatch):
    monkeypatch.setattr(
        post_metrics, "get_media_ids_downloaded_model_sync", lambda **k: set()
    )
    p_old = _post_obj(401, 5.0, 0, [_media_obj(31, 401, "images")], text="older post")
    p_old.formatted_date = "2025-01-10"
    p_new = _post_obj(402, 5.0, 0, [_media_obj(32, 402, "images")], text="newer post")
    p_new.formatted_date = "2026-06-15"
    p_rows = post_metrics.build_post_centric_rows([p_old, p_new], "creator_a", 1)

    async def drive():
        app = table_app.InputApp()
        app.table_data = []
        app.post_data = p_rows
        async with app.run_test(size=(250, 60)) as pilot:
            await pilot.pause()
            await pilot.click("#post_tab")
            await pilot.pause()

            # Open PostTable sidebar and check both Earliest and Latest Date inputs render side-by-side
            await pilot.press("ctrl+s")
            await pilot.pause()
            min_input = app.query_one("#post_post_date_minDate")
            max_input = app.query_one("#post_post_date_maxDate")
            assert min_input.region.width > 0
            assert max_input.region.width > 0
            assert max_input.region.x >= min_input.region.right

            # Filter to Latest Date = 2025.12.31 -> only older post remains
            max_input.value = "2025.12.31"
            await pilot.click("#post_filter")
            await pilot.pause()
            assert [r["post_id"] for r in app._filtered_post_rows] == [401]

    asyncio.run(drive())


# --- fixes made while bringing upstream #685 in ---


class _CountingRows(list):
    """Media rows that count how often they are walked through."""

    def __init__(self, rows):
        super().__init__(rows)
        self.walks = 0

    def __iter__(self):
        self.walks += 1
        return super().__iter__()


def test_post_cart_sync_walks_the_media_rows_once(stub_env, monkeypatch):
    # walking every media row for every post took 15 s at startup with 6,000
    # posts and 18,000 media rows
    monkeypatch.setattr(
        post_metrics, "get_media_ids_downloaded_model_sync", lambda **k: set()
    )
    posts = [
        _post_obj(1000 + n, 0, 1, [_media_obj(n, 1000 + n, "images")])
        for n in range(1, 51)
    ]
    app = table_app.InputApp()
    app.post_data = post_metrics.build_post_centric_rows(posts, "creator_a", 1)
    app.table_data = _CountingRows(
        [_media_row(n, 1000 + n, n) for n in range(1, 51)]
    )
    app.table_data[0]["download_cart"] = "[added]"

    app.sync_post_cart_states()

    assert app.table_data.walks == 1
    assert app.post_data[0]["download_cart"] == "[added (1/1)]"
    assert {r["download_cart"] for r in app.post_data[1:]} == {"[]"}


def test_a_post_that_cannot_be_viewed_is_locked_even_when_free(monkeypatch):
    # an expired subscription: the post is free, but OnlyFans says canView
    # false for its media
    monkeypatch.setattr(
        post_metrics, "get_media_ids_downloaded_model_sync", lambda **k: set()
    )
    free_hidden = _post_obj(
        10, 0, 0, [_media_obj(1, 10, "images", canview=False)], text="free"
    )
    paid = _post_obj(
        20,
        12.0,
        0,
        [_media_obj(1, 20, "images"), _media_obj(2, 20, "images")],
        text="paid",
    )

    rows = post_metrics.build_post_centric_rows([free_hidden, paid], "creator_a", 1)

    assert rows[0]["unlocked"] is False
    assert rows[0]["download_cart"] == "Not Unlocked"
    # media 1 isn't owned, so the paid post's two photos are both new
    assert rows[1]["new_media"] == 2
    assert rows[1]["new_cost_per_media"] == "$6.00"


def test_a_free_preview_counts_as_owned_but_leaves_its_post_locked(monkeypatch):
    monkeypatch.setattr(
        post_metrics, "get_media_ids_downloaded_model_sync", lambda **k: set()
    )
    teaser = _post_obj(
        30,
        10.0,
        0,
        [
            _media_obj(5, 30, "images", canview=True),
            _media_obj(6, 30, "videos", "0:00:10", canview=False),
        ],
    )

    row = post_metrics.build_post_centric_rows([teaser], "creator_a", 1)[0]

    assert row["unlocked"] is False
    assert (row["total_media"], row["new_media"]) == (2, 1)


def test_sorting_posts_by_number_keeps_each_creator_together(monkeypatch):
    monkeypatch.setattr(
        post_metrics, "get_media_ids_downloaded_model_sync", lambda **k: set()
    )
    rows = []
    for name, first in (("creator_a", 100), ("creator_b", 200)):
        posts = [
            _post_obj(first + n, 0, 1, [_media_obj(first + n, first + n, "images")])
            for n in range(3)
        ]
        rows.extend(
            post_metrics.build_post_centric_rows(
                posts, name, 1, start_index=len(rows) + 1
            )
        )
    app = table_app.InputApp()
    app.post_data = list(reversed(rows))

    sort_post_rows(app.post_data, "number", False)
    assert [(r["username"], r["number"]) for r in app.post_data] == [
        ("creator_a", 1),
        ("creator_a", 2),
        ("creator_a", 3),
        ("creator_b", 1),
        ("creator_b", 2),
        ("creator_b", 3),
    ]


def test_h_hides_saved_extra_columns_on_the_first_press(stub_env, monkeypatch):
    # Save as Default stored the extra columns as showing while the h flag
    # still said hidden, so the first h press added columns already there
    cache_store = {
        columns.MEDIA_COLS_CACHE_KEY: list(columns.get_col_names(show_extra=True)),
        columns.EXTRA_COLUMNS_CACHE_KEY: False,
    }
    monkeypatch.setattr(
        columns,
        "cache",
        SimpleNamespace(
            get=lambda k, default=None: cache_store.get(k, default),
            set=lambda k, v: cache_store.__setitem__(k, v),
        ),
    )

    async def drive():
        app = table_app.InputApp()
        app.table_data = [_media_row(1, 101, 1)]
        app.post_data = []
        async with app.run_test(size=(250, 60)) as pilot:
            await pilot.pause()
            assert columns.EXTRA_COLUMNS <= set(app.table.ordered_columns_keys)
            await pilot.press("h")
            await pilot.pause()
            assert not columns.EXTRA_COLUMNS & set(app.table.ordered_columns_keys)

    asyncio.run(drive())


def test_posts_tab_hint_offers_only_keys_that_work_there(stub_env):
    # o opens a folder from the media tab only
    async def drive():
        app = table_app.InputApp()
        app.table_data = []
        app.post_data = []
        async with app.run_test(size=(250, 60)) as pilot:
            await pilot.pause()
            hint = str(app.query_one("#post_table_instructions").render())
            assert "(f)" in hint
            assert "(o)" not in hint

    asyncio.run(drive())


# ----------------------------------------------------------------------
# Post table: New Cost says Free or Unlocked, and bought posts sort last.
# ----------------------------------------------------------------------


def _media_obj_hf(mid, pid, mtype="images", canview=True):
    return SimpleNamespace(
        id=mid,
        post_id=pid,
        mediatype=mtype,
        numeric_duration=None,
        duration=None,
        canview=canview,
    )


def _post_obj_hf(pid, price, items, date="2024-05-01 12:00:00"):
    return SimpleNamespace(
        id=pid,
        price=price,
        opened=1,
        all_media=items,
        responsetype="timeline",
        formatted_date=date,
        db_sanitized_text="post",
    )


def test_new_cost_says_unlocked_for_a_bought_post_and_free_for_a_free_one(monkeypatch):
    monkeypatch.setattr(
        post_metrics, "get_media_ids_downloaded_model_sync", lambda **k: set()
    )
    free_post = _post_obj_hf(10, 0, [_media_obj_hf(1, 10)])
    bought_post = _post_obj_hf(20, 12.0, [_media_obj_hf(2, 20)])

    free_row, bought_row = post_metrics.build_post_centric_rows(
        [free_post, bought_post], "creator_a", 1
    )

    assert free_row["new_cost_per_photo"] == "Free"
    assert free_row["new_cost_per_media"] == "Free"
    assert bought_row["new_cost_per_photo"] == "Unlocked"
    assert bought_row["new_cost_per_media"] == "Unlocked"


@pytest.mark.parametrize("reverse", [False, True])
def test_bought_posts_sort_last_by_new_cost_either_way(monkeypatch, reverse):
    # like "Unlocked" in the media table's price column, a bought post has no
    # cost left to compare, so it stays at the bottom in both directions
    monkeypatch.setattr(
        post_metrics, "get_media_ids_downloaded_model_sync", lambda **k: set()
    )
    posts = [
        _post_obj_hf(10, 0, [_media_obj_hf(1, 10)]),  # free
        _post_obj_hf(20, 12.0, [_media_obj_hf(2, 20)]),  # bought
        _post_obj_hf(30, 10.0, [_media_obj_hf(3, 30, canview=False)]),  # locked
    ]
    app = table_app.InputApp()
    app.post_data = post_metrics.build_post_centric_rows(posts, "creator_a", 1)
    assert [r["new_cost_per_media"] for r in app.post_data] == [
        "Free",
        "Unlocked",
        "$10.00",
    ]

    sort_post_rows(app.post_data, "new_cost_per_media", reverse)

    expected = [30, 10, 20] if reverse else [10, 30, 20]
    assert [r["post_id"] for r in app.post_data] == expected


def test_post_totals_count_day_long_and_fractional_media(monkeypatch):
    monkeypatch.setattr(post_metrics, "get_media_ids_downloaded_model_sync", lambda **k: set())
    items = [
        _media_obj(1, 1, "videos", duration="1 day, 1:00:00"),
        _media_obj(2, 1, "videos", duration="0:01:30.500000"),
    ]
    (row,) = post_metrics.build_post_centric_rows([_post_obj(1, 0, 1, items)], "creator_a", 1)
    assert row["_sort_video_length"] == 90000 + 90.5
