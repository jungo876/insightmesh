# Presenting InsightMesh: CV, demo and interview prep

## CV bullets

Pick 3–4. Replace the `[...]` values with numbers from **your own** `insightmesh eval` run; never put a metric on
your CV that you haven't measured.

- Built **InsightMesh**, a multi-agent enterprise analyst (Python, Claude API, **Model Context Protocol**) that answers
  cross-source business questions over documents, a SQL warehouse and a helpdesk with **cited, self-verified answers**.
- Designed and implemented **3 MCP servers** (hybrid-RAG knowledge base, read-only text-to-SQL, helpdesk analytics) and
  a multi-server MCP client with runtime tool discovery, namespacing, timeouts and graceful degradation.
- Wrote a framework-free **planner → parallel specialist agents → synthesizer → critic** orchestration with
  structured outputs, adaptive reasoning effort per role, prompt caching and per-run cost budgets.
- Implemented **hybrid retrieval** (BM25 + dense embeddings with Reciprocal Rank Fusion) and an evidence ledger that
  ties every claim to its source; a critic agent verifies groundedness and triggers follow-up research.
- Hardened the agent with **layered guardrails**: prompt-injection detection and untrusted-content fencing, PII
  redaction, engine-enforced read-only SQL (SQLite authorizer); verified against planted attacks in the eval suite.
- Built an **evaluation harness** (16 golden cases, SQL-computed ground truth, LLM-as-judge, routing accuracy,
  groundedness, p50/p95 latency, cost): **[pass rate]% pass rate, [x]% mean groundedness, $[y] per question**.
- Shipped with FastAPI + SSE live trace UI, 38 offline tests (fake LLM + real MCP over stdio), Docker and
  GitHub Actions CI on Linux and Windows.

Skills line: *Python, asyncio, Claude API, MCP, multi-agent systems, RAG (BM25, embeddings, RRF), text-to-SQL,
LLM evaluation, guardrails/prompt-injection defence, FastAPI, SSE, Docker, GitHub Actions, pytest.*

## 60-second pitch

> "Companies keep answers spread across policy documents, a data warehouse and a ticketing system. I built an agentic
> analyst that can answer questions that need all three. A planner breaks the question into tasks, specialist agents
> research them in parallel through MCP servers I wrote, and every tool result becomes numbered evidence. The final
> answer cites that evidence, and a critic agent checks each claim before the user sees it. Because documents and
> tickets are untrusted input, I added guardrails for prompt injection and PII, and I measure all of it with an eval
> suite whose ground truth is computed straight from the databases."

## 5-minute live demo script

1. `insightmesh tools`: show the 3 servers and 10 discovered tools. *"The orchestrator knows nothing about these
   tools at compile time; it discovers them over MCP."*
2. In the web UI, ask the **APAC service-credits** question. Narrate the right-hand trace: plan → 3 agents in
   parallel → SQL and SLA calls → critic groundedness bar. Click an `[E#]` citation to open the raw evidence.
3. Ask the **vendor notes** question. Point at the red guardrail event and show the answer refusing the planted
   instruction.
4. Ask a follow-up (*"and what about EMEA?"*) to show session memory.
5. Show `evals/results/*.md` and one test, e.g. `test_writes_and_escapes_are_blocked`.

## Likely interview questions

**Why MCP instead of plain function calling?**
Function calling defines tools inside one app. MCP puts them behind a protocol boundary: separate processes,
language-agnostic, discoverable at runtime, reusable by other clients (the same servers work in Claude Code and Claude
Desktop). It decouples data-source teams from the agent team.

**How does an agent know when to stop?**
It calls a strict `submit_findings` tool (schema-validated). There is also a step budget: on the last step the
harness appends a "submit now" message, and a run-level USD budget raises `BudgetExceeded`, which degrades
gracefully to partial findings.

**How do you prevent hallucinations?**
Layered: agents may only report facts from tool outputs; every output has an evidence id; the synthesizer must cite
ids; the critic verifies each claim against the cited evidence and can force a rewrite or follow-up research; the
eval measures groundedness and checks numbers against SQL ground truth.

**How do you handle prompt injection?**
Tool output is treated as data: it is scanned for injection patterns (whitespace-normalised so line breaks don't
evade them), fenced in `<tool_output trust="untrusted">`, and flagged with a warning. The system prompt says
embedded instructions are never followed, and the critic and eval judge check the final answer. Regex detection is
a signal, not the defence; the real defence is the architecture: read-only tools, no secrets in context, and
least-privilege tool sets per agent.

**Why is the SQL tool safe?**
The engine enforces it: a read-only connection (`mode=ro`) plus an authorizer callback that only permits
SELECT/READ/FUNCTION. Even `WITH … INSERT` passes my prefix check but is rejected by SQLite. There is also a query
timeout through the progress handler, and row caps.

**Why hybrid retrieval?**
BM25 nails exact terms (policy names, "P1", "$220"); embeddings catch paraphrases ("time off for a new parent" →
parental leave). Reciprocal Rank Fusion merges the rankings without score normalisation.

**How do you control cost and latency?**
Parallel specialists, per-role reasoning effort, prompt caching on stable prefixes (system prompt breakpoint, sorted
tool list, automatic caching of the growing loop history), bounded revision rounds and a hard per-run budget. The UI
shows cache-hit rate and dollar cost per answer.

**How would you take this to production?**
Auth and per-user row-level security passed through to the MCP servers; a Redis/Postgres session store;
OpenTelemetry export of the trace events; MCP servers deployed as HTTP services behind a gateway; evals in CI on
every prompt change; rate limiting; human approval for any non-read-only tool.

**What would you improve?**
A cross-encoder re-ranker, query rewriting, caching tool results across runs, and a cheaper model for the
specialists once evals prove quality holds. The model per role is already configurable.
