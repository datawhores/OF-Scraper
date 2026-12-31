"""Fail on Textual TUI CSS/class anti-patterns that tests can easily miss.

Checks ``ofscraper/tui/`` and ``ofscraper/classes/live_tui/`` for two bugs that
shipped in 3.20.0–3.20.2:

1. **``-active`` CSS class on app controls (#1416):** Textual's
   ``Button._start_active_affect`` removes ``-active`` 200 ms after every press,
   and ``test/conftest.py`` disables that timer in tests. Use an app-owned
   class such as ``-on`` or ``-selected`` instead.
2. **``layout:`` on a ``Static`` widget (#1425):** setting ``layout: vertical``
   (or ``horizontal`` / ``grid``) on a ``Static`` with ``height: auto`` makes
   Textual compute its height from child widgets (none), collapsing the box to
   0 lines even though ``widget.render()`` still returns text in unit tests.

A genuine exception can opt out on the same line with
``# allow-tui-css: <reason>``.

Usage (from the repo root):
    python scripts/lint/check_tui_css.py
"""

from __future__ import annotations

import ast
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
TUI_DIRS = (
    ROOT / "ofscraper" / "tui",
    ROOT / "ofscraper" / "classes" / "live_tui",
)
ALLOW = "allow-tui-css:"

_CLASS_METHODS = frozenset({"add_class", "remove_class", "set_class", "toggle_class", "has_class"})
_CSS_ACTIVE_RE = re.compile(r"(?:^|[\s,>~+.#\w-])\.-active(?![\w-])")
_CSS_RULE_RE = re.compile(r"([^{};]+)\{([^{}]+)\}")
_CSS_LAYOUT_RE = re.compile(r"\blayout\s*:\s*(?:vertical|horizontal|grid)\b")


def _line_allowed(lines: list[str], lineno: int, end_lineno: int | None = None) -> bool:
    span = lines[max(0, lineno - 1) : (end_lineno or lineno)]
    return any(ALLOW in line for line in span)


def _static_ids(tree: ast.AST) -> set[str]:
    """IDs passed as ``id=...`` to ``Static(...)`` calls in ``tree``."""
    ids: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name != "Static":
            continue
        for kw in node.keywords:
            if kw.arg == "id" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                ids.add(kw.value.value)
    return ids


def _string_constants(tree: ast.AST) -> list[tuple[int, str]]:
    """All multi-line / CSS-bearing string literals in ``tree`` as ``(start_lineno, value)``."""
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "{" in node.value and "}" in node.value:
            out.append((node.lineno, node.value))
    return out


def _check_file(path: pathlib.Path, root: pathlib.Path) -> list[str]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    lines = source.splitlines()
    rel = path.resolve().relative_to(root.resolve()).as_posix()
    findings: list[str] = []

    # 1a. Python calls manipulating "-active"
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in _CLASS_METHODS:
            continue
        if _line_allowed(lines, node.lineno, node.end_lineno):
            continue
        for arg in node.args:
            if isinstance(arg, ast.Constant) and arg.value == "-active":
                findings.append(
                    f"{rel}:{node.lineno}: avoid Textual's internal '-active' class in "
                    f".{node.func.attr}(); use an app class like '-on' or '-selected' (#1416)"
                )

    static_ids = _static_ids(tree)
    static_id_res = {
        sid: re.compile(rf"#{re.escape(sid)}(?=$|[\s,.:>~+])")
        for sid in static_ids
    }

    # 1b & 2. CSS rules in string literals
    for start_lineno, text in _string_constants(tree):
        for match in _CSS_RULE_RE.finditer(text):
            selector = match.group(1)
            body = match.group(2)
            rule_line = start_lineno + text[: match.start()].count("\n")
            rule_end = start_lineno + text[: match.end()].count("\n")
            if _line_allowed(lines, rule_line, rule_end):
                continue
            if _CSS_ACTIVE_RE.search(selector):
                findings.append(
                    f"{rel}:{rule_line}: CSS selector uses Textual's internal '.-active' class "
                    f"({selector.strip()!r}); use an app class like '.-on' instead (#1416)"
                )
            if _CSS_LAYOUT_RE.search(body):
                for sid, pattern in static_id_res.items():
                    if pattern.search(selector):
                        findings.append(
                            f"{rel}:{rule_line}: Static widget '#{sid}' sets 'layout:' in CSS, "
                            "which collapses height: auto to 0 lines (#1425)"
                        )

    return findings


def find_issues(dirs=TUI_DIRS, root: pathlib.Path = ROOT) -> list[str]:
    issues: list[str] = []
    for base in dirs:
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            issues.extend(_check_file(path, root))
    return issues


def main() -> int:
    issues = find_issues()
    if issues:
        for item in issues:
            print(item)
        return 1
    print("TUI CSS/class check passed: no '-active' or Static layout issues")
    return 0


if __name__ == "__main__":
    sys.exit(main())
