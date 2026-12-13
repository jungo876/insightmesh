"""Production guards: rate limiting, spend cap, concurrency cap, request IDs, metrics."""

from __future__ import annotations

import asyncio
import tempfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from insightmesh import api
from insightmesh.ops import Ops, RateLimiter, RunSlots, SpendGuard, client_key, new_request_id


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


# --- unit: guards -------------------------------------------------------------------------

def test_token_bucket_allows_burst_then_refills():
    clock = FakeClock()
    rl = RateLimiter(per_minute=6, burst=2, clock=clock)  # one token every 10 s
    assert rl.check("a") is None and rl.check("a") is None
    wait = rl.check("a")
    assert wait == pytest.approx(10.0)
    assert rl.check("b") is None, "buckets are per client"
    clock.t += 10
    assert rl.check("a") is None
    assert rl.check("a") is not None


def test_rate_limiter_bounds_memory():
    clock = FakeClock()
    rl = RateLimiter(per_minute=60, burst=1, clock=clock, max_keys=100)
    for i in range(1000):
        rl.check(f"ip{i}")
    assert len(rl._buckets) <= 100


def test_rate_limiter_disabled():
    rl = RateLimiter(per_minute=0, burst=1)
    assert all(rl.check("a") is None for _ in range(50))


def test_spend_guard_reserves_worst_case_and_settles():
    g = SpendGuard(daily_budget_usd=5.0, today=lambda: date(2026, 12, 1))
    assert g.reserve(2.0) and g.reserve(2.0)
    assert not g.reserve(2.0), "4 reserved + 2 would exceed 5"
    g.settle(2.0, 0.30)          # first run actually cost 30 cents
    assert g.reserve(2.0), "settling frees the unused part of the reservation"
    assert g.spent_today() == pytest.approx(0.30)


def test_spend_guard_unsettled_run_keeps_reservation():
    g = SpendGuard(daily_budget_usd=3.0, today=lambda: date(2026, 12, 1))
    assert g.reserve(2.0)        # client disconnects; run is cancelled and never settles
    assert not g.reserve(2.0)


def test_spend_guard_resets_at_utc_midnight():
    day = [date(2026, 12, 1)]
    g = SpendGuard(daily_budget_usd=2.0, today=lambda: day[0])
    assert g.reserve(2.0)
    g.settle(2.0, 2.0)
    assert not g.reserve(0.5)
    day[0] = date(2026, 12, 2)
    assert g.reserve(0.5)
    assert g.spent_today() == 0


def test_run_slots():
    s = RunSlots(2)
    assert s.try_acquire() and s.try_acquire() and not s.try_acquire()
    s.release()
    assert s.try_acquire()


def test_forwarded_for_read_from_the_right():
    chain = "6.6.6.6, 198.51.100.7, 10.0.0.2"   # forged by client, real client, our load balancer
    assert client_key("10.0.0.9", chain, trusted_hops=0) == "10.0.0.9", "header ignored by default"
    assert client_key("10.0.0.9", chain, trusted_hops=2) == "198.51.100.7", "forged entry skipped"
    assert client_key("10.0.0.9", "1.2.3.4", trusted_hops=2) == "10.0.0.9", "chain shorter than hops"


def test_rotating_forwarded_for_does_not_bypass_rate_limit():
    client, _ = make_client(rate_limit_per_minute=1, rate_limit_burst=1)
    codes = [client.post("/api/ask", json={"question": "q"}, headers={"X-Forwarded-For": f"203.0.113.{i}"}).status_code
             for i in range(2)]
    assert codes == [200, 429]


def test_request_id_rejects_unsafe_values():
    assert new_request_id("abc-123") == "abc-123"
    rid = new_request_id("bad id\nInjected: header")
    assert rid != "bad id\nInjected: header" and len(rid) == 32


# --- API: guards wired into /api/ask --------------------------------------------------------

class FakeOrchestrator:
    """Stands in for the multi-agent run: emits one event, reports a cost."""

    def __init__(self, cost: float = 0.12, delay: float = 0.0) -> None:
        self.cost, self.delay, self.calls = cost, delay, 0

    async def ask(self, question, session_id=None, listeners=()):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        for emit in listeners:
            emit({"type": "final", "answer": "42", "status": "ok"})
        return SimpleNamespace(status="ok", usage={"cost_usd": self.cost})


def make_client(**overrides) -> tuple[TestClient, FakeOrchestrator]:
    settings = SimpleNamespace(rate_limit_per_minute=60, rate_limit_burst=10, max_concurrent_runs=4,
                               daily_budget_usd=25.0, run_budget_usd=2.0, trusted_proxy_hops=0,
                               metrics_token=None, runs_dir=Path(tempfile.mkdtemp()))
    for k, v in overrides.items():
        setattr(settings, k, v)
    orch = FakeOrchestrator()
    api.app.state.ops = Ops.from_settings(settings)
    api.app.state.orchestrator = orch
    api.app.state.settings = settings
    return TestClient(api.app), orch  # no `with`: lifespan (real MCP servers) is skipped


def test_ask_streams_and_records_cost():
    client, orch = make_client()
    r = client.post("/api/ask", json={"question": "hi"})
    assert r.status_code == 200 and "event: final" in r.text
    ops = api.app.state.ops
    assert ops.spend.spent_today() == pytest.approx(0.12)
    assert ops.slots.in_use == 0, "slot released after the run"
    m = client.get("/metrics").text
    assert "insightmesh_llm_cost_usd_total 0.12" in m
    assert 'insightmesh_runs_total{status="ok"} 1.0' in m


def test_ask_rate_limited_with_retry_after():
    client, orch = make_client(rate_limit_per_minute=1, rate_limit_burst=1)
    assert client.post("/api/ask", json={"question": "a"}).status_code == 200
    r = client.post("/api/ask", json={"question": "b"})
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) >= 1
    assert r.json()["detail"]["error"] == "rate_limited"
    assert orch.calls == 1, "a refused request never starts a run"
    assert 'insightmesh_ask_rejected_total{reason="rate_limited"} 1.0' in client.get("/metrics").text


def test_ask_refused_when_daily_budget_spent():
    client, orch = make_client(daily_budget_usd=1.0)  # less than one run's worst case (2.0)
    r = client.post("/api/ask", json={"question": "a"})
    assert r.status_code == 503 and r.json()["detail"]["error"] == "daily_budget"
    assert orch.calls == 0


def test_ask_refused_when_all_slots_busy_and_reservation_returned():
    client, orch = make_client(max_concurrent_runs=1)
    ops = api.app.state.ops
    assert ops.slots.try_acquire()  # another run is in flight
    r = client.post("/api/ask", json={"question": "a"})
    assert r.status_code == 503 and r.json()["detail"]["error"] == "busy"
    assert ops.spend._reserved == 0, "the refused request's reservation was given back"
    ops.slots.release()


def test_security_headers_and_request_id():
    client, _ = make_client()
    r = client.get("/api/live", headers={"X-Request-ID": "trace-abc"})
    assert r.status_code == 200
    assert r.headers["X-Request-ID"] == "trace-abc"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]


def test_metrics_use_route_templates_not_raw_paths():
    client, _ = make_client()
    client.get("/api/runs/abc123")
    client.get("/api/runs/def456")
    m = client.get("/metrics").text
    assert 'route="/api/runs/{run_id}"' in m
    assert "abc123" not in m, "raw IDs in labels would explode metric cardinality"


def test_metrics_token():
    client, _ = make_client(metrics_token="s3cret")
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer s3cret"}).status_code == 200
