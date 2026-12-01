"""`assay bench run`: review each PR of a slice with the normal pipeline, pinned to its commits.

Each PR is added to the scratch database and analysed in full, in this process, one at a time:
the same stages as in the app, with the run pinned to the dataset's base and head commits
(`run.config["pin"]`, honoured by the ingest stage) and approved in advance so it never waits.
Findings still open at the end (verified or not; rejected, suppressed and dismissed ones are
left out) become the generated comments that `score` judges.

Each PR's outcome is written to <slice>/runs/<key>.json as soon as it finishes, so an
interrupted run resumes with the PRs not yet done; failed PRs are tried again.

A repeated run (a trial) needs its own scratch folder. Run again in the same folder, a PR's
analysis would build on the earlier one: change tracking carries its open findings and their
verification forward (pipeline.tracking), so the second trial would partly repeat the first
instead of reviewing afresh. `adopt_slice` gives the new folder the same PRs.

Posting is impossible: the services' GitHub writer is replaced by one that refuses, and
nothing here calls github.posting anyway.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import fields, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from sqlalchemy import func, select

from assay import secrets
from assay.app_settings import (
    MODEL_SOURCE_KEY,
    repo_strictness,
    save_model_choices,
    save_model_source,
    save_spending,
)
from assay.bench import slicing
from assay.bench.dataset import BenchPr, normalise_path, read_json, write_json
from assay.bench.guard import BenchError, bench_dir
from assay.bench.judge import Generated
from assay.bench.slicing import SliceSpec
from assay.config import Settings
from assay.db.engine import session_scope
from assay.db.models import (
    AnalysisRun,
    AnchorStatus,
    AppSetting,
    ConfidenceTier,
    Finding,
    FindingState,
    Job,
    JobStatus,
    LlmCall,
    PullRequest,
    RunStatus,
)
from assay.github.rest import GitHubError, GitHubRest
from assay.jobs import run_job
from assay.pipeline.analysis import ANALYSE_JOB, get_or_create_pr, queue_analysis, run_analysis
from assay.review.strictness import strictness
from assay.services import GITHUB_ETAGS, Services, build_services

log = logging.getLogger(__name__)

SLICE_MANIFEST: Final = "slice.json"
DEFAULT_SOURCE: Final = "claude_code"
Log = Callable[[str], None]


def slice_dir(data_dir: Path, name: str) -> Path:
    return bench_dir(data_dir) / name


def run_file(data_dir: Path, name: str, key: str) -> Path:
    return slice_dir(data_dir, name) / "runs" / f"{key}.json"


def _refuse_posting(_owner: str) -> GitHubRest:
    raise BenchError("the benchmark never posts to GitHub")


def lock_down(services: Services) -> Services:
    """No GitHub writer and no automatic intake, whatever the scratch database says."""
    return replace(services, github_writer=_refuse_posting, github_owners=list)


def bench_services(settings: Settings, token_owner: str) -> Services:
    """Services for the scratch folder that read public repositories with one stored token.

    The dataset's repositories belong to many owners the user has no token for; GitHub lets
    any token read public repositories, so the read token of `token_owner` is used for all of
    them. git fetches anonymously, as public repositories allow.
    """
    token = secrets.get_github_read_token(token_owner)
    services = build_services(settings)
    return lock_down(
        replace(
            services,
            github=lambda _owner: GitHubRest(token, etags=GITHUB_ETAGS),
            git_env=lambda _owner: {},
        )
    )


def configure_models(services: Services, *, source: str | None, models: dict[str, str]) -> None:
    """The scratch database's model source and models per role; None and {} keep them.

    A scratch folder with no source chosen yet uses the user's own Claude Code.
    """
    with session_scope(services.sessions) as session:
        if source is None and session.get(AppSetting, MODEL_SOURCE_KEY) is None:
            source = DEFAULT_SOURCE
        if source is not None:
            save_model_source(session, source)
        if models:
            save_model_choices(session, dict(models))


def configure(
    services: Services, *, source: str | None, models: dict[str, str], cap_usd: float
) -> None:
    """configure_models, and the spending cap per PR."""
    configure_models(services, source=source, models=models)
    with session_scope(services.sessions) as session:
        # Ask-above at the cap: runs are approved in advance, and the cap still bounds each PR.
        save_spending(session, cap_usd, cap_usd)


def parse_models(values: list[str]) -> dict[str, str]:
    """`verifier=claude-sonnet-5-5` pairs from --model, by role."""
    models: dict[str, str] = {}
    for value in values:
        role, sep, model = value.partition("=")
        if not sep or not role.strip() or not model.strip():
            raise BenchError(
                f"--model takes ROLE=MODEL, such as verifier=claude-sonnet-5-5: {value!r}"
            )
        models[role.strip()] = model.strip()
    return models


def size_lookup(services: Services, token_owner: str) -> Callable[[str], int | None]:
    def lookup(repo: str) -> int | None:
        owner, name = repo.split("/", 1)
        try:
            with services.github(token_owner) as rest:
                data = rest.get_json(f"/repos/{owner}/{name}")
        except GitHubError as exc:
            log.warning("could not read the size of %s: %s", repo, exc)
            return None
        size = data.get("size") if isinstance(data, dict) else None
        return size if isinstance(size, int) else None

    return lookup


def prepare_slice(
    data_dir: Path,
    spec: SliceSpec,
    dataset: dict[str, Any],
    prs: list[BenchPr],
    lookup: Callable[[str], int | None],
) -> tuple[list[BenchPr], list[str]]:
    """The slice's PRs, chosen once and recorded, then read back on every later run; and the
    repositories left out because GitHub did not report their size.
    """
    path = slice_dir(data_dir, spec.name) / SLICE_MANIFEST
    by_key = {pr.key: pr for pr in prs}
    if path.is_file():
        manifest = read_json(path)
        if manifest["spec"] != spec.to_json() or manifest["dataset_sha256"] != dataset["sha256"]:
            raise BenchError(
                f"slice {spec.name!r} was chosen with other options or another dataset; "
                "use the same options, or another slice name"
            )
        missing = [key for key in manifest["prs"] if key not in by_key]
        if missing:
            raise BenchError(f"slice {spec.name!r} names PRs the dataset lacks: {missing[:3]}")
        skipped = slicing.unknown_size_skipped(spec, manifest["repo_kb"])
        return [by_key[key] for key in manifest["prs"]], skipped
    sizes = slicing.repo_sizes(prs, spec, lookup)
    chosen = slicing.select(prs, spec, sizes)
    unknown = slicing.unknown_size_skipped(spec, sizes)
    if not chosen:
        hint = (
            f"; {len(unknown)} repositories were left out because GitHub did not report their "
            "size (--allow-unknown-size runs them)"
            if unknown
            else ""
        )
        raise BenchError(f"no PR matches these options{hint}")
    write_json(
        path,
        {
            "spec": spec.to_json(),
            "dataset_sha256": dataset["sha256"],
            "dataset_version": dataset["version"],
            "repo_kb": sizes,
            "prs": [pr.key for pr in chosen],
        },
    )
    return chosen, unknown


def override_settings(settings: Settings, pairs: list[str]) -> Settings:
    """Settings with some fields changed, from KEY=VALUE pairs (`bench run --setting`), so one
    arm of a comparison can try another review effort or switch. A value takes the type of the
    field it replaces; the data folder cannot be changed this way."""
    known = {f.name for f in fields(settings)} - {"data_dir"}
    changes: dict[str, Any] = {}
    for pair in pairs:
        key, sep, raw = pair.partition("=")
        key = key.strip()
        if not sep or key not in known:
            raise BenchError(f"unknown setting {key!r}: give one of the settings, as KEY=VALUE")
        changes[key] = _setting_value(key, getattr(settings, key), raw)
    return replace(settings, **changes)


def _setting_value(key: str, current: object, raw: str) -> object:
    """`raw` as the type of the setting's current value."""
    wrong = BenchError(f"setting {key}: {raw!r} is not a {type(current).__name__}")
    if isinstance(current, bool):
        if raw.lower() not in ("true", "false"):
            raise wrong
        return raw.lower() == "true"
    if isinstance(current, int | float):
        try:
            return type(current)(raw)
        except ValueError:
            raise wrong from None
    return raw


