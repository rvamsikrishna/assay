"""Probes in the app: the functions a PR changes, the probes you keep, and running them.

Runs are jobs (`run_probe`): the head commit is exported, the environment prepared, the call
made in the sandbox and the result judged against what you expected. Nothing runs unless
running code is turned on for the repository, and a run reads exactly the arguments, stubs and
expectation saved when it was queued.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.analysis.paths import generated_reason, is_secret_path
from assay.app_settings import probing_backend
from assay.db.engine import session_scope
from assay.db.models import (
    AnalysisRun,
    DraftComment,
    DraftOrigin,
    DraftState,
    Job,
    JobStatus,
    Probe,
    ProbeRun,
    ProbeTarget,
    PullRequest,
    Repo,
    RunStatus,
    Side,
)
from assay.db.types import utcnow
from assay.git.diff_parse import DiffSide, FileStatus, LineKind
from assay.pipeline.common import (
    PipelineError,
    SnapshotView,
    load_snapshot_view,
    local_mirror,
    review_snapshot,
)
from assay.probe.plugins import Availability, SandboxBackend, SandboxError
from assay.probe.protocol import ProbeRequest, Stub, check_expect, judge
from assay.probe.runner import call, prepare
from assay.probe.testcode import comment_body, unit_test
from assay.probe.workspace import MirrorFiles, export_tree
from assay.services import Services

PROBE_RUN_JOB: Final = "probe_run"
MAX_PROBE_JSON: Final = 100_000
MAX_STUBS: Final = 30
MAX_LABEL: Final = 300
AVAILABILITY_SECONDS: Final = 30.0
OFF_MESSAGE: Final = (
    "Running code is off for this repository. Turn it on in Settings > Probing: the function "
    "runs in a sandbox with no network and no access to your files or secrets."
)


class ProbeError(ValueError):
    """Something you asked for that cannot be done; the message is shown to you."""


_availability: dict[str, tuple[float, Availability]] = {}
_availability_lock = threading.Lock()


def availability(backend: SandboxBackend, *, fresh: bool = False) -> Availability:
    """Whether a sandbox works, checked at most every half minute."""
    now = time.monotonic()
    with _availability_lock:
        cached = _availability.get(backend.name)
        if cached and not fresh and now - cached[0] < AVAILABILITY_SECONDS:
            return cached[1]
    found = backend.available()
    with _availability_lock:
        _availability[backend.name] = (now, found)
    return found


# The functions a PR changes.


def _callers(view: SnapshotView, name: str) -> list[dict[str, Any]]:
    for entry in view.call_sites:
        if entry.get("symbol") == name:
            return [dict(hit) for hit in entry.get("hits", [])]
    return []


def pr_functions(services: Services, view: SnapshotView) -> list[dict[str, Any]]:
    """Every function in the PR's changed files that an adapter can read, changed ones marked."""
    mirror = local_mirror(services, view)
    found: list[dict[str, Any]] = []
    for diff_file in view.files:
        path = diff_file.path
        if diff_file.status is FileStatus.DELETED or diff_file.binary:
            continue
        if is_secret_path(path) or generated_reason(path) is not None:
            continue
        adapter = services.probing.adapter_for(path)
        if adapter is None:
            continue
        content = mirror.read_file(view.head_sha, path)
        if content is None:
            continue
        added = {
            line.new_no
            for hunk in diff_file.hunks
            for line in hunk.lines
            if line.kind is LineKind.ADD and line.new_no is not None
        }
        for function in adapter.functions(path, content.decode("utf-8", errors="replace")):
            changed = any(function.line <= n <= function.end_line for n in added)
            found.append(
                {
                    **function.to_json(),
                    "changed": changed,
                    "callers": _callers(view, function.name),
                }
            )
    return found


