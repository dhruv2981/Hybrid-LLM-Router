from __future__ import annotations

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

ROUTER_REQUESTS = Counter(
    "router_requests_total",
    "Chat completion requests handled",
    ["backend", "tier", "complexity"],
)

ROUTER_ERRORS = Counter(
    "router_errors_total",
    "Errors by stage",
    ["stage"],
)

ROUTER_LATENCY = Histogram(
    "router_request_latency_seconds",
    "Latency by stage",
    ["stage"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 600),
)

ROUTER_ESTIMATED_COST_USD = Counter(
    "router_estimated_cost_usd_total",
    "Cumulative estimated spend in USD",
)

ROUTER_BUDGET_SPENT_USD = Gauge(
    "router_budget_spent_usd",
    "Estimated spent against budget counters (best-effort mirror of SQLite)",
    ["period"],
)

ROUTER_REQUESTS_PERSISTENT_TOTAL = Gauge(
    "router_requests_persistent_total",
    "Total routed requests persisted in SQLite (survives process restarts)",
)

ROUTER_ESTIMATED_COST_USD_PERSISTENT_TOTAL = Gauge(
    "router_estimated_cost_usd_persistent_total",
    "Total estimated cost persisted in SQLite (survives process restarts)",
)


def metrics_response() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST
