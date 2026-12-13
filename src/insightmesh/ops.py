"""Production guards for the public API.

Every ``/api/ask`` call starts a multi-agent run that spends real money (up to
``run_budget_usd``), so the service protects itself in layers, cheapest check first:

1. **Rate limit** per client (token bucket): stops one caller from flooding the API.
2. **Daily spend cap** (reserve, then settle): bounds the total bill per UTC day.
3. **Concurrency cap**: bounds how many runs, and their MCP tool loops, execute at once.

Plus the plumbing an operator needs: request IDs, JSON access logs, security headers
and Prometheus metrics.

The limiter and spend guard keep state in process memory. That is correct for one
replica, which is how this app is deployed. With several replicas, move both to Redis
(the token bucket maps onto a Lua script; the spend guard onto INCRBYFLOAT with a TTL).
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from threading import Lock

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
access_log = logging.getLogger("insightmesh.access")
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    # The UI is one HTML file with an inline script and two pinned libraries from jsDelivr.
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
}


def new_request_id(incoming: str | None) -> str:
    """Reuse a caller's X-Request-ID if it is safe to log, otherwise mint one."""
    if incoming and _VALID_REQUEST_ID.match(incoming):
        return incoming
    return uuid.uuid4().hex


def client_key(client_host: str | None, forwarded_for: str | None, trusted_hops: int) -> str:
    """Identify the caller for rate limiting.

    Each proxy *appends* the address it saw to X-Forwarded-For, so everything left of
    the entries our own proxies added is client-controlled and can be forged. With N
    trusted proxies the caller is the N-th entry from the right. With 0 (the default)
    the header is ignored and the socket peer is used. Too few hops makes users share a
    bucket (stricter); it never lets a client pick its own identity.
    """
    if trusted_hops > 0 and forwarded_for:
        chain = [p.strip() for p in forwarded_for.split(",") if p.strip()]
        if len(chain) >= trusted_hops:
            return chain[-trusted_hops]
    return client_host or "unknown"


# --- Rate limiting -----------------------------------------------------------------------

@dataclass
class _Bucket:
    tokens: float
    updated: float


