"""Check-table filter sidebar, username/ID/length filters, and cell shortcuts."""

# ----------------------------------------------------------------------
# From test_check_filters_419.py
# Check-table cell shortcuts and inclusive length filters (#419).
# ----------------------------------------------------------------------

import asyncio
import queue
import time
from types import SimpleNamespace

import pytest
from textual.widgets import Input, Label, SelectionList

import ofscraper.classes.table.app as table_app
import ofscraper.classes.table.controllers.columns as columns
import ofscraper.classes.table.utils.post_metrics as post_metrics


from settings_helpers import build_settings as _Settings


@pytest.fixture
def table_env(monkeypatch, tmp_path, request):
    values = getattr(request, "param", {})
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(
        table_app.settings,
        "get_settings",
        lambda *a, **k: _Settings(db_sort="number", desc=False, **values),
    )
    monkeypatch.setattr(
        table_app.settings,
        "get_args",
        lambda *a, **k: SimpleNamespace(text=False, text_only=False),
    )
    monkeypatch.setattr(table_app.settings, "update_args", lambda *a, **k: None)
    monkeypatch.setattr(columns.cache, "get", lambda *a, **k: True)
    monkeypatch.setattr(table_app, "row_queue", queue.Queue())
    monkeypatch.setattr(
        post_metrics, "get_media_ids_downloaded_model_sync", lambda **k: set()
    )


def _row(index, **values):
    row = dict(
        index=index, number=index, download_cart="[]", username="a_creator",
        downloaded=False, unlocked=True, download_type="normal",
        other_posts_with_media=[], length="0:01:30", mediatype="Videos",
        post_date="2024-01-01", post_media_count=1, media=1,
        responsetype="Timeline", price="Free", post_id=100 + index,
        media_id=1000 + index, text="t",
    )
    row.update(values)
    return row


async def _settle(pilot):
    for _ in range(2):
        await pilot.pause()


def _drive(rows, steps, *, post_rows=None, size=(245, 60)):
    async def run():
        app = table_app.InputApp()
        app.table_data = rows
        if post_rows is not None:
            app.post_data = post_rows
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await steps(app, pilot)

    asyncio.run(run())


@pytest.mark.parametrize("size", [(80, 24), (100, 30)])
def test_media_table_has_room_for_one_row(table_env, size):
    async def steps(app, pilot):
        assert app.table.region.height > app.table.header_height
        await pilot.resize_terminal(150, 48)
        assert not app.screen.has_class("-compact")
        await pilot.resize_terminal(*size)
        assert app.table.region.height > app.table.header_height

    _drive([_row(i) for i in range(100)], steps, size=size)


def test_compact_page_buttons_keep_their_narrow_width(table_env):
    async def steps(app, pilot):
        assert app.screen.has_class("-compact")
        widths = {btn.styles.min_width.value for btn in app.query(".page_btn")}
        assert widths == {3}

    _drive([_row(i) for i in range(100)], steps, size=(80, 24))


@pytest.mark.usefixtures("table_env")
def test_username_cell_semicolon_copies_to_filter():
    async def steps(app, pilot):
        app.table.move_cursor(
            row=0, column=app.table.ordered_columns_keys.index("username")
        )
        app.table.focus()
        await pilot.press(";")
        assert app.query_one("#username").value == "a_creator"

    _drive([_row(1)], steps)


@pytest.mark.usefixtures("table_env")
def test_response_cell_semicolon_selects_its_option():
    responses = [
        "Timeline", "Archived", "Pinned", "Streams", "Stories", "Highlights",
        "Messages", "Stream", "Story", "Highlight", "Message",
    ]
    aliases = {
        "Stream": "Streams", "Story": "Stories",
        "Highlight": "Highlights", "Message": "Messages",
    }
    rows = [_row(i, responsetype=r) for i, r in enumerate(responses, 1)]

    async def steps(app, pilot):
        col = app.table.ordered_columns_keys.index("responsetype")
        for idx, response in enumerate(responses):
            app.table_data = [rows[idx]]
            app.set_filtered_rows()
            app.reset_table()
            await pilot.pause()
            app.table.move_cursor(row=0, column=col)
            app.table.focus()
            await pilot.press(";")
            selected = app.query_one("#responsetype").query_one(SelectionList).selected
            assert selected == [aliases.get(response, response)]
            app.set_filtered_rows()
            assert [r["index"] for r in app._filtered_rows] == [idx + 1]

    _drive([rows[0]], steps)


def test_unknown_response_shortcut_keeps_all_types_selected(table_env):
    async def steps(app, pilot):
        options = app.query_one("#responsetype").query_one(SelectionList)
        app.table.move_cursor(row=0, column=app.table.ordered_columns_keys.index("responsetype"))
        app.table.focus()
        await pilot.press(";")
        app.filter_table()
        assert len(options.selected) == options.option_count
        assert app.table.row_count == 2

    _drive([_row(1, responsetype="Unknown"), _row(2)], steps)


def test_purchased_visible_with_all_post_types_selected(table_env):
    from ofscraper.classes.of.posts import Post

    kind = Post(
        {"id": 5, "responseType": "purchased", "media": []},
        1,
        "a_creator",
        purchased=True,
    ).responsetype
    rows = [_row(1), _row(2, responsetype=kind)]

    async def steps(app, pilot):
        posts = [dict(row, new_media=1) for row in rows]
        app.post_data = posts
        app._post_filter_runner()
        assert (len(app._filtered_rows), len(app._filtered_post_rows)) == (2, 2)

    _drive(rows, steps)


