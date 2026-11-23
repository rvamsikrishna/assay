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
_AGENT_OUTPUT_TOKENS = 2_000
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
_CHARS_PER_TOKEN = 3.5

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
) -> Estimate:
    """An upper-end guess: every agent that could run does, and each yields one finding.

    `plan` and `second_rounds` are the review effort's extra calls (review.effort).
    `group_chars` are the packs of a large PR reviewed in groups (pipeline.grouping): every
    agent, plan and later round runs once per group, on that group's pack; `grouping_call` is
    the small model's grouping.
    """
    pack = int(pack_chars / _CHARS_PER_TOKEN)
    reviewed = [int(chars / _CHARS_PER_TOKEN) for chars in group_chars or [pack_chars]]
    total = sum(
        _review_cost(specialist_model, tokens, agents, plan=plan, second_rounds=second_rounds)
        for tokens in reviewed
    )
    total += cost_usd(
        specialist_model,
        input_tokens=300,
        output_tokens=_EXPLAIN_OUTPUT_TOKENS,
        cache_read=pack,
        cache_write=0,
    )
    total += cost_usd(
        specialist_model,
        input_tokens=600,
        output_tokens=_DIAGRAM_OUTPUT_TOKENS,
        cache_read=pack,
        cache_write=0,
    )
    verifications = min(agents, max_verifications)
    for index in range(verifications * _VERIFY_TURNS):
        total += cost_usd(
            verifier_model,
            input_tokens=_VERIFY_INPUT_TOKENS,
            output_tokens=_VERIFY_OUTPUT_TOKENS,
            cache_read=pack if index else 0,
            cache_write=0 if index else pack,
        )
    total += cost_usd(
        small_model,
        input_tokens=_SMALL_INPUT_TOKENS,
        output_tokens=_SMALL_OUTPUT_TOKENS,
        cache_read=0,
        cache_write=0,
    )
    # Each finding that could not be anchored may cost one small call to recover its anchor.
    total += min(agents, max_relocations) * cost_usd(
        small_model,
        input_tokens=_RELOCATE_INPUT_TOKENS,
        output_tokens=_RELOCATE_OUTPUT_TOKENS,
        cache_read=0,
        cache_write=0,
    )
    if grouping_call:
        total += cost_usd(
            small_model,
            input_tokens=_SMALL_INPUT_TOKENS,
            output_tokens=_SMALL_OUTPUT_TOKENS,
            cache_read=0,
            cache_write=0,
        )
    return Estimate(
        round(total, 2),
        sum(reviewed),
        agents,
        verifications,
        plan,
        second_rounds,
        groups=len(reviewed),
        grouping=grouping_call,
    )


def _review_cost(model: str, pack: int, agents: int, *, plan: bool, second_rounds: int) -> float:
    """The plan, the agents and their later rounds on one pack."""
    total = 0.0
    if plan:
        # The plan goes first and writes the pack's cache entry the agents then read.
        total += cost_usd(
            model,
            input_tokens=_PLAN_INPUT_TOKENS,
            output_tokens=_PLAN_OUTPUT_TOKENS,
            cache_read=0,
            cache_write=pack,
        )
    for index in range(agents):
        writes = index == 0 and not plan
        total += cost_usd(
            model,
            input_tokens=_AGENT_PROMPT_TOKENS,
            output_tokens=_AGENT_OUTPUT_TOKENS,
            cache_read=0 if writes else pack,
            cache_write=pack if writes else 0,
        )
    total += second_rounds * cost_usd(
        model,
        input_tokens=_AGENT_PROMPT_TOKENS + _ROUND_TWO_INPUT_TOKENS,
        output_tokens=_AGENT_OUTPUT_TOKENS,
        cache_read=pack,
        cache_write=0,
    )
    return total
