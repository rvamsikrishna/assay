"""The spending cap for one analysis, and the estimate shown before a large one.

PLAN.md section 4, "Cost control on large PRs": each analysis has a cap (default $3), checked
before every model call. Once it is reached, the remaining work is skipped and recorded as not
checked, so the verdict says so instead of looking clean. Calls already under way finish, so a
run can end a little above the cap.

Before a large analysis starts its model calls, the app estimates the cost; above a threshold
the run waits for the user to choose: everything, only security and correctness, or nothing.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import func, select

from assay.db.engine import session_scope
from assay.db.models import AnalysisRun, LlmCall
from assay.llm.pricing import cost_usd
from assay.services import Services

# Rough sizes of the parts of a request that are not the shared pack, from live runs.
_AGENT_PROMPT_TOKENS = 1_500
# A review call's answer, thinking included, grows with what it reads: about 1.5k tokens on
# 20k-token packs, 6.5k on an 80k one (live runs). A share of the pack, within bounds.
_AGENT_OUTPUT_SHARE = 0.08
_AGENT_OUTPUT_MIN = 1_000
_AGENT_OUTPUT_MAX = 8_000
_EXPLAIN_OUTPUT_TOKENS = 700
_DIAGRAM_OUTPUT_TOKENS = 3000
_VERIFY_INPUT_TOKENS = 2_000
_VERIFY_OUTPUT_TOKENS = 400
_VERIFY_TURNS = 2
_SMALL_INPUT_TOKENS = 6_000
_SMALL_OUTPUT_TOKENS = 3_000
_RELOCATE_INPUT_TOKENS = 4_000
_RELOCATE_OUTPUT_TOKENS = 200
# The plan (review.effort), and the findings listed again in a second round.
_PLAN_INPUT_TOKENS = 400
_PLAN_OUTPUT_TOKENS = 1_500
_ROUND_TWO_INPUT_TOKENS = 1_000
# Measured on real packs (numbered diff lines tokenise densely): 2.2 to 2.3.
_CHARS_PER_TOKEN = 2.3
# A tool-using check's pack holds one file's diff and code (pipeline.verify).
_NARROW_PACK_TOKENS = 12_000
_BATCH_OUTPUT_TOKENS = 3_000
_ADVICE_OUTPUT_TOKENS = 600

OVER_CAP = "the spending cap for this analysis was reached"


def spent(services: Services, run_id: int) -> float:
    with services.sessions() as session:
        total = session.scalar(
            select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0)).where(LlmCall.run_id == run_id)
        )
    return float(total or 0.0)


def cap_of(services: Services, run_id: int) -> float | None:
    with services.sessions() as session:
        run = session.get(AnalysisRun, run_id)
        cap = (run.config or {}).get("cost_cap") if run is not None else None
    return float(cap) if cap is not None else None


def over_cap(services: Services, run_id: int) -> bool:
    """True once this run has spent its cap; then no further model call should start."""
    cap = cap_of(services, run_id)
    if cap is None or spent(services, run_id) < cap:
        return False
    with session_scope(services.sessions) as session:
        run = session.get(AnalysisRun, run_id)
        if run is not None and not run.config.get("cap_reached"):
            run.config = {**run.config, "cap_reached": True}
    return True


@dataclass(frozen=True)
class Estimate:
    usd: float
    pack_tokens: int
    agents: int
    verifications: int
    # The review effort's extra calls: a plan, and second rounds for this many agents.
    plan: bool = False
    second_rounds: int = 0
    # A large PR reviewed in groups (pipeline.grouping): how many, and whether the small model
    # may be asked to group the files.
    groups: int = 1
    grouping: bool = False

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def estimate(  # noqa: PLR0913 - every part of an analysis that costs
    pack_chars: int,
    agents: int,
    *,
    specialist_model: str,
    verifier_model: str,
    small_model: str,
    max_verifications: int,
    max_relocations: int = 0,
    plan: bool = False,
    second_rounds: int = 0,
    group_chars: list[int] | None = None,
    grouping_call: bool = False,
    review_models: list[str] | None = None,
    advisor_model: str = "",
) -> Estimate:
    """An upper-end guess: every agent that could run does, and each yields one finding.

    `review_models` is the model of each review call, those asked on their own first (a
    model of its own, or the combined call's); by default every call is on the specialist
    model. Each model caches the pack once: its first call writes it, the others read it.
    `plan` and `second_rounds` are the review effort's extra calls (review.effort); second
    rounds are on the models of the first calls. `group_chars` are the packs of a large PR
    reviewed in groups (pipeline.grouping): every agent, plan and later round runs once per
    group, on that group's pack; `grouping_call` is the small model's grouping.
    """
    models = review_models or [specialist_model] * agents
    pack = int(pack_chars / _CHARS_PER_TOKEN)
    reviewed = [int(chars / _CHARS_PER_TOKEN) for chars in group_chars or [pack_chars]]
    total = sum(
        _review_cost(models, specialist_model, tokens, plan=plan, second_rounds=second_rounds)
        for tokens in reviewed
    )
    # The explanation and the diagram read the specialist model's cached pack.
    for output in (_EXPLAIN_OUTPUT_TOKENS, _DIAGRAM_OUTPUT_TOKENS):
        total += cost_usd(
            specialist_model, input_tokens=600, output_tokens=output, cache_read=pack, cache_write=0
        )
    total += _verification_cost(
        min(len(models), max_verifications), pack, specialist_model, verifier_model, advisor_model
    )
    # Triage, merging and screening on the small model, and anchor recovery for findings whose
    # quote was not found.
    small_calls = 3 + (1 if grouping_call else 0)
    total += small_calls * cost_usd(
        small_model,
        input_tokens=_SMALL_INPUT_TOKENS,
        output_tokens=_SMALL_OUTPUT_TOKENS,
        cache_read=0,
        cache_write=0,
    )
    total += min(len(models), max_relocations) * cost_usd(
        small_model,
        input_tokens=_RELOCATE_INPUT_TOKENS,
        output_tokens=_RELOCATE_OUTPUT_TOKENS,
        cache_read=0,
        cache_write=0,
    )
    return Estimate(
        round(total, 2),
        sum(reviewed),
        len(models),
        min(len(models), max_verifications),
        plan,
        second_rounds,
        groups=len(reviewed),
        grouping=grouping_call,
    )


def _review_cost(
    models: list[str], plan_model: str, pack: int, *, plan: bool, second_rounds: int
) -> float:
    """The plan, the review calls and their later rounds on one pack: each model writes the
    pack once and reads it after."""
    total = 0.0
    answer = int(min(_AGENT_OUTPUT_MAX, max(_AGENT_OUTPUT_MIN, pack * _AGENT_OUTPUT_SHARE)))
    cached: set[str] = set()
    if plan:
        total += cost_usd(
            plan_model,
            input_tokens=_PLAN_INPUT_TOKENS,
            output_tokens=_PLAN_OUTPUT_TOKENS,
            cache_read=0,
            cache_write=pack,
        )
        cached.add(plan_model)
    for model in models:
        writes = model not in cached
        cached.add(model)
        total += cost_usd(
            model,
            input_tokens=_AGENT_PROMPT_TOKENS,
            output_tokens=answer,
            cache_read=0 if writes else pack,
            cache_write=pack if writes else 0,
        )
    for index in range(second_rounds):
        total += cost_usd(
            models[min(index, len(models) - 1)] if models else plan_model,
            input_tokens=_AGENT_PROMPT_TOKENS + _ROUND_TWO_INPUT_TOKENS,
            output_tokens=answer,
            cache_read=pack,
            cache_write=0,
        )
    return total


def _verification_cost(
    checks: int, pack: int, specialist_model: str, verifier_model: str, advisor_model: str
) -> float:
    """Tool-using checks, each on a pack of its finding's file (pipeline.verify), one turn
    writing it and the next reading it; medium findings checked together on the specialist
    model's cached pack; and an advisor's reading of each check's conversation, uncached."""
    narrow = min(pack, _NARROW_PACK_TOKENS)
    total = 0.0
    for _check in range(checks):
        for turn in range(_VERIFY_TURNS):
            total += cost_usd(
                verifier_model,
                input_tokens=_VERIFY_INPUT_TOKENS,
                output_tokens=_VERIFY_OUTPUT_TOKENS,
                cache_read=narrow if turn else 0,
                cache_write=0 if turn else narrow,
            )
        if advisor_model:
            total += cost_usd(
                advisor_model,
                input_tokens=narrow + _VERIFY_INPUT_TOKENS * _VERIFY_TURNS,
                output_tokens=_ADVICE_OUTPUT_TOKENS,
                cache_read=0,
                cache_write=0,
            )
    total += cost_usd(
        specialist_model,
        input_tokens=_VERIFY_INPUT_TOKENS,
        output_tokens=_BATCH_OUTPUT_TOKENS,
        cache_read=pack,
        cache_write=0,
    )
    return total
