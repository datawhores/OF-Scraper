import cloup as click

import ofscraper.utils.args.parse.commands.message as message
import ofscraper.utils.args.parse.commands.paid as paid
import ofscraper.utils.args.parse.commands.post as post
import ofscraper.utils.args.parse.commands.story as story
from ofscraper.utils.args.parse.group_bundles.check import make_check_command

# check <area> -> the older command it runs as, and that command's options
AREAS = {
    "posts": ("post_check", post.SPEC),
    "messages": ("msg_check", message.SPEC),
    "stories": ("story_check", story.SPEC),
    "paid": ("paid_check", paid.SPEC),
}


@click.group(
    "check",
    help="""Open a media table for one area of the chosen creators, with
    filters and quick downloads. Each area takes the same options as the
    older post_check, msg_check, story_check and paid_check commands.""",
    short_help="Open a media table for posts, messages, stories or paid content",
)
def check():
    pass


for _area, (_command_name, _spec) in AREAS.items():
    check.add_command(make_check_command(_area, command_name=_command_name, **_spec))
