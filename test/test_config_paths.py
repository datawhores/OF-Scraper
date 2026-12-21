import pytest

import ofscraper.utils.config.data as data


@pytest.mark.parametrize(
    "raw,expected",
    [
        ('"C:\\keys\\private_key.pem"', "C:\\keys\\private_key.pem"),
        ("'/keys/private_key.pem'", "/keys/private_key.pem"),
        ('  "/keys/a b.pem"  ', "/keys/a b.pem"),
        ("/keys/private_key.pem", "/keys/private_key.pem"),
        ('"', '"'),
        (None, None),
    ],
)
def test_strip_path_quotes(raw, expected):
    assert data.strip_path_quotes(raw) == expected


def test_cdm_paths_are_unquoted():
    config = {
        "cdm_options": {
            "private-key": '"C:\\keys\\private_key.pem"',
            "client-id": '"C:\\keys\\client_id.bin"',
        }
    }
    assert data.get_private_key(config=config) == "C:\\keys\\private_key.pem"
    assert data.get_client_id(config=config) == "C:\\keys\\client_id.bin"


def test_ffmpeg_path_is_unquoted():
    config = {"binary_options": {"ffmpeg": '"C:\\ffmpeg\\bin\\ffmpeg.exe"'}}
    assert data.get_ffmpeg(config=config) == "C:\\ffmpeg\\bin\\ffmpeg.exe"


@pytest.fixture
def ffmpeg_env(monkeypatch):
    real = data.of_env.getattr
    monkeypatch.setattr(
        data.of_env,
        "getattr",
        lambda key, *a: "/opt/ffmpeg" if key == "FFMPEG_DEFAULT" else real(key),
    )


def test_empty_ffmpeg_is_not_replaced_by_env_default(ffmpeg_env):
    assert data.get_ffmpeg(config={"binary_options": {"ffmpeg": ""}}) == ""


def test_config_rewrite_keeps_empty_ffmpeg(ffmpeg_env):
    # auto_update_config writes this schema back to config.json
    import ofscraper.utils.config.schema as schema

    new = schema.get_current_config_schema({"binary_options": {"ffmpeg": ""}})
    assert new["binary_options"]["ffmpeg"] == ""


def test_settings_falls_back_to_env_default_for_empty_ffmpeg(ffmpeg_env, monkeypatch, tmp_path):
    import ofscraper.utils.config.config as config_
    import ofscraper.utils.paths.common as common_paths
    import ofscraper.utils.settings as settings

    # fresh config path with no config.json yet (#692)
    monkeypatch.setattr(common_paths, "get_config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(config_, "config", None)
    monkeypatch.setattr(settings.config_data, "get_ffmpeg", lambda config=None: "")
    assert settings.merged_settings().ffmpeg == "/opt/ffmpeg"


def test_save_location_is_unquoted():
    import ofscraper.utils.paths.common as common_paths

    config = {"file_options": {"save_location": r'"D:\Media\OnlyFans"'}}
    assert common_paths.get_save_location(config=config) == r"D:\Media\OnlyFans"


def test_tests_never_use_the_real_config_folder():
    # conftest.py gives each test session (each xdist worker) its own empty
    # home folder in the system temp folder, so the user's real
    # ~/.config/ofscraper is never read or written.
    import os
    import pathlib
    import tempfile

    import ofscraper.utils.paths.common as common_paths

    temp_root = pathlib.Path(tempfile.gettempdir()).resolve()
    home = pathlib.Path.home().resolve()
    assert home.is_relative_to(temp_root)
    assert common_paths.get_config_path().resolve().is_relative_to(home)
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if worker:
        assert worker in home.name


# ----------------------------------------------------------------------
# Path placeholders and ~ across config.json file/folder settings (#976)
# ----------------------------------------------------------------------


def _setup_placeholder_dirs(tmp_path, monkeypatch):
    import pathlib

    import ofscraper.utils.paths.common as common_paths
    import ofscraper.utils.profiles.data as profile_data

    home = tmp_path / "home"
    cfg = home / ".config" / "ofscraper"
    prof = cfg / "main_profile"
    save = home / "Data" / "ofscraper"
    for folder in (prof, save):
        folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(common_paths, "get_config_home", lambda: cfg)
    monkeypatch.setattr(profile_data, "get_active_profile", lambda: "main_profile")
    return home, cfg, prof, save


def test_save_location_expands_at_runtime_and_stays_raw_in_schema(tmp_path, monkeypatch):
    import os

    import ofscraper.utils.config.schema as schema
    import ofscraper.utils.paths.common as common_paths

    home, cfg, prof, save = _setup_placeholder_dirs(tmp_path, monkeypatch)
    config = {
        "file_options": {"save_location": "{home_directory}/Data/ofscraper"},
        "live_options": {"save_location": "{save_location}/Live"},
        "type_options": {"videos": {"save_location": "~/Videos"}},
        "cdm_options": {
            "private-key": "{configpath}/{profile}/private_key.pem",
            "client-id": "{configpath}/{profile}/client_id.bin",
        },
        "advanced_options": {"temp_dir": "{configpath}/tmp"},
    }

    assert common_paths.get_save_location(config) == os.path.normpath(str(save))
    assert common_paths.get_save_location(config, raw=True) == "{home_directory}/Data/ofscraper"

    locations = common_paths.get_save_locations(config)
    assert locations["file_options.save_location"] == os.path.normpath(str(save))
    assert locations["live_options.save_location"] == os.path.normpath(str(save / "Live"))
    assert locations["type_options.videos.save_location"] == os.path.normpath(str(home / "Videos"))

    # Schema normalization must keep raw placeholders intact when saving config.json.
    normalized = schema.get_current_config_schema(config)
    assert normalized["file_options"]["save_location"] == "{home_directory}/Data/ofscraper"
    assert normalized["live_options"]["save_location"] == "{save_location}/Live"
    assert normalized["cdm_options"]["private-key"] == "{configpath}/{profile}/private_key.pem"
    assert normalized["advanced_options"]["temp_dir"] == "{configpath}/tmp"


def test_env_files_and_scripts_expand_placeholders_and_tilde(tmp_path, monkeypatch):
    import os

    import ofscraper.scripts.runner as runner
    import ofscraper.utils.of_env.load as env_load

    home, cfg, _, _ = _setup_placeholder_dirs(tmp_path, monkeypatch)
    env_file = cfg / "custom.env"
    env_file.write_text("OFSC_TEST_PLACEHOLDER_ENV=loaded_ok\n", encoding="utf-8")
    monkeypatch.delenv("OFSC_TEST_PLACEHOLDER_ENV", raising=False)

    env_load.load_env_files(["{configpath}/custom.env"])
    assert os.environ.get("OFSC_TEST_PLACEHOLDER_ENV") == "loaded_ok"

    script = home / "hook.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    assert runner.script_ready("~/hook.sh", "post script", skip_in_dry_run=False) is True
    assert runner.script_ready("{home_directory}/hook.sh", "post script", skip_in_dry_run=False) is True


def test_doctor_expands_placeholders_in_save_and_temp_folders(tmp_path, monkeypatch):
    import ofscraper.commands.doctor as doctor

    home, cfg, _, save = _setup_placeholder_dirs(tmp_path, monkeypatch)
    temp = cfg / "tmp"
    temp.mkdir(parents=True, exist_ok=True)
    config_file = cfg / "config.json"
    config_file.write_text(
        '{"file_options": {"save_location": "{home_directory}/Data/ofscraper"}, '
        '"advanced_options": {"temp_dir": "{configpath}/tmp"}}',
        encoding="utf-8",
    )

    report = doctor.run()
    by_check = {item["check"]: (item["status"], item["detail"]) for item in report.results}
    assert by_check["save folder"][0] == "PASS"
    assert by_check["temp folder"][0] == "PASS"


def test_env_files_with_profile_placeholder_does_not_deadlock_settings_init(
    tmp_path, monkeypatch
):
    import os
    from types import SimpleNamespace

    import ofscraper.utils.config.data as config_data
    import ofscraper.utils.settings as settings_mod

    home, cfg, prof, _ = _setup_placeholder_dirs(tmp_path, monkeypatch)
    env_file = prof / "profile.env"
    env_file.write_text("OFSC_TEST_STARTUP_PROFILE_ENV=ok_no_deadlock\n", encoding="utf-8")
    monkeypatch.delenv("OFSC_TEST_STARTUP_PROFILE_ENV", raising=False)

    monkeypatch.setattr(
        settings_mod,
        "get_args",
        lambda: SimpleNamespace(
            profile="main_profile",
            env_files=["{configpath}/{profile}/profile.env"],
            config=None,
        ),
    )
    monkeypatch.setattr(config_data, "get_env_files", lambda config=None: [])
    # Simulate cold startup where settings.settings is not yet initialized and
    # setup_settings() holds _init_lock while calling load_env_files().
    monkeypatch.setattr(settings_mod, "settings", {})

    with settings_mod._init_lock:
        env_files = settings_mod.chosen_env_files(settings_mod.get_args())
        settings_mod.load_env_files(env_files)

    assert os.environ.get("OFSC_TEST_STARTUP_PROFILE_ENV") == "ok_no_deadlock"


def test_save_location_prompt_validator_accepts_placeholders_and_tilde(
    tmp_path, monkeypatch
):
    import ofscraper.prompts.prompt_groups.config as config_prompts

    _setup_placeholder_dirs(tmp_path, monkeypatch)
    assert config_prompts._is_valid_save_location("{home_directory}/Data/ofscraper") is True
    assert config_prompts._is_valid_save_location("~/Data/ofscraper") is True
    assert config_prompts._is_valid_save_location("{home_directory}/does_not_exist") is False


def test_a_path_with_nothing_to_expand_is_kept_as_written():
    import ofscraper.utils.paths.common as common_paths

    assert common_paths.expand_config_path("/static//ffmpeg") == "/static//ffmpeg"
