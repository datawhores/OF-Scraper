"""Property-based and stateful invariant tests for core bug-hotspot subsystems:
model/media filters, path placeholders & truncation, session backoff & CDN URL
classification, and SQLite library verification apply/undo round-trips."""

import asyncio
import copy
import itertools
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import arrow
import click
import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

import ofscraper.__main__  # noqa: F401  (import order: avoids circular import)
import ofscraper.classes.of.posts as posts_mod
import ofscraper.classes.placeholder as placeholder
import ofscraper.commands.verify as verify_cmd
import ofscraper.filters.media.filters as media_filters
import ofscraper.filters.models.flags as flag_filters
import ofscraper.filters.models.price as price_filters
import ofscraper.filters.models.sort as model_sort
import ofscraper.managers.sessionmanager.sessionmanager as sm
import ofscraper.utils.settings as app_settings
from ofscraper.db.operations_.media import mediaCreate
from ofscraper.db.operations_.posts import postCreate
from ofscraper.utils.args.main import AutoDotDict

FAST_SETTINGS = settings(
    max_examples=45,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)


def _with_settings(monkeypatch, **overrides):
    base = AutoDotDict(copy.deepcopy(dict(app_settings.get_settings())))
    for k in (
        "promo",
        "all_promo",
        "last_seen",
        "restricted",
        "free_trial",
        "current_price",
        "renewal_price",
        "regular_price",
        "promo_price",
        "promo_price_min",
        "promo_price_max",
        "regular_price_min",
        "regular_price_max",
        "renewal_price_min",
        "renewal_price_max",
        "current_price_min",
        "current_price_max",
        "filter",
        "neg_filter",
        "length_min",
        "length_max",
        "max_post_count",
        "mediasort",
        "media_desc",
        "sort",
        "desc",
    ):
        base[k] = None
    base.update(overrides)
    monkeypatch.setattr(app_settings, "get_settings", lambda *a, **k: base)
    return base


# =====================================================================
# 1. Model Price, Tri-State Flag, and Sort Invariants
# =====================================================================

_price_val = st.sampled_from([0, 0.0, 3.5, 5, 9.99, 25, 50.0])
_opt_regular_price = st.one_of(st.none(), _price_val)

_model_strategy = st.builds(
    lambda idx, cur, ren, reg, pro, claim, all_p, seen, rest, exp, sub: SimpleNamespace(
        id=idx,
        name=f"creator_{idx}",
        final_current_price=cur,
        final_renewal_price=ren,
        final_regular_price=reg,
        final_promo_price=pro,
        lowest_promo_claim=claim,
        lowest_promo_all=all_p,
        last_seen=seen,
        isRestricted=rest,
        final_last_seen=seen or 0,
        final_expired=exp,
        final_subscribed=sub,
    ),
    idx=st.integers(min_value=1, max_value=10_000),
    cur=_price_val,
    ren=_price_val,
    reg=_opt_regular_price,
    pro=_price_val,
    claim=st.one_of(st.none(), _price_val),
    all_p=st.one_of(st.none(), _price_val),
    seen=st.one_of(st.none(), st.integers(min_value=0, max_value=2_000_000_000)),
    rest=st.sampled_from([None, False, True, 0, 1]),
    exp=st.integers(min_value=0, max_value=2_000_000_000),
    sub=st.integers(min_value=0, max_value=2_000_000_000),
)

_unique_models = st.lists(
    _model_strategy, min_size=0, max_size=25, unique_by=lambda m: m.id
)


@FAST_SETTINGS
@given(
    models=_unique_models,
    flag=st.sampled_from(["promo", "all_promo", "last_seen", "restricted", "free_trial"]),
)
def test_model_tristate_flags_partition_cleanly(monkeypatch, models, flag):
    _with_settings(monkeypatch, **{flag: True})
    yes_ids = [m.id for m in flag_filters.promoFilterHelper(list(models))]

    _with_settings(monkeypatch, **{flag: False})
    no_ids = [m.id for m in flag_filters.promoFilterHelper(list(models))]

    _with_settings(monkeypatch, **{flag: None})
    unset_ids = [m.id for m in flag_filters.promoFilterHelper(list(models))]

    all_ids = [m.id for m in models]
    assert unset_ids == all_ids
    assert set(yes_ids).isdisjoint(no_ids)
    assert sorted(yes_ids + no_ids) == sorted(all_ids)


