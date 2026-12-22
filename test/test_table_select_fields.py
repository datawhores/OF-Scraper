import asyncio
from types import SimpleNamespace

import pytest
from textual.app import App
from textual.widgets import Label, SelectionList

import ofscraper.utils.settings as settings
from ofscraper.classes.table.fields.downloadfield import DownloadField
from ofscraper.classes.table.fields.mediafield import MediaField, PostMediaField
from ofscraper.classes.table.fields.responsefield import ResponseField
from ofscraper.classes.table.fields.selectfield import SelectField


@pytest.fixture(autouse=True)
def saved(monkeypatch):
    values = SimpleNamespace(
        downloaded=False, mediatypes=["videos"], download_type=None
    )
    monkeypatch.setattr(settings, "get_settings", lambda: values)
    return values


def _run(make, check):
    class FieldApp(App):
        def compose(self):
            yield make()

    async def main():
        app = FieldApp()
        async with app.run_test():
            check(app.query_one(SelectField))

    asyncio.run(main())


def _values(field):
    return list(field._selections)


def test_subclasses_build_only_their_own_choices():
    assert _values(SelectField("Downloaded")) == ["True", "False"]
    assert _values(MediaField("Mediatype")) == ["Videos", "Images", "Audios"]
    assert _values(PostMediaField("post_mediatype")) == ["Videos", "Images", "Audios"]
    assert _values(DownloadField("Download_Type")) == ["normal", "protected"]
    assert _values(ResponseField("Responsetype"))[0] == "Timeline"


@pytest.mark.parametrize(
    "make", [lambda: SelectField("Downloaded"), lambda: MediaField("Mediatype")]
)
def test_every_field_shares_the_layout(make):
    def check(field):
        assert field.styles.column_span == 4
        assert field.query_one(SelectionList).styles.height.is_auto
        assert isinstance(field.children[0], Label)

    _run(make, check)


def test_true_false_field_starts_from_the_saved_value_and_resets_to_all():
    def check(field):
        assert field.selected == ["False"]
        field.update_table_val("True")
        assert field.compare("True") and not field.compare("False")
        field.update_table_val("other")
        assert field.selected == ["True"]
        field.reset()
        assert sorted(field.selected) == ["False", "True"]

    _run(lambda: SelectField("Downloaded"), check)


def test_media_field_shows_only_a_clicked_known_type():
    def check(field):
        assert field.selected == ["Videos"]
        field.update_table_val("images")
        assert field.selected == ["Images"] and field.compare("images")
        field.update_table_val("unknown")
        assert field.selected == [] and not field.compare(None)

    _run(lambda: MediaField("Mediatype"), check)


def test_post_media_field_resets_to_nothing_checked():
    def check(field):
        assert field.compare([])
        field.show_only("Videos", "Audios")
        assert field.compare(["videos", "audios", "images"])
        assert not field.compare(["videos"])
        field.reset()
        assert field.selected == [] and field.compare(None)

    _run(lambda: PostMediaField("post_mediatype"), check)


def test_download_field_matches_unknown_types_only_when_both_are_checked():
    def check(field):
        assert field.compare("n/a")
        field.update_table_val("protected")
        assert field.compare("protected") and not field.compare("normal")
        assert not field.compare("n/a")
        field.update_table_val("n/a")
        assert sorted(field.selected) == ["normal", "protected"]

    _run(lambda: DownloadField("Download_Type"), check)


def test_response_field_accepts_singular_names():
    def check(field):
        field.update_table_val("story")
        assert field.selected == ["Stories"] and field.compare("Stories")

    _run(lambda: ResponseField("Responsetype"), check)