def test_purchased_alone_shows_only_purchased_rows(table_env):
    rows = [_row(1), _row(2, responsetype="Purchased")]

    async def steps(app, pilot):
        app.query_one("#responsetype").update_table_val("purchased")
        app.filter_table()
        assert [row["index"] for row in app._filtered_rows] == [2]

    _drive(rows, steps)


@pytest.mark.usefixtures("table_env")
def test_response_filter_lists_every_type_checked_in_order():
    async def steps(app, pilot):
        options = app.query_one("#responsetype").query_one(SelectionList)
        values = [options.get_option_at_index(i).value for i in range(options.option_count)]
        assert values == [
            "Timeline", "Archived", "Pinned", "Streams", "Stories", "Highlights",
            "Messages", "Purchased",
        ]
        assert options.selected == values
        assert [options.get_option_at_index(i).id for i in range(options.option_count)] == [
            "responsetype_timeline", "responsetype_archived", "responsetype_pinned",
            "responsetype_stream", "responsetype_stories", "responsetype_highlights",
            "responsetype_message", "responsetype_purchased",
        ]

    _drive([_row(1)], steps)


def test_check_sort_options_set_initial_view(table_env, monkeypatch):
    from ofscraper.utils.args.parse.commands.post import post_check

    params, _ = post_check.main(
        args=["--url", "a_creator", "--media-sort", "price", "--media-desc"],
        standalone_mode=False,
        prog_name="post_check",
    )
    monkeypatch.setattr(table_app.settings, "get_settings", lambda: _Settings(**params))

    async def steps(app, pilot):
        assert (app.media_sort.key, app.media_sort.reverse) == ("price", True)
        assert [row.key.value for row in app.table.ordered_rows] == ["2", "1"]
        assert app.table.columns["price"].label.plain.strip() == "Price ▼"

        app.query_one("#clear_filters").press()
        await pilot.pause()
        assert [row.key.value for row in app.table.ordered_rows] == ["1", "2"]
        assert app.table.columns["number"].label.plain.strip() == "Number ▲"
        assert app.table.columns["price"].label.plain.strip() == "Price"

    _drive([_row(1, price="1.00"), _row(2, price="2.00")], steps)


@pytest.mark.parametrize(
    "options",
    [
        {"mediasort": "date"},  # the main menu's --media-sort
        {"db_sort": "posted_at"},  # not a table column
    ],
)
def test_an_unknown_sort_key_falls_back_to_number(table_env, monkeypatch, options):
    monkeypatch.setattr(table_app.settings, "get_settings", lambda: _Settings(**options))

    async def steps(app, pilot):
        assert app.media_sort.key == "number"
        assert [row.key.value for row in app.table.ordered_rows] == ["1", "2"]

    _drive([_row(1), _row(2)], steps)


def test_clearing_filters_keeps_the_cart_table(table_env):
    async def steps(app, pilot):
        app.action_select_all_filtered()
        app.update_cart_table()
        cart = app.query_one("#cart_data_table")
        assert cart.row_count == 2
        app.query_one("#clear_filters").press()
        await pilot.pause()
        assert cart.row_count == 2

    _drive([_row(1), _row(2)], steps)


@pytest.mark.usefixtures("table_env")
def test_length_filter_includes_bounds():
    cases = [
        ("0:01:00", None, [2, 3, 4, 5]),
        (None, "0:02:00", [1, 2, 3, 4]),
        ("0:01:00", "0:02:00", [2, 3, 4]),
    ]
    rows = [
        _row(index, length=length)
        for index, length in enumerate(
            ["0:00:30", "0:01:00", "0:01:30", "0:02:00", "0:02:30"], 1
        )
    ]

    async def steps(app, pilot):
        field = app.query_one("#length")
        for start, end, expected in cases:
            field.reset()
            if start is not None:
                field.update_table_min(start)
            if end is not None:
                field.update_table_max(end)
            app.set_filtered_rows()
            assert [row["index"] for row in app._filtered_rows] == expected

    _drive(rows, steps)


# ----------------------------------------------------------------------
# From test_check_table_clear_username.py
# Check table filter sidebar (Ctrl+S): Clear Filters empties the username box.
# ----------------------------------------------------------------------


def test_hidden_sidebar_does_not_block_other_tabs(table_env):
    async def steps(app, pilot):
        app.action_toggle_options_sidebar()
        await pilot.pause()
        assert await pilot.click("#post_tab")
        await pilot.pause()
        assert app.query_one(table_app.ContentSwitcher).current == "post_table_page"
        assert app._active_page() == "post_table_page"

    _drive([_row(1)], steps)


def test_clear_filters_empties_the_username_box(table_env):
    async def steps(app, pilot):
        await pilot.press("ctrl+s")
        await _settle(pilot)
        box = app.query_one("#username", Input)
        box.value = "a_creator"
        app.set_filtered_rows()
        await _settle(pilot)
        assert len(app._filtered_rows) == 1

        app.query_one("#clear_filters").press()
        await _settle(pilot)

        assert box.value == ""
        assert len(app._filtered_rows) == 2

    _drive([_row(1, username="a_creator"), _row(2, username="another_creator")], steps)


# ----------------------------------------------------------------------
# From test_check_table_username_partial.py
# Check table filter sidebar (Ctrl+S): the username box matches part of a name.
# ----------------------------------------------------------------------


def test_inspect_limits_to_selected_creator(table_env):
    from textual.widgets import ContentSwitcher

    rows = [
        _row(1, username="first", post_id=33),
        _row(2, username="first_extra", post_id=33),
    ]

    async def steps(app, pilot):
        app.query_one(ContentSwitcher).current = "post_table_page"
        await pilot.pause()
        app.action_inspect_post_media()
        assert [r["username"] for r in app._filtered_rows] == ["first"]

    _drive(rows, steps, post_rows=[dict(r, new_media=1) for r in rows])


