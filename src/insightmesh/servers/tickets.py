"""MCP server - customer support helpdesk.

Tools: ``search_tickets``, ``get_ticket``, ``ticket_stats``, ``sla_breaches``.
All queries are parameterised and run on a read-only connection. Note: ticket descriptions contain
customer contact details (PII); the InsightMesh orchestrator redacts them before they reach the model.

Run standalone:  python -m insightmesh.servers.tickets  [--transport http --port 8103]
"""

from __future__ import annotations

import sqlite3
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from insightmesh.servers._common import READ_ONLY, data_dir, md_table, run

DATA_CUTOFF = "2026-11-30T23:59"

server = MCPServer(
    "tickets",
    instructions="Quillon Systems helpdesk: support tickets, priorities, SLA targets and breaches.",
    log_level="WARNING",
)

# First-response minutes; unanswered tickets are measured up to the data cutoff.
_RESPONSE_MIN = (
    f"CAST(ROUND((julianday(COALESCE(t.first_response_at, '{DATA_CUTOFF}')) - julianday(t.created_at)) * 1440) AS INTEGER)"
)
_BREACH = f"(s.first_response_minutes IS NOT NULL AND {_RESPONSE_MIN} > s.first_response_minutes)"
_FROM = "FROM tickets t JOIN sla_targets s ON s.plan = t.plan AND s.priority = t.priority"

Priority = Literal["P1", "P2", "P3", "P4"]
Region = Literal["NA", "EMEA", "APAC", "LATAM"]
Plan = Literal["Starter", "Growth", "Enterprise"]


def _query(sql: str, params: list) -> tuple[list[str], list[tuple]]:
    path = data_dir() / "tickets.db"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found - run `insightmesh seed` first")
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        cur = con.execute(sql, params)
        return [d[0] for d in cur.description], cur.fetchall()
    finally:
        con.close()


def _filters(priority=None, status=None, region=None, plan=None, customer=None,
             created_from=None, created_to=None) -> tuple[str, list]:
    clauses, params = [], []
    for col, val in (("t.priority", priority), ("t.status", status), ("t.region", region), ("t.plan", plan)):
        if val:
            clauses.append(f"{col} = ?")
            params.append(val)
    if customer:
        clauses.append("t.customer_name LIKE ?")
        params.append(f"%{customer}%")
    if created_from:
        clauses.append("t.created_at >= ?")
        params.append(created_from)
    if created_to:
        clauses.append("t.created_at < date(?, '+1 day')")
        params.append(created_to)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


DateFrom = Annotated[str | None, Field(description="Inclusive start date YYYY-MM-DD (created_at)")]
DateTo = Annotated[str | None, Field(description="Inclusive end date YYYY-MM-DD (created_at)")]


@server.tool(annotations=READ_ONLY, structured_output=False)
def search_tickets(
    query: Annotated[str, Field(description="Keywords matched against subject and description; '' for all")] = "",
    priority: Priority | None = None,
    status: Literal["open", "in_progress", "resolved", "closed"] | None = None,
    region: Region | None = None,
    plan: Plan | None = None,
    customer: Annotated[str | None, Field(description="Substring of the customer name")] = None,
    created_from: DateFrom = None,
    created_to: DateTo = None,
    limit: Annotated[int, Field(ge=1, le=50)] = 15,
) -> str:
    """Search support tickets by keywords and filters. Returns newest tickets first."""
    where, params = _filters(priority, status, region, plan, customer, created_from, created_to)
    for term in query.split():
        where += (" AND " if where else " WHERE ") + "(t.subject LIKE ? OR t.description LIKE ?)"
        params += [f"%{term}%", f"%{term}%"]
    cols, rows = _query(
        f"SELECT t.ticket_id, t.created_at, t.priority, t.status, t.plan, t.region, t.customer_name, "
        f"t.subject {_FROM}{where} ORDER BY t.created_at DESC LIMIT ?", params + [limit])
    total = _query(f"SELECT COUNT(*) {_FROM}{where}", params)[1][0][0]
    return f"{total} matching tickets (showing {len(rows)}):\n\n{md_table(cols, rows)}"


