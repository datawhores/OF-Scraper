import logging

import ofscraper.utils.dates as dates
import ofscraper.utils.logs.utils.level as log_helpers
from ofscraper.utils.logs.classes.handlers.text import TextHandler
from ofscraper.utils.logs.other import add_other_handler
from ofscraper.utils.logs.stdout import add_stdout_handler


def add_widget(widget):
    [
        setattr(ele, "widget", widget)
        for ele in list(
            filter(
                lambda x: isinstance(x, TextHandler),
                logging.getLogger("shared").handlers,
            )
        )
    ]


def remove_widget(widget):
    """Stop writing the log to `widget`, if it's the one being written to."""
    for ele in logging.getLogger("shared").handlers:
        if isinstance(ele, TextHandler) and ele.widget is widget:
            ele.widget = None


def get_shared_logger(name=None):
    # create a logger
    logger = logging.getLogger(name or "shared")
    clearHandlers(name)
    log_helpers.addtraceback()
    log_helpers.addtrace()
    add_stdout_handler(logger, clear=False)
    add_other_handler(logger, clear=False)
    # Lines no handler takes stop at the logger, before they are put together
    logger.setLevel(min(handler.level for handler in logger.handlers))
    # don't propate to root
    logger.propagate = False
    return logger


def clearHandlers(name=None):
    log = logging.getLogger(name or "shared")
    for handler in log.handlers[:]:
        try:
            log.removeHandler(handler)
            handler.close()
        except Exception:
            pass


def resetLogger():
    dates.resetLogDate()
    get_shared_logger()
