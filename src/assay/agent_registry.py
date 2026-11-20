"""The agent registry: built-in agents seeded from code, and detached copies for a run."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from assay.config import DEFAULT_MODELS
from assay.db.models import Agent, AgentVersion, Repo
from assay.review.agents import DEFAULT_AGENTS, DEFAULTS_BY_SLUG, REQUIRED_SLUGS
from assay.review.categories import CATEGORY_SLUGS

# Models an agent may be switched to. Caches are per model, so a different model pays for its
# own copy of the shared context.
KNOWN_MODELS: Final = tuple(dict.fromkeys(DEFAULT_MODELS.values()))


@dataclass(frozen=True)
class AgentConfig:
    """What a run needs to know about an agent, detached from the session."""

    slug: str
    name: str
    when_relevant: str
    categories: tuple[str, ...]
    always_run: bool
    rules: tuple[dict[str, Any], ...]
    extra_context: tuple[str, ...]
    enabled: bool
    repo_ids: tuple[int, ...]
    model_override: str | None
    version: int
    prompt: str

    @property
    def required_by_code(self) -> bool:
        return self.slug in REQUIRED_SLUGS

    def in_scope(self, repo_id: int) -> bool:
        return not self.repo_ids or repo_id in self.repo_ids


def sync_builtin_agents(session: Session) -> int:
    """Add any built-in agent missing from the registry. Returns how many were added.

    Agents already present are left alone, so the user's edits and settings survive.
    """
    present = set(session.scalars(select(Agent.slug)))
    added = 0
    for spec in DEFAULT_AGENTS:
        if spec.slug in present:
            continue
        agent = Agent(
            slug=spec.slug,
            name=spec.name,
            when_relevant=spec.when_relevant,
            categories=list(spec.categories),
            always_run=spec.always_run,
            rules=[dict(rule) for rule in spec.rules],
            extra_context=list(spec.extra_context),
            enabled=spec.enabled,
            built_in=True,
            current_version=1,
        )
        session.add(agent)
        session.flush()
        session.add(AgentVersion(agent_id=agent.id, version=1, prompt=spec.prompt))
        added += 1
    if added:
        session.flush()
    return added


def _config(agent: Agent, version: AgentVersion) -> AgentConfig:
    return AgentConfig(
        slug=agent.slug,
        name=agent.name,
        when_relevant=agent.when_relevant,
        categories=tuple(agent.categories),
        always_run=agent.always_run,
        rules=tuple(agent.rules),
        extra_context=tuple(agent.extra_context),
        enabled=agent.enabled,
        repo_ids=tuple(int(r) for r in agent.repo_ids),
        model_override=agent.model_override,
        version=version.version,
        prompt=version.prompt,
    )


def _version(session: Session, agent: Agent, version: int) -> AgentVersion | None:
    return session.scalar(
        select(AgentVersion).where(
            AgentVersion.agent_id == agent.id, AgentVersion.version == version
        )
    )


def load_agents(session: Session) -> list[AgentConfig]:
    """Every registered agent at its current version, required ones first, then by age."""
    sync_builtin_agents(session)
    configs: list[AgentConfig] = []
    for agent in session.scalars(select(Agent).order_by(Agent.id)):
        version = _version(session, agent, agent.current_version)
        if version is not None:
            configs.append(_config(agent, version))
    configs.sort(key=lambda c: not c.required_by_code)
    return configs


def agent_at_version(session: Session, slug: str, version: int) -> AgentConfig | None:
    """An agent with the prompt of a given version, as recorded in a run's plan."""
    agent = session.scalar(select(Agent).where(Agent.slug == slug))
    if agent is None:
        return None
    saved = _version(session, agent, version)
    return _config(agent, saved) if saved is not None else None


def agent_names(session: Session) -> dict[str, str]:
    return {row.slug: row.name for row in session.execute(select(Agent.slug, Agent.name))}


# --- managing the registry (the Agents page) --------------------------------------------------

MAX_PROMPT_CHARS = 20_000
MAX_NAME_CHARS = 100
MAX_WHEN_RELEVANT_CHARS = 500
MAX_PATH_RULES = 20
# Taken by pages of the app (/agents/new).
_RESERVED_SLUGS = {"new"}


class AgentError(ValueError):
    """A change to the registry that is not allowed; the message is shown to the user."""


@dataclass(frozen=True)
class AgentSettings:
    """Fields of an agent the user can change. None leaves a field as it is."""

    name: str | None = None
    when_relevant: str | None = None
    enabled: bool | None = None
    always_run: bool | None = None
    categories: list[str] | None = None
    repo_ids: list[int] | None = None
    path_rules: list[str] | None = None
    model_override: str | None = None
    clear_model_override: bool = False


def get_agent(session: Session, slug: str) -> Agent | None:
    return session.scalar(select(Agent).where(Agent.slug == slug))


def current_prompt(session: Session, agent: Agent) -> str:
    version = _version(session, agent, agent.current_version)
    return version.prompt if version is not None else ""


def default_prompt(agent: Agent) -> str | None:
    spec = DEFAULTS_BY_SLUG.get(agent.slug)
    return spec.prompt if agent.built_in and spec is not None else None


def slug_for(session: Session, name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48] or "agent"
    if base in _RESERVED_SLUGS:
        base += "-agent"
    taken = set(session.scalars(select(Agent.slug)))
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    return slug


