"""The agent registry: built-in agents seeded from code, and detached copies for a run."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from prwb.db.models import Agent, AgentVersion
from prwb.review.agents import DEFAULT_AGENTS, REQUIRED_SLUGS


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
