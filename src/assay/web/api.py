"""JSON API routes. Services come from `app.state`, set by `web.app.create_app`."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from assay.analysis.mechanical import classify as classify_mechanical
from assay.analysis.paths import is_secret_path, language
from assay.analysis.related import find_references
from assay.app_settings import (
    SettingsError,
    checklists_choice,
    checklists_enabled,
    default_effort,
    repo_strictness,
    review_defaults,
    review_effort,
    review_effort_choice,
    reviews_test_files,
    reviews_test_files_choice,
    save_checklists_enabled,
    save_review_defaults,
    save_review_effort,
    save_reviews_test_files,
)
from assay.chat.conversation import ChatError, ask
from assay.db.engine import session_scope
from assay.db.models import (
    AnalysisRun,
    DraftComment,
    DraftOrigin,
    DraftState,
    FileView,
    Finding,
    FindingState,
    Job,
    KnowledgeNote,
    MyStatus,
    PrGroup,
    Priority,
    PrSnapshot,
    PullRequest,
    Repo,
    ReviewEvent,
    RunStatus,
    ServiceLink,
    Side,
)
from assay.db.types import utcnow
from assay.export import export_filename, pr_markdown
from assay.features import (
    KINDS,
    OVERVIEW_JOB,
    coordinate,
    feature_detail,
    list_features,
    set_details,
    set_kind,
)
from assay.git.diff_parse import DiffFile, DiffSide
from assay.git.mirror import Mirror, MirrorError
from assay.github.posting import (
    PostingBlockedError,
    ReviewPlan,
    ReviewRequest,
    plan_review,
    post_review,
    post_reviews,
)
from assay.github.rest import GitHubError
from assay.github.urls import PrUrlError, parse_pr_ref
from assay.groups import (
    GroupError,
    ensure_repo,
    group_of,
    link,
    links_for,
    suggestions,
    unlink,
)
from assay.pipeline.analysis import get_or_create_pr, queue_analysis
from assay.pipeline.common import (
    SnapshotView,
    latest_run,
    load_snapshot_view,
    local_mirror,
    review_snapshot,
)
from assay.pipeline.drafts import GENERATE_JOB
from assay.pipeline.feature_context import NOTE_MAX_CHARS, kind_of, members_of
from assay.pipeline.pause import cancel_paused
from assay.review.anchor import split_lines
from assay.review.categories import CATEGORY_SLUGS
from assay.review.effort import AUTO_OPTION
from assay.review.effort import PRESETS as EFFORT_PRESETS
from assay.review.strictness import LEVELS
from assay.secrets import SecretMissingError
from assay.services import Services
from assay.tags import TagError
from assay.tags import in_use as tags_in_use
from assay.tags import normalise as normalise_tags
from assay.updates import changed_paths
from assay.web.views import chat_view, list_prs, pr_detail

SSE_HEARTBEAT_SECONDS = 15.0
MAX_FILE_BYTES = 2_000_000

router = APIRouter(prefix="/api")


def get_services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


def get_notify(request: Request) -> Callable[[], None]:
    notify: Callable[[], None] = request.app.state.notify
    return notify


def get_session(services: Annotated[Services, Depends(get_services)]) -> Iterator[Session]:
    with session_scope(services.sessions) as session:
        yield session


ServicesDep = Annotated[Services, Depends(get_services)]
SessionDep = Annotated[Session, Depends(get_session)]
NotifyDep = Annotated[Callable[[], None], Depends(get_notify)]


class AddPrsBody(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=50)
    # What you typed besides the links: the reviewers' focus (for the feature, or each PR).
    note: str = Field(default="", max_length=NOTE_MAX_CHARS)
    # Review the PRs as one feature (assay.features): they are linked into one change set.
    feature: bool = False
    feature_name: str = Field(default="", max_length=200)
    # A feature split across PRs, or a batch: the same change in several repositories.
    kind: Literal["feature", "batch"] = "feature"


class FeaturePatchBody(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=NOTE_MAX_CHARS)
    kind: Literal["feature", "batch"] | None = None


class FeatureMembersBody(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=50)


class FindingStateBody(BaseModel):
    state: Literal["open", "dismissed"]
    # Why it was dismissed, if you said; reopening clears it.
    reason: Literal["", "wrong", "not_worth_raising", "duplicate", "style"] = ""


class ShortlistBody(BaseModel):
    shortlisted: bool


class PrPatchBody(BaseModel):
    """What you set on a PR yourself. Fields left out are unchanged; due_on null clears it."""

    my_status: Literal["new", "analysed", "in_review", "ignored"] | None = None
    priority: Literal["urgent", "high", "normal", "low"] | None = None
    due_on: date | None = None
    # The whole list; it replaces the PR's tags.
    tags: list[str] | None = Field(default=None, max_length=50)
    # The reviewers' focus for this PR, used from the next analysis.
    review_note: str | None = Field(default=None, max_length=NOTE_MAX_CHARS)


class NewDraftBody(BaseModel):
    path: str = Field(min_length=1)
    side: Literal["LEFT", "RIGHT"] = "RIGHT"
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    body: str = Field(min_length=1, max_length=65000)
    # The heading the comment is about; one that no finding covers counts as a miss.
    category: str | None = None


class DraftPatchBody(BaseModel):
    body: str | None = Field(default=None, min_length=1, max_length=65000)
    state: Literal["draft", "selected", "discarded"] | None = None
    suggestion_code: str | None = None
    clear_suggestion: bool = False


class ReviewBodyBody(BaseModel):
    body: str = Field(max_length=65000)


class ChatContext(BaseModel):
    path: str = Field(min_length=1)
    side: Literal["LEFT", "RIGHT"] = "RIGHT"
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)


class AskBody(BaseModel):
    question: str = Field(min_length=1, max_length=20000)
    context: ChatContext | None = None
    new_conversation: bool = False


class ReviewRequestBody(BaseModel):
    event: Literal["COMMENT", "APPROVE", "REQUEST_CHANGES"] = "COMMENT"
    body: str = Field(default="", max_length=65000)


class PostRequestBody(ReviewRequestBody):
    # The fingerprint of the preview the user saw; posting anything else is refused.
    expected_plan: str = Field(min_length=64, max_length=64)
    allow_duplicates: bool = False


def _get_pr(session: Session, pr_id: int) -> PullRequest:
    pr = session.get(PullRequest, pr_id)
    if pr is None:
        raise HTTPException(404, "pull request not found")
    return pr


def _changed(services: Services, notify: Callable[[], None] | None = None) -> None:
    if notify is not None:
        notify()
    services.events.bump()


@router.get("/session")
def session_info(services: ServicesDep) -> dict[str, Any]:
    return {"version": services.events.version}


@router.get("/prs")
def prs(session: SessionDep) -> list[dict[str, Any]]:
    return list_prs(session)


def _parse_prs(
    session: Session, services: Services, urls: list[str]
) -> tuple[list[PullRequest], list[dict[str, str]]]:
    """The PRs the links name, each once, in order, and the links that are not PRs."""
    prs: list[PullRequest] = []
    errors: list[dict[str, str]] = []
    for url in urls:
        try:
            ref = parse_pr_ref(url)
        except PrUrlError as exc:
            errors.append({"url": url, "error": str(exc)})
            continue
        pr = get_or_create_pr(session, services, ref)
        if pr not in prs:
            prs.append(pr)
    return prs, errors


@router.post("/prs")
def add_prs(
    body: AddPrsBody, session: SessionDep, services: ServicesDep, notify: NotifyDep
) -> dict[str, Any]:
    prs, errors = _parse_prs(session, services, body.urls)
    note = body.note.strip()
    feature_id: int | None = None
    if body.feature and len(prs) >= 2:
        # Linked before the analyses are queued, so each one knows the others are coming.
        relation = KINDS[body.kind]
        group = link(session, [pr.id for pr in prs], relation=relation, formed_by="manual")
        # PRs that were already linked keep their change set, which takes the kind you chose.
        group.relation = relation
        set_details(group, name=body.feature_name or None, note=note or None)
        feature_id = group.id
    elif note:
        for pr in prs:
            pr.review_note = note
    added = []
    for pr in prs:
        run = queue_analysis(session, services, pr)
        added.append({"pr_id": pr.id, "run_id": run.id})
    session.commit()
    if added:
        _changed(services, notify)
    return {"added": added, "errors": errors, "feature_id": feature_id}


@router.get("/prs/{pr_id}")
def detail(pr_id: int, session: SessionDep) -> dict[str, Any]:
    return pr_detail(session, _get_pr(session, pr_id))


@router.patch("/prs/{pr_id}")
def patch_pr(
    pr_id: int, body: PrPatchBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    pr = _get_pr(session, pr_id)
    if body.my_status is not None:
        pr.my_status = MyStatus(body.my_status)
    if body.priority is not None:
        pr.priority = Priority(body.priority)
    if "due_on" in body.model_fields_set:
        pr.due_on = body.due_on
    if body.tags is not None:
        try:
            pr.tags = normalise_tags(body.tags)
        except TagError as exc:
            raise HTTPException(422, str(exc)) from exc
    if body.review_note is not None:
        pr.review_note = body.review_note.strip()
    session.commit()
    _changed(services)
    return {
        "my_status": pr.my_status.value,
        "priority": pr.priority.value,
        "due_on": pr.due_on.isoformat() if pr.due_on else None,
        "tags": pr.tags,
        "review_note": pr.review_note,
    }


@router.get("/tags")
def list_tags(session: SessionDep) -> list[dict[str, object]]:
    """The tags on your PRs, most used first: the suggestions when tagging."""
    return tags_in_use(session.scalars(select(PullRequest.tags)))


@router.post("/prs/{pr_id}/analyse")
def analyse(
    pr_id: int, session: SessionDep, services: ServicesDep, notify: NotifyDep, full: bool = False
) -> dict[str, Any]:
    """Queue an analysis. After an earlier one, only what changed is reviewed unless `full`."""
    run = queue_analysis(session, services, _get_pr(session, pr_id), full=full)
    session.commit()
    _changed(services, notify)
    return {"run_id": run.id}


@router.post("/prs/{pr_id}/runs/{run_id}/cancel")
def cancel_run(
    pr_id: int, run_id: int, session: SessionDep, services: ServicesDep, notify: NotifyDep
) -> dict[str, Any]:
    """Stop an analysis paused by the usage limit, so it does not carry on after the reset."""
    run = session.get(AnalysisRun, run_id)
    if run is None or run.pr_id != pr_id:
        raise HTTPException(404, "analysis not found")
    if run.status is not RunStatus.PAUSED:
        raise HTTPException(409, "this analysis is not paused")
    cancel_paused(session, run)
    session.commit()
    _changed(services, notify)
    return {"status": run.status.value}


def _with_mechanical(files: list[DiffFile]) -> list[dict[str, Any]]:
    """Files as JSON, each hunk labelled "whitespace", "moved" or None (see analysis.mechanical)."""
    labels = classify_mechanical(files)
    out: list[dict[str, Any]] = []
    for diff_file, file_labels in zip(files, labels, strict=True):
        data = diff_file.to_json()
        for hunk, label in zip(data["hunks"], file_labels, strict=True):
            hunk["mechanical"] = label
        out.append(data)
    return out


def _file_identity(mirror: Mirror, view: SnapshotView, diff_file: DiffFile) -> str | None:
    """The content a "viewed" mark belongs to: the new blob, or the old one for a deletion."""
    if diff_file.new_path is None:
        return diff_file.old_blob or (
            mirror.blob_sha(view.merge_base_sha, diff_file.old_path) if diff_file.old_path else None
        )
    return diff_file.new_blob or mirror.blob_sha(view.head_sha, diff_file.new_path)


def _snapshot_or_404(session: Session, pr_id: int) -> PrSnapshot:
    _get_pr(session, pr_id)
    snapshot = review_snapshot(session, pr_id)
    if snapshot is None:
        raise HTTPException(404, "not analysed yet")
    return snapshot


@router.get("/prs/{pr_id}/diff")
def diff(
    pr_id: int,
    session: SessionDep,
    services: ServicesDep,
    commit: Annotated[str | None, Query(pattern="^[0-9a-f]{40}$")] = None,
    since: Annotated[str | None, Query(pattern="^[0-9a-f]{40}$")] = None,
) -> dict[str, Any]:
    snapshot = _snapshot_or_404(session, pr_id)
    view = load_snapshot_view(session, snapshot.id)
    mirror = local_mirror(services, view)
    if since is not None:
        return _diff_since(session, mirror, snapshot, since)
    if commit is not None:
        # One commit's own changes. Not commentable: GitHub anchors comments to the PR diff.
        if commit not in {c.sha for c in mirror.commits(view.merge_base_sha, view.head_sha)}:
            raise HTTPException(404, "that commit is not part of this PR")
        files = mirror.commit_diff(commit)
        return {
            "snapshot_id": snapshot.id,
            "head_sha": snapshot.head_sha,
            "merge_base_sha": snapshot.merge_base_sha,
            "commit": commit,
            "files": _with_mechanical(files),
            "viewed_paths": [],
        }
    viewed = {
        (v.path, v.blob_sha)
        for v in session.scalars(select(FileView).where(FileView.pr_id == pr_id))
    }
    viewed_paths = []
    if viewed:
        for diff_file in view.files:
            identity = _file_identity(mirror, view, diff_file)
            if identity is not None and (diff_file.path, identity) in viewed:
                viewed_paths.append(diff_file.path)
    return {
        "snapshot_id": snapshot.id,
        "head_sha": snapshot.head_sha,
        "merge_base_sha": snapshot.merge_base_sha,
        "commit": None,
        "files": _with_mechanical(view.files),
        "viewed_paths": viewed_paths,
    }


def _diff_since(
    session: Session, mirror: Mirror, snapshot: PrSnapshot, since: str
) -> dict[str, Any]:
    """What changed in the PR since an earlier analysed head: read-only, like one commit.

    Only files whose change in the PR is different are shown, so commits merged in from the
    base do not appear; their diff is between the two heads.
    """
    earlier = session.scalar(
        select(PrSnapshot)
        .where(
            PrSnapshot.pr_id == snapshot.pr_id,
            PrSnapshot.head_sha == since,
            PrSnapshot.id != snapshot.id,
        )
        .order_by(PrSnapshot.id.desc())
        .limit(1)
    )
    if earlier is None:
        raise HTTPException(404, "that commit was never analysed for this PR")
    paths = set(changed_paths(list(earlier.files), list(snapshot.files)))
    files = [f for f in mirror.diff(since, snapshot.head_sha) if f.path in paths]
    return {
        "snapshot_id": snapshot.id,
        "head_sha": snapshot.head_sha,
        "merge_base_sha": snapshot.merge_base_sha,
        "commit": None,
        "since": since,
        "files": _with_mechanical(files),
        "viewed_paths": [],
    }


@router.get("/prs/{pr_id}/commits")
def commits(pr_id: int, session: SessionDep, services: ServicesDep) -> list[dict[str, Any]]:
    snapshot = _snapshot_or_404(session, pr_id)
    view = load_snapshot_view(session, snapshot.id)
    return [
        {"sha": c.sha, "author": c.author, "date": c.date, "subject": c.subject}
        for c in local_mirror(services, view).commits(view.merge_base_sha, view.head_sha)
    ]


class ViewedBody(BaseModel):
    path: str = Field(min_length=1)
    viewed: bool


@router.post("/prs/{pr_id}/viewed")
def set_viewed(
    pr_id: int, body: ViewedBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    snapshot = _snapshot_or_404(session, pr_id)
    view = load_snapshot_view(session, snapshot.id)
    diff_file = view.files_by_path.get(body.path)
    if diff_file is None:
        raise HTTPException(404, "file is not part of this PR")
    identity = _file_identity(local_mirror(services, view), view, diff_file)
    if identity is None:
        raise HTTPException(409, "this file has no content to mark")
    session.execute(delete(FileView).where(FileView.pr_id == pr_id, FileView.path == body.path))
    if body.viewed:
        session.add(FileView(pr_id=pr_id, path=body.path, blob_sha=identity))
    session.commit()
    return {"path": body.path, "viewed": body.viewed}


@router.get("/prs/{pr_id}/file")
def file_content(
    pr_id: int,
    session: SessionDep,
    services: ServicesDep,
    path: Annotated[str, Query(min_length=1)],
    side: Annotated[Literal["LEFT", "RIGHT"], Query()] = "RIGHT",
) -> dict[str, Any]:
    pr = _get_pr(session, pr_id)
    snapshot = review_snapshot(session, pr_id)
    if snapshot is None:
        raise HTTPException(404, "not analysed yet")
    # Only files in this PR's diff can be read, and never secret-bearing ones. Checked on the
    # stored JSON: the diff tab asks for every file, and parsing the whole diff for each request
    # cost tens of milliseconds on a large PR.
    key = "old_path" if side == "LEFT" else "new_path"
    if not any(f.get(key) == path for f in snapshot.files):
        raise HTTPException(404, "file is not part of this PR on that side")
    if is_secret_path(path):
        raise HTTPException(403, "secret-bearing file")
    sha = snapshot.head_sha if side == "RIGHT" else snapshot.merge_base_sha
    mirror = services.mirror(pr.repo.owner, pr.repo.name, pr.repo.remote_url)
    content = mirror.read_file(sha, path, max_bytes=MAX_FILE_BYTES)
    if content is None:
        raise HTTPException(404, "file not available")
    binary = b"\x00" in content[:8000]
    return {
        "path": path,
        "side": side,
        "binary": binary,
        "lines": [] if binary else split_lines(content),
        "language": None if binary else language(path),
    }


@router.post("/findings/{finding_id}")
def set_finding_state(
    finding_id: int, body: FindingStateBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    finding = session.get(Finding, finding_id)
    if finding is None:
        raise HTTPException(404, "finding not found")
    finding.state = FindingState(body.state)
    finding.dismiss_reason = body.reason if finding.state is FindingState.DISMISSED else ""
    session.commit()
    _changed(services)
    return {"state": finding.state.value, "reason": finding.dismiss_reason}


@router.put("/findings/{finding_id}/shortlist")
def shortlist_finding(
    finding_id: int, body: ShortlistBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    """Pick a finding for your review, or drop it. A draft already written from it is included
    or left out with it, so the finding and its draft never disagree."""
    finding = session.get(Finding, finding_id)
    if finding is None:
        raise HTTPException(404, "finding not found")
    finding.shortlisted = body.shortlisted
    for draft in session.scalars(
        select(DraftComment).where(
            DraftComment.source_finding_id == finding.id,
            DraftComment.state.in_([DraftState.DRAFT, DraftState.SELECTED]),
        )
    ):
        draft.state = DraftState.SELECTED if body.shortlisted else DraftState.DRAFT
    session.commit()
    _changed(services)
    return {"id": finding.id, "shortlisted": finding.shortlisted}


@router.post("/prs/{pr_id}/review/generate")
def generate(
    pr_id: int,
    session: SessionDep,
    services: ServicesDep,
    notify: NotifyDep,
    shortlist: bool = False,
) -> dict[str, Any]:
    """Draft comments from the findings; with shortlist, only from the ones you picked."""
    _get_pr(session, pr_id)
    run = latest_run(session, pr_id, done_only=True)
    if run is None:
        raise HTTPException(409, "analyse the PR before generating a review")
    if shortlist and not any(
        f.shortlisted and f.state in (FindingState.OPEN, FindingState.CONVERTED)
        for f in run.findings
    ):
        raise HTTPException(409, "shortlist a finding before drafting the shortlist")
    payload: dict[str, Any] = {"run_id": run.id, "pr_id": pr_id}
    if shortlist:
        payload["only_shortlisted"] = True
    session.add(Job(type=GENERATE_JOB, payload=payload))
    session.commit()
    _changed(services, notify)
    return {"queued": True}


@router.post("/prs/{pr_id}/drafts")
def add_draft(
    pr_id: int, body: NewDraftBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    _get_pr(session, pr_id)
    snapshot = review_snapshot(session, pr_id)
    if snapshot is None:
        raise HTTPException(409, "not analysed yet")
    if body.category is not None and body.category not in CATEGORY_SLUGS:
        raise HTTPException(422, f"unknown heading {body.category!r}")
    start, end = sorted((body.start_line, body.end_line))
    files = {f.path: f for f in (DiffFile.from_json(item) for item in snapshot.files)}
    target = files.get(body.path)
    if target is None or target.hunk_containing(DiffSide(body.side), start, end) is None:
        raise HTTPException(422, "those lines are not inside one hunk of the diff")
    draft = DraftComment(
        pr_id=pr_id,
        snapshot_id=snapshot.id,
        origin=DraftOrigin.MANUAL,
        path=body.path,
        side=Side(body.side),
        start_line=start,
        end_line=end,
        generated_body="",
        current_body=body.body,
        category=body.category,
        state=DraftState.SELECTED,
    )
    session.add(draft)
    session.commit()
    _changed(services)
    return {"id": draft.id}


@router.patch("/drafts/{draft_id}")
def patch_draft(
    draft_id: int, body: DraftPatchBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    draft = session.get(DraftComment, draft_id)
    if draft is None:
        raise HTTPException(404, "draft not found")
    if draft.state is DraftState.POSTED:
        raise HTTPException(409, "already posted")
    if draft.state is DraftState.OUTDATED and body.state in ("draft", "selected"):
        raise HTTPException(409, f"outdated: {draft.outdated_reason or 'the code changed'}")
    if body.body is not None:
        draft.current_body = body.body
    if body.state is not None:
        draft.state = DraftState(body.state)
        # Including a finding's draft, or leaving it out, is picking the finding, or dropping it.
        source = session.get(Finding, draft.source_finding_id) if draft.source_finding_id else None
        if source is not None and body.state in ("draft", "selected"):
            source.shortlisted = body.state == "selected"
    if body.clear_suggestion:
        draft.suggestion_code = None
    elif body.suggestion_code is not None:
        draft.suggestion_code = body.suggestion_code
    session.commit()
    _changed(services)
    return {"id": draft.id, "state": draft.state.value}


@router.put("/prs/{pr_id}/review-body")
def put_review_body(pr_id: int, body: ReviewBodyBody, session: SessionDep) -> dict[str, Any]:
    pr = _get_pr(session, pr_id)
    pr.review_body = body.body
    session.commit()
    return {"ok": True}


def _plan_response(plan: ReviewPlan) -> dict[str, Any]:
    return {
        "payload": plan.payload,
        "creates_review": plan.creates_review,
        "replies": [
            {"reply_id": r.reply_id, "path": r.path, "line": r.line, "body": r.body}
            for r in plan.replies
        ],
        "fingerprint": plan.fingerprint,
        "problems": plan.problems,
        "moved_to_body": plan.moved_to_body,
        "duplicates": [
            {
                "draft_id": d.draft_id,
                "thread_author": d.thread_author,
                "thread_url": d.thread_url,
                "similarity": d.similarity,
            }
            for d in plan.duplicates
        ],
    }


@router.post("/prs/{pr_id}/review/preview")
def preview(pr_id: int, body: ReviewRequestBody, services: ServicesDep) -> dict[str, Any]:
    try:
        plan = plan_review(services, pr_id, ReviewEvent(body.event), body.body)
    except PostingBlockedError as exc:
        raise HTTPException(409, {"problems": exc.problems}) from exc
    except (GitHubError, SecretMissingError) as exc:
        raise HTTPException(502, str(exc)) from exc
    return _plan_response(plan)


@router.post("/prs/{pr_id}/review/post")
def post(pr_id: int, body: PostRequestBody, services: ServicesDep) -> dict[str, Any]:
    try:
        posted = post_review(
            services,
            pr_id,
            ReviewEvent(body.event),
            body.body,
            expected_fingerprint=body.expected_plan,
            allow_duplicates=body.allow_duplicates,
        )
    except PostingBlockedError as exc:
        raise HTTPException(409, {"problems": exc.problems}) from exc
    except (GitHubError, SecretMissingError) as exc:
        raise HTTPException(502, str(exc)) from exc
    review = posted.review
    return {
        "id": review.id if review is not None else None,
        "html_url": posted.html_url,
        "github_review_id": review.github_review_id if review is not None else None,
        "replies_posted": posted.replies_posted,
        "reply_errors": posted.reply_errors,
    }


@router.get("/prs/{pr_id}/chat")
def get_chat(pr_id: int, session: SessionDep) -> dict[str, Any]:
    _get_pr(session, pr_id)
    return chat_view(session, pr_id)


@router.post("/prs/{pr_id}/chat")
def post_chat(
    pr_id: int, body: AskBody, session: SessionDep, services: ServicesDep, notify: NotifyDep
) -> dict[str, Any]:
    _get_pr(session, pr_id)
    context = None
    if body.context is not None:
        start, end = sorted((body.context.start_line, body.context.end_line))
        context = {**body.context.model_dump(), "start_line": start, "end_line": end}
    try:
        conversation = ask(
            session,
            services,
            pr_id,
            body.question,
            context=context,
            new_conversation=body.new_conversation,
        )
    except ChatError as exc:
        raise HTTPException(409, str(exc)) from exc
    except MirrorError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    _changed(services, notify)
    return {"conversation_id": conversation.id}


# "default" puts a repository back on the default for that setting (Settings > Reviews).
USE_DEFAULT = "default"


class RepoBody(BaseModel):
    instructions: str | None = Field(default=None, max_length=20000)
    strictness: str | None = None
    checklists: bool | Literal["default"] | None = None
    effort: str | None = None
    test_files: bool | Literal["default"] | None = None


class ReviewDefaultsBody(BaseModel):
    instructions: str | None = Field(default=None, max_length=20000)
    strictness: str | None = None
    effort: str | None = None
    checklists: bool | None = None
    test_files: bool | None = None


class NewNoteBody(BaseModel):
    repo_id: int | None = None
    text: str = Field(min_length=1, max_length=5000)
    origin: Literal["written", "chat"] = "written"


class NoteBody(BaseModel):
    text: str = Field(min_length=1, max_length=5000)


def _note_view(note: KnowledgeNote) -> dict[str, Any]:
    return {
        "id": note.id,
        "repo_id": note.repo_id,
        "text": note.text,
        "origin": note.origin,
        "updated_at": note.updated_at.isoformat(),
    }


def _get_repo(session: Session, repo_id: int) -> Repo:
    repo = session.get(Repo, repo_id)
    if repo is None:
        raise HTTPException(404, "repository not found")
    return repo


@router.get("/repos")
def repos(session: SessionDep) -> list[dict[str, Any]]:
    out = []
    for repo in session.scalars(select(Repo).order_by(Repo.owner, Repo.name)):
        notes = session.scalar(
            select(func.count()).select_from(KnowledgeNote).where(KnowledgeNote.repo_id == repo.id)
        )
        out.append(
            {
                "id": repo.id,
                "full_name": repo.full_name,
                "has_instructions": bool(repo.instructions.strip()),
                "note_count": int(notes or 0),
                "pr_count": len(repo.pull_requests),
            }
        )
    return out


def _levels() -> dict[str, Any]:
    return {
        "strictness_levels": [level.to_json() for level in LEVELS.values()],
        "effort_levels": [
            *(level.to_json() for level in EFFORT_PRESETS.values()),
            dict(AUTO_OPTION),
        ],
    }


def _defaults_view(session: Session, services: Services) -> dict[str, Any]:
    defaults = review_defaults(session)
    return {
        "instructions": defaults.instructions,
        "strictness": defaults.strictness,
        "effort": default_effort(session, services.settings.default_repo_effort),
        "checklists": defaults.checklists,
        "test_files": defaults.test_files,
    }


def _repo_settings(session: Session, services: Services, repo: Repo) -> dict[str, Any]:
    """What reviews of the repository use, which of it the repository chose itself (None:
    the default), and the defaults."""
    return {
        "id": repo.id,
        "instructions": repo.instructions,
        "strictness": repo_strictness(session, repo),
        "checklists": checklists_enabled(session, repo.id),
        "test_files": reviews_test_files(session, repo.id),
        "effort": review_effort(session, repo.id, services.settings.default_repo_effort),
        "own": {
            "strictness": repo.strictness if repo.strictness in LEVELS else None,
            "effort": review_effort_choice(session, repo.id),
            "checklists": checklists_choice(session, repo.id),
            "test_files": reviews_test_files_choice(session, repo.id),
        },
        "defaults": _defaults_view(session, services),
    }


@router.get("/repos/{repo_id}")
def repo_detail(repo_id: int, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    repo = _get_repo(session, repo_id)
    notes = session.scalars(
        select(KnowledgeNote).where(KnowledgeNote.repo_id == repo_id).order_by(KnowledgeNote.id)
    )
    return {
        **_repo_settings(session, services, repo),
        "full_name": repo.full_name,
        **_levels(),
        "notes": [_note_view(n) for n in notes],
    }


@router.put("/repos/{repo_id}")
def update_repo(
    repo_id: int, body: RepoBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    repo = _get_repo(session, repo_id)
    if body.strictness is not None:
        if body.strictness != USE_DEFAULT and body.strictness not in LEVELS:
            raise HTTPException(422, f"unknown strictness {body.strictness!r}")
        repo.strictness = None if body.strictness == USE_DEFAULT else body.strictness
    if body.instructions is not None:
        repo.instructions = body.instructions
    if body.checklists is not None:
        choice = None if body.checklists == USE_DEFAULT else bool(body.checklists)
        save_checklists_enabled(session, repo.id, choice)
    if body.test_files is not None:
        choice = None if body.test_files == USE_DEFAULT else bool(body.test_files)
        save_reviews_test_files(session, repo.id, choice)
    if body.effort is not None:
        level = None if body.effort == USE_DEFAULT else body.effort
        try:
            save_review_effort(session, repo.id, level)
        except SettingsError as exc:
            raise HTTPException(422, str(exc)) from exc
    session.commit()
    _changed(services)
    return _repo_settings(session, services, repo)


@router.get("/settings/review-defaults")
def get_review_defaults(session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    """How repositories are reviewed unless they choose otherwise."""
    return {**_defaults_view(session, services), **_levels()}


@router.put("/settings/review-defaults")
def put_review_defaults(
    body: ReviewDefaultsBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    try:
        save_review_defaults(
            session,
            instructions=body.instructions,
            strictness=body.strictness,
            effort=body.effort,
            checklists=body.checklists,
            test_files=body.test_files,
        )
    except SettingsError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    _changed(services)
    return {**_defaults_view(session, services), **_levels()}


@router.get("/notes")
def workspace_notes(session: SessionDep) -> list[dict[str, Any]]:
    notes = session.scalars(
        select(KnowledgeNote).where(KnowledgeNote.repo_id.is_(None)).order_by(KnowledgeNote.id)
    )
    return [_note_view(n) for n in notes]


@router.post("/notes")
def add_note(body: NewNoteBody, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    if body.repo_id is not None:
        _get_repo(session, body.repo_id)
    note = KnowledgeNote(repo_id=body.repo_id, text=body.text.strip(), origin=body.origin)
    session.add(note)
    session.commit()
    _changed(services)
    return _note_view(note)


@router.patch("/notes/{note_id}")
def edit_note(
    note_id: int, body: NoteBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    note = session.get(KnowledgeNote, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    note.text = body.text.strip()
    session.commit()
    _changed(services)
    return _note_view(note)


@router.delete("/notes/{note_id}")
def delete_note(note_id: int, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    note = session.get(KnowledgeNote, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    session.delete(note)
    session.commit()
    _changed(services)
    return {"deleted": note_id}


def _pr_brief(pr: PullRequest, current_id: int | None = None) -> dict[str, Any]:
    return {
        "id": pr.id,
        "repo": pr.repo.full_name,
        "number": pr.number,
        "title": pr.title,
        "url": pr.url,
        "head_ref": pr.head_ref,
        "base_ref": pr.base_ref,
        "state": pr.state,
        "verdict": pr.verdict.value if pr.verdict else None,
        "my_status": pr.my_status.value,
        "is_current": pr.id == current_id,
    }


def _link_view(session: Session, link: ServiceLink) -> dict[str, Any]:
    source, target = session.get(Repo, link.from_repo_id), session.get(Repo, link.to_repo_id)
    return {
        "id": link.id,
        "from_repo": source.full_name if source else "?",
        "to_repo": target.full_name if target else "?",
        "kind": link.kind,
        "hint": link.hint,
    }


def _group_briefs(session: Session, pr_id: int) -> list[dict[str, Any]]:
    group = group_of(session, pr_id)
    if group is None:
        return []
    others = (session.get(PullRequest, member.pr_id) for member in group.members)
    return [_pr_brief(other, pr_id) for other in others if other is not None]


@router.get("/prs/{pr_id}/export.md")
def export_markdown(pr_id: int, session: SessionDep) -> PlainTextResponse:
    pr = _get_pr(session, pr_id)
    text = pr_markdown(pr_detail(session, pr), _group_briefs(session, pr_id), utcnow())
    filename = export_filename(pr.repo.full_name, pr.number)
    return PlainTextResponse(
        text,
        media_type="text/markdown; charset=utf-8",
        headers={"content-disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/prs/{pr_id}/related")
def related(pr_id: int, session: SessionDep) -> dict[str, Any]:
    pr = _get_pr(session, pr_id)
    group = group_of(session, pr_id)
    members = _group_briefs(session, pr_id)
    links = links_for(session, pr.repo_id)
    mapped_hints = {link.hint for link in links if link.from_repo_id == pr.repo_id}
    snapshot = review_snapshot(session, pr_id)
    references = find_references(DiffFile.from_json(f) for f in snapshot.files) if snapshot else []
    candidates = {p.id: p for p in session.scalars(select(PullRequest))}
    return {
        "group": {
            "id": group.id,
            "relation": group.relation,
            "formed_by": group.formed_by,
            "members": members,
        }
        if group
        else None,
        "suggestions": [
            {"pr": _pr_brief(candidates[s.pr_id]), "relation": s.relation, "reasons": s.reasons}
            for s in suggestions(session, pr)
            if s.pr_id in candidates
        ],
        "references": [
            {
                "kind": r.kind,
                "value": r.value,
                "path": r.path,
                "line": r.line,
                "mapped": r.value in mapped_hints,
            }
            for r in references
        ],
        "service_links": [_link_view(session, link) for link in links],
    }


class GroupBody(BaseModel):
    pr_ids: list[int] = Field(min_length=2, max_length=20)
    relation: Literal["cross-service", "stacked"] = "cross-service"
    formed_by: Literal["suggested", "manual"] = "manual"


@router.post("/groups")
def create_group(body: GroupBody, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    try:
        group = link(session, body.pr_ids, relation=body.relation, formed_by=body.formed_by)
    except GroupError as exc:
        raise HTTPException(422, str(exc)) from exc
    # Linked PRs that are already analysed get their cross-checks now.
    coordinate(session, services, group)
    session.commit()
    _changed(services)
    return {"id": group.id, "pr_ids": [m.pr_id for m in group.members]}


@router.delete("/prs/{pr_id}/group")
def leave_group(pr_id: int, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    _get_pr(session, pr_id)
    group = group_of(session, pr_id)
    try:
        unlink(session, pr_id)
    except GroupError as exc:
        raise HTTPException(409, str(exc)) from exc
    if group is not None and session.get(PrGroup, group.id) is not None:
        # The PRs left behind were checked against this one too.
        coordinate(session, services, group)
    session.commit()
    _changed(services)
    return {"pr_id": pr_id, "grouped": False}


# --- features (assay.features) ----------------------------------------------------------------


def _get_feature(session: Session, feature_id: int) -> PrGroup:
    group = session.get(PrGroup, feature_id)
    if group is None:
        raise HTTPException(404, "feature not found")
    return group


@router.get("/features")
def features(session: SessionDep) -> list[dict[str, Any]]:
    return list_features(session)


@router.get("/features/{feature_id}")
def feature(feature_id: int, session: SessionDep) -> dict[str, Any]:
    return feature_detail(session, _get_feature(session, feature_id))


@router.patch("/features/{feature_id}")
def patch_feature(
    feature_id: int, body: FeaturePatchBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    group = _get_feature(session, feature_id)
    set_details(group, name=body.name, note=body.note)
    if body.kind is not None:
        set_kind(session, services, group, body.kind)
    session.commit()
    _changed(services)
    return {"id": group.id, "name": group.name, "note": group.note, "kind": kind_of(group)}


@router.post("/features/{feature_id}/analyse")
def analyse_feature(
    feature_id: int,
    session: SessionDep,
    services: ServicesDep,
    notify: NotifyDep,
    full: bool = False,
) -> dict[str, Any]:
    """Analyse every PR of the feature again: after new commits, or after editing its note."""
    group = _get_feature(session, feature_id)
    runs = [
        queue_analysis(session, services, pr, full=full).id for pr in members_of(session, group)
    ]
    session.commit()
    _changed(services, notify)
    return {"run_ids": runs}


@router.post("/features/{feature_id}/members")
def add_feature_members(
    feature_id: int,
    body: FeatureMembersBody,
    session: SessionDep,
    services: ServicesDep,
    notify: NotifyDep,
) -> dict[str, Any]:
    group = _get_feature(session, feature_id)
    prs, errors = _parse_prs(session, services, body.urls)
    present = {m.pr_id for m in group.members}
    new = [pr for pr in prs if pr.id not in present]
    if new:
        try:
            link(
                session,
                [next(iter(present)), *[pr.id for pr in new]],
                relation=group.relation,
                formed_by=group.formed_by,
            )
        except GroupError as exc:
            raise HTTPException(422, str(exc)) from exc
        for pr in new:
            queue_analysis(session, services, pr)
    session.commit()
    _changed(services, notify)
    return {"added": [pr.id for pr in new], "errors": errors}


@router.post("/features/{feature_id}/overview")
def rewrite_overview(
    feature_id: int, session: SessionDep, services: ServicesDep, notify: NotifyDep
) -> dict[str, Any]:
    """Write the overview again now, from each PR's latest finished analysis."""
    group = _get_feature(session, feature_id)
    members = members_of(session, group)
    if not any(latest_run(session, pr.id, done_only=True) for pr in members):
        raise HTTPException(409, "analyse the PRs before writing the overview")
    session.add(Job(type=OVERVIEW_JOB, payload={"group_id": group.id}))
    session.commit()
    _changed(services, notify)
    return {"queued": True}


