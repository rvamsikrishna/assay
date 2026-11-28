"""One question the model answers in JSON after reading code with the app's tools.

The verifier's loop (pipeline.verify.ask_verifier) for any schema: through the API, a
conversation of tool turns; through Claude Code, one task that reads code over the local tool
server. Outbound text is masked by the gateway and tool output by the tools.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Final

from assay.chat.tools import TOOL_DEFINITIONS
from assay.llm.gateway import LlmError, SystemBlock, ToolTask, ToolTurnRequest
from assay.pipeline.verify import RunTool, final_text
from assay.services import Services

MAX_ROUNDS: Final = 6


@dataclass(frozen=True)
class Answer:
    data: dict[str, Any] | None
    error: str | None
    cost_usd: float


@dataclass(frozen=True)
class Question:
    purpose: str
    model: str
    system: list[SystemBlock]
    brief: str
    schema: dict[str, Any]
    effort: str | None = None
    max_rounds: int = MAX_ROUNDS


def ask_with_tools(services: Services, question: Question, run_tool: RunTool) -> Answer:
    if services.llm.uses_claude_code():
        return _through_claude_code(services, question, run_tool)
    return _through_api(services, question, run_tool)


def _through_claude_code(services: Services, question: Question, run_tool: RunTool) -> Answer:
    task = ToolTask(
        purpose=question.purpose,
        model=question.model,
        system=question.system,
        prompt=question.brief,
        tools=TOOL_DEFINITIONS,
        max_turns=question.max_rounds,
        schema=question.schema,
        effort=question.effort,
    )
    try:
        result = services.llm.run_tool_task(task, run_tool)
    except LlmError as exc:
        return Answer(None, str(exc), 0.0)
    return Answer(result.data, None if result.data else "no answer", result.cost_usd)


def _through_api(services: Services, question: Question, run_tool: RunTool) -> Answer:
    messages: list[dict[str, Any]] = [{"role": "user", "content": question.brief}]
    cost = 0.0
    for round_number in range(question.max_rounds):
        request = ToolTurnRequest(
            purpose=question.purpose,
            model=question.model,
            system=question.system,
            messages=messages,
            tools=TOOL_DEFINITIONS,
            max_tokens=16000,
            effort=question.effort,
            # The last round must answer with what it has read.
            allow_tools=round_number < question.max_rounds - 1,
            schema=question.schema,
        )
        try:
            result = services.llm.complete_tools(request)
        except LlmError as exc:
            return Answer(None, str(exc), cost)
        cost += result.cost_usd
        problem = (
            "the model declined"
            if result.refused
            else "the answer was cut off"
            if result.stop_reason == "max_tokens"
            else None
        )
        if problem is not None:
            return Answer(None, problem, cost)
        messages.append({"role": "assistant", "content": result.content})
        calls = [b for b in result.content if b.get("type") == "tool_use"]
        if result.stop_reason == "tool_use" and calls:
            messages.append({"role": "user", "content": [_result(c, run_tool) for c in calls]})
            continue
        return Answer(_json(final_text(result.content)), None, cost)
    return Answer(None, f"no answer after {question.max_rounds} rounds", cost)  # pragma: no cover


def _json(text: str) -> dict[str, Any] | None:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _result(call: dict[str, Any], run_tool: RunTool) -> dict[str, Any]:
    ran = run_tool(str(call.get("name")), dict(call.get("input") or {}))
    return {
        "type": "tool_result",
        "tool_use_id": call["id"],
        "content": ran.text,
        "is_error": ran.is_error,
    }
