"""Asking a question and answering it.

`ask` stores the question and queues a job; `answer` runs that job: model turn, tools, model
turn, until the model answers or the tool budget is spent. Every message is stored as soon as
it exists, so the panel can show progress and the history replays exactly next time.
"""

from __future__ import annotations

import secrets
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.analysis.secret_scan import mask_secrets
from assay.chat.tools import TOOL_DEFINITIONS, ChatTools
from assay.db.engine import session_scope
from assay.db.models import ChatMessage, Conversation, Job, JobStatus
from assay.git.diff_parse import DiffSide
from assay.groups import chat_scope
from assay.llm.gateway import LlmError, SystemBlock, ToolTask, ToolTurnRequest
from assay.pipeline.common import (
    LineReader,
    PipelineError,
    context_pack_for,
    load_snapshot_view,
    local_mirror,
    review_snapshot,
)
from assay.review.prompts import CHAT, SHARED_PREAMBLE
from assay.services import Services

CHAT_JOB = "chat"
MAX_TOOL_ROUNDS = 10
MAX_QUOTED_LINES = 80


class ChatError(Exception):
    pass


def latest_conversation(session: Session, pr_id: int) -> Conversation | None:
    return session.scalar(
        select(Conversation)
        .where(Conversation.pr_id == pr_id)
        .order_by(Conversation.id.desc())
        .limit(1)
    )


def chat_job_active(session: Session, conversation_id: int) -> bool:
    jobs = session.scalars(
        select(Job).where(
            Job.type == CHAT_JOB, Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING])
        )
    )
    return any(int(job.payload.get("conversation_id", 0)) == conversation_id for job in jobs)


def _quote(services: Services, session: Session, snapshot_id: int, context: dict[str, Any]) -> str:
    """The selected lines, quoted into the question so the model sees exactly what was meant."""
    view = load_snapshot_view(session, snapshot_id)
    side = DiffSide(context["side"])
    lines = LineReader(local_mirror(services, view), view)(side, context["path"])
    start, end = int(context["start_line"]), int(context["end_line"])
    if lines is None or start < 1 or end < start or end > len(lines):
        raise ChatError("those lines are not in the file")
    end = min(end, start + MAX_QUOTED_LINES - 1)
    numbered = "\n".join(f"{n:>6} | {lines[n - 1]}" for n in range(start, end + 1))
    version = "head" if side is DiffSide.RIGHT else "base"
    return f"About `{context['path']}:{start}-{end}` ({version}):\n```\n{numbered}\n```\n\n"


def ask(
    session: Session,
    services: Services,
    pr_id: int,
    question: str,
    *,
    context: dict[str, Any] | None = None,
    new_conversation: bool = False,
) -> Conversation:
    """Store a question and queue the job that answers it."""
    if not question.strip():
        raise ChatError("the question is empty")
    snapshot = review_snapshot(session, pr_id)
    if snapshot is None:
        raise ChatError("analyse the PR before asking about it")
    conversation = None if new_conversation else latest_conversation(session, pr_id)
    # A conversation reads one version of the code; new commits start a new one.
    if conversation is None or conversation.snapshot_id != snapshot.id:
        conversation = Conversation(pr_id=pr_id, snapshot_id=snapshot.id)
        session.add(conversation)
        session.flush()
    elif chat_job_active(session, conversation.id):
        raise ChatError("wait for the current answer before asking again")

    text = question.strip()
    if context is not None:
        text = _quote(services, session, conversation.snapshot_id, context) + text
        # Kept apart so the panel shows what was typed, not the quoted code in front of it.
        context = {**context, "question": mask_secrets(question.strip())}
    conversation.error = None
    session.add(
        ChatMessage(
            conversation_id=conversation.id,
            role="user",
            content=[{"type": "text", "text": mask_secrets(text)}],
            context=context,
        )
    )
    session.add(Job(type=CHAT_JOB, payload={"conversation_id": conversation.id}))
    session.flush()
    return conversation


def _history(session: Session, conversation_id: int) -> list[dict[str, Any]]:
    rows = session.scalars(
        select(ChatMessage)
        .where(ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.id)
    )
    return [{"role": row.role, "content": row.content} for row in rows]


def _set_error(services: Services, conversation_id: int, message: str) -> None:
    with session_scope(services.sessions) as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is not None:
            conversation.error = message
    services.events.bump()


