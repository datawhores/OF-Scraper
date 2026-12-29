from ofscraper.utils.args.parse.group_bundles.check import (
    common_args_check,
    main_check,
    make_check_command,
)
from ofscraper.utils.args.parse.groups.check_content import url_group

# shared by msg_check and check messages
SPEC = dict(
    short_help="""\b
                Produces a media table from messages with filterable entries and quick downloads""",
    help="""Gathers information on media content from messages.
    It presents this data in a table format with filtering options for focused searches.
    Allows unlocked media entries to be directly downloaded through the table.""",
    options=(common_args_check, url_group, main_check),
)

# the older spelling of check messages: still works, not listed
message_check = make_check_command("msg_check", hidden=True, **SPEC)
