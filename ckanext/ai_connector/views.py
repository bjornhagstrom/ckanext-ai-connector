"""The AI settings page, for sysadmins: the connection every extension that uses AI shares.

The page reads the form, calls an action and renders: Save is ``ai_connector_settings_update``, Test ``ai_connector_test``
(nothing saved), Reset ``ai_connector_reset``, the keys ``ai_connector_key_create`` and ``ai_connector_key_delete``, the
purposes ``ai_connector_purpose_update`` and ``ai_connector_test_purposes``. Every step of the forms has its own small
function below. The page never shows a key, only which variable holds it, whether it is set and, for a long key, its last
four characters.
"""

import logging

from ckan.plugins import toolkit
from flask import Blueprint

from ckanext.ai_connector import checks, keys, purposes, settings
from ckanext.ai_connector.localization import _

log = logging.getLogger(__name__)

blueprint = Blueprint("ai_connector", __name__)


@blueprint.before_request
def _form_token_checked():
    """A form sent to this extension's pages carries CKAN's CSRF token, and it is checked here, the same on every CKAN
    version. As in CKAN, a request signed in with an API token is not checked (no cookie is involved), nor a site that
    has turned the check off (``WTF_CSRF_ENABLED``)."""
    from flask import current_app, g, request

    if request.method in ("GET", "HEAD", "OPTIONS") or g.get("login_via_auth_header"):
        return None
    csrf = current_app.extensions.get("csrf")
    if csrf is None or not current_app.config.get("WTF_CSRF_ENABLED", True):
        return None
    csrf.protect()   # a missing or wrong token: CKAN's 400 page
    return None


def _purpose_rows():
    """The purposes the page offers a model for: every declared one, and every stored choice (also one that no installed
    extension declares any more, so that it can be removed). Sorted by extension, then by label."""
    from ckanext.ai_connector.connection import ConnectionSettings

    stored = {(row["consumer"], row["purpose"]): row for row in purposes.saved()}
    names = set(stored)
    for consumer, declared in purposes.declared().items():
        names.update((consumer, purpose) for purpose in declared)
    default_model = ""
    try:
        default_model = ConnectionSettings.in_use().model
    except Exception:
        pass
    rows = []
    for consumer, purpose in names:
        row = stored.get((consumer, purpose)) or {}
        rows.append({"consumer": consumer, "purpose": purpose, "id": "%s.%s" % (consumer, purpose),
                     "label": purposes.label(consumer, purpose), "consumer_name": purposes.consumer_name(consumer),
                     "declared": purpose in purposes.declared().get(consumer, {}),
                     "model": row.get("model", ""), "api_key_env": row.get("api_key_env", ""),
                     "broken": bool(row.get("broken")), "default_model": default_model,
                     # The saved key is the one the model's service would get anyway: the form shows "the model's
                     # service's key", so that changing the model to another service changes the key with it.
                     "key_follows_model": bool(row.get("model")) and row.get("api_key_env") == purposes.key_for(row.get("model", ""))})
    return sorted(rows, key=lambda r: (r["consumer"], str(r["label"]).lower()))


def _key_service(name):
    """The known service a key variable belongs to, or "" (a key under a name of its own, or another name the server
    allows)."""
    return next((service for service, env in keys.PROVIDER_KEYS.items() if env == name), "")


def _context():
    user = toolkit.current_user
    return {"user": user.name if user.is_authenticated else ""}


def _form(name):
    return (toolkit.request.form.get(name) or "").strip()


def _messages(error):
    """Every message of a ValidationError, as one list (for a field of the page that has no counterpart in the action)."""
    return [message for messages in error.error_dict.values() for message in messages]


HERE = "ai_connector.settings_page"


class _Page:
    """What a step leaves for the page to show."""

    def __init__(self):
        self.form = {row["name"]: row["value"] for row in settings.overview()}
        self.errors = {}
        self.test = None
        self.confirm_reset = False
        self.purpose_tests = None
        self.focus_row = ""
        self.saved_row = ""   # a row's own Save: the confirmation is on that row
        self.tested_consumer = ""   # "Test the purposes of <extension>": its answer is shown at that extension


# --- the steps: each reads the form, calls an action, and returns a redirect or None (the page is shown with ``page``) --

