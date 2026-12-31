"""Pure-Python state, CLI command builder, filtering, and preset helpers for the Run Builder TUI.

This module intentionally does NOT import ``textual`` so it remains
cold-import-safe and easy to unit- and property-test directly.
"""

from __future__ import annotations

import shlex
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

MODE_CHOICES: tuple[str, ...] = ("scrape", "metadata", "check")
ACTION_CHOICES: tuple[str, ...] = ("download", "like", "unlike")
METADATA_MODE_CHOICES: tuple[str, ...] = ("update", "complete", "check")
CHECK_AREA_CHOICES: tuple[str, ...] = ("posts", "messages", "stories", "paid")
CHECK_AREA_TO_COMMAND: dict[str, str] = {
    "posts": "post_check",
    "messages": "msg_check",
    "stories": "story_check",
    "paid": "paid_check",
}

AREA_CHOICES: tuple[str, ...] = (
    "Timeline",
    "Messages",
    "Purchased",
    "Stories",
    "Highlights",
    "Pinned",
    "Archived",
    "Streams",
    "Labels",
)

LIKEABLE_AREAS: frozenset[str] = frozenset(
    {"Timeline", "Pinned", "Archived", "Streams", "Labels"}
)

MEDIATYPE_CHOICES: tuple[str, ...] = ("Images", "Videos", "Audios")
RESTRICTED_CHOICES: tuple[str, ...] = ("any", "skip", "only")

_AREA_BY_LOWER: dict[str, str] = {area.lower(): area for area in AREA_CHOICES}
_AREA_BY_LOWER["paid"] = "Purchased"
_MEDIATYPE_BY_LOWER: dict[str, str] = {mt.lower(): mt for mt in MEDIATYPE_CHOICES}

_SESSION_PRESERVE_ATTRS: tuple[str, ...] = (
    "config",
    "profile",
    "site",
    "no_rich",
    "no_live_screen",
    "output_level",
    "log",
    "discord_level",
    "env_files",
)


@dataclass(frozen=True, slots=True)
class CreatorRow:
    """Display-ready creator record for the Run Builder creator table."""

    username: str
    active: bool = True
    price: float = 0.0
    renewal: bool = False
    restricted: bool = False
    lists: tuple[str, ...] = ()
    model_id: int | str | None = None

    @property
    def status_label(self) -> str:
        return "Active" if self.active else "Expired"

    @property
    def price_label(self) -> str:
        if self.price <= 0:
            return "Free"
        return f"${self.price:.2f}"

    @property
    def renewal_label(self) -> str:
        return "On" if self.renewal else "Off"

    @property
    def restricted_label(self) -> str:
        return "Yes" if self.restricted else "No"

    @property
    def lists_label(self) -> str:
        return ", ".join(self.lists)


def serialize_creator_rows(rows: Sequence[CreatorRow]) -> list[dict[str, Any]]:
    """Serialize :class:`CreatorRow` items to JSON-friendly dicts for disk caching."""
    return [
        {
            "username": r.username,
            "active": r.active,
            "price": r.price,
            "renewal": r.renewal,
            "restricted": r.restricted,
            "lists": list(r.lists),
            "model_id": r.model_id,
        }
        for r in rows
    ]


def deserialize_creator_rows(data: Any) -> list[CreatorRow]:
    """Reconstruct :class:`CreatorRow` items from cached dicts, skipping malformed entries."""
    if not isinstance(data, list):
        return []
    out: list[CreatorRow] = []
    for item in data:
        if not isinstance(item, Mapping):
            continue
        username = item.get("username")
        if not isinstance(username, str) or not username:
            continue
        raw_lists = item.get("lists")
        lists_tuple = (
            tuple(str(x) for x in raw_lists)
            if isinstance(raw_lists, (list, tuple))
            else ()
        )
        try:
            price = float(item.get("price", 0.0) or 0.0)
        except (TypeError, ValueError):
            price = 0.0
        out.append(
            CreatorRow(
                username=username,
                active=bool(item.get("active", True)),
                price=price,
                renewal=bool(item.get("renewal", False)),
                restricted=bool(item.get("restricted", False)),
                lists=lists_tuple,
                model_id=item.get("model_id"),
            )
        )
    return out


