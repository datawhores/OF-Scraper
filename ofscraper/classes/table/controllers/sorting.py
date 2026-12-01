"""Sort state and sort order for the check table's media and post rows."""

import arrow

from ofscraper.classes.table.fields.timefield import hms_to_seconds

# post columns that sort as whole numbers
POST_INT_COLUMNS = frozenset(
    {
        "post_id",
        "total_media",
        "new_media",
        "photos",
        "new_photos",
        "videos",
        "new_videos",
        "audios",
        "new_audios",
        "shared_bundles",
    }
)


class SortState:
    """The column a table is sorted by and its direction."""

    def __init__(self, key=None, reverse=False):
        self.key = key
        self.reverse = reverse

    def toggle(self, key) -> None:
        """Sort by ``key``: ascending for a new column, flipped for the same
        one."""
        if self.key and key == self.key:
            self.reverse = not self.reverse
        else:
            self.key = key
            self.reverse = False


def _group(is_empty: bool, reverse: bool) -> int:
    # empty values go last in either direction
    if reverse:
        return 0 if is_empty else 1
    return 1 if is_empty else 0


def media_sort_key(key, reverse):
    def sort_key_func(x):
        is_empty = False
        sort_val = 0
        raw_val = x.get(key)
        if key == "length" and raw_val in {"N/A", "N\\A"}:
            is_empty = True
        elif key == "post_date" and str(raw_val) == "Probably Deleted":
            is_empty = True
        elif key == "price" and str(raw_val or "").strip().lower() in {"unlocked", "n/a", "n\\a"}:
            is_empty = True

        if not is_empty:
            if key == "number":
                # "number" restarts for each creator; "index" runs on
                # through all of them, so sorting by it keeps each
                # creator's rows together instead of A1, B1, A2, B2
                sort_val = int(x.get("index") or 0)
            elif key == "post_media_count":
                sort_val = int(raw_val or 0)
            elif key == "price":
                price_str = str(raw_val or "").strip().lstrip("$").replace(",", "")
                sort_val = 0.0 if price_str.lower() in {"", "free"} else float(price_str)
            elif key == "length":
                sort_val = hms_to_seconds(raw_val)
            elif key == "post_date":
                sort_val = arrow.get(raw_val).timestamp()
            elif key in {"post_id", "media_id"}:
                sort_val = int(raw_val or 0)
            elif key == "other_posts_with_media":
                sort_val = len(raw_val or [])
            else:
                sort_val = str(raw_val or "")

        return (_group(is_empty, reverse), sort_val)

    return sort_key_func


def sort_media_rows(rows: list, key, reverse: bool) -> None:
    """Sort media rows in place by ``key``."""
    rows.sort(key=media_sort_key(key, reverse), reverse=reverse)


def post_sort_key(key, reverse):
    sort_attr = f"_sort_{key}"

    def sort_key_func(x):
        if sort_attr in x:
            val = x[sort_attr]
            is_empty = val == float("inf")
            return (_group(is_empty, reverse), 0 if is_empty else val)
        raw = x.get(key)
        if key == "post_date":
            is_empty = str(raw) == "Probably Deleted"
            return (_group(is_empty, reverse), 0 if is_empty else arrow.get(raw).timestamp())
        if key == "number":
            # "number" restarts for each creator; "index" runs on through
            # all of them, so sorting by it keeps each creator's posts together
            return (0, int(x.get("index") or 0))
        if key in POST_INT_COLUMNS:
            return (0, int(raw or 0))
        return (0, str(raw or ""))

    return sort_key_func


def sort_post_rows(rows: list, key, reverse: bool) -> None:
    """Sort post rows in place by ``key``."""
    rows.sort(key=post_sort_key(key, reverse), reverse=reverse)