def answer(services: Services, conversation_id: int) -> None:
    with session_scope(services.sessions) as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            raise PipelineError(f"conversation {conversation_id} not found")
        view = load_snapshot_view(session, conversation.snapshot_id)
        # Linked PRs and the service map: what else this chat may read, and how to describe it.
        scope = chat_scope(session, services, view.pr_id)
    # Byte-identical to the review's context pack, so it is read from the prompt cache. The
    # related-changes text goes in the second block, which is small and not cached.
    pack = context_pack_for(services, view)
    system = [
        SystemBlock(SHARED_PREAMBLE + "\n" + pack.text, cache=True),
        SystemBlock(CHAT + ("\n" + scope.text if scope.text else "")),
    ]
    tools = ChatTools(
        local_mirror(services, view), view.head_sha, view.merge_base_sha, others=scope.others
    )
    model = services.model("specialist", view.repo_id)
    if services.llm.uses_claude_code():
        _answer_through_claude_code(services, conversation_id, system, tools, model)
        return

    for round_number in range(MAX_TOOL_ROUNDS):
        with session_scope(services.sessions) as session:
            history = _history(session, conversation_id)
        request = ToolTurnRequest(
            purpose="chat",
            model=model,
            system=system,
            messages=history,
            tools=TOOL_DEFINITIONS,
            max_tokens=16000,
            effort="medium",
            # The last round must answer with what it has.
            allow_tools=round_number < MAX_TOOL_ROUNDS - 1,
        )
        try:
            result = services.llm.complete_tools(request)
        except LlmError as exc:
            _set_error(services, conversation_id, str(exc))
            return

        if result.content:
            with session_scope(services.sessions) as session:
                session.add(
                    ChatMessage(
                        conversation_id=conversation_id,
                        role="assistant",
                        content=result.content,
                        cost_usd=result.cost_usd,
                    )
                )
            services.events.bump()
        if result.refused:
            category = f" ({result.refusal_category})" if result.refusal_category else ""
            _set_error(services, conversation_id, f"The model declined to answer{category}.")
            return
        if result.stop_reason == "max_tokens":
            _set_error(
                services, conversation_id, "The answer was cut off. Ask a narrower question."
            )
            return
        calls = [b for b in result.content if b.get("type") == "tool_use"]
        if result.stop_reason != "tool_use" or not calls:
            return

        results: list[dict[str, Any]] = []
        activity: list[str] = []
        for call in calls:
            outcome = tools.run(str(call.get("name")), dict(call.get("input") or {}))
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call["id"],
                    "content": outcome.text,
                    "is_error": outcome.is_error,
                }
            )
            activity.append(outcome.summary)
        # All results go back in one message, as the API expects for parallel tool calls.
        with session_scope(services.sessions) as session:
            session.add(
                ChatMessage(
                    conversation_id=conversation_id,
                    role="user",
                    content=results,
                    context={"activity": activity},
                )
            )
        services.events.bump()
    _set_error(
        services,
        conversation_id,
        f"Stopped after {MAX_TOOL_ROUNDS} rounds of reading code without an answer. "
        "Ask a narrower question.",
    )


def transcript_prompt(history: list[dict[str, Any]]) -> str:
    """The conversation as one prompt, for Claude Code, which takes a single message.

    Earlier questions and answers are given as text; earlier tool calls are left out (their
    results were for answers already given). The last user message is the question to answer.
    """

    def text_of(content: Any) -> str:  # noqa: ANN401 - stored message content
        if isinstance(content, str):
            return content
        return "\n".join(
            str(block.get("text", ""))
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ).strip()

    turns = [(m["role"], text_of(m["content"])) for m in history]
    turns = [(role, text) for role, text in turns if text]
    if not turns:
        return ""
    *earlier, (_role, question) = turns
    if not earlier:
        return question
    lines = ["Earlier in this conversation:"]
    for role, text in earlier:
        lines += ["", "Reviewer:" if role == "user" else "You answered:", text]
    lines += ["", "The reviewer's question now:", question]
    return "\n".join(lines)


def _answer_through_claude_code(
    services: Services,
    conversation_id: int,
    system: list[SystemBlock],
    tools: ChatTools,
    model: str,
) -> None:
    """One Claude Code run answers the question, reading code through the app's tools.

    Its tool calls are stored as the API would have produced them (tool_use, then the results
    with the activity log), followed by the answer, so the panel and later turns read the same.
    """
    with services.sessions() as session:
        prompt = transcript_prompt(_history(session, conversation_id))
    task = ToolTask(
        purpose="chat",
        model=model,
        system=system,
        prompt=prompt,
        tools=TOOL_DEFINITIONS,
        max_turns=MAX_TOOL_ROUNDS,
        effort="medium",
        # The next question may come minutes later and starts with the same system prompt.
        long_cache=True,
    )
    try:
        result = services.llm.run_tool_task(task, tools.run)
    except LlmError as exc:
        _set_error(services, conversation_id, str(exc))
        return
    if not result.text.strip():
        _set_error(services, conversation_id, "Claude Code gave no answer. Ask again.")
        return
    with session_scope(services.sessions) as session:
        if result.calls:
            ids = [f"toolu_cc_{secrets.token_hex(8)}" for _ in result.calls]
            session.add(
                ChatMessage(
                    conversation_id=conversation_id,
                    role="assistant",
                    content=[
                        {"type": "tool_use", "id": call_id, "name": call.name, "input": call.input}
                        for call_id, call in zip(ids, result.calls, strict=True)
                    ],
                )
            )
            session.add(
                ChatMessage(
                    conversation_id=conversation_id,
                    role="user",
                    content=[
                        {
                            "type": "tool_result",
                            "tool_use_id": call_id,
                            "content": call.text,
                            "is_error": call.is_error,
                        }
                        for call_id, call in zip(ids, result.calls, strict=True)
                    ],
                    context={"activity": [call.summary for call in result.calls]},
                )
            )
        session.add(
            ChatMessage(
                conversation_id=conversation_id,
                role="assistant",
                content=[{"type": "text", "text": result.text}],
                cost_usd=result.cost_usd,
            )
        )
    services.events.bump()
