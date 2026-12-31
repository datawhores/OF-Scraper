"""Exercise both packaging layouts without building an executable."""

import sys
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import textual.widgets
from textual.case import camel_to_snake

ROOT = Path(__file__).resolve().parents[1]
SPECS = ROOT / "specs"


@pytest.mark.parametrize("layout", ["onefile", "onedir"])
@pytest.mark.parametrize("discovery", ["found", "missing", "error", "empty"])
def test_build_spec(layout, discovery, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    binary = str(tmp_path / "ffmpeg")
    ffmpeg = Mock()
    ffmpeg.return_value.get_ffmpeg_bin.return_value = binary if discovery == "found" else None
    if discovery == "error":
        ffmpeg.side_effect = OSError("binary unavailable")
    module = None if discovery == "missing" else SimpleNamespace(FFmpeg=ffmpeg)
    monkeypatch.setitem(sys.modules, "pyffmpeg", module)

    analysis, pyz, exe, collect = Mock(), Mock(), Mock(), Mock()
    run_path(
        str(SPECS / f"{layout}.spec"),
        init_globals={
            "SPECPATH": str(SPECS),
            "Analysis": analysis,
            "PYZ": pyz,
            "EXE": exe,
            "COLLECT": collect,
        },
    )

    analysis.assert_called_once()
    scripts, = analysis.call_args.args
    assert [Path(script).resolve() for script in scripts] == [ROOT / "ofscraper" / "__main__.py"]
    options = analysis.call_args.kwargs
    assert [Path(path).resolve() for path in options["pathex"]] == [ROOT]
    hidden = options["hiddenimports"]
    assert "diskcache" in hidden
    # textual.widgets imports each widget's module by a computed name, which
    # PyInstaller can't see: 3.20.0 shipped without _tab_pane.
    lazy = {f"textual.widgets._{camel_to_snake(name)}" for name in textual.widgets.__all__}
    assert lazy <= set(hidden)
    assert options["binaries"] == ([(binary, ".")] if discovery == "found" else [])

    a = analysis.return_value
    pyz.assert_called_once_with(a.pure)
    exe.assert_called_once()
    assert exe.call_args.kwargs["console"] is True
    if layout == "onefile":
        assert exe.call_args.args == (pyz.return_value, a.scripts, a.binaries, a.datas, [])
        assert exe.call_args.kwargs["name"] == "ofscraper_file"
        assert not exe.call_args.kwargs.get("exclude_binaries")
        collect.assert_not_called()
    else:
        assert exe.call_args.args == (pyz.return_value, a.scripts, [])
        assert exe.call_args.kwargs["name"] == "ofscraper"
        assert exe.call_args.kwargs["exclude_binaries"] is True
        collect.assert_called_once()
        assert collect.call_args.args == (exe.return_value, a.binaries, a.datas)
        assert collect.call_args.kwargs["name"] == "ofscraper_dir"
