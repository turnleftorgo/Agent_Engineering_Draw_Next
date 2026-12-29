"""Environment-backed settings for concurrency and model API traffic."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from dotenv import load_dotenv


PROJECT_DIR = Path(__file__).resolve().parents[1]
# Populate unset variables from the repo root .env so direct `uvicorn` starts
# match Docker Compose (`env_file`) and `run_claw_view.py`, without overriding
# explicit process environment variables (including tests).
load_dotenv(PROJECT_DIR / ".env", override=False)

CONCURRENCY_ENV_KEY = "CLAW_VIEW_MAX_CONCURRENT_RUNS"


@dataclass(frozen=True)
class ConcurrencySettings:
    max_concurrent_runs: int = 1

    def __post_init__(self) -> None:
        if isinstance(self.max_concurrent_runs, bool) or not isinstance(self.max_concurrent_runs, int) or self.max_concurrent_runs < 1:
            raise ValueError(f"{CONCURRENCY_ENV_KEY} 必须为正整数（默认 1）")

    @property
    def model_concurrency_limit(self) -> int:
        return self.max_concurrent_runs * 3


def load_concurrency_settings(env: Mapping[str, str] | None = None) -> ConcurrencySettings:
    source = os.environ if env is None else env
    raw = source.get(CONCURRENCY_ENV_KEY)
    if raw is None:
        return ConcurrencySettings(max_concurrent_runs=1)
    cleaned = raw.strip()
    if not cleaned or not cleaned.isascii() or not cleaned.isdecimal():
        raise ValueError(f"{CONCURRENCY_ENV_KEY} 必须为正整数（默认 1），当前值: {raw!r}")
    value = int(cleaned)
    if value < 1:
        raise ValueError(f"{CONCURRENCY_ENV_KEY} 必须为正整数（默认 1），当前值: {raw!r}")
    return ConcurrencySettings(max_concurrent_runs=value)


# Single immutable concurrency configuration shared across scheduler, Stage 1,
# field extraction, health reporting, metrics, and queue wait estimation.
CONCURRENCY = load_concurrency_settings()

PROXY_ENABLED = os.environ.get("CLAW_VIEW_PROXY_ENABLED", "false").strip().lower() in {
    "1", "true", "yes", "on"
}
PROXY_URL = os.environ.get("CLAW_VIEW_PROXY_URL", "").strip()


def get_enabled_proxy_url() -> str | None:
    return PROXY_URL if PROXY_ENABLED and PROXY_URL else None
