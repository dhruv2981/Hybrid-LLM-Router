from __future__ import annotations

import json
import re
from typing import Any, AsyncIterator

import httpx

_SSE_DATA = re.compile(r"^data:\s*(.*)\s*$")


def _parse_sse_data_line(line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line or line.startswith(":"):
        return None
    m = _SSE_DATA.match(line)
    if not m:
        return None
    payload = m.group(1)
    if payload == "[DONE]":
        return {"__done__": True}
    try:
        return json.loads(payload)
    except json.JSONDecodeError:
        return None


class OpenRouterBackend:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        timeout: float,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self._base,
            timeout=httpx.Timeout(timeout),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def chat_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        stream: bool,
        temperature: float | None = None,
        reasoning: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        request_timeout: float | None = None,
    ) -> dict[str, Any] | AsyncIterator[dict[str, Any]]:
        body: dict[str, Any] = {"model": model, "messages": messages, "stream": stream}
        if temperature is not None:
            body["temperature"] = temperature
        if reasoning is not None:
            body["reasoning"] = reasoning
        if max_tokens is not None:
            body["max_tokens"] = int(max_tokens)

        timeout_kw: dict[str, Any] = {}
        if request_timeout is not None:
            timeout_kw["timeout"] = httpx.Timeout(request_timeout)

        if not stream:
            r = await self._client.post("/chat/completions", json=body, **timeout_kw)
            r.raise_for_status()
            return r.json()

        async def gen() -> AsyncIterator[dict[str, Any]]:
            async with self._client.stream("POST", "/chat/completions", json=body, **timeout_kw) as r:
                r.raise_for_status()
                async for line in r.aiter_lines():
                    chunk = _parse_sse_data_line(line)
                    if chunk is None:
                        continue
                    if chunk.get("__done__"):
                        break
                    yield chunk

        return gen()
