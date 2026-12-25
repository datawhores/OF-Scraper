"""Recording OnlyFans livestreams by joining Agora directly (``live_agora``).

Nothing here talks to OnlyFans or Agora. The end-to-end test stands up a fake
Agora gateway on localhost with a real aiortc peer as the broadcaster, so the
join, the WebRTC connection and the Matroska file are all real.
"""

import asyncio
import contextlib
import fractions
import json
import pathlib
from types import SimpleNamespace

import aiohttp
import av
import pytest

from ofscraper.sites.onlyfans import live_agora

# PyAV 19 warns that aiortc's VP8 encoder passes an option libvpx ignores
# ("partitions"). Only these tests encode (as the broadcaster); the recorder
# never does. The message, not the class: PyAV 18 has no UnusedOptionWarning.
pytestmark = pytest.mark.filterwarnings("ignore:The libvpx encoder did not use these options")

CRED = live_agora.Credentials("app-1", "channel_1", "token-value", 1234)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


# ------------------------------------------------------------------ messages


@pytest.mark.parametrize("message_key", ["message", "Message"])
def test_credentials_are_read_whatever_the_casing(message_key):
    payload = {message_key: {"success": True, "agora_cred": {
        "app_id": "app-1", "channel": "channel_1", "token": "token-value", "user_id": 1234}}}
    assert live_agora.credentials(payload) == CRED


@pytest.mark.parametrize("payload", [
    {},
    {"message": {"success": False, "agora_cred": {"app_id": "a", "channel": "c", "token": "t"}}},
    {"message": {"success": True, "agora_cred": {"app_id": "a", "channel": "", "token": "t"}}},
    {"message": {"success": True}},
    [],
])
def test_unusable_credentials_are_none(payload):
    assert live_agora.credentials(payload) is None


def test_the_join_url_is_signed_as_it_is_sent():
    import httpx
    import yarl

    url = live_agora.join_url(1234)
    assert url.startswith("https://onlyfans.com/api2/v2/users/1234/streams/active/url?extension=")
    assert "agora_direct" in url
    # both HTTP clients send the query unchanged, so the signature matches it
    assert str(yarl.URL(url)) == url
    assert str(httpx.URL(url)) == url


def test_the_choose_server_request_asks_as_an_audience_member():
    body = live_agora.choose_server_request(CRED, "SID", 42, 5)
    buffer = body["request_bodies"][0]["buffer"]
    assert (body["appid"], body["sid"], body["opid"]) == ("app-1", "SID", 42)
    assert (buffer["cname"], buffer["key"], buffer["uid"]) == ("channel_1", "token-value", 1234)
    assert buffer["service_ids"] == [11, 26]
    assert buffer["detail"]["17"] == "2"


def test_the_choose_server_response_gives_the_edges_and_their_ticket():
    body = {"detail": {"502": "192.0.2.1"}, "enter_ts": 10, "opid": 42, "response_body": [
        {"buffer": {"cert": "ticket", "cid": 7, "cname": "channel_1", "code": 0, "flag": 4096, "uid": 1234,
                    "detail": {"8": "99"},
                    "edges_services": [{"ip": "192.0.2.10", "port": 4710}, {"ip": "192.0.2.11", "port": 4711}]}},
        {"buffer": {"cert": "relay", "code": 0, "flag": 4194310,
                    "edges_services": [{"ip": "192.0.2.20", "port": 3478}]}},
    ]}
    gateway, code = live_agora.parse_choose_server(body)
    assert code == 0
    assert gateway.edges == [live_agora.Edge("192.0.2.10", 4710, "ticket"),
                             live_agora.Edge("192.0.2.11", 4711, "ticket")]
    assert gateway.ap_response["cid"] == 7
    assert gateway.ap_response["detail"] == {"8": "99", "502": "192.0.2.1"}
    assert live_agora.gateway_url(gateway.edges[0]) == "wss://192-0-2-10.edge.agora.io:4710"


def test_the_choose_server_request_is_sent_as_multipart(monkeypatch):
    # Agora answers a url-encoded form with 502 and no gateway; only multipart/form-data works,
    # and aiohttp sends a form of plain text fields url-encoded unless told otherwise
    import aiohttp

    sent = []

    class Reply:
        status = 200

        async def text(self):
            return json.dumps({"response_body": [{"buffer": {
                "cert": "ticket", "code": 0, "flag": 4096, "edges_services": [{"ip": "192.0.2.10", "port": 4710}]}}]})

    class Http:
        @contextlib.asynccontextmanager
        async def post(self, url, data=None, **kwargs):
            sent.append(data())
            yield Reply()

    gateway = asyncio.run(live_agora._choose_server(Http(), CRED, "SID", None))
    assert gateway.edges == [live_agora.Edge("192.0.2.10", 4710, "ticket")]
    assert isinstance(sent[0], aiohttp.MultipartWriter)
    assert sent[0].headers["Content-Type"].startswith("multipart/form-data")


def test_a_choose_server_error_gives_no_gateway():
    body = {"response_body": [{"buffer": {"code": 2010009, "flag": 4096, "edges_services": []}}]}
    assert live_agora.parse_choose_server(body) == (None, 2010009)


def test_the_join_message_carries_the_ticket_and_audience_role():
    gateway = live_agora.Gateway({"cid": 7}, [live_agora.Edge("192.0.2.10", 4710, "ticket")])
    join = live_agora.join_message(CRED, gateway, gateway.edges[0], "SID", "agent", {}, 5)
    assert (join["role"], join["mode"], join["channel_key"]) == ("audience", "live", "token-value")
    assert join["ap_response"]["ticket"] == "ticket"
    assert "ticket" not in gateway.ap_response


def test_the_subscribe_message_names_the_stream_and_its_ssrc():
    message = live_agora.subscribe_message(99, "video", 40000)
    assert (message["stream_id"], message["stream_type"], message["ssrcId"]) == (99, "video", 40000)


async def make_offer():
    from aiortc import RTCConfiguration, RTCPeerConnection

    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    pc.addTransceiver("audio", direction="recvonly")
    pc.addTransceiver("video", direction="recvonly")
    try:
        return await live_agora._create_offer(pc), pc
    except BaseException:
        await pc.close()
        raise


def test_the_offer_describes_a_receive_only_browser_in_ortc_form():
    async def main():
        offer, pc = await make_offer()
        await pc.close()
        return offer

    offer = asyncio.run(main())
    ortc = live_agora.local_ortc(offer)
    caps = ortc["rtpCapabilities"]["sendrecv"]
    assert ortc["iceParameters"]["iceUfrag"]
    assert ortc["dtlsParameters"]["fingerprints"][0]["hashFunction"] == "sha-256"
    [audio] = caps["audioCodecs"]
    assert audio["rtpMap"] == {"encodingName": "opus", "clockRate": 48000, "encodingParameters": 2}
    assert audio["payloadType"] == 111
    assert [c["payloadType"] for c in caps["videoCodecs"]] == [96, 102, 108]
    assert {"type": "nack", "parameter": "pli"} in caps["videoCodecs"][0]["rtcpFeedbacks"]
    assert ortc["rtpCapabilities"]["send"]["videoCodecs"] == []


def test_the_answer_maps_the_gateway_parameters_and_aiortc_accepts_it():
    from aiortc import RTCSessionDescription

    server = {
        "iceParameters": {"iceUfrag": "srv", "icePwd": "secretsecretsecretsecret", "candidates": [
            {"foundation": "udpcandidate", "ip": "192.0.2.10", "port": 4710, "priority": 2103266323,
             "protocol": "udp", "type": "host"}]},
        "dtlsParameters": {"role": "client", "fingerprints": [{"algorithm": "sha-256", "fingerprint": ":".join(["AB"] * 32)}]},
        "rtpCapabilities": {"sendrecv": {"audioCodecs": [], "videoCodecs": [
            {"payloadType": 96, "rtpMap": {"encodingName": "VP8", "clockRate": 90000},
             "rtcpFeedbacks": [{"type": "nack"}]}]}},
    }

    async def main():
        offer, pc = await make_offer()
        try:
            answer = live_agora.answer_sdp(offer, server)
            await pc.setRemoteDescription(RTCSessionDescription(answer, "answer"))
            return answer
        finally:
            await pc.close()

    answer = asyncio.run(main())
    assert "a=ice-lite" in answer
    assert "a=setup:active" in answer
    assert "a=candidate:udpcandidate 1 udp 2103266323 192.0.2.10 4710 typ host" in answer
    # an empty list means the offered opus
    assert "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\n" in answer
    assert "m=video 9 UDP/TLS/RTP/SAVPF 96\r\n" in answer
    assert "a=rtcp-fb:96 nack" in answer
    assert answer.count("a=sendonly") == 2


# ------------------------------------------------------------------ writing


def encoder_options() -> dict:
    """aiortc's encoders need their settings given from 1.18 on"""
    from aiortc.codecs import base

    made = getattr(base, "EncoderConfig", None)
    return {"config": made(max_payload_size=1200)} if made else {}


def encoded_frames(codec_name: str, count: int, size=(320, 240)):
    """Encoded video frames as the receiver hands them over (depayloaded)."""
    from aiortc.codecs import CODECS, depayload, get_encoder

    codec = next(c for c in CODECS["video"] if c.name == codec_name)
    encoder = get_encoder(codec)
    frames = []
    for i in range(count):
        picture = av.VideoFrame(size[0], size[1], "yuv420p")
        for plane in picture.planes:
            plane.update(bytes((i * 9 + k) % 251 for k in range(plane.buffer_size)))
        picture.pts, picture.time_base = i * 3000, fractions.Fraction(1, 90000)
        payloads, _ = encoder.encode(picture, force_keyframe=(i == 0), **encoder_options())
        data = b"".join(depayload(codec, p) for p in payloads)
        frames.append(live_agora.EncodedFrame(codec_name.lower(), data, i * 3000))
    return frames


def test_the_sound_has_the_header_android_needs(tmp_path):
    """Matroska requires it for Opus, and Android's own player refuses a file without it."""
    import av

    writer = live_agora.MkvWriter(tmp_path / "live.mkv")
    for i, (v, a) in enumerate(zip(encoded_frames("VP8", 30), opus_frames(30))):
        writer.add("video", v)
        writer.add("audio", a)
    writer.close()
    with av.open(str(tmp_path / "live.mkv")) as saved:
        head = saved.streams.audio[0].codec_context.extradata
        assert head and head.startswith(b"OpusHead") and head[9] == 2
        assert len([p for p in saved.demux(audio=0) if p.size]) == 30


def opus_frames(count: int):
    from aiortc.codecs import CODECS, get_encoder

    encoder = get_encoder(next(c for c in CODECS["audio"] if c.name == "opus"))
    frames = []
    for i in range(count):
        sound = av.AudioFrame(format="s16", layout="stereo", samples=960)
        sound.planes[0].update(bytes(sound.planes[0].buffer_size))
        sound.sample_rate, sound.pts, sound.time_base = 48000, i * 960, fractions.Fraction(1, 48000)
        payloads, _ = encoder.encode(sound, **encoder_options())
        frames.append(live_agora.EncodedFrame("opus", b"".join(payloads), i * 960))
    return frames


def pictures(data: bytes, prefixed: bool) -> list:
    """An H.264 frame's NAL units other than parameter sets."""
    units = []
    if prefixed:
        i = 0
        while i < len(data):
            n = int.from_bytes(data[i:i + 4], "big")
            units.append(data[i + 4:i + 4 + n])
            i += 4 + n
    else:
        for part in data.split(b"\x00\x00\x01"):
            part = part.rstrip(b"\x00")
            if part:
                units.append(part)
    return [u for u in units if u[0] & 0x1F not in (7, 8)]


def packets(path: pathlib.Path, kind: str) -> list:
    with av.open(str(path)) as container:
        stream = next(s for s in container.streams if s.type == kind)
        return [bytes(p) for p in container.demux(stream) if p.size]


@pytest.mark.parametrize("codec", ["VP8", "H264"])
def test_frames_are_written_unchanged_from_the_first_key_frame(tmp_path, codec):
    clock = Clock()
    opened = []
    writer = live_agora.MkvWriter(tmp_path / "live.mkv", on_open=lambda p, n: opened.append((p.name, n)), clock=clock)
    video = encoded_frames(codec, 30)
    sound = opus_frames(30)
    # a frame that isn't a key frame, before the stream's first one, is skipped
    writer.add("video", video[1])
    assert not writer.started
    for v, a in zip(video, sound):
        clock.now += 0.02
        writer.add("audio", a)
        writer.add("video", v)
    writer.close()

    assert opened == [("live.mkv", 1)]
    with av.open(str(tmp_path / "live.mkv")) as container:
        kinds = {s.type: s.codec_context.name for s in container.streams}
        assert kinds == {"video": codec.lower(), "audio": "opus"}
        assert container.streams.video[0].codec_context.width == 320
    if codec == "VP8":
        assert packets(tmp_path / "live.mkv", "video") == [f.data for f in video]
    else:
        # Matroska keeps H.264 with length prefixes instead of start codes,
        # and the parameter sets in its header; the pictures are the same
        assert [pictures(p, prefixed=True) for p in packets(tmp_path / "live.mkv", "video")] == [
            pictures(f.data, prefixed=False) for f in video]
    written_sound = packets(tmp_path / "live.mkv", "audio")
    assert written_sound == [f.data for f in sound[-len(written_sound):]]
    with av.open(str(tmp_path / "live.mkv")) as container:
        assert sum(1 for _ in container.decode(video=0)) == 30


def test_a_broadcast_without_video_is_recorded_after_a_while(tmp_path):
    clock = Clock()
    writer = live_agora.MkvWriter(tmp_path / "live.mkv", clock=clock)
    sound = opus_frames(5)
    writer.add("audio", sound[0])
    clock.now += live_agora.AUDIO_ONLY_AFTER_SECONDS - 0.5
    writer.add("audio", sound[1])
    assert not writer.started
    clock.now += 1
    writer.add("audio", sound[2])
    writer.close()
    assert writer.paths == [tmp_path / "live.mkv"]
    with av.open(str(tmp_path / "live.mkv")) as container:
        assert [s.type for s in container.streams] == ["audio"]


def test_another_video_codec_after_a_rejoin_starts_a_new_part(tmp_path):
    clock = Clock()
    writer = live_agora.MkvWriter(tmp_path / "live.mkv", clock=clock)
    for frame in encoded_frames("VP8", 5):
        clock.now += 0.033
        writer.add("video", frame)
    writer.new_session()
    clock.now += 5
    for frame in encoded_frames("H264", 5):
        clock.now += 0.033
        writer.add("video", frame)
    writer.close()
    assert writer.paths == [tmp_path / "live.mkv", tmp_path / "live_part2.mkv"]
    with av.open(str(writer.paths[1])) as container:
        assert container.streams.video[0].codec_context.name == "h264"


@pytest.fixture
def ffmpeg():
    import shutil

    path = shutil.which("ffmpeg")
    if not path:
        pytest.skip("needs ffmpeg")
    return path


def _recording(tmp_path, codec):
    clock = Clock()
    writer = live_agora.MkvWriter(tmp_path / "live.mkv", clock=clock)
    video = encoded_frames(codec, 30)
    for v, a in zip(video, opus_frames(30)):
        clock.now += 0.02
        writer.add("video", v)
        writer.add("audio", a)
    writer.close()
    return video


def test_an_h264_recording_becomes_an_mp4_with_its_picture_copied(tmp_path, ffmpeg):
    video = _recording(tmp_path, "H264")
    mp4 = live_agora.to_mp4(ffmpeg, tmp_path / "live.mkv")
    assert mp4 == tmp_path / "live.mp4"
    assert not (tmp_path / "live.mkv").exists()
    with av.open(str(mp4)) as container:
        assert {s.type: s.codec_context.name for s in container.streams} == {"video": "h264", "audio": "aac"}
    # H.264 is copied, not encoded again
    assert [pictures(p, prefixed=True) for p in packets(mp4, "video")] == [
        pictures(f.data, prefixed=False) for f in video]


@pytest.mark.parametrize("silent", [(0, 100), (100, 200)], ids=["before the first sound", "while it rejoined"])
def test_time_without_sound_is_silence_in_the_mp4(tmp_path, ffmpeg, silent):
    # left as a gap, a player that only counts samples plays the rest of the sound early
    clock = Clock()
    writer = live_agora.MkvWriter(tmp_path / "live.mkv", clock=clock)
    for i, (v, a) in enumerate(zip(encoded_frames("H264", 300), opus_frames(300))):
        clock.now += 0.02
        writer.add("video", live_agora.EncodedFrame(v.codec, v.data, i * 1800))
        if not silent[0] <= i < silent[1]:
            writer.add("audio", live_agora.EncodedFrame("opus", a.data, i * 960))
    writer.close()
    with av.open(str(live_agora.to_mp4(ffmpeg, tmp_path / "live.mkv"))) as container:
        samples = sum(frame.samples for frame in container.decode(audio=0))
    assert samples / 48000 == pytest.approx(6, abs=0.15)


def test_a_recording_without_sound_becomes_an_mp4_too(tmp_path, ffmpeg):
    clock = Clock()
    writer = live_agora.MkvWriter(tmp_path / "live.mkv", clock=clock)
    for frame in encoded_frames("H264", 30):
        clock.now += 0.02
        writer.add("video", frame)
    writer.close()
    assert live_agora.to_mp4(ffmpeg, tmp_path / "live.mkv") == tmp_path / "live.mp4"


def test_a_vp8_recording_stays_matroska_as_it_was_recorded(tmp_path, ffmpeg):
    # An MP4 would mean encoding the whole picture again: the Matroska file is kept, untouched.
    _recording(tmp_path, "VP8")
    before = (tmp_path / "live.mkv").read_bytes()
    assert live_agora.to_mp4(ffmpeg, tmp_path / "live.mkv") is None
    assert (tmp_path / "live.mkv").read_bytes() == before
    assert not list(tmp_path.glob("*.mp4"))


def test_a_failed_conversion_keeps_the_recording(tmp_path, ffmpeg):
    src = tmp_path / "live.mkv"
    src.write_bytes(b"not a video")
    assert live_agora.to_mp4(ffmpeg, src) is None
    assert src.exists()
    assert not list(tmp_path.glob("*.mp4"))


def shown_at(path: pathlib.Path, kind: str) -> list:
    """Each packet's time in a file, in milliseconds."""
    with av.open(str(path)) as container:
        stream = next(s for s in container.streams if s.type == kind)
        return [round(p.pts * p.time_base * 1000) for p in container.demux(stream) if p.size]


def _join(writer, clock, fast: int, steady: int, key, delta):
    """A stream as Agora sends it to someone who joins: ``fast`` pictures (30 a
    second) sped up by a tenth until they catch up with the sound, then ``steady`` ones."""
    began, rtp = clock.now, 0.0
    sound, silence = 0, opus_frames(1)[0].data
    for i in range(fast + steady):
        clock.now = began + rtp / 90000
        while sound * 0.02 <= rtp / 90000:
            writer.add("audio", live_agora.EncodedFrame("opus", silence, sound * 960))
            sound += 1
        writer.add("video", live_agora.EncodedFrame("vp8", key if i == 0 else delta, round(rtp)))
        rtp += 3000 / 1.1 if i < fast else 3000


def test_the_sped_up_start_is_put_back_in_time_with_the_sound(tmp_path):
    key, delta = (f.data for f in encoded_frames("VP8", 2))
    clock = Clock()
    writer = live_agora.MkvWriter(tmp_path / "live.mkv", clock=clock)
    _join(writer, clock, 297, 120, key, delta)  # nine seconds, as measured: the picture joins 0.9 s behind
    writer.close()

    pictures_at = shown_at(tmp_path / "live.mkv", "video")
    assert len(pictures_at) == 417
    assert pictures_at[0] == 0
    # every picture at its own pace, the first ones too
    assert max(abs(at - i * 1000 / 30) for i, at in enumerate(pictures_at)) < 40
    # and the sound, which was never behind, starts where the picture has caught up with it
    sound_at = shown_at(tmp_path / "live.mkv", "audio")
    assert sound_at[0] == pytest.approx(900, abs=40)
    assert sound_at[-1] - sound_at[0] == pytest.approx((len(sound_at) - 1) * 20, abs=2)


def test_a_rejoins_sped_up_start_is_put_back_too(tmp_path):
    key, delta = (f.data for f in encoded_frames("VP8", 2))
    clock = Clock()
    writer = live_agora.MkvWriter(tmp_path / "live.mkv", clock=clock)
    _join(writer, clock, 297, 90, key, delta)
    writer.new_session()
    clock.now += 5
    _join(writer, clock, 297, 90, key, delta)
    writer.close()
    pictures_at = shown_at(tmp_path / "live.mkv", "video")
    again = pictures_at[387:]
    assert all(b > a for a, b in zip(pictures_at, pictures_at[1:]))
    assert max(abs(at - again[0] - i * 1000 / 30) for i, at in enumerate(again)) < 40


def test_a_start_that_isnt_sped_up_is_written_as_it_came(tmp_path):
    key, delta = (f.data for f in encoded_frames("VP8", 2))
    clock = Clock()
    writer = live_agora.MkvWriter(tmp_path / "live.mkv", clock=clock)
    _join(writer, clock, 0, 60, key, delta)
    # held while its pace is judged, but not for long
    assert writer.held
    _join(writer, clock, 0, live_agora.FAST_START_LIMIT_MS * 30 // 1000 + 5, key, delta)
    assert not writer.held
    writer.close()
    assert shown_at(tmp_path / "live.mkv", "audio")[0] < 40


def test_the_sound_isnt_held_for_a_picture_that_stopped(tmp_path):
    key, delta = (f.data for f in encoded_frames("VP8", 2))
    clock = Clock()
    writer = live_agora.MkvWriter(tmp_path / "live.mkv", clock=clock)
    _join(writer, clock, 30, 0, key, delta)
    clock.now += live_agora.FAST_START_LIMIT_MS / 1000
    sound = live_agora.FAST_START_LIMIT_MS // 20 + 100
    writer.add("audio", live_agora.EncodedFrame("opus", opus_frames(1)[0].data, sound * 960))
    assert not writer.held
    writer.close()


def test_a_pause_in_a_sped_up_start_isnt_taken_for_its_end():
    start = live_agora.FastStart()
    ms, end = 0.0, None
    for i in range(500):
        if start.add(ms):
            end = i
            break
        ms += 300 if i == 100 else 1000 / 33 if i < 297 else 1000 / 30
    assert 297 < end < 370
    assert start.behind == pytest.approx(927, abs=35)


def test_the_timeline_follows_rtp_time_and_shows_a_rejoin_as_a_gap():
    timeline = live_agora.Timeline(90000)
    assert timeline.map(0, 500) == 500
    assert timeline.map(90000, 1510) == 1500  # one second of RTP time
    timeline.reset()
    assert timeline.map(0, 9000) == 9000  # rejoined: anchored to arrival
    # a new source far from arrival time re-anchors rather than jumping
    assert timeline.map(90000 * 3600, 9040) == 9040


# ------------------------------------------------------------------ a recording


class Response:
    def __init__(self, status, payload=None):
        self.status = status
        self.payload = payload

    async def json_(self):
        return self.payload


class Client:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.urls = []

    def requests_async(self, url=None, **kwargs):
        import contextlib

        self.urls.append(url)
        response = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]

        @contextlib.asynccontextmanager
        async def cm():
            yield response

        return cm()


CRED_PAYLOAD = {"message": {"success": True, "agora_cred": {
    "app_id": "app-1", "channel": "channel_1", "token": "token-value", "user_id": 1234}}}


def test_a_creator_who_isnt_live_records_nothing(tmp_path):
    out = tmp_path / "live.mkv"
    saved = asyncio.run(live_agora.capture(Client(Response(404)), username="creator_a", user_id=1,
                                           out=out, stop=asyncio.Event()))
    assert saved is None
    assert not out.exists()


def test_no_credentials_in_the_answer_means_the_browser_should_try(tmp_path):
    with pytest.raises(live_agora.NotJoined):
        asyncio.run(live_agora.capture(Client(Response(200, {"message": {"success": True}})),
                                       username="creator_a", user_id=1, out=tmp_path / "live.mkv",
                                       stop=asyncio.Event()))


def test_joining_that_keeps_failing_gives_up_when_nothing_was_recorded(monkeypatch, tmp_path):
    calls = []

    async def failing(*args):
        calls.append(1)
        raise ConnectionError("no edge")

    async def no_wait(awaitable, timeout):
        awaitable.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(live_agora, "run_session", failing)
    monkeypatch.setattr(live_agora.asyncio, "wait_for", no_wait)
    with pytest.raises(live_agora.NotJoined, match="no edge"):
        asyncio.run(live_agora.capture(Client(Response(200, CRED_PAYLOAD)), username="creator_a", user_id=1,
                                       out=tmp_path / "live.mkv", stop=asyncio.Event()))
    assert len(calls) == live_agora.MAX_FAILURES


@pytest.fixture
def quick_waits(monkeypatch):
    """Time that passes only while capture waits; gives how long each wait was."""
    waits = []
    clock = [0.0]

    async def wait_for(awaitable, timeout):
        awaitable.close()
        waits.append(timeout)
        clock[0] += timeout
        raise asyncio.TimeoutError

    monkeypatch.setattr(live_agora.asyncio, "wait_for", wait_for)
    monkeypatch.setattr(live_agora, "time", SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0]))
    return waits


def record_pictures(joined):
    async def session(http, cred, writer, user_agent, stop, proxy):
        joined.append(cred)
        for frame in encoded_frames("VP8", 3):
            writer.add("video", frame)
        return True

    return session


@pytest.mark.parametrize("answer", [Response(404), Response(502)])
def test_a_stream_that_breaks_off_for_a_moment_is_recorded_on(monkeypatch, tmp_path, quick_waits, answer):
    joined = []
    monkeypatch.setattr(live_agora, "run_session", record_pictures(joined))
    live, gone = Response(200, CRED_PAYLOAD), Response(404)
    saved = asyncio.run(live_agora.capture(Client(live, *[answer] * 8, live, gone), username="creator_a", user_id=1,
                                           out=tmp_path / "live.mkv", stop=asyncio.Event()))
    assert len(joined) == 2
    assert saved == [tmp_path / "live.mkv"]
    # and the wait starts over the next time it breaks off
    assert sum(quick_waits[8:]) == live_agora.RETURN_SECONDS


def test_stopping_is_heard_while_waiting_for_the_stream(monkeypatch, tmp_path):
    monkeypatch.setattr(live_agora, "run_session", record_pictures([]))

    async def run():
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(0.2, stop.set)
        client = Client(Response(200, CRED_PAYLOAD), Response(404))
        return await asyncio.wait_for(live_agora.capture(
            client, username="creator_a", user_id=1, out=tmp_path / "live.mkv", stop=stop), 5)

    assert asyncio.run(run()) == [tmp_path / "live.mkv"]


