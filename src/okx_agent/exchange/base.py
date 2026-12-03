"""Public-only market data client interface (zero private APIs or execution)."""

from __future__ import annotations

from abc import ABC, abstractmethod

from okx_agent.models import Candle, TickerSnapshot


class ExchangeError(RuntimeError):
    """Raised when a public market data request fails."""


class PublicExchangeAdapter(ABC):
    """Abstract interface for read-only public market telemetry."""

    @abstractmethod
    async def get_ticker(self, symbol: str) -> TickerSnapshot:
        """Fetch latest public ticker for symbol (e.g. BTC-USDT)."""

    @abstractmethod
    async def get_candles(self, symbol: str, bar: str = "1D", limit: int = 240) -> list[Candle]:
        """Fetch chronological OHLCV candles from public market endpoint."""

    async def close(self) -> None:
        """Release underlying HTTP resources."""
        return None
