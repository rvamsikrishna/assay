"""Verification (PLAN.md section 4, stage 7).

Each anchored finding of medium severity or above is handed to a stronger model with the
read-only code tools and asked to refute it. The answer is confirmed, plausible or refuted, a
revised severity, and quoted evidence. The quotes are checked against the code the same way
anchors are: a decision whose evidence cannot be found counts as plausible, never as confirmed
or refuted. Refuted findings move to the rejected state; they are kept and shown apart.

Wrongly rejecting a real finding costs more than keeping a weak one, so some subjects (memory
safety, concurrency, declaration mismatches, behaviour changes, unused parameters) are never
rejected: the verifier names the subject, and a refutation of one counts as plausible. The code
holds that rule, not only the prompt.

High and critical findings get that check, most severe first, up to a cap; the rest are
labelled unverified. Medium findings are checked together instead, in one call per batch, against
the code in the pack and without tools (BATCH_VERIFIER): each tool-using check is a conversation
of several turns, and checking every medium finding that way was a tenth of what reviews cost.
Their decisions go through the same evidence check and rules.
Each finding's result is written as soon as it exists, so a resumed run only checks the rest.
The verifier's row in the checks table is running from the start, and logs each finding it
takes up and each piece of code it reads, so the PR page can follow it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from assay.chat.tools import TOOL_DEFINITIONS, ChatTools, ToolOutcome
from assay.db.engine import session_scope
from assay.db.models import (
    AgentRun,
    AgentRunStatus,
    AnalysisRun,
    AnchorStatus,
    ConfidenceTier,
    Finding,
    FindingState,
    LlmCall,
    Severity,
)
from assay.db.types import utcnow
from assay.git.diff_parse import DiffFile, DiffSide
from assay.groups import chat_scope
from assay.llm.gateway import (
    LlmError,
    LlmRequest,
    SharedSchema,
    SystemBlock,
    ToolTask,
    ToolTurnRequest,
)
from assay.pipeline.budget import OVER_CAP
from assay.pipeline.budget import over_cap as spending_cap_reached
from assay.pipeline.common import (
    LineReader,
    PipelineError,
    SnapshotView,
    context_pack_for,
    load_run_view,
    local_mirror,
    repo_of_run,
)
from assay.pipeline.progress import add_activity, notify, with_line
from assay.pipeline.screening import SCREEN_KEY, TOGETHER, route, screen_findings
from assay.pipeline.specialists import clear_agent_runs, run_in_parallel
from assay.review.anchor import ReadLines, check_anchor
from assay.review.prompts import BATCH_VERIFIER, SHARED_PREAMBLE, VERIFIER
from assay.review.schema import (
    BATCH_VERIFICATION_SCHEMA,
    PROTECTED_SUBJECTS,
    SHARED_PACK_SCHEMA,
    VERIFICATION_SCHEMA,
    EvidenceItem,
    VerificationOutput,
    parse_items,
)
from assay.services import Services

VERIFIER_SLUG = "verifier"
# Version 2: reasoning before the decision, the asymmetric-cost rule and protected subjects.
VERIFIER_VERSION = 2
SPENDING_REASON = "over the spending cap"
MAX_ROUNDS = 6
DECIDED = ("confirmed", "plausible", "refuted", "failed")
_CORROBORATION = "raised independently by"
_DETAIL_CHARS = 4000
_MIN_NOTE_WORDS = 3
# A protected subject as it reads in "refutations are not accepted for <label> findings".
SUBJECT_LABELS = {
    "memory_safety": "memory safety",
    "concurrency": "concurrency",
    "declaration_mismatch": "declaration mismatch",
    "behaviour_change": "behaviour change",
    "unused_parameter": "unused parameter",
}
VERIFIER_REASON = "checks findings of medium severity or above"
# Medium findings checked together (BATCH_VERIFIER): how many at most, and how many a call.
BATCH_MAX = 30
BATCH_SIZE = 15
BATCH_PURPOSE = "verify:batch"
VERIFY_PURPOSES = ("verify", BATCH_PURPOSE)
# With an advisor (Settings > Models), when to consult it: once, after reading the code and
# before deciding, briefly. Each consultation reads the whole conversation again, uncached.
ADVISOR_NOTE = (
    "\n\nYou have an advisor, a stronger model. Once you have read the code you need and before "
    "you decide, consult it once with your reading and your intended decision; keep its "
    "guidance under 80 words."
)

RunTool = Callable[[str, dict[str, Any]], ToolOutcome]


@dataclass(frozen=True)
class Outcome:
    """What the verifier concluded about one finding, before its evidence is checked."""

    status: str  # confirmed, plausible, refuted or failed
    severity: Severity | None = None
    evidence: list[EvidenceItem] = field(default_factory=list)
    notes: str = ""
    error: str | None = None
    subject: str = "none"  # one of PROTECTED_SUBJECTS, or none


def needs_verification(finding: Finding) -> bool:
    return (
        finding.state is FindingState.OPEN
        and finding.anchor_status is not AnchorStatus.UNANCHORED
        and finding.severity.rank >= Severity.MEDIUM.rank
        and finding.verification.get("status") not in ("deterministic", *DECIDED)
    )


@dataclass(frozen=True)
class Choice:
    """The findings to verify now: high and critical ones with the tools, most severe first,
    and medium ones checked together; and those over the caps."""

    with_tools: list[Finding]
    together: list[Finding]
    over_cap: list[Finding]


def choose(findings: list[Finding], cap: int) -> Choice:
    """Findings already decided (by an earlier, interrupted attempt) count against the cap."""
    done = sum(1 for f in findings if f.verification.get("status") in DECIDED)
    waiting = sorted(
        (f for f in findings if needs_verification(f)), key=lambda f: (-f.severity.rank, f.id)
    )
    # Screening sends a high finding that names no concrete defect to the cheaper check.
    severe = [f for f in waiting if f.severity.rank >= Severity.HIGH.rank and route(f) != TOGETHER]
    medium = [f for f in waiting if f not in severe]
    room = max(0, cap - done)
    return Choice(severe[:room], medium[:BATCH_MAX], severe[room:] + medium[BATCH_MAX:])


def finding_brief(finding: Finding) -> str:
    """The claim to test, as the verifier sees it."""
    version = "base" if finding.side is not None and finding.side.value == "LEFT" else "head"
    quote = finding.evidence[0].get("quote", "") if finding.evidence else ""
    claim = {
        "title": finding.title,
        "category": finding.category,
        "severity": finding.severity.value,
        "why_it_matters": finding.why_it_matters,
        "detail": finding.detail[:_DETAIL_CHARS],
        "location": {
            "path": finding.path,
            "version": version,
            "start_line": finding.start_line,
            "end_line": finding.end_line,
        },
        "quoted_code": quote,
        "assumptions": finding.assumptions,
        "raised_by": [s.get("agent") for s in finding.sources],
    }
    return "Finding to check (JSON):\n" + json.dumps(claim, indent=1)


def final_text(content: list[dict[str, Any]]) -> str:
    """Text after the last fallback block: earlier text belongs to a model that declined."""
    start = 0
    for index, block in enumerate(content):
        if block.get("type") == "fallback":
            start = index + 1
    return "".join(str(b.get("text", "")) for b in content[start:] if b.get("type") == "text")


def ask_verifier(
    services: Services,
    run_id: int,
    system: list[SystemBlock],
    run_tool: RunTool,
    brief: str,
    on_start: Callable[[], None],
    agent_run_id: int | None = None,
) -> Outcome:
    """One tool-using conversation about one finding."""
    if services.llm.uses_claude_code():
        return _ask_through_claude_code(
            services, run_id, system, run_tool, brief, on_start, agent_run_id
        )
    messages: list[dict[str, Any]] = [{"role": "user", "content": brief}]
    model = services.model("verifier", repo_of_run(services, run_id))
    for round_number in range(MAX_ROUNDS):
        request = ToolTurnRequest(
            purpose="verify",
            model=model,
            system=system,
            messages=messages,
            tools=TOOL_DEFINITIONS,
            max_tokens=16000,
            effort=services.settings.verify_effort,
            # The last round must decide with what it has read.
            allow_tools=round_number < MAX_ROUNDS - 1,
            run_id=run_id,
            schema=VERIFICATION_SCHEMA,
            on_stream_start=on_start if round_number == 0 else None,
            agent_run_id=agent_run_id,
        )
        try:
            result = services.llm.complete_tools(request)
        except LlmError as exc:
            return Outcome("failed", error=str(exc))
        if result.refused:
            category = f" ({result.refusal_category})" if result.refusal_category else ""
            return Outcome("failed", error=f"the model declined{category}")
        if result.stop_reason == "max_tokens":
            return Outcome("failed", error="the answer was cut off")
        messages.append({"role": "assistant", "content": result.content})
        calls = [b for b in result.content if b.get("type") == "tool_use"]
        if result.stop_reason == "tool_use" and calls:
            results: list[dict[str, Any]] = []
            for call in calls:
                ran = run_tool(str(call.get("name")), dict(call.get("input") or {}))
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call["id"],
                        "content": ran.text,
                        "is_error": ran.is_error,
                    }
                )
            messages.append({"role": "user", "content": results})
            continue
        return parse_outcome(final_text(result.content))
    return Outcome("failed", error=f"no decision after {MAX_ROUNDS} rounds")  # pragma: no cover


def _ask_through_claude_code(
    services: Services,
    run_id: int,
    system: list[SystemBlock],
    run_tool: RunTool,
    brief: str,
    on_start: Callable[[], None],
    agent_run_id: int | None,
) -> Outcome:
    """The same check as one Claude Code run, which reads code through the app's tools.

    `on_start` is called when the answer starts, not before the call: the other checks wait
    for it, so they read the shared pack from the cache rather than each writing it."""
    repo_id = repo_of_run(services, run_id)
    advisor = services.model("advisor", repo_id) or None
    task = ToolTask(
        purpose="verify",
        model=services.model("verifier", repo_id),
        system=system,
        prompt=brief + (ADVISOR_NOTE if advisor else ""),
        tools=TOOL_DEFINITIONS,
        max_turns=MAX_ROUNDS,
        schema=VERIFICATION_SCHEMA,
        effort=services.settings.verify_effort,
        run_id=run_id,
        agent_run_id=agent_run_id,
        on_stream_start=on_start,
        advisor=advisor,
    )
    try:
        result = services.llm.run_tool_task(task, run_tool)
    except LlmError as exc:
        return Outcome("failed", error=str(exc))
    return parse_outcome(json.dumps(result.data))


def check_together(
    services: Services,
    ctx: _Context,
    briefs: list[_Brief],
    on_start: Callable[[], None],
    *,
    split: bool = True,
) -> None:
    """Check medium findings in one call against the pack, and store each decision.

    A call that fails (one answer about many findings is more likely to break the schema) is
    tried again once as two halves, so one bad answer does not leave every finding in it
    unverified; `split` is off for the halves, which keeps it to three calls at most.
    """
    # A different model from the tool-using checks, so nothing to wait for: it reads the pack
    # the reviewers on the same model cached, through the shared schema.
    on_start()
    if spending_cap_reached(services, ctx.run_id):
        _not_run(services, [b.finding_id for b in briefs])
        return
    titles = "; ".join(b.title for b in briefs)
    add_activity(services, ctx.agent_run_id, f"checking {len(briefs)} together: {titles}")
    numbered = "\n\n".join(f"Finding {n}:\n{b.text}" for n, b in enumerate(briefs, start=1))
    request = LlmRequest(
        purpose=BATCH_PURPOSE,
        model=services.model("specialist", ctx.view.repo_id),
        system=[ctx.system[0], SystemBlock(BATCH_VERIFIER)],
        user=numbered,
        schema=BATCH_VERIFICATION_SCHEMA,
        max_tokens=32000,
        effort=services.settings.verify_effort,
        run_id=ctx.run_id,
        agent_run_id=ctx.agent_run_id,
        shared_schema=SharedSchema("checks", SHARED_PACK_SCHEMA),
    )
    outcomes: dict[int, Outcome] = {}
    error = "the finding was left out of the answer"
    try:
        result = services.llm.complete_json(request)
    except LlmError as exc:
        if split and len(briefs) > 1:
            half = len(briefs) // 2
            add_activity(services, ctx.agent_run_id, "the check failed; trying again in halves")
            for part in (briefs[:half], briefs[half:]):
                check_together(services, ctx, part, _nothing, split=False)
            return
        error = str(exc)
    else:
        if result.refused:
            error = "the model declined"
        for item in (result.data or {}).get("checks", []) if not result.refused else []:
            if isinstance(item, dict) and isinstance(item.get("finding"), int):
                number = item["finding"]
                if 1 <= number <= len(briefs) and number not in outcomes:
                    decision = {k: v for k, v in item.items() if k != "finding"}
                    outcomes[number] = parse_outcome(json.dumps(decision))
    view = ctx.view
    read_lines = LineReader(local_mirror(services, view), view)
    model = services.model("specialist", view.repo_id)
    with session_scope(services.sessions) as session:
        for number, brief in enumerate(briefs, start=1):
            finding = session.get(Finding, brief.finding_id)
            if finding is None:
                continue
            outcome = outcomes.get(number) or Outcome("failed", error=error)
            apply_outcome(finding, outcome, view.files_by_path, read_lines, model)
            finding.verification = {**finding.verification, "method": "together"}


def _nothing() -> None:
    """The start callback of a retried half: its batch already let the others start."""


def _not_run(services: Services, finding_ids: list[int]) -> None:
    with session_scope(services.sessions) as session:
        for finding_id in finding_ids:
            finding = session.get(Finding, finding_id)
            if finding is not None:
                finding.verification = {"status": "not_run", "reason": SPENDING_REASON}
                finding.confidence_basis += f"; not verified: {OVER_CAP}"


def parse_outcome(text: str) -> Outcome:
    try:
        output = VerificationOutput.model_validate(json.loads(text))
    except (json.JSONDecodeError, ValidationError):
        return Outcome("failed", error="the decision did not match the schema")
    evidence, _dropped = parse_items(EvidenceItem, output.evidence)
    notes = output.notes.strip()
    # Live runs sometimes fill the field with a placeholder such as "x"; show nothing instead.
    if len(notes.split()) < _MIN_NOTE_WORDS:
        notes = ""
    return Outcome(
        output.status, Severity(output.severity), evidence, notes, subject=output.protected_subject
    )


def checked_evidence(
    evidence: list[EvidenceItem], diff_files: dict[str, DiffFile], read_lines: ReadLines
) -> list[dict[str, Any]]:
    """The evidence whose quote is really in the code, with corrected line numbers."""
    found: list[dict[str, Any]] = []
    for item in evidence:
        side = DiffSide.LEFT if item.version == "base" else DiffSide.RIGHT
        anchor = check_anchor(
            path=item.path,
            side=side,
            start_line=item.start_line,
            end_line=max(item.start_line, item.end_line),
            quote=item.quote,
            diff_files=diff_files,
            read_lines=read_lines,
        )
        if anchor.anchored:
            found.append(
                {
                    "path": item.path,
                    "version": item.version,
                    "start_line": anchor.start_line,
                    "end_line": anchor.end_line,
                    "quote": item.quote,
                }
            )
    return found


def _corroboration(basis: str) -> str:
    index = basis.find(_CORROBORATION)
    return "; " + basis[index:] if index >= 0 else ""


def _where(evidence: list[dict[str, Any]]) -> str:
    first = evidence[0]
    lines = f"{first['start_line']}-{first['end_line']}"
    more = f" and {len(evidence) - 1} more" if len(evidence) > 1 else ""
    return f"{first['path']}:{lines}{more}"


def apply_outcome(
    finding: Finding,
    outcome: Outcome,
    diff_files: dict[str, DiffFile],
    read_lines: ReadLines,
    model: str,
) -> None:
    """Record the verifier's decision on the finding: tier, state, severity and the reason."""
    suffix = _corroboration(finding.confidence_basis)
    if outcome.status == "failed" or outcome.severity is None:
        finding.verification = {"status": "failed", "error": outcome.error, "model": model}
        finding.confidence_basis = (
            f"verification failed ({outcome.error}); not independently verified{suffix}"
        )
        return

    evidence = checked_evidence(outcome.evidence, diff_files, read_lines)
    status = outcome.status
    severity = outcome.severity
    subject = outcome.subject if outcome.subject in PROTECTED_SUBJECTS else "none"
    kept = ""
    if status in ("confirmed", "refuted") and not evidence:
        status = "plausible"
        basis = (
            f"the verifier said {outcome.status}, but none of its quoted evidence was found in "
            "the code, so it counts as unconfirmed"
        )
    elif status == "refuted" and subject != "none":
        status = "plausible"
        label = SUBJECT_LABELS[subject]
        kept = f"Kept: refutations are not accepted for {label} findings."
        basis = (
            f"the verifier said refuted, but refutations are not accepted for {label} findings, "
            "so it is kept as plausible"
        )
        # An overruled refutation does not lower the severity either.
        if finding.severity.rank > severity.rank:
            severity = finding.severity
    elif status == "confirmed":
        basis = f"verifier confirmed it and quoted evidence at {_where(evidence)}"
    elif status == "refuted":
        basis = f"verifier refuted it, citing {_where(evidence)}"
    else:
        basis = "verifier found it plausible; it depends on something the code does not show"

    verification: dict[str, Any] = {
        "status": status,
        "notes": outcome.notes,
        "evidence": evidence,
        "original_severity": finding.severity.value,
        "model": model,
        # The screening answers, when the finding was screened, survive the decision.
        **{k: v for k, v in finding.verification.items() if k == SCREEN_KEY},
    }
    # Records stored before these keys existed simply lack them.
    if subject != "none":
        verification["subject"] = subject
    if kept:
        verification["verifier_said"] = outcome.status
        verification["kept"] = kept
    finding.verification = verification
    finding.severity = severity
    finding.confidence_basis = basis + suffix
    if status == "confirmed":
        finding.confidence_tier = ConfidenceTier.CONFIRMED
    elif status == "refuted":
        finding.state = FindingState.REJECTED
    else:
        finding.confidence_tier = ConfidenceTier.LIKELY


