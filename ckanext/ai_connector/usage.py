"""What the AI calls spend, counted per day, and the daily limits a sysadmin may set (issue #4).

Every call through the connection is counted in Redis, which every CKAN installation has (``ckan.redis.url``): one hash
per day (UTC), ``ckanext-ai-connector:usage:<YYYY-MM-DD>``, with a field per consumer, purpose and counter
(``my_extension|translate|calls``). The counters are the calls, the failed calls and the token counts the services
reported. A day's hash is kept for :data:`KEEP_DAYS` days. Nothing about a call's content is stored.

The limits are optional and per day: calls and tokens for the whole portal, and calls and tokens for each consumer. They
are one row of the extension's own in ``system_info``. A call is refused before anything is sent once a limit is reached
(the tokens of a call are known only afterwards, so a call that starts below a token limit may end above it). Two calls
at the same moment may both pass the last free place: the limits stop spending, they do not count exactly.

Counting never stops the AI: when Redis cannot be reached the call goes ahead, nothing is counted, no limit is checked,
and a warning is logged. The limit no code in the portal can get around is still the one at the AI service.
"""

from __future__ import annotations

import datetime
import json
import logging

from ckanext.ai_connector import settings
from ckanext.ai_connector.localization import _

log = logging.getLogger(__name__)

KEEP_DAYS = 35
_KEY = "ckanext-ai-connector:usage:%s"
COUNTERS = ("calls", "failed", "prompt_tokens", "completion_tokens", "total_tokens")
_TOKENS = ("prompt_tokens", "completion_tokens", "total_tokens")

LIMITS_ROW = settings.PREFIX + "limits"
# The names of the limits, in the order the page shows them.
LIMITS = ("calls_per_day", "tokens_per_day", "consumer_calls_per_day", "consumer_tokens_per_day")
MAX_LIMIT = 10 ** 12


def _redis():
    from ckan.lib.redis import connect_to_redis

    return connect_to_redis()


def today() -> str:
    return datetime.datetime.now(datetime.timezone.utc).date().isoformat()


# --- counting ------------------------------------------------------------------------------------------------------------

def record(info) -> None:
    """Count one call (a :class:`ckanext.ai_connector.client.CallInfo` after the call). Never raises."""
    field = "%s|%s|" % (info.consumer, info.purpose or "-")
    key = _KEY % today()
    try:
        pipe = _redis().pipeline()
        pipe.hincrby(key, field + "calls", 1)
        if not info.success:
            pipe.hincrby(key, field + "failed", 1)
        for name in _TOKENS:
            value = (info.usage or {}).get(name)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                pipe.hincrby(key, field + name, value)
        pipe.expire(key, KEEP_DAYS * 24 * 3600)
        pipe.execute()
    except Exception as error:
        log.warning("AI usage could not be counted: %s", type(error).__name__)


def _text(value) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def day(date: str | None = None) -> list[dict]:
    """One day's counts (today, UTC, by default): a row per consumer and purpose with every counter, sorted. Raises the
    Redis error when Redis cannot be reached (the caller says so)."""
    rows: dict[tuple[str, str], dict] = {}
    for field, value in (_redis().hgetall(_KEY % (date or today())) or {}).items():
        consumer, purpose, counter = (_text(field).split("|") + ["", ""])[:3]
        if counter not in COUNTERS:
            continue
        row = rows.setdefault((consumer, purpose), dict({"consumer": consumer, "purpose": purpose},
                                                        **{name: 0 for name in COUNTERS}))
        try:
            row[counter] = int(_text(value))
        except ValueError:
            pass
    return [rows[key] for key in sorted(rows)]


def days(count: int = 7) -> list[dict]:
    """The last ``count`` days (today first), each ``{"date", "rows", "totals"}``. Raises the Redis error."""
    start = datetime.datetime.now(datetime.timezone.utc).date()
    found = []
    for back in range(max(1, min(int(count), KEEP_DAYS))):
        date = (start - datetime.timedelta(days=back)).isoformat()
        rows = day(date)
        found.append({"date": date, "rows": rows, "totals": totals(rows)})
    return found