def adopt_slice(data_dir: Path, name: str, other: Path) -> None:
    """Take the slice's PRs from another scratch folder, so a trial reviews the same PRs.

    Choosing anew could pick other PRs, as repository sizes on GitHub change. A slice already
    chosen here is kept; prepare_slice then checks that the options and dataset agree.
    """
    target = slice_dir(data_dir, name) / SLICE_MANIFEST
    if target.is_file():
        return
    source = slice_dir(other.expanduser().resolve(), name) / SLICE_MANIFEST
    if not source.is_file():
        raise BenchError(f"no slice named {name!r} in {other}")
    write_json(target, read_json(source))


def collect(services: Services, run_id: int) -> list[Generated]:
    """The run's open findings with a file, in the order they were made.

    Unanchored findings (their quote was not found in the code) are kept but marked: scoring
    leaves them out unless asked, as the app demotes them as possibly invented.
    """
    with services.sessions() as session:
        findings = session.scalars(
            select(Finding)
            .where(Finding.run_id == run_id, Finding.state == FindingState.OPEN)
            .order_by(Finding.id)
        ).all()
        run = session.get(AnalysisRun, run_id)
        pr = session.get(PullRequest, run.pr_id) if run is not None else None
        repo = pr.repo if pr is not None else None
        level = strictness(repo_strictness(session, repo) if repo is not None else None)
        generated: list[Generated] = []
        for finding in findings:
            if not finding.path:
                continue  # PR-level findings have no file to be judged against
            text = "\n\n".join(
                part.strip()
                for part in (finding.title, finding.why_it_matters, finding.detail)
                if part and part.strip()
            )
            agents = tuple(
                dict.fromkeys(str(source.get("agent", "")) for source in finding.sources if source)
            )
            generated.append(
                Generated(
                    path=normalise_path(finding.path),
                    start_line=finding.start_line,
                    end_line=finding.end_line,
                    text=text,
                    agents=agents,
                    severity=finding.severity.value,
                    anchored=finding.anchor_status is not AnchorStatus.UNANCHORED,
                    confidence=finding.confidence_tier.value,
                    verification=str((finding.verification or {}).get("status", "")),
                    has_fix=bool(finding.suggested_fix),
                    shown=finding.confidence_tier is not ConfidenceTier.SPECULATIVE
                    and level.shows(finding.severity, finding.confidence_tier),
                    side=finding.side.value.lower() if finding.side is not None else "",
                )
            )
    return generated


