"""FastAPI service: streams every agent step to the browser over Server-Sent Events."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import math
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from insightmesh import __version__
from insightmesh.agents import SPECIALISTS
from insightmesh.config import get_settings
from insightmesh.dashboard import build_dashboard
from insightmesh.mcp_client import MCPHub, load_server_configs
from insightmesh.ops import SECURITY_HEADERS, Ops, client_key, log_access, new_request_id, request_id_var
from insightmesh.orchestrator import Orchestrator
from insightmesh.seed import seed

log = logging.getLogger("insightmesh.api")
WEB_DIR = Path(__file__).parent / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    seed(settings.data_dir)  # no-op when the databases already exist
    hub = MCPHub(load_server_configs(settings.mcp_config, {"INSIGHTMESH_DATA_DIR": str(settings.data_dir)}),
                 call_timeout_s=settings.tool_timeout_s, log_dir=settings.runs_dir / "logs")
    await hub.start()
    app.state.settings, app.state.hub = settings, hub
    app.state.ops = Ops.from_settings(settings)
    app.state.orchestrator = Orchestrator(settings, hub)
    log.info("InsightMesh ready - MCP servers up: %s", hub.servers())
    try:
        yield
    finally:
        await hub.close()


app = FastAPI(title="InsightMesh", version=__version__, lifespan=lifespan)


@app.middleware("http")
async def request_context(request: Request, call_next):
    """Request ID, security headers, a JSON access log line and per-route metrics."""
    rid = new_request_id(request.headers.get("x-request-id"))
    token = request_id_var.set(rid)
    start = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = rid
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        return response
    finally:
        elapsed = time.perf_counter() - start
        route_obj = request.scope.get("route")
        route = getattr(route_obj, "path", "unmatched")  # template, e.g. /api/runs/{run_id}
        ops: Ops | None = getattr(request.app.state, "ops", None)
        if ops is not None:
            ops.metrics.http_requests.labels(request.method, route, str(status)).inc()
            ops.metrics.http_latency.labels(route).observe(elapsed)
        log_access(request.method, route, status, elapsed * 1000,
                   request.client.host if request.client else "-")
        request_id_var.reset(token)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=64)


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/live")
async def live() -> dict:
    """Liveness: the process is up. Deliberately checks nothing else, so a slow MCP
    server never gets the container restarted."""
    return {"status": "ok"}


@app.get("/metrics", include_in_schema=False)
async def metrics(request: Request) -> Response:
    ops: Ops = app.state.ops
    if ops.metrics_token:
        given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(given, ops.metrics_token):
            raise HTTPException(401, "metrics token required")
    ops.metrics.in_flight.set(ops.slots.in_use)
    return Response(generate_latest(ops.metrics.registry), media_type=CONTENT_TYPE_LATEST)


@app.get("/api/health")
async def health() -> dict:
    hub: MCPHub = app.state.hub
    servers = {s["name"]: s["status"] for s in hub.status()}
    return {"status": "ok" if all(v == "up" for v in servers.values()) else "degraded",
            "version": __version__, "mcp_servers": servers}


@app.get("/api/catalog")
async def catalog() -> dict:
    s = app.state.settings
    return {
        "model": s.model,
        "servers": app.state.hub.status(),
        "specialists": [{"name": sp.name, "title": sp.title, "server": sp.server, "description": sp.description}
                        for sp in SPECIALISTS.values()],
    }


def _refuse(ops: Ops, reason: str, status: int, message: str, retry_after: float) -> HTTPException:
    ops.metrics.rejected.labels(reason).inc()
    return HTTPException(status, {"error": reason, "message": message},
                         headers={"Retry-After": str(max(1, math.ceil(retry_after)))})


@app.post("/api/ask")
async def ask(req: AskRequest, request: Request) -> StreamingResponse:
    ops: Ops = app.state.ops
    orchestrator: Orchestrator = app.state.orchestrator

    # Cheapest check first. Each guard refuses with a Retry-After the client can honour.
    who = client_key(request.client.host if request.client else None,
                     request.headers.get("x-forwarded-for"), ops.trusted_hops)
    if (wait := ops.limiter.check(who)) is not None:
        raise _refuse(ops, "rate_limited", 429, "Too many questions. Please wait a moment.", wait)
    reservation = ops.run_reservation_usd
    if not ops.spend.reserve(reservation):
        raise _refuse(ops, "daily_budget", 503, "The demo's daily budget is used up. It resets at 00:00 UTC.",
                      ops.spend.seconds_until_reset())
    if not ops.slots.try_acquire():
        ops.spend.settle(reservation, 0.0)  # nothing ran: give the reservation back
        raise _refuse(ops, "busy", 503, "All agent slots are busy. Please retry shortly.", 5)

    queue: asyncio.Queue = asyncio.Queue()
    ops.metrics.in_flight.set(ops.slots.in_use)

    async def run() -> None:
        started = time.perf_counter()
        try:
            result = await orchestrator.ask(req.question, req.session_id, listeners=[queue.put_nowait])
            cost = float((result.usage or {}).get("cost_usd") or 0.0)
            ops.spend.settle(reservation, cost)  # a cancelled run keeps its reservation
            ops.metrics.cost.inc(cost)
            ops.metrics.runs.labels(result.status).inc()
        except asyncio.CancelledError:
            ops.metrics.runs.labels("cancelled").inc()
            raise
        except Exception as exc:  # pragma: no cover - orchestrator already catches
            ops.metrics.runs.labels("error").inc()
            queue.put_nowait({"type": "error", "message": str(exc)})
        finally:
            ops.slots.release()
            ops.metrics.in_flight.set(ops.slots.in_use)
            ops.metrics.run_seconds.observe(time.perf_counter() - started)
            queue.put_nowait(None)

    task = asyncio.create_task(run())

    async def events():
        try:
            while (event := await queue.get()) is not None:
                yield f"event: {event['type']}\ndata: {json.dumps(event, default=str)}\n\n"
        finally:
            if not task.done():  # client disconnected: stop spending tokens
                task.cancel()

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/dashboard")
async def dashboard() -> dict:
    return await asyncio.to_thread(build_dashboard, app.state.settings.data_dir)


@app.get("/api/runs")
async def list_runs(limit: int = 50) -> list[dict]:
    runs_dir: Path = app.state.settings.runs_dir
    files = sorted(runs_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    out = []
    for f in files:
        try:
            s = json.loads(f.read_text(encoding="utf-8")).get("summary", {})
        except (OSError, ValueError):
            continue
        out.append({"run_id": s.get("run_id", f.stem), "question": s.get("question"), "status": s.get("status"),
                    "duration_ms": s.get("duration_ms"), "cost_usd": (s.get("usage") or {}).get("cost_usd"),
                    "groundedness": (s.get("verdict") or {}).get("groundedness"),
                    "agents_used": s.get("agents_used"), "tool_calls": s.get("tool_calls"),
                    "started": f.stat().st_mtime})
    return out


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str) -> dict:
    if not run_id.isalnum():
        raise HTTPException(400, "invalid run id")
    path = app.state.settings.runs_dir / f"{run_id}.json"
    if not path.exists():
        raise HTTPException(404, "run not found")
    return json.loads(path.read_text(encoding="utf-8"))
