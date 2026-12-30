"""--block-ads is accepted, --env-files is loaded, --length-max/min take seconds (#201)."""

from types import SimpleNamespace

import click
import pytest

import ofscraper.utils.settings as settings
from ofscraper.utils.args.parse.commands.main import program


def _parse(args):
    params, _ = program.main(args=args, standalone_mode=False, prog_name="OF-Scraper")
    return params


def test_block_ads_is_accepted():
    assert _parse(["--block-ads"])["block_ads"] is True
    assert _parse(["--no-block-ads"])["block_ads"] is False
    # left out: content_filter_options.block_ads decides
    assert _parse([])["block_ads"] is None


def _merged(monkeypatch, argv, getter, config_value, attr):
    """the run's setting for argv, with config.json's value from getter"""
    import ofscraper.utils.config.data as config_data
    from ofscraper.utils.args.main import AutoDotDict

    args = AutoDotDict(_parse(argv))
    args.command = "OF-Scraper"
    monkeypatch.setattr(settings.read_args, "retriveArgs", lambda *a, **k: args)
    monkeypatch.setattr(config_data, getter, lambda *a, **k: config_value)
    return getattr(settings.merged_settings(), attr)


@pytest.mark.parametrize(
    ("getter", "attr", "on", "off"),
    [
        ("get_block_ads", "block_ads", "--block-ads", "--no-block-ads"),
        ("get_show_downloadprogress", "download_bars", "--download-bars", "--no-download-bars"),
        # --original turns truncation off, --truncate on
        ("get_truncation", "trunicate", "--truncate", "--original"),
    ],
)
def test_a_flag_config_json_turns_on_can_be_turned_off_for_a_run(monkeypatch, getter, attr, on, off):
    # left out, config.json decides
    assert bool(_merged(monkeypatch, [], getter, True, attr)) is True
    assert bool(_merged(monkeypatch, [], getter, False, attr)) is False
    # given, it decides for the run
    assert bool(_merged(monkeypatch, [off], getter, True, attr)) is False
    assert bool(_merged(monkeypatch, [on], getter, False, attr)) is True


def test_length_filters_take_plain_seconds():
    params = _parse(["--length-max", "90", "--length-min", "5"])
    # whole seconds as ints: the table view splits them into h/m/s inputs
    assert params["length_max"] == 90 and type(params["length_max"]) is int
    assert params["length_min"] == 5


@pytest.mark.parametrize("value", ["1.5", "1.2s", "nan", "inf", "-1"])
def test_length_filters_reject_anything_but_whole_seconds(value):
    with pytest.raises(click.BadParameter):
        _parse(["--length-max", value])


# Kebab-case is the main spelling of each option; the old spellings still work.
@pytest.mark.parametrize("new, old, args, dest, value", [
    ("--user-list", "--user_list", ["a"], "userlist", ["a"]),
    ("--black-list", "--black_list", ["a"], "blacklist", ["a"]),
    ("--download-bars", "--downloadbars", [], "downloadbars", True),
    ("--download-sem", "--downloadsem", ["3"], "download_sem", 3),
    ("--text-length", "--textlength", ["7"], "textlength", 7),
    ("--media-type", "--mediatype", ["Images"], "mediatypes", ["Images"]),
])
def test_kebab_and_old_spellings_set_the_same_value(new, old, args, dest, value):
    assert _parse([new, *args])[dest] == _parse([old, *args])[dest] == value


def _commands(cmd):
    yield cmd
    for sub in getattr(cmd, "commands", {}).values():
        yield from _commands(sub)


def test_every_option_is_named_in_kebab_case_first():
    # the first long name is the one help and reference/cli.md show
    for cmd in _commands(program):
        for param in cmd.params:
            longs = [o for o in getattr(param, "opts", []) if o.startswith("--")]
            if longs:
                assert "_" not in longs[0], (cmd.name, longs)


