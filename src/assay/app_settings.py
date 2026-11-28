"""Settings the user changes in the app, stored in the database (app_settings, key -> JSON)."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import asdict, dataclass
from typing import Any, Final

from sqlalchemy.orm import Session

from assay.db.models import AppSetting

SPENDING_KEY: Final = "spending"
UPDATES_KEY: Final = "updates"
MODEL_SOURCE_KEY: Final = "model_source"
# Where model requests go: the Claude API with the user's Anthropic key, or the user's own
# installed Claude Code, signed in with their own Claude subscription (llm.claude_code).
MODEL_SOURCES: Final = ("api", "claude_code")
MODELS_KEY: Final = "models"
# The model for each role, when the user chose one: small (triage, merging, re-checks,
# verdict sentences), specialist (agents, explanations, diagrams, chat, drafts), combined (the
# call that asks several reviewers at once), verifier, and advisor (a stronger model the
# tool-using verifier consults through Claude Code; none unless chosen), and deep (security and
# correctness on a risky PR under Auto review effort).
MODEL_ROLES: Final = ("small", "specialist", "combined", "verifier", "advisor", "deep")
_MODEL_ID: Final = re.compile(r"^claude-[a-z0-9][a-z0-9.-]{1,60}$")
INTAKE_KEY: Final = "intake"
INTAKE_STATUS_KEY: Final = "intake_status"
_REPO_NAME: Final = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,38})/[a-z0-9._-]{1,100}$")
MAX_INTAKE_REPOS: Final = 100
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


@dataclass(frozen=True)
class Intake:
    # Take in open PRs where your review is requested, at each check for new commits, and
    # queue an analysis of each. Off until you turn it on: it spends without you asking.
    enabled: bool = False
    # Only these repositories ("owner/name", lowercase); empty means any your tokens can read.
    repos: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "repos": list(self.repos)}


def intake_settings(session: Session) -> Intake:
    row = session.get(AppSetting, INTAKE_KEY)
    if row is None:
        return Intake()
    repos = row.value.get("repos", [])
    return Intake(
        enabled=bool(row.value.get("enabled", False)),
        repos=tuple(str(r) for r in repos) if isinstance(repos, list) else (),
    )


def save_intake_settings(session: Session, enabled: bool, repos: list[str]) -> Intake:
    cleaned: list[str] = []
    for raw in repos:
        name = raw.strip().removeprefix("https://github.com/").strip("/").lower()
        if not name:
            continue
        if not _REPO_NAME.fullmatch(name):
            raise SettingsError(f"{raw.strip()!r} is not a repository as owner/name")
        if name not in cleaned:
            cleaned.append(name)
    if len(cleaned) > MAX_INTAKE_REPOS:
        raise SettingsError(f"List at most {MAX_INTAKE_REPOS} repositories.")
    value = Intake(enabled, tuple(cleaned))
    row = session.get(AppSetting, INTAKE_KEY)
    if row is None:
        session.add(AppSetting(key=INTAKE_KEY, value=value.to_json()))
    else:
        row.value = value.to_json()
    session.flush()
    return value


def intake_status(session: Session) -> dict[str, Any] | None:
    """What the last intake did (assay.intake), or None before the first one."""
    row = session.get(AppSetting, INTAKE_STATUS_KEY)
    return dict(row.value) if row is not None else None


def save_intake_status(session: Session, status: dict[str, Any]) -> None:
    row = session.get(AppSetting, INTAKE_STATUS_KEY)
    if row is None:
        session.add(AppSetting(key=INTAKE_STATUS_KEY, value=status))
    else:
        row.value = status
    session.flush()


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


def model_choices(session: Session) -> dict[str, str]:
    """The models the user chose, by role; roles left at the default are absent."""
    row = session.get(AppSetting, MODELS_KEY)
    if row is None:
        return {}
    return {
        role: str(model)
        for role, model in row.value.items()
        if role in MODEL_ROLES and isinstance(model, str) and _MODEL_ID.fullmatch(model)
    }


def save_model_choices(session: Session, choices: dict[str, str | None]) -> dict[str, str]:
    """Set a model per role; an empty value goes back to the default."""
    saved = model_choices(session)
    for role, model in choices.items():
        if role not in MODEL_ROLES:
            raise SettingsError(f"unknown role {role!r}")
        value = (model or "").strip()
        if not value:
            saved.pop(role, None)
        elif not _MODEL_ID.fullmatch(value):
            raise SettingsError(f"{value!r} is not a Claude model id, such as claude-sonnet-5-5")
        else:
            saved[role] = value
    row = session.get(AppSetting, MODELS_KEY)
    if row is None:
        session.add(AppSetting(key=MODELS_KEY, value=saved))
    else:
        row.value = saved
    session.flush()
    return saved


CHECKLISTS_KEY: Final = "checklists"


def checklists_enabled(session: Session, repo_id: int) -> bool:
    """Whether reviews of this repository use the language checklists; on unless turned off."""
    row = session.get(AppSetting, CHECKLISTS_KEY)
    off = row.value.get("off_repos", []) if row is not None else []
    return not (isinstance(off, list) and repo_id in off)


def save_checklists_enabled(session: Session, repo_id: int, enabled: bool) -> bool:
    row = session.get(AppSetting, CHECKLISTS_KEY)
    current = row.value.get("off_repos", []) if row is not None else []
    off = sorted({int(r) for r in current if isinstance(r, int)} - {repo_id})
    if not enabled:
        off = sorted([*off, repo_id])
    if row is None:
        session.add(AppSetting(key=CHECKLISTS_KEY, value={"off_repos": off}))
    else:
        row.value = {**row.value, "off_repos": off}
    session.flush()
    return enabled


TEST_FILES_KEY: Final = "test_files"


def reviews_test_files(session: Session, repo_id: int) -> bool:
    """Whether reviews of this repository read test and spec files; off unless turned on.
    Off, they are still listed with the PR's files, so reviewers know tests were changed."""
    row = session.get(AppSetting, TEST_FILES_KEY)
    on = row.value.get("on_repos", []) if row is not None else []
    return isinstance(on, list) and repo_id in on


