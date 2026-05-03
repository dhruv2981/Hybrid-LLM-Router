from __future__ import annotations

from typing import Any


def _append_thinking_from_details(parts: list[str], details: Any) -> None:
    if not isinstance(details, list):
        return
    for item in details:
        if not isinstance(item, dict):
            continue
        t = item.get("type")
        if t == "reasoning.text" and isinstance(item.get("text"), str):
            parts.append(item["text"])
        elif t == "reasoning.summary":
            s = item.get("summary")
            if isinstance(s, str):
                parts.append(s)
            elif isinstance(s, list):
                parts.extend(str(x) for x in s if x is not None)


def delta_thinking_snippets(delta: dict[str, Any]) -> list[str]:
    """Return incremental thinking strings from one streaming delta (OpenRouter-style)."""
    out: list[str] = []
    if not isinstance(delta, dict):
        return out
    for key in ("reasoning", "reasoning_content", "thinking"):
        v = delta.get(key)
        if isinstance(v, str) and v:
            out.append(v)
    _append_thinking_from_details(out, delta.get("reasoning_details"))
    return out


def message_thinking_text(message: dict[str, Any]) -> str:
    """Full thinking text for a completed assistant message."""
    parts: list[str] = []
    if not isinstance(message, dict):
        return ""
    for key in ("reasoning", "reasoning_content", "thinking"):
        v = message.get(key)
        if isinstance(v, str) and v:
            parts.append(v)
    _append_thinking_from_details(parts, message.get("reasoning_details"))
    return "".join(parts)


def build_assistant_message_for_history(
    *,
    content: str,
    raw_message: dict[str, Any] | None,
) -> dict[str, Any]:
    """
    Build an assistant message to send on the next turn.
    Preserves reasoning fields when the provider returned them (OpenRouter guidance).
    """
    msg: dict[str, Any] = {"role": "assistant", "content": content}
    if not raw_message:
        return msg
    for key in ("reasoning", "reasoning_content", "reasoning_details"):
        if key in raw_message and raw_message[key] not in (None, "", []):
            msg[key] = raw_message[key]
    return msg