def test_username_box_matches_part_of_a_name(table_env):
    cases = [
        ("first", ["first_creator"]),  # the start of a name
        ("ST_CRE", ["first_creator"]),  # the middle, any case
        (" creator ", ["first_creator", "second_creator"]),
        (" =FIRST_CREATOR ", ["first_creator"]),
        ("first_creator", ["first_creator"]),  # a whole name still works
        ("nobody", []),
        ("", ["first_creator", "second_creator"]),
    ]

    async def steps(app, pilot):
        await pilot.press("ctrl+s")
        await _settle(pilot)
        box = app.query_one("#username", Input)
        for typed, shown in cases:
            box.value = typed
            app.set_filtered_rows()
            assert sorted(r["username"] for r in app._filtered_rows) == shown

    _drive(
        [_row(1, username="first_creator"), _row(2, username="second_creator")],
        steps,
    )

# ----------------------------------------------------------------------
# From test_check_table_id_paste.py
# ID filters accept pasted numbers and the downloader's temp filenames.
# ----------------------------------------------------------------------

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from textual.app import App
from textual.events import Paste
from textual.widgets import Input

from ofscraper.classes.table.fields.numfield import NumField
import ofscraper.utils.settings as settings


class _IdApp(App):
    def compose(self):
        yield NumField("Media_ID")
        yield NumField("Post_ID")
        yield NumField("Post_Media_Count")


def _drive_idpaste(monkeypatch, steps):
    monkeypatch.setattr(settings, "get_settings", lambda: SimpleNamespace())

    async def run():
        app = _IdApp()
        app.notify = Mock(wraps=app.notify)
        async with app.run_test() as pilot:
            await steps(app, pilot)

    asyncio.run(run())


@pytest.mark.parametrize("field", ["media_id", "post_id"])
@pytest.mark.parametrize(
    "text",
    [
        "3456789012",
        " 3456789012",
        "3456789012 ",
        "3456789012\t",
        "\n\t3456789012\r\n",
    ],
)
def test_id_paste_number(monkeypatch, field, text):
    async def steps(app, pilot):
        box = app.query_one(f"#{field}_input", Input)
        box.post_message(Paste(text))
        await pilot.pause()
        assert box.value == "3456789012"
        app.notify.assert_not_called()

    _drive_idpaste(monkeypatch, steps)


@pytest.mark.parametrize(
    "field, expected", [("media_id", "1234567890"), ("post_id", "1098765432")]
)
@pytest.mark.parametrize("prefix", ["tempaudio", "tempvid"])
@pytest.mark.parametrize("directory", ["", "D:\\ofscraper\\<creator>\\Posts\\Videos\\"])
def test_id_paste_temp_filename(monkeypatch, field, expected, prefix, directory):
    async def steps(app, pilot):
        box = app.query_one(f"#{field}_input", Input)
        box.value = "123"
        box.post_message(Paste(f"{directory}{prefix}_1234567890_1098765432.part"))
        await pilot.pause()
        assert box.value == expected
        other = "post_id" if field == "media_id" else "media_id"
        assert app.query_one(f"#{other}_input", Input).value == ""
        app.notify.assert_not_called()

    _drive_idpaste(monkeypatch, steps)


@pytest.mark.parametrize("field", ["media_id", "post_id"])
@pytest.mark.parametrize("text", ["junk text", "1234567890_1098765432", "345\n678"])
def test_id_paste_junk_keeps_value_and_notifies(monkeypatch, field, text):
    async def steps(app, pilot):
        box = app.query_one(f"#{field}_input", Input)
        box.value = "123"
        box.action_select_all()
        box.post_message(Paste(text))
        await pilot.pause()
        assert box.value == "123"
        app.notify.assert_called_once()
        message = app.notify.call_args.args[0].lower()
        assert "number" in message and "temp file name" in message

    _drive_idpaste(monkeypatch, steps)


@pytest.mark.parametrize("field", ["media_id", "post_id"])
def test_id_typing_and_numeric_paste_selection_are_unchanged(monkeypatch, field):
    async def steps(app, pilot):
        box = app.query_one(f"#{field}_input", Input)
        box.focus()
        await pilot.press("1", "2", "x", "3")
        assert box.value == "123"
        box.action_select_all()
        box.post_message(Paste("45"))
        await pilot.pause()
        assert box.value == "45"
        await pilot.press("end")
        box.post_message(Paste("67"))
        await pilot.pause()
        assert box.value == "4567"
        app.notify.assert_not_called()

    _drive_idpaste(monkeypatch, steps)


def test_other_numeric_input_paste_is_unchanged(monkeypatch):
    async def steps(app, pilot):
        box = app.query_one("#post_media_count_input", Input)
        box.post_message(Paste(" 123 "))
        await pilot.pause()
        assert box.value == ""
        app.notify.assert_not_called()

    _drive_idpaste(monkeypatch, steps)


@pytest.mark.parametrize("field", ["media_id", "post_id"])
def test_right_click_pastes_what_the_table_copied(monkeypatch, field):
    async def steps(app, pilot):
        box = app.query_one(f"#{field}_input", Input)
        box.value = "123"
        app.copy_to_clipboard("3456789012")
        assert await pilot.click(f"#{field}_input", button=3)
        await pilot.pause()
        # in place of what was there
        assert box.value == "3456789012"
        app.notify.assert_not_called()

        # several ids aren't one number: the value stays, with a notice
        app.copy_to_clipboard("111, 222")
        assert await pilot.click(f"#{field}_input", button=3)
        await pilot.pause()
        assert box.value == "3456789012"
        app.notify.assert_called_once()

    _drive_idpaste(monkeypatch, steps)


