from router.backends.openrouter import _parse_sse_data_line


def test_parse_sse_data_line() -> None:
    assert _parse_sse_data_line("data: {\"a\":1}") == {"a": 1}
    assert _parse_sse_data_line("data: [DONE]") == {"__done__": True}
    assert _parse_sse_data_line("") is None
    assert _parse_sse_data_line(": ping") is None