@server.tool(annotations=READ_ONLY, structured_output=False)
def get_ticket(ticket_id: Annotated[str, Field(description="Ticket id, e.g. TCK-1042")]) -> str:
    """Full details of one ticket, including description, timestamps and SLA status."""
    cols, rows = _query(
        f"SELECT t.*, s.first_response_minutes AS sla_target_minutes, {_RESPONSE_MIN} AS response_minutes, "
        f"{_BREACH} AS sla_breached {_FROM} WHERE t.ticket_id = ?", [ticket_id])
    if not rows:
        return f"Ticket {ticket_id} not found."
    return "\n".join(f"{c}: {v}" for c, v in zip(cols, rows[0], strict=True))


@server.tool(annotations=READ_ONLY, structured_output=False)
def ticket_stats(
    group_by: Literal["priority", "category", "region", "plan", "status", "month", "customer_name"],
    priority: Priority | None = None,
    region: Region | None = None,
    plan: Plan | None = None,
    created_from: DateFrom = None,
    created_to: DateTo = None,
) -> str:
    """Aggregate tickets: count, average first-response minutes, SLA breaches and breach rate per group."""
    key = "substr(t.created_at, 1, 7)" if group_by == "month" else f"t.{group_by}"
    where, params = _filters(priority, None, region, plan, None, created_from, created_to)
    cols, rows = _query(
        f"SELECT {key} AS {group_by}, COUNT(*) AS tickets, ROUND(AVG({_RESPONSE_MIN})) AS avg_first_response_min, "
        f"SUM({_BREACH}) AS sla_breaches, ROUND(100.0 * SUM({_BREACH}) / COUNT(*), 1) AS breach_rate_pct "
        f"{_FROM}{where} GROUP BY 1 ORDER BY tickets DESC LIMIT 60", params)
    return md_table(cols, rows)


@server.tool(annotations=READ_ONLY, structured_output=False)
def sla_breaches(
    created_from: Annotated[str, Field(description="Inclusive start date YYYY-MM-DD")],
    created_to: Annotated[str, Field(description="Inclusive end date YYYY-MM-DD")],
    priority: Priority | None = "P1",
    region: Region | None = None,
    plan: Plan | None = None,
    limit: Annotated[int, Field(ge=1, le=200)] = 100,
) -> str:
    """List tickets whose first response missed the SLA target, plus a per-customer summary."""
    where, params = _filters(priority, None, region, plan, None, created_from, created_to)
    where += (" AND " if where else " WHERE ") + _BREACH
    cols, rows = _query(
        f"SELECT t.ticket_id, t.created_at, t.priority, t.plan, t.region, t.customer_id, t.customer_name, "
        f"s.first_response_minutes AS target_min, {_RESPONSE_MIN} AS actual_min "
        f"{_FROM}{where} ORDER BY t.created_at LIMIT ?", params + [limit])
    scols, srows = _query(
        f"SELECT t.customer_id, t.customer_name, t.plan, t.region, COUNT(*) AS breached_tickets "
        f"{_FROM}{where} GROUP BY t.customer_id ORDER BY breached_tickets DESC", params)
    return (f"{len(rows)} breached tickets.\n\nPer-customer summary:\n{md_table(scols, srows)}\n\n"
            f"Tickets:\n{md_table(cols, rows)}")


@server.resource("sla://targets", mime_type="text/plain", description="Configured first-response SLA targets")
def sla_targets_resource() -> str:
    cols, rows = _query("SELECT plan, priority, first_response_minutes FROM sla_targets ORDER BY plan, priority", [])
    return md_table(cols, rows)


if __name__ == "__main__":
    run(server, default_port=8103)
