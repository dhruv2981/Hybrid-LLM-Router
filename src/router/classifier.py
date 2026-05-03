from __future__ import annotations

import json
import re
import time
from typing import Any, Literal

import httpx

from router.backends.openrouter import OpenRouterBackend

Complexity = Literal["simple", "medium", "complex"]

_ORDER: list[Complexity] = ["simple", "medium", "complex"]

_COMPLEX_KEYWORDS = (
    "prove",
    "formal",
    "theorem",
    "security audit",
    "entire codebase",
    "refactor entire",
    "architecture",
    "distributed system",
    "correctness",
    "cryptograph",
    "vulnerability",
    "exploit",
    "math proof",
)

_SIMPLE_KEYWORDS = (
    "hello",
    "hi ",
    "thanks",
    "thank you",
    "one word",
    "single sentence",
    "emoji",
)


def extract_last_user_text(messages: list[dict[str, Any]]) -> str:
    for m in reversed(messages):
        if m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str):
                return c
            if isinstance(c, list):
                parts: list[str] = []
                for p in c:
                    if isinstance(p, dict) and p.get("type") == "text":
                        t = p.get("text")
                        if isinstance(t, str):
                            parts.append(t)
                return "\n".join(parts)
    return ""


def heuristic_tier_shift(text: str, recent_labels: list[str]) -> int:
    """Return integer delta on tier index (clamped later)."""
    t = text.lower()
    delta = 0
    if any(k in t for k in _COMPLEX_KEYWORDS):
        delta += 2
    elif any(k in t for k in _SIMPLE_KEYWORDS) and len(text) < 200:
        delta -= 1

    n = len(text)
    if n > 8000:
        delta += 2
    elif n > 2500:
        delta += 1

    if recent_labels.count("complex") >= 2:
        delta += 1
    return delta


def _clamp_tier(idx: int) -> Complexity:
    idx = max(0, min(len(_ORDER) - 1, idx))
    return _ORDER[idx]


def combine_complexity(base_label: Complexity, shift: int) -> Complexity:
    base = _ORDER.index(base_label)
    return _clamp_tier(base + shift)


_JSON_OBJ = re.compile(r"\{[^{}]*\"complexity\"[^{}]*\}", re.IGNORECASE | re.DOTALL)
_COMPLEXITY_VALUE = re.compile(
    r"""["']?complexity["']?\s*[:=]\s*["']?(simple|medium|complex)["']?""",
    re.IGNORECASE,
)


def _strip_code_fences(text: str) -> str:
    t = text.strip()
    if not t.startswith("```"):
        return t
    lines = t.splitlines()
    if not lines:
        return t
    # drop opening ``` or ```json
    lines = lines[1:]
    while lines and lines[-1].strip().startswith("```"):
        lines.pop()
    return "\n".join(lines).strip()


def _first_balanced_json_object(text: str) -> str | None:
    """Return substring from first ``{`` through matching ``}`` (handles one level of nesting)."""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    for i in range(start, len(text)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


_THINK_BLOCK = re.compile(r"<think>.*?</think>\s*", re.IGNORECASE | re.DOTALL)


def extract_classifier_text_from_assistant_message(msg: dict[str, Any]) -> str:
    """
    Build one string for JSON parsing. Reasoning models may use ``thinking`` or leave ``content`` empty;
    strip ``<think>``-style blocks when present.
    """
    chunks: list[str] = []
    for key in ("content", "reasoning_content", "reasoning", "thinking"):
        val = msg.get(key)
        if isinstance(val, str) and val.strip():
            chunks.append(val.strip())
        elif isinstance(val, list):
            for p in val:
                if isinstance(p, dict) and p.get("type") == "text":
                    t = p.get("text")
                    if isinstance(t, str) and t.strip():
                        chunks.append(t.strip())
    blob = "\n".join(chunks).strip()
    blob = _THINK_BLOCK.sub("", blob).strip()
    return blob


def _parse_complexity_json(content: str) -> Complexity | None:
    """Parse model output; Qwen/Ollama often wrap JSON in fences or add prose."""
    raw = content.strip()
    candidates = [raw, _strip_code_fences(raw)]
    seen: set[str] = set()
    for c in candidates:
        if not c or c in seen:
            continue
        seen.add(c)
        try:
            data = json.loads(c)
            v = data.get("complexity")
            if isinstance(v, str) and v.lower() in _ORDER:
                return v.lower()  # type: ignore[return-value]
        except json.JSONDecodeError:
            pass
        blob = _first_balanced_json_object(c)
        if blob:
            try:
                data = json.loads(blob)
                v = data.get("complexity")
                if isinstance(v, str) and v.lower() in _ORDER:
                    return v.lower()  # type: ignore[return-value]
            except json.JSONDecodeError:
                pass
        m = _JSON_OBJ.search(c)
        if m:
            try:
                data = json.loads(m.group(0))
                v = data.get("complexity")
                if isinstance(v, str) and v.lower() in _ORDER:
                    return v.lower()  # type: ignore[return-value]
            except json.JSONDecodeError:
                pass
        vm = _COMPLEXITY_VALUE.search(c)
        if vm:
            lab = vm.group(1).lower()
            if lab in _ORDER:
                return lab  # type: ignore[return-value]
    return None


_CLASSIFIER_SYSTEM = """You classify the user's task complexity for routing to LLM backends.
Reply with exactly one JSON object and nothing else (no markdown fences, no commentary):
{"complexity":"simple"|"medium"|"complex"}

Definitions:
- simple: short answers, trivia, rewrites, small edits, greetings, basic explanations.
- medium: multi-step reasoning, coding tasks of moderate scope, summaries of long text, debugging.
- complex: deep reasoning, proofs, large refactors, security analysis, novel architecture, ambiguous specs."""


async def classify_with_openrouter(
    *,
    backend: OpenRouterBackend,
    model: str,
    user_text: str,
    request_timeout: float | None,
) -> tuple[Complexity, bool, float]:
    """Call a small OpenRouter chat model; returns (label, fallback_used, latency_seconds)."""
    start = time.perf_counter()
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _CLASSIFIER_SYSTEM},
        {"role": "user", "content": user_text[:6000]},
    ]
    try:
        raw = await backend.chat_completion(
            model=model,
            messages=messages,
            stream=False,
            temperature=0.1,
            max_tokens=256,
            request_timeout=request_timeout,
        )
        if not isinstance(raw, dict):
            return "medium", True, time.perf_counter() - start
        choices = raw.get("choices") or []
        msg = (choices[0].get("message") if choices else None) or {}
        if not isinstance(msg, dict):
            return "medium", True, time.perf_counter() - start
        blob = extract_classifier_text_from_assistant_message(msg)
        label = _parse_complexity_json(blob) if blob else None
        if label is None:
            return "medium", True, time.perf_counter() - start
        return label, False, time.perf_counter() - start
    except (httpx.HTTPError, json.JSONDecodeError, OSError, KeyError, TypeError):
        return "medium", True, time.perf_counter() - start
