import pytest

from router.classifier import (
    combine_complexity,
    extract_classifier_text_from_assistant_message,
    extract_last_user_text,
    heuristic_tier_shift,
    _parse_complexity_json,
)


def test_extract_last_user_text() -> None:
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "last"},
    ]
    assert extract_last_user_text(msgs) == "last"


def test_parse_complexity_json() -> None:
    assert _parse_complexity_json('{"complexity":"simple"}') == "simple"
    assert _parse_complexity_json('Here: {"complexity":"complex"}') == "complex"
    assert _parse_complexity_json("not json") is None


def test_parse_complexity_json_fenced() -> None:
    fenced = '```json\n{"complexity": "simple"}\n```'
    assert _parse_complexity_json(fenced) == "simple"


def test_parse_complexity_json_prose_then_json() -> None:
    blob = 'Classification:\n{"complexity":"complex"}'
    assert _parse_complexity_json(blob) == "complex"


def test_parse_complexity_regex_value() -> None:
    assert _parse_complexity_json('complexity: medium') == "medium"
    assert _parse_complexity_json("complexity = 'simple'") == "simple"


def test_extract_classifier_text_reasoning_and_content() -> None:
    msg = {"role": "assistant", "content": "", "reasoning_content": '{"complexity": "simple"}'}
    blob = extract_classifier_text_from_assistant_message(msg)
    assert _parse_complexity_json(blob) == "simple"


def test_combine_complexity() -> None:
    assert combine_complexity("simple", 1) == "medium"
    assert combine_complexity("medium", 1) == "complex"
    assert combine_complexity("complex", 5) == "complex"
    assert combine_complexity("simple", -5) == "simple"


def test_heuristic_keywords() -> None:
    assert heuristic_tier_shift("please do a security audit of this repo", []) >= 1
    assert heuristic_tier_shift("x" * 9000, []) >= 1


@pytest.mark.asyncio
async def test_budget_forces_local(tmp_path) -> None:
    from router.config import Settings
    from router.db.repository import Database
    from router.router_logic import budget_forces_local

    db_path = str(tmp_path / "t.db")
    db = Database(db_path)
    await db.init_schema()

    s = Settings()
    s.router_daily_budget_usd = 1.0
    s.router_monthly_budget_usd = 0.0

    assert await budget_forces_local(s, db) is False

    await db.add_budget_spent("day:2099-01-01", 2.0)  # wrong day - shouldn't trigger
    assert await budget_forces_local(s, db) is False

    # spend on today's day key
    from datetime import date

    day_key = f"day:{date.today().isoformat()}"
    await db.add_budget_spent(day_key, 2.0)
    assert await budget_forces_local(s, db) is True