@FAST_SETTINGS
@given(
    models=_unique_models,
    field=st.sampled_from(["current_price", "renewal_price", "regular_price", "promo_price"]),
    lo=st.floats(min_value=0.0, max_value=30.0, allow_nan=False, allow_infinity=False),
    delta=st.floats(min_value=0.0, max_value=30.0, allow_nan=False, allow_infinity=False),
)
def test_model_price_bounds_zero_and_monotonicity(monkeypatch, models, field, lo, delta):
    attr = f"final_{field}"

    # Paid vs free must strictly partition all models (None regular_price == 0)
    _with_settings(monkeypatch, **{field: "paid"})
    paid_ids = {m.id for m in price_filters.pricePaidFreeFilterHelper(list(models))}
    _with_settings(monkeypatch, **{field: "free"})
    free_ids = {m.id for m in price_filters.pricePaidFreeFilterHelper(list(models))}
    assert paid_ids.isdisjoint(free_ids)
    assert paid_ids | free_ids == {m.id for m in models}

    # A max bound of 0 must be active and match free_ids exactly (#913)
    _with_settings(monkeypatch, **{f"{field}_max": 0})
    zero_max_ids = {m.id for m in price_filters.pricePaidFreeFilterHelper(list(models))}
    assert zero_max_ids == free_ids
    assert all(((getattr(m, attr) or 0) == 0) for m in models if m.id in zero_max_ids)

    # Tightening bounds cannot add models
    hi = lo + delta
    _with_settings(monkeypatch, **{f"{field}_min": lo, f"{field}_max": hi + 10.0})
    wider = {m.id for m in price_filters.pricePaidFreeFilterHelper(list(models))}
    _with_settings(monkeypatch, **{f"{field}_min": lo + 0.5 * delta, f"{field}_max": hi})
    narrower = {m.id for m in price_filters.pricePaidFreeFilterHelper(list(models))}
    assert narrower <= wider


@FAST_SETTINGS
@given(
    models=_unique_models,
    sort_key=st.sampled_from([*model_sort.SORT_ATTRS, "unknown-fallback"]),
    desc=st.booleans(),
)
def test_model_sorting_handles_missing_regular_price_and_preserves_elements(
    monkeypatch, models, sort_key, desc
):
    _with_settings(monkeypatch, sort=sort_key, desc=desc)
    ranked = model_sort.sort_models_helper(list(models))
    assert sorted(m.id for m in ranked) == sorted(m.id for m in models)


# =====================================================================
# 2. Media Deduplication, Text/Length/Count Filters, and Sort Invariants
# =====================================================================


@FAST_SETTINGS
@given(
    items=st.lists(
        st.tuples(
            st.integers(min_value=1, max_value=6),  # media_id (collisions encouraged)
            st.integers(min_value=10, max_value=14),  # post_id
            st.booleans(),  # canview
            st.one_of(st.none(), st.sampled_from(["2024-01-01", "2024-06-01", "2025-01-01"])),
        ),
        min_size=1,
        max_size=25,
    ),
    allow_dupes=st.booleans(),
)
def test_dupefiltermedia_prefers_viewable_regardless_of_order(
    monkeypatch, items, allow_dupes
):
    monkeypatch.setattr(app_settings, "allow_dupes", lambda: allow_dupes)

    def _build(seq):
        return [
            SimpleNamespace(
                id=mid,
                post_id=pid,
                canview=viewable,
                count=idx,
                post=SimpleNamespace(date=dt),
            )
            for idx, (mid, pid, viewable, dt) in enumerate(seq)
        ]

    forward = media_filters.dupefiltermedia(_build(items))
    backward = media_filters.dupefiltermedia(_build(list(reversed(items))))

    key_fn = (lambda x: (x.id, x.post_id)) if allow_dupes else (lambda x: x.id)
    assert {key_fn(x) for x in forward} == {key_fn(x) for x in backward}

    # Any key that had at least one viewable candidate must resolve to canview=True
    any_viewable = {}
    for mid, pid, viewable, _ in items:
        k = (mid, pid) if allow_dupes else mid
        any_viewable[k] = any_viewable.get(k, False) or viewable

    for chosen in forward:
        assert chosen.canview is any_viewable[key_fn(chosen)]


