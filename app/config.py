"""Settings: the gateway address, and each application's gateway key and route."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

# Explicit path: a bare load_dotenv() searches parent folders and could pick up
# an unrelated .env from the home directory.
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

APPLICATIONS = ("customer-support", "document-summarizer", "code-assistant")
DEFAULT_BASE_URL = "http://localhost:4000/v1"


@dataclass(frozen=True)
class AppConfig:
    route: str  # model_name in gateway/litellm.yaml
    api_key: str = field(repr=False)  # keep keys out of logs and tracebacks


@dataclass(frozen=True)
class Settings:
    base_url: str
    applications: dict[str, AppConfig]


def _gateway_key(application: str) -> str:
    name = application.upper().replace("-", "_") + "_LITELLM_KEY"
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not set. Run: uv run python scripts/setup_gateway.py")
    return value


def load_settings() -> Settings:
    load_dotenv(ENV_FILE)
    # Each application asks for the route with its own name; gateway/litellm.yaml
    # decides which model answers, so changing models needs no change here.
    return Settings(
        base_url=os.getenv("LITELLM_BASE_URL") or DEFAULT_BASE_URL,
        applications={
            name: AppConfig(route=name, api_key=_gateway_key(name)) for name in APPLICATIONS
        },
    )
