"""Tests for opt-in visual + OCR mention-sticker ad detection."""

from __future__ import annotations

import pytest

import ofscraper.__main__  # noqa: F401
from ofscraper.utils import sticker_ads


def _make_rgb(w: int, h: int, fill: tuple[int, int, int] = (40, 35, 30)) -> bytearray:
    buf = bytearray(w * h * 3)
    r, g, b = fill
    for i in range(0, len(buf), 3):
        buf[i] = r
        buf[i + 1] = g
        buf[i + 2] = b
    return buf


def _draw_sticker(buf: bytearray, w: int, h: int) -> None:
    # White pill (x: 40..280, y: 50..110) with vertical OF-blue letter strokes inside
    stride = w * 3
    for y in range(50, 110):
        for x in range(40, 280):
            i = y * stride + x * 3
            buf[i : i + 3] = bytes((250, 250, 250))
    # Draw 12 vertical OF-blue strokes simulating "@SOMEHANDLE"
    for idx in range(12):
        sx = 56 + idx * 18
        for y in range(62, 98):
            for x in range(sx, sx + 5):
                i = y * stride + x * 3
                buf[i : i + 3] = bytes((10, 145, 225))


def test_detect_mention_sticker_box_hits_white_pill_blue_text():
    w, h = 320, 180
    buf = _make_rgb(w, h)
    _draw_sticker(buf, w, h)
    box = sticker_ads.detect_mention_sticker_box(bytes(buf), w, h)
    assert box is not None
    x0, y0, x1, y1 = box
    assert x1 - x0 >= 180
    assert y1 - y0 >= 30