class RateLimiter:
    """Token bucket per key: ``burst`` requests at once, refilled at ``per_minute``.

    ``check`` returns ``None`` when the request may proceed, or the number of seconds
    until the next token, for the Retry-After header.
    """

    def __init__(self, per_minute: float, burst: int, clock: Callable[[], float] = time.monotonic,
                 max_keys: int = 10_000) -> None:
        self.enabled = per_minute > 0
        self.rate = per_minute / 60.0
        self.burst = max(1, burst)
        self.clock = clock
        self.max_keys = max_keys
        self._buckets: dict[str, _Bucket] = {}
        self._lock = Lock()

    def check(self, key: str) -> float | None:
        if not self.enabled:
            return None
        now = self.clock()
        with self._lock:
            b = self._buckets.get(key)
            if b is None:
                if len(self._buckets) >= self.max_keys:
                    self._evict_full(now)
                b = self._buckets[key] = _Bucket(tokens=float(self.burst), updated=now)
            b.tokens = min(self.burst, b.tokens + (now - b.updated) * self.rate)
            b.updated = now
            if b.tokens >= 1:
                b.tokens -= 1
                return None
            return (1 - b.tokens) / self.rate

    def _evict_full(self, now: float) -> None:
        """Drop buckets that have refilled completely: they carry no state worth keeping."""
        full_after = self.burst / self.rate
        for k in [k for k, b in self._buckets.items() if now - b.updated >= full_after]:
            del self._buckets[k]
        if len(self._buckets) >= self.max_keys:  # still full: drop the stalest half
            for k, _ in sorted(self._buckets.items(), key=lambda kv: kv[1].updated)[: self.max_keys // 2]:
                del self._buckets[k]


# --- Spend cap ---------------------------------------------------------------------------

def _utc_today() -> date:
    return datetime.now(UTC).date()


class SpendGuard:
    """Caps LLM spend per UTC day.

    A run's final cost is only known when it ends, and a client can disconnect (which
    cancels the run) before then. So each run first *reserves* its worst case
    (``run_budget_usd``) and later *settles* to the real cost. A run that never settles
    keeps its reservation, which errs on the side of spending less.
    """

    def __init__(self, daily_budget_usd: float, today: Callable[[], date] = _utc_today) -> None:
        self.enabled = daily_budget_usd > 0
        self.budget = daily_budget_usd
        self.today = today
        self._day = today()
        self._committed = 0.0   # settled runs
        self._reserved = 0.0    # runs in flight, at their worst case
        self._lock = Lock()

    def _roll(self) -> None:
        if (d := self.today()) != self._day:
            self._day, self._committed, self._reserved = d, 0.0, 0.0

    def reserve(self, amount: float) -> bool:
        if not self.enabled:
            return True
        with self._lock:
            self._roll()
            if self._committed + self._reserved + amount > self.budget:
                return False
            self._reserved += amount
            return True

    def settle(self, reserved: float, actual: float) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._roll()
            self._reserved = max(0.0, self._reserved - reserved)
            self._committed += max(0.0, actual)

    def spent_today(self) -> float:
        with self._lock:
            self._roll()
            return self._committed

    def seconds_until_reset(self) -> int:
        now = datetime.now(UTC)
        midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
        return max(1, math.ceil((midnight - now).total_seconds()))


# --- Concurrency cap ---------------------------------------------------------------------

class RunSlots:
    """A non-blocking counter of in-flight runs. Excess requests are refused (503) at
    once rather than queued, so a client never waits silently behind a backlog."""

    def __init__(self, limit: int) -> None:
        self.limit = max(1, limit)
        self.in_use = 0
        self._lock = Lock()

    def try_acquire(self) -> bool:
        with self._lock:
            if self.in_use >= self.limit:
                return False
            self.in_use += 1
            return True

    def release(self) -> None:
        with self._lock:
            self.in_use = max(0, self.in_use - 1)


# --- Metrics -----------------------------------------------------------------------------

class Metrics:
    """Prometheus metrics on a private registry, so tests can build fresh apps."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        r = self.registry
        self.http_requests = Counter("insightmesh_http_requests_total", "HTTP requests",
                                     ["method", "route", "status"], registry=r)
        self.http_latency = Histogram("insightmesh_http_request_duration_seconds",
                                      "Time to response headers", ["route"], registry=r,
                                      buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5))
        self.runs = Counter("insightmesh_runs_total", "Agent runs by final status", ["status"], registry=r)
        self.rejected = Counter("insightmesh_ask_rejected_total", "Refused /api/ask calls",
                                ["reason"], registry=r)
        self.in_flight = Gauge("insightmesh_runs_in_flight", "Agent runs executing now", registry=r)
        self.run_seconds = Histogram("insightmesh_run_duration_seconds", "End-to-end agent run time",
                                     registry=r, buckets=(1, 2.5, 5, 10, 20, 30, 60, 120, 300))
        self.cost = Counter("insightmesh_llm_cost_usd_total", "LLM spend in USD", registry=r)


@dataclass
class Ops:
    limiter: RateLimiter
    spend: SpendGuard
    slots: RunSlots
    metrics: Metrics
    run_reservation_usd: float
    trusted_hops: int
    metrics_token: str | None

    @classmethod
    def from_settings(cls, s) -> Ops:
        return cls(
            limiter=RateLimiter(s.rate_limit_per_minute, s.rate_limit_burst),
            spend=SpendGuard(s.daily_budget_usd),
            slots=RunSlots(s.max_concurrent_runs),
            metrics=Metrics(),
            run_reservation_usd=s.run_budget_usd,
            trusted_hops=s.trusted_proxy_hops,
            metrics_token=s.metrics_token,
        )


def log_access(method: str, route: str, status: int, duration_ms: float, client: str) -> None:
    access_log.info(json.dumps({
        "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "request_id": request_id_var.get(), "method": method, "route": route,
        "status": status, "duration_ms": round(duration_ms, 1), "client": client,
    }))