@router.post("/features/{feature_id}/review/generate")
def generate_feature_drafts(
    feature_id: int, session: SessionDep, services: ServicesDep, notify: NotifyDep
) -> dict[str, Any]:
    """Draft review comments for every analysed PR of the feature. Each PR still gets its own
    review, previewed before anything is posted."""
    group = _get_feature(session, feature_id)
    queued: list[int] = []
    for pr in members_of(session, group):
        run = latest_run(session, pr.id, done_only=True)
        if run is not None:
            session.add(Job(type=GENERATE_JOB, payload={"run_id": run.id, "pr_id": pr.id}))
            queued.append(pr.id)
    if not queued:
        raise HTTPException(409, "analyse the PRs before drafting comments")
    session.commit()
    _changed(services, notify)
    return {"pr_ids": queued}


class FeatureReviewItem(ReviewRequestBody):
    pr_id: int


class FeaturePreviewBody(BaseModel):
    reviews: list[FeatureReviewItem] = Field(min_length=1, max_length=50)


class FeaturePostItem(FeatureReviewItem):
    # The fingerprint of the preview the user saw; posting anything else is refused.
    expected_plan: str = Field(min_length=64, max_length=64)
    allow_duplicates: bool = False


class FeaturePostBody(BaseModel):
    reviews: list[FeaturePostItem] = Field(min_length=1, max_length=50)