@dataclass(frozen=True)
class _Context:
    """What every verification task in a run shares."""

    services: Services
    run_id: int
    view: SnapshotView
    # The whole pack, for the medium findings checked together against it.
    system: list[SystemBlock]
    tools_for: Callable[[], ChatTools]
    # The verifier's row, which logs what it does; and how many findings it checks.
    agent_run_id: int
    total: int
    # A tool-using check's system prompt, by the finding's file: a pack of that file's diff and
    # code only, with the other files listed. The checker reads anything else with its tools.
    narrow: dict[str, list[SystemBlock]] = field(default_factory=dict)

    def system_for(self, path: str | None) -> list[SystemBlock]:
        return self.narrow.get(path or "", self.system)

    def tool_logger(self) -> RunTool:
        """Fresh tools for one verification, logging each call to the verifier's row."""
        tools = self.tools_for()

        def run(name: str, tool_input: dict[str, Any]) -> ToolOutcome:
            outcome = tools.run(name, tool_input)
            add_activity(self.services, self.agent_run_id, outcome.summary)
            return outcome

        return run


@dataclass(frozen=True)
class _Brief:
    finding_id: int
    title: str
    text: str
    path: str | None = None


def _verify_and_store(
    ctx: _Context, index: int, brief: _Brief, on_start: Callable[[], None]
) -> None:
    services, view, finding_id = ctx.services, ctx.view, brief.finding_id
    if spending_cap_reached(services, ctx.run_id):
        on_start()
        _not_run(services, [finding_id])
        return
    add_activity(services, ctx.agent_run_id, f"checking {index} of {ctx.total}: {brief.title}")
    outcome = ask_verifier(
        services,
        ctx.run_id,
        ctx.system_for(brief.path),
        ctx.tool_logger(),
        brief.text,
        on_start,
        ctx.agent_run_id,
    )
    read_lines = LineReader(local_mirror(services, view), view)
    with session_scope(services.sessions) as session:
        finding = session.get(Finding, finding_id)
        if finding is not None:
            apply_outcome(
                finding,
                outcome,
                view.files_by_path,
                read_lines,
                services.model("verifier", view.repo_id),
            )


