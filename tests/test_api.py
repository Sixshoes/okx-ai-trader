"""Integration tests for FastAPI Web Dashboard & end-to-end risk-guarded trading API."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from okx_agent.agent.orchestrator import TradingOrchestrator
from okx_agent.agent.scheduler import TradingScheduler
from okx_agent.config import Settings
from okx_agent.db import Database
from okx_agent.exchange.paper_exchange import PaperExchange
from okx_agent.llm.router import LLMRouter
from okx_agent.models import Candle, TickerSnapshot
from okx_agent.risk.engine import RiskEngine
from okx_agent.runtime import AgentRuntime
from okx_agent.web.app import create_app


class StaticMarketClient:
    def __init__(self) -> None:
        self.prices = {"BTC-USDT": 90000.0, "ETH-USDT": 3000.0, "SOL-USDT": 180.0}

    async def close(self) -> None:
        return None

    async def get_ticker(self, symbol: str) -> TickerSnapshot:
        px = self.prices[symbol.upper()]
        return TickerSnapshot(
            symbol=symbol.upper(),
            last=px,
            bid=px,
            ask=px,
            high_24h=px * 1.03,
            low_24h=px * 0.97,
            open_24h=px * 0.99,
            change_24h_pct=1.01,
        )

    async def get_candles(self, symbol: str, bar: str = "1H", limit: int = 120) -> list[Candle]:
        base = self.prices[symbol.upper()]
        return [
            Candle(
                timestamp_ms=1_700_000_000_000 + i * 3_600_000,
                open=base * (0.95 + i * 0.0008),
                high=base * (0.955 + i * 0.0008),
                low=base * (0.945 + i * 0.0008),
                close=base * (0.95 + i * 0.0008),
                volume=500.0,
            )
            for i in range(60)
        ]


def _make_test_client(tmp_path: Path) -> TestClient:
    cfg = Settings(
        _env_file=None,
        db_path=str(tmp_path / "api_test.db"),
        watchlist_symbols="BTC-USDT,ETH-USDT,SOL-USDT",
        risk_max_order_usdt=200.0,
        risk_min_confidence=0.65,
    )
    db = Database(cfg.resolved_db_path)
    ex = PaperExchange(db=db, market_client=StaticMarketClient(), initial_usdt=10000.0)  # type: ignore[arg-type]
    risk = RiskEngine(cfg, db)
    router = LLMRouter.from_settings(cfg)
    orch = TradingOrchestrator(settings=cfg, db=db, exchange=ex, risk_engine=risk, llm_router=router)
    sched = TradingScheduler(orch, interval_seconds=900)
    rt = AgentRuntime(
        settings=cfg,
        db=db,
        exchange=ex,
        risk_engine=risk,
        llm_router=router,
        orchestrator=orch,
        scheduler=sched,
        env_path=tmp_path / ".env",
    )
    app = create_app(runtime=rt)
    return TestClient(app)


def test_dashboard_and_end_to_end_trade_flow(tmp_path: Path) -> None:
    with _make_test_client(tmp_path) as client:
        # 1. Dashboard HTML renders
        html_res = client.get("/")
        assert html_res.status_code == 200
        assert "PokéTrade OKX" in html_res.text

        # 2. Markets endpoint returns dual-timeframe macro + swing indicators
        mkt = client.get("/api/markets")
        assert mkt.status_code == 200
        markets_list = mkt.json()["markets"]
        assert len(markets_list) == 3
        assert markets_list[0]["indicators"]["bar"] == "1D"
        assert markets_list[0]["swing_indicators"]["bar"] == "4H"

        # 3. Submit valid Antigravity BUY decision
        sub = client.post(
            "/api/decisions/submit",
            json={
                "symbol": "BTC-USDT",
                "action": "BUY",
                "usdt_amount": 100.0,
                "confidence": 0.80,
                "reasoning": "測試多頭訊號買入",
                "source": "antigravity",
            },
        )
        assert sub.status_code == 200
        body = sub.json()
        assert body["risk"]["approved"] is True
        assert body["order"]["status"] == "FILLED"

        # 4. Status reflects new position and decision log
        status = client.get("/api/status").json()
        assert status["account"]["available_usdt"] == 9900.0
        assert len(status["account"]["positions"]) == 1
        assert len(status["recent_decisions"]) == 1

        # 5. Toggle Kill Switch ON -> blocks ETH BUY
        ks = client.post("/api/kill-switch", json={"active": True, "reason": "測試急停"})
        assert ks.status_code == 200
        assert ks.json()["kill_switch"] is True

        blocked = client.post(
            "/api/decisions/submit",
            json={
                "symbol": "ETH-USDT",
                "action": "BUY",
                "usdt_amount": 100.0,
                "confidence": 0.90,
                "reasoning": "急停測試",
                "source": "antigravity",
            },
        ).json()
        assert blocked["risk"]["approved"] is False
        assert blocked["order"] is None

        # 6. Patch risk settings
        patch = client.patch("/api/risk", json={"max_order_usdt": 180.0})
        assert patch.status_code == 200
        assert patch.json()["max_order_usdt"] == 180.0

        # 7. Run cloud without API key gives friendly 400 message
        cloud = client.post("/api/agent/run-once", json={})
        assert cloud.status_code == 400
        assert "GEMINI_API_KEY" in cloud.json()["detail"]

        # 8. Paper reset works
        reset = client.post("/api/paper/reset")
        assert reset.status_code == 200
        assert reset.json()["account"]["available_usdt"] == 10000.0


def test_visual_settings_center_and_hot_reload(tmp_path: Path) -> None:
    with _make_test_client(tmp_path) as client:
        # 1. Read initial safe settings view
        res = client.get("/api/settings")
        assert res.status_code == 200
        cfg = res.json()
        assert cfg["trading_mode"] == "paper"
        assert cfg["has_gemini_key"] is False
        assert cfg["has_okx_credentials"] is False

        # 2. Update watchlist, candle bar, and cloud API key -> writes .env & hot-reloads
        save = client.post(
            "/api/settings",
            json={
                "watchlist_symbols": ["BTC-USDT", "ETH-USDT", "OKB-USDT"],
                "candle_bar": "4H",
                "gemini_api_key": "AIzaSyTestSecretKey123456",
                "gemini_model": "gemini-4-argon",
                "llm_provider_order": ["gemini", "openai_compat"],
            },
        )
        assert save.status_code == 200
        updated = save.json()["settings"]
        assert updated["watchlist"] == ["BTC-USDT", "ETH-USDT", "OKB-USDT"]
        assert updated["candle_bar"] == "4H"
        assert updated["has_gemini_key"] is True
        # Secret must be masked, never exposed raw
        assert "TestSecretKey" not in updated["gemini_key_masked"]
        assert updated["gemini_key_masked"].startswith("AIza")

        # Verify persisted in .env
        env_text = (tmp_path / ".env").read_text(encoding="utf-8")
        assert "WATCHLIST_SYMBOLS=BTC-USDT,ETH-USDT,OKB-USDT" in env_text
        assert "CANDLE_BAR=4H" in env_text

        # 3. Attempting okx_live without safety phrase is rejected
        bad_live = client.post(
            "/api/settings",
            json={
                "trading_mode": "okx_live",
                "allow_live_trading": "yes",
                "okx_api_key": "k",
                "okx_api_secret": "s",
                "okx_passphrase": "p",
            },
        )
        assert bad_live.status_code == 400
        assert "LIVE trading is locked" in bad_live.json()["detail"]

        # 4. Clearing Gemini key removes it cleanly
        cleared = client.post("/api/settings", json={"clear_gemini_key": True})
        assert cleared.status_code == 200
        assert cleared.json()["settings"]["has_gemini_key"] is False

