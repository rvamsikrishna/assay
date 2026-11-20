"""Probing over HTTP (PLAN.md section 6): the Probe tab, its probes and runs, and Settings."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.app_settings import SettingsError, probing_backend, save_probing_backend
from assay.db.models import Probe, ProbeRun, ProbeTarget, Repo
from assay.pipeline.common import review_snapshot
from assay.probe.planner import queue_interpret, queue_suggest
from assay.probe.service import (
    ProbeError,
    apply_fields,
    availability,
    draft_from_run,
    ensure_target,
    new_probe,
    panel,
    probe_view,
    queue_run,
    run_active,
    run_view,
    set_default_stubs,
    target_view,
    test_for_run,
)
from assay.services import Services
from assay.web.api import NotifyDep, ServicesDep, SessionDep, _changed, _get_pr

router = APIRouter(prefix="/api")


class TargetBody(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    qualname: str = Field(min_length=1, max_length=300)


class ProbeBody(BaseModel):
    """A probe's fields. Left out: unchanged (or the target's defaults, for a new probe)."""

    label: str | None = Field(default=None, max_length=300)
    args: list[Any] | None = None
    kwargs: dict[str, Any] | None = None
    receiver: dict[str, Any] | None = None
    stubs: list[Any] | None = None
    expect: dict[str, Any] | None = None
    trace: bool | None = None
    # Set to true to clear the receiver (null is "unchanged").
    clear_receiver: bool = False


class TextBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class StubsBody(BaseModel):
    stubs: list[Any]


class EnabledBody(BaseModel):
    enabled: bool


class BackendBody(BaseModel):
    backend: str = Field(min_length=1, max_length=64)


def _fields(body: ProbeBody) -> dict[str, Any]:
    fields = body.model_dump(exclude_none=True, exclude={"clear_receiver"})
    if body.clear_receiver:
        fields["receiver"] = None
    return fields


def _target(session: Session, target_id: int) -> ProbeTarget:
    target = session.get(ProbeTarget, target_id)
    if target is None:
        raise HTTPException(404, "probe target not found")
    return target


def _probe(session: Session, probe_id: int) -> Probe:
    probe = session.get(Probe, probe_id)
    if probe is None:
        raise HTTPException(404, "probe not found")
    return probe


def _head(session: Session, pr_id: int) -> str | None:
    snapshot = review_snapshot(session, pr_id)
    return snapshot.head_sha if snapshot is not None else None


def _done(session: Session, services: Services, notify: Callable[[], None] | None = None) -> None:
    session.commit()
    _changed(services, notify)


@router.get("/prs/{pr_id}/probe")
def get_panel(pr_id: int, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    _get_pr(session, pr_id)
    return panel(session, services, pr_id)


@router.post("/prs/{pr_id}/probe/targets")
def add_target(
    pr_id: int, body: TargetBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    _get_pr(session, pr_id)
    try:
        target = ensure_target(session, services, pr_id, body.path, body.qualname)
    except ProbeError as exc:
        raise HTTPException(422, str(exc)) from exc
    view = target_view(target, _head(session, pr_id))
    _done(session, services)
    return view


@router.put("/probe-targets/{target_id}/stubs")
def put_stubs(
    target_id: int, body: StubsBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    """The stubs new probes of this function start with."""
    target = _target(session, target_id)
    try:
        set_default_stubs(target, body.stubs)
    except ProbeError as exc:
        raise HTTPException(422, str(exc)) from exc
    view = target_view(target, _head(session, target.pr_id))
    _done(session, services)
    return view


@router.post("/probe-targets/{target_id}/suggest")
def suggest_cases(
    target_id: int, session: SessionDep, services: ServicesDep, notify: NotifyDep
) -> dict[str, Any]:
    target = _target(session, target_id)
    try:
        queue_suggest(session, target)
    except ProbeError as exc:
        raise HTTPException(409, str(exc)) from exc
    _done(session, services, notify)
    return {"queued": True}


@router.post("/probe-targets/{target_id}/interpret")
def interpret_words(
    target_id: int, body: TextBody, session: SessionDep, services: ServicesDep, notify: NotifyDep
) -> dict[str, Any]:
    """Turn what you typed into a probe; it is kept for you to check, not run."""
    target = _target(session, target_id)
    try:
        queue_interpret(session, target, body.text)
    except ProbeError as exc:
        raise HTTPException(422, str(exc)) from exc
    target.typed_error = None
    _done(session, services, notify)
    return {"queued": True}


@router.post("/probe-targets/{target_id}/probes")
def add_probe(
    target_id: int, body: ProbeBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    target = _target(session, target_id)
    try:
        probe = new_probe(session, target, _fields(body))
    except ProbeError as exc:
        raise HTTPException(422, str(exc)) from exc
    view = probe_view(probe, _head(session, target.pr_id))
    _done(session, services)
    return view


@router.post("/probe-targets/{target_id}/run")
def run_all(
    target_id: int, session: SessionDep, services: ServicesDep, notify: NotifyDep
) -> dict[str, Any]:
    """Run every probe of the function that is not already running."""
    target = _target(session, target_id)
    queued = 0
    try:
        for probe in target.probes:
            if not run_active(session, probe.id):
                queue_run(session, probe)
                queued += 1
    except ProbeError as exc:
        raise HTTPException(409, str(exc)) from exc
    _done(session, services, notify)
    return {"queued": queued}


@router.patch("/probes/{probe_id}")
def change_probe(
    probe_id: int, body: ProbeBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    probe = _probe(session, probe_id)
    try:
        apply_fields(probe, _fields(body))
    except ProbeError as exc:
        raise HTTPException(422, str(exc)) from exc
    if probe.origin == "suggested":
        probe.origin = "manual"  # yours now: a new suggestion will not replace it
    session.flush()
    view = probe_view(probe, _head(session, probe.target.pr_id))
    _done(session, services)
    return view


@router.delete("/probes/{probe_id}")
def delete_probe(probe_id: int, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    probe = _probe(session, probe_id)
    if run_active(session, probe_id):
        raise HTTPException(409, "Wait for the run to finish before deleting the probe.")
    session.delete(probe)
    _done(session, services)
    return {"deleted": probe_id}


@router.post("/probes/{probe_id}/run")
def run_one(
    probe_id: int, session: SessionDep, services: ServicesDep, notify: NotifyDep
) -> dict[str, Any]:
    probe = _probe(session, probe_id)
    try:
        run = queue_run(session, probe)
    except ProbeError as exc:
        raise HTTPException(409, str(exc)) from exc
    view = run_view(run)
    _done(session, services, notify)
    return view


@router.get("/probe-runs/{run_id}")
def get_run(run_id: int, session: SessionDep) -> dict[str, Any]:
    """One run in full: its trace and the environment's install log included."""
    run = session.get(ProbeRun, run_id)
    if run is None:
        raise HTTPException(404, "probe run not found")
    return run_view(run, full=True)


