"""Minimal zero-key configuration loaded optionally from .env or environment variables."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings (no API keys or secrets required)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    okx_base_url: str = "https://www.okx.com"
    fee_rate: float = Field(default=0.001, ge=0.0, lt=0.1)
    db_path: str = "data/okx_agent.db"
    web_host: str = "127.0.0.1"
    web_port: int = Field(default=8000, ge=1024, le=65535)

    @field_validator("okx_base_url")
    @classmethod
    def strip_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/")

    @property
    def resolved_db_path(self) -> Path:
        path = Path(self.db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path


def load_settings(**overrides) -> Settings:
    """Load settings from environment/.env with optional keyword overrides."""
    return Settings(**overrides)
