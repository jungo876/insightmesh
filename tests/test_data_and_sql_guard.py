import sqlite3

import pytest

from insightmesh.seed import seed


@pytest.fixture(scope="module")
def analytics(data_dir):
    from insightmesh.servers import analytics

    return analytics


@pytest.mark.parametrize("sql", [
    "DROP TABLE customers",
    "DELETE FROM invoices",
    "UPDATE customers SET mrr_usd = 0",
    "PRAGMA table_info(customers)",
    "ATTACH DATABASE 'other.db' AS other",
    "SELECT 1; DROP TABLE customers",
    "WITH x AS (SELECT 1) INSERT INTO customers SELECT * FROM customers",   # passes prefix check, blocked by engine
    "WITH x AS (SELECT 1) SELECT load_extension('evil')",
])
def test_writes_and_escapes_are_blocked(analytics, sql):
    with pytest.raises((ValueError, sqlite3.Error)):
        analytics.execute_readonly(sql)


def test_select_and_cte_work(analytics):
    cols, rows, truncated = analytics.execute_readonly(
        "WITH a AS (SELECT * FROM customers WHERE status='active') SELECT region, COUNT(*) FROM a GROUP BY region")
    assert len(cols) == 2 and len(rows) == 4 and not truncated


def test_row_cap_and_truncation_flag(analytics):
    _, rows, truncated = analytics.execute_readonly("SELECT * FROM invoices", max_rows=10)
    assert len(rows) == 10 and truncated


def test_tool_returns_errors_as_text_for_the_model(analytics):
    out = analytics.run_sql("DROP TABLE customers")
    assert out.startswith("SQL error")


def test_seed_is_deterministic(tmp_path):
    a, b = seed(tmp_path / "a", force=True), seed(tmp_path / "b", force=True)
    q = "SELECT COUNT(*), SUM(amount_usd) FROM invoices"
    with sqlite3.connect(a["warehouse"]) as ca, sqlite3.connect(b["warehouse"]) as cb:
        assert ca.execute(q).fetchone() == cb.execute(q).fetchone()


def test_apac_q3_sla_storyline(data_dir):
    """The helpdesk data must back the Q3 board-review risk: APAC P1 breaches spike in Q3 vs Q2."""
    from insightmesh.servers import tickets

    q3 = tickets.ticket_stats("region", priority="P1", created_from="2026-07-01", created_to="2026-09-30")
    apac_q3 = next(line for line in q3.splitlines() if line.startswith("| APAC"))
    breach_rate = float(apac_q3.split("|")[5])
    assert breach_rate > 30
