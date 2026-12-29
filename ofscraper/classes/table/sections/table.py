import logging
import re
from typing import ClassVar

from rich.cells import cell_len
from rich.text import Text
from textual.coordinate import Coordinate
from textual.widgets import DataTable
from textual.widgets.data_table import CellDoesNotExist, ColumnKey

from ofscraper.classes.table.utils.lock import mutex
from ofscraper.classes.table.utils.names import get_col_names, get_post_col_names

log = logging.getLogger("shared")


class DataTableExtended(DataTable):
    # Only widen auto-width columns when the new text exceeds content_width:
    # passing update_width=True unconditionally makes Textual rescan every row
    # in the column whenever a narrower value is written (O(N^2) on large tables).
    def _needs_widen(self, col_key, text: Text) -> bool:
        column = self.columns.get(
            ColumnKey(col_key) if isinstance(col_key, str) else col_key
        )
        if column is None or not column.auto_width:
            return False
        lines = text.plain.splitlines()
        width = max((cell_len(line) for line in lines), default=0)
        return width > column.content_width

    def _column_key_at(self, coord):
        if not self.is_valid_coordinate(coord):
            return None
        return self._column_locations.get_key(coord[1])

    def update_cell_at_coord(self, coords, value):
        self._update_cells(
            coords,
            value,
            lambda coord, text: self.update_cell_at(
                coord,
                text,
                update_width=self._needs_widen(self._column_key_at(coord), text),
            ),
        )

    def update_cell_at_key(self, keys, col_key, value):
        self._update_cells(
            keys,
            value,
            lambda key, text: self.update_cell(
                key,
                col_key,
                text,
                update_width=self._needs_widen(col_key, text),
            ),
        )

    def _update_cells(self, targets, value, update):
        """Update each target cell, skipping rows a refresh has removed."""
        text = value if isinstance(value, Text) else Text(value)
        with mutex:
            for target in targets if isinstance(targets, list) else [targets]:
                try:
                    update(target, text)
                except CellDoesNotExist as E:
                    log.debug(f"Skipped a cell update for a removed row: {E}")
                except Exception:
                    log.warning(
                        f"Could not update table cell {target!r}", exc_info=True
                    )

    # columns a right-click copies from
    COPY_COLUMNS: ClassVar[set[str]] = {"username", "other_posts_with_media"}

    async def _on_click(self, event):
        # a right-click on one of those cells copies it and doesn't select
        # it. Textual runs DataTable's own handler after this one, unless
        # it's prevented
        if event.button == 3 and self._copy_cell(event):
            event.prevent_default()
            event.stop()

    def _copy_cell(self, event):
        meta = event.style.meta
        row, column = meta.get("row", -1), meta.get("column", -1)
        if row < 0 or column < 0 or meta.get("out_of_bounds", False):
            return False
        if self.ordered_columns_keys[column] not in self.COPY_COLUMNS:
            return False
        coordinate = Coordinate(row, column)
        value = self.get_cell_at(coordinate)
        shown = value.plain if isinstance(value, Text) else str(value)
        # a list of post ids is shown as [1, 2]: copy the id under the
        # pointer, or 1, 2 when the click isn't on one
        text = self._clicked_entry(event, coordinate, shown) or (
            shown.strip().strip("[]").strip()
        )
        if not text or text == "—":
            return False
        self.app.copy_to_clipboard(text)
        self.app.notify(f"Copied {text}", markup=False)
        return True

    def _clicked_entry(self, event, coordinate, shown):
        """The comma-separated entry of a cell's text that was clicked."""
        try:
            start = self._get_cell_region(coordinate).x + self.cell_padding
            index = int(event.x + self.scroll_x) - start
        except Exception:
            return None
        for entry in re.finditer(r"[^\s,\[\]]+", shown):
            if entry.start() <= index < entry.end():
                return entry.group()
        return None

    @property
    def ordered_columns_keys(self):
        return list(map(lambda x:x.key.value,self.ordered_columns))





