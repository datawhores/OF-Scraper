"""End-to-end local-server integration tests for the scrape pipeline.

Exercises the real scrape -> parse -> filter -> download -> SQLite database pipeline
against a local aiohttp HTTP server serving timeline JSON, plain media bytes, DASH
manifests, DASH segments and a Widevine licence endpoint:
- ``scraperManager._process_users_actions_normal`` -> ``post_media_process``
  -> ``timeline.get_timeline_posts`` (real ``sessionManager`` HTTP GETs)
- ``Post`` / ``Media`` / ``PostCollection`` parsing and real media filters
  (``mediatypes`` and ``--filter`` regex)
- ``downloader`` -> ``download_process`` -> ``process_dicts`` -> ``MainDownloadManager``
  (real ``download_session`` HTTP GETs, real ``tempFilePlaceholder`` and ``Placeholders``
  path resolution under ``tmp_path``)
- Real SQLite ``user_data.db`` table creation, post/media inserts, and download updates
- Multi-pass idempotence and incremental scraping against the same SQLite database
- Protected (DRM) media: ``AltDownloadManager`` downloads real CENC-encrypted tracks,
  fetches keys through pywidevine's real ``Cdm`` license exchange, calls ``un_encrypt``
  (FFmpeg CENC decryption), merges tracks and records the decrypted file in SQLite
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import pathlib
import shutil
import sqlite3
import struct
import subprocess
import uuid
from typing import Any, Callable

import arrow
import pytest
from aiohttp import web
from Crypto.Cipher import AES, PKCS1_OAEP
from Crypto.Hash import HMAC, SHA1, SHA256
from Crypto.PublicKey import RSA
from Crypto.Signature import pss
from Crypto.Util import Padding
from pywidevine.cdm import Cdm
from pywidevine.license_protocol_pb2 import (
    ClientIdentification,
    DrmCertificate,
    License,
    LicenseRequest,
    LicenseType,
    SignedDrmCertificate,
    SignedMessage,
    VERSION_2_1,
    WidevinePsshData,
)
from pywidevine.pssh import PSSH

import ofscraper.commands.scraper.actions.download.run as run_mod
import ofscraper.commands.scraper.scraper as scraper_mod
import ofscraper.managers.manager as manager_mod
import ofscraper.utils.cache.cache as cache_mod
import ofscraper.utils.host_allowlist as host_allowlist
import ofscraper.utils.logs.logger as logger_mod
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.profiles.data as profile_data
import ofscraper.utils.settings as settings_mod
from ofscraper.classes.of.models import Model
from ofscraper.managers.sessionmanager.sessionmanager import sessionManager
from ofscraper.managers.utils.state import EActivity

MODEL_ID = 42001
USERNAME = "a_creator"

PHOTO_1_BYTES = b"\xff\xd8\xff\xe0" + bytes((i * 13) % 251 for i in range(4096)) + b"\xff\xd9"
PHOTO_2_BYTES = b"\xff\xd8\xff\xe0" + bytes((i * 29) % 241 for i in range(6144)) + b"\xff\xd9"
VIDEO_BYTES = b"\x00\x00\x00\x18ftypmp42" + bytes((i * 7) % 239 for i in range(8192))

_REAL_SLEEP = asyncio.sleep

FFMPEG = shutil.which("ffmpeg")
VIDEO_KID = "a7e61c373e219033c21091fa607bf3b8"
VIDEO_KEY = "00112233445566778899aabbccddeeff"
AUDIO_KID = "0123456789abcdef0123456789abcdef"
AUDIO_KEY = "ffeeddccbbaa99887766554433221100"
WIDEVINE_SYSTEM_ID = uuid.UUID("edef8ba9-79d6-4ace-a3c8-27dcd51d21ed")


def _make_pssh_box(kid: str) -> tuple[bytes, str]:
    """Build a real Widevine v0 PSSH box for ``kid``, as the MPD advertises."""
    header = WidevinePsshData(key_ids=[bytes.fromhex(kid)], protection_scheme=1)
    payload = header.SerializeToString()
    body = WIDEVINE_SYSTEM_ID.bytes + struct.pack(">I", len(payload)) + payload
    box = struct.pack(">I4s", 8 + 4 + len(body), b"pssh") + struct.pack(">I", 0) + body
    return box, base64.b64encode(box).decode()


def _make_drm_mpd(
    pssh_b64: str,
    *,
    video_url: str | None = None,
    audio_url: str | None = None,
    audio_pssh_b64: str | None = None,
    width: int = 160,
    height: int = 120,
) -> str:
    """A minimal DASH manifest shaped like OnlyFans' Widevine MPD."""
    audio_pssh = audio_pssh_b64 or pssh_b64
    sets = []
    if video_url is not None:
        sets.append(
            f"""    <AdaptationSet mimeType="video/mp4" contentType="video">
      <ContentProtection schemeIdUri="urn:mpeg:dash:mp4protection:2011" value="cenc"/>
      <ContentProtection schemeIdUri="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed">
        <cenc:pssh xmlns:cenc="urn:mpeg:cenc:2013">{pssh_b64}</cenc:pssh>
      </ContentProtection>
      <Representation id="video" bandwidth="100000" width="{width}" height="{height}" codecs="avc1.42c01e">
        <BaseURL>{video_url}</BaseURL>
      </Representation>
    </AdaptationSet>"""
        )
    if audio_url is not None:
        sets.append(
            f"""    <AdaptationSet mimeType="audio/mp4" contentType="audio">
      <ContentProtection schemeIdUri="urn:mpeg:dash:mp4protection:2011" value="cenc"/>
      <ContentProtection schemeIdUri="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed">
        <cenc:pssh xmlns:cenc="urn:mpeg:cenc:2013">{audio_pssh}</cenc:pssh>
      </ContentProtection>
      <Representation id="audio" bandwidth="64000" codecs="mp4a.40.2">
        <BaseURL>{audio_url}</BaseURL>
      </Representation>
    </AdaptationSet>"""
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" '
        'profiles="urn:mpeg:dash:profile:isoff-on-demand:2011" type="static" '
        'mediaPresentationDuration="PT2S" minBufferTime="PT2S">\n'
        '  <Period id="1">\n'
        + "\n".join(sets)
        + "\n  </Period>\n</MPD>\n"
    )


