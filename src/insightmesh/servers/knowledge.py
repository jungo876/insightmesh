"""MCP server - enterprise knowledge base.

Exposes Quillon Systems' internal documents (policies, product docs, board reviews) through
hybrid retrieval. Tools: ``search_documents``, ``read_document``, ``list_documents``.
Resource template: ``docs://{doc_id}``.

Run standalone:  python -m insightmesh.servers.knowledge  [--transport http --port 8101]
"""

from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from insightmesh.servers._common import READ_ONLY, data_dir, run
from insightmesh.servers.retrieval import HybridRetriever

server = MCPServer(
    "knowledge",
    instructions=(
        "Internal knowledge base of Quillon Systems: HR, finance, security, customer and product "
        "documents. Search first, then read full documents when you need exact wording."
    ),
    log_level="WARNING",
)

_retriever: HybridRetriever | None = None


def retriever() -> HybridRetriever:
    global _retriever
    if _retriever is None:
        _retriever = HybridRetriever(data_dir() / "docs", cache_dir=data_dir() / ".index")
    return _retriever


@server.tool(annotations=READ_ONLY, structured_output=False)
def search_documents(
    query: Annotated[str, Field(description="Natural-language search query, e.g. 'parental leave weeks'")],
    top_k: Annotated[int, Field(description="Number of passages to return (1-10)", ge=1, le=10)] = 5,
) -> str:
    """Hybrid (keyword + semantic) search over all internal company documents.

    Returns the most relevant passages, each with its doc_id, section heading and relevance score.
    Use read_document(doc_id) afterwards if you need the complete document.
    """
    r = retriever()
    hits = r.search(query, top_k=top_k)
    if not hits:
        return f"No passages matched '{query}'. Try different keywords or list_documents()."
    out = [f"Search mode: {r.mode}. Top {len(hits)} passages for: {query!r}\n"]
    for i, h in enumerate(hits, 1):
        c = h.chunk
        out.append(
            f"[{i}] doc_id={c.doc_id} | title={c.title} | section={c.section} | "
            f"score={h.score} | matched_by={'+'.join(h.retrievers)}\n{c.text}\n"
        )
    return "\n".join(out)


@server.tool(annotations=READ_ONLY, structured_output=False)
def read_document(
    doc_id: Annotated[str, Field(description="Document id as returned by search/list, e.g. 'sla_policy'")],
    section: Annotated[str | None, Field(description="Optional heading text to return only that section")] = None,
) -> str:
    """Return the full text of one document (or one section of it), including its metadata."""
    doc = retriever().docs.get(doc_id)
    if doc is None:
        known = ", ".join(sorted(retriever().docs))
        return f"Unknown doc_id '{doc_id}'. Known documents: {known}"
    header = " | ".join(f"{k}: {v}" for k, v in doc.meta.items())
    if section:
        chunks = [c for c in retriever().chunks
                  if c.doc_id == doc_id and section.lower() in c.section.lower()]
        if not chunks:
            return f"Section '{section}' not found in {doc_id}."
        body = "\n\n".join(f"## {c.section}\n{c.text}" for c in chunks)
        return f"doc_id={doc_id} | {header}\n\n{body}"
    return f"doc_id={doc_id} | {header}\n\n{doc.body}"


@server.tool(annotations=READ_ONLY, structured_output=False)
def list_documents(
    category: Annotated[str | None, Field(description="Optional filter: hr, finance, security, customer, product, business, engineering, procurement")] = None,
) -> str:
    """List available documents with their category, owner, version and effective date."""
    rows = []
    for d in retriever().docs.values():
        if category and d.meta.get("category", "").lower() != category.lower():
            continue
        rows.append(f"- {d.doc_id}: {d.title} (category={d.meta.get('category')}, owner="
                    f"{d.meta.get('owner')}, version={d.meta.get('version')}, effective={d.meta.get('effective')})")
    return "\n".join(rows) or "No documents found."


@server.resource("docs://{doc_id}", mime_type="text/markdown", description="Raw markdown of a document")
def document_resource(doc_id: str) -> str:
    doc = retriever().docs.get(doc_id)
    return doc.body if doc else f"Unknown document {doc_id}"


if __name__ == "__main__":
    run(server, default_port=8101)
