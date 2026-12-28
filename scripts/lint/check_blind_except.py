"""Fail on new blind excepts across ofscraper/, and source-string tests in test/.

Swallowed errors hide failed API calls, database writes, and UI bugs. Because
legacy modules already carry some, ruff's BLE001 (blind except) and S110
(try/except/pass) are checked across ofscraper/ against a per-file baseline in
blind_except_baseline.json next to this script:

- a file with more hits than its baseline fails, listing every hit in it;
- an existing file with fewer hits fails too, so the baseline only goes down:
  rerun with --update and commit the new baseline (deleted files are ignored
  until the next --update so parallel PRs removing dead files merge cleanly).

An intentional hit can carry ``# noqa: BLE001`` (or S110) with a comment saying
why; ruff doesn't report it, so it doesn't count.

Also checks that tests in test/ (excluding test/legacy/) never call
``inspect.getsource(...)`` to match function source text instead of exercising
runtime behavior.

Usage (from the repo root, with the test extra installed):
    python scripts/lint/check_blind_except.py [--update]
"""

import argparse
import ast
import collections
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASELINE = pathlib.Path(__file__).with_name("blind_except_baseline.json")
RULES = ["BLE001", "S110"]
PATHS = ["ofscraper"]
EXCLUDES = ["ofscraper/vendor/browser_cookie3.py"]
TEST_DIR = ROOT / "test"


def run_ruff():
    """Return ruff's BLE001/S110 findings for PATHS, as dicts."""
    exclude_args = [arg for pat in EXCLUDES for arg in ("--exclude", pat)]
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--select",
            ",".join(RULES),
            *exclude_args,
            "--output-format",
            "json",
            "--exit-zero",
            *PATHS,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(result.stdout)


def relative(filename):
    return pathlib.Path(filename).resolve().relative_to(ROOT).as_posix()


def count(findings):
    """Map "path:rule" to the number of findings, sorted."""
    counts = collections.Counter(
        f"{relative(f['filename'])}:{f['code']}" for f in findings
    )
    return dict(sorted(counts.items()))


def compare(baseline, current, root=None):
    """Return (more, fewer): keys whose count rose or fell against baseline.

    When ``root`` is given, a baseline entry whose file was deleted on disk is
    skipped in ``fewer`` so parallel PRs deleting dead modules don't collide on
    the baseline file; the next ``--update`` prunes deleted files automatically.
    """
    keys = baseline.keys() | current.keys()
    more = sorted(k for k in keys if current.get(k, 0) > baseline.get(k, 0))
    fewer = sorted(
        k
        for k in keys
        if current.get(k, 0) < baseline.get(k, 0)
        and (root is None or (root / k.rsplit(":", 1)[0]).exists())
    )
    return more, fewer


def find_inspect_getsource(test_dir=TEST_DIR, root=ROOT):
    """Return (rel_path, lineno) pairs in test_dir calling inspect.getsource."""
    hits = []
    if not test_dir.is_dir():
        return hits
    for path in sorted(test_dir.rglob("*.py")):
        if "legacy" in path.relative_to(test_dir).parts:
            continue
        source = path.read_text(encoding="utf-8")
        if "getsource" not in source:
            continue
        tree = ast.parse(source, filename=str(path))
        inspect_aliases = set()
        getsource_aliases = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "inspect":
                        inspect_aliases.add(alias.asname or "inspect")
            elif isinstance(node, ast.ImportFrom) and node.module == "inspect":
                for alias in node.names:
                    if alias.name == "getsource":
                        getsource_aliases.add(alias.asname or "getsource")
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr == "getsource"
                and isinstance(func.value, ast.Name)
                and func.value.id in inspect_aliases
            ) or (isinstance(func, ast.Name) and func.id in getsource_aliases):
                hits.append((path.resolve().relative_to(root).as_posix(), node.lineno))
    return sorted(hits)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--update", action="store_true", help="rewrite the baseline from the tree"
    )
    args = parser.parse_args(argv)

    findings = run_ruff()
    current = count(findings)
    if args.update:
        BASELINE.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {sum(current.values())} findings to {BASELINE.name}")
        return 0

    failed = False
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    more, fewer = compare(baseline, current, root=ROOT)
    for key in more:
        failed = True
        path, rule = key.rsplit(":", 1)
        print(
            f"{path}: {current[key]} {rule} findings, baseline allows "
            f"{baseline.get(key, 0)}. Handle the specific exceptions, or log "
            "and re-raise, instead of swallowing everything:"
        )
        for f in findings:
            if relative(f["filename"]) == path and f["code"] == rule:
                row = f["location"]["row"]
                print(f"  {path}:{row}: {rule} {f['message']}")
    for key in fewer:
        failed = True
        print(
            f"{key}: {current.get(key, 0)} findings, below the baseline of "
            f"{baseline[key]}. Run `python scripts/lint/check_blind_except.py "
            "--update` and commit the lower baseline."
        )

    getsource_hits = find_inspect_getsource()
    for path, lineno in getsource_hits:
        failed = True
        print(
            f"{path}:{lineno}: avoid inspect.getsource() in tests; call the "
            "real function and assert observable runtime behavior."
        )

    if failed:
        return 1
    print(f"{sum(current.values())} baselined findings, no new ones")
    return 0


if __name__ == "__main__":
    sys.exit(main())
