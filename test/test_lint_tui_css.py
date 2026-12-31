"""Tests for ``scripts/lint/check_tui_css.py``."""

from __future__ import annotations

import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "lint" / "check_tui_css.py"

_spec = importlib.util.spec_from_file_location("check_tui_css", SCRIPT)
assert _spec is not None and _spec.loader is not None
check_tui_css = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_tui_css)


def test_repo_has_no_tui_css_anti_patterns():
    assert check_tui_css.find_issues() == []


def test_flags_textual_active_class_in_css_and_python(tmp_path):
    sample = tmp_path / "bad_active.py"
    sample.write_text(
        'CSS = """\n'
        ".my_btn.-active {\n"
        "    background: $primary;\n"
        "}\n"
        '"""\n'
        "def toggle(btn):\n"
        '    btn.set_class(True, "-active")\n'
        '    btn.add_class("-active")  # allow-tui-css: intentional test\n',
        encoding="utf-8",
    )
    issues = check_tui_css.find_issues(dirs=(tmp_path,), root=tmp_path)
    assert len(issues) == 2
    assert any("CSS selector uses Textual's internal '.-active'" in i for i in issues)
    assert any(".set_class()" in i for i in issues)


def test_flags_static_widget_with_layout_in_css(tmp_path):
    sample = tmp_path / "bad_static.py"
    sample.write_text(
        'CSS = """\n'
        "#box_container {\n"
        "    height: auto;\n"
        "    layout: vertical;\n"
        "}\n"
        "#result_box {\n"
        "    height: auto;\n"
        "    layout: vertical;\n"
        "}\n"
        '"""\n'
        "def compose():\n"
        '    yield Vertical(id="box_container")\n'
        '    yield Static("", id="result_box")\n',
        encoding="utf-8",
    )
    issues = check_tui_css.find_issues(dirs=(tmp_path,), root=tmp_path)
    assert len(issues) == 1
    assert "Static widget '#result_box'" in issues[0]
