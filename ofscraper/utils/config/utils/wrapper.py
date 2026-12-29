from collections import abc
from contextlib import contextmanager
from contextvars import ContextVar

_snapshot = ContextVar("config_snapshot", default=None)
_file_only = ContextVar("config_file_only", default=False)


def current_config():
    """config.json with this run's --set values laid over it"""
    # Imported here because the config file module indirectly imports settings,
    # which needs config_snapshot from this module.
    import ofscraper.utils.config.file as config_file
    import ofscraper.utils.config.overrides as overrides

    if _file_only.get():
        return config_file.open_config()
    value = _snapshot.get()
    if value is None:
        value = overrides.apply(config_file.open_config(), overrides.given())
    return value


@contextmanager
def file_only():
    """Getters read config.json as it is, without --set: for what is written
    back to it."""
    token = _file_only.set(True)
    try:
        yield
    finally:
        _file_only.reset(token)


@contextmanager
def config_snapshot():
    """Share a single file read for this refresh, including nested getters."""
    token = _snapshot.set(current_config())
    try:
        yield
    finally:
        _snapshot.reset(token)


def config_reader(func: abc.Callable):
    def inner(**kwargs):
        config = kwargs.pop("config", None)
        if config is None:
            config = current_config()
        return func(config=config, **kwargs)

    return inner
