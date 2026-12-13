# InsightMesh architecture

## Request lifecycle

```mermaid
sequenceDiagram
    autonumber
    participant UI as Web UI (SSE)
    participant O as Orchestrator
    participant P as Planner
    participant W as Specialists (parallel)
    participant G as Guardrails
    participant H as MCP Hub
    participant M as MCP servers
    participant S as Synthesizer
    participant C as Critic

    UI->>O: POST /api/ask {question, session_id}
    O->>H: read resources once (schema://warehouse, sla://targets)
    O->>P: question + history + live tool catalog
    P-->>O: Plan {approach, tasks[]} (JSON-schema constrained)
    par one loop per task
        O->>W: objective + success criteria
        loop until submit_findings or step budget
            W->>H: tool_use blocks (parallel within a turn)
            H->>M: tools/call (stdio or streamable HTTP)
            M-->>H: CallToolResult
            H-->>G: raw text
            G-->>W: PII-redacted, injection-scanned, fenced as <tool_output evidence_id=E#>
        end
        W-->>O: Finding {answer, key_facts[E#], confidence, gaps}
    end
    O->>S: findings + evidence ledger
    S-->>UI: streamed markdown with [E#] citations
    O->>C: draft + evidence
    C-->>O: Verdict {pass|revise, groundedness, issues, follow_up_tasks}
    opt revise (bounded by max_rounds)
        O->>W: follow-up tasks
        O->>S: rewrite with reviewer feedback
    end
    O-->>UI: final {answer, evidence, usage, cost, verdict}
```

## Components

| Component | Responsibility | Key decisions |
|---|---|---|
| `MCPHub` | Connect to N MCP servers, discover tools/resources, route calls | Sequential connect in one task (anyio cancel-scope rule); `server__tool` namespacing; sorted tool list for cache stability; down servers don't block startup |
| `Planner` | Decompose into ≤4 self-contained tasks | Sees the live tool catalog, so new MCP tools show up without prompt edits; absolute dates resolved from a pinned reference date |
| `ToolAgent` | Per-task tool loop | Strict `submit_findings` tool as an explicit termination signal (forced `tool_choice` is unavailable on Opus 5.5, so the prompt steers instead); budget message on the last step |
| `Guardrails` | Trust boundary between tools and model | Whitespace-normalised injection patterns; redaction before the model; fencing + warning text; `scrub_secrets` on output |
| `EvidenceLedger` | Numbered store of every tool output | Shared across parallel agents in one event loop (no locks needed); drives citations, critic input and the UI drawer |
| `Synthesizer` | Final answer | Streams deltas; revision mode receives the previous draft and the critic's issues |
| `Critic` | Groundedness and completeness check | Typed verdict; can request ≤2 follow-up tasks per round |
| `LLM` | All model calls | Role-based model/effort; adaptive thinking; prompt caching; refusal fallback beta; USD meter and budget guard |
| `Tracer` | Observability | Every step is a JSON event: live to SSE/CLI listeners, persisted per run |

## Trust boundaries

```
 user question ──► [validate] ──► agents ◄── [fence + redact + flag] ◄── MCP tool output (untrusted)
                                    │
                                    └──► answer ──► [scrub secrets] ──► DOMPurify-sanitised render in UI
```

- MCP servers are **read-only by construction**: SQLite `mode=ro`, the authorizer callback and parameterised queries,
  with every tool annotated `readOnlyHint`.
- Documents and tickets are attacker-controllable. The planted `vendor_onboarding_notes.md` shows the defence
  working: the guardrail flags it, the model is told not to follow it, the critic and the eval judge verify the
  answer didn't adopt it.
- The UI renders model output through DOMPurify, because answers are derived from untrusted text.

## Trace event schema (SSE `data:` payloads)

| type | fields |
|---|---|
| `run_started` | question, session_id, servers, model |
| `plan` | approach, tasks[{id, agent, objective, success_criteria}], direct_answer |
| `agent_started` / `agent_finished` | task_id, agent, objective / confidence, answer, gaps, steps, evidence_ids |
| `thought` | task_id, agent, text (summarized thinking) |
| `tool_call` / `tool_result` | call_id, server, tool, arguments / evidence_id, is_error, duration_ms, preview |
| `guardrail` | kind (`prompt_injection`, `pii_redaction`), evidence_id, flags/detail |
| `answer_reset` / `answer_delta` | text |
| `critic` | verdict, groundedness, completeness, issues, follow_up_tasks, summary, round |
| `revision` | round, reason |
| `final` | answer, status, usage, duration_ms, verdict, evidence, agents_used, tool_calls, revisions |
| `span_start` / `span_end` | span, duration_ms, status |

## Extending

1. Write an MCP server (any language) and add it to `mcp_servers.json`.
2. Add a `Specialist` in `agents/specialists.py` naming that server, plus any MCP resources to preload.
3. Add golden cases to `evals/golden.jsonl` and run `insightmesh eval`.
