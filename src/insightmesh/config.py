"""Runtime configuration, loaded from environment variables / a ``.env`` file.

Every setting can be overridden with an ``INSIGHTMESH_`` prefixed variable, e.g.
``INSIGHTMESH_SPECIALIST_EFFORT=low``. The Anthropic credentials are read by the SDK itself
(``ANTHROPIC_API_KEY`` or an ``ant auth login`` profile), never by this module.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict


def _project_root() -> Path:
    """Repo root for editable installs; the working directory for regular (e.g. Docker) installs."""
    if os.getenv("INSIGHTMESH_HOME"):
        return Path(os.environ["INSIGHTMESH_HOME"]).resolve()
    repo = Path(__file__).resolve().parents[2]
    return repo if (repo / "mcp_servers.json").exists() else Path.cwd()


PROJECT_ROOT = _project_root()
Effort = Literal["low", "medium", "high", "xhigh", "max"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="INSIGHTMESH_", env_file=PROJECT_ROOT / ".env", extra="ignore"
    )

    # --- Models (one model by default; each role can be pointed elsewhere) -----------------
    model: str = "claude-opus-5-5"
    planner_model: str | None = None
    specialist_model: str | None = None
    synthesizer_model: str | None = None
    critic_model: str | None = None
    judge_model: str | None = None   # LLM-as-judge used by the eval harness

    # --- Reasoning effort per role ---------------------------------------------------------
    planner_effort: Effort = "medium"
    specialist_effort: Effort = "medium"
    synthesizer_effort: Effort = "high"
    critic_effort: Effort = "medium"
    judge_effort: Effort = "medium"

    # The demo dataset ends on 2026-11-30; pinning "today" keeps relative dates
    # ("last quarter") meaningful no matter when the project is run.
    reference_date: str = "2026-12-01"

    # Show summarized reasoning ("thoughts") from the model in the live trace.
    show_thinking: bool = True
    # Server-side refusal fallback (beta). On a safety decline the API retries the same
    # request on Anthropic's recommended fallback model instead of returning a refusal.
    refusal_fallback: bool = True

    # --- Agent loop budgets ----------------------------------------------------------------
    max_agent_steps: int = 8          # tool-use iterations per specialist
    max_rounds: int = 1               # critic-driven revision rounds
    max_parallel_agents: int = 4
    run_budget_usd: float = 2.00      # hard stop for a single question
    tool_timeout_s: float = 45.0
    max_tool_output_chars: int = 12_000

    # --- Public API protection (see ops.py) --------------------------------------------------
    rate_limit_per_minute: float = 4.0   # /api/ask per client; 0 disables
    rate_limit_burst: int = 3
    max_concurrent_runs: int = 4
    daily_budget_usd: float = 25.0       # LLM spend cap per UTC day; 0 disables
    trusted_proxy_hops: int = 0          # reverse proxies in front of the app; 0 ignores X-Forwarded-For
    metrics_token: str | None = None     # if set, /metrics needs "Authorization: Bearer <token>"

    # --- Guardrails ------------------------------------------------------------------------
    redact_pii: bool = True
    max_question_chars: int = 4_000

    # --- Paths -----------------------------------------------------------------------------
    mcp_config: Path = PROJECT_ROOT / "mcp_servers.json"
    data_dir: Path = PROJECT_ROOT / "data"
    runs_dir: Path = PROJECT_ROOT / "runs"

    def model_for(self, role: str) -> str:
        return getattr(self, f"{role}_model", None) or self.model

    def effort_for(self, role: str) -> Effort:
        return getattr(self, f"{role}_effort", "medium")


@lru_cache
def get_settings() -> Settings:
    # Export .env into the process environment so the Anthropic SDK (ANTHROPIC_API_KEY) and the
    # MCP server subprocesses see it too; real environment variables still take precedence.
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    return Settings()
