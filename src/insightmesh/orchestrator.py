"""The orchestration graph.

    question
       |
    [guardrails: validate input]
       |
    Planner ............ structured Plan (Pydantic, JSON-schema constrained)
       |
    Specialists ........ parallel ToolAgents, each looping over its own MCP server's tools
       |
    Synthesizer ........ streamed answer with [E#] evidence citations
       |
    Critic ............. claim-by-claim verification -> pass | revise (+ follow-up tasks)
       |  ^
       |  '-- revise: optional extra specialist tasks, then re-synthesize (bounded rounds)
       v
    final answer + trace + usage/cost + groundedness score
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

import anthropic
from anthropic import AsyncAnthropic

from insightmesh.agents import SPECIALISTS, Critic, Planner, Synthesizer, ToolAgent, Verdict
from insightmesh.agents.planner import PlannedTask
from insightmesh.config import Settings
from insightmesh.context import Finding, RunContext, Turn
from insightmesh.guardrails import scrub_secrets, validate_question
from insightmesh.llm import LLM, BudgetExceeded, RefusalError, UsageMeter
from insightmesh.mcp_client import MCPHub
from insightmesh.tracing import Listener, Tracer


@dataclass
class RunResult:
    run_id: str
    question: str
    answer: str
    status: str                       # ok | degraded | refused | error
    plan: dict[str, Any] | None
    findings: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    verdict: dict[str, Any] | None
    usage: dict[str, Any]
    duration_ms: int
    agents_used: list[str] = field(default_factory=list)
    tool_calls: int = 0
    revisions: int = 0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SessionStore:
    """In-memory conversation memory (swap for Redis/Postgres in production)."""

    def __init__(self, max_turns: int = 10):
        self._sessions: dict[str, list[Turn]] = {}
        self.max_turns = max_turns

    def get(self, session_id: str | None) -> list[Turn]:
        return list(self._sessions.get(session_id, [])) if session_id else []

    def append(self, session_id: str | None, turn: Turn) -> None:
        if session_id:
            turns = self._sessions.setdefault(session_id, [])
            turns.append(turn)
            del turns[: -self.max_turns]


class Orchestrator:
    def __init__(self, settings: Settings, hub: MCPHub, client: AsyncAnthropic | None = None,
                 llm_factory: Callable[[UsageMeter], LLM] | None = None):
        self.settings = settings
        self.hub = hub
        self.sessions = SessionStore()
        self._client = client
        self._llm_factory = llm_factory or self._default_llm
        self._specialist_context: dict[str, str] | None = None

    def _default_llm(self, meter: UsageMeter) -> LLM:
        if self._client is None:
            self._client = AsyncAnthropic(max_retries=4)
        return LLM(self.settings, self._client, meter)

    async def _load_specialist_context(self) -> dict[str, str]:
        """Preload MCP *resources* (schema, SLA targets) into specialist system prompts, once."""
        if self._specialist_context is None:
            ctx: dict[str, str] = {}
            for spec in SPECIALISTS.values():
                texts = []
                for uri in spec.context_resources:
                    try:
                        texts.append(await self.hub.read_resource(spec.server, uri))
                    except Exception:
                        pass
                if any(texts):
                    ctx[spec.name] = "\n\n".join(t for t in texts if t)
            self._specialist_context = ctx
        return self._specialist_context

    # ------------------------------------------------------------------ main entry point
    async def ask(self, question: str, session_id: str | None = None,
                  listeners: list[Listener] | None = None) -> RunResult:
        run_id = uuid.uuid4().hex[:12]
        tracer = Tracer(run_id, listeners)
        meter = UsageMeter()
        ctx = RunContext(run_id=run_id, question=question, settings=self.settings, llm=self._llm_factory(meter),
                         hub=self.hub, tracer=tracer, history=self.sessions.get(session_id),
                         specialist_context=await self._load_specialist_context())
        plan_dict: dict[str, Any] | None = None
        findings: list[Finding] = []
        verdict: Verdict | None = None
        answer, status, error, revisions = "", "ok", None, 0
        try:
            ctx.question = validate_question(question, self.settings.max_question_chars)
            tracer.emit("run_started", question=ctx.question, session_id=session_id,
                        servers=self.hub.servers(), model=self.settings.model)

            async with tracer.span("plan"):
                plan = await Planner().plan(ctx)
            plan_dict = plan.model_dump()
            tracer.emit("plan", **plan_dict)

            if not plan.tasks:
                answer = plan.direct_answer or "I could not find a way to answer that with the available data sources."
                tracer.emit("answer_delta", text=answer)
            else:
                findings = await self._run_tasks(ctx, plan.tasks)
                answer = await self._synthesize(ctx, findings)
                while True:
                    async with tracer.span("critic"):
                        verdict = await Critic().review(ctx, answer)
                    tracer.emit("critic", round=revisions, **verdict.model_dump())
                    if verdict.verdict == "pass" or revisions >= self.settings.max_rounds:
                        break
                    revisions += 1
                    tracer.emit("revision", round=revisions, reason=verdict.summary)
                    follow_ups = [PlannedTask(id=f"R{revisions}.{i + 1}", agent=t.agent, objective=t.objective,
                                              success_criteria="Fill the gap identified by the reviewer.")
                                  for i, t in enumerate(verdict.follow_up_tasks) if t.agent in SPECIALISTS][:2]
                    if follow_ups:
                        findings += await self._run_tasks(ctx, follow_ups)
                    answer = await self._synthesize(ctx, findings, previous=answer, verdict=verdict)
        except BudgetExceeded as exc:
            status, error = "degraded", str(exc)
            tracer.emit("error", message=error, recoverable=True)
            answer = answer or self._fallback_answer(findings, error)
        except RefusalError as exc:
            status, error = "refused", str(exc)
            tracer.emit("error", message=error, recoverable=False)
            answer = "I can't help with that request."
        except ValueError as exc:  # input validation
            status, error = "error", str(exc)
            tracer.emit("error", message=error, recoverable=False)
            answer = f"Invalid request: {exc}"
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            status, error = "error", f"Claude API rejected the credentials: {exc}"
            tracer.emit("error", message=error, recoverable=False)
            answer = "The Claude API rejected the configured credentials. Check `ANTHROPIC_API_KEY` in your `.env`."
        except Exception as exc:  # last-resort safety net: never crash the server
            status, error = "error", f"{type(exc).__name__}: {exc}"
            if "authentication method" in str(exc):  # SDK found no credentials at all
                error = "No Claude API credentials found. Put ANTHROPIC_API_KEY=... in .env (see .env.example)."
            tracer.emit("error", message=error, recoverable=False)
            answer = answer or self._fallback_answer(findings, error)

        answer = scrub_secrets(answer)
        if status == "ok" and any(f.error for f in findings):
            status = "degraded"
        result = RunResult(
            run_id=run_id, question=question, answer=answer, status=status, plan=plan_dict,
            findings=[f.to_dict() for f in findings], evidence=[e.to_dict() for e in ctx.evidence.all()],
            verdict=verdict.model_dump() if verdict else None, usage=meter.snapshot(),
            duration_ms=tracer.elapsed_ms(), agents_used=sorted({f.agent for f in findings}),
            tool_calls=len(ctx.evidence.all()), revisions=revisions, error=error,
        )
        tracer.emit("final", answer=answer, status=status, usage=result.usage, duration_ms=result.duration_ms,
                    verdict=result.verdict, evidence=result.evidence, agents_used=result.agents_used,
                    tool_calls=result.tool_calls, revisions=revisions)
        tracer.save(self.settings.runs_dir, summary={k: v for k, v in result.to_dict().items() if k != "evidence"})
        if status in {"ok", "degraded"}:
            self.sessions.append(session_id, Turn(question=question, answer=answer))
        return result

    # ------------------------------------------------------------------ steps
    async def _run_tasks(self, ctx: RunContext, tasks: list[PlannedTask]) -> list[Finding]:
        semaphore = asyncio.Semaphore(self.settings.max_parallel_agents)

        async def run_one(task: PlannedTask) -> Finding:
            async with semaphore, ctx.tracer.span("agent", task_id=task.id, agent=task.agent):
                try:
                    return await ToolAgent(SPECIALISTS[task.agent]).run(
                        ctx, task.id, task.objective, task.success_criteria)
                except (BudgetExceeded, RefusalError):
                    raise
                except Exception as exc:  # one failing specialist must not sink the whole run
                    ctx.tracer.emit("agent_failed", task_id=task.id, agent=task.agent, error=str(exc))
                    return Finding(task_id=task.id, agent=task.agent, objective=task.objective, answer="",
                                   error=f"{type(exc).__name__}: {exc}")

        return list(await asyncio.gather(*(run_one(t) for t in tasks)))

    async def _synthesize(self, ctx: RunContext, findings: list[Finding], previous: str | None = None,
                          verdict: Verdict | None = None) -> str:
        ctx.tracer.emit("answer_reset")
        async with ctx.tracer.span("synthesize", revision=previous is not None):
            return await Synthesizer().write(
                ctx, findings, on_text=lambda t: ctx.tracer.emit("answer_delta", text=t),
                previous=previous, verdict=verdict)

    @staticmethod
    def _fallback_answer(findings: list[Finding], error: str) -> str:
        usable = [f for f in findings if f.answer]
        if not usable:
            return f"The run stopped before an answer could be produced ({error})."
        body = "\n\n".join(f"**{f.agent} - {f.objective}**\n{f.answer}" for f in usable)
        return f"_Partial result ({error}). Raw specialist findings:_\n\n{body}"