class _WidevineLicenseIssuer:
    """A real pywidevine license exchange, entirely local.

    Builds a throwaway Widevine device (RSA key + ClientIdentification) and
    answers a pywidevine ``LICENSE_REQUEST`` with a signed Widevine ``License``
    containing the given content key(s), so the production ``key_helper_manual``
    code path runs unchanged, including ``Cdm.parse_license`` signature checks.
    """

    def __init__(self, keys: dict[str, bytes]) -> None:
        self.rsa = RSA.generate(2048)
        cert = DrmCertificate(system_id=0x1234, type=1)
        signed_cert = SignedDrmCertificate(drm_certificate=cert.SerializeToString())
        client_id = ClientIdentification(token=signed_cert.SerializeToString())
        self.client_id_bytes = client_id.SerializeToString()
        self.private_key_bytes = self.rsa.export_key("DER")
        self.keys = keys  # kid hex -> 16-byte content key
        self.challenges: list[bytes] = []
        self.request_ids: list[bytes] = []

    def write_device_files(self, folder: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
        folder.mkdir(parents=True, exist_ok=True)
        client_path = folder / "client_id.bin"
        key_path = folder / "private_key.pem"
        client_path.write_bytes(self.client_id_bytes)
        key_path.write_bytes(self.private_key_bytes)
        return client_path, key_path

    def __call__(self, challenge: bytes) -> bytes:
        self.challenges.append(challenge)
        signed_request = SignedMessage()
        signed_request.ParseFromString(challenge)
        assert signed_request.type == SignedMessage.MessageType.Value("LICENSE_REQUEST")
        # Verifies the challenge was signed by the device's private key (the
        # key file passed to the pipeline), not a re-implementation of it.
        pss.new(self.rsa.publickey()).verify(
            SHA1.new(signed_request.msg), signed_request.signature
        )
        request = LicenseRequest()
        request.ParseFromString(signed_request.msg)
        request_id = request.content_id.widevine_pssh_data.request_id
        assert request_id
        self.request_ids.append(request_id)

        enc_context, mac_context = Cdm.derive_context(signed_request.msg)
        session_key = os.urandom(16)
        enc_key, mac_key_server, _ = Cdm.derive_keys(
            enc_context, mac_context, session_key
        )

        license_msg = License()
        license_msg.id.request_id = request_id
        for kid_hex, content_key in self.keys.items():
            container = license_msg.key.add()
            container.id = bytes.fromhex(kid_hex)
            container.iv = b"\x00" * 16
            container.type = License.KeyContainer.KeyType.CONTENT
            container.key = AES.new(enc_key, AES.MODE_CBC, iv=container.iv).encrypt(
                Padding.pad(content_key, 16)
            )
        msg = license_msg.SerializeToString()
        signature = HMAC.new(mac_key_server, msg, digestmod=SHA256).digest()
        response = SignedMessage(
            type=SignedMessage.MessageType.Value("LICENSE"),
            msg=msg,
            signature=signature,
            session_key=PKCS1_OAEP.new(self.rsa.publickey()).encrypt(session_key),
        )
        return response.SerializeToString()

    def license_request(self, index: int = 0) -> LicenseRequest:
        signed = SignedMessage()
        signed.ParseFromString(self.challenges[index])
        request = LicenseRequest()
        request.ParseFromString(signed.msg)
        return request


def _ffmpeg_run(*args: str) -> None:
    assert FFMPEG is not None
    subprocess.run(
        [FFMPEG, "-v", "error", "-y", "-threads", "1", *args],
        check=True,
        capture_output=True,
    )


def _framemd5(path: pathlib.Path, stream: str = "0:v") -> str:
    assert FFMPEG is not None
    result = subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-threads",
            "1",
            "-i",
            str(path),
            "-map",
            stream,
            "-f",
            "framemd5",
            "-",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return f"decode failed ({result.returncode})"
    return result.stdout


@pytest.fixture(scope="module")
def cenc_video_fixture(tmp_path_factory: pytest.TempPathFactory) -> dict[str, pathlib.Path]:
    """A real H.264 MP4 and its CENC-encrypted twin, made once per module."""
    if not FFMPEG:
        pytest.skip("ffmpeg not installed")
    folder = tmp_path_factory.mktemp("cenc")
    plain = folder / "plain.mp4"
    encrypted = folder / "encrypted.mp4"
    _ffmpeg_run(
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=2:size=160x120:rate=10",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(plain),
    )
    _ffmpeg_run(
        "-i",
        str(plain),
        "-c",
        "copy",
        "-encryption_scheme",
        "cenc-aes-ctr",
        "-encryption_key",
        VIDEO_KEY,
        "-encryption_kid",
        VIDEO_KID,
        str(encrypted),
    )
    return {"plain": plain, "encrypted": encrypted}


@pytest.fixture(scope="module")
def cenc_av_fixture(tmp_path_factory: pytest.TempPathFactory) -> dict[str, pathlib.Path]:
    """Separate H.264 and AAC MP4s encrypted with different KIDs/keys."""
    if not FFMPEG:
        pytest.skip("ffmpeg not installed")
    folder = tmp_path_factory.mktemp("cenc-av")
    plain_video = folder / "plain_video.mp4"
    enc_video = folder / "enc_video.mp4"
    plain_audio = folder / "plain_audio.mp4"
    enc_audio = folder / "enc_audio.mp4"
    _ffmpeg_run(
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=2:size=160x120:rate=10",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(plain_video),
    )
    _ffmpeg_run(
        "-i",
        str(plain_video),
        "-c",
        "copy",
        "-encryption_scheme",
        "cenc-aes-ctr",
        "-encryption_key",
        VIDEO_KEY,
        "-encryption_kid",
        VIDEO_KID,
        str(enc_video),
    )
    _ffmpeg_run(
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=2",
        "-c:a",
        "aac",
        "-b:a",
        "64k",
        str(plain_audio),
    )
    _ffmpeg_run(
        "-i",
        str(plain_audio),
        "-c",
        "copy",
        "-encryption_scheme",
        "cenc-aes-ctr",
        "-encryption_key",
        AUDIO_KEY,
        "-encryption_kid",
        AUDIO_KID,
        str(enc_audio),
    )
    return {
        "plain_video": plain_video,
        "enc_video": enc_video,
        "plain_audio": plain_audio,
        "enc_audio": enc_audio,
    }


class _FastRunAsyncio:
    """Module-local seam replacing only ``run_mod.asyncio`` so the per-item
    1-second pacing delay yields immediately without mutating stdlib ``asyncio``."""

    CancelledError = asyncio.CancelledError

    @staticmethod
    def get_running_loop():
        return asyncio.get_running_loop()

    @staticmethod
    async def sleep(_delay: float):
        await _REAL_SLEEP(0)


def _make_model() -> Model:
    return Model(
        {
            "id": MODEL_ID,
            "username": USERNAME,
            "avatar": None,
            "header": None,
            "currentSubscribePrice": 0,
            "subscribePrice": 0,
            "subscribedByData": {
                "status": "Active",
                "renewedAt": "2026-01-01T00:00:00+00:00",
            },
            "subscribedByExpireDate": None,
            "promotions": [],
            "lastSeen": None,
            "lastPostDate": None,
            "isRealPerformer": True,
            "isRestricted": False,
        }
    )


def _make_post(
    post_id: int,
    posted_at: str,
    media_items: list[dict[str, Any]],
    *,
    text: str = "",
) -> dict[str, Any]:
    precise = f"{arrow.get(posted_at).float_timestamp:.6f}"
    return {
        "id": post_id,
        "responseType": "post",
        "text": text,
        "postedAt": posted_at,
        "postedAtPrecise": precise,
        "createdAt": posted_at,
        "isOpened": True,
        "isArchived": False,
        "isPinned": False,
        "price": 0,
        "author": {"id": MODEL_ID},
        "fromUser": {"id": MODEL_ID},
        "media": media_items,
    }


def _make_media(
    media_id: int,
    media_type: str,
    url: str,
    created_at: str,
) -> dict[str, Any]:
    return {
        "id": media_id,
        "type": media_type,
        "canView": True,
        "createdAt": created_at,
        "files": {"full": {"url": url}},
    }


def _make_drm_media(
    media_id: int,
    media_type: str,
    manifest_url: str,
    created_at: str,
) -> dict[str, Any]:
    return {
        "id": media_id,
        "type": media_type,
        "canView": True,
        "createdAt": created_at,
        "files": {
            "drm": {
                "manifest": {"dash": manifest_url},
                "signature": {
                    "dash": {
                        "CloudFront-Policy": "test-policy",
                        "CloudFront-Key-Pair-Id": "test-keypair",
                        "CloudFront-Signature": "test-signature",
                    }
                },
            }
        },
    }


class LocalOnlyFansServer:
    """Real local aiohttp server serving timeline JSON, plain media, and a DRM licence."""

    def __init__(self, *, page_size: int | None = None) -> None:
        self.page_size = page_size
        self.posts: list[dict[str, Any]] = []
        self.media_files: dict[str, tuple[bytes, str]] = {}
        self.timeline_requests: list[dict[str, str]] = []
        self.media_requests: list[str] = []
        self.license_requests: list[bytes] = []
        self.license_handler: Callable[[bytes], bytes] | None = None
        self.base_url: str = ""
        self._runner: web.AppRunner | None = None

    def clear_requests(self) -> None:
        self.timeline_requests.clear()
        self.media_requests.clear()
        self.license_requests.clear()

    def add_media(self, name: str, body: bytes, content_type: str) -> str:
        self.media_files[name] = (body, content_type)
        return f"{self.base_url}/media/{name}"

    def add_post(
        self,
        post_id: int,
        posted_at: str,
        *,
        media_id: int,
        media_type: str,
        filename: str,
        body: bytes,
        content_type: str,
        text: str = "",
    ) -> dict[str, Any]:
        url = self.add_media(filename, body, content_type)
        post = _make_post(
            post_id,
            posted_at,
            [_make_media(media_id, media_type, url, posted_at)],
            text=text,
        )
        self.posts.append(post)
        return post

    def add_post_with_media(
        self,
        post_id: int,
        posted_at: str,
        items: list[tuple[int, str, str, bytes, str]],
        *,
        text: str = "",
    ) -> dict[str, Any]:
        media_items = [
            _make_media(
                media_id,
                media_type,
                self.add_media(filename, body, content_type),
                posted_at,
            )
            for media_id, media_type, filename, body, content_type in items
        ]
        post = _make_post(post_id, posted_at, media_items, text=text)
        self.posts.append(post)
        return post

    def add_drm_post(
        self,
        post_id: int,
        posted_at: str,
        *,
        media_id: int,
        media_type: str,
        manifest_name: str,
        manifest: str,
        text: str = "",
    ) -> dict[str, Any]:
        manifest_url = self.add_media(
            manifest_name, manifest.encode("utf-8"), "application/dash+xml"
        )
        post = _make_post(
            post_id,
            posted_at,
            [_make_drm_media(media_id, media_type, manifest_url, posted_at)],
            text=text,
        )
        self.posts.append(post)
        return post

    async def _handle_timeline(self, request: web.Request) -> web.Response:
        if request.match_info["model_id"] != str(MODEL_ID):
            return web.Response(status=404)
        query = dict(request.query)
        self.timeline_requests.append(query)
        after_raw = query.get("afterPublishTime")
        after_ts = float(after_raw) if after_raw not in (None, "") else None

        ordered = sorted(self.posts, key=lambda p: float(p["postedAtPrecise"]))
        if after_ts is not None:
            ordered = [p for p in ordered if float(p["postedAtPrecise"]) > after_ts]
        has_more = False
        if self.page_size is not None and len(ordered) > self.page_size:
            ordered = ordered[: self.page_size]
            has_more = True
        return web.json_response({"list": ordered, "hasMore": has_more})

    async def _handle_media(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]
        self.media_requests.append(name)
        entry = self.media_files.get(name)
        if entry is None:
            return web.Response(status=404)
        body, content_type = entry
        return web.Response(body=body, content_type=content_type)

    async def _handle_license(self, request: web.Request) -> web.Response:
        body = await request.read()
        self.license_requests.append(body)
        if self.license_handler is None:
            return web.Response(status=404)
        return web.Response(
            body=self.license_handler(body), content_type="application/octet-stream"
        )

    async def __aenter__(self) -> LocalOnlyFansServer:
        app = web.Application()
        app.router.add_get("/api2/v2/users/{model_id}/posts", self._handle_timeline)
        app.router.add_get("/media/{name}", self._handle_media)
        app.router.add_post(
            "/api2/v2/users/media/{media_id}/drm/{kind}/{post_id}",
            self._handle_license,
        )
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        assert site._server is not None
        sockets = site._server.sockets
        assert sockets
        port = sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}"
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None