def creator_row_from_model(
    model: Any,
    *,
    lists: Iterable[str] = (),
) -> CreatorRow:
    """Convert an OF-Scraper ``Model`` instance into a :class:`CreatorRow`."""
    raw_price = getattr(model, "final_current_price", None)
    try:
        price = float(raw_price) if raw_price is not None else 0.0
    except (TypeError, ValueError):
        price = 0.0

    raw_lists = list(lists)
    if not raw_lists:
        model_dict = getattr(model, "model", None)
        if isinstance(model_dict, Mapping):
            maybe_lists = model_dict.get("lists") or model_dict.get("list_names") or ()
            if isinstance(maybe_lists, (list, tuple, set)):
                for item in maybe_lists:
                    if isinstance(item, Mapping) and item.get("name"):
                        raw_lists.append(str(item["name"]))
                    elif isinstance(item, str) and item.strip():
                        raw_lists.append(item.strip())

    return CreatorRow(
        username=str(getattr(model, "name", "")),
        active=bool(getattr(model, "active", False)),
        price=price,
        renewal=bool(getattr(model, "renewed", None)),
        restricted=bool(getattr(model, "isRestricted", False)),
        lists=tuple(dict.fromkeys(raw_lists)),
        model_id=getattr(model, "id", None),
    )


@dataclass(frozen=True, slots=True)
class CreatorFilterState:
    """Client-side search, quick-filter, and sort state for the creator table."""

    query: str = ""
    active_only: bool = False
    free_only: bool = False
    paid_only: bool = False
    renew_only: bool = False
    restricted_mode: str = "any"
    sort_by: str = "username"
    sort_desc: bool = False


def filter_and_sort_creators(
    creators: Sequence[CreatorRow],
    state: CreatorFilterState,
) -> list[CreatorRow]:
    """Filter and sort ``creators`` according to ``state`` without mutating input."""
    needle = state.query.strip().lower()
    result: list[CreatorRow] = []

    for row in creators:
        if state.active_only and not row.active:
            continue
        if state.free_only and not state.paid_only and row.price > 0:
            continue
        if state.paid_only and not state.free_only and row.price <= 0:
            continue
        if state.renew_only and not row.renewal:
            continue
        if state.restricted_mode == "skip" and row.restricted:
            continue
        if state.restricted_mode == "only" and not row.restricted:
            continue
        if needle:
            haystack = f"{row.username} {' '.join(row.lists)}".lower()
            if needle not in haystack:
                continue
        result.append(row)

    key_fn = _sort_key_for(state.sort_by)
    result.sort(key=key_fn, reverse=state.sort_desc)
    return result


def _sort_key_for(column: str):
    if column == "status":
        return lambda r: (not r.active, r.username.lower())
    if column == "price":
        return lambda r: (r.price, r.username.lower())
    if column == "renewal":
        return lambda r: (not r.renewal, r.username.lower())
    if column == "restricted":
        return lambda r: (not r.restricted, r.username.lower())
    if column == "lists":
        return lambda r: (r.lists_label.lower(), r.username.lower())
    return lambda r: r.username.lower()


# the After date of a full rescan: older than any post, as --redownload uses
FULL_RESCAN_AFTER = "2000-01-01"


@dataclass(frozen=True, slots=True)
class RunConfig:
    """Explicit configuration built in the Run Builder TUI."""

    mode: Literal["scrape", "metadata", "check"] = "scrape"
    actions: tuple[str, ...] = ("download",)
    areas: tuple[str, ...] = ("Timeline",)
    usernames: tuple[str, ...] = ()
    mediatypes: tuple[str, ...] = MEDIATYPE_CHOICES
    scrape_paid: bool = False
    metadata_mode: str = "update"
    check_area: str = "posts"
    block_ads: bool = False
    nfo: bool = False
    allow_dupes: bool = False
    force_all: bool = False
    self_media_only: bool = False
    dry_run: bool = False
    after: str = ""
    before: str = ""
    restricted: str = "any"


