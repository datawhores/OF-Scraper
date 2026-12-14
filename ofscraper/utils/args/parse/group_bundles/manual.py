import cloup as click

from ofscraper.utils.args.helpers.hide_args import hide_manual_mode
from ofscraper.utils.args.parse.arguments.post_content import nfo_option
from ofscraper.utils.args.parse.group_bundles.advanced_common import advanced_args
from ofscraper.utils.args.parse.group_bundles.check import main_check
from ofscraper.utils.args.parse.group_bundles.common import common_args
from ofscraper.utils.args.parse.groups.check_content import url_group


def manual_args(func):
    @click.command(
        "manual",
        help="Manually download media by providing a list of URLs or IDs",
        short_help="Manually download media by providing a list of URLs or IDs",
        show_constraints=True,
    )
    @common_args
    @main_check
    @nfo_option
    @url_group
    @advanced_args
    @click.pass_context
    def wrapper(ctx, *args, **kwargs):
        return func(ctx, *args, **kwargs)

    hide_manual_mode(wrapper)
    return wrapper
