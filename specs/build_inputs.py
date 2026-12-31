"""Shared inputs for PyInstaller's single-file and directory builds."""

import os
import pkgutil
import sys
from pathlib import Path

import textual.widgets

PROJECT_ROOT = Path(__file__).resolve().parents[1]
EXE_OPTIONS = {
    "debug": False,
    "bootloader_ignore_signals": False,
    "strip": False,
    "upx": True,
    "console": True,
}


def ffmpeg_binaries():
    """Allow builds without the optional bundled ffmpeg binary."""
    try:
        from pyffmpeg import FFmpeg

        binary = FFmpeg().get_ffmpeg_bin()
        if not binary:
            raise ValueError("pyffmpeg returned no path")
    except Exception as error:
        print(f"Warning: skipping bundled ffmpeg ({error})")
        return []
    print(f"Bundling ffmpeg from {binary}")
    return [(binary, ".")]


def staged_ffprobe():
    """The verified, standalone ffprobe the Windows release job stages."""
    binary = os.environ.get("BUNDLE_FFPROBE")
    return [(binary, ".")] if binary else []


def find_stable_abi_dll():
    """Let PyInstaller find python3t.dll, which cryptography and curl_cffi
    load on Windows with Python 3.15+. The python.org installer puts it in a
    folder that PyInstaller 6.22.3 doesn't search (pyinstaller#9562)."""
    folder = Path(sys.base_prefix) / "abi3t-compat"
    if sys.platform == "win32" and folder.is_dir():
        os.environ["PATH"] = f"{folder}{os.pathsep}{os.environ['PATH']}"


def textual_widgets():
    """Every Textual widget module; Textual imports them by a computed name,
    so PyInstaller misses any that nothing imports directly."""
    return [m.name for m in pkgutil.iter_modules(textual.widgets.__path__, "textual.widgets.")]


def analyze(analysis):
    find_stable_abi_dll()
    return analysis(
        [str(PROJECT_ROOT / "ofscraper" / "__main__.py")],
        pathex=[str(PROJECT_ROOT)],
        binaries=ffmpeg_binaries(),
        datas=staged_ffprobe(),
        hiddenimports=["diskcache", *textual_widgets()],
        hookspath=[],
        hooksconfig={},
        runtime_hooks=[],
        excludes=[],
        noarchive=False,
        optimize=0,
    )
