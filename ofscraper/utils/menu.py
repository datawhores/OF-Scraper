import contextlib
import logging
import traceback

import ofscraper.managers.manager as manager
import ofscraper.prompts.prompts as prompts
import ofscraper.sites as sites
import ofscraper.tui as tui
import ofscraper.utils.actions as actions
import ofscraper.utils.auth.file as auth_file
import ofscraper.utils.auth.recent as recent
import ofscraper.utils.checkers as checkers
import ofscraper.utils.config.menu as config_menu
import ofscraper.utils.dry_run as dry_run
import ofscraper.utils.events as events
import ofscraper.utils.interactive as interactive
import ofscraper.utils.merge as merge
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.profiles.data as profile_data
import ofscraper.utils.profiles.manage as profiles_manage
import ofscraper.utils.profiles.tools as profile_tools
import ofscraper.utils.settings as settings
from ofscraper.prompts.cancel import back_to_menu, cancel_scope
from ofscraper.utils.context.run_async import run
from ofscraper.utils.markup import escape_text

log = logging.getLogger("shared")
count = 0


def update_count():
    global count
    count = count + 1


def get_count():
    global count
    return count


def main_menu_action():
    from ofscraper.commands.scraper.scraper import scraperManager

    global count
    log.debug("[bold deep_sky_blue2] Running Prompt Menu Mode[/bold deep_sky_blue2]")
    sites.init_session_site()
    scapingManager = scraperManager()
    if tui.can_run_tui():
        return run_home_shell_loop(scapingManager)
    while True:
        result_main_prompt = None
        try:
            result_main_prompt = prompts.main_prompt()
            with cancel_scope():
                if result_main_prompt == "action":
                    if tui.can_run_tui():
                        run_action_builder(scapingManager)
                    else:
                        while True:
                            saved_args = settings.get_args(copy=True)
                            action_result_prompt = prompts.action_prompt()
                            if action_result_prompt == "quit":
                                return True
                            elif action_result_prompt == "main":
                                break
                            with cancel_scope(restore_args=True, saved_args=saved_args):
                                if action_result_prompt == prompts.CHECK_TABLE:
                                    run_check_table()
                                else:
                                    scapingManager.runner(menu=True)
                                break

                elif result_main_prompt == "live":
                    run_livestreams()
                elif result_main_prompt == "auth":
                    if tui.can_run_tui():
                        run_settings_editor(initial_tab="tab_auth")
                    else:
                        # Edit `auth.json` file
                        auth_result_prompt = auth_file.edit_auth()
                        if auth_result_prompt == "quit":
                            return True
                elif result_main_prompt == "config":
                    if tui.can_run_tui():
                        run_settings_editor(initial_tab="tab_general")
                    else:
                        # Edit `data.json` file
                        while True:
                            config_result_prompt = prompts.config_prompt()
                            if config_result_prompt == "quit":
                                return True
                            elif config_result_prompt == "main":
                                break
                            else:
                                config_menu_helper(config_result_prompt)

                elif result_main_prompt == "profile":
                    if tui.can_run_tui():
                        run_settings_editor(initial_tab="tab_auth")
                    else:
                        # Display  `Profiles` menu
                        while True:
                            result_profiles_prompt = prompts.profiles_prompt()
                            if result_profiles_prompt == "quit":
                                return True
                            elif result_profiles_prompt == "main":
                                break
                            else:
                                profile_menu_helper(result_profiles_prompt)
                elif result_main_prompt == "merge":
                    if tui.can_run_tui():
                        run_tools_diagnostics(initial_tab="tab_maintenance")
                    else:
                        merge.merge_runner()
                elif result_main_prompt == "site":
                    switch_site_helper()
                elif result_main_prompt == "quit":
                    return True
        except interactive.NoConsoleError:
            raise  # asking again can't work either
        except checkers.AuthCheckLeft:
            pass  # they chose this menu instead of logging in
        except Exception as E:
            # say on screen that it failed; the traceback stays in the debug log
            log.error(escape_text(f"{_action_name(result_main_prompt)} failed: {type(E).__name__}: {E}"))
            log.debug(traceback.format_exc())


def clear_selected_areas():
    actions.remove_post_area()
    actions.remove_download_area()
    actions.remove_like_area()


