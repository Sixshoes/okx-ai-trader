"""Zero-Key FastAPI server for the PokéTrade OKX dual-person spot ledger dashboard."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any, Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from okx_agent.calculator import calculate_principal_recovery
from okx_agent.config import Settings, load_settings
from okx_agent.exchange.base import ExchangeError
from okx_agent.market.indicators import build_chart_series, compute_indicators
from okx_agent.runtime import AppRuntime, create_runtime

STATIC_DIR = Path(__file__).parent / "static"


class CalcPayload(BaseModel):
    cost_usdt: float = Field(gt=0)
    original_qty: float = Field(gt=0)
    target_price: float = Field(gt=0)
    fee_rate: float = Field(default=0.001, ge=0.0, lt=0.1)
    entry_price: float | None = Field(default=None, gt=0)


class PortfolioPatchPayload(BaseModel):
    total_btc: float | None = Field(default=None, ge=0)
    cash_usdt: float | None = Field(default=None, ge=0)
    display_name: str | None = None


class OrderCreatePayload(BaseModel):
    account_id: str
    symbol: str = "BTC-USDT"
    side: Literal["BUY", "SELL"] = "SELL"
    order_price: float = Field(gt=0)
    current_qty: float = Field(gt=0)
    cost_usdt: float = Field(ge=0)
    note: str = ""


class OrderPatchPayload(BaseModel):
    side: Literal["BUY", "SELL"] | None = None
    order_price: float | None = Field(default=None, gt=0)
    current_qty: float | None = Field(default=None, gt=0)
    cost_usdt: float | None = Field(default=None, ge=0)
    note: str | None = None
    is_active: bool | None = None


class OrderSettlePayload(BaseModel):
    apply_to_balance: bool = True
    executed_qty: float | None = Field(default=None, gt=0)


class StakingPatchPayload(BaseModel):
    total_qty: float | None = Field(default=None, ge=0)
    avg_cost: float | None = Field(default=None, ge=0)
    first_unlock_date: str | None = None
    first_unlock_qty: float | None = Field(default=None, ge=0)
    note: str | None = None


def create_app(
    *,
    settings: Settings | None = None,
    runtime: AppRuntime | None = None,
) -> FastAPI:
    """Create configured zero-key FastAPI application."""
    external_runtime = runtime

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        rt = external_runtime or create_runtime(settings)
        app.state.runtime = rt
        try:
            yield
        finally:
            if external_runtime is None:
                await rt.close()

    app = FastAPI(
        title="PokéTrade OKX Zero-Key Spot Ledger",
        version="0.2.0",
        lifespan=lifespan,
    )

    def get_rt() -> AppRuntime:
        return app.state.runtime

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "mode": "zero-key-public"}

    @app.get("/api/dashboard")
    async def get_dashboard() -> dict[str, Any]:
        rt = get_rt()
        try:
            return await rt.build_dashboard_snapshot()
        except ExchangeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/markets/{symbol}/candles")
    async def get_market_candles(
        symbol: str,
        bar: Literal["4H", "1D", "1W"] = "1D",
        limit: int = Query(default=180, ge=30, le=260),
    ) -> dict[str, Any]:
        rt = get_rt()
        sym = symbol.strip().upper()
        if "-" not in sym:
            raise HTTPException(status_code=400, detail="交易對格式須為 BASE-USDT，例如 BTC-USDT。")
        try:
            ticker, candles = await asyncio.gather(
                rt.client.get_ticker(sym),
                rt.client.get_candles(sym, bar=bar, limit=limit),
            )
        except ExchangeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        series = build_chart_series(candles)
        indicators = compute_indicators(candles, bar=bar)

        portfolios = {p.account_id: p.display_name for p in rt.db.list_portfolios()}
        active_orders = [
            {
                **o.model_dump(),
                "account_name": portfolios.get(o.account_id, o.account_id),
            }
            for o in rt.db.list_limit_orders(active_only=True, symbol=sym)
        ]

        return {
            "symbol": sym,
            "bar": bar,
            "ticker": ticker.model_dump(),
            "indicators": indicators.model_dump(),
            "series": series,
            "limit_orders": active_orders,
        }

    @app.post("/api/calc")
    async def calc_principal_recovery(payload: CalcPayload) -> dict[str, Any]:
        try:
            result = calculate_principal_recovery(
                cost_usdt=payload.cost_usdt,
                original_qty=payload.original_qty,
                target_price=payload.target_price,
                fee_rate=payload.fee_rate,
                entry_price=payload.entry_price,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return result.model_dump()

    @app.patch("/api/portfolios/{account_id}")
    async def update_portfolio(account_id: str, payload: PortfolioPatchPayload) -> dict[str, Any]:
        rt = get_rt()
        try:
            updated = rt.db.update_portfolio(
                account_id,
                total_btc=payload.total_btc,
                cash_usdt=payload.cash_usdt,
                display_name=payload.display_name,
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"portfolio": updated.model_dump()}

    @app.post("/api/orders")
    async def create_order(payload: OrderCreatePayload) -> dict[str, Any]:
        rt = get_rt()
        try:
            order = rt.db.create_limit_order(
                account_id=payload.account_id,
                symbol=payload.symbol,
                side=payload.side,
                order_price=payload.order_price,
                current_qty=payload.current_qty,
                cost_usdt=payload.cost_usdt,
                note=payload.note,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"order": order.model_dump()}

    @app.patch("/api/orders/{order_id}")
    async def update_order(order_id: int, payload: OrderPatchPayload) -> dict[str, Any]:
        rt = get_rt()
        try:
            order = rt.db.update_limit_order(
                order_id,
                side=payload.side,
                order_price=payload.order_price,
                current_qty=payload.current_qty,
                cost_usdt=payload.cost_usdt,
                note=payload.note,
                is_active=payload.is_active,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"order": order.model_dump()}

    @app.post("/api/orders/{order_id}/settle")
    async def settle_order(
        order_id: int,
        payload: OrderSettlePayload | None = None,
    ) -> dict[str, Any]:
        rt = get_rt()
        apply_balance = payload.apply_to_balance if payload else True
        executed_qty = payload.executed_qty if payload else None
        try:
            order, portfolio = rt.db.settle_limit_order(
                order_id,
                apply_to_balance=apply_balance,
                executed_qty=executed_qty,
                fee_rate=rt.settings.fee_rate,
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "order": order.model_dump(),
            "portfolio": portfolio.model_dump(),
        }

    @app.delete("/api/orders/{order_id}")
    async def delete_order(order_id: int) -> dict[str, Any]:
        rt = get_rt()
        deleted = rt.db.delete_limit_order(order_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"找不到掛單 #{order_id}")
        return {"deleted": True, "order_id": order_id}

    @app.patch("/api/staking")
    async def update_staking(payload: StakingPatchPayload) -> dict[str, Any]:
        rt = get_rt()
        if payload.first_unlock_date is not None:
            try:
                date.fromisoformat(payload.first_unlock_date.strip())
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail="解鎖日期格式須為 YYYY-MM-DD（例如 2027-01-19）。",
                ) from exc
        try:
            updated = rt.db.update_staking(
                "MERL-USDT",
                total_qty=payload.total_qty,
                avg_cost=payload.avg_cost,
                first_unlock_date=payload.first_unlock_date,
                first_unlock_qty=payload.first_unlock_qty,
                note=payload.note,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"staking": updated.model_dump()}

    return app


def run(host: str | None = None, port: int | None = None) -> None:
    """Entry point for okx-agent-web and okx-agent web."""
    cfg = load_settings()
    app = create_app(settings=cfg)
    uvicorn.run(app, host=host or cfg.web_host, port=port or cfg.web_port, log_level="info")