def check_prompt(prompt: str) -> str:
    text = prompt.strip()
    if not text:
        raise AgentError("The prompt cannot be empty.")
    if len(text) > MAX_PROMPT_CHARS:
        raise AgentError(f"The prompt is longer than {MAX_PROMPT_CHARS} characters.")
    return text


def _check_name(name: str) -> str:
    text = name.strip()
    if not text or len(text) > MAX_NAME_CHARS:
        raise AgentError(f"The name must be 1 to {MAX_NAME_CHARS} characters.")
    return text


def _check_categories(categories: list[str]) -> list[str]:
    unknown = [c for c in categories if c not in CATEGORY_SLUGS]
    if unknown:
        raise AgentError(f"Unknown heading: {', '.join(unknown)}.")
    if not categories:
        raise AgentError("Choose at least one heading for the agent's findings.")
    return list(dict.fromkeys(categories))


def _check_path_rules(patterns: list[str]) -> list[dict[str, Any]]:
    cleaned = [p.strip() for p in patterns if p.strip()]
    if len(cleaned) > MAX_PATH_RULES:
        raise AgentError(f"At most {MAX_PATH_RULES} path rules.")
    for pattern in cleaned:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise AgentError(
                f"Path rule {pattern!r} is not a valid regular expression: {exc}."
            ) from exc
    return [{"path": p} for p in cleaned]


def _check_repo_ids(session: Session, repo_ids: list[int]) -> list[int]:
    known = set(session.scalars(select(Repo.id)))
    missing = [r for r in repo_ids if r not in known]
    if missing:
        raise AgentError(f"Unknown repository id: {', '.join(map(str, missing))}.")
    return sorted(set(repo_ids))


def _check_model(model: str) -> str:
    if model not in KNOWN_MODELS:
        raise AgentError(f"Unknown model {model!r}. Choose one of: {', '.join(KNOWN_MODELS)}.")
    return model


def save_prompt(session: Session, agent: Agent, prompt: str, origin: str = "edited") -> int:
    """Store the prompt as a new version, unless it is the current text. Returns the version."""
    text = check_prompt(prompt)
    if text == current_prompt(session, agent).strip():
        return agent.current_version
    latest = session.scalar(
        select(func.max(AgentVersion.version)).where(AgentVersion.agent_id == agent.id)
    )
    number = int(latest or 0) + 1
    session.add(AgentVersion(agent_id=agent.id, version=number, prompt=text, origin=origin))
    agent.current_version = number
    session.flush()
    return number


def reset_prompt(session: Session, agent: Agent) -> int:
    shipped = default_prompt(agent)
    if shipped is None:
        raise AgentError("Only built-in agents have a default prompt to reset to.")
    return save_prompt(session, agent, shipped, origin="reset")


def _check_allowed(agent: Agent, changes: AgentSettings) -> None:
    required = agent.slug in REQUIRED_SLUGS
    if changes.enabled is False and required:
        raise AgentError(f"{agent.name} runs on every PR and cannot be disabled.")
    if changes.repo_ids and required:
        raise AgentError(f"{agent.name} runs on every PR and cannot be limited to repositories.")
    if agent.built_in and (
        changes.categories is not None
        or changes.path_rules is not None
        or changes.always_run is not None
    ):
        raise AgentError("The headings and rules of a built-in agent are fixed.")


def update_agent(session: Session, agent: Agent, changes: AgentSettings) -> None:
    _check_allowed(agent, changes)
    if changes.name is not None:
        agent.name = _check_name(changes.name)
    if changes.when_relevant is not None:
        text = changes.when_relevant.strip()
        if len(text) > MAX_WHEN_RELEVANT_CHARS:
            raise AgentError(
                f"'When relevant' is longer than {MAX_WHEN_RELEVANT_CHARS} characters."
            )
        agent.when_relevant = text
    if changes.enabled is not None:
        agent.enabled = changes.enabled
    if changes.always_run is not None:
        agent.always_run = changes.always_run
    if changes.categories is not None:
        agent.categories = _check_categories(changes.categories)
    if changes.repo_ids is not None:
        agent.repo_ids = _check_repo_ids(session, changes.repo_ids)
    if changes.path_rules is not None:
        agent.rules = _check_path_rules(changes.path_rules)
    if changes.clear_model_override:
        agent.model_override = None
    elif changes.model_override is not None:
        agent.model_override = _check_model(changes.model_override)
    session.flush()


def create_agent(
    session: Session, name: str, categories: list[str], prompt: str, settings: AgentSettings
) -> Agent:
    """A custom agent. `settings` carries the optional fields (when relevant, rules, scope)."""
    sync_builtin_agents(session)
    checked_name = _check_name(name)
    agent = Agent(
        slug=slug_for(session, checked_name),
        name=checked_name,
        when_relevant="",
        categories=_check_categories(categories),
        always_run=False,
        rules=[],
        extra_context=[],
        built_in=False,
        repo_ids=[],
        current_version=1,
    )
    text = check_prompt(prompt)
    session.add(agent)
    session.flush()
    update_agent(session, agent, settings)
    session.add(AgentVersion(agent_id=agent.id, version=1, prompt=text, origin="created"))
    session.flush()
    return agent


def delete_agent(session: Session, agent: Agent) -> None:
    """Custom agents only. Past runs keep their results: they refer to the agent by slug."""
    if agent.built_in:
        raise AgentError("Built-in agents can be disabled but not deleted.")
    for version in list(agent.versions):
        session.delete(version)
    session.flush()
    session.delete(agent)
    session.flush()
