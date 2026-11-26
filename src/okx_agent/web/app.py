"""Local FastAPI server and REST API for the OKX AI Trading Agent Dashboard."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, ValidationError

from okx_agent.config import Settings
from okx_agent.env_store import mask_secret, write_env_updates
from okx_agent.exchange.base import ExchangeError
from okx_agent.exchange.okx_client import OKXClient
from okx_agent.llm.base import LLMProviderError, NoLLMProviderError
from okx_agent.market.indicators import build_chart_series, compute_indicators
from okx_agent.models import (
    DashboardStatus,
    PositionGuardUpsert,
    RiskConfigPatch,
    TradeDecision,
)
from okx_agent.runtime import AgentRuntime, create_runtime
from okx_agent.security import (
    DEFAULT_PAPER_PROFILE_ID,
    SESSION_COOKIE_NAME,
    KeychainSecretStore,
    OKXProfileManager,
    is_allowed_local_origin,
)

STATIC_DIR = Path(__file__).parent / "static"

_PUBLIC_API_PATHS = frozenset(
    {
        "/",
        "/api/health",
        "/api/security/status",
        "/api/security/unlock",
        "/api/security/pin/setup",
    }
)
_CSRF_EXEMPT_PATHS = frozenset(
    {
        "/api/security/unlock",
        "/api/security/pin/setup",
        "/api/security/lock",
    }
)
_MUTATING_METHODS = frozenset({"POST", "PATCH", "DELETE", "PUT"})


class KillSwitchPayload(BaseModel):
    active: bool
    reason: str = ""


class SchedulerPayload(BaseModel):
    enabled: bool
    interval_seconds: int | None = Field(default=None, ge=300, le=604800)


class RunCloudPayload(BaseModel):
    symbols: list[str] | None = None


class PinSetupPayload(BaseModel):
    pin: str
    current_pin: str | None = None


class PinUnlockPayload(BaseModel):
    pin: str


class ProfileUpsertPayload(BaseModel):
    id: str | None = None
    name: str
    trading_mode: Literal["paper", "okx_demo", "okx_live"]
    permission_tier: Literal["paper", "demo", "read_only", "live_trade"]
    account_label: str = ""
    okx_api_key: str = ""
    okx_api_secret: str = ""
    okx_passphrase: str = ""
    base_url: str = "https://www.okx.com"
    allow_live_trading: str = ""


class ProfileActivatePayload(BaseModel):
    allow_live_trading: str = ""


class ApprovalRejectPayload(BaseModel):
    reason: str = ""


class SettingsUpdatePayload(BaseModel):
    trading_mode: Literal["paper", "okx_demo", "okx_live"] | None = None
    allow_live_trading: str | None = None
    paper_initial_usdt: float | None = Field(default=None, gt=0)
    paper_fee_rate: float | None = Field(default=None, ge=0, le=0.05)

    okx_api_key: str | None = None
    okx_api_secret: str | None = None
    okx_passphrase: str | None = None
    okx_base_url: str | None = None
    clear_okx_credentials: bool = False

    watchlist_symbols: list[str] | None = None
    candle_bar: Literal["4H", "1D", "1W", "1H"] | None = None
    swing_bar: Literal["4H", "1D", "1H", "NONE"] | None = None

    llm_provider_order: list[str] | None = None
    gemini_api_key: str | None = None
    gemini_model: str | None = None
    clear_gemini_key: bool = False

    openai_compat_api_key: str | None = None
    openai_compat_base_url: str | None = None
    openai_compat_model: str | None = None
    clear_openai_compat_key: bool = False

    scheduler_interval_seconds: int | None = Field(default=None, ge=300, le=604800)


class TestOKXPayload(BaseModel):
    trading_mode: Literal["paper", "okx_demo", "okx_live"] = "okx_demo"
    okx_api_key: str | None = None
    okx_api_secret: str | None = None
    okx_passphrase: str | None = None
    okx_base_url: str | None = None


class TestLLMPayload(BaseModel):
    provider: Literal["gemini", "openai_compat"]
    api_key: str | None = None
    model: str | None = None
    base_url: str | None = None


def _build_settings_view(
    cfg: Settings,
    profile_manager: OKXProfileManager | None = None,
) -> dict[str, Any]:
    gemini_key = (
        profile_manager.get_llm_secret("gemini_api_key") if profile_manager else ""
    ) or cfg.gemini_api_key
    openai_key = (
        profile_manager.get_llm_secret("openai_compat_api_key") if profile_manager else ""
    ) or cfg.openai_compat_api_key

    okx_api_key = cfg.okx_api_key
    has_okx_creds = bool(cfg.okx_api_key and cfg.okx_api_secret and cfg.okx_passphrase)
    if profile_manager is not None:
        active = profile_manager.get_active_profile()
        if active.trading_mode != "paper":
            p_key, p_secret, p_pass = profile_manager.get_credentials(active.id)
            if p_key:
                okx_api_key = p_key
            has_okx_creds = bool((p_key or cfg.okx_api_key) and (p_secret or cfg.okx_api_secret) and (p_pass or cfg.okx_passphrase))

    return {
        "trading_mode": cfg.trading_mode,
        "is_simulated": cfg.is_simulated,
        "instrument_type": cfg.instrument_type,
        "paper_initial_usdt": cfg.paper_initial_usdt,
        "paper_fee_rate": cfg.paper_fee_rate,
        "okx_base_url": cfg.okx_base_url,
        "has_okx_credentials": has_okx_creds,
        "okx_api_key_masked": mask_secret(okx_api_key),
        "watchlist": cfg.watchlist,
        "candle_bar": cfg.candle_bar,
        "swing_bar": cfg.swing_bar or "NONE",
        "llm_provider_order": cfg.provider_order,
        "has_gemini_key": bool(gemini_key),
        "gemini_key_masked": mask_secret(gemini_key),
        "gemini_model": cfg.gemini_model,
        "has_openai_compat_key": bool(openai_key),
        "openai_compat_key_masked": mask_secret(openai_key),
        "openai_compat_base_url": cfg.openai_compat_base_url,
        "openai_compat_model": cfg.openai_compat_model,
        "scheduler_interval_seconds": cfg.scheduler_interval_seconds,
    }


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
        version="0.3.0",
        lifespan=lifespan,
    )

    def get_rt() -> AgentRuntime:
        return app.state.runtime

    @app.middleware("http")
    async def security_middleware(request: Request, call_next):
        path = request.url.path
        method = request.method.upper()

        # 1. Localhost Origin / CSRF guard for mutating API requests.
        if method in _MUTATING_METHODS and path.startswith("/api/"):
            origin = request.headers.get("origin")
            host = request.headers.get("host")
            effective_host = None if host == "testserver" else host
            if origin is not None and not is_allowed_local_origin(origin, effective_host):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "拒絕非本機來源請求（Origin/CSRF 安全護盾）。"},
                )

        # 2. Local PIN lock & CSRF token enforcement when PIN is configured.
        rt: AgentRuntime | None = getattr(request.app.state, "runtime", None)
        if rt is not None and rt.auth_manager.is_pin_configured():
            if path.startswith("/api/") and path not in _PUBLIC_API_PATHS:
                session_token = request.cookies.get(SESSION_COOKIE_NAME)
                if not rt.auth_manager.validate_session(session_token):
                    return JSONResponse(
                        status_code=401,
                        content={
                            "detail": "本機安全鎖已啟動，請先輸入 PIN 解鎖。",
                            "locked": True,
                        },
                    )
                if method in _MUTATING_METHODS and path not in _CSRF_EXEMPT_PATHS:
                    csrf_header = request.headers.get("x-csrf-token")
                    if not rt.auth_manager.validate_csrf(session_token, csrf_header):
                        return JSONResponse(
                            status_code=403,
                            content={"detail": "CSRF Token 無效或缺失，請重新整理頁面。"},
                        )

        return await call_next(request)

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

    # --- Security / Local PIN Lock & CSRF API ---

    @app.get("/api/security/status")
    async def get_security_status(request: Request) -> dict[str, Any]:
        rt = get_rt()
        pin_configured = rt.auth_manager.is_pin_configured()
        session_token = request.cookies.get(SESSION_COOKIE_NAME)
        unlocked = (not pin_configured) or rt.auth_manager.validate_session(session_token)
        csrf_token = (
            rt.auth_manager.get_csrf_for_session(session_token)
            if (pin_configured and unlocked)
            else ""
        )

        if isinstance(rt.secret_store, KeychainSecretStore):
            kc = rt.secret_store.probe_keychain_status()
            keychain_available = bool(kc.get("available", False))
            keychain_backend = str(kc.get("backend", rt.secret_store.backend_name))
        else:
            keychain_available = rt.secret_store.is_hardware_backed
            keychain_backend = rt.secret_store.backend_name

        return {
            "pin_configured": pin_configured,
            "unlocked": unlocked,
            "csrf_token": csrf_token,
            "keychain_available": keychain_available,
            "keychain_backend": keychain_backend,
            "csrf_protection": True,
            "localhost_only": rt.settings.web_host in ("127.0.0.1", "localhost", "::1"),
        }

    @app.post("/api/security/pin/setup")
    async def setup_pin(payload: PinSetupPayload, response: Response) -> dict[str, Any]:
        rt = get_rt()
        try:
            session_token, csrf_token = rt.auth_manager.setup_pin(
                payload.pin,
                current_pin=payload.current_pin,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=session_token,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return {
            "pin_configured": True,
            "unlocked": True,
            "csrf_token": csrf_token,
        }

    @app.post("/api/security/unlock")
    async def unlock_session(payload: PinUnlockPayload, response: Response) -> dict[str, Any]:
        rt = get_rt()
        if not rt.auth_manager.is_pin_configured():
            return {"unlocked": True, "csrf_token": ""}
        if not rt.auth_manager.verify_pin(payload.pin):
            raise HTTPException(status_code=401, detail="PIN 碼錯誤，請重新確認。")
        session_token, csrf_token = rt.auth_manager.create_session()
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=session_token,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return {
            "unlocked": True,
            "csrf_token": csrf_token,
        }

    @app.post("/api/security/lock")
    async def lock_session(request: Request, response: Response) -> dict[str, Any]:
        rt = get_rt()
        rt.auth_manager.revoke_session(request.cookies.get(SESSION_COOKIE_NAME))
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return {"unlocked": False}

    # --- Multi-OKX Key Profiles API ---

    @app.get("/api/profiles")
    async def list_profiles() -> dict[str, Any]:
        rt = get_rt()
        profiles = rt.profile_manager.list_profiles()
        active = rt.profile_manager.get_active_profile()
        return {
            "profiles": [p.model_dump() for p in profiles],
            "active_profile_id": active.id,
        }

    @app.post("/api/profiles")
    async def upsert_profile(payload: ProfileUpsertPayload) -> dict[str, Any]:
        rt = get_rt()
        try:
            profile = rt.profile_manager.upsert_profile(
                profile_id=payload.id,
                name=payload.name,
                trading_mode=payload.trading_mode,
                permission_tier=payload.permission_tier,
                account_label=payload.account_label,
                base_url=payload.base_url,
                api_key=payload.okx_api_key,
                api_secret=payload.okx_api_secret,
                passphrase=payload.okx_passphrase,
                allow_live_trading=payload.allow_live_trading,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if profile.is_active:
            await rt.reload()
            refreshed = rt.profile_manager.get_profile(profile.id)
            if refreshed is not None:
                profile = refreshed

        return {
            "profile": profile.model_dump(),
            "profiles": [p.model_dump() for p in rt.profile_manager.list_profiles()],
        }

    @app.post("/api/profiles/{profile_id}/activate")
    async def activate_profile(
        profile_id: str,
        payload: ProfileActivatePayload | None = None,
    ) -> dict[str, Any]:
        rt = get_rt()
        confirm = payload.allow_live_trading if payload else ""
        try:
            active = rt.profile_manager.activate_profile(
                profile_id,
                allow_live_trading=confirm,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        write_env_updates(
            rt.env_path,
            {
                "TRADING_MODE": active.trading_mode,
                "OKX_BASE_URL": active.base_url,
            },
        )
        await rt.reload()
        return {
            "active_profile": rt.profile_manager.get_active_profile().model_dump(),
            "status": "activated",
        }

    @app.post("/api/profiles/{profile_id}/test")
    async def test_profile_connection(profile_id: str) -> dict[str, Any]:
        rt = get_rt()
        profile = rt.profile_manager.get_profile(profile_id)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"找不到金鑰槽位：{profile_id}")

        api_key, api_secret, passphrase = rt.profile_manager.get_credentials(profile_id)
        simulated = profile.trading_mode != "okx_live"

        client = OKXClient(
            db=rt.db,
            base_url=profile.base_url,
            api_key=api_key,
            api_secret=api_secret,
            passphrase=passphrase,
            simulated=simulated,
            timeout=10.0,
        )
        t0 = time.perf_counter()
        try:
            ticker = await client.get_ticker("BTC-USDT")
            latency_ms = round((time.perf_counter() - t0) * 1000)
            if profile.trading_mode == "paper":
                return {
                    "ok": True,
                    "latency_ms": latency_ms,
                    "message": (
                        f"紙上模擬行情連線成功！BTC-USDT 現價 {ticker.last:,.2f} USDT（{latency_ms}ms）"
                    ),
                }
            if not (api_key and api_secret and passphrase):
                raise HTTPException(
                    status_code=400,
                    detail="此槽位尚未設定完整的 OKX API Key、Secret 與 Passphrase。",
                )
            acc = await client.get_account_snapshot(rt.settings.watchlist)
            latency_ms = round((time.perf_counter() - t0) * 1000)
            mode_lbl = "OKX 官方模擬盤" if simulated else "OKX 實盤"
            return {
                "ok": True,
                "latency_ms": latency_ms,
                "total_equity_usdt": acc.total_equity_usdt,
                "available_usdt": acc.available_usdt,
                "message": (
                    f"{mode_lbl}（{profile.name}）驗證成功！總淨值 {acc.total_equity_usdt:,.2f} USDT，"
                    f"可用 {acc.available_usdt:,.2f} USDT（{latency_ms}ms）"
                ),
            }
        except ExchangeError as exc:
            raise HTTPException(status_code=400, detail=f"OKX 連線失敗：{exc}") from exc
        finally:
            await client.close()

    @app.delete("/api/profiles/{profile_id}")
    async def delete_profile(profile_id: str) -> dict[str, Any]:
        rt = get_rt()
        was_active = rt.profile_manager.get_active_profile().id == profile_id
        try:
            rt.profile_manager.delete_profile(profile_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if was_active:
            paper = rt.profile_manager.get_profile(DEFAULT_PAPER_PROFILE_ID)
            write_env_updates(
                rt.env_path,
                {
                    "TRADING_MODE": "paper",
                    "OKX_BASE_URL": paper.base_url if paper else "https://www.okx.com",
                },
            )
            await rt.reload()

        return {
            "deleted": profile_id,
            "profiles": [p.model_dump() for p in rt.profile_manager.list_profiles()],
        }

    # --- Pending Human-in-the-Loop Approvals API ---

    @app.get("/api/approvals")
    async def list_approvals(status: str | None = None, limit: int = 50) -> dict[str, Any]:
        rt = get_rt()
        return {
            "approvals": rt.db.list_pending_approvals(status=status, limit=limit),
        }

    @app.post("/api/approvals/{approval_id}/approve")
    async def approve_pending_trade(approval_id: int) -> dict[str, Any]:
        rt = get_rt()
        try:
            return await rt.orchestrator.approve_pending(approval_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ExchangeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/approvals/{approval_id}/reject")
    async def reject_pending_trade(
        approval_id: int,
        payload: ApprovalRejectPayload | None = None,
    ) -> dict[str, Any]:
        rt = get_rt()
        reason = payload.reason if payload else ""
        try:
            approval = await rt.orchestrator.reject_pending(approval_id, reason=reason)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"approval": approval}

    # --- Dashboard Status & Markets ---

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
            recent_decisions=rt.db.list_decisions(limit=40),
            recent_orders=rt.db.list_orders(limit=40),
            equity_history=rt.db.list_equity_snapshots(rt.settings.trading_mode, limit=60),
            pending_approvals=rt.db.list_pending_approvals(status="PENDING", limit=20),
            active_profile=rt.profile_manager.get_active_profile().model_dump(),
            position_guards=rt.db.list_position_guards(rt.settings.trading_mode),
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

    @app.get("/api/markets/{symbol}/candles")
    async def get_market_candles(
        symbol: str,
        bar: Literal["1H", "4H", "1D", "1W"] = "1D",
        limit: int = Query(default=180, ge=30, le=260),
    ) -> dict[str, Any]:
        rt = get_rt()
        sym = symbol.strip().upper()
        if "-" not in sym:
            raise HTTPException(status_code=400, detail="交易對格式須為 BASE-USDT，例如 BTC-USDT。")
        try:
            ticker, candles = await asyncio.gather(
                rt.exchange.get_ticker(sym),
                rt.exchange.get_candles(sym, bar=bar, limit=limit),
            )
        except ExchangeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        series = build_chart_series(candles)
        summary = compute_indicators(candles, bar=bar)

        position = None
        try:
            account = await rt.orchestrator.fetch_account(record_snapshot=False)
            match = next((p for p in account.positions if p.symbol.upper() == sym), None)
            if match is not None:
                position = match.model_dump()
        except Exception:
            position = None

        guard = rt.db.get_position_guard(sym, rt.settings.trading_mode)
        orders = rt.db.list_orders_for_symbol(sym, rt.settings.trading_mode, limit=40)
        pending_for_sym = [
            a
            for a in rt.db.list_pending_approvals(status="PENDING", limit=50)
            if str(a.get("symbol", "")).upper() == sym
        ]

        return {
            "symbol": sym,
            "bar": bar,
            "ticker": ticker.model_dump(),
            "indicators": summary.model_dump(),
            "series": series,
            "position": position,
            "guard": guard,
            "orders": orders,
            "pending_approvals": pending_for_sym,
        }

    # --- Position TP/SL & Trailing Stop Guard API ---

    @app.get("/api/guards")
    async def list_position_guards() -> dict[str, Any]:
        rt = get_rt()
        return {"guards": rt.db.list_position_guards(rt.settings.trading_mode)}

    @app.post("/api/guards")
    async def upsert_position_guard(payload: PositionGuardUpsert) -> dict[str, Any]:
        rt = get_rt()
        sym = payload.symbol.strip().upper()
        if "-" not in sym:
            raise HTTPException(status_code=400, detail="交易對格式須為 BASE-USDT，例如 BTC-USDT。")
        if (
            payload.stop_loss_price is None
            and payload.take_profit_price is None
            and payload.trailing_stop_pct is None
        ):
            raise HTTPException(
                status_code=400,
                detail="請至少設定止損價、止盈價或移動止盈比例其中一項。",
            )

        peak_price = 0.0
        try:
            ticker = await rt.exchange.get_ticker(sym)
            peak_price = float(ticker.last)
        except Exception:
            peak_price = 0.0

        saved = rt.db.upsert_position_guard(
            symbol=sym,
            trading_mode=rt.settings.trading_mode,
            enabled=payload.enabled,
            stop_loss_price=payload.stop_loss_price,
            take_profit_price=payload.take_profit_price,
            take_profit_sell_pct=payload.take_profit_sell_pct,
            trailing_stop_pct=payload.trailing_stop_pct,
            peak_price=peak_price,
            note=payload.note.strip(),
        )
        return {
            "guard": saved,
            "guards": rt.db.list_position_guards(rt.settings.trading_mode),
        }

    @app.post("/api/guards/evaluate")
    async def evaluate_position_guards() -> dict[str, Any]:
        rt = get_rt()
        try:
            events = await rt.position_guard.evaluate_all()
        except ExchangeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {
            "events": events,
            "guards": rt.db.list_position_guards(rt.settings.trading_mode),
        }

    @app.delete("/api/guards/{symbol}")
    async def delete_position_guard(symbol: str) -> dict[str, Any]:
        rt = get_rt()
        sym = symbol.strip().upper()
        deleted = rt.db.delete_position_guard(sym, rt.settings.trading_mode)
        return {
            "deleted": deleted,
            "symbol": sym,
            "guards": rt.db.list_position_guards(rt.settings.trading_mode),
        }

    # --- Visual Settings Center API (non-secret .env + Keychain LLM secrets + hot-reload) ---

    @app.get("/api/settings")
    async def get_settings_view() -> dict[str, Any]:
        rt = get_rt()
        return _build_settings_view(rt.settings, rt.profile_manager)

    @app.post("/api/settings")
    async def update_settings(payload: SettingsUpdatePayload) -> dict[str, Any]:
        rt = get_rt()
        cur = rt.settings
        merged = cur.model_dump()

        if payload.trading_mode is not None:
            merged["trading_mode"] = payload.trading_mode
        if payload.allow_live_trading is not None:
            merged["allow_live_trading"] = payload.allow_live_trading.strip()
        if payload.paper_initial_usdt is not None:
            merged["paper_initial_usdt"] = payload.paper_initial_usdt
        if payload.paper_fee_rate is not None:
            merged["paper_fee_rate"] = payload.paper_fee_rate

        if payload.clear_okx_credentials:
            merged["okx_api_key"] = ""
            merged["okx_api_secret"] = ""
            merged["okx_passphrase"] = ""
        else:
            if payload.okx_api_key is not None and payload.okx_api_key.strip():
                merged["okx_api_key"] = payload.okx_api_key.strip()
            if payload.okx_api_secret is not None and payload.okx_api_secret.strip():
                merged["okx_api_secret"] = payload.okx_api_secret.strip()
            if payload.okx_passphrase is not None and payload.okx_passphrase.strip():
                merged["okx_passphrase"] = payload.okx_passphrase.strip()
        if payload.okx_base_url is not None and payload.okx_base_url.strip():
            merged["okx_base_url"] = payload.okx_base_url.strip()

        if payload.watchlist_symbols is not None:
            cleaned_syms = []
            for sym in payload.watchlist_symbols:
                s = sym.strip().upper()
                if s and "-" in s and s not in cleaned_syms:
                    cleaned_syms.append(s)
            if not cleaned_syms:
                raise HTTPException(
                    status_code=400, detail="白名單至少需保留一個有效交易對（例如 BTC-USDT）。"
                )
            merged["watchlist_symbols"] = ",".join(cleaned_syms)

        if payload.candle_bar is not None:
            merged["candle_bar"] = payload.candle_bar
        if payload.swing_bar is not None:
            merged["swing_bar"] = "" if payload.swing_bar == "NONE" else payload.swing_bar

        if payload.llm_provider_order is not None:
            valid_order = [
                p.strip().lower()
                for p in payload.llm_provider_order
                if p.strip().lower() in ("gemini", "openai_compat")
            ]
            if valid_order:
                merged["llm_provider_order"] = ",".join(valid_order)

        if payload.clear_gemini_key:
            merged["gemini_api_key"] = ""
        elif payload.gemini_api_key is not None and payload.gemini_api_key.strip():
            merged["gemini_api_key"] = payload.gemini_api_key.strip()
        if payload.gemini_model is not None and payload.gemini_model.strip():
            merged["gemini_model"] = payload.gemini_model.strip()

        if payload.clear_openai_compat_key:
            merged["openai_compat_api_key"] = ""
        elif payload.openai_compat_api_key is not None and payload.openai_compat_api_key.strip():
            merged["openai_compat_api_key"] = payload.openai_compat_api_key.strip()
        if payload.openai_compat_base_url is not None and payload.openai_compat_base_url.strip():
            merged["openai_compat_base_url"] = payload.openai_compat_base_url.strip()
        if payload.openai_compat_model is not None and payload.openai_compat_model.strip():
            merged["openai_compat_model"] = payload.openai_compat_model.strip()

        if payload.scheduler_interval_seconds is not None:
            merged["scheduler_interval_seconds"] = payload.scheduler_interval_seconds

        try:
            new_cfg = Settings(_env_file=None, **merged)
        except ValidationError as exc:
            first_msg = exc.errors()[0].get("msg", str(exc)) if exc.errors() else str(exc)
            raise HTTPException(status_code=400, detail=first_msg) from exc

        # Persist LLM secrets exclusively in SecretStore (Keychain), NEVER in plaintext .env.
        if payload.clear_gemini_key:
            rt.profile_manager.delete_llm_secret("gemini_api_key")
        elif payload.gemini_api_key is not None and payload.gemini_api_key.strip():
            rt.profile_manager.set_llm_secret("gemini_api_key", payload.gemini_api_key.strip())

        if payload.clear_openai_compat_key:
            rt.profile_manager.delete_llm_secret("openai_compat_api_key")
        elif payload.openai_compat_api_key is not None and payload.openai_compat_api_key.strip():
            rt.profile_manager.set_llm_secret(
                "openai_compat_api_key",
                payload.openai_compat_api_key.strip(),
            )

        env_updates = {
            "TRADING_MODE": new_cfg.trading_mode,
            "ALLOW_LIVE_TRADING": new_cfg.allow_live_trading,
            "PAPER_INITIAL_USDT": str(new_cfg.paper_initial_usdt),
            "PAPER_FEE_RATE": str(new_cfg.paper_fee_rate),
            "OKX_API_KEY": "",
            "OKX_API_SECRET": "",
            "OKX_PASSPHRASE": "",
            "OKX_BASE_URL": new_cfg.okx_base_url,
            "WATCHLIST_SYMBOLS": new_cfg.watchlist_symbols,
            "CANDLE_BAR": new_cfg.candle_bar,
            "SWING_BAR": new_cfg.swing_bar,
            "LLM_PROVIDER_ORDER": new_cfg.llm_provider_order,
            "GEMINI_API_KEY": "",
            "GEMINI_MODEL": new_cfg.gemini_model,
            "OPENAI_COMPAT_API_KEY": "",
            "OPENAI_COMPAT_BASE_URL": new_cfg.openai_compat_base_url,
            "OPENAI_COMPAT_MODEL": new_cfg.openai_compat_model,
            "SCHEDULER_INTERVAL_SECONDS": str(new_cfg.scheduler_interval_seconds),
        }
        write_env_updates(rt.env_path, env_updates)
        await rt.reload(new_cfg)
        return {
            "status": "saved",
            "settings": _build_settings_view(rt.settings, rt.profile_manager),
        }

    @app.post("/api/settings/test-okx")
    async def test_okx_connection(payload: TestOKXPayload) -> dict[str, Any]:
        rt = get_rt()
        cur = rt.settings
        active = rt.profile_manager.get_active_profile()
        kc_key, kc_secret, kc_pass = rt.profile_manager.get_credentials(active.id)

        base_url = (payload.okx_base_url or cur.okx_base_url).strip()
        api_key = (payload.okx_api_key or "").strip() or kc_key or cur.okx_api_key
        api_secret = (payload.okx_api_secret or "").strip() or kc_secret or cur.okx_api_secret
        passphrase = (payload.okx_passphrase or "").strip() or kc_pass or cur.okx_passphrase
        simulated = payload.trading_mode != "okx_live"

        client = OKXClient(
            db=rt.db,
            base_url=base_url,
            api_key=api_key,
            api_secret=api_secret,
            passphrase=passphrase,
            simulated=simulated,
            timeout=10.0,
        )
        t0 = time.perf_counter()
        try:
            ticker = await client.get_ticker("BTC-USDT")
            latency_ms = round((time.perf_counter() - t0) * 1000)
            if payload.trading_mode == "paper":
                return {
                    "ok": True,
                    "latency_ms": latency_ms,
                    "message": f"OKX 公開行情連線成功！BTC-USDT 現價 {ticker.last:,.2f} USDT（{latency_ms}ms）",
                }
            if not (api_key and api_secret and passphrase):
                raise HTTPException(
                    status_code=400,
                    detail="請先填入 OKX API Key、Secret 與 Passphrase 再測試模擬盤／實盤連線。",
                )
            acc = await client.get_account_snapshot(cur.watchlist)
            latency_ms = round((time.perf_counter() - t0) * 1000)
            mode_lbl = "OKX 官方模擬盤" if simulated else "OKX 實盤"
            return {
                "ok": True,
                "latency_ms": latency_ms,
                "total_equity_usdt": acc.total_equity_usdt,
                "available_usdt": acc.available_usdt,
                "message": (
                    f"{mode_lbl} 驗證成功！總淨值 {acc.total_equity_usdt:,.2f} USDT，"
                    f"可用 {acc.available_usdt:,.2f} USDT（{latency_ms}ms）"
                ),
            }
        except ExchangeError as exc:
            raise HTTPException(status_code=400, detail=f"OKX 連線失敗：{exc}") from exc
        finally:
            await client.close()

    @app.post("/api/settings/test-llm")
    async def test_llm_connection(payload: TestLLMPayload) -> dict[str, Any]:
        rt = get_rt()
        cur = rt.settings
        t0 = time.perf_counter()

        if payload.provider == "gemini":
            api_key = (
                (payload.api_key or "").strip()
                or rt.profile_manager.get_llm_secret("gemini_api_key")
                or cur.gemini_api_key
            )
            model = (payload.model or "").strip() or cur.gemini_model
            if not api_key:
                raise HTTPException(status_code=400, detail="請先填入 GEMINI_API_KEY。")

            def _ping_gemini() -> str:
                from google import genai

                client = genai.Client(api_key=api_key)
                interaction = client.interactions.create(
                    model=model,
                    input="Reply with exactly one word: PIKA_OK",
                    store=False,
                )
                return (interaction.output_text or "").strip()

            try:
                reply = await asyncio.to_thread(_ping_gemini)
                latency_ms = round((time.perf_counter() - t0) * 1000)
                return {
                    "ok": True,
                    "latency_ms": latency_ms,
                    "message": f"Gemini ({model}) 連線成功！回覆：{reply[:40]}（{latency_ms}ms）",
                }
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Gemini 測試失敗：{exc}") from exc

        # openai_compat
        api_key = (
            (payload.api_key or "").strip()
            or rt.profile_manager.get_llm_secret("openai_compat_api_key")
            or cur.openai_compat_api_key
        )
        base_url = (payload.base_url or "").strip() or cur.openai_compat_base_url
        model = (payload.model or "").strip() or cur.openai_compat_model
        if not api_key:
            raise HTTPException(status_code=400, detail="請先填入 OpenAI 相容端點的 API Key。")

        from openai import AsyncOpenAI

        client = AsyncOpenAI(api_key=api_key, base_url=base_url)
        try:
            resp = await client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": "Reply with exactly one word: PIKA_OK"}],
                max_tokens=16,
            )
            reply = (resp.choices[0].message.content or "").strip() if resp.choices else ""
            latency_ms = round((time.perf_counter() - t0) * 1000)
            return {
                "ok": True,
                "latency_ms": latency_ms,
                "message": f"OpenAI 相容端點 ({model}) 連線成功！回覆：{reply[:40]}（{latency_ms}ms）",
            }
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"API 測試失敗：{exc}") from exc
        finally:
            await client.close()

    # --- Trading & Risk endpoints ---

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
