from router_cli.thinking import (
    build_assistant_message_for_history,
    delta_thinking_snippets,
    message_thinking_text,
)


def test_delta_reasoning_strings() -> None:
    d = {"reasoning": "step 1", "content": "hi"}
    assert delta_thinking_snippets(d) == ["step 1"]


def test_delta_reasoning_details_text() -> None:
    d = {
        "reasoning_details": [
            {"type": "reasoning.text", "text": "a"},
            {"type": "reasoning.text", "text": "b"},
        ]
    }
    assert delta_thinking_snippets(d) == ["a", "b"]


def test_message_thinking_merges() -> None:
    m = {
        "role": "assistant",
        "content": "ok",
        "reasoning": "think",
        "reasoning_details": [{"type": "reasoning.text", "text": "more"}],
    }
    out = message_thinking_text(m)
    assert "think" in out and "more" in out


def test_build_assistant_history_preserves_reasoning() -> None:
    raw = {"role": "assistant", "content": "x", "reasoning": "y", "reasoning_details": [{"type": "reasoning.text", "text": "z"}]}
    h = build_assistant_message_for_history(content="x", raw_message=raw)
    assert h["content"] == "x"
    assert h["reasoning"] == "y"
    assert isinstance(h["reasoning_details"], list)
