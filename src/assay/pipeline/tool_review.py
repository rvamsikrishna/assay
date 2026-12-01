"""Reviewers that read code with tools (docs/research-2026-12-01-review-cost.md, phase 3).

A reviewer asked about one group of a large PR sees only that group's diff, so a problem that
spans groups or PRs (a guard in one place, the routes that rely on it in another, the client in
another repository) is out of its sight. Here it gets the read-only code tools the verifier and
the chat use (chat.tools): read and search the PR's head or base, and the other PRs of the same
feature. It may use them for a bounded number of rounds, then answers in the reviewer's schema.

The research behind it: review agents that can read the repository find more cross-file
problems and raise precision (OpenCodeReview, CodeSage, Cursor Bugbot, Greptile), provided the
agent starts from the diff and has few, capped tools and a turn limit, so its cost stays bounded.

Through Claude Code the whole task is one run with the app's tools served over MCP; through the
API it is a conversation of turns, the last of which must answer. Tool output is masked by the
tools themselves, as for the verifier.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from assay.chat.tools import TOOL_DEFINITIONS, ChatTools, ToolOutcome
from assay.groups import chat_scope
from assay.llm.gateway import LlmError, LlmRequest, ToolTask, ToolTurnRequest
from assay.llm.json_repair import repair_object
from assay.llm.tool_server import RunTool
from assay.pipeline.common import SnapshotView, local_mirror
from assay.pipeline.progress import add_activity
from assay.review.prompts import REVIEW_TOOLS_NOTE
from assay.services import Services


@dataclass(frozen=True)
class ToolReview:
    """A tool-using reviewer's answer, with the fields a plain reviewer call's result has."""

    data: dict[str, Any] | None
    refused: bool
    stop_reason: str | None
    call_id: int | None
    cost_usd: float
    refusal_category: str | None = None
    repaired: str | None = None
    tool_calls: int = 0


def tools_note(services: Services, view: SnapshotView, turns: int) -> str:
    """What the reviewer is told about its tools, and the other PRs it can read."""
    with services.sessions() as session:
        scope = chat_scope(session, services, view.pr_id)
    others = ("\n" + scope.text) if scope.text else ""
    return REVIEW_TOOLS_NOTE.format(turns=turns) + others


def _runner(services: Services, view: SnapshotView, agent_run_id: int | None) -> RunTool:
    """Fresh tools over the PR's head and base and the feature's other PRs, each call logged
    on the reviewer's row."""
    with services.sessions() as session:
        scope = chat_scope(session, services, view.pr_id)
    tools = ChatTools(
        local_mirror(services, view), view.head_sha, view.merge_base_sha, others=scope.others
    )

    def run(name: str, tool_input: dict[str, Any]) -> ToolOutcome:
        outcome = tools.run(name, tool_input)
        if agent_run_id is not None:
            add_activity(services, agent_run_id, outcome.summary)
        return outcome

    return run


def review_with_tools(
    services: Services, request: LlmRequest, view: SnapshotView, turns: int
) -> ToolReview:
    """The reviewer's request, answered with up to `turns` rounds of tool calls."""
    prompt = request.user + "\n\n" + tools_note(services, view, turns)
    run_tool = _runner(services, view, request.agent_run_id)
    if services.llm.uses_claude_code():
        return _through_claude_code(services, request, prompt, run_tool, turns)
    return _through_api(services, request, prompt, run_tool, turns)


def _through_claude_code(
    services: Services, request: LlmRequest, prompt: str, run_tool: RunTool, turns: int
) -> ToolReview:
    task = ToolTask(
        purpose=request.purpose,
        model=request.model,
        system=request.system,
        prompt=prompt,
        tools=TOOL_DEFINITIONS,
        # Claude Code counts each of the model's messages as a turn, a round of several
        # reads among them: twice the rounds the prompt allows leaves room to answer.
        max_turns=turns * 2,
        schema=request.schema,
        effort=request.effort,
        run_id=request.run_id,
        agent_run_id=request.agent_run_id,
        on_stream_start=request.on_stream_start,
    )
    result = services.llm.run_tool_task(task, run_tool)
    data, note = result.data, None
    if data is None:
        repaired = repair_object(result.text)
        if repaired is None:
            raise LlmError(f"{request.purpose}: Claude Code gave no structured answer")
        data, note = repaired.value, repaired.note
    return ToolReview(
        data,
        False,
        None,
        result.call_id,
        result.cost_usd,
        repaired=note,
        tool_calls=len(result.calls),
    )


def _through_api(
    services: Services, request: LlmRequest, prompt: str, run_tool: RunTool, turns: int
) -> ToolReview:
    messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    cost = 0.0
    calls = 0
    for turn in range(turns):
        result = services.llm.complete_tools(
            ToolTurnRequest(
                purpose=request.purpose,
                model=request.model,
                system=request.system,
                messages=messages,
                tools=TOOL_DEFINITIONS,
                max_tokens=request.max_tokens,
                effort=request.effort,
                # The last turn must answer with what has been read.
                allow_tools=turn < turns - 1,
                run_id=request.run_id,
                schema=request.schema,
                on_stream_start=request.on_stream_start if turn == 0 else None,
                agent_run_id=request.agent_run_id,
            )
        )
        cost += result.cost_usd
        if result.refused:
            return ToolReview(
                None,
                True,
                result.stop_reason,
                result.call_id,
                cost,
                refusal_category=result.refusal_category,
                tool_calls=calls,
            )
        messages.append({"role": "assistant", "content": result.content})
        uses = [b for b in result.content if b.get("type") == "tool_use"]
        if result.stop_reason == "tool_use" and uses:
            outputs: list[dict[str, Any]] = []
            for use in uses:
                ran = run_tool(str(use.get("name")), dict(use.get("input") or {}))
                calls += 1
                outputs.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": use["id"],
                        "content": ran.text,
                        "is_error": ran.is_error,
                    }
                )
            messages.append({"role": "user", "content": outputs})
            continue
        text = "".join(str(b.get("text", "")) for b in result.content if b.get("type") == "text")
        return _parsed(text, result.stop_reason, result.call_id, cost, calls)
    raise LlmError(f"{request.purpose}: no answer after {turns} turns")  # pragma: no cover


def _parsed(
    text: str, stop_reason: str | None, call_id: int | None, cost: float, calls: int
) -> ToolReview:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        repaired = repair_object(text)
        if repaired is None:
            raise LlmError("the reviewer's answer was not JSON") from None
        return ToolReview(
            repaired.value,
            False,
            stop_reason,
            call_id,
            cost,
            repaired=repaired.note,
            tool_calls=calls,
        )
    if not isinstance(data, dict):
        raise LlmError("the reviewer's answer was not a JSON object")
    return ToolReview(data, False, stop_reason, call_id, cost, tool_calls=calls)