def _function(services: Services, view: SnapshotView, path: str, qualname: str) -> dict[str, Any]:
    for function in pr_functions(services, view):
        if function["path"] == path and function["qualname"] == qualname:
            if function["blocked"]:
                raise ProbeError(f"{qualname} cannot be probed: it is {function['blocked']}.")
            return function
    raise ProbeError(f"{qualname} is not a function in this PR's changed files.")


def ensure_target(
    session: Session, services: Services, pr_id: int, path: str, qualname: str
) -> ProbeTarget:
    target = session.scalar(
        select(ProbeTarget).where(
            ProbeTarget.pr_id == pr_id, ProbeTarget.path == path, ProbeTarget.qualname == qualname
        )
    )
    if target is not None:
        return target
    snapshot = review_snapshot(session, pr_id)
    if snapshot is None:
        raise ProbeError("The PR has not been fetched yet.")
    view = load_snapshot_view(session, snapshot.id)
    function = _function(services, view, path, qualname)
    target = ProbeTarget(pr_id=pr_id, path=path, qualname=qualname, language=function["language"])
    session.add(target)
    session.flush()
    return target


# Probes.


def _receiver(value: Any) -> Any:  # noqa: ANN401 - posted JSON
    if value is None:
        return None
    if isinstance(value, dict) and set(value) == {"$expr"} and isinstance(value["$expr"], str):
        return {"$expr": value["$expr"][:2000]}
    raise ProbeError('The instance must be built by an expression: {"$expr": "Orders(10)"}.')


def _stubs(raw: Any) -> list[dict[str, Any]]:  # noqa: ANN401 - posted JSON
    if not isinstance(raw, list):
        raise ProbeError("Stubs must be a list.")
    if len(raw) > MAX_STUBS:
        raise ProbeError(f"At most {MAX_STUBS} stubs.")
    try:
        return [Stub.from_json(item).to_json() for item in raw]
    except (TypeError, ValueError) as exc:
        raise ProbeError(str(exc)) from exc


def apply_fields(probe: Probe, fields: dict[str, Any]) -> None:
    """Set the fields you sent on a probe, checked. Fields left out stay as they are."""
    if "label" in fields:
        probe.label = str(fields["label"] or "").strip()[:MAX_LABEL]
    if "args" in fields:
        if not isinstance(fields["args"], list):
            raise ProbeError("The arguments must be a list.")
        probe.args = fields["args"]
    if "kwargs" in fields:
        kwargs = fields["kwargs"]
        if not isinstance(kwargs, dict) or not all(isinstance(k, str) for k in kwargs):
            raise ProbeError("Named arguments must be an object.")
        probe.kwargs = kwargs
    if "receiver" in fields:
        probe.receiver = _receiver(fields["receiver"])
    if "stubs" in fields:
        probe.stubs = _stubs(fields["stubs"])
    if "expect" in fields:
        try:
            probe.expect = check_expect(fields["expect"])
        except ValueError as exc:
            raise ProbeError(str(exc)) from exc
    if "trace" in fields:
        probe.trace = bool(fields["trace"])
    size = len(json.dumps([probe.args, probe.kwargs, probe.receiver, probe.stubs, probe.expect]))
    if size > MAX_PROBE_JSON:
        raise ProbeError("The probe is too large.")


def new_probe(
    session: Session, target: ProbeTarget, fields: dict[str, Any], *, origin: str = "manual"
) -> Probe:
    probe = Probe(
        target_id=target.id,
        origin=origin,
        args=[],
        kwargs={},
        stubs=list(target.stubs),
        expect={"kind": "any", "calls": []},
        note=str(fields.get("note") or "")[:2000],
    )
    apply_fields(probe, fields)
    session.add(probe)
    session.flush()
    return probe


def set_default_stubs(target: ProbeTarget, raw: Any) -> None:  # noqa: ANN401 - posted JSON
    target.stubs = _stubs(raw)


# Runs.


def _request(probe: Probe, target: ProbeTarget) -> dict[str, Any]:
    return {
        "language": target.language,
        "path": target.path,
        "function": target.qualname,
        "args": probe.args,
        "kwargs": probe.kwargs,
        "receiver": probe.receiver,
        "stubs": probe.stubs,
        "expect": probe.expect,
        "trace": probe.trace,
    }


