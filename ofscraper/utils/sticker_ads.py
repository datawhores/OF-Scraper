"""Opt-in visual detector (+ optional OCR) for ads that are in the picture itself.

Used when ``content_filter_options.block_sticker_ads`` is enabled to catch
shoutout-for-shoutout (S4S) promo images whose ``@handle`` is baked into the
image pixels rather than the post caption and, with OCR, tip menus and other
selling text.
"""

from __future__ import annotations

import logging
import os
import pathlib
import platform
import re
import shutil
import subprocess
import tempfile

log = logging.getLogger("shared")

TESSERACT_REPO_URL = "https://github.com/tesseract-ocr/tesseract"
_MAX_SCAN_WIDTH = 480
# small lettering is lost at the pixel checks' width
_OCR_WIDTH = 960
_MAX_BLUR_DIM = 240
_DEFAULT_BLUR_THRESHOLD = 20.0
_MIN_FG_ON_BG_PTS = 120
_MIN_BG_RATIO = 0.20
_MIN_STROKES = 12
_MIN_BOX_WIDTH = 40
_MIN_TEXT_SCREENSHOT_LIGHT_RATIO = 0.70
_MIN_TEXT_SCREENSHOT_DARK_EDGES = 8
_HANDLE_RE = re.compile(r"@([a-z0-9][a-z0-9._-]{2,})")
# No end to the word: OCR takes an emoji after it for a letter ("MENUQ")
_MENU_RE = re.compile(r"\bmenu", re.I)
# Each may be on an ordinary picture; two different ones together sell something
_SELLING_RES = (
    re.compile(r"\bpre-?\s?made\b", re.I),
    re.compile(r"\bcustoms?\b", re.I),
    re.compile(r"\b(?:ask|dm|message|msg|text)\s+me\b|\bin\s+(?:my\s+)?dm'?s?\b", re.I),
)


def _is_of_blue(r: int, g: int, b: int) -> bool:
    return b > 150 and g > 90 and r < 75 and (b - r) > 105 and (b - g) > 15


def _is_hot_pink(r: int, g: int, b: int) -> bool:
    return r > 205 and b > 175 and g < 115 and (r - g) > 100 and (b - g) > 80


def _is_near_white(r: int, g: int, b: int) -> bool:
    return r > 225 and g > 225 and b > 225


def _strip_padding(buf: bytes, row_bytes: int, height: int, line_size: int) -> bytes:
    if line_size == row_bytes:
        return buf[: row_bytes * height]
    return b"".join(buf[y * line_size : y * line_size + row_bytes] for y in range(height))


def _decode_rgb(path: pathlib.Path, max_width: int = _MAX_SCAN_WIDTH) -> tuple[bytes, int, int] | None:
    """Decode an image to downscaled packed RGB24 bytes via PyAV."""
    try:
        import av
    except ImportError:
        return None
    try:
        with av.open(str(path)) as container:
            frame = next(container.decode(video=0))
            w, h = frame.width, frame.height
            if w <= 0 or h <= 0:
                return None
            if w > max_width:
                nh = max(1, int(h * max_width / w))
                rgb = frame.reformat(width=max_width, height=nh, format="rgb24")
            else:
                rgb = frame.to_rgb()
            plane = rgb.planes[0]
            raw = _strip_padding(bytes(plane), rgb.width * 3, rgb.height, plane.line_size)
            return raw, rgb.width, rgb.height
    except (OSError, ValueError, StopIteration, RuntimeError) as exc:
        log.debug(f"sticker_ads: could not decode {path.name}: {exc}")
        return None


