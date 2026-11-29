"""Settings the user changes in the app, stored in the database (app_settings, key -> JSON)."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import asdict, dataclass, replace
from typing import Any, Final

from sqlalchemy.orm import Session

from assay.db.models import AppSetting, Repo
from assay.review.strictness import DEFAULT_STRICTNESS
from assay.review.strictness import LEVELS as STRICTNESS_LEVELS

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


def _merge_model_choices(
    saved: dict[str, str], choices: dict[str, str | None], roles: tuple[str, ...]
) -> dict[str, str]:
    """The saved choices with these applied; an empty value goes back to the default."""
    merged = dict(saved)
    for role, model in choices.items():
        if role not in roles:
            raise SettingsError(f"unknown role {role!r}")
        value = (model or "").strip()
        if not value:
            merged.pop(role, None)
        elif not _MODEL_ID.fullmatch(value):
            raise SettingsError(f"{value!r} is not a Claude model id, such as claude-sonnet-5-5")
        else:
            merged[role] = value
    return merged


def save_model_choices(session: Session, choices: dict[str, str | None]) -> dict[str, str]:
    """Set a model per role; an empty value goes back to the default."""
    saved = _merge_model_choices(model_choices(session), choices, MODEL_ROLES)
    row = session.get(AppSetting, MODELS_KEY)
    if row is None:
        session.add(AppSetting(key=MODELS_KEY, value=saved))
    else:
        row.value = saved
    session.flush()
    return saved


REPO_MODELS_KEY: Final = "repo_models"
# The roles a repository can give a model of its own, in place of Settings > Models. Small
# tasks (triage, merging, re-checks) stay the same everywhere: cheap work, not worth a choice.
REPO_MODEL_ROLES: Final = ("specialist", "combined", "deep", "verifier", "advisor")


def repo_model_choices(session: Session, repo_id: int) -> dict[str, str]:
    """The models this repository chose, by role; roles that follow Settings > Models are absent."""
    row = session.get(AppSetting, REPO_MODELS_KEY)
    repos = row.value.get("repos", {}) if row is not None else {}
    own = repos.get(str(repo_id), {}) if isinstance(repos, dict) else {}
    if not isinstance(own, dict):
        return {}
    return {
        role: str(model)
        for role, model in own.items()
        if role in REPO_MODEL_ROLES and isinstance(model, str) and _MODEL_ID.fullmatch(model)
    }


def save_repo_model_choices(
    session: Session, repo_id: int, choices: dict[str, str | None]
) -> dict[str, str]:
    """Set the repository's model for some roles; an empty value follows Settings > Models."""
    saved = _merge_model_choices(repo_model_choices(session, repo_id), choices, REPO_MODEL_ROLES)
    row = session.get(AppSetting, REPO_MODELS_KEY)
    stored: dict[str, Any] = dict(row.value) if row is not None else {}
    current = stored.get("repos", {})
    repos = {str(k): v for k, v in current.items()} if isinstance(current, dict) else {}
    if saved:
        repos[str(repo_id)] = saved
    else:
        repos.pop(str(repo_id), None)
    stored["repos"] = repos
    if row is None:
        session.add(AppSetting(key=REPO_MODELS_KEY, value=stored))
    else:
        row.value = stored
    session.flush()
    return saved


def all_repo_models(session: Session) -> list[str]:
    """Every model a repository chose, for the Test buttons."""
    row = session.get(AppSetting, REPO_MODELS_KEY)
    repos = row.value.get("repos", {}) if row is not None else {}
    if not isinstance(repos, dict):
        return []
    found = (repo_model_choices(session, int(key)).values() for key in repos if key.isdigit())
    return list(dict.fromkeys(model for models in found for model in models))


DEFAULTS_KEY: Final = "review_defaults"
# Auto picks one of the others for each PR (review.effort.auto_level).
EFFORT_LEVELS: Final = ("low", "medium", "high", "auto")


@dataclass(frozen=True)
class ReviewDefaults:
    """How every repository is reviewed unless its own settings say otherwise (Settings >
    Reviews). Instructions add to a repository's own; the rest are replaced by its choice."""

    instructions: str = ""
    strictness: str = DEFAULT_STRICTNESS
    # None follows the app's configuration (config.default_repo_effort).
    effort: str | None = None
    checklists: bool = True
    test_files: bool = False

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def review_defaults(session: Session) -> ReviewDefaults:
    row = session.get(AppSetting, DEFAULTS_KEY)
    value = row.value if row is not None else {}
    fallback = ReviewDefaults()
    strict = value.get("strictness")
    effort = value.get("effort")
    return ReviewDefaults(
        instructions=str(value.get("instructions") or ""),
        strictness=strict if strict in STRICTNESS_LEVELS else fallback.strictness,
        effort=effort if effort in EFFORT_LEVELS else None,
        checklists=bool(value.get("checklists", fallback.checklists)),
        test_files=bool(value.get("test_files", fallback.test_files)),
    )


def save_review_defaults(
    session: Session,
    *,
    instructions: str | None = None,
    strictness: str | None = None,
    effort: str | None = None,
    checklists: bool | None = None,
    test_files: bool | None = None,
) -> ReviewDefaults:
    """Change some of the defaults; the ones left as None keep their value."""
    if strictness is not None and strictness not in STRICTNESS_LEVELS:
        raise SettingsError(f"unknown strictness {strictness!r}")
    if effort is not None and effort not in EFFORT_LEVELS:
        raise SettingsError(f"unknown effort {effort!r}; choose low, medium, high or auto")
    value = review_defaults(session)
    if instructions is not None:
        value = replace(value, instructions=instructions)
    if strictness is not None:
        value = replace(value, strictness=strictness)
    if effort is not None:
        value = replace(value, effort=effort)
    if checklists is not None:
        value = replace(value, checklists=checklists)
    if test_files is not None:
        value = replace(value, test_files=test_files)
    row = session.get(AppSetting, DEFAULTS_KEY)
    if row is None:
        session.add(AppSetting(key=DEFAULTS_KEY, value=value.to_json()))
    else:
        row.value = value.to_json()
    session.flush()
    return value


