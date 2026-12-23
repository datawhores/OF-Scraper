r"""

 _______  _______         _______  _______  _______  _______  _______  _______  _______
(  ___  )(  ____ \       (  ____ \(  ____ \(  ____ )(  ___  )(  ____ )(  ____ \(  ____ )
| (   ) || (    \/       | (    \/| (    \/| (    )|| (   ) || (    )|| (    \/| (    )|
| |   | || (__     _____ | (_____ | |      | (____)|| (___) || (____)|| (__    | (____)|
| |   | ||  __)   (_____)(_____  )| |      |     __)|  ___  ||  _____)|  __)   |     __)
| |   | || (                   ) || |      | (\ (   | (   ) || (      | (      | (\ (
| (___) || )             /\____) || (____/\| ) \ \__| )   ( || )      | (____/\| ) \ \__
(_______)|/              \_______)(_______/|/   \__/|/     \||/       (_______/|/   \__/

"""

import os

from InquirerPy.base import Choice
from InquirerPy.separator import Separator
from InquirerPy.validator import EmptyInputValidator

import ofscraper.db.postgres as postgres
import ofscraper.prompts.prompt_strings as prompt_strings
import ofscraper.prompts.prompt_validators as prompt_validators
import ofscraper.prompts.promptConvert as promptClasses
import ofscraper.prompts.utils.size_prompt as size_prompt
import ofscraper.utils.config.data as data
import ofscraper.utils.config.file as config_file
import ofscraper.utils.config.schema as schema
import ofscraper.utils.console as console
import ofscraper.utils.const as const
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.paths.common as common_paths
from ofscraper.prompts.promptConvert import prompt

# limits for the size and speed prompts, in bytes (a second); a value
# outside them is a typo, not a setting
FILE_SIZE_MAX = 1024**4  # 1 TB
FREE_SPACE_MAX = 1024**5  # 1,024 TB
SPEED_MAX = 100 * 1000**3 // 8  # 100 Gbps
SPEED_MIN = 64 * 1000 // 8  # 64 Kbps; slower would stall every download


def _apply_config_updates(updates, section=None):
    """the whole config, as config.json would hold it, with a section's answers applied"""
    config = config_file.open_config()
    if section is None:
        config.update(updates)
    else:
        # Write into the saved section before normalization. A flat None,
        # "" or [] would otherwise fall through to the old nested value.
        nested = config.get(section)
        if not isinstance(nested, dict):
            nested = {}
        for key in updates:
            config.pop(key, None)
        config[section] = {**nested, **updates}
    return schema.get_current_config_schema({"config": config})


