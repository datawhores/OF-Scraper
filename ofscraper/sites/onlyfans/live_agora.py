"""Record one OnlyFans livestream by joining its Agora channel directly.

The steps below were worked out against the live site:

1. OnlyFans hands out viewer credentials for a creator's live stream:
   ``users/{id}/streams/active/url`` with ``streamtype: agora_direct`` returns
   Agora's app id, channel, token and uid. A 404 or 400 means nobody is live.
2. Agora's choose-server API grants gateway edges for that channel.
3. A WebSocket to an edge carries Agora's JSON gateway protocol, sent as the
   web player sends it: ``join_v3`` with this viewer's WebRTC parameters in
   Agora's ORTC form, ``subscribe`` for each stream the broadcaster publishes,
   and ``ping`` every 3 s.
4. aiortc receives the media. Its jitter buffer reassembles frames and asks
   for lost packets (NACK) and key frames (PLI). The frames are handed over
   still encoded and written to Matroska with PyAV as they are (VP8 or H.264
   video, Opus sound), so nothing is decoded or re-encoded while recording,
   and a recording cut off part way still plays. When it ends, ``to_mp4``
   turns it into an MP4.
5. The recording rejoins when the connection drops, and stops when OnlyFans
   stops handing out credentials (the stream ended), when asked, or when
   joining keeps bringing no media.

Nothing here is sent to OnlyFans except the credentials request. The gateway
and media connections go to Agora, as the web player's do; no OnlyFans
cookies or headers are sent there.
"""

import asyncio
import dataclasses
import fractions
import functools
import io
import json
import logging
import pathlib
import random
import secrets
import statistics
import time
import uuid
from urllib.parse import quote

import ofscraper.utils.events as events
import ofscraper.utils.of_env.of_env as of_env

log = logging.getLogger("shared")

SDK_VERSION = "4.23.1"
MODE = "live"
CODEC = "vp8"
ROLE = "audience"
GATEWAY_FLAG = 4096
CHOOSE_SERVER_HOSTS = (
    "webrtc2-ap-web-1.agora.io",
    "webrtc2-2.ap.sd-rtn.com",
    "webrtc2-ap-web-3.agora.io",
    "webrtc2-4.ap.sd-rtn.com",
)
EDGES_TO_TRY = 3

# The payload types each browser gives its formats: Opus, VP8, H.264 baseline and high.
# Firefox has no H.264 high. It's still offered, under Chrome's number, so that a
# stream in that format can be recorded.
CHROME_FORMATS = (111, 96, 102, 108)
FIREFOX_FORMATS = (109, 120, 126, 108)

REQUEST_TIMEOUT = 10
PING_SECONDS = 3
MAX_MISSED_PINGS = 4
TICK_SECONDS = 0.25
BROADCASTER_GONE_SECONDS = 15
MEDIA_STALL_SECONDS = 20
FIRST_MEDIA_SECONDS = 30
KEY_FRAME_REQUEST_SECONDS = 1
AUDIO_ONLY_AFTER_SECONDS = 10
MAX_DRIFT_MS = 3000
# someone who joins gets the picture from a little earlier, sped up by a tenth
# (its RTP times too) until it has caught up with the sound: 0.9 s behind and
# 9 s of catching up in the streams measured
FAST_START_PACE = 1.1
FAST_START_LIMIT_MS = 15_000
MAX_FAILURES = 5
MAX_SESSIONS_WITHOUT_MEDIA = 3
# OnlyFans calls a stream over while its creator is briefly gone, so a recording
# waits this long for it to come back, asking this often
RETURN_SECONDS = 180
RETURN_CHECK_SECONDS = 10

FALLBACK_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)


class NotJoined(Exception):
    """The stream couldn't be recorded this way and nothing was saved."""


class GatewayError(Exception):
    def __init__(self, request: str, code):
        super().__init__(f"the Agora gateway refused {request!r} (code {code})")
        self.code = code


@dataclasses.dataclass(frozen=True)
class Credentials:
    app_id: str
    channel: str
    token: str
    uid: int


@dataclasses.dataclass(frozen=True)
class Edge:
    ip: str
    port: int
    ticket: str


@dataclasses.dataclass
class Gateway:
    ap_response: dict
    edges: list


# ------------------------------------------------------------------ messages


def _get(d, key):
    """``d[key]`` ignoring case: OnlyFans' casing of ``message`` isn't fixed."""
    if not isinstance(d, dict):
        return None
    if key in d:
        return d[key]
    lowered = key.lower()
    return next((v for k, v in d.items() if str(k).lower() == lowered), None)


def credentials(payload) -> Credentials | None:
    """The Agora viewer credentials in a ``streams/active/url`` response."""
    message = _get(payload, "message")
    if not _get(message, "success"):
        return None
    cred = _get(message, "agora_cred")
    if not isinstance(cred, dict):
        return None
    app_id, channel, token = cred.get("app_id"), cred.get("channel"), cred.get("token")
    if not (app_id and channel and token):
        return None
    try:
        uid = int(cred.get("user_id") or 0)
    except (TypeError, ValueError):
        uid = 0
    return Credentials(str(app_id), str(channel), str(token), uid)


def join_url(user_id) -> str:
    return of_env.getattr("STREAM_JOIN_URL").format(quote(str(user_id), safe=""))