@FAST_SETTINGS
@given(
    texts=st.lists(st.one_of(st.none(), st.text(max_size=60)), min_size=0, max_size=20),
    needle=st.text(min_size=1, max_size=8),
    cap=st.integers(min_value=-2, max_value=10),
)
def test_media_text_filter_partition_sort_and_count_cap(
    monkeypatch, texts, needle, cap
):
    pattern = re.escape(needle)
    entries = [
        SimpleNamespace(
            id=i,
            count=i,
            text=t,
            filename=f"f_{i}",
            mediatype="Videos" if i % 2 == 0 else "Images",
            duration=None if i % 3 == 0 else float(i * 5),
            post=SimpleNamespace(date=None if i % 4 == 0 else f"2024-01-{1 + (i % 20):02d}"),
        )
        for i, t in enumerate(texts, start=1)
    ]

    _with_settings(monkeypatch, filter=[pattern], neg_filter=None)
    pos_ids = {x.id for x in media_filters.post_text_filter(entries)}

    _with_settings(monkeypatch, filter=None, neg_filter=[pattern])
    neg_ids = {x.id for x in media_filters.post_neg_text_filter(entries)}

    assert pos_ids.isdisjoint(neg_ids)
    assert pos_ids | neg_ids == {x.id for x in entries}

    # Sorting on missing text must never raise TypeError (#1110)
    _with_settings(monkeypatch, mediasort="text", media_desc=False)
    sorted_entries = media_filters.final_media_sort(list(entries))
    assert len(sorted_entries) == len(entries)

    # Zero length bounds leave every item intact
    options_zero = SimpleNamespace(length_min=0, length_max=0)
    assert media_filters.media_length_filter(entries, options=options_zero) == entries

    # ele_count_filter respects <= 0 as unbounded and > 0 as exact cap
    _with_settings(monkeypatch, max_post_count=cap)
    capped = media_filters.ele_count_filter(entries)
    expected_len = len(entries) if cap <= 0 else min(cap, len(entries))
    assert len(capped) == expected_len


# =====================================================================
# 3. Placeholders, Format-String Safety, Path Confinement & .part Suffix
# =====================================================================

_NASTY_TOKENS = list("abcXYZ0129 _-.{}/\\:%#[]\n\t") + [
    "é",
    "e\u0301",
    "🔥",
    "👩\u200d💻",
    "..",
    "CON",
    "NUL",
]
_NASTY_TEXT = st.lists(
    st.sampled_from(_NASTY_TOKENS),
    min_size=0,
    max_size=45,
).map("".join)


