"""Pure-Python config metadata, validation, live path preview, and auth/profile helpers.

This module intentionally does NOT import ``textual`` so it remains
cold-import-safe and easy to unit-test directly.
"""

from __future__ import annotations

import contextlib
import copy
import functools
import json
import os
import pathlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ofscraper.tui.state import AUTH_ERR, AUTH_OK, AUTH_WARN

TAB_ORDER: tuple[tuple[str, str], ...] = (
    ("tab_general", "General"),
    ("tab_paths", "Paths & Per-Creator"),
    ("tab_downloads", "Downloads"),
    ("tab_livestreams", "Livestreams"),
    ("tab_logging", "Logging"),
    ("tab_scripts", "Scripts"),
    ("tab_advanced", "Advanced"),
    ("tab_auth", "Auth & Profiles"),
)

# 4-state mapping for advanced_options.remove_hash_match
HASH_MODE_CHOICES: tuple[str, ...] = ("null", "off", "false", "true")
HASH_MODE_LABELS: dict[str, str] = {
    "null": "Use environment default",
    "off": "Disabled (don't hash files)",
    "false": "Hash only (keep duplicates)",
    "true": "Hash and delete duplicates",
}


@dataclass(frozen=True, slots=True)
class SettingSpec:
    """Declarative specification for one editable ``config.json`` field."""

    key: str
    tab: str
    label: str
    kind: str  # "str" | "int" | "float" | "size" | "bool" | "choice" | "hash_mode" | "list"
    choices: tuple[str, ...] = ()
    env_vars: tuple[str, ...] = ()
    min_value: float | None = None
    nullable: bool = False
    help: str = ""

    @property
    def widget_id(self) -> str:
        safe = self.key.replace(".", "__").replace("-", "_")
        return f"se_fld_{safe}"


