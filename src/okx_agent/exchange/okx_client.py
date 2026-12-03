"""Public-only OKX v5 REST market client (no API keys, no signing, no orders)."""

from __future__ import annotations

from typing import Any

import httpx

from okx_agent.exchange.base import ExchangeError, PublicExchangeAdapter
from okx_agent.models import Candle, TickerSnapshot


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class OKXClient(PublicExchangeAdapter):
    """Lightweight read-only client for OKX public market ticker and candles."""

    def __init__(
        self,
        *,
        base_url: str = "https://www.okx.com",
        timeout: float = 15.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout,
            headers={"User-Agent": "okx-ai-trader/0.2.0"},
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _get_public(
        self,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> list[Any]:
        try:
            resp = await self._client.get(path, params=params)
            resp.raise_for_status()
            payload = resp.json()
        except httpx.HTTPError as exc:
            raise ExchangeError(f"OKX HTTP error on {path}: {exc}") from exc
        except ValueError as exc:
            raise ExchangeError(f"OKX returned invalid JSON on {path}: {exc}") from exc

        code = str(payload.get("code", ""))
        if code != "0":
            msg = payload.get("msg", "Unknown OKX API error")
            raise ExchangeError(f"OKX API error ({code}): {msg}")
        data = payload.get("data", [])
        return data if isinstance(data, list) else []

    async def get_ticker(self, symbol: str) -> TickerSnapshot:
        """Fetch latest spot ticker via GET /api/v5/market/ticker."""
        inst_id = symbol.upper()
        data = await self._get_public("/api/v5/market/ticker", params={"instId": inst_id})
        if not data:
            raise ExchangeError(f"No ticker returned from OKX for {inst_id}")
        item = data[0]
        last = _safe_float(item.get("last"))
        open_24h = _safe_float(item.get("open24h"))
        change_pct = ((last - open_24h) / open_24h * 100.0) if open_24h > 0 else 0.0
        return TickerSnapshot(
            symbol=inst_id,
            last=last,
            bid=_safe_float(item.get("bidPx")),
            ask=_safe_float(item.get("askPx")),
            high_24h=_safe_float(item.get("high24h")),
            low_24h=_safe_float(item.get("low24h")),
            open_24h=open_24h,
            change_24h_pct=round(change_pct, 2),
            vol_24h_usdt=_safe_float(item.get("volCcy24h")),
            timestamp_ms=int(_safe_float(item.get("ts"))),
        )

    async def get_candles(self, symbol: str, bar: str = "1D", limit: int = 240) -> list[Candle]:
        """Fetch chronological spot candles via GET /api/v5/market/candles."""
        inst_id = symbol.upper()
        data = await self._get_public(
            "/api/v5/market/candles",
            params={"instId": inst_id, "bar": bar, "limit": str(min(max(limit, 1), 300))},
        )
        candles: list[Candle] = []
        # OKX returns newest first: [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm]
        for row in reversed(data):
            if not isinstance(row, list) or len(row) < 6:
                continue
            candles.append(
                Candle(
                    timestamp_ms=int(row[0]),
                    open=_safe_float(row[1]),
                    high=_safe_float(row[2]),
                    low=_safe_float(row[3]),
                    close=_safe_float(row[4]),
                    volume=_safe_float(row[5]),
                )
            )
        if not candles:
            raise ExchangeError(f"No candles returned from OKX for {inst_id} ({bar})")
        return candles
