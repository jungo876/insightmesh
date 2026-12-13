"""Structured run tracing.

Every step of a run (plan, agent start/finish, tool call, guardrail hit, critic verdict, token
usage) is emitted as a JSON event. Listeners receive events live - the web UI streams them over
Server-Sent Events, the CLI renders them with Rich - and the full trace is persisted to
``runs/<run_id>.json`` for replay, debugging and offline evaluation.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)
Listener = Callable[[dict[str, Any]], None]


class Tracer:
    def __init__(self, run_id: str, listeners: list[Listener] | None = None):
        self.run_id = run_id
        self.started = time.time()
        self._t0 = time.perf_counter()
        self.events: list[dict[str, Any]] = []
        self.listeners: list[Listener] = list(listeners or [])

    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self._t0) * 1000)

    def emit(self, type_: str, **data: Any) -> dict[str, Any]:
        event = {"type": type_, "run_id": self.run_id, "t_ms": self.elapsed_ms(), **data}
        self.events.append(event)
        for listener in self.listeners:
            try:
                listener(event)
            except Exception:  # a broken listener must never break the run
                log.exception("trace listener failed")
        return event

    @asynccontextmanager
    async def span(self, name: str, **attrs: Any):
        start = time.perf_counter()
        self.emit("span_start", span=name, **attrs)
        status = "ok"
        try:
            yield
        except BaseException:
            status = "error"
            raise
        finally:
            self.emit("span_end", span=name, status=status,
                      duration_ms=int((time.perf_counter() - start) * 1000), **attrs)

    def save(self, runs_dir: Path, summary: dict[str, Any] | None = None) -> Path:
        runs_dir.mkdir(parents=True, exist_ok=True)
        path = runs_dir / f"{self.run_id}.json"
        payload = {"run_id": self.run_id, "started": self.started, "summary": summary or {},
                   "events": self.events}
        path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        return path
