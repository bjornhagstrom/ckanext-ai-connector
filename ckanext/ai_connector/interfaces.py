"""The plugin interface for consumers of the AI connection (API version 4).

A consumer that must also run without the connector implements it conditionally::

    try:
        from ckanext.ai_connector.interfaces import IAIConnector
    except ImportError:
        IAIConnector = None

    class MyPlugin(plugins.SingletonPlugin):
        if IAIConnector is not None:
            plugins.implements(IAIConnector, inherit=True)

        def get_ai_purposes(self):
            return {"consumer": "my_extension", "name": _("My extension"), "purposes": {"translate": _("Translation")}}

The connector asks the loaded plugins (``PluginImplementations``) each time it needs the purposes, so a plugin that is not
loaded has no purposes on the settings page. ``api.declare_purposes()`` (API 2 and 3) keeps working beside it.
"""

from ckan.plugins.interfaces import Interface


class IAIConnector(Interface):
    """Declare purposes for the AI settings page, and take part in every AI call."""

    def get_ai_purposes(self):
        """What the plugin uses the AI for: ``{"consumer": "my_extension", "name": label, "purposes": {"translate": label,
        ...}}``, or a list of such dicts. A label is a text or a function returning it in the page's language; ``name``
        is optional. Names follow the same rules as ``api.declare_purposes()``; an entry that breaks them is left out
        and logged."""
        return []

    def before_ai_call(self, call):
        """Called before anything is sent, with a :class:`ckanext.ai_connector.client.CallInfo` (consumer, purpose,
        model, kind; never the prompt or the key). Raise ``api.AIError`` to refuse the call, for example when a limit is
        reached; its message goes to the consumer. Any other exception refuses the call too, with a general message."""

    def after_ai_call(self, call, error):
        """Called after every call that :meth:`before_ai_call` let through, with the same ``CallInfo``, now also holding
        ``success``, ``seconds``, ``attempts``, ``usage`` (the service's token counts, or None), ``error_type`` and
        ``status_code``, and the ``api.AIError`` raised (None when the call worked). For counting usage. An exception
        here is logged and does not change the call's outcome."""
