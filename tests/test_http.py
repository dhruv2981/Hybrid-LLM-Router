from fastapi.testclient import TestClient

from router.main import app


def test_health_and_metrics() -> None:
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        m = client.get("/metrics")
        assert m.status_code == 200
        assert b"router_requests_total" in m.content