def choose_server_request(cred: Credentials, session_id: str, opid: int, now_ms: int) -> dict:
    return {
        "appid": cred.app_id,
        "client_ts": now_ms,
        "opid": opid,
        "sid": session_id,
        "request_bodies": [
            {
                "uri": 22,
                "buffer": {
                    "cname": cred.channel,
                    # area code for both services, and role 2 (audience)
                    "detail": {"11": "GLOBAL", "17": "2", "22": "GLOBAL"},
                    "key": cred.token,
                    "service_ids": [11, 26],
                    "uid": cred.uid,
                },
            }
        ],
    }


def parse_choose_server(body: dict):
    """``(Gateway or None, error code)`` from a choose-server response."""
    gateway = next(
        (
            item.get("buffer")
            for item in body.get("response_body") or ()
            if isinstance(item, dict)
            and isinstance(item.get("buffer"), dict)
            and item["buffer"].get("flag") == GATEWAY_FLAG
        ),
        None,
    )
    if gateway is None:
        return None, 0
    code = gateway.get("code") or 0
    ticket = gateway.get("cert") or ""
    edges = [
        Edge(e["ip"], int(e["port"]), ticket)
        for e in gateway.get("edges_services") or ()
        if isinstance(e, dict) and e.get("ip") and int(e.get("port") or 0) > 0
    ]
    if code or not edges:
        return None, code
    detail = dict(gateway.get("detail") or {})
    detail.update(body.get("detail") or {})
    ap_response = {
        "code": code,
        "server_ts": body.get("enter_ts"),
        "uid": gateway.get("uid"),
        "cid": gateway.get("cid"),
        "cname": gateway.get("cname"),
        "detail": detail,
        "flag": GATEWAY_FLAG,
        "opid": body.get("opid"),
        "cert": ticket,
    }
    return Gateway(ap_response, edges), 0


def gateway_url(edge: Edge) -> str:
    return f"wss://{edge.ip.replace('.', '-')}.edge.agora.io:{edge.port}"


def _ortc_codecs(media, names, feedback) -> list:
    out = []
    for codec in media.rtp.codecs:
        if codec.name.lower() not in names:
            continue
        # the gateway matches browser spellings, lower case for opus
        name = "opus" if codec.name.lower() == "opus" else codec.name
        rtp_map = {"encodingName": name, "clockRate": codec.clockRate}
        if (codec.channels or 1) > 1:
            rtp_map["encodingParameters"] = codec.channels
        out.append(
            {
                "payloadType": codec.payloadType,
                "rtpMap": rtp_map,
                "rtcpFeedbacks": [
                    dict(zip(("type", "parameter"), entry.split(" ", 1))) for entry in feedback
                ],
                "fmtp": {"parameters": {k: str(v) for k, v in codec.parameters.items()}},
            }
        )
    return out


def _empty_capabilities() -> dict:
    return {"audioCodecs": [], "audioExtensions": [], "videoCodecs": [], "videoExtensions": []}


def local_ortc(offer_sdp: str) -> dict:
    """This receive-only peer in the gateway's ORTC form."""
    from aiortc.sdp import SessionDescription

    offer = SessionDescription.parse(offer_sdp)
    audio = next(m for m in offer.media if m.kind == "audio")
    video = next(m for m in offer.media if m.kind == "video")
    fingerprint = (audio.dtls or video.dtls).fingerprints[0]
    return {
        "iceParameters": {
            "iceUfrag": audio.ice.usernameFragment,
            "icePwd": audio.ice.password,
        },
        "dtlsParameters": {
            "fingerprints": [{"hashFunction": fingerprint.algorithm, "fingerprint": fingerprint.value}]
        },
        "rtpCapabilities": {
            "send": _empty_capabilities(),
            "recv": _empty_capabilities(),
            "sendrecv": {
                "audioCodecs": _ortc_codecs(audio, {"opus"}, ["transport-cc", "nack"]),
                "audioExtensions": [],
                "videoCodecs": _ortc_codecs(
                    video, {"vp8", "h264"}, ["transport-cc", "nack", "nack pli", "ccm fir"]
                ),
                "videoExtensions": [],
            },
        },
        "version": "2",
    }


def join_message(cred: Credentials, gateway: Gateway, edge: Edge, session_id: str,
                 user_agent: str, ortc: dict, now_ms: int) -> dict:
    return {
        "p2p_id": 1,
        "session_id": session_id,
        "app_id": cred.app_id,
        "channel_key": cred.token,
        "channel_name": cred.channel,
        "sdk_version": SDK_VERSION,
        "browser": user_agent,
        "process_id": f"process-{uuid.uuid4()}",
        "mode": MODE,
        "codec": CODEC,
        "role": ROLE,
        "has_changed_gateway": False,
        "ap_response": {**gateway.ap_response, "ticket": edge.ticket},
        "extend": "",
        "details": {},
        "features": {"rejoin": True},
        "attributes": {"userAttributes": {"enablePublishedUserList": True, "maxSubscription": 50}},
        "join_ts": now_ms,
        "ortc": ortc,
    }


def subscribe_message(stream_id, stream_type: str, ssrc_id) -> dict:
    return {
        "stream_id": stream_id,
        "stream_type": stream_type,
        "mode": MODE,
        "codec": CODEC,
        "p2p_id": 1,
        "twcc": False,
        "rtx": False,
        "extend": "",
        "ssrcId": ssrc_id,
    }


