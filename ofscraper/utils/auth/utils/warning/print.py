import ofscraper.utils.auth.request as auth_requests
import ofscraper.utils.console as console
from ofscraper.utils.markup import escape_text


def _shortened(value):
    """Enough of a secret to compare it by, but not enough to log in with."""
    value = str(value or "")
    return f"{value[:3]}...{value[-3:]} ({len(value)} characters)" if len(value) > 12 else "*" * len(value)


def print_auth_warning(auth=None):
    """The login as it was entered, to compare with the browser's."""
    auth = auth or auth_requests.auth_file.read_auth()
    # people post screenshots of this when they ask for help
    rows = {
        "sess": _shortened(auth.get("sess")),
        "auth_id": auth.get("auth_id"),
        "auth_uid": auth.get("auth_uid") or "not set (only needed with 2FA)",
        "x-bc": _shortened(auth.get("x-bc")),
        "user agent": auth.get("user_agent"),
    }
    console.get_console().print(
        "\n[bold]Check your login[/bold]\n"
        "Compare these with your logged-in browser. They must all come from the same one.\n\n"
        + "\n".join(
            f"  [bold blue]{name:<10}[/bold blue]  {escape_text(value or 'missing')}"
            for name, value in rows.items()
        )
        + "\n"
    )