def parse_date_input(raw: str):
    """Parse an ``--after`` / ``--before`` date string using OF-Scraper's ArrowType."""
    text = raw.strip()
    if not text:
        return None
    from ofscraper.utils.args.types.arrow import ArrowType

    return ArrowType()._parse(text)


def validate_run_config(config: RunConfig, *, is_fansly: bool = False) -> list[str]:
    """Return a list of human-readable validation errors (empty when valid)."""
    errors: list[str] = []
    if config.mode not in MODE_CHOICES:
        errors.append(f"Invalid mode: {config.mode}.")
        return errors

    if config.mode == "check":
        if is_fansly:
            errors.append("Check mode is only available on OnlyFans.")
        if config.check_area not in CHECK_AREA_CHOICES:
            errors.append(f"Invalid check area: {config.check_area}.")
        if not config.usernames:
            errors.append("Select at least one creator.")
        return errors

    if config.mode == "metadata":
        if config.metadata_mode not in METADATA_MODE_CHOICES:
            errors.append(f"Invalid metadata mode: {config.metadata_mode}.")
        if not config.areas and not config.scrape_paid:
            errors.append("Select at least one content area.")
        if not config.usernames and not config.scrape_paid:
            errors.append("Select at least one creator.")
    else:
        # mode == "scrape"
        actions = [a.lower() for a in config.actions]
        if not actions and not config.scrape_paid:
            errors.append("Select at least one action or All Paid.")
        if "like" in actions and "unlike" in actions:
            errors.append("Like and Unlike cannot be combined.")
        if any(a not in ACTION_CHOICES for a in actions):
            errors.append("Unsupported action selected.")
        if actions and not config.areas:
            errors.append("Select at least one content area.")
        elif ("like" in actions or "unlike" in actions) and not (
            set(config.areas) & LIKEABLE_AREAS
        ):
            errors.append(
                "Like/Unlike requires at least one timeline area "
                "(Timeline, Pinned, Archived, Streams, or Labels)."
            )
        if actions and not config.usernames:
            errors.append("Select at least one creator.")
        if config.dry_run and "download" not in actions:
            errors.append("Dry Run requires the Download action.")

    after_val = None
    before_val = None
    if config.after.strip():
        try:
            after_val = parse_date_input(config.after)
        except ValueError:
            errors.append(f"Invalid After date: {config.after}.")
    if config.before.strip():
        try:
            before_val = parse_date_input(config.before)
        except ValueError:
            errors.append(f"Invalid Before date: {config.before}.")
    if after_val is not None and before_val is not None and after_val > before_val:
        errors.append("After date cannot be later than Before date.")

    if config.restricted not in RESTRICTED_CHOICES:
        errors.append(f"Invalid restricted filter: {config.restricted}.")
    return errors


def run_config_to_preset(config: RunConfig) -> dict[str, Any]:
    """Serialize a ``scrape`` :class:`RunConfig` to the ``config.json["presets"]`` schema.

    Raises :class:`ValueError` for non-scrape modes (``metadata`` / ``check``) because
    ``ofscraper run <preset>`` applies presets to main scrape options only.
    """
    if config.mode != "scrape":
        raise ValueError("Presets apply to Scrape mode only.")
    preset: dict[str, Any] = {}
    actions = [a.lower() for a in config.actions if a.lower() in ACTION_CHOICES]
    if actions:
        preset["actions"] = actions
    if config.scrape_paid:
        preset["scrape_paid"] = True
    if config.areas:
        preset["posts"] = list(config.areas)
    if config.usernames:
        preset["usernames"] = list(config.usernames)
    if config.mediatypes and set(config.mediatypes) != set(MEDIATYPE_CHOICES):
        preset["mediatypes"] = list(config.mediatypes)
    if config.block_ads:
        preset["block_ads"] = True
    if config.nfo:
        preset["nfo"] = True
    if config.allow_dupes:
        preset["allow_dupe_downloads"] = True
    if config.force_all:
        preset["force_all"] = True
    if config.self_media_only:
        preset["self_media_only"] = True
    if config.dry_run:
        preset["dry_run"] = True
    if config.after.strip():
        preset["after"] = config.after.strip()
    if config.before.strip():
        preset["before"] = config.before.strip()
    if config.restricted in {"skip", "only"}:
        preset["restricted"] = config.restricted
    return preset