@back_to_menu
def switch_site_helper():
    import ofscraper.utils.paths.common as common_paths

    target = sites.FANSLY if not sites.is_fansly() else sites.ONLYFANS
    target_label = sites.site_name(target)
    scope = prompts.switch_site_prompt(target)
    if not scope:
        return
    if scope == "profile":
        sites.write_profile_site(common_paths.get_profile_path(), target)
    sites.set_active_site(target)
    settings.update_settings()
    clear_selected_areas()
    log.info(f"Switched active site to {target_label}")


def _watch_until_closed():
    """The livestream dashboard with the current args.

    From the main page it opens at once and checks the login itself, unless
    the login has just worked. The classic menu always checks first, on the
    console, where it can ask for a new one.
    """
    import ofscraper.sites.fansly.live as live

    def login():
        checkers.check_auth(include_main_menu=True)

    if tui.can_run_tui():
        live.run_blocking(watch=True, menu=True, login_check=login)
    else:
        login()
        live.run_blocking(watch=True, menu=True)


def run_livestreams():
    """The livestream dashboard, as ``ofscraper live_tui`` opens it, until it's closed."""
    saved = settings.get_args(copy=True)
    args = settings.get_args()
    args.live_tui, args.live_watch, args.live, args.actions = True, True, False, []
    settings.update_args(args)
    try:
        _watch_until_closed()
    finally:
        settings.update_args(saved)


def run_watch(watch_config):
    """Run a configured Watch session from the Watch TUI screen until closed."""
    saved = settings.get_args(copy=True)
    args = tui.apply_watch_config_to_args(saved, watch_config)
    settings.update_args(args)
    try:
        _watch_until_closed()
    finally:
        settings.update_args(saved)


def _execute_run_builder_result(scraping_manager, result, *, monitored: bool = False):
    """Apply a confirmed ``RunBuilderResult`` onto Click-parsed args and execute it.

    When ``monitored=True`` and running a scrape in a TUI-capable terminal, runs the
    scrape inside :class:`ofscraper.tui.run_monitor.RunMonitorApp` with Retry Failed
    support. Rich Live output is silenced only inside the monitor's worker, while
    the monitor owns the terminal; the console fallback keeps it.
    """
    config = result.config
    if config.mode == "check":
        import ofscraper.commands.check as check_cmd
        import ofscraper.commands.check_menu as check_menu

        command = tui.CHECK_AREA_TO_COMMAND[config.check_area]
        with check_menu.check_table_session(command, list(config.usernames)):
            check_cmd.reset_table_data()
            check_cmd.checker(menu=True)
        return

    # decided on the settings as they are, before this run's args replace them
    use_monitor = monitored and config.mode == "scrape" and tui.can_run_tui()
    saved_args = settings.get_args(copy=True)
    new_args = tui.apply_run_config_to_args(saved_args, config)
    settings.update_args(new_args)

    # Clear leftover queues/cancel state from any earlier run so prepare_scraper_activity()
    # never pops up reset_username_prompt() and always processes the newly selected creators.
    if manager.Manager is not None:
        model_manager = manager.Manager.current_model_manager
        model_manager.clear_scrape_queues()
        model_manager._ticked_on_cancel = []
    try:
        with cancel_scope(restore_args=True, saved_args=saved_args):
            if config.mode == "metadata":
                import ofscraper.commands.metadata.metadata as metadata_cmd

                metadata_cmd.process_selected_areas()
            elif use_monitor:
                import ofscraper.data.api.common.scan_range as scan_range
                import ofscraper.utils.live.screens as progress_utils
                from ofscraper.tui.run_monitor import launch_run_monitor

                scan_range.mark_actions_prompted()
                retry_users: list[str] = []

                def _worker(_control):
                    # the monitor owns the terminal: the scraper's live display
                    # is stopped afterwards, and quiet is put back as it was set
                    with progress_utils.quiet_while_tui_runs():
                        scraping_manager.runner(menu=True, prebuilt=True)
                        if dry_run.active():
                            dry_run.finish()

                def _on_retry(failed_items):
                    retry_users[:] = list(dict.fromkeys(item.username for item in failed_items))

                launch_run_monitor(
                    creators=list(config.usernames),
                    worker_fn=_worker,
                    retry_callback=_on_retry,
                )
                if retry_users:
                    from dataclasses import replace

                    retry_result = replace(
                        result,
                        config=replace(config, usernames=tuple(retry_users)),
                    )
                    _execute_run_builder_result(scraping_manager, retry_result, monitored=True)
            else:
                import ofscraper.data.api.common.scan_range as scan_range

                scan_range.mark_actions_prompted()
                scraping_manager.runner(menu=True, prebuilt=True)
                if dry_run.active():
                    dry_run.finish()
    finally:
        settings.update_args(saved_args)