@router.get("/probe-runs/{run_id}/test")
def run_as_test(run_id: int, session: SessionDep) -> dict[str, str]:
    """The run as a unit test the author can keep."""
    run = session.get(ProbeRun, run_id)
    if run is None or run.status != "done":
        raise HTTPException(404, "finished probe run not found")
    return test_for_run(run)


@router.post("/probe-runs/{run_id}/draft")
def run_as_draft(run_id: int, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    """A draft review comment from the run, in the Review tab, not selected for posting."""
    try:
        draft = draft_from_run(session, services, run_id)
    except ProbeError as exc:
        raise HTTPException(409, str(exc)) from exc
    draft_id = draft.id
    _done(session, services)
    return {"id": draft_id, "path": draft.path, "line": draft.start_line}


# Settings > Probing.


def _settings_view(session: Session, services: Services) -> dict[str, Any]:
    registry = services.probing
    plugins = []
    for info in registry.plugins():
        entry: dict[str, Any] = {
            "kind": info.kind,
            "name": info.name,
            "label": info.label,
            "version": info.version,
            "source": info.source,
        }
        if info.kind == "backend":
            backend = registry.backends[info.name]
            ready = availability(backend)
            entry.update({"ok": ready.ok, "detail": ready.detail, "isolated": backend.isolated})
        plugins.append(entry)
    repos = session.scalars(select(Repo).order_by(Repo.owner, Repo.name))
    return {
        "backend": probing_backend(session),
        "plugins": plugins,
        "problems": list(registry.problems),
        "repos": [
            {"id": r.id, "full_name": r.full_name, "enabled": r.probing_enabled} for r in repos
        ],
    }


@router.get("/probing")
def probing_settings(session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    return _settings_view(session, services)


@router.put("/probing")
def choose_backend(body: BackendBody, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    try:
        save_probing_backend(session, body.backend, services.probing.backends)
    except SettingsError as exc:
        raise HTTPException(422, str(exc)) from exc
    view = _settings_view(session, services)
    _done(session, services)
    return view


@router.put("/repos/{repo_id}/probing")
def repo_probing(
    repo_id: int, body: EnabledBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    """Allow, or stop, running code from this repository's PRs in the sandbox."""
    repo = session.get(Repo, repo_id)
    if repo is None:
        raise HTTPException(404, "repository not found")
    repo.probing_enabled = body.enabled
    _done(session, services)
    return {"id": repo.id, "full_name": repo.full_name, "enabled": repo.probing_enabled}
