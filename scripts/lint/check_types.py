"""Fail on new type errors in ofscraper/, found by pyright.

pyright reads the code without running it: a method that doesn't exist, a
missing or unknown argument, text where a number is expected. Its rules are in
[tool.pyright] in pyproject.toml.

Existing errors are counted per file and rule in type_baseline.json next to
this script, as much of the code has no type hints yet. A file with more
errors of a rule than its baseline fails, listing them. A file with fewer
passes with a reminder: rerun with --update and commit the lower baseline.

The result depends on the installed packages, so CI and local runs need the
same extras: uv sync --extra test --extra postgres

Usage (from the repo root):
    python scripts/lint/check_types.py [--update]
"""

import argparse
import collections
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASELINE = pathlib.Path(__file__).with_name("type_baseline.json")


def run_pyright(root=ROOT):
    """pyright's report on the project in ``root``."""
    result = subprocess.run(
        [sys.executable, "-m", "pyright", "--project", str(root), "--pythonpath", sys.executable, "--outputjson"],
        cwd=root,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    # 0: no errors, 1: errors; anything else, such as a bad config, is no result
    if result.returncode not in (0, 1) or not result.stdout.strip():
        raise SystemExit(f"pyright failed ({result.returncode}): {result.stderr.strip() or result.stdout.strip()}")
    report = json.loads(result.stdout)
    if not report["summary"]["filesAnalyzed"]:
        raise SystemExit("pyright found no files to check")
    return report


def find_errors(report, root=ROOT):
    """The errors in a report as {path: {rule: ["line: message", ...]}}."""
    found = collections.defaultdict(lambda: collections.defaultdict(list))
    for item in report["generalDiagnostics"]:
        if item["severity"] != "error":
            continue
        path = pathlib.Path(item["file"]).resolve().relative_to(root.resolve()).as_posix()
        message = item["message"].splitlines()[0]
        found[path][item.get("rule", "syntax")].append(f"{item['range']['start']['line'] + 1}: {message}")
    return found


def count(errors):
    return {path: {rule: len(rows) for rule, rows in sorted(rules.items())} for path, rules in sorted(errors.items())}


def compare(baseline, current):
    """(more, fewer): the (path, rule) pairs whose count rose or fell."""
    keys = {(path, rule) for counts in (baseline, current) for path, rules in counts.items() for rule in rules}

    def change(key):
        path, rule = key
        return current.get(path, {}).get(rule, 0) - baseline.get(path, {}).get(rule, 0)

    return sorted(key for key in keys if change(key) > 0), sorted(key for key in keys if change(key) < 0)


def total(counts):
    return sum(sum(rules.values()) for rules in counts.values())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--update", action="store_true", help="rewrite the baseline from the tree")
    args = parser.parse_args(argv)

    errors = find_errors(run_pyright())
    current = count(errors)
    if args.update:
        BASELINE.write_text(json.dumps(current, indent=1) + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {total(current)} type errors to {BASELINE.name}")
        return 0

    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    more, fewer = compare(baseline, current)
    for path, rule in more:
        print(
            f"{path}: {current[path][rule]} {rule}, baseline allows {baseline.get(path, {}).get(rule, 0)}. "
            "Fix the new one, or if pyright is wrong, add `# pyright: ignore[<rule>]` with the reason:"
        )
        for row in errors[path][rule]:
            print(f"  {path}:{row}")
    if more:
        return 1
    print(f"{total(current)} baselined type errors, no new ones")
    if fewer:
        print("Some were fixed: run `python scripts/lint/check_types.py --update` and commit the lower baseline.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
