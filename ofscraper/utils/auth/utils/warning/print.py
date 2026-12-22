import json
import textwrap

import ofscraper.utils.auth.request as auth_requests
import ofscraper.utils.console as console
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings


def _shortened(value):
    """Enough of a secret to compare it by, but not enough to log in with."""
    value = str(value or "")
    return f"{value[:3]}...{value[-3:]} ({len(value)} characters)" if len(value) > 12 else "*" * len(value)


def print_auth_warning(auth=None):
    auth = dict(auth or auth_requests.auth_file.read_auth())
    auth.update({"app-token": of_env.getattr("APP_TOKEN")})
    # people post screenshots of this when they ask for help
    auth.update({key: _shortened(auth.get(key)) for key in ("sess", "x-bc")})

    console.get_console().print(
        textwrap.dedent(
            """
        [bold red]This info is only printed to console[/bold red]
        """
        )
    )
    console.get_console().print_json(json.dumps(auth))
    console.get_console().print(
        f"[bold] Dynamic Rule: {settings.get_settings().dynamic_rules}"
    )
    console.get_console().print(
        textwrap.dedent(
            """
        ==============================================================
        Double check to make sure the [bold blue]\\[x-bc,user-agent][/bold blue] info is correct

        Double check to make sure the [bold blue]\\[sess, auth_id][/bold blue] info is correct

        If 2fa is enabled double check that [bold blue]\\[auth_uid_][/bold blue] is set and not the same as auth_id

        Double check to make sure [bold blue]dynamic rule[/bold blue] is as desired
        ================================================
        """
        )
    )
