"""Whether the saved login has just worked, so a screen needn't check it again before it starts.

Kept in memory only, for one site, profile and saved login at a time: another
one, or a login the site rejected, has to be checked again.
"""

import hashlib
import json
import time

RECENT = 30 * 60

_now = time.time

_worked = None  # (whose login, when)


def _current():
    """Which login is in use, or None when it can't be read."""
    import ofscraper.sites as sites
    import ofscraper.sites.fansly.auth as fansly_auth
    import ofscraper.utils.auth.utils.dict as auth_dict
    import ofscraper.utils.profiles.data as profile_data

    try:
        auth = fansly_auth.read_auth() if sites.is_fansly() else auth_dict.get_auth_dict()
    except (OSError, ValueError):
        return None
    # Fansly's reads as blank values when there's no file
    if not auth or (sites.is_fansly() and not auth.get("authorization_token")):
        return None
    digest = hashlib.sha256(json.dumps(auth, sort_keys=True).encode()).hexdigest()
    return sites.current_site(), profile_data.get_active_profile(), digest


def worked():
    """The site has just answered a request that needs the login."""
    global _worked
    current = _current()
    _worked = current and (current, _now())


def rejected():
    global _worked
    _worked = None


def worked_recently() -> bool:
    if _worked is None:
        return False
    whose, when = _worked
    # below 0: the clock was set back
    return 0 <= _now() - when < RECENT and whose == _current()
