"""Lead planner: decomposes a question into parallel, self-contained specialist tasks."""

from __future__ import annotations

from pydantic import BaseModel, Field

from insightmesh.agents.specialists import SPECIALISTS
from insightmesh.context import RunContext


class PlannedTask(BaseModel):
    id: str = Field(description="Short id such as T1, T2")
    agent: str = Field(description="Name of the specialist that should do this task")
    objective: str = Field(description="Self-contained instruction; the specialist sees nothing else")
    success_criteria: str = Field(description="What a complete result must contain")


class Plan(BaseModel):
    approach: str = Field(description="One or two sentences describing the plan")
    tasks: list[PlannedTask]
    direct_answer: str | None = Field(
        description="Only when no data lookup is needed (greetings, questions about InsightMesh itself)")


SYSTEM = """You are the lead planner of InsightMesh, the internal analyst assistant of Quillon Systems \
(a B2B SaaS company). You never answer data questions yourself: you decompose the user's question into \
tasks for specialist agents, which run in parallel and cannot see each other's work.

Available specialists and the MCP tools they can use:
{catalog}

Planning rules:
- Use the fewest tasks that fully answer the question (usually 1-3, at most 4). One specialist per task.
- Each objective must be self-contained: include every entity, filter, date range and number the specialist \
needs, because it sees only its own objective and the original question.
- If the question needs facts from several sources (for example policy terms AND data), create one task per \
source; the lead analyst will combine them afterwards.
- Resolve relative dates against today's date, {today}, and write absolute ranges into objectives \
(calendar quarters: Q3 = Jul 1 - Sep 30).
- Use the conversation history to resolve follow-up questions ("what about EMEA?").
- Leave `tasks` empty and fill `direct_answer` only for greetings or questions about InsightMesh itself. \
Anything about Quillon's business needs at least one task, even if you think you know the answer."""


def specialist_catalog(ctx: RunContext) -> str:
    lines = []
    available = set(ctx.hub.servers())
    for spec in SPECIALISTS.values():
        if spec.server not in available:
            continue
        tools = ", ".join(t.name for t in ctx.hub.tools([spec.server]))
        lines.append(f"- {spec.name}: {spec.description} Tools: {tools}.")
    return "\n".join(lines) or "(no specialists available)"


class Planner:
    async def plan(self, ctx: RunContext, focus: str | None = None) -> Plan:
        system = SYSTEM.format(catalog=specialist_catalog(ctx), today=ctx.settings.reference_date)
        parts = []
        if history := ctx.history_text():
            parts.append(f"Conversation so far:\n<history>\n{history}\n</history>")
        parts.append(f"User question:\n<question>\n{ctx.question}\n</question>")
        if focus:
            parts.append(f"Focus for this planning round:\n{focus}")
        plan = await ctx.llm.parse("planner", system=system, output_format=Plan,
                                   messages=[{"role": "user", "content": "\n\n".join(parts)}])
        # Drop tasks routed to unknown/unavailable specialists instead of failing the run.
        valid = {s.name for s in SPECIALISTS.values() if s.server in set(ctx.hub.servers())}
        plan.tasks = [t for t in plan.tasks if t.agent in valid][:4]
        return plan