def _rtpmap(codec) -> str:
    channels = f"/{codec.channels}" if (codec.channels or 1) > 1 else ""
    return f"a=rtpmap:{codec.payloadType} {codec.name}/{codec.clockRate}{channels}"


def _fmtp(params: dict) -> str:
    return ";".join(f"{k}={v}" for k, v in params.items())


def _answer_codec_lines(server_codecs, media, fallback: str):
    """The answer's codec lines: the offered codecs the gateway accepts.

    An empty list from the gateway means "use the offered opus/vp8 entry",
    as the web player reads it."""
    offered = {c.payloadType: c for c in media.rtp.codecs}
    lines, pts = [], []
    for codec in server_codecs or ():
        pt = codec.get("payloadType")
        if pt not in offered:
            continue
        pts.append(pt)
        lines.append(_rtpmap(offered[pt]))
        for fb in codec.get("rtcpFeedbacks") or ():
            param = fb.get("parameter")
            lines.append(f"a=rtcp-fb:{pt} {fb.get('type')}{' ' + param if param else ''}")
        params = (codec.get("fmtp") or {}).get("parameters") or offered[pt].parameters
        if params:
            lines.append(f"a=fmtp:{pt} {_fmtp(params)}")
    if not pts:
        for codec in media.rtp.codecs:
            if codec.name.lower() == fallback:
                pts.append(codec.payloadType)
                lines.append(_rtpmap(codec))
                if codec.parameters:
                    lines.append(f"a=fmtp:{codec.payloadType} {_fmtp(codec.parameters)}")
    return lines, pts


def answer_sdp(offer_sdp: str, server_ortc: dict) -> str:
    """The remote answer, built from the gateway's ORTC parameters."""
    from aiortc.sdp import SessionDescription

    offer = SessionDescription.parse(offer_sdp)
    caps = server_ortc.get("rtpCapabilities") or {}
    send = caps.get("sendrecv") or caps.get("send") or {}
    ice = server_ortc.get("iceParameters") or {}
    dtls = server_ortc.get("dtlsParameters") or {}
    fingerprint = (dtls.get("fingerprints") or [{}])[0]
    setup = "passive" if dtls.get("role") == "server" else "active"
    mids = [m.rtp.muxId for m in offer.media]

    sdp = [
        "v=0", "o=- 0 0 IN IP4 127.0.0.1", "s=AgoraGateway", "t=0 0",
        f"a=group:BUNDLE {' '.join(mids)}", "a=ice-lite", "a=msid-semantic: WMS",
    ]
    for media in offer.media:
        lines, pts = _answer_codec_lines(
            send.get(f"{media.kind}Codecs"), media, "opus" if media.kind == "audio" else "vp8"
        )
        sdp += [
            f"m={media.kind} 9 UDP/TLS/RTP/SAVPF {' '.join(map(str, pts))}",
            "c=IN IP4 127.0.0.1",
            "a=rtcp:9 IN IP4 0.0.0.0",
            f"a=ice-ufrag:{ice.get('iceUfrag')}",
            f"a=ice-pwd:{ice.get('icePwd')}",
            f"a=fingerprint:{fingerprint.get('algorithm') or fingerprint.get('hashFunction')} "
            f"{fingerprint.get('fingerprint')}",
            f"a=setup:{setup}",
            f"a=mid:{media.rtp.muxId}",
        ]
        sdp += [
            f"a=candidate:{c.get('foundation')} 1 {c.get('protocol')} {c.get('priority')} "
            f"{c.get('ip')} {c.get('port')} typ {c.get('type')}"
            for c in ice.get("candidates") or ()
        ]
        sdp += ["a=sendonly", "a=rtcp-mux", "a=rtcp-rsize", *lines]
    return "\r\n".join(sdp) + "\r\n"


# ------------------------------------------------------------------ aiortc glue


def _offer_codecs(user_agent: str) -> dict:
    """The codecs this viewer offers, with the payload types its browser uses."""
    from aiortc.rtcrtpparameters import RTCRtcpFeedback, RTCRtpCodecParameters

    opus, vp8, h264_baseline, h264_high = FIREFOX_FORMATS if "Firefox/" in user_agent else CHROME_FORMATS
    video_fb = [RTCRtcpFeedback(type="nack"), RTCRtcpFeedback(type="nack", parameter="pli")]
    h264 = {"level-asymmetry-allowed": 1, "packetization-mode": 1}
    return {
        "audio": [
            RTCRtpCodecParameters(
                mimeType="audio/opus", clockRate=48000, channels=2, payloadType=opus,
                rtcpFeedback=[RTCRtcpFeedback(type="nack")],
                parameters={"minptime": 10, "useinbandfec": 1},
            )
        ],
        "video": [
            RTCRtpCodecParameters(mimeType="video/VP8", clockRate=90000, payloadType=vp8,
                                  rtcpFeedback=video_fb),
            RTCRtpCodecParameters(mimeType="video/H264", clockRate=90000, payloadType=h264_baseline,
                                  rtcpFeedback=video_fb, parameters={**h264, "profile-level-id": "42e01f"}),
            RTCRtpCodecParameters(mimeType="video/H264", clockRate=90000, payloadType=h264_high,
                                  rtcpFeedback=video_fb, parameters={**h264, "profile-level-id": "640c1f"}),
        ],
    }


@dataclasses.dataclass
class EncodedFrame:
    codec: str  # "vp8", "h264" or "opus"
    data: bytes
    timestamp: int  # RTP clock, from 0 at the session's first packet


