from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any, AsyncIterator

import httpx

from router.backends.ollama_chat import OllamaBackend, ollama_response_to_openai
from router.backends.openrouter import OpenRouterBackend
from router.classifier import (
    Complexity,
    classify_with_openrouter,
    combine_complexity,
    extract_last_user_text,
    heuristic_tier_shift,
)
from router.config import Settings
from router.db.repository import Database
from router import metrics as prom


def _period_keys() -> tuple[str, str]:
    today = date.today().isoformat()
    y, m, _ = today.split("-", 2)
    return f"day:{today}", f"month:{y}-{m}"


def _estimate_cost_usd(settings: Settings, pricing_tier: str, pt: int, ct: int) -> float:
    pin = settings.price_for_tier(pricing_tier, input_tokens=True)
    pout = settings.price_for_tier(pricing_tier, input_tokens=False)
    return (pt * pin + ct * pout) / 1_000_000.0


def _approx_tokens_from_messages(messages: list[dict[str, Any]]) -> tuple[int, int]:
    total_chars = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            total_chars += len(c)
        elif isinstance(c, list):
            for p in c:
                if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str):
                    total_chars += len(p["text"])
    est = max(1, total_chars // 4)
    return est, 0


async def budget_forces_local(settings: Settings, db: Database) -> bool:
    day_key, month_key = _period_keys()
    if settings.router_daily_budget_usd > 0:
        spent = await db.get_budget_spent(day_key)
        if spent >= settings.router_daily_budget_usd:
            return True
    if settings.router_monthly_budget_usd > 0:
        spent = await db.get_budget_spent(month_key)
        if spent >= settings.router_monthly_budget_usd:
            return True
    return False


def _openrouter_model_for_complexity(settings: Settings, c: Complexity) -> str:
    if c == "simple":
        return settings.openrouter_model_simple
    if c == "medium":
        return settings.openrouter_model_medium
    return settings.openrouter_model_complex


@dataclass
class RoutePlan:
    complexity: Complexity
    chosen_backend: str  # "openrouter" | "ollama"
    model_id: str
    pricing_tier: str  # simple|medium|complex|local
    budget_blocked: bool
    classifier_fallback: bool
    classifier_latency_s: float


async def plan_route(
    *,
    settings: Settings,
    db: Database,
    openrouter: OpenRouterBackend,
    messages: list[dict[str, Any]],
    conversation_id: str,
) -> RoutePlan:
    user_text = extract_last_user_text(messages)
    recent = await db.recent_complexity_labels(conversation_id, limit=5)
    shift = heuristic_tier_shift(user_text, recent)

    if not settings.openrouter_api_key.strip():
        o_label: Complexity = "medium"
        fallback = True
        cls_latency = 0.0
    else:
        o_label, fallback, cls_latency = await classify_with_openrouter(
            backend=openrouter,
            model=settings.openrouter_classifier_model,
            user_text=user_text or "(empty)",
            request_timeout=settings.openrouter_classifier_timeout,
        )
    complexity = combine_complexity(o_label, shift)

    blocked = await budget_forces_local(settings, db)
    if blocked:
        return RoutePlan(
            complexity=complexity,
            chosen_backend="ollama",
            model_id=settings.ollama_local_chat_model,
            pricing_tier="local",
            budget_blocked=True,
            classifier_fallback=fallback,
            classifier_latency_s=cls_latency,
        )

    mid = _openrouter_model_for_complexity(settings, complexity)
    return RoutePlan(
        complexity=complexity,
        chosen_backend="openrouter",
        model_id=mid,
        pricing_tier=complexity,
        budget_blocked=False,
        classifier_fallback=fallback,
        classifier_latency_s=cls_latency,
    )


def _router_metadata(plan: RoutePlan) -> dict[str, Any]:
    return {
        "chosen_backend": plan.chosen_backend,
        "model": plan.model_id,
        "complexity": plan.complexity,
        "pricing_tier": plan.pricing_tier,
        "budget_blocked": plan.budget_blocked,
        "classifier_fallback": plan.classifier_fallback,
        "classifier_latency_ms": round(plan.classifier_latency_s * 1000, 2),
    }


def _router_headers(plan: RoutePlan) -> dict[str, str]:
    return {
        "X-Router-Backend": plan.chosen_backend,
        "X-Router-Model": plan.model_id,
        "X-Router-Complexity": plan.complexity,
        "X-Router-Tier": plan.pricing_tier,
        "X-Router-Budget-Blocked": "1" if plan.budget_blocked else "0",
        "X-Router-Classifier-Fallback": "1" if plan.classifier_fallback else "0",
        "X-Router-Classifier-Latency-Ms": str(round(plan.classifier_latency_s * 1000, 2)),
    }


def _norm_messages(messages: list[dict[str, Any]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for m in messages:
        role = str(m.get("role", "user"))
        c = m.get("content")
        if isinstance(c, str):
            out.append({"role": role, "content": c})
        else:
            out.append({"role": role, "content": str(c)})
    return out


class RouterService:
    def __init__(
        self,
        *,
        settings: Settings,
        db: Database,
        openrouter: OpenRouterBackend,
        ollama: OllamaBackend,
    ) -> None:
        self._settings = settings
        self._db = db
        self._openrouter = openrouter
        self._ollama = ollama

    async def chat_completion(
        self,
        *,
        messages: list[dict[str, Any]],
        stream: bool,
        temperature: float | None,
        conversation_id: str,
        reasoning: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | AsyncIterator[bytes], dict[str, str], dict[str, Any]]:
        """Returns (body_or_async_iter_bytes, headers, router_metadata) for non-stream body is dict."""
        t0 = time.perf_counter()
        plan = await plan_route(
            settings=self._settings,
            db=self._db,
            openrouter=self._openrouter,
            messages=messages,
            conversation_id=conversation_id,
        )
        t_classify = time.perf_counter() - t0
        prom.ROUTER_LATENCY.labels(stage="classify").observe(t_classify)

        meta = _router_metadata(plan)
        hdrs = _router_headers(plan)

        msgs = _norm_messages(messages)

        if plan.chosen_backend == "openrouter":
            if not self._settings.openrouter_api_key:
                raise httpx.HTTPError("OPENROUTER_API_KEY is not set")
            if stream:
                gen = await self._openrouter.chat_completion(
                    model=plan.model_id,
                    messages=msgs,
                    stream=True,
                    temperature=temperature,
                    reasoning=reasoning,
                )
                assert not isinstance(gen, dict)
                return (
                    self._stream_openrouter(
                        upstream=gen,
                        plan=plan,
                        conversation_id=conversation_id,
                        messages=messages,
                        t_upstream_start=time.perf_counter(),
                        t_total_start=t0,
                    ),
                    hdrs,
                    meta,
                )

            t_up = time.perf_counter()
            raw = await self._openrouter.chat_completion(
                model=plan.model_id,
                messages=msgs,
                stream=False,
                temperature=temperature,
                reasoning=reasoning,
            )
            assert isinstance(raw, dict)
            prom.ROUTER_LATENCY.labels(stage="upstream").observe(time.perf_counter() - t_up)
            prom.ROUTER_LATENCY.labels(stage="total").observe(time.perf_counter() - t0)

            body = dict(raw)
            body["router_metadata"] = meta
            await self._finalize_success(
                plan=plan,
                conversation_id=conversation_id,
                messages=messages,
                openai_body=body,
                t_total_start=t0,
            )
            return body, hdrs, meta

        # ollama
        if stream:
            gen = await self._ollama.chat(
                model=plan.model_id,
                messages=msgs,
                stream=True,
                temperature=temperature,
            )
            assert not isinstance(gen, dict)
            return (
                self._stream_ollama(
                    upstream=gen,
                    plan=plan,
                    conversation_id=conversation_id,
                    messages=messages,
                    t_total_start=t0,
                ),
                hdrs,
                meta,
            )

        t_up = time.perf_counter()
        raw = await self._ollama.chat(
            model=plan.model_id,
            messages=msgs,
            stream=False,
            temperature=temperature,
        )
        assert isinstance(raw, dict)
        prom.ROUTER_LATENCY.labels(stage="upstream").observe(time.perf_counter() - t_up)
        prom.ROUTER_LATENCY.labels(stage="total").observe(time.perf_counter() - t0)

        cid = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        body = ollama_response_to_openai(ollama_json=raw, model=plan.model_id, completion_id=cid)
        body["router_metadata"] = meta
        await self._finalize_success(
            plan=plan,
            conversation_id=conversation_id,
            messages=messages,
            openai_body=body,
            t_total_start=t0,
        )
        return body, hdrs, meta

    async def _finalize_success(
        self,
        *,
        plan: RoutePlan,
        conversation_id: str,
        messages: list[dict[str, Any]],
        openai_body: dict[str, Any],
        t_total_start: float,
    ) -> None:
        usage = openai_body.get("usage") or {}
        pt = int(usage.get("prompt_tokens") or 0)
        ct = int(usage.get("completion_tokens") or 0)
        if pt == 0 and ct == 0:
            pt, ct = _approx_tokens_from_messages(messages)
            choice0 = (openai_body.get("choices") or [{}])[0]
            msg = choice0.get("message") or {}
            content = msg.get("content") or ""
            if isinstance(content, str):
                ct = max(ct, max(1, len(content) // 4))

        cost = _estimate_cost_usd(self._settings, plan.pricing_tier, pt, ct)
        latency_ms = (time.perf_counter() - t_total_start) * 1000.0

        assistant = ""
        choices = openai_body.get("choices") or []
        if choices:
            assistant = str((choices[0].get("message") or {}).get("content") or "")

        await self._db.insert_routing_event(
            conversation_id=conversation_id,
            complexity=plan.complexity,
            chosen_backend=plan.chosen_backend,
            model_id=plan.model_id,
            prompt_tokens=pt,
            completion_tokens=ct,
            estimated_cost_usd=cost,
            latency_ms=latency_ms,
            budget_blocked=plan.budget_blocked,
            classifier_fallback=plan.classifier_fallback,
            error=None,
        )
        if assistant:
            await self._db.insert_message(
                conversation_id=conversation_id,
                role="assistant",
                content=assistant,
            )

        day_key, month_key = _period_keys()
        await self._db.add_budget_spent(day_key, cost)
        await self._db.add_budget_spent(month_key, cost)

        prom.ROUTER_REQUESTS.labels(
            backend=plan.chosen_backend,
            tier=plan.pricing_tier,
            complexity=plan.complexity,
        ).inc()
        prom.ROUTER_ESTIMATED_COST_USD.inc(cost)
        prom.ROUTER_BUDGET_SPENT_USD.labels(period="day").set(await self._db.get_budget_spent(day_key))
        prom.ROUTER_BUDGET_SPENT_USD.labels(period="month").set(await self._db.get_budget_spent(month_key))
        total_requests = await self._db.total_routing_events()
        total_cost = await self._db.total_estimated_cost_usd()
        prom.ROUTER_REQUESTS_PERSISTENT_TOTAL.set(total_requests)
        prom.ROUTER_ESTIMATED_COST_USD_PERSISTENT_TOTAL.set(total_cost)

    async def _finalize_stream_success(
        self,
        *,
        plan: RoutePlan,
        conversation_id: str,
        messages: list[dict[str, Any]],
        full_text: str,
        usage_pt: int,
        usage_ct: int,
        t_total_start: float,
    ) -> None:
        pt, ct = usage_pt, usage_ct
        if pt == 0 and ct == 0:
            pt, ct = _approx_tokens_from_messages(messages)
            ct = max(ct, max(1, len(full_text) // 4))

        cost = _estimate_cost_usd(self._settings, plan.pricing_tier, pt, ct)
        latency_ms = (time.perf_counter() - t_total_start) * 1000.0

        await self._db.insert_routing_event(
            conversation_id=conversation_id,
            complexity=plan.complexity,
            chosen_backend=plan.chosen_backend,
            model_id=plan.model_id,
            prompt_tokens=pt,
            completion_tokens=ct,
            estimated_cost_usd=cost,
            latency_ms=latency_ms,
            budget_blocked=plan.budget_blocked,
            classifier_fallback=plan.classifier_fallback,
            error=None,
        )
        if full_text:
            await self._db.insert_message(
                conversation_id=conversation_id,
                role="assistant",
                content=full_text,
            )

        day_key, month_key = _period_keys()
        await self._db.add_budget_spent(day_key, cost)
        await self._db.add_budget_spent(month_key, cost)

        prom.ROUTER_REQUESTS.labels(
            backend=plan.chosen_backend,
            tier=plan.pricing_tier,
            complexity=plan.complexity,
        ).inc()
        prom.ROUTER_ESTIMATED_COST_USD.inc(cost)
        prom.ROUTER_BUDGET_SPENT_USD.labels(period="day").set(await self._db.get_budget_spent(day_key))
        prom.ROUTER_BUDGET_SPENT_USD.labels(period="month").set(await self._db.get_budget_spent(month_key))
        total_requests = await self._db.total_routing_events()
        total_cost = await self._db.total_estimated_cost_usd()
        prom.ROUTER_REQUESTS_PERSISTENT_TOTAL.set(total_requests)
        prom.ROUTER_ESTIMATED_COST_USD_PERSISTENT_TOTAL.set(total_cost)

    async def _stream_openrouter(
        self,
        *,
        upstream: AsyncIterator[dict[str, Any]],
        plan: RoutePlan,
        conversation_id: str,
        messages: list[dict[str, Any]],
        t_upstream_start: float,
        t_total_start: float,
    ) -> AsyncIterator[bytes]:
        usage_pt = 0
        usage_ct = 0
        full_text = ""
        try:
            async for chunk in upstream:
                if "usage" in chunk and chunk["usage"]:
                    u = chunk["usage"]
                    usage_pt = int(u.get("prompt_tokens") or 0)
                    usage_ct = int(u.get("completion_tokens") or 0)
                choices = chunk.get("choices") or []
                if choices:
                    delta = choices[0].get("delta") or {}
                    piece = delta.get("content")
                    if isinstance(piece, str) and piece:
                        full_text += piece
                yield f"data: {json.dumps(chunk)}\n\n".encode()
            prom.ROUTER_LATENCY.labels(stage="upstream").observe(time.perf_counter() - t_upstream_start)
            prom.ROUTER_LATENCY.labels(stage="total").observe(time.perf_counter() - t_total_start)
            yield b"data: [DONE]\n\n"
            await self._finalize_stream_success(
                plan=plan,
                conversation_id=conversation_id,
                messages=messages,
                full_text=full_text,
                usage_pt=usage_pt,
                usage_ct=usage_ct,
                t_total_start=t_total_start,
            )
        except Exception:
            prom.ROUTER_ERRORS.labels(stage="upstream").inc()
            raise

    async def _stream_ollama(
        self,
        *,
        upstream: AsyncIterator[dict[str, Any]],
        plan: RoutePlan,
        conversation_id: str,
        messages: list[dict[str, Any]],
        t_total_start: float,
    ) -> AsyncIterator[bytes]:
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created = int(time.time())
        full_text = ""
        usage_pt = 0
        usage_ct = 0
        t_upstream_start = time.perf_counter()
        try:
            async for obj in upstream:
                if not isinstance(obj, dict):
                    continue
                msg = obj.get("message") or {}
                think = msg.get("thinking")
                if isinstance(think, str) and think:
                    tchunk = {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": plan.model_id,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"reasoning_content": think},
                                "finish_reason": None,
                            }
                        ],
                    }
                    yield f"data: {json.dumps(tchunk)}\n\n".encode()
                piece = msg.get("content") or ""
                if isinstance(piece, str) and piece:
                    full_text += piece
                    chunk = {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": plan.model_id,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": piece},
                                "finish_reason": None,
                            }
                        ],
                    }
                    yield f"data: {json.dumps(chunk)}\n\n".encode()
                if obj.get("done"):
                    pe = obj.get("prompt_eval_count")
                    ec = obj.get("eval_count")
                    if pe is not None:
                        usage_pt = int(pe)
                    if ec is not None:
                        usage_ct = int(ec)
                    final = {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": plan.model_id,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": usage_pt,
                            "completion_tokens": usage_ct,
                            "total_tokens": usage_pt + usage_ct,
                        },
                    }
                    yield f"data: {json.dumps(final)}\n\n".encode()

            prom.ROUTER_LATENCY.labels(stage="upstream").observe(time.perf_counter() - t_upstream_start)
            prom.ROUTER_LATENCY.labels(stage="total").observe(time.perf_counter() - t_total_start)
            yield b"data: [DONE]\n\n"
            await self._finalize_stream_success(
                plan=plan,
                conversation_id=conversation_id,
                messages=messages,
                full_text=full_text,
                usage_pt=usage_pt,
                usage_ct=usage_ct,
                t_total_start=t_total_start,
            )
        except Exception:
            prom.ROUTER_ERRORS.labels(stage="upstream").inc()
            raise
