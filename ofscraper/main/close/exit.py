import contextlib
import time

import ofscraper.utils.cache.cache as cache
import ofscraper.utils.logs.close as close_log


def shutdown():
    restoreConsole()
    time.sleep(3)
    close_log.gracefulClose()
    closeThreadExecutor()
    closeCache()


def forcedShutDown():
    restoreConsole()
    time.sleep(3)
    with contextlib.suppress(ImportError, OSError):
        import ofscraper.utils.logs.other as other_logs

        other_logs.stop_log_file()
    closeThreadExecutor()
    closeCache()


def restoreConsole():
    try:
        import ofscraper.utils.live.live as live_mod

        live_mod.stop_live()
    except Exception:
        pass
    try:
        import ofscraper.utils.console as console_

        if console_.shared_console is not None:
            console_.shared_console.show_cursor(True)
    except Exception:
        pass


def closeThreadExecutor():
    try:
        import ofscraper.commands.scraper.actions.utils.globals as common_globals

        if hasattr(common_globals, "thread") and common_globals.thread:
            common_globals.thread.shutdown(wait=True)
            common_globals.thread = None
    except ImportError:
        pass
    try:
        import ofscraper.db.operations_.wrapper as db_wrapper

        db_wrapper.close_db_pool()
    except ImportError:
        pass


def closeCache():
    try:
        cache.close()
    except Exception:
        pass