@FAST_SETTINGS
@given(caption=_NASTY_TEXT, truncate=st.booleans())
def test_placeholders_confine_paths_preserve_extensions_and_keep_part_ids(
    monkeypatch, tmp_path, caption, truncate
):
    save_root = tmp_path / "library"
    temp_root = tmp_path / "temp"
    save_root.mkdir(exist_ok=True)
    temp_root.mkdir(exist_ok=True)

    quiet = SimpleNamespace(
        trace=lambda *a, **k: None,
        debug=lambda *a, **k: None,
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
    )
    monkeypatch.setattr(placeholder, "log", quiet)
    monkeypatch.setattr(placeholder.me, "parse_user", lambda: ("1", "me"))
    monkeypatch.setattr(placeholder.me, "get_id", lambda: 1)
    monkeypatch.setattr(placeholder.profile_data, "get_active_profile", lambda: "main_profile")
    monkeypatch.setattr(placeholder.common_paths, "get_config_home", lambda: tmp_path / "cfg")
    monkeypatch.setattr(
        placeholder.common_paths, "get_save_location", lambda *a, **k: str(save_root)
    )
    monkeypatch.setattr(placeholder.config_wrapper, "current_config", lambda: {})
    monkeypatch.setattr(
        placeholder.manager,
        "Manager",
        SimpleNamespace(current_model_manager=SimpleNamespace(get_model=lambda _u: None)),
    )

    async def _no_script(*a, **k):
        return None

    monkeypatch.setattr(placeholder, "naming_script", _no_script)
    monkeypatch.setattr(placeholder.data, "get_date", lambda *a, **k: "YYYY-MM-DD")
    monkeypatch.setattr(
        placeholder.data, "get_dirformat", lambda *a, **k: "{model_username}/{responsetype}"
    )
    monkeypatch.setattr(
        placeholder.data, "get_fileformat", lambda *a, **k: "{text}_{media_id}.{ext}"
    )
    monkeypatch.setattr(placeholder.data, "get_TempDir", lambda *a, **k: str(temp_root))
    _with_settings(monkeypatch, trunicate=truncate, text_length=0, space_replacer=" ")

    raw = {
        "id": 88,
        "text": caption,
        "price": 0,
        "isOpened": True,
        "responseType": "post",
        "postedAt": "2026-10-31T12:00:00+00:00",
        "media": [
            {
                "id": 777,
                "type": "photo",
                "canView": True,
                "files": {"full": {"url": "https://cdn2.onlyfans.com/files/pic.jpg"}},
            }
        ],
    }
    post_obj = posts_mod.Post(raw, 1, "a_creator", "timeline")
    media_obj = post_obj.all_media[0]

    ph = asyncio.run(placeholder.Placeholders(media_obj, "jpg").init())
    out_path = Path(ph.trunicated_filepath)
    assert out_path.suffix == ".jpg"
    assert out_path.resolve().is_relative_to(save_root.resolve())

    th_name = asyncio.run(placeholder.Textholders(post_obj, "txt").createfilename())
    assert th_name.endswith(".txt")

    suffix = f"_{media_obj.id}_{media_obj.post_id}.part"
    temp_ph = asyncio.run(
        placeholder.tempFilePlaceholder(media_obj, ("x" * 260) + suffix).init()
    )
    assert temp_ph.tempfilepath.name.endswith(suffix)
    assert temp_ph.tempfilepath.resolve().is_relative_to(temp_root.resolve())


# =====================================================================
# 4. SessionSleep Backoff / Clock-Jump & Signed-CDN URL Security
# =====================================================================


@FAST_SETTINGS
@given(
    events=st.lists(
        st.tuples(
            st.sampled_from(["error", "do_sleep"]),
            st.integers(min_value=-7200, max_value=7200),  # includes backward clock jumps!
        ),
        min_size=1,
        max_size=30,
    )
)
def test_session_sleep_stays_bounded_across_clock_jumps(monkeypatch, events):
    now = arrow.get("2026-06-01T12:00:00+00:00")
    slept = []
    monkeypatch.setattr(sm.arrow, "now", lambda *a, **k: now)
    monkeypatch.setattr(sm, "_sleep", slept.append)

    sleeper = sm.SessionSleep(
        sleep=2.0,
        min_sleep=1,
        difmin=5,
        max_sleep=32.0,
        decay_threshold=10.0,
        decay_factor=2.0,
        increase_factor=2.0,
        error_name="429",
    )

    for action, delta_seconds in events:
        now = now.shift(seconds=delta_seconds)
        if action == "error":
            sleeper.toomany_req()
        else:
            sleeper.do_sleep(pace=True)
        if sleeper.sleep is not None:
            assert 1.0 <= sleeper.sleep <= 32.0
    assert all(0 < s <= 32.0 for s in slept)