class PipelineHarness:
    """Wires real config, settings, managers, and local server endpoints."""

    def __init__(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
        patch_settings: Any,
    ) -> None:
        self.tmp_path = tmp_path
        self.save_dir = tmp_path / "downloads"
        self.save_dir.mkdir()
        self.config_path = tmp_path / "config.json"
        self.monkeypatch = monkeypatch
        self._patch_settings = patch_settings

        config_data = {
            "main_profile": "main_profile",
            "metadata": "{save_location}/{model_username}/metadata",
            "file_options": {
                "save_location": str(self.save_dir),
                "dir_format": "{model_username}/{responsetype}/{mediatype}/",
                "file_format": "{filename}.{ext}",
                "date": "YYYY-MM-DD",
                "truncation_default": True,
                "filename_collision": "skip",
            },
            "download_options": {
                "auto_resume": True,
                "system_free_min": 0,
                "verify_all_integrity": False,
                "nfo": False,
            },
            "performance_options": {
                "download_sems": 2,
                "download_limit": 0,
            },
            "advanced_options": {
                "ssl_verify": "false",
                "incremental_downloads": True,
                "remove_hash_match": "xxh128",
            },
        }
        self.config_path.write_text(json.dumps(config_data, indent=2), encoding="utf-8")

        self.model = _make_model()
        self.configure()

        monkeypatch.setattr(
            profile_data,
            "get_my_info",
            lambda: {"id": 999999, "name": "Test User", "username": "test_user"},
        )
        monkeypatch.setattr(run_mod, "asyncio", _FastRunAsyncio)
        host_allowlist._warned.clear()

    @property
    def db_path(self) -> pathlib.Path:
        return self.save_dir / USERNAME / "metadata" / "user_data.db"

    def configure(self, **overrides: Any) -> Any:
        defaults: dict[str, Any] = {
            "site": "onlyfans",
            "command": "main",
            "actions": ["download"],
            "posts": ["Timeline"],
            "download_area": [],
            "like_area": [],
            "mediatypes": ["Images", "Videos", "Audios"],
            "filter": None,
            "neg_filter": None,
            "after": None,
            "before": None,
            "post_id": None,
            "media_id": None,
            "config": str(self.config_path),
            "profile": "main_profile",
            "anon": False,
            "ssl_verify": "false",
            "system_free_min": 0,
            "size_min": 0,
            "size_max": 0,
            "download_limit": 0,
            "download_sems": 2,
            "auto_resume": True,
            "verify_all_integrity": False,
            "force_all": False,
            "force_model_unique": False,
            "incremental_downloads": True,
            "cached_disabled": True,
            "api_cached_disabled": False,
            "text": False,
            "text_only": False,
            "nfo": False,
            "hash": "xxh128",
            "skip_download_script": None,
            "after_download_script": None,
            "after_action_script": None,
            "naming_script": None,
            "block_ads": False,
            "block_sticker_ads": False,
            "block_blurred_previews": False,
            "skip_unavailable_content": False,
            "dry_run": False,
            "trunicate": True,
            "log_level": "OFF",
            "discord_level": "OFF",
            "output_level": "OFF",
        }
        defaults.update(overrides)
        stub = self._patch_settings(**defaults)
        self.monkeypatch.setattr(settings_mod, "get_args", lambda copy=False: stub)
        return stub

    def point_timeline_at(self, base_url: str) -> None:
        self.monkeypatch.setenv(
            "OFSC_API_TIMELINE_EP",
            f"{base_url}/api2/v2/users/{{}}/posts?order=publish_date_asc",
        )
        self.monkeypatch.setenv(
            "OFSC_API_TIMELINE_NEXT_EP",
            f"{base_url}/api2/v2/users/{{}}/posts?order=publish_date_asc&afterPublishTime={{}}",
        )
        of_env.get_all_configs(forced=True)

    def _fresh_manager(self) -> manager_mod.mainManager:
        mgr = manager_mod.mainManager()
        mgr.current_model_manager._update_all_subs([self.model])
        mgr.current_model_manager.state.set_queue(
            EActivity.ScrapeActivity.DOWNLOAD, [USERNAME]
        )
        self.monkeypatch.setattr(manager_mod, "Manager", mgr)
        return mgr

    async def run_pass(self, server: LocalOnlyFansServer) -> None:
        self.point_timeline_at(server.base_url)
        self._fresh_manager()
        api_session = sessionManager(
            retries=1,
            wait_min=0,
            wait_max=0,
            log=logging.getLogger("test.e2e.api"),
        )
        scraper = scraper_mod.scraperManager()
        await scraper._process_users_actions_normal([self.model], api_session)

    def read_posts_rows(self) -> dict[int, dict[str, Any]]:
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT post_id, text, model_id, archived, pinned FROM posts ORDER BY post_id"
            ).fetchall()
            return {int(row["post_id"]): dict(row) for row in rows}

    def read_media_rows(self) -> dict[int, dict[str, Any]]:
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT media_id, post_id, directory, filename, size, api_type, "
                "media_type, downloaded, hash, model_id FROM medias ORDER BY media_id"
            ).fetchall()
            return {int(row["media_id"]): dict(row) for row in rows}


