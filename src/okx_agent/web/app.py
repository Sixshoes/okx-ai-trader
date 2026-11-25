"""Local FastAPI server and REST API for the OKX AI Trading Agent Dashboard."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError

from okx_agent.config import Settings
from okx_agent.env_store import mask_secret, write_env_updates
from okx_agent.exchange.base import ExchangeError
from okx_agent.exchange.okx_client import OKXClient
from okx_agent.llm.base import LLMProviderError, NoLLMProviderError
from okx_agent.models import DashboardStatus, RiskConfigPatch, TradeDecision
from okx_agent.runtime import AgentRuntime, create_runtime

STATIC_DIR = Path(__file__).parent / "static"


class KillSwitchPayload(BaseModel):
    active: bool
    reason: str = ""


class SchedulerPayload(BaseModel):
    enabled: bool
    interval_seconds: int | None = Field(default=None, ge=300, le=604800)


class RunCloudPayload(BaseModel):
    symbols: list[str] | None = None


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


def _build_settings_view(cfg: Settings) -> dict[str, Any]:
    return {
        "trading_mode": cfg.trading_mode,
        "is_simulated": cfg.is_simulated,
        "instrument_type": cfg.instrument_type,
        "paper_initial_usdt": cfg.paper_initial_usdt,
        "paper_fee_rate": cfg.paper_fee_rate,
        "okx_base_url": cfg.okx_base_url,
        "has_okx_credentials": bool(cfg.okx_api_key and cfg.okx_api_secret and cfg.okx_passphrase),
        "okx_api_key_masked": mask_secret(cfg.okx_api_key),
        "watchlist": cfg.watchlist,
        "candle_bar": cfg.candle_bar,
        "swing_bar": cfg.swing_bar or "NONE",
        "llm_provider_order": cfg.provider_order,
        "has_gemini_key": bool(cfg.gemini_api_key),
        "gemini_key_masked": mask_secret(cfg.gemini_api_key),
        "gemini_model": cfg.gemini_model,
        "has_openai_compat_key": bool(cfg.openai_compat_api_key),
        "openai_compat_key_masked": mask_secret(cfg.openai_compat_api_key),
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
        version="0.2.0",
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
            recent_decisions=rt.db.list_decisions(limit=40),
            recent_orders=rt.db.list_orders(limit=40),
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

    # --- Visual Settings Center API (reads masked config, writes .env, hot-reloads runtime) ---

    @app.get("/api/settings")
    async def get_settings_view() -> dict[str, Any]:
        rt = get_rt()
        return _build_settings_view(rt.settings)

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

        env_updates = {
            "TRADING_MODE": new_cfg.trading_mode,
            "ALLOW_LIVE_TRADING": new_cfg.allow_live_trading,
            "PAPER_INITIAL_USDT": str(new_cfg.paper_initial_usdt),
            "PAPER_FEE_RATE": str(new_cfg.paper_fee_rate),
            "OKX_API_KEY": new_cfg.okx_api_key,
            "OKX_API_SECRET": new_cfg.okx_api_secret,
            "OKX_PASSPHRASE": new_cfg.okx_passphrase,
            "OKX_BASE_URL": new_cfg.okx_base_url,
            "WATCHLIST_SYMBOLS": new_cfg.watchlist_symbols,
            "CANDLE_BAR": new_cfg.candle_bar,
            "SWING_BAR": new_cfg.swing_bar,
            "LLM_PROVIDER_ORDER": new_cfg.llm_provider_order,
            "GEMINI_API_KEY": new_cfg.gemini_api_key,
            "GEMINI_MODEL": new_cfg.gemini_model,
            "OPENAI_COMPAT_API_KEY": new_cfg.openai_compat_api_key,
            "OPENAI_COMPAT_BASE_URL": new_cfg.openai_compat_base_url,
            "OPENAI_COMPAT_MODEL": new_cfg.openai_compat_model,
            "SCHEDULER_INTERVAL_SECONDS": str(new_cfg.scheduler_interval_seconds),
        }
        write_env_updates(rt.env_path, env_updates)
        await rt.reload(new_cfg)
        return {
            "status": "saved",
            "settings": _build_settings_view(rt.settings),
        }

    @app.post("/api/settings/test-okx")
    async def test_okx_connection(payload: TestOKXPayload) -> dict[str, Any]:
        rt = get_rt()
        cur = rt.settings
        base_url = (payload.okx_base_url or cur.okx_base_url).strip()
        api_key = (payload.okx_api_key or "").strip() or cur.okx_api_key
        api_secret = (payload.okx_api_secret or "").strip() or cur.okx_api_secret
        passphrase = (payload.okx_passphrase or "").strip() or cur.okx_passphrase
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
            api_key = (payload.api_key or "").strip() or cur.gemini_api_key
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
        api_key = (payload.api_key or "").strip() or cur.openai_compat_api_key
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
