import logging
import queue
import re
import threading
from concurrent.futures import CancelledError
from contextlib import suppress
from typing import ClassVar

from rich.text import Text
from textual import events
from textual.app import App
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.widgets import Button, Checkbox, ContentSwitcher, Input, SelectionList

import ofscraper.classes.table.utils.open_folder as open_folder
import ofscraper.utils.console as console_
import ofscraper.utils.logs.logger as logger
import ofscraper.utils.settings as settings
from ofscraper.classes.table.compose import composer
from ofscraper.classes.table.const import AMOUNT_PER_PAGE
from ofscraper.classes.table.controllers import filters, info
from ofscraper.classes.table.controllers.cart import CartController, post_key
from ofscraper.classes.table.controllers.columns import ColumnPrefs
from ofscraper.classes.table.controllers.pagination import Pager
from ofscraper.classes.table.controllers.sorting import (
    SortState,
    sort_media_rows,
    sort_post_rows,
)
from ofscraper.classes.table.css import CSS
from ofscraper.classes.table.sections.table import get_post_styled, get_styled
from ofscraper.classes.table.utils.lock import mutex
from ofscraper.classes.table.utils.names import (
    PINNED_COLUMNS,
    POST_AUDIO_COLUMNS,
    column_label,
    get_input_names,
)
from ofscraper.commands.scraper.actions.download import stop
from ofscraper.tui.arrow_keys import ArrowKeysApp
from ofscraper.tui.errors import LogCrashesMixin

log = logging.getLogger("shared")
app = None
row_queue = queue.Queue()