class _Passthrough:
    """Stands in for aiortc's decoder: hands the reassembled frame on as it is."""

    def __init__(self, codec):
        self.codec = codec.name.lower()

    def decode(self, encoded_frame):
        return [EncodedFrame(self.codec, bytes(encoded_frame.data), encoded_frame.timestamp)]


def _use_passthrough_decoders():
    # aiortc's receiver looks its decoder up here, once per codec; nothing
    # else in the app uses aiortc, so the swap is process-wide on purpose
    import aiortc.rtcrtpreceiver as receiver

    receiver.get_decoder = _Passthrough


async def _create_offer(pc, user_agent: str = FALLBACK_USER_AGENT):
    import unittest.mock

    import aiortc.rtcpeerconnection as peerconnection

    # safe with several streams joining at once: createOffer never gives way to
    # other tasks (test_two_streams_joining_together_cant_mix_up_their_codecs)
    with unittest.mock.patch.dict(peerconnection.CODECS, _offer_codecs(user_agent)):
        offer = await pc.createOffer()
    await pc.setLocalDescription(offer)
    return pc.localDescription.sdp


# ------------------------------------------------------------------ gateway


class GatewaySocket:
    """Agora's JSON-over-WebSocket gateway: requests carry an ``_id`` that the
    response repeats; other frames are events."""

    def __init__(self, ws, on_event):
        self.ws = ws
        self.on_event = on_event
        self.pending = {}
        self.closed = asyncio.get_running_loop().create_future()
        self.tasks = {asyncio.ensure_future(self._receive())}

    async def request(self, kind: str, message=None, timeout=REQUEST_TIMEOUT) -> dict:
        request_id = secrets.token_hex(3)
        frame = {"_id": request_id, "_type": kind}
        if message is not None:
            frame["_message"] = message
        answer = asyncio.get_running_loop().create_future()
        self.pending[request_id] = answer
        try:
            await self.ws.send_str(json.dumps(frame, separators=(",", ":")))
            result = await asyncio.wait_for(answer, timeout)
        finally:
            self.pending.pop(request_id, None)
        body = result.get("_message") or {}
        if result.get("_result") != "success":
            raise GatewayError(kind, body.get("error_code", body.get("code", -1)))
        return body

    def start_keep_alive(self):
        self.tasks.add(asyncio.ensure_future(self._ping()))

    async def _receive(self):
        import aiohttp

        reason = "the gateway closed the connection"
        try:
            async for msg in self.ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                try:
                    frame = json.loads(msg.data)
                except ValueError:
                    continue
                answer = self.pending.get(frame.get("_id"))
                if answer is not None:
                    if not answer.done():
                        answer.set_result(frame)
                elif frame.get("_type"):
                    self.on_event(frame["_type"], frame.get("_message") or {})
        except Exception as e:
            reason = str(e) or type(e).__name__
        for answer in self.pending.values():
            if not answer.done():
                answer.set_exception(ConnectionError(reason))
        if not self.closed.done():
            self.closed.set_result(reason)

    async def _ping(self):
        missed = 0
        while not self.closed.done():
            await asyncio.sleep(PING_SECONDS)
            try:
                await self.request("ping")
                missed = 0
            except (asyncio.TimeoutError, ConnectionError, GatewayError):
                missed += 1
                if missed >= MAX_MISSED_PINGS:
                    log.debug("the Agora gateway stopped answering pings")
                    await self.ws.close()
                    return

    async def close(self):
        try:
            await self.request("leave", timeout=3)
        except Exception:
            # the gateway drops viewers that disappear
            pass
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.ws.close()


# ------------------------------------------------------------------ writing


def _is_key_frame(codec: str, data: bytes) -> bool:
    if codec == "vp8":
        return bool(data) and not data[0] & 1
    # H.264 in Annex B: look for an IDR slice
    i = data.find(b"\x00\x00\x01")
    while i != -1 and i + 3 < len(data):
        if data[i + 3] & 0x1F == 5:
            return True
        i = data.find(b"\x00\x00\x01", i + 3)
    return False


def _frame_size(codec: str, data: bytes):
    """The picture size of a key frame (decoding just that frame), or None."""
    import av

    try:
        ctx = av.CodecContext.create(codec, "r")
        for frame in ctx.decode(av.Packet(data)):
            return frame.width, frame.height
        for frame in ctx.decode(None):
            return frame.width, frame.height
    except Exception as e:
        log.debug(f"couldn't read the {codec} picture size: {e}")
    return None


class Timeline:
    """Maps one track's RTP times to the recording's milliseconds.

    Each track is anchored to its first frame's arrival time, so separately
    clocked tracks line up, and a rejoin shows as a gap. A jump of more than
    ``MAX_DRIFT_MS`` from arrival time (a new source) re-anchors."""

    def __init__(self, clock_rate: int):
        self.clock_rate = clock_rate
        self.reset()
        self.last_ms = None

    def reset(self):
        self.anchor_ts = self.anchor_ms = None

    def map(self, timestamp: int, arrival_ms: int) -> int:
        if self.anchor_ts is not None:
            ms = self.anchor_ms + (timestamp - self.anchor_ts) * 1000 // self.clock_rate
            if abs(ms - arrival_ms) <= MAX_DRIFT_MS:
                self.last_ms = ms if self.last_ms is None else max(ms, self.last_ms + 1)
                return self.last_ms
        self.anchor_ts = timestamp
        self.anchor_ms = arrival_ms if self.last_ms is None else max(arrival_ms, self.last_ms + 1)
        self.last_ms = self.anchor_ms
        return self.last_ms