@pytest.fixture
def harness(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, patch_settings: Any):
    h = PipelineHarness(tmp_path, monkeypatch, patch_settings)
    try:
        yield h
    finally:
        logger_mod.clearHandlers("ofscraper_download")
        cache_mod.invalidate()
        host_allowlist._warned.clear()


def test_e2e_scrape_filter_download_and_incremental_second_pass(
    harness: PipelineHarness,
) -> None:
    """Full scrape -> parse -> mediatype filter -> download -> SQLite -> second-pass idempotence."""
    harness.configure(mediatypes=["Images"])

    async def scenario() -> None:
        async with LocalOnlyFansServer() as server:
            # Post 1001 is an older video filtered out by mediatypes=["Images"].
            # Post 1002 is a newer photo that matches and downloads on pass 1.
            server.add_post(
                1001,
                "2026-01-10T10:00:00+00:00",
                media_id=5002,
                media_type="video",
                filename="clip_filtered.mp4",
                body=VIDEO_BYTES,
                content_type="video/mp4",
                text="video post excluded by mediatype filter",
            )
            server.add_post(
                1002,
                "2026-01-11T10:00:00+00:00",
                media_id=5001,
                media_type="photo",
                filename="img_first.jpg",
                body=PHOTO_1_BYTES,
                content_type="image/jpeg",
                text="first photo post",
            )

            # --- Pass 1 ---
            await harness.run_pass(server)

            expected_first = (
                harness.save_dir / USERNAME / "Posts" / "Images" / "img_first.jpeg"
            )
            expected_video = (
                harness.save_dir / USERNAME / "Posts" / "Videos" / "clip_filtered.mp4"
            )

            assert expected_first.is_file()
            assert expected_first.read_bytes() == PHOTO_1_BYTES
            assert not expected_video.exists()
            assert not list(harness.save_dir.rglob("*.part"))
            assert len(server.timeline_requests) >= 1
            assert server.media_requests == ["img_first.jpg"]

            assert harness.db_path.is_file()
            posts_db = harness.read_posts_rows()
            assert set(posts_db) == {1001, 1002}
            assert posts_db[1001]["model_id"] == MODEL_ID
            assert posts_db[1002]["text"] == "first photo post"

            medias_db = harness.read_media_rows()
            assert set(medias_db) == {5001, 5002}
            assert medias_db[5001]["downloaded"] == 1
            assert medias_db[5001]["size"] == len(PHOTO_1_BYTES)
            assert medias_db[5001]["filename"] == "img_first.jpeg"
            assert pathlib.Path(medias_db[5001]["directory"]) == expected_first.parent
            assert medias_db[5001]["media_type"] == "Images"
            assert medias_db[5001]["hash"]
            assert not medias_db[5002]["downloaded"]
            assert medias_db[5002]["media_type"] == "Videos"

            # --- Pass 2: add a new photo post and re-run against the same DB ---
            server.add_post(
                1003,
                "2026-01-12T10:00:00+00:00",
                media_id=5003,
                media_type="photo",
                filename="img_second.jpg",
                body=PHOTO_2_BYTES,
                content_type="image/jpeg",
                text="second photo post",
            )
            server.clear_requests()

            await harness.run_pass(server)

            expected_second = (
                harness.save_dir / USERNAME / "Posts" / "Images" / "img_second.jpeg"
            )
            assert expected_second.is_file()
            assert expected_second.read_bytes() == PHOTO_2_BYTES
            assert expected_first.read_bytes() == PHOTO_1_BYTES
            assert not expected_video.exists()
            assert not list(harness.save_dir.rglob("*.part"))

            # Already-downloaded img_first.jpg and filtered clip_filtered.mp4
            # must NOT be fetched again; only newly added img_second.jpg is fetched.
            assert len(server.timeline_requests) >= 1
            assert server.media_requests == ["img_second.jpg"]

            posts_db_after = harness.read_posts_rows()
            assert set(posts_db_after) == {1001, 1002, 1003}

            medias_db_after = harness.read_media_rows()
            assert set(medias_db_after) == {5001, 5002, 5003}
            assert medias_db_after[5001]["downloaded"] == 1
            assert medias_db_after[5003]["downloaded"] == 1
            assert medias_db_after[5003]["size"] == len(PHOTO_2_BYTES)
            assert medias_db_after[5003]["filename"] == "img_second.jpeg"
            assert pathlib.Path(medias_db_after[5003]["directory"]) == expected_second.parent
            assert not medias_db_after[5002]["downloaded"]

    asyncio.run(scenario())


