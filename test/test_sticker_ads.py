"""Tests for opt-in visual + OCR mention-sticker ad detection."""

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace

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


@pytest.mark.parametrize("read", [
    lambda raw, w, h: sticker_ads._ocr_image_with_tesseract(raw, w, h),
    lambda raw, w, h: sticker_ads._ocr_crop_with_tesseract(raw, w, (0, 0, w - 1, h - 1)),
], ids=["whole picture", "sticker"])
def test_ocr_text_is_read_as_utf8_whatever_the_system_uses(monkeypatch, read):
    # tesseract writes UTF-8. Windows' own encoding has no character for the
    # last byte of a closing curly quote, and the whole text was lost; \xff is
    # wrong in UTF-8 too, and only that character may be.
    printed = "“TIP MENU”\n".encode() + b"\xff"
    real = subprocess.run

    def tesseract(cmd, **kwargs):
        script = f"import sys; sys.stdout.buffer.write({printed!r})"
        return real([sys.executable, "-c", script], **{**kwargs, "timeout": 60})

    monkeypatch.setattr(sticker_ads, "find_tesseract", lambda: "tesseract")
    monkeypatch.setattr(
        sticker_ads, "subprocess",
        SimpleNamespace(run=tesseract, SubprocessError=subprocess.SubprocessError),
    )
    text = read(bytes(_make_rgb(20, 20)), 20, 20)
    assert text == "“TIP MENU”\n�"
    assert sticker_ads.is_ocr_ad_text(text)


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


def _encode_rgb_image(path, rgb: bytes | bytearray, w: int, h: int, ext: str):
    """Encode packed RGB24 bytes into a real PNG or JPEG file using PyAV."""
    import av

    frame = av.VideoFrame(w, h, "rgb24")
    line_size = frame.planes[0].line_size
    row_bytes = w * 3
    if line_size == row_bytes:
        frame.planes[0].update(rgb)
    else:
        pad = b"\x00" * (line_size - row_bytes)
        frame.planes[0].update(
            b"".join(bytes(rgb[y * row_bytes : (y + 1) * row_bytes]) + pad for y in range(h))
        )
    codec, pix_fmt = ("mjpeg", "yuvj420p") if ext == ".jpg" else ("png", "rgb24")
    out = path if str(path).endswith(ext) else path.with_suffix(ext)
    with av.open(str(out), "w") as container:
        stream = container.add_stream(codec, rate=1)
        ctx = getattr(stream, "cctx", stream.codec_context)
        ctx.width = w
        ctx.height = h
        ctx.pix_fmt = pix_fmt
        for pkt in stream.encode(frame.reformat(format=pix_fmt)):
            container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
    return out


def _draw_pink_sticker(buf: bytearray, w: int, h: int) -> None:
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


@pytest.mark.parametrize("ext", [".png", ".jpg"])
def test_pyav_decode_rgb_and_gray_real_files_and_stride_padding(tmp_path, ext):
    # Odd non-square width (321x180) produces padded PyAV plane strides (> 321*3),
    # exercising _strip_padding on real PNG and JPEG decodes.
    w, h = 321, 180
    buf = _make_rgb(w, h, (30, 40, 50))
    stride = w * 3
    for y in range(20, 80):
        for x in range(20, 120):
            i = y * stride + x * 3
            buf[i : i + 3] = bytes((230, 25, 25))
    img_path = _encode_rgb_image(tmp_path / f"sample{ext}", buf, w, h, ext)

    decoded = sticker_ads._decode_rgb(img_path)
    assert decoded is not None
    raw, dw, dh = decoded
    assert (dw, dh) == (w, h)
    assert len(raw) == w * h * 3
    # Verify decoded pixel alignment inside the red patch vs dark background.
    red_i = 50 * (dw * 3) + 70 * 3
    bg_i = 140 * (dw * 3) + 250 * 3
    r, g, b = raw[red_i], raw[red_i + 1], raw[red_i + 2]
    assert r > 200 and g < 60 and b < 60
    assert raw[bg_i] < 70 and raw[bg_i + 1] < 80 and raw[bg_i + 2] < 90

    # Wide image (> _MAX_SCAN_WIDTH=480) is downscaled cleanly by _decode_rgb.
    wide_w, wide_h = 640, 360
    wide_path = _encode_rgb_image(
        tmp_path / f"wide{ext}", _make_rgb(wide_w, wide_h, (80, 90, 100)), wide_w, wide_h, ext
    )
    wide_decoded = sticker_ads._decode_rgb(wide_path)
    assert wide_decoded is not None
    wide_raw, rw, rh = wide_decoded
    assert (rw, rh) == (480, 270)
    assert len(wide_raw) == rw * rh * 3

    # _decode_gray scales into _MAX_BLUR_DIM and preserves stride metadata.
    gray = sticker_ads._decode_gray(img_path)
    assert gray is not None
    gbuf, gw, gh, gstride = gray
    assert 16 <= gw <= 240 and 16 <= gh <= 240
    assert gstride >= gw
    assert len(gbuf) >= gstride * gh

    # Corrupt file fails closed without raising.
    bad = tmp_path / f"corrupt{ext}"
    bad.write_bytes(b"not an image")
    assert sticker_ads._decode_rgb(bad) is None
    assert sticker_ads._decode_gray(bad) is None


