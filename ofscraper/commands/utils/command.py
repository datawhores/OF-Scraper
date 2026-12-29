import contextlib
import logging
import traceback

import ofscraper.main.close.exit_status as exit_status
import ofscraper.managers.manager as manager
import ofscraper.utils.args.accessors.areas as areas
import ofscraper.utils.events as events
import ofscraper.utils.live.tasks as progress_tasks
import ofscraper.utils.live.updater as progress_updater
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings
from ofscraper.commands.utils.strings import (
    area_str,
    avatar_str,
)
from ofscraper.data.posts.post import post_media_process

log = logging.getLogger("shared")


@contextlib.asynccontextmanager
async def scanning(username):
    """While a creator's posts are read: the Run Monitor shows it as Scanning.

    Then creator_started says its turn goes on (Running).
    """
    await events.emit("creator_scanning", username=username)
    yield
    await events.emit("creator_started", username=username, total=0)


def log_user_failure(username, error, what=None):
    """Say at normal output that a creator failed (#379); the full traceback
    stays at traceback level."""
    from ofscraper.utils.checkers import LoginRejected, check_login_after_failure

    if isinstance(error, LoginRejected):
        raise error  # said already; it ends the pass, not just this creator
    what = f" {what}" if what else ""
    log.warning(f"[{username}]{what} failed: {type(error).__name__}: {error}")
    exit_status.record(exit_status.PARTIAL)
    # a 401 or 403 may mean the login was rejected: that stops the pass
    check_login_after_failure(error)


