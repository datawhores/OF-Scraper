import logging

from ofscraper.utils.logs.outside import leave_outside


def gracefulClose():
    """
    Called when the script is shutting down.
    """
    sendCloseMessage()

    import ofscraper.utils.logs.other as other_logs

    # 1. DISCORD FIRST: when it can't send its last lines, the log file says so.
    other_logs.stop_discord()

    # 2. STOP THE LISTENER:
    # This forces the background thread to flush everything in the queue to the hard drive.
    other_logs.stop_log_file()

    # 3. CLEAR THE HANDLERS:
    # Now that the files are safely written, we can detach the loggers.
    for name in ("shared", "ofscraper_download", "db"):
        logger = logging.getLogger(name)
        for handler in logger.handlers:
            handler.close()
        logger.handlers.clear()
    leave_outside()


def sendCloseMessage():
    logging.getLogger("shared").error("Finished Script")
