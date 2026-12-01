from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from assay.llm.usage_limit import DEFAULT_WAIT, reset_time

# Tuesday 1 December 2026, 11:30 in Kolkata, 06:00 in London.
NOW = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
LONDON = ZoneInfo("Europe/London")
KOLKATA = ZoneInfo("Asia/Kolkata")


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


def _reset(message: str, hint: object = None) -> datetime:
    return reset_time(message, hint, now=NOW, local=LONDON)


class TestMessage:
    @pytest.mark.parametrize(
        ("message", "expected"),
        [
            # Claude Code's own wording, with the zone it names.
            ("You've hit your 5-hour limit · resets 3:20pm (Asia/Kolkata)", _at(1, 9, 50)),
            ("Claude Code failed (HTTP 429): limit · resets 3pm (Asia/Kolkata)", _at(1, 9, 30)),
            ("resets 3:20 PM (Asia/Kolkata)", _at(1, 9, 50)),
            ("resets 3:20 p.m. (Asia/Kolkata)", _at(1, 9, 50)),
            ("Resets at 15:20 (Asia/Kolkata)", _at(1, 9, 50)),
            # Without a zone: the local one (London is on UTC in December).
            ("resets 3pm", _at(1, 15)),
            ("resets 15:20", _at(1, 15, 20)),
            ("resets 12pm", _at(1, 12)),
            # A time gone by more than a moment is the next day's.
            ("resets 5am", _at(2, 5)),
            ("resets 12am", _at(2, 0)),
            ("resets 11am (Asia/Kolkata)", _at(2, 5, 30)),
            # One only just gone is the same reset: tried again soon.
            ("resets 11:20am (Asia/Kolkata)", NOW + timedelta(minutes=5)),
            ("resets 6am", NOW + timedelta(minutes=5)),
            # A weekly limit names the day.
            ("You've hit your weekly limit · resets Mon 3pm (UTC)", _at(7, 15)),
            ("resets Tuesday 9am (UTC)", _at(1, 9)),
            ("resets Tue 5am (UTC)", _at(8, 5)),
            ("resets Dec 5, 3pm (UTC)", _at(5, 15)),
            ("resets on December 5th at 3pm (UTC)", _at(5, 15)),
            ("resets in 2h 15m", NOW + timedelta(hours=2, minutes=15)),
            ("resets in 45 minutes", NOW + timedelta(minutes=45)),
            ("resets in 3 hours", NOW + timedelta(hours=3)),
            # Older Claude Code put the epoch seconds after a bar.
            ("Claude AI usage limit reached|1796112000", datetime.fromtimestamp(1796112000, UTC)),
        ],
    )
    def test_reset_times(self, message: str, expected: datetime) -> None:
        assert _reset(message) == expected

    def test_a_date_gone_by_is_next_years(self) -> None:
        # Next year's is more than a month away: a misread.
        assert _reset("resets Nov 30, 3pm (UTC)") == NOW + DEFAULT_WAIT
        later = reset_time("resets Jan 2, 3pm (UTC)", now=_at(31, 6), local=LONDON)
        assert later == datetime(2027, 1, 2, 15, tzinfo=UTC)

    @pytest.mark.parametrize(
        "message",
        [
            "",
            "Claude Code failed (HTTP 429): rate limited",
            "resets 25:00",
            "resets 13pm",
            "resets 9:75",
            "resets Feb 30, 3pm",
            "resets in 0m",
            "resets in 900h",
            "usage limit reached|1700000000",
        ],
    )
    def test_without_a_usable_time_half_an_hour(self, message: str) -> None:
        assert _reset(message) == NOW + DEFAULT_WAIT

    def test_an_unknown_zone_means_the_local_one(self) -> None:
        assert _reset("resets 3pm (Mars/Olympus)") == _at(1, 15)
        assert reset_time("resets 3pm", now=NOW, local=KOLKATA) == _at(1, 9, 30)

    def test_the_machine_zone_by_default(self) -> None:
        local = datetime.now().astimezone().tzinfo
        assert local is not None
        expected = reset_time("resets 3pm", now=NOW, local=local)
        assert reset_time("resets 3pm", now=NOW) == expected

    def test_now_by_default(self) -> None:
        wait = reset_time("nothing") - datetime.now(UTC)
        assert timedelta(minutes=29) < wait <= DEFAULT_WAIT


class TestHint:
    @pytest.mark.parametrize(
        "hint",
        [1796112000, 1796112000000, 1796112000.0, "1796112000", "2026-12-01T08:00:00+00:00"],
    )
    def test_seconds_milliseconds_or_text(self, hint: object) -> None:
        assert _reset("resets 3pm", hint) == _at(1, 8)

    def test_naive_text_is_utc(self) -> None:
        assert _reset("", "2026-12-01T08:00:00") == _at(1, 8)

    @pytest.mark.parametrize(
        "hint",
        [None, True, 1700000000, "soon", "", 10**20, [1796112000], "2027-06-01T00:00:00+00:00"],
    )
    def test_an_unusable_hint_falls_back_to_the_message(self, hint: object) -> None:
        assert _reset("resets 3pm", hint) == _at(1, 15)
