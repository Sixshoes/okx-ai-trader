"""Unified exchange adapter interface (SPOT active, SWAP reserved)."""

from __future__ import annotations

from abc import ABC, abstractmethod

from okx_agent.market.indicators import compute_indicators
from okx_agent.models import (
    AccountSnapshot,
    Candle,
    InstrumentType,
    MarketSnapshot,
    OrderRecord,
    TickerSnapshot,
    TradeAction,
)


class ExchangeError(RuntimeError):
    """Raised when an exchange request fails."""


class ExchangeAdapter(ABC):
    """Abstract interface decoupling strategy/risk/web layers from exchange implementation."""

    trading_mode: str
    instrument_type: InstrumentType = InstrumentType.SPOT

    @abstractmethod
    async def get_ticker(self, symbol: str) -> TickerSnapshot:
        """Fetch latest ticker for symbol (e.g. BTC-USDT)."""

    @abstractmethod
    async def get_candles(self, symbol: str, bar: str = "1H", limit: int = 120) -> list[Candle]:
        """Fetch chronological OHLCV candles."""

    async def get_market_snapshot(
        self, symbol: str, bar: str = "1H", limit: int = 120
    ) -> MarketSnapshot:
        """Fetch ticker + candles and compute technical indicators."""
        ticker = await self.get_ticker(symbol)
        candles = await self.get_candles(symbol, bar=bar, limit=limit)
        indicators = compute_indicators(candles, bar=bar)
        return MarketSnapshot(
            symbol=symbol.upper(),
            instrument_type=self.instrument_type,
            ticker=ticker,
            indicators=indicators,
        )

    @abstractmethod
    async def get_account_snapshot(self, watchlist: list[str]) -> AccountSnapshot:
        """Fetch balances, open spot positions, equity, and daily PnL."""

    @abstractmethod
    async def place_spot_market_order(
        self,
        symbol: str,
        side: TradeAction,
        usdt_amount: float,
        sell_all: bool = False,
    ) -> OrderRecord:
        """Execute a spot market BUY or SELL order."""

    async def close(self) -> None:
        """Release underlying HTTP resources."""
        return None