def _member_labels(
    services: Services, feature_id: int, items: list[FeatureReviewItem] | list[FeaturePostItem]
) -> dict[int, str]:
    """The PRs' labels, after checking each is a member of the feature, named once. Read in
    a session of its own, closed before anything is planned or posted."""
    with services.sessions() as session:
        group = _get_feature(session, feature_id)
        labels = {pr.id: f"{pr.repo.full_name}#{pr.number}" for pr in members_of(session, group)}
    ids = [item.pr_id for item in items]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "each pull request can be in the post once")
    if any(pr_id not in labels for pr_id in ids):
        raise HTTPException(422, "a pull request is not part of this feature")
    return labels


@router.post("/features/{feature_id}/reviews/preview")
def preview_feature_reviews(
    feature_id: int, body: FeaturePreviewBody, services: ServicesDep
) -> dict[str, Any]:
    """Each PR's review as it would be sent, checked against GitHub, for one post of them all."""
    labels = _member_labels(services, feature_id, body.reviews)
    out: list[dict[str, Any]] = []
    for item in body.reviews:
        entry: dict[str, Any] = {"pr_id": item.pr_id, "label": labels[item.pr_id], "plan": None}
        try:
            plan = plan_review(services, item.pr_id, ReviewEvent(item.event), item.body)
        except PostingBlockedError as exc:
            entry["problems"] = exc.problems
        except (GitHubError, SecretMissingError) as exc:
            entry["problems"] = [str(exc)]
        else:
            entry |= {"plan": _plan_response(plan), "problems": plan.problems}
        out.append(entry)
    return {"reviews": out}