class CommandManager:
    def __init__(self):
        pass

    async def _monitor_gate(self, ctrl, ele):
        """Before a creator starts: wait out the Run Monitor's Pause.

        Returns None to go on, else "cancelled" or "skipped", already sent as
        the creator's creator_finished. Without a Run Monitor: None at once.
        """
        if ctrl is None:
            return None
        from ofscraper.tui.monitor_state import wait_for_turn

        if await wait_for_turn(ele.name):
            return None
        status = "cancelled" if ctrl.cancelled else "skipped"
        await events.emit("creator_finished", username=ele.name, status=status)
        return status

    async def _process_users_normal(self, userdata: list, session, action_func):
        """
        Processes users one by one, fetching data and then executing an action.
        """
        from ofscraper.tui.monitor_state import get_active_run_control

        async with session as c:
            for ele in userdata:
                ctrl = get_active_run_control()
                gate = await self._monitor_gate(ctrl, ele)
                if gate == "cancelled":
                    break
                if gate == "skipped":
                    progress_updater.activity.update_user(advance=1, visible=True)
                    continue
                # the total follows once the creator's media is known (downloader)
                await events.emit("creator_started", username=ele.name, total=0)
                status = "done"
                try:
                    await self._process_user(ele, c, action_func)
                except Exception as e:
                    status = "failed"
                    log_user_failure(ele.name, e)
                    log.traceback_(f"failed with exception: {e}")
                    log.traceback_(traceback.format_exc())
                finally:
                    if ctrl is not None and ctrl.is_skipped(ele.name):
                        status = "skipped"
                    elif ctrl is not None and ctrl.cancelled:
                        status = "cancelled"
                    await events.emit("creator_finished", username=ele.name, status=status)
                    progress_updater.activity.update_user(advance=1, visible=True)

    async def _process_user(self, ele, c, action_func):
        """Fetch one creator's data, then run the action on it."""
        # reset user activity to initiial
        self._data_helper(ele)
        async with scanning(ele.name):
            postcollection = await post_media_process(ele, c=c)
        if postcollection is None:
            return  # the scrape failed and has said so
        self._avatar_helper(ele)
        # show progress bars/set string in action function
        await action_func(ele=ele, postcollection=postcollection)

    async def _gather_user_first_data(self, userdata: list, session, data_func):
        """
        Phase 1 of user-first mode: Gathers all data for all users.
        """
        progress_updater.activity.update_user(
            description="Users with Data Retrieved", total=len(userdata), visible=True
        )
        all_data = {}
        progress_updater.activity.update_overall(
            completed=0, visible=True, total=2, description="Overall Progress"
        )
        from ofscraper.tui.monitor_state import get_active_run_control

        async with session as c:
            for ele in userdata:
                gate = await self._monitor_gate(get_active_run_control(), ele)
                if gate == "cancelled":
                    break
                if gate == "skipped":
                    progress_updater.activity.update_user(advance=1, visible=True)
                    continue
                await events.emit("creator_started", username=ele.name, total=0)
                failed = False
                try:
                    self._data_helper(ele)
                    async with scanning(ele.name):
                        all_data.update(await data_func(c, ele))
                except Exception as e:
                    failed = True
                    log_user_failure(ele.name, e)
                    log.traceback_(f"failed with exception: {e}")
                    log.traceback_(traceback.format_exc())
                finally:
                    if failed:
                        ctrl = get_active_run_control()
                        if ctrl is not None and ctrl.is_skipped(ele.name):
                            status = "skipped"
                        elif ctrl is not None and ctrl.cancelled:
                            status = "cancelled"
                        else:
                            status = "failed"
                        await events.emit(
                            "creator_finished", username=ele.name, status=status
                        )
                    c.reset_sleep()
                    progress_updater.activity.update_user(advance=1, visible=True)
        progress_updater.activity.update_overall(advance=1, visible=True)
        return all_data

    async def _execute_user_first_actions(self, userdata: dict, action_func):
        """
        Phase 2 of user-first mode: Executes actions on the gathered data.
        """
        progress_updater.activity.update_user(
            description="Users with Action Completed",
            total=len(userdata),
            visible=True,
            completed=0,
        )

        from ofscraper.tui.monitor_state import get_active_run_control

        for _, val in userdata.items():
            ele = val["ele"]
            ctrl = get_active_run_control()
            gate = await self._monitor_gate(ctrl, ele)
            if gate == "cancelled":
                break
            if gate == "skipped":
                progress_updater.activity.update_user(advance=1, visible=True)
                continue
            postcollection = val["postcollection"]
            # the total follows once the creator's media is known (downloader)
            await events.emit("creator_started", username=ele.name, total=0)
            status = "done"
            try:
                if postcollection is None:
                    continue  # the scrape failed and has said so
                self._avatar_helper(ele)
                await action_func(
                    postcollection=postcollection,
                    ele=ele,
                )
            except Exception as e:
                status = "failed"
                log_user_failure(ele.name, e)
                log.traceback_(f"failed with exception: {e}")
                log.traceback_(traceback.format_exc())
            finally:
                if ctrl is not None and ctrl.is_skipped(ele.name):
                    status = "skipped"
                elif ctrl is not None and ctrl.cancelled:
                    status = "cancelled"
                await events.emit("creator_finished", username=ele.name, status=status)
                progress_updater.activity.update_user(advance=1, visible=True)
        progress_updater.activity.update_overall(advance=1, visible=True)

    def _data_helper(self, user):
        import ofscraper.main.close.status_file as status_file

        status_file.touch_heartbeat()
        avatar = user.avatar
        username = user.name
        active = user.active
        final_post_areas = areas.get_final_posts_area()
        length = manager.Manager.current_model_manager.get_num_all_selected_models()
        count = progress_tasks.get_user_task_obj().completed
        areas_text = ",".join(final_post_areas)
        progress_updater.activity.update_task(
            description=area_str.format(
                areas=areas_text, name=username, active=active
            ),
            visible=True,
        )
        status_text = "[green]Active[/green]" if active else "[red]Expired[/red]"
        sub_info = (
            f"{status_text}, exp {user.expired_string}"
            if user.expired_string
            else status_text
        )
        area_suffix = f" — {areas_text}" if areas_text else ""
        log.info(rf"\[{count + 1}/{length}] {username} ({sub_info}){area_suffix}")
        if of_env.getattr("SHOW_AVATAR") and avatar:
            log.debug(avatar_str.format(avatar=avatar))

    def _avatar_helper(self, ele):
        avatar = ele.avatar
        if (
            of_env.getattr("SHOW_AVATAR")
            and avatar
            and settings.get_settings().userfirst
        ):
            log.debug(avatar_str.format(avatar=avatar))

    @property
    def run_action(self):
        return len(settings.get_settings().actions) > 0
