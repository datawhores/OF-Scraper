"""Page state for one of the check table's tables."""

from ofscraper.classes.table.const import AMOUNT_PER_PAGE


def total_pages(n_rows: int, per_page: int) -> int:
    return max((n_rows + per_page - 1) // per_page, 1)


class Pager:
    """The current page of one table and the page size it was drawn with."""

    def __init__(self):
        self.page = 1
        # page size the table was last drawn with; None until it is drawn
        self.shown_per_page = None

    def page_rows(self, rows: list) -> list:
        """The rows on the current page, as drawn."""
        size = self.shown_per_page or AMOUNT_PER_PAGE
        start = (self.page - 1) * size
        return rows[start : start + size]

    def move(self, action: str, n_rows: int, per_page: int, target=None) -> bool:
        """Go to the first, prev, next or last page, or to page ``target`` for
        "go". Returns True when ``target`` was a page number and was used."""
        last = total_pages(n_rows, per_page)
        page = self.page
        jumped = False
        if action == "first":
            page = 1
        elif action == "prev":
            page = max(1, page - 1)
        elif action == "next":
            page = min(last, page + 1)
        elif action == "last":
            page = last
        elif action == "go" and target and str(target).isnumeric():
            page = min(last, max(1, int(target)))
            jumped = True
        self.page = min(last, max(1, page))
        return jumped

    def layout(self, n_rows: int, per_page: int) -> tuple[int, int, int]:
        """Record a redraw at ``per_page`` rows a page.

        The page number is pulled back to the last page when rows have shrunk,
        and up to page 1 if it is below it. Returns (page, total pages, index
        of the page's first row).
        """
        self.shown_per_page = per_page
        last = total_pages(n_rows, per_page)
        self.page = max(1, min(self.page, last))
        return self.page, last, (self.page - 1) * per_page
