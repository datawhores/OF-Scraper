import itertools
import re

import cloup as click

from ofscraper.utils.args.callbacks.parse.username import UsernameParse

usernames_option = click.option(
    "-u",
    "--usernames",
    "--username",
    "--users",
    "--user",
    help="Select which usernames to process (name,name2). Set to ALL for all users",
    default=None,
    multiple=True,  # Use `multiple=True` for accepting multiple values
    callback=UsernameParse,
)

excluded_username_option = click.option(
    "-eu",
    "--excluded-username",
    help="Select which usernames to exclude (name,name2). Has preference over --username. Also skips these models during --scrape-paid, e.g. --scrape-paid --excluded-username name",
    default=None,
    multiple=True,
    callback=UsernameParse,
)


def _list_names(text):
    """The names in a comma-separated option; a list's name can hold spaces."""
    return re.split(r"\s*,[\s,]*", text.strip().lower())


user_list_option = click.option(
    "-ul",
    "--user_list",
    "--user-list",
    "--userlist",
    "--userlists",
    "--user-lists",
    "userlist",
    help="Filter by userlist. Note: the lists 'ofscraper.main', 'ofscraper.expired', and 'ofscraper.active' are reserved and should not be the name of any list you have on OnlyFans or Fansly (on Fansly, a list is matched by its name, case ignored)",
    default=None,
    multiple=True,
    callback=lambda ctx, param, value: list(
        set(
            itertools.chain.from_iterable(
                [
                    (_list_names(item) if isinstance(item, str) else item)
                    for item in value
                ]
            )
        )
        if value
        else []
    ),
)

black_list_option = click.option(
    "-bl",
    "--black_list",
    "--black-lists",
    "--blacklist",
    "--blacklists",
    "--black-list",
    "blacklist",
    help="Remove all users from selected list. Note: the lists 'ofscraper.main', 'ofscraper.expired', and 'ofscraper.active' are reserved and should not be the name of any list you have on OnlyFans or Fansly (on Fansly, a list is matched by its name, case ignored)",
    default=None,
    multiple=True,
    callback=lambda ctx, param, value: list(
        set(
            itertools.chain.from_iterable(
                [
                    (_list_names(item) if isinstance(item, str) else item)
                    for item in value
                ]
            )
        )
        if value
        else []
    ),
)
