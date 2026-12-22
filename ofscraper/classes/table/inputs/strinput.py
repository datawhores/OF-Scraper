from ofscraper.classes.table.inputs.filterinput import FilterInput


class StrInput(FilterInput):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, type="text", **kwargs)

    def select_exact(self, username):
        self.value = f"={username}"

    def update_table_val(self, val):
        self.value = val

    def reset(self):
        self.value = ""

    def compare(self, value):
        query = self.value.strip().lower()
        if not query:
            return True
        if query.startswith("="):
            return query[1:].strip() == str(value).lower()
        # part of a name is enough
        return query in str(value).lower()