def funct(prompt_):
    console.get_other_console().print("""
    For more Details => https://cloakedkeys.gitbook.io/ofsc/setup/getting-started/config-options

    [General Options]
    main_profile: default profile attached to config
    metadata: path to save db files
    discord: discord hook for logging
    -----------------------------------
    [File Options]:
    save_location: root directory for files
    dir_format: format of directories
    textlength: max length of text placeholder, in letters or words (see text_type_default)
    space_replacer: space replacement for filenames
    forbidden_characters: remove the characters a file name can't hold, or replace them with look-alikes
    date: date format for placeholders
    text_type_default: toggle for word count type
    truncation_default controls whether long filenames are shortened.
    filename_collision controls how to handle an existing name.
    Live path overrides are saved under live_options. Blank values use the live defaults.
    Edit per-media path overrides in type_options in config.json.
    -----------------------------------
    [Download Options]
    Video duration limits are stored in content_filter_options.length_min and length_max.
    max_post_count limits the number of media items per creator.
    auto_resume: toggle for resuming downloads
    verify_all_integrity: checks video integrity for all downloads, protected are always checked
    photo_preview_fallback: saves a photo's preview when its full-size file is empty
    nfo: writes an .nfo file next to each downloaded video, for Jellyfin, Kodi and Emby
    system_free_min stops downloads when free space is too low.
    -----------------------------------
    [Binary Options]
    ffmeg: path to ffmpeg binary
    -----------------------------------
    [Script Options]
    after_action_script: A script that runs after an action for each model has completed.

    post_script: A script that runs after all actions for all models have completed.
    alert_script: A script that runs when something needs a person (login rejected, disk full, daemon pass failing).
    naming_script: A script that provides custom logic for generating the final filename.
    It outputs the desired filename or path.

    skip_download_script: A script that determines whether to skip or continue a download.
    It executes before the download process begins. Printing "False" or nothing to stdout skips the file
    in this run only: the next run asks again. Printing "skip-permanent" skips it for good: it's saved as
    downloaded with no file and not asked about again (--retry-permanent-skips or
    "ofscraper db --unmark-permanent-skips" undo that). Any other output lets the download proceed.

    naming_script: A script to dynamically generate the final filename and path for a media item before download
    after_download_script: A script that executes after each individual media download is complete

    -----------------------------------
    [CDM Options]
    private-key: for manual cdm
    client-id: for manual cdm
    key-mode-default: which cdm
    -----------------------------------
    [Performance Options]
    download_sems: number of downloads per processor/worker
    thread_count: number of processors/workers
    download_limit: max download speed per second, shared by all downloads
    -----------------------------------
    [Content Filter Options]
    block_ads: skip posts with common ad words, and free messages (and ad accounts' free posts) that promote other creators
    File size limits are stored in content_filter_options.
    The media type selection is stored in download_options.filter.
    --------------------------------------------------
    [Advanced Options]
    code-execution: allow eval on custom_val
    dynamic-mode-default: source of signed header values
    skip_unavailable_content: whether to skip content from expired subscriptions that is unavailable for download
    downloadbars: toggle for download-bars
    cache-mode: cache type for Disk Cache
    rotate_logs: toggle for rotating logs
    custom_values: custom values/functions for placeholders
    sanitize_text: toggle for cleaning text for db
    temp_dir: directory for storing temp files
    infinite_loop_action_mode: toggle for infinite loop via action mode
    incremental_downloads: whether to enable incremental downloads by dynamically set --after: default True
    default_user_list: default user list for --action
    default_black_list: default black list for --action
    logs_expire_time: max age in hours for a log before it is autodelete
    remove_hash_match: remove files if hash matches
    ----------------------------------------------------------
    [Response Type]
    values that remap responsetypes for downloads
    ======================================================

    PRESS ENTER TO RETURN
    """)
    prompt("")
    return prompt_


def config_prompt() -> int:
    config_prompt_choices = [*of_env.getattr("configPromptChoices")]
    config_prompt_choices.insert(8, Separator())
    config_prompt_choices.insert(11, Separator())

    answer = promptClasses.getChecklistSelection(
        message="Config Menu: Which area would you like to change?",
        choices=[*config_prompt_choices],
        altx=funct,
        more_instruction=prompt_strings.CONFIG_MENU,
    )
    return of_env.getattr("configPromptChoices")[answer]


def _video_seconds(name, label, default):
    try:
        default = max(0, int(default))
    except (TypeError, ValueError, OverflowError):
        # Older configs can contain the string "None" for an unlimited duration.
        default = 0
    answer = promptClasses.batchConverter(
        {
            "type": "number",
            "name": name,
            "message": f"{label} video length in seconds (0 for no limit)",
            "default": default,
            "min_allowed": 0,
            "validate": EmptyInputValidator("Enter whole seconds or 0"),
        },
        altx=funct,
        more_instruction=prompt_strings.CONFIG_MENU,
    )
    return int(answer[name])


