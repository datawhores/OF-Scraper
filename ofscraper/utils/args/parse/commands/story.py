from ofscraper.utils.args.parse.arguments.check import force
from ofscraper.utils.args.parse.group_bundles.check import (
    common_args_check,
    make_check_command,
)
from ofscraper.utils.args.parse.groups.check_content import username_group

# shared by story_check and check stories
SPEC = dict(
    short_help="""\b
                Produces a media table from stories and highlights with filterable entries and quick downloads""",
    help="""
    Gathers information on media content from stories and highlights.
    It presents this data in a table format with filtering options for focused searches.
    Allows unlocked media entries to be directly downloaded through the table.
    """,
    options=(username_group, force, common_args_check),
)

# the older spelling of check stories: still works, not listed
story_check = make_check_command("story_check", hidden=True, **SPEC)
