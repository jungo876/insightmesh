"""MCP server - read-only SQL access to the analytics warehouse.

Security model (defence in depth):
  1. The database is opened with SQLite URI ``mode=ro`` - the connection physically cannot write.
  2. An SQLite *authorizer* callback allows only SELECT/READ/FUNCTION operations, so PRAGMA,
     ATTACH, CREATE, INSERT, ... are rejected by the engine itself, not by regexes.
  3. A progress handler aborts queries that run longer than the time budget.
  4. Results are capped to ``max_rows`` to protect the model's context window.

Run standalone:  python -m insightmesh.servers.analytics  [--transport http --port 8102]
"""

from __future__ import annotations

import sqlite3
import time
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from insightmesh.servers._common import READ_ONLY, data_dir, md_table, run

QUERY_TIMEOUT_S = 5.0
HARD_ROW_LIMIT = 500
_ALLOWED_ACTIONS = {
    sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
    getattr(sqlite3, "SQLITE_RECURSIVE", 33),
}
_BLOCKED_FUNCTIONS = {"load_extension", "readfile", "writefile", "edit", "fts3_tokenizer"}

BUSINESS_GLOSSARY = """
Business definitions (use these when translating questions into SQL):
- Active customer: customers.status = 'active'.
- MRR (monthly recurring revenue): SUM(customers.mrr_usd) over active customers.
- ARR: MRR * 12.
- Churned customer: customers.status = 'churned'; churn month = substr(churn_date, 1, 7).
- Revenue for a period: SUM(invoices.amount_usd) with invoices.status = 'paid' and invoice_date in range.
- Overdue receivables: invoices.status = 'overdue'.
- Quarters are calendar quarters: Q3 2026 = 2026-07-01 .. 2026-09-30.
- Regions: NA, EMEA, APAC, LATAM. Plans: Starter, Growth, Enterprise.
- Data is complete up to 2026-11-30.
""".strip()

server = MCPServer(
    "analytics",
    instructions="Read-only SQL (SQLite dialect) over the Quillon Systems data warehouse.",
    log_level="WARNING",
)


def _authorizer(action: int, arg1, arg2, dbname, source) -> int:
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in _BLOCKED_FUNCTIONS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK if action in _ALLOWED_ACTIONS else sqlite3.SQLITE_DENY


def connect(db_name: str = "warehouse.db") -> sqlite3.Connection:
    path = data_dir() / db_name
    if not path.exists():
        raise FileNotFoundError(f"{path} not found - run `insightmesh seed` first")
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    con.set_authorizer(_authorizer)
    return con


def execute_readonly(sql: str, max_rows: int = 200, db_name: str = "warehouse.db") -> tuple[list[str], list[tuple], bool]:
    """Run one read-only statement. Returns (columns, rows, truncated)."""
    stripped = sql.strip().rstrip(";").strip()
    if not stripped:
        raise ValueError("Empty query")
    if ";" in stripped:
        raise ValueError("Only a single SQL statement is allowed")
    first = stripped.split(None, 1)[0].upper()
    if first not in {"SELECT", "WITH"}:
        raise ValueError("Only SELECT / WITH queries are allowed (read-only access)")
    max_rows = max(1, min(int(max_rows), HARD_ROW_LIMIT))
    con = connect(db_name)
    deadline = time.monotonic() + QUERY_TIMEOUT_S
    con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
    try:
        cur = con.execute(stripped)
        cols = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(max_rows + 1)
        return cols, rows[:max_rows], len(rows) > max_rows
    finally:
        con.close()


def _metadata(sql: str, params: tuple = ()) -> list[tuple]:
    """Server-authored catalog queries (never model-supplied SQL) on a read-only connection."""
    path = data_dir() / "warehouse.db"
    raw = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        return raw.execute(sql, params).fetchall()
    finally:
        raw.close()


@server.tool(annotations=READ_ONLY, structured_output=False)
def list_tables() -> str:
    """List warehouse tables with their row counts and columns."""
    out = []
    for (name,) in _metadata("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        count = _metadata(f'SELECT COUNT(*) FROM "{name}"')[0][0]
        cols = ", ".join(f"{c[1]} {c[2]}" for c in _metadata(f'PRAGMA table_info("{name}")'))
        out.append(f"- {name} ({count} rows): {cols}")
    return "\n".join(out)


def _schema_text() -> str:
    ddl = [r[0] for r in _metadata("SELECT sql FROM sqlite_master WHERE type='table' ORDER BY name")]
    return "\n\n".join(ddl) + "\n\n" + BUSINESS_GLOSSARY


@server.tool(annotations=READ_ONLY, structured_output=False)
def describe_table(
    table_name: Annotated[str, Field(description="Table to describe: customers, invoices or usage_monthly")],
) -> str:
    """Show a table's DDL (with column comments) and 3 sample rows."""
    rows = _metadata("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table_name,))
    row = rows[0] if rows else None
    if row is None:
        return f"Unknown table '{table_name}'. Use list_tables()."
    cols, rows, _ = execute_readonly(f'SELECT * FROM "{table_name}" LIMIT 3')
    return f"{row[0]}\n\nSample rows:\n{md_table(cols, rows)}"


@server.tool(annotations=READ_ONLY, structured_output=False)
def run_sql(
    sql: Annotated[str, Field(description="A single read-only SQLite SELECT (or WITH ... SELECT) statement")],
    max_rows: Annotated[int, Field(description="Maximum rows to return (1-500)", ge=1, le=500)] = 200,
) -> str:
    """Execute a read-only SQL query against the warehouse and return the result as a table.

    Tables: customers, invoices, usage_monthly. Write operations are rejected by the database
    engine. Aggregate in SQL (COUNT/SUM/AVG/GROUP BY) rather than fetching raw rows.
    """
    try:
        cols, rows, truncated = execute_readonly(sql, max_rows)
    except (sqlite3.Error, ValueError, FileNotFoundError) as exc:
        return f"SQL error: {exc}\nQuery was: {sql}"
    note = f"\n\n(truncated to the first {len(rows)} rows)" if truncated else ""
    return f"Query: {sql.strip()}\nRows returned: {len(rows)}\n\n{md_table(cols, rows)}{note}"


@server.resource("schema://warehouse", mime_type="text/plain",
                 description="Warehouse DDL plus business metric definitions")
def schema_resource() -> str:
    return _schema_text()


if __name__ == "__main__":
    run(server, default_port=8102)
