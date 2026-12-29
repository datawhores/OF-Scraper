# checkmode  args
import cloup as click

import ofscraper.utils.const as const
from ofscraper.utils.args.callbacks.parse.file import FileCallback
from ofscraper.utils.args.callbacks.parse.string import (
    StringSplitParse,
    StringSplitParseTitle,
)
from ofscraper.utils.args.callbacks.parse.username import UsernameParse
from ofscraper.utils.args.types.choice import MultiChoice

# check
check_areas = click.option(
    "-ca",
    "--check-area",
    "--post",
    "--posts",
    "check_area",
    help="Select areas to check (multiple allowed, separated by spaces)",
    default=list(const.TIMELINE_POST_AREAS),
    type=MultiChoice(
        list(const.TIMELINE_POST_AREA_CHOICES),
        case_sensitive=False,
    ),
    callback=StringSplitParseTitle,
    multiple=True,
)


url_option = click.option(
    "-u",
    "--url",
    help="Scan posts via space or comma separated list of URLs",
    default=None,
    multiple=True,
    callback=StringSplitParse,
)
file_option = click.option(
    "-f",
    "--file",
    help="Scan posts via a file with line-separated URL(s)",
    default=None,
    type=click.File(lazy=True),
    multiple=True,
    callback=FileCallback,
)


file_username_option = click.option(
    "-f",
    "--file",
    "file_usernames",
    help="Scan via a file with line-separated username(s)",
    default=None,
    type=click.File(lazy=True),
    multiple=True,
    callback=FileCallback,
)
user_option = click.option(
    "-u",
    "--usernames",
    "--username",
    "--users",
    "--user",
    "check_usernames",
    help="Creators to scan, by username (name,name2).",
    default=None,
    multiple=True,
    callback=UsernameParse,
)
force = click.option(
    "-fo",
    "--force",
    "--forced",
    "--forced-scan",
    "--force-scan",
    help="Force retrieval of new posts info from API",
    is_flag=True,
    default=False,
)

text_only_option = click.option(
    "-tp",
    "--text-only",
    "--download-text-only",
    "text_only",
    help="Download text files, skipping media",
    default=False,
    is_flag=True,
)

text_option = click.option(
    "-tn",
    "--text",
    "--download-text",
    "text",
    help="Download text files in addition to media",
    default=False,
    is_flag=True,
)

check_mode_media_sort = click.option(
    "-mst",
    "--media-sort",
    "mediasort",
    help="Changes media processing order before actions (e.g. for download)",
    default=None,
    required=False,
    type=click.Choice(
        [
            "number",
            "username",
            "downloaded",
            "unlocked",
            "length",
            "mediatype",
            "post_date",
            "post_media_count",
            "responsetype",
            "price",
            "post_id",
            "media_id",
            "text",
        ]
    ),
)