def get_styled(row, columns=None):
    styled_row = []
    for key in get_col_names() if columns is None else columns:
        if key in ["length", "post_date"]:
            raw = str(row[key])
            if key == "post_date" and raw == "Probably Deleted":
                styled_row.append(Text("Deleted?", style="dim white"))
            else:
                styled_row.append(Text(raw, style="bold deep_sky_blue1"))
        elif key =="download_cart":
            val = str(row[key])
            if val == "[downloaded]":
                style = "bold green"
            elif val == "[stopped]":
                style = "bold cyan"
            elif val == "[failed]":
                style = "bold red"
            elif val == "[skipped]":
                style = "bold bright_yellow"
            elif val == "[downloading]":
                style = "bold dark_orange"
            else:
                style = "bold light_goldenrod2" # For [], [added], and Not Unlocked

            styled_row.append(
                Text(val, style=style)
            )
        elif key=="text":
            styled_row.append(
                Text(str(row[key]), style="bold dark_sea_green1")
            )
        elif key == "download_type":
            val = str(row[key])
            if val == "unknown" and not row.get("unlocked"):
                # a locked item has no link yet; only the label changes, so the
                # filters and the cart still see "unknown"
                styled_row.append(Text("protected", style="bold yellow"))
            elif val == "protected":
                styled_row.append(Text(val, style="bold yellow"))
            elif val == "unknown":
                styled_row.append(Text(val, style="dim white"))
            else:
                styled_row.append(Text(val, style="bold medium_spring_green"))
        elif  key=="number":
            styled_row.append(
                Text(str(row[key]), style="bold bright_white")
            )


        elif isinstance(row[key],str):
            styled_row.append(
                Text(str(row[key]), style="bold medium_spring_green")
            )
        elif isinstance(row[key],bool):
            styled_row.append(
                Text(str(row[key]), style="bold plum1")
            )
        elif isinstance(row[key], list):
            if not row[key]:
                styled_row.append(Text("—", style="dim white"))
            else:
                styled_row.append(Text(str(row[key]), style="bold bright_white"))
        elif isinstance(row[key], int):
            styled_row.append(
                Text(str(row[key]), style="bold bright_white")
            )

        else:
            styled_row.append(Text(str(row[key]), style="bold white"))
    return styled_row







def get_post_styled(row, columns=None):
    styled_row = []
    for key in get_post_col_names() if columns is None else columns:
        val = row.get(key, "")
        if key in ["video_length", "new_video_length", "audio_length", "new_audio_length", "post_date"]:
            sval = str(val)
            if key == "post_date" and sval == "Probably Deleted":
                styled_row.append(Text("Deleted?", style="dim white"))
            else:
                styled_row.append(Text(sval, style="bold deep_sky_blue1"))
        elif key == "download_cart":
            sval = str(val)
            if sval == "[downloaded]":
                style = "bold green"
            elif sval == "[stopped]":
                style = "bold cyan"
            elif sval == "[failed]":
                style = "bold red"
            elif sval == "[skipped]":
                style = "bold bright_yellow"
            elif sval == "[downloading]":
                style = "bold dark_orange"
            else:
                style = "bold light_goldenrod2"
            styled_row.append(Text(sval, style=style))
        elif key.startswith("new_cost_") or key.startswith("cost_per_") or key == "total_cost":
            sval = str(val)
            style = "dim white" if sval in {"N/A", "All Dupes"} else "bold gold1"
            styled_row.append(Text(sval, style=style))
        elif key in {"new_media", "new_photos", "new_videos", "new_audios"}:
            styled_row.append(Text(str(val), style="bold bright_green"))
        elif key == "text":
            styled_row.append(Text(str(val), style="bold dark_sea_green1"))
        elif key == "number":
            styled_row.append(Text(str(val), style="bold bright_white"))
        elif isinstance(val, bool):
            styled_row.append(Text(str(val), style="bold plum1"))
        elif isinstance(val, list):
            if not val:
                styled_row.append(Text("—", style="dim white"))
            else:
                styled_row.append(Text(str(val), style="bold bright_white"))
        elif isinstance(val, (int, float)):
            styled_row.append(Text(str(val), style="bold bright_white"))
        else:
            styled_row.append(Text(str(val), style="bold medium_spring_green"))
    return styled_row
