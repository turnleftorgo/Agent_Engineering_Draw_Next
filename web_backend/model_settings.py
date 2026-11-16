"""Environment-backed settings for model API traffic."""

import os


PROXY_ENABLED = os.environ.get("CLAW_VIEW_PROXY_ENABLED", "false").strip().lower() in {
    "1", "true", "yes", "on"
}
PROXY_URL = os.environ.get("CLAW_VIEW_PROXY_URL", "").strip()


def get_enabled_proxy_url() -> str | None:
    return PROXY_URL if PROXY_ENABLED and PROXY_URL else None
