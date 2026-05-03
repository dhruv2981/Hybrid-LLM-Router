from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import aiosqlite


def _schema_sql() -> str:
    return (Path(__file__).resolve().parent / "schema.sql").read_text(encoding="utf-8")


@dataclass
class Database:
    path: str

    async def init_schema(self) -> None:
        async with aiosqlite.connect(self.path) as db:
            await db.executescript(_schema_sql())
            await db.commit()

    async def ensure_conversation(self, conversation_id: str) -> None:
        async with aiosqlite.connect(self.path) as db:
            await db.execute(
                "INSERT OR IGNORE INTO conversations (id) VALUES (?)",
                (conversation_id,),
            )
            await db.commit()

    async def insert_message(
        self,
        *,
        conversation_id: str,
        role: str,
        content: str,
    ) -> None:
        async with aiosqlite.connect(self.path) as db:
            await db.execute(
                "INSERT INTO messages (conversation_id, role, content) VALUES (?, ?, ?)",
                (conversation_id, role, content),
            )
            await db.commit()

    async def insert_routing_event(
        self,
        *,
        conversation_id: str | None,
        complexity: str,
        chosen_backend: str,
        model_id: str,
        prompt_tokens: int | None,
        completion_tokens: int | None,
        estimated_cost_usd: float | None,
        latency_ms: float | None,
        budget_blocked: bool,
        classifier_fallback: bool,
        error: str | None,
    ) -> None:
        async with aiosqlite.connect(self.path) as db:
            await db.execute(
                """
                INSERT INTO routing_events (
                  conversation_id, complexity, chosen_backend, model_id,
                  prompt_tokens, completion_tokens, estimated_cost_usd, latency_ms,
                  budget_blocked, classifier_fallback, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    complexity,
                    chosen_backend,
                    model_id,
                    prompt_tokens,
                    completion_tokens,
                    estimated_cost_usd,
                    latency_ms,
                    int(budget_blocked),
                    int(classifier_fallback),
                    error,
                ),
            )
            await db.commit()

    async def get_budget_spent(self, period_key: str) -> float:
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT spent_usd FROM budget_counters WHERE period_key = ?",
                (period_key,),
            )
            row = await cur.fetchone()
            return float(row["spent_usd"]) if row else 0.0

    async def add_budget_spent(self, period_key: str, delta_usd: float) -> None:
        async with aiosqlite.connect(self.path) as db:
            await db.execute(
                """
                INSERT INTO budget_counters (period_key, spent_usd)
                VALUES (?, ?)
                ON CONFLICT(period_key) DO UPDATE SET spent_usd = spent_usd + excluded.spent_usd
                """,
                (period_key, delta_usd),
            )
            await db.commit()

    async def recent_complexity_labels(
        self,
        conversation_id: str,
        *,
        limit: int = 5,
    ) -> list[str]:
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                """
                SELECT complexity FROM routing_events
                WHERE conversation_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (conversation_id, limit),
            )
            rows = await cur.fetchall()
            return [str(r["complexity"]) for r in rows]

    async def total_routing_events(self) -> int:
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT COUNT(*) AS c FROM routing_events")
            row = await cur.fetchone()
            return int(row["c"]) if row else 0

    async def total_estimated_cost_usd(self) -> float:
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT COALESCE(SUM(estimated_cost_usd), 0.0) AS s FROM routing_events")
            row = await cur.fetchone()
            return float(row["s"]) if row else 0.0
