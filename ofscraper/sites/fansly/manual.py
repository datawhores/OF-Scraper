"""Fansly side of ``ofscraper manual``: download posts from their links.

A link is ``fansly.com/post/<id>`` (with or without the scheme, on any
subdomain such as www. or m., with or without a port, with or without a
query string or a trailing slash), or a bare post id. The posts are fetched
with ``post?ids=`` (``api.posts_by_id``, which also fetches the media the
response leaves out), grouped by the account that made them, and put in one
``PostCollection`` per creator, so the manual command saves and downloads
them as it does OnlyFans posts.
"""

import logging
import re

from ofscraper.managers.postcollection import PostCollection
from ofscraper.sites.fansly import api, normalize

log = logging.getLogger("shared")

# fansly.com or any subdomain of it (www., m., ...), with an optional port;
# a look-alike such as notfansly.com or fansly.com.example doesn't match
_HOST = r"^(?:https?://)?(?:[a-z0-9-]+\.)*fansly\.com(?::\d+)?"
_END = r"/?(?:[?#].*)?$"
POST_URL = re.compile(_HOST + r"/post/(\d+)" + _END, re.IGNORECASE)
FANSLY_URL = re.compile(_HOST + r"(?:[/?#]|$)", re.IGNORECASE)
BARE_ID = re.compile(r"^\d+$")
# post?ids= takes a list; small batches keep each call well inside its limit
POST_IDS_BATCH = 10


def is_fansly_url(url) -> bool:
    """Whether the link points at fansly.com, whatever its kind."""
    return bool(FANSLY_URL.match(str(url).strip()))


def post_id(url):
    """The post id of a Fansly post link or a bare id, else None."""
    url = str(url).strip()
    match = POST_URL.match(url)
    if match:
        return match.group(1)
    if BARE_ID.match(url):
        return url
    return None


async def _posts_by_account(c, ids):
    """``({account id: [post dicts]}, returned ids)`` for ``post?ids=``.

    The returned ids are every post in the responses, including one kept
    out for having no creator, so it isn't also reported as missing."""
    out = {}
    returned = set()
    for start in range(0, len(ids), POST_IDS_BATCH):
        batch = ids[start : start + POST_IDS_BATCH]
        response = await api.get_json(c, f"post?ids={','.join(batch)}") or {}
        returned.update(
            str(raw.get("id"))
            for raw in response.get("posts") or []
            if raw.get("id") is not None
        )
        authors = {
            str(raw.get("id")): str(raw.get("accountId"))
            for raw in response.get("posts") or []
            if raw.get("id") is not None and raw.get("accountId")
        }
        found = normalize.posts(response, await api.missing_media(c, response))
        for post in found:
            account_id = authors.get(str(post["id"]))
            if not account_id:
                log.info(f"Fansly post {post['id']}: no creator in the response, skipped")
                continue
            out.setdefault(account_id, []).append(post)
    return out, returned


async def collections(urls, c):
    """``{model id: {"collection": PostCollection}}`` for the Fansly post links.

    A link that isn't a Fansly post is logged and skipped, as is a post
    Fansly doesn't return (deleted, or not visible to the account).
    """
    ids = []
    for url in urls:
        if not url:
            continue
        found = post_id(url)
        if not found:
            log.warning(
                f"Not a Fansly post link, skipped: {url}. For Fansly, manual mode "
                "downloads post links (https://fansly.com/post/<id>) and post ids"
            )
            continue
        if found not in ids:
            ids.append(found)
    if not ids:
        return {}
    by_account, returned = await _posts_by_account(c, ids)
    for missing in (i for i in ids if i not in returned):
        log.warning(f"Fansly returned no post {missing}: deleted, or not visible to this account")
    if not by_account:
        return {}
    out = {}
    accounts = await api.accounts_by_id(c, list(by_account))
    for account in accounts:
        account_id = str(account.get("id"))
        username = account.get("username")
        if account_id not in by_account or not username:
            continue
        model_id = int(account_id)
        collection = PostCollection(username=username, model_id=model_id)
        collection.add_posts(by_account.pop(account_id))
        out[model_id] = {"collection": collection}
    for account_id, posts in by_account.items():
        log.warning(
            f"Fansly account {account_id} wasn't found; its "
            f"{len(posts)} post(s) are skipped"
        )
    return out