def stage_verify(services: Services, run_id: int) -> None:
    cap = services.settings.max_verifications
    with services.sessions() as session:
        view = load_run_view(session, _run(session, run_id))
    screened = screen_findings(services, run_id, view)
    with session_scope(services.sessions) as session:
        run = _run(session, run_id)
        findings = list(session.scalars(select(Finding).where(Finding.run_id == run_id)))
        choice = choose(findings, cap)
        over_cap = choice.over_cap
        for finding in over_cap:
            finding.verification = {"status": "not_run", "reason": "over the verification cap"}
            if "not verified" not in finding.confidence_basis:
                finding.confidence_basis += "; not verified: over the verification cap"
        briefs = [_Brief(f.id, f.title, finding_brief(f), f.path) for f in choice.with_tools]
        together = [_Brief(f.id, f.title, finding_brief(f)) for f in choice.together]
        scope = chat_scope(session, services, view.pr_id)
        # Findings an interrupted attempt already decided count as checked.
        decided = sum(1 for f in findings if f.verification.get("status") in DECIDED)
        total = len(briefs) + len(together)
        run.config = {**run.config, "verify_total": decided + total, "screened": screened}
        agent_run_id = _start_row(session, run_id, total) if total else None
    if agent_run_id is not None:
        notify(services, run_id, final=True)

    if total and agent_run_id is not None:
        verifier = SystemBlock(VERIFIER + ("\n" + scope.text if scope.text else ""))
        system = [_pack_block(services, view), verifier] if together else []
        narrow = {
            path: [_pack_block(services, view, frozenset({path})), verifier]
            for path in sorted({b.path for b in briefs if b.path})
        }
        mirror = local_mirror(services, view)

        def tools_for() -> ChatTools:
            return ChatTools(mirror, view.head_sha, view.merge_base_sha, others=scope.others)

        ctx = _Context(services, run_id, view, system, tools_for, agent_run_id, len(briefs), narrow)
        batches = [together[i : i + BATCH_SIZE] for i in range(0, len(together), BATCH_SIZE)]
        run_in_parallel(
            [
                *(
                    partial(_verify_and_store, ctx, index, brief)
                    for index, brief in enumerate(briefs, start=1)
                ),
                *(partial(check_together, services, ctx, batch) for batch in batches),
            ]
        )
    _record(services, run_id, len(over_cap))