def _remove_key(page, context):
    try:
        done = toolkit.get_action("ai_connector_key_delete")(dict(context), {"name": toolkit.request.form.get("key_name") or ""})
    except toolkit.ValidationError as error:
        page.errors = {"remove_key": _messages(error)}
        return None
    toolkit.h.flash_success(_("The key and its name are removed.") if done["removed"] == "name_and_key"
                            else _("The key entered here is removed."))
    return toolkit.redirect_to(HERE)


def _add_custom_key(page, context):
    if not toolkit.request.form.get("custom_confirm"):
        page.errors = {"custom_confirm": [_("Tick the box to confirm.")]}
        return None
    # A service chosen in the list is its variable; "Other service…" takes the name written beside it.
    service = toolkit.request.form.get("custom_service") or "other"
    written = _form("custom_name")
    if service != "other" and written:
        # Both fields show without the script: a name written beside a chosen service would be ignored.
        page.errors = {"custom_name": [_("A name of your own is only for “Other service…”. Choose that, or empty the name.")]}
        return None
    try:
        done = toolkit.get_action("ai_connector_key_create")(dict(context), {
            "name": written if service == "other" else service, "key": toolkit.request.form.get("custom_key") or ""})
    except toolkit.ValidationError as error:
        fields = {"name": "custom_name", "key": "custom_key"}
        page.errors = {fields.get(field, field): messages for field, messages in error.error_dict.items()}
        return None
    if done["in_use"]:
        # It replaces a key already in use (the connection's or a purpose's): it applies at once.
        toolkit.h.flash_success(_("The key is stored and is used at once, in place of the earlier one."))
    elif service == "other":
        toolkit.h.flash_success(_("The key is stored, but not in use yet. Next: choose it under “API key”, write the model, test the connection and Save."))
    else:
        toolkit.h.flash_success(_("The key is stored, but not in use yet. Next: choose a model of its service below, test the connection and Save."))
    return toolkit.redirect_to(HERE)   # at the top: the confirmation, and the model to choose next


def _save_purposes(page, context):
    # A row's own Save sends the whole form, but only that row is saved; the others keep what is typed in them.
    only = _form("purpose_save")
    failed, changes = {}, []
    for row in _purpose_rows():
        if only and row["id"] != only:
            continue
        model_name = _form("purpose_model." + row["id"])
        key_name = purposes.key_for(model_name, _form("purpose_key." + row["id"]))
        if not row["broken"] and model_name == row["model"] and (key_name == row["api_key_env"] or not model_name):
            continue   # unchanged (compared as resolved: "the model's service's key" is a key too; no model, no key)
        try:
            # Checked for every row before anything is saved: either all the rows are saved, or none.
            purposes.row_key(row["consumer"], row["purpose"])   # a stored row with a name that cannot be saved
            purposes.check_choice(model_name, key_name)
        except purposes.PurposeError as error:
            failed["purpose." + row["id"]] = [str(error)]
            continue
        except toolkit.Invalid as error:
            failed["purpose." + row["id"]] = [error.error]
            continue
        changes.append((row, model_name, key_name))
    for row, model_name, key_name in ([] if failed else changes):
        try:
            toolkit.get_action("ai_connector_purpose_update")(dict(context), {
                "consumer": row["consumer"], "purpose": row["purpose"], "model": model_name, "api_key_env": key_name})
        except toolkit.ValidationError as error:
            failed["purpose." + row["id"]] = _messages(error)
    if failed:
        page.errors = failed
        page.focus_row = only
        return None
    if only:
        # No redirect: the page is shown again with what is typed in the other rows, and goes back to this row.
        page.saved_row = only if changes else "unchanged:" + only
        page.focus_row = only
        return None
    # Back to the section, with the confirmation there (a flash message is at the top of the page).
    return toolkit.redirect_to(toolkit.h.url_for(HERE, saved="purposes") + "#purposes")