_TUI_CREATORS_CACHE_TTL = 60 * 60 * 24 * 7  # 7 days (always refreshed in background)


def _tui_creators_cache_key() -> str:
    return f"tui_creators_v1:{sites.current_site()}:{profile_data.get_active_profile()}"


def _load_cached_creator_rows():
    """Return the last saved creator rows from disk cache for instant TUI display."""
    import ofscraper.utils.cache.cache as cache
    from ofscraper.tui.run_config import deserialize_creator_rows

    try:
        raw = cache.get(_tui_creators_cache_key())
    except (OSError, ValueError):
        return None
    rows = deserialize_creator_rows(raw)
    return rows or None


def _save_cached_creator_rows(rows) -> None:
    """Persist freshly fetched creator rows so the next TUI launch opens immediately."""
    import ofscraper.utils.cache.cache as cache
    from ofscraper.tui.run_config import serialize_creator_rows

    try:
        cache.set(
            _tui_creators_cache_key(),
            serialize_creator_rows(rows),
            expire=_TUI_CREATORS_CACHE_TTL,
        )
    except (OSError, ValueError):
        pass


def _load_creator_rows_noninteractive():
    """Fetch creator rows for the TUI without starting Rich Live or InquirerPy prompts."""
    import ofscraper.utils.live.screens as progress_utils

    model_manager = manager.Manager.current_model_manager
    if not model_manager.all_subs:
        # the TUI owns the terminal: the user list's live display is stopped
        # afterwards, and quiet is put back as it was set
        with progress_utils.quiet_while_tui_runs():
            model_manager.sync_models()
        if model_manager.all_subs:
            recent.worked()
    return [tui.creator_row_from_model(m) for m in model_manager.all_subs]


def load_every_creator_row():
    """The rows of every creator, also when the command names some with -u.

    Those runs load only the creators named, so the full list is fetched on
    its own then: the loaded creators and the saved rows stay as they are.
    """
    import ofscraper.utils.live.screens as progress_utils

    named = settings.get_settings().usernames  # pyright: ignore[reportAttributeAccessIssue] - it's the settings object, not a dict
    if named and "ALL" not in named:
        with progress_utils.quiet_while_tui_runs():
            return [tui.creator_row_from_model(m) for m in _fetch_every_creator()]
    rows = _load_creator_rows_noninteractive()
    if rows:
        _save_cached_creator_rows(rows)
    return rows


@run
async def _fetch_every_creator():
    import ofscraper.data.models.utils.retriver as retriver
    import ofscraper.sites.fansly.scrape as fansly_scrape
    from ofscraper.classes.of.models import Model

    if sites.is_fansly():
        return [Model(row) for row in await fansly_scrape.get_models()]
    return await retriver.get_models(all_main_models=True)


@contextlib.contextmanager
def _finished_creators_show_the_login_works():
    def finished(status=None, **_):
        if status == "done":
            recent.worked()

    events.subscribe("creator_finished", finished)
    try:
        yield
    finally:
        events.unsubscribe("creator_finished", finished)


def run_home_shell_loop(scraping_manager) -> bool:
    """Run the unified Textual Home Shell until the user quits."""
    import ofscraper.utils.config.data as config_data
    from ofscraper.tui.app import launch_home_shell

    banner = ""
    banner_error = False
    login_needed = False
    while True:
        try:
            start_ws = "scrape" if config_data.get_open_in_scrape() else None
            action = launch_home_shell(
                creators_loader=_load_creator_rows_noninteractive,
                cached_creators_loader=_load_cached_creator_rows,
                cached_creators_saver=_save_cached_creator_rows,
                initial_banner=banner,
                initial_banner_error=banner_error,
                start_workspace="auth" if login_needed else start_ws,
            )
            banner = ""
            banner_error = False
            login_needed = False
            if action is None or action.kind == "quit":
                return True
            if action.kind == "run" and action.run_result is not None:
                with _finished_creators_show_the_login_works():
                    _execute_run_builder_result(
                        scraping_manager,
                        action.run_result,
                        monitored=tui.can_run_tui(),
                    )
                banner = f"Finished {action.run_result.config.mode} run."
            elif action.kind == "check":
                run_check_table()
            elif action.kind == "live":
                run_livestreams()
            elif action.kind == "watch" and action.watch_config is not None:
                run_watch(action.watch_config)
        except interactive.NoConsoleError:
            raise
        except checkers.AuthCheckLeft:
            banner = "Returned from auth check."
            banner_error = False
        except checkers.LoginNeeded as E:
            banner = str(E)
            banner_error = True
            login_needed = True
        except checkers.AuthCheckUnavailable as E:
            # init.auth_status has logged why
            banner = str(E)
            banner_error = True
        except (OSError, ValueError, RuntimeError) as E:
            msg = f"Workspace action failed: {type(E).__name__}: {E}"
            log.error(escape_text(msg))
            log.debug(traceback.format_exc())
            banner = msg
            banner_error = True