def test_a_recording_rejoins_and_ends_when_the_stream_does(monkeypatch, tmp_path, quick_waits):
    sessions = []

    async def session(http, cred, writer, user_agent, stop, proxy):
        sessions.append(cred)
        for frame in encoded_frames("VP8", 3):
            writer.add("video", frame)
        return True

    monkeypatch.setattr(live_agora, "run_session", session)
    client = Client(Response(200, CRED_PAYLOAD), Response(200, CRED_PAYLOAD), Response(404))
    saved = asyncio.run(live_agora.capture(client, username="creator_a", user_id=1,
                                           out=tmp_path / "live.mkv", stop=asyncio.Event()))
    assert sessions == [CRED, CRED]
    assert saved == [tmp_path / "live.mkv"]
    assert client.urls[0] == live_agora.join_url(1)


@pytest.mark.parametrize("same, sessions", [(True, 2), (False, 1)])
def test_a_dropped_recording_only_rejoins_the_same_stream(monkeypatch, tmp_path, quick_waits, same, sessions):
    joined = []

    async def session(http, cred, writer, user_agent, stop, proxy):
        joined.append(cred)
        for frame in encoded_frames("VP8", 3):
            writer.add("video", frame)
        return True

    async def same_stream():
        return same

    monkeypatch.setattr(live_agora, "run_session", session)
    client = Client(Response(200, CRED_PAYLOAD), Response(200, CRED_PAYLOAD), Response(404))
    saved = asyncio.run(live_agora.capture(client, username="creator_a", user_id=1, out=tmp_path / "live.mkv",
                                           stop=asyncio.Event(), same_stream=same_stream))
    assert len(joined) == sessions
    assert saved == [tmp_path / "live.mkv"]


# ------------------------------------------------------------------ end to end


def sdp_offer_from_ortc(ortc: dict) -> str:
    """What the viewer offered, rebuilt as SDP for the fake broadcaster."""
    ice, fp = ortc["iceParameters"], ortc["dtlsParameters"]["fingerprints"][0]
    caps = ortc["rtpCapabilities"]["sendrecv"]
    lines = ["v=0", "o=- 1 1 IN IP4 127.0.0.1", "s=-", "t=0 0", "a=group:BUNDLE 0 1"]
    for mid, kind in enumerate(("audio", "video")):
        codecs = caps[f"{kind}Codecs"]
        lines += [f"m={kind} 9 UDP/TLS/RTP/SAVPF {' '.join(str(c['payloadType']) for c in codecs)}",
                  "c=IN IP4 0.0.0.0", f"a=ice-ufrag:{ice['iceUfrag']}", f"a=ice-pwd:{ice['icePwd']}",
                  f"a=fingerprint:{fp['hashFunction']} {fp['fingerprint']}", "a=setup:actpass",
                  f"a=mid:{mid}", "a=recvonly", "a=rtcp-mux"]
        for c in codecs:
            channels = f"/{c['rtpMap']['encodingParameters']}" if "encodingParameters" in c["rtpMap"] else ""
            lines.append(f"a=rtpmap:{c['payloadType']} {c['rtpMap']['encodingName']}/{c['rtpMap']['clockRate']}{channels}")
            params = c["fmtp"]["parameters"]
            if params:
                lines.append(f"a=fmtp:{c['payloadType']} " + ";".join(f"{k}={v}" for k, v in params.items()))
            for fb in c["rtcpFeedbacks"]:
                lines.append(f"a=rtcp-fb:{c['payloadType']} {fb['type']}" + (f" {fb['parameter']}" if "parameter" in fb else ""))
    return "\r\n".join(lines) + "\r\n"


def server_ortc_from_answer(answer: str) -> dict:
    from aiortc.sdp import SessionDescription

    parsed = SessionDescription.parse(answer)
    media = parsed.media[0]
    fp = media.dtls.fingerprints[0]
    return {
        "iceParameters": {
            "iceUfrag": media.ice.usernameFragment, "icePwd": media.ice.password,
            "candidates": [{"foundation": c.foundation, "protocol": c.protocol, "priority": c.priority,
                            "ip": c.ip, "port": c.port, "type": c.type}
                           for c in media.ice_candidates],
        },
        "dtlsParameters": {"role": "client" if media.dtls.role == "client" else "server",
                           "fingerprints": [{"algorithm": fp.algorithm, "fingerprint": fp.value}]},
        "rtpCapabilities": {"sendrecv": {
            f"{m.kind}Codecs": [{"payloadType": c.payloadType, "rtcpFeedbacks": [], "fmtp": {"parameters": {}}}
                                for c in m.rtp.codecs if c.name.lower() != "rtx"]
            for m in parsed.media}},
    }


async def fake_gateway(video_codec: str):
    """An Agora gateway on localhost whose broadcaster is an aiortc peer."""
    import aiohttp.web
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from aiortc.mediastreams import AudioStreamTrack, VideoStreamTrack
    from aiortc.rtcrtpsender import RTCRtpSender

    state = SimpleNamespace(peers=[], joined=0, subscribed=[])

    async def gateway(request):
        ws = aiohttp.web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            frame = json.loads(msg.data)
            kind, message = frame["_type"], frame.get("_message") or {}
            answer_body = {}
            if kind == "join_v3":
                state.joined += 1
                offered = message["ortc"]["rtpCapabilities"]["sendrecv"]
                state.offered = [c["payloadType"] for k in ("audio", "video") for c in offered[f"{k}Codecs"]]
                pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
                state.peers.append(pc)
                for track in (AudioStreamTrack(), VideoStreamTrack()):
                    pc.addTransceiver(track, direction="sendonly")
                video = pc.getTransceivers()[1]
                video.setCodecPreferences([c for c in RTCRtpSender.getCapabilities("video").codecs
                                           if c.name == video_codec])
                await pc.setRemoteDescription(RTCSessionDescription(sdp_offer_from_ortc(message["ortc"]), "offer"))
                await pc.setLocalDescription(await pc.createAnswer())
                answer_body = {"ortc": server_ortc_from_answer(pc.localDescription.sdp)}
            elif kind == "subscribe":
                state.subscribed.append(message["stream_type"])
            await ws.send_str(json.dumps({"_id": frame["_id"], "_result": "success", "_message": answer_body}))
            if kind == "join_v3":
                for event in ("on_add_audio_stream", "on_add_video_stream"):
                    await ws.send_str(json.dumps({"_type": event, "_message": {"uid": 77, "ssrcId": 1}}))
        return ws

    app = aiohttp.web.Application()
    app.router.add_get("/", gateway)
    runner = aiohttp.web.AppRunner(app)
    await runner.setup()
    site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    async def close():
        for pc in state.peers:
            await pc.close()
        await runner.cleanup()

    return port, state, close