def test_right_click_with_nothing_copied_says_so(monkeypatch):
    async def steps(app, pilot):
        box = app.query_one("#post_id_input", Input)
        box.value = "123"
        assert await pilot.click("#post_id_input", button=3)
        await pilot.pause()
        assert box.value == "123"
        app.notify.assert_called_once()
        assert "paste key" in app.notify.call_args.args[0]

    _drive_idpaste(monkeypatch, steps)


def test_right_click_on_another_numeric_input_pastes_nothing(monkeypatch):
    async def steps(app, pilot):
        box = app.query_one("#post_media_count_input", Input)
        app.copy_to_clipboard("45")
        assert await pilot.click("#post_media_count_input", button=3)
        await pilot.pause()
        assert box.value == ""
        app.notify.assert_not_called()

    _drive_idpaste(monkeypatch, steps)

# ----------------------------------------------------------------------
# From test_check_table_length_units.py
# Check table filter sidebar (Ctrl+S): which Length box is hours, minutes, seconds.
#
# The Min/Max length boxes name their unit only as placeholder text, which a
# value hides, and a saved or picked length filled all three with "0", zeros
# included, so no box said which it was. A zero part is now left empty, so its
# placeholder (Hours/Minutes/Seconds) shows. These tests drive the real
# InputApp.
# ----------------------------------------------------------------------

def _drive_lenunits(steps):
    async def run(app, pilot):
        await pilot.press("ctrl+s")
        await _settle(pilot)
        field = app.query_one("#length")
        app.query_one("#options_sidebar").scroll_to_widget(
            field, animate=False, top=True
        )
        await _settle(pilot)
        await steps(app, pilot, field)

    _drive([_row(1, length="0:01:30")], run)


def _values(app, *ids):
    return [app.query_one(f"#{i}", Input).value for i in ids]


MIN = ("min_hour", "min_minute", "min_second")
MAX = ("max_hour", "max_minute", "max_second")


def test_each_box_names_its_unit(table_env):
    async def steps(app, pilot, field):
        for row in (MIN, MAX):
            assert [app.query_one(f"#{b}", Input).placeholder for b in row] == [
                "HH", "MM", "SS",
            ]

    _drive_lenunits(steps)


def test_post_cart_reflects_worker_completion(table_env):
    row = _row(1, download_cart="[downloading]")
    item = SimpleNamespace(id=row["media_id"], mediatype="videos", numeric_duration=90, canview=True)
    source = SimpleNamespace(
        id=row["post_id"], price=0, all_media=[item], responsetype="timeline",
        formatted_date="2024-01-01", db_sanitized_text="",
    )
    shared = SimpleNamespace(**{**vars(source), "id": 202})
    post, twin = post_metrics.build_post_centric_rows([source, shared], row["username"], 1)
    (other,) = post_metrics.build_post_centric_rows([source], "other_creator", 2, start_index=3)

    async def steps(app, pilot):
        app.query_one(table_app.ContentSwitcher).current = "post_table_page"
        app.query_one("#post_min_new_media_input").value = "1"
        app.filter_post_table()
        assert len(app._filtered_post_rows) == 3
        assert post["shared_bundles"] == twin["shared_bundles"] == 1
        app.update_cell_state("1", "[downloaded]")
        await pilot.pause()
        assert app._filtered_post_rows == [other]
        assert twin["new_media"] == twin["shared_bundles"] == 0
        assert post["new_videos"] == post["_sort_new_video_length"] == 0
        assert (post["download_cart"], post["new_media"]) == ("[downloaded]", 0)

    _drive([row], steps, post_rows=[post, twin, other])


def test_rows_are_labelled(table_env):
    async def steps(app, pilot, field):
        for container, text in [("#minContainer", "Min length"), ("#maxContainer", "Max length")]:
            label = field.query_one(container).query_one(Label)
            assert str(label.render()) == text

    _drive_lenunits(steps)


def test_row_labels_line_up_with_their_boxes(table_env):
    async def steps(app, pilot, field):
        for container, box in [("#minContainer", "#min_hour"), ("#maxContainer", "#max_hour")]:
            label = field.query_one(container).query_one(Label)
            box = app.query_one(box, Input)
            # the label is as tall as the box and its text sits on the middle
            # line, where the box's own text is
            assert (label.region.y, label.region.height) == (box.region.y, box.region.height)
            assert label.styles.content_align_vertical == "middle"

    _drive_lenunits(steps)


@pytest.mark.parametrize(
    "table_env", [{"length_min": 90, "length_max": 3600}], indirect=True
)
def test_saved_lengths_leave_zero_parts_empty(table_env):
    async def steps(app, pilot, field):
        assert _values(app, *MIN) == ["", "1", "30"]
        assert _values(app, *MAX) == ["1", "", ""]
        # an empty part is the placeholder, still telling you which box it is
        assert app.query_one("#max_minute", Input).placeholder == "MM"

    _drive_lenunits(steps)


def test_extra_columns_shortcut_preserves_pending_audio_choice(table_env):
    async def steps(app, pilot):
        await pilot.press("v")
        assert await pilot.click("#toggle_post_audio_cols")
        await pilot.press("h")
        assert "audios" in app.query_one("#post_columns_list", SelectionList).selected
        assert "audios" not in app.column_prefs.post
        await pilot.press("v")
        assert "audios" in app.column_prefs.post

    _drive([_row(1)], steps)