def run_action_builder(scraping_manager):
    """Launch the Textual Run Builder TUI and hand the confirmed args to the runner."""
    from ofscraper.tui.run_builder import launch_run_builder

    checkers.check_auth(include_main_menu=True)
    creator_rows = _load_creator_rows_noninteractive()
    result = launch_run_builder(creator_rows, is_fansly=sites.is_fansly())
    if result is None:
        return
    _execute_run_builder_result(scraping_manager, result)


def run_settings_editor(initial_tab: str = "tab_general") -> bool:
    """Launch the Tabbed Settings & Auth Editor TUI."""
    from ofscraper.tui.settings_editor import launch_settings_editor

    return launch_settings_editor(initial_tab=initial_tab)


def run_tools_diagnostics(initial_tab: str = "tab_doctor") -> None:
    """Launch the Tools & Diagnostics TUI."""
    from ofscraper.tui.tools_screen import launch_tools_diagnostics

    launch_tools_diagnostics(initial_tab=initial_tab)


def run_check_table():
    from ofscraper.commands.check_menu import run_check_table

    run_check_table()


def _action_name(choice):
    if choice == "site":
        return "Switch Site"
    names = {value: name for name, value in of_env.getattr("mainPromptChoices").items()}
    return names.get(choice, "Main Menu")


@back_to_menu
def profile_menu_helper(result_profiles_prompt):
    if result_profiles_prompt in {"default", "active", "create"}:
        previous_profile = profile_data.get_active_profile()
        previous_site = sites.current_site()
        if result_profiles_prompt == "default":
            profiles_manage.change_default_profile()
        elif result_profiles_prompt == "active":
            profiles_manage.change_active_profile()
        else:
            profiles_manage.create_profile()
        # Re-selecting the active profile (or creating without activating) is a no-op, including its session site.
        if profile_data.get_active_profile() != previous_profile:
            sites.clear_session_site()
            settings.update_settings()
            if sites.current_site() != previous_site:
                clear_selected_areas()
    elif result_profiles_prompt == "name":
        # Edit a profile
        profiles_manage.edit_profile_name()

    elif result_profiles_prompt == "delete":
        # Delete a profile
        profiles_manage.delete_profile()

    elif result_profiles_prompt == "view":
        # View profiles
        profile_tools.print_profiles()
        prompts.press_enter_to_continue()


# config menu choice -> the name of the prompt in ofscraper.prompts.prompts
# that asks that section. The prompt is looked up by name when the section is
# chosen rather than stored here, so a test that monkeypatches
# prompts.<name> replaces the prompt the menu actually runs.
CONFIG_SECTION_PROMPTS = {
    "download": "download_config",
    "file": "file_config",
    "general": "general_config",
    "binary": "binary_config",
    "cdm": "cdm_config",
    "performance": "performance_config",
    "advanced": "advanced_config",
    "response": "response_type",
    "content": "content_config",
    "script": "script_config",
}


@back_to_menu
def config_menu_helper(result_config_prompt):
    prompt_name = CONFIG_SECTION_PROMPTS.get(result_config_prompt)
    if prompt_name:
        config_menu.run_config_section(getattr(prompts, prompt_name))


def reset_menu_helper():
    reset = prompts.reset_areas_prompt()
    if reset == "Both":
        actions.remove_download_area()
        actions.remove_like_area()
    elif reset == "Download":
        actions.remove_download_area()
    elif reset == "Like":
        actions.remove_like_area()
    manager.Manager.current_model_manager.prepare_scraper_activity()
