"""Shared runtime wiring and live hot-reload support for Web, CLI, MCP Server, and tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from okx_agent.agent.orchestrator import TradingOrchestrator
from okx_agent.agent.position_guard import PositionGuardEngine
from okx_agent.agent.scheduler import TradingScheduler
from okx_agent.config import LIVE_TRADING_CONFIRM_PHRASE, Settings, load_settings
from okx_agent.db import Database
from okx_agent.exchange import build_exchange
from okx_agent.exchange.base import ExchangeAdapter
from okx_agent.llm.router import LLMRouter
from okx_agent.risk.engine import RiskEngine
from okx_agent.security.keychain import SecretStore, SecretStoreError, get_default_secret_store
from okx_agent.security.profiles import OKXProfileManager, ProfilePermissionTier
from okx_agent.security.web_auth import LocalAuthManager


def _resolve_effective_settings(
    base_cfg: Settings,
    profile_manager: OKXProfileManager,
) -> tuple[Settings, bool]:
    """Merge non-secret settings with active OKX profile and Keychain-stored secrets."""
    profile_manager.ensure_default_paper_profile()
    active = profile_manager.get_active_profile()
    read_only_mode = active.permission_tier == ProfilePermissionTier.READ_ONLY

    merged = base_cfg.model_dump()
    merged["trading_mode"] = active.trading_mode
    merged["okx_base_url"] = active.base_url or base_cfg.okx_base_url

    if active.trading_mode == "paper":
        merged["okx_api_key"] = ""
        merged["okx_api_secret"] = ""
        merged["okx_passphrase"] = ""
    else:
        api_key, api_secret, passphrase = profile_manager.get_credentials(active.id)
        merged["okx_api_key"] = api_key or base_cfg.okx_api_key
        merged["okx_api_secret"] = api_secret or base_cfg.okx_api_secret
        merged["okx_passphrase"] = passphrase or base_cfg.okx_passphrase
        if active.trading_mode == "okx_live":
            # Read-Only live profiles view balances while RiskEngine strictly blocks all orders;
            # live_trade profiles already passed LIVE_TRADING_CONFIRM_PHRASE on activation.
            if active.permission_tier in (
                ProfilePermissionTier.READ_ONLY,
                ProfilePermissionTier.LIVE_TRADE,
            ):
                merged["allow_live_trading"] = LIVE_TRADING_CONFIRM_PHRASE

    try:
        kc_gemini = profile_manager.get_llm_secret("gemini_api_key")
    except SecretStoreError:
        kc_gemini = ""
    try:
        kc_openai = profile_manager.get_llm_secret("openai_compat_api_key")
    except SecretStoreError:
        kc_openai = ""
    merged["gemini_api_key"] = kc_gemini or base_cfg.gemini_api_key
    merged["openai_compat_api_key"] = kc_openai or base_cfg.openai_compat_api_key

    effective_cfg = Settings(_env_file=None, **merged)
    return effective_cfg, read_only_mode


@dataclass
class AgentRuntime:
    settings: Settings
    db: Database
    exchange: ExchangeAdapter
    risk_engine: RiskEngine
    llm_router: LLMRouter
    orchestrator: TradingOrchestrator
    scheduler: TradingScheduler
    position_guard: PositionGuardEngine = field(default=None)  # type: ignore[assignment]
    secret_store: SecretStore = field(default=None)  # type: ignore[assignment]
    profile_manager: OKXProfileManager = field(default=None)  # type: ignore[assignment]
    auth_manager: LocalAuthManager = field(default=None)  # type: ignore[assignment]
    env_path: Path = Path(".env")

    def __post_init__(self) -> None:
        if self.position_guard is None:
            self.position_guard = PositionGuardEngine(self.orchestrator)
        if self.scheduler.position_guard is None:
            self.scheduler.position_guard = self.position_guard
        if self.secret_store is None:
            self.secret_store = get_default_secret_store(vault_dir=self.db.db_path.parent)
        if self.profile_manager is None:
            self.profile_manager = OKXProfileManager(self.db, self.secret_store)
        self.profile_manager.ensure_default_paper_profile()
        if self.auth_manager is None:
            self.auth_manager = LocalAuthManager(self.db)

    async def reload(self, new_settings: Settings | None = None) -> None:
        """Hot-reload exchange, risk engine, LLM router, and scheduler without restarting server."""
        was_running = self.scheduler.is_running
        await self.scheduler.stop()
        await self.exchange.close()

        base_cfg = new_settings or self.settings
        if Path(base_cfg.resolved_db_path) != self.db.db_path:
            self.db = Database(base_cfg.resolved_db_path)
            self.profile_manager = OKXProfileManager(self.db, self.secret_store)
            self.auth_manager = LocalAuthManager(self.db)

        effective_cfg, read_only_mode = _resolve_effective_settings(
            base_cfg,
            self.profile_manager,
        )
        self.settings = effective_cfg
        self.exchange = build_exchange(effective_cfg, self.db)
        self.risk_engine = RiskEngine(
            effective_cfg,
            self.db,
            read_only_mode=read_only_mode,
        )
        self.llm_router = LLMRouter.from_settings(effective_cfg)
        self.orchestrator = TradingOrchestrator(
            settings=effective_cfg,
            db=self.db,
            exchange=self.exchange,
            risk_engine=self.risk_engine,
            llm_router=self.llm_router,
        )
        self.position_guard = PositionGuardEngine(self.orchestrator)
        self.scheduler = TradingScheduler(
            orchestrator=self.orchestrator,
            interval_seconds=effective_cfg.scheduler_interval_seconds,
            position_guard=self.position_guard,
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
    secret_store: SecretStore | None = None,
) -> AgentRuntime:
    """Instantiate a fully wired AgentRuntime from .env / provided Settings + Keychain."""
    base_cfg = settings or load_settings()
    db = Database(base_cfg.resolved_db_path)
    store = secret_store or get_default_secret_store(vault_dir=db.db_path.parent)
    profile_manager = OKXProfileManager(db, store)
    profile_manager.ensure_default_paper_profile()
    auth_manager = LocalAuthManager(db)

    effective_cfg, read_only_mode = _resolve_effective_settings(base_cfg, profile_manager)
    exchange = build_exchange(effective_cfg, db)
    risk_engine = RiskEngine(effective_cfg, db, read_only_mode=read_only_mode)
    llm_router = LLMRouter.from_settings(effective_cfg)
    orchestrator = TradingOrchestrator(
        settings=effective_cfg,
        db=db,
        exchange=exchange,
        risk_engine=risk_engine,
        llm_router=llm_router,
    )
    position_guard = PositionGuardEngine(orchestrator)
    scheduler = TradingScheduler(
        orchestrator=orchestrator,
        interval_seconds=effective_cfg.scheduler_interval_seconds,
        position_guard=position_guard,
    )
    return AgentRuntime(
        settings=effective_cfg,
        db=db,
        exchange=exchange,
        risk_engine=risk_engine,
        llm_router=llm_router,
        orchestrator=orchestrator,
        scheduler=scheduler,
        position_guard=position_guard,
        secret_store=store,
        profile_manager=profile_manager,
        auth_manager=auth_manager,
        env_path=Path(env_path),
    )
