import cloup as click

# import click
from humanfriendly import parse_size

import ofscraper.utils.args.parse.arguments.utils.date as date_helper
from ofscraper.utils.args.callbacks.parse.string import (
    StringSplitParse,
    StringSplitParseTitle,
)
from ofscraper.utils.args.types.arrow import ArrowType
from ofscraper.utils.args.types.choice import MultiChoice

quality_option = click.option(
    "-q",
    "--quality",
    help="Lowest video quality to accept (downloads the smallest available at or above it, or source)",
    type=click.Choice(["240", "720", "source"], case_sensitive=False),
)

media_type_option = click.option(
    "-mt",
    "--mediatype",
    "--mediatypes",
    "--media-types",
    "--media-type",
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
    type=parse_size,
)

min_size_option = click.option(
    "-sm",
    "--size-min",
    help="Filter out files smaller than the given size (bytes or human-readable, e.g., 10mb)",
    required=False,
    type=parse_size,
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
    help="Max duration in seconds (whole number, e.g. 90); only applies to videos",
    required=False,
    type=click.IntRange(min=0),
)
length_min = click.option(
    "-lm",
    "--length-min",
    help="Min duration in seconds (whole number, e.g. 90); only applies to videos",
    required=False,
    type=click.IntRange(min=0),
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
    callback=lambda ctx, param, value: date_helper.before_callback(ctx, param, value),
)

after_option = click.option(
    "-af",
    "--after",
    help="Process media from posts at or after the given date (YYYY-MM-DD, MM/DD/YYYY or a relative date such as '3 weeks ago') for likes, unlikes, and downloads",
    type=ArrowType(),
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
