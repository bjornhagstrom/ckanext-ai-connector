"""Models for different purposes (API 2): declared by a consumer, chosen on the settings page, resolved for each client."""

import pytest

from ckan import model
from ckan.plugins import toolkit

from ckanext.ai_connector import api, checks, client as client_module, keys, purposes, settings
from ckanext.ai_connector.connection import ConnectionSettings
from ckanext.ai_connector.testing import ai_connector_fake  # noqa: F401

P = settings.PREFIX

pytestmark = [
    pytest.mark.ckan_config("ckan.plugins", "ai_connector"),
    pytest.mark.ckan_config("SECRET_KEY", "a-portal-secret-for-the-tests"),
    pytest.mark.ckan_config(P + "model", "gemini/default-model"),
    pytest.mark.ckan_config(P + "api_key_env", "GEMINI_API_KEY"),
    pytest.mark.usefixtures("with_plugins", "clean_db"),
]


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "a-gemini-key-from-the-server")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "an-anthropic-key-from-the-server")
    purposes._declared.clear()
    purposes._names.clear()
    api.declare_purposes("my_extension", {"translate": "Translation", "review": lambda: "Review"})
    yield
    purposes._declared.clear()
    purposes._names.clear()


def _seen_key(current):
    """The key the transport would be built with (never sent anywhere)."""
    return current.key()


def test_the_api_version_grows_and_old_consumers_are_unchanged():
    assert api.API_VERSION == 4 and api.unavailable_reason(min_api=3) is None
    assert api.client("my_extension").model == "gemini/default-model"
    assert api.client("my_extension", purpose="translate").model == "gemini/default-model"   # nothing chosen: the default one


def test_a_model_chosen_for_a_purpose_comes_with_its_own_services_key():
    purposes.save("my_extension", "translate", "anthropic/claude-haiku-4-5", "ANTHROPIC_API_KEY")
    chosen = ConnectionSettings.for_purpose("my_extension", "translate")
    assert chosen.model == "anthropic/claude-haiku-4-5" and _seen_key(chosen) == "an-anthropic-key-from-the-server"
    assert chosen.timeout_seconds == ConnectionSettings.in_use().timeout_seconds   # the connection's time limits
    assert api.describe("my_extension", "translate")["service"] == "anthropic"
    assert api.describe("my_extension", "review")["model"] == "gemini/default-model"
    assert api.client("my_extension", purpose="translate").model == "anthropic/claude-haiku-4-5"


def test_a_key_of_another_service_is_refused_when_saved_and_before_a_call():
    with pytest.raises(toolkit.Invalid):
        purposes.save("my_extension", "translate", "anthropic/claude-haiku-4-5", "GEMINI_API_KEY")
    assert purposes.choice("my_extension", "translate") is None
    # A row written some other way is still refused before anything is sent.
    settings.write_row(purposes.row_key("my_extension", "translate"),
                       '{"model": "anthropic/claude-haiku-4-5", "api_key_env": "GEMINI_API_KEY"}')
    with pytest.raises(api.AIConfigurationError):
        api.client("my_extension", purpose="translate")
    assert "GEMINI_API_KEY" in api.unavailable_reason(consumer="my_extension", purpose="translate")
    assert api.unavailable_reason(consumer="my_extension", purpose="review") is None   # the other purpose is fine
    assert any(c["key"] == "ai_purpose" and c["status"] == checks.ERROR for c in checks.run_checks())


def test_a_choice_that_cannot_be_read_is_refused_not_replaced_by_the_default_connection():
    settings.write_row(purposes.row_key("my_extension", "review"), "not json")
    with pytest.raises(api.AIConfigurationError) as caught:
        api.client("my_extension", purpose="review")
    assert "Review" in str(caught.value)
    assert not api.is_ready(consumer="my_extension", purpose="review")


def test_a_removed_key_makes_the_purpose_refuse(monkeypatch):
    purposes.save("my_extension", "translate", "anthropic/claude-haiku-4-5", "ANTHROPIC_API_KEY")
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    with pytest.raises(api.AIConfigurationError):
        api.client("my_extension", purpose="translate")
    assert api.client("my_extension", purpose="review").model == "gemini/default-model"