class InputApp(LogCrashesMixin, ArrowKeysApp, App):
    """The check table's screen.

    The app reads and draws the widgets. What is in the cart, the visible
    columns, each table's page and sort, and the filter and info-bar logic
    live in ``ofscraper.classes.table.controllers``.
    """

    # seconds a Per Page box waits after the last keystroke before redrawing
    PER_PAGE_DELAY = 0.3

    # tab button id -> the ContentSwitcher page it shows
    TAB_PAGE_MAP: ClassVar[dict[str, str]] = {
        "table": "media_table_page",
        "post_tab": "post_table_page",
        "cart": "cart_page",
        "console": "console_page",
        "columns_tab": "columns_page",
    }
    PAGE_TAB_MAP: ClassVar[dict[str, str]] = {
        page: tab for tab, page in TAB_PAGE_MAP.items()
    }
    # columns with a fixed width; the rest fit their header
    MEDIA_COL_WIDTHS: ClassVar[dict[str, int]] = {
        "text": 50,
        "other_posts_with_media": 30,
        "post_date": 21,
        "post_id": 18,
        "media_id": 18,
        "download_cart": 15,
        "username": 16,
        "length": 16,
    }
    POST_COL_WIDTHS: ClassVar[dict[str, int]] = {
        "text": 45,
        "post_date": 21,
        "post_id": 18,
        "download_cart": 18,
        "username": 16,
    }

    BINDINGS: ClassVar[list] = [
        # priority, so a focused Input (which binds ctrl+d) doesn't take them
        Binding("ctrl+s", "toggle_options_sidebar", priority=True),
        Binding("ctrl+d", "toggle_download_sidebar", priority=True),
        ("a", "select_current_page", "Add Page"),
        ("A", "select_all_filtered", "Add All Filtered"),
        ("u", "select_unique_current_page", "Add Unique Page"),
        ("U", "select_unique_all_filtered", "Add All Unique"),
        ("e", "select_page_undownloaded", "Add Page New"),
        ("E", "select_all_undownloaded", "Add All New"),
        ("c", "clear_current_page", "Clear Page"),
        ("C", "clear_all_filtered", "Clear All Filtered"),
        ("x", "clear_entire_cart", "Clear All Cart"),
        Binding("ctrl+x", "stop_downloads", "Stop Downloads", priority=True),
        ("o", "open_download_folder", "Open Folder"),
        ("h", "toggle_extra_columns", "Show/Hide Columns"),
        ("v", "open_columns_tab", "Columns"),
        ("f", "inspect_post_media", "Inspect Post Media"),
        Binding("q", "quit", "Quit"),
    ]
    CSS = CSS

    def __init__(self, *args, **kwargs) -> None:
        self.sidebar = None
        self.table_data = []
        self._filtered_rows = []
        self.post_data = []
        self._filtered_post_rows = []
        self._post_refresh_pending = False
        self._post_metrics_changed = False
        self._prev_tab = "table"

        self.cart = CartController(lambda: self.table_data, lambda: self.post_data)
        self.column_prefs = ColumnPrefs()
        self.pagers = {"main": Pager(), "post": Pager(), "cart": Pager()}
        self.media_sort = SortState()
        self.post_sort = SortState("number")
        # the pending redraw while a Per Page value is being typed
        self._per_page_timers = {}

        super().__init__(*args, **kwargs)

    def __call__(self, *args, **kwargs):
        self.table_data = kwargs.pop("table_data", [])
        self.post_data = kwargs.pop("post_data", [])
        self.media_sort = SortState()
        self.post_sort = SortState("number")
        self.run()

    def on_resize(self, event: events.Resize) -> None:
        self.screen.set_class(event.size.width < 112 or event.size.height < 34, "-compact")

    def compose(self):
        # composer() is a generator, so errors come while it's iterated, not
        # when it's called
        try:
            yield from composer()
        except Exception:
            log.exception("Couldn't build the check table")
            raise

    def on_ready(self) -> None:
        self._prev_tab = "table"
        self.column_prefs.load()
        self._sync_column_selectors()
        self.init_table()
        self.init_post_table()
        self.init_cart_table()
        self.init_cart_toggles()
        self.update_toggle_labels()
        self.set_active_tab("table")
        self.query_one("#main_per_page_input").value = str(AMOUNT_PER_PAGE)
        self.query_one("#post_per_page_input").value = str(AMOUNT_PER_PAGE)
        self.query_one("#cart_per_page_input").value = str(AMOUNT_PER_PAGE)
        logger.add_widget(self.query_one("#console_page_log"))
        console_.get_shared_console().quiet = True

    # --- UI Events ---
    def on_data_table_header_selected(self, event):
        key = getattr(getattr(event, "column_key", None), "value", None)
        if not key:
            clean_label = event.label.plain.replace(" ▼", "").replace(" ▲", "")
            key = re.sub(r"\s+", "_", clean_label.strip()).lower()
        table_id = event.control.id
        if key == "download_cart":
            if table_id in {"media_table", "post_table"}:
                self.action_select_current_page()
            elif table_id == "cart_data_table":
                self.action_clear_current_page()
        else:
            if table_id == "post_table":
                self.update_post_table_sort(key)
            else:
                self.update_table_sort(key)
                self.update_search_info()

    def on_checkbox_changed(self, event: Checkbox.Changed):
        if event.checkbox.id not in ["cart_text_toggle", "cart_text_only_toggle"]:
            return

        args = settings.get_args()
        if event.checkbox.id == "cart_text_toggle":
            args.text = event.checkbox.value
            if event.checkbox.value and self.query_one("#cart_text_only_toggle").value:
                self.query_one("#cart_text_only_toggle").value = False
        elif event.checkbox.id == "cart_text_only_toggle":
            args.text_only = event.checkbox.value
            if event.checkbox.value and self.query_one("#cart_text_toggle").value:
                self.query_one("#cart_text_toggle").value = False

        settings.update_args(args)

    def on_data_table_cell_selected(self, event):
        table = event.control
        col_name = table.ordered_columns_keys[event.coordinate.column]
        row_key = event.cell_key.row_key.value
        coordinate = event.coordinate

        # Enter (or a click) on the Number cell adds or removes the row like
        # the Download cell does
        if col_name == "number" and "download_cart" in table.ordered_columns_keys:
            col_name = "download_cart"
            coordinate = coordinate._replace(
                column=table.ordered_columns_keys.index("download_cart")
            )

        if col_name != "download_cart":
            return
        if table.id == "media_table":
            row = next((r for r in self._filtered_rows if str(r["index"]) == row_key), None)
            # locked or unknown media can't be clicked into the cart
            if row is not None and self.cart.toggle_media(row):
                table.update_cell_at_coord(
                    coordinate, Text(row["download_cart"], style="bold light_goldenrod2")
                )
            self.update_cart_info()

        elif table.id == "post_table":
            prow = next(
                (r for r in self._filtered_post_rows if str(r["index"]) == row_key), None
            )
            if prow is not None:
                self.cart.toggle_post(prow)
            self.set_post_page()
            self.set_page()
            self.update_cart_info()

        elif table.id == "cart_data_table":
            self.update_cell_state(row_key, "[]", "bold light_goldenrod2")
            self.update_cart_table()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id

        # Tabs
        if btn_id in ["console", "table", "post_tab", "cart", "columns_tab"]:
            if btn_id != "columns_tab":
                self._prev_tab = btn_id
            if btn_id == "cart":
                self.update_cart_table()
            elif btn_id == "columns_tab":
                self._sync_column_selectors()
            self.query_one(ContentSwitcher).current = self.TAB_PAGE_MAP[btn_id]
            self.set_active_tab(btn_id)
        elif btn_id in ["open_columns_main", "open_columns_post"]:
            self.action_open_columns_tab()
        elif btn_id == "apply_columns":
            self._apply_columns_from_ui(return_to_prev=True)
        elif btn_id == "save_default_columns":
            self._save_columns_as_default()
        elif btn_id == "toggle_post_audio_cols":
            self._toggle_post_audio_columns()
        elif btn_id == "select_all_columns":
            self._select_all_columns_ui()
        elif btn_id == "reset_columns":
            self._reset_columns_ui()

        # Top level controls
        # Clear Filters in the options sidebar; the sidebar stays open
        elif btn_id in ["reset", "clear_filters"]:
            self.reset_table()
        elif btn_id in ["reset_post", "post_clear_filters"]:
            self.reset_post_table()
        elif btn_id in ["send_downloads", "send_downloads_main", "send_downloads_post"]:
            log.info("Adding Downloads to queue")
            self.add_to_row_queue()
            self.query_one(ContentSwitcher).current = "console_page"
        elif btn_id == "stop_downloads":
            self.action_stop_downloads()
        elif btn_id in ["open_download_folder", "open_download_folder_post"]:
            self.open_creator_folder()

        # Filter triggers
        elif btn_id in ["filter", "filter2"]:
            sidebar = self.query_one("#options_sidebar")
            sidebar.toggle_hidden()
            # a filter that failed stays in view to be fixed
            if not self.filter_table() and sidebar.has_class("-hidden"):
                sidebar.toggle_hidden()
            self.focus_table_if_hidden_in(sidebar)
            self.update_toggle_labels()
        elif btn_id in ["post_filter", "post_filter2"]:
            sidebar = self.query_one("#post_options_sidebar")
            sidebar.toggle_hidden()
            if not self.filter_post_table() and sidebar.has_class("-hidden"):
                sidebar.toggle_hidden()
            self.focus_table_if_hidden_in(sidebar)
            self.update_toggle_labels()

        # Pagination Logic
        elif btn_id in ["main_first", "main_prev", "main_next", "main_last", "main_go"]:
            self.handle_pagination("main", btn_id)
        elif btn_id in ["post_first", "post_prev", "post_next", "post_last", "post_go"]:
            self.handle_pagination("post", btn_id)
        elif btn_id in ["cart_first", "cart_prev", "cart_next", "cart_last", "cart_go"]:
            self.handle_pagination("cart", btn_id)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Allows user to hit Enter in the pagination boxes instead of clicking Go"""
        input_id = event.input.id
        if input_id in ["main_page_input", "main_per_page_input"]:
            self.handle_pagination("main", "main_go")
        elif input_id in ["post_page_input", "post_per_page_input"]:
            self.handle_pagination("post", "post_go")
        elif input_id in ["cart_page_input", "cart_per_page_input"]:
            self.handle_pagination("cart", "cart_go")

    def on_input_changed(self, event: Input.Changed) -> None:
        prefix = {
            "main_per_page_input": "main",
            "post_per_page_input": "post",
            "cart_per_page_input": "cart",
        }.get(event.input.id)
        if prefix is None:
            return
        # redraw once typing pauses, not on every digit
        pending = self._per_page_timers.get(prefix)
        if pending is not None:
            pending.stop()
        self._per_page_timers[prefix] = self.set_timer(
            self.PER_PAGE_DELAY, lambda: self._apply_per_page(prefix)
        )

    def _per_page(self, prefix, *, default_if_blank=None):
        """Return a positive page size, with an optional default for blank input."""
        val = str(self.query_one(f"#{prefix}_per_page_input").value or "").strip()
        if not val:
            return default_if_blank
        return int(val) if val.isnumeric() and int(val) > 0 else None

    def _apply_per_page(self, prefix):
        self._per_page_timers.pop(prefix, None)
        try:
            size = self._per_page(prefix, default_if_blank=AMOUNT_PER_PAGE)
        except NoMatches:
            # the app closed while the redraw was waiting
            return
        if size is None or self.pagers[prefix].shown_per_page == size:
            return
        if prefix == "main":
            self.set_page()
            self.update_search_info()
        elif prefix == "post":
            self.set_post_page()
            self.update_post_search_info()
        else:
            self.update_cart_table()

    def on_key(self, event: events.Key) -> None:
        if event.character in {";", "'"}:
            table = self.table
            cursor_coordinate = table.cursor_coordinate
            _, col = cursor_coordinate
            if len(table.ordered_rows) == 0:
                return
            col_name = table.ordered_columns_keys[col]
            if col_name not in {"other_posts_with_media", "download_cart"}:
                self.update_input(col_name, table.get_cell_at(cursor_coordinate))

    # ==========================================
    # --- Columns tab ---
    # ==========================================
    def _sync_column_selectors(self) -> None:
        try:
            m_sel = self.query_one("#media_columns_list", SelectionList)
            m_sel.deselect_all()
            for col in self.column_prefs.media:
                if col not in PINNED_COLUMNS:
                    m_sel.select(col)
            p_sel = self.query_one("#post_columns_list", SelectionList)
            p_sel.deselect_all()
            for col in self.column_prefs.post:
                if col not in PINNED_COLUMNS:
                    p_sel.select(col)
        except Exception:
            pass

    def _rebuild_all_tables_for_columns(self) -> None:
        self._insert_visible_table()
        self._insert_post_visible_table()
        self._insert_visible_table(self.query_one("#cart_data_table"))
        self.set_page()
        self.set_post_page()
        self.update_cart_table()

    def _apply_columns_from_ui(self, return_to_prev: bool = False) -> None:
        self.column_prefs.apply(
            self.query_one("#media_columns_list", SelectionList).selected,
            self.query_one("#post_columns_list", SelectionList).selected,
        )
        self._rebuild_all_tables_for_columns()
        if return_to_prev:
            target = self._prev_tab if self._prev_tab in {"table", "post_tab", "cart", "console"} else "table"
            self.query_one(ContentSwitcher).current = self.TAB_PAGE_MAP[target]
            self.set_active_tab(target)

    def _save_columns_as_default(self) -> None:
        self._apply_columns_from_ui()
        if self.column_prefs.save():
            self.notify("Column visibility saved as default")
        else:
            self.notify("Columns applied for this session. Could not save defaults.", severity="warning")

    def _toggle_post_audio_columns(self) -> None:
        p_sel = self.query_one("#post_columns_list", SelectionList)
        current = set(p_sel.selected)
        if POST_AUDIO_COLUMNS <= current:
            for col in POST_AUDIO_COLUMNS:
                p_sel.deselect(col)
        else:
            for col in POST_AUDIO_COLUMNS:
                p_sel.select(col)

    def _select_all_columns_ui(self) -> None:
        self.query_one("#media_columns_list", SelectionList).select_all()
        self.query_one("#post_columns_list", SelectionList).select_all()

    def _reset_columns_ui(self) -> None:
        saved = self.column_prefs.reset()
        self._sync_column_selectors()
        self._rebuild_all_tables_for_columns()
        if saved:
            self.notify("Column visibility reset to defaults")
        else:
            self.notify("Columns reset for this session. Could not clear saved defaults.", severity="warning")

    def action_open_columns_tab(self) -> None:
        if self.is_sidebar_open:
            return
        current_page = self.query_one(ContentSwitcher).current
        if current_page == "columns_page":
            self._apply_columns_from_ui(return_to_prev=True)
        else:
            self._prev_tab = self.PAGE_TAB_MAP.get(current_page, "table")
            self._sync_column_selectors()
            self.query_one(ContentSwitcher).current = "columns_page"
            self.set_active_tab("columns_tab")

    def action_toggle_extra_columns(self) -> None:
        # Reloading the selectors here would discard pending column edits.
        if self._active_page() in {None, "columns_page"}:
            return
        saved = self.column_prefs.toggle_extra()
        self._sync_column_selectors()
        self._rebuild_all_tables_for_columns()
        if not saved:
            self.notify(
                "Columns changed for this session. Could not save them as default.",
                severity="warning",
            )

    # --- Sidebars Actions ---
    def action_toggle_options_sidebar(self) -> None:
        active = self.query_one(ContentSwitcher).current
        if active == "media_table_page":
            target_id = "options_sidebar"
        elif active == "post_table_page":
            target_id = "post_options_sidebar"
        else:
            return
        for ele in filter(
            lambda x: x.id != target_id, self.query("Sidebar.-show")
        ):
            ele.toggle_hidden()
            self.focus_table_if_hidden_in(ele)
        sidebar = self.query_one(f"#{target_id}")
        sidebar.toggle_hidden()
        self.focus_table_if_hidden_in(sidebar)
        self.update_toggle_labels()

    def action_toggle_download_sidebar(self) -> None:
        if self.query_one(ContentSwitcher).current != "media_table_page":
            return
        for ele in filter(
            lambda x: x.id != "download_option_sidebar", self.query("Sidebar.-show")
        ):
            ele.toggle_hidden()
            self.focus_table_if_hidden_in(ele)
        sidebar = self.query_one("#download_option_sidebar")
        sidebar.toggle_hidden()
        self.focus_table_if_hidden_in(sidebar)
        self.update_toggle_labels()

    def focus_table_if_hidden_in(self, sidebar) -> None:
        """Focus the table if the sidebar is hidden and has the focus.

        Textual moves focus off a hidden widget to one of its siblings, which
        are hidden too, so keys went to filter boxes no one could see.
        """
        focused = self.focused
        if (
            sidebar.has_class("-hidden")
            and focused is not None
            and sidebar in focused.ancestors
        ):
            active = self.query_one(ContentSwitcher).current
            self.set_focus(self.post_table if active == "post_table_page" else self.table)

    def update_toggle_labels(self) -> None:
        try:
            opt_open = self.query_one("#options_sidebar").has_class("-show")
            dl_open = self.query_one("#download_option_sidebar").has_class("-show")

            self.query_one("#label_opt_sidebar").update(
                f"Filters: [bold ansi_cyan]Ctrl+S[/bold ansi_cyan] [bold]({'Open' if opt_open else 'Closed'})[/bold]"
            )
            self.query_one("#label_dl_sidebar").update(
                f"Size Limits: [bold ansi_cyan]Ctrl+D[/bold ansi_cyan] [bold]({'Open' if dl_open else 'Closed'})[/bold]"
            )
            post_opt_open = self.query_one("#post_options_sidebar").has_class("-show")
            self.query_one("#label_post_opt_sidebar").update(
                f"Filters: [bold ansi_cyan]Ctrl+S[/bold ansi_cyan] [bold]({'Open' if post_opt_open else 'Closed'})[/bold]"
            )
        except NoMatches:
            pass

    def set_active_tab(self, active_btn_id: str):
        """Refresh the active tab and highlight its button."""
        if active_btn_id == "post_tab":
            # Also covers returning from Columns after a download completed.
            self._refresh_post_results()
        for btn_id in ["table", "post_tab", "cart", "console", "columns_tab"]:
            try:
                btn = self.query_one(f"#{btn_id}", Button)
                if btn_id == active_btn_id:
                    btn.variant = "primary"  # Natively turns the button blue!
                else:
                    btn.variant = "default"  # Returns the button to standard gray
            except Exception:
                pass

    # ==========================================
    # --- Pagination ---
    # ==========================================
    def update_pagination_btns(self, prefix: str, current_page: int, total_pages: int):
        """Dynamically hides/shows pagination buttons based on current page"""
        try:
            # .display = False completely removes the arrows from the screen!
            # We use > 1 so they only show up if you are on Page 2 or higher.
            self.query_one(f"#{prefix}_first").display = current_page > 1
            self.query_one(f"#{prefix}_prev").display = current_page > 1

            # We use < total_pages so they vanish when you hit the last page.
            self.query_one(f"#{prefix}_next").display = current_page < total_pages
            self.query_one(f"#{prefix}_last").display = current_page < total_pages
        except Exception as e:
            log.debug(f"Error updating pagination buttons: {e}")

    def handle_pagination(self, prefix, btn_id):
        rows = self._table_rows(prefix)
        num_page = self._per_page(prefix)
        if num_page is None:
            # If empty or invalid, force it back to 100
            num_page = AMOUNT_PER_PAGE
            self.query_one(f"#{prefix}_per_page_input").value = str(AMOUNT_PER_PAGE)

        action = btn_id.replace(f"{prefix}_", "")
        target_node = self.query_one(f"#{prefix}_page_input") if action == "go" else None
        target = target_node.value if target_node is not None else None
        if self.pagers[prefix].move(action, len(rows), num_page, target):
            target_node.value = ""  # Clear the jump box after action

        if prefix == "main":
            self.set_page()
            self.update_search_info()
        elif prefix == "post":
            self.set_post_page()
            self.update_post_search_info()
        else:
            self.update_cart_table()

    def _render_table_page(self, prefix, table, rows, styler) -> None:
        """Draw the current page of rows into table and update its page bar."""
        table.clear()
        num_page = self._per_page(prefix) or AMOUNT_PER_PAGE
        page, total_pages, start = self.pagers[prefix].layout(len(rows), num_page)
        for count, row_dict in enumerate(rows[start : start + num_page]):
            table.add_row(
                *styler(row_dict, table.ordered_columns_keys),
                height=None,
                key=str(row_dict["index"]),
                label=str(start + count + 1),
            )
        try:
            self.query_one(f"#{prefix}_page_label").update(
                f"Page {page} of {total_pages}"
            )
        except NoMatches as e:
            log.debug(f"Error updating {prefix} page label: {e}")
        self.update_pagination_btns(prefix, page, total_pages)

    def _table_rows(self, prefix) -> list:
        """All the rows a table pages through: filtered media or posts, or the
        cart."""
        if prefix == "main":
            return self._filtered_rows
        if prefix == "post":
            return self._filtered_post_rows
        return self.cart.cart_rows()

    def _current_page_rows(self, prefix) -> list:
        return self.pagers[prefix].page_rows(self._table_rows(prefix))

    # ==========================================
    # --- Cart: Add Actions (Additive Only) ---
    # ==========================================
    def _active_page(self):
        """The ContentSwitcher page showing, or None while a sidebar is open."""
        if self.is_sidebar_open:
            return None
        return self.query_one(ContentSwitcher).current

    def _after_media_added(self, changed=True) -> None:
        if changed:
            self.set_page()
            self.update_cart_info()

    def _after_posts_changed(self, cart_table=False) -> None:
        self.set_post_page()
        self.set_page()
        if cart_table:
            self.update_cart_table()
        self.update_cart_info()

    def action_select_current_page(self) -> None:
        active = self._active_page()
        if active == "media_table_page":
            self._after_media_added(self.cart.add(self._current_page_rows("main")))
        elif active == "post_table_page":
            self.cart.add_posts(self._current_page_rows("post"), new_only=False)
            self._after_posts_changed()

    def action_select_all_filtered(self) -> None:
        active = self._active_page()
        if active == "media_table_page":
            self._after_media_added(self.cart.add(self._filtered_rows))
        elif active == "post_table_page":
            self.cart.add_posts(self._filtered_post_rows, new_only=False)
            self._after_posts_changed()

    def action_select_unique_current_page(self) -> None:
        if self._active_page() == "media_table_page":
            self._after_media_added(self.cart.add_unique(self._current_page_rows("main")))

    def action_select_unique_all_filtered(self) -> None:
        if self._active_page() == "media_table_page":
            self._after_media_added(self.cart.add_unique(self._filtered_rows))

    def action_select_page_undownloaded(self) -> None:
        active = self._active_page()
        if active == "media_table_page":
            self.cart.add_undownloaded(self._current_page_rows("main"))
            self._after_media_added()
        elif active == "post_table_page":
            self.cart.add_posts(self._current_page_rows("post"), new_only=True)
            self._after_posts_changed()

    def action_select_all_undownloaded(self) -> None:
        active = self._active_page()
        if active == "media_table_page":
            self.cart.add_undownloaded(self._filtered_rows)
            self._after_media_added()
        elif active == "post_table_page":
            self.cart.add_posts(self._filtered_post_rows, new_only=True)
            self._after_posts_changed()

    # ==========================================
    # --- Cart: Clear Actions ---
    # ==========================================
    def _redraw_after_clear(self) -> None:
        self.set_page()
        self.sync_post_cart_states()
        self.set_post_page()
        self.update_cart_table()
        self.update_cart_info()

    def action_clear_current_page(self) -> None:
        active = self._active_page()
        if active is None:
            return
        if active == "media_table_page":
            self.cart.clear(self._current_page_rows("main"))
        elif active == "post_table_page":
            self.cart.clear_posts(self._current_page_rows("post"))
        elif active == "cart_page":
            self.cart.clear(self._current_page_rows("cart"))
        self._redraw_after_clear()

    def action_clear_all_filtered(self) -> None:
        active = self._active_page()
        if active == "media_table_page":
            self.cart.clear(self._filtered_rows)
            self.set_page()
            self.update_cart_table()
            self.update_cart_info()
        elif active == "post_table_page":
            self.cart.clear_posts(self._filtered_post_rows)
            self._after_posts_changed(cart_table=True)
        elif active == "cart_page":
            self.action_clear_entire_cart()  # Shift+C on the cart page nukes the cart

    def action_clear_entire_cart(self) -> None:
        """Nukes everything currently marked as [added] in the global table."""
        if self.is_sidebar_open:
            return
        self.cart.clear_all()
        self._redraw_after_clear()

    # ==========================================
    # --- Open the Download Folder (#424) ---
    # ==========================================
    def highlighted_row(self):
        """The table_data row under the main table's cursor, or None."""
        table = self.table
        if table.row_count == 0:
            return None
        try:
            key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        except Exception:
            return None
        return next(
            (row for row in self.table_data if str(row["index"]) == str(key)), None
        )

    def _button_creator(self):
        """The highlighted row's creator, else the table's only creator."""
        row = self.highlighted_row()
        if row is not None:
            return row.get("username")
        names = {row.get("username") for row in self.table_data}
        return names.pop() if len(names) == 1 else None

    def action_open_download_folder(self) -> None:
        if self._active_page() != "media_table_page":
            return
        self._open_target(lambda: open_folder.row_target(self.highlighted_row()))

    def open_creator_folder(self) -> None:
        self._open_target(
            lambda: open_folder.creator_target(self._button_creator())
        )

    def _open_target(self, get_target) -> None:
        """Open a folder; a notice with the path when that can't be done,
        never an error."""
        try:
            target = get_target()
        except Exception as E:
            log.debug(f"Couldn't work out the download folder: {E!r}")
            self.notify(
                f"Couldn't work out the download folder: {E}",
                title="Open Download Folder",
                severity="warning",
                markup=False,
            )
            return
        try:
            open_folder.open_target(target)
        except Exception as E:
            reason = str(E) or type(E).__name__
            log.debug(f"Couldn't open {target.folder}: {E!r}")
            self.notify(
                f"{reason}: {target.folder}",
                title="Open Download Folder",
                severity="warning",
                markup=False,
            )
            return
        if target.note:
            self.notify(
                f"{target.note}: {target.folder}",
                title="Open Download Folder",
                markup=False,
            )

    # --- Sending and stopping downloads ---
    def action_stop_downloads(self):
        stop.request()
        while True:
            try:
                key, row = row_queue.get_nowait()
            except queue.Empty:
                break
            self.update_cell_state(key, "[added]", "bold light_goldenrod2")
        self.update_cart_table()
        log.info("Stopping downloads; Part files are kept for Resume.")
        # An idle Stop must not prevent sending a new cart.
        from ofscraper.commands.check import downloads_pending

        if not downloads_pending():
            stop.clear()

    def add_to_row_queue(self):
        if stop.requested.is_set():
            self.notify("Downloads are stopping. Send again when they have stopped.")
            return
        cart = self.cart.take_for_download()

        self.set_page()
        self.update_cart_info()

        for ele in cart:
            row_queue.put(ele)
        if cart and self.is_running:
            self._lock_cart_options()
        log.info(f"Number of Downloads sent to queue {len(cart)}")

    def _lock_cart_options(self):
        from ofscraper.commands.check import downloads_pending

        options = self.query(
            "#cart_text_toggle, #cart_text_only_toggle, #download_size_min, #download_size_max"
        )
        if self.query_one("#cart_text_toggle").disabled:
            return
        options.set(disabled=True)
        self.notify("Text and size options are locked until downloads finish.")

        def unlock_when_idle():
            if not downloads_pending():
                options.set(disabled=False)
                timer.stop()

        timer = self.set_interval(0.25, unlock_when_idle)

    def update_cell_state(self, row_key, new_state, style=None):
        """Allows background threads to safely update the table state and UI"""
        if threading.get_ident() != self._thread_id:
            # Commit the result on the UI thread before the worker continues.
            # The redraw can wait, but retries must see the finished row now.
            if not self.is_running:
                self.cart.set_state(row_key, new_state)
                return
            try:
                self.call_from_thread(self._commit_result, row_key, new_state, style)
            except (RuntimeError, CancelledError):
                # The loop stopped after the running check.
                self.cart.set_state(row_key, new_state)
            return
        self.cart.set_state(row_key, new_state)
        self._draw_result(str(row_key), new_state, style)

    def _commit_result(self, row_key, new_state, style):
        # On the UI thread, where call_later is safe
        self.cart.set_state(row_key, new_state)
        # The result is already recorded if shutdown wins this race.
        with suppress(RuntimeError):
            self.call_later(self._draw_result, str(row_key), new_state, style)

    def _draw_result(self, row_key, new_state, style):
        try:
            # A retry or page change may have happened before this redraw.
            for row in self._current_page_rows("main"):
                if str(row["index"]) == row_key:
                    cart, downloaded = get_styled(row, ("download_cart", "downloaded"))
                    if style is not None and cart.plain == new_state:
                        cart.style = style
                    self.table.update_cell_at_key(row_key, "download_cart", cart)
                    # the column can be hidden
                    if "downloaded" in self.table.ordered_columns_keys:
                        self.table.update_cell_at_key(row_key, "downloaded", downloaded)
                    break
        except Exception:
            pass

        try:
            self.update_cart_info()
            self.update_search_info()
            if self.query_one(ContentSwitcher).current == "post_table_page":
                self._queue_post_refresh(new_state)
        except Exception:
            # the table can close while downloads sent from it finish (#425)
            pass

    # ==========================================
    # --- Media table ---
    # ==========================================
    def _sort_media(self) -> None:
        sort_media_rows(self.table_data, self.media_sort.key, self.media_sort.reverse)

    def init_sort(self):
        from ofscraper.classes.table.utils.names import get_col_names

        options = settings.get_settings()
        # the first that names a column: the main menu's --media-sort ("date")
        # and --db-sort values aren't table columns
        columns = set(get_col_names(show_extra=True))
        key = next(
            (k for k in (options.mediasort, options.db_sort) if k in columns), "number"
        )
        self.media_sort = SortState(key, bool(options.media_desc))
        self._sort_media()

    def reset_sort(self):
        self.media_sort = SortState("number")
        self._sort_media()

    def set_sort(self, label):
        with mutex:
            self.media_sort.toggle(label)
            self._sort_media()

    def set_filtered_rows(self) -> bool:
        return self._filter_runner()

    def _filter_runner(self) -> bool:
        try:
            with mutex:
                self._filtered_rows = filters.filter_media_rows(self.table_data, self.query_one)
        except filters.InvalidFilter as exc:
            self.notify(f"{exc} Keeping previous results.", severity="warning")
            return False
        return True

    def update_input(self, col_name, value):
        try:
            value = value.plain if isinstance(value, Text) else value
            targetNode = self.query_one(f"#{col_name}")
            targetNode.update_table_val(value)
        except Exception as E:
            log.debug(f"Couldn't set the {col_name} filter: {E!r}")

    def reset_all_inputs(self):
        for ele in get_input_names():
            try:
                self.query_one(f"#{ele}").reset()
            except Exception as E:
                log.debug(f"Couldn't reset the {ele} filter: {E!r}")

    def init_download_filter(self):
        if settings.get_settings().size_max:
            self.query_one("#download_size_max").update_table_val(
                settings.get_settings().size_max
            )
        if settings.get_settings().size_min:
            self.query_one("#download_size_min").update_table_val(
                settings.get_settings().size_min
            )

    def reset_table(self):
        self.reset_all_inputs()
        self.reset_sort()
        self._insert_visible_table()
        self.init_cart_table()
        self.update_cart_table()
        self.set_filtered_rows()
        self.pagers["main"].page = 1
        self.set_page()
        self.update_search_info()

    def update_table_sort(self, key):
        active_tab = self.query_one(ContentSwitcher).current
        if active_tab == "media_table_page" and not self.set_filtered_rows():
            return
        self.set_sort(key)
        if active_tab == "media_table_page":
            with mutex:
                self._filtered_rows = filters.in_table_order(
                    self.table_data, self._filtered_rows
                )
            self._insert_visible_table(self.query_one("#media_table"))
            self.set_page()
        elif active_tab == "cart_page":
            self._insert_visible_table(self.query_one("#cart_data_table"))
            self.update_cart_table()

    def filter_table(self) -> bool:
        if not self.set_filtered_rows():
            return False
        self.pagers["main"].page = 1
        self.set_page()
        self.update_search_info()
        return True

    def set_page(self):
        with mutex:
            self._render_table_page("main", self.table, self._filtered_rows, get_styled)

    def init_table(self):
        self.init_sort()
        self._insert_visible_table()
        self.set_filtered_rows()
        self.init_download_filter()
        self.set_page()
        self.update_search_info()
        self.update_cart_info()

    @staticmethod
    def _two_line_header(title: str) -> str:
        words = title.split()
        if len(words) <= 1:
            return f"\n{title}"
        best_idx = 1
        best_diff = float("inf")
        for i in range(1, len(words)):
            diff = abs(len(" ".join(words[:i])) - len(" ".join(words[i:])))
            if diff < best_diff:
                best_diff = diff
                best_idx = i
        return f"{' '.join(words[:best_idx])}\n{' '.join(words[best_idx:])}"

    def _configure_columns(
        self, table, cols, sortkey, reverse, min_width, fixed_widths
    ) -> None:
        """Clear table and add cols, marking the sort column with an arrow."""
        table.clear(True)
        table.fixed_rows = 0
        table.zebra_stripes = True
        table.header_height = 2
        for ele in cols:
            label = self._two_line_header(column_label(ele))
            header_width = max(len(line) for line in label.splitlines()) + 4
            width = fixed_widths.get(ele, max(min_width, header_width))
            if str(ele) == sortkey:
                label += " ▼" if reverse else " ▲"
            table.add_column(label, key=str(ele), width=width)

    def _insert_visible_table(self, target_table=None):
        self._configure_columns(
            target_table if target_table is not None else self.table,
            self.column_prefs.media,
            self.media_sort.key,
            self.media_sort.reverse,
            min_width=10,
            fixed_widths=self.MEDIA_COL_WIDTHS,
        )

    def update_search_info(self):
        num_page = self._per_page("main") or AMOUNT_PER_PAGE
        db_text, view_text = info.media_info(
            self.table_data,
            self._filtered_rows,
            self.pagers["main"].page,
            num_page,
            self.media_sort.key,
            self.media_sort.reverse,
        )
        try:
            self.query_one("#db_info_bar").update(db_text)
            self.query_one("#view_info_bar").update(view_text)
        except Exception as E:
            log.debug(f"Error updating the table info bars: {E!r}")

    # --- Cart table ---
    def init_cart_table(self):
        self._insert_visible_table(self.query_one("#cart_data_table"))

    def init_cart_toggles(self):
        args = settings.get_args()
        self.query_one("#cart_text_toggle").value = bool(args.text)
        self.query_one("#cart_text_only_toggle").value = bool(args.text_only)

    def update_cart_table(self):
        try:
            self._render_table_page(
                "cart",
                self.query_one("#cart_data_table"),
                self.cart.cart_rows(),
                get_styled,
            )
        except Exception as e:
            log.debug(f"Error updating cart table: {e}")

    def update_cart_info(self):
        cart_line = info.cart_info(*self.cart.counts())
        try:
            for widget in self.query(".global_cart_info"):
                widget.update(cart_line)
        except Exception as E:
            log.debug(f"Error updating the cart info: {E!r}")

    # ==========================================
    # --- Post table ---
    # ==========================================
    def sync_post_cart_states(self) -> None:
        self.cart.sync_posts()

    def _sort_posts(self) -> None:
        sort_post_rows(self.post_data, self.post_sort.key, self.post_sort.reverse)

    def action_inspect_post_media(self) -> None:
        if self._active_page() != "post_table_page":
            return
        ptable = self.post_table
        if ptable.row_count == 0:
            return
        try:
            key = ptable.coordinate_to_cell_key(ptable.cursor_coordinate).row_key.value
        except Exception:
            return
        # an invalid filter keeps the post table, and the boxes as they were
        post_id = self.query_one("#post_id_input", Input)
        username = self.query_one("#username")
        previous = post_id.value, username.value
        prow = next((r for r in self.post_data if str(r["index"]) == str(key)), None)
        if not prow:
            return
        self.query_one("#username").select_exact(post_key(prow)[1])
        self.query_one("#post_id").update_table_val(str(prow["post_id"]))
        if not self.filter_table():
            post_id.value, username.value = previous
            return
        self.query_one(ContentSwitcher).current = "media_table_page"
        self.set_active_tab("table")

    def init_post_table(self) -> None:
        self._insert_post_visible_table()
        self._refresh_post_results()

    def _queue_post_refresh(self, state: str) -> None:
        # Several media can finish in the same UI turn, including copies
        # shared by multiple posts. Sync and redraw their posts together.
        if state == "[downloaded]":
            self._post_metrics_changed = True
        if not self._post_refresh_pending:
            self._post_refresh_pending = self.call_later(self._flush_post_updates)

    def _flush_post_updates(self) -> None:
        self._post_refresh_pending = False
        metrics_changed = self._post_metrics_changed
        self._post_metrics_changed = False
        if not self.is_running:
            return
        switcher = self.query_one_optional(ContentSwitcher)
        if switcher is None or switcher.current != "post_table_page":
            return
        if metrics_changed:
            self._refresh_post_results()
            return

        # Skipped, failed and stopped transfers only affect the cart column.
        with mutex:
            self.sync_post_cart_states()
        table = self.post_table
        for row in self._current_page_rows("post"):
            key = str(row["index"])
            if key not in table.rows:
                continue
            if table.get_cell(key, "download_cart").plain != row["download_cart"]:
                (cell,) = get_post_styled(row, ("download_cart",))
                table.update_cell_at_key(key, "download_cart", cell)

    def _refresh_post_results(self) -> None:
        table = self.post_table
        cursor, offset = table.cursor_coordinate, table.scroll_offset
        try:
            selected = table.coordinate_to_cell_key(cursor).row_key.value if table.row_count else None
        except Exception:
            selected = None
        editing = self.query_one("#post_options_sidebar").has_class("-show")
        with mutex:
            self.sync_post_cart_states()
            self._sort_posts()
            # The last applied results, in the new order: kept while the
            # sidebar holds a draft or an applied filter no longer parses
            self._filtered_post_rows = filters.in_table_order(
                self.post_data, self._filtered_post_rows
            )
        if not editing:
            # Quietly: a background refresh can run many times, and the
            # filter's own Apply already said what was wrong
            self._post_filter_runner(notify=False)
        pager = self.pagers["post"]
        prev_page = pager.page
        row_index = None
        if selected is not None and self._filtered_post_rows:
            # Follow the same post through sorting and filtering. If it left
            # the results, keep its position, clamped to the last result.
            size = self._per_page("post") or AMOUNT_PER_PAGE
            previous = (pager.page - 1) * (pager.shown_per_page or size) + cursor.row
            position = next(
                (i for i, row in enumerate(self._filtered_post_rows) if str(row["index"]) == selected),
                min(previous, len(self._filtered_post_rows) - 1),
            )
            page, row_index = divmod(position, size)
            pager.page = page + 1
        self.set_post_page()
        if row_index is not None and table.row_count:
            table.move_cursor(row=row_index, column=cursor.column)
            if row_index == cursor.row and pager.page == prev_page:
                table.scroll_to(*offset, animate=False)
        self.update_post_search_info()

    def _insert_post_visible_table(self) -> None:
        self._configure_columns(
            self.post_table,
            self.column_prefs.post,
            self.post_sort.key,
            self.post_sort.reverse,
            min_width=10,
            fixed_widths=self.POST_COL_WIDTHS,
        )

    def update_post_table_sort(self, key: str) -> None:
        if not self._post_filter_runner():
            return
        with mutex:
            self.post_sort.toggle(key)
            self._sort_posts()
            self._filtered_post_rows = filters.in_table_order(self.post_data, self._filtered_post_rows)
        self._insert_post_visible_table()
        self.set_post_page()
        self.update_post_search_info()

    def _post_filter_runner(self, notify=True) -> bool:
        try:
            with mutex:
                self._filtered_post_rows = filters.filter_post_rows(self.post_data, self.query_one)
        except filters.InvalidFilter as exc:
            if notify:
                self.notify(f"{exc} Keeping previous results.", severity="warning")
            return False
        return True

    def filter_post_table(self) -> bool:
        if not self._post_filter_runner():
            return False
        self.pagers["post"].page = 1
        self.set_post_page()
        self.update_post_search_info()
        return True

    def reset_post_table(self) -> None:
        for wid in filters.POST_FILTER_IDS:
            try:
                self.query_one(f"#{wid}").reset()
            except Exception:
                pass
        with mutex:
            self.post_sort = SortState("number")
            self._sort_posts()
        self._insert_post_visible_table()
        self._post_filter_runner()
        self.pagers["post"].page = 1
        self.set_post_page()
        self.update_post_search_info()

    def set_post_page(self) -> None:
        with mutex:
            self._render_table_page(
                "post", self.post_table, self._filtered_post_rows, get_post_styled
            )

    def update_post_search_info(self) -> None:
        try:
            posts_text, view_text = info.post_info(
                self.post_data,
                self._filtered_post_rows,
                self.pagers["post"].page,
                self._per_page("post") or AMOUNT_PER_PAGE,
                self.post_sort.key,
                self.post_sort.reverse,
            )
            self.query_one("#post_info_bar").update(posts_text)
            self.query_one("#post_view_info_bar").update(view_text)
        except Exception:
            pass

    @property
    def post_table(self):
        return self.query_one("#post_table")

    @property
    def table(self):
        return self.query_one("#media_table")

    @property
    def is_sidebar_open(self) -> bool:
        """Checks if any sidebar is currently visible."""
        page = self.query_one(ContentSwitcher).current
        return bool(page and self.query(f"#{page} Sidebar.-show"))


app = InputApp()
