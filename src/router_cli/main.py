from __future__ import annotations

import json
import sys
import uuid
from typing import Any

import httpx
import typer

from router_cli.markdown_render import print_markdown
from router_cli.thinking import (
    build_assistant_message_for_history,
    delta_thinking_snippets,
    message_thinking_text,
)

app = typer.Typer(no_args_is_help=True)

_REASONING_EFFORTS = frozenset({"minimal", "low", "medium", "high"})


@app.command("serve")
def serve_cmd(
    host: str | None = typer.Option(None, help="Bind host (default from settings)"),
    port: int | None = typer.Option(None, help="Bind port (default from settings)"),
) -> None:
    """Run the OpenAI-compatible router HTTP server."""
    import uvicorn

    from router.config import get_settings

    s = get_settings()
    uvicorn.run(
        "router.main:app",
        host=host or s.router_host,
        port=port or s.router_port,
        factory=False,
        log_level="info",
    )


def _parse_sse_line(line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line.startswith("data:"):
        return None
    payload = line[5:].strip()
    if payload == "[DONE]":
        return {"__done__": True}
    try:
        return json.loads(payload)
    except json.JSONDecodeError:
        return None


def _safe_error_text(response: httpx.Response, *, max_len: int = 8000) -> str:
    """
    Return response body text for error messages.

    For ``client.stream(...)`` responses, httpx does not load the body until it is
    consumed; accessing ``response.text`` first raises ``ResponseNotRead``.
    """
    try:
        response.read()
    except Exception:
        pass
    try:
        t = (response.text or "").strip()
        return t[:max_len] if t else "(empty body)"
    except Exception:
        return "(could not read response body)"


def _print_routing_from_response(r: httpx.Response) -> None:
    h = r.headers
    backend = h.get("x-router-backend", "?")
    model = h.get("x-router-model", "?")
    complexity = h.get("x-router-complexity", "?")
    tier = h.get("x-router-tier", "?")
    blocked = h.get("x-router-budget-blocked", "?")
    fb = h.get("x-router-classifier-fallback", "?")
    cls_ms = h.get("x-router-classifier-latency-ms", "?")
    typer.echo(
        typer.style("Routed to:", fg="cyan", bold=True)
        + f" backend={backend} model={model} complexity={complexity} tier={tier} "
        f"budget_blocked={blocked} classifier_fallback={fb} classifier_latency_ms={cls_ms}"
    )


def _reasoning_body(
    *,
    effort: str | None,
    disabled: bool,
) -> dict[str, Any] | None:
    if disabled or effort is None:
        return None
    e = effort.strip().lower()
    if e not in _REASONING_EFFORTS:
        raise typer.BadParameter(f"effort must be one of: {', '.join(sorted(_REASONING_EFFORTS))}")
    return {"effort": e}


def _print_thinking_block(text: str) -> None:
    if not text.strip():
        return
    typer.echo(typer.style("── thinking ──", dim=True))
    typer.echo(typer.style(text.rstrip(), dim=True))
    typer.echo(typer.style("──────────────", dim=True))


def _assistant_message_from_json(data: dict[str, Any]) -> dict[str, Any]:
    choices = data.get("choices") or []
    if not choices:
        return {"role": "assistant", "content": ""}
    return dict(choices[0].get("message") or {"role": "assistant", "content": ""})


def _post_json(
    client: httpx.Client,
    *,
    url: str,
    messages: list[dict[str, Any]],
    stream: bool,
    conversation_id: str,
    reasoning: dict[str, Any] | None,
) -> httpx.Response:
    payload: dict[str, Any] = {
        "model": "router/auto",
        "messages": messages,
        "stream": stream,
    }
    if reasoning is not None:
        payload["reasoning"] = reasoning
    headers = {"X-Conversation-Id": conversation_id}
    return client.post(url, json=payload, headers=headers)


def _run_non_stream(
    client: httpx.Client,
    *,
    url: str,
    messages: list[dict[str, Any]],
    conversation_id: str,
    reasoning: dict[str, Any] | None,
    use_markdown: bool,
) -> tuple[str, dict[str, Any]]:
    r = _post_json(
        client,
        url=url,
        messages=messages,
        stream=False,
        conversation_id=conversation_id,
        reasoning=reasoning,
    )
    r.raise_for_status()
    _print_routing_from_response(r)
    data = r.json()
    msg = _assistant_message_from_json(data)
    thinking = message_thinking_text(msg)
    content = str(msg.get("content") or "")
    _print_thinking_block(thinking)
    if content:
        if use_markdown:
            typer.echo(typer.style("── answer (markdown) ──", fg="green", bold=True))
            print_markdown(content)
        else:
            typer.echo(content)
    return content, msg


def _run_stream(
    client: httpx.Client,
    *,
    url: str,
    messages: list[dict[str, Any]],
    conversation_id: str,
    reasoning: dict[str, Any] | None,
    use_markdown: bool,
) -> tuple[str, dict[str, Any]]:
    thinking_parts: list[str] = []
    content_parts: list[str] = []
    printed_thinking_header = False
    printed_answer_header = False

    with client.stream(
        "POST",
        url,
        json={
            "model": "router/auto",
            "messages": messages,
            "stream": True,
            **({"reasoning": reasoning} if reasoning is not None else {}),
        },
        headers={"X-Conversation-Id": conversation_id},
    ) as r:
        try:
            r.raise_for_status()
        except httpx.HTTPStatusError:
            # Drain the body while the stream is still open; after ``with`` exits, reads can fail.
            _safe_error_text(r)
            raise
        _print_routing_from_response(r)
        for line in r.iter_lines():
            if not line:
                continue
            chunk = _parse_sse_line(line)
            if chunk is None or chunk.get("__done__"):
                continue
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            for piece in delta_thinking_snippets(delta):
                if piece:
                    if not printed_thinking_header:
                        typer.echo(typer.style("── thinking ──", dim=True))
                        printed_thinking_header = True
                    thinking_parts.append(piece)
                    sys.stdout.write(typer.style(piece, dim=True))
                    sys.stdout.flush()
            piece = delta.get("content")
            if isinstance(piece, str) and piece:
                content_parts.append(piece)
                if not use_markdown:
                    if printed_thinking_header and not printed_answer_header:
                        typer.echo()
                        typer.echo(typer.style("── answer ──", fg="green", bold=True))
                        printed_answer_header = True
                    elif not printed_thinking_header and not printed_answer_header:
                        typer.echo(typer.style("── answer ──", fg="green", bold=True))
                        printed_answer_header = True
                    sys.stdout.write(piece)
                    sys.stdout.flush()
        if not use_markdown:
            typer.echo()
        if printed_thinking_header:
            typer.echo(typer.style("──────────────", dim=True))

    thinking = "".join(thinking_parts)
    content = "".join(content_parts)
    if use_markdown and content.strip():
        typer.echo()
        typer.echo(typer.style("── answer (markdown) ──", fg="green", bold=True))
        print_markdown(content)
    raw_msg: dict[str, Any] = {"role": "assistant", "content": content}
    if thinking:
        raw_msg["reasoning"] = thinking
    return content, raw_msg


@app.command("repl")
def repl_cmd(
    base_url: str = typer.Option("http://127.0.0.1:8000", help="Router base URL"),
    conversation_id: str | None = typer.Option(None, help="Reuse a conversation id (SQLite logging)"),
    stream: bool = typer.Option(True, "--stream/--no-stream", help="Streaming responses (recommended)"),
    reasoning_effort: str | None = typer.Option(
        None,
        "--reasoning",
        help="OpenRouter reasoning.effort: minimal|low|medium|high (adds latency/tokens; off by default).",
    ),
    no_reasoning: bool = typer.Option(
        False,
        "--no-reasoning",
        help="Never send reasoning controls (overrides --reasoning if both are set).",
    ),
    markdown: bool = typer.Option(
        False,
        "--markdown/--no-markdown",
        help="Start with Rich Markdown preview on (streaming buffers until complete).",
    ),
) -> None:
    """Interactive multi-turn chat against the router (routes may change each turn)."""
    url = base_url.rstrip("/") + "/v1/chat/completions"
    cid = conversation_id or str(uuid.uuid4())
    messages: list[dict[str, Any]] = []
    use_md = markdown

    typer.echo(
        typer.style("Hybrid router REPL", bold=True)
        + f"  conversation_id={cid}\n"
        "Commands: /help, /new, /clear, /markdown on|off, /quit\n"
        "Each turn is classified again — different prompts may hit different models.\n"
        "Tip: `/markdown on` for Rich preview (streaming waits for the full reply). "
        "`--reasoning medium` if you want visible thinking.\n"
    )

    reasoning = _reasoning_body(effort=reasoning_effort, disabled=no_reasoning)

    with httpx.Client(timeout=httpx.Timeout(600.0)) as client:
        while True:
            try:
                raw_line = input(typer.style("You> ", fg="yellow", bold=True)).rstrip("\n")
            except (EOFError, KeyboardInterrupt):
                typer.echo("\nBye.")
                raise typer.Exit(0) from None

            line = raw_line.strip()
            if not line:
                continue
            if line in {"/quit", "/exit", "/q"}:
                typer.echo("Bye.")
                raise typer.Exit(0)
            if line == "/help":
                typer.echo(
                    "/help  /new  /clear  /markdown on|off  /quit\n"
                    "Send normal text as your next message. Reasoning/thinking is shown when the "
                    "upstream model exposes it (OpenRouter reasoning or Ollama thinking fields).\n"
                    "Markdown: off by default; use `/markdown on` or start with `--markdown`. "
                    "When on + streaming, the answer is buffered then rendered once (plain streaming otherwise)."
                )
                continue
            if line.lower().startswith("/markdown"):
                parts = line.split(maxsplit=1)
                arg = parts[1].strip().lower() if len(parts) > 1 else ""
                if arg in ("on", "enable", "true", "1"):
                    use_md = True
                    typer.echo(typer.style("Markdown preview: on", fg="cyan"))
                elif arg in ("off", "disable", "false", "0"):
                    use_md = False
                    typer.echo(typer.style("Markdown preview: off", fg="cyan"))
                elif arg == "":
                    typer.echo(
                        f"Markdown preview: {'on' if use_md else 'off'}  "
                        "(use `/markdown on` or `/markdown off`)"
                    )
                else:
                    typer.echo(typer.style("Usage: /markdown on   or   /markdown off", fg="yellow"))
                continue
            if line == "/new":
                cid = str(uuid.uuid4())
                messages.clear()
                typer.echo(typer.style(f"Started new conversation: {cid}", fg="cyan"))
                continue
            if line == "/clear":
                messages.clear()
                typer.echo(typer.style("Cleared in-memory transcript (same conversation id).", fg="cyan"))
                continue

            messages.append({"role": "user", "content": line})

            try:
                if stream:
                    content, raw_msg = _run_stream(
                        client,
                        url=url,
                        messages=messages,
                        conversation_id=cid,
                        reasoning=reasoning,
                        use_markdown=use_md,
                    )
                else:
                    content, raw_msg = _run_non_stream(
                        client,
                        url=url,
                        messages=messages,
                        conversation_id=cid,
                        reasoning=reasoning,
                        use_markdown=use_md,
                    )
            except httpx.HTTPStatusError as exc:
                messages.pop()
                detail = _safe_error_text(exc.response)
                typer.echo(
                    typer.style(f"HTTP {exc.response.status_code}: {detail}", fg="red")
                )
                if exc.response.status_code == 502:
                    typer.echo(
                        typer.style(
                            "Hint: 502 usually means the router failed talking to Ollama or "
                            "OpenRouter (missing API key, bad model id, or upstream timeout). "
                            "Check the terminal where `router serve` is running.",
                            dim=True,
                        )
                    )
                continue
            except httpx.HTTPError as exc:
                messages.pop()
                typer.echo(typer.style(f"Request failed: {exc}", fg="red"))
                continue

            messages.append(
                build_assistant_message_for_history(
                    content=content,
                    raw_message=raw_msg if isinstance(raw_msg, dict) else None,
                )
            )


@app.command("chat")
def chat_cmd(
    message: str = typer.Argument(..., help="User message to send"),
    base_url: str = typer.Option("http://127.0.0.1:8000", help="Router base URL"),
    conversation_id: str | None = typer.Option(None, help="Stable conversation id for threading"),
    stream: bool = typer.Option(True, "--stream/--no-stream", help="Use SSE streaming (default: on)"),
    reasoning_effort: str | None = typer.Option(
        None,
        "--reasoning",
        help="If set, sends reasoning.effort to OpenRouter (minimal|low|medium|high)",
    ),
    no_reasoning: bool = typer.Option(False, "--no-reasoning", help="Disable reasoning controls"),
    markdown: bool = typer.Option(
        False,
        "--markdown/--no-markdown",
        help="Render assistant reply with Rich Markdown (streaming buffers until complete).",
    ),
) -> None:
    """Send one user turn and print routing metadata plus the assistant reply."""
    cid = conversation_id or str(uuid.uuid4())
    url = base_url.rstrip("/") + "/v1/chat/completions"
    msgs: list[dict[str, Any]] = [{"role": "user", "content": message}]
    reasoning = _reasoning_body(effort=reasoning_effort, disabled=no_reasoning)

    with httpx.Client(timeout=httpx.Timeout(600.0)) as client:
        if not stream:
            try:
                _run_non_stream(
                    client,
                    url=url,
                    messages=msgs,
                    conversation_id=cid,
                    reasoning=reasoning,
                    use_markdown=markdown,
                )
            except httpx.HTTPStatusError as exc:
                typer.echo(typer.style(f"HTTP {exc.response.status_code}: {_safe_error_text(exc.response)}", fg="red"))
                raise typer.Exit(code=1) from exc
            return
        try:
            _run_stream(
                client,
                url=url,
                messages=msgs,
                conversation_id=cid,
                reasoning=reasoning,
                use_markdown=markdown,
            )
        except httpx.HTTPStatusError as exc:
            typer.echo(typer.style(f"HTTP {exc.response.status_code}: {_safe_error_text(exc.response)}", fg="red"))
            raise typer.Exit(code=1) from exc


def main() -> None:
    app()


if __name__ == "__main__":
    main()
