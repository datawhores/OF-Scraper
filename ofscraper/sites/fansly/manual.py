"""Fansly side of ``ofscraper manual``: download posts and messages from their links.

Links taken (with or without the scheme, on any subdomain such as www. or
m., with or without a port, a query string or a trailing slash):

- ``fansly.com/post/<id>``, or a bare post id: that post, fetched with
  ``post?ids=`` (as ``api.posts_by_id`` does, with the media the response
  leaves out) and given to the account that made it.
- ``fansly.com/messages/<conversation>``: Fansly's page for a conversation
  (a message has no page of its own). Every message of the conversation,
  within ``--after``/``--before``, with the usual media filters.
- ``fansly.com/messages/<conversation>/<message>``: the link earlier
  OF-Scraper versions saved for a message (in Stash). Only that message.

A conversation's creator is its partner in ``messaging/groups``. One
``PostCollection`` is made per creator, so the manual command saves and
downloads them as it does OnlyFans posts.
"""

import contextlib
import logging
import re

import ofscraper.filters.media.filters as filters
from ofscraper.managers.postcollection import PostCollection
from ofscraper.sites.fansly import api, normalize, scrape

log = logging.getLogger("shared")

# fansly.com or any subdomain of it (www., m., ...), with an optional port;
# a look-alike such as notfansly.com or fansly.com.example doesn't match
_HOST = r"^(?:https?://)?(?:[a-z0-9-]+\.)*fansly\.com(?::\d+)?"
_END = r"/?(?:[?#].*)?$"
POST_URL = re.compile(_HOST + r"/post/(\d+)" + _END, re.IGNORECASE)
MESSAGES_URL = re.compile(_HOST + r"/messages/(\d+)(?:/(\d+))?" + _END, re.IGNORECASE)
FANSLY_URL = re.compile(_HOST + r"(?:[/?#]|$)", re.IGNORECASE)
BARE_ID = re.compile(r"^\d+$")
# post?ids= takes a list; small batches keep each call well inside its limit
POST_IDS_BATCH = 10
# a whole conversation's messages
ALL = None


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


def message_link(url):
    """``(conversation id, message id or None)`` for a Fansly messages link, else None."""
    match = MESSAGES_URL.match(str(url).strip())
    if not match:
        return None
    return match.group(1), match.group(2)


def id_seconds(item_id):
    """The time (epoch seconds) a Fansly id was made (see ``api.ID_EPOCH``)."""
    return (int(item_id) >> api.ID_TIME_SHIFT) / 1000 + api.ID_EPOCH


# ------------------------------------------------------------------ posts


async def _posts_by_account(c, ids):
    """``{account id: [post dicts]}`` for the posts ``post?ids=`` returns.

    A post missing from every response is logged. One that came back
    without a creator is logged as that, not also as missing."""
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
    for missing in (i for i in ids if i not in returned):
        log.warning(f"Fansly returned no post {missing}: deleted, or not visible to this account")
    return out


# ------------------------------------------------------------------ messages


def partner_for(pages, group_id):
    """The creator's account id in one conversation, from ``messaging/groups`` pages."""
    group_id = str(group_id)
    for page in pages:
        for summary in page.get("data") or []:
            if str(summary.get("groupId")) == group_id and summary.get("partnerAccountId"):
                return str(summary["partnerAccountId"])
    for page in pages:
        for group in (page.get("aggregationData") or {}).get("groups") or []:
            if str(group.get("id")) != group_id:
                continue
            import ofscraper.utils.me as me_util

            me = str(me_util.get_id())
            users = [str(u.get("userId")) for u in group.get("users") or [] if u.get("userId")]
            others = [u for u in users if u != me]
            if others:
                return others[0]
    return None


async def _one_message(c, group_id, message_id):
    """One message of a conversation, or None. Paging starts at the time in
    its id, so the first page normally holds it."""
    pages = api.messages_pages(c, group_id, before=id_seconds(message_id))
    async with contextlib.aclosing(pages) as pages:
        async for page in pages:
            for message in page:
                if str(message["id"]) == str(message_id):
                    return message
            if page and min(int(m["id"]) for m in page) < int(message_id):
                # paged past it
                return None
    return None


