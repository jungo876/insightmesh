import pytest

from insightmesh.servers.retrieval import (
    HybridRetriever,
    chunk_document,
    parse_document,
    reciprocal_rank_fusion,
    tokenize,
)


@pytest.fixture(scope="module")
def retriever(data_dir):
    return HybridRetriever(data_dir / "docs", dense="off")


def test_tokenize_stems_and_drops_stopwords():
    toks = tokenize("The policies are applied to all invoices")
    assert "the" not in toks and "are" not in toks
    assert "policy" in toks and "invoic" in toks


def test_front_matter_and_section_aware_chunks(data_dir):
    doc = parse_document(data_dir / "docs" / "sla_policy.md")
    assert doc.meta["version"] == "4.1"
    chunks = chunk_document(doc)
    assert any("Service credits" in c.section for c in chunks)
    assert all(c.chunk_id.startswith("sla_policy#") for c in chunks)


@pytest.mark.parametrize("query,expected_doc", [
    ("parental leave secondary caregiver", "hr_leave_policy"),
    ("hotel cap Singapore", "travel_expense_policy"),
    ("service credit for missed P1 first response", "sla_policy"),
    ("application logs retention period", "data_retention_policy"),
    ("ARR net revenue retention Q3", "q3_2026_business_review"),
    ("annual prepayment discount Growth plan", "pricing_plans"),
])
def test_bm25_ranks_the_right_document_first(retriever, query, expected_doc):
    hits = retriever.search(query, top_k=3)
    assert hits and hits[0].chunk.doc_id == expected_doc


def test_reciprocal_rank_fusion_rewards_agreement():
    fused = reciprocal_rank_fusion([[1, 2, 3], [3, 1, 4]])
    assert fused[1] > fused[2]          # ranked by both lists beats ranked by one
    assert max(fused, key=fused.get) == 1


def test_sparse_mode_reported(retriever):
    assert retriever.mode.startswith("sparse")