def run_usage(services: Services, run_id: int) -> dict[str, Any]:
    """Model calls, cost, tokens by kind and model time of an analysis run, from its LlmCall
    rows.
    """
    with services.sessions() as session:
        calls, cost, duration_ms, fresh, written, read, output = session.execute(
            select(
                func.count(LlmCall.id),
                func.coalesce(func.sum(LlmCall.cost_usd), 0.0),
                func.coalesce(func.sum(LlmCall.duration_ms), 0),
                func.coalesce(func.sum(LlmCall.input_tokens), 0),
                func.coalesce(func.sum(LlmCall.cache_write_tokens), 0),
                func.coalesce(func.sum(LlmCall.cache_read_tokens), 0),
                func.coalesce(func.sum(LlmCall.output_tokens), 0),
            ).where(LlmCall.run_id == run_id)
        ).one()
        sources = sorted(
            set(session.scalars(select(LlmCall.source).where(LlmCall.run_id == run_id)))
        )
    return {
        "llm_calls": int(calls),
        "cost_usd": round(float(cost), 6),
        "model_seconds": round(int(duration_ms) / 1000, 1),
        "tokens": {
            "input": int(fresh),
            "cache_write": int(written),
            "cache_read": int(read),
            "output": int(output),
        },
        "sources": sources,
    }


def _queue(services: Services, pr: BenchPr) -> tuple[int, int, dict[str, Any]]:
    """Queue a pinned, approved full analysis; return the run, its job and the job payload."""
    with session_scope(services.sessions) as session:
        row = get_or_create_pr(session, services, pr.ref)
        run = queue_analysis(session, services, row, full=True)
        run.config = {
            **run.config,
            "pin": {"base_sha": pr.base_sha, "head_sha": pr.head_sha},
            "approved": True,
            # The dataset's labels cover test files too, and earlier bench runs read them.
            "review_tests": True,
        }
        session.flush()
        jobs = session.scalars(
            select(Job).where(
                Job.type == ANALYSE_JOB, Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING])
            )
        ).all()
        job = next((j for j in jobs if j.payload.get("run_id") == run.id), None)
        if job is None:
            job = Job(type=ANALYSE_JOB, payload={"run_id": run.id})
            session.add(job)
            session.flush()
        # Run here, not by a worker: mark it taken so a later `assay serve` on this folder
        # would not pick it up again.
        job.status = JobStatus.RUNNING
        return run.id, job.id, dict(job.payload)


