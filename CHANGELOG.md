# Changelog

All notable changes to this project will be documented in this file. The format
is based on Keep a Changelog, and the project follows Semantic Versioning.

## [0.4.2] - 2026-12-15

### Fixed

- The settings page suggests an OpenAI model again. LiteLLM's catalogue retires the three preferred OpenAI models
  (`gpt-5-mini` on 2026-12-11, `gpt-4.1-mini` and `gpt-4o-mini` on 2027-01-14), so from 2026-12-15 none was far enough
  from its date to be suggested. The first preference is now `openai/gpt-5.4-mini`, which has no retirement date.

### Changed

- The release workflow runs the tests on CKAN 2.10, 2.11 and 2.12 and the check of the imports from CKAN before it
  publishes to PyPI. Every action it runs is pinned to a commit.
- The tests that read the extension's log lines pass in any order. CKAN's logging configuration in `test.ini` disabled
  the extension's loggers, so a test passed or failed with the tests that ran before it.

## [0.4.1] - 2026-12-13

### Fixed

- A plugin that implements `IAIConnector` without `inherit=True` has only the methods it defines. Before, a plugin
  without `before_ai_call` made every AI call on the portal fail; now a method a plugin does not have is skipped
  (`get_ai_purposes`, `before_ai_call` and `after_ai_call`). `inherit=True` is still the way to implement it.

## [0.4.0] - 2026-12-13

From Blagoja Bozinovski's review of 0.3.7: issues #2, #5 and #6, and the first step of #4. API version 4.

### Added