class FastStart:
    """Finds where a session's sped-up start ends, and its pictures' own times.

    The pictures come at one pace until they have caught up and a tenth slower
    after that. Against a pace halfway between, their times fall back and then
    gain, so the turn is the lowest point, however uneven the pictures are."""

    WINDOW = 30

    def __init__(self):
        self.times = []
        self.steps = []  # between pictures; a pause counts as no more than a few pictures
        self.first_pace = None
        self.gain = self.lowest = 0
        self.end = 0  # the picture that had caught up
        self.behind = 0

    def add(self, ms: float) -> bool:
        """Add the next picture's time; True once the start can be written."""
        self.times.append(ms)
        last = len(self.times) - 1
        if last == 0:
            return False
        step = ms - self.times[-2]
        if self.first_pace is not None:
            self._look_for_turn(last, min(step, 3 * self.first_pace))
        else:
            self.steps.append(step)
            if last == self.WINDOW:
                middle = statistics.median(self.steps)
                self.steps = [min(s, 3 * middle) for s in self.steps]
                self.first_pace = max(statistics.fmean(self.steps), 1)
                self.end = last
        return bool(self.behind) or ms - self.times[0] >= FAST_START_LIMIT_MS

    def _look_for_turn(self, last: int, step: float):
        self.steps.append(step)
        self.gain += step - self.first_pace * (1 + FAST_START_PACE) / 2
        if self.gain <= self.lowest:
            self.lowest, self.end = self.gain, last
        elif last - self.end >= 2 * self.WINDOW:  # long enough that one pause doesn't look like it
            slower = statistics.fmean(self.steps[self.end:]) / self.first_pace
            if abs(slower - FAST_START_PACE) < 0.04:
                self.behind = (self.times[self.end] - self.times[0]) * (FAST_START_PACE - 1)

    def own_time(self, ms: float) -> int:
        """When a picture belongs, against the sound."""
        if not self.behind or ms >= self.times[self.end]:
            return round(ms)
        return round(self.times[self.end] - (self.times[self.end] - ms) * FAST_START_PACE)


@functools.cache
def _opus_header() -> bytes:
    """A file with an Opus track to copy the header from. The stream comes without one, Matroska requires it, and
    Android's player refuses a file that has none."""
    import av

    file = io.BytesIO()
    with av.open(file, "w", format="matroska") as made:
        track = made.add_stream("libopus", rate=48000, layout="stereo")
        silence = av.AudioFrame(format="s16", layout="stereo", samples=960)
        silence.sample_rate = 48000
        for plane in silence.planes:
            plane.update(bytes(plane.buffer_size))
        for packet in (*track.encode(silence), *track.encode(None)):
            made.mux(packet)
    return file.getvalue()