def test_a_key_entered_on_the_page_is_used_for_the_purpose(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    keys.store_key("ANTHROPIC_API_KEY", "sk-ant-a-key-entered-on-the-page-0042")
    purposes.save("my_extension", "translate", "anthropic/claude-haiku-4-5", "ANTHROPIC_API_KEY")
    assert _seen_key(ConnectionSettings.for_purpose("my_extension", "translate")) == "sk-ant-a-key-entered-on-the-page-0042"
    assert _seen_key(ConnectionSettings.in_use()) == "a-gemini-key-from-the-server"   # the default key is untouched


def test_an_empty_model_forgets_the_choice_and_names_are_checked():
    purposes.save("my_extension", "translate", "anthropic/claude-haiku-4-5", "ANTHROPIC_API_KEY")
    purposes.save("my_extension", "translate", "", "")
    assert purposes.choice("my_extension", "translate") is None
    for consumer, purpose in (("My-Extension", "translate"), ("my_extension", "Translate"), ("my_extension", "a.b")):
        with pytest.raises(purposes.PurposeError):
            purposes.row_key(consumer, purpose)
    with pytest.raises(api.AIConfigurationError):
        api.client("my_extension", purpose="Not.A.Name")
    # Issue #6: one rule for a consumer's name, as a client's and with purposes ("my-ext" worked only without).
    purposes.save("my-ext.sub", "translate", "anthropic/claude-haiku-4-5", "ANTHROPIC_API_KEY")
    assert purposes.choice("my-ext.sub", "translate")
    assert ("my-ext.sub", "translate") in {(row["consumer"], row["purpose"]) for row in purposes.saved()}
    api.declare_purposes("my-ext.sub", {"translate": "Translate"})


def test_a_choice_for_a_purpose_nobody_declares_is_a_warning():
    purposes.save("other_extension", "summary", "anthropic/claude-haiku-4-5", "ANTHROPIC_API_KEY")
    found = [c for c in checks.run_checks() if c["key"] == "ai_purpose"]
    assert [c["status"] for c in found] == [checks.WARN] and "other_extension" in found[0]["detail"]
    assert {row["purpose"]: row["declared"] for row in purposes.saved()} == {"summary": False}


def test_the_fake_fixture_takes_a_model_per_purpose(ai_connector_fake):
    ai_connector_fake.models = {"translate": "anthropic/fake"}
    ai_connector_fake.answers = ["one", "two"]
    assert api.client("my_extension", purpose="translate").model == "anthropic/fake"
    assert api.client("my_extension").model == "gemini/fake-model"
    assert ai_connector_fake.purposes == ["translate", None]
    assert api.describe("my_extension", "translate")["service"] == "anthropic"
    assert api.describe("my_extension", "translate")["source"] == "purpose" and api.describe()["source"] == "main"


# --- after the review of 2026-11-20 -------------------------------------------------------------------------------------

def test_a_key_name_outside_the_allowlist_is_never_read_for_a_purpose(monkeypatch):
    monkeypatch.setenv("SOME_OTHER_SECRET", "must-never-leave")
    settings.write_row(purposes.row_key("my_extension", "translate"),
                       '{"model": "openai/gpt-4o-mini", "api_key_env": "SOME_OTHER_SECRET"}')
    with pytest.raises(api.AIConfigurationError):
        api.client("my_extension", purpose="translate")
    assert "SOME_OTHER_SECRET" in api.unavailable_reason(consumer="my_extension", purpose="translate")
    assert any(c["key"] == "ai_purpose" and c["status"] == checks.ERROR for c in checks.run_checks())


def test_a_key_added_on_the_page_cannot_be_removed_while_a_purpose_uses_it():
    keys.add_custom_key("ACME_API_KEY", "a-key-for-acme-that-is-long-enough-0042", user="boss")
    purposes.save("my_extension", "review", "ollama/acme-model", "ACME_API_KEY")
    with pytest.raises(toolkit.ValidationError) as caught:
        keys.remove_custom_key("ACME_API_KEY")
    assert "Review" in str(caught.value.error_dict)
    purposes.forget("my_extension", "review")
    keys.remove_custom_key("ACME_API_KEY")
    assert not keys.is_custom_key("ACME_API_KEY")


def test_names_that_would_not_fit_in_a_row_are_refused():
    with pytest.raises(purposes.PurposeError):
        api.declare_purposes("c" * 64, {"p" * 40: "Too long"})
    assert "at most" in api.unavailable_reason(consumer="c" * 64, purpose="p" * 40)
    assert "must" not in (api.unavailable_reason(consumer="my_extension", purpose="Not.A.Name") or "must")


def test_a_purpose_with_its_own_model_works_while_the_default_connection_has_none(ckan_config, monkeypatch):
    monkeypatch.setitem(ckan_config, P + "model", "")
    settings.write_row(purposes.row_key("my_extension", "review"), "not json")
    found = [c["key"] for c in checks.run_checks()]
    assert "ai_model" in found and "ai_purpose" in found   # the broken choice is reported also without a default model
    purposes.save("my_extension", "translate", "anthropic/claude-haiku-4-5", "ANTHROPIC_API_KEY")
    assert api.is_ready(consumer="my_extension", purpose="translate")
    assert not api.is_ready() and not api.is_ready(consumer="my_extension", purpose="other")


# --- the settings page (stage 2) ----------------------------------------------------------------------------------------

def _headers():
    from ckan.tests import factories

    return {"Authorization": factories.APIToken(user=factories.Sysadmin()["name"])["token"]}


def test_the_page_lists_the_declared_purposes_and_saves_a_model_with_its_services_key(app):
    headers = _headers()
    page = app.get("/ckan-admin/ai", headers=headers).body
    assert 'id="purposes"' in page and 'name="purpose_model.my_extension.translate"' in page and "Review" in page
    app.post("/ckan-admin/ai", headers=headers, data={
        "step": "save_purposes", "purpose_model.my_extension.translate": "anthropic/claude-haiku-4-5",
        "purpose_key.my_extension.translate": "", "purpose_model.my_extension.review": "",
        "purpose_key.my_extension.review": ""})
    settings.forget_rows()
    assert purposes.choice("my_extension", "translate") == {"model": "anthropic/claude-haiku-4-5",
                                                            "api_key_env": "ANTHROPIC_API_KEY"}
    assert purposes.choice("my_extension", "review") is None
    # Emptied again: the default model applies.
    app.post("/ckan-admin/ai", headers=headers, data={
        "step": "save_purposes", "purpose_model.my_extension.translate": "", "purpose_key.my_extension.translate": ""})
    settings.forget_rows()
    assert purposes.choice("my_extension", "translate") is None


def test_the_page_refuses_another_services_key_and_saves_nothing_for_that_row(app):
    page = app.post("/ckan-admin/ai", headers=_headers(), data={
        "step": "save_purposes", "purpose_model.my_extension.translate": "anthropic/claude-haiku-4-5",
        "purpose_key.my_extension.translate": "GEMINI_API_KEY"}).body
    settings.forget_rows()
    assert "is for Google Gemini" in page
    assert purposes.choice("my_extension", "translate") is None


def test_the_test_button_of_a_row_tests_that_rows_model_without_saving(app, monkeypatch):
    seen = []

    def client(self, consumer, **options):
        seen.append((self.model, self.key()))
        raise api.AIError("stop here")

    monkeypatch.setattr(ConnectionSettings, "client", client)
    page = app.post("/ckan-admin/ai", headers=_headers(), data={
        "step": "save_purposes", "purpose_test": "my_extension.translate",
        "purpose_model.my_extension.translate": "anthropic/claude-haiku-4-5",
        "purpose_key.my_extension.translate": ""}).body
    settings.forget_rows()
    assert seen == [("anthropic/claude-haiku-4-5", "an-anthropic-key-from-the-server")]
    assert purposes.choice("my_extension", "translate") is None
    # The answer is on the row (and the page goes there), not at the top of the page.
    row = page.split('id="purpose-row.my_extension.translate"')[1].split('id="purpose-row.')[0]
    assert "The connection test failed:" in row and "stop here" in row
    assert page.count("The connection test failed:") == 1 and "purpose-row.my_extension.translate" in page.split("scrollIntoView")[0][-300:]


def _post(app, headers, **rows):
    data = {"step": "save_purposes"}
    for name, value in rows.items():
        data[name.replace("__", ".")] = value
    return app.post("/ckan-admin/ai", headers=headers, data=data).body


def test_a_rows_test_never_falls_back_on_the_default_key(app, monkeypatch):
    """Review 2026-11-20 (blocker): a model whose service has no known key, the key left on "the model's service":
    the test must say so and send nothing, not use the default connection's key."""
    keys.add_custom_key("ACME_API_KEY", "a-key-for-acme-that-is-long-enough-0042", user="boss")
    settings.write_row(P + "api_key_env", "ACME_API_KEY")
    settings.write_row(P + "model", "ollama/acme-main")
    seen = []
    monkeypatch.setattr(ConnectionSettings, "client", lambda self, consumer, **o: seen.append(self.key()))
    page = _post(app, _headers(), purpose_test="my_extension.translate",
                 purpose_model__my_extension__translate="groq/llama-x", purpose_key__my_extension__translate="")
    assert seen == [] and "Choose the API key for this model." in page


def test_the_key_follows_the_model_until_another_is_chosen_and_back(app):
    headers = _headers()
    _post(app, headers, purpose_model__my_extension__translate="anthropic/claude-haiku-4-5",
          purpose_key__my_extension__translate="")
    settings.forget_rows()
    page = app.get("/ckan-admin/ai", headers=headers).body
    row = page[page.index('name="purpose_key.my_extension.translate"'):]
    row = row[:row.index("</select>")]
    assert '<option value="" selected>' in row          # shown as "the model's service's key", not as a choice
    # So a model of another service takes that service's key with it.
    _post(app, headers, purpose_model__my_extension__translate="gemini/gemini-3.5-flash-lite",
          purpose_key__my_extension__translate="")
    settings.forget_rows()
    assert purposes.choice("my_extension", "translate")["api_key_env"] == "GEMINI_API_KEY"
    # A key chosen explicitly, and back to the service's own: saved, not skipped as unchanged.
    keys.add_custom_key("ACME_API_KEY", "a-key-for-acme-that-is-long-enough-0042", user="boss")
    _post(app, headers, purpose_model__my_extension__translate="ollama/acme", purpose_key__my_extension__translate="ACME_API_KEY")
    settings.forget_rows()
    assert purposes.choice("my_extension", "translate") == {"model": "ollama/acme", "api_key_env": "ACME_API_KEY"}
    _post(app, headers, purpose_model__my_extension__translate="anthropic/claude-haiku-4-5",
          purpose_key__my_extension__translate="")
    settings.forget_rows()
    assert purposes.choice("my_extension", "translate")["api_key_env"] == "ANTHROPIC_API_KEY"


def _row(page, row_id):
    return page.split('id="purpose-row.%s"' % row_id)[1].split('id="purpose-row.')[0]


def _save_button(row):
    return row[row.index('name="purpose_save"'):].split(">")[0]


def test_a_rows_save_saves_only_that_row_and_keeps_what_is_typed_in_the_others(app):
    page = _post(app, _headers(), purpose_save="my_extension.translate",
                 purpose_model__my_extension__translate="anthropic/claude-haiku-4-5",
                 purpose_key__my_extension__translate="",
                 purpose_model__my_extension__review="gemini/gemini-3.5-flash-lite",
                 purpose_key__my_extension__review="")
    settings.forget_rows()
    assert purposes.choice("my_extension", "translate")["model"] == "anthropic/claude-haiku-4-5"
    assert purposes.choice("my_extension", "review") is None                      # not saved
    assert "Saved. It applies now." in _row(page, "my_extension.translate")
    review = _row(page, "my_extension.review")
    assert 'value="gemini/gemini-3.5-flash-lite"' in review and "Saved." not in review   # still typed, not lost
    assert "disabled" not in _save_button(review)                                 # and still to be saved
    assert "purpose-row.my_extension.translate" in page.split("scrollIntoView")[0][-300:]


def test_a_rows_save_is_disabled_while_the_row_is_as_saved(app):
    headers = _headers()
    row = _row(app.get("/ckan-admin/ai", headers=headers).body, "my_extension.translate")
    assert "disabled" in _save_button(row)
    _post(app, headers, purpose_model__my_extension__translate="anthropic/claude-haiku-4-5",
          purpose_key__my_extension__translate="")
    settings.forget_rows()
    row = _row(app.get("/ckan-admin/ai", headers=headers).body, "my_extension.translate")
    assert "disabled" in _save_button(row)
    # A row with an error keeps what was typed, so its Save stays enabled.
    page = _post(app, headers, purpose_save="my_extension.translate",
                 purpose_model__my_extension__translate="anthropic/claude-haiku-4-5",
                 purpose_key__my_extension__translate="GEMINI_API_KEY")
    row = _row(page, "my_extension.translate")
    assert "is for Google Gemini" in row and "disabled" not in _save_button(row)


def test_after_a_rows_save_with_the_key_a_browser_sends_the_row_is_as_saved(app):
    """Review 2026-11-29: the script fills in the service's key by name, so the browser posts it; the row is then as saved."""
    headers = _headers()
    page = _post(app, headers, purpose_save="my_extension.translate",
                 purpose_model__my_extension__translate=" anthropic/claude-haiku-4-5 ",
                 purpose_key__my_extension__translate="ANTHROPIC_API_KEY")
    settings.forget_rows()
    row = _row(page, "my_extension.translate")
    assert "Saved. It applies now." in row and "disabled" in _save_button(row)
    unsaved = row[row.index("data-purpose-unsaved"):].split(">")[0]
    assert "hidden" in unsaved                                                     # not also "Changed, not saved"
    again = _row(_post(app, headers, purpose_save="my_extension.translate",
                       purpose_model__my_extension__translate="anthropic/claude-haiku-4-5",
                       purpose_key__my_extension__translate="ANTHROPIC_API_KEY"), "my_extension.translate")
    assert "Nothing on this row has changed." in again and "Saved." not in again


def _key_select(row):
    return row[row.index("<select"):row.index("</select>")]


def test_shown_again_the_other_rows_keys_still_follow_their_models(app):
    """Browser test 2026-11-29: after a row's Save, a key the script had filled in looked like a choice of its own, and stayed
    when the model was emptied."""
    page = _post(app, _headers(), purpose_save="my_extension.translate",
                 purpose_model__my_extension__translate="", purpose_key__my_extension__translate="ANTHROPIC_API_KEY",
                 purpose_model__my_extension__review="anthropic/claude-haiku-4-5",
                 purpose_key__my_extension__review="ANTHROPIC_API_KEY")
    emptied = _key_select(_row(page, "my_extension.translate"))
    assert '<option value="" selected>' in emptied                              # no model, no key shown
    typed = _key_select(_row(page, "my_extension.review"))
    assert 'data-auto="yes"' in typed and 'value="ANTHROPIC_API_KEY"' in typed   # filled in, so it follows the model


def test_a_rows_save_that_empties_the_last_own_model_shows_its_confirmation(app):
    headers = _headers()
    _post(app, headers, purpose_model__my_extension__translate="anthropic/claude-haiku-4-5",
          purpose_key__my_extension__translate="")
    settings.forget_rows()
    page = _post(app, headers, purpose_save="my_extension.translate",
                 purpose_model__my_extension__translate="", purpose_key__my_extension__translate="")
    settings.forget_rows()
    assert purposes.choice("my_extension", "translate") is None
    tag = page[:page.index('id="purposes"')].rsplit("<details", 1)[1] + page[page.index('id="purposes"'):].split(">")[0]
    assert "open" in tag.split('id="purposes"')[1]                                # the section is open
    assert "Saved. It applies now." in _row(page, "my_extension.translate")


def test_a_key_alone_without_a_model_saves_nothing_and_says_so(app):
    page = _post(app, _headers(), purpose_save="my_extension.translate",
                 purpose_model__my_extension__translate="", purpose_key__my_extension__translate="GEMINI_API_KEY")
    settings.forget_rows()
    assert purposes.choice("my_extension", "translate") is None
    assert "Nothing on this row has changed." in _row(page, "my_extension.translate")


def test_a_save_for_a_row_that_does_not_exist_saves_nothing(app):
    _post(app, _headers(), purpose_save="no_such.purpose",
          purpose_model__my_extension__translate="anthropic/claude-haiku-4-5", purpose_key__my_extension__translate="")
    settings.forget_rows()
    assert purposes.choice("my_extension", "translate") is None


def test_either_all_rows_are_saved_or_none(app):
    page = _post(app, _headers(), purpose_model__my_extension__translate="anthropic/claude-haiku-4-5",
                 purpose_key__my_extension__translate="",
                 purpose_model__my_extension__review="anthropic/claude-haiku-4-5",
                 purpose_key__my_extension__review="GEMINI_API_KEY")
    settings.forget_rows()
    assert "is for Google Gemini" in page
    assert purposes.choice("my_extension", "translate") is None and purposes.choice("my_extension", "review") is None


@pytest.mark.ckan_config(P + "api_base", "https://ai.example.org/v1")
def test_with_an_own_ai_server_a_model_of_an_unknown_service_takes_the_default_key(app):
    _post(app, _headers(), purpose_model__my_extension__translate="ollama/mistral",
          purpose_key__my_extension__translate="")
    settings.forget_rows()
    assert purposes.choice("my_extension", "translate") == {"model": "ollama/mistral", "api_key_env": "GEMINI_API_KEY"}


def test_enter_saves_and_a_model_without_a_key_is_not_saved(app):
    page = app.get("/ckan-admin/ai", headers=_headers()).body
    form = page[page.index('id="purposes"'):]
    first = form[form.index("<button"):form.index("</button>")]
    assert 'type="submit"' in first and "name=" not in first          # the form's default button: Save, not a row's Test
    page = _post(app, _headers(), purpose_model__my_extension__translate="groq/llama-x",
                 purpose_key__my_extension__translate="")
    settings.forget_rows()
    assert "Choose the API key for this model." in page and purposes.choice("my_extension", "translate") is None


@pytest.mark.ckan_config(P + "api_base", "https://ai.example.org/v1")
def test_with_an_own_ai_server_the_default_key_is_taken_also_for_a_known_services_model(app):
    _post(app, _headers(), purpose_model__my_extension__translate="anthropic/claude-haiku-4-5",
          purpose_key__my_extension__translate="")
    settings.forget_rows()
    assert purposes.choice("my_extension", "translate")["api_key_env"] == "GEMINI_API_KEY"   # the server's, not Anthropic's


def test_a_rows_key_options_say_which_service_they_belong_to(app):
    """The page's script lets a row's key follow its model: it needs to know each key's service, and the custom keys."""
    keys.add_custom_key("ACME_API_KEY", "a-key-for-acme-that-is-long-enough-0042", user="boss")
    page = app.get("/ckan-admin/ai", headers=_headers()).body
    row = page[page.index('name="purpose_key.my_extension.translate"'):]
    row = row[:row.index("</select>")]
    assert 'value="ANTHROPIC_API_KEY" data-service="anthropic"' in row
    assert 'value="ACME_API_KEY" data-service="" data-custom="yes"' in row
    assert 'id="purposes-form"' in page and 'data-purpose-key="purpose_key.my_extension.translate"' in page


@pytest.mark.ckan_config(P + "api_base", "https://ai.example.org/v1")
def test_with_an_own_ai_server_the_page_tells_the_script_to_leave_the_keys_alone(app):
    """Every key goes to the AI server of one's own, so the script must not pick a known service's key for a row."""
    page = app.get("/ckan-admin/ai", headers=_headers()).body
    form = page[page.index('id="purposes-form"'):]
    assert 'data-api-base="yes"' in form[:form.index(">")]


# --- an overview of the purposes (API 3, 0.3.0) --------------------------------------------------------------------------

def test_describe_says_whether_a_purpose_has_a_model_of_its_own():
    assert api.describe("my_extension", "translate")["source"] == "main"
    assert api.describe()["source"] == "main"
    purposes.save("my_extension", "translate", "anthropic/claude-haiku-4-5", "ANTHROPIC_API_KEY")
    assert api.describe("my_extension", "translate")["source"] == "purpose"
    assert api.describe("my_extension", "review")["source"] == "main"
    # A choice that cannot be used is still the sysadmin's choice: not reported as the default model.
    settings.write_row(purposes.row_key("my_extension", "review"), "not json")
    broken = api.describe("my_extension", "review")
    assert broken["model"] == "" and broken["source"] == "purpose"


def test_an_extension_can_give_its_name_for_the_page():
    assert purposes.consumer_name("my_extension") == "my_extension"
    api.declare_purposes("my_extension", {}, name=lambda: "My extension")
    assert purposes.consumer_name("my_extension") == "My extension"
    assert purposes.label("my_extension", "translate") == "Translation"   # the purposes declared before stay


def test_testing_all_purposes_calls_once_per_model_and_key_and_saves_nothing(monkeypatch):
    from ckan.tests import factories, helpers

    # review and landing share the default model and key: one call for both; summary cannot be read: no call.
    api.declare_purposes("my_extension", {"landing": "Landing pages", "summary": "Summaries"})
    purposes.save("my_extension", "translate", "anthropic/claude-haiku-4-5", "ANTHROPIC_API_KEY")
    settings.write_row(purposes.row_key("my_extension", "summary"), "not json")
    seen = []

    class Client:
        def __init__(self, model):
            self.model = model

        def structured(self, *args, **kwargs):
            seen.append(self.model)
            if self.model.startswith("anthropic/"):
                raise api.AIError("refused", status_code=401)
            return type("R", (), {"data": {"answer": "Paris"}})()

    monkeypatch.setattr(ConnectionSettings, "client", lambda self, consumer, **o: Client(self.model))
    found = helpers.call_action("ai_connector_test_purposes", {"user": factories.Sysadmin()["name"]})
    by_purpose = {r["purpose"]: r for r in found}
    assert sorted(seen) == ["anthropic/claude-haiku-4-5", "gemini/default-model"]   # two calls for four purposes
    for shared in ("review", "landing"):
        assert by_purpose[shared]["success"] and by_purpose[shared]["source"] == "main"
        assert by_purpose[shared]["model"] == "gemini/default-model"
    assert not by_purpose["translate"]["success"] and by_purpose["translate"]["source"] == "purpose"
    assert "key" in by_purpose["translate"]["hint"]
    assert not by_purpose["summary"]["success"] and "Summaries" in by_purpose["summary"]["error"]
    assert purposes.choice("my_extension", "translate") == {"model": "anthropic/claude-haiku-4-5",
                                                            "api_key_env": "ANTHROPIC_API_KEY"}


def test_testing_all_purposes_is_for_sysadmins_only():
    from ckan.tests import factories, helpers

    with pytest.raises(toolkit.NotAuthorized):
        helpers.call_action("ai_connector_test_purposes", {"user": factories.User()["name"], "ignore_auth": False})


def test_the_page_shows_each_purposes_model_and_tests_them_all(app, monkeypatch):
    api.declare_purposes("my_extension", {}, name="My extension")
    purposes.save("my_extension", "translate", "anthropic/claude-haiku-4-5", "ANTHROPIC_API_KEY")
    headers = _headers()
    page = app.get("/ckan-admin/ai", headers=headers).body
    assert "My extension" in page and "Models of their own: 1 of 2" in page
    assert "Uses the default model (gemini/default-model)" in page and "A model of its own" in page
    calls = []

    class Client:
        def __init__(self, model):
            self.model = model

        def structured(self, *args, **kwargs):
            calls.append(self.model)
            return type("R", (), {"data": {"answer": "Paris"}})()

    monkeypatch.setattr(ConnectionSettings, "client", lambda self, consumer, **o: Client(self.model))
    # What is in the fields is tested (typed, not saved), and nothing is saved; the typed value stays in its field.
    page = app.post("/ckan-admin/ai", headers=headers, data={
        "step": "save_purposes", "purposes_test_all": "1",
        "purpose_model.my_extension.translate": "anthropic/claude-haiku-4-5", "purpose_key.my_extension.translate": "",
        "purpose_model.my_extension.review": "anthropic/claude-sonnet-4-5", "purpose_key.my_extension.review": ""}).body
    settings.forget_rows()
    assert sorted(calls) == ["anthropic/claude-haiku-4-5", "anthropic/claude-sonnet-4-5"]
    assert "All 2 purposes answered." in page and page.count("✓") == 2
    assert 'value="anthropic/claude-sonnet-4-5"' in page
    assert purposes.choice("my_extension", "review") is None


def test_testing_all_purposes_never_sends_a_key_to_another_services_model(monkeypatch):
    """The real path (client and key not replaced): a row written with another service's key fails before any call."""
    from ckan.tests import factories, helpers

    from ckanext.ai_connector import client as client_module

    sent = []
    monkeypatch.setattr(client_module.AIClient, "structured", lambda self, *a, **k: sent.append(self.model) or type("R", (), {"data": {"answer": "Paris"}})())
    settings.write_row(purposes.row_key("my_extension", "translate"),
                       '{"model": "anthropic/claude-haiku-4-5", "api_key_env": "GEMINI_API_KEY"}')
    found = {r["purpose"]: r for r in helpers.call_action("ai_connector_test_purposes",
                                                          {"user": factories.Sysadmin()["name"]})}
    assert not found["translate"]["success"] and "GEMINI_API_KEY" in found["translate"]["error"]
    assert sent == ["gemini/default-model"]   # only the review, with the default model


def test_the_page_says_so_when_there_is_no_purpose_to_test(app):
    purposes._declared.clear()
    purposes.save("gone_extension", "summary", "anthropic/claude-haiku-4-5", "ANTHROPIC_API_KEY")
    page = app.post("/ckan-admin/ai", headers=_headers(), data={"step": "save_purposes", "purposes_test_all": "1",
                                                                 "purpose_model.gone_extension.summary": "anthropic/claude-haiku-4-5",
                                                                 "purpose_key.gone_extension.summary": ""}).body
    assert "nothing to test" in page and "scrollIntoView" in page


def test_testing_all_purposes_checks_typed_values_as_a_save_would_and_sends_nothing_for_them(app, monkeypatch):
    calls = []
    monkeypatch.setattr(ConnectionSettings, "client", lambda self, consumer, **o: calls.append(self.model) or (_ for _ in ()).throw(api.AIError("stop")))
    page = app.post("/ckan-admin/ai", headers=_headers(), data={
        "step": "save_purposes", "purposes_test_all": "1",
        "purpose_model.my_extension.translate": "anthropic/claude-haiku-4-5",
        "purpose_key.my_extension.translate": "GEMINI_API_KEY",            # another service's key
        "purpose_model.my_extension.review": "", "purpose_key.my_extension.review": ""}).body
    assert calls == ["gemini/default-model"]   # only the review, on the default model
    assert "1 of 2 purposes did not answer" not in page and "2 of 2 purposes did not answer" in page


def test_the_section_is_there_without_purposes_and_saving_comes_back_to_it(app):
    headers = _headers()
    purposes._declared.clear()
    page = app.get("/ckan-admin/ai", headers=headers).body
    assert 'id="purposes"' in page and "No installed extension offers purposes of its own yet." in page
    assert "Default model" in page
    api.declare_purposes("my_extension", {"translate": "Translation"})
    reply = app.post("/ckan-admin/ai", headers=headers, follow_redirects=False, data={
        "step": "save_purposes", "purpose_model.my_extension.translate": "anthropic/claude-haiku-4-5",
        "purpose_key.my_extension.translate": ""})
    assert reply.status_code == 302 and reply.headers["Location"].endswith("?saved=purposes#purposes")
    page = app.get("/ckan-admin/ai?saved=purposes", headers=headers).body
    section = page.split('id="purposes"')[1]
    assert "The models for the purposes are saved and apply now." in section and 'data-purpose-clear="purpose_model.my_extension.translate"' in section


def test_with_several_extensions_each_has_its_own_test_button(app, monkeypatch):
    api.declare_purposes("other_extension", {"summary": "Summaries"}, name="Other extension")
    page = app.get("/ckan-admin/ai", headers=_headers()).body
    assert 'name="purposes_test_all" value="other_extension"' in page and 'value="my_extension"' in page
    calls = []

    class Client:
        model = None

        def structured(self, *a, **k):
            calls.append(1)
            return type("R", (), {"data": {"answer": "Paris"}})()

    monkeypatch.setattr(ConnectionSettings, "client", lambda self, consumer, **o: Client())
    page = app.post("/ckan-admin/ai", headers=_headers(), data={
        "step": "save_purposes", "purposes_test_all": "other_extension", "purpose_model.other_extension.summary": "",
        "purpose_model.my_extension.translate": "", "purpose_model.my_extension.review": ""}).body
    assert "The purpose answered." in page and page.count("✓") == 1
    # The answer is shown at that extension, and the page goes back there, not to the top of the section.
    group, answer = page.index('id="purpose-group.other_extension"'), page.index("The purpose answered.")
    following = page.find('id="purpose-group.', group + 1)
    assert group < answer and (following == -1 or answer < following)
    assert 'document.getElementById("purpose-group.other_extension")' in page


def test_a_rows_test_with_an_empty_field_tests_the_default_model_on_the_row(app, monkeypatch):
    seen = []

    def client(self, consumer, **options):
        seen.append(self.model)
        raise api.AIError("stop here")

    monkeypatch.setattr(ConnectionSettings, "client", client)
    page = app.post("/ckan-admin/ai", headers=_headers(), data={
        "step": "save_purposes", "purpose_test": "my_extension.translate",
        "purpose_model.my_extension.translate": "", "purpose_key.my_extension.translate": ""}).body
    assert seen == ["gemini/default-model"]
    assert 'document.getElementById("purpose-row.my_extension.translate")' in page   # a working script, not &#34;


def test_a_row_says_when_its_field_differs_from_what_is_saved(app, monkeypatch):
    from ckanext.ai_connector import client as client_module

    def refused(self, *a, **k):
        raise api.AIError("x", status_code=404)

    monkeypatch.setattr(client_module.AIClient, "structured", refused)
    page = app.post("/ckan-admin/ai", headers=_headers(), data={
        "step": "save_purposes", "purpose_test": "my_extension.translate",
        "purpose_model.my_extension.translate": "gemini/gemini-2.5-flash-lite", "purpose_key.my_extension.translate": "",
        "purpose_model.my_extension.review": "", "purpose_key.my_extension.review": ""}).body
    translate = page.split('id="purpose-row.my_extension.translate"')[1].split('id="purpose-row.')[0]
    review = page.split('id="purpose-row.my_extension.review"')[1].split('id="purpose-row.')[0]
    def note(html):
        return html.split("data-purpose-unsaved")[1].split(">")[0]

    assert "hidden" not in note(translate) and "hidden" in note(review)
    assert "no longer offers it" in translate   # a retired model is named as a possible reason for a 404



# --- after the review of 2026-11-21 (second round) ----------------------------------------------------------------------

def _sent(monkeypatch):
    """The real path (client and key not replaced); only the call to the service is stopped and recorded."""
    from ckanext.ai_connector import client as client_module

    sent = []
    monkeypatch.setattr(client_module.AIClient, "structured",
                        lambda self, *a, **k: sent.append(self.model) or type("R", (), {"data": {"answer": "Paris"}})())
    return sent


def _test_all(choices, **extra):
    from ckan.tests import factories, helpers

    return {r["purpose"]: r for r in helpers.call_action("ai_connector_test_purposes", {"user": factories.Sysadmin()["name"]},
                                                         choices=choices, **extra)}


def test_a_typed_model_without_a_key_or_with_a_key_outside_the_allowlist_sends_nothing(monkeypatch):
    sent = _sent(monkeypatch)
    monkeypatch.setenv("SOME_OTHER_SECRET", "a-secret-that-is-not-an-ai-key-0042")
    found = _test_all({"my_extension.translate": {"model": "groq/llama-x", "api_key_env": ""},
                       "my_extension.review": {"model": "gemini/other", "api_key_env": "SOME_OTHER_SECRET"}})
    assert sent == []
    assert not found["translate"]["success"] and "Choose the API key" in found["translate"]["error"]
    assert not found["review"]["success"]


def test_a_saved_choice_that_cannot_be_read_fails_also_with_an_empty_field(app, monkeypatch):
    sent = _sent(monkeypatch)
    settings.write_row(purposes.row_key("my_extension", "review"), "not json")
    page = app.post("/ckan-admin/ai", headers=_headers(), data={
        "step": "save_purposes", "purposes_test_all": "1",
        "purpose_model.my_extension.translate": "", "purpose_key.my_extension.translate": "",
        "purpose_model.my_extension.review": "", "purpose_key.my_extension.review": ""}).body
    assert "1 of 2 purposes did not answer" in page and sent == ["gemini/default-model"]
    page = app.post("/ckan-admin/ai", headers=_headers(), data={
        "step": "save_purposes", "purpose_test": "my_extension.review",
        "purpose_model.my_extension.review": "", "purpose_key.my_extension.review": ""}).body
    assert "cannot be read" in page and sent == ["gemini/default-model"]   # no call for the row's own Test


def test_choices_of_the_wrong_shape_are_a_validation_error():
    with pytest.raises(toolkit.ValidationError):
        _test_all(["my_extension.translate"])
    with pytest.raises(toolkit.ValidationError):
        _test_all({"my_extension.translate": "gemini/x"})


@pytest.mark.parametrize("choices", [
    [],                                                           # not empty choices: the wrong type
    {"my_extension.translate": {"model": False}},
    {"my_extension.translate": {"model": 0}},
    {"my_extension.translate": {"model": "", "api_key_env": []}},
])
def test_values_of_the_wrong_type_are_an_error_and_start_no_call(monkeypatch, choices):
    # Review 2026-12-13: false, 0 and [] became an empty text, the default model, and a paid call.
    sent = _sent(monkeypatch)
    with pytest.raises(toolkit.ValidationError):
        _test_all(choices)
    assert sent == []


def test_before_any_key_the_section_says_to_set_up_the_default_model_first(app, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    page = app.get("/ckan-admin/ai", headers=_headers()).body
    assert "Set up the default model above first" in page and 'name="purpose_model.my_extension.translate"' not in page


def test_a_stored_key_counts_as_in_use_when_a_purpose_uses_it():
    from ckanext.ai_connector import views
    assert keys.in_use("GEMINI_API_KEY")   # the connection's
    assert not keys.in_use("ANTHROPIC_API_KEY")
    purposes.save("my_extension", "translate", "anthropic/claude-haiku-4-5", "ANTHROPIC_API_KEY")
    assert keys.in_use("ANTHROPIC_API_KEY")   # a purpose's: a new key applies at once there too


@pytest.mark.ckan_config(P + "model", "gemini/gemini-3.5-flash-lite")
@pytest.mark.ckan_config(P + "api_key_env", "GEMINI_API_KEY")
def test_a_purpose_is_chosen_through_its_action_with_the_same_checks_as_the_page():
    """Issue #2: the purposes can be set from a script; the one check (purposes.check_choice) applies."""
    from ckan.tests import factories, helpers

    sysadmin = factories.Sysadmin()

    def update(**data):
        return helpers.call_action("ai_connector_purpose_update", context={"user": sysadmin["name"], "ignore_auth": False},
                                   **data)

    purposes.declare("my_ext", {"translate": "Translation"})
    found = update(consumer="my_ext", purpose="translate", model="anthropic/claude-haiku-4-5")
    assert found["api_key_env"] == "ANTHROPIC_API_KEY"   # without a key: the model's service's
    with pytest.raises(toolkit.ValidationError) as error:
        update(consumer="my_ext", purpose="translate", model="anthropic/claude-haiku-4-5", api_key_env="GEMINI_API_KEY")
    assert "model" in error.value.error_dict   # never a key of another service
    with pytest.raises(toolkit.ValidationError) as error:
        update(consumer="My Ext", purpose="translate", model="gemini/x")
    assert "purpose" in error.value.error_dict
    assert update(consumer="my_ext", purpose="translate", model="") == {
        "consumer": "my_ext", "purpose": "translate", "model": "", "api_key_env": ""}
    assert purposes.choice("my_ext", "translate") is None


def test_a_typed_model_of_blanks_is_the_default_model_and_a_non_text_is_refused(monkeypatch):
    """From a review of 0.3.8 (K7): the source was decided before the blanks were taken away, and a number became text."""
    sent = _sent(monkeypatch)
    found = _test_all({"my_extension.translate": {"model": "   ", "api_key_env": ""}})
    assert found["translate"]["source"] == "main" and "gemini/default-model" in sent
    with pytest.raises(toolkit.ValidationError):
        _test_all({"my_extension.translate": {"model": 42, "api_key_env": ""}})


def test_a_test_never_waits_the_full_time_limit_of_a_call(monkeypatch):
    """From a review of 0.3.8 (C5): the tests run inside the request, one after another."""
    from ckanext.ai_connector import client as client_module

    limits = []
    monkeypatch.setattr(client_module.AIClient, "structured", lambda self, *a, **k: limits.append(self.timeout_seconds)
                        or type("R", (), {"data": {"answer": "Paris"}})())
    monkeypatch.setitem(toolkit.config, "ckanext.ai_connector.timeout_seconds", "300")
    settings.forget_rows()
    _test_all({})
    assert limits and max(limits) <= 30
