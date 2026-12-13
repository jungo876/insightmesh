"""Deterministic generator for the demo enterprise data.

Creates two SQLite databases for the fictional company *Quillon Systems*:

* ``warehouse.db`` - the analytics warehouse (customers, invoices, monthly usage)
* ``tickets.db``   - the helpdesk system (tickets + SLA target configuration)

Everything is generated from a fixed random seed, so evals that rely on ground-truth
SQL produce the same answers on every machine.
"""

from __future__ import annotations

import datetime as dt
import random
import sqlite3
from pathlib import Path

SEED = 42
DATA_CUTOFF = dt.date(2026, 11, 30)
HISTORY_START = dt.date(2025, 1, 1)

REGIONS = {
    "NA": (0.38, ["United States", "Canada"]),
    "EMEA": (0.28, ["United Kingdom", "Germany", "France", "Netherlands", "UAE"]),
    "APAC": (0.24, ["India", "Singapore", "Australia", "Japan"]),
    "LATAM": (0.10, ["Brazil", "Mexico"]),
}
PLANS = {"Starter": 0.45, "Growth": 0.35, "Enterprise": 0.20}
APAC_PLANS = {"Starter": 0.30, "Growth": 0.35, "Enterprise": 0.35}
ENTERPRISE_MRR = [12000, 15000, 18000, 22000, 28000, 35000]
INDUSTRY_SUFFIX = {
    "Fintech": ["Pay", "Capital", "Ledger"],
    "Healthcare": ["Health", "Clinics", "Bio"],
    "Retail": ["Retail", "Mart", "Goods"],
    "Logistics": ["Logistics", "Freight", "Shipping"],
    "Manufacturing": ["Industries", "Works", "Fabrication"],
    "Media": ["Media", "Studios", "Broadcast"],
    "Education": ["Learning", "Academy", "EdTech"],
    "Energy": ["Energy", "Power", "Renewables"],
    "Insurance": ["Assurance", "Insurance", "Mutual"],
    "Telecom": ["Telecom", "Networks", "Mobile"],
}
PREFIXES = [
    "Kestrel", "Ironwood", "Northstar", "Cobalt", "Juniper", "Harbor", "Crimson", "Lattice",
    "Summit", "Aurora", "Granite", "Meridian", "Willow", "Falcon", "Vertex", "Coral", "Ember",
    "Pioneer", "Quartz", "Saffron", "Tidal", "Zephyr", "Orchid", "Beacon", "Cedar", "Alder",
    "Bluebird", "Cinder", "Driftwood", "Evergreen", "Foxglove", "Halcyon", "Indigo", "Larkspur",
]
ACCOUNT_MANAGERS = [
    "Ananya Rao", "Marcus Lee", "Sofia Martins", "Kenji Watanabe",
    "Leila Haddad", "Daniel Okafor", "Mei Lin", "Rahul Menon",
]
SUPPORT_AGENTS = ["A. Iyer", "B. Novak", "C. Duarte", "D. Tan", "E. Brooks", "F. Sato", "G. Kapoor"]
FIRST_NAMES = ["arjun", "emma", "li", "omar", "sara", "tom", "yuki", "nina", "ravi", "zoe"]
LAST_NAMES = ["sharma", "smith", "chen", "haddad", "silva", "muller", "tanaka", "okafor"]

# First-response targets in minutes (business days approximated as 24h). None = best effort.
SLA_TARGETS = {
    ("Starter", "P1"): 1440, ("Growth", "P1"): 120, ("Enterprise", "P1"): 30,
    ("Starter", "P2"): 2880, ("Growth", "P2"): 480, ("Enterprise", "P2"): 240,
    ("Starter", "P3"): 4320, ("Growth", "P3"): 2880, ("Enterprise", "P3"): 1440,
    ("Starter", "P4"): None, ("Growth", "P4"): None, ("Enterprise", "P4"): 4320,
}

