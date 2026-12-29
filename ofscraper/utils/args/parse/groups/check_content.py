import cloup as click
from cloup.constraints import If, IsSet, accept_none, mutually_exclusive, require_one

from ofscraper.utils.args.parse.arguments.check import (
    check_areas,
    file_option,
    file_username_option,
    url_option,
    user_option,
)
from ofscraper.utils.args.parse.arguments.post_content import timeline_strict

content_check_options_desc = "Content Options"
content_check_options_help = """
    \b
    Define what posts to target"""
content_check_options_tuple = (timeline_strict, check_areas)


content_check_options = click.option_group(
    content_check_options_desc,
    *content_check_options_tuple,
    help=content_check_options_help,
)


def _targets(flag_option, flag, file_option_, file):
    """the flag and the file option, one of which is required, unless
    creators are named after the area (check posts a_creator): then the
    flag may add more and the file can't be given"""

    def decorate(func):
        func = file_option_(flag_option(func))
        func = click.constraint(If(IsSet("creators"), then=accept_none), [file])(func)
        return click.constraint(If(IsSet("creators"), then=mutually_exclusive, else_=require_one), [flag, file])(func)

    return decorate


url_group = _targets(url_option, "url", file_option, "file")

username_group = _targets(user_option, "check_usernames", file_username_option, "file_usernames")