def test_select_all_waits_for_apply(table_env):
    async def steps(app, pilot):
        app.action_open_columns_tab()
        previous = list(app.column_prefs.post)
        app._select_all_columns_ui()
        assert app.column_prefs.post == previous
        app.action_open_columns_tab()
        assert "audios" in app.column_prefs.post

    _drive([_row(1)], steps)


def test_a_picked_length_leaves_zero_parts_empty(table_env):
    async def steps(app, pilot, field):
        field.update_table_val("0:01:30")
        await _settle(pilot)
        assert _values(app, *MIN) == ["", "1", "30"]
        assert _values(app, *MAX) == ["", "1", "30"]
        # and the filter still matches that length
        assert field.compare("0:01:30")
        assert not field.compare("0:02:00")

    _drive_lenunits(steps)


def test_audio_toggle_does_not_change_post_date(table_env):
    from ofscraper.classes.table.utils.names import POST_AUDIO_COLUMNS

    async def steps(app, pilot):
        selected = app.query_one("#post_columns_list", SelectionList)
        previous = "post_date" in selected.selected
        app._toggle_post_audio_columns()
        assert ("post_date" in selected.selected) == previous
        # and turning the audio columns off again leaves it too
        app._toggle_post_audio_columns()
        assert ("post_date" in selected.selected) == previous
        assert not POST_AUDIO_COLUMNS & set(selected.selected)

    _drive([_row(1)], steps)


def test_a_two_part_length_fills_hours_and_minutes(table_env):
    # "1:30" has always filled the boxes as 1 hour 30 minutes
    async def steps(app, pilot, field):
        field.update_table_val("1:30")
        await _settle(pilot)
        assert _values(app, *MIN) == ["1", "30", ""]
        assert _values(app, *MAX) == ["1", "30", ""]

    _drive_lenunits(steps)


# ----------------------------------------------------------------------
# Check table date and length filters: unreadable bounds, an earliest
# date alone, and day-long or fractional lengths.
# ----------------------------------------------------------------------


def test_inspect_stays_on_posts_when_media_filter_is_invalid(table_env):
    rows = [_row(1, username="first"), _row(2, username="second")]

    async def steps(app, pilot):
        notices = []
        app.notify = lambda msg, **kwargs: notices.append(msg)
        post_id = app.query_one("#post_id_input")
        username = app.query_one("#username")
        post_id.value = "123"
        username.value = "fir"
        bound = app.query_one("#minDate")
        bound.value = "2025-1"
        assert await pilot.click("#post_tab")
        await pilot.press("f")
        assert app._active_page() == "post_table_page"
        assert "post date" in notices[-1]
        assert (post_id.value, username.value) == ("123", "fir")
        assert not app.cart.cart_rows()

        bound.value = ""
        await pilot.press("f")
        assert app._active_page() == "media_table_page"
        assert app.query_one("#post_id_input").value == str(rows[0]["post_id"])
        assert app.table.row_count == 1
        app.action_select_all_filtered()
        assert app.cart.cart_rows() == [rows[0]]

    _drive(rows, steps, post_rows=[dict(row, new_media=1) for row in rows])


def test_an_impossible_date_gets_a_plain_message(table_env):
    async def steps(app, pilot):
        notices = []
        app.notify = lambda msg, **kwargs: notices.append(msg)
        app.query_one("#minDate").value = "2025.13.45"
        assert not app.filter_table()
        assert "YYYY-MM-DD" in notices[-1]
        assert "month must be" not in notices[-1]

    _drive([_row(1)], steps)


@pytest.mark.parametrize("button,sidebar_id,bound", [
    ("#filter", "#options_sidebar", "#minDate"),
    ("#post_filter", "#post_options_sidebar", "#post_post_date_minDate"),
])
def test_a_failed_filter_keeps_its_sidebar_open(table_env, button, sidebar_id, bound):
    async def steps(app, pilot):
        app.notify = lambda *a, **k: None
        if button == "#post_filter":
            assert await pilot.click("#post_tab")
        sidebar = app.query_one(sidebar_id)
        sidebar.toggle_hidden()
        assert not sidebar.has_class("-hidden")
        app.query_one(bound).value = "2025-1"
        app.on_button_pressed(SimpleNamespace(button=app.query_one(button)))
        await pilot.pause()
        # the broken bound stays in view
        assert not sidebar.has_class("-hidden")

    _drive([_row(1)], steps, post_rows=[_row(1, new_media=1)])


def test_a_new_media_sort_reorders_under_the_table_lock(table_env, monkeypatch):
    import ofscraper.classes.table.app as table_app

    async def steps(app, pilot):
        held = []
        real = table_app.filters.in_table_order

        def order(*args):
            held.append(table_app.mutex.locked())
            return real(*args)

        monkeypatch.setattr(table_app.filters, "in_table_order", order)
        app.update_table_sort("number")
        assert held == [True]

    _drive([_row(1), _row(2)], steps)


def test_filtering_media_does_not_leave_posts(table_env):
    async def steps(app, pilot):
        assert await pilot.click("#post_tab")
        assert app.filter_table()
        assert app._active_page() == "post_table_page"

    _drive([_row(1)], steps)


