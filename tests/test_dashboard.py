from insightmesh.dashboard import build_dashboard


def test_dashboard_kpis_and_storyline(data_dir):
    d = build_dashboard(data_dir)
    k = d["kpis"]
    assert k["active_customers"] > 0 and k["arr"] == k["mrr"] * 12
    assert sum(p["mrr"] for p in d["mrr_by_plan"]) == k["mrr"]
    assert sum(r["customers"] for r in d["customers_by_region"]) == k["active_customers"]
    assert k["apac_breach_rate_q3"] > k["apac_breach_rate_q2"]       # the Q3 APAC support story
    assert len(d["breach_matrix"]) == 4 and len(d["recent_breaches"]) <= 8
    assert all(b["actual_min"] > b["target_min"] for b in d["recent_breaches"])
