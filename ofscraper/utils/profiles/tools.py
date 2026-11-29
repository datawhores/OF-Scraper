r"""

 _______  _______         _______  _______  _______  _______  _______  _______  _______
(  ___  )(  ____ \       (  ____ \(  ____ \(  ____ )(  ___  )(  ____ )(  ____ \(  ____ )
| (   ) || (    \/       | (    \/| (    \/| (    )|| (   ) || (    )|| (    \/| (    )|
| |   | || (__     _____ | (_____ | |      | (____)|| (___) || (____)|| (__    | (____)|
| |   | ||  __)   (_____)(_____  )| |      |     __)|  ___  ||  _____)|  __)   |     __)
| |   | || (                   ) || |      | (\ (   | (   ) || (      | (      | (\ (
| (___) || )             /\____) || (____/\| ) \ \__| )   ( || )      | (____/\| ) \ \__
(_______)|/              \_______)(_______/|/   \__/|/     \||/       (_______/|/   \__/

"""

import logging
import re

import ofscraper.utils.profiles.data as profile_data
from ofscraper.utils.markup import escape_text

log = logging.getLogger("shared")
currentData = None
currentProfile = None


# The printers import utils.console when they print: it can't be the first
# ofscraper module loaded (its settings -> config.file import cycle), and this
# module can be


def print_profiles() -> list:
    """The profile menu's list. A prompt follows it, so it prints through the
    never-quiet console: hidden, the menu would wait with nothing shown."""
    import ofscraper.utils.console as console_

    console = console_.get_other_console()
    console.print("\n\nCurrent Profiles\n")
    profile_fmt = "Profile: [cyan]{}"
    for name in profile_data.get_profile_names():
        console.print(profile_fmt.format(escape_text(name)))
    console.print("\n")
    print_current_profile(console)
    print_default_profile(console)



def print_current_profile(console=None):
    """console: where to print; by default the one for the output level."""
    import ofscraper.utils.console as console_

    console = console or console_.get_console()
    current_profile = profile_data.get_active_profile()
    console.print("Active profile: [cyan]{}[/cyan]".format(escape_text(current_profile)))
def print_default_profile(console=None):
    """console: where to print; by default the one for the output level."""
    import ofscraper.utils.console as console_

    console = console or console_.get_console()
    current_profile = profile_data.get_current_config_profile()
    console.print("Default config profile: [cyan]{}[/cyan]".format(escape_text(current_profile)))


def profile_name_fixer(input):
    input = str(input)
    return f"{re.sub('_profile','', input)}_profile" if input else None
