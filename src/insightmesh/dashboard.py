"""Read-only KPI queries for the overview dashboard (no LLM involved)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from insightmesh.servers.tickets import _BREACH, _FROM

QUARTERS = [("Q1 2026", "2026-01-01", "2026-04-01"), ("Q2 2026", "2026-04-01", "2026-07-01"),
            ("Q3 2026", "2026-07-01", "2026-10-01"), ("Q4 2026*", "2026-10-01", "2027-01-01")]
REGIONS = ["NA", "EMEA", "APAC", "LATAM"]


def _rows(db: Path, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, params)]
    finally:
        con.close()


def build_dashboard(data_dir: Path) -> dict[str, Any]:
    wh, tk = data_dir / "warehouse.db", data_dir / "tickets.db"
    active = "status = 'active'"

    kpi = _rows(wh, f"SELECT COUNT(*) AS customers, SUM(mrr_usd) AS mrr FROM customers WHERE {active}")[0]
    churned = _rows(wh, "SELECT COUNT(*) AS n FROM customers WHERE churn_date >= '2026-09-01'")[0]["n"]
    overdue = _rows(wh, "SELECT COUNT(*) AS n, COALESCE(SUM(amount_usd), 0) AS amount FROM invoices "
                        "WHERE status = 'overdue'")[0]
    open_tickets = _rows(tk, "SELECT COUNT(*) AS n, SUM(priority = 'P1') AS p1 FROM tickets "
                             "WHERE status IN ('open', 'in_progress')")[0]

    breach_matrix = []
    for label, start, end in QUARTERS:
        rows = _rows(tk, f"SELECT t.region, COUNT(*) AS tickets, SUM({_BREACH}) AS breaches {_FROM} "
                         "WHERE t.priority = 'P1' AND t.created_at >= ? AND t.created_at < ? GROUP BY t.region",
                     (start, end))
        by_region = {r["region"]: r for r in rows}
        breach_matrix.append({"quarter": label, "regions": {
            reg: {"tickets": by_region.get(reg, {}).get("tickets", 0),
                  "breaches": by_region.get(reg, {}).get("breaches", 0)} for reg in REGIONS}})

    def rate(q: dict, region: str | None = None) -> float:
        cells = [q["regions"][region]] if region else list(q["regions"].values())
        t = sum(c["tickets"] for c in cells)
        return round(100 * sum(c["breaches"] for c in cells) / t, 1) if t else 0.0

    q2, q3 = breach_matrix[1], breach_matrix[2]
    return {
        "as_of": "2026-11-30",
        "kpis": {
            "active_customers": kpi["customers"], "mrr": kpi["mrr"], "arr": kpi["mrr"] * 12,
            "churned_since_sep": churned, "overdue_invoices": overdue["n"], "overdue_amount": overdue["amount"],
            "open_tickets": open_tickets["n"], "open_p1": open_tickets["p1"] or 0,
            "p1_breach_rate_q3": rate(q3), "p1_breach_rate_q2": rate(q2),
            "apac_breach_rate_q3": rate(q3, "APAC"), "apac_breach_rate_q2": rate(q2, "APAC"),
        },
        "revenue_by_month": _rows(wh, "SELECT substr(invoice_date, 1, 7) AS month, SUM(amount_usd) AS revenue "
                                      "FROM invoices WHERE status = 'paid' AND invoice_date >= '2025-12-01' "
                                      "GROUP BY 1 ORDER BY 1"),
        "mrr_by_plan": _rows(wh, f"SELECT plan, COUNT(*) AS customers, SUM(mrr_usd) AS mrr FROM customers "
                                 f"WHERE {active} GROUP BY plan ORDER BY mrr DESC"),
        "customers_by_region": _rows(wh, f"SELECT region, COUNT(*) AS customers, SUM(mrr_usd) AS mrr, "
                                         f"SUM(plan = 'Enterprise') AS enterprise FROM customers WHERE {active} "
                                         "GROUP BY region ORDER BY mrr DESC"),
        "breach_matrix": breach_matrix,
        "recent_breaches": _rows(tk, f"SELECT t.ticket_id, t.created_at, t.customer_name, t.plan, t.region, "
                                     f"s.first_response_minutes AS target_min, CAST(ROUND((julianday(COALESCE("
                                     f"t.first_response_at, '2026-11-30T23:59')) - julianday(t.created_at)) * 1440) "
                                     f"AS INTEGER) AS actual_min {_FROM} WHERE t.priority = 'P1' AND {_BREACH} "
                                     "ORDER BY t.created_at DESC LIMIT 8"),
        "top_accounts": _rows(wh, f"SELECT name, region, plan, mrr_usd AS mrr, account_manager FROM customers "
                                  f"WHERE {active} ORDER BY mrr_usd DESC, name LIMIT 8"),
    }
