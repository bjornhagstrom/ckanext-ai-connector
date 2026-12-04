"""What the connection needs, and what is missing. Calls no AI service and shows no key, only whether one is found.

Used by the settings page, the ``ai_connector_status`` action, ``ckan ai-connector doctor`` and ``api.unavailable_reason()``.
"""

import importlib.util
import os

from ckanext.ai_connector import keys, settings
from ckanext.ai_connector.localization import _

OK, WARN, ERROR = "ok", "warning", "error"


def _check(key, status, title, detail="", fix=""):
    return {"key": key, "status": status, "title": title, "detail": detail, "fix": fix}


def _installed(name):
    """The name and installed version of a library, as pip shows them."""
    try:
        from importlib.metadata import version

        return "%s %s" % (name, version(name))
    except Exception:
        return name


def _plugin_loaded():
    try:
        from ckan.plugins import plugin_loaded

        return plugin_loaded("ai_connector")
    except Exception:
        return False


# CKAN's Docker images (ckan-docker) write a new, random SECRET_KEY into ckan.ini in every new container unless the
# environment gives one (start_ckan.sh). Keys entered on the page are encrypted with a key derived from it.
DOCKER_START_SCRIPT = "/srv/app/start_ckan.sh"
# ckanext-envvars maps CKAN___SECRET_KEY to SECRET_KEY; a CKAN_SECRET_KEY would become "ckan_secret_key".
SECRET_ENV_NAMES = ("CKAN___SECRET_KEY",)


def _secret_checks():
    """A note when keys entered on the page would be lost at the next rebuild: in CKAN's Docker images without a
    SECRET_KEY from the environment. Says nothing about the key itself."""
    if not keys.can_store_keys() or not os.path.exists(DOCKER_START_SCRIPT):
        return []
    if any(os.environ.get(name) for name in SECRET_ENV_NAMES):
        return []
    return [_check("ai_secret", WARN, _("Portal secret"),
                   _("CKAN's Docker image draws a new SECRET_KEY in every new container unless the environment sets one, "
                     "so API keys entered on the AI settings page can no longer be read after a rebuild."),
                   _("Set CKAN___SECRET_KEY (and CKAN___WTF_CSRF_SECRET_KEY) in the environment, e.g. in .env."))]


def run_checks():
    from ckanext.ai_connector.client import capabilities_of

    checks = []
    if not _plugin_loaded():
        checks.append(_check("ai_plugin", ERROR, _("AI connection"), _("The ai_connector plugin is not switched on."),
                             _("Add ai_connector to ckan.plugins.")))
    else:
        checks.append(_check("ai_plugin", OK, _("AI connection"), _("The ai_connector plugin is on.")))
    missing = [name for name in ("litellm", "cryptography") if importlib.util.find_spec(name) is None]
    if missing:
        checks.append(_check("ai_library", ERROR, _("AI library"),
                             _("Software that the AI connection needs is not installed: {names}.").format(names=", ".join(missing)),
                             "pip install ckanext-ai-connector"))
    else:
        checks.append(_check("ai_library", OK, _("AI library"), ", ".join(_installed(name) for name in ("litellm", "cryptography"))))
    with settings.reading():
        model_name = settings.value("model")
        if not model_name:
            return checks + [_check("ai_model", WARN, _("Default model"), _("No AI model is set, so nothing that needs the AI works."),
                                    _("Choose a model on the AI settings page."))] + _secret_checks() + purpose_checks()
        detail = model_name
        if capabilities_of(model_name):
            detail += " (" + _("can read web pages itself") + ")"
        checks.append(_check("ai_model", OK, _("Default model"), detail))
        env = settings.value("api_key_env")
        row = next((r for r in keys.key_status() if r["name"] == env), None)
        api_base = settings.value("api_base")
    from ckanext.ai_connector.connection import pairing_error

    mismatch = pairing_error(model_name, env, api_base) if env else ""
    if not env:
        checks.append(_check("ai_key", ERROR, _("API key"), _("No key is chosen."), _("Choose a key on the AI settings page.")))
    elif env not in keys.allowed_key_envs():
        # Every call would be refused (ConnectionSettings.key): the allowlist was narrowed, or the row written some other way.
        checks.append(_check("ai_key", ERROR, _("API key"),
                             _("The key {name} is not one of the allowed keys. Choose another on the AI settings page.").format(
                                 name=env),
                             _("Choose a key on the AI settings page.")))
    elif mismatch:
        # Every call would be refused: the key belongs to another service than the model.
        checks.append(_check("ai_key", ERROR, _("API key"), mismatch,
                             _("Choose a model and a key of the same service on the AI settings page.")))
    elif row and row["unreadable"]:
        checks.append(_check("ai_key", ERROR, _("API key"), _("A stored key cannot be read (the portal's secret has changed)."),
                             _("Enter the key again on the AI settings page.")))
    elif row and row["set"]:
        where = _("entered on the settings page") if row["source"] == "page" else _("set on the server")
        checks.append(_check("ai_key", OK, _("API key"), "%s, %s" % (env, where)))
    elif api_base:
        checks.append(_check("ai_key", OK, _("API key"),
                             _("None needed: the AI server at {address} is set in the server's configuration. If it asks for a key, enter one on the AI settings page.").format(
                                 address=api_base)))
    else:
        checks.append(_check("ai_key", ERROR, _("API key"), _("No API key is found for the chosen key name."),
                             _("Enter a key on the AI settings page, or set it on the server.")))
    return checks + _secret_checks() + purpose_checks()


def purpose_checks():
    """One check per model chosen for a purpose that cannot be used, or that no installed extension declares."""
    from ckanext.ai_connector import purposes
    from ckanext.ai_connector.client import AIError
    from ckanext.ai_connector.connection import ConnectionSettings

    found = []
    with settings.reading():
        for row in purposes.saved():
            title = _("Model for {purpose}").format(purpose=row["label"])
            if row.get("broken"):
                found.append(_check("ai_purpose", ERROR, title, purposes.broken_reason(row["consumer"], row["purpose"]),
                                    _("Choose the model again on the AI settings page.")))
                continue
            if not row["declared"]:
                found.append(_check("ai_purpose", WARN, title,
                                    _("A model is chosen for {consumer}'s purpose {purpose}, which no installed extension "
                                      "declares.").format(consumer=row["consumer"], purpose=row["purpose"]),
                                    _("Remove the choice on the AI settings page, or ignore it.")))
                continue
            try:
                current = ConnectionSettings.for_purpose(row["consumer"], row["purpose"])
                if not current.model:
                    raise AIError(_("The AI model is missing from the configuration."))
                current.key()
            except AIError as error:
                found.append(_check("ai_purpose", ERROR, title, str(error),
                                    _("Choose a model and a key of the same service for it on the AI settings page.")))
    return found
