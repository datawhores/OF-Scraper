import cloup as click

from ofscraper.utils.args.parse.arguments.automatic import (
    download_new_option,
    live_chat_option,
    live_interval_option,
    live_jitter_option,
    live_max_option,
    live_view_option,
    mark_read_option,
    refresh_users_option,
    watch_areas_option,
    watch_interval_option,
)
from ofscraper.utils.args.parse.arguments.media_content import media_type_option
from ofscraper.utils.args.parse.groups.advanced_processing import (
    advanced_processing_options,
)
from ofscraper.utils.args.parse.groups.advanced_program import advanced_options
from ofscraper.utils.args.parse.groups.advanced_user_filter import (
    advanced_userfilters_options,
)
from ofscraper.utils.args.parse.groups.logging import logging_options
from ofscraper.utils.args.parse.groups.program import program_options
from ofscraper.utils.args.parse.groups.user_list import userlist_options
from ofscraper.utils.args.parse.groups.user_select import user_select_options
from ofscraper.utils.args.parse.groups.user_sort import user_sorting_options

live_once_option = click.option(
    "--once",
    "--live",
    "live",
    help="Check who is live right now, record active streams until they end, and exit without polling again",
    is_flag=True,
    default=False,
)


def live_tui_args(func):
    @click.command(
        "live_tui",
        # opened with ofscraper live --tui; it still works by this name
        hidden=True,
        short_help="Interactive TUI dashboard for monitoring and recording livestreams",
        help=(
            "Open an interactive terminal dashboard (TUI) to monitor and record "
            "Fansly or OnlyFans livestreams in real time. Polls continuously by "
            "default; pass --once / --live for a single check."
        ),
        show_constraints=True,
    )
    @program_options
    @logging_options
    @click.option_group(
        "Livestream Options",
        live_once_option,
        live_interval_option,
        live_jitter_option,
        live_max_option,
        live_chat_option,
        live_view_option,
        mark_read_option,
        download_new_option,
        watch_areas_option,
        watch_interval_option,
        media_type_option,
        refresh_users_option,
        help="Control livestream polling, concurrency, and Fansly live chat capture",
    )
    @user_select_options
    @userlist_options
    @advanced_userfilters_options
    @user_sorting_options
    @advanced_processing_options
    @advanced_options
    @click.pass_context
    def wrapper(ctx, *args, **kwargs):
        if ctx.params.get("live"):
            for name in ("mark_read", "download_new", "watch_areas", "watch_interval"):
                if ctx.params.get(name):
                    raise click.UsageError(
                        f"--{name.replace('_', '-')} cannot be used with --once / --live"
                    )
        return func(ctx, *args, **kwargs)

    return wrapper