@FAST_SETTINGS
@given(
    host=st.sampled_from(
        [
            "cdn2.onlyfans.com",
            "cdn.onlyfans.com",
            "onlyfans.com",
            "api2.onlyfans.com",
            "cdn2.onlyfans.com.attacker.invalid",
            "evilonlyfans.com",
        ]
    ),
    keys=st.sets(
        st.sampled_from(["Policy", "Signature", "Key-Pair-Id", "Expires", "token"]),
        max_size=5,
    ),
    status=st.sampled_from([401, 403, 404, 429, 500]),
    via_cookie=st.booleans(),
)
def test_signed_cdn_forbidden_matches_only_true_cdn_403_with_all_three_keys(
    host, keys, status, via_cookie
):
    required = {"Policy", "Signature", "Key-Pair-Id"}
    is_real_cdn = host in {"cdn2.onlyfans.com", "cdn.onlyfans.com"}
    has_all_keys = required.issubset(keys)

    if via_cookie:
        url = f"https://{host}/files/a/b/video.mp4"
        cookie_val = "; ".join(f"CloudFront-{k}=v" for k in sorted(keys))
        headers = CIMultiDict([("Cookie", cookie_val)]) if cookie_val else CIMultiDict()
    else:
        query = "&".join(f"{k}=v" for k in sorted(keys))
        url = f"https://{host}/files/a/b/video.mp4" + (f"?{query}" if query else "")
        headers = CIMultiDict()

    info = aiohttp.RequestInfo(URL(url), "GET", CIMultiDictProxy(headers), URL(url))
    err = aiohttp.ClientResponseError(info, (), status=status)

    expected = is_real_cdn and has_all_keys and status == 403
    assert sm.is_signed_cdn_forbidden(err) is expected


# =====================================================================
# 5. Stateful SQLite `ofscraper verify` Apply / Double-Undo State Machine
# =====================================================================


