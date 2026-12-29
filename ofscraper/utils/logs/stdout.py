# logs stdout logs via a shared queue

import ofscraper.utils.console as console
import ofscraper.utils.logs.classes.classes as log_class
import ofscraper.utils.logs.utils.level as log_helpers
import ofscraper.utils.settings as settings
from ofscraper.utils.logs.classes.handlers.text import TextHandler


def add_stdout_handler(log, clear=True, rich_array=None):
    if clear:
        for handler in list(log.handlers):
            handler.close()
        log.handlers.clear()
    output_level = str(settings.get_settings().output_level or "").upper()
    verbose_locations = output_level in {"DEBUG", "TRACE"}
    format = (
        " \\[%(module)s.%(funcName)s:%(lineno)d]  %(message)s"
        if verbose_locations
        else "%(message)s"
    )
    log.setLevel(1)
    log_helpers.addtraceback()
    log_helpers.addtrace()
    sh = log_class.SafeRichHandler(
        markup=True,
        tracebacks_show_locals=True,
        show_time=False,
        show_level=False,
        show_path=verbose_locations,
        console=console.get_console(),
    )
    sh.setLevel(log_helpers.getLevel(output_level or settings.get_settings().output_level))
    sh.setFormatter(log_class.SensitiveFormatter(format))
    sh.addFilter(log_class.NoTraceBack())
    tx = TextHandler()
    tx.setLevel(log_helpers.getLevel(output_level or settings.get_settings().output_level))
    tx.setFormatter(log_class.LogFileFormatter(format))
    log.addHandler(sh)
    log.addHandler(tx)

    if verbose_locations:
        sh2 = log_class.SafeRichHandler(
            rich_tracebacks=True,
            console=console.get_shared_console(),
            markup=True,
            tracebacks_show_locals=True,
            show_time=False,
        )
        sh2.setLevel(log_helpers.getLevel(output_level))
        sh2.setFormatter(log_class.SensitiveFormatter(format))
        sh2.addFilter(log_class.TraceBackOnly())

        log.addHandler(sh2)

    return log

