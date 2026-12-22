import asyncio
import logging

from rich.text import Text
from textual.app import App

from ofscraper.classes.table.sections.table import DataTableExtended


class _TableApp(App):
    def compose(self):
        table = DataTableExtended()
        table.add_column("name", key="name")
        table.add_row("old", key="kept")
        yield table


def _run(check):
    async def main():
        app = _TableApp()
        async with app.run_test():
            check(app.query_one(DataTableExtended))

    asyncio.run(main())


def test_updates_skip_rows_removed_during_refresh(caplog):
    def check(table):
        with caplog.at_level(logging.DEBUG, logger="shared"):
            table.update_cell_at_key(["gone", "kept"], "name", "new")
            table.update_cell_at_coord([(5, 0), (0, 0)], "newer")
        assert table.get_cell("kept", "name") == Text("newer")

    _run(check)
    assert "removed row" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_unexpected_update_errors_are_reported(caplog, monkeypatch):
    def check(table):
        def broken(*args, **kwargs):
            raise ValueError("bad width")

        monkeypatch.setattr(table, "update_cell", broken)
        with caplog.at_level(logging.DEBUG, logger="shared"):
            table.update_cell_at_key("kept", "name", "new")

    _run(check)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "bad width" in caplog.text
    assert "removed row" not in caplog.text
