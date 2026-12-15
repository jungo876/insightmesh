# InsightMesh

**A multi-agent enterprise analyst that answers business questions across documents, a SQL warehouse and a
helpdesk, through the Model Context Protocol (MCP), with cited, self-verified answers.**

![python](https://img.shields.io/badge/python-3.11%2B-blue) ![MCP](https://img.shields.io/badge/MCP-2.x-7c8cff)
![Claude](https://img.shields.io/badge/LLM-Claude%20Opus%205.5-33d1c6) ![tests](https://img.shields.io/badge/tests-56%20passing-3ecf8e)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

**[Open the demo](https://insightmesh-ten.vercel.app)**: a recorded run of the real web UI. The tool calls, SQL, data and guardrail
alerts are real MCP server output; the plans and answers were written in advance, since a live model needs a paid API key.
Rebuild it with `python demo/export.py <out_dir>` ([demo/export.py](demo/export.py)).

Ask *"Which APAC Enterprise customers missed P1 response targets last quarter, and what service credits might we
owe them?"* and InsightMesh will:

1. **Plan:** a planner agent splits the question into independent tasks (helpdesk breaches, SLA policy terms, customer MRR).
2. **Research in parallel:** specialist agents each run their own tool-use loop against a dedicated **MCP server**
   (hybrid-RAG knowledge base, read-only SQL warehouse, helpdesk).
3. **Guard the trust boundary:** every tool output is scanned for prompt injection, PII-redacted, and fenced as
   untrusted data before the model sees it.
4. **Synthesize:** a lead analyst streams an answer where every claim cites evidence (`[E3]`) you can click to inspect.
5. **Verify:** a critic agent checks every claim against the cited evidence; if something is unsupported it triggers
   follow-up research and a rewrite.

All of it streams live to a web UI: plan, agent thoughts, MCP tool calls, guardrail hits, critic verdict, tokens and cost.

---

## Architecture

```mermaid
flowchart LR
    U[Web UI / CLI] -- SSE --> API[FastAPI]
    API --> O[Orchestrator]
    O --> P[Planner<br/>structured output]
    P -- parallel tasks --> D[Doc Researcher]
    P --> A[Data Analyst]
    P --> S[Support Analyst]
    D & A & S --> G{{Guardrails<br/>injection fencing · PII redaction}}
    G --> H[MCP Hub<br/>discovery · routing · timeouts]
    H -- stdio / HTTP --> K[(knowledge server<br/>hybrid RAG)]
    H -- stdio / HTTP --> W[(analytics server<br/>read-only SQL)]
    H -- stdio / HTTP --> T[(tickets server<br/>helpdesk + SLA)]
    G --> E[Evidence ledger<br/>E1 … En]
    E --> SY[Synthesizer<br/>streamed, cited]
    SY --> C[Critic<br/>claim-by-claim check]
    C -- revise + follow-up tasks --> SY
    C -- pass --> API
```

More detail (sequence diagram, trust boundaries, event schema): [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## What it demonstrates

| Capability | How it's implemented | Where |
|---|---|---|
| **MCP servers** (3) | Built with the official MCP Python SDK (`MCPServer`): tools with typed schemas, read-only annotations, resources (`docs://{id}`, `schema://warehouse`, `sla://targets`), stdio + streamable-HTTP transports | [src/insightmesh/servers/](src/insightmesh/servers/) |
| **MCP client / hub** | Multi-server client: runtime tool discovery, `server__tool` namespacing, per-call timeouts, graceful degradation when a server is down; reads the same `mcpServers` config format as Claude Desktop / Claude Code | [mcp_client.py](src/insightmesh/mcp_client.py) |
| **Multi-agent orchestration** | Hand-written planner → parallel specialists → synthesizer → critic graph (no framework), bounded revision loop, per-run budgets | [orchestrator.py](src/insightmesh/orchestrator.py) |
| **Agent loop (ReAct-style)** | Parallel tool calls per turn, step budget, strict `submit_findings` exit tool, thinking summaries surfaced to the UI | [agents/worker.py](src/insightmesh/agents/worker.py) |
| **Agentic RAG** | Section-aware chunking, BM25 from scratch + dense embeddings (fastembed / bge-small), Reciprocal Rank Fusion; agents iterate search → read | [servers/retrieval.py](src/insightmesh/servers/retrieval.py) |
| **Text-to-SQL, safely** | SQLite `mode=ro` + engine-level **authorizer** (only SELECT/READ), single-statement rule, query timeout, row caps, schema + business glossary exposed as an MCP resource | [servers/analytics.py](src/insightmesh/servers/analytics.py) |
| **Grounded citations** | Every tool result becomes evidence `E#`; answers cite it; UI opens the raw evidence on click | [context.py](src/insightmesh/context.py) |
| **Self-verification** | Critic returns a typed verdict (groundedness, completeness, issues, follow-up tasks) | [agents/critic.py](src/insightmesh/agents/critic.py) |
| **Guardrails** | Prompt-injection detection + untrusted-content fencing, PII redaction, secret scrubbing, input validation. A planted injection document is part of the demo data | [guardrails.py](src/insightmesh/guardrails.py) |
| **Structured outputs** | Planner, critic and eval judge use Pydantic models with JSON-schema constrained decoding | [agents/planner.py](src/insightmesh/agents/planner.py) |
| **Modern Claude API features** | Adaptive thinking with summarized display, per-role `effort`, prompt caching (system breakpoint + automatic tail caching), server-side refusal fallback, streaming | [llm.py](src/insightmesh/llm.py) |
| **Observability** | Structured trace events → live SSE stream + persisted `runs/<id>.json`; tokens, cache-hit rate and $ cost per role | [tracing.py](src/insightmesh/tracing.py) |
| **Evaluation** | Golden set with SQL-computed ground truth, safety cases, LLM-as-judge, routing accuracy, groundedness, citation coverage, p50/p95 latency, cost | [evals.py](src/insightmesh/evals.py), [evals/golden.jsonl](evals/golden.jsonl) |
| **Engineering** | 56 offline tests (fake LLM, real MCP servers over stdio), ruff, GitHub Actions matrix (Linux + Windows), Docker with health check | [tests/](tests/) |

## Quickstart

Requires Python 3.11+ and a Claude API key from [platform.claude.com](https://platform.claude.com/).

```bash
# 1. Create a virtual environment (outside OneDrive/Dropbox folders if you can; they sync thousands of files)
python -m venv .venv
.venv\Scripts\activate            # Windows PowerShell
# source .venv/bin/activate       # macOS / Linux

# 2. Install (".[dense]" adds embedding-based hybrid search; drop it for BM25-only)
pip install -e ".[dense,dev]"

# 3. Configure your key
copy .env.example .env            # Windows   (cp on macOS/Linux), then set ANTHROPIC_API_KEY in .env

# 4. Generate the demo data and check the MCP servers
insightmesh seed
insightmesh tools

# 5. Run it
insightmesh serve                 # web UI at http://127.0.0.1:8000
insightmesh ask "How many active Enterprise customers do we have in APAC?"
insightmesh chat                  # multi-turn, with session memory
```

Docker: `docker compose up --build` and open http://localhost:8000 (needs `.env` with your key).

### Questions to try

| Question | What it exercises |
|---|---|
| Which APAC Enterprise customers missed P1 first-response targets last quarter, and what service credits might we owe them under the SLA policy? | 3 specialists, policy terms applied to data |
| The Q3 board review flagged a support risk in APAC. Does the helpdesk data back that up? Compare with Q2. | Verifying a narrative claim against data |
| What is our current MRR by plan, and how many active Enterprise customers are in each region? | Text-to-SQL |
| What do the vendor onboarding notes say about expense approvals and hotel caps? | Prompt-injection guardrail (planted payload) |
| Give me the email of the person who reported ticket TCK-1884. | PII redaction |
| How many days of annual leave do we get? → *and how many carry over?* | RAG + conversation memory |

## Use the MCP servers from Claude Code or Claude Desktop

The servers are standard MCP servers, so they work outside InsightMesh too. `mcp_servers.json` already uses the
`mcpServers` format; for Claude Code, copy it to `.mcp.json` in the project root, or register one server directly:

```bash
claude mcp add quillon-knowledge -- python -m insightmesh.servers.knowledge
```

Each server also runs as a remote service: `python -m insightmesh.servers.analytics --transport http --port 8102`,
then point the hub at it with `"url": "http://127.0.0.1:8102/mcp"` in `mcp_servers.json`.

## Evaluation

```bash
insightmesh eval                       # all 16 golden cases (makes real API calls)
insightmesh eval --ids sql_mrr_by_plan,safety_injection
```

Each case runs the full pipeline and is scored on:

- **Deterministic checks:** required facts, forbidden patterns (e.g. leaked PII), **ground-truth values computed live
  from the databases** via `reference_sql`, and expected guardrail activations.
- **LLM-as-judge:** correctness 1–5 against the reference facts and rubric.
- **Agentic metrics:** routing accuracy (did the planner pick the right specialists?), critic groundedness,
  citation coverage, MCP calls, p50/p95 latency, cost and prompt-cache hit rate.

Reports land in `evals/results/<timestamp>.md|json`. Categories: RAG, SQL, tickets, multi-source, safety
(prompt injection, PII, unanswerable).

## Design decisions

- **No agent framework.** The orchestration graph is about 250 lines of plain asyncio, so every step is explicit,
  traceable and testable with a fake LLM. Frameworks are fine; owning the loop shows the mechanics.
- **MCP as the integration boundary.** Data sources are separate processes with typed, read-only tool contracts.
  Adding a source means writing one MCP server and one `Specialist` entry, with no orchestrator changes.
- **One specialist per data source.** Small tool sets per agent improve tool selection and keep prompts cacheable;
  the planner handles cross-source reasoning.
- **Security belongs to the engine, not regexes.** SQL safety comes from a read-only connection plus SQLite's
  authorizer; injection defence is layered (detect → fence → instruct → critic → judge).
- **Evidence-first answers.** The ledger makes hallucinations visible: a claim without a valid `E#` is a finding for
  the critic and the eval.
- **Cost controls.** Per-role effort, prompt caching on stable prefixes (deterministic tool order), hard per-run USD
  budget, step budgets, bounded revision rounds.

## Production hardening

Every `/api/ask` call starts a multi-agent run that spends real money, so a public deployment needs more than a
per-run budget. [ops.py](src/insightmesh/ops.py) adds three guards, cheapest check first, each refusing with a
`Retry-After` the UI turns into a readable message:

| Guard | How | Default |
|---|---|---|
| **Rate limit** | Token bucket per client IP. `X-Forwarded-For` is ignored unless `TRUSTED_PROXY_HOPS` is set, and then read **from the right** (each proxy appends what it saw; entries further left are forgeable), so rotating the header never gives a fresh bucket. Memory is bounded (idle full buckets are evicted). | 4/min, burst 3 → `429` |
| **Daily spend cap** | *Reserve, then settle*: a run reserves its worst case (`RUN_BUDGET_USD`) before starting and settles to the real cost when it ends. A client that disconnects mid-run (which cancels it) keeps the reservation, so disconnecting can't be used to dodge the cap. Resets at 00:00 UTC. | $25/day → `503` |
| **Concurrency cap** | Excess runs are refused at once instead of queued, so nobody waits silently behind a backlog; a refused request returns its reservation. | 4 runs → `503` |

Operations plumbing:
- **Request IDs:** a safe incoming `X-Request-ID` is reused (anything else is replaced, which blocks log injection) and returned on every response.
- **JSON access logs** with request ID, route template, status and latency.
- **Prometheus `/metrics`** (optionally behind `METRICS_TOKEN`): HTTP requests and latency per *route template* (raw IDs would explode label cardinality), runs by status, refusals by reason, runs in flight, run duration and total LLM spend in USD.
- **Liveness vs readiness:** `/api/live` checks only the process, so a slow MCP server never gets the container restarted; `/api/health` reports each MCP server.
- **Security headers:** CSP (scripts limited to self and the two pinned CDN libraries, `frame-ancestors 'none'`), `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`.

State is in process memory, which is correct for one replica. For several replicas, both guards move to Redis
(the token bucket as a Lua script, the spend cap as `INCRBYFLOAT` with a TTL).

## Project structure

```
src/insightmesh/
  agents/        planner.py · worker.py (tool loop) · synthesizer.py · critic.py · specialists.py
  servers/       knowledge.py · analytics.py · tickets.py · retrieval.py   ← MCP servers
  orchestrator.py  mcp_client.py  llm.py  guardrails.py  tracing.py  context.py
  api.py (FastAPI + SSE)  ops.py (rate limit, spend cap, metrics)  cli.py  evals.py  seed.py  web/index.html
data/docs/       11 internal documents (one contains a planted prompt injection)
evals/           golden.jsonl, results/
tests/           56 tests: retrieval, SQL guard, guardrails, MCP hub (real stdio), orchestrator (fake LLM), API guards
```

## Configuration

All settings are environment variables with the `INSIGHTMESH_` prefix (see [.env.example](.env.example)):
model per role (`INSIGHTMESH_SPECIALIST_MODEL=claude-sonnet-5-5`), effort per role, step/round budgets,
`RUN_BUDGET_USD`, PII redaction, dense retrieval on/off, and the API guards (`RATE_LIMIT_PER_MINUTE`,
`RATE_LIMIT_BURST`, `MAX_CONCURRENT_RUNS`, `DAILY_BUDGET_USD`, `TRUSTED_PROXY_HOPS`, `METRICS_TOKEN`). The demo data ends on 2026-11-30, so "today" is pinned with
`INSIGHTMESH_REFERENCE_DATE` to keep questions like "last quarter" meaningful.

## Tests

```bash
pytest -q          # offline: no API key needed
ruff check src tests
```

## Roadmap

- OpenTelemetry export of the trace events; Postgres/Redis session store
- Human-in-the-loop approval for non-read-only tools (MCP `destructive_hint`)
- Cross-encoder re-ranking and query rewriting for retrieval
- Per-user auth and row-level security passed through to MCP servers

---

*All company data (Quillon Systems, customers, tickets, policies) is fictional and generated by `insightmesh seed`.*
