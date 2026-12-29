from ofscraper.utils.args.callbacks.parse.string import StringSplitParse
from ofscraper.utils.username_match import strip_username_prefix


def UsernameParse(ctx, param, value):
    out = StringSplitParse(ctx, param, value)
    return [
        cleaned if cleaned == "ALL" else cleaned.lower()
        for y in out
        if (cleaned := strip_username_prefix(y))
    ]
