"""Pure-Python wrappers for Doctor, Dry-Run/Apply maintenance tools, and Manual URLs.

This module intentionally does NOT import ``textual`` so it remains
cold-import-safe and easy to test directly against temp SQLite DBs.
"""

from __future__ import annotations

import json
import pathlib
import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ofscraper.tui.run_config import MEDIATYPE_CHOICES

# Every offline DB tool in ofscraper/commands/tools.py (DB_TOOLS) + health + merge
MAINTENANCE_TOOLS: tuple[tuple[str, str], ...] = (
    ("import_ofdl", "Import from OF-DL"),
    ("move_creator_files", "Move Creator Files"),
    ("rename_to_format", "Rename to Format"),
    ("recover_collisions", "Recover Collisions"),
    ("creator_names", "Creator Names"),
    ("postgres_import", "PostgreSQL Import"),
    ("postgres_export", "PostgreSQL Export"),
    ("stash_sync", "Stash Sync"),
    ("scan_ads", "Scan Library for Ads"),
    ("health", "Daemon Health Check"),
    ("merge", "Merge Databases"),
)

TOOL_LABELS: dict[str, str] = dict(MAINTENANCE_TOOLS)


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    word = singular if count == 1 else (plural or f"{singular}s")
    return f"{count} {word}"

TOOL_TO_DB_SUBCOMMAND: dict[str, str] = {
    "verify": "verify",
    "import_ofdl": "import-ofdl",
    "move_creator_files": "move",
    "rename_to_format": "rename",
    "recover_collisions": "recover-collisions",
    "creator_names": "creator-names",
    "postgres_import": "postgres-import",
    "postgres_export": "postgres-export",
    "stash_sync": "stash-sync",
    "scan_ads": "scan-ads",
}


@dataclass(frozen=True, slots=True)
class DoctorResult:
    """Single check entry returned by ``doctor.run(...)``."""

    status: str
    check: str
    detail: str


@dataclass(frozen=True, slots=True)
class VerifyRow:
    """Per-creator summary row for the Verify Library preview table."""

    creator: str
    checked: int
    missing: int
    empty: int
    size_differs: int
    applied: bool
    undo_file: str = ""


@dataclass(frozen=True, slots=True)
class ToolRunResult:
    """Structured outcome of a preview, apply, or undo maintenance tool run."""

    tool: str
    mode: str  # "preview" | "apply" | "undo"
    ok: bool
    summary: str
    data: dict[str, Any] | None = None
    output: str = ""
    verify_rows: tuple[VerifyRow, ...] = ()
    undo_files: tuple[str, ...] = ()


def build_tool_cli_command(
    tool_name: str,
    target_path: str = "",
    extra_args: str = "",
    *,
    apply: bool = False,
) -> str:
    """Return the equivalent ``ofscraper db <tool>`` or ``ofscraper <tool>`` command."""
    if tool_name in TOOL_TO_DB_SUBCOMMAND:
        parts = ["ofscraper", "db", TOOL_TO_DB_SUBCOMMAND[tool_name]]
    else:
        parts = ["ofscraper", tool_name]
    if target_path.strip():
        parts.append(shlex.quote(target_path.strip()))
    if extra_args.strip():
        parts.extend(shlex.quote(t) for t in shlex.split(extra_args))
    if apply and tool_name not in {"health", "merge"} and "--apply" not in parts:
        parts.append("--apply")
    return " ".join(parts)


def run_doctor_checks(*, online: bool = False) -> tuple[list[DoctorResult], str]:
    """Run ``ofscraper.commands.doctor.run`` and return ``(results, redacted_text)``."""
    import ofscraper.commands.doctor as doctor
    import ofscraper.sites as sites
    import ofscraper.utils.paths.common as common_paths
    import ofscraper.utils.profiles.data as profile_data

    report = doctor.run(
        config=str(common_paths.get_config_path()),
        profile=profile_data.get_active_profile(),
        site=sites.current_site(),
        online=online,
    )
    items = [
        DoctorResult(
            status=str(r.get("status", "INFO")).upper(),
            check=str(r.get("check", "")),
            detail=str(r.get("detail", "")),
        )
        for r in report.results
    ]
    return items, report.text()


