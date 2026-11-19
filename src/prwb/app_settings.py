"""Settings the user changes in the app, stored in the database (app_settings, key -> JSON)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Final

from sqlalchemy.orm import Session

from prwb.db.models import AppSetting

SPENDING_KEY: Final = "spending"
UPDATES_KEY: Final = "updates"
MODEL_SOURCE_KEY: Final = "model_source"
# Where model requests go: the Claude API with the user's Anthropic key, or the user's own
# installed Claude Code, signed in with their own Claude subscription (llm.claude_code).
MODEL_SOURCES: Final = ("api", "claude_code")
MAX_POLL_MINUTES: Final = 24 * 60
MAX_CAP_USD: Final = 100.0


class SettingsError(ValueError):
    """A value that cannot be saved; the message is shown to the user."""


@dataclass(frozen=True)
class Spending:
    # Most one analysis of a PR may spend. Checked before each model call.
    cap_usd: float = 3.0
    # Above this estimated cost, an analysis waits for the user to choose what to run.
    ask_above_usd: float = 1.0

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def spending(session: Session) -> Spending:
    row = session.get(AppSetting, SPENDING_KEY)
    if row is None:
        return Spending()
    value = row.value
    defaults = Spending()
    return Spending(
        cap_usd=float(value.get("cap_usd", defaults.cap_usd)),
        ask_above_usd=float(value.get("ask_above_usd", defaults.ask_above_usd)),
    )


def save_spending(session: Session, cap_usd: float, ask_above_usd: float) -> Spending:
    if not 0 < cap_usd <= MAX_CAP_USD:
        raise SettingsError(f"The cap must be more than $0 and at most ${MAX_CAP_USD:.0f}.")
    if not 0 <= ask_above_usd <= cap_usd:
        raise SettingsError("Ask before analyses estimated above an amount between $0 and the cap.")
    value = Spending(round(cap_usd, 2), round(ask_above_usd, 2))
    row = session.get(AppSetting, SPENDING_KEY)
    if row is None:
        session.add(AppSetting(key=SPENDING_KEY, value=value.to_json()))
    else:
        row.value = value.to_json()
    session.flush()
    return value


@dataclass(frozen=True)
class Updates:
    # How often open PRs are checked for new commits while the app runs; 0 turns it off.
    poll_minutes: int = 5

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def updates_settings(session: Session) -> Updates:
    row = session.get(AppSetting, UPDATES_KEY)
    if row is None:
        return Updates()
    return Updates(poll_minutes=int(row.value.get("poll_minutes", Updates().poll_minutes)))


def save_updates_settings(session: Session, poll_minutes: int) -> Updates:
    if not 0 <= poll_minutes <= MAX_POLL_MINUTES:
        raise SettingsError(f"Check every 0 to {MAX_POLL_MINUTES} minutes (0 turns checks off).")
    value = Updates(poll_minutes)
    row = session.get(AppSetting, UPDATES_KEY)
    if row is None:
        session.add(AppSetting(key=UPDATES_KEY, value=value.to_json()))
    else:
        row.value = value.to_json()
    session.flush()
    return value


def model_source(session: Session) -> str:
    row = session.get(AppSetting, MODEL_SOURCE_KEY)
    source = str(row.value.get("source", "api")) if row is not None else "api"
    return source if source in MODEL_SOURCES else "api"


def save_model_source(session: Session, source: str) -> str:
    if source not in MODEL_SOURCES:
        raise SettingsError("Choose the Anthropic API or your own Claude Code.")
    row = session.get(AppSetting, MODEL_SOURCE_KEY)
    if row is None:
        session.add(AppSetting(key=MODEL_SOURCE_KEY, value={"source": source}))
    else:
        row.value = {"source": source}
    session.flush()
    return source
