"""Command-line interface.

    insightmesh seed [--force]          generate the demo databases
    insightmesh tools                   connect to every MCP server and list discovered tools
    insightmesh ask "question" [--json] run one question with a live trace in the terminal
    insightmesh chat                    multi-turn conversation (session memory)
    insightmesh serve [--port 8000]     web UI + REST/SSE API
    insightmesh eval [--ids a,b]        run the evaluation suite
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from contextlib import asynccontextmanager

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from insightmesh.config import get_settings
from insightmesh.mcp_client import MCPHub, load_server_configs
from insightmesh.orchestrator import Orchestrator
from insightmesh.seed import seed

console = Console()
AGENT_STYLE = {"doc_researcher": "magenta", "data_analyst": "cyan", "support_analyst": "yellow"}


@asynccontextmanager
async def open_hub():
    settings = get_settings()
    seed(settings.data_dir)
    hub = MCPHub(load_server_configs(settings.mcp_config, {"INSIGHTMESH_DATA_DIR": str(settings.data_dir)}),
                 call_timeout_s=settings.tool_timeout_s, log_dir=settings.runs_dir / "logs")
    with console.status("Starting MCP servers..."):
        await hub.start()
    try:
        yield settings, hub
    finally:
        await hub.close()


def trace_printer(event: dict) -> None:
    t, kind = f"[dim]{event['t_ms'] / 1000:6.1f}s[/]", event["type"]
    if kind == "plan":
        console.print(f"{t} [bold blue]planner[/] {event['approach']}")
        for task in event["tasks"]:
            style = AGENT_STYLE.get(task["agent"], "white")
            console.print(f"         [{style}]{task['id']} {task['agent']}[/]: {task['objective']}")
    elif kind == "tool_call":
        style = AGENT_STYLE.get(event["agent"], "white")
        args = json.dumps(event["arguments"], ensure_ascii=False)
        console.print(f"{t} [{style}]{event['agent']}[/] -> mcp:{event['server']}.[bold]{event['tool']}[/] "
                      f"[dim]{args[:110]}[/]")
    elif kind == "tool_result":
        status = "[red]error[/]" if event["is_error"] else "[green]ok[/]"
        console.print(f"{t}    {status} {event['evidence_id']} ({event['duration_ms']} ms, {event['chars']} chars)")
    elif kind == "guardrail":
        console.print(f"{t} [bold red]guardrail[/] {event['kind']}: {event.get('flags') or event.get('detail')}")
    elif kind == "agent_finished":
        style = AGENT_STYLE.get(event["agent"], "white")
        console.print(f"{t} [{style}]{event['agent']}[/] done (confidence={event['confidence']}, steps={event['steps']})")
    elif kind == "critic":
        console.print(f"{t} [bold green]critic[/] {event['verdict']} - groundedness {event['groundedness']:.0%}, "
                      f"completeness {event['completeness']:.0%}: {event['summary']}")
        for issue in event["issues"]:
            console.print(f"         [yellow]! {issue['claim']} - {issue['problem']}[/]")
    elif kind == "span_start" and event["span"] == "synthesize":
        console.print(f"{t} [bold]synthesizer[/] {'revising' if event.get('revision') else 'writing'} answer...")
    elif kind == "error":
        console.print(f"{t} [bold red]error[/] {event['message']}")


def print_result(result) -> None:
    console.print(Panel(Markdown(result.answer), title=f"Answer ({result.status})", border_style="green"))
    u = result.usage
    g = f"{result.verdict['groundedness']:.0%}" if result.verdict else "n/a"
    console.print(f"[dim]run {result.run_id} | {result.duration_ms / 1000:.1f}s | agents: {', '.join(result.agents_used) or '-'} | "
                  f"MCP calls: {result.tool_calls} | LLM calls: {u['calls']} | groundedness: {g} | "
                  f"cache hit: {u['cache_hit_rate']:.0%} | cost: ${u['cost_usd']:.3f}[/]")


async def cmd_tools(_: argparse.Namespace) -> None:
    async with open_hub() as (_, hub):
        table = Table(title="MCP servers and tools")
        for col in ("server", "status", "tool", "read-only", "description"):
            table.add_column(col)
        for s in hub.status():
            for tool in s["tools"] or [{"name": "-", "read_only": False, "description": s["error"] or ""}]:
                table.add_row(s["name"], s["status"], tool["name"], "yes" if tool["read_only"] else "no",
                              tool["description"][:70])
        console.print(table)


async def cmd_ask(args: argparse.Namespace) -> None:
    async with open_hub() as (settings, hub):
        orchestrator = Orchestrator(settings, hub)
        result = await orchestrator.ask(args.question, listeners=[] if args.json else [trace_printer])
        if args.json:
            print(json.dumps(result.to_dict(), indent=2, default=str))
        else:
            print_result(result)


async def cmd_chat(_: argparse.Namespace) -> None:
    async with open_hub() as (settings, hub):
        orchestrator, session = Orchestrator(settings, hub), uuid.uuid4().hex[:12]
        console.print("[bold]InsightMesh chat[/] - type 'exit' to quit.")
        while True:
            try:
                question = await asyncio.to_thread(console.input, "[bold cyan]you> [/]")
            except (EOFError, KeyboardInterrupt):
                break
            if question.strip().lower() in {"exit", "quit"}:
                break
            if question.strip():
                print_result(await orchestrator.ask(question, session, listeners=[trace_printer]))


def cmd_serve(args: argparse.Namespace) -> None:
    import uvicorn

    uvicorn.run("insightmesh.api:app", host=args.host, port=args.port, log_level="info")


async def cmd_eval(args: argparse.Namespace) -> None:
    from insightmesh.evals import run_evals

    ids = [i.strip() for i in args.ids.split(",")] if args.ids else None
    async with open_hub() as (settings, hub):
        await run_evals(settings, hub, ids=ids, limit=args.limit, console=console)


def main(argv: list[str] | None = None) -> None:
    if sys.platform == "win32":  # make Unicode output safe on legacy Windows consoles
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="insightmesh", description="Multi-agent enterprise analyst over MCP")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("seed", help="generate demo databases")
    p.add_argument("--force", action="store_true")
    sub.add_parser("tools", help="list MCP servers and tools")
    p = sub.add_parser("ask", help="ask one question")
    p.add_argument("question")
    p.add_argument("--json", action="store_true", help="print the full RunResult as JSON")
    sub.add_parser("chat", help="interactive multi-turn chat")
    p = sub.add_parser("serve", help="start the web UI + API")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p = sub.add_parser("eval", help="run the evaluation suite")
    p.add_argument("--ids", help="comma-separated case ids")
    p.add_argument("--limit", type=int)
    args = parser.parse_args(argv)

    if args.cmd == "seed":
        paths = seed(get_settings().data_dir, force=args.force)
        console.print({k: str(v) for k, v in paths.items()})
    elif args.cmd == "serve":
        cmd_serve(args)
    else:
        asyncio.run({"tools": cmd_tools, "ask": cmd_ask, "chat": cmd_chat, "eval": cmd_eval}[args.cmd](args))


if __name__ == "__main__":
    main()
