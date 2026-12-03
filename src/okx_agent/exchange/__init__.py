"""Public-only exchange market client exports."""

from __future__ import annotations

from okx_agent.config import Settings
from okx_agent.exchange.base import ExchangeError, PublicExchangeAdapter
from okx_agent.exchange.okx_client import OKXClient


def build_public_client(settings: Settings) -> OKXClient:
    """Create the zero-key OKX public market data client."""
    return OKXClient(base_url=settings.okx_base_url)


__all__ = ["ExchangeError", "OKXClient", "PublicExchangeAdapter", "build_public_client"]
