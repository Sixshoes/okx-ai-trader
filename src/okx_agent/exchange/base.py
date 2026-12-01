"""Unified exchange adapter interface (SPOT active, SWAP reserved)."""

from __future__ import annotations

import asyncio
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
    async def get_candles(self, symbol: str, bar: str = "1D", limit: int = 240) -> list[Candle]:
        """Fetch chronological OHLCV candles."""

    async def get_market_snapshot(
        self,
        symbol: str,
        bar: str = "1D",
        limit: int = 240,
        swing_bar: str | None = "4H",
    ) -> MarketSnapshot:
        """Fetch ticker + primary macro timeframe + optional swing confirmation timeframe."""
        sym = symbol.upper()
        if swing_bar and swing_bar != bar:
            ticker, primary_candles, swing_candles = await asyncio.gather(
                self.get_ticker(sym),
                self.get_candles(sym, bar=bar, limit=limit),
                self.get_candles(sym, bar=swing_bar, limit=180),
            )
            indicators = compute_indicators(primary_candles, bar=bar)
            swing_indicators = compute_indicators(swing_candles, bar=swing_bar)
        else:
            ticker, primary_candles = await asyncio.gather(
                self.get_ticker(sym),
                self.get_candles(sym, bar=bar, limit=limit),
            )
            indicators = compute_indicators(primary_candles, bar=bar)
            swing_indicators = None

        ordered_primary = sorted(primary_candles, key=lambda c: c.timestamp_ms)
        sparkline = [round(c.close, 6) for c in ordered_primary[-30:]]

        return MarketSnapshot(
            symbol=sym,
            instrument_type=self.instrument_type,
            ticker=ticker,
            indicators=indicators,
            swing_indicators=swing_indicators,
            sparkline=sparkline,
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
