import re

import cloup as click

import ofscraper.utils.args.parse.arguments.utils.date as date_helper
from ofscraper.utils.args.callbacks.parse.string import (
    StringSplitParse,
    StringSplitParseTitle,
)
from ofscraper.utils.args.parse.arguments.utils.ranges import range_end, range_option
from ofscraper.utils.args.types.arrow import ArrowType
from ofscraper.utils.args.types.choice import MultiChoice
from ofscraper.utils.args.types.duration import DurationType
from ofscraper.utils.args.types.size import SizeType

quality_option = click.option(
    "-q",
    "--quality",
    help="Lowest video quality to accept (downloads the smallest available at or above it, or source)",
    type=click.Choice(["240", "720", "source"], case_sensitive=False),
)

media_type_option = click.option(
    "-mt",
    "--media-type",
    "--mediatype",
    "--mediatypes",
    "--media-types",
    "mediatypes",
    help="Filter by media type (Videos, Audios, Images)",
    default=[],
    required=False,
    type=MultiChoice(["Videos", "Audios", "Images"], case_sensitive=False),
    callback=StringSplitParseTitle,
    multiple=True,
)

max_size_option = click.option(
    "-sx",
    "--size-max",
    help="Filter out files larger than the given size (bytes or human-readable, e.g., 10mb)",
    required=False,
    type=SizeType(),
    callback=range_end("size"),
)

min_size_option = click.option(
    "-sm",
    "--size-min",
    help="Filter out files smaller than the given size (bytes or human-readable, e.g., 10mb)",
    required=False,
    type=SizeType(),
    callback=range_end("size"),
)


size_range_option = range_option(
    "size",
    "size_min",
    "size_max",
    text="Keep files in this size range, e.g. 10mb..1gb; either end can be left out, and a maximum of 0 is no limit (sets --size-min and --size-max)",
    no_limit=0,
)


media_id_filter = click.option(
    "-mid",
    "--media-id",
    help="Filter media based on media id",
    required=False,
    callback=StringSplitParse,
    multiple=True,
    type=click.STRING,
)

length_max = click.option(
    "-lx",
    "--length-max",
    help="Max duration of videos: seconds (90) or a duration such as 1m30s",
    required=False,
    type=DurationType(),
    callback=range_end("length"),
)
length_min = click.option(
    "-lm",
    "--length-min",
    help="Min duration of videos: seconds (90) or a duration such as 1m30s",
    required=False,
    type=DurationType(),
    callback=range_end("length"),
)
length_range_option = range_option(
    "length",
    "length_min",
    "length_max",
    text="Keep videos in this duration range, in seconds or as durations, e.g. 30s..10m; either end can be left out, and a maximum of 0 is no limit (sets --length-min and --length-max)",
    no_limit=0,
)


max_media_count_option = click.option(
    "-mxc",
    "--max-media-count",
    "max_count",
    help="Maximum number of media to process",
    default=None,
    type=int,
)

media_sort_option = click.option(
    "-mst",
    "--media-sort",
    "mediasort",
    help="Changes media processing order before actions (e.g. for download)",
    default=None,
    required=False,
    type=click.Choice(
        [
            "random",
            "text",
            "text",
            "date",
            "filename",
        ]
    ),
)

media_desc_option = click.option(
    "-mdc",
    "--media-desc",
    help="Sort the media list in descending order",
    is_flag=True,
    default=False,
)


force_all_option = click.option(
    "-e",
    "--force-all",
    "--dupe",
    "--dupe-all",
    "force_all",
    help="Download all found files regardless of database presence",
    default=False,
    is_flag=True,
)

force_model_unique_option = click.option(
    "-eq",
    "--force-model-unique",
    "--dupe-model-unique",
    "--dupe-model",
    "force_model_unique",
    help="Only download found files with media ids not present for the current model in the database",
    default=False,
    is_flag=True,
)

before_option = click.option(
    "-be",
    "--before",
    help="Process media from posts at or before the given date (YYYY-MM-DD, MM/DD/YYYY or a relative date such as '3 weeks ago') for likes, unlikes, and downloads",
    type=ArrowType(),
    callback=range_end(
        "date", lambda ctx, param, value: date_helper.before_callback(ctx, param, value)
    ),
)

after_option = click.option(
    "-af",
    "--after",
    help="Process media from posts at or after the given date (YYYY-MM-DD, MM/DD/YYYY or a relative date such as '3 weeks ago') for likes, unlikes, and downloads",
    type=ArrowType(),
    callback=range_end("date"),
)

# a calendar date with no time: YYYY-MM-DD, YYYY/MM/DD, YYYY.MM.DD, YYYYMMDD or MM/DD/YYYY
_BARE_DATE = re.compile(r"\d{4}([-/.])\d{1,2}\1\d{1,2}|\d{1,2}/\d{1,2}/\d{4}|\d{8}", re.ASCII)


def whole_last_day(text, value):
    """--date's last end: a bare date takes in the whole of that day, so
    2024-01-31 keeps a post from that evening (--before 2024-01-31 means its
    first moment, and still does). A time or a relative date is used as is."""
    return value.ceil("day") if _BARE_DATE.fullmatch(text) else value

date_range_option = range_option(
    "date",
    "after",
    "before",
    text="Process media from posts in this date range, e.g. 2024-01-01..2024-06-30, the last day included; either end can be left out (sets --after and --before)",
    bigger="is later than",
    last_end=whole_last_day,
)

redownload_option = click.option(
    "-rd",
    "--redownload",
    "--re-download",
    "redownload",
    help="Forces scanning and redownloading of all files in selected post types",
    default=False,
    is_flag=True,
)