def _build_verify_machine(tmp_root: Path):
    run_counter = itertools.count(1)

    class VerifyLibraryMachine(RuleBasedStateMachine):
        def __init__(self):
            super().__init__()
            self.case_dir = tmp_root / f"run_{next(run_counter)}"
            self.db = self.case_dir / ".data" / "5" / "user_data.db"
            self.lib = self.case_dir / "lib"
            self.next_id = 1
            self.items = {}  # media_id -> dict

        @initialize()
        def init_db(self):
            self.db.parent.mkdir(parents=True, exist_ok=True)
            self.lib.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute(mediaCreate)
                conn.execute(postCreate)

        @rule(
            area=st.sampled_from(["Timeline", "Messages", "Stories"]),
            post_deleted=st.booleans(),
            payload=st.binary(min_size=1, max_size=32),
        )
        def add_downloaded_file(self, area, post_deleted, payload):
            mid = self.next_id
            pid = 1000 + mid
            self.next_id += 1
            fname = f"media_{mid}.jpg"
            (self.lib / fname).write_bytes(payload)
            with closing(sqlite3.connect(self.db)) as conn, conn:
                if area != "Stories":
                    conn.execute(
                        "INSERT INTO posts (post_id, text, model_id, is_deleted) VALUES (?, '', 5, ?)",
                        (pid, int(post_deleted)),
                    )
                conn.execute(
                    "INSERT INTO medias (media_id, post_id, directory, filename, size, api_type,"
                    " media_type, downloaded, model_id, unlocked, skip_permanent)"
                    " VALUES (?,?,?,?,?,?,'Images',1,5,1,0)",
                    (mid, pid, str(self.lib), fname, len(payload), area),
                )
            self.items[mid] = {
                "filename": fname,
                "orig_bytes": payload,
                "recoverable": area != "Stories" and not post_deleted,
                "state": "ok",
            }

        @rule()
        def corrupt_to_empty(self):
            candidates = [
                m for m, info in self.items.items() if info["state"] == "ok" and info["recoverable"]
            ]
            if not candidates:
                return
            mid = candidates[0]
            (self.lib / self.items[mid]["filename"]).write_bytes(b"")
            self.items[mid]["state"] = "empty"

        @rule()
        def remove_file_from_disk(self):
            candidates = [m for m, info in self.items.items() if info["state"] == "ok"]
            if not candidates:
                return
            mid = candidates[-1]
            (self.lib / self.items[mid]["filename"]).unlink(missing_ok=True)
            self.items[mid]["state"] = "missing"

        @invariant()
        def preview_never_mutates_disk_or_db(self):
            if not self.db.exists():
                return
            before_files = {
                p.name: p.read_bytes() for p in sorted(self.lib.iterdir()) if p.is_file()
            }
            with closing(sqlite3.connect(self.db)) as conn:
                before_rows = conn.execute(
                    "SELECT media_id, downloaded, filename FROM medias ORDER BY media_id"
                ).fetchall()
            report = verify_cmd.verify([self.db])
            assert report["applied"] is False
            after_files = {
                p.name: p.read_bytes() for p in sorted(self.lib.iterdir()) if p.is_file()
            }
            with closing(sqlite3.connect(self.db)) as conn:
                after_rows = conn.execute(
                    "SELECT media_id, downloaded, filename FROM medias ORDER BY media_id"
                ).fetchall()
            assert after_files == before_files
            assert after_rows == before_rows

        @rule()
        def apply_then_double_undo_restores_exact_state(self):
            if not self.items:
                return
            before_files = {
                p.name: p.read_bytes() for p in sorted(self.lib.iterdir()) if p.is_file()
            }
            with closing(sqlite3.connect(self.db)) as conn:
                before_rows = conn.execute(
                    "SELECT media_id, downloaded, skip_permanent FROM medias ORDER BY media_id"
                ).fetchall()

            applied = verify_cmd.verify([self.db], apply=True, allow_missing=True)
            creator = applied["creators"][0]
            undo_path = creator.get("undo_file")

            # Non-recoverable items (expired Stories / deleted posts) stay downloaded=1
            with closing(sqlite3.connect(self.db)) as conn:
                dl_map = dict(
                    conn.execute("SELECT media_id, downloaded FROM medias").fetchall()
                )
            for mid, info in self.items.items():
                if not info["recoverable"]:
                    assert dl_map[mid] == 1

            if undo_path:
                # First undo restores exact pre-apply filesystem and DB state
                first = verify_cmd.undo(undo_path, apply=True)
                assert first["rows_to_restore"] >= 1
                # Second undo is strictly idempotent
                second = verify_cmd.undo(undo_path, apply=True)
                assert second["rows_to_restore"] == 0
                assert second["files_to_rename_back"] == 0
                Path(undo_path).unlink(missing_ok=True)

            after_files = {
                p.name: p.read_bytes() for p in sorted(self.lib.iterdir()) if p.is_file()
            }
            with closing(sqlite3.connect(self.db)) as conn:
                after_rows = conn.execute(
                    "SELECT media_id, downloaded, skip_permanent FROM medias ORDER BY media_id"
                ).fetchall()
            assert after_files == before_files
            assert after_rows == before_rows

    return VerifyLibraryMachine


# --size, --length and --date MIN..MAX set the same values as the -min/-max
# (or --after/--before) options, with either end left out.


def _cli(args):
    from ofscraper.utils.args.parse.commands.main import program

    params, _ = program.main(args=args, standalone_mode=False, prog_name="OF-Scraper")
    return params