def _extract_verify_rows(report: dict[str, Any]) -> tuple[list[VerifyRow], list[str]]:
    rows: list[VerifyRow] = []
    undo_files: list[str] = []
    applied = bool(report.get("applied", False))
    for entry in report.get("creators") or []:
        if not isinstance(entry, dict):
            continue
        counts = entry.get("counts") if isinstance(entry.get("counts"), dict) else entry
        undo_path = str(entry.get("undo_file") or "")
        if undo_path:
            undo_files.append(undo_path)
        rows.append(
            VerifyRow(
                creator=str(entry.get("creator") or entry.get("database") or "unknown"),
                checked=int(
                    counts.get("media_checked", counts.get("checked", entry.get("media_checked", 0))) or 0
                ),
                missing=int(counts.get("missing", 0) or 0),
                empty=int(counts.get("empty", 0) or 0),
                size_differs=int(counts.get("size_differs", 0) or 0),
                applied=applied,
                undo_file=undo_path,
            )
        )
    return rows, undo_files


def run_verify_tool(
    target_path: str,
    *,
    apply: bool = False,
    allow_missing: bool = False,
) -> ToolRunResult:
    """Run ``verify.verify`` in preview or apply mode on ``target_path``."""
    import sqlite3

    import ofscraper.commands.verify as verify_cmd

    raw = target_path.strip()
    if not raw:
        return ToolRunResult(
            tool="verify",
            mode="apply" if apply else "preview",
            ok=False,
            summary="Provide a user_data.db path or folder to verify.",
        )

    path = pathlib.Path(raw)
    try:
        report = verify_cmd.verify(
            [path],
            None,
            [],
            20,
            apply=apply,
            allow_missing=allow_missing,
        )
    except (OSError, sqlite3.Error, ValueError) as exc:
        return ToolRunResult(
            tool="verify",
            mode="apply" if apply else "preview",
            ok=False,
            summary=f"Verify failed: {exc}",
        )

    rows, undo_files = _extract_verify_rows(report)
    total_missing = sum(r.missing for r in rows)
    total_empty = sum(r.empty for r in rows)
    mode = "apply" if apply else "preview"
    summary = (
        f"Verify ({mode}): {_plural(len(rows), 'creator')}, "
        f"{total_missing} missing, {total_empty} empty."
    )
    return ToolRunResult(
        tool="verify",
        mode=mode,
        ok=True,
        summary=summary,
        data=report,
        output=json.dumps(report, indent=2),
        verify_rows=tuple(rows),
        undo_files=tuple(undo_files),
    )


def run_verify_undo(undo_file: str, *, apply: bool = True) -> ToolRunResult:
    """Undo a previous ``verify --apply`` using ``undo_file``."""
    import sqlite3

    import ofscraper.commands.verify as verify_cmd

    raw = undo_file.strip()
    if not raw:
        return ToolRunResult(
            tool="verify",
            mode="undo",
            ok=False,
            summary="No undo file available.",
        )
    try:
        report = verify_cmd.undo(raw, apply)
    except (OSError, sqlite3.Error, ValueError) as exc:
        return ToolRunResult(
            tool="verify",
            mode="undo",
            ok=False,
            summary=f"Undo failed: {exc}",
        )
    return ToolRunResult(
        tool="verify",
        mode="undo",
        ok=True,
        summary=f"Undo {'applied' if apply else 'previewed'} from {pathlib.Path(raw).name}.",
        data=report,
        output=json.dumps(report, indent=2),
    )


