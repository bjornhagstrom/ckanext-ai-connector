import logging

import pytest

from ckanext.ai_connector import testing


@pytest.fixture(scope="session", autouse=True)
def _no_rows_from_an_earlier_run():
    """Rows left by the last test of an earlier run would otherwise be read by the first test of this one."""
    try:
        testing.clear_saved_settings()
    except Exception:
        pass   # no database yet: then there is nothing left over either
    yield


@pytest.fixture(autouse=True)
def _fresh_rows():
    """The rows read for one request are kept in flask.g, and CKAN's test plugin keeps one request open across tests:
    read them again in each test, and leave none behind for the next."""
    testing.forget_read_settings()
    yield
    try:
        testing.clear_saved_settings()
    except Exception:
        testing.forget_read_settings()


@pytest.fixture(autouse=True)
def _usage_counted_apart(monkeypatch):
    """bin/test-ext shares Redis with the development stack: a test whose client has a real transport is counted under a
    key of the tests' own, not in the portal's usage and limits (review 2026-12-13). test_usage.py also clears it."""
    from ckanext.ai_connector import usage

    monkeypatch.setattr(usage, "_KEY", "ckanext-ai-connector:tests:usage:%s")


@pytest.fixture(autouse=True)
def _our_loggers_enabled(monkeypatch):
    """CKAN reads the logging sections of test.ini with fileConfig when the session starts, which disables every logger
    that exists by then, ours among them (conftest imports them first). A test that reads our log lines would then pass
    or fail with the order the tests run in: enable them in every test, and put them back after."""
    for name, logger in list(logging.root.manager.loggerDict.items()):
        if (name == "ckanext.ai_connector" or name.startswith("ckanext.ai_connector.")) \
                and isinstance(logger, logging.Logger):
            monkeypatch.setattr(logger, "disabled", False)