@pytest.mark.slow
@pytest.mark.parametrize("codec", ["VP8", "H264"])
@pytest.mark.parametrize("user_agent, formats", [
    (None, [111, 96, 102, 108]),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:162.0) Gecko/20100101 Firefox/162.0", [109, 120, 126, 108]),
])
def test_a_stream_is_joined_and_recorded_end_to_end(monkeypatch, tmp_path, codec, user_agent, formats):
    async def main():
        port, state, close = await fake_gateway(codec)

        async def choose(http, cred, session_id, proxy):
            return live_agora.Gateway({"cid": 1}, [live_agora.Edge("127.0.0.1", port, "ticket")])

        monkeypatch.setattr(live_agora, "_choose_server", choose)
        monkeypatch.setattr(live_agora, "gateway_url", lambda edge: f"ws://127.0.0.1:{edge.port}/")
        # the start is written after a second, not held for its full time
        monkeypatch.setattr(live_agora, "FAST_START_LIMIT_MS", 1000)
        stop = asyncio.Event()
        out = tmp_path / "live.mkv"

        async def stop_after_a_while():
            # until a few seconds after the recording starts (60 s at most)
            for _ in range(600):
                await asyncio.sleep(0.1)
                if out.exists():
                    await asyncio.sleep(3)
                    break
            stop.set()

        try:
            stopper = asyncio.ensure_future(stop_after_a_while())
            saved = await live_agora.capture(Client(Response(200, CRED_PAYLOAD)), username="creator_a",
                                             user_id=1, out=out, stop=stop, user_agent=user_agent)
            await stopper
            assert state.offered == formats
            return saved, state
        finally:
            await close()

    saved, state = asyncio.run(main())
    assert state.joined == 1
    assert sorted(state.subscribed) == ["audio", "video"]
    assert saved == [tmp_path / "live.mkv"]
    with av.open(str(saved[0])) as container:
        kinds = {s.type: s.codec_context.name for s in container.streams}
        assert kinds == {"video": codec.lower(), "audio": "opus"}
        assert sum(1 for _ in container.decode(video=0)) > 5


def test_an_edge_that_fails_after_announcing_the_stream_doesnt_spoil_the_next(monkeypatch, tmp_path):
    subscribed = []

    async def main():
        import aiohttp
        import aiohttp.web

        async def gateway(request):
            ws = aiohttp.web.WebSocketResponse()
            await ws.prepare(request)
            edge = request.query["edge"]
            async for msg in ws:
                frame = json.loads(msg.data)
                if frame["_type"] == "join_v3":
                    # the stream is announced first; only edge 2 then lets the viewer in
                    for event in ("on_add_audio_stream", "on_add_video_stream"):
                        await ws.send_json({"_type": event, "_message": {"uid": 77, "ssrcId": 1}})
                    await asyncio.sleep(0.05)
                    body = {"ortc": {}} if edge == "2" else {}
                    await ws.send_json({"_id": frame["_id"], "_result": "success", "_message": body})
                elif frame["_type"] == "subscribe":
                    subscribed.append((edge, frame["_message"]["stream_type"]))
                    if edge == "2":
                        await ws.send_json({"_id": frame["_id"], "_result": "success", "_message": {}})
                elif frame["_type"] == "leave":
                    await ws.close()
            return ws

        async def choose(http, cred, session_id, proxy):
            return live_agora.Gateway({"cid": 1}, [live_agora.Edge("1", port, "a"), live_agora.Edge("2", port, "b")])

        async def connected(self, description):
            pass

        from aiortc import RTCPeerConnection

        app = aiohttp.web.Application()
        app.router.add_get("/", gateway)
        runner = aiohttp.web.AppRunner(app)
        await runner.setup()
        site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        monkeypatch.setattr(live_agora, "_choose_server", choose)
        monkeypatch.setattr(live_agora, "gateway_url", lambda edge: f"ws://127.0.0.1:{edge.port}/?edge={edge.ip}")
        monkeypatch.setattr(live_agora, "answer_sdp", lambda offer, ortc: "")
        monkeypatch.setattr(RTCPeerConnection, "setRemoteDescription", connected)
        monkeypatch.setattr(live_agora, "TICK_SECONDS", 0.05)
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(1, stop.set)
        try:
            async with aiohttp.ClientSession() as http:
                await live_agora.run_session(http, CRED, live_agora.MkvWriter(tmp_path / "live.mkv"), "ua", stop)
            return [t for t in asyncio.all_tasks() if "subscribe" in repr(t.get_coro())]
        finally:
            await runner.cleanup()

    left = asyncio.run(main())
    assert sorted(kind for edge, kind in subscribed if edge == "2") == ["audio", "video"]
    assert left == []