class MkvWriter:
    """Writes encoded frames to Matroska files as they arrive, unchanged.

    Nothing is written before the first video key frame (or, for a broadcast
    with no video, ``AUDIO_ONLY_AFTER_SECONDS`` of sound), so each file plays
    from its start. When the video can't go in the open file (video after an
    audio-only start, or another codec after a rejoin), the file is closed and
    the next part starts at the next key frame.

    The start of each session is held until its picture has caught up with the
    sound (see ``FastStart``), so it can be written at its own times."""

    def __init__(self, out: pathlib.Path, on_open=None, clock=time.monotonic):
        self.out = out
        self.on_open = on_open
        self.clock = clock
        self.origin = clock()
        self.paths = []
        self.starts = {}  # when each file's first picture or sound came, in seconds since 1970
        self.problem = None  # why nothing more can be saved, such as a full disk
        self.container = self.video = self.audio = None
        self.video_codec = None
        self.part_start_ms = 0
        self.first_audio_ms = None
        self.timelines = {"video": Timeline(90000), "audio": Timeline(48000)}
        self.last_media = None
        self.start = FastStart()
        self.held = []
        self.last_written = {}

    @property
    def started(self) -> bool:
        return bool(self.paths)

    @property
    def wants_key_frame(self) -> bool:
        return self.container is None or self.video is None

    def new_session(self):
        self._release()
        self.start = FastStart()
        for timeline in self.timelines.values():
            timeline.reset()
        self.first_audio_ms = None

    def _now_ms(self) -> int:
        return int((self.clock() - self.origin) * 1000)

    def _open(self, video_codec=None, size=None):
        import av

        self.close()
        part = len(self.paths) + 1
        path = self.out if part == 1 else self.out.with_name(f"{self.out.stem}_part{part}{self.out.suffix}")
        # written twice a second instead of every 5, for who watches it meanwhile (--live-view)
        self.container = av.open(str(path), "w", format="matroska",
                                 options={"cluster_time_limit": "500", "flush_packets": "1"})
        self.video = None
        if video_codec:
            self.video = self.container.add_mux_stream(video_codec, width=size[0], height=size[1])
            self.video.time_base = fractions.Fraction(1, 1000)
        with av.open(io.BytesIO(_opus_header())) as made:
            self.audio = self.container.add_stream_from_template(made.streams.audio[0])
        self.audio.time_base = fractions.Fraction(1, 1000)
        self.video_codec = video_codec
        self.part_start_ms = None
        self.last_written = {}
        self.paths.append(path)
        log.debug(f"recording to {path.name} ({video_codec or 'sound only'})")
        if self.on_open:
            self.on_open(path, part)

    def _write(self, stream, data: bytes, ms: int, key: bool = False):
        if self.start is None or stream is self.audio and not self.held:
            self._mux(stream, data, ms, key)
            return
        self.held.append((stream, data, ms, key))
        settled = stream is self.video and self.start.add(ms)
        if settled or ms - self.held[0][2] >= FAST_START_LIMIT_MS:
            self._release()

    def _release(self):
        """Write what was held, each picture at its own time."""
        if not self.held:
            return
        start, held, self.start, self.held = self.start, self.held, None, []
        if start.behind:
            log.debug(f"the picture started {start.behind:.0f} ms behind the sound; put back in time")
        moved = [(stream, data, start.own_time(ms) if stream is self.video else ms, key)
                 for stream, data, ms, key in held]
        for item in sorted(moved, key=lambda item: item[2]):
            self._mux(*item)

    def _mux(self, stream, data: bytes, ms: int, key: bool = False):
        import av

        if self.part_start_ms is None:
            self.part_start_ms = ms
            self.starts[self.paths[-1]] = time.time() - (self._now_ms() - ms) / 1000
        # after a rejoin, a picture's own time can be before the last one written
        ms = self.last_written[stream.index] = max(ms, self.last_written.get(stream.index, ms - 1) + 1)
        packet = av.Packet(data)
        packet.stream = stream
        packet.time_base = stream.time_base
        packet.pts = packet.dts = max(0, ms - self.part_start_ms)
        packet.is_keyframe = key
        self.container.mux(packet)

    def add(self, kind: str, frame: EncodedFrame):
        arrival = self._now_ms()
        self.last_media = self.clock()
        ms = self.timelines[kind].map(frame.timestamp, arrival)
        if kind == "audio":
            if self.container is None:
                if self.first_audio_ms is None:
                    self.first_audio_ms = arrival
                if arrival - self.first_audio_ms < AUDIO_ONLY_AFTER_SECONDS * 1000:
                    return
                self._open()
            self._write(self.audio, frame.data, ms)
            return
        key = _is_key_frame(frame.codec, frame.data)
        if self.container is not None and self.video_codec == frame.codec:
            self._write(self.video, frame.data, ms, key)
            return
        if not key:
            return
        size = _frame_size(frame.codec, frame.data)
        if size is None:
            return
        self._open(frame.codec, size)
        self._write(self.video, frame.data, ms, True)

    def close(self):
        if self.container is not None:
            try:
                self._release()
                self.container.close()
            except Exception as e:
                log.warning(f"couldn't finish {self.paths[-1].name}: {e}")
            self.container = self.video = self.audio = None


# ------------------------------------------------------------------ a session


async def _choose_server(http, cred: Credentials, session_id: str, proxy):
    import aiohttp

    request = json.dumps(
        choose_server_request(cred, session_id, random.randint(1, 10**12), int(time.time() * 1000)),
        separators=(",", ":"),
    )
    code = 0
    for host in CHOOSE_SERVER_HOSTS:
        # multipart, as the web SDK sends it: Agora answers a url-encoded form with 502
        form = aiohttp.FormData(default_to_multipart=True)
        form.add_field("request", request)
        try:
            async with http.post(f"https://{host}/api/v2/transpond/webrtc?v=2", data=form,
                                 proxy=proxy) as r:
                if r.status != 200:
                    continue
                gateway, code = parse_choose_server(json.loads(await r.text()))
                if gateway:
                    return gateway
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            log.debug(f"Agora edge lookup failed at {host}: {e}")
    raise ConnectionError(f"Agora granted no gateway for the stream (code {code})")