def totals(rows: list[dict], consumer: str | None = None) -> dict:
    """The sums of ``rows``, of one consumer's rows when ``consumer`` is given."""
    return {name: sum(row[name] for row in rows if consumer is None or row["consumer"] == consumer) for name in COUNTERS}


# --- limits --------------------------------------------------------------------------------------------------------------

def limits() -> dict:
    """The limits set on the page, ``{name: number}``; a limit not set is left out. A row that cannot be read gives no
    limits, and a warning in the log."""
    raw = settings.saved_row(LIMITS_ROW)
    if raw is None or not str(raw).strip():
        return {}
    try:
        found = json.loads(raw)
    except (TypeError, ValueError):
        found = None
    if not isinstance(found, dict):
        log.warning("The AI usage limits cannot be read; no limit applies")
        return {}
    return {name: found[name] for name in LIMITS
            if isinstance(found.get(name), int) and not isinstance(found[name], bool) and found[name] > 0}


def check_limit(value) -> int | None:
    """A limit as typed or sent: an empty value is no limit (None), else a whole number from 1. Raises ``toolkit.Invalid``."""
    from ckan.plugins import toolkit

    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise toolkit.Invalid(_("Give a whole number from 1, or leave it empty for no limit."))
    try:
        number = int(str(value).strip())
    except ValueError:
        raise toolkit.Invalid(_("Give a whole number from 1, or leave it empty for no limit."))
    if not 1 <= number <= MAX_LIMIT:
        raise toolkit.Invalid(_("Give a whole number from 1, or leave it empty for no limit."))
    return number


def save_limits(values: dict) -> dict:
    """Set the limits named in ``values`` (an empty value removes that limit; the others stay). Every value is checked
    before anything is written. Returns the limits now in force. Raises ValidationError keyed by the limits' names. Who
    may save is the caller's check (the action ``ai_connector_limits_update``)."""
    from ckan.plugins import toolkit

    current, errors = limits(), {}
    for name, value in values.items():
        if name not in LIMITS:
            errors[name] = [_("Not a limit.")]
            continue
        try:
            number = check_limit(value)
        except toolkit.Invalid as error:
            errors[name] = [error.error]
            continue
        if number is None:
            current.pop(name, None)
        else:
            current[name] = number
    if errors:
        raise toolkit.ValidationError(errors)
    if current:
        settings.write_row(LIMITS_ROW, json.dumps(current, sort_keys=True))
    elif settings.saved_row(LIMITS_ROW) is not None:
        settings.delete_row(LIMITS_ROW)
    return current


def refusal(info) -> str | None:
    """Why a call may not start because a limit is reached, as a sentence for the person who asked, or None. None also
    when Redis cannot be reached (logged): counting never stops the AI."""
    found = limits()
    if not found:
        return None
    try:
        rows = day()
    except Exception as error:
        log.warning("AI usage limits could not be checked: %s", type(error).__name__)
        return None
    portal, own = totals(rows), totals(rows, info.consumer)
    after = _(" A sysadmin can change the limits on the AI settings page; the counts start again at midnight (UTC).")
    if "calls_per_day" in found and portal["calls"] >= found["calls_per_day"]:
        return _("The portal's daily limit of AI calls is reached.") + after
    if "tokens_per_day" in found and portal["total_tokens"] >= found["tokens_per_day"]:
        return _("The portal's daily limit of AI tokens is reached.") + after
    if "consumer_calls_per_day" in found and own["calls"] >= found["consumer_calls_per_day"]:
        return _("The daily limit of AI calls for this extension is reached.") + after
    if "consumer_tokens_per_day" in found and own["total_tokens"] >= found["consumer_tokens_per_day"]:
        return _("The daily limit of AI tokens for this extension is reached.") + after
    return None
