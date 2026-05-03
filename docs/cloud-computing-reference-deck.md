# Cloud Computing Reference Deck

## Slide 1 - Title and Context
**Building a Cloud-Native AI Routing Service**  
Reference architecture and operational model

- Goal: route AI requests to the right backend while balancing quality, latency, and cost.
- Context: OpenAI-compatible router with cloud + local model backends.
- Cloud focus: design for elasticity, reliability, observability, and budget control.

---

## Slide 2 - Cloud Architecture Overview
**Hybrid service topology**

- **Client layer:** CLI/apps call a single API endpoint (`/v1/chat/completions`).
- **Control layer:** router classifies request complexity and chooses backend.
- **Compute layer:** OpenRouter models for scalable cloud inference; Ollama for local fallback.
- **Data layer:** SQLite stores conversations, routing events, and budget counters.
- **Observability layer:** Prometheus scrapes metrics; Grafana visualizes SLO and cost trends.

Cloud concept highlighted: **abstraction and service decomposition**.

---

## Slide 3 - Scalability and Performance
**How cloud principles are applied**

- **Horizontal-ready API design:** stateless request handling at the HTTP layer.
- **Elastic model selection:** simple/medium/complex routing optimizes compute usage.
- **Latency tracking by stage:** classify vs upstream vs total request latency.
- **Adaptive fallback path:** switch to local backend when budget policies trigger.

Cloud concept highlighted: **elasticity + performance optimization through workload-aware routing**.

---

## Slide 4 - Reliability, Resilience, and Operations
**Operational robustness in distributed systems**

- **Health endpoint (`/health`)** supports liveness checks and uptime automation.
- **Error counters by stage** enable fast fault isolation (router vs upstream issues).
- **Graceful degradation:** service continues with fallback backend when cloud spend limits are hit.
- **Persistent totals from DB** keep key metrics across process restarts.

Cloud concept highlighted: **resilience engineering and failure-aware design**.

---

## Slide 5 - Observability, Governance, and Cost Control
**From metrics to cloud governance**

- **Telemetry exposed via `/metrics`** (Prometheus format).
- **Key KPIs:** request rate, p50/p95 latency, error rate, estimated spend.
- **Budget gauges:** daily/monthly spend tracking for policy enforcement.
- **Dashboard-first operations:** Grafana panels for real-time decisions.
- **Governance angle:** align technical routing with FinOps constraints.

Cloud concept highlighted: **observability + FinOps + policy-driven operations**.

---

## Slide 6 - Key Takeaways and Reference Checklist
**Cloud computing lessons from this system**

- Build around **measurable SLOs** (latency, availability, error budget).
- Treat cost as a first-class signal, not a postmortem metric.
- Separate **routing control plane** from **model execution data plane**.
- Use hybrid cloud patterns to balance quality, compliance, and spend.
- Iterate with telemetry: monitor -> decide -> optimize -> automate.

**Reference checklist for implementation**
- API health and metrics endpoints in place.
- Prometheus scrape + Grafana dashboards provisioned.
- Budget thresholds and fallback policies configured.
- Runbooks defined for upstream failures and latency regressions.
