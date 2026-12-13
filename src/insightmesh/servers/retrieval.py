"""Hybrid retrieval: section-aware chunking + BM25 (sparse) + embeddings (dense) + RRF fusion.

Dense retrieval uses `fastembed` (ONNX, CPU-only, no PyTorch) when it is installed and the
model can be loaded; otherwise the retriever transparently degrades to BM25-only. Set
``INSIGHTMESH_DENSE=off`` to force sparse-only mode (used by the test-suite).
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

STOPWORDS = frozenset(
    """a an and are as at be by for from has have how i if in is it its of on or our that the
    their there this to was we what when where which who will with do does can my me you your
    any all per than then they them these those into about after before more most such""".split()
)
_TOKEN = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")


def _stem(tok: str) -> str:
    for suffix in ("ing", "edly", "ed", "ies", "es", "s"):
        if len(tok) > len(suffix) + 3 and tok.endswith(suffix):
            return tok[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return tok


def tokenize(text: str) -> list[str]:
    return [_stem(t) for t in _TOKEN.findall(text.lower()) if t not in STOPWORDS]


# ----------------------------------------------------------------------------- documents


@dataclass
class Document:
    doc_id: str
    title: str
    meta: dict[str, str]
    body: str


@dataclass
class Chunk:
    chunk_id: str
    doc_id: str
    title: str
    section: str
    text: str
    tokens: list[str] = field(default_factory=list, repr=False)


def parse_document(path: Path) -> Document:
    raw = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    body = raw
    if raw.startswith("---"):
        _, fm, body = raw.split("---", 2)
        for line in fm.strip().splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
    return Document(doc_id=path.stem, title=meta.get("title", path.stem), meta=meta, body=body.strip())


def chunk_document(doc: Document, max_chars: int = 1200) -> list[Chunk]:
    """Split on markdown headings so every chunk carries its section context."""
    sections: list[tuple[str, list[str]]] = []
    heading_stack: list[str] = []
    current: list[str] = []
    current_heading = doc.title
    for line in doc.body.splitlines():
        m = re.match(r"^(#{1,6})\s+(.*)", line)
        if m:
            if any(s.strip() for s in current):
                sections.append((current_heading, current))
            level, text = len(m.group(1)), m.group(2).strip()
            heading_stack = heading_stack[: level - 1] + [text]
            current_heading = " > ".join(heading_stack)
            current = []
        else:
            current.append(line)
    if any(s.strip() for s in current):
        sections.append((current_heading, current))

    chunks: list[Chunk] = []
    for heading, lines in sections:
        text = "\n".join(lines).strip()
        parts = [text]
        if len(text) > max_chars:  # paragraph-level split with one-paragraph overlap
            paras, parts, buf = text.split("\n\n"), [], []
            for p in paras:
                if buf and sum(len(b) for b in buf) + len(p) > max_chars:
                    parts.append("\n\n".join(buf))
                    buf = buf[-1:]
                buf.append(p)
            if buf:
                parts.append("\n\n".join(buf))
        for part in parts:
            cid = f"{doc.doc_id}#{len(chunks) + 1}"
            chunks.append(Chunk(cid, doc.doc_id, doc.title, heading, part,
                                tokenize(f"{doc.title} {heading} {part}")))
    return chunks


# ----------------------------------------------------------------------------- sparse


class BM25:
    """Okapi BM25 over pre-tokenised chunks."""

    def __init__(self, corpus: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tf = [Counter(doc) for doc in corpus]
        self.len = [len(doc) for doc in corpus]
        self.avgdl = (sum(self.len) / len(corpus)) if corpus else 0.0
        df: Counter[str] = Counter()
        for doc in corpus:
            df.update(set(doc))
        n = len(corpus)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query_tokens: list[str]) -> list[float]:
        out = []
        for tf, dl in zip(self.tf, self.len, strict=True):
            s = 0.0
            for t in query_tokens:
                if t in tf:
                    f = tf[t]
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            out.append(s)
        return out


# ----------------------------------------------------------------------------- dense


class DenseIndex:
    """Embedding index backed by fastembed; vectors are cached on disk keyed by content hash."""

    MODEL = "BAAI/bge-small-en-v1.5"

    def __init__(self, texts: list[str], cache_dir: Path):
        import numpy as np
        from fastembed import TextEmbedding

        self._np = np
        self.model = TextEmbedding(self.MODEL)
        digest = hashlib.sha256(("\x00".join(texts) + self.MODEL).encode()).hexdigest()[:16]
        cache = cache_dir / f"dense-{digest}.npy"
        if cache.exists():
            self.matrix = np.load(cache)
        else:
            self.matrix = self._normalise(np.array(list(self.model.embed(texts))))
            cache_dir.mkdir(parents=True, exist_ok=True)
            np.save(cache, self.matrix)

    def _normalise(self, m):
        return m / (self._np.linalg.norm(m, axis=-1, keepdims=True) + 1e-12)

    def scores(self, query: str) -> list[float]:
        q = self._normalise(self._np.array(list(self.model.query_embed(query)))[0])
        return (self.matrix @ q).tolist()


# ----------------------------------------------------------------------------- hybrid


def reciprocal_rank_fusion(rankings: list[list[int]], k: int = 60) -> dict[int, float]:
    """Fuse several ranked lists of item indices: score = sum(1 / (k + rank))."""
    fused: dict[int, float] = {}
    for ranking in rankings:
        for rank, idx in enumerate(ranking, start=1):
            fused[idx] = fused.get(idx, 0.0) + 1.0 / (k + rank)
    return fused


@dataclass
class SearchHit:
    chunk: Chunk
    score: float
    retrievers: list[str]


class HybridRetriever:
    def __init__(self, docs_dir: Path, cache_dir: Path | None = None, dense: str | None = None):
        self.docs = {p.stem: parse_document(p) for p in sorted(Path(docs_dir).glob("*.md"))}
        self.chunks = [c for d in self.docs.values() for c in chunk_document(d)]
        self.bm25 = BM25([c.tokens for c in self.chunks])
        self.dense: DenseIndex | None = None
        mode = (dense or os.getenv("INSIGHTMESH_DENSE", "auto")).lower()
        if mode not in {"off", "0", "false", "no"} and self.chunks:
            try:
                texts = [f"{c.title} | {c.section}\n{c.text}" for c in self.chunks]
                self.dense = DenseIndex(texts, Path(cache_dir or Path(docs_dir).parent / ".index"))
            except Exception as exc:  # missing package, offline model download, ...
                log.warning("Dense retrieval disabled (%s); using BM25 only", exc)

    @property
    def mode(self) -> str:
        return "hybrid (BM25 + dense, RRF)" if self.dense else "sparse (BM25)"

    def search(self, query: str, top_k: int = 5, candidates: int = 20) -> list[SearchHit]:
        bm25_scores = self.bm25.scores(tokenize(query))
        bm25_rank = [i for i in sorted(range(len(self.chunks)), key=lambda i: -bm25_scores[i])
                     if bm25_scores[i] > 0][:candidates]
        rankings = {"bm25": bm25_rank}
        if self.dense is not None:
            dense_scores = self.dense.scores(query)
            rankings["dense"] = sorted(range(len(self.chunks)), key=lambda i: -dense_scores[i])[:candidates]
        fused = reciprocal_rank_fusion(list(rankings.values()))
        ordered = sorted(fused, key=lambda i: -fused[i])[:top_k]
        return [
            SearchHit(self.chunks[i], round(fused[i], 5),
                      [name for name, r in rankings.items() if i in r])
            for i in ordered
        ]
