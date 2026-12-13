"""Per-run shared state: evidence ledger, findings, conversation memory."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from insightmesh.config import Settings
from insightmesh.llm import LLM
from insightmesh.mcp_client import MCPHub
from insightmesh.tracing import Tracer


@dataclass
class Evidence:
    """One tool result. Every factual claim in the final answer must cite one of these by id."""

    id: str
    agent: str
    server: str
    tool: str
    arguments: dict[str, Any]
    content: str
    is_error: bool = False
    flags: list[str] = field(default_factory=list)
    redactions: dict[str, int] = field(default_factory=dict)

    def excerpt(self, max_chars: int = 2500) -> str:
        body = self.content if len(self.content) <= max_chars else self.content[:max_chars] + "\n...[truncated]"
        flag = f" | GUARDRAIL FLAGS: {', '.join(self.flags)}" if self.flags else ""
        return f"[{self.id}] {self.server}.{self.tool}({_short_args(self.arguments)}){flag}\n{body}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _short_args(args: dict[str, Any]) -> str:
    text = ", ".join(f"{k}={v!r}" for k, v in args.items())
    return text if len(text) <= 160 else text[:157] + "..."


class EvidenceLedger:
    def __init__(self) -> None:
        self._items: dict[str, Evidence] = {}

    def add(self, **kwargs: Any) -> Evidence:
        ev = Evidence(id=f"E{len(self._items) + 1}", **kwargs)
        self._items[ev.id] = ev
        return ev

    def get(self, evidence_id: str) -> Evidence | None:
        return self._items.get(evidence_id)

    def all(self) -> list[Evidence]:
        return list(self._items.values())

    def render(self, ids: list[str] | None = None, max_chars_each: int = 2500) -> str:
        items = [self._items[i] for i in ids if i in self._items] if ids else self.all()
        return "\n\n".join(e.excerpt(max_chars_each) for e in items if not e.is_error) or "(no evidence)"


@dataclass
class Finding:
    task_id: str
    agent: str
    objective: str
    answer: str
    key_facts: list[dict[str, Any]] = field(default_factory=list)
    confidence: str = "low"
    gaps: list[str] = field(default_factory=list)
    evidence_ids: list[str] = field(default_factory=list)
    error: str | None = None
    steps: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Turn:
    question: str
    answer: str


@dataclass
class RunContext:
    run_id: str
    question: str
    settings: Settings
    llm: LLM
    hub: MCPHub
    tracer: Tracer
    evidence: EvidenceLedger = field(default_factory=EvidenceLedger)
    history: list[Turn] = field(default_factory=list)
    specialist_context: dict[str, str] = field(default_factory=dict)  # name -> MCP resource text

    def history_text(self, max_turns: int = 3, max_chars: int = 1500) -> str:
        if not self.history:
            return ""
        turns = self.history[-max_turns:]
        return "\n\n".join(f"User: {t.question}\nAssistant: {t.answer[:max_chars]}" for t in turns)
