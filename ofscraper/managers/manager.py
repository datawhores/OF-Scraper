from __future__ import annotations

from typing import TYPE_CHECKING, Union

import ofscraper.main.close.exit as exit_manager
import ofscraper.utils.console as console
import ofscraper.utils.logs.logs as logs
import ofscraper.utils.settings as settings
import ofscraper.utils.system.system as system
from ofscraper.managers.model import ModelManager

# only for the type hints: importing these at startup would be circular
if TYPE_CHECKING:
    from ofscraper.managers.profile import ProfileManager
    from ofscraper.managers.sessionHandler import SessionHandler
    from ofscraper.managers.stats import StatsManager


Manager = None


def start_manager():
    global Manager
    if not isinstance(Manager, mainManager):
        Manager = mainManager()
        Manager.start()


class mainManager:
    def __init__(self) -> None:
        self._stats_manager: Union[None, StatsManager] = None
        self._profile_manager: Union[None, ProfileManager] = None
        self._session: Union[None, SessionHandler] = None

    def start(self):
        self.initLogs()
        self.print_name()
        self.pick()
        exit_manager.shutdown()

    @property
    def profile_manager(self) -> ProfileManager:
        """
        Lazily initializes and returns the ProfileManager instance.
        """
        if self._profile_manager is None:
            from ofscraper.managers.profile import ProfileManager

            self._profile_manager = ProfileManager()
        return self._profile_manager

    @property
    def session(self) -> SessionHandler:
        """
        Lazily initializes and returns the SessionHandler instance.
        """
        if self._session is None:
            from ofscraper.managers.sessionHandler import SessionHandler

            self._session = SessionHandler()
        return self._session

    @property
    def stats_manager(self) -> StatsManager:
        """
        Lazily initializes and returns the StatsManager instance.
        This prevents circular imports at startup.
        """
        if self._stats_manager is None:
            # Import is moved inside the property, delaying it until first access
            from ofscraper.managers.stats import StatsManager

            self._stats_manager = StatsManager()
        return self._stats_manager

    def pick(self):
        migrate = getattr(settings.get_settings(), "migrate_sqlite_to_postgres", None)
        if migrate:
            import ofscraper.commands.postgres_import as postgres_import

            try:
                postgres_import.migrate(migrate)
            except SystemExit as exc:
                # a failed migration exits with its code, which skips the
                # shutdown in start(); 130 is shut down by main.open.run
                if exc.code != 130:
                    exit_manager.shutdown()
                raise
            return
        # imported lazily per command: the commands import the classes and
        # helpers that import this module, and skipping unused commands keeps
        # startup fast
        cmd = settings.get_settings().command
        if cmd in [
            "post_check",
            "msg_check",
            "paid_check",
            "story_check",
        ]:
            import ofscraper.commands.check as check

            check.checker()
        elif cmd == "metadata":
            import ofscraper.commands.metadata.metadata as metadata

            metadata.process_selected_areas()
        elif cmd == "manual":
            import ofscraper.commands.manual as manual

            manual.manual_download()
        elif cmd == "db":
            from ofscraper.commands.db import db

            db()
        else:
            import ofscraper.commands.scraper.scraper as actions

            actions.main()

    def print_name(self):
        import ofscraper.__main__ as entrypoint

        if getattr(entrypoint, "_banner_printed", False):
            return
        console.get_shared_console().print(entrypoint._BANNER + "\n")

    def initLogs(self):
        if len(system.get_dupe_ofscraper()) > 0:
            # a warning, so shown even when --output quiets the shared console
            console.get_console().print(
                "[bold yellow]Warning another OF-Scraper instance was detected[bold yellow]\n\n\n"
            )
        logs.printStartValues()

    @property
    def current_model_manager(self) -> ModelManager:
        """
        Gets the ModelManager for the currently active profile.
        If a manager for this profile doesn't exist, it creates one.
        """
        return self.profile_manager.current_model_manager
