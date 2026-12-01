"""When the plan's usage limit, met through the user's Claude Code, resets.

Claude Code says so in its message ("You've hit your 5-hour limit · resets 3:20pm
(Asia/Kolkata)"), in the user's own time zone when it names none, and newer versions also in a
`rate_limit_event` (`resetsAt`, epoch seconds). The event is only a hint: a time that is not
ahead is passed over. Then the message; failing both, half an hour from now.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_WAIT: Final = timedelta(minutes=30)
# A stated time only just gone is the same reset, rounded down, not the next day's: the limit
# held when Claude Code answered. It is tried again shortly instead.
_JUST_GONE: Final = timedelta(minutes=30)
_RETRY_SOON: Final = timedelta(minutes=5)
# Epoch values above this are in milliseconds.
_MILLISECONDS_FROM: Final = 100_000_000_000
# Further ahead than any limit's window: a misread, not a reset time.
_FURTHEST: Final = timedelta(days=31)

_MONTHS: Final = (
    *("jan", "feb", "mar", "apr", "may", "jun"),
    *("jul", "aug", "sep", "oct", "nov", "dec"),
)
_WEEKDAYS: Final = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

_AT_TIME = re.compile(
    r"resets\s+(?:on\s+)?"
    r"(?:(?P<weekday>mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+)?"
    r"(?:(?P<month>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+"
    r"(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+)?"
    r"(?:at\s+)?(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<half>[ap])?\.?m?\.?"
    r"(?:\s*\((?P<zone>[^)]+)\))?",
    re.IGNORECASE,
)
_IN_TIME = re.compile(
    r"resets\s+in\s+(?:(?P<hours>\d+)\s*h(?:ours?|rs?)?)?\s*(?:(?P<minutes>\d+)\s*m(?:in(?:ute)?s?)?)?",
    re.IGNORECASE,
)
# Older Claude Code: "Claude AI usage limit reached|1764590400".
_EPOCH_SUFFIX = re.compile(r"\|\s*(\d{10,13})\b")


def reset_time(
    message: str,
    hint: object = None,
    *,
    now: datetime | None = None,
    local: tzinfo | None = None,
) -> datetime:
    """When the limit resets, in UTC. `hint` is a `resetsAt` value, if Claude Code gave one;
    `local` is the zone of a time the message gives without one (this machine's by default)."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    for found in (_from_epoch(hint, current), _from_message(message, current, local)):
        if found is not None:
            return found
    return current + DEFAULT_WAIT


def _from_epoch(value: object, now: datetime) -> datetime | None:
    """An epoch time in seconds or milliseconds, as a number, digits or ISO text; None
    unless it is ahead and within reach."""
    moment: datetime | None = None
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, int | float):
        seconds = value / 1000 if value >= _MILLISECONDS_FROM else value
        try:
            moment = datetime.fromtimestamp(seconds, UTC)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
    if moment is None or not now < moment <= now + _FURTHEST:
        return None
    return moment.astimezone(UTC)


def _from_message(message: str, now: datetime, local: tzinfo | None) -> datetime | None:
    for read in (_from_suffix, _from_wait, _from_clock):
        found = read(message, now, local)
        if found is not None:
            return found
    return None


def _from_suffix(message: str, now: datetime, _local: tzinfo | None) -> datetime | None:
    suffix = _EPOCH_SUFFIX.search(message)
    return _from_epoch(int(suffix.group(1)), now) if suffix is not None else None


def _from_wait(message: str, now: datetime, _local: tzinfo | None) -> datetime | None:
    """ "resets in 2h 15m"."""
    match = _IN_TIME.search(message)
    if match is None:
        return None
    wait = timedelta(hours=int(match.group("hours") or 0), minutes=int(match.group("minutes") or 0))
    return now + wait if timedelta(0) < wait <= _FURTHEST else None


def _from_clock(message: str, now: datetime, local: tzinfo | None) -> datetime | None:
    """ "resets 3:20pm (Asia/Kolkata)", "resets 15:20", "resets Mon 3pm", "resets Dec 5, 3pm"."""
    match = _AT_TIME.search(message)
    clock = _clock(match) if match is not None else None
    if match is None or clock is None:
        return None
    zone = _zone(match.group("zone"), local)
    today = now.astimezone(zone).date()
    if match.group("month"):
        return _on_date(match, clock, zone, today, now)
    if match.group("weekday"):
        wanted = _WEEKDAYS.index(match.group("weekday").lower()[:3])
        ahead = (wanted - today.weekday()) % 7
        moment = _at(today + timedelta(days=ahead), clock, zone)
        if moment <= now - _JUST_GONE:
            moment = _at(today + timedelta(days=ahead + 7), clock, zone)
        return _settled(moment, now)
    moment = _at(today, clock, zone)
    if moment <= now - _JUST_GONE:
        moment = _at(today + timedelta(days=1), clock, zone)
    return _settled(moment, now)


def _clock(match: re.Match[str]) -> time | None:
    hour, minute = int(match.group("hour")), int(match.group("minute") or 0)
    half = (match.group("half") or "").lower()
    if half:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if half == "p" else 0)
    if hour > 23 or minute > 59:
        return None
    return time(hour, minute)


def _zone(name: str | None, local: tzinfo | None) -> tzinfo:
    """The named zone; a name zoneinfo does not know, or none, means the local zone."""
    if name:
        try:
            return ZoneInfo(name.strip())
        except (ZoneInfoNotFoundError, ValueError):
            pass
    if local is not None:
        return local
    return datetime.now().astimezone().tzinfo or UTC


def _at(day: date, clock: time, zone: tzinfo) -> datetime:
    return datetime.combine(day, clock, tzinfo=zone).astimezone(UTC)


def _on_date(
    match: re.Match[str], clock: time, zone: tzinfo, today: date, now: datetime
) -> datetime | None:
    month = _MONTHS.index(match.group("month").lower()[:3]) + 1
    try:
        moment = _at(date(today.year, month, int(match.group("day"))), clock, zone)
        if moment <= now - _JUST_GONE:
            moment = _at(date(today.year + 1, month, int(match.group("day"))), clock, zone)
    except ValueError:
        return None
    return _settled(moment, now)


def _settled(moment: datetime, now: datetime) -> datetime | None:
    """A time just gone means soon; one too far ahead is a misread."""
    if moment <= now:
        return now + _RETRY_SOON
    return moment if moment <= now + _FURTHEST else None
