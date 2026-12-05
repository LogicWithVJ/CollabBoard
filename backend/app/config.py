"""Application configuration loaded from environment variables."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for a CollabBoard server instance."""

    model_config = SettingsConfigDict(
        env_prefix="COLLABBOARD_",
        env_file=".env",
        extra="ignore",
    )

    instance_id: str = f"node-{uuid.uuid4().hex[:6]}"
    redis_url: str = "redis://127.0.0.1:6379/0"
    pubsub_mode: Literal["auto", "redis", "memory"] = "auto"
    cors_origins: list[str] = ["*"]
    max_ot_history: int = 2000
    snapshot_ttl_seconds: int = 86400


settings = Settings()