@router.post("/features/{feature_id}/reviews/post")
def post_feature_reviews(
    feature_id: int, body: FeaturePostBody, services: ServicesDep
) -> dict[str, Any]:
    """Post the previewed reviews, one per PR. Refused, with nothing posted, unless every one
    still matches its preview and passes the checks."""
    labels = _member_labels(services, feature_id, body.reviews)
    requests = [
        ReviewRequest(
            item.pr_id,
            labels[item.pr_id],
            ReviewEvent(item.event),
            item.body,
            item.expected_plan,
            item.allow_duplicates,
        )
        for item in body.reviews
    ]
    try:
        results = post_reviews(services, requests)
    except PostingBlockedError as exc:
        raise HTTPException(409, {"problems": exc.problems}) from exc
    except (GitHubError, SecretMissingError) as exc:
        raise HTTPException(502, str(exc)) from exc
    return {
        "results": [
            {"pr_id": r.pr_id, "label": labels[r.pr_id], "html_url": r.html_url, "error": r.error}
            for r in results
        ]
    }


class ServiceLinkBody(BaseModel):
    from_repo: str = Field(min_length=3, max_length=200)
    to_repo: str = Field(min_length=3, max_length=200)
    kind: Literal["http", "queue", "library"] = "http"
    hint: str = Field(default="", max_length=300)