def run_active(session: Session, probe_id: int) -> bool:
    return (
        session.scalar(
            select(ProbeRun.id)
            .where(ProbeRun.probe_id == probe_id, ProbeRun.status.in_(("queued", "running")))
            .limit(1)
        )
        is not None
    )


def queue_run(session: Session, probe: Probe) -> ProbeRun:
    """Queue a run of the probe at the commit you are reviewing."""
    target = probe.target
    pr = session.get(PullRequest, target.pr_id)
    if pr is None:  # pragma: no cover - foreign key
        raise ProbeError("The pull request is gone.")
    repo = session.get(Repo, pr.repo_id)
    if repo is None or not repo.probing_enabled:
        raise ProbeError(OFF_MESSAGE)
    if run_active(session, probe.id):
        raise ProbeError("This probe is already running.")
    snapshot = review_snapshot(session, target.pr_id)
    if snapshot is None:
        raise ProbeError("The PR has not been fetched yet.")
    run = ProbeRun(
        probe_id=probe.id,
        snapshot_id=snapshot.id,
        head_sha=snapshot.head_sha,
        request=_request(probe, target),
    )
    session.add(run)
    session.flush()
    session.add(Job(type=PROBE_RUN_JOB, payload={"run_id": run.id}))
    session.flush()
    return run


def _finish(services: Services, run_id: int, **fields: Any) -> None:  # noqa: ANN401
    with session_scope(services.sessions) as session:
        run = session.get(ProbeRun, run_id)
        if run is None:
            return
        for name, value in fields.items():
            setattr(run, name, value)
        run.finished_at = utcnow()
    services.events.bump()


def run_probe(services: Services, run_id: int) -> None:
    """The probe_run job. A sandbox that cannot run the call fails the run, not the job."""
    with session_scope(services.sessions) as session:
        run = session.get(ProbeRun, run_id)
        if run is None:
            raise PipelineError(f"probe run {run_id} not found")
        if run.status in ("done", "failed"):
            return
        run.status = "running"
        view = load_snapshot_view(session, run.snapshot_id)
        repo = session.get(Repo, view.repo_id)
        enabled = repo is not None and repo.probing_enabled
        backend_name = probing_backend(session)
        asked = dict(run.request)
    services.events.bump()

    if not enabled:
        _finish(services, run_id, status="failed", error=OFF_MESSAGE)
        return
    adapter = services.probing.adapters.get(str(asked.get("language")))
    if adapter is None:
        _finish(services, run_id, status="failed", error=f"No adapter for {asked.get('language')}.")
        return
    backend = services.probing.backends.get(backend_name)
    if backend is None:
        _finish(services, run_id, status="failed", error=f"No sandbox named {backend_name}.")
        return
    ready = availability(backend, fresh=True)
    if not ready.ok:
        _finish(services, run_id, status="failed", error=ready.detail)
        return
    try:
        request = ProbeRequest(
            language=adapter.name,
            path=str(asked["path"]),
            function=str(asked["function"]),
            args=list(asked.get("args") or []),
            kwargs=dict(asked.get("kwargs") or {}),
            receiver=asked.get("receiver"),
            stubs=tuple(Stub.from_json(s) for s in asked.get("stubs") or []),
            trace=bool(asked.get("trace")) and adapter.can_trace,
        )
        mirror = local_mirror(services, view)
        source = export_tree(mirror, view.head_sha, services.settings.data_dir)
        prepared = prepare(
            adapter,
            backend,
            MirrorFiles(mirror, view.head_sha),
            source,
            services.settings.data_dir,
        )
        result = call(prepared, request)
    except SandboxError as exc:
        _finish(services, run_id, status="failed", error=str(exc), log=exc.log_text[-20_000:])
        return
    verdict, reasons = judge(result, dict(asked.get("expect") or {}))
    _finish(
        services,
        run_id,
        status="done",
        result=result,
        verdict=verdict,
        reasons=reasons,
        environment=prepared.summary,
    )


def queue_reruns(services: Services, run_id: int) -> int:
    """After an analysis of new commits, run each probe again at the new head.

    Only for repositories where running code is on, and only probes that have run before at an
    older commit. Returns how many were queued.
    """
    queued = 0
    with session_scope(services.sessions) as session:
        done = session.get(AnalysisRun, run_id)
        if done is None or done.status is not RunStatus.DONE or done.snapshot_id is None:
            return 0
        pr = session.get(PullRequest, done.pr_id)
        if pr is None or not pr.repo.probing_enabled:
            return 0
        snapshot_id = done.snapshot_id
        targets = session.scalars(select(ProbeTarget).where(ProbeTarget.pr_id == pr.id))
        for target in targets:
            for probe in target.probes:
                last = probe.runs[-1] if probe.runs else None
                if last is None or last.snapshot_id == snapshot_id or run_active(session, probe.id):
                    continue
                try:
                    queue_run(session, probe)
                except ProbeError:
                    continue
                queued += 1
    if queued:
        services.events.bump()
    return queued


# Views.


def run_view(run: ProbeRun, *, full: bool = False) -> dict[str, Any]:
    result = run.result
    if result is not None and not full:
        trace = result.get("trace")
        result = {
            **result,
            "trace": None,
            "has_trace": bool(trace and trace.get("steps")),
        }
    elif result is not None:
        result = {**result, "has_trace": bool((result.get("trace") or {}).get("steps"))}
    return {
        "id": run.id,
        "probe_id": run.probe_id,
        "head_sha": run.head_sha,
        "status": run.status,
        "result": result,
        "verdict": run.verdict,
        "reasons": list(run.reasons),
        "request": run.request,
        "environment": run.environment,
        "error": run.error,
        "log": run.log if full else "",
        "created_at": run.created_at.isoformat(),
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


def probe_view(probe: Probe, head_sha: str | None) -> dict[str, Any]:
    last = probe.runs[-1] if probe.runs else None
    return {
        "id": probe.id,
        "target_id": probe.target_id,
        "label": probe.label,
        "args": probe.args,
        "kwargs": probe.kwargs,
        "receiver": probe.receiver,
        "stubs": probe.stubs,
        "expect": probe.expect,
        "origin": probe.origin,
        "note": probe.note,
        "trace": probe.trace,
        "last_run": run_view(last) if last is not None else None,
        # Run at an older commit than the one you are reviewing.
        "stale": bool(last and head_sha and last.head_sha != head_sha),
    }


def target_view(
    target: ProbeTarget, head_sha: str | None, *, typing: bool = False
) -> dict[str, Any]:
    return {
        "id": target.id,
        "path": target.path,
        "qualname": target.qualname,
        "language": target.language,
        "stubs": target.stubs,
        "notes": target.notes,
        "callers": target.callers,
        "suggest_state": target.suggest_state,
        "suggest_error": target.suggest_error,
        "typed_error": target.typed_error,
        # Words you typed are being turned into a call.
        "typing": typing,
        "probes": [probe_view(p, head_sha) for p in target.probes],
    }


def panel(session: Session, services: Services, pr_id: int) -> dict[str, Any]:
    """Everything the Probe tab shows for a PR."""
    pr = session.get(PullRequest, pr_id)
    if pr is None:
        raise ProbeError("pull request not found")
    snapshot = review_snapshot(session, pr_id)
    backend_name = probing_backend(session)
    backend = services.probing.backends.get(backend_name)
    ready = availability(backend) if backend is not None else None
    functions: list[dict[str, Any]] = []
    if snapshot is not None:
        functions = pr_functions(services, load_snapshot_view(session, snapshot.id))
    targets = session.scalars(
        select(ProbeTarget).where(ProbeTarget.pr_id == pr_id).order_by(ProbeTarget.id)
    )
    typing = _typing(session)
    languages = {
        name: {"label": a.label, "can_trace": a.can_trace}
        for name, a in services.probing.adapters.items()
    }
    return {
        "repo_id": pr.repo_id,
        "enabled": pr.repo.probing_enabled,
        "backend": {
            "name": backend_name,
            "label": backend.label if backend is not None else backend_name,
            "ok": bool(ready and ready.ok),
            "detail": ready.detail if ready is not None else "This sandbox is not installed.",
        },
        "head_sha": snapshot.head_sha if snapshot is not None else None,
        "languages": languages,
        "functions": functions,
        "targets": [
            target_view(t, snapshot.head_sha if snapshot else None, typing=t.id in typing)
            for t in targets
        ],
    }


def _typing(session: Session) -> set[int]:
    """Targets with words waiting to be turned into a call."""
    jobs = session.scalars(
        select(Job).where(
            Job.type == "probe_interpret", Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING])
        )
    )
    return {int(job.payload.get("target_id", 0)) for job in jobs}