@pytest.mark.parametrize("ext", [".png", ".jpg"])
@pytest.mark.parametrize("style", ["white_blue", "pink_white"])
def test_pyav_sticker_detection_through_real_png_and_jpeg(monkeypatch, tmp_path, ext, style):
    # Odd width exercises stride stripping; JPEG encoding exercises lossy YUV420p artifacts.
    w, h = 321, 180
    buf = _make_rgb(w, h)
    if style == "white_blue":
        _draw_sticker(buf, w, h)
    else:
        _draw_pink_sticker(buf, w, h)
    img_path = _encode_rgb_image(tmp_path / f"sticker_{style}{ext}", buf, w, h, ext)

    decoded = sticker_ads._decode_rgb(img_path)
    assert decoded is not None
    raw, dw, dh = decoded
    assert (dw, dh) == (w, h)
    box = sticker_ads.detect_mention_sticker_box(raw, dw, dh)
    assert box is not None
    x0, y0, x1, y1 = box
    assert x1 - x0 >= 150
    assert y1 - y0 >= 25
    assert sticker_ads.has_mention_sticker(img_path) is True

    # End-to-end is_sticker_ad using real PyAV decode on disk (no _decode_rgb mock).
    monkeypatch.setattr(sticker_ads, "_ocr_crop_with_tesseract", lambda *_a: None)
    assert sticker_ads.is_sticker_ad(img_path, creator_username="a_creator") is True

    monkeypatch.setattr(sticker_ads, "_ocr_crop_with_tesseract", lambda *_a: "@a_creator\n")
    assert sticker_ads.is_sticker_ad(img_path, creator_username="a_creator") is False

    monkeypatch.setattr(sticker_ads, "_ocr_crop_with_tesseract", lambda *_a: "@other_creator\n")
    assert sticker_ads.is_sticker_ad(img_path, creator_username="a_creator") is True


@pytest.mark.parametrize("ext", [".png", ".jpg"])
def test_pyav_is_blurred_preview_real_sharp_vs_blurred_images(tmp_path, ext):
    w, h = 240, 180
    stride = w * 3

    # Genuinely blurred teaser: smooth color gradient + sharp corner watermark in outer 10%
    blurred = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            i = y * stride + x * 3
            blurred[i] = 80 + (x * 80) // w
            blurred[i + 1] = 60 + (y * 90) // h
            blurred[i + 2] = 90 + ((x + y) * 50) // (w + h)
    for y in range(h - 12, h):
        for x in range(w - 70, w, 2):
            i = y * stride + x * 3
            blurred[i : i + 3] = bytes((255, 255, 255))
    blurred_path = _encode_rgb_image(tmp_path / f"blurred{ext}", blurred, w, h, ext)

    # Genuinely sharp photo: high-contrast fine detail across the center
    sharp = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            i = y * stride + x * 3
            if ((x // 4) + (y // 4)) % 2 == 0:
                sharp[i : i + 3] = bytes((225, 195, 170))
            else:
                sharp[i : i + 3] = bytes((35, 45, 65))
    sharp_path = _encode_rgb_image(tmp_path / f"sharp{ext}", sharp, w, h, ext)

    assert sticker_ads.is_blurred_preview(blurred_path) is True
    assert sticker_ads.is_blurred_preview(sharp_path) is False


@pytest.mark.parametrize("ext", [".png", ".jpg"])
def test_pyav_bright_colorful_non_ad_photo_does_not_false_positive(monkeypatch, tmp_path, ext):
    # Bright outdoor sunset/beach scene with vivid blue sky, white clouds, warm
    # pink/orange horizon bands, and textured ground — must not trigger sticker,
    # text-screenshot, or blurred-preview false positives through real decode.
    w, h = 321, 180
    stride = w * 3
    buf = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            i = y * stride + x * 3
            if y < 60:
                # Daylight sky with soft white cloud band
                in_cloud = 15 <= y <= 40 and 40 <= x <= 140
                buf[i : i + 3] = bytes((242, 245, 248) if in_cloud else (110, 175, 235))
            elif y < 110:
                # Vibrant pink-orange sunset gradient
                r = 245
                g = 125 + ((y - 60) * 70) // 50
                b = 170 - ((y - 60) * 80) // 50
                buf[i : i + 3] = bytes((r, g, b))
            else:
                # Textured sunlit foreground (sharp natural detail)
                delta = 45 if ((x // 5) + (y // 5)) % 2 == 0 else -30
                buf[i : i + 3] = bytes((180 + delta, 150 + delta, 110 + delta))
    photo_path = _encode_rgb_image(tmp_path / f"sunset{ext}", buf, w, h, ext)

    monkeypatch.setattr(sticker_ads, "find_tesseract", lambda: None)
    decoded = sticker_ads._decode_rgb(photo_path)
    assert decoded is not None
    assert sticker_ads.detect_mention_sticker_box(*decoded) is None
    assert sticker_ads.is_text_screenshot_rgb(*decoded) is False
    assert sticker_ads.is_sticker_ad(photo_path, creator_username="a_creator") is False
    assert sticker_ads.is_blurred_preview(photo_path) is False