def run_import_ofdl_tool(
    folder: str,
    data_dir: str = "",
    *,
    apply: bool = False,
) -> ToolRunResult:
    """Run ``import_ofdl.run`` in preview or apply mode directly (no stdout redirect)."""
    import sqlite3

    import ofscraper.commands.import_ofdl as import_ofdl

    mode = "apply" if apply else "preview"
    if not folder.strip():
        return ToolRunResult(
            tool="import_ofdl",
            mode=mode,
            ok=False,
            summary="Provide the OF-DL folder path (containing __user_data__).",
        )
    target_data_dir = (
        pathlib.Path(data_dir.strip())
        if data_dir.strip()
        else import_ofdl.DEFAULT_DATA_DIR
    )
    try:
        report = import_ofdl.run(
            pathlib.Path(folder.strip()),
            target_data_dir,
            apply,
            {},
            [],
        )
    except (OSError, sqlite3.Error, ValueError) as exc:
        return ToolRunResult(
            tool="import_ofdl",
            mode=mode,
            ok=False,
            summary=f"Import OF-DL failed: {exc}",
        )
    creators = report.get("creators") or []
    skipped = report.get("skipped") or []
    lines = [
        f"OF-DL Import ({mode.title()})",
        f"  Creators matched: {len(creators)}",
        f"  Skipped: {len(skipped)}",
    ]
    for entry in creators[:10]:
        if isinstance(entry, dict):
            name = entry.get("creator") or entry.get("username") or "unknown"
            imported = entry.get("imported", entry.get("media", entry.get("rows", "")))
            suffix = f" ({imported} items)" if imported != "" else ""
            lines.append(f"  - {name}{suffix}")
        else:
            lines.append(f"  - {entry}")
    if len(creators) > 10:
        lines.append(f"  ... and {len(creators) - 10} more")
    if skipped:
        preview_skip = ", ".join(str(s) for s in skipped[:5])
        more = f" (+{len(skipped) - 5} more)" if len(skipped) > 5 else ""
        lines.append(f"  Skipped items: {preview_skip}{more}")
    return ToolRunResult(
        tool="import_ofdl",
        mode=mode,
        ok=True,
        summary=f"OF-DL import ({mode}): {_plural(len(creators), 'creator')}, {len(skipped)} skipped.",
        data=report,
        output="\n".join(lines),
    )


def run_maintenance_tool(
    tool_name: str,
    target_path: str = "",
    extra_args: str = "",
    *,
    apply: bool = False,
) -> ToolRunResult:
    """Run one of the offline maintenance tools safely in preview or apply mode.

    Each tool runs in this process through its entry in
    ``ofscraper.commands.tools.TOOLS``, as ``ofscraper db <tool>`` does, so it
    also works in frozen builds. It writes its report with ``print``; this
    function never redirects ``sys.stdout``, so a caller running it in a
    worker thread collects the text itself (the Tools screen uses Textual's
    print capture). ``health`` and ``rename_to_format`` are given the
    session's config folder.
    """
    mode = "apply" if apply else "preview"

    if tool_name == "import_ofdl":
        parts = shlex.split(extra_args) if extra_args.strip() else []
        data_dir = ""
        for idx, token in enumerate(parts):
            if token == "--data-dir" and idx + 1 < len(parts):
                data_dir = parts[idx + 1]
        return run_import_ofdl_tool(target_path, data_dir=data_dir, apply=apply)

    if tool_name == "merge":
        return ToolRunResult(
            tool="merge",
            mode="preview",
            ok=True,
            summary="Merge Databases is interactive. Select Launch Merge to open it.",
            output="Ready to launch the interactive database merge tool.",
        )

    import ofscraper.commands.tools as tools_mod

    tool_label = TOOL_LABELS.get(tool_name, tool_name.replace("_", " ").title())
    if tool_name not in tools_mod.TOOLS:
        return ToolRunResult(
            tool=tool_name,
            mode=mode,
            ok=False,
            summary=f"Unknown tool: {tool_label}",
        )

    argv: list[str] = []
    if target_path.strip():
        argv.append(target_path.strip())
    if extra_args.strip():
        argv.extend(shlex.split(extra_args))
    if apply and tool_name != "health" and "--apply" not in argv:
        argv.append("--apply")
    argv = _with_session_config(tool_name, argv)

    loader, _summary = tools_mod.TOOLS[tool_name]
    message = ""
    try:
        status = loader()(list(argv))
    except SystemExit as exc:  # argparse errors and tools that exit
        status = exc.code
    except Exception as exc:  # noqa: BLE001 - shown on the screen, as a failed subprocess was; raising would end the TUI
        status = 1
        message = f"{type(exc).__name__}: {exc}"
    if isinstance(status, str):
        message, status = status, 1
    status = int(status or 0)

    ok = status == 0
    if message:
        summary = f"{tool_label} ({mode}) failed: {message}"
    elif ok:
        summary = f"{tool_label} ({mode}) completed."
    else:
        summary = f"{tool_label} ({mode}) exited with status {status}."
    return ToolRunResult(tool=tool_name, mode=mode, ok=ok, summary=summary)