@pytest.fixture
def loaded(monkeypatch):
    calls = []
    monkeypatch.setattr(settings, "load_env_files", lambda files: calls.append(files))
    monkeypatch.setattr(settings.of_env, "get_all_configs", lambda **k: None)
    monkeypatch.setattr(settings, "merged_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(settings, "settings", None)
    return calls


def test_env_files_from_the_command_line_are_loaded(monkeypatch, loaded):
    monkeypatch.setattr(settings, "get_args", lambda *a, **k: SimpleNamespace(env_files=("cli.env",)))
    monkeypatch.setattr(settings.config_data, "get_env_files", lambda *a, **k: ["config.env"])
    settings.setup_settings()
    assert loaded == [["cli.env"]]


def test_config_env_files_are_loaded_without_the_option(monkeypatch, loaded):
    monkeypatch.setattr(settings, "get_args", lambda *a, **k: SimpleNamespace(env_files=()))
    monkeypatch.setattr(settings.config_data, "get_env_files", lambda *a, **k: "a.env, b.env")
    settings.setup_settings()
    assert loaded == [["a.env", "b.env"]]


def test_neg_filter_does_not_grow_on_each_settings_build(monkeypatch):
    from ofscraper.utils.args.main import AutoDotDict

    args = AutoDotDict(_parse(["--block-ads", "--neg-filter", "foo"]))
    args.command = "OF-Scraper"
    monkeypatch.setattr(settings.read_args, "retriveArgs", lambda *a, **k: args)
    first = settings.merged_settings().neg_filter
    second = settings.merged_settings().neg_filter
    assert args.neg_filter == ["foo"]
    assert first == second == ["foo"]


def test_table_time_field_accepts_decimal_seconds():
    # config.json can hold a decimal length; the table view splits it into h/m/s
    from ofscraper.classes.table.fields.timefield import TimeField

    inputs = [SimpleNamespace(value=None) for _ in range(3)]
    field = object.__new__(TimeField)
    field.query_one = lambda *a: SimpleNamespace(query=lambda *a: inputs)
    field.update_table_max(5400.0)
    # a zero part is left empty so the box shows its placeholder
    assert [i.value for i in inputs] == ["1", "30", ""]
    field.update_table_min(90.7)
    assert [i.value for i in inputs] == ["", "1", "30"]


# --original and truncation_default: false leave a long path as the template
# gives it (#740).

import asyncio

import ofscraper.classes.placeholder as placeholder
from naming_helpers import make_post, naming  # noqa: F401  (fixture)

LONG_CAPTION = " ".join(["word"] * 120)  # 599 characters: over every system's limit


def _long_paths(naming, *options):
    """The path of a long-captioned post's media file and text file."""
    naming("{text}.{ext}", LONG_CAPTION, *options)  # applies the settings
    post = make_post(LONG_CAPTION)
    return [
        asyncio.run(holder.init(create=False)).filepath
        for holder in (
            placeholder.Placeholders(post.all_media[0], "jpg"),
            placeholder.Textholders(post, "txt"),
        )
    ]


def test_original_leaves_a_long_name_whole(naming):
    media, text = _long_paths(naming, "--original")
    assert (media.name, text.name) == (f"{LONG_CAPTION}.jpg", f"{LONG_CAPTION}.txt")


def test_a_long_name_is_shortened_by_default(naming):
    media, text = _long_paths(naming)
    assert len(media.name) < len(LONG_CAPTION) and media.suffix == ".jpg"
    assert len(text.name) < len(LONG_CAPTION) and text.suffix == ".txt"


# A folder longer than Windows' MAX_PATH: shortening it can't work (#737), so
# with --original nothing may try to.
LONG_FOLDER = "{date}/" + "/".join(["d" * 60] * 5)


def _long_paths_on_disk():
    """Whether this system can create a path over 260 characters: on Windows
    only with LongPathsEnabled set."""
    import sys

    if sys.platform != "win32":
        return True
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem"
        ) as key:
            return winreg.QueryValueEx(key, "LongPathsEnabled")[0] == 1
    except OSError:
        return False


needs_long_paths = pytest.mark.skipif(
    not _long_paths_on_disk(), reason="Windows without LongPathsEnabled can't create these"
)


@pytest.fixture
def on_windows(monkeypatch):
    monkeypatch.setattr(placeholder.paths.platform, "system", lambda: "Windows")


def test_original_leaves_the_folder_of_a_long_path_whole(naming, monkeypatch, on_windows):
    naming("{text}.{ext}", "short", "--original")
    monkeypatch.setattr(placeholder.data, "get_dirformat", lambda *a, **k: LONG_FOLDER)
    post = make_post("short")
    media = asyncio.run(placeholder.Placeholders(post.all_media[0], "jpg").init(create=False))
    text = asyncio.run(placeholder.Textholders(post, "txt").init(create=False))
    assert media.trunicated_filedir == media.filepath.parent
    assert text.filedir == text.filepath.parent
    assert len(str(media.filepath)) > 300