def save_reviews_test_files(session: Session, repo_id: int, reviewed: bool) -> bool:
    row = session.get(AppSetting, TEST_FILES_KEY)
    current = row.value.get("on_repos", []) if row is not None else []
    on = sorted({int(r) for r in current if isinstance(r, int)} - {repo_id})
    if reviewed:
        on = sorted([*on, repo_id])
    if row is None:
        session.add(AppSetting(key=TEST_FILES_KEY, value={"on_repos": on}))
    else:
        row.value = {**row.value, "on_repos": on}
    session.flush()
    return reviewed


EFFORT_KEY: Final = "review_effort"
# Auto picks one of the others for each PR (review.effort.auto_level).
EFFORT_LEVELS: Final = ("low", "medium", "high", "auto")


def review_effort(session: Session, repo_id: int, default: str = "medium") -> str:
    """The repository's review effort (review.effort): low, medium, high or auto."""
    row = session.get(AppSetting, EFFORT_KEY)
    repos = row.value.get("repos", {}) if row is not None else {}
    level = repos.get(str(repo_id)) if isinstance(repos, dict) else None
    return level if level in EFFORT_LEVELS else default


def save_review_effort(session: Session, repo_id: int, level: str) -> str:
    if level not in EFFORT_LEVELS:
        raise SettingsError(f"unknown effort {level!r}; choose low, medium, high or auto")
    row = session.get(AppSetting, EFFORT_KEY)
    current = row.value.get("repos", {}) if row is not None else {}
    repos = {str(k): v for k, v in current.items()} if isinstance(current, dict) else {}
    repos[str(repo_id)] = level
    if row is None:
        session.add(AppSetting(key=EFFORT_KEY, value={"repos": repos}))
    else:
        row.value = {**row.value, "repos": repos}
    session.flush()
    return level


PROBING_KEY: Final = "probing"
DEFAULT_PROBE_BACKEND: Final = "docker"


def probing_backend(session: Session) -> str:
    """The sandbox probes run in (assay.probe.plugins): Docker unless you chose a plugin."""
    row = session.get(AppSetting, PROBING_KEY)
    return str(row.value.get("backend", DEFAULT_PROBE_BACKEND)) if row else DEFAULT_PROBE_BACKEND


def save_probing_backend(session: Session, backend: str, known: Collection[str]) -> str:
    if backend not in known:
        raise SettingsError(f"There is no sandbox named {backend!r}.")
    row = session.get(AppSetting, PROBING_KEY)
    if row is None:
        session.add(AppSetting(key=PROBING_KEY, value={"backend": backend}))
    else:
        row.value = {**row.value, "backend": backend}
    session.flush()
    return backend
