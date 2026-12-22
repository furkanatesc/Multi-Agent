"""Hub process settings from ``ORCHESTRA_*`` environment variables."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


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