def build_cli_argv(config: RunConfig) -> list[str]:
    """Build the exact ``argv`` tokens (without leading ``ofscraper``) for ``config``."""
    if config.mode == "check":
        argv = ["check", config.check_area]
        if config.usernames:
            argv.extend(["-u", ",".join(config.usernames)])
        return argv

    if config.mode == "metadata":
        argv = ["metadata", "--metadata", config.metadata_mode]
        if config.scrape_paid:
            argv.append("--scrape-paid")
        if config.areas:
            argv.extend(["--posts", ",".join(area.lower() for area in config.areas)])
        if config.usernames:
            argv.extend(["-u", ",".join(config.usernames)])
        if config.mediatypes and set(config.mediatypes) != set(MEDIATYPE_CHOICES):
            argv.extend(
                ["--mediatype", ",".join(mt.lower() for mt in config.mediatypes)]
            )
        if config.after.strip():
            argv.extend(["--after", config.after.strip()])
        if config.before.strip():
            argv.extend(["--before", config.before.strip()])
        if config.force_all:
            argv.append("--force-all")
        return argv

    # mode == "scrape": reuse commands/run.py preset_argv so CLI preview and presets never drift
    import ofscraper.commands.run as run_cmd

    return run_cmd.preset_argv("run_builder", run_config_to_preset(config))


def build_cli_command(config: RunConfig) -> str:
    """Build the shell-ready ``ofscraper ...`` CLI command preview for ``config``."""
    argv = build_cli_argv(config)
    if not argv:
        return "ofscraper"
    return "ofscraper " + " ".join(shlex.quote(tok) for tok in argv)


def apply_run_config_to_args(args: Any, config: RunConfig) -> Any:
    """Parse ``config`` through Click's real parser onto a fresh ``AutoDotDict``.

    Preserves session-level flags from ``args`` (such as ``config``, ``profile``,
    ``site``, ``no_rich``) while guaranteeing that Click callbacks (including
    ``before_callback`` / ``before_original``, area callbacks, and range ``fills``)
    execute identically to the CLI.
    """
    from ofscraper.utils.args.main import AutoDotDict
    from ofscraper.utils.args.parse.commands.main import program

    argv = build_cli_argv(config)
    parsed, command = program.main(argv, standalone_mode=False, prog_name="OF-Scraper")
    new_args = AutoDotDict(parsed, command=command)

    for attr in _SESSION_PRESERVE_ATTRS:
        if hasattr(args, attr):
            val = getattr(args, attr)
            if val not in (None, False, "", []):
                setattr(new_args, attr, val)

    if config.mode in {"scrape", "metadata"}:
        areas_set = set(config.areas)
        actions = [a.lower() for a in config.actions]
        if config.mode == "metadata" or "download" in actions:
            new_args.download_area = set(areas_set)
        else:
            new_args.download_area = set()
        if config.mode == "scrape" and ("like" in actions or "unlike" in actions):
            new_args.like_area = areas_set & LIKEABLE_AREAS
        else:
            new_args.like_area = set()

    return new_args


