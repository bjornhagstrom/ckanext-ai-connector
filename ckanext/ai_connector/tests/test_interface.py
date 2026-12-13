"""The plugin interface IAIConnector (API 4, issue #6) and the line logged for every call (issue #4)."""

import logging

import ckan.plugins
import pytest

from ckanext.ai_connector import api, purposes
from ckanext.ai_connector.client import AIError
from ckanext.ai_connector.interfaces import IAIConnector
from ckanext.ai_connector.testing import Answer, ai_connector_fake, fake_client  # noqa: F401 (a fixture)


class _Plugin:
    """Stands in for a loaded plugin that implements IAIConnector."""

    def __init__(self, name, offered=None, before=None, after=None):
        self.name, self._offered, self._before, self._after = name, offered, before, after

    def get_ai_purposes(self):
        if isinstance(self._offered, Exception):
            raise self._offered
        return self._offered or []

    def before_ai_call(self, call):
        if self._before:
            self._before(call)

    def after_ai_call(self, call, error):
        if self._after:
            self._after(call, error)


@pytest.fixture
def loaded(monkeypatch):
    """``loaded.append(plugin)``: the plugins PluginImplementations(IAIConnector) gives, as CKAN would for loaded ones."""
    plugins = []
    real = ckan.plugins.PluginImplementations

    def implementations(interface):
        return list(plugins) if interface is IAIConnector else real(interface)

    monkeypatch.setattr(ckan.plugins, "PluginImplementations", implementations)
    purposes._declared.clear()
    purposes._names.clear()
    yield plugins
    purposes._declared.clear()
    purposes._names.clear()


def test_the_api_version_is_4():
    assert api.API_VERSION == 4 and api.unavailable_reason(min_api=5)


def test_a_loaded_plugin_declares_its_purposes_and_an_unloaded_one_has_none(loaded):
    plugin = _Plugin("my_plugin", {"consumer": "my_ext", "name": lambda: "My extension",
                                   "purposes": {"translate": "Translation"}})
    loaded.append(plugin)
    assert purposes.declared() == {"my_ext": {"translate": "Translation"}}
    assert purposes.label("my_ext", "translate") == "Translation"
    assert purposes.consumer_name("my_ext") == "My extension"
    loaded.remove(plugin)   # unloaded, as with_plugins or a reload would: its purposes go with it
    assert purposes.declared() == {}


def test_declare_purposes_still_works_beside_the_interface(loaded):
    api.declare_purposes("old_ext", {"review": "Review"})
    loaded.append(_Plugin("new", [{"consumer": "new_ext", "purposes": {"read": "Reading"}}]))
    assert purposes.declared() == {"old_ext": {"review": "Review"}, "new_ext": {"read": "Reading"}}


def test_one_plugins_mistake_hides_neither_its_good_entries_nor_the_others(loaded, caplog):
    loaded.append(_Plugin("broken", RuntimeError("boom")))
    loaded.append(_Plugin("mixed", [{"consumer": "Bad Name", "purposes": {"x": "X"}}, {"purposes": {}},
                                    {"consumer": "good_ext", "purposes": {"translate": "Translation"}}]))
    with caplog.at_level(logging.WARNING):
        assert purposes.declared() == {"good_ext": {"translate": "Translation"}}
    assert "broken" in caplog.text and "mixed" in caplog.text


def _client(answers, purpose="translate"):
    return fake_client(answers, consumer="my_ext", purpose=purpose)


def test_before_ai_call_can_refuse_and_nothing_is_sent(loaded):
    def refuse(call):
        assert (call.consumer, call.purpose, call.model, call.kind) == ("my_ext", "translate", "gemini/fake-model", "text")
        raise AIError("The daily limit for translation is reached.")

    loaded.append(_Plugin("limits", before=refuse))
    client = _client(["never sent"])
    with pytest.raises(AIError, match="daily limit"):
        client.text([{"role": "user", "content": "Hello"}])
    assert client.calls == []


def test_a_plugin_without_inherit_true_has_only_its_own_methods_and_calls_go_ahead(loaded, caplog):
    """A plugin that writes ``implements(IAIConnector)`` without ``inherit=True`` has only the methods it defines: the
    calls of the portal are not refused because it has no before_ai_call."""

    class OnlyPurposes:
        name = "only_purposes"

        def get_ai_purposes(self):
            return [{"consumer": "my_ext", "purposes": {"translate": "Translation"}}]

    class NoMethods:
        name = "no_methods"

    told = []

    class OnlyAfter:
        name = "only_after"

        def after_ai_call(self, call, error):
            told.append(call.success)

    loaded.extend([OnlyPurposes(), NoMethods(), OnlyAfter()])
    assert purposes.declared() == {"my_ext": {"translate": "Translation"}}
    client = _client(["Hej"])
    with caplog.at_level(logging.WARNING):
        assert client.text([{"role": "user", "content": "Hello"}]).text == "Hej"
    assert "failed" not in caplog.text
    assert told == [True]   # a plugin with only after_ai_call is told, though it has no before_ai_call


def test_a_failing_before_hook_refuses_with_a_general_message(loaded):
    loaded.append(_Plugin("buggy", before=lambda call: 1 / 0))
    client = _client(["never sent"])
    with pytest.raises(AIError) as error:
        client.text([{"role": "user", "content": "Hello"}])
    assert "ZeroDivision" not in str(error.value) and client.calls == []


def test_after_ai_call_is_told_the_outcome_and_its_failure_changes_nothing(loaded):
    seen = []
    loaded.append(_Plugin("counter", after=lambda call, error: seen.append((call, error))))
    loaded.append(_Plugin("broken_counter", after=lambda call, error: 1 / 0))
    answer = Answer("Hej", usage={"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15})
    assert _client([answer]).text([{"role": "user", "content": "Hello"}]).text == "Hej"
    call, error = seen[0]
    assert error is None and call.success and call.attempts == 1 and call.usage["total_tokens"] == 15
    assert call.seconds is not None and not hasattr(call, "messages")
    with pytest.raises(AIError):
        _client([RuntimeError("down")]).text([{"role": "user", "content": "Hello"}])
    call, error = seen[1]
    assert isinstance(error, AIError) and call.success is False and call.error_type == "RuntimeError"


def test_an_answer_in_the_wrong_shape_or_a_page_not_read_is_a_failed_call_with_its_tokens(loaded):
    # Review 2026-12-13: the call was reported as a success before the answer was checked.
    seen = []
    loaded.append(_Plugin("counter", after=lambda call, error: seen.append((call, error))))
    usage = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
    with pytest.raises(AIError):
        _client([Answer("not json", usage=usage)]).structured([{"role": "user", "content": "Hello"}], schema)
    with pytest.raises(AIError):
        _client([Answer('{"answer": "x"}', page_read=False, usage=usage)]).read_page(
            "https://example.org/data", [{"role": "user", "content": "Read https://example.org/data"}], schema=schema)
    assert len(seen) == 2
    for call, error in seen:
        assert isinstance(error, AIError) and call.success is False and call.usage["total_tokens"] == 15


def test_every_call_is_logged_with_its_tokens_and_never_the_prompt_or_the_answer(loaded, caplog):
    answer = Answer("The secret answer", usage={"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15})
    with caplog.at_level(logging.INFO, logger="ckanext.ai_connector.client"):
        _client([answer]).text([{"role": "user", "content": "A private prompt"}])
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("AI call:"))
    for part in ("consumer=my_ext", "purpose=translate", "model=gemini/fake-model", "kind=text", "success=True",
                 "prompt_tokens=12", "completion_tokens=3", "total_tokens=15"):
        assert part in line
    assert "private" not in caplog.text and "secret" not in caplog.text


def test_api_client_knows_its_purpose(ai_connector_fake):
    assert api.client("my_ext", purpose="translate").purpose == "translate"
    assert api.client("my_ext").purpose == ""