def download_config():
    out = {}
    out["system_free_min"] = size_prompt.ask_size(
        "system_free_min",
        "minimum free space: ",
        "Downloads stop when the drive's free space falls below this",
        data.get_system_freesize(),
        maximum=FREE_SPACE_MAX,
        what="Minimum free space",
        altx=funct,
        more_instruction=prompt_strings.CONFIG_MENU,
    )
    out["length_min"] = _video_seconds("length_min", "Minimum", data.get_min_length())
    maximum = data.get_max_length()
    while True:
        maximum = _video_seconds("length_max", "Maximum", maximum)
        if not maximum or maximum >= out["length_min"]:
            break
        console.get_other_console().print(
            "Maximum duration must be at least the minimum, or 0 for no limit."
        )
    out["length_max"] = maximum
    answer = promptClasses.batchConverter(
        *[
            {
                "type": "list",
                "name": "auto_resume",
                "message": "Enable auto file resume",
                "option_instruction": "Yes resumes partial files. No discards the partial file and starts over.",
                "default": data.get_part_file_clean(),
                "choices": [Choice(True, "Yes"), Choice(False, "No")],
            },
            {
                "type": "list",
                "name": "verify_all_integrity",
                "message": "Verify the integrity of ALL downloaded videos (not just DRM)?",
                "option_instruction": "Uses ffprobe to ensure video duration matches the API. This guarantees file health but slightly slows down massive scrapes.",
                "default": data.get_verify_all_integrity(),
                "choices": [Choice(True, "Yes"), Choice(False, "No")],
            },
            {
                "type": "list",
                "name": "photo_preview_fallback",
                "message": "Save a photo's preview when its full-size file is empty?",
                "option_instruction": "Some old OnlyFans photos have an empty full-size file. This saves OnlyFans' smaller preview instead, named with _preview.",
                "default": data.get_photo_preview_fallback(),
                "choices": [Choice(True, "Yes"), Choice(False, "No")],
            },
            {
                "type": "list",
                "name": "nfo",
                "message": "Write an .nfo file next to each downloaded video?",
                "option_instruction": "Saves the caption, date and creator in a file Jellyfin, Kodi and Emby read, so the caption shows in your library and can be searched. The same as --nfo on every run.",
                "default": data.get_nfo(),
                "choices": [Choice(True, "Yes"), Choice(False, "No")],
            },
            {
                "type": "number",
                "name": "max_post_count",
                "message": "Maximum media items per creator (0 for no limit)",
                "option_instruction": "Keep the newest items after filtering.",
                "default": max(0, data.get_max_post_count()),
                "min_allowed": 0,
                "validate": EmptyInputValidator(),
            },
        ],
        altx=funct,
        more_instruction=prompt_strings.CONFIG_MENU,
    )
    out.update(answer)
    return _apply_config_updates(out)


def _live_fields():
    """The live_options asked for: (key, label, current value)."""
    return (
        ("save_location", "root folder", data.get_live_save_location()),
        ("dir_format", "folder format", data.get_live_dirformat()),
        ("file_format", "filename format", data.get_live_fileformat()),
    )


def _is_valid_save_location(text):
    cleaned = prompt_validators.cleanTextInput(text)
    expanded = common_paths.expand_config_path(cleaned, include_save_location=False)
    return bool(expanded) and os.path.isdir(expanded)


def file_config():
    answer = promptClasses.batchConverter(
        *[
            {
                "type": "filepath",
                "name": "save_location",
                "message": "save_location: ",
                "option_instruction": "Where would you like to set as the root save downloaded directory?",
                "default": common_paths.get_save_location(raw=True),
                "filter": lambda x: prompt_validators.cleanTextInput(x),
                "validate": _is_valid_save_location,
                "invalid_message": "Input is not a valid directory",
            },
            {
                "type": "input",
                "name": "dir_format",
                "message": "dir_format: ",
                "option_instruction": "What format do you want for download directories",
                "default": data.get_dirformat(),
            },
            {
                "type": "input",
                "name": "file_format",
                "message": "What format do you want for downloaded files",
                "default": data.get_fileformat(),
            },
            {
                "type": "number",
                "name": "textlength",
                "message": "textlength: ",
                "option_instruction": "Enter the max length to extract for post text, in letters or words (see text type below), 0 means unlimited\n",
                "default": data.get_textlength(),
                "min_allowed": 0,
                "validate": EmptyInputValidator(),
            },
            {
                "type": "input",
                "name": "space_replacer",
                "message": "space_replacer: ",
                "option_instruction": "Replace any spaces in text with this character\n",
                "default": data.get_spacereplacer(),
            },
            {
                "type": "input",
                "name": "date",
                "message": "date: ",
                "option_instruction": "Enter Date format",
                "default": data.get_date(),
                "validate": prompt_validators.dateplaceholdervalidator(),
            },
            {
                "type": "list",
                "name": "text_type_default",
                "message": "text type: ",
                "option_instruction": "How should textlength be interpreted",
                "default": data.get_textType(),
                "choices": [Choice("letter", "Letter"), Choice("word", "Word")],
                "validate": prompt_validators.emptyListValidator(),
            },
            {
                "type": "list",
                "name": "forbidden_characters",
                "message": "Characters a file name can't hold: ",
                "option_instruction": 'Remove them, or put a look-alike in their place ("Q&A: what?" becomes "Q&A： what？")',
                "default": data.get_forbidden_characters(),
                "choices": [Choice("remove", "Remove"), Choice("replace", "Replace with look-alikes")],
            },
            {
                "type": "list",
                "name": "truncation_default",
                "message": "Should the script truncate long filenames",
                "default": data.get_truncation(),
                "choices": [
                    Choice(True, "Yes"),
                    Choice(False, "No"),
                ],
                "option_instruction": "Truncation is based on operating system",
            },
            {
                "type": "list",
                "name": "filename_collision",
                "message": "If a different file already has this name",
                "default": str(data.get_filename_collision()).lower(),
                "choices": [
                    Choice("media_id", "Keep both using a unique name"),
                    Choice("overwrite", "Keep the larger file"),
                ],
            },
            *[
                {
                    "type": "input",
                    "name": f"live_{key}",
                    "message": f"Live recording {label} (blank for default)",
                    "default": default,
                }
                for key, label, default in _live_fields()
            ],
        ],
        altx=funct,
        more_instruction=prompt_strings.CONFIG_MENU,
    )
    answer["live_options"] = {
        **{key: answer.pop(f"live_{key}") for key, _label, _default in _live_fields()},
        # not asked for, only kept
        "download_new": data.get_live_download_new(),
        "mark_read": data.get_live_mark_read(),
    }
    return _apply_config_updates(answer)