def run_pr(
    services: Services, pr: BenchPr, sleep: Callable[[float], None] = time.sleep
) -> dict[str, Any]:
    """Analyse one PR at its pinned commits; the outcome as written to its run file.

    A run the usage limit pauses (pipeline.pause) is waited for and carried on here, so an
    unattended benchmark does not record the rest of the slice as failed."""
    started = time.monotonic()
    for _attempt in range(MAX_PAUSES + 1):
        run_id, job_id, payload = _queue(services, pr)
        run_job(
            services,
            {ANALYSE_JOB: lambda s, p: run_analysis(s, int(p["run_id"]))},
            job_id,
            ANALYSE_JOB,
            payload,
        )
        wait = _paused_for(services, run_id)
        if wait is None:
            break
        sleep(wait)
    wall = round(time.monotonic() - started, 1)
    with services.sessions() as session:
        run = session.get(AnalysisRun, run_id)
        status = run.status if run is not None else RunStatus.FAILED
        error = run.error if run is not None else "the run disappeared"
        verdict = run.verdict.value if run is not None and run.verdict is not None else None
        job = session.get(Job, job_id)
        job_error = job.error if job is not None else None
    record: dict[str, Any] = {
        "key": pr.key,
        "url": pr.url,
        "language": pr.language,
        "base_sha": pr.base_sha,
        "head_sha": pr.head_sha,
        "run_id": run_id,
        "wall_seconds": wall,
        **run_usage(services, run_id),
    }
    if status is not RunStatus.DONE:
        return {
            **record,
            "status": "failed",
            "error": error or job_error or f"the run ended {status.value}",
        }
    generated = collect(services, run_id)
    return {
        **record,
        "status": "done",
        "verdict": verdict,
        "generated": [g.to_json() for g in generated],
    }


# How many times one PR's run may pause for the usage limit before it counts as failed.
MAX_PAUSES: Final = 3
# Wait this much past the reset, as the app's own resume does.
_PAUSE_MARGIN_SECONDS: Final = 60.0


def _paused_for(services: Services, run_id: int) -> float | None:
    """Seconds to wait for a run paused at the usage limit, or None when it is not paused."""
    with services.sessions() as session:
        run = session.get(AnalysisRun, run_id)
        if run is None or run.status is not RunStatus.PAUSED:
            return None
        until = str((run.config.get("paused") or {}).get("until", ""))
    try:
        reset = datetime.fromisoformat(until)
    except ValueError:
        return _PAUSE_MARGIN_SECONDS * 30
    if reset.tzinfo is None:
        reset = reset.replace(tzinfo=UTC)
    return max(0.0, (reset - datetime.now(UTC)).total_seconds()) + _PAUSE_MARGIN_SECONDS


def run_slice(
    services: Services, data_dir: Path, name: str, prs: list[BenchPr], say: Log
) -> dict[str, int]:
    """Run every PR of the slice not done yet. Returns how many were done, failed, skipped."""
    counts = {"done": 0, "failed": 0, "skipped": 0}
    for number, pr in enumerate(prs, start=1):
        path = run_file(data_dir, name, pr.key)
        if path.is_file() and read_json(path).get("status") == "done":
            counts["skipped"] += 1
            continue
        say(f"[{number}/{len(prs)}] {pr.url} ({pr.language}, {pr.change_lines} lines)")
        record = run_pr(services, pr)
        write_json(path, record)
        counts[record["status"]] += 1
        if record["status"] == "done":
            say(
                f"  {len(record['generated'])} finding(s), ${record['cost_usd']:.2f}, "
                f"{record['wall_seconds']:.0f}s"
            )
        else:
            say(f"  failed: {record['error']}")
    return counts