_SIZES = st.builds(
    "{}{}".format, st.integers(0, 10**9), st.sampled_from(["", "b", "kb", "MB", "gb"])
)
_DATES = st.dates(min_value=arrow.get("2000-01-01").date(), max_value=arrow.get("2035-12-31").date()).map(
    lambda d: d.isoformat()
)
_RANGES = [
    ("--size", "--size-min", "--size-max", ("size_min", "size_max"), _SIZES),
    ("--length", "--length-min", "--length-max", ("length_min", "length_max"), st.integers(0, 10**6).map(str)),
    ("--date", "--after", "--before", ("after", "before", "before_original"), _DATES),
]


def _range_case(i):
    flag, low_flag, high_flag, names, values = _RANGES[i]
    return st.tuples(
        st.just(flag), st.just(low_flag), st.just(high_flag), st.just(names),
        st.none() | values, st.none() | values,
    ).filter(lambda t: t[4] is not None or t[5] is not None)


@FAST_SETTINGS
@given(case=st.sampled_from(range(len(_RANGES))).flatmap(_range_case))
@example(case=("--size", "--size-min", "--size-max", ("size_min", "size_max"), "5", "0"))
@example(case=("--length", "--length-min", "--length-max", ("length_min", "length_max"), "30", "0"))
def test_range_parses_like_the_min_and_max_options(case):
    flag, low_flag, high_flag, names, low, high = case
    old = []
    if low is not None:
        old += [low_flag, low]
    if high is not None:
        old += [high_flag, high]
    old = _cli(old)
    value = f"{low or ''}..{high or ''}"
    # 0 is no limit as the top of a size or length range (--size 10mb..0)
    no_limit = flag != "--date" and high is not None and old[names[1]] == 0
    if low is not None and high is not None and old[names[0]] > old[names[1]] and not no_limit:
        # a range whose ends are the wrong way round is refused; the old
        # options still take them
        with pytest.raises(click.BadParameter, match=f"{re.escape(low)} is .* {re.escape(high)}"):
            _cli([flag, value])
        return
    new = _cli([flag, value])
    for name in names:
        if name == "before" and high is None:
            # with no end date, --before is a few days from now: just later
            assert new[name] > arrow.now() and old[name] > arrow.now()
        elif name in ("before", "before_original") and high is not None:
            # a bare date as the last end of --date takes in that whole day;
            # --before itself still means its first moment
            assert new[name] == old[name].ceil("day"), name
        else:
            assert new[name] == old[name], name


@pytest.mark.parametrize(
    ("value", "post", "kept"),
    [
        # a post during the only day of the range
        ("2026-01-15..2026-01-15", "2026-01-15T10:00:00+00:00", True),
        ("2026-01-01..2026-01-31", "2026-01-31T23:00:00+00:00", True),
        ("01/01/2026..01/31/2026", "2026-01-31T23:00:00+00:00", True),
        ("2026/01/01..2026/01/31", "2026-01-31T23:00:00+00:00", True),
        ("2026.01.01..2026.01.31", "2026-01-31T23:00:00+00:00", True),
        ("20260101..20260131", "2026-01-31T23:00:00+00:00", True),
        ("2026-01-15T18:00..2026-01-15", "2026-01-15T20:00:00+00:00", True),
        ("2026-01-01..2026-01-31", "2026-02-01T00:00:00+00:00", False),
        # a time given is used as it is
        ("2026-01-01..2026-01-31T12:00", "2026-01-31T13:00:00+00:00", False),
    ],
)
def test_the_last_day_of_a_date_range_is_taken_in_whole(value, post, kept):
    params = _cli(["--date", value])
    post = arrow.get(post)
    assert (params["after"] <= post <= params["before"]) is kept


def test_before_on_its_own_still_ends_at_the_start_of_its_day():
    params = _cli(["--before", "2026-01-31"])
    assert params["before"] == arrow.get("2026-01-31")


@pytest.mark.parametrize("flag, value, message", [
    ("--size", "2GB..1GB", "2GB is bigger than 1GB"),
    ("--length", "90..30", "90 is bigger than 30"),
    ("--date", "2024-02-01..2024-01-01", "2024-02-01 is later than 2024-01-01"),
])
def test_range_with_its_ends_reversed_is_a_usage_error(flag, value, message):
    with pytest.raises(click.BadParameter, match=message):
        _cli([flag, value])
    low, high = value.split("..")
    _cli([flag, f"{low}..{low}"])  # equal ends are fine