@needs_long_paths
def test_original_leaves_a_temp_file_in_a_long_folder_whole(naming, monkeypatch, on_windows):
    naming("{text}.{ext}", "short", "--original")
    monkeypatch.setattr(placeholder.data, "get_dirformat", lambda *a, **k: LONG_FOLDER)
    post = make_post("short")
    temp = asyncio.run(
        placeholder.tempFilePlaceholder(post.all_media[0], "pic0.part").init()
    )
    assert temp.tempfilepath.name == "pic0.part"
    assert temp.tempfilepath.parent.is_dir() and len(str(temp.tempfilepath)) > 300


@pytest.mark.parametrize("options", [(), ("--original",)])
def test_a_clashing_name_gets_its_media_id_whole_only_with_original(
    naming, tmp_path, monkeypatch, options
):
    import ofscraper.commands.scraper.actions.utils.paths as action_paths

    naming("{text}.{ext}", "short", *options)
    # Linux's rules, which read the path as this system does, with a 100-byte
    # name limit: the name fits it exactly, so with "_71" added it gets
    # shortened, unless --original
    monkeypatch.setattr(placeholder.paths.platform, "system", lambda: "Linux")
    monkeypatch.setenv("UTF", "utf-8")
    monkeypatch.setenv("LINUX_MAX_FILE_NAME_BYTES", "100")
    target = tmp_path / ("a" * 96 + ".jpg")
    target.write_bytes(b"another file")
    temp = tmp_path / "dl.part"
    temp.write_bytes(b"this download")
    media = SimpleNamespace(id=71, post_id=8, model_id=1, username="u")
    got = action_paths.moveHelper(temp, target, media)
    whole = target.with_name(f"{target.stem}_71.jpg")
    assert (got == whole) == bool(options)
    assert got.suffix == ".jpg" and got.read_bytes() == b"this download"


def _default_settings(naming, monkeypatch):
    """Settings as a run builds them from an empty config.json and no
    options: trunicate is the bool True, as get_truncation gives it."""
    naming("{text}.{ext}", "short")
    assert placeholder.settings.get_settings().trunicate is True
    monkeypatch.setattr(placeholder.paths.platform, "system", lambda: "Linux")


def test_default_settings_shorten_a_long_path(naming, monkeypatch):
    _default_settings(naming, monkeypatch)
    out = placeholder.final_path(f"/data/{'a' * 400}.jpg")
    assert out.suffix == ".jpg" and len(out.name) < 400


@pytest.mark.parametrize("holder", ["Placeholders", "Textholders"])
def test_default_settings_shorten_the_saved_path(naming, monkeypatch, holder):
    # the path a download is saved at reads the flag the same way
    _default_settings(naming, monkeypatch)
    obj = getattr(placeholder, holder).__new__(getattr(placeholder, holder))
    obj._filepath = f"/data/{'a' * 400}.jpg"
    out = obj.trunicated_filepath
    assert out.suffix == ".jpg" and len(out.name) < 400


def _kept_by_block_ads(monkeypatch, texts):
    """The texts --block-ads lets through, with the real settings and filter."""
    from ofscraper.filters.media import filters
    from ofscraper.utils.args.main import AutoDotDict

    args = AutoDotDict(_parse(["--block-ads"]))
    args.command = "OF-Scraper"
    monkeypatch.setattr(settings.read_args, "retriveArgs", lambda *a, **k: args)
    merged = settings.merged_settings()
    monkeypatch.setattr(filters.settings, "get_settings", lambda: merged)
    media = [SimpleNamespace(text=t, is_ad=False) for t in texts]
    return [m.text for m in filters.post_ads_filter(media)]


@pytest.mark.parametrize("text", [
    # a creator's own sign-off on ordinary posts
    "new set 💦 I've got a special FREE trial for you 😘. Click the link",
    # hashtags that only start with an ad word
    "#adult #adorable #advent calendar",
    # "user promo" in ordinary prose, not a promo line or a mention
    "every user promo code I tried worked",
    "thanks to each user promo-sharing their favourite set",
    # first-person creator talk isn't third-person promo bait
    "I said I'd never make an OF but here I am!",
    # ordinary reviews (toy/lingerie/movie) must not be dropped
    "Here is my honest toy review!",
])
def test_block_ads_keeps_ordinary_posts(monkeypatch, text):
    assert _kept_by_block_ads(monkeypatch, [text]) == [text]