@pytest.mark.parametrize("empty", [False, True])
def test_inspect_validates_bounds_even_if_no_media_match(table_env, empty):
    async def steps(app, pilot):
        notices = []
        app.notify = lambda msg, **kwargs: notices.append(msg)
        app.query_one("#downloaded").select_true()
        app.query_one("#minDate").value = "2025-1"
        assert await pilot.click("#post_tab")
        await pilot.press("f")
        assert app._active_page() == "post_table_page"
        assert "YYYY-MM-DD" in notices[-1]
        assert app.table.row_count == len(rows)
        app.query_one("#minDate").value = ""
        app.query_one("#price_min").value = "1"
        app.query_one("#price_max").value = "-"
        assert not app.filter_table()
        assert "price" in notices[-1]
        assert app.table.row_count == len(rows)

    rows = [] if empty else [_row(1)]
    _drive(rows, steps, post_rows=[_row(1, new_media=1)])


def test_invalid_post_filters_preserve_page_and_explain_bounds(table_env):
    async def steps(app, pilot):
        notices = []
        app.notify = lambda msg, **kwargs: notices.append(msg)
        assert await pilot.click("#post_tab")
        app.query_one("#post_per_page_input").value = "1"
        app.pagers["post"].page = 2
        app.set_post_page()
        app.query_one("#post_post_date_minDate").value = "2025-01-02"
        app.query_one("#post_post_date_maxDate").value = "2025-01-01"
        app.filter_post_table()
        assert app.pagers["post"].page == 2
        assert app.post_table.ordered_rows[0].key.value == "2"
        assert "post date" in notices[-1] and "post post" not in notices[-1]
        assert "earliest date is after the latest date" in notices[-1]

    _drive([], steps, post_rows=[_row(1), _row(2)])


@pytest.mark.parametrize("posts", [False, True])
def test_invalid_filter_sort_keeps_rows_and_headers(table_env, posts):
    async def steps(app, pilot):
        if posts:
            assert await pilot.click("#post_tab")
        table = app.post_table if posts else app.table
        sort = app.post_sort if posts else app.media_sort
        sort_by = app.update_post_table_sort if posts else app.update_table_sort
        headers = [c.label.plain for c in table.ordered_columns]
        bound = app.query_one("#post_post_date_minDate" if posts else "#minDate")
        bound.value = "2025-1"
        sort_by("username")
        assert [c.label.plain for c in table.ordered_columns] == headers
        assert [r.key.value for r in table.ordered_rows] == ["1", "2", "3"]
        assert sort.key == "number"

        bound.value = ""
        app.query_one("#post_username" if posts else "#username").value = "s"
        sort_by("username")
        assert sort.key == "username"
        assert [r.key.value for r in table.ordered_rows] == ["2", "1"]

    rows = [_row(1, username="second"), _row(2, username="first"), _row(3, username="third")]
    _drive(rows, steps, post_rows=[dict(row) for row in rows])


def test_invalid_date_keeps_previous_results(table_env):
    async def steps(app, pilot):
        bound = app.query_one("#minDate")
        bound.value = "2025-01-01"
        app.filter_table()
        assert not app._filtered_rows
        notices = []
        app.notify = lambda msg, **kwargs: notices.append(msg)
        bound.value = "invalid"
        app.filter_table()
        assert notices and not app._filtered_rows
        bound.value = ""
        app.query_one("#price").compare = lambda value: int("invalid")
        app.filter_table()
        assert "price" in notices[-1] and not app._filtered_rows

    _drive([_row(1)], steps)


def test_an_unreadable_date_bound_does_not_hide_rows(table_env):
    media_rows = [
        _row(1, post_date="2024-05-01 12:00:00"),
        _row(2, post_date="Probably Deleted"),
    ]

    async def steps(app, pilot):
        for field in ("#minDate", "#maxDate"):
            box = app.query_one(field)
            for bound in ("2025.13.45", "01/02/2025", "soon"):
                box.value = bound
                app.set_filtered_rows()
                assert [r["index"] for r in app._filtered_rows] == [1, 2]
            box.value = ""

    _drive(media_rows, steps, post_rows=[], size=(250, 60))


