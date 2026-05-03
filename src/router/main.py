from __future__ import annotations

import inspect
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Any, AsyncIterator

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict

from router.backends.ollama_chat import OllamaBackend
from router.backends.openrouter import OpenRouterBackend
from router.classifier import extract_last_user_text
from router.config import Settings, get_settings
from router.db.repository import Database
from router import metrics as prom
from router.metrics import metrics_response
from router.router_logic import RouterService


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str | None = None
    messages: list[dict[str, Any]]
    stream: bool = False
    temperature: float | None = None
    # OpenRouter-style reasoning controls (effort / max_tokens); forwarded only to OpenRouter.
    reasoning: dict[str, Any] | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    db = Database(settings.router_database_path)
    await db.init_schema()
    ollama_timeout = settings.ollama_chat_timeout
    openrouter = OpenRouterBackend(
        api_key=settings.openrouter_api_key,
        base_url=settings.openrouter_base_url,
        timeout=settings.openrouter_timeout,
    )
    ollama = OllamaBackend(base_url=settings.ollama_base_url, timeout=ollama_timeout)
    app.state.settings = settings
    app.state.db = db
    app.state.router = RouterService(
        settings=settings,
        db=db,
        openrouter=openrouter,
        ollama=ollama,
    )
    total_requests = await db.total_routing_events()
    total_cost = await db.total_estimated_cost_usd()
    prom.ROUTER_REQUESTS_PERSISTENT_TOTAL.set(total_requests)
    prom.ROUTER_ESTIMATED_COST_USD_PERSISTENT_TOTAL.set(total_cost)
    yield
    await openrouter.aclose()
    await ollama.aclose()


app = FastAPI(title="Hybrid LLM Router", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/metrics")
async def metrics() -> Response:
    body, content_type = metrics_response()
    return Response(content=body, media_type=content_type)


@app.get("/v1/models")
async def list_models(request: Request) -> dict[str, Any]:
    s: Settings = request.app.state.settings
    return {
        "object": "list",
        "data": [
            {"id": "router/auto", "object": "model", "owned_by": "hybrid-router"},
            {"id": s.openrouter_model_simple, "object": "model", "owned_by": "openrouter"},
            {"id": s.openrouter_model_medium, "object": "model", "owned_by": "openrouter"},
            {"id": s.openrouter_model_complex, "object": "model", "owned_by": "openrouter"},
            {"id": s.openrouter_classifier_model, "object": "model", "owned_by": "openrouter-classifier"},
            {"id": s.ollama_local_chat_model, "object": "model", "owned_by": "ollama"},
        ],
    }


@app.post("/v1/chat/completions")
async def chat_completions(
    request: Request,
    body: ChatCompletionRequest,
    x_conversation_id: Annotated[str | None, Header(alias="X-Conversation-Id")] = None,
) -> Response:
    router: RouterService = request.app.state.router
    db: Database = request.app.state.db

    conversation_id = x_conversation_id or str(uuid.uuid4())
    await db.ensure_conversation(conversation_id)

    user_text = extract_last_user_text(body.messages)
    if user_text.strip():
        await db.insert_message(
            conversation_id=conversation_id,
            role="user",
            content=user_text,
        )

    try:
        result, hdrs, _meta = await router.chat_completion(
            messages=body.messages,
            stream=body.stream,
            temperature=body.temperature,
            conversation_id=conversation_id,
            reasoning=body.reasoning,
        )
    except Exception as exc:
        prom.ROUTER_ERRORS.labels(stage="router").inc()
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if inspect.isasyncgen(result):
        async def gen() -> AsyncIterator[bytes]:
            async for chunk in result:  # type: ignore[misc]
                yield chunk

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={
                **hdrs,
                "X-Conversation-Id": conversation_id,
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
            },
        )

    assert isinstance(result, dict)
    return JSONResponse(content=result, headers={**hdrs, "X-Conversation-Id": conversation_id})


def create_app() -> FastAPI:
    return app