def binary_config():
    out = {}
    answer = promptClasses.batchConverter(
        *[
            {
                "type": "filepath",
                "name": "ffmpeg",
                "message": "ffmpeg path: ",
                "option_instruction": """
Certain content requires decryption to process please provide the full path to ffmpeg
""",
                # the saved path, or OFSC_FFMPEG_DEFAULT when config.json
                # has no ffmpeg key (pressing enter then saves that value)
                "default": data.get_ffmpeg(),
            },
        ],
        altx=funct,
        more_instruction=prompt_strings.CONFIG_MENU,
    )
    out.update(answer)
    return _apply_config_updates(out)


def script_config():
    out = {}
    answer = promptClasses.batchConverter(
        *[
            {
                "type": "input",
                "name": "after_action_script",
                "message": "Script to run after each model action completes",
                "default": data.get_after_action_script() or "",
                "option_instruction": "Leave empty to skip post download script",
            },
            {
                "type": "input",
                "name": "post_script",
                "message": "Script to run after all model actions complete",
                "default": data.get_post_script() or "",
                "option_instruction": "Leave empty to skip post download script",
            },
            {
                "type": "input",
                "name": "alert_script",
                "message": "Script to run when something needs a person (login rejected, disk full)",
                "default": data.get_alert_script() or "",
                "option_instruction": "Leave empty to skip the alert script",
            },
            {
                "type": "input",
                "name": "naming_script",
                "message": "Script to determine final filename before download",
                "default": data.get_naming_script() or "",
                "option_instruction": "Leave empty to skip the naming script",
            },
            {
                "type": "input",
                "name": "after_download_script",
                "message": "Script that runs after download complete",
                "default": data.get_after_download_script() or "",
                "option_instruction": "Leave empty to skip the download skip script",
            },
            {
                "type": "input",
                "name": "skip_download_script",
                "message": "Script to decide whether to skip a file download",
                "default": data.get_skip_download_script() or "",
                "option_instruction": "Leave empty to skip the download skip script",
            },
        ],
    )

    out.update(answer)
    return _apply_config_updates(out)


def cdm_config():
    out = {}
    answer = promptClasses.batchConverter(
        *[
            {
                "type": "list",
                "name": "key-mode-default",
                "message": "Select default key mode for decryption",
                "default": data.get_key_mode(),
                "choices": [
                    Choice(x, "cdrm (deprecated: the service no longer works)")
                    if x == "cdrm"
                    else x
                    for x in of_env.getattr("KEY_OPTIONS")
                ],
            },
            {
                "type": "filepath",
                "name": "client-id",
                "message": "Enter path to client id file",
                "option_instruction": "Required if your using manual for key-mode",
                "default": data.get_client_id() or "",
            },
            {
                "type": "filepath",
                "name": "private-key",
                "message": "Enter path to private-key",
                "option_instruction": "Required if your using manual for key-mode",
                "default": data.get_private_key() or "",
            },
        ],
        altx=funct,
        more_instruction=prompt_strings.CONFIG_MENU,
    )
    out.update(answer)
    return _apply_config_updates(out, section="cdm_options")


