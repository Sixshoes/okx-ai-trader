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
    )
    app = create_app(runtime=rt)
    return TestClient(app)


def test_dashboard_and_end_to_end_trade_flow(tmp_path: Path) -> None:
    with _make_test_client(tmp_path) as client:
        # 1. Dashboard HTML renders
        html_res = client.get("/")
        assert html_res.status_code == 200
        assert "OKX 雙引擎 AI 交易 Agent" in html_res.text

        # 2. Markets endpoint returns indicators
        mkt = client.get("/api/markets")
        assert mkt.status_code == 200
        assert len(mkt.json()["markets"]) == 3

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