def test_e2e_incremental_cursor_advances_and_repeat_pass_is_idempotent(
    harness: PipelineHarness,
) -> None:
    """When all prior media are downloaded, repeat passes advance afterPublishTime
    and perform zero redundant downloads until new posts appear."""
    harness.configure(mediatypes=["Images"])
    first_ts = arrow.get("2026-02-01T10:00:00+00:00").float_timestamp

    async def scenario() -> None:
        async with LocalOnlyFansServer() as server:
            server.add_post(
                2001,
                "2026-02-01T10:00:00+00:00",
                media_id=6001,
                media_type="photo",
                filename="inc_one.jpg",
                body=PHOTO_1_BYTES,
                content_type="image/jpeg",
                text="initial incremental post",
            )

            # Pass 1 downloads the initial photo.
            await harness.run_pass(server)
            path_one = harness.save_dir / USERNAME / "Posts" / "Images" / "inc_one.jpeg"
            assert path_one.read_bytes() == PHOTO_1_BYTES
            assert server.media_requests == ["inc_one.jpg"]

            # Pass 2 with no new posts: cursor starts at the youngest saved post,
            # no redundant media GETs occur, and DB/disk state stays identical.
            server.clear_requests()
            await harness.run_pass(server)
            assert server.media_requests == []
            assert server.timeline_requests
            after_values = [
                float(q["afterPublishTime"])
                for q in server.timeline_requests
                if "afterPublishTime" in q
            ]
            assert after_values
            assert min(after_values) >= first_ts - 1.0

            # Pass 3 after adding a newer post: only the new photo is fetched.
            server.add_post(
                2002,
                "2026-02-05T10:00:00+00:00",
                media_id=6002,
                media_type="photo",
                filename="inc_two.jpg",
                body=PHOTO_2_BYTES,
                content_type="image/jpeg",
                text="new incremental post",
            )
            server.clear_requests()
            await harness.run_pass(server)

            path_two = harness.save_dir / USERNAME / "Posts" / "Images" / "inc_two.jpeg"
            assert path_two.read_bytes() == PHOTO_2_BYTES
            assert server.media_requests == ["inc_two.jpg"]

            medias_db = harness.read_media_rows()
            assert set(medias_db) == {6001, 6002}
            assert medias_db[6001]["downloaded"] == 1
            assert medias_db[6002]["downloaded"] == 1
            assert medias_db[6002]["size"] == len(PHOTO_2_BYTES)
            assert medias_db[6002]["filename"] == "inc_two.jpeg"

    asyncio.run(scenario())


