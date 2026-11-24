"""Shared runtime wiring and live hot-reload support for Web, CLI, MCP Server, and tests."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from okx_agent.agent.orchestrator import TradingOrchestrator
from okx_agent.agent.scheduler import TradingScheduler
from okx_agent.config import Settings, load_settings
from okx_agent.db import Database
from okx_agent.exchange import build_exchange
from okx_agent.exchange.base import ExchangeAdapter
from okx_agent.llm.router import LLMRouter
from okx_agent.risk.engine import RiskEngine


@dataclass
class AgentRuntime:
    settings: Settings
    db: Database
    exchange: ExchangeAdapter
    risk_engine: RiskEngine
    llm_router: LLMRouter
    orchestrator: TradingOrchestrator
    scheduler: TradingScheduler
    env_path: Path = Path(".env")

    async def reload(self, new_settings: Settings) -> None:
        """Hot-reload exchange, risk engine, LLM router, and scheduler without restarting server."""
        was_running = self.scheduler.is_running
        await self.scheduler.stop()
        await self.exchange.close()

        self.settings = new_settings
        if Path(new_settings.resolved_db_path) != self.db.db_path:
            self.db = Database(new_settings.resolved_db_path)
        self.exchange = build_exchange(new_settings, self.db)
        self.risk_engine = RiskEngine(new_settings, self.db)
        self.llm_router = LLMRouter.from_settings(new_settings)
        self.orchestrator = TradingOrchestrator(
            settings=new_settings,
            db=self.db,
            exchange=self.exchange,
            risk_engine=self.risk_engine,
            llm_router=self.llm_router,
        )
        self.scheduler = TradingScheduler(
            orchestrator=self.orchestrator,
            interval_seconds=new_settings.scheduler_interval_seconds,
        )
        kill_active, _ = self.db.get_kill_switch()
        if was_running and not kill_active:
            self.scheduler.start()

    async def close(self) -> None:
        await self.scheduler.stop()
        await self.exchange.close()


def create_runtime(
    settings: Settings | None = None,
    *,
    env_path: str | Path = ".env",
) -> AgentRuntime:
    """Instantiate a fully wired AgentRuntime from .env / provided Settings."""
    cfg = settings or load_settings()
    db = Database(cfg.resolved_db_path)
    exchange = build_exchange(cfg, db)
    risk_engine = RiskEngine(cfg, db)
    llm_router = LLMRouter.from_settings(cfg)
    orchestrator = TradingOrchestrator(
        settings=cfg,
        db=db,
        exchange=exchange,
        risk_engine=risk_engine,
        llm_router=llm_router,
    )
    scheduler = TradingScheduler(
        orchestrator=orchestrator,
        interval_seconds=cfg.scheduler_interval_seconds,
    )
    return AgentRuntime(
        settings=cfg,
        db=db,
        exchange=exchange,
        risk_engine=risk_engine,
        llm_router=llm_router,
        orchestrator=orchestrator,
        scheduler=scheduler,
        env_path=Path(env_path),
    )
