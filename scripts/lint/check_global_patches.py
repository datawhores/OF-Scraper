"""Fail on new test patches that replace a shared standard-library function.

``monkeypatch.setattr(tool.time, "sleep", ...)`` looks local, but ``tool.time``
is the one ``time`` module every thread in the worker process uses: the patch
changes ``time.sleep`` for all of them until the test ends. Patch a seam the
module owns instead (a module-level ``_sleep = time.sleep``, a ``timeout``
argument or class attribute), and keep short lock timeouts inside the block
that needs them (``with monkeypatch.context() as m: ...``).

Flagged in test/ (excluding test/legacy/):

- ``setattr`` / ``delattr`` (``monkeypatch.setattr``, ``m.setattr``, the
  builtin) and ``patch.object`` whose target is a standard-library module or
  something in one: ``time``, ``tool.time``, ``tool.os.path``, ``pathlib.Path``;
- the dotted-string forms ``monkeypatch.setattr("time.sleep", ...)`` and
  ``patch("ofscraper.x.time.sleep")``.

``sys`` is left out: tests set ``sys.argv`` and similar process state on
purpose. A patch that really must be global can say why on its line with
``# allow-global-patch: <reason>``; it then doesn't count.

Existing hits are counted per file in global_patch_baseline.json next to this
script. A file with more hits than its baseline fails, listing them; a file
with fewer fails too, so the baseline only goes down: rerun with --update and
commit it. Deleted files are ignored until the next --update.

Usage (from the repo root):
    python scripts/lint/check_global_patches.py [--update]
"""

import argparse
import ast
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASELINE = pathlib.Path(__file__).with_name("global_patch_baseline.json")
TEST_DIR = ROOT / "test"
ALLOW = "allow-global-patch:"

# Standard-library modules an imported name may stand for. sys is left out on
# purpose (see the module docstring).
STDLIB = frozenset(sys.stdlib_module_names) - {"sys"}
# Names that, as an attribute (`tool.time`), are taken to be the module. Only
# ones unlikely to be an ordinary attribute of an object: `client.socket` or
# `session.http` are left out.
MODULE_ATTRS = frozenset(
    {
        "asyncio",
        "datetime",
        "getpass",
        "glob",
        "json",
        "logging",
        "multiprocessing",
        "os",
        "pathlib",
        "platform",
        "random",
        "secrets",
        "shutil",
        "signal",
        "sqlite3",
        "ssl",
        "subprocess",
        "tempfile",
        "threading",
        "time",
        "urllib",
        "uuid",
        "webbrowser",
    }
)


def _stdlib_names(tree):
    """Names bound in this file to a stdlib module or to something in one."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in STDLIB:
                    names.add(alias.asname or top)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if node.module.split(".")[0] in STDLIB:
                for alias in node.names:
                    names.add(alias.asname or alias.name)
    return names


def _is_global_target(node, stdlib_names):
    """True if the expression names a stdlib module or something in one."""
    while isinstance(node, ast.Attribute):
        if node.attr in MODULE_ATTRS:
            return True
        node = node.value
    return isinstance(node, ast.Name) and node.id in stdlib_names


def _is_global_path(dotted):
    """True if a dotted patch path goes through a stdlib module."""
    parts = dotted.split(".")
    if len(parts) < 2:
        return False
    return parts[0] in STDLIB or any(p in MODULE_ATTRS for p in parts[1:-1])


def _patch_target(call):
    """Return ("object", expr), ("path", str) or None for a patch call."""
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    args = call.args
    first_str = args and isinstance(args[0], ast.Constant) and isinstance(args[0].value, str)
    if name in ("setattr", "delattr") and args:
        # monkeypatch.setattr("a.b.c", value) names its target as a path
        return ("path", args[0].value) if first_str else ("object", args[0])
    if name == "object" and isinstance(func, ast.Attribute) and args:
        owner = func.value
        owner_name = owner.attr if isinstance(owner, ast.Attribute) else getattr(owner, "id", None)
        if owner_name == "patch":
            return ("object", args[0])
    if name == "patch" and first_str:
        return ("path", args[0].value)
    return None


def find_global_patches(test_dir=TEST_DIR, root=ROOT):
    """Return {rel_path: [lineno, ...]} of global stdlib patches in test_dir."""
    hits = {}
    if not test_dir.is_dir():
        return hits
    for path in sorted(test_dir.rglob("*.py")):
        if "legacy" in path.relative_to(test_dir).parts:
            continue
        source = path.read_text(encoding="utf-8")
        if "setattr" not in source and "patch" not in source:
            continue
        tree = ast.parse(source, filename=str(path))
        lines = source.splitlines()
        stdlib_names = _stdlib_names(tree)
        found = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            target = _patch_target(node)
            if target is None:
                continue
            kind, value = target
            hit = _is_global_path(value) if kind == "path" else _is_global_target(value, stdlib_names)
            if not hit:
                continue
            span = lines[node.lineno - 1 : (node.end_lineno or node.lineno)]
            if any(ALLOW in line for line in span):
                continue
            found.append(node.lineno)
        if found:
            hits[path.resolve().relative_to(root).as_posix()] = sorted(found)
    return dict(sorted(hits.items()))


def compare(baseline, current, root=None):
    """Return (more, fewer): files whose count rose or fell against baseline.
    A baseline file deleted on disk is skipped in ``fewer``."""
    keys = baseline.keys() | current.keys()
    more = sorted(k for k in keys if current.get(k, 0) > baseline.get(k, 0))
    fewer = sorted(
        k
        for k in keys
        if current.get(k, 0) < baseline.get(k, 0) and (root is None or (root / k).exists())
    )
    return more, fewer


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--update", action="store_true", help="rewrite the baseline from the tree")
    args = parser.parse_args(argv)

    hits = find_global_patches()
    current = {path: len(rows) for path, rows in hits.items()}
    if args.update:
        BASELINE.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {sum(current.values())} global patches to {BASELINE.name}")
        return 0

    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    more, fewer = compare(baseline, current, root=ROOT)
    for path in more:
        print(
            f"{path}: {current[path]} patches of a shared standard-library module, "
            f"baseline allows {baseline.get(path, 0)}. Patch a seam the module owns "
            "(a module-level `_sleep = time.sleep`, a timeout argument) instead:"
        )
        for row in hits[path]:
            print(f"  {path}:{row}")
    for path in fewer:
        print(
            f"{path}: {current.get(path, 0)} global patches, below the baseline of "
            f"{baseline[path]}. Run `python scripts/lint/check_global_patches.py "
            "--update` and commit the lower baseline."
        )
    if more or fewer:
        return 1
    print(f"{sum(current.values())} baselined global patches, no new ones")
    return 0


if __name__ == "__main__":
    sys.exit(main())
