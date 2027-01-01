"""W1 Bounded Research Planner & Stopping Criteria Engine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from nexus.gateway.errors import GatewayError
from nexus.gateway.service import InferenceGateway
from nexus.schemas.core import GatewayRequest, PlanSpec, SubtaskProposal


@dataclass(frozen=True)
class StoppingState:
    """Inputs evaluated deterministically to decide whether to stop replanning."""

    all_subquestions_supported: bool
    marginal_new_claims: int
    tokens_spent: int
    token_budget: int
    replan_count: int
    max_replan: int


def should_stop_replanning(state: StoppingState) -> tuple[bool, str]:
    """Return (stop, reason) using deterministic budget and novelty rules."""
    if state.all_subquestions_supported:
        return True, "ALL_SUBQUESTIONS_SUPPORTED"
    if state.marginal_new_claims < 2:
        return True, "LOW_MARGINAL_NOVELTY"
    if state.token_budget > 0 and state.tokens_spent >= int(0.90 * state.token_budget):
        return True, "TOKEN_BUDGET_NEAR_CAP"
    if state.replan_count >= state.max_replan:
        return True, "MAX_REPLAN_REACHED"
    return False, "CONTINUE"


def fallback_plan_template(run_id: UUID, query_text: str) -> PlanSpec:
    """Deterministic fallback plan when planner model is unavailable or fails twice."""
    return PlanSpec(
        run_id=run_id,
        subtasks=[
            SubtaskProposal(
                task_key="harvest_memory",
                task_class="E1_HARVEST",
                objective=f"Search existing memory for: {query_text}",
                dag_depth=0,
            ),
            SubtaskProposal(
                task_key="harvest_arxiv",
                task_class="E1_HARVEST",
                objective=f"Query arXiv recent papers for: {query_text}",
                dag_depth=0,
            ),
            SubtaskProposal(
                task_key="harvest_github",
                task_class="E1_HARVEST",
                objective=f"Check GitHub releases related to: {query_text}",
                dag_depth=0,
            ),
            SubtaskProposal(
                task_key="harvest_hn",
                task_class="E1_HARVEST",
                objective=f"Check HN discussions related to: {query_text}",
                dag_depth=0,
            ),
        ],
    )


async def run_w1_planner(
    gateway: InferenceGateway | None,
    tenant_id: UUID,
    run_id: UUID,
    query_text: str,
) -> tuple[PlanSpec, dict[str, Any]]:
    """Generate a bounded PlanSpec via gateway, falling back to fixed template on failure."""
    if gateway is None:
        return fallback_plan_template(run_id, query_text), {"used_fallback": True}

    prompt = (
        f"Create a bounded research plan (1-8 subtasks, dag_depth <= 3) for:\n{query_text}\n"
        f"Return JSON matching PlanSpec with run_id='{run_id}'."
    )
    req = GatewayRequest(
        tenant_id=tenant_id,
        run_id=run_id,
        task_class="plan",
        priority_lane="P0_INTERACTIVE",
        prompt=prompt,
        system_prompt="You are a bounded research planner. Return JSON only.",
        est_tokens=max(256, len(prompt) // 4),
    )

    for _attempt in range(2):
        try:
            resp = await gateway.invoke(req, response_model=PlanSpec)
            spec = PlanSpec.model_validate(resp.parsed_json)
            return spec, {"used_fallback": False, "provider_key": resp.provider_key}
        except GatewayError:
            continue

    return fallback_plan_template(run_id, query_text), {"used_fallback": True}