SETTING_SPECS: tuple[SettingSpec, ...] = (
    # --- General ---
    SettingSpec(
        key="main_profile",
        tab="tab_general",
        label="Default Profile",
        kind="str",
        env_vars=("OFSC_PROFILE_DEFAULT",),
        help="Default profile folder name.",
    ),
    SettingSpec(
        key="advanced_options.start_in_scrape",
        tab="tab_general",
        label="Start Directly in Scrape",
        kind="bool",
        help="Open Run Builder immediately on launch instead of the Home Workspace.",
    ),
    SettingSpec(
        key="metadata",
        tab="tab_general",
        label="Metadata Path Format",
        kind="str",
        env_vars=("OFSC_METADATA_DEFAULT",),
        help="Folder template for SQLite databases.",
    ),
    SettingSpec(
        key="discord",
        tab="tab_general",
        label="Discord Webhook URL",
        kind="str",
        env_vars=("OFSC_DISCORD_DEFAULT",),
        help="Optional webhook URL for log alerts.",
    ),
    SettingSpec(
        key="binary_options.ffmpeg",
        tab="tab_general",
        label="FFmpeg Path",
        kind="str",
        env_vars=("OFSC_FFMPEG_DEFAULT",),
        help="Path to ffmpeg executable (blank uses PATH).",
    ),
    SettingSpec(
        key="cdm_options.key-mode-default",
        tab="tab_general",
        label="DRM Key Mode",
        kind="choice",
        choices=("manual", "cdrm"),
        env_vars=("OFSC_KEY_DEFAULT",),
        help="Key mode for DRM content (manual recommended).",
    ),
    SettingSpec(
        key="cdm_options.private-key",
        tab="tab_general",
        label="CDM Private Key Path",
        kind="str",
        nullable=True,
        help="Path to Widevine private_key.pem.",
    ),
    SettingSpec(
        key="cdm_options.client-id",
        tab="tab_general",
        label="CDM Client ID Path",
        kind="str",
        nullable=True,
        help="Path to Widevine client_id.bin.",
    ),
    # --- Paths & Per-Creator ---
    SettingSpec(
        key="file_options.save_location",
        tab="tab_paths",
        label="Save Location",
        kind="str",
        env_vars=("OFSC_SAVE_PATH_DEFAULT",),
        help="Root folder for downloaded media.",
    ),
    SettingSpec(
        key="file_options.dir_format",
        tab="tab_paths",
        label="Directory Format",
        kind="str",
        env_vars=("OFSC_DIR_FORMAT_DEFAULT",),
        help="Subfolder template (e.g. {model_username}/{responsetype}/{mediatype}).",
    ),
    SettingSpec(
        key="file_options.file_format",
        tab="tab_paths",
        label="File Format",
        kind="str",
        env_vars=("OFSC_FILE_FORMAT_DEFAULT",),
        help="Filename template (e.g. {filename}.{ext}).",
    ),
    SettingSpec(
        key="file_options.date",
        tab="tab_paths",
        label="Date Format",
        kind="str",
        env_vars=("OFSC_DATE_DEFAULT",),
        help="Format token pattern for {date} placeholders (e.g. MM-DD-YYYY).",
    ),
    SettingSpec(
        key="file_options.textlength",
        tab="tab_paths",
        label="Text Length Limit",
        kind="int",
        min_value=0,
        env_vars=("OFSC_TEXTLENGTH_DEFAULT",),
        help="Max caption length in filenames (0 = no limit).",
    ),
    SettingSpec(
        key="file_options.space_replacer",
        tab="tab_paths",
        label="Space Replacer",
        kind="str",
        env_vars=("OFSC_SPACE_REPLACER_DEFAULT",),
        help="Character replacing spaces in filename text.",
    ),
    SettingSpec(
        key="file_options.text_type_default",
        tab="tab_paths",
        label="Text Limit Unit",
        kind="choice",
        choices=("letter", "word"),
        env_vars=("OFSC_TEXT_TYPE_DEFAULT",),
        help="Count caption length limit in letters or words.",
    ),
    SettingSpec(
        key="file_options.forbidden_characters",
        tab="tab_paths",
        label="Forbidden Characters",
        kind="choice",
        choices=("remove", "replace"),
        env_vars=("OFSC_FORBIDDEN_CHARACTERS_DEFAULT",),
        help="Remove or replace OS-forbidden filename characters.",
    ),
    SettingSpec(
        key="file_options.truncation_default",
        tab="tab_paths",
        label="Truncate Long Names",
        kind="bool",
        env_vars=("OFSC_TRUNCATION_DEFAULT",),
        help="Shorten filenames that exceed OS path limits.",
    ),
    SettingSpec(
        key="file_options.filename_collision",
        tab="tab_paths",
        label="Filename Collision",
        kind="choice",
        choices=("media_id", "overwrite"),
        env_vars=("OFSC_FILENAME_COLLISION_DEFAULT",),
        help="Keep both files (adds media ID) or replace the existing file.",
    ),
    # Response type folder names
    SettingSpec(key="responsetype.timeline", tab="tab_paths", label="Timeline", kind="str", env_vars=("OFSC_RESPONSE_TYPE_DEFAULT",), help=""),
    SettingSpec(key="responsetype.message", tab="tab_paths", label="Messages", kind="str", env_vars=("OFSC_RESPONSE_TYPE_DEFAULT",), help=""),
    SettingSpec(key="responsetype.archived", tab="tab_paths", label="Archived", kind="str", env_vars=("OFSC_RESPONSE_TYPE_DEFAULT",), help=""),
    SettingSpec(key="responsetype.paid", tab="tab_paths", label="Purchased", kind="str", env_vars=("OFSC_RESPONSE_TYPE_DEFAULT",), help=""),
    SettingSpec(key="responsetype.stories", tab="tab_paths", label="Stories", kind="str", env_vars=("OFSC_RESPONSE_TYPE_DEFAULT",), help=""),
    SettingSpec(key="responsetype.highlights", tab="tab_paths", label="Highlights", kind="str", env_vars=("OFSC_RESPONSE_TYPE_DEFAULT",), help=""),
    SettingSpec(key="responsetype.profile", tab="tab_paths", label="Profile", kind="str", env_vars=("OFSC_RESPONSE_TYPE_DEFAULT",), help=""),
    SettingSpec(key="responsetype.pinned", tab="tab_paths", label="Pinned", kind="str", env_vars=("OFSC_RESPONSE_TYPE_DEFAULT",), help=""),
    SettingSpec(key="responsetype.streams", tab="tab_paths", label="Streams", kind="str", env_vars=("OFSC_RESPONSE_TYPE_DEFAULT",), help=""),
    # --- Downloads ---
    SettingSpec(
        key="download_options.filter",
        tab="tab_downloads",
        label="Default Media Types",
        kind="list",
        env_vars=("OFSC_FILTER_DEFAULT",),
        help="Comma-separated media types (Images, Audios, Videos).",
    ),
    SettingSpec(
        key="download_options.auto_resume",
        tab="tab_downloads",
        label="Auto-Resume .part Files",
        kind="bool",
        env_vars=("OFSC_RESUME_DEFAULT",),
        help="Resume partial downloads automatically.",
    ),
    SettingSpec(
        key="download_options.nfo",
        tab="tab_downloads",
        label="Write .nfo Sidecars",
        kind="bool",
        env_vars=("OFSC_NFO",),
        help="Write Jellyfin/Kodi/Emby .nfo files next to videos.",
    ),
    SettingSpec(
        key="download_options.verify_all_integrity",
        tab="tab_downloads",
        label="Verify All Integrity",
        kind="bool",
        env_vars=("OFSC_VERIFY_ALL_INTEGRITY",),
        help="Check integrity of every downloaded file.",
    ),
    SettingSpec(
        key="download_options.photo_preview_fallback",
        tab="tab_downloads",
        label="Photo Preview Fallback",
        kind="bool",
        env_vars=("OFSC_PHOTO_PREVIEW_FALLBACK",),
        help="Fall back to preview URL when full photo fails.",
    ),
    SettingSpec(
        key="download_options.system_free_min",
        tab="tab_downloads",
        label="Min Free Disk Space",
        kind="size",
        env_vars=("OFSC_SYSTEM_FREEMIN_DEFAULT",),
        help="Minimum free disk space (e.g. 10GB, 500MB; 0 = off).",
    ),
    SettingSpec(
        key="download_options.max_post_count",
        tab="tab_downloads",
        label="Max Post Count",
        kind="int",
        min_value=0,
        env_vars=("OFSC_MAX_COUNT_DEFAULT",),
        help="Limit items per creator (0 = no limit).",
    ),
    SettingSpec(
        key="content_filter_options.block_ads",
        tab="tab_downloads",
        label="Block Ads",
        kind="bool",
        env_vars=("OFSC_BLOCKED_ADS_DEFAULT",),
        help="Skip promotional / ad posts by default.",
    ),
    SettingSpec(
        key="content_filter_options.block_sticker_ads",
        tab="tab_downloads",
        label="Block Sticker Ads (Images)",
        kind="bool",
        help="Scan free downloaded images for tilted white-pill @username promo stickers (uses optional tesseract OCR to keep self-watermarks).",
    ),
    SettingSpec(
        key="content_filter_options.block_blurred_previews",
        tab="tab_downloads",
        label="Block Blurred Previews (Images)",
        kind="bool",
        help="Skip heavily blurred free teaser preview images (ignores corner watermarks).",
    ),
    SettingSpec(
        key="content_filter_options.file_size_max",
        tab="tab_downloads",
        label="Max File Size",
        kind="size",
        env_vars=("OFSC_FILE_SIZE_MAX_DEFAULT",),
        help="Maximum file size (e.g. 500MB; 0 = no limit).",
    ),
    SettingSpec(
        key="content_filter_options.file_size_min",
        tab="tab_downloads",
        label="Min File Size",
        kind="size",
        env_vars=("OFSC_FILE_SIZE_MIN_DEFAULT",),
        help="Minimum file size (e.g. 1MB; 0 = no limit).",
    ),
    SettingSpec(
        key="content_filter_options.length_max",
        tab="tab_downloads",
        label="Max Video Length (sec)",
        kind="int",
        min_value=0,
        env_vars=("OFSC_MAX_LENGTH_DEFAULT",),
        help="Skip videos longer than this duration (0 = no limit).",
    ),
    SettingSpec(
        key="content_filter_options.length_min",
        tab="tab_downloads",
        label="Min Video Length (sec)",
        kind="int",
        min_value=0,
        env_vars=("OFSC_MIN_LENGTH_DEFAULT",),
        help="Skip videos shorter than this duration (0 = no limit).",
    ),
    SettingSpec(
        key="performance_options.download_sems",
        tab="tab_downloads",
        label="Concurrent Downloads",
        kind="int",
        min_value=1,
        env_vars=("OFSC_DOWNLOAD_SEM_DEFAULT",),
        help="Number of concurrent file downloads.",
    ),
    SettingSpec(
        key="performance_options.download_limit",
        tab="tab_downloads",
        label="Download Speed Limit",
        kind="size",
        env_vars=("OFSC_DOWNLOAD_LIMIT_DEFAULT",),
        help="Max download speed per second (e.g. 10MB; 0 = no limit).",
    ),
    # --- Livestreams ---
    SettingSpec(
        key="live_options.save_location",
        tab="tab_livestreams",
        label="Live Save Location",
        kind="str",
        help="Override root folder for livestream recordings (blank uses Save Location).",
    ),
    SettingSpec(
        key="live_options.dir_format",
        tab="tab_livestreams",
        label="Live Directory Format",
        kind="str",
        help="Subfolder template for livestreams.",
    ),
    SettingSpec(
        key="live_options.file_format",
        tab="tab_livestreams",
        label="Live File Format",
        kind="str",
        help="Filename template for livestreams (include {date} or {timestamp}).",
    ),
    SettingSpec(
        key="live_options.download_new",
        tab="tab_livestreams",
        label="Download New Creators",
        kind="list",
        help="Comma-separated creators to auto-download new posts while watching.",
    ),
    SettingSpec(
        key="live_options.mark_read",
        tab="tab_livestreams",
        label="Mark Chats Read",
        kind="list",
        help="Comma-separated creators whose chats are marked read while watching.",
    ),
    # --- Logging ---
    SettingSpec(
        key="advanced_options.rotate_logs",
        tab="tab_logging",
        label="Rotate Logs",
        kind="bool",
        env_vars=("OFSC_ROTATE_DEFAULT",),
        help="Rotate log files daily.",
    ),
    SettingSpec(
        key="advanced_options.logs_expire_time",
        tab="tab_logging",
        label="Log Retention (hours)",
        kind="float",
        min_value=0,
        help="Hours to keep old log files (supports decimals; 0 = keep forever).",
    ),
    SettingSpec(
        key="advanced_options.downloadbars",
        tab="tab_logging",
        label="Show Download Bars",
        kind="bool",
        env_vars=("OFSC_PROGRESS_DEFAULT",),
        help="Show per-file download progress bars.",
    ),
    # --- Scripts ---
    SettingSpec(key="script_options.after_action_script", tab="tab_scripts", label="After Action Script", kind="str", nullable=True, env_vars=("OFSC_AFTER_ACTION_SCRIPT_DEFAULT",), help="Script run after each creator action."),
    SettingSpec(key="script_options.post_script", tab="tab_scripts", label="Post Script", kind="str", nullable=True, env_vars=("OFSC_POST_SCRIPT_DEFAULT",), help="Script run after a scrape pass."),
    SettingSpec(key="script_options.alert_script", tab="tab_scripts", label="Alert Script", kind="str", nullable=True, env_vars=("OFSC_ALERT_SCRIPT_DEFAULT",), help="Script run on daemon alerts."),
    SettingSpec(key="script_options.naming_script", tab="tab_scripts", label="Naming Script", kind="str", nullable=True, env_vars=("OFSC_NAMING_SCRIPT_DEFAULT",), help="Custom file naming script."),
    SettingSpec(key="script_options.after_download_script", tab="tab_scripts", label="After Download Script", kind="str", nullable=True, env_vars=("OFSC_AFTER_DOWNLOAD_SCRIPT_DEFAULT",), help="Script run after each downloaded file."),
    SettingSpec(key="script_options.skip_download_script", tab="tab_scripts", label="Skip Download Script", kind="str", nullable=True, env_vars=("OFSC_SKIP_DOWNLOAD_SCRIPT_DEFAULT",), help="Script that decides whether to skip a media item."),
    # --- Advanced ---
    SettingSpec(
        key="advanced_options.dynamic-mode-default",
        tab="tab_advanced",
        label="Dynamic Rules Mode",
        kind="choice",
        choices=("digital", "digitalcriminals", "manual", "generic", "xagler", "rafa"),
        env_vars=("OFSC_DYNAMIC_RULE_DEFAULT",),
        help="Signing rule provider for OnlyFans requests.",
    ),
    SettingSpec(
        key="advanced_options.cache-mode",
        tab="tab_advanced",
        label="Cache Mode",
        kind="choice",
        choices=("sqlite", "json", "disabled", "api_disabled"),
        env_vars=("OFSC_CACHE_DEFAULT",),
        help="Local cache backend.",
    ),
    SettingSpec(
        key="advanced_options.ssl_verify",
        tab="tab_advanced",
        label="SSL Verification Mode",
        kind="choice",
        choices=("custom", "default", "false"),
        env_vars=("OFSC_SSL_VALIDATION_DEFAULT",),
        help="TLS verification mode (custom preserves TLS fingerprint).",
    ),
    SettingSpec(
        key="advanced_options.skip_unavailable_content",
        tab="tab_advanced",
        label="Skip Unavailable Content",
        kind="bool",
        env_vars=("OFSC_SKIP_UNAVAILABLE_DEFAULT",),
        help="Skip media items marked unavailable by the API.",
    ),
    SettingSpec(
        key="advanced_options.sanitize_text",
        tab="tab_advanced",
        label="Sanitize Text in DB",
        kind="bool",
        env_vars=("OFSC_SANITIZE_DB_DEFAULT",),
        help="Sanitize post/message text before storing in DB.",
    ),
    SettingSpec(
        key="advanced_options.temp_dir",
        tab="tab_advanced",
        label="Temporary Directory",
        kind="str",
        nullable=True,
        env_vars=("OFSC_TEMP_FOLDER_DEFAULT",),
        help="Optional directory for temporary .part / merge files.",
    ),
    SettingSpec(
        key="advanced_options.remove_hash_match",
        tab="tab_advanced",
        label="Hash / Duplicate Handling",
        kind="hash_mode",
        choices=HASH_MODE_CHOICES,
        env_vars=("OFSC_HASHED_DEFAULT",),
        help="Detect duplicate downloads by file hash.",
    ),
    SettingSpec(
        key="advanced_options.infinite_loop_action_mode",
        tab="tab_advanced",
        label="Return to Menu After Scrape",
        kind="bool",
        env_vars=("OFSC_INFINITE_LOOP_DEFAULT",),
        help="Prompt for another action after each scrape finishes.",
    ),
    SettingSpec(
        key="advanced_options.incremental_downloads",
        tab="tab_advanced",
        label="Incremental Downloads",
        kind="bool",
        env_vars=("OFSC_INCREMENTAL_DOWNLOADS_DEFAULT", "OFSC_ENABLE_AUTO_AFTER_DEFAULT"),
        help="Use incremental scans by default.",
    ),
    SettingSpec(
        key="advanced_options.default_user_list",
        tab="tab_advanced",
        label="Default User List",
        kind="list",
        env_vars=("OFSC_DEFAULT_USER_LIST",),
        help="Comma-separated creator list names to include by default.",
    ),
    SettingSpec(
        key="advanced_options.default_black_list",
        tab="tab_advanced",
        label="Default Black List",
        kind="list",
        env_vars=("OFSC_DEFAULT_BLACK_LIST",),
        help="Comma-separated creator list names to exclude by default.",
    ),
    SettingSpec(
        key="advanced_options.env_files",
        tab="tab_advanced",
        label="Environment Files",
        kind="list",
        help="Comma-separated .env file paths loaded before settings merge.",
    ),
)