# A run as a review comment or a test (step 8).


def _anchor_line(
    services: Services, view: SnapshotView, target: ProbeTarget, result: dict[str, Any] | None
) -> int | None:
    """A line of the function inside the diff: where it failed, else its first changed line."""
    diff_file = view.files_by_path.get(target.path)
    if diff_file is None:
        return None
    candidates: list[int] = []
    where = ((result or {}).get("exception") or {}).get("where")
    if where and where.get("path") == target.path:
        candidates.append(int(where["line"]))
    function = next(
        (
            f
            for f in pr_functions(services, view)
            if f["path"] == target.path and f["qualname"] == target.qualname
        ),
        None,
    )
    if function is not None:
        candidates += [
            line.new_no
            for hunk in diff_file.hunks
            for line in hunk.lines
            if line.kind is LineKind.ADD
            and line.new_no is not None
            and function["line"] <= line.new_no <= function["end_line"]
        ]
        candidates.append(int(function["line"]))
    for line in candidates:
        if diff_file.hunk_containing(DiffSide.RIGHT, line, line) is not None:
            return line
    return None


def draft_from_run(session: Session, services: Services, run_id: int) -> DraftComment:
    """A draft comment from a run, on the function's lines; you choose whether to post it."""
    run = session.get(ProbeRun, run_id)
    if run is None or run.status != "done":
        raise ProbeError("Only a finished run can become a comment.")
    target = run.probe.target
    snapshot = review_snapshot(session, target.pr_id)
    if snapshot is None or snapshot.id != run.snapshot_id:
        raise ProbeError("Run the probe again at the commit you are reviewing first.")
    view = load_snapshot_view(session, snapshot.id)
    line = _anchor_line(services, view, target, run.result)
    if line is None:
        raise ProbeError(
            "None of this function's lines are in the diff, so a comment has nowhere to go. "
            "Copy the test instead."
        )
    body = comment_body(run.request, run.result, list(run.reasons), run.probe.label)
    draft = DraftComment(
        pr_id=target.pr_id,
        snapshot_id=snapshot.id,
        origin=DraftOrigin.MANUAL,
        path=target.path,
        side=Side.RIGHT,
        start_line=line,
        end_line=line,
        generated_body=body,
        current_body=body,
        category="correctness",
        state=DraftState.DRAFT,
    )
    session.add(draft)
    session.flush()
    return draft


def test_for_run(run: ProbeRun) -> dict[str, str]:
    language = str(run.request.get("language"))
    path = str(run.request.get("path", ""))
    stem = path.rsplit("/", 1)[-1].split(".", maxsplit=1)[0] or "probe"
    filename = f"test_{stem}_probe.py" if language == "python" else f"{stem}.probe.test.ts"
    return {
        "language": language,
        "filename": filename,
        "code": unit_test(run.request, run.result, run.probe.label),
    }
