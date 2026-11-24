"""Local FastAPI server and REST API for the OKX AI Trading Agent Dashboard."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from okx_agent.config import Settings
from okx_agent.exchange.base import ExchangeError
from okx_agent.llm.base import LLMProviderError, NoLLMProviderError
from okx_agent.models import DashboardStatus, RiskConfigPatch, TradeDecision
from okx_agent.runtime import AgentRuntime, create_runtime

STATIC_DIR = Path(__file__).parent / "static"


class KillSwitchPayload(BaseModel):
    active: bool
    reason: str = ""


class SchedulerPayload(BaseModel):
    enabled: bool
    interval_seconds: int | None = Field(default=None, ge=60, le=86400)


class RunCloudPayload(BaseModel):
    symbols: list[str] | None = None


def create_app(
    *,
    settings: Settings | None = None,
    runtime: AgentRuntime | None = None,
) -> FastAPI:
    """Create configured FastAPI application."""
    external_runtime = runtime

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        rt = external_runtime or create_runtime(settings)
        app.state.runtime = rt
        if rt.settings.scheduler_enabled:
            rt.scheduler.start()
        try:
            yield
        finally:
            if external_runtime is None:
                await rt.close()

    app = FastAPI(
        title="OKX Dual-Engine AI Trading Agent",
        version="0.1.0",
        lifespan=lifespan,
    )

    def get_rt() -> AgentRuntime:
        return app.state.runtime

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        rt = get_rt()
        return {
            "status": "ok",
            "trading_mode": rt.settings.trading_mode,
            "is_simulated": rt.settings.is_simulated,
        }

    @app.get("/api/status", response_model=DashboardStatus)
    async def get_status() -> DashboardStatus:
        rt = get_rt()
        try:
            account = await rt.orchestrator.fetch_account(record_snapshot=False)
        except ExchangeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        kill_switch, kill_reason = rt.db.get_kill_switch()
        return DashboardStatus(
            trading_mode=rt.settings.trading_mode,
            is_simulated=rt.settings.is_simulated,
            instrument_type=rt.settings.instrument_type,
            kill_switch=kill_switch,
            kill_switch_reason=kill_reason,
            scheduler_running=rt.scheduler.is_running,
            scheduler_interval_seconds=rt.scheduler.interval_seconds,
            configured_llm_providers=rt.llm_router.configured_providers(),
            active_llm_ready=rt.llm_router.has_available_provider(),
            account=account,
            risk=rt.risk_engine.get_config(),
            recent_decisions=rt.db.list_decisions(limit=30),
            recent_orders=rt.db.list_orders(limit=30),
            equity_history=rt.db.list_equity_snapshots(rt.settings.trading_mode, limit=60),
        )

    @app.get("/api/markets")
    async def get_markets(symbols: str | None = None) -> dict[str, Any]:
        rt = get_rt()
        target_symbols = (
            [s.strip().upper() for s in symbols.split(",") if s.strip()]
            if symbols
            else rt.settings.watchlist
        )
        try:
            snapshots = await rt.orchestrator.fetch_all_markets(target_symbols)
        except ExchangeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"markets": [m.model_dump() for m in snapshots]}

    @app.post("/api/kill-switch")
    async def toggle_kill_switch(payload: KillSwitchPayload) -> dict[str, Any]:
        rt = get_rt()
        reason = payload.reason.strip() or ("儀表板手動觸發緊急停機" if payload.active else "")
        rt.db.set_kill_switch(payload.active, reason)
        if payload.active and rt.scheduler.is_running:
            await rt.scheduler.stop()
        return {
            "kill_switch": payload.active,
            "kill_switch_reason": reason if payload.active else "",
            "scheduler_running": rt.scheduler.is_running,
        }

    @app.patch("/api/risk")
    async def update_risk(patch: RiskConfigPatch) -> dict[str, Any]:
        rt = get_rt()
        try:
            updated = rt.risk_engine.update_config(patch)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return updated.model_dump()

    @app.post("/api/decisions/submit")
    async def submit_decision(decision: TradeDecision) -> dict[str, Any]:
        rt = get_rt()
        try:
            result = await rt.orchestrator.submit_decision(decision)
        except ExchangeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return result.model_dump()

    @app.post("/api/agent/run-once")
    async def run_cloud_once(payload: RunCloudPayload | None = None) -> dict[str, Any]:
        rt = get_rt()
        symbols = payload.symbols if payload and payload.symbols else None
        try:
            results = await rt.orchestrator.run_cloud_llm_cycle(symbols=symbols)
        except NoLLMProviderError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (LLMProviderError, ExchangeError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"results": [r.model_dump() for r in results]}

    @app.post("/api/scheduler")
    async def configure_scheduler(payload: SchedulerPayload) -> dict[str, Any]:
        rt = get_rt()
        if payload.enabled:
            kill_active, reason = rt.db.get_kill_switch()
            if kill_active:
                raise HTTPException(
                    status_code=400,
                    detail=f"緊急停機開關啟動中（{reason}），請先解除急停再啟動排程。",
                )
            rt.scheduler.start(interval_seconds=payload.interval_seconds)
        else:
            await rt.scheduler.stop()
            if payload.interval_seconds is not None:
                rt.scheduler.interval_seconds = payload.interval_seconds
        return {
            "scheduler_running": rt.scheduler.is_running,
            "scheduler_interval_seconds": rt.scheduler.interval_seconds,
            "last_run_at": rt.scheduler.last_run_at,
            "last_error": rt.scheduler.last_error,
        }

    @app.post("/api/paper/reset")
    async def reset_paper_account() -> dict[str, Any]:
        rt = get_rt()
        if rt.settings.trading_mode != "paper":
            raise HTTPException(
                status_code=400,
                detail="僅 paper 本地紙上模擬模式支援重置虛擬帳戶。",
            )
        rt.db.reset_paper_account(rt.settings.paper_initial_usdt)
        account = await rt.orchestrator.fetch_account(record_snapshot=True)
        return {"status": "reset", "account": account.model_dump()}

    return app


def run(host: str | None = None, port: int | None = None) -> None:
    """Start local Uvicorn server."""
    from okx_agent.config import load_settings

    cfg = load_settings()
    uvicorn.run(
        create_app(settings=cfg),
        host=host or cfg.web_host,
        port=port or cfg.web_port,
        log_level="info",
    )