@FAST_SETTINGS
@given(
    flag=st.sampled_from(["--size", "--length", "--date"]),
    value=st.text("0123456789.kmbg", max_size=12).filter(lambda v: v.count("..") != 1)
    | st.just(".."),
)
def test_range_without_one_separator_or_any_end_is_rejected(flag, value):
    with pytest.raises(click.UsageError):
        _cli([flag, value])


@pytest.mark.parametrize("args", [
    ["--size", "1..2", "--size-min", "1"],
    ["--size-max", "2", "--size", "1..2"],
    ["--length", "..9", "--length-max", "9"],
    ["--before", "2024-01-01", "--date", "2023-01-01.."],
    ["--date", "2023-01-01..", "--after", "2023-01-01"],
])
def test_range_with_its_min_or_max_option_is_a_usage_error(args):
    with pytest.raises(click.UsageError, match="can't be used with"):
        _cli(args)


def test_every_command_with_the_min_max_options_takes_the_range():
    from ofscraper.utils.args.main import main as commands

    pairs = {"size_min": "size", "length_min": "length", "after": "date"}
    for cmd in [commands.program, *commands.program.commands.values()]:
        names = {p.name for p in cmd.params}
        for old, new in pairs.items():
            if old in names:
                assert new in names, (cmd.name, new)


def test_every_range_option_names_the_two_params_it_fills():
    # presets read `fills` so a range on the command line replaces a
    # preset's min/max and the other way round
    from ofscraper.utils.args.main import main as commands

    seen = 0
    for cmd in [commands.program, *commands.program.commands.values()]:
        names = {p.name for p in cmd.params}
        for param in cmd.params:
            if param.name in ("size", "length", "date"):
                seen += 1
                assert len(param.fills) == 2 and set(param.fills) <= names, (cmd.name, param.name)
                assert param.name not in param.fills
    assert seen
    by_name = {p.name: p.fills for p in commands.program.params if hasattr(p, "fills")}
    assert by_name == {
        "size": ("size_min", "size_max"),
        "length": ("length_min", "length_max"),
        "date": ("after", "before"),
    }


def test_verify_apply_and_undo_state_machine(tmp_path):
    from hypothesis.stateful import run_state_machine_as_test

    machine_cls = _build_verify_machine(tmp_path)
    run_state_machine_as_test(
        machine_cls,
        settings=settings(max_examples=30, stateful_step_count=14, deadline=None),
    )


# ----------------------------------------------------------------------
# --set section.key=value: the value is read as the setting's type
# ----------------------------------------------------------------------

_SET_KNOWN = {"s.flag": False, "s.count": 0, "s.ratio": 0.5, "s.names": [], "s.text": ""}


@FAST_SETTINGS
@given(
    flag=st.booleans(),
    count=st.integers(min_value=-(10**12), max_value=10**12),
    ratio=st.floats(allow_nan=False, allow_infinity=False),
    names=st.lists(st.text(st.characters(blacklist_characters=",", blacklist_categories=("Cs",))).map(str.strip).filter(bool), max_size=6),
    text=st.text(st.characters(blacklist_categories=("Cs",))),
)
def test_set_values_round_trip_through_their_type(flag, count, ratio, names, text):
    import ofscraper.utils.config.overrides as overrides

    def read(path, raw):
        return overrides.parse(f"{path}={raw}", _SET_KNOWN)

    assert read("s.flag", str(flag).lower()) == ("s.flag", flag)
    assert read("s.count", str(count)) == ("s.count", count)
    assert read("s.ratio", repr(ratio)) == ("s.ratio", ratio)
    assert read("s.names", ",".join(names)) == ("s.names", names)
    # the text is everything after the first "=", "=" included
    assert read("s.text", text) == ("s.text", text)