def test_e2e_text_filter_and_relaxing_mediatype_filter_on_second_pass(
    harness: PipelineHarness,
) -> None:
    """``--filter`` excludes non-matching captions, and relaxing filters on a later
    pass downloads previously skipped media without re-fetching downloaded items."""
    harness.configure(mediatypes=["Images"], filter=["keep_tag"])

    async def scenario() -> None:
        async with LocalOnlyFansServer() as server:
            server.add_post(
                3001,
                "2026-03-01T10:00:00+00:00",
                media_id=7001,
                media_type="photo",
                filename="kept_photo.jpg",
                body=PHOTO_1_BYTES,
                content_type="image/jpeg",
                text="featured set keep_tag",
            )
            server.add_post(
                3002,
                "2026-03-02T10:00:00+00:00",
                media_id=7002,
                media_type="photo",
                filename="excluded_caption.jpg",
                body=PHOTO_2_BYTES,
                content_type="image/jpeg",
                text="unrelated caption",
            )
            server.add_post(
                3003,
                "2026-03-03T10:00:00+00:00",
                media_id=7003,
                media_type="video",
                filename="keptvideo_source.mp4",
                body=VIDEO_BYTES,
                content_type="video/mp4",
                text="clip with keep_tag",
            )

            # Pass 1: only kept_photo.jpg matches both mediatypes=["Images"] and --filter keep_tag.
            await harness.run_pass(server)

            kept_photo = harness.save_dir / USERNAME / "Posts" / "Images" / "kept_photo.jpeg"
            excluded_photo = (
                harness.save_dir / USERNAME / "Posts" / "Images" / "excluded_caption.jpeg"
            )
            # Media.final_filename appends _{selected_quality_placeholder} ("_source") for Videos.
            kept_video = (
                harness.save_dir / USERNAME / "Posts" / "Videos" / "keptvideo_source.mp4"
            )

            assert kept_photo.read_bytes() == PHOTO_1_BYTES
            assert not excluded_photo.exists()
            assert not kept_video.exists()
            assert server.media_requests == ["kept_photo.jpg"]

            medias_db = harness.read_media_rows()
            assert medias_db[7001]["downloaded"] == 1
            assert not medias_db[7002]["downloaded"]
            assert not medias_db[7003]["downloaded"]

            # Pass 2: include Videos while keeping --filter keep_tag.
            # kept_photo.jpg is skipped via SQLite; excluded_caption.jpg is still
            # excluded by --filter; keptvideo_source.mp4 now downloads.
            harness.configure(mediatypes=["Images", "Videos"], filter=["keep_tag"])
            server.clear_requests()

            await harness.run_pass(server)

            assert kept_video.read_bytes() == VIDEO_BYTES
            assert not excluded_photo.exists()
            assert server.media_requests == ["keptvideo_source.mp4"]

            medias_db_after = harness.read_media_rows()
            assert medias_db_after[7001]["downloaded"] == 1
            assert not medias_db_after[7002]["downloaded"]
            assert medias_db_after[7003]["downloaded"] == 1
            assert medias_db_after[7003]["size"] == len(VIDEO_BYTES)
            assert medias_db_after[7003]["filename"] == "keptvideo_source.mp4"
            assert pathlib.Path(medias_db_after[7003]["directory"]) == kept_video.parent

    asyncio.run(scenario())