CATEGORY_SUBJECTS = {
    "outage": [
        "Pipelines failing with 503 errors", "Dashboard unavailable for all users",
        "Ingestion stopped for every source", "Workspace returns 500 after login",
    ],
    "performance": [
        "Queries timing out after platform upgrade", "Slow ingestion from S3 connector",
        "Scheduler delays of over 30 minutes",
    ],
    "billing": [
        "Invoice amount does not match contract", "Request for SLA service credit",
        "Duplicate charge on latest invoice",
    ],
    "integration": [
        "Snowflake connector authentication failure", "Webhook deliveries delayed",
        "Kafka source dropping messages",
    ],
    "access": ["SSO login loop for new users", "Cannot reset MFA device", "Audit log export empty"],
    "feature_request": [
        "Request: column-level lineage", "Request: Terraform provider support",
        "Request: custom retention per dataset",
    ],
}


def _weighted(rng: random.Random, weights: dict) -> str:
    keys = list(weights)
    vals = [w[0] if isinstance(w, tuple) else w for w in weights.values()]
    return rng.choices(keys, weights=vals, k=1)[0]


def _month_starts(start: dt.date, end: dt.date) -> list[dt.date]:
    months, cur = [], dt.date(start.year, start.month, 1)
    while cur <= end:
        months.append(cur)
        cur = dt.date(cur.year + (cur.month // 12), cur.month % 12 + 1, 1)
    return months


def _random_date(rng: random.Random, start: dt.date, end: dt.date) -> dt.date:
    return start + dt.timedelta(days=rng.randint(0, (end - start).days))


def _generate_customers(rng: random.Random) -> list[dict]:
    names = set()
    customers = []
    for cid in range(1, 181):
        industry = rng.choice(list(INDUSTRY_SUFFIX))
        while True:
            name = f"{rng.choice(PREFIXES)} {rng.choice(INDUSTRY_SUFFIX[industry])}"
            if name not in names:
                names.add(name)
                break
        region = _weighted(rng, REGIONS)
        # APAC skews Enterprise (Singapore / India enterprise wins in the board review).
        plan = _weighted(rng, APAC_PLANS if region == "APAC" else PLANS)
        if plan == "Starter":
            mrr = 499
        elif plan == "Growth":
            mrr = rng.choice([2500, 2500, 2125])  # 2125 = annual prepay discount
        else:
            mrr = rng.choice(ENTERPRISE_MRR)
        signup = _random_date(rng, dt.date(2024, 1, 1), dt.date(2026, 10, 31))
        churned = rng.random() < 0.12 and signup < dt.date(2026, 6, 1)
        churn_date = _random_date(rng, signup + dt.timedelta(days=120), DATA_CUTOFF) if churned else None
        if churn_date and churn_date > DATA_CUTOFF:
            churn_date = None
        customers.append({
            "customer_id": cid,
            "name": name,
            "industry": industry,
            "region": region,
            "country": rng.choice(REGIONS[region][1]),
            "plan": plan,
            "mrr_usd": mrr,
            "signup_date": signup.isoformat(),
            "status": "churned" if churn_date else "active",
            "churn_date": churn_date.isoformat() if churn_date else None,
            "account_manager": rng.choice(ACCOUNT_MANAGERS),
        })
    return customers


def _build_warehouse(path: Path, rng: random.Random, customers: list[dict]) -> None:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE customers (
            customer_id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            industry TEXT NOT NULL,
            region TEXT NOT NULL,          -- NA | EMEA | APAC | LATAM
            country TEXT NOT NULL,
            plan TEXT NOT NULL,            -- Starter | Growth | Enterprise
            mrr_usd REAL NOT NULL,         -- current monthly recurring revenue in USD
            signup_date TEXT NOT NULL,     -- ISO date
            status TEXT NOT NULL,          -- active | churned
            churn_date TEXT,               -- ISO date, NULL if active
            account_manager TEXT NOT NULL
        );
        CREATE TABLE invoices (
            invoice_id TEXT PRIMARY KEY,
            customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
            invoice_date TEXT NOT NULL,    -- ISO date, first day of the billed month
            amount_usd REAL NOT NULL,
            status TEXT NOT NULL           -- paid | overdue | void
        );
        CREATE TABLE usage_monthly (
            customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
            month TEXT NOT NULL,           -- YYYY-MM
            active_seats INTEGER NOT NULL,
            compute_hours REAL NOT NULL,
            PRIMARY KEY (customer_id, month)
        );
        """
    )
    con.executemany(
        "INSERT INTO customers VALUES (:customer_id,:name,:industry,:region,:country,:plan,:mrr_usd,"
        ":signup_date,:status,:churn_date,:account_manager)",
        customers,
    )
    seat_caps = {"Starter": 10, "Growth": 50, "Enterprise": 400}
    hour_caps = {"Starter": 500, "Growth": 5000, "Enterprise": 40000}
    inv_rows, usage_rows, inv_no = [], [], 1
    for c in customers:
        start = max(dt.date.fromisoformat(c["signup_date"]), HISTORY_START)
        end = dt.date.fromisoformat(c["churn_date"]) if c["churn_date"] else DATA_CUTOFF
        for m in _month_starts(start, end):
            overage = 0.0
            hours = round(hour_caps[c["plan"]] * rng.uniform(0.35, 1.15), 1)
            if hours > hour_caps[c["plan"]]:
                overage = round((hours - hour_caps[c["plan"]]) * 0.42, 2)
            recent = m >= dt.date(2026, 10, 1)
            roll = rng.random()
            status = "overdue" if recent and roll < 0.08 else ("void" if roll > 0.99 else "paid")
            inv_rows.append((f"INV-{inv_no:06d}", c["customer_id"], m.isoformat(),
                             round(c["mrr_usd"] + overage, 2), status))
            inv_no += 1
            seats = max(1, int(seat_caps[c["plan"]] * rng.uniform(0.3, 1.0)))
            usage_rows.append((c["customer_id"], m.strftime("%Y-%m"), seats, hours))
    con.executemany("INSERT INTO invoices VALUES (?,?,?,?,?)", inv_rows)
    con.executemany("INSERT INTO usage_monthly VALUES (?,?,?,?)", usage_rows)
    con.commit()
    con.close()


def _response_minutes(rng: random.Random, target: int | None, breach_p: float) -> int:
    if target is None:
        return int(rng.uniform(60, 7200))
    if rng.random() < breach_p:
        return int(target * rng.uniform(1.2, 4.0)) + 1
    return max(1, int(target * rng.uniform(0.15, 0.95)))


def _build_tickets(path: Path, rng: random.Random, customers: list[dict]) -> None:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE sla_targets (
            plan TEXT NOT NULL,
            priority TEXT NOT NULL,
            first_response_minutes INTEGER,   -- NULL = best effort
            PRIMARY KEY (plan, priority)
        );
        CREATE TABLE tickets (
            ticket_id TEXT PRIMARY KEY,
            customer_id INTEGER NOT NULL,
            customer_name TEXT NOT NULL,
            plan TEXT NOT NULL,
            region TEXT NOT NULL,
            priority TEXT NOT NULL,           -- P1..P4
            category TEXT NOT NULL,
            status TEXT NOT NULL,             -- open | in_progress | resolved | closed
            subject TEXT NOT NULL,
            description TEXT NOT NULL,
            created_at TEXT NOT NULL,         -- ISO datetime (UTC)
            first_response_at TEXT,
            resolved_at TEXT,
            assignee TEXT
        );
        """
    )
    con.executemany(
        "INSERT INTO sla_targets VALUES (?,?,?)",
        [(plan, prio, mins) for (plan, prio), mins in SLA_TARGETS.items()],
    )
    monthly_rate = {"Starter": 0.35, "Growth": 0.7, "Enterprise": 1.6}
    rows, tno = [], 1001
    for c in customers:
        start = max(dt.date.fromisoformat(c["signup_date"]), HISTORY_START)
        end = dt.date.fromisoformat(c["churn_date"]) if c["churn_date"] else DATA_CUTOFF
        for m in _month_starts(start, end):
            apac_q3 = c["region"] == "APAC" and dt.date(2026, 7, 1) <= m <= dt.date(2026, 9, 1)
            rate = monthly_rate[c["plan"]] * (1.8 if apac_q3 else 1.0)
            n = sum(1 for _ in range(4) if rng.random() < rate / 4 * 2.2)
            for _ in range(n):
                p1_weight = 0.30 if apac_q3 else 0.06
                priority = rng.choices(["P1", "P2", "P3", "P4"],
                                       weights=[p1_weight, 0.2, 0.44, 0.30])[0]
                if priority == "P1":
                    category = rng.choice(["outage", "outage", "performance", "integration"])
                else:
                    category = rng.choice(list(CATEGORY_SUBJECTS))
                created = dt.datetime.combine(
                    m + dt.timedelta(days=rng.randint(0, 27)),
                    dt.time(rng.randint(0, 23), rng.randint(0, 59)),
                )
                if created.date() > DATA_CUTOFF:
                    continue
                breach_p = 0.08
                if apac_q3 and priority == "P1":
                    breach_p = 0.7 if c["plan"] == "Enterprise" else 0.35
                target = SLA_TARGETS[(c["plan"], priority)]
                first = created + dt.timedelta(minutes=_response_minutes(rng, target, breach_p))
                age_days = (dt.datetime.combine(DATA_CUTOFF, dt.time(23, 59)) - created).days
                if age_days < 3:
                    status, resolved = rng.choice(["open", "in_progress"]), None
                elif age_days < 14 and rng.random() < 0.3:
                    status, resolved = "in_progress", None
                else:
                    status = rng.choice(["resolved", "closed"])
                    resolved = first + dt.timedelta(hours=rng.uniform(1, 96))
                if first.date() > DATA_CUTOFF:
                    first = None
                contact = f"{rng.choice(FIRST_NAMES)}.{rng.choice(LAST_NAMES)}"
                description = (
                    f"{rng.choice(CATEGORY_SUBJECTS[category])}. Reported by {contact}@"
                    f"{c['name'].split()[0].lower()}.example (phone +{rng.randint(1, 99)} 555 "
                    f"{rng.randint(1000, 9999)}). Impact: "
                    f"{'production blocked, no workaround' if priority == 'P1' else 'partial impact'}."
                )
                rows.append((
                    f"TCK-{tno}", c["customer_id"], c["name"], c["plan"], c["region"], priority,
                    category, status, rng.choice(CATEGORY_SUBJECTS[category]), description,
                    created.isoformat(timespec="minutes"),
                    first.isoformat(timespec="minutes") if first else None,
                    resolved.isoformat(timespec="minutes") if resolved else None,
                    rng.choice(SUPPORT_AGENTS),
                ))
                tno += 1
    con.executemany("INSERT INTO tickets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()


def seed(data_dir: Path | str, force: bool = False) -> dict[str, Path]:
    """Generate both databases inside ``data_dir``. Returns their paths."""
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    warehouse, tickets = data_dir / "warehouse.db", data_dir / "tickets.db"
    if force or not (warehouse.exists() and tickets.exists()):
        for p in (warehouse, tickets):
            p.unlink(missing_ok=True)
        rng = random.Random(SEED)
        customers = _generate_customers(rng)
        _build_warehouse(warehouse, rng, customers)
        _build_tickets(tickets, rng, customers)
    return {"warehouse": warehouse, "tickets": tickets}


if __name__ == "__main__":  # pragma: no cover
    import sys

    paths = seed(sys.argv[1] if len(sys.argv) > 1 else "data", force=True)
    print({k: str(v) for k, v in paths.items()})
