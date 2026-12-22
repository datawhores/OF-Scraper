# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from runpy import run_path

inputs = run_path(str(Path(SPECPATH) / "build_inputs.py"))
a = inputs["analyze"](Analysis)
pyz = PYZ(a.pure)

# The single executable includes its binaries and data.
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="ofscraper_file",
    **inputs["EXE_OPTIONS"],
)