def test_e2e_paginated_timeline_and_multi_media_post(
    harness: PipelineHarness,
) -> None:
    """Multi-page timeline pagination (hasMore=True) and multi-media posts flow
    end-to-end into disk files and SQLite, and a repeat pass fetches nothing."""
    harness.configure(mediatypes=["Images"])
    photo_3_bytes = b"\x89PNG\r\n\x1a\n" + bytes((i * 17) % 233 for i in range(3072))

    async def scenario() -> None:
        async with LocalOnlyFansServer(page_size=1) as server:
            server.add_post_with_media(
                4001,
                "2026-04-01T10:00:00+00:00",
                [
                    (8001, "photo", "gallery_a.jpg", PHOTO_1_BYTES, "image/jpeg"),
                    (8002, "photo", "gallery_b.png", photo_3_bytes, "image/png"),
                ],
                text="two-photo gallery",
            )
            server.add_post(
                4002,
                "2026-04-02T10:00:00+00:00",
                media_id=8003,
                media_type="photo",
                filename="page_two.jpg",
                body=PHOTO_2_BYTES,
                content_type="image/jpeg",
                text="second page post",
            )

            await harness.run_pass(server)

            # page_size=1 forces two timeline API pages (hasMore=True -> hasMore=False).
            assert len(server.timeline_requests) == 2
            assert sorted(server.media_requests) == [
                "gallery_a.jpg",
                "gallery_b.png",
                "page_two.jpg",
            ]

            images_dir = harness.save_dir / USERNAME / "Posts" / "Images"
            assert (images_dir / "gallery_a.jpeg").read_bytes() == PHOTO_1_BYTES
            assert (images_dir / "gallery_b.png").read_bytes() == photo_3_bytes
            assert (images_dir / "page_two.jpeg").read_bytes() == PHOTO_2_BYTES

            posts_db = harness.read_posts_rows()
            assert set(posts_db) == {4001, 4002}

            medias_db = harness.read_media_rows()
            assert set(medias_db) == {8001, 8002, 8003}
            assert medias_db[8001]["downloaded"] == 1
            assert medias_db[8001]["post_id"] == 4001
            assert medias_db[8001]["size"] == len(PHOTO_1_BYTES)
            assert medias_db[8002]["downloaded"] == 1
            assert medias_db[8002]["post_id"] == 4001
            assert medias_db[8002]["filename"] == "gallery_b.png"
            assert medias_db[8002]["size"] == len(photo_3_bytes)
            assert medias_db[8003]["downloaded"] == 1
            assert medias_db[8003]["post_id"] == 4002
            assert medias_db[8003]["size"] == len(PHOTO_2_BYTES)

            # Second pass is fully idempotent: zero redundant media downloads.
            server.clear_requests()
            await harness.run_pass(server)
            assert server.media_requests == []

    asyncio.run(scenario())


def _point_drm_at(
    monkeypatch: pytest.MonkeyPatch, server: LocalOnlyFansServer
) -> None:
    """Make DRM manifests/segments/licences and host checks point at the local server."""
    monkeypatch.setenv("OFSC_MEDIA_HOST_SUFFIXES", "127.0.0.1")
    monkeypatch.setenv(
        "OFSC_API_LICENCE_URL",
        f"{server.base_url}/api2/v2/users/media/{{}}/drm/{{}}/{{}}?type=widevine",
    )
    # Always exercise the pywidevine license exchange in these tests.
    monkeypatch.setenv("OFSC_USE_WIV_CACHE_KEY", "false")
    of_env.get_all_configs(forced=True)


