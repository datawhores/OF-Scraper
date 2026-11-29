"""The two steps test_config_cache_isolation.py runs, in order, in one
process. Not collected on its own (no test_ prefix): under xdist the two
could land on different workers, and the second would pass without the
fixture it is there to check.

The first is a worker's first settings read made while OFSC_DATABASE_URL is
set; the second must find SQLite, as the tests after it that work on
user_data.db files do.
"""

import ofscraper.db.operations_.wrapper as wrapper
import ofscraper.db.postgres as postgres
import ofscraper.utils.of_env as of_env_settings

URL = "postgresql://scraper:secret@db.example:5432/library"


def test_a_first_read_with_a_database_url_set(monkeypatch):
    # as in a new worker: nothing read yet
    of_env_settings._cached_settings = None
    monkeypatch.setenv(postgres.URL_KEY, URL)
    assert wrapper.backend_for({}) is postgres.POSTGRES


def test_the_next_test_does_not_see_that_url():
    assert postgres.url() == ""
    assert wrapper.backend_for({}) is wrapper.SQLITE
