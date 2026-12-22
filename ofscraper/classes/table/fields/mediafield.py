import ofscraper.utils.settings as settings
from ofscraper.classes.table.fields.selectfield import SelectField

MEDIA_TYPES = ("Videos", "Images", "Audios")


class MediaField(SelectField):
    def default_label(self):
        return "Media Type (checked = shown)"

    def choices(self):
        active = settings.get_settings().mediatypes or MEDIA_TYPES
        active = {str(media).capitalize() for media in active}
        return [
            self.choice(media, media, media.lower(), media in active)
            for media in MEDIA_TYPES
        ]

    def compare(self, value):
        if not value:
            return False
        return str(value).capitalize() in self.selected

    def update_table_val(self, val):
        value = str(val).capitalize()
        self.show_only(*([value] if value in self._selections else []))


class PostMediaField(SelectField):
    """Shows posts that contain at least one of each checked media type.

    With nothing checked, every post is shown.
    """

    def labels(self):
        return ["Contains Media (none = any;", "checked = contain 1+ of mediatype)"]

    def choices(self):
        return [self.choice(media, media, media.lower(), False) for media in MEDIA_TYPES]

    def reset(self):
        self.show_only()

    def compare(self, present_types):
        selected = set(self.selected)
        if not selected:
            return True
        if not present_types:
            return False
        return selected.issubset({str(t).capitalize() for t in present_types})