@pytest.mark.parametrize("text", [
    "#ad go follow her", "#ads", "#AD", "check this out #sponsored", "#promotion!",
    "huge giveaway this week", "shoutout to my friend", "paid endorsement",
    # any case: an upper-case letter in the pattern made the whole filter
    # case-sensitive, so these got through
    "#Ad go follow her", "#Sponsored", "Giveaway time", "SHOUTOUT",
    "user promo for a friend", "@someuser promo", "@user promo",
    "new set!\nUser promo: go follow her",
    # longer ad hashtags still count
    "#advert", "#advertisement", "#advertising", "#sponsoredpost",
    "#promotions",
    # free vip promos and third-person "never make an OF" promo bait
    "free vip for the next 24h", "FREE VIP link below",
    "she said she'd never make an OF but here she is😭👇",
    "She said she’d never make an OnlyFans but here she is",
    "She swore she would never start an OF",
    "Never thought she'd make an OF!!",
    "She finally made an OnlyFans 😭👇",
    # tip-to-win bundle promo games
    "Tip $10 and pick a part of my body you would cum on and win a super sexy bundle!",
    "Or tip $20 if you could cum all over me and win an extra large special bundle with all!",
    "Video cock rates available!",
    "DM me for a cock rate",
    "If you unlock any video above bundle, I will send you a naughty video for FREE",
    "customs reviews ❤️",
    "ANAL MESSY MENU REVIEWS 🤭🍩😳",
])
def test_block_ads_still_blocks_ads(monkeypatch, text):
    assert _kept_by_block_ads(monkeypatch, [text]) == []


# ----------------------------------------------------------------------
# --set section.key=value changes one config.json setting for one run
# ----------------------------------------------------------------------

import copy
import json

import ofscraper.utils.args.globals as global_args
import ofscraper.utils.config.file as config_file
import ofscraper.utils.config.overrides as overrides
import ofscraper.utils.config.schema as schema
import ofscraper.utils.paths.common as common_paths
from ofscraper.utils.args.main import AutoDotDict


def _merged_with(monkeypatch, argv, config):
    """merged settings for the command line argv, with config as config.json"""
    args = AutoDotDict(_parse(argv))
    args.command = "OF-Scraper"
    monkeypatch.setattr(global_args, "args", args)
    monkeypatch.setattr(settings.read_args, "retriveArgs", lambda *a, **k: args)
    monkeypatch.setattr(config_file, "open_config", lambda *a, **k: copy.deepcopy(config))
    return settings.merged_settings()


def test_set_changes_nested_settings_for_the_run(monkeypatch):
    merged = _merged_with(
        monkeypatch,
        ["--set", "download_options.nfo=true", "--set", "file_options.space_replacer=_",
         "--set", "file_options.save_location=/data/x", "--set", "content_filter_options.file_size_max=1GB"],
        {},
    )
    assert merged.nfo is True
    assert merged.space_replacer == "_"
    assert merged.size_max == 1_000_000_000
    assert common_paths.get_save_location(raw=True) == "/data/x"


def test_set_beats_config_json_and_the_environment(monkeypatch):
    monkeypatch.setenv("OFSC_TEXTLENGTH_DEFAULT", "11")
    merged = _merged_with(
        monkeypatch,
        ["--set", "file_options.space_replacer=_", "--set", "file_options.textlength=7"],
        {"file_options": {"space_replacer": "."}},
    )
    assert merged.space_replacer == "_"
    assert merged.text_length == 7


def test_an_option_for_the_same_setting_beats_set(monkeypatch):
    merged = _merged_with(
        monkeypatch,
        ["--space-replacer", "-", "--set", "file_options.space_replacer=_",
         "--text-length", "3", "--set", "file_options.textlength=7"],
        {},
    )
    assert merged.space_replacer == "-"
    assert merged.text_length == 3


def test_the_last_set_of_a_key_wins(monkeypatch):
    merged = _merged_with(
        monkeypatch, ["--set", "download_options.nfo=true", "--set", "download_options.nfo=no"], {}
    )
    assert merged.nfo is False


@pytest.mark.parametrize("text, path, value", [
    ("download_options.nfo=YES", "download_options.nfo", True),
    ("download_options.nfo=0", "download_options.nfo", False),
    ("performance_options.download_sems=3", "performance_options.download_sems", 3),
    ("download_options.filter=Images, Videos", "download_options.filter", ["Images", "Videos"]),
    ("advanced_options.default_black_list=", "advanced_options.default_black_list", []),
    ("file_options.space_replacer=_", "file_options.space_replacer", "_"),
    # split at the first "=": the value keeps the rest
    ("file_options.file_format={filename}=x.{ext}", "file_options.file_format", "{filename}=x.{ext}"),
    ("script_options.post_script=a=b", "script_options.post_script", "a=b"),
    # config.json spells some keys with "-"; "_" works too
    ("cdm_options.private_key=k.pem", "cdm_options.private-key", "k.pem"),
    ("content_filter_options.file_size_min=10mb", "content_filter_options.file_size_min", "10mb"),
    ("type_options.messages={\"save_location\": \"/m\"}", "type_options.messages", {"save_location": "/m"}),
])
def test_set_values_are_read_as_the_setting_s_type(text, path, value):
    params = _parse(["--set", text])
    assert params["config_set"] == [(path, value)]
    assert type(params["config_set"][0][1]) is type(value)


def test_set_reads_a_number_setting_as_a_float():
    assert overrides.coerce(" 1.5 ", 0.5) == 1.5
    with pytest.raises(ValueError):
        overrides.coerce("fast", 0.5)


def test_set_is_taken_by_the_subcommands_that_read_settings():
    commands = {name: program.commands[name] for name in ("manual", "metadata", "live_tui", "db")}
    commands.update(program.commands["check"].commands)
    for name, command in commands.items():
        assert "config_set" in {p.name for p in command.params}, name


def test_set_never_reaches_config_json(monkeypatch, tmp_path):
    path = tmp_path / "config.json"
    monkeypatch.setattr(common_paths, "get_config_path", lambda *a, **k: path)
    config_file.make_config()
    before = path.read_bytes()
    args = AutoDotDict(_parse(["--set", "download_options.nfo=true", "--set", "file_options.date=YYYY"]))
    args.command = "OF-Scraper"
    monkeypatch.setattr(global_args, "args", args)
    monkeypatch.setattr(settings.read_args, "retriveArgs", lambda *a, **k: args)

    assert settings.merged_settings().nfo is True
    # read as it is, the file is up to date, so nothing rewrites it
    assert not schema.config_diff(config_file.open_config())
    assert path.read_bytes() == before
    # and a rewrite writes the file's values, not the run's
    config_file.auto_update_config(config_file.open_config())
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["download_options"]["nfo"] is False
    assert written["file_options"]["date"] == "MM-DD-YYYY"


def test_saving_a_config_menu_section_keeps_set_out_of_config_json(monkeypatch, tmp_path):
    import ofscraper.utils.config.data as config_data
    import ofscraper.utils.config.menu as config_menu

    path = tmp_path / "config.json"
    monkeypatch.setattr(common_paths, "get_config_path", lambda *a, **k: path)
    config_file.make_config()
    args = AutoDotDict(_parse(["--set", "download_options.nfo=true"]))
    args.command = "OF-Scraper"
    monkeypatch.setattr(global_args, "args", args)
    monkeypatch.setattr(settings.read_args, "retriveArgs", lambda *a, **k: args)
    assert config_data.get_nfo() is True  # the run sees --set

    def section():
        # a menu section: each answer defaults to what the getter reads,
        # and the whole section is saved
        return {"download_options": {**config_file.open_config()["download_options"], "nfo": config_data.get_nfo()}}

    config_menu.run_config_section(section)
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["download_options"]["nfo"] is False


def test_set_reaches_the_type_options_name_check(monkeypatch, tmp_path):
    import ofscraper.utils.config.naming_check as naming_check

    path = tmp_path / "config.json"
    monkeypatch.setattr(common_paths, "get_config_path", lambda *a, **k: path)
    config_file.make_config()
    args = AutoDotDict(_parse(["--set", "responsetype.timeline=Wall"]))
    args.command = "OF-Scraper"
    monkeypatch.setattr(global_args, "args", args)
    monkeypatch.setattr(settings.read_args, "retriveArgs", lambda *a, **k: args)

    # the timeline's posts are saved under the folder --set names, so a
    # type_options entry for it is used, not reported as unused
    assert naming_check.type_name("Wall") in naming_check.area_type_names()