def test_worker_console_dispatch_checks_attachment_and_shutdown(table_env, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from textual.widgets import RichLog

    async def steps(app, pilot):
        console = app.query_one("#console_page_log")
        calls = []
        ui = threading.get_ident()

        def record(widget, message):
            calls.append((threading.get_ident(), message))
            return widget

        monkeypatch.setattr(RichLog, "write", record)
        # The production thread isn't given Textual's active_app context.
        with ThreadPoolExecutor(max_workers=1) as worker:
            assert await asyncio.wrap_future(worker.submit(console.write, "first")) is console
            await pilot.pause()
            assert calls == [(ui, "first")]
            pending = []
            with monkeypatch.context() as patch:
                patch.setattr(app, "call_later", lambda *args: pending.append(args))
                await asyncio.wrap_future(worker.submit(console.write, "late"))
            assert len(pending) == 1
            await console.remove()
            callback, *args = pending[0]
            callback(*args)
            assert calls == [(ui, "first")]

    _drive([_row(1)], steps)


def test_closing_loop_does_not_break_worker_results_or_console(table_env, monkeypatch):
    from concurrent.futures import CancelledError, ThreadPoolExecutor

    async def steps(app, pilot):
        console = app.query_one("#console_page_log")

        def closed(*args, **kwargs):
            raise RuntimeError("Event loop is closed")

        def cancelled(*args, **kwargs):
            raise CancelledError()

        with ThreadPoolExecutor(max_workers=1) as worker, monkeypatch.context() as patch:
            patch.setattr(app, "call_later", closed)
            await asyncio.wrap_future(worker.submit(app.update_cell_state, "1", "[downloaded]"))
            assert app.table_data[0]["downloaded"]
            assert await asyncio.wrap_future(worker.submit(console.write, "late")) is console
            patch.setattr(app, "call_from_thread", cancelled)
            await asyncio.wrap_future(worker.submit(app.update_cell_state, "2", "[failed]"))
            assert app.table_data[1]["download_cart"] == "[failed]"

    _drive([_row(1), _row(2)], steps)


def test_worker_redraw_keeps_newer_cart_selection(table_env, monkeypatch):
    import threading

    async def steps(app, pilot):
        # Retry before the event loop processes the worker's queued redraw.
        pending = []
        changes = []
        set_state = app.cart.set_state

        def record(*args):
            changes.append(threading.get_ident())
            return set_state(*args)

        with monkeypatch.context() as patch:
            patch.setattr(app, "call_later", lambda *args: pending.append(args))
            patch.setattr(app.cart, "set_state", record)
            worker = threading.Thread(target=app.update_cell_state, args=("1", "[failed]", "bold red"))
            worker.start()
            await asyncio.to_thread(worker.join, 5)
        assert not worker.is_alive()
        assert changes == [threading.get_ident()]
        assert app.table_data[0]["download_cart"] == "[failed]"
        app.action_select_current_page()
        assert len(pending) == 1
        callback, *args = pending[0]
        callback(*args)
        await pilot.pause()
        assert app.cart.cart_rows() == app.table_data
        assert app.table.get_cell("1", "download_cart").plain == "[added]"

    _drive([_row(1, download_cart="[downloading]")], steps)


def test_worker_redraws_on_app_thread(table_env, monkeypatch):
    import threading

    async def steps(app, pilot):
        calls = []
        monkeypatch.setattr(app, "update_cart_info", lambda: calls.append(threading.get_ident()))
        await asyncio.to_thread(app.update_cell_state, "1", "[downloaded]")
        await pilot.pause()
        assert calls and set(calls) == {threading.get_ident()}
        assert app.table_data[0]["downloaded"]

    _drive([_row(1)], steps)


def test_workers_never_call_textual_from_their_own_thread(table_env, monkeypatch):
    import threading

    async def steps(app, pilot):
        # call_later isn't thread-safe: it must run on the app's thread
        threads = []
        real = app.call_later

        def record(*args, **kwargs):
            threads.append(threading.get_ident())
            return real(*args, **kwargs)

        monkeypatch.setattr(app, "call_later", record)
        console = app.query_one("#console_page_log")
        await asyncio.to_thread(app.update_cell_state, "1", "[downloaded]", "bold green")
        await asyncio.to_thread(console.write, "from a worker")
        await pilot.pause()
        assert threads and set(threads) == {threading.get_ident()}

    _drive([_row(1)], steps)


def test_a_redraw_without_a_style_keeps_the_row_colors(table_env):
    async def steps(app, pilot):
        app.update_cell_state("1", "[downloaded]")
        await pilot.pause()
        assert str(app.table.get_cell("1", "download_cart").style) != "white"

    _drive([_row(1)], steps)


def test_a_readable_date_bound_still_filters(table_env):
    media_rows = [
        _row(1, post_date="2024-05-01 12:00:00"),
        _row(2, post_date="2026-05-01 12:00:00"),
        _row(3, post_date="Probably Deleted"),
    ]

    async def steps(app, pilot):
        app.query_one("#minDate").value = "2025.01.01"
        app.set_filtered_rows()
        assert [r["index"] for r in app._filtered_rows] == [2]

    _drive(media_rows, steps, post_rows=[], size=(250, 60))


def test_post_date_filter_excludes_undated_posts_only_with_a_bound(table_env):
    post_rows = [
        _row(1, post_date="2026-05-01"),
        _row(2, post_date="Probably Deleted"),
    ]

    async def steps(app, pilot):
        assert [row["index"] for row in app._filtered_post_rows] == [1, 2]
        app.query_one("#post_post_date_minDate").value = "2025.01.01"
        app.filter_post_table()
        assert [row["index"] for row in app._filtered_post_rows] == [1]

    _drive([], steps, post_rows=post_rows, size=(250, 60))


def test_date_bounds_parsed_once_per_filter(table_env, monkeypatch):
    from unittest.mock import Mock

    async def steps(app, pilot):
        field = app.query_one("#post_date")
        app.query_one("#minDate").value = "2023-01-01"
        parse = Mock(wraps=field._parse_day)
        monkeypatch.setattr(field, "_parse_day", parse)
        app.filter_table()
        assert sum(c.args == ("2023-01-01",) for c in parse.call_args_list) == 1
        app.query_one("#minDate").value = "2025-01-01"
        app.filter_table()
        assert not app._filtered_rows

    _drive([_row(i) for i in range(5)], steps)


@pytest.mark.parametrize(
    "now, posted",
    [
        # east of UTC in the afternoon: today's local midnight is yesterday in UTC
        ("2026-03-10T15:00:00+10:00", "2026-03-10 03:00:00"),
        # west of UTC in the evening: the post's UTC date is already tomorrow
        ("2026-03-10T20:00:00-05:00", "2026-03-11 00:30:00"),
    ],
)
def test_an_earliest_date_alone_keeps_todays_posts(table_env, monkeypatch, now, posted):
    import ofscraper.classes.table.fields.datefield as datefield

    fixed = datefield.arrow.get(now)
    monkeypatch.setattr(datefield.arrow, "now", lambda *a, **k: fixed)
    media_rows = [_row(1, post_date=posted)]

    async def steps(app, pilot):
        app.query_one("#minDate").value = "2026.03.01"
        app.set_filtered_rows()
        assert [r["index"] for r in app._filtered_rows] == [1]

    _drive(media_rows, steps, post_rows=[], size=(250, 60))


def test_long_and_fractional_lengths_pass_a_length_filter(table_env):
    # str(timedelta) adds "N day(s), " from 24 hours and a fraction for
    # non-whole seconds; neither was read, so any length filter hid the row
    lengths = ["1 day, 1:00:00", "2 days, 0:00:05", "1:30:00.500000"]
    media_rows = [
        *(_row(i, length=length) for i, length in enumerate(lengths, 1)),
        _row(len(lengths) + 1, length="0:10:00"),
    ]

    async def steps(app, pilot):
        app.query_one("#length").query_one("#min_hour").value = "1"
        app.set_filtered_rows()
        assert [r["index"] for r in app._filtered_rows] == [1, 2, 3]

    _drive(media_rows, steps, post_rows=[], size=(250, 60))


def test_sent_cart_keeps_options_until_idle(table_env, monkeypatch):
    import ofscraper.commands.check as check

    async def steps(app, pilot):
        pending = True
        monkeypatch.setattr(check, "downloads_pending", lambda: pending)
        app.add_to_row_queue()
        assert app.query_one("#cart_text_only_toggle").disabled
        assert app.query_one("#download_size_max").disabled
        pending = False
        deadline = time.monotonic() + 5.0
        toggle = app.query_one("#cart_text_only_toggle")
        while toggle.disabled and time.monotonic() < deadline:
            await pilot.pause(0.05)
        assert not toggle.disabled

    _drive([_row(1, download_cart="[added]")], steps)


def test_fractional_lengths_above_maximum_are_excluded(table_env):
    rows = [
        _row(1, length="0:01:30"),
        _row(2, length="0:01:30.900000"),
    ]

    async def steps(app, pilot):
        field = app.query_one("#length")
        field.update_table_max("0:01:30")
        app.set_filtered_rows()
        assert [r["index"] for r in app._filtered_rows] == [1]

    _drive(rows, steps, post_rows=[], size=(250, 60))


def test_disabled_cache_does_not_claim_columns_were_saved(table_env, monkeypatch):
    # table_env stubs cache reads. The cache writer is real.
    monkeypatch.setattr(table_app.settings, "get_settings", lambda: _Settings(cached_disabled=True))

    async def steps(app, pilot):
        notices = []
        app.notify = lambda msg, **kwargs: notices.append(msg)
        app._save_columns_as_default()
        assert "Column visibility saved as default" not in notices

    _drive([_row(1)], steps)


@pytest.mark.parametrize("reset", [True, False])
@pytest.mark.parametrize("failure", ["rejected", "exception"])
def test_column_write_failures_keep_session_layout_and_warn(
    table_env, monkeypatch, tmp_path, reset, failure
):
    from diskcache import Cache

    writes = []

    def fail_write(self, key, value):
        writes.append(key)
        if failure == "exception":
            raise OSError("cache unavailable")
        return False

    # Exercise the real cache wrapper, including its return value.
    with Cache(str(tmp_path / "cache")) as disk:
        monkeypatch.setattr(columns.cache, "cache", disk)
        monkeypatch.setattr(columns.cache.common_paths, "getcachepath", lambda: disk.directory)
        monkeypatch.setattr(Cache, "set", fail_write)

        async def steps(app, pilot):
            notices = []
            app.notify = lambda msg, **kwargs: notices.append((msg, kwargs.get("severity")))
            field = next(iter(columns.EXTRA_COLUMNS))
            assert field in app.column_prefs.media
            if reset:
                app._reset_columns_ui()
            else:
                app.query_one("#media_columns_list", SelectionList).deselect(field)
                app._save_columns_as_default()
            assert field not in app.column_prefs.media
            assert field not in app.table.ordered_columns_keys
            assert writes == [columns.MEDIA_COLS_CACHE_KEY]
            assert len(notices) == 1
            message, severity = notices[0]
            assert severity == "warning"
            assert ("reset for this session" if reset else "applied for this session") in message

        _drive([_row(1)], steps)


def test_fractional_length_fills_integer_inputs(table_env):
    async def steps(app, pilot, field):
        field.update_table_val("0:01:30.900000")
        await _settle(pilot)
        assert _values(app, *MIN) == ["", "1", "30"]
        assert _values(app, *MAX) == ["", "1", "31"]
        assert field.compare("0:01:30.900000")

    _drive_lenunits(steps)


@pytest.mark.usefixtures("table_env")
def test_fractional_length_cell_filter_keeps_its_source_row():
    lengths = ["0:01:30.900000", "0:00:59.900000", "1 day, 23:59:59.900000"]
    rows = [_row(i, length=length) for i, length in enumerate(lengths, 1)]

    async def steps(app, pilot):
        col = app.table.ordered_columns_keys.index("length")
        for idx in range(len(lengths)):
            app.table_data = [rows[idx]]
            app.query_one("#length").reset()
            app.set_filtered_rows()
            app.reset_table()
            await pilot.pause()
            app.table.move_cursor(row=0, column=col)
            app.table.focus()
            await pilot.press(";")
            app.set_filtered_rows()
            assert [r["index"] for r in app._filtered_rows] == [idx + 1]

    _drive([rows[0]], steps)


def test_a_new_date_field_starts_with_no_cached_bounds():
    from ofscraper.classes.table.fields.datefield import DateField

    field = DateField("post_date")
    # set before it is mounted, so nothing reads a missing attribute
    assert (field._date_inputs, field._last_bounds, field._days) == ((), None, (None, None))