def performance_config():
    out = {}

    sems = promptClasses.batchConverter(
        *[
            {
                "type": "number",
                "name": "download_sems",
                "message": "Number of semaphores per thread: ",
                "min_allowed": 1,
                "max_allowed": 15,
                "validate": EmptyInputValidator(),
                "option_instruction": "Value can be 1-15",
                "default": data.get_download_semaphores(),
            }
        ],
        altx=funct,
        more_instruction=prompt_strings.CONFIG_MENU,
    )
    out.update(sems)

    out["download_limit"] = size_prompt.ask_size(
        "download_limit",
        "Maximum download speed, shared by all downloads: ",
        "The speed is in bits a second, the way internet plans quote it",
        data.get_download_limit(),
        maximum=SPEED_MAX,
        minimum=SPEED_MIN,
        what="The speed limit",
        scale=size_prompt.SPEED,
        altx=funct,
        more_instruction=prompt_strings.CONFIG_MENU,
    )

    return _apply_config_updates(out)


def general_config():
    out = {}
    answer = promptClasses.batchConverter(
        *[
            {
                "type": "input",
                "name": "main_profile",
                "message": "What would you like your main profile to be?",
                "default": data.get_main_profile(),
                "validate": EmptyInputValidator(),
            },
            {
                "type": "input",
                "name": "metadata",
                "message": "metadata: ",
                "option_instruction": (
                    "With PostgreSQL on, the scraper doesn't use this folder."
                    " It's where the user_data.db files go if PostgreSQL is"
                    " turned off"
                    if postgres.enabled()
                    else "Where should metadata files be saved"
                ),
                "default": data.get_metadata(),
            },
            {
                "type": "input",
                "name": "discord",
                "message": "discord webhook: ",
                "validate": prompt_validators.DiscordValidator(),
                "default": data.get_discord(),
            },
        ],
        altx=funct,
        more_instruction=prompt_strings.CONFIG_MENU,
    )
    out.update(answer)
    return _apply_config_updates(out)


def content_config():
    out = {}
    out["file_size_max"] = size_prompt.ask_size(
        "file_size_max",
        "file_size_max: ",
        "Files larger than this aren't downloaded",
        data.get_filesize_max(),
        maximum=FILE_SIZE_MAX,
        what="The max file size",
        more_instruction=prompt_strings.CONFIG_MENU,
    )
    largest = out["file_size_max"]

    def not_above_max(size):
        if largest and size > largest:
            return (
                f"The min file size is above the max "
                f"({size_prompt.SIZE.format(largest)}), so nothing would download."
            )
        return None

    out["file_size_min"] = size_prompt.ask_size(
        "file_size_min",
        "file_size_min: ",
        "Files smaller than this aren't downloaded",
        data.get_filesize_min(),
        maximum=FILE_SIZE_MAX,
        what="The min file size",
        check=not_above_max,
        more_instruction=prompt_strings.CONFIG_MENU,
    )
    answer = promptClasses.batchConverter(
        *[
            {
                "type": "list",
                "name": "block_ads",
                "choices": [Choice(True, "Yes"), Choice(False, "No")],
                "message": "Do you want to auto block post with advertisment words:\n",
                "default": data.get_block_ads(),
            },
            {
                "type": "checkbox",
                "name": "filter",
                "message": "filter: ",
                "choices": list(
                    map(
                        lambda x: Choice(
                            name=x,
                            value=x,
                            enabled=x.capitalize() in set(data.get_filter()),
                        ),
                        of_env.getattr("FILTER_DEFAULT"),
                    )
                ),
                "validate": prompt_validators.emptyListValidator(),
            },
        ],
        more_instruction=prompt_strings.CONFIG_MENU,
    )
    out.update(answer)
    return _apply_config_updates(out)


