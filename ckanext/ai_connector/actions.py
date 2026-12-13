"""Actions for sysadmins: everything the settings page does, also from a script or ``ckan api action``.

Each action has an auth function of the same name. By default each of them asks ``ai_connector_settings`` (sysadmins
only), so one plugin can open the whole page to others by chaining that one, or one operation (testing, say) by chaining
its own. No action returns or logs a key.
"""

import logging
import time
from dataclasses import replace

from ckan import authz
from ckan.plugins import toolkit

from ckanext.ai_connector import keys, settings
from ckanext.ai_connector.client import AIError
from ckanext.ai_connector.connection import ConnectionSettings
from ckanext.ai_connector.localization import _

log = logging.getLogger(__name__)

# A small task every model can do, as JSON (so that the strict answer shape is tried too).
_TEST_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"],
                "additionalProperties": False}
_TEST_MESSAGES = [{"role": "user", "content": 'What is the capital of France? Answer with JSON: {"answer": "<the city>"}.'}]


def _text(value):
    """A validator: a text (a JSON number or list is not a model or a key's name)."""
    if not isinstance(value, str):
        raise toolkit.Invalid(_("Give a text."))
    return value.strip()


def _text_or_number(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise toolkit.Invalid(_("Give a number of seconds."))
    return str(value).strip()


def _validated(data_dict, schema):
    """``data_dict`` checked against a navl schema; ValidationError with the field names as keys."""
    data, errors = toolkit.navl_validate(dict(data_dict or {}), schema)
    if errors:
        raise toolkit.ValidationError(errors)
    return data


def _connection_schema(*names):
    ignore_missing = toolkit.get_validator("ignore_missing")
    return {name: [ignore_missing, _text_or_number if name.endswith("_seconds") else _text] for name in names}


def settings_with(data_dict):
    """The connection in use, with submitted (unsaved) values on top, and a key in ``api_key`` (not yet saved) if one is
    given. Raises ValidationError for a key variable outside the allowlist or a key that cannot be one."""
    for name in ("model", "api_key_env", "api_key"):   # the timeouts may be numbers
        if data_dict.get(name) is not None and not isinstance(data_dict[name], str):   # e.g. a number or a list in JSON
            raise toolkit.ValidationError({name: [_("Give a text.")]})
    with settings.reading():
        values = settings.current()   # saved values before the server's, as in use
        for name in settings.FIELDS:
            submitted = data_dict.get(name)
            if submitted not in (None, ""):
                values[name] = submitted
        if data_dict.get("api_key_env") and data_dict["api_key_env"] not in keys.allowed_key_envs():
            raise toolkit.ValidationError({"api_key_env": [_("Choose one of the allowed keys.")]})
        current = ConnectionSettings.from_values(values)
        key = (data_dict.get("api_key") or "").strip()
        if key:
            keys.check_key(current.api_key_env, key)
            current = replace(current, api_key=key)
        return current.with_stored_key()


def _status_hint(code):
    """What the sysadmin can do about the most common answers of an AI service, so that a key that is wrong does not read
    as a service that cannot be reached."""
    if code in (401, 403):
        return _("The AI service did not accept the key. Check that the key is right and that it is for the service of "
                 "the model.")
    if code == 404:
        # Also a model the service has retired (Google first closes old models to new accounts, while still listing them).
        return _("The AI service does not know the model, no longer offers it (old models are retired, sometimes first for "
                 "new accounts), or the key does not give access to it. Check the name, or choose a newer model.")
    if code in (408, 504):
        return _("The AI service did not answer within the time limit. Choose a faster model (for example one called "
                 "\"lite\" or \"mini\"), or raise the time limit for an ordinary call.")
    if code in (500, 502, 503):
        return _("The AI service is overloaded or down for the moment; it is not the settings. Try again in a while.")
    if code == 429:
        return _("The AI service refused more calls for now (too many calls, or the account's quota is used up). Try again "
                 "later, or check the account at the service.")
    return ""


def ai_connector_test(context, data_dict):
    """Try the connection with one small call, using the submitted values on top of the effective ones, without saving
    them. Never returns the key: only whether the call worked, how long it took, the answer, or the kind of error."""
    toolkit.check_access("ai_connector_test", context, data_dict)
    data_dict = _validated(data_dict, _connection_schema(*settings.FIELDS, "api_key"))
    try:
        current = settings_with(data_dict)
    except AIError as error:
        return {"success": False, "error": str(error)}
    return _try(current)


TEST_TIMEOUT_SECONDS = 30


def _try(current):
    """One small call with a connection: whether it worked, how long it took, the answer, or the kind of error."""
    try:
        # A test runs inside the request, one model after another: never the full time limit of a real call.
        client = current.client("ai_connector_test", max_attempts=1,
                                timeout_seconds=min(current.timeout_seconds, TEST_TIMEOUT_SECONDS))
    except AIError as error:
        return {"success": False, "error": str(error), "model": current.model}
    start = time.monotonic()
    try:
        answer = client.structured(_TEST_MESSAGES, _TEST_SCHEMA, name="connection_test", temperature=0.1).data
    except AIError as error:
        # The service's error type helps a sysadmin find the cause; a daily limit's sentence already says it all.
        detail = "" if error.error_type == "UsageLimit" else (error.error_type or "")
        if error.status_code:
            detail += " (%s)" % error.status_code
        return {"success": False, "error": str(error), "hint": _status_hint(error.status_code), "detail": detail,
                "model": current.model}
    return {"success": True, "model": current.model, "answer": str(answer.get("answer") or ""),
            "seconds": round(time.monotonic() - start, 1)}


def ai_connector_test_purposes(context, data_dict):
    """Try the model every declared purpose uses: its own, or the default connection's. One small call per model and key
    (purposes that share them share the answer); nothing is saved. ``consumer`` limits it to one extension's purposes, and
    ``choices`` (``{"consumer.purpose": {"model", "api_key_env"}}``, the values typed on the page) are tried instead of
    the saved ones; an empty model there is the default model. A list in the order of the page, each with ``consumer``,
    ``purpose``, ``label``, ``source`` ("purpose", or "main" for the default model) and the result of a test."""
    from ckanext.ai_connector import purposes

    toolkit.check_access("ai_connector_test_purposes", context, data_dict)
    # A missing value is no choices; a value of the wrong type is an error, also an empty one (review 2026-12-13).
    choices = data_dict.get("choices")
    choices = {} if choices is None else choices
    if not isinstance(choices, dict) or not all(isinstance(c, dict) for c in choices.values()):
        raise toolkit.ValidationError({"choices": [_("Give the choices as {\"consumer.purpose\": {\"model\": ..., \"api_key_env\": ...}}.")]})
    try:
        # Texts only, stripped before anything is decided from them (an empty model is the default model).
        choices = {name: {field: "" if choice.get(field) is None else _text(choice[field]) for field in ("model", "api_key_env")}
                   for name, choice in choices.items()}
    except toolkit.Invalid as error:
        raise toolkit.ValidationError({"choices": [error.error]})
    only = data_dict.get("consumer")
    tried, results = {}, []
    rows = [(consumer, purpose) for consumer, declared in purposes.declared().items() for purpose in declared
            if not only or consumer == only]
    for consumer, purpose in sorted(rows, key=lambda r: (r[0], purposes.label(*r).lower())):
        typed = choices.get("%s.%s" % (consumer, purpose))
        row = {"consumer": consumer, "purpose": purpose, "label": purposes.label(consumer, purpose),
               "source": ("purpose" if typed.get("model") else "main") if typed is not None
               else purposes.source(consumer, purpose)}
        if typed is not None and typed["model"]:
            # Typed, not saved: checked as a save checks it (purposes.check_choice), before anything is sent.
            try:
                checked = purposes.check_choice(typed["model"], typed["api_key_env"])
            except toolkit.Invalid as error:
                results.append(dict(row, success=False, error=error.error, model=typed["model"]))
                continue
            typed = {"model": checked[0], "api_key_env": checked[1]}
        try:
            current = ConnectionSettings.for_purpose(consumer, purpose, choice=typed)
        except AIError as error:
            results.append(dict(row, success=False, error=str(error), model=""))
            continue
        pair = (current.model, current.api_key_env, current.api_base)
        if pair not in tried:
            tried[pair] = _try(current)
        results.append(dict(row, **tried[pair]))
    return results


def ai_connector_settings_update(context, data_dict):
    """Save the connection: any of ``model``, ``api_key_env``, ``timeout_seconds`` and ``page_read_timeout_seconds``.
    A value equal to the server's configuration is not stored (and one stored before is forgotten); an empty ``model``
    leaves the server's. The model and the key must be of the same service (the key is sent to the model's service).
    Returns the settings as the page shows them: per setting the value in use, the server's and whether it is saved."""
    toolkit.check_access("ai_connector_settings_update", context, data_dict)
    from ckanext.ai_connector.connection import pairing_error

    submitted = _validated(data_dict, _connection_schema(*settings.FIELDS))
    submitted = {name: submitted[name] for name in settings.FIELDS if name in submitted}
    mismatch = pairing_error(*(settings.after_save(name, submitted) for name in settings.PAIRED), settings.value("api_base"))
    if mismatch:
        raise toolkit.ValidationError({"api_key_env": [mismatch]})
    settings.save(submitted)
    return {"settings": settings.overview()}


def ai_connector_reset(context, data_dict):
    """Forget the connection settings saved in the interface; the server's apply again. Keys entered on the page stay.
    ``names`` (optional) limits it to some of the settings."""
    toolkit.check_access("ai_connector_reset", context, data_dict)
    names = data_dict.get("names")
    if names is None:
        names = list(settings.FIELDS)
    if not isinstance(names, list) or not all(name in settings.FIELDS for name in names):
        raise toolkit.ValidationError({"names": [_("Give a list of settings: {names}.").format(names=", ".join(settings.FIELDS))]})
    from ckanext.ai_connector.connection import pairing_error

    # As when saving: the model and the key that would apply afterwards must be of the same service. Setting back only
    # one of them could pair a model of one service with the key of another (review 2026-12-13).
    after = [settings.server_default(name) or settings.DEFAULTS.get(name, "") if name in names else settings.value(name)
             for name in settings.PAIRED]
    mismatch = pairing_error(*after, settings.value("api_base")) if set(names) & set(settings.PAIRED) else ""
    if mismatch:
        raise toolkit.ValidationError({"names": [mismatch]})
    settings.reset(names)
    return {"reset": names}


def ai_connector_key_create(context, data_dict):
    """Store an API key, encrypted: ``name`` is a known service's variable (``ANTHROPIC_API_KEY``) or a name of your own
    ending in ``_API_KEY`` for another service, and ``key`` the key. A key for a variable already in use replaces it at
    once. Returns ``name`` and ``in_use`` (whether the connection or a purpose reads it), never the key."""
    toolkit.check_access("ai_connector_key_create", context, data_dict)
    # An empty name or key gets keys.py's own sentence (what a name or a key looks like), not "Missing value".
    empty = toolkit.get_validator("default")("")
    data = _validated(data_dict, {"name": [empty, _text], "key": [empty, _text]})
    try:
        keys.add_custom_key(data["name"], data["key"], user=context.get("user") or "")
    except toolkit.ValidationError as error:
        # keys.py names the page's fields; the action's are name and key.
        names = {"custom_name": "name", "custom_key": "key"}
        raise toolkit.ValidationError({names.get(field, field): messages for field, messages in error.error_dict.items()})
    name = data["name"].strip().upper()
    return {"name": name, "in_use": keys.in_use(name)}


def ai_connector_key_delete(context, data_dict):
    """Remove a key stored on the page: for a name of your own also the name (not while the connection or a purpose
    chooses it), for a known service's variable the stored key (the server's environment may still hold one). Returns
    ``name`` and ``removed``: ``"name_and_key"`` or ``"key"``."""
    toolkit.check_access("ai_connector_key_delete", context, data_dict)
    name = _validated(data_dict, {"name": [toolkit.get_validator("not_empty"), _text]})["name"]
    if keys.is_custom_key(name):
        try:
            keys.remove_custom_key(name, user=context.get("user") or "")
        except toolkit.ValidationError as error:
            raise toolkit.ValidationError({"name": [m for messages in error.error_dict.values() for m in messages]})
        return {"name": name, "removed": "name_and_key"}
    if name not in keys.allowed_key_envs():
        raise toolkit.ValidationError({"name": [_("There is no such key.")]})
    keys.remove_key(name)
    return {"name": name, "removed": "key"}


def ai_connector_purpose_update(context, data_dict):
    """Choose the model for one of a consumer's purposes: ``consumer``, ``purpose``, ``model`` and, optionally,
    ``api_key_env`` (without it, the key of the model's service). An empty ``model`` removes the choice, and the purpose
    uses the default connection again. Returns the choice as stored (``model`` and ``api_key_env``, empty when removed)."""
    toolkit.check_access("ai_connector_purpose_update", context, data_dict)
    from ckanext.ai_connector import purposes

    not_empty, ignore_missing = toolkit.get_validator("not_empty"), toolkit.get_validator("ignore_missing")
    data = _validated(data_dict, {"consumer": [not_empty, _text], "purpose": [not_empty, _text],
                                  "model": [ignore_missing, _text], "api_key_env": [ignore_missing, _text]})
    try:
        purposes.save(data["consumer"], data["purpose"], data.get("model", ""), data.get("api_key_env", ""))
    except purposes.PurposeError as error:
        raise toolkit.ValidationError({"purpose": [str(error)]})
    except toolkit.Invalid as error:
        raise toolkit.ValidationError({"model": [error.error]})
    found = purposes.choice(data["consumer"], data["purpose"]) or {}
    return {"consumer": data["consumer"], "purpose": data["purpose"], "model": found.get("model", ""),
            "api_key_env": found.get("api_key_env", "")}


@toolkit.side_effect_free
def ai_connector_status(context, data_dict):
    """What the connection needs and what is missing. Calls no AI service."""
    from ckanext.ai_connector import checks

    toolkit.check_access("ai_connector_status", context, data_dict)
    result = checks.run_checks()
    return {"ok": all(c["status"] != checks.ERROR for c in result), "checks": result}


def _days(value):
    """A validator: a number of days, from 1 to as many as are kept."""
    from ckanext.ai_connector import usage

    try:
        number = int(str(value).strip())
    except ValueError:
        number = 0
    if isinstance(value, bool) or not 1 <= number <= usage.KEEP_DAYS:
        raise toolkit.Invalid(_("Give a number of days from 1 to {most}.").format(most=usage.KEEP_DAYS))
    return number


def ai_connector_usage(context, data_dict):
    """What the AI calls spent: per day (UTC, today first, ``days`` of them, default 7), a row per consumer and purpose
    with ``calls``, ``failed`` and the token counts, and the day's totals; and the daily ``limits`` in force.
    ``available`` is False, with no days, when the counts cannot be read (Redis cannot be reached)."""
    from ckanext.ai_connector import usage

    toolkit.check_access("ai_connector_usage", context, data_dict)
    wanted = _validated(data_dict, {"days": [toolkit.get_validator("ignore_missing"), _days]}).get("days", 7)
    try:
        found = usage.days(wanted)
    except Exception as error:
        log.warning("AI usage could not be read: %s", type(error).__name__)
        return {"available": False, "days": [], "limits": usage.limits()}
    return {"available": True, "days": found, "limits": usage.limits()}


def ai_connector_limits_update(context, data_dict):
    """Set daily limits: any of ``calls_per_day``, ``tokens_per_day``, ``consumer_calls_per_day`` and
    ``consumer_tokens_per_day`` (a whole number from 1; empty removes that limit; the others stay). A call is refused
    before anything is sent once a limit is reached. Returns the ``limits`` now in force."""
    from ckanext.ai_connector import usage

    toolkit.check_access("ai_connector_limits_update", context, data_dict)
    found = usage.save_limits({name: data_dict[name] for name in usage.LIMITS if name in data_dict})
    log.info("AI usage limits set by %s: %s", context.get("user") or "-", found)
    return {"limits": found}


_ACTIONS = (ai_connector_test, ai_connector_test_purposes, ai_connector_settings_update, ai_connector_reset,
            ai_connector_key_create, ai_connector_key_delete, ai_connector_purpose_update, ai_connector_status,
            ai_connector_usage, ai_connector_limits_update)


def get_actions():
    return {action.__name__: action for action in _ACTIONS}


def ai_settings_auth(context, data_dict):
    """The settings page and, by default, every action here: sysadmins only (they pass every check)."""
    return {"success": False}


def _as_the_page(context, data_dict):
    """An action's own auth function: by default whatever ``ai_connector_settings`` says."""
    return authz.is_authorized("ai_connector_settings", context, data_dict)


def get_auth_functions():
    functions = {action.__name__: _as_the_page for action in _ACTIONS}
    functions["ai_connector_settings"] = ai_settings_auth
    return functions