def _test_purpose(page, context):
    row_id = toolkit.request.form.get("purpose_test") or ""
    row = next((r for r in _purpose_rows() if r["id"] == row_id), None)
    if row is None:
        return None
    page.focus_row = row_id   # the page goes back to the row, also with an error
    model_name = _form("purpose_model." + row_id)
    key_name = purposes.key_for(model_name, _form("purpose_key." + row_id))
    if model_name and not key_name:
        # No key for this model's service: say so, and send nothing (never the default connection's key instead).
        page.errors = {"purpose." + row_id: [_("Choose the API key for this model.")]}
        return None
    if not model_name and row["broken"]:
        # The saved choice cannot be read: the purpose is refused in use, so the test says so, not the default model.
        page.errors = {"purpose." + row_id: [purposes.broken_reason(row["consumer"], row["purpose"])]}
        return None
    # An empty field is the default model: that is what the purpose uses, so that is what is tested.
    asked = {"model": model_name, "api_key_env": key_name} if model_name else {}
    try:
        page.test = toolkit.get_action("ai_connector_test")(dict(context), asked)
    except toolkit.ValidationError as error:
        page.errors = {"purpose." + row_id: _messages(error)}
        return None
    page.test["purpose"] = row["label"]
    page.test["purpose_id"] = row_id   # shown on the row, not at the top of the page
    return None


def _test_purposes(page, context):
    # What is in the fields, as the row's Test and "Test the connection" do; nothing is saved.
    choices = {}
    for row in _purpose_rows():
        model_name = _form("purpose_model." + row["id"])
        if row["broken"] and not model_name:
            continue   # the saved choice is tested as it is used: refused, not the default model
        choices[row["id"]] = {"model": model_name,
                              "api_key_env": purposes.key_for(model_name, _form("purpose_key." + row["id"]))}
    only = toolkit.request.form.get("purposes_test_all")
    page.tested_consumer = "" if only == "1" else (only or "")
    page.purpose_tests = {"%s.%s" % (r["consumer"], r["purpose"]): r
                          for r in toolkit.get_action("ai_connector_test_purposes")(
                              dict(context), {"choices": choices, "consumer": None if only == "1" else only})}
    return None


def _ask_reset(page, context):
    # A first click changes nothing: the page shows what goes and what replaces it, and asks again.
    page.confirm_reset = True
    return None


def _reset_confirmed(page, context):
    try:
        toolkit.get_action("ai_connector_reset")(dict(context), {"names": settings.resettable()})
    except toolkit.ValidationError as error:
        # The model and the key that would apply afterwards are of different services: nothing is set back.
        toolkit.h.flash_error(" ".join(_messages(error)))
        return toolkit.redirect_to(HERE)
    toolkit.h.flash_success(_("The AI settings from the server's configuration apply again."))
    return toolkit.redirect_to(HERE)


def _submitted():
    return {name: _form(name) for name in settings.FIELDS}


def _test(page, context):
    submitted = _submitted()
    page.form.update(submitted)
    try:
        page.test = toolkit.get_action("ai_connector_test")(dict(context), dict(submitted))
    except toolkit.ValidationError as error:
        page.errors = error.error_dict
        return None
    # The test saves nothing: say so when the fields differ from what applies, or no model is saved.
    page.test["unsaved"] = not settings.value("model") or any(
        submitted[name] and submitted[name] != settings.value(name) for name in settings.FIELDS)
    return None


def _save(page, context):
    submitted = _submitted()
    page.form.update(submitted)
    try:
        # Keys are added, replaced and removed under "API keys"; the connection only chooses one of them, and never one of
        # another service than the model (the action refuses it: the key would be sent there).
        toolkit.get_action("ai_connector_settings_update")(dict(context), dict(submitted))
    except toolkit.ValidationError as error:
        page.errors = error.error_dict
        return None
    toolkit.h.flash_success(_("The AI settings are saved and apply now."))
    return toolkit.redirect_to(HERE)


# The forms' steps (templates/ai_connector/settings.html; reset_confirmed is its confirmation of a reset). A missing or
# unknown step is refused (issue #2), never taken as Save.
def _save_limits(page, context):
    from ckanext.ai_connector import usage

    values = {name: toolkit.request.form.get("limit." + name, "") for name in usage.LIMITS}
    page.form.update({"limit." + name: value for name, value in values.items()})
    try:
        toolkit.get_action("ai_connector_limits_update")(dict(context), values)
    except toolkit.ValidationError as error:
        page.errors = {"limit." + name: messages for name, messages in error.error_dict.items()}
        return None
    toolkit.h.flash_success(_("The daily limits are saved and apply now."))
    return toolkit.redirect_to(toolkit.h.url_for(HERE) + "#usage")


_STEPS = {"test": _test, "save": _save, "reset": _ask_reset, "reset_confirmed": _reset_confirmed,
          "remove_key": _remove_key, "add_custom_key": _add_custom_key, "save_purposes": _save_purposes,
          "save_limits": _save_limits}


