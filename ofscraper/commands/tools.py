"""Offline tools runnable as ``ofscraper <tool>`` without normal startup.

Each loader uses a plain ``import`` inside its function so PyInstaller bundles
the tool modules without a hidden-imports list while keeping startup lazy.
"""

import sys


def _stash_sync():
    import ofscraper.commands.stash_sync as mod

    return mod.main


def _recover_collisions():
    import ofscraper.commands.recover_collisions as mod

    return mod.main


def _move_creator_files():
    import ofscraper.commands.move_creator_files as mod

    return mod.main


def _postgres_import():
    import ofscraper.commands.postgres_import as mod

    return mod.main


def _postgres_export():
    import ofscraper.commands.postgres_export as mod

    return mod.main


def _creator_names():
    import ofscraper.commands.creator_names as mod

    return mod.main


def _verify():
    import ofscraper.commands.verify as mod

    return mod.main


def _rename_to_format():
    import ofscraper.commands.rename_to_format as mod

    return mod.main


def _import_ofdl():
    import ofscraper.commands.import_ofdl as mod

    return mod.main


def _doctor():
    import ofscraper.commands.doctor as mod

    return mod.main


def _health():
    import ofscraper.commands.health as mod

    return mod.main


def _scan_ads():
    import ofscraper.commands.scan_ads as mod

    return mod.main


TOOLS = {
    "stash_sync": (
        _stash_sync,
        "Sync downloaded media metadata into Stash",
    ),
    "recover_collisions": (
        _recover_collisions,
        "Find recorded paths shared by different media and reset flags",
    ),
    "move_creator_files": (
        _move_creator_files,
        "Move a creator's downloaded files to another recorded username",
    ),
    "postgres_import": (
        _postgres_import,
        "Import per-creator user_data.db files into PostgreSQL",
    ),
    "postgres_export": (
        _postgres_export,
        "Export creators from PostgreSQL back to user_data.db files",
    ),
    "creator_names": (
        _creator_names,
        "List and record usernames each creator account has had",
    ),
    "verify": (
        _verify,
        "Check downloaded files against the database, offline",
    ),
    "rename_to_format": (
        _rename_to_format,
        "Rename a creator's downloaded files to the current file_format and dir_format",
    ),
    "import_ofdl": (
        _import_ofdl,
        "Import the download history of OF-DL, which has been discontinued",
    ),
    "doctor": (
        _doctor,
        "Check the setup (config, auth files, ffmpeg, keys, folders), offline",
    ),
    "health": (
        _health,
        "Check whether an unattended daemon is healthy from its status file",
    ),
    "scan_ads": (
        _scan_ads,
        "Scan an existing download library for visual promo ads and blurred previews",
    ),
}


# ``ofscraper db <name>``: the database tools by short name -> their TOOLS
# name. The TOOLS names keep working on their own.
DB_TOOLS = {
    "verify": "verify",
    "import-ofdl": "import_ofdl",
    "move": "move_creator_files",
    "rename": "rename_to_format",
    "recover-collisions": "recover_collisions",
    "creator-names": "creator_names",
    "postgres-import": "postgres_import",
    "postgres-export": "postgres_export",
    "stash-sync": "stash_sync",
    "scan-ads": "scan_ads",
}

SETUP_TOOLS = ("doctor", "health")


def run(name, argv, prog=None):
    """Run offline tool ``name`` with ``argv`` and return its exit code (or None).

    ``prog`` is the command as typed, for the tool's usage line.
    """
    loader, _summary = TOOLS[name]
    entry = loader()
    saved_argv = sys.argv
    sys.argv = [prog or f"ofscraper {name}", *argv]
    try:
        return entry(list(argv))
    finally:
        sys.argv = saved_argv


def typed_prog(default):
    """The command as typed, which run() puts in ``sys.argv[0]``
    (``ofscraper verify`` or ``ofscraper db verify``); ``default`` when the
    tool runs another way, such as ``python -m``."""
    return sys.argv[0] if sys.argv[0].startswith("ofscraper ") else default


def _rows(names):
    names = list(names)
    width = max(len(name) for name, _tool in names) + 2
    return [f"  {name:<{width}}{TOOLS[tool][1]}" for name, tool in names]


def db_help_section():
    """Return the tools section for ``ofscraper db --help``."""
    lines = ["\b", "Database tools (run as: ofscraper db <tool> [OPTIONS]):"]
    lines += _rows(DB_TOOLS.items())
    return "\n".join(lines)


def help_section():
    """Return the Offline tools section for ``ofscraper --help``."""
    lines = [db_help_section(), "", "\b", "Setup checks (run as: ofscraper <tool> [OPTIONS]):"]
    lines += _rows((name, name) for name in SETUP_TOOLS)
    lines += [
        "",
        "The old names (verify, import_ofdl, move_creator_files, ...) still work.",
    ]
    return "\n".join(lines)