def _with_session_config(tool_name: str, argv: list[str]) -> list[str]:
    """``argv`` with the session's ``--config`` for tools that would otherwise
    use the standard config folder."""
    import ofscraper.utils.paths.common as common_paths

    given = any(a in {"--config", "-cg"} or a.startswith(("--config=", "-cg=")) for a in argv)
    if tool_name == "rename_to_format" and not given:
        return [*argv, "--config", str(common_paths.get_config_path())]
    if tool_name == "health":
        import ofscraper.commands.health as health

        try:
            parsed = health.build_parser().parse_args(argv)
        except SystemExit:
            return argv  # the tool reports the error itself
        if parsed.status_file is None:
            status_file = health.default_status_path(common_paths.get_config_home())
            return [str(status_file), *argv]
    return argv


# --- Manual URLs helpers (delegating to real manual classifiers) ---


def parse_manual_urls(raw_text: str) -> list[str]:
    """Extract unique non-empty URLs/IDs from pasted multi-line or comma-separated text."""
    seen: set[str] = set()
    urls: list[str] = []
    for token in re.split(r"[\s,]+", raw_text.strip()):
        clean = token.strip()
        if clean and clean not in seen:
            seen.add(clean)
            urls.append(clean)
    return urls


def _is_valid_manual_url(raw: str) -> bool:
    """Validate ``raw`` using the exact classifiers from ``commands/manual.py`` and ``fansly/manual.py``."""
    import ofscraper.commands.manual as manual_cmd
    import ofscraper.sites.fansly.manual as fansly_manual

    url = raw.strip()
    if not url:
        return False
    # Bare numeric post/message ID
    if fansly_manual.post_id(url) is not None:
        return True
    if fansly_manual.message_link(url) is not None:
        return True
    if manual_cmd.link_site(url) is not None:
        return True
    # Also accept OnlyFans path fragments accepted by get_info (e.g. chats/chat/...)
    info = manual_cmd.get_info(url)
    return info is not None and any(info)


def validate_manual_urls(urls: Sequence[str]) -> tuple[list[str], list[str]]:
    """Partition ``urls`` into ``(valid_urls, invalid_urls)``."""
    valid: list[str] = []
    invalid: list[str] = []
    for item in urls:
        clean = item.strip()
        if _is_valid_manual_url(clean):
            valid.append(clean)
        else:
            invalid.append(clean)
    return valid, invalid


def build_manual_cli_command(
    urls: Sequence[str],
    mediatypes: Sequence[str] = MEDIATYPE_CHOICES,
) -> str:
    """Return the equivalent ``ofscraper manual ...`` CLI command string."""
    parts = ["ofscraper", "manual"]
    # ofscraper manual URL... (each URL its own argument)
    parts.extend(shlex.quote(url) for url in urls)
    if mediatypes and set(mediatypes) != set(MEDIATYPE_CHOICES):
        parts.extend(["--mediatype", ",".join(m.lower() for m in mediatypes)])
    return " ".join(parts)