def test_detect_mention_sticker_box_misses_plain_and_sky_images():
    w, h = 320, 180
    # Dark photo
    assert sticker_ads.detect_mention_sticker_box(bytes(_make_rgb(w, h)), w, h) is None
    # Solid OF-blue sky on top half, white snow on bottom half (no text strokes)
    buf = _make_rgb(w, h, (10, 150, 230))
    stride = w * 3
    for y in range(h // 2, h):
        for x in range(w):
            i = y * stride + x * 3
            buf[i : i + 3] = bytes((250, 250, 250))
    assert sticker_ads.detect_mention_sticker_box(bytes(buf), w, h) is None


def test_is_sticker_ad_respects_ocr_handle_for_self_watermark(monkeypatch, tmp_path):
    w, h = 320, 180
    buf = _make_rgb(w, h)
    _draw_sticker(buf, w, h)
    dummy = tmp_path / "img.jpg"
    dummy.write_bytes(b"x")
    monkeypatch.setattr(sticker_ads, "_decode_rgb", lambda _p: (bytes(buf), w, h))

    # OCR reads another creator -> ad
    monkeypatch.setattr(sticker_ads, "_ocr_crop_with_tesseract", lambda *_a: "@OTHER_CREATOR\n")
    assert sticker_ads.is_sticker_ad(dummy, creator_username="my_creator") is True

    # OCR reads the creator's own handle -> keep (self-watermark)
    monkeypatch.setattr(sticker_ads, "_ocr_crop_with_tesseract", lambda *_a: "@MY_CREATOR\n")
    assert sticker_ads.is_sticker_ad(dummy, creator_username="my_creator") is False

    # No OCR installed -> still blocks detected sticker
    monkeypatch.setattr(sticker_ads, "_ocr_crop_with_tesseract", lambda *_a: None)
    assert sticker_ads.is_sticker_ad(dummy, creator_username="my_creator") is True


def test_detect_mention_sticker_box_hits_hot_pink_pill_white_text():
    w, h = 320, 180
    buf = _make_rgb(w, h)
    stride = w * 3
    for y in range(50, 110):
        for x in range(40, 280):
            i = y * stride + x * 3
            buf[i : i + 3] = bytes((245, 55, 220))
    for idx in range(12):
        sx = 56 + idx * 18
        for y in range(62, 98):
            for x in range(sx, sx + 5):
                i = y * stride + x * 3
                buf[i : i + 3] = bytes((250, 250, 250))
    assert sticker_ads.detect_mention_sticker_box(bytes(buf), w, h) is not None


def test_laplacian_blur_score_separates_blurred_previews_from_sharp_images():
    w, h = 100, 100
    # Smooth gradient (heavily blurred) with a sharp watermark in the bottom-right 8% corner
    blurred = bytearray(w * h)
    for y in range(h):
        for x in range(w):
            blurred[y * w + x] = (x + y) // 2
    for y in range(92, 100):
        for x in range(60, 100, 2):
            blurred[y * w + x] = 255
    assert sticker_ads.laplacian_blur_score(bytes(blurred), w, h) < 15.0

    # Sharp checkerboard edges in the center
    sharp = bytearray(w * h)
    for y in range(h):
        for x in range(w):
            sharp[y * w + x] = 240 if ((x // 4 + y // 4) % 2 == 0) else 20
    assert sticker_ads.laplacian_blur_score(bytes(sharp), w, h) > 100.0


def test_is_text_screenshot_rgb_hits_light_chat_screenshot_and_misses_photos():
    w, h = 240, 100
    # Flat light-gray/white chat bubble background with dark text strokes
    chat = _make_rgb(w, h, (245, 245, 247))
    stride = w * 3
    for idx in range(20):
        sx = 20 + idx * 10
        for y in range(30, 50):
            for x in range(sx, sx + 2):
                i = y * stride + x * 3
                chat[i : i + 3] = bytes((35, 35, 40))
    assert sticker_ads.is_text_screenshot_rgb(bytes(chat), w, h) is True
    assert sticker_ads.is_text_screenshot_rgb(bytes(_make_rgb(w, h, (60, 50, 45))), w, h) is False


def _draw_white_caption_banner(buf: bytearray, w: int, h: int) -> None:
    stride = w * 3
    for y in range(h - 40, h - 4):
        for x in range(10, w - 10):
            i = y * stride + x * 3
            buf[i : i + 3] = bytes((250, 250, 250))
    for idx in range(18):
        sx = 20 + idx * 11
        for y in range(h - 32, h - 12):
            for x in range(sx, sx + 2):
                i = y * stride + x * 3
                buf[i : i + 3] = bytes((25, 25, 25))


@pytest.mark.parametrize(
    ("text", "ad"),
    [
        # as tesseract read a real promo picture: the emoji after "MENU" became a letter
        ("ANAL MESSY\nSPECIAL MENUQ", True),
        ("Tip menu", True),
        ("premade video\nrequests availables\ncustoms", True),
        ("Ask me on DMs for customs", True),
        ("DM her for FREE", True),
        ("FOLLOW\nHER", True),
        # one selling phrase alone may be on an ordinary picture
        ("Dm me", False),
        ("ask me anything, text me", False),
        ("my custom car", False),
        # ordinary photos give made-up @names, so without a banner they don't count
        ("@Dsent", False),
    ],
)
def test_is_sticker_ad_reads_the_text_of_every_picture(monkeypatch, tmp_path, text, ad):
    w, h = 240, 160
    plain = bytes(_make_rgb(w, h, (60, 50, 45)))
    assert sticker_ads.has_text_overlay_rgb(plain, w, h) is False
    monkeypatch.setattr(sticker_ads, "_decode_rgb", lambda *_a: (plain, w, h))
    monkeypatch.setattr(sticker_ads, "find_tesseract", lambda: "tesseract")
    monkeypatch.setattr(sticker_ads, "_ocr_image_with_tesseract", lambda *_a: text)
    assert sticker_ads.is_sticker_ad(tmp_path / "photo.jpg", creator_username="my_creator") is ad


def test_is_sticker_ad_keeps_an_ordinary_photo_without_tesseract(monkeypatch, tmp_path):
    w, h = 240, 160
    monkeypatch.setattr(sticker_ads, "_decode_rgb", lambda *_a: (bytes(_make_rgb(w, h, (60, 50, 45))), w, h))
    monkeypatch.setattr(sticker_ads, "find_tesseract", lambda: None)
    assert sticker_ads.is_sticker_ad(tmp_path / "photo.jpg", creator_username="my_creator") is False


def test_is_sticker_ad_uses_full_image_ocr_for_bare_text_ads(monkeypatch, tmp_path):
    w, h = 240, 160
    banner_buf = _make_rgb(w, h, (60, 50, 45))
    _draw_white_caption_banner(banner_buf, w, h)
    dummy = tmp_path / "selfie.jpg"
    dummy.write_bytes(b"x")
    monkeypatch.setattr(sticker_ads, "_decode_rgb", lambda *_a: (bytes(banner_buf), w, h))
    monkeypatch.setattr(sticker_ads, "find_tesseract", lambda: "tesseract")

    # Bare pink text over selfie: "Cock Rates: Write $8 Audio $12"
    monkeypatch.setattr(
        sticker_ads,
        "_ocr_image_with_tesseract",
        lambda *_a: "Cock Rates:\nWrite $8\nAudio $12",
    )
    assert sticker_ads.is_sticker_ad(dummy, creator_username="my_creator") is True

    # White caption banner: "If you unlock any video above bundle, I will send you a naughty video for FREE."
    monkeypatch.setattr(
        sticker_ads,
        "_ocr_image_with_tesseract",
        lambda *_a: "If you unlock any video above bundle, I will send you a naughty video for FREE.",
    )
    assert sticker_ads.is_sticker_ad(dummy, creator_username="my_creator") is True

    # Mentioning another creator vs self-watermark
    monkeypatch.setattr(sticker_ads, "_ocr_image_with_tesseract", lambda *_a: "@OTHER_GIRL")
    assert sticker_ads.is_sticker_ad(dummy, creator_username="my_creator") is True

    monkeypatch.setattr(sticker_ads, "_ocr_image_with_tesseract", lambda *_a: "@my_creator")
    assert sticker_ads.is_sticker_ad(dummy, creator_username="my_creator") is False

    # Ordinary photo with no ad text
    monkeypatch.setattr(sticker_ads, "_ocr_image_with_tesseract", lambda *_a: "good morning")
    assert sticker_ads.is_sticker_ad(dummy, creator_username="my_creator") is False


def test_install_tesseract_reports_success_and_missing_manager(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(sticker_ads, "find_tesseract", lambda: None)
    monkeypatch.setattr(sticker_ads, "tesseract_install_command", lambda: None)
    ok, msg = sticker_ads.install_tesseract()
    assert ok is False
    assert sticker_ads.TESSERACT_REPO_URL in msg

    monkeypatch.setattr(sticker_ads, "tesseract_install_command", lambda: ["winget", "install"])
    ok, msg = sticker_ads.install_tesseract(
        runner=lambda *_a, **_k: SimpleNamespace(returncode=0, stdout="ok", stderr="")
    )
    assert ok is True
    assert "installed" in msg.lower()