def repo_strictness(session: Session, repo: Repo) -> str:
    """The repository's strictness (review.strictness): its own choice, else the default."""
    own = repo.strictness
    return own if own in STRICTNESS_LEVELS else review_defaults(session).strictness


def review_instructions(session: Session, repo: Repo) -> str:
    """The instructions reviews of this repository follow: the default ones for every
    repository, then the repository's own."""
    common = review_defaults(session).instructions.strip()
    own = repo.instructions.strip()
    if common and own:
        return f"For every repository:\n{common}\n\nFor this repository:\n{own}"
    return common or own


# A repository's own choices are stored by repository id under "repos"; an id that is absent
# follows the default. Older versions kept checklists as a list of repositories turned off
# ("off_repos") and test files as a list turned on ("on_repos"); those still count as choices.
CHECKLISTS_KEY: Final = "checklists"
TEST_FILES_KEY: Final = "test_files"
EFFORT_KEY: Final = "review_effort"
_LEGACY_LISTS: Final = {CHECKLISTS_KEY: ("off_repos", False), TEST_FILES_KEY: ("on_repos", True)}


def _repo_choice(session: Session, key: str, repo_id: int) -> object | None:
    row = session.get(AppSetting, key)
    if row is None:
        return None
    repos = row.value.get("repos", {})
    if isinstance(repos, dict) and str(repo_id) in repos:
        chosen: object = repos[str(repo_id)]
        return chosen
    if key in _LEGACY_LISTS:
        name, value = _LEGACY_LISTS[key]
        listed = row.value.get(name, [])
        if isinstance(listed, list) and repo_id in listed:
            return value
    return None


def _save_repo_choice(session: Session, key: str, repo_id: int, value: object | None) -> None:
    """Store a repository's choice, or with None go back to the default."""
    row = session.get(AppSetting, key)
    stored: dict[str, Any] = dict(row.value) if row is not None else {}
    current = stored.get("repos", {})
    repos = {str(k): v for k, v in current.items()} if isinstance(current, dict) else {}
    repos.pop(str(repo_id), None)
    if value is not None:
        repos[str(repo_id)] = value
    stored["repos"] = repos
    if key in _LEGACY_LISTS:
        name, _ = _LEGACY_LISTS[key]
        listed = stored.get(name, [])
        stored[name] = [r for r in listed if r != repo_id] if isinstance(listed, list) else []
    if row is None:
        session.add(AppSetting(key=key, value=stored))
    else:
        row.value = stored
    session.flush()


def checklists_choice(session: Session, repo_id: int) -> bool | None:
    """The repository's own choice about the language checklists, or None for the default."""
    value = _repo_choice(session, CHECKLISTS_KEY, repo_id)
    return value if isinstance(value, bool) else None


def checklists_enabled(session: Session, repo_id: int) -> bool:
    """Whether reviews of this repository use the language checklists (on by default)."""
    own = checklists_choice(session, repo_id)
    return review_defaults(session).checklists if own is None else own


def save_checklists_enabled(session: Session, repo_id: int, enabled: bool | None) -> bool:
    """Turn the checklists on or off for the repository, or with None follow the default."""
    _save_repo_choice(session, CHECKLISTS_KEY, repo_id, enabled)
    return checklists_enabled(session, repo_id)


def reviews_test_files_choice(session: Session, repo_id: int) -> bool | None:
    """The repository's own choice about reviewing test files, or None for the default."""
    value = _repo_choice(session, TEST_FILES_KEY, repo_id)
    return value if isinstance(value, bool) else None


def reviews_test_files(session: Session, repo_id: int) -> bool:
    """Whether reviews of this repository read test and spec files (off by default).
    Off, they are still listed with the PR's files, so reviewers know tests were changed."""
    own = reviews_test_files_choice(session, repo_id)
    return review_defaults(session).test_files if own is None else own


def save_reviews_test_files(session: Session, repo_id: int, reviewed: bool | None) -> bool:
    """Review test files in the repository or not, or with None follow the default."""
    _save_repo_choice(session, TEST_FILES_KEY, repo_id, reviewed)
    return reviews_test_files(session, repo_id)


def review_effort_choice(session: Session, repo_id: int) -> str | None:
    """The repository's own review effort, or None for the default."""
    value = _repo_choice(session, EFFORT_KEY, repo_id)
    return value if isinstance(value, str) and value in EFFORT_LEVELS else None


def default_effort(session: Session, fallback: str = "medium") -> str:
    """The review effort of repositories that have not chosen one."""
    return review_defaults(session).effort or fallback


def review_effort(session: Session, repo_id: int, default: str = "medium") -> str:
    """The repository's review effort (review.effort): low, medium, high or auto. `default`
    is the app's configured one, used when no default was chosen in Settings either."""
    return review_effort_choice(session, repo_id) or default_effort(session, default)


def save_review_effort(session: Session, repo_id: int, level: str | None) -> str | None:
    """Set the repository's review effort, or with None follow the default."""
    if level is not None and level not in EFFORT_LEVELS:
        raise SettingsError(f"unknown effort {level!r}; choose low, medium, high or auto")
    _save_repo_choice(session, EFFORT_KEY, repo_id, level)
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
