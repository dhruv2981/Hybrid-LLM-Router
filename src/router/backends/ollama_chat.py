from __future__ import annotations

import json
from typing import Any, AsyncIterator

import httpx


class OllamaBackend:
    def __init__(self, *, base_url: str, timeout: float) -> None:
        self._base = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self._base,
            timeout=httpx.Timeout(timeout),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def chat(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        stream: bool,
        temperature: float | None = None,
        num_predict: int | None = None,
    ) -> dict[str, Any] | AsyncIterator[dict[str, Any]]:
        body: dict[str, Any] = {"model": model, "messages": messages, "stream": stream}
        opts: dict[str, Any] = {}
        if temperature is not None:
            opts["temperature"] = float(temperature)
        if num_predict is not None:
            opts["num_predict"] = int(num_predict)
        if opts:
            body["options"] = opts

        if not stream:
            r = await self._client.post("/api/chat", json=body)
            r.raise_for_status()
            return r.json()

        async def gen() -> AsyncIterator[dict[str, Any]]:
            async with self._client.stream("POST", "/api/chat", json=body) as r:
                r.raise_for_status()
                async for raw in r.aiter_lines():
                    if not raw:
                        continue
                    try:
                        yield json.loads(raw)
                    except json.JSONDecodeError:
                        continue

        return gen()


def ollama_response_to_openai(
    *,
    ollama_json: dict[str, Any],
    model: str,
    completion_id: str,
) -> dict[str, Any]:
    msg = ollama_json.get("message") or {}
    content = msg.get("content") or ""
    thinking = msg.get("thinking")
    pt = ollama_json.get("prompt_eval_count")
    ct = ollama_json.get("eval_count")
    prompt_tokens = int(pt) if pt is not None else 0
    completion_tokens = int(ct) if ct is not None else 0
    return {
        "id": completion_id,
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": (
                    {"role": "assistant", "content": content, "reasoning": thinking}
                    if isinstance(thinking, str) and thinking
                    else {"role": "assistant", "content": content}
                ),
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }
