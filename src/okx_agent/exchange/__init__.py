"""Exchange factory selecting PaperExchange, OKX Demo, or OKX Live."""

from __future__ import annotations

from okx_agent.config import Settings
from okx_agent.db import Database
from okx_agent.exchange.base import ExchangeAdapter
from okx_agent.exchange.okx_client import OKXClient
from okx_agent.exchange.paper_exchange import PaperExchange


def build_exchange(settings: Settings, db: Database) -> ExchangeAdapter:
    """Create the configured exchange adapter respecting safety locks."""
    if settings.trading_mode == "paper":
        public_client = OKXClient(
            db=db,
            base_url=settings.okx_base_url,
            simulated=True,
        )
        return PaperExchange(
            db=db,
            market_client=public_client,
            initial_usdt=settings.paper_initial_usdt,
            fee_rate=settings.paper_fee_rate,
        )

    return OKXClient(
        db=db,
        base_url=settings.okx_base_url,
        api_key=settings.okx_api_key,
        api_secret=settings.okx_api_secret,
        passphrase=settings.okx_passphrase,
        simulated=(settings.trading_mode == "okx_demo"),
    )
