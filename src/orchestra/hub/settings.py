"""Hub process settings from ``ORCHESTRA_*`` environment variables."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.orchestra.hub.config import ConfigError

# An enabled hub refuses to start with a set token shorter than this.
MIN_OPERATOR_TOKEN_LENGTH = 16


class HubSettings(BaseSettings):
    """Process-level settings; services, budgets and prices live in YAML."""

    model_config = SettingsConfigDict(
        env_prefix="ORCHESTRA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    ENABLED: bool = False
    CONFIG_PATH: Path = Path("orchestra.yaml")
    OPERATOR_NAME: str = ""
    OPERATOR_TOKEN: SecretStr = SecretStr("")
    EMBEDDER: Literal["fastembed", "hash"] = "fastembed"
    EMBED_MODEL: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    # Must equal migration 003_orchestra's vector(384); build_hub enforces it.
    EMBED_DIM: int = 384
    WS_POLL_SECONDS: float = 1.0
    SWEEP_SECONDS: float = 30.0


def startup_settings() -> HubSettings:
    """Read ``ORCHESTRA_*`` for app startup; ConfigError if the hub must not start.

    Fail closed even when the hub is off: a malformed variable (for example
    ``ORCHESTRA_ENABLED=maybe``) stops the process, and the message names it.
    An enabled hub also needs a non-blank ``ORCHESTRA_OPERATOR_NAME``, since
    every approval records it, and a set ``ORCHESTRA_OPERATOR_TOKEN`` of at
    least ``MIN_OPERATOR_TOKEN_LENGTH`` characters after stripping. A blank
    token is allowed: the API then fails closed with 503.
    """
    try:
        settings = HubSettings()
    except ValidationError as exc:
        details = "; ".join(
            f"ORCHESTRA_{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
            for e in exc.errors()
        )
        raise ConfigError(details) from exc
    if settings.ENABLED and not settings.OPERATOR_NAME.strip():
        raise ConfigError(
            "ORCHESTRA_OPERATOR_NAME is blank; approvals must name an operator"
        )
    token = settings.OPERATOR_TOKEN.get_secret_value().strip()
    if settings.ENABLED and 0 < len(token) < MIN_OPERATOR_TOKEN_LENGTH:
        raise ConfigError(
            "ORCHESTRA_OPERATOR_TOKEN is too short; use at least "
            f"{MIN_OPERATOR_TOKEN_LENGTH} characters"
        )
    return settings
