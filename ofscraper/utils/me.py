import ofscraper.utils.console as console
import ofscraper.utils.encoding as encoding
import ofscraper.utils.profiles.data as profile_data
import ofscraper.utils.settings as settings
from ofscraper.utils.markup import escape_text


def parse_user():
    if settings.get_settings().anon:
        return ("anon", "anon")
    profile = profile_data.get_my_info()
    name = encoding.encode_utf_16(profile["name"])
    username = profile["username"]
    return (name, username)


def get_id():
    profile = profile_data.get_my_info()
    return profile.get("id", "id_unknown")


def print_user(name, username):
    if name == username:
        console.get_shared_console().print(f"Welcome, {escape_text(name)}")
    else:
        console.get_shared_console().print(f"Welcome, {escape_text(name)} | {escape_text(username)}")
