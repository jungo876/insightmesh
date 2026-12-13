"""Helpers shared by the InsightMesh MCP servers."""

from __future__ import annotations

import argparse
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

# Every InsightMesh tool is read-only: advertising it lets MCP clients (Claude Desktop,
# Claude Code, our own hub) auto-approve these calls safely.
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)


def data_dir() -> Path:
    """Resolve the data directory at call time so tests can point servers at a temp dir."""
    env = os.getenv("INSIGHTMESH_DATA_DIR")
    if env:
        return Path(env)
    from insightmesh.config import get_settings

    return get_settings().data_dir


def md_table(columns: list[str], rows: Iterable[Iterable[Any]]) -> str:
    def fmt(v: Any) -> str:
        if v is None:
            return "NULL"
        if isinstance(v, float):
            return f"{v:,.2f}"
        return str(v).replace("|", "\\|").replace("\n", " ")

    lines = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    lines += ["| " + " | ".join(fmt(v) for v in row) + " |" for row in rows]
    return "\n".join(lines)


def run(server: MCPServer, default_port: int) -> None:
    """CLI entry point: ``python -m insightmesh.servers.<name> [--transport http --port N]``."""
    parser = argparse.ArgumentParser(description=f"InsightMesh MCP server: {server.name}")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=default_port)
    args = parser.parse_args()
    if args.transport == "stdio":
        server.run()
    else:
        server.run("streamable-http", host=args.host, port=args.port)
