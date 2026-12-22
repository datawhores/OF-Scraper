from collections import abc
from contextlib import contextmanager
from contextvars import ContextVar

_snapshot = ContextVar("config_snapshot", default=None)


def current_config():
    # Imported here because the config file module indirectly imports settings,
    # which needs config_snapshot from this module.
    import ofscraper.utils.config.file as config_file

    value = _snapshot.get()
    return config_file.open_config() if value is None else value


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