def _run(session: Session, run_id: int) -> AnalysisRun:
    run = session.get(AnalysisRun, run_id)
    if run is None or run.snapshot_id is None:
        raise PipelineError(f"analysis run {run_id} has no snapshot")
    return run


def _pack_block(
    services: Services, view: SnapshotView, only: frozenset[str] | None = None
) -> SystemBlock:
    pack = context_pack_for(services, view, only=only)
    return SystemBlock(SHARED_PREAMBLE + "\n" + pack.text, cache=True)


def _start_row(session: Session, run_id: int, total: int) -> int:
    """The verifier's row, running from now; replaces one left by an interrupted attempt."""
    clear_agent_runs(session, run_id, [VERIFIER_SLUG])
    agent_run = AgentRun(
        run_id=run_id,
        agent_slug=VERIFIER_SLUG,
        agent_version=VERIFIER_VERSION,
        required=False,
        status=AgentRunStatus.RUNNING,
        selection_reason=VERIFIER_REASON,
        selected_by="rule",
        categories=[],
        started_at=utcnow(),
        activity=with_line([], f"{total} finding{'' if total == 1 else 's'} to check"),
    )
    session.add(agent_run)
    session.flush()
    return agent_run.id


def _record(services: Services, run_id: int, over_cap: int) -> None:
    """One row in the checks table for the verifier: what it covered and what it cost."""
    with session_scope(services.sessions) as session:
        findings = list(session.scalars(select(Finding).where(Finding.run_id == run_id)))
        statuses = [str(f.verification.get("status")) for f in findings]
        stopped = sum(1 for f in findings if f.verification.get("reason") == SPENDING_REASON)
        decided = [s for s in statuses if s in DECIDED and s != "failed"]
        failed = statuses.count("failed")
        if not decided and not failed and not over_cap and not stopped:
            clear_agent_runs(session, run_id, [VERIFIER_SLUG])
            return
        counts = ", ".join(
            f"{statuses.count(s)} {s}"
            for s in ("confirmed", "plausible", "refuted")
            if s in statuses
        )
        reason = f"{VERIFIER_REASON}: {counts or 'none decided'}"
        if over_cap:
            reason += f"; {over_cap} over the cap"
        if stopped:
            reason += f"; {stopped} not verified: {OVER_CAP}"
        cost = session.scalar(
            select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0)).where(
                LlmCall.run_id == run_id, LlmCall.purpose.in_(VERIFY_PURPOSES)
            )
        )
        status = AgentRunStatus.PARTIAL if failed or over_cap or stopped else AgentRunStatus.DONE
        agent_run = session.scalar(
            select(AgentRun).where(AgentRun.run_id == run_id, AgentRun.agent_slug == VERIFIER_SLUG)
        )
        if agent_run is None:
            agent_run = AgentRun(
                run_id=run_id, agent_slug=VERIFIER_SLUG, status=status, activity=[]
            )
            session.add(agent_run)
        now = utcnow()
        agent_run.agent_version = VERIFIER_VERSION
        agent_run.required = False
        agent_run.status = status
        agent_run.selection_reason = reason
        agent_run.selected_by = "rule"
        agent_run.categories = []
        agent_run.error = f"{failed} finding(s) could not be verified" if failed else None
        agent_run.cost_usd = float(cost or 0.0)
        agent_run.started_at = agent_run.started_at or now
        agent_run.finished_at = now
        agent_run.activity = with_line(list(agent_run.activity or []), f"done: {counts or reason}")
        session.flush()
        session.execute(
            update(LlmCall)
            .where(LlmCall.run_id == run_id, LlmCall.purpose.in_(VERIFY_PURPOSES))
            .values(agent_run_id=agent_run.id)
        )
