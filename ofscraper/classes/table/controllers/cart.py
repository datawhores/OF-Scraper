"""Cart rules for the check table's media and post rows.

The cart is the media rows whose ``download_cart`` is ``[added]``. A post row
has no cart state of its own: its ``download_cart`` is worked out from its
media rows by ``sync_posts``.
"""

from ofscraper.classes.table.utils.post_metrics import update_new_metrics

ADDED = "[added]"
DOWNLOADING = "[downloading]"
DOWNLOADED = "[downloaded]"
EMPTY = "[]"
NOT_UNLOCKED = "Not Unlocked"

# cart states a media row can be added to the cart from
ELIGIBLE_CART_STATES = frozenset({EMPTY, DOWNLOADED, "[failed]", "[stopped]", "[skipped]"})
# the same for the "new" actions, which leave downloaded rows out
UNDOWNLOADED_CART_STATES = ELIGIBLE_CART_STATES - {DOWNLOADED}


def is_eligible_media(row) -> bool:
    """Whether a media row can go in the cart: unlocked and a known type."""
    return bool(row.get("unlocked")) and row.get("download_type") != "unknown"


def post_key(row: dict) -> tuple:
    return (str(row.get("post_id")), str(row.get("username") or "").lower())


def _owned_media(index, *, include_pending=False):
    """Index completed media by creator and by individual post for --allow-dupes."""
    owned = {}
    for key, rows in index.items():
        for row in rows:
            if row.get("downloaded") or (
                include_pending and row["download_cart"] in {ADDED, DOWNLOADING}
            ):
                owned.setdefault(key, set()).add(row.get("media_id"))
                owned.setdefault(key[1], set()).add(row.get("media_id"))
    return owned


def _scope(prow):
    key = post_key(prow)
    return key if prow.get("_per_post") else key[1]


