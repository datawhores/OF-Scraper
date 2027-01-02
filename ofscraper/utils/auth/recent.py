"""Whether the saved login has just worked, so a screen needn't check it again before it starts.

Kept in memory only, for one site, profile and saved login at a time: another
one, or a login the site rejected, has to be checked again.
"""

import hashlib
import json
import time

RECENT = 30 * 60
# once the site refuses requests: a login can end soon after it was checked, but
# one that still works isn't checked again for each refused request
REFUSED = 2 * 60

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
        text = json.dumps(auth, sort_keys=True)
    except (OSError, ValueError, TypeError):
        return None
    # Fansly's reads as blank values when there's no file; OnlyFans' get_empty()
    # has all-blank values too.
    if not isinstance(auth, dict) or not auth:
        return None
    if sites.is_fansly():
        token = auth.get("authorization_token")
        if not isinstance(token, str) or not token.strip():
            return None
    elif not any(v.strip() if isinstance(v, str) else v for v in auth.values()):
        return None
    digest = hashlib.sha256(text.encode()).hexdigest()
    return sites.current_site(), profile_data.get_active_profile(), digest


def worked():
    """The site has just answered a request that needs the login."""
    global _worked
    current = _current()
    _worked = current and (current, _now())


def rejected():
    global _worked
    _worked = None


def worked_recently(within=RECENT) -> bool:
    if _worked is None:
        return False
    whose, when = _worked
    # below 0: the clock was set back
    return 0 <= _now() - when < within and whose == _current()
