"""Integration test: spawn the real MCP servers over stdio and exercise discovery + routing.

The hub is opened and closed inside the test itself: MCP transports use anyio task groups, which
must be entered and exited from the same task.
"""

import asyncio
import sys

from insightmesh.mcp_client import MCPHub, ServerConfig


async def test_mcp_hub_end_to_end(data_dir):
    env = {"INSIGHTMESH_DATA_DIR": str(data_dir), "INSIGHTMESH_DENSE": "off"}
    configs = [ServerConfig(name=n, command=sys.executable, args=["-m", f"insightmesh.servers.{n}"], env=env)
               for n in ("knowledge", "analytics", "tickets")]
    configs.append(ServerConfig(name="broken", command=sys.executable, args=["-c", "import sys; sys.exit(1)"]))

    async with MCPHub(configs, call_timeout_s=30) as hub:
        # discovery, namespacing, graceful degradation
        status = {s["name"]: s for s in hub.status()}
        assert status["broken"]["status"] == "down"
        assert set(hub.servers()) == {"knowledge", "analytics", "tickets"}
        names = {t["name"] for t in hub.anthropic_tools()}
        assert {"knowledge__search_documents", "analytics__run_sql", "tickets__sla_breaches"} <= names
        assert all(t.read_only for t in hub.tools())
        assert "schema://warehouse" in status["analytics"]["resources"]

        # concurrent routing across servers + error isolation
        search, sql, unknown = await asyncio.gather(
            hub.call("knowledge__search_documents", {"query": "hotel cap Singapore", "top_k": 2}),
            hub.call("analytics__run_sql", {"sql": "SELECT COUNT(*) AS n FROM customers"}),
            hub.call("analytics__does_not_exist", {}),
        )
        assert not search.is_error and "travel_expense_policy" in search.text
        assert not sql.is_error and "180" in sql.text
        assert unknown.is_error

        # MCP resources
        schema = await hub.read_resource("analytics", "schema://warehouse")
        assert "CREATE TABLE customers" in schema and "MRR" in schema