def _as_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, Iterable):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def run_config_from_preset(preset: Mapping[str, Any]) -> RunConfig:
    """Hydrate a :class:`RunConfig` from a ``config.json["presets"][name]`` dict."""
    raw_actions = _as_str_list(preset.get("actions") or preset.get("action"))
    actions = tuple(a.lower() for a in raw_actions if a.lower() in ACTION_CHOICES)
    scrape_paid = bool(preset.get("scrape_paid") or preset.get("scrape-paid"))
    if not actions and not scrape_paid:
        actions = ("download",)

    raw_areas = _as_str_list(
        preset.get("posts")
        or preset.get("post")
        or preset.get("download_area")
        or preset.get("download-area")
    )
    areas_list: list[str] = []
    for item in raw_areas:
        canonical = _AREA_BY_LOWER.get(item.lower())
        if canonical and canonical not in areas_list:
            areas_list.append(canonical)
    areas = tuple(areas_list) if areas_list else (("Timeline",) if actions else ())

    raw_users = _as_str_list(
        preset.get("usernames") or preset.get("username") or preset.get("u")
    )

    raw_mt = _as_str_list(
        preset.get("mediatypes")
        or preset.get("mediatype")
        or preset.get("media_types")
        or preset.get("media-types")
    )
    mt_list: list[str] = []
    for item in raw_mt:
        canonical = _MEDIATYPE_BY_LOWER.get(item.lower())
        if canonical and canonical not in mt_list:
            mt_list.append(canonical)
    mediatypes = tuple(mt_list) if mt_list else MEDIATYPE_CHOICES

    # a --date MIN..MAX range fills after and before, as ofscraper run reads it
    after = str(preset.get("after") or "").strip()
    before = str(preset.get("before") or "").strip()
    date_low, sep, date_high = str(preset.get("date") or "").partition("..")
    if sep:
        after = after or date_low.strip()
        before = before or date_high.strip()
    restricted_raw = str(preset.get("restricted") or "any").strip().lower()
    restricted = restricted_raw if restricted_raw in RESTRICTED_CHOICES else "any"

    return RunConfig(
        mode="scrape",
        actions=actions,
        areas=areas,
        usernames=tuple(raw_users),
        mediatypes=mediatypes,
        scrape_paid=scrape_paid,
        block_ads=bool(preset.get("block_ads") or preset.get("block-ads")),
        nfo=bool(preset.get("nfo")),
        allow_dupes=bool(
            preset.get("allow_dupe_downloads")
            or preset.get("allow_dupes")
            or preset.get("allow-dupes")
        ),
        force_all=bool(
            preset.get("force_all")
            or preset.get("force-all")
            or preset.get("dupe")
            or preset.get("dupe_all")
            or preset.get("dupe-all")
        ),
        self_media_only=bool(
            preset.get("self_media_only") or preset.get("self-media-only")
        ),
        dry_run=bool(preset.get("dry_run") or preset.get("dry-run")),
        after=after,
        before=before,
        restricted=restricted,
    )


def load_presets() -> dict[str, dict[str, Any]]:
    """Read the ``presets`` mapping from ``config.json`` without mutating config."""
    import ofscraper.utils.config.file as config_file

    cfg = config_file.open_config()
    raw = cfg.get("presets") if isinstance(cfg, Mapping) else None
    if not isinstance(raw, Mapping):
        return {}
    return {
        str(name): dict(value)
        for name, value in raw.items()
        if isinstance(value, Mapping)
    }


def save_preset(name: str, config: RunConfig) -> None:
    """Persist ``config`` under ``config.json["presets"][name]`` atomically."""
    import ofscraper.commands.run as run_cmd
    import ofscraper.utils.config.file as config_file

    clean_name = name.strip()
    if not clean_name:
        raise ValueError("Preset name cannot be empty.")
    preset_dict = run_config_to_preset(config)
    # Validate against the real preset runner before writing to config.json
    run_cmd.preset_argv(clean_name, preset_dict)
    cfg = dict(config_file.open_config())
    existing = cfg.get("presets")
    presets = dict(existing) if isinstance(existing, Mapping) else {}
    presets[clean_name] = preset_dict
    cfg["presets"] = presets
    config_file.write_config(cfg)
