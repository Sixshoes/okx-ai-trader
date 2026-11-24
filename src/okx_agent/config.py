"""Application configuration and safety locks."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LIVE_TRADING_CONFIRM_PHRASE = "I_UNDERSTAND_THE_RISK"


class Settings(BaseSettings):
    """Centralized configuration loaded from .env and environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Trading mode & safety lock ---
    trading_mode: Literal["paper", "okx_demo", "okx_live"] = "paper"
    allow_live_trading: str = "false"
    instrument_type: Literal["SPOT", "SWAP"] = "SPOT"

    # --- Paper exchange defaults ---
    paper_initial_usdt: float = Field(default=10000.0, gt=0)
    paper_fee_rate: float = Field(default=0.001, ge=0, le=0.05)

    # --- OKX API credentials ---
    okx_api_key: str = ""
    okx_api_secret: str = ""
    okx_passphrase: str = ""
    okx_base_url: str = "https://www.okx.com"

    # --- Market data & watchlist ---
    watchlist_symbols: str = "BTC-USDT,ETH-USDT,SOL-USDT"
    candle_bar: str = "1H"
    candle_limit: int = Field(default=120, ge=30, le=300)

    # --- Deterministic hard risk guardrails ---
    risk_max_order_usdt: float = Field(default=200.0, gt=0)
    risk_min_order_usdt: float = Field(default=10.0, gt=0)
    risk_max_position_pct: float = Field(default=0.30, gt=0, le=1.0)
    risk_min_cash_reserve_pct: float = Field(default=0.20, ge=0, le=0.95)
    risk_max_daily_loss_pct: float = Field(default=0.05, gt=0, le=1.0)
    risk_max_daily_loss_usdt: float = Field(default=300.0, gt=0)
    risk_max_daily_trades: int = Field(default=10, ge=1, le=500)
    risk_cooldown_minutes: int = Field(default=30, ge=0, le=1440)
    risk_min_confidence: float = Field(default=0.65, ge=0.0, le=1.0)

    # --- Own cloud LLM API fallback ---
    llm_provider_order: str = "gemini,openai_compat"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-4-hydrogen"

    openai_compat_api_key: str = ""
    openai_compat_base_url: str = "https://api.openai.com/v1"
    openai_compat_model: str = "gpt-4o-mini"

    # --- Storage & web server ---
    db_path: str = "data/okx_agent.db"
    web_host: str = "127.0.0.1"
    web_port: int = Field(default=8000, ge=1024, le=65535)
    scheduler_enabled: bool = False
    scheduler_interval_seconds: int = Field(default=900, ge=60, le=86400)

    @field_validator("okx_base_url", "openai_compat_base_url")
    @classmethod
    def strip_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/")

    @model_validator(mode="after")
    def validate_safety_locks(self) -> "Settings":
        if self.trading_mode == "okx_live":
            if self.allow_live_trading != LIVE_TRADING_CONFIRM_PHRASE:
                raise ValueError(
                    "LIVE trading is locked for safety. To unlock okx_live mode, "
                    f"explicitly set ALLOW_LIVE_TRADING={LIVE_TRADING_CONFIRM_PHRASE}."
                )
        if self.trading_mode in ("okx_demo", "okx_live"):
            if not (self.okx_api_key and self.okx_api_secret and self.okx_passphrase):
                raise ValueError(
                    f"TRADING_MODE={self.trading_mode} requires OKX_API_KEY, "
                    "OKX_API_SECRET, and OKX_PASSPHRASE in .env."
                )
        if self.instrument_type == "SWAP":
            raise ValueError(
                "SWAP (perpetual futures) adapter is reserved for future extension. "
                "Currently only INSTRUMENT_TYPE=SPOT is enabled."
            )
        if self.risk_min_order_usdt > self.risk_max_order_usdt:
            raise ValueError("RISK_MIN_ORDER_USDT cannot exceed RISK_MAX_ORDER_USDT.")
        return self

    @property
    def watchlist(self) -> list[str]:
        return [s.strip().upper() for s in self.watchlist_symbols.split(",") if s.strip()]

    @property
    def provider_order(self) -> list[str]:
        return [p.strip().lower() for p in self.llm_provider_order.split(",") if p.strip()]

    @property
    def resolved_db_path(self) -> Path:
        path = Path(self.db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def is_simulated(self) -> bool:
        return self.trading_mode != "okx_live"


def load_settings(**overrides) -> Settings:
    """Load settings from environment/.env with optional keyword overrides."""
    return Settings(**overrides)