class CartController:
    """Adds media rows to the cart, takes them out, and sends them.

    ``get_media`` and ``get_posts`` return the app's current row lists; they
    are called each time because the app replaces those lists.

    The add methods return whether there was anything to look at, so the app
    can skip a redraw when an action had no rows.
    """

    def __init__(self, get_media, get_posts=lambda: []):
        self._get_media = get_media
        self._get_posts = get_posts

    @property
    def media(self) -> list:
        return self._get_media()

    # --- reading the cart ---
    def cart_rows(self) -> list:
        return [row for row in self.media if row["download_cart"] == ADDED]

    def counts(self) -> tuple[int, int]:
        """(rows in the cart, rows downloading)."""
        queued = len(self.cart_rows())
        downloading = sum(1 for row in self.media if row["download_cart"] == DOWNLOADING)
        return queued, downloading

    # --- media rows ---
    def toggle_media(self, row) -> bool:
        """Add or remove one media row. False when it didn't change: it can't
        go in the cart, or it's downloading."""
        if not is_eligible_media(row):
            return False
        current = row["download_cart"]
        if current in ELIGIBLE_CART_STATES:
            row["download_cart"] = ADDED
        elif current == ADDED:
            row["download_cart"] = EMPTY
        else:
            return False
        return True

    def add(self, rows: list) -> bool:
        if not rows:
            return False
        for row in rows:
            if is_eligible_media(row) and row["download_cart"] in ELIGIBLE_CART_STATES:
                row["download_cart"] = ADDED
        return True

    def add_unique(self, rows: list) -> bool:
        """Add rows whose media id isn't in the cart or downloading yet."""
        if not rows:
            return False
        eligible = [
            r
            for r in rows
            if r["download_cart"] in ELIGIBLE_CART_STATES and is_eligible_media(r)
        ]
        if not eligible:
            return False
        cart_ids = {
            r["media_id"] for r in self.media if r["download_cart"] in {ADDED, DOWNLOADING}
        }
        for row in eligible:
            if row["media_id"] not in cart_ids:
                row["download_cart"] = ADDED
                cart_ids.add(row["media_id"])
        return True

    def add_undownloaded(self, rows: list) -> None:
        """Add the rows that aren't downloaded yet."""
        for row in rows:
            if (
                is_eligible_media(row)
                and not row["downloaded"]
                and row["download_cart"] in UNDOWNLOADED_CART_STATES
            ):
                row["download_cart"] = ADDED

    def clear(self, rows: list) -> None:
        for row in rows:
            if row["download_cart"] == ADDED:
                row["download_cart"] = EMPTY

    def clear_all(self) -> None:
        self.clear(self.media)

    def take_for_download(self) -> list[tuple[str, dict]]:
        """Mark every row in the cart downloading; return (key, row) for each."""
        sent = []
        for row in self.media:
            if row["download_cart"] == ADDED:
                row["_send_id"] = row.get("_send_id", 0) + 1
                row["download_cart"] = DOWNLOADING
                sent.append((str(row["index"]), row))
        return sent

    def set_state(self, row_key, new_state):
        """Set one row's cart state; return its downloaded value, or None if
        no row has that key."""
        for row in self.media:
            if str(row["index"]) == str(row_key):
                row["download_cart"] = new_state
                # A skip (size limits or a script) isn't recorded as
                # downloaded in the database (#326), so it isn't here either
                if new_state == DOWNLOADED:
                    row["downloaded"] = True
                return row["downloaded"]
        return None

    # --- post rows ---
    def media_by_post(self) -> dict:
        # one pass over the media rows; looking each post up in this index
        # keeps a sync of many posts from scanning every media row per post
        index = {}
        for r in self.media:
            index.setdefault(post_key(r), []).append(r)
        return index

    def media_for_post(self, prow: dict, index: dict | None = None) -> list[dict]:
        if index is None:
            index = self.media_by_post()
        return index.get(post_key(prow), [])

    def sync_posts(self) -> None:
        """Work out each post row's cart state from its media rows."""
        index = self.media_by_post()
        completed = _owned_media(index)
        for prow in self._get_posts():
            items = prow.get("_new_items")
            if items:
                finished = items.keys() & completed.get(_scope(prow), set())
                if finished:
                    for media_id in finished:
                        del items[media_id]
                    update_new_metrics(prow)
            if not prow.get("unlocked"):
                prow["download_cart"] = NOT_UNLOCKED
                continue
            eligible = [r for r in self.media_for_post(prow, index) if is_eligible_media(r)]
            if not eligible:
                prow["download_cart"] = NOT_UNLOCKED
                continue
            added = sum(1 for r in eligible if r["download_cart"] == ADDED)
            downloading = sum(1 for r in eligible if r["download_cart"] == DOWNLOADING)
            downloaded = sum(1 for r in eligible if r.get("downloaded"))
            if downloading:
                prow["download_cart"] = DOWNLOADING
            elif added > 0:
                prow["download_cart"] = f"[added ({added}/{len(eligible)})]"
            elif downloaded == len(eligible):
                prow["download_cart"] = DOWNLOADED
                # The cart may cover only a subset of a post's items.
                # Count any remaining items outside the cart as new.
                prow["new_media"] = len(items or ())
            else:
                prow["download_cart"] = EMPTY

    def toggle_post(self, prow: dict) -> None:
        """Take a post's media out of the cart if any is in it, else add it."""
        if not prow.get("unlocked"):
            return
        eligible = [r for r in self.media_for_post(prow) if is_eligible_media(r)]
        if not eligible:
            return
        if any(r["download_cart"] == ADDED for r in eligible):
            self.clear(eligible)
        else:
            for r in eligible:
                if r["download_cart"] in ELIGIBLE_CART_STATES:
                    r["download_cart"] = ADDED
        self.sync_posts()

    def add_posts(self, post_rows: list, new_only: bool = False) -> None:
        index = self.media_by_post()
        allowed = UNDOWNLOADED_CART_STATES if new_only else ELIGIBLE_CART_STATES
        owned = _owned_media(index, include_pending=True) if new_only else {}
        for prow in post_rows:
            if not prow.get("unlocked"):
                continue
            items = prow.get("_new_items")
            taken = owned.setdefault(_scope(prow), set()) if new_only else None
            for r in self.media_for_post(prow, index):
                if not is_eligible_media(r) or r["download_cart"] not in allowed:
                    continue
                if new_only:
                    mid = r["media_id"]
                    if mid in taken or (items is not None and mid not in items):
                        continue
                    taken.add(mid)
                r["download_cart"] = ADDED
        self.sync_posts()

    def clear_posts(self, post_rows: list) -> None:
        index = self.media_by_post()
        for prow in post_rows:
            self.clear(self.media_for_post(prow, index))
        self.sync_posts()