def test_two_streams_joining_together_cant_mix_up_their_codecs():
    """The offer's codecs are swapped in for the whole app while it's made, which
    is only safe because aiortc makes it without giving way to other tasks."""
    import aiortc.rtcpeerconnection as peerconnection

    before = dict(peerconnection.CODECS)

    async def main():
        pc = peerconnection.RTCPeerConnection()
        pc.addTransceiver("video", direction="recvonly")
        making = pc.createOffer()
        with pytest.raises(StopIteration):
            making.send(None)
        await pc.close()

    asyncio.run(main())
    assert peerconnection.CODECS == before


@pytest.mark.slow
def test_a_full_disk_stops_the_recording_and_says_so(monkeypatch, tmp_path, caplog):
    write = live_agora.MkvWriter._mux
    written = []

    def fills_up(self, *args):
        if len(written) == 20:
            raise OSError(28, "No space left on device")
        written.append(1)
        write(self, *args)

    async def main():
        port, state, close = await fake_gateway("VP8")

        async def choose(http, cred, session_id, proxy):
            return live_agora.Gateway({"cid": 1}, [live_agora.Edge("127.0.0.1", port, "ticket")])

        monkeypatch.setattr(live_agora, "_choose_server", choose)
        monkeypatch.setattr(live_agora, "gateway_url", lambda edge: f"ws://127.0.0.1:{edge.port}/")
        monkeypatch.setattr(live_agora, "FAST_START_LIMIT_MS", 500)
        monkeypatch.setattr(live_agora.MkvWriter, "_mux", fills_up)
        try:
            return await asyncio.wait_for(
                live_agora.capture(Client(Response(200, CRED_PAYLOAD)), username="creator_a", user_id=1,
                                   out=tmp_path / "live.mkv", stop=asyncio.Event()), 20)
        finally:
            await close()

    with caplog.at_level("WARNING", logger="shared"):
        saved = asyncio.run(main())  # by itself, not when asked
    assert saved == [tmp_path / "live.mkv"]  # what came before is kept
    assert caplog.text.count("creator_a: the livestream recording stopped, it can't be saved: No space left on device") == 1


def test_a_disk_that_was_full_from_the_start_is_a_failure(monkeypatch, tmp_path):
    async def session(http, cred, writer, user_agent, stop, proxy):
        writer.paths.append(writer.out)
        writer.out.touch()
        writer.problem = OSError(28, "No space left on device")
        return True

    monkeypatch.setattr(live_agora, "run_session", session)
    with pytest.raises(OSError, match="No space left"):
        asyncio.run(live_agora.capture(Client(Response(200, CRED_PAYLOAD)), username="creator_a", user_id=1,
                                       out=tmp_path / "live.mkv", stop=asyncio.Event()))
    assert not (tmp_path / "live.mkv").exists()  # --live-watch would leave an empty one at every check


@pytest.mark.parametrize("status, joins", [(403, 1), (500, live_agora.MAX_FAILURES)])
def test_only_a_refused_join_isnt_retried(monkeypatch, tmp_path, status, joins):
    tried = []

    async def refuse(c, user_id):
        tried.append(user_id)
        raise aiohttp.ClientResponseError(SimpleNamespace(real_url="join"), (), status=status)

    async def at_once(waiting, timeout):
        waiting.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(live_agora, "fetch_credentials", refuse)
    monkeypatch.setattr(live_agora.asyncio, "wait_for", at_once)
    with pytest.raises(live_agora.NotJoined):
        asyncio.run(live_agora.capture(
            None, username="creator_a", user_id=1, out=tmp_path / "a.mkv", stop=asyncio.Event()))
    assert len(tried) == joins


def test_a_recording_that_cant_be_started_says_why(monkeypatch, tmp_path):
    """It was taken for a stream that never was."""
    async def session(http, cred, writer, user_agent, stop, proxy):
        writer.problem = OSError(13, "Permission denied")  # no file was made
        return True

    monkeypatch.setattr(live_agora, "run_session", session)
    with pytest.raises(OSError, match="Permission denied"):
        asyncio.run(live_agora.capture(Client(Response(200, CRED_PAYLOAD)), username="creator_a", user_id=1,
                                       out=tmp_path / "live.mkv", stop=asyncio.Event()))


def test_a_disk_that_fills_up_between_two_connections_ends_the_recording(monkeypatch, tmp_path):
    """What was held from the last connection is written as the next one starts."""
    import aiortc

    made = []
    real = aiortc.RTCPeerConnection
    monkeypatch.setattr(aiortc, "RTCPeerConnection", lambda *a: made.append(real(*a)) or made[-1])

    async def choose(http, cred, session_id, proxy):
        return live_agora.Gateway({"cid": 1}, [])

    def full(self):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(live_agora, "_choose_server", choose)
    monkeypatch.setattr(live_agora.MkvWriter, "_release", full)
    writer = live_agora.MkvWriter(tmp_path / "live.mkv")
    got = asyncio.run(live_agora.run_session(None, None, writer, "agent", asyncio.Event()))
    assert got is False and writer.problem.errno == 28
    assert made == []  # no connection is left open


def test_an_mp4_isnt_converted_onto_itself(tmp_path, ffmpeg):
    """The recording was deleted once it had been replaced by its own copy."""
    _recording(tmp_path, "H264")
    recording = (tmp_path / "live.mkv").rename(tmp_path / "live.mp4")
    assert live_agora.to_mp4(ffmpeg, recording) is None
    assert recording.stat().st_size
