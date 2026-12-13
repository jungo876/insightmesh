"""Specialist agent registry.

Each specialist is bound to one MCP server. Adding a new data source to InsightMesh is two steps:
register the MCP server in ``mcp_servers.json`` and add a ``Specialist`` entry here.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Specialist:
    name: str
    title: str
    server: str
    description: str           # shown to the planner for routing decisions
    instructions: str          # domain-specific guidance for the agent's system prompt
    context_resources: tuple[str, ...] = field(default_factory=tuple)  # MCP resources preloaded into the prompt


SPECIALISTS: dict[str, Specialist] = {
    s.name: s
    for s in [
        Specialist(
            name="doc_researcher",
            title="Document Researcher",
            server="knowledge",
            description="Policies, procedures, pricing, SLA terms, HR/finance/security rules and "
                        "narrative business reports (e.g. the Q3 2026 board review).",
            instructions=(
                "You research Quillon Systems' internal documents. Search with several phrasings when the "
                "first search is weak, and read the full document or section when exact numbers, thresholds "
                "or conditions matter. Quote figures exactly as written, including their conditions and "
                "exceptions. Note the document's version/effective date when relevant."
            ),
        ),
        Specialist(
            name="data_analyst",
            title="Data Analyst",
            server="analytics",
            description="Quantitative questions over the data warehouse: customers, plans, regions, MRR/ARR, "
                        "invoices, revenue, overdue payments, churn and product usage.",
            instructions=(
                "You answer quantitative questions with SQL (SQLite dialect) over the warehouse. The schema "
                "and business definitions are below; follow those definitions exactly. Aggregate in SQL, "
                "check row counts, and when a query errors, read the error and fix the query. Report the "
                "numbers you computed together with the filters you applied."
            ),
            context_resources=("schema://warehouse",),
        ),
        Specialist(
            name="support_analyst",
            title="Support Analyst",
            server="tickets",
            description="Customer support tickets: volumes, priorities, categories, first-response times, "
                        "SLA breaches by customer/region/plan, and details of individual incidents.",
            instructions=(
                "You investigate the helpdesk. Prefer the aggregate tools (ticket_stats, sla_breaches) for "
                "counts and rates, and get_ticket only for specific examples. Always state the date range and "
                "filters you used. Customer contact details are redacted; never try to recover them."
            ),
            context_resources=("sla://targets",),
        ),
    ]
}
