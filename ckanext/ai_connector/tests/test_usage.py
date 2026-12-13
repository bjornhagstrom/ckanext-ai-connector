"""Usage counters and daily limits (issue #4)."""

import logging

import pytest

from ckan.plugins import toolkit
from ckan.tests import factories, helpers

from ckanext.ai_connector import settings, usage
from ckanext.ai_connector.client import AIClient, AIError, Reply

TEST_KEY = "ckanext-ai-connector:test-usage:%s"

pytestmark = [
    pytest.mark.ckan_config("ckan.plugins", "ai_connector"),
    pytest.mark.usefixtures("with_plugins", "clean_db"),
]


@pytest.fixture(autouse=True)
def _own_counters(monkeypatch):
    """bin/test-ext shares Redis with the development stack: count under a key of the tests' own, and clear it."""
    monkeypatch.setattr(usage, "_KEY", TEST_KEY)
    redis = usage._redis()   # taken before a test may replace usage._redis with a broken one

    def clear():
        for key in redis.scan_iter(TEST_KEY % "*"):
            redis.delete(key)

    clear()
    yield
    clear()


def _client(consumer="my_ext", purpose="translate", usage_reported=None, fail=False):
    """A real AIClient (counted, unlike testing.fake_client's) with a transport that answers or fails."""
    sent = []

    def transport(call):
        sent.append(call)
        if fail:
            raise RuntimeError("down")
        return Reply(text="ok", usage=usage_reported)

    made = AIClient(consumer, "gemini/some-model", transport, purpose=purpose, max_attempts=1, sleep_fn=lambda s: None)
    made.sent = sent
    return made


TOKENS = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


def test_every_call_is_counted_per_consumer_and_purpose():
    _client(usage_reported=TOKENS).text([{"role": "user", "content": "x"}])
    _client(usage_reported=TOKENS).text([{"role": "user", "content": "x"}])
    _client(consumer="other_ext", purpose=None).text([{"role": "user", "content": "x"}])
    with pytest.raises(AIError):
        _client(fail=True).text([{"role": "user", "content": "x"}])
    rows = {(row["consumer"], row["purpose"]): row for row in usage.day()}
    assert rows[("my_ext", "translate")] == {"consumer": "my_ext", "purpose": "translate", "calls": 3, "failed": 1,
                                              "prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}
    assert rows[("other_ext", "-")]["calls"] == 1 and rows[("other_ext", "-")]["total_tokens"] == 0
    assert usage.totals(usage.day())["calls"] == 4
    assert usage.days(3)[0]["totals"]["calls"] == 4 and usage.days(3)[1]["totals"]["calls"] == 0


def test_the_test_clients_of_consumers_are_not_counted():
    from ckanext.ai_connector.testing import fake_client

    fake_client(["answer"], consumer="their_ext").text([{"role": "user", "content": "x"}])
    assert usage.day() == []


def test_limits_are_checked_and_saved_all_or_nothing():
    assert usage.save_limits({"calls_per_day": "2", "tokens_per_day": ""}) == {"calls_per_day": 2}
    with pytest.raises(toolkit.ValidationError) as error:
        usage.save_limits({"calls_per_day": "5", "consumer_calls_per_day": "0", "made_up": 3})
    assert set(error.value.error_dict) == {"consumer_calls_per_day", "made_up"}
    assert usage.limits() == {"calls_per_day": 2}   # nothing written
    for wrong in ("1.5", "-1", "abc", True):
        with pytest.raises(toolkit.Invalid):
            usage.check_limit(wrong)
    assert usage.save_limits({"calls_per_day": ""}) == {} and settings.saved_row(usage.LIMITS_ROW) is None


def test_a_reached_limit_refuses_the_next_call_before_anything_is_sent():
    usage.save_limits({"consumer_calls_per_day": 2})
    for _ in range(2):
        _client().text([{"role": "user", "content": "x"}])
    blocked = _client()
    with pytest.raises(AIError) as error:
        blocked.text([{"role": "user", "content": "x"}])
    assert blocked.sent == [] and not error.value.retryable and "this extension" in str(error.value)
    assert _client(consumer="other_ext").text([{"role": "user", "content": "x"}]).text == "ok"   # its own count
    usage.save_limits({"consumer_calls_per_day": "", "tokens_per_day": 15})
    _client(consumer="other_ext", usage_reported=TOKENS).text([{"role": "user", "content": "x"}])
    with pytest.raises(AIError, match="portal"):
        _client(consumer="third_ext").text([{"role": "user", "content": "x"}])


def test_a_connection_test_refused_by_a_limit_shows_the_sentence_without_the_error_type():
    from ckanext.ai_connector import actions

    def refuse(*args, **kwargs):
        raise AIError("The daily limit is reached.", error_type="UsageLimit")

    current = type("Current", (), {"model": "gemini/x", "timeout_seconds": 30,
                                    "client": lambda self, *a, **k: type("C", (), {"structured": refuse})()})()
    result = actions._try(current)
    assert not result["success"] and result["error"] == "The daily limit is reached." and result["detail"] == ""


def test_without_redis_the_call_goes_ahead_and_a_warning_is_logged(monkeypatch, caplog):
    usage.save_limits({"calls_per_day": 1})

    def broken():
        raise ConnectionError("no redis")

    monkeypatch.setattr(usage, "_redis", broken)
    with caplog.at_level(logging.WARNING, logger="ckanext.ai_connector.usage"):
        assert _client().text([{"role": "user", "content": "x"}]).text == "ok"
        assert _client().text([{"role": "user", "content": "x"}]).text == "ok"
    assert "could not be checked" in caplog.text and "could not be counted" in caplog.text


def test_an_unreadable_limits_row_sets_no_limit(caplog):
    settings.write_row(usage.LIMITS_ROW, "not json")
    with caplog.at_level(logging.WARNING, logger="ckanext.ai_connector.usage"):
        assert usage.limits() == {}
    assert "cannot be read" in caplog.text


def test_the_usage_and_limits_actions_are_for_sysadmins_only():
    sysadmin, editor = factories.Sysadmin(), factories.User()

    def call(action, user, **data):
        return helpers.call_action(action, context={"user": user["name"], "ignore_auth": False}, **data)

    _client(usage_reported=TOKENS).text([{"role": "user", "content": "x"}])
    found = call("ai_connector_usage", sysadmin, days=2)
    assert found["available"] and found["days"][0]["totals"]["total_tokens"] == 15 and len(found["days"]) == 2
    assert found["limits"] == {}
    assert call("ai_connector_limits_update", sysadmin, calls_per_day=100)["limits"] == {"calls_per_day": 100}
    with pytest.raises(toolkit.ValidationError):
        call("ai_connector_usage", sysadmin, days="many")
    for action in ("ai_connector_usage", "ai_connector_limits_update"):
        with pytest.raises(toolkit.NotAuthorized):
            call(action, editor)


def test_the_page_shows_the_usage_and_saves_the_limits(app):
    headers = {"Authorization": factories.APIToken(user=factories.Sysadmin()["name"])["token"]}
    _client(usage_reported=TOKENS).text([{"role": "user", "content": "x"}])
    page = app.get("/ckan-admin/ai", headers=headers)
    assert 'id="usage"' in page.body and "my_ext" in page.body and "translate" in page.body
    refused = app.post("/ckan-admin/ai", headers=headers, data={"step": "save_limits", "limit.calls_per_day": "0"})
    assert refused.status_code == 200 and usage.limits() == {}
    app.post("/ckan-admin/ai", headers=headers, data={"step": "save_limits", "limit.calls_per_day": "50",
                                                      "limit.tokens_per_day": ""})
    settings.forget_rows()
    assert usage.limits() == {"calls_per_day": 50}




@pytest.mark.ckan_config("WTF_CSRF_ENABLED", "true")   # on in a real site; some CKAN test configurations turn it off
def test_the_pages_check_the_csrf_token_themselves(app):
    """The blueprint checks the CSRF token itself, for a form sent with the browser's cookie; not for a GET, nor for a
    request signed in with an API token, as in CKAN."""
    from flask import g
    from flask_wtf.csrf import CSRFError, generate_csrf

    from ckanext.ai_connector.views import _form_token_checked

    assert _form_token_checked in app.flask_app.before_request_funcs.get("ai_connector", [])   # registered

    flask_app = app.flask_app
    with flask_app.test_request_context("/ckan-admin/ai", method="POST", data={"step": "save_limits"}):
        with pytest.raises(CSRFError):
            _form_token_checked()
        g.login_via_auth_header = True
        assert _form_token_checked() is None
    with flask_app.test_request_context("/ckan-admin/ai", method="GET"):
        assert _form_token_checked() is None
    with flask_app.test_request_context("/ckan-admin/ai", method="POST", data={"step": "save_limits"}) as context:
        try:
            token = generate_csrf()   # the token of this session
        except RuntimeError:
            return   # CKAN 2.10: the session is Beaker's, which a bare request context does not have
        context.request.environ["HTTP_X_CSRFTOKEN"] = token
        assert _form_token_checked() is None
