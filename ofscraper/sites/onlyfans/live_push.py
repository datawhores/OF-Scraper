"""OnlyFans' own "New Stream" alert, received without a browser.

OnlyFans tells a browser that a creator went live with standard web push. This
does what its website does to get those alerts: takes the site's public key from
``init``, subscribes with it at a push service, and gives OnlyFans the
subscription. The push service is Mozilla's, which any client may use over a
WebSocket (its "autopush" protocol, the one Firefox speaks).

A push only means "look now": the watcher then checks who is live as it always
does, and its timed checks go on in case a push is late or never comes. ``--live-watch``
always uses it.
Mozilla's service sees when a push arrives, not what is in it: OnlyFans encrypts
it for the key made here. Nothing of the OnlyFans login is sent there.
"""

import asyncio
import base64
import json
import logging
import os
import time
import uuid

import aiohttp
import http_ece
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import ofscraper.utils.of_env.of_env as of_env

log = logging.getLogger("shared")

PUSH_SERVICE = "wss://push.services.mozilla.com/"
ANSWER_TIMEOUT = 30  # seconds the push service has to answer hello and register
HEARTBEAT = 240  # seconds between pings that notice a dead connection
RETRY_WAIT, RETRY_MAX = 5, 600
STEADY = 60  # a connection that lasted this many seconds resets the wait
MUTED_EVERY = 3600  # seconds between looks at whose notifications are muted
CHAT_PAGES = 50  # at most this many pages of chats are read