def advanced_config() -> dict:
    # select the rule an alias such as "dc" picks, listed by the name the menu
    # saves (digitalcriminals as "digital"), and offer it even if
    # OFSC_DYNAMIC_OPTIONS leaves it out (#226)
    def menu_name(rule):
        rule = const.DYNAMIC_ALIASES.get(rule, rule)
        return const.DYNAMIC_MENU_NAMES.get(rule, rule)

    dynamic_rule = menu_name(data.get_dynamic())
    dynamic_choices = []
    for rule in of_env.getattr("DYNAMIC_OPTIONS"):
        if menu_name(rule) not in dynamic_choices:
            dynamic_choices.append(menu_name(rule))
    if dynamic_rule not in dynamic_choices:
        dynamic_choices.append(dynamic_rule)
    hash_mode = data.get_hash()
    hash_choices = [
        Choice(True, "Hash Files and Remove Files"),
        Choice(False, "Hash Files, but do not remove"),
        Choice("off", "Don't Hash Files"),
        Choice(None, "Use OFSC_HASHED_DEFAULT (don't hash if unset)"),
    ]
    # Keep legacy values like "false" or 1 selected. Both would otherwise
    # become True on Enter (1 compares equal to True), enabling deletion.
    if hash_mode is not None and not isinstance(hash_mode, bool) and not data.hash_is_off(hash_mode):
        hash_choices.append(Choice(hash_mode, "Keep the existing setting"))
    new_settings = promptClasses.batchConverter(
        *[
            {
                "type": "list",
                "name": "dynamic-mode-default",
                "message": "What would you like to use for dynamic rules",
                "default": dynamic_rule,
                "choices": dynamic_choices,
            },
            {
                "type": "list",
                "name": "cache-mode",
                "message": "sqlite should be fine unless your using a network drive\nSee https://grantjenks.com/docs/diskcache/tutorial.html#caveats ",
                "default": data.cache_mode_helper(),
                "choices": ["sqlite", "json", "disabled", "api_disabled"],
            },
            {
                "type": "list",
                "name": "skip_unavailable_content",
                "message": "Skip timeline/story scans for expired accounts?",
                "default": data.get_skip_unavailable_content(),
                "choices": [Choice(True, "Yes"), Choice(False, "No")],
            },
            {
                "type": "list",
                "name": "downloadbars",
                "message": "show download progress bars\nThis can have a negative effect on performance with lower threads",
                "default": data.get_show_downloadprogress(),
                "choices": [Choice(True, "Yes"), Choice(False, "No")],
            },
            {
                "type": "filepath",
                "name": "temp_dir",
                "message": "Location to store temp files",
                "default": data.get_TempDir() or "",
                "option_instruction": "Leave empty to use default location",
            },
            {
                "type": "list",
                "name": "rotate_logs",
                "message": "Whether to rotate logs or not",
                "default": data.get_rotate_logs(),
                "choices": [Choice(True, "Yes"), Choice(False, "No")],
            },
            {
                "type": "list",
                "name": "sanitize_text",
                "message": "Remove special characters when inserting text in db",
                "default": data.get_sanitizeDB(),
                "choices": [Choice(True, "Yes"), Choice(False, "No")],
            },
            {
                "type": "list",
                "name": "infinite_loop_action_mode",
                "message": "Run Program in infinite loop when in action mode",
                "default": data.get_InfiniteLoop(),
                "choices": [
                    Choice(True, "Yes"),
                    Choice(False, "No"),
                ],
                "option_instruction": "Action Mode is when at least one --action is based as an arg or --scrape-paid",
            },
            {
                "type": "list",
                "name": "incremental_downloads",
                "message": "Enable incremental downloads by dynamically setting --after",
                "default": data.get_incremental_downloads(),
                "choices": [
                    Choice(True, "Yes"),
                    Choice(False, "No"),
                ],
                "option_instruction": "This will disable full scan on when previous scan used --after",
            },
            {
                "type": "input",
                "name": "default_user_list",
                "message": "Default User Lists",
                "default": prompt_validators.format_list(data.get_default_userlist()),
                "filter": prompt_validators.parse_list,
                "option_instruction": """
A comma seperated list of userlists to set as default when retriving users
Main user list with all active+expired users can be called main or ofscraper.main
Active user list can be called active or ofscraper.active
Expired user list can be called expired or ofscraper.expired
List are case insensitive\n
""",
            },
            {
                "type": "input",
                "name": "default_black_list",
                "message": "Default User Black Lists",
                "default": prompt_validators.format_list(data.get_default_blacklist()),
                "filter": prompt_validators.parse_list,
                "option_instruction": """
A comma seperated list of userlists to set as black listed
Main user list with all active+expired users can be called main or ofscraper.main
Active user list can be called active or ofscraper.active
Expired user list can be called expired or ofscraper.expired
List are case insensitive\n
""",
            },
            {
                "type": "number",
                "name": "logs_expire_time",
                "float_allowed": True,
                "message": "Logs expire Time",
                "default": str(data.get_logs_expire() or 0),
                "option_instruction": """
Logs will auto delete after the selected amount of time has passed
If value is 'None' or '0' no logs will be touched
""",
            },
            {
                "type": "list",
                "name": "remove_hash_match",
                "message": "Remove Files by matching hashes",
                "default": hash_mode,
                "choices": hash_choices,
            },
            {
                "type": "list",
                "name": "ssl_verify",
                "message": "Choose SSL Validation Mode",
                "default": data.get_ssl_verify(),
                "choices": [
                    Choice("custom", "Custom (Fingerprint hardening - Recommended)"),
                    Choice("default", "Default (Standard Python SSL)"),
                    Choice("false", "False (Disable SSL Validation"),
                ],
                "option_instruction": "Custom bypasses advanced API blocks. Default uses standard SSL. False disables validation entirely",
            },
            {
                "type": "input",
                "name": "env_files",
                "message": "Files used to import env variables",
                "default": prompt_validators.format_list(data.get_env_files()),
                "filter": prompt_validators.parse_list,
            },
        ],
        altx=funct,
        more_instruction=prompt_strings.CONFIG_MENU,
    )
    return _apply_config_updates(new_settings, section="advanced_options")


