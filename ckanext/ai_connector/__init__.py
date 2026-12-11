import os

# LiteLLM fetches things from GitHub on its own: its model catalogue when it is first imported, and for Anthropic models
# a configuration of beta headers at the first call. The extension says that nothing is sent when nobody asks, and that
# a call goes only to the AI service, so it uses LiteLLM's bundled copies. An operator who wants the live ones sets the
# variables to False (issue #3).
os.environ.setdefault("LITELLM_OFFLINE_MODE", "true")
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
