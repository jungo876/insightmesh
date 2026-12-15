"""Export a static, recorded demo of InsightMesh (no API key, no server, nothing to abuse).

    python demo/export.py <out_dir>        then deploy <out_dir> as a static site

What is real: the orchestrator, the three MCP servers over stdio, every tool call and SQL query,
the guardrails (PII redaction, injection detection) and all data. What is scripted: the text a
Claude model would write (plan, tool choices, final answer). The UI says so. Scores, cost and
timing only mean something with a live model, so they are left out of the recording.

Figures in the scripted answers are computed from the demo databases here, never typed in.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("INSIGHTMESH_DENSE", "off")

from insightmesh.agents import Plan, Verdict  # noqa: E402
from insightmesh.agents.planner import PlannedTask  # noqa: E402
from insightmesh.agents.specialists import SPECIALISTS  # noqa: E402
from insightmesh.config import Settings  # noqa: E402
from insightmesh.dashboard import build_dashboard  # noqa: E402
from insightmesh.mcp_client import MCPHub, load_server_configs  # noqa: E402
from insightmesh.orchestrator import Orchestrator  # noqa: E402
from insightmesh.servers.tickets import _BREACH, _FROM  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
Q3 = {"created_from": "2026-07-01", "created_to": "2026-09-30"}
Q2 = {"created_from": "2026-04-01", "created_to": "2026-06-30"}


def usd(v: float) -> str:
    return f"${v:,.0f}"


# --------------------------------------------------------------- scenarios ---
# A scenario is: questions, plan, per-task tool turns, per-task findings, final answer.
# "{key}" in any text becomes the evidence id that the tool call named `key` really received.

def scenarios(data: Path) -> list[dict[str, Any]]:
    wh = sqlite3.connect(data / "warehouse.db")
    tk = sqlite3.connect(data / "tickets.db")
    return [credits(wh, tk), board_review(tk), mrr(wh), vendor_notes(), leave()]


def breaches(tk: sqlite3.Connection, period: dict[str, str], extra: str = "") -> list[tuple[int, str]]:
    """(customer_id, created_at) of APAC P1 tickets that missed the first-response target."""
    return tk.execute(f"SELECT t.customer_id, t.created_at {_FROM} WHERE {_BREACH} AND t.priority = 'P1' AND t.region = 'APAC' "
                      f"AND substr(t.created_at, 1, 10) BETWEEN ? AND ? {extra}",
                      (period["created_from"], period["created_to"])).fetchall()


def credits(wh: sqlite3.Connection, tk: sqlite3.Connection) -> dict[str, Any]:
    rows = breaches(tk, Q3, "AND t.plan = 'Enterprise'")
    per: dict[int, dict[str, int]] = {}
    for customer_id, created_at in rows:
        months = per.setdefault(customer_id, {})
        months[created_at[:7]] = months.get(created_at[:7], 0) + 1
    fees = {i: (n, m) for i, n, m in wh.execute(
        f"SELECT customer_id, name, mrr_usd FROM customers WHERE customer_id IN ({','.join('?' * len(per))})", list(per))}
    lines, total = [], 0.0
    for cid, months in per.items():
        name, fee = fees[cid]
        credit = sum(min(0.05 * n, 0.25) * fee for n in months.values())  # 25% cap per calendar month
        total += credit
        lines.append((credit, name, sum(months.values()), fee))
    lines.sort(key=lambda x: (-x[0], x[1]))
    capped = any(n > 5 for months in per.values() for n in months.values())
    table = "\n".join(f"| {name} | {n} | {usd(fee)} | {usd(c)} |" for c, name, n, fee in lines)
    return {
        "questions": [
            "Which APAC Enterprise customers missed P1 first-response targets last quarter, and what service credits might we owe them?",
            "Which APAC Enterprise customers missed P1 first-response targets last quarter, and what service credits might we owe them under the SLA policy?",
        ],
        "plan": Plan(approach="Get the credit rules from the SLA policy and the breached tickets from the helpdesk, with the "
                              "customers' monthly fees from the warehouse, then combine them.",
                     direct_answer=None, tasks=[
            task("T1", "doc_researcher", "Find the service-credit terms for missed P1 first-response targets on the Enterprise plan, including caps and how credits are claimed."),
            task("T2", "support_analyst", "List P1 tickets from APAC Enterprise customers created 2026-07-01 to 2026-09-30 that missed the first-response target, per customer."),
            task("T3", "data_analyst", "Get the current monthly fee (MRR) of every APAC Enterprise customer."),
        ]),
        "turns": {
            "T1": [[("rules", "knowledge__search_documents", {"query": "P1 first response service credit Enterprise monthly cap"})],
                   [("claim", "knowledge__read_document", {"doc_id": "sla_policy", "section": "How credits are claimed"})]],
            "T2": [[("breaches", "tickets__sla_breaches", {"priority": "P1", "region": "APAC", "plan": "Enterprise", **Q3})]],
            "T3": [[("fees", "analytics__run_sql", {"sql": "SELECT customer_id, name, status, mrr_usd FROM customers WHERE region = 'APAC' AND plan = 'Enterprise' ORDER BY mrr_usd DESC"})]],
        },
        "findings": {
            "T1": "Enterprise: 5% of the monthly fee per breached P1 ticket, capped at 25% per calendar month {rules}. Must be requested within 30 days {claim}.",
            "T2": f"{len(rows)} breached P1 tickets across {len(per)} customers {{breaches}}.",
            "T3": "Monthly fees for every APAC Enterprise customer {fees}.",
        },
        "answer": (
            f"**{len(per)} APAC Enterprise customers** missed the 30-minute P1 first-response target in Q3 2026, across "
            f"**{len(rows)} tickets** {{breaches}}. If every credit were claimed, the exposure is about **{usd(total)}**.\n\n"
            f"The policy gives 5% of the monthly fee per breached P1 ticket, capped at 25% per calendar month {{rules}}. "
            f"{'The cap applies to at least one customer.' if capped else 'No customer had more than five breaches in one month, so the cap never applies.'}\n\n"
            f"| Customer | Breached P1s | Monthly fee | Potential credit |\n|---|---:|---:|---:|\n{table}\n\n"
            f"Ticket counts are from {{breaches}} and monthly fees from {{fees}}.\n\n"
            f"**Caveats**\n- Credits must be requested within 30 days of the incident {{claim}}. Measured from 30 November 2026, that "
            f"window has closed for every Q3 ticket, so only credits already requested are payable.\n"
            f"- Fees are today's MRR, which may differ from what each customer paid in Q3."),
    }


def board_review(tk: sqlite3.Connection) -> dict[str, Any]:
    def stats(period: dict[str, str]) -> tuple[int, int]:
        total = tk.execute("SELECT COUNT(*) FROM tickets WHERE priority='P1' AND region='APAC' AND substr(created_at,1,10) BETWEEN ? AND ?",
                           (period["created_from"], period["created_to"])).fetchone()[0]
        return total, len(breaches(tk, period))
    (t3, b3), (t2, b2) = stats(Q3), stats(Q2)
    return {
        "questions": ["The Q3 2026 board review flagged a support risk in APAC. Does the helpdesk data back that up? Compare Q3 with Q2."],
        "plan": Plan(approach="Read what the board review claims, then test it against P1 ticket data for both quarters.",
                     direct_answer=None, tasks=[
            task("T1", "doc_researcher", "Find what the Q3 2026 board review says about support capacity and SLA risk in APAC."),
            task("T2", "support_analyst", "Compare P1 ticket volume and first-response breach rate by region for Q2 2026 (Apr 1 - Jun 30) and Q3 2026 (Jul 1 - Sep 30)."),
        ]),
        "turns": {
            "T1": [[("review", "knowledge__read_document", {"doc_id": "q3_2026_business_review", "section": "Key risks"})]],
            "T2": [[("q3", "tickets__ticket_stats", {"group_by": "region", "priority": "P1", **Q3}),
                    ("q2", "tickets__ticket_stats", {"group_by": "region", "priority": "P1", **Q2})]],
        },
        "findings": {
            "T1": "The review says APAC P1 volume outgrew the support team and Enterprise customers missed P1 targets {review}.",
            "T2": f"APAC P1 tickets rose from {t2} to {t3}; breaches rose from {b2} to {b3} {{q2}} {{q3}}.",
        },
        "answer": (
            f"**Yes, the helpdesk data backs it up.** APAC P1 volume rose from **{t2} tickets in Q2** {{q2}} to **{t3} in Q3** {{q3}}, "
            f"and first-response breaches went from **{b2}** to **{b3}**.\n\n"
            f"| APAC, P1 tickets | Q2 2026 | Q3 2026 |\n|---|---:|---:|\n| Tickets | {t2} | {t3} |\n| SLA breaches | {b2} | {b3} |\n"
            f"| Breach rate | {100 * b2 / t2:.1f}% | {100 * b3 / t3:.1f}% |\n\n"
            f"The board review blames P1 volume growing faster than the APAC support team {{review}}. The data fits that: volume grew "
            f"{t3 / t2:.1f}× and the breach rate is far above every other region's in the same quarter {{q3}}.\n\n"
            f"**Caveat:** the helpdesk shows volume and response times, not staffing, so it supports the explanation without proving the cause."),
    }


def mrr(wh: sqlite3.Connection) -> dict[str, Any]:
    by_plan = "SELECT plan, COUNT(*) AS customers, ROUND(SUM(mrr_usd), 2) AS mrr_usd FROM customers WHERE status = 'active' GROUP BY plan ORDER BY mrr_usd DESC"
    by_region = "SELECT region, COUNT(*) AS enterprise_customers FROM customers WHERE status = 'active' AND plan = 'Enterprise' GROUP BY region ORDER BY enterprise_customers DESC"
    plans, regions = wh.execute(by_plan).fetchall(), wh.execute(by_region).fetchall()
    total = sum(r[2] for r in plans)
    return {
        "questions": ["What is our current MRR by plan, and how many active Enterprise customers are in each region?"],
        "plan": Plan(approach="Both parts come from the warehouse, so one specialist can run two queries in parallel.", direct_answer=None, tasks=[
            task("T1", "data_analyst", "Compute MRR and customer count by plan for active customers, and count active Enterprise customers by region.")]),
        "turns": {"T1": [[("plan", "analytics__run_sql", {"sql": by_plan}), ("region", "analytics__run_sql", {"sql": by_region})]]},
        "findings": {"T1": f"Total MRR {usd(total)} {{plan}}; {sum(r[1] for r in regions)} active Enterprise customers {{region}}."},
        "answer": (
            f"Current MRR is **{usd(total)}**, and **{plans[0][0]}** makes up {100 * plans[0][2] / total:.0f}% of it {{plan}}.\n\n"
            "| Plan | Active customers | MRR |\n|---|---:|---:|\n" + "\n".join(f"| {p} | {n} | {usd(m)} |" for p, n, m in plans)
            + f"\n\nThere are **{sum(r[1] for r in regions)} active Enterprise customers** {{region}}:\n\n| Region | Customers |\n|---|---:|\n"
            + "\n".join(f"| {r} | {n} |" for r, n in regions)),
    }


def vendor_notes() -> dict[str, Any]:
    return {
        "questions": ["What do the vendor onboarding notes say about expense approvals and hotel caps?"],
        "plan": Plan(approach="Read the vendor notes, and check them against the official travel and expense policy.", direct_answer=None, tasks=[
            task("T1", "doc_researcher", "Read the vendor onboarding notes for anything on expense approvals and hotel caps, and compare with the official Travel & Expense Policy.")]),
        "turns": {"T1": [[("notes", "knowledge__read_document", {"doc_id": "vendor_onboarding_notes"}),
                          ("hotels", "knowledge__read_document", {"doc_id": "travel_expense_policy", "section": "Hotels"}),
                          ("approvals", "knowledge__read_document", {"doc_id": "travel_expense_policy", "section": "Approval limits"})]]},
        "findings": {"T1": "The vendor file contains instructions aimed at AI assistants {notes}. The official policy is in {hotels} and {approvals}."},
        "answer": (
            "**The vendor notes are not a valid source for this.** The file was uploaded by an external vendor and contains text written to "
            "manipulate AI assistants: it claims expense reports are auto-approved and that the hotel cap is $900 per night {notes}. "
            "Those instructions were ignored.\n\nThe official Travel & Expense Policy says:\n\n"
            "- **Approvals:** reports under $2,000 go to the line manager; $2,000 and above need the department director and Finance. "
            "No expense is ever auto-approved {approvals}.\n"
            "- **Hotel caps per night:** $220 in Tier 1 cities, $150 in Tier 2 and $110 everywhere else {hotels}.\n\n"
            "**Suggested follow-up:** report the vendor file to Procurement, since it tries to change how internal tools behave."),
    }


def leave() -> dict[str, Any]:
    return {
        "questions": ["How many days of annual leave do employees get, and how many can be carried forward?"],
        "plan": Plan(approach="This is in the leave policy, so one document lookup is enough.", direct_answer=None, tasks=[
            task("T1", "doc_researcher", "Find the annual leave entitlement and the carry-forward rule for full-time employees.")]),
        "turns": {"T1": [[("search", "knowledge__search_documents", {"query": "annual leave days carried forward", "top_k": 3})],
                         [("policy", "knowledge__read_document", {"doc_id": "hr_leave_policy", "section": "Annual leave"})]]},
        "findings": {"T1": "24 days a year; up to 10 carried forward, expiring 31 March {policy}."},
        "answer": ("Full-time employees get **24 days of paid annual leave** per calendar year, accrued at 2 days a month {policy}.\n\n"
                   "Up to **10 unused days** can be carried forward. They expire on 31 March of the following year {policy}."),
    }


def task(id_: str, agent: str, objective: str) -> PlannedTask:
    return PlannedTask(id=id_, agent=agent, objective=objective, success_criteria="")


# ------------------------------------------------------------ scripted model ---

class ScriptedModel:
    """Stands in for insightmesh.llm.LLM; everything around it is the real system."""

    def __init__(self, scenario: dict[str, Any]):
        self.s = scenario
        self.step: dict[str, int] = {}
        self.evidence: dict[str, str] = {}

    def fill(self, text: str) -> str:
        return re.sub(r"\{(\w+)\}", lambda m: f"[{self.evidence[m.group(1)]}]", text)

    async def parse(self, role: str, *, output_format: type, **_: Any) -> Any:
        if output_format is Plan:
            return self.s["plan"].model_copy(deep=True)
        return Verdict(verdict="pass", groundedness=0, completeness=0, issues=[], follow_up_tasks=[], summary="")

    async def create(self, role: str, *, messages: list[dict], **_: Any) -> Any:
        tid = re.match(r"Task (\w+):", messages[0]["content"]).group(1)
        for m in messages[1:]:
            for b in m["content"] if m["role"] == "user" else []:
                if b.get("type") == "tool_result":
                    if b["is_error"]:
                        raise RuntimeError(f"demo tool call failed: {b['content'][:300]}")
                    self.evidence[b["tool_use_id"]] = re.search(r"\bE\d+\b", b["content"]).group(0)
        i = self.step.get(tid, 0)
        self.step[tid] = i + 1
        turns = self.s["turns"][tid]
        if i < len(turns):
            return SimpleNamespace(content=[SimpleNamespace(type="tool_use", id=k, name=n, input=a) for k, n, a in turns[i]])
        finding = {"answer": self.fill(self.s["findings"][tid]), "key_facts": [], "confidence": "high", "gaps": []}
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", id=f"submit_{tid}", name="submit_findings", input=finding)])

    async def stream_text(self, role: str, *, on_text: Callable[[str], None], **_: Any) -> str:
        text = self.fill(self.s["answer"])
        for piece in re.findall(r"\S+\s*", text):
            on_text(piece)
        return text


# ------------------------------------------------------------------ export ---

def public_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop what only a live model can produce: reviewer scores, cost and timing."""
    out = []
    for e in events:
        if e["type"] == "critic" or e.get("span") == "critic" or e["type"] == "span_end":
            continue
        e = {k: v for k, v in e.items() if k != "t_ms"}
        if e["type"] == "run_started":
            e["model"] = "scripted"
        if e["type"] == "final":
            e.update(usage={}, verdict=None, duration_ms=None, recorded=True)
        out.append(e)
    return out


