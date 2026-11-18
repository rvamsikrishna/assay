"""Settings the user changes in the app, stored in the database (app_settings, key -> JSON)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Final

from sqlalchemy.orm import Session

from prwb.db.models import AppSetting

SPENDING_KEY: Final = "spending"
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