class PushError(Exception):
    """The push service or OnlyFans refused a step of the sign-up."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Subscription:
    """The keys and the address pushes come to, kept in ``path`` between runs:
    the push service holds what arrives while the app is closed, and OnlyFans
    isn't given a new address at every start."""

    def __init__(self, path):
        self.path = path
        try:
            self.saved = json.loads(path.read_text(encoding="utf-8"))
            self.key = serialization.load_pem_private_key(self.saved["key"].encode(), None)
            _unb64(self.saved["auth"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.key = ec.generate_private_key(ec.SECP256R1())
            pem = self.key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            self.saved = {"key": pem.decode(), "auth": _b64(os.urandom(16))}

    def save(self, **values):
        self.saved.update(values)
        part = self.path.with_name(self.path.name + ".part")
        # only this user may read it: it holds the key pushes are encrypted for
        with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(self.saved, f)
        os.replace(part, self.path)

    def browser_json(self) -> dict:
        """The subscription as a browser's ``PushSubscription`` turns into JSON."""
        point = self.key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        return {
            "endpoint": self.saved["endpoint"],
            "expirationTime": None,
            "keys": {"p256dh": _b64(point), "auth": self.saved["auth"]},
        }

    def decrypt(self, message: dict) -> dict:
        """What a push says. Raises ValueError when it can't be read."""
        headers = message.get("headers") or {}
        version = headers.get("encoding") or "aes128gcm"
        extra = {}
        if version == "aesgcm":  # the older encoding has its salt and key beside the data
            extra = {
                "salt": _unb64(_parameter(headers.get("encryption"), "salt")),
                "dh": _unb64(_parameter(headers.get("crypto_key"), "dh")),
            }
        try:
            text = http_ece.decrypt(
                _unb64(message["data"]),
                private_key=self.key,
                auth_secret=_unb64(self.saved["auth"]),
                version=version,
                **extra,
            )
            said = json.loads(text)
        except (http_ece.ECEException, KeyError) as e:
            raise ValueError(f"{type(e).__name__}") from e
        return said if isinstance(said, dict) else {}


def _parameter(header, name) -> str:
    """``name``'s value in a header such as ``dh=abc;p256ecdsa=def``."""
    for part in (header or "").replace(",", ";").split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value
    raise ValueError(f"no {name}")


async def _answer(ws, kind: str) -> dict:
    """The push service's answer to a message of ``kind``."""
    async with asyncio.timeout(ANSWER_TIMEOUT):
        while True:
            answer = await ws.receive_json()
            if answer.get("messageType") == kind:
                break
    if answer.get("status") != 200:
        raise PushError(f"the push service refused {kind} ({answer.get('status')})")
    return answer


async def _subscribe(ws, sub: Subscription, site_key: str):
    """Greet the push service, and get an address unless the one held still counts."""
    held = sub.saved.get("uaid")
    await ws.send_json({"messageType": "hello", "use_webpush": True, **({"uaid": held} if held else {})})
    uaid = (await _answer(ws, "hello"))["uaid"]
    if uaid == held and sub.saved.get("site_key") == site_key and sub.saved.get("endpoint"):
        return
    channel = str(uuid.uuid4())
    await ws.send_json({"messageType": "register", "channelID": channel, "key": site_key})
    endpoint = (await _answer(ws, "register"))["pushEndpoint"]
    await asyncio.to_thread(sub.save, uaid=uaid, site_key=site_key, endpoint=endpoint)


async def _site_key(c) -> str:
    async with c.requests_async(url=of_env.getattr("initEP")) as r:
        key = (await r.json_()).get("pwaPublicKey") if 200 <= r.status < 300 else None
    if not key:
        raise PushError("OnlyFans gave no push key")
    return key.rstrip("=")


async def _tell_onlyfans(c, sub: Subscription):
    """Give OnlyFans the address, and say so when its New Stream alert is off."""
    async with c.requests_async(
        url=of_env.getattr("PUSH_TOKEN_URL"), method="put", json={"subscription": sub.browser_json()}
    ) as r:
        if not 200 <= r.status < 300:
            raise PushError(f"OnlyFans refused the push address (HTTP {r.status})")
    async with c.requests_async(url=of_env.getattr("PUSH_SETTINGS_URL")) as r:
        groups = await r.json_() if 200 <= r.status < 300 else None
    if new_stream_enabled(groups) is False:
        log.warning(
            "OnlyFans' New Stream push notification is off, so it won't say when a creator goes live. "
            "Turn it on at onlyfans.com under Settings > Notifications > Push notifications"
        )


def new_stream_enabled(groups):
    """Whether the New Stream push notification is on; None when it isn't listed."""
    for group in groups if isinstance(groups, list) else ():
        for item in group.get("items") or ():
            if item.get("code") == "new_stream":
                return bool(item.get("isEnabled"))
    return None


async def _receive(ws, sub: Subscription, on_push):
    """Pass on each push until the connection ends."""
    async for frame in ws:
        if frame.type is not aiohttp.WSMsgType.TEXT:
            continue
        message = json.loads(frame.data)
        if message.get("messageType") != "notification":
            continue
        await ws.send_json({
            "messageType": "ack",
            "updates": [{"channelID": message.get("channelID"), "version": message.get("version"), "code": 100}],
        })
        try:
            said = sub.decrypt(message)
        except ValueError as e:
            # it still came from OnlyFans, the only one with the address
            log.debug(f"a push from OnlyFans couldn't be read: {e}")
            said = {}
        on_push(said)


async def _chat_muted(c, account_id) -> bool:
    """Whether this creator's notifications are muted. A creator never messaged has no chat, so isn't."""
    async with c.requests_async(url=of_env.getattr("CHAT_URL").format(account_id)) as r:
        return 200 <= r.status < 300 and bool((await r.json_()).get("isMutedNotifications"))


async def _muted_chats(c) -> set:
    """The account ids of every chat whose notifications are muted."""
    found, offset = set(), 0
    for _ in range(CHAT_PAGES):
        async with c.requests_async(url=of_env.getattr("CHATS_URL").format(offset)) as r:
            page = await r.json_() if 200 <= r.status < 300 else {}
        rows = page.get("list") or []
        found |= {str((row.get("withUser") or {}).get("id")) for row in rows if row.get("isMutedNotifications")}
        if not rows or not page.get("hasMore"):
            break
        offset += len(rows)
    return found


async def muted(c, targets: dict, everyone: bool) -> list:
    """The names of the watched creators (``targets``: account id to name) whose notifications are muted.
    Creators named one by one are asked about one by one; with everyone watched the chat list is read
    instead, as that's far fewer requests."""
    if everyone:
        ids = await _muted_chats(c)
        return sorted(name for uid, name in targets.items() if str(uid) in ids)
    found = []
    for uid, name in targets.items():
        try:
            if await _chat_muted(c, uid):
                found.append(name)
        except Exception as e:  # the others are still asked about
            log.debug(f"couldn't see whether {name}'s notifications are muted: {type(e).__name__}: {e}")
    return sorted(found)


class MuteNotes:
    """Names each muted creator once; one unmuted and muted again is named again."""

    def __init__(self):
        self.told = set()

    def note(self, names):
        new = [n for n in names if n not in self.told]
        self.told = set(names)
        if new:
            log.warning(
                f"OnlyFans doesn't send live alerts for creators whose notifications are muted: {', '.join(new)}. "
                "Their livestreams are still found by the timed checks, a little later. To get alerts, choose "
                "Unmute notifications in the creator's chat or profile menu"
            )


async def watch_muted(c, targets, everyone):
    """Every ``MUTED_EVERY`` seconds, names the watched creators whose notifications are muted.
    ``targets()`` gives the creators watched now (account id to name), empty until the first check;
    ``everyone()`` whether that's everyone followed."""
    notes = MuteNotes()
    while True:
        watched = targets()
        if watched:
            try:
                notes.note(await muted(c, watched, everyone()))
            except Exception as e:
                log.debug(f"couldn't see whose notifications are muted: {type(e).__name__}: {e}")
            await asyncio.sleep(MUTED_EVERY)
        else:
            await asyncio.sleep(RETRY_WAIT)


async def listen(c, path, on_push):
    """Call ``on_push(payload)`` for each push OnlyFans sends, until cancelled.
    ``c`` is an OnlyFans session; ``path`` keeps the subscription."""
    wait, told, warned = RETRY_WAIT, False, False
    sub = await asyncio.to_thread(Subscription, path)
    proxy = of_env.getattr("PROXY") or None  # as for every other request
    async with aiohttp.ClientSession() as http:
        while True:
            try:
                site_key = sub.saved.get("site_key") if told else await _site_key(c)
                async with http.ws_connect(PUSH_SERVICE, heartbeat=HEARTBEAT, proxy=proxy) as ws:
                    before = sub.saved.get("endpoint")
                    await _subscribe(ws, sub, site_key)
                    if not told or sub.saved["endpoint"] != before:
                        await _tell_onlyfans(c, sub)
                        told = True
                        log.info("Listening for OnlyFans' New Stream alerts")
                    started = time.monotonic()
                    try:
                        await _receive(ws, sub, on_push)
                    finally:
                        # one dropped straight away waits longer each time, as a failed connect does
                        if time.monotonic() - started >= STEADY:
                            wait = RETRY_WAIT
                log.debug("the push connection ended")
            except Exception as e:
                # once, and only when none could be received at all: the timed checks go on
                log.log(
                    logging.DEBUG if told or warned else logging.WARNING,
                    "OnlyFans' New Stream alerts aren't being received, so streams are found by the "
                    f"timed checks. Trying again in {wait}s: {type(e).__name__}: {e}",
                )
                warned = True
            await asyncio.sleep(wait)
            wait = min(wait * 2, RETRY_MAX)