async def run_session(http, cred: Credentials, writer: MkvWriter, user_agent: str,
                      stop: asyncio.Event, proxy=None) -> bool:
    """Join once and record until the connection ends; True if media came."""
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from aiortc.mediastreams import MediaStreamError

    _use_passthrough_decoders()
    session_id = secrets.token_hex(16).upper()
    gateway = await _choose_server(http, cred, session_id, proxy)
    try:
        writer.new_session()
    except OSError as e:  # what was held from the last session couldn't be saved
        writer.problem = e
        return False

    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    audio = pc.addTransceiver("audio", direction="recvonly")
    video = pc.addTransceiver("video", direction="recvonly")
    socket = None
    readers = []
    subscribing = set()
    joining = {"broadcaster": None, "left_at": None, "lost": None}
    state = {**joining, "subscribed": set()}
    got_media = False

    def on_event(kind, message):
        uid = message.get("uid")
        if kind in ("on_add_video_stream", "on_add_audio_stream"):
            state["broadcaster"] = uid
            state["left_at"] = None
            task = asyncio.ensure_future(
                subscribe(socket, "video" if kind == "on_add_video_stream" else "audio", message))
            subscribing.add(task)
            task.add_done_callback(subscribing.discard)
        elif kind == "on_user_online" and uid == state["broadcaster"]:
            state["left_at"] = None
        elif kind == "on_user_offline" and uid == state["broadcaster"]:
            log.debug(f"the broadcaster left the channel ({message.get('reason')})")
            state["left_at"] = time.monotonic()
        elif kind == "on_p2p_lost":
            state["lost"] = "the media path was lost"
        elif kind == "on_notification" and message.get("action") == "quit":
            state["lost"] = f"the gateway asked the viewer to quit (code {message.get('code')})"

    async def subscribe(socket, kind, message):
        key = (kind, message.get("uid"), message.get("ssrcId"))
        if None in key or key in state["subscribed"]:
            return
        state["subscribed"].add(key)
        try:
            await socket.request("subscribe", subscribe_message(key[1], kind, key[2]), timeout=15)
        except Exception as e:
            state["lost"] = f"subscribing to the {kind} failed: {e}"

    async def leave():
        """Close the gateway connection, with whatever was still asked of it."""
        nonlocal socket
        if socket is not None:
            await socket.close()
            socket = None
        tasks = list(subscribing)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def read(kind, track):
        nonlocal got_media
        while True:
            try:
                frame = await track.recv()
            except MediaStreamError:
                return
            got_media = True
            try:
                writer.add(kind, frame)
            except OSError as e:  # the disk, not the frame: later ones won't be saved either
                writer.problem = e
                return
            except Exception as e:
                log.debug(f"a {kind} frame couldn't be written: {e}")

    try:
        offer = await _create_offer(pc, user_agent)
        ortc = local_ortc(offer)
        last_error = None
        for edge in gateway.edges[:EDGES_TO_TRY]:
            try:
                ws = await http.ws_connect(gateway_url(edge), headers={"User-Agent": user_agent},
                                           proxy=proxy, autoping=True)
                socket = GatewaySocket(ws, on_event)
                joined = await socket.request(
                    "join_v3",
                    join_message(cred, gateway, edge, session_id, user_agent, ortc, int(time.time() * 1000)),
                )
                if not isinstance(joined.get("ortc"), dict):
                    raise ConnectionError("the gateway returned no connection parameters")
                await pc.setRemoteDescription(RTCSessionDescription(answer_sdp(offer, joined["ortc"]), "answer"))
                socket.start_keep_alive()
                break
            except Exception as e:
                last_error = e
                log.debug(f"couldn't join through Agora edge {edge.ip}: {e}")
                await leave()
                # what this edge said doesn't hold for the next one
                state.update(joining, subscribed=set())
        if socket is None:
            raise ConnectionError(f"couldn't join the stream through any Agora edge: {last_error}")

        readers = [asyncio.ensure_future(read("audio", audio.receiver.track)),
                   asyncio.ensure_future(read("video", video.receiver.track))]
        connected = time.monotonic()
        last_key_request = 0.0
        while not stop.is_set():
            await asyncio.sleep(TICK_SECONDS)
            now = time.monotonic()
            if writer.problem:
                break
            if socket.closed.done():
                log.debug(f"Agora gateway connection lost: {socket.closed.result()}")
                break
            if pc.connectionState in ("failed", "closed"):
                log.debug(f"Agora media connection {pc.connectionState}")
                break
            if state["lost"]:
                log.debug(state["lost"])
                break
            if state["left_at"] is not None and now - state["left_at"] >= BROADCASTER_GONE_SECONDS:
                break
            last = writer.last_media if got_media else None
            if (now - last >= MEDIA_STALL_SECONDS) if last else (now - connected >= FIRST_MEDIA_SECONDS):
                log.debug("no media from the stream for a while")
                break
            if got_media and writer.wants_key_frame and now - last_key_request >= KEY_FRAME_REQUEST_SECONDS:
                last_key_request = now
                await _request_key_frame(video.receiver)
        return got_media
    finally:
        for task in readers:
            task.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        await leave()
        await pc.close()


async def _request_key_frame(receiver):
    """Ask the broadcaster for a key frame (a picture loss indication)."""
    try:
        for source in receiver.getSynchronizationSources():
            await receiver._send_rtcp_pli(source.source)
    except Exception as e:
        log.debug(f"couldn't ask for a key frame: {e}")


# ------------------------------------------------------------------ MP4

# video MP4 can hold as it is; anything else (VP8) stays in its Matroska file
MP4_VIDEO = {"h264", "hevc", "vp9", "av1"}


def to_mp4(ffmpeg, src: pathlib.Path) -> pathlib.Path | None:
    """Convert a finished recording to MP4 beside it, then delete it.

    H.264 video is copied and the sound becomes AAC. A VP8 recording is kept as it is:
    an MP4 would mean encoding the whole picture again, and Matroska plays everywhere
    that matters. Returns the MP4, or None (keeping ``src``) when there isn't one."""
    import os
    import subprocess

    import av

    if not ffmpeg or src.suffix.lower() == ".mp4":
        return None
    try:
        with av.open(str(src)) as container:
            video = container.streams.video[0].codec_context.name if container.streams.video else None
    except Exception as e:
        log.warning(f"couldn't read {src.name} to convert it to MP4: {e}")
        return None
    if video is not None and video not in MP4_VIDEO:
        log.info(f"{src.name} is kept as {src.suffix}: its {video} video would have to be encoded again for MP4")
        return None
    dst = src.with_suffix(".mp4")
    tmp = src.with_name(f"{src.stem}.tmp.mp4")
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(src),
               "-map", "0:v?", "-map", "0:a?", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
               # silence where no sound came, so players that only count samples stay in time
               "-af", "aresample=async=1:first_pts=0",
               "-movflags", "+faststart", str(tmp)]
    try:
        proc = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL)
        if proc.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
            os.replace(tmp, dst)
            src.unlink()
            return dst
        log.warning(f"couldn't convert {src.name} to MP4, so it's kept as it is: "
                    f"{proc.stderr.decode(errors='replace').strip()[:300]}")
    except Exception as e:
        log.warning(f"couldn't convert {src.name} to MP4, so it's kept as it is: {e}")
    tmp.unlink(missing_ok=True)
    return None