SPECS_BY_KEY: dict[str, SettingSpec] = {spec.key: spec for spec in SETTING_SPECS}


# --- Nested dict helpers ---


def get_nested(config: Mapping[str, Any], dotted_key: str, default: Any = None) -> Any:
    """Read a dotted path such as ``file_options.save_location`` from ``config``."""
    cur: Any = config
    for part in dotted_key.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return default
        cur = cur[part]
    return cur


def set_nested(config: dict[str, Any], dotted_key: str, value: Any) -> None:
    """Write ``value`` at ``dotted_key`` inside ``config``, creating sections as needed."""
    parts = dotted_key.split(".")
    cur = config
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def active_env_override(
    spec: SettingSpec,
    env: Mapping[str, str] | None = None,
) -> tuple[str, str] | None:
    """Return ``(env_var_name, value)`` if an ``OFSC_*`` env var overrides ``spec``."""
    source = os.environ if env is None else env
    for var in spec.env_vars:
        val = source.get(var)
        if val is not None and str(val).strip() != "":
            return var, str(val)
    return None


def filter_specs(query: str) -> list[SettingSpec]:
    """Return all :class:`SettingSpec` entries matching ``query`` (case-insensitive)."""
    needle = query.strip().lower()
    if not needle:
        return list(SETTING_SPECS)
    return [
        spec
        for spec in SETTING_SPECS
        if needle in spec.label.lower()
        or needle in spec.key.lower()
        or needle in spec.help.lower()
    ]


