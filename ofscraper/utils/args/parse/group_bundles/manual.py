import cloup as click
from cloup.constraints import If, IsSet, mutually_exclusive, require_one

from ofscraper.utils.args.helpers.hide_args import hide_manual_mode
from ofscraper.utils.args.parse.arguments.check import file_option, url_option
from ofscraper.utils.args.parse.arguments.post_content import nfo_option
from ofscraper.utils.args.parse.group_bundles.advanced_common import advanced_args
from ofscraper.utils.args.parse.group_bundles.check import main_check
from ofscraper.utils.args.parse.group_bundles.common import common_args


def manual_args(func):
    @click.command(
        "manual",
        help="Manually download media by providing a list of URLs or IDs",
        short_help="Manually download media by providing a list of URLs or IDs",
        show_constraints=True,
    )
    @click.argument("urls", nargs=-1, help="URLs or IDs to download, as with -u")
    @common_args
    @main_check
    @nfo_option
    # -u or -f, or URLs given without either
    @click.constraint(If(IsSet("urls"), then=mutually_exclusive, else_=require_one), ["url", "file"])
    @url_option
    @file_option
    @advanced_args
    @click.pass_context
    def wrapper(ctx, *args, **kwargs):
        return func(ctx, *args, **kwargs)

    hide_manual_mode(wrapper)
    return wrapper
