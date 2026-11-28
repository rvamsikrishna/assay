"""The agent registry over HTTP: list, edit settings, version prompts, add and delete agents."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from assay import pragent
from assay.agent_registry import (
    KNOWN_MODELS,
    MAX_PROMPT_CHARS,
    AgentError,
    AgentSettings,
    create_agent,
    current_prompt,
    default_prompt,
    delete_agent,
    get_agent,
    reset_prompt,
    save_prompt,
    sync_builtin_agents,
    update_agent,
)
from assay.agent_stats import AgentStats, Report, build_report
from assay.db.models import (
    Agent,
    AgentRun,
    AgentRunStatus,
    AgentTrial,
    AgentVersion,
    AnalysisRun,
    PullRequest,
    RunStatus,
)
from assay.llm.pricing import price_for
from assay.pipeline.common import latest_run
from assay.pipeline.specialists import asked_together
from assay.pipeline.trial import TrialError, start_trial
from assay.review.agents import AGENT_TEMPLATE, REQUIRED_SLUGS, describe_rule
from assay.review.categories import CATEGORIES
from assay.review.effort import LEVELS, preset
from assay.web.api import NotifyDep, ServicesDep, SessionDep

router = APIRouter(prefix="/api")
TRIALS_SHOWN = 5


class AgentPatchBody(BaseModel):
    name: str | None = None
    when_relevant: str | None = None
    enabled: bool | None = None
    always_run: bool | None = None
    categories: list[str] | None = None
    path_rules: list[str] | None = None
    # A model name; an empty string goes back to the default model.
    model: str | None = None


class NewAgentBody(BaseModel):
    name: str
    when_relevant: str = ""
    categories: list[str] = Field(min_length=1)
    prompt: str = Field(max_length=MAX_PROMPT_CHARS * 2)
    path_rules: list[str] = Field(default_factory=list)
    always_run: bool = False


class PromptBody(BaseModel):
    prompt: str = Field(max_length=MAX_PROMPT_CHARS * 2)


class TrialBody(BaseModel):
    pr_id: int
    prompt: str = Field(max_length=MAX_PROMPT_CHARS * 2)


class OverridesBody(BaseModel):
    add: list[str] = Field(default_factory=list, max_length=50)
    remove: list[str] = Field(default_factory=list, max_length=50)


def running_now(session: Session) -> dict[str, list[dict[str, Any]]]:
    """By agent, the PRs whose running analysis has that agent at work now."""
    rows = session.execute(
        select(AgentRun.agent_slug, AnalysisRun.id, PullRequest)
        .join(AnalysisRun, AnalysisRun.id == AgentRun.run_id)
        .join(PullRequest, PullRequest.id == AnalysisRun.pr_id)
        .where(
            AgentRun.status == AgentRunStatus.RUNNING,
            AnalysisRun.status == RunStatus.RUNNING,
        )
        .order_by(AgentRun.id)
    )
    running: dict[str, list[dict[str, Any]]] = {}
    for slug, run_id, pr in rows:
        running.setdefault(slug, []).append(
            {
                "pr_id": pr.id,
                "run_id": run_id,
                "label": f"{pr.repo.full_name}#{pr.number}",
                "title": pr.title,
            }
        )
    return running


def agent_summary(
    session: Session,
    agent: Agent,
    report: Report | None = None,
    running: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    shipped = default_prompt(agent)
    report = report if report is not None else build_report(session)
    stats = report.agents.get(agent.slug, AgentStats())
    running = running if running is not None else running_now(session)
    return {
        "stats": stats.to_json(),
        # Running analyses where this agent is at work now.
        "running_on": running.get(agent.slug, []),
        # Hand-written comments under this agent's headings that no finding covered.
        "misses": {c: report.misses[c] for c in agent.categories if report.misses[c]},
        "slug": agent.slug,
        "name": agent.name,
        "built_in": agent.built_in,
        "enabled": agent.enabled,
        "required": agent.slug in REQUIRED_SLUGS,
        "always_run": agent.always_run,
        "categories": list(agent.categories),
        "when_relevant": agent.when_relevant,
        "model": agent.model_override,
        "version": agent.current_version,
        "modified": shipped is not None and current_prompt(session, agent).strip() != shipped,
        "rules": [describe_rule(rule) for rule in agent.rules],
        "path_rules": [str(rule["path"]) for rule in agent.rules if "path" in rule],
        "extra_context": list(agent.extra_context),
        # The review efforts at which the agent is asked in the combined call, on the
        # combined model whatever its own.
        "together_at": together_levels(agent),
    }


def together_levels(agent: Agent) -> list[str]:
    return [
        level
        for level in LEVELS
        if asked_together(agent.slug, agent.extra_context, preset(level).combine)
    ]


def agent_detail(session: Session, agent: Agent) -> dict[str, Any]:
    versions = session.scalars(
        select(AgentVersion)
        .where(AgentVersion.agent_id == agent.id)
        .order_by(AgentVersion.version.desc())
    )
    return {
        **agent_summary(session, agent),
        "prompt": current_prompt(session, agent),
        "default_prompt": default_prompt(agent),
        "versions": [
            {
                "version": v.version,
                "origin": v.origin,
                "created_at": v.created_at.isoformat(),
                "prompt": v.prompt,
            }
            for v in versions
        ],
    }


def _agent_or_404(session: Session, slug: str) -> Agent:
    sync_builtin_agents(session)
    agent = get_agent(session, slug)
    if agent is None:
        raise HTTPException(404, "agent not found")
    return agent


@router.get("/agents")
def agents(session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    sync_builtin_agents(session)
    rows = session.scalars(select(Agent).order_by(Agent.built_in.desc(), Agent.id))
    report = build_report(session)
    running = running_now(session)
    return {
        "agents": [agent_summary(session, a, report, running) for a in rows],
        "misses": dict(report.misses),
        "template": AGENT_TEMPLATE,
        "models": list(KNOWN_MODELS),
        "default_model": services.model("specialist"),
        "combined_model": services.model("combined"),
        # Input price per million tokens, to say what a model of its own costs.
        "input_prices": {m: price_for(m).input for m in KNOWN_MODELS},
        # Whether reviewers are asked together at all (Settings.combine_reviewers).
        "combines": services.settings.combine_reviewers,
        "pr_agent": {
            "installed": pragent.installed_version(services.settings.data_dir)
            if services.settings.pr_agent_command is None
            else "custom",
            "expected": pragent.PR_AGENT_VERSION,
        },
        "categories": CATEGORIES,
    }


@router.post("/agents/clear-models")
def clear_models(session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    """Every agent back on the default model: one model family shares one cached pack."""
    rows = list(session.scalars(select(Agent).where(Agent.model_override.is_not(None))))
    for row in rows:
        row.model_override = None
    session.commit()
    services.events.bump()
    return {"cleared": len(rows)}


@router.get("/agents/{slug}")
def agent(slug: str, session: SessionDep) -> dict[str, Any]:
    return agent_detail(session, _agent_or_404(session, slug))


@router.patch("/agents/{slug}")
def patch_agent(
    slug: str, body: AgentPatchBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    agent = _agent_or_404(session, slug)
    changes = AgentSettings(
        name=body.name,
        when_relevant=body.when_relevant,
        enabled=body.enabled,
        always_run=body.always_run,
        categories=body.categories,
        path_rules=body.path_rules,
        model_override=body.model or None,
        clear_model_override=body.model == "",
    )
    try:
        update_agent(session, agent, changes)
    except AgentError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    services.events.bump()
    return agent_detail(session, agent)


@router.post("/agents/{slug}/prompt")
def put_prompt(
    slug: str, body: PromptBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    agent = _agent_or_404(session, slug)
    try:
        save_prompt(session, agent, body.prompt)
    except AgentError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    services.events.bump()
    return agent_detail(session, agent)


@router.post("/agents/{slug}/reset")
def reset(slug: str, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    agent = _agent_or_404(session, slug)
    try:
        reset_prompt(session, agent)
    except AgentError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    services.events.bump()
    return agent_detail(session, agent)


@router.post("/agents")
def new_agent(body: NewAgentBody, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    try:
        created = create_agent(
            session,
            body.name,
            body.categories,
            body.prompt,
            AgentSettings(
                when_relevant=body.when_relevant,
                path_rules=body.path_rules,
                always_run=body.always_run,
            ),
        )
    except AgentError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    services.events.bump()
    return agent_detail(session, created)


def trial_view(trial: AgentTrial, pr: PullRequest | None) -> dict[str, Any]:
    return {
        "id": trial.id,
        "pr_id": trial.pr_id,
        "pr": f"{pr.repo.full_name}#{pr.number} {pr.title}" if pr is not None else "",
        "status": trial.status,
        "error": trial.error,
        "prompt": trial.prompt,
        "result": trial.result,
        "cost_usd": round(trial.cost_usd, 4),
        "created_at": trial.created_at.isoformat(),
    }


@router.get("/agents/{slug}/trials")
def trials(slug: str, session: SessionDep) -> dict[str, Any]:
    """Recent trials of this agent, and the PRs it can be tried on."""
    _agent_or_404(session, slug)
    rows = session.scalars(
        select(AgentTrial)
        .where(AgentTrial.agent_slug == slug)
        .order_by(AgentTrial.id.desc())
        .limit(TRIALS_SHOWN)
    )
    prs = []
    for pr in session.scalars(select(PullRequest).order_by(PullRequest.updated_at.desc())):
        if latest_run(session, pr.id, done_only=True) is not None:
            prs.append({"id": pr.id, "label": f"{pr.repo.full_name}#{pr.number} {pr.title}"})
    return {
        "trials": [trial_view(t, session.get(PullRequest, t.pr_id)) for t in rows],
        "prs": prs,
    }


@router.post("/agents/{slug}/trials")
def new_trial(
    slug: str,
    body: TrialBody,
    session: SessionDep,
    services: ServicesDep,
    notify: NotifyDep,
) -> dict[str, Any]:
    _agent_or_404(session, slug)
    if session.get(PullRequest, body.pr_id) is None:
        raise HTTPException(404, "pull request not found")
    try:
        trial = start_trial(session, slug, body.pr_id, body.prompt)
    except TrialError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    notify()
    services.events.bump()
    return trial_view(trial, session.get(PullRequest, body.pr_id))


@router.put("/prs/{pr_id}/agents")
def set_overrides(
    pr_id: int, body: OverridesBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    """Agents to add to or remove from this PR's analyses; applied by the next analysis."""
    pr = session.get(PullRequest, pr_id)
    if pr is None:
        raise HTTPException(404, "pull request not found")
    sync_builtin_agents(session)
    known = set(session.scalars(select(Agent.slug)))
    add = list(dict.fromkeys(body.add))
    remove = list(dict.fromkeys(body.remove))
    if unknown := [s for s in [*add, *remove] if s not in known]:
        raise HTTPException(422, f"Unknown agent: {', '.join(unknown)}.")
    if required := [s for s in remove if s in REQUIRED_SLUGS]:
        raise HTTPException(422, f"{', '.join(required)} runs on every PR and cannot be removed.")
    if both := set(add) & set(remove):
        raise HTTPException(422, f"Cannot both add and remove: {', '.join(sorted(both))}.")
    pr.agent_overrides = {"add": add, "remove": remove}
    session.commit()
    services.events.bump()
    return pr.agent_overrides


@router.delete("/agents/{slug}")
def remove_agent(slug: str, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    agent = _agent_or_404(session, slug)
    try:
        delete_agent(session, agent)
    except AgentError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    services.events.bump()
    return {"deleted": slug}