# the response type prompts, in menu order: (key in the responsetype map, what
# it's for, the getter for its current value)
RESPONSE_TYPE_PROMPTS = (
    ("timeline", "timeline posts", data.get_timeline_responsetype),
    ("archived", "archived posts", data.get_archived_responsetype),
    ("pinned", "pinned posts", data.get_pinned_responsetype),
    ("message", "message posts", data.get_messages_progress_responsetype),
    ("paid", "paid posts", data.get_paid_responsetype),
    ("stories", "stories", data.get_stories_responsetype),
    ("highlights", "highlights", data.get_highlights_responsetype),
    ("profile", "profile", data.get_profile_responsetype),
    ("streams", "streams", data.get_streams_responsetype),
)


def response_type() -> dict:
    # an empty answer keeps the saved value; with none saved it falls back to
    # RESPONSE_TYPE_DEFAULT, so name that value
    defaults = of_env.getattr("RESPONSE_TYPE_DEFAULT")
    answer = promptClasses.batchConverter(
        *[
            {
                "type": "input",
                "name": key,
                "option_instruction": f"""
set responsetype for {what}
Leave empty to keep the saved value, or '{defaults[key]}' if none is saved
""",
                "default": getter(),
                "message": f"{key} responsetype mapping: ",
            }
            for key, what, getter in RESPONSE_TYPE_PROMPTS
        ],
        altx=funct,
        more_instruction=prompt_strings.CONFIG_MENU,
    )
    return _apply_config_updates(answer)


def manual_config_prompt(configText) -> str:
    name = "input"

    questions = promptClasses.batchConverter(
        *[
            {
                "type": "input",
                "multiline": True,
                "name": name,
                "default": configText,
                "long_message": prompt_strings.MULTI_LINE,
                "message": "Edit config text\n===========\n",
            }
        ]
    )

    return questions[name]


def retry_user_scan(no_models=False):
    choices = [Choice(True, "Yes"), Choice(False, "No")]
    if no_models:
        choices = [Choice(True, "Yes"), Choice(False, "Quit")]
    answer = promptClasses.getChecklistSelection(
        message="Rescan account for users",
        choices=choices,
    )

    return answer


def reset_config_prompt() -> bool:
    name = "input"
    questions = promptClasses.batchConverter(
        *[
            {
                "type": "list",
                "name": name,
                "message": "How do you want to fix this issue",
                "choices": [
                    Choice("reset", "Reset Default"),
                    Choice("manual", "Edit Config manually with script"),
                    Choice("again", "File was fixed manually via text editor"),
                ],
            }
        ]
    )
    return questions[name]
