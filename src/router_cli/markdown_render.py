"""Render assistant text as terminal Markdown using Rich."""

from __future__ import annotations

from rich.console import Console
from rich.markdown import Markdown

_console = Console(soft_wrap=True)


def print_markdown(text: str) -> None:
    """Print Markdown-formatted text (headings, lists, code fences, emphasis)."""
    stripped = text.strip()
    if not stripped:
        return
    _console.print(Markdown(stripped))