async def _conversation(c, group_id):
    """A conversation's messages, within --after and --before."""
    return [
        message
        async for page in api.messages_pages(
            c, group_id, after=scrape._after(), before=scrape.start_before()
        )
        for message in page
    ]


async def _messages_by_account(c, wanted):
    """``{account id: ([message dicts linked one by one], [conversation message dicts])}``.

    ``wanted``: conversation id -> set of message ids, or ``ALL``.
    """
    pages = await api.groups(c)
    out = {}
    for group_id, message_ids in wanted.items():
        account_id = partner_for(pages, group_id)
        if not account_id:
            log.warning(
                f"Fansly conversation {group_id} isn't one of this account's, skipped"
            )
            continue
        single, whole = out.setdefault(account_id, ([], []))
        if message_ids is ALL:
            found = await _conversation(c, group_id)
            log.info(f"Fansly conversation {group_id}: {len(found)} messages")
            whole.extend(found)
            continue
        for message_id in sorted(message_ids):
            message = await _one_message(c, group_id, message_id)
            if message is None:
                log.warning(
                    f"Fansly returned no message {message_id} in conversation "
                    f"{group_id}: deleted, or not visible to this account"
                )
                continue
            single.append(message)
    return {account_id: found for account_id, found in out.items() if found[0] or found[1]}


# ------------------------------------------------------------------ links


def _sort_links(urls):
    """Post ids, and conversation id -> message ids (or ``ALL``), from the links."""
    post_ids = []
    conversations = {}
    for url in urls:
        if not url:
            continue
        found = post_id(url)
        if found:
            if found not in post_ids:
                post_ids.append(found)
            continue
        link = message_link(url)
        if link:
            group_id, message_id = link
            if message_id is None:
                conversations[group_id] = ALL
            elif conversations.get(group_id, set()) is not ALL:
                conversations.setdefault(group_id, set()).add(message_id)
            continue
        log.warning(
            f"Not a Fansly post or messages link, skipped: {url}. For Fansly, manual "
            "mode downloads post links (https://fansly.com/post/<id>), post ids "
            "and conversation links (https://fansly.com/messages/<id>)"
        )
    return post_ids, conversations


async def collections(urls, c):
    """``{model id: {"collection": PostCollection}}`` for the Fansly links.

    A creator with a whole conversation also gets ``"media"``: the linked
    posts' and messages' media, and the conversation's media after the usual
    filters (media type, size, length, your own messages).

    A link of another kind is logged and skipped, as is a post or message
    Fansly doesn't return (deleted, or not visible to the account).
    """
    post_ids, conversations = _sort_links(urls)
    posts = await _posts_by_account(c, post_ids) if post_ids else {}
    messages = await _messages_by_account(c, conversations) if conversations else {}
    wanted = list(dict.fromkeys([*posts, *messages]))
    if not wanted:
        return {}
    out = {}
    for account in await api.accounts_by_id(c, wanted):
        account_id = str(account.get("id"))
        username = account.get("username")
        if account_id not in wanted or not username:
            continue
        wanted.remove(account_id)
        model_id = int(account_id)
        single, whole = messages.get(account_id, ([], []))
        collection = PostCollection(username=username, model_id=model_id)
        collection.add_posts([*posts.get(account_id, []), *single, *whole])
        out[model_id] = {"collection": collection}
        if whole:
            out[model_id]["media"] = _media(collection, {str(m["id"]) for m in whole})
    for account_id in wanted:
        log.warning(f"Fansly account {account_id} wasn't found; its links are skipped")
    return out


def _media(collection, filtered_ids):
    """Every media of the posts linked one by one (as manual mode downloads
    them), and the filtered media of the conversation's messages."""
    media = []
    for post in collection.posts:
        if str(post.id) in filtered_ids:
            media.extend(post.prepare_media_for_download())
        else:
            media.extend(post.all_media)
    return filters.dupefiltermedia(media)
