"""Which columns the media and post tables show, and the saved default."""

import ofscraper.utils.cache.cache as cache
from ofscraper.classes.table.utils.names import (
    EXTRA_COLUMNS,
    PINNED_COLUMNS,
    POST_EXTRA_COLUMNS,
    get_col_names,
    get_post_col_names,
)

EXTRA_COLUMNS_CACHE_KEY = "check_table_show_extra_columns"
MEDIA_COLS_CACHE_KEY = "check_table_visible_media_cols"
POST_COLS_CACHE_KEY = "check_table_visible_post_cols"


def normalize(cols, all_cols) -> list:
    """The pinned columns, then the chosen ones, in table order."""
    chosen = set(cols or [])
    out = [c for c in PINNED_COLUMNS if c in all_cols]
    for c in all_cols:
        if c not in PINNED_COLUMNS and c in chosen:
            out.append(c)
    return out


class ColumnPrefs:
    """The visible media and post columns, and whether the extra media
    columns (h) are showing."""

    def __init__(self):
        self.show_extra = False
        self.media = list(get_col_names(show_extra=False))
        self.post = list(get_post_col_names(show_extra=False))

    def load(self) -> None:
        """Read the saved columns; the defaults where nothing is saved."""
        try:
            self.show_extra = cache.get(EXTRA_COLUMNS_CACHE_KEY, default=False) is True
        except Exception:
            self.show_extra = False
        all_media = list(get_col_names(show_extra=True))
        all_post = list(get_post_col_names(show_extra=True))
        saved_media = None
        saved_post = None
        try:
            saved_media = cache.get(MEDIA_COLS_CACHE_KEY, default=None)
            saved_post = cache.get(POST_COLS_CACHE_KEY, default=None)
        except Exception:
            pass
        if isinstance(saved_media, (list, tuple, set)):
            self.media = normalize(saved_media, all_media)
            self._match_extra_flag()
        else:
            self.media = list(get_col_names(show_extra=self.show_extra))
        if isinstance(saved_post, (list, tuple, set)):
            self.post = normalize(saved_post, all_post)
        else:
            # Audio columns are always excluded by default
            self.post = list(get_post_col_names(show_extra=False))

    def _match_extra_flag(self) -> None:
        # h shows the extra columns when the flag is off and hides them when
        # it is on, so the flag must say whether they are showing now, or the
        # next h press changes nothing
        self.show_extra = EXTRA_COLUMNS <= set(self.media)

    def save(self, *, reset=False) -> bool:
        try:
            return all(
                cache.set(key, value) is not False
                for key, value in (
                    (MEDIA_COLS_CACHE_KEY, None if reset else list(self.media)),
                    (POST_COLS_CACHE_KEY, None if reset else list(self.post)),
                    (EXTRA_COLUMNS_CACHE_KEY, self.show_extra),
                )
            )
        except Exception:
            return False

    def apply(self, media_selected, post_selected, save: bool = False) -> None:
        """Show the columns picked on the Columns tab."""
        self.media = normalize(media_selected, list(get_col_names(show_extra=True)))
        self.post = normalize(post_selected, list(get_post_col_names(show_extra=True)))
        self._match_extra_flag()
        if save:
            self.save()

    def toggle_extra(self) -> bool:
        """Show the extra media columns, or hide them if they're showing."""
        self.show_extra = not self.show_extra
        self.media = self._with_extras(self.media)
        # whether it was saved: the columns change for this session either way
        try:
            writes = []
            saved = cache.get(MEDIA_COLS_CACHE_KEY)
            if isinstance(saved, (list, tuple, set)):
                writes.append((MEDIA_COLS_CACHE_KEY, self._with_extras(saved)))
            writes.append((EXTRA_COLUMNS_CACHE_KEY, self.show_extra))
            return all(cache.set(key, value) is not False for key, value in writes)
        except Exception:
            return False

    def _with_extras(self, columns):
        current = set(columns)
        if self.show_extra:
            current |= EXTRA_COLUMNS
        else:
            current -= EXTRA_COLUMNS
        return normalize(current, list(get_col_names(show_extra=True)))

    def reset(self) -> bool:
        """Forget the saved default and show the default columns."""
        self.show_extra = False
        all_media = list(get_col_names(show_extra=True))
        all_post = list(get_post_col_names(show_extra=True))
        self.media = normalize([c for c in all_media if c not in EXTRA_COLUMNS], all_media)
        self.post = normalize([c for c in all_post if c not in POST_EXTRA_COLUMNS], all_post)
        return self.save(reset=True)