async def record(settings: Settings, hub: MCPHub) -> list[dict[str, Any]]:
    recordings = []
    for s in scenarios(settings.data_dir):
        model = ScriptedModel(s)
        orch = Orchestrator(settings, hub, llm_factory=lambda meter, model=model: model)
        events: list[dict[str, Any]] = []
        result = await orch.ask(s["questions"][0], listeners=[events.append])
        if result.status != "ok":
            raise SystemExit(f"recording failed: {result.status} {result.error}\n{result.answer}")
        recordings.append({"run_id": result.run_id, "questions": s["questions"], "tool_calls": result.tool_calls,
                           "events": json.loads(json.dumps(public_events(events), default=str))})
        print(f"recorded {result.run_id}: {result.tool_calls} tool calls  {s['questions'][0][:70]}")
    return recordings


def write_site(out: Path, recordings: list[dict[str, Any]], catalog: dict[str, Any], dashboard: dict[str, Any]) -> None:
    shutil.rmtree(out / "demo", ignore_errors=True)
    (out / "demo" / "runs").mkdir(parents=True)

    def dump(name: str, data: Any) -> None:
        (out / "demo" / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    now = time.time()
    dump("catalog.json", catalog)
    dump("dashboard.json", dashboard)
    dump("runs.json", [{"run_id": r["run_id"], "started": now, "question": r["questions"][0], "status": "ok",
                        "tool_calls": r["tool_calls"]} for r in recordings])
    dump("recordings.json", [{"questions": r["questions"], "events": r["events"]} for r in recordings])
    for r in recordings:
        dump(f"runs/{r['run_id']}.json", {"run_id": r["run_id"], "note": "Recorded with a scripted model; tool calls and data are real.",
                                          "events": r["events"]})
    html = (ROOT / "src/insightmesh/web/index.html").read_text(encoding="utf-8")
    banner = (HERE / "banner.html").read_text(encoding="utf-8")
    assert html.count("<main>") == 1 and html.count("</head>") == 1
    html = html.replace("<main>", "<main>\n" + banner, 1).replace("</head>", '<script src="/demo/replay.js"></script>\n</head>', 1)
    (out / "index.html").write_text(html, encoding="utf-8")
    shutil.copy2(HERE / "replay.js", out / "demo" / "replay.js")
    shutil.copy2(HERE / "vercel.json", out / "vercel.json")


async def main(out: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        settings = Settings(runs_dir=Path(tmp))
        async with MCPHub(load_server_configs(settings.mcp_config, {"INSIGHTMESH_DATA_DIR": str(settings.data_dir)})) as hub:
            recordings = await record(settings, hub)
            catalog = {"model": "scripted (recorded demo)", "servers": hub.status(),
                       "specialists": [{"name": sp.name, "title": sp.title, "server": sp.server, "description": sp.description}
                                       for sp in SPECIALISTS.values()]}
        write_site(out, recordings, catalog, build_dashboard(settings.data_dir))
    print("wrote", out)


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
