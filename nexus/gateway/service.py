"""Central Inference Gateway implementing the 9-step deterministic pipeline."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from typing import Any, TypeVar
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, ValidationError

from nexus.config import ModelsConfig, ProviderConfig
from nexus.db.session import tenant_transaction
from nexus.gateway.adapters.base import ProviderAdapter, ProviderRawResponse
from nexus.gateway.errors import (
    AuthRevokedError,
    BudgetExhaustedError,
    CircuitOpenError,
    QuotaDeferredError,
    RateLimitError,
    SchemaValidationError,
    TransientProviderError,
)
from nexus.gateway.quota import (
    reconcile_quota,
    record_provider_outcome,
    reserve_quota,
    transition_expired_open_circuits,
)
from nexus.schemas.core import GatewayRequest, GatewayResponse

Pool = AsyncConnectionPool[AsyncConnection[Any]]
TModel = TypeVar("TModel", bound=BaseModel)

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def deterministic_json_repair(raw_text: str) -> Any:
    """Strip markdown fences, isolate JSON block, remove trailing commas, and parse."""
    text = raw_text.strip()
    fence_match = _FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Isolate outermost JSON object or array.
    start_obj = text.find("{")
    start_arr = text.find("[")
    if start_obj == -1 and start_arr == -1:
        raise ValueError("No JSON object or array found in model response.")
    if start_obj != -1 and (start_arr == -1 or start_obj < start_arr):
        end = text.rfind("}")
        candidate = text[start_obj : end + 1] if end > start_obj else text[start_obj:]
    else:
        end = text.rfind("]")
        candidate = text[start_arr : end + 1] if end > start_arr else text[start_arr:]

    cleaned = _TRAILING_COMMA_RE.sub(r"\1", candidate)
    return json.loads(cleaned)


def _canonical_cache_key(request: GatewayRequest, candidate_keys: list[str]) -> str:
    payload = {
        "tenant_id": str(request.tenant_id),
        "task_class": request.task_class,
        "sensitivity": request.sensitivity,
        "exclude_model_family": request.exclude_model_family,
        "system_prompt": request.system_prompt,
        "prompt": request.prompt,
        "response_schema": request.response_schema,
        "media_url": request.media_url,
        "candidates": candidate_keys,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class InferenceGateway:
    """Sole sanctioned entry point for all LLM inference calls in NEXUS."""

    def __init__(
        self,
        pool: Pool,
        models_cfg: ModelsConfig,
        adapters: dict[str, ProviderAdapter],
        *,
        cache_ttl_sec: int = 86400,
        singleflight_poll_sec: float = 0.2,
        singleflight_timeout_sec: float = 30.0,
    ) -> None:
        self._pool = pool
        self._models_cfg = models_cfg
        self._adapters = adapters
        self._cache_ttl_sec = cache_ttl_sec
        self._singleflight_poll_sec = singleflight_poll_sec
        self._singleflight_timeout_sec = singleflight_timeout_sec

    def _select_candidates(
        self,
        request: GatewayRequest,
        *,
        preferred_provider: str | None = None,
    ) -> list[tuple[str, ProviderConfig]]:
        route = list(self._models_cfg.routing.get(request.task_class, []))
        if not route:
            route = list(self._models_cfg.providers.keys())
        if preferred_provider and preferred_provider in self._models_cfg.providers:
            route = [preferred_provider] + [k for k in route if k != preferred_provider]

        selected: list[tuple[str, ProviderConfig]] = []
        for key in route:
            cfg = self._models_cfg.providers.get(key)
            if cfg is None or key not in self._adapters:
                continue
            # Step 1: Sensitivity guard (private strictly requires 'private' capability).
            if request.sensitivity.upper() == "PRIVATE" and "private" not in cfg.capabilities:
                continue
            # Step 5: Cross-family audit exclusion.
            if request.exclude_model_family and cfg.family == request.exclude_model_family:
                continue
            selected.append((key, cfg))
        return selected

    async def _log_ledger(
        self,
        request: GatewayRequest,
        *,
        provider_key: str,
        model_family: str,
        prompt_tokens: int,
        completion_tokens: int,
        media_sec: int,
        latency_ms: int,
        outcome: str,
        cache_hit: bool = False,
        is_retry: bool = False,
    ) -> None:
        async with tenant_transaction(self._pool, request.tenant_id) as conn:
            await conn.execute(
                """
                INSERT INTO inference_ledger (
                    tenant_id, run_id, task_id, provider_key, model_family,
                    priority_lane, is_retry, prompt_tokens, completion_tok,
                    media_sec, latency_ms, outcome, cache_hit
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    request.tenant_id,
                    request.run_id,
                    request.task_id,
                    provider_key,
                    model_family,
                    request.priority_lane,
                    is_retry,
                    prompt_tokens,
                    completion_tokens,
                    media_sec,
                    latency_ms,
                    outcome,
                    cache_hit,
                ),
            )

    async def _check_run_budget(self, request: GatewayRequest) -> None:
        if request.run_id is None:
            return
        async with tenant_transaction(self._pool, request.tenant_id) as conn:
            cur = await conn.execute(
                "SELECT tokens_spent, token_budget FROM research_runs WHERE id = %s",
                (request.run_id,),
            )
            row = await cur.fetchone()
            if row is None:
                return
            spent, budget = int(row[0]), int(row[1])
            if budget > 0 and spent + request.est_tokens > budget:
                raise BudgetExhaustedError(
                    f"Run {request.run_id} token budget exceeded "
                    f"({spent} + {request.est_tokens} > {budget})."
                )

    async def _charge_run_tokens(self, request: GatewayRequest, tokens: int) -> None:
        if request.run_id is None or tokens <= 0:
            return
        async with tenant_transaction(self._pool, request.tenant_id) as conn:
            await conn.execute(
                """
                UPDATE research_runs
                SET tokens_spent = tokens_spent + %s, updated_at = clock_timestamp()
                WHERE id = %s
                """,
                (tokens, request.run_id),
            )

    async def _try_cache_or_claim_inflight(
        self,
        tenant_id: UUID,
        cache_key: str,
        default_provider_key: str,
        default_family: str,
    ) -> tuple[str, dict[str, Any] | None]:
        """Returns ('HIT', json) | ('LEADER', None) | ('FOLLOWER', None)."""
        async with tenant_transaction(self._pool, tenant_id) as conn:
            cur = await conn.execute(
                """
                SELECT status, response_json
                FROM inference_cache
                WHERE tenant_id = %s AND cache_key = %s
                  AND (expires_at IS NULL OR expires_at > clock_timestamp())
                """,
                (tenant_id, cache_key),
            )
            row = await cur.fetchone()
            if row is not None and str(row[0]) == "READY" and row[1] is not None:
                return "HIT", dict(row[1])

            # Delete expired row before attempting single-flight insert.
            await conn.execute(
                """
                DELETE FROM inference_cache
                WHERE tenant_id = %s AND cache_key = %s
                  AND expires_at IS NOT NULL AND expires_at <= clock_timestamp()
                """,
                (tenant_id, cache_key),
            )

            icur = await conn.execute(
                """
                INSERT INTO inference_cache (
                    tenant_id, cache_key, provider_key, model_family, status, expires_at
                ) VALUES (%s, %s, %s, %s, 'INFLIGHT', clock_timestamp() + INTERVAL '90 seconds')
                ON CONFLICT (tenant_id, cache_key) DO NOTHING
                RETURNING id
                """,
                (tenant_id, cache_key, default_provider_key, default_family),
            )
            if await icur.fetchone() is not None:
                return "LEADER", None
            return "FOLLOWER", None

    async def _poll_inflight_cache(
        self,
        tenant_id: UUID,
        cache_key: str,
    ) -> dict[str, Any] | None:
        elapsed = 0.0
        while elapsed < self._singleflight_timeout_sec:
            await asyncio.sleep(self._singleflight_poll_sec)
            elapsed += self._singleflight_poll_sec
            async with tenant_transaction(self._pool, tenant_id) as conn:
                cur = await conn.execute(
                    """
                    SELECT status, response_json
                    FROM inference_cache
                    WHERE tenant_id = %s AND cache_key = %s
                    """,
                    (tenant_id, cache_key),
                )
                row = await cur.fetchone()
                if row is None:
                    return None
                if str(row[0]) == "READY" and row[1] is not None:
                    return dict(row[1])
        return None

    async def _delete_inflight(self, tenant_id: UUID, cache_key: str) -> None:
        async with tenant_transaction(self._pool, tenant_id) as conn:
            await conn.execute(
                "DELETE FROM inference_cache "
                "WHERE tenant_id = %s AND cache_key = %s AND status = 'INFLIGHT'",
                (tenant_id, cache_key),
            )

    async def _mark_cache_ready(
        self,
        tenant_id: UUID,
        cache_key: str,
        provider_key: str,
        model_family: str,
        response_dict: dict[str, Any],
        tokens_used: int,
    ) -> None:
        async with tenant_transaction(self._pool, tenant_id) as conn:
            await conn.execute(
                """
                INSERT INTO inference_cache (
                    tenant_id, cache_key, provider_key, model_family,
                    status, response_json, tokens_used, expires_at
                ) VALUES (
                    %s, %s, %s, %s, 'READY', %s::jsonb, %s,
                    clock_timestamp() + make_interval(secs => %s)
                )
                ON CONFLICT (tenant_id, cache_key) DO UPDATE SET
                    provider_key = EXCLUDED.provider_key,
                    model_family = EXCLUDED.model_family,
                    status = 'READY',
                    response_json = EXCLUDED.response_json,
                    tokens_used = EXCLUDED.tokens_used,
                    expires_at = EXCLUDED.expires_at,
                    updated_at = clock_timestamp()
                """,
                (
                    tenant_id,
                    cache_key,
                    provider_key,
                    model_family,
                    json.dumps(response_dict),
                    tokens_used,
                    float(self._cache_ttl_sec),
                ),
            )

    async def _reserve_and_call(
        self,
        request: GatewayRequest,
        candidates: list[tuple[str, ProviderConfig]],
        *,
        prompt: str,
        is_retry: bool,
    ) -> ProviderRawResponse:
        await transition_expired_open_circuits(self._pool)
        min_retry_after: float | None = None
        last_reason = "NO_CANDIDATES"
        last_error: Exception | None = None

        for provider_key, cfg in candidates:
            # Phase 1: short micro-txn quota reservation; lock released before HTTP.
            res = await reserve_quota(
                self._pool,
                provider_key,
                request.priority_lane,
                request.est_tokens,
                est_media_sec=request.est_media_sec,
                is_retry=is_retry,
            )
            if not res.granted:
                last_reason = res.reason
                if min_retry_after is None or res.retry_after_sec < min_retry_after:
                    min_retry_after = res.retry_after_sec
                continue

            adapter = self._adapters[provider_key]
            try:
                raw = await adapter.invoke(
                    provider_key=provider_key,
                    model_family=cfg.family,
                    model_slug=cfg.model,
                    prompt=prompt,
                    system_prompt=request.system_prompt,
                    response_schema=request.response_schema,
                    media_url=request.media_url,
                    max_output_tokens=request.max_output_tokens,
                )
            except AuthRevokedError as exc:
                await reconcile_quota(self._pool, provider_key, request.est_tokens, 0)
                await record_provider_outcome(
                    self._pool, provider_key, ok=False, status_code=exc.status_code
                )
                last_error = exc
                continue
            except RateLimitError as exc:
                await reconcile_quota(
                    self._pool,
                    provider_key,
                    request.est_tokens,
                    0,
                    cooldown_sec=exc.retry_after_sec,
                )
                await record_provider_outcome(
                    self._pool,
                    provider_key,
                    ok=False,
                    status_code=429,
                    is_rate_limit=True,
                    cooldown_sec=exc.retry_after_sec,
                )
                if min_retry_after is None or exc.retry_after_sec < min_retry_after:
                    min_retry_after = exc.retry_after_sec
                last_reason = "RATE_LIMITED"
                last_error = exc
                continue
            except TransientProviderError as exc:
                await reconcile_quota(self._pool, provider_key, request.est_tokens, 0)
                await record_provider_outcome(
                    self._pool, provider_key, ok=False, status_code=exc.status_code or 500
                )
                last_reason = "PROVIDER_ERROR"
                last_error = exc
                continue

            actual_tokens = raw.prompt_tokens + raw.completion_tokens
            # Phase 2: reconcile tokens and release concurrency slot.
            await reconcile_quota(self._pool, provider_key, request.est_tokens, actual_tokens)
            await record_provider_outcome(self._pool, provider_key, ok=True)
            return raw

        if min_retry_after is not None:
            raise QuotaDeferredError(min_retry_after, last_reason)
        if last_error is not None:
            raise CircuitOpenError(f"All candidate providers failed: {last_error}") from last_error
        raise CircuitOpenError(f"No available candidate provider ({last_reason}).")

    def _validate_with_model(
        self,
        raw_content: str,
        response_model: type[TModel],
    ) -> tuple[TModel, dict[str, Any]]:
        parsed = deterministic_json_repair(raw_content)
        validated = response_model.model_validate(parsed)
        return validated, validated.model_dump(mode="json")

    async def invoke(
        self,
        request: GatewayRequest,
        *,
        response_model: type[BaseModel] | None = None,
        preferred_provider: str | None = None,
    ) -> GatewayResponse:
        """Execute the 9-step Central Inference Gateway pipeline."""
        # Step 1 & 5: Sensitivity + capability + cross-family candidate filtering.
        candidates = self._select_candidates(request, preferred_provider=preferred_provider)
        if not candidates:
            if request.sensitivity.upper() == "PRIVATE":
                raise CircuitOpenError("No private-capable provider available; failing closed.")
            raise CircuitOpenError(f"No candidate provider for task_class '{request.task_class}'.")

        cache_key = _canonical_cache_key(request, [k for k, _ in candidates])
        first_key, first_cfg = candidates[0]

        # Step 2 & 3: Cache lookup + single-flight coalescing.
        state, cached_dict = await self._try_cache_or_claim_inflight(
            request.tenant_id, cache_key, first_key, first_cfg.family
        )
        if state == "HIT" and cached_dict is not None:
            await self._log_ledger(
                request,
                provider_key=str(cached_dict["provider_key"]),
                model_family=str(cached_dict["model_family"]),
                prompt_tokens=0,
                completion_tokens=0,
                media_sec=0,
                latency_ms=0,
                outcome="CACHE_HIT",
                cache_hit=True,
            )
            return GatewayResponse(
                provider_key=str(cached_dict["provider_key"]),
                model_family=str(cached_dict["model_family"]),
                model_slug=str(cached_dict["model_slug"]),
                content=str(cached_dict["content"]),
                parsed_json=cached_dict.get("parsed_json"),
                prompt_tokens=0,
                completion_tokens=0,
                media_sec=0,
                latency_ms=0,
                cache_hit=True,
            )

        if state == "FOLLOWER":
            polled = await self._poll_inflight_cache(request.tenant_id, cache_key)
            if polled is not None:
                await self._log_ledger(
                    request,
                    provider_key=str(polled["provider_key"]),
                    model_family=str(polled["model_family"]),
                    prompt_tokens=0,
                    completion_tokens=0,
                    media_sec=0,
                    latency_ms=0,
                    outcome="CACHE_HIT",
                    cache_hit=True,
                )
                return GatewayResponse(
                    provider_key=str(polled["provider_key"]),
                    model_family=str(polled["model_family"]),
                    model_slug=str(polled["model_slug"]),
                    content=str(polled["content"]),
                    parsed_json=polled.get("parsed_json"),
                    prompt_tokens=0,
                    completion_tokens=0,
                    media_sec=0,
                    latency_ms=0,
                    cache_hit=True,
                )
            # Leader failed or timed out; re-claim leadership.
            state, cached_dict = await self._try_cache_or_claim_inflight(
                request.tenant_id, cache_key, first_key, first_cfg.family
            )
            if state == "HIT" and cached_dict is not None:
                return GatewayResponse(**{**cached_dict, "cache_hit": True})

        try:
            # Step 4: Run token budget check.
            await self._check_run_budget(request)

            # Steps 6 & 7: Phase-1 reserve + external adapter call.
            raw = await self._reserve_and_call(
                request, candidates, prompt=request.prompt, is_retry=request.is_retry
            )
            total_prompt = raw.prompt_tokens
            total_comp = raw.completion_tokens
            total_latency = raw.latency_ms
            parsed_json: dict[str, Any] | None = None

            # Step 8: Layer 2 Truth Firewall (deterministic repair + max 1 budgeted retry).
            if response_model is not None:
                try:
                    _, parsed_json = self._validate_with_model(raw.content, response_model)
                except (ValueError, json.JSONDecodeError, ValidationError) as first_err:
                    repair_prompt = (
                        f"Your previous JSON response failed schema validation.\n"
                        f"Errors:\n{first_err}\n\n"
                        f"Original output:\n{raw.content}\n\n"
                        "Return ONLY valid JSON matching the required schema."
                    )
                    try:
                        repair_raw = await self._reserve_and_call(
                            request, candidates, prompt=repair_prompt, is_retry=True
                        )
                    except (QuotaDeferredError, CircuitOpenError) as exc:
                        raise SchemaValidationError(
                            f"Schema validation failed and repair unavailable: {first_err}"
                        ) from exc
                    total_prompt += repair_raw.prompt_tokens
                    total_comp += repair_raw.completion_tokens
                    total_latency += repair_raw.latency_ms
                    raw = repair_raw
                    try:
                        _, parsed_json = self._validate_with_model(raw.content, response_model)
                    except (ValueError, json.JSONDecodeError, ValidationError) as second_err:
                        await self._charge_run_tokens(request, total_prompt + total_comp)
                        await self._log_ledger(
                            request,
                            provider_key=raw.provider_key,
                            model_family=raw.model_family,
                            prompt_tokens=total_prompt,
                            completion_tokens=total_comp,
                            media_sec=raw.media_sec,
                            latency_ms=total_latency,
                            outcome="SCHEMA_INVALID",
                            is_retry=True,
                        )
                        raise SchemaValidationError(
                            f"Output failed schema validation after repair: {second_err}"
                        ) from second_err

            # Step 9: Charge run budget, log ledger, persist READY cache.
            total_tokens = total_prompt + total_comp
            await self._charge_run_tokens(request, total_tokens)
            await self._log_ledger(
                request,
                provider_key=raw.provider_key,
                model_family=raw.model_family,
                prompt_tokens=total_prompt,
                completion_tokens=total_comp,
                media_sec=raw.media_sec,
                latency_ms=total_latency,
                outcome="OK",
                is_retry=request.is_retry,
            )

            gw_response = GatewayResponse(
                provider_key=raw.provider_key,
                model_family=raw.model_family,
                model_slug=raw.model_slug,
                content=raw.content,
                parsed_json=parsed_json,
                prompt_tokens=total_prompt,
                completion_tokens=total_comp,
                media_sec=raw.media_sec,
                latency_ms=total_latency,
                cache_hit=False,
            )
            await self._mark_cache_ready(
                request.tenant_id,
                cache_key,
                raw.provider_key,
                raw.model_family,
                gw_response.model_dump(mode="json"),
                total_tokens,
            )
            return gw_response
        except Exception:
            await self._delete_inflight(request.tenant_id, cache_key)
            raise
