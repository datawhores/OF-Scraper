from textual.widget import Widget
from textual.widgets import Label, SelectionList
from textual.widgets.selection_list import Selection

import ofscraper.utils.settings as settings


class SelectField(Widget):
    """A labelled checklist that filters one table column.

    Subclasses list their options in `choices` and keep their own matching
    rules in `compare`. This base class filters a true or false column.
    """

    DEFAULT_CSS = """
    SelectField {
        column-span: 4;
        height: auto;
    }
    SelectField SelectionList {
        height: auto;
    }
    """

    def __init__(self, name: str, classes="container", label: str | None = None) -> None:
        name = name.lower()
        super().__init__(id=name, classes=classes)
        self.filter_name = name
        self.label_text = label or self.default_label()
        self._selections = {choice.value: choice for choice in self.choices()}

    def default_label(self):
        return f"{self.filter_name.replace('post_', '').capitalize()} Status"

    def choices(self):
        # A saved True or False shows only that value. Anything else shows both.
        value = getattr(settings.get_settings(), self.filter_name, None)
        name = self.filter_name.capitalize()
        return [
            self.choice(f"{name} True", "True", "true", value is True or value is None),
            self.choice(
                f"{name} False", "False", "false", value is False or value is None
            ),
        ]

    def choice(self, label, value, suffix, selected):
        return Selection(
            label, value=value, id=f"{self.filter_name}_{suffix}", initial_state=selected
        )

    def labels(self):
        return [self.label_text]

    def compose(self):
        for text in self.labels():
            yield Label(text)
        yield SelectionList(*self._selections.values())

    @property
    def selected(self):
        return self.query_one(SelectionList).selected

    def show_only(self, *values):
        options = self.query_one(SelectionList)
        options.deselect_all()
        for value in values:
            options.select(value)

    def reset(self):
        self.query_one(SelectionList).select_all()

    def compare(self, value):
        return value in self.selected

    def update_table_val(self, val):
        if val in ("True", "False"):
            self.show_only(val)

    def select_true(self):
        self.show_only("True")

    def select_false(self):
        self.show_only("False")