@router.get("/service-links")
def service_links(session: SessionDep) -> list[dict[str, Any]]:
    return [
        _link_view(session, link)
        for link in session.scalars(select(ServiceLink).order_by(ServiceLink.id))
    ]


@router.post("/service-links")
def add_service_link(
    body: ServiceLinkBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    try:
        source = ensure_repo(session, services, body.from_repo)
        target = ensure_repo(session, services, body.to_repo)
    except GroupError as exc:
        raise HTTPException(422, str(exc)) from exc
    if source.id == target.id:
        raise HTTPException(422, "a repository cannot be linked to itself")
    hint = body.hint.strip()
    existing = session.scalar(
        select(ServiceLink).where(
            ServiceLink.from_repo_id == source.id,
            ServiceLink.to_repo_id == target.id,
            ServiceLink.hint == hint,
        )
    )
    link_row = existing or ServiceLink(
        from_repo_id=source.id, to_repo_id=target.id, kind=body.kind, hint=hint
    )
    session.add(link_row)
    session.commit()
    _changed(services)
    return _link_view(session, link_row)


@router.delete("/service-links/{link_id}")
def delete_service_link(link_id: int, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    link_row = session.get(ServiceLink, link_id)
    if link_row is None:
        raise HTTPException(404, "service link not found")
    session.delete(link_row)
    session.commit()
    _changed(services)
    return {"deleted": link_id}


@router.get("/events")
async def events(services: ServicesDep, since: int = -1) -> StreamingResponse:
    async def stream() -> AsyncIterator[str]:
        version = since
        while not services.events.closed:
            current = await asyncio.to_thread(
                services.events.wait_for_change, version, SSE_HEARTBEAT_SECONDS
            )
            if current != version:
                version = current
                yield f"data: {json.dumps({'version': version})}\n\n"
            else:
                yield ": ping\n\n"

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )
