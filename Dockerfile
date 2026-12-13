# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    INSIGHTMESH_HOME=/app

WORKDIR /app

# Dependencies first for better layer caching
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install ".[dense]"

COPY mcp_servers.json ./
COPY data/docs ./data/docs
COPY evals ./evals

# Generate the demo databases and pre-build the embedding index at build time
RUN insightmesh seed --force && \
    python -c "from pathlib import Path; from insightmesh.servers.retrieval import HybridRetriever; print(HybridRetriever(Path('data/docs')).mode)"

RUN useradd --create-home appuser && chown -R appuser /app
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health')"

CMD ["insightmesh", "serve", "--host", "0.0.0.0", "--port", "8000"]
