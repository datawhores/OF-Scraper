import os

from ofscraper.utils.markup import escape_text


def authwarning(authFile):
    # imported here: utils.console can't be the first ofscraper module loaded
    # (its settings -> config.file import cycle), and this module can be
    import ofscraper.utils.console as console_

    # auth messages show even while a screen has quieted the shared console
    console = console_.get_other_console()
    console.print(
        "[bold yellow]Help with logging in:\n[bold deep_sky_blue2]https://cloakedkeys.gitbook.io/ofsc/setup/getting-started/auth[/bold deep_sky_blue2][/bold yellow]"
    )
    if os.path.exists(authFile):
        console.print(
            f"[bold yellow]The login is saved in this file, which you can also edit yourself:\n[bold deep_sky_blue2]{escape_text(authFile)}[/bold deep_sky_blue2][/bold yellow]"
        )