def _decode_gray(path: pathlib.Path) -> tuple[bytes, int, int, int] | None:
    """Decode an image to downscaled 8-bit grayscale bytes + stride via PyAV."""
    try:
        import av
    except ImportError:
        return None
    try:
        with av.open(str(path)) as container:
            frame = next(container.decode(video=0))
            w, h = frame.width, frame.height
            if w <= 0 or h <= 0:
                return None
            scale = min(1.0, _MAX_BLUR_DIM / max(w, h))
            nw, nh = max(16, int(w * scale)), max(16, int(h * scale))
            gray = frame.reformat(width=nw, height=nh, format="gray")
            plane = gray.planes[0]
            return bytes(plane), nw, nh, plane.line_size
    except (OSError, ValueError, StopIteration, RuntimeError) as exc:
        log.debug(f"sticker_ads: could not decode grayscale {path.name}: {exc}")
        return None


def laplacian_blur_score(
    buf: bytes, w: int, h: int, stride: int | None = None
) -> float:
    """Variance of the discrete Laplacian on the inner 80% of an 8-bit grayscale image.

    Excluding the outer 10% border ignores sharp corner watermarks (e.g.
    ``fansly.com/...``) and letterbox bars. Heavily blurred teaser previews
    typically score < 5, while normal photos score > 100.
    """
    row_stride = w if stride is None else stride
    if w < 16 or h < 16 or len(buf) < row_stride * h:
        return float("inf")
    x0, x1 = max(1, w // 10), min(w - 1, w - w // 10)
    y0, y1 = max(1, h // 10), min(h - 1, h - h // 10)
    s = 0
    s2 = 0
    n = 0
    for y in range(y0, y1):
        row = y * row_stride
        for x in range(x0, x1):
            lap = (
                4 * buf[row + x]
                - buf[row + x - 1]
                - buf[row + x + 1]
                - buf[row - row_stride + x]
                - buf[row + row_stride + x]
            )
            s += lap
            s2 += lap * lap
            n += 1
    if n <= 0:
        return float("inf")
    mean = s / n
    return (s2 / n) - mean * mean


def is_blurred_preview(
    path: pathlib.Path | str, threshold: float = _DEFAULT_BLUR_THRESHOLD
) -> bool:
    """Return True if *path* is a heavily blurred teaser preview image."""
    decoded = _decode_gray(pathlib.Path(path))
    if decoded is None:
        return False
    buf, w, h, stride = decoded
    return laplacian_blur_score(buf, w, h, stride) < threshold


def _detect_pill_box(
    raw: bytes,
    w: int,
    h: int,
    is_fg,
    is_bg,
) -> tuple[int, int, int, int] | None:
    stride = w * 3
    pts: list[tuple[int, int]] = []
    for y in range(4, h - 4):
        row = y * stride
        for x in range(4, w - 4):
            i = row + x * 3
            if not is_fg(raw[i], raw[i + 1], raw[i + 2]):
                continue
            for dy, dx in ((-4, 0), (4, 0), (0, -4), (0, 4)):
                ni = (y + dy) * stride + (x + dx) * 3
                if is_bg(raw[ni], raw[ni + 1], raw[ni + 2]):
                    pts.append((x, y))
                    break

    if len(pts) < _MIN_FG_ON_BG_PTS:
        return None

    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    bw = max(xs) - min(xs) + 1
    bh = max(ys) - min(ys) + 1
    if bw < _MIN_BOX_WIDTH:
        return None

    x0, x1 = max(0, min(xs) - 4), min(w - 1, max(xs) + 4)
    y0, y1 = max(0, min(ys) - 4), min(h - 1, max(ys) + 4)

    box_bg = 0
    box_total = 0
    for y in range(y0, y1 + 1, 2):
        row = y * stride
        for x in range(x0, x1 + 1, 2):
            i = row + x * 3
            box_total += 1
            if is_bg(raw[i], raw[i + 1], raw[i + 2]):
                box_bg += 1
    if box_bg / max(1, box_total) < _MIN_BG_RATIO:
        return None

    strokes = 0
    step_y = max(1, bh // 10)
    for y in range(y0, y1 + 1, step_y):
        row = y * stride
        prev_fg = False
        for x in range(x0, x1 + 1):
            i = row + x * 3
            fg = is_fg(raw[i], raw[i + 1], raw[i + 2])
            if fg and not prev_fg:
                strokes += 1
            prev_fg = fg
    if strokes < _MIN_STROKES:
        return None

    return (x0, y0, x1, y1)


def detect_mention_sticker_box(
    raw: bytes, w: int, h: int
) -> tuple[int, int, int, int] | None:
    """Return ``(x0, y0, x1, y1)`` of a white/blue or pink/white promo pill sticker, or ``None``."""
    if w < 16 or h < 16 or len(raw) < w * h * 3:
        return None
    return _detect_pill_box(raw, w, h, _is_of_blue, _is_near_white) or _detect_pill_box(
        raw, w, h, _is_near_white, _is_hot_pink
    )


def has_mention_sticker(path: pathlib.Path | str) -> bool:
    """Fast visual pre-filter: True if *path* contains a white-pill + OF-blue mention sticker."""
    decoded = _decode_rgb(pathlib.Path(path))
    if decoded is None:
        return False
    return detect_mention_sticker_box(*decoded) is not None


def find_tesseract() -> str | None:
    """Locate the ``tesseract`` executable on PATH or in standard OS install folders."""
    found = shutil.which("tesseract")
    if found:
        return found
    system = platform.system()
    candidates: list[pathlib.Path] = []
    if system == "Windows":
        candidates.extend(
            [
                pathlib.Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
                pathlib.Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
            ]
        )
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            candidates.append(
                pathlib.Path(local_app) / "Programs" / "Tesseract-OCR" / "tesseract.exe"
            )
    elif system == "Darwin":
        candidates.extend(
            [
                pathlib.Path("/opt/homebrew/bin/tesseract"),
                pathlib.Path("/usr/local/bin/tesseract"),
            ]
        )
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def tesseract_install_command(system: str | None = None) -> list[str] | None:
    """Return the package-manager install command for Tesseract OCR on this OS, or ``None``."""
    os_name = system or platform.system()
    if os_name == "Windows":
        if shutil.which("winget"):
            return [
                "winget",
                "install",
                "-e",
                "--id",
                "UB-Mannheim.TesseractOCR",
                "--accept-package-agreements",
                "--accept-source-agreements",
            ]
        return None
    if os_name == "Darwin":
        return ["brew", "install", "tesseract"] if shutil.which("brew") else None
    if os_name == "Linux":
        if shutil.which("pkg"):  # Termux on Android
            return ["pkg", "install", "-y", "tesseract"]
        if shutil.which("apt-get"):
            return ["sudo", "-n", "apt-get", "install", "-y", "tesseract-ocr"]
        if shutil.which("dnf"):
            return ["sudo", "-n", "dnf", "install", "-y", "tesseract"]
        if shutil.which("pacman"):
            return ["sudo", "-n", "pacman", "-S", "--noconfirm", "tesseract"]
    return None


def install_tesseract(runner=subprocess.run) -> tuple[bool, str]:
    """Attempt to install Tesseract OCR using the OS package manager."""
    if find_tesseract():
        return True, "Tesseract OCR is already installed."
    cmd = tesseract_install_command()
    if not cmd:
        return (
            False,
            f"No supported package manager found. Install Tesseract manually: {TESSERACT_REPO_URL}",
        )
    try:
        res = runner(
            cmd,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Failed to run {' '.join(cmd)}: {exc}"
    if res.returncode == 0 or find_tesseract():
        return True, "Tesseract OCR installed and ready."
    detail = (res.stderr or res.stdout or "").strip().splitlines()
    hint = detail[-1] if detail else f"exit code {res.returncode}"
    return (
        False,
        f"Automatic install did not complete ({hint}). You can run manually: {' '.join(cmd)}",
    )


def _ocr_crop_with_tesseract(
    raw: bytes, w: int, box: tuple[int, int, int, int]
) -> str | None:
    tesseract = find_tesseract()
    if not tesseract:
        return None
    x0, y0, x1, y1 = box
    cw, ch = x1 - x0 + 1, y1 - y0 + 1
    stride = w * 3
    header = f"P6\n{cw} {ch}\n255\n".encode("ascii")
    crop_rows = [raw[y * stride + x0 * 3 : y * stride + (x1 + 1) * 3] for y in range(y0, y1 + 1)]
    ppm = header + b"".join(crop_rows)
    try:
        with tempfile.NamedTemporaryFile(suffix=".ppm", delete=False) as tmp:
            tmp.write(ppm)
            tmp_path = pathlib.Path(tmp.name)
        try:
            res = subprocess.run(
                [tesseract, str(tmp_path), "stdout", "--psm", "7"],
                capture_output=True,
                encoding="utf-8",  # what tesseract writes, whatever the system uses
                errors="replace",
                timeout=5,
                check=False,
            )
            return res.stdout if res.returncode == 0 else None
        finally:
            tmp_path.unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError):
        return None


def extract_sticker_handle(
    raw: bytes, w: int, box: tuple[int, int, int, int]
) -> str | None:
    """Run optional local OCR (tesseract) on the cropped sticker box and return the @handle."""
    text = _ocr_crop_with_tesseract(raw, w, box)
    if not text:
        return None
    match = _HANDLE_RE.search(text.lower())
    return match.group(1).rstrip(".-") if match else None


def is_text_screenshot_rgb(raw: bytes, w: int, h: int) -> bool:
    """Return True if RGB24 bytes look like a light-mode chat/review text screenshot
    (>= 70% flat low-saturation light background with crisp dark text strokes)."""
    if w < 16 or h < 16 or len(raw) < w * h * 3:
        return False
    stride = w * 3
    x0, x1 = max(0, w // 20), min(w, w - w // 20)
    y0, y1 = max(0, h // 20), min(h, h - h // 20)
    total = 0
    light_bg = 0
    dark_edges = 0
    for y in range(y0, y1):
        row = y * stride
        prev_light = False
        for x in range(x0, x1):
            i = row + x * 3
            r, g, b = raw[i], raw[i + 1], raw[i + 2]
            total += 1
            hi = max(r, g, b)
            sat = hi - min(r, g, b)
            is_light = r >= 225 and g >= 225 and b >= 225 and sat <= 20
            if is_light:
                light_bg += 1
            elif prev_light and hi < 130 and sat <= 35:
                dark_edges += 1
            prev_light = is_light
    return (
        light_bg / max(1, total) >= _MIN_TEXT_SCREENSHOT_LIGHT_RATIO
        and dark_edges >= _MIN_TEXT_SCREENSHOT_DARK_EDGES
    )


def _ocr_image_with_tesseract(raw: bytes, w: int, h: int) -> str | None:
    tesseract = find_tesseract()
    if not tesseract:
        return None
    header = f"P6\n{w} {h}\n255\n".encode("ascii")
    ppm = header + raw[: w * h * 3]
    try:
        with tempfile.NamedTemporaryFile(suffix=".ppm", delete=False) as tmp:
            tmp.write(ppm)
            tmp_path = pathlib.Path(tmp.name)
        try:
            res = subprocess.run(
                # 11: text in any place, as it is over a photo
                [tesseract, str(tmp_path), "stdout", "--psm", "11"],
                capture_output=True,
                encoding="utf-8",  # what tesseract writes, whatever the system uses
                errors="replace",
                timeout=8,
                check=False,
            )
            return res.stdout if res.returncode == 0 else None
        finally:
            tmp_path.unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError):
        return None


def _read_text(path: pathlib.Path) -> str | None:
    """The text in a picture, or ``None`` when it can't be read or tesseract isn't installed."""
    decoded = _decode_rgb(path, _OCR_WIDTH) if find_tesseract() else None
    return _ocr_image_with_tesseract(*decoded) if decoded else None


def is_ocr_ad_text(text: str, creator_username: str | None = None) -> bool:
    """Return True if OCR-extracted image text sells something, matches ad keywords or tags another creator."""
    if not text or not text.strip():
        return False
    import ofscraper.utils.ads as ads

    wordings = (_MENU_RE.pattern, ads.get_ad_key_words(), ads.PROMO_WORDS, ads.HER_WORDS)
    if any(re.search(wording, text, re.IGNORECASE) for wording in wordings):
        return True
    if sum(1 for wording in _SELLING_RES if wording.search(text)) >= 2:
        return True
    if creator_username and ads.other_creators(text, creator_username):
        return True
    return False


def has_text_overlay_rgb(raw: bytes, w: int, h: int) -> bool:
    """Return True for overlaid promo text (white caption banner, dark caption
    bar, or bright hot-pink price-menu text). Only then does an @username that
    OCR read count: on ordinary photos it makes some up."""
    if w < 16 or h < 16 or len(raw) < w * h * 3:
        return False
    stride = w * 3
    # 1. White caption banner (e.g. bottom/top white card with dark text strokes)
    white_band_rows = 0
    white_dark_strokes = 0
    # 2. Dark caption bar with crisp white text (e.g. black rounded header bar)
    dark_white_strokes = 0
    dark_band_rows = 0
    # 3. Saturated neon/hot-pink text strokes over a photo (e.g. "Cock Rates: $8")
    pink_pts = 0
    pink_strokes = 0

    for y in range(0, h, 2):
        row = y * stride
        row_white = 0
        row_dark = 0
        prev_white = False
        prev_dark = False
        prev_pink = False
        for x in range(w):
            i = row + x * 3
            r, g, b = raw[i], raw[i + 1], raw[i + 2]
            hi = max(r, g, b)
            lo = min(r, g, b)
            sat = hi - lo
            is_white = r >= 230 and g >= 230 and b >= 230 and sat <= 20
            is_dark = hi <= 45 and sat <= 25
            is_pink = _is_hot_pink(r, g, b)
            if is_white:
                row_white += 1
                if prev_dark:
                    dark_white_strokes += 1
            elif is_dark:
                row_dark += 1
                if prev_white:
                    white_dark_strokes += 1
            elif is_pink:
                pink_pts += 1
                if not prev_pink:
                    pink_strokes += 1
            prev_white = is_white
            prev_dark = is_dark
            prev_pink = is_pink
        if row_white / w >= 0.65:
            white_band_rows += 1
        if row_dark / w >= 0.35:
            dark_band_rows += 1

    sampled_h = max(1, (h + 1) // 2)
    has_white_banner = white_band_rows >= max(4, sampled_h // 12) and white_dark_strokes >= _MIN_STROKES
    has_dark_banner = dark_band_rows >= max(4, sampled_h // 14) and dark_white_strokes >= _MIN_STROKES
    has_pink_text = pink_pts >= _MIN_FG_ON_BG_PTS and pink_strokes >= _MIN_STROKES
    return has_white_banner or has_dark_banner or has_pink_text


def is_sticker_ad(path: pathlib.Path | str, creator_username: str | None = None) -> bool:
    """Return True if *path* is a promo sticker, DM/review text screenshot, or
    contains OCR-detected ad text (skips self-watermarks when OCR is available)."""
    decoded = _decode_rgb(pathlib.Path(path))
    if decoded is None:
        return False
    raw, w, h = decoded
    box = detect_mention_sticker_box(raw, w, h)
    if box is not None:
        handle = extract_sticker_handle(raw, w, box)
        if handle and creator_username:
            own = creator_username.strip().lstrip("@").rstrip(".-").lower()
            if handle == own:
                return False
        return True
    if is_text_screenshot_rgb(raw, w, h):
        return True
    # every picture is read: selling text comes in any colour and place
    ocr_text = _read_text(pathlib.Path(path))
    if not ocr_text:
        return False
    return is_ocr_ad_text(ocr_text) or (
        has_text_overlay_rgb(raw, w, h) and is_ocr_ad_text(ocr_text, creator_username)
    )