# ------------------------------------------------------------------ a recording


def is_over(status: int, text: str) -> bool:
    """Whether a refusal means the stream has ended."""
    return status == 403 and "stream is unavailable" in text.lower()


def about_the_stream(status: int, text: str) -> bool:
    """Whether a refusal is about the stream (over, or not paid for) and not the login."""
    return is_over(status, text) or (status == 403 and "ensure you have paid" in text.lower())


async def fetch_credentials(c, user_id) -> Credentials | None:
    """Viewer credentials, or None when the creator isn't live."""
    async with c.requests_async(url=join_url(user_id), is_answer=about_the_stream) as r:
        if r.status in (400, 404):
            return None
        if r.status == 403:
            if is_over(r.status, await r.text_()):
                return None
            r.raise_for_status()
        if not 200 <= r.status < 300:
            raise ConnectionError(f"OnlyFans answered {r.status} for the stream's credentials")
        payload = await r.json_()
    cred = credentials(payload)
    if cred is None:
        raise NotJoined("OnlyFans gave no Agora credentials for the stream")
    return cred


async def capture(c, *, username: str, user_id, out: pathlib.Path, stop: asyncio.Event,
                  user_agent=None, proxy=None, account_id=None, same_stream=None, chat=None, ended=None):
    """Record ``username``'s livestream until it ends or ``stop`` is set.

    Returns the saved files (more than one when the video had to start a new
    part), or None when the creator wasn't live. Raises ``NotJoined`` when
    nothing could be recorded this way, and ``OSError`` when nothing could be
    saved. When saving fails later on, the recording stops with what it has.

    A recording that has begun waits ``RETURN_SECONDS`` for a stream that broke
    off, or couldn't be joined again, before it ends.

    ``same_stream`` is asked before rejoining: the recording ends when it says
    the creator's stream is another one by now.

    ``ended`` is told when the last picture or sound came, in seconds since 1970.

    With ``chat`` (a ``live_chat.StreamChat``), what was said is written beside
    each saved file."""
    import aiohttp

    def opened(path, part):
        log.info(f"{username}: recording livestream to {path.name}")
        events.emit_sync(
            "live_stream", site="onlyfans", account_id=account_id, username=username,
            status="recording", part_path=path, part_num=part, started_at=time.time(),
            reason=path.name,
        )

    out.parent.mkdir(parents=True, exist_ok=True)
    writer = MkvWriter(out, on_open=opened)
    failures = without_media = 0
    away_since = None
    user_agent = user_agent or FALLBACK_USER_AGENT

    def may_return() -> bool:
        """Whether a recording that lost its stream should wait for it a little longer."""
        nonlocal away_since
        if not writer.started:
            return False
        if away_since is None:
            away_since = time.monotonic()
            log.info(f"{username}: the livestream broke off, waiting up to "
                     f"{RETURN_SECONDS // 60} minutes for it to come back")
        return time.monotonic() - away_since < RETURN_SECONDS

    async def pause(seconds):
        try:
            await asyncio.wait_for(stop.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as http:
            while not stop.is_set() and not writer.problem:
                try:
                    cred = await fetch_credentials(c, user_id)
                    if cred is None:
                        if not may_return():
                            break
                        await pause(RETURN_CHECK_SECONDS)
                        continue
                    if writer.started and same_stream and not await same_stream():
                        break
                    got = await run_session(http, cred, writer, user_agent, stop, proxy)
                except NotJoined:
                    if writer.started:
                        break
                    raise
                except Exception as e:
                    # a stream that has to be bought first, for one: asking again won't help
                    if not writer.started and getattr(e, "status", None) == 403:
                        raise NotJoined("OnlyFans refused (HTTP 403)") from e
                    failures += 1
                    log.debug(f"{username}: livestream connection failed ({failures}/{MAX_FAILURES}): {e}")
                    if failures >= MAX_FAILURES and not may_return():
                        if not writer.started:
                            raise NotJoined(str(e)) from e
                        break
                    await pause(min(2 * failures, RETURN_CHECK_SECONDS))
                    continue
                failures = 0
                if got:
                    away_since = None
                without_media = 0 if got else without_media + 1
                if without_media >= MAX_SESSIONS_WITHOUT_MEDIA:
                    if not writer.started:
                        raise NotJoined("joining the stream brought no video or sound")
                    break
                if not stop.is_set() and not writer.problem:
                    log.debug(f"{username}: rejoining the livestream")
    finally:
        writer.close()
    if ended and writer.last_media is not None:
        ended(time.time() - (writer.clock() - writer.last_media))
    if not writer.started:
        if writer.problem:  # not even the first file could be made
            raise writer.problem
        return None
    if writer.problem:
        for path in list(writer.paths):
            if not path.stat().st_size:
                path.unlink()
                writer.paths.remove(path)
        if not writer.paths:
            raise writer.problem
        log.warning(f"{username}: the livestream recording stopped, it can't be saved: "
                    f"{writer.problem.strerror or writer.problem}")
    for path in writer.paths:
        log.info(f"{username}: livestream saved to {path.name}")
    if chat:
        await chat.last_look()
        chat.save(writer.starts, writer.paths)
    return writer.paths
