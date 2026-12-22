# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from runpy import run_path

# Resolve the build inputs relative to this spec file.
inputs = run_path(str(Path(SPECPATH) / "build_inputs.py"))
a = inputs["analyze"](Analysis)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ofscraper",
    **inputs["EXE_OPTIONS"],
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="ofscraper_dir",
)
