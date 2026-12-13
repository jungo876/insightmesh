"""MCPHub - a multi-server Model Context Protocol client.

* Reads the same ``{"mcpServers": {...}}`` config format as Claude Desktop / Claude Code.
* Connects to every server over **stdio** (local subprocess) or **streamable HTTP** (remote).
* Discovers tools and resources at runtime and namespaces them as ``<server>__<tool>`` so the
  model can use tools from many servers without collisions.
* Routes calls with per-call timeouts and converts MCP results into plain text for the model.
* Degrades gracefully: a server that fails to start is marked ``down`` and the rest keep working.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

log = logging.getLogger(__name__)
SEPARATOR = "__"


@dataclass
class ServerConfig:
    name: str
    command: str | None = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    description: str = ""

    @property
    def transport(self) -> str:
        return "http" if self.url else "stdio"


@dataclass
class ToolInfo:
    server: str
    name: str
    description: str
    input_schema: dict[str, Any]
    read_only: bool

    @property
    def qualified_name(self) -> str:
        return f"{self.server}{SEPARATOR}{self.name}"

    def to_anthropic(self) -> dict[str, Any]:
        return {"name": self.qualified_name, "description": self.description,
                "input_schema": self.input_schema}


@dataclass
class ToolCallResult:
    text: str
    is_error: bool
    duration_ms: int


@dataclass
class _Connection:
    config: ServerConfig
    session: ClientSession | None = None
    status: str = "pending"
    error: str | None = None
    tools: list[ToolInfo] = field(default_factory=list)
    resources: list[str] = field(default_factory=list)


def load_server_configs(path: Path, extra_env: dict[str, str] | None = None) -> list[ServerConfig]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    configs = []
    for name, spec in raw.get("mcpServers", {}).items():
        command = spec.get("command")
        if command in {"python", "python3"}:
            command = sys.executable  # always launch servers with the current interpreter / venv
        configs.append(ServerConfig(
            name=name, command=command, args=list(spec.get("args", [])),
            env={**(extra_env or {}), **spec.get("env", {})}, cwd=spec.get("cwd"),
            url=spec.get("url"), description=spec.get("description", ""),
        ))
    return configs


class MCPHub:
    def __init__(self, configs: list[ServerConfig], *, call_timeout_s: float = 45.0,
                 log_dir: Path | None = None):
        self._conns = {c.name: _Connection(c) for c in configs}
        self._stack = AsyncExitStack()
        self._call_timeout = call_timeout_s
        self._log_dir = log_dir

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> MCPHub:
        # Connections are opened sequentially in the caller's task: MCP transports use anyio
        # task groups, which must be entered and exited from the same task.
        for conn in self._conns.values():
            try:
                await self._connect(conn)
                conn.status = "up"
            except Exception as exc:  # keep serving with the remaining servers
                conn.status, conn.error = "down", f"{type(exc).__name__}: {exc}"
                log.error("MCP server %s failed to start: %s", conn.config.name, conn.error)
        return self

    async def _connect(self, conn: _Connection) -> None:
        cfg = conn.config
        if cfg.transport == "http":
            read, write = await self._stack.enter_async_context(streamable_http_client(cfg.url))
        else:
            env = {k: v for k, v in os.environ.items() if k.startswith(("INSIGHTMESH_", "HF_", "FASTEMBED_"))}
            params = StdioServerParameters(command=cfg.command, args=cfg.args, env={**env, **cfg.env},
                                           cwd=cfg.cwd)
            errlog = sys.stderr
            if self._log_dir:
                self._log_dir.mkdir(parents=True, exist_ok=True)
                errlog = self._stack.enter_context(open(self._log_dir / f"mcp-{cfg.name}.log", "a", encoding="utf-8"))
            read, write = await self._stack.enter_async_context(stdio_client(params, errlog=errlog))
        session = await self._stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        conn.session = session

        listed = await session.list_tools()
        conn.tools = [
            ToolInfo(server=cfg.name, name=t.name, description=(t.description or "").strip(),
                     input_schema=t.input_schema or {"type": "object", "properties": {}},
                     read_only=bool(t.annotations and t.annotations.read_only_hint))
            for t in listed.tools
        ]
        try:
            res = await session.list_resources()
            templates = await session.list_resource_templates()
            conn.resources = [str(r.uri) for r in res.resources] + [t.uri_template for t in templates.resource_templates]
        except Exception:  # resources are optional in MCP
            conn.resources = []
        log.info("MCP %s up with %d tools", cfg.name, len(conn.tools))

    async def close(self) -> None:
        await self._stack.aclose()

    async def __aenter__(self) -> MCPHub:
        return await self.start()

    async def __aexit__(self, *exc) -> None:
        await self.close()

    # ------------------------------------------------------------------ discovery
    def servers(self) -> list[str]:
        return [n for n, c in self._conns.items() if c.status == "up"]

    def tools(self, servers: list[str] | None = None) -> list[ToolInfo]:
        return [t for name, c in self._conns.items() if c.status == "up" and (servers is None or name in servers)
                for t in c.tools]

    def anthropic_tools(self, servers: list[str] | None = None) -> list[dict[str, Any]]:
        # Sorted for a deterministic tool list -> stable prompt-cache prefix.
        return [t.to_anthropic() for t in sorted(self.tools(servers), key=lambda t: t.qualified_name)]

    def status(self) -> list[dict[str, Any]]:
        return [{
            "name": n, "status": c.status, "transport": c.config.transport, "error": c.error,
            "description": c.config.description, "resources": c.resources,
            "tools": [{"name": t.name, "description": t.description.split("\n")[0], "read_only": t.read_only}
                      for t in c.tools],
        } for n, c in self._conns.items()]

    # ------------------------------------------------------------------ execution
    def resolve(self, qualified_name: str) -> tuple[str, str]:
        server, _, tool = qualified_name.partition(SEPARATOR)
        conn = self._conns.get(server)
        if not conn or conn.status != "up" or tool not in {t.name for t in conn.tools}:
            raise KeyError(f"Unknown tool '{qualified_name}'")
        return server, tool

    async def call(self, qualified_name: str, arguments: dict[str, Any]) -> ToolCallResult:
        start = time.perf_counter()
        try:
            server, tool = self.resolve(qualified_name)
            result = await self._conns[server].session.call_tool(
                tool, arguments, read_timeout_seconds=self._call_timeout)
            if not isinstance(result, types.CallToolResult):
                text, is_error = f"Unsupported MCP result type: {type(result).__name__}", True
            else:
                text, is_error = _result_text(result), bool(result.is_error)
        except Exception as exc:
            text, is_error = f"Tool call failed: {type(exc).__name__}: {exc}", True
        return ToolCallResult(text=text, is_error=is_error, duration_ms=int((time.perf_counter() - start) * 1000))

    async def read_resource(self, server: str, uri: str) -> str:
        conn = self._conns.get(server)
        if not conn or conn.status != "up":
            return ""
        result = await conn.session.read_resource(uri)
        return "\n".join(getattr(c, "text", "") for c in result.contents)


def _result_text(result: types.CallToolResult) -> str:
    parts = []
    for block in result.content:
        if isinstance(block, types.TextContent):
            parts.append(block.text)
        else:
            parts.append(f"[{getattr(block, 'type', 'non-text')} content omitted]")
    if not parts and result.structured_content is not None:
        parts.append(json.dumps(result.structured_content, default=str))
    return "\n".join(parts) or "(empty result)"
