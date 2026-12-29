import difflib
import pathlib

import cloup as click

import ofscraper.commands.tools as tools
from ofscraper.utils.args.parse.arguments.metadata_filters import (
    check_media_id_filter_option,
    check_post_id_filter_option,
    created_after,
    created_before,
    downloaded_option,
    lock_option,
    posted_after,
    posted_before,
    preview_option,
)
from ofscraper.utils.args.parse.arguments.post_content import (
    db_desc_option,
    db_posts_option,
    db_sort_option,
    download_type_option,
)
from ofscraper.utils.args.parse.groups.advanced_program import (
    advanced_options_desc,
    advanced_options_help,
    config_set_option,
    update_profile_option,
)
from ofscraper.utils.args.parse.groups.advanced_user_filter import (
    advanced_userfilters_options,
)
from ofscraper.utils.args.parse.groups.logging import logging_options
from ofscraper.utils.args.parse.groups.media_filter import (
    length_max,
    length_min,
    length_range_option,
    max_media_count_option,
    max_size_option,
    media_filter_options_desc,
    media_type_option,
    min_size_option,
    size_range_option,
)
from ofscraper.utils.args.parse.groups.program import program_options
from ofscraper.utils.args.parse.groups.user_list import userlist_options
from ofscraper.utils.args.parse.groups.user_select import user_select_options
from ofscraper.utils.args.parse.groups.user_sort import user_sorting_options


class _DbCommand(click.Command):
    """Accepts optional leading ``query`` (``ofscraper db query`` == ``ofscraper db``)
    without listing it as an option, and gives a helpful error for mistyped db tools."""

    def parse_args(self, ctx, args):
        if args and args[0] == "query":
            args = args[1:]
        elif args and not args[0].startswith("-"):
            valid = ("query", *tools.DB_TOOLS)
            suggestion = difflib.get_close_matches(args[0], valid, n=1)
            hint = f" Did you mean {suggestion[0]!r}?" if suggestion else ""
            raise click.UsageError(
                f"Unknown db tool {args[0]!r}.{hint} Available tools: {', '.join(valid)} "
                "(or pass options directly to 'ofscraper db').",
                ctx,
            )
        return super().parse_args(ctx, args)


def db_args(func):
    @click.command(
        "db",
        cls=_DbCommand,
        help="Print information from the database. 'ofscraper db' and 'ofscraper db query' are the same.",
        short_help="Print information from the database",
        epilog=tools.db_help_section(),
        show_constraints=True,
    )
    @click.option(
        "-ep",
        "--export",
        help="Export the table as a CSV file",
        type=click.Path(
            path_type=pathlib.Path,
            writable=True,
            resolve_path=True,
            dir_okay=False,
            file_okay=True,
        ),
    )
    @click.option(
        "--unmark-permanent-skips",
        "unmark_permanent_skips",
        help="""
        \b
        Un-mark the files the skip download script skipped for good
        (skip-permanent) among the selected rows, so the next run asks
        the script about them again. Filter with the creator, post id and
        media id options
        """,
        default=False,
        is_flag=True,
    )
    @program_options
    @logging_options
    @click.option_group(
        "Sorting for the table",
        db_posts_option,
        db_sort_option,
        db_desc_option,
        max_media_count_option,
        help="Select hard limit and sorting for retrieved items",
    )
    @click.option_group(
        media_filter_options_desc,
        media_type_option,
        size_range_option,
        min_size_option,
        max_size_option,
        length_range_option,
        length_min,
        length_max,
        lock_option,
        preview_option,
        downloaded_option,
        download_type_option,
        posted_before,
        posted_after,
        created_before,
        created_after,
        check_media_id_filter_option,
        check_post_id_filter_option,
        help="Filter based on properties of the media in the database",
    )
    @user_select_options
    @userlist_options
    @advanced_userfilters_options
    @user_sorting_options
    @click.option_group(
        advanced_options_desc, update_profile_option, config_set_option, help=advanced_options_help
    )
    @click.pass_context
    def wrapper(ctx, *args, **kwargs):
        return func(ctx, *args, **kwargs)

    return wrapper
