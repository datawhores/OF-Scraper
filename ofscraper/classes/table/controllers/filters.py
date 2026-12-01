"""Filter media and post rows by the values in the filter sidebars.

``query_one`` is the app's widget lookup; each filter widget has a
``compare(value)`` method. A filter that can't be found or raises is left out.
"""

import logging

from ofscraper.classes.table.utils.names import get_col_names

log = logging.getLogger("shared")

# media columns with no filter of their own
UNFILTERED_MEDIA_COLUMNS = frozenset({"number", "download_cart", "other_posts_with_media"})

# post filter widget id -> the row value it compares
POST_FILTERS = (
    ("post_text", lambda r: str(r.get("text", ""))),
    ("post_post_id", lambda r: str(r.get("post_id", ""))),
    ("post_price", lambda r: str(r.get("_sort_total_cost", 0))),
    ("post_post_date", lambda r: str(r.get("post_date", ""))),
    ("post_unlocked", lambda r: str(r.get("unlocked", ""))),
    ("post_responsetype", lambda r: str(r.get("responsetype", ""))),
    ("post_username", lambda r: str(r.get("username", ""))),
)

# every post filter widget, for Clear Filters
POST_FILTER_IDS = (
    "post_text",
    "post_post_id",
    "post_min_new_media",
    "post_price",
    "post_post_date",
    "post_unlocked",
    "post_mediatype",
    "post_responsetype",
    "post_username",
)


def filter_media_rows(rows: list, query_one) -> list:
    for name in get_col_names():
        if name in UNFILTERED_MEDIA_COLUMNS:
            continue
        try:
            node = query_one(f"#{name}")
            rows = [row for row in rows if node.compare(str(row.get(name, "")))]
        except Exception as E:
            log.debug(f"Error filtering {name}: {str(E)}")
    return rows


def filter_post_rows(rows: list, query_one) -> list:
    rows = list(rows)
    for widget_id, value in POST_FILTERS:
        try:
            node = query_one(f"#{widget_id}")
            rows = [r for r in rows if node.compare(value(r))]
        except Exception:
            pass
    try:
        min_new = query_one("#post_min_new_media_input").value
        if min_new and str(min_new).isnumeric():
            rows = [r for r in rows if int(r.get("new_media", 0)) >= int(min_new)]
    except Exception:
        pass
    try:
        mfield = query_one("#post_mediatype")
        rows = [r for r in rows if mfield.compare(r.get("_mediatypes", set()))]
    except Exception:
        pass
    return rows
