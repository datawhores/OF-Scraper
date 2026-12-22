from ofscraper.classes.table.fields.selectfield import SelectField

# (value, id suffix) for each post type, in the order the list shows them
RESPONSE_TYPES = (
    ("Timeline", "timeline"),
    ("Archived", "archived"),
    ("Pinned", "pinned"),
    ("Streams", "stream"),
    ("Stories", "stories"),
    ("Highlights", "highlights"),
    ("Messages", "message"),
    ("Purchased", "purchased"),
)

ALIASES = {
    "Stream": "Streams",
    "Message": "Messages",
    "Highlight": "Highlights",
    "Story": "Stories",
}


class ResponseField(SelectField):
    def default_label(self):
        return "Post Type (checked = shown)"

    def choices(self):
        return [
            self.choice(value, value, suffix, True) for value, suffix in RESPONSE_TYPES
        ]

    @staticmethod
    def _normalize(value):
        normalized = str(value or "").strip().capitalize()
        return ALIASES.get(normalized, normalized)

    def update_table_val(self, val):
        # a type the list doesn't have leaves the selection as it is
        value = self._normalize(val)
        if value in self._selections:
            self.show_only(value)

    def compare(self, value):
        # every type checked shows every row, even one of a type not listed
        selected = self.selected
        return len(selected) == len(self._selections) or self._normalize(value) in selected