- **An action for everything the page does (#2):** `ai_connector_settings_update`, `ai_connector_key_create`,
  `ai_connector_key_delete` and `ai_connector_purpose_update`, with validation schemas; `ai_connector_reset` takes an
  optional `names`. Keys, purposes and settings can now be set from a script or a deployment tool. No action returns or
  logs a key.
- **An auth function per action (#2),** named after it. Each asks `ai_connector_settings` by default (sysadmins only), so
  a plugin can open one operation to others without opening the whole page.
- **The plugin interface `IAIConnector` (#6, API 4):** `get_ai_purposes()` declares purposes, read from the loaded plugins
  each time, so a plugin that is not loaded has none on the page; `before_ai_call()` may refuse a call before anything is
  sent; `after_ai_call()` is told the outcome and the token counts. Both get a `CallInfo`, never the prompt or the key.
  `api.declare_purposes()` keeps working.
- **One log line per call (#4, first step):** consumer, purpose, model, kind, outcome, time, attempts and token counts, at
  INFO. `AIClient.purpose`.
- **Usage and daily limits (#4):** every call is counted per day in Redis (calls, failed calls and token counts per
  consumer and purpose, kept 35 days), shown on the settings page under "Usage and limits" and returned by the action
  `ai_connector_usage`. A sysadmin may set daily limits of calls and tokens, for the portal and for each extension
  (`ai_connector_limits_update`); once one is reached the next call is refused before anything is sent. Without Redis
  the calls go ahead, uncounted. Calls through `testing.fake_client` are not counted.

### Changed

- **The page's values are the extension's own rows (#5).** The four options are no longer CKAN runtime-config options:
  what the page saves is a row in `system_info` under the same key as before (saved values carry over), read at every
  request, and `toolkit.config` keeps the server's value. The extension no longer uses `app_globals._CONFIG_CACHE`, a
  hand-written `ckan.config_update` row or `app_globals.reset()`. `config_option_update` no longer sets these options;
  use `ai_connector_settings_update`.
- The settings page reads the form, calls an action and renders, one small function per step; a purpose's model and key
  are checked in one place.

### Fixed

- The forms on this extension's own pages are checked the same way on CKAN 2.10, 2.11 and 2.12.
- Setting back only the time limits is not refused because of the model and key, and a refused reset on the settings
  page is shown as a message instead of an error page.
- `ai_connector_reset` refuses to set back the model or the key alone when that would pair a model of one service with
  the key of another, as saving does. Before, the reset succeeded and the next call was stopped.
- An answer in the wrong shape, or a page the model did not read, is counted, logged and reported to `after_ai_call` as a
  failed call, with the tokens it used. Before, it was reported as a success.
- `ai_connector_test_purposes` refuses `choices` of the wrong type (`[]`, or `false`, `0` or a list as a model or key)
  instead of reading them as the default model and making a call.
- The default connection checks its key against the allowlist each time it is used, as a purpose's choice already did:
  a key saved before the allowlist was narrowed is refused, not read.
- Saving the connection with the model field emptied checked the key against the model saved before, not the server's
  model that then applies; a key of another service could be saved with it. It is checked against the model that will
  apply.
- A key entered on the page that cannot be read (the portal's secret changed) was listed as the server's key, and twice,
  though calls are refused until it is entered again. It is listed once, as entered here and unreadable.
- A time limit below 1 second was accepted on the page, and `nan` in the server's configuration was not refused.
- An address for `read_page` is refused also when it is `localhost.`, a number in another form (`127.1`, `0x7f000001`), a
  multicast address or has blanks in it; a public IPv6 address is accepted.
- `ai_connector_test_purposes` takes texts only in `choices`, and a model of blanks is the default model. A test of the
  connection waits at most 30 seconds, since it runs inside the request.
- The README said `read_page` raises `AIError` when the page was not read; that is only known for Claude models.

### Upgrading from 0.3.x

Nothing to do for a portal: saved values, keys and purposes are kept. A script that set the connection with
`config_option_update` should call `ai_connector_settings_update` (same values, without the `ckanext.ai_connector.`
prefix). A consumer that pins `ckanext-ai-connector<0.4` needs a release that allows 0.4.

## [0.3.8] - 2026-12-11

Found in a review by Blagoja Bozinovski: issue #3, and parts of #2 and #6.

### Changed

- **No downloads from GitHub by LiteLLM (#3).** LiteLLM fetched its model catalogue from GitHub the first time it was
  imported, which the setup checks do on the first page that asks whether the AI is ready, and a configuration of beta
  headers at the first call to an Anthropic model. The extension now sets `LITELLM_OFFLINE_MODE=true` and
  `LITELLM_LOCAL_MODEL_COST_MAP=True` (unless the operator has set them), so LiteLLM uses the copies it ships with:
  nothing is sent when nobody asks, and a call goes only to the AI service, as the README says. Set both to `False` for
  the live ones.
- **LiteLLM 1.113.2 or later.** The catalogue of 1.102.1 lacks current models (`claude-haiku-5-5`) and gives one still in
  use a date in the past (`claude-haiku-4-5`), so the page would recommend no Anthropic model. The model list and the
  retirement dates are those of the installed LiteLLM.

### Fixed

- A consumer's name follows the same rule with and without purposes (#6): `.` and `-` are allowed, as for a client, so
  `api.client("my-ext", purpose="x")` works.
- A POST to the settings page with a missing or unknown `step` is refused with 400 instead of saving the connection
  fields (#2).
- `ai_connector_test` answers a `model`, `api_key_env` or `api_key` that is not a text with a validation error; an
  `api_key` that was not a text gave a server error (#2).

### Upgrading from 0.3.7

Install LiteLLM 1.113.2 or later (`pip install "litellm==1.113.2"` with the extension). Raise an existing pin: with
`litellm==1.102.1` pip quietly keeps or installs 0.3.7. The model list on the settings
page now comes from that release; a newer LiteLLM gives a newer list.

## [0.3.7] - 2026-12-10

### Added

- **CKAN 2.10.** The test suite runs on the newest CKAN 2.10 too; the code needed no change.

## [0.3.6] - 2026-12-04

### Fixed

- The setup checks and the model list on the settings page agree on whether a model can read web pages itself. LiteLLM's
  catalogue marks a dated model (`claude-haiku-4-5-20251001`) but not always its short name (`claude-haiku-4-5`); a
  short name now counts as its newest dated version, and the checks go by the catalogue where it knows the model (under the
  same service), else by the service. `capabilities` in `describe()` still goes by the service: it says which models
  the connector asks to read a page, and that is unchanged.

## [0.3.5] - 2026-12-03

### Changed

- `doctor`, the setup checks on the page and the action `ai_connector_status` also list the plugin and the libraries
  (with their versions) when they are in order, so before a model is chosen one sees that the rest is fine.

## [0.3.4] - 2026-12-02

### Changed

- The README says where the install lines go in ckan-docker's `ckan/Dockerfile` (anywhere after `FROM`).

## [0.3.3] - 2026-12-01

### Added

- A setup check, "Portal secret": in CKAN's Docker images, when the environment sets no `SECRET_KEY`, the image draws a
  new one in each new container, and keys entered on the page can no longer be read after a rebuild. A note, not an
  error; the AI keeps working until then.

### Changed

- The README says, for CKAN's Docker images, to set a fixed `SECRET_KEY` in `.env` (else keys entered on the AI
  settings page can no longer be read after a rebuild) and to run `doctor` once the container is up.
- The README says how to install in CKAN's Docker images (in `ckan/Dockerfile`, as `ckan-sys`, with `envvars` last in
  `CKAN__PLUGINS`), pins LiteLLM in the install command, says what LiteLLM's dependencies may move, that the test saves
  nothing until *Save*, and documents the actions `ai_connector_status` and `ai_connector_test`.
- The README links a short video of the extension at the top, and says what *Use the server's values* and the action
  `ai_connector_reset` each remove.

### Fixed

- The settings page no longer makes a stored key or a passed test look like the end: the button is *Store the key*, the
  message after it says that the key is not in use until a model is chosen, tested and saved (or, when it replaces a key
  in use by the connection or by a purpose, that it applies at once), a test that worked says "Nothing is saved yet:
  press Save" when the fields differ from what applies or no model is saved, and the summary at the top says that a key
  is there but no model is saved, instead of "Everything needed is in place" next to a note that no model is set.

## [0.3.2] - 2026-11-29

### Added

- **A Save button on each row** under *Models for different purposes*, after its Test: it saves that row only, and
  the other rows keep what is typed in them. It is disabled while the row is as saved.

### Changed

- The README says that only Gemini and Claude models have been tested against the real service, and asks for
  reports from other services.
- *What a sysadmin gets* starts with a short list (also a model per purpose); the server's base settings and the
  settings page are described as a base that a sysadmin cannot change and a layer on top of it, and going back is one
  sentence; a new section *Security* sums up how keys are kept, where they go and the limits of the design.

## [0.3.1] - 2026-11-29

### Changed

- **The model list leaves out models LiteLLM's catalogue gives as retired, and marks those with a retirement date ahead**
  ("retires on 2026-11-30"). The suggested model is one without a date, or else one whose date is more than 30 days
  ahead; a saved model past its date gets a warning. Claude Haiku 5.5 is now the suggestion for Anthropic, before
  Haiku 4.5; Sonnet 4.5, which is being retired, is no longer suggested.
- A purpose with a model of its own shows which model, as one using the default model does.
- A setting saved on the page says so, and which server value applies without it, instead of "Applies instead of the
  server's value".
- The connection's model is called *Default model* (in Swedish *Standardmodell*), not *Main model*: it is the model a
  purpose uses when none is chosen for it, and not necessarily the strongest. The API is unchanged: `describe()` and
  `ai_connector_test_purposes` still give `source: "main"` for it.
- With several extensions, *Test the purposes of <extension>* answers under that extension's button, and the page returns there.

## [0.3.0] - 2026-11-21

### Added

- **An overview of the purposes on the AI settings page:** each row says whether it has a model of its own or uses the
  main model (and which), each extension's group says how many have a model of their own, and **Test all purposes** tries
  the models in the fields at once (one short call for each model and key; nothing is saved), with the answer or the
  error on each row; with several extensions each has a button of its own. The action `ai_connector_test_purposes` does
  the same, for sysadmins.

### Changed

- The section *Models for different purposes* is shown also when no extension offers purposes, and says how an
  extension gets there. A row's Test answers on the row, and saving the purposes comes back to the section with the
  confirmation there. A × beside a purpose's model empties it, which also shows the whole list of models again (the
  browser shows only the models that match what is typed). The connection's model is called *Main model*.
- **API 3:** `describe()` tells whether a purpose has a model of its own (`source`: `"purpose"` or `"main"`), and
  `declare_purposes(..., name=...)` gives the extension's name for the page. Consumers of API 1 and 2 are unchanged.

## [0.2.1] - 2026-11-20

### Changed

- **A purpose's key follows its model on the AI settings page:** choosing a model of a known service (`anthropic/…`,
  `gemini/…`) selects that service's key when it is the only key set that fits, also when the page opens; with several
  (another name the server allows) the sysadmin chooses, and a fitting key chosen by hand stays. A key of another service
  is let go. A key added under a name of its own is never chosen by the script, since the page does not know which
  service it is for. Nothing changes with an AI server of one's own. The page's script has tests of its own (Node.js).

## [0.2.0] - 2026-11-20

### Added

- **Models for different purposes (API 2).** A consumer names what it uses the AI for (`api.declare_purposes`) and asks
  for a client for one of them (`api.client(consumer, purpose=...)`); a model and key chosen for that purpose apply, else
  the main connection. `describe`, `unavailable_reason` and `is_ready` take the same `consumer` and `purpose`. A choice
  follows the same rule as the main one (a known service's key only goes to its own models), checked when it is saved and
  before every call; a choice that cannot be used is refused, not replaced by the main connection, and the setup checks
  say so. The test fixture takes a model per purpose (`ai_connector_fake.models`).
- **Models for different purposes on the AI settings page:** a row per declared purpose, grouped by extension, with a
  model (empty: the main model), the key (the model's service's own unless another is chosen) and a Test per row. All
  rows are checked before any is saved. A key added on the page under a name of its own cannot be removed while a purpose uses it.

## [0.1.0] - 2026-11-20

### Added

- One AI connection that CKAN extensions share: the settings page (`/ckan-admin/ai`, *AI settings*) with model, key and
  time limits, keys entered on the page (encrypted, a versioned token) and keys for other services, *Test the connection*,
  setup checks, and the call through LiteLLM (a second attempt after a transient failure, no temperature for a model that
  refuses one, nothing but the consumer, the error's type and status in the log).
- The API for other extensions, `ckanext.ai_connector.api` (`API_VERSION = 1`, may change until 1.0): `unavailable_reason`,
  `is_ready`, `describe`, `client(consumer)` with `text`, `structured` (checked against the schema) and the experimental
  `read_page`, `AIResult`, and the errors `AIError` (with `status_code`, `retryable` and `error_type`, raised `from None` after a failed call), `AIConfigurationError`,
  `AIResponseError`.
- `ckanext.ai_connector.testing`: a fake client and the `ai_connector_fake` fixture, to test a consumer without a key. The
  fixture also makes `unavailable_reason`, `is_ready` and `describe` say the connection is ready, so a consumer that asks
  first (as the README's example does) runs through it.
- `read_page` raises `AIConfigurationError`, before anything is sent, for an address that is not public https (every
  failure of a call is in the `AIError` family); a stored key that cannot be read turns the connection off (the server's
  variable does not stand in for a key chosen on the page); a structured answer is always checked against its schema.
- Actions `ai_connector_test`, `ai_connector_reset` and `ai_connector_status` (sysadmins) and the command `ckan ai-connector doctor`.
  A failed *Test the connection* says what the service's answer means (`hint`): a key that was not accepted (401, 403),
  an unknown model (404), no answer within the time limit (408, 504), the service overloaded or down (500, 502, 503), or
  no more calls for now (429).
- The settings page: the model (a list of the models of the chosen key's service, with a suggested one, or any model
  written as LiteLLM writes it), the API key chosen among the keys there are, the time limits, and *Manage API keys*, a
  fold that lists the keys (entered on the page or set on the server) and adds, replaces or removes one, with the
  service chosen in a list (Google Gemini, Anthropic, OpenAI, Azure OpenAI, Mistral) or *Other service…* under a name of
  one's own. The first time, with no key anywhere, the page starts with adding one. *Use the server's values* asks first
  and sets back only what the server has a value for, the model and the key only together.
- A known service's key is only ever sent to that service's models (the service decided as LiteLLM routes the model),
  and a key of one's own never to a known service (not with an AI server of one's own): the connection refuses before a
  call, the page refuses to save such a pair, and the setup check reports it. A key written as `os.environ/NAME` is
  refused.
- Continuous integration on CKAN 2.11.1, the newest 2.11 and 2.12; `SECURITY.md`, `CONTRIBUTING.md`, `AI_ASSISTANCE.md`.
