import contextlib
import logging

import httpx
import pytest

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.utils.logs.logs as logs


class _Response:
    def __init__(self, version):
        self._version = version

    def json(self):
        return {"info": {"version": self._version, "project_url": "https://example.invalid"}}


@pytest.mark.parametrize(
    "pypi,current,newer",
    [
        ("3.14.7", "3.14.7+g705a2180", False),
        # a fork build ahead of PyPI is not out of date
        ("3.14.7", "3.15.0+g705a2180", False),
        ("3.14.7", "3.15.0", False),
        ("3.14.8", "3.14.7+g705a2180", True),
        ("3.15.1", "3.15.0+g705a2180", True),
        ("4.0", "3.15.0", True),
    ],
)
def test_update_check(monkeypatch, caplog, pypi, current, newer):
    monkeypatch.setattr(logs, "__version__", current)
    monkeypatch.setattr(
        logs.sessionmanager.BareSession,
        "get_bare_session",
        lambda **kwargs: contextlib.nullcontext(_Response(pypi)),
    )
    with caplog.at_level(logging.INFO, logger="shared"):
        logs.print_latest_version()
    assert ("new version of OF-Scraper available" in caplog.text) is newer
    if not newer:
        assert any(r.levelname == "INFO" and "OF-Scraper up to date" in r.getMessage() for r in caplog.records)
        assert not any(r.levelname == "WARNING" and "up to date" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("dist_name", ["ofscraper-community", "ofscraper"])
def test_update_check_asks_pypi_for_the_installed_project(monkeypatch, dist_name):
    # an 'ofscraper' install (published by datawhores/OF-Scraper) is told about
    # 'ofscraper' releases, not 'ofscraper-community' ones
    urls = []

    def fake_session(**kwargs):
        urls.append(kwargs["url"])
        return contextlib.nullcontext(_Response("3.14.7"))

    monkeypatch.setattr(logs, "__version__", "3.15.0")
    monkeypatch.setattr(logs, "__dist_name__", dist_name)
    monkeypatch.setattr(logs.sessionmanager.BareSession, "get_bare_session", fake_session)
    logs.print_latest_version()
    assert urls == [f"https://pypi.org/pypi/{dist_name}/json"]


def test_update_check_failure_does_not_stop_the_run(monkeypatch, caplog):
    # before the first release PyPI answers 404; offline, the request fails
    request = httpx.Request("GET", "https://pypi.org/pypi/ofscraper-community/json")

    def not_found(**kwargs):
        raise httpx.HTTPStatusError(
            "404 Not Found", request=request, response=httpx.Response(404, request=request)
        )

    monkeypatch.setattr(logs, "__version__", "3.15.0")
    monkeypatch.setattr(logs.sessionmanager.BareSession, "get_bare_session", not_found)
    with caplog.at_level(logging.WARNING, logger="shared"):
        logs.print_latest_version()
    assert "new version" not in caplog.text