def _encode_hash_mode(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    low = str(value).strip().lower()
    if low in HASH_MODE_CHOICES:
        return low
    return "null"


def _decode_hash_mode(raw: Any) -> tuple[Any, str | None]:
    if raw is None:
        return None, None
    if isinstance(raw, bool):
        return raw, None
    low = str(raw).strip().lower()
    if low in {"null", "none", ""}:
        return None, None
    if low == "off":
        return "off", None
    if low == "false":
        return False, None
    if low == "true":
        return True, None
    return None, "Hash / Duplicate Handling must be null, off, false, or true."


def validate_setting_value(
    spec: SettingSpec,
    raw: Any,
    *,
    previous_value: Any = "__unset__",
) -> tuple[Any, str | None]:
    """Validate and coerce ``raw`` for ``spec``. Returns ``(value, error_or_None)``."""
    if spec.kind == "bool":
        return bool(raw), None

    if spec.kind == "hash_mode":
        return _decode_hash_mode(raw)

    if spec.kind == "int":
        text = str(raw).strip()
        if text == "":
            default_int = int(spec.min_value) if spec.min_value not in (None, 0) else 0
            return default_int, None
        try:
            num = int(text)
        except ValueError:
            return None, f"{spec.label} must be a whole number."
        if spec.min_value is not None and num < spec.min_value:
            return None, f"{spec.label} must be at least {int(spec.min_value)}."
        return num, None

    if spec.kind == "float":
        text = str(raw).strip()
        if text == "":
            return 0, None
        try:
            num_f = float(text)
        except ValueError:
            return None, f"{spec.label} must be a number."
        if spec.min_value is not None and num_f < spec.min_value:
            return None, f"{spec.label} must be at least {spec.min_value}."
        return int(num_f) if num_f.is_integer() else num_f, None

    if spec.kind == "size":
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            if raw < 0:
                return None, f"{spec.label} cannot be negative."
            return int(raw), None
        text = str(raw).strip()
        if text == "" or text == "0":
            return 0, None
        try:
            if text.isdigit():
                return int(text), None
            from humanfriendly import InvalidSize, parse_size

            parsed_bytes = parse_size(text)
            if parsed_bytes < 0:
                return None, f"{spec.label} cannot be negative."
            # Preserve the user's human-readable string (e.g. "10GB", "500MB")
            return text, None
        except InvalidSize:
            return None, f"{spec.label} must be a size (e.g. 0, 500MB, 10GB)."

    if spec.kind == "choice":
        text = str(raw).strip()
        if text not in spec.choices:
            return None, f"{spec.label} must be one of: {', '.join(spec.choices)}."
        return text, None

    if spec.kind == "list":
        if isinstance(raw, list):
            return [str(x).strip() for x in raw if str(x).strip()], None
        text = str(raw).strip()
        if not text:
            return [], None
        return [part.strip() for part in text.split(",") if part.strip()], None

    # kind == "str"
    if raw is None and spec.nullable:
        return None, None
    text = str(raw)
    if spec.nullable and text.strip() == "":
        if previous_value is None or previous_value == "__unset__":
            return None, None
    if spec.key == "file_options.space_replacer":
        import ofscraper.utils.config.naming_check as naming_check

        if not naming_check.space_replacer_ok(text):
            return None, "Space Replacer contains forbidden path characters."
    if spec.key == "main_profile" and not text.strip():
        return None, "Default Profile cannot be empty."
    return text, None


def format_setting_for_input(spec: SettingSpec, value: Any) -> Any:
    """Convert a persisted config value into the type expected by its widget."""
    if spec.kind == "bool":
        return bool(value)
    if spec.kind == "hash_mode":
        return _encode_hash_mode(value)
    if spec.kind == "choice":
        text = str(value).strip().lower() if value is not None else ""
        if text in spec.choices:
            return text
        if str(value) in spec.choices:
            return str(value)
        return spec.choices[0] if spec.choices else ""
    if spec.kind == "list":
        if isinstance(value, (list, tuple)):
            return ", ".join(str(x) for x in value if str(x).strip())
        return "" if value is None else str(value)
    if value is None:
        return ""
    return str(value)


def hydrate_config_values(raw_config: Mapping[str, Any]) -> dict[str, Any]:
    """Hydrate all settings via ``schema.get_current_config_schema`` under built-in defaults.

    Supports legacy top-level keys (such as ``dir_format``) while ensuring
    ``OFSC_*`` environment variables never leak into persisted widget values,
    and preserves human-readable size strings (e.g. ``"10GB"``) from ``raw_config``.
    """
    import ofscraper.utils.config.schema as schema
    import ofscraper.utils.of_env.of_env as of_env

    raw_copy = copy.deepcopy(dict(raw_config))
    with of_env.builtin_defaults():
        hydrated = schema.get_current_config_schema(config=raw_copy)

    # Preserve human-readable size strings ("10GB", "500MB") and float values from raw_config
    for spec in SETTING_SPECS:
        if spec.kind in {"size", "float"}:
            raw_val = get_nested(raw_copy, spec.key, default="__missing__")
            if raw_val != "__missing__" and raw_val is not None:
                set_nested(hydrated, spec.key, raw_val)
    return hydrated


def load_raw_config() -> dict[str, Any]:
    """Read the persisted ``config.json`` without applying ``OFSC_*`` env overrides."""
    import ofscraper.utils.config.file as config_file

    return copy.deepcopy(config_file.open_config())


def builtin_default_config() -> dict[str, Any]:
    """Return the built-in default config schema, guaranteed free of ``OFSC_*`` env vars."""
    import ofscraper.utils.config.schema as schema
    import ofscraper.utils.of_env.of_env as of_env

    with of_env.builtin_defaults():
        return schema.get_current_config_schema(config=False)


def _schema_paths(config: Mapping[str, Any]) -> set[str]:
    """Every top-level key and "section.key" path of a config.json schema."""
    paths: set[str] = set()
    for key, value in config.items():
        paths.add(key)
        if isinstance(value, Mapping):
            paths.update(f"{key}.{sub}" for sub in value)
    return paths


@functools.lru_cache(maxsize=1)
def _older_key_table() -> dict[str, tuple[str, ...]]:
    """setting key -> the older config.json paths its getters also read.

    Each config getter is run on a config with none of its keys, recording
    every path it looks up (data._recording_reads, as auto_update_config
    does). The paths a getter reads besides the setting's own, which aren't
    current keys of any setting, are older names of that setting.
    """
    import ofscraper.utils.config.data as data
    import ofscraper.utils.paths.common as common_paths

    readers: list[Any] = [
        fn
        for fn in vars(data).values()
        if callable(fn) and getattr(fn, "__qualname__", "") == "config_reader.<locals>.inner"
    ]
    readers += [data.cache_mode_helper, functools.partial(common_paths.get_save_location, raw=True)]
    current = _schema_paths(builtin_default_config())
    # not empty: some getters return their default for an empty config
    probe = {"__settings_editor_probe__": None}
    table: dict[str, set[str]] = {}
    for reader in readers:
        with data._recording_reads() as reads:
            with contextlib.suppress(TypeError, ValueError):
                reader(config=probe)
        older = reads - current
        for key in reads & SPECS_BY_KEY.keys():
            table.setdefault(key, set()).update(older)
    return {key: tuple(sorted(paths)) for key, paths in table.items()}


def older_config_keys(key: str) -> tuple[str, ...]:
    """The older names the runtime still reads for setting ``key``, some of
    them before the current one (e.g. a top-level ``dir_format``)."""
    return _older_key_table().get(key, ())


def _drop_path(config: dict[str, Any], path: str) -> None:
    section, _, key = path.rpartition(".")
    holder = config.get(section) if section else config
    if isinstance(holder, dict):
        holder.pop(key, None)


def apply_draft_to_config(
    base_config: Mapping[str, Any],
    draft_values: Mapping[str, Any],
    *,
    dirty_keys: Iterable[str] | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate and merge ``draft_values`` onto a copy of ``base_config``.

    When ``dirty_keys`` is provided, ONLY those keys are validated and written so
    untouched settings (including legacy values, size strings, ``null``s, ``presets``,
    ``creator_options``, ``type_options``, and ``database_url``) are never mutated.
    A written key's older names are removed, as the getters could read one of
    them instead of the new value.
    """
    updated = copy.deepcopy(dict(base_config))
    errors: dict[str, str] = {}
    keys_to_apply = (
        list(dirty_keys) if dirty_keys is not None else list(draft_values.keys())
    )
    for key in keys_to_apply:
        if key not in draft_values:
            continue
        spec = SPECS_BY_KEY.get(key)
        if spec is None:
            continue
        prev = get_nested(updated, key, default="__unset__")
        parsed, err = validate_setting_value(spec, draft_values[key], previous_value=prev)
        if err is not None:
            errors[key] = err
        else:
            set_nested(updated, key, parsed)
            for path in older_config_keys(key):
                _drop_path(updated, path)
    return updated, errors


def save_raw_config(updated_config: Mapping[str, Any]) -> None:
    """Persist ``updated_config`` atomically and refresh runtime settings."""
    import ofscraper.utils.config.file as config_file
    import ofscraper.utils.settings as settings

    config_file.write_config(dict(updated_config))
    settings.update_settings()


# --- Live Path Preview ---


def render_path_preview(
    *,
    save_location: str,
    dir_format: str,
    file_format: str,
    date_format: str = "MM-DD-YYYY",
    forbidden_characters: str = "remove",
    space_replacer: str = " ",
    creator_options: Mapping[str, Any] | None = None,
    sample_creator: str = "a_creator",
) -> tuple[str, str | None]:
    """Render an example download path from live template inputs.

    Returns ``(preview_path, error_or_None)``. Never raises on malformed format
    strings so it can be called on every keystroke.
    """
    import arrow

    import ofscraper.utils.paths.names as names

    eff_save = save_location or str(pathlib.Path.home() / "Data/ofscraper")
    eff_dir = dir_format or "{model_username}/{responsetype}/{mediatype}"
    eff_file = file_format or "{filename}.{ext}"

    if isinstance(creator_options, Mapping):
        creator_cfg = creator_options.get(sample_creator)
        if isinstance(creator_cfg, Mapping):
            if creator_cfg.get("save_location"):
                eff_save = str(creator_cfg["save_location"])
            if creator_cfg.get("dir_format"):
                eff_dir = str(creator_cfg["dir_format"])
            if creator_cfg.get("file_format"):
                eff_file = str(creator_cfg["file_format"])

    try:
        sample_date = arrow.get("2026-03-15T14:30:00+00:00").format(
            date_format or "MM-DD-YYYY"
        )
    except (ValueError, TypeError):
        sample_date = "03-15-2026"

    sample_text = "Behind the scenes: clip?"
    if space_replacer != " ":
        sample_text = sample_text.replace(" ", space_replacer)

    forbidden_mode = str(forbidden_characters or "remove").strip().lower()

    def _clean(segment: str) -> str:
        if forbidden_mode == "replace":
            return names.WINDOWS_FORBIDDEN.sub(
                lambda m: "".join(names.LOOK_ALIKES.get(c, "") for c in m[0]),
                segment,
            )
        return names.WINDOWS_FORBIDDEN.sub("", segment)

    variables: dict[str, str] = {
        "profile": "main_profile",
        "site_name": "OnlyFans",
        "sitename": "OnlyFans",
        "save_location": eff_save,
        "savelocation": eff_save,
        "my_id": "99999",
        "myid": "99999",
        "my_username": "me",
        "myusername": "me",
        "root": eff_save,
        "user_name": sample_creator,
        "username": sample_creator,
        "model_username": sample_creator,
        "modelusername": sample_creator,
        "model_id": "12345",
        "modelid": "12345",
        "post_id": "987654",
        "postid": "987654",
        "media_id": "456789",
        "mediaid": "456789",
        "first_letter": (sample_creator[:1] or "a").lower(),
        "firstletter": (sample_creator[:1] or "a").lower(),
        "media_type": "Videos",
        "mediatype": "Videos",
        "response_type": "Posts",
        "responsetype": "Posts",
        "value": "Paid",
        "label": "Favorites",
        "download_type": "normal",
        "downloadtype": "normal",
        "quality": "source",
        "date": sample_date,
        "year": "2026",
        "month": "03",
        "day": "15",
        "file_name": "clip_01",
        "filename": "clip_01",
        "original_filename": "clip_01",
        "only_file_name": "clip_01",
        "only_filename": "clip_01",
        "text": sample_text,
        "ext": "mp4",
    }

    try:
        rendered_dir = eff_dir.format(**variables)
        rendered_file = eff_file.format(**variables)
    except (KeyError, ValueError, IndexError) as exc:
        return "", f"Template error: {exc}"

    clean_dir_parts = [
        _clean(part)
        for part in rendered_dir.replace("\\", "/").split("/")
        if part.strip()
    ]
    clean_file = _clean(rendered_file)
    base = pathlib.PurePosixPath(eff_save.replace("\\", "/"))
    full = base.joinpath(*clean_dir_parts, clean_file)
    return str(full), None


# --- Auth & Profiles summary ---


def mask_secret(value: Any) -> str:
    """Return a redacted representation of a credential value."""
    text = "" if value is None else str(value).strip()
    if not text:
        return "(not set)"
    if len(text) <= 8:
        return "****"
    return f"{text[:4]}...{text[-4:]}"


@dataclass(frozen=True, slots=True)
class AuthSummary:
    """Masked snapshot of the active profile's auth file and site."""

    site: str
    site_key: str
    profile: str
    default_profile: str
    profiles: tuple[str, ...]
    auth_file: str
    present: bool
    status_label: str
    auth_level: str
    masked_fields: tuple[tuple[str, str], ...]


def collect_auth_summary() -> AuthSummary:
    """Collect active site, profile list, and masked auth status without prompting."""
    import ofscraper.sites as sites
    import ofscraper.utils.paths.common as common_paths
    import ofscraper.utils.profiles.data as profile_data

    site_key = sites.current_site()
    site_label = sites.site_name(site_key)
    active_prof = profile_data.get_active_profile()
    default_prof = profile_data.get_current_config_profile()
    all_profiles = tuple(profile_data.get_profile_names() or [active_prof])

    fansly = site_key == sites.FANSLY
    if fansly:
        import ofscraper.sites.fansly.auth as fansly_auth

        auth_path = pathlib.Path(fansly_auth.auth_path())
        expected_keys = ("authorization_token", "user_agent")
    else:
        auth_path = pathlib.Path(common_paths.get_auth_file())
        expected_keys = ("sess", "auth_id", "user_agent", "x-bc")

    if not auth_path.is_file():
        return AuthSummary(
            site=site_label,
            site_key=site_key,
            profile=active_prof,
            default_profile=default_prof,
            profiles=all_profiles,
            auth_file=str(auth_path),
            present=False,
            status_label="Missing",
            auth_level=AUTH_WARN,
            masked_fields=tuple((k, "(not set)") for k in expected_keys),
        )

    try:
        raw = json.loads(auth_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("auth file is not a JSON object")
        if fansly:
            # the same reading as the Fansly client: older key names, "Bearer"
            raw = fansly_auth.normalize(raw)
        elif isinstance(raw.get("auth"), dict):
            # older OnlyFans files hold the values under "auth"
            raw = raw["auth"]
    except (OSError, ValueError):
        return AuthSummary(
            site=site_label,
            site_key=site_key,
            profile=active_prof,
            default_profile=default_prof,
            profiles=all_profiles,
            auth_file=str(auth_path),
            present=True,
            status_label="Invalid JSON",
            auth_level=AUTH_ERR,
            masked_fields=tuple((k, "(unreadable)") for k in expected_keys),
        )

    masked: list[tuple[str, str]] = []
    missing = 0
    for key in expected_keys:
        val = raw.get(key)
        if not val or not str(val).strip():
            missing += 1
            masked.append((key, "(not set)"))
        elif key == "auth_id":
            masked.append((key, str(val).strip()))
        else:
            masked.append((key, mask_secret(val)))

    if missing == 0 and fansly and fansly_auth.problems(raw):
        # set, but not values the Fansly client accepts (a placeholder, a
        # short token): starting a run would stop to ask for them
        status_label, level = "Needs updating", AUTH_WARN
    elif missing == 0:
        status_label, level = "Configured", AUTH_OK
    elif missing < len(expected_keys):
        status_label, level = "Incomplete", AUTH_WARN
    else:
        status_label, level = "Empty", AUTH_WARN

    return AuthSummary(
        site=site_label,
        site_key=site_key,
        profile=active_prof,
        default_profile=default_prof,
        profiles=all_profiles,
        auth_file=str(auth_path),
        present=True,
        status_label=status_label,
        auth_level=level,
        masked_fields=tuple(masked),
    )


def auth_ready(summary: AuthSummary) -> bool:
    """Whether a run can start without asking for auth: every value is set.
    Anything less would make the run open the console auth prompts while the
    TUI owns the terminal."""
    return summary.present and summary.status_label == "Configured"


def run_connection_test(*, online: bool = True) -> list[dict[str, str]]:
    """Run ``doctor.run(online=online)`` and return its structured check results."""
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
    return list(report.results)
