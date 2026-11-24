"""OKX v5 REST API client supporting public market data, Demo Trading, and Live Spot."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

from okx_agent.db import Database
from okx_agent.exchange.base import ExchangeAdapter, ExchangeError
from okx_agent.models import (
    AccountSnapshot,
    Candle,
    InstrumentType,
    OrderRecord,
    OrderStatus,
    SpotPosition,
    TickerSnapshot,
    TradeAction,
)


def _okx_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class OKXClient(ExchangeAdapter):
    """OKX v5 REST API adapter with simulated trading header support."""

    def __init__(
        self,
        *,
        db: Database,
        base_url: str = "https://www.okx.com",
        api_key: str = "",
        api_secret: str = "",
        passphrase: str = "",
        simulated: bool = True,
        timeout: float = 15.0,
    ) -> None:
        self.db = db
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.simulated = simulated
        self.trading_mode = "okx_demo" if simulated else "okx_live"
        self.instrument_type = InstrumentType.SPOT
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout,
            headers={"User-Agent": "okx-ai-trader/0.1.0"},
        )

    async def close(self) -> None:
        await self._client.aclose()

    def _sign_headers(self, method: str, request_path: str, body_str: str = "") -> dict[str, str]:
        if not (self.api_key and self.api_secret and self.passphrase):
            raise ExchangeError(
                "OKX private API credentials are missing. Configure OKX_API_KEY, "
                "OKX_API_SECRET, and OKX_PASSPHRASE in .env, or use TRADING_MODE=paper."
            )
        ts = _okx_timestamp()
        prehash = f"{ts}{method.upper()}{request_path}{body_str}"
        mac = hmac.new(
            self.api_secret.encode("utf-8"),
            prehash.encode("utf-8"),
            hashlib.sha256,
        )
        signature = base64.b64encode(mac.digest()).decode("utf-8")
        headers = {
            "OK-ACCESS-KEY": self.api_key,
            "OK-ACCESS-SIGN": signature,
            "OK-ACCESS-TIMESTAMP": ts,
            "OK-ACCESS-PASSPHRASE": self.passphrase,
            "Content-Type": "application/json",
        }
        if self.simulated:
            headers["x-simulated-trading"] = "1"
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        private: bool = False,
    ) -> list[dict[str, Any]]:
        query = ""
        if params:
            encoded = str(httpx.QueryParams(params))
            if encoded:
                query = f"?{encoded}"
        request_path = f"{path}{query}"
        body_str = json.dumps(json_body, separators=(",", ":")) if json_body is not None else ""
        headers = self._sign_headers(method, request_path, body_str) if private else {}

        try:
            resp = await self._client.request(
                method=method.upper(),
                url=request_path,
                content=body_str if body_str else None,
                headers=headers,
            )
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

    # --- Public Market Data ---

    async def get_ticker(self, symbol: str) -> TickerSnapshot:
        inst_id = symbol.upper()
        data = await self._request("GET", "/api/v5/market/ticker", params={"instId": inst_id})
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

    async def get_candles(self, symbol: str, bar: str = "1H", limit: int = 120) -> list[Candle]:
        inst_id = symbol.upper()
        data = await self._request(
            "GET",
            "/api/v5/market/candles",
            params={"instId": inst_id, "bar": bar, "limit": str(min(limit, 300))},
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

    # --- Private Account & Spot Trading ---

    async def get_account_snapshot(self, watchlist: list[str]) -> AccountSnapshot:
        data = await self._request("GET", "/api/v5/account/balance", private=True)
        if not data:
            raise ExchangeError("OKX returned empty balance response.")
        account = data[0]
        total_eq = _safe_float(account.get("totalEq"))
        details = account.get("details", [])

        available_usdt = 0.0
        positions: list[SpotPosition] = []
        watchlist_bases = {s.split("-")[0].upper(): s.upper() for s in watchlist if "-" in s}

        for d in details:
            ccy = str(d.get("ccy", "")).upper()
            avail = _safe_float(d.get("availBal"))
            cash_bal = _safe_float(d.get("cashBal"))
            eq_usd = _safe_float(d.get("eqUsd"))
            if ccy == "USDT":
                available_usdt = avail
                continue
            if cash_bal <= 1e-10:
                continue
            symbol = watchlist_bases.get(ccy, f"{ccy}-USDT")
            mark_price = (eq_usd / cash_bal) if cash_bal > 0 else 0.0
            avg_px = _safe_float(d.get("openAvgPx")) or _safe_float(d.get("accAvgPx")) or mark_price
            unrealized = (mark_price - avg_px) * cash_bal if avg_px > 0 else 0.0
            unrealized_pct = ((mark_price - avg_px) / avg_px * 100.0) if avg_px > 0 else 0.0
            positions.append(
                SpotPosition(
                    symbol=symbol,
                    base_ccy=ccy,
                    quantity=round(cash_bal, 8),
                    avg_entry_price=round(avg_px, 6),
                    mark_price=round(mark_price, 6),
                    market_value_usdt=round(eq_usd, 2),
                    unrealized_pnl_usdt=round(unrealized, 2),
                    unrealized_pnl_pct=round(unrealized_pct, 2),
                )
            )

        baseline = self.db.get_or_init_daily_baseline(self.trading_mode, total_eq)
        daily_pnl = total_eq - baseline
        daily_pnl_pct = (daily_pnl / baseline * 100.0) if baseline > 0 else 0.0

        return AccountSnapshot(
            trading_mode=self.trading_mode,
            total_equity_usdt=round(total_eq, 2),
            available_usdt=round(available_usdt, 2),
            positions=positions,
            daily_start_equity_usdt=round(baseline, 2),
            daily_pnl_usdt=round(daily_pnl, 2),
            daily_pnl_pct=round(daily_pnl_pct, 2),
        )

    async def place_spot_market_order(
        self,
        symbol: str,
        side: TradeAction,
        usdt_amount: float,
        sell_all: bool = False,
    ) -> OrderRecord:
        inst_id = symbol.upper()
        local_order_id = f"okx_{uuid.uuid4().hex[:12]}"
        if side not in (TradeAction.BUY, TradeAction.SELL):
            return OrderRecord(
                order_id=local_order_id,
                symbol=inst_id,
                side=side,
                status=OrderStatus.SKIPPED,
                trading_mode=self.trading_mode,
            )

        body: dict[str, Any] = {
            "instId": inst_id,
            "tdMode": "cash",
            "ordType": "market",
            "clOrdId": local_order_id.replace("_", "")[:32],
        }

        if side == TradeAction.BUY:
            body["side"] = "buy"
            body["sz"] = f"{usdt_amount:.2f}"
            body["tgtCcy"] = "quote_ccy"
        else:
            # Convert requested USDT value (or full balance) into base currency quantity
            base_ccy = inst_id.split("-")[0]
            ticker = await self.get_ticker(inst_id)
            account = await self.get_account_snapshot([inst_id])
            pos = next((p for p in account.positions if p.base_ccy == base_ccy), None)
            avail_qty = pos.quantity if pos else 0.0
            if avail_qty <= 1e-10:
                return OrderRecord(
                    order_id=local_order_id,
                    symbol=inst_id,
                    side=side,
                    status=OrderStatus.FAILED,
                    requested_usdt=usdt_amount,
                    trading_mode=self.trading_mode,
                    error_message=f"No {base_ccy} balance available to sell.",
                )
            qty = avail_qty if sell_all else min(avail_qty, usdt_amount / max(ticker.last, 1e-9))
            body["side"] = "sell"
            body["sz"] = f"{qty:.8f}".rstrip("0").rstrip(".")
            body["tgtCcy"] = "base_ccy"

        try:
            res = await self._request("POST", "/api/v5/trade/order", json_body=body, private=True)
            item = res[0] if res else {}
            s_code = str(item.get("sCode", ""))
            if s_code != "0":
                return OrderRecord(
                    order_id=local_order_id,
                    symbol=inst_id,
                    side=side,
                    status=OrderStatus.FAILED,
                    requested_usdt=usdt_amount,
                    trading_mode=self.trading_mode,
                    error_message=f"OKX order rejected ({s_code}): {item.get('sMsg', '')}",
                )
            ext_id = str(item.get("ordId", ""))
            filled_qty, filled_price, fee_usdt, status = await self._fetch_order_fill(
                inst_id, ext_id
            )
            return OrderRecord(
                order_id=local_order_id,
                symbol=inst_id,
                side=side,
                status=status,
                requested_usdt=usdt_amount,
                filled_qty=filled_qty,
                filled_price=filled_price,
                fee_usdt=fee_usdt,
                trading_mode=self.trading_mode,
                external_order_id=ext_id,
            )
        except ExchangeError as exc:
            return OrderRecord(
                order_id=local_order_id,
                symbol=inst_id,
                side=side,
                status=OrderStatus.FAILED,
                requested_usdt=usdt_amount,
                trading_mode=self.trading_mode,
                error_message=str(exc),
            )

    async def _fetch_order_fill(
        self, inst_id: str, ord_id: str
    ) -> tuple[float, float, float, OrderStatus]:
        if not ord_id:
            return 0.0, 0.0, 0.0, OrderStatus.SUBMITTED
        try:
            details = await self._request(
                "GET",
                "/api/v5/trade/order",
                params={"instId": inst_id, "ordId": ord_id},
                private=True,
            )
            if not details:
                return 0.0, 0.0, 0.0, OrderStatus.SUBMITTED
            d = details[0]
            state = str(d.get("state", ""))
            filled_qty = _safe_float(d.get("accFillSz"))
            avg_px = _safe_float(d.get("avgPx"))
            fee = abs(_safe_float(d.get("fee")))
            status = OrderStatus.FILLED if state == "filled" else OrderStatus.SUBMITTED
            return filled_qty, avg_px, fee, status
        except ExchangeError:
            return 0.0, 0.0, 0.0, OrderStatus.SUBMITTED