def _step():
    step = toolkit.request.form.get("step")
    if step == "save_purposes" and toolkit.request.form.get("purpose_test"):
        return _test_purpose   # the Test button of a row in the purposes' form
    if step == "save_purposes" and toolkit.request.form.get("purposes_test_all"):
        return _test_purposes   # "Test all purposes": the models in the fields, nothing is saved
    return _STEPS.get(step)


@blueprint.route("/ckan-admin/ai", methods=["GET", "POST"], strict_slashes=False)
def settings_page():
    context = _context()
    try:
        toolkit.check_access("ai_connector_settings", context, {})
    except toolkit.NotAuthorized:
        return toolkit.abort(403, _("Not authorized."))
    page = _Page()
    if toolkit.request.method == "POST":
        step = _step()
        if step is None:
            return toolkit.abort(400, _("Unknown form action."))
        response = step(page, context)
        if response is not None:
            return response
    return _render(page)


def _render(page):
    form, errors = page.form, page.errors
    rows = settings.overview()
    suggestions = keys.model_suggestions()
    key_rows = keys.key_status()
    for row in key_rows:
        row["service"] = _key_service(row["name"])   # for the purposes' rows: the key follows the model's service
    if not form.get("api_key_env"):
        # No key variable chosen anywhere (none saved here, none on the server) but a key is there: the page names it and
        # suggests a model of its service. With a model already chosen, only the key of that model's service: never one
        # that would be sent to another service.
        is_set = {row["name"] for row in key_rows if row.get("set")}
        if form.get("model"):
            wanted = keys.PROVIDER_KEYS.get(form["model"].split("/")[0])
            form["api_key_env"] = wanted if wanted in is_set else ""
        else:
            form["api_key_env"] = next((row["name"] for row in key_rows if row.get("set")), "")
    # No model yet: suggest one of the services whose key is set (the field shows it; nothing is saved until Save).
    recommended = "" if form.get("model") else keys.recommended_model(suggestions, form.get("api_key_env") or "")
    # The first time: no key anywhere and no AI server of one's own, so there is nothing to list models for yet.
    first_time = not any(row.get("set") for row in key_rows) and not settings.value("api_base")
    return toolkit.render("ai_connector/settings.html", {
        "checks": checks.run_checks(),
        "resettable": settings.resettable(),
        "confirm_reset": page.confirm_reset,
        "form": form,
        "errors": errors,
        "test": page.test,
        "rows": rows,
        "keys": key_rows,
        "key_services": keys.key_services(),
        "service_labels": keys.SERVICE_LABELS,
        # A suggested model per service with a key, for when the API key is changed on the page.
        "recommended_by_provider": {provider: keys.recommended_model(suggestions, env)
                                    for provider, env in keys.PROVIDER_KEYS.items()
                                    if keys.recommended_model(suggestions, env)},
        "first_time": first_time,
        "can_store_keys": keys.can_store_keys(),
        "suggestions": suggestions,
        # The saved model past its retirement date: the list leaves it out, so the page says why.
        "model_retired": _past(keys.retirement_date(form.get("model") or "")),
        "recommended": recommended,
        "provider_keys": keys.PROVIDER_KEYS,
        "library_version": keys.library_version(),
        "api_base": settings.value("api_base"),
        "purpose_rows": _purpose_rows(),
        "purpose_errors": any(name.startswith("purpose.") for name in errors),
        "purpose_tests": page.purpose_tests,
        "tested_consumer": page.tested_consumer,
        "purposes_saved": toolkit.request.args.get("saved") == "purposes",
        "focus_row": page.focus_row,
        "saved_row": page.saved_row,
        "submitted_purposes": dict(toolkit.request.form) if toolkit.request.method == "POST" else {},
        "usage": _usage(),
        "limit_errors": any(name.startswith("limit.") for name in errors),
    })


def _usage():
    """The last seven days' counts and the limits, for the section "Usage and limits"; ``days`` None when the counts
    cannot be read."""
    from ckanext.ai_connector import usage

    try:
        found = usage.days(7)
    except Exception as error:
        log.warning("AI usage could not be read: %s", type(error).__name__)
        found = None
    return {"days": found, "limits": usage.limits(), "names": usage.LIMITS}


def _past(date):
    """``date`` (YYYY-MM-DD) when it is today or earlier, else ""."""
    import datetime

    return date if date and date <= datetime.date.today().isoformat() else ""