def _write_test_auth(tmp_path: pathlib.Path) -> None:
    """A minimal OnlyFans login in the harness profile, as a real run has.

    The DRM manifest and licence requests go through the logged-in session
    (they carry the cookies/signature), so the auth file must exist.
    """
    folder = tmp_path / "main_profile"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "auth.json").write_text(
        json.dumps(
            {
                "auth": {
                    "sess": "test-session-value",
                    "auth_id": "12345",
                    "auth_uid": "12345",
                    "user_agent": "Mozilla/5.0 (test)",
                    "x-bc": "test-x-bc-value",
                }
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.slow
@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
def test_e2e_drm_scrape_pywidevine_key_decrypts_cenc(
    harness: PipelineHarness,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cenc_video_fixture: dict[str, pathlib.Path],
) -> None:
    """The scrape pipeline decrypts a real CENC video using a key fetched
    through pywidevine's real license-request/parse-license flow."""
    plain = cenc_video_fixture["plain"]
    encrypted = cenc_video_fixture["encrypted"]
    encrypted_bytes = encrypted.read_bytes()
    assert _framemd5(encrypted) != _framemd5(plain)  # really CENC-protected

    issuer = _WidevineLicenseIssuer({VIDEO_KID: bytes.fromhex(VIDEO_KEY)})
    client_path, key_path = issuer.write_device_files(tmp_path / "cdm")
    _write_test_auth(tmp_path)
    harness.configure(
        mediatypes=["Videos"],
        key_mode="manual",
        client_id=str(client_path),
        private_key=str(key_path),
    )

    async def scenario() -> None:
        async with LocalOnlyFansServer() as server:
            pssh_box, pssh_b64 = _make_pssh_box(VIDEO_KID)
            server.add_media("drmclip_video.mp4", encrypted_bytes, "video/mp4")
            mpd = _make_drm_mpd(pssh_b64, video_url="drmclip_video.mp4")
            server.add_drm_post(
                5001,
                "2026-05-01T10:00:00+00:00",
                media_id=9001,
                media_type="video",
                manifest_name="drmclip.mpd",
                manifest=mpd,
                text="widevine protected clip",
            )
            server.license_handler = issuer
            _point_drm_at(monkeypatch, server)

            await harness.run_pass(server)

            expected = (
                harness.save_dir / USERNAME / "Posts" / "Videos" / "drmclip_120.mp4"
            )
            assert expected.is_file()
            assert sorted(server.media_requests) == [
                "drmclip.mpd",
                "drmclip_video.mp4",
            ]

            # The saved file is the decrypted media, not the encrypted bytes:
            # decoded frames match the plaintext source.
            assert expected.read_bytes() != encrypted_bytes
            assert _framemd5(expected) == _framemd5(plain)

            # A real pywidevine LICENSE_REQUEST reached the local license server,
            # signed with the configured device key and carrying the MPD's PSSH.
            assert len(server.license_requests) == 1
            assert len(issuer.challenges) == 1
            request = issuer.license_request(0)
            pssh_data = request.content_id.widevine_pssh_data
            assert pssh_data.pssh_data[0] == PSSH(pssh_box).init_data
            assert pssh_data.license_type == LicenseType.STREAMING
            assert request.protocol_version == VERSION_2_1

            assert harness.db_path.is_file()
            posts_db = harness.read_posts_rows()
            assert set(posts_db) == {5001}
            assert posts_db[5001]["text"] == "widevine protected clip"

            medias_db = harness.read_media_rows()
            assert set(medias_db) == {9001}
            assert medias_db[9001]["downloaded"] == 1
            assert medias_db[9001]["filename"] == "drmclip_120.mp4"
            assert medias_db[9001]["media_type"] == "Videos"
            assert medias_db[9001]["size"] == expected.stat().st_size
            assert pathlib.Path(medias_db[9001]["directory"]) == expected.parent
            assert not list(harness.save_dir.rglob("*.part"))

            # A repeat pass is idempotent: no re-download and no new license request.
            server.clear_requests()
            await harness.run_pass(server)
            assert server.media_requests == []
            assert server.license_requests == []
            assert len(issuer.challenges) == 1
            assert harness.read_media_rows() == medias_db

    asyncio.run(scenario())


@pytest.mark.slow
@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
def test_e2e_drm_scrape_audio_video_tracks_each_use_their_own_widevine_key(
    harness: PipelineHarness,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cenc_av_fixture: dict[str, pathlib.Path],
) -> None:
    """A DASH video with separate audio and video tracks encrypted under
    different KIDs is downloaded, licensed twice through pywidevine, each
    track decrypted with its own key, merged, and saved with both streams."""
    av = cenc_av_fixture
    enc_video_bytes = av["enc_video"].read_bytes()
    enc_audio_bytes = av["enc_audio"].read_bytes()
    assert _framemd5(av["enc_video"]) != _framemd5(av["plain_video"])
    assert _framemd5(av["enc_audio"], "0:a") != _framemd5(av["plain_audio"], "0:a")

    issuer = _WidevineLicenseIssuer(
        {
            VIDEO_KID: bytes.fromhex(VIDEO_KEY),
            AUDIO_KID: bytes.fromhex(AUDIO_KEY),
        }
    )
    client_path, key_path = issuer.write_device_files(tmp_path / "cdm")
    _write_test_auth(tmp_path)
    harness.configure(
        mediatypes=["Videos"],
        key_mode="manual",
        client_id=str(client_path),
        private_key=str(key_path),
    )

    async def scenario() -> None:
        async with LocalOnlyFansServer() as server:
            video_box, video_pssh_b64 = _make_pssh_box(VIDEO_KID)
            audio_box, audio_pssh_b64 = _make_pssh_box(AUDIO_KID)
            server.add_media("avclip_video.mp4", enc_video_bytes, "video/mp4")
            server.add_media("avclip_audio.mp4", enc_audio_bytes, "audio/mp4")
            mpd = _make_drm_mpd(
                video_pssh_b64,
                video_url="avclip_video.mp4",
                audio_url="avclip_audio.mp4",
                audio_pssh_b64=audio_pssh_b64,
            )
            server.add_drm_post(
                5101,
                "2026-06-01T10:00:00+00:00",
                media_id=9101,
                media_type="video",
                manifest_name="avclip.mpd",
                manifest=mpd,
                text="two tracks, two keys",
            )
            server.license_handler = issuer
            _point_drm_at(monkeypatch, server)

            await harness.run_pass(server)

            expected = (
                harness.save_dir / USERNAME / "Posts" / "Videos" / "avclip_120.mp4"
            )
            assert expected.is_file()
            assert sorted(server.media_requests) == [
                "avclip.mpd",
                "avclip_audio.mp4",
                "avclip_video.mp4",
            ]

            # Both decrypted streams survived the merge with their original frames.
            assert _framemd5(expected, "0:v") == _framemd5(av["plain_video"], "0:v")
            assert _framemd5(expected, "0:a") == _framemd5(av["plain_audio"], "0:a")

            # One pywidevine license exchange per encrypted track, each carrying
            # the PSSH of the track whose file's KID it decrypts.
            assert len(server.license_requests) == 2
            assert len(issuer.challenges) == 2
            sent_pssh = {
                issuer.license_request(i).content_id.widevine_pssh_data.pssh_data[0]
                for i in range(2)
            }
            assert sent_pssh == {
                PSSH(video_box).init_data,
                PSSH(audio_box).init_data,
            }

            medias_db = harness.read_media_rows()
            assert set(medias_db) == {9101}
            assert medias_db[9101]["downloaded"] == 1
            assert medias_db[9101]["filename"] == "avclip_120.mp4"
            assert medias_db[9101]["size"] == expected.stat().st_size
            assert pathlib.Path(medias_db[9101]["directory"]) == expected.parent
            assert not list(harness.save_dir.rglob("*.part"))

            # Repeat pass is fully idempotent, including no further license calls.
            server.clear_requests()
            await harness.run_pass(server)
            assert server.media_requests == []
            assert server.license_requests == []
            assert len(issuer.challenges) == 2
            assert harness.read_media_rows() == medias_db

    asyncio.run(scenario())
