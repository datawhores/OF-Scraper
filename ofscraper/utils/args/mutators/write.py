import logging

import ofscraper.utils.args.globals as global_args

log = logging.getLogger("shared")


def setArgs(new_args):
    # set again with the same values several times a run: log only a change
    if new_args != global_args.args:
        log.debug(f"args changing to {new_args}")
    global_args.args = new_args
