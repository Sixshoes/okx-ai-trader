"""Integration tests for FastAPI Web Dashboard, security shield, profiles & manual approvals."""

from __future__ import annotations

from pathlib import Path

import pytest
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
from okx_agent.security import MemorySecretStore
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


def _make_runtime_and_client(
    tmp_path: Path,
) -> tuple[AgentRuntime, MemorySecretStore, TestClient]:
    cfg = Settings(
        _env_file=None,
        db_path=str(tmp_path / "api_test.db"),
        watchlist_symbols="BTC-USDT,ETH-USDT,SOL-USDT",
        risk_max_order_usdt=200.0,
        risk_min_confidence=0.65,
    )
    db = Database(cfg.resolved_db_path)
    store = MemorySecretStore()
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
        secret_store=store,
        env_path=tmp_path / ".env",
    )
    app = create_app(runtime=rt)
    return rt, store, TestClient(app)


def _make_test_client(tmp_path: Path) -> TestClient:
    _, _, client = _make_runtime_and_client(tmp_path)
    return client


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
        assert len(markets_list[0]["sparkline"]) == 30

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

        # 4. Status reflects new position, decision log, active_profile, and pending_approvals
        status = client.get("/api/status").json()
        assert status["account"]["available_usdt"] == 9900.0
        assert len(status["account"]["positions"]) == 1
        assert len(status["recent_decisions"]) == 1
        assert status["active_profile"]["id"] == "paper-default"
        assert status["pending_approvals"] == []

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


def test_visual_settings_center_and_hot_reload_no_plaintext_secrets_in_env(
    tmp_path: Path,
) -> None:
    _, store, client = _make_runtime_and_client(tmp_path)
    with client:
        # 1. Read initial safe settings view
        res = client.get("/api/settings")
        assert res.status_code == 200
        cfg = res.json()
        assert cfg["trading_mode"] == "paper"
        assert cfg["has_gemini_key"] is False
        assert cfg["has_okx_credentials"] is False

        # 2. Update watchlist, candle bar, and cloud API key -> Keychain only, ZERO secret in .env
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

        # Verify stored in SecretStore, and ZERO plaintext secret written to .env
        assert store.get("llm:gemini_api_key") == "AIzaSyTestSecretKey123456"
        env_text = (tmp_path / ".env").read_text(encoding="utf-8")
        assert "WATCHLIST_SYMBOLS=BTC-USDT,ETH-USDT,OKB-USDT" in env_text
        assert "CANDLE_BAR=4H" in env_text
        assert "AIzaSyTestSecretKey123456" not in env_text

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

        # 4. Clearing Gemini key removes it cleanly from Keychain & settings view
        cleared = client.post("/api/settings", json={"clear_gemini_key": True})
        assert cleared.status_code == 200
        assert cleared.json()["settings"]["has_gemini_key"] is False
        assert store.get("llm:gemini_api_key") == ""


def test_pin_lock_csrf_and_cross_origin_protection(tmp_path: Path) -> None:
    with _make_test_client(tmp_path) as client:
        # 1. Cross-origin mutating requests are rejected with 403 even before PIN is set
        evil = client.post(
            "/api/kill-switch",
            json={"active": True},
            headers={"Origin": "https://evil.example.com"},
        )
        assert evil.status_code == 403

        null_origin = client.post(
            "/api/kill-switch",
            json={"active": True},
            headers={"Origin": "null"},
        )
        assert null_origin.status_code == 403

        local_ok = client.post(
            "/api/kill-switch",
            json={"active": False},
            headers={"Origin": "http://127.0.0.1:8000"},
        )
        assert local_ok.status_code == 200

        # 2. Initial security status
        sec = client.get("/api/security/status").json()
        assert sec["pin_configured"] is False
        assert sec["unlocked"] is True
        assert sec["keychain_backend"] == "memory"
        assert sec["csrf_protection"] is True
        assert sec["localhost_only"] is True

        # 3. Configure PIN -> returns CSRF token & sets HttpOnly session cookie
        setup_res = client.post("/api/security/pin/setup", json={"pin": "2580"})
        assert setup_res.status_code == 200
        csrf_token = setup_res.json()["csrf_token"]
        assert csrf_token

        # 4. Mutating request without CSRF token -> 403; with CSRF token -> 200
        no_csrf = client.post("/api/kill-switch", json={"active": True})
        assert no_csrf.status_code == 403

        with_csrf = client.post(
            "/api/kill-switch",
            json={"active": True, "reason": "PIN+CSRF 測試"},
            headers={"X-CSRF-Token": csrf_token},
        )
        assert with_csrf.status_code == 200
        assert with_csrf.json()["kill_switch"] is True

        # 5. Lock session -> protected APIs return 401; health & security status stay accessible
        lock_res = client.post("/api/security/lock")
        assert lock_res.status_code == 200
        assert lock_res.json()["unlocked"] is False

        locked_status = client.get("/api/status")
        assert locked_status.status_code == 401
        assert locked_status.json()["locked"] is True

        assert client.get("/api/health").status_code == 200
        sec_locked = client.get("/api/security/status").json()
        assert sec_locked["pin_configured"] is True
        assert sec_locked["unlocked"] is False

        # 6. Unlock with wrong PIN -> 401; right PIN -> 200 + fresh CSRF token
        bad_unlock = client.post("/api/security/unlock", json={"pin": "9999"})
        assert bad_unlock.status_code == 401

        good_unlock = client.post("/api/security/unlock", json={"pin": "2580"})
        assert good_unlock.status_code == 200
        new_csrf = good_unlock.json()["csrf_token"]
        assert new_csrf
        assert client.get("/api/status").status_code == 200
        assert (
            client.post(
                "/api/kill-switch",
                json={"active": False},
                headers={"X-CSRF-Token": new_csrf},
            ).status_code
            == 200
        )


def test_multi_okx_profiles_read_only_block_and_delete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import okx_agent.runtime as runtime_mod

    monkeypatch.setattr(
        runtime_mod,
        "build_exchange",
        lambda settings, db: PaperExchange(
            db=db,
            market_client=StaticMarketClient(),  # type: ignore[arg-type]
            initial_usdt=settings.paper_initial_usdt,
            fee_rate=settings.paper_fee_rate,
        ),
    )

    _, store, client = _make_runtime_and_client(tmp_path)
    with client:
        # 1. Default paper profile present
        initial = client.get("/api/profiles").json()
        assert initial["active_profile_id"] == "paper-default"
        assert len(initial["profiles"]) == 1

        # 2. Create demo slot & live read-only slot
        demo_res = client.post(
            "/api/profiles",
            json={
                "id": "demo-dojo",
                "name": "OKX Demo Dojo",
                "trading_mode": "okx_demo",
                "permission_tier": "demo",
                "account_label": "Demo Account",
                "okx_api_key": "demo_key_11112222",
                "okx_api_secret": "demo_secret_aaa",
                "okx_passphrase": "demo_pass_bbb",
            },
        )
        assert demo_res.status_code == 200
        assert demo_res.json()["profile"]["has_credentials"] is True
        assert demo_res.json()["profile"]["api_key_masked"] == "demo...2222"

        ro_res = client.post(
            "/api/profiles",
            json={
                "id": "live-observer",
                "name": "Live Main Read-Only",
                "trading_mode": "okx_live",
                "permission_tier": "read_only",
                "account_label": "Main Account RO",
                "okx_api_key": "live_ro_key_88889999",
                "okx_api_secret": "live_ro_secret_ccc",
                "okx_passphrase": "live_ro_pass_ddd",
            },
        )
        assert ro_res.status_code == 200
        assert ro_res.json()["profile"]["permission_tier"] == "read_only"

        # 3. Activate live read-only profile -> RiskEngine blocks BUY while allowing HOLD
        act_res = client.post("/api/profiles/live-observer/activate", json={})
        assert act_res.status_code == 200
        assert act_res.json()["active_profile"]["id"] == "live-observer"

        status = client.get("/api/status").json()
        assert status["active_profile"]["id"] == "live-observer"
        assert status["risk"]["read_only_mode"] is True
        assert status["risk"]["require_manual_approval"] is True

        blocked_buy = client.post(
            "/api/decisions/submit",
            json={
                "symbol": "BTC-USDT",
                "action": "BUY",
                "usdt_amount": 100.0,
                "confidence": 0.90,
                "reasoning": "測試唯讀金鑰攔截下單",
                "source": "antigravity",
            },
        ).json()
        assert blocked_buy["risk"]["approved"] is False
        assert blocked_buy["order"] is None
        assert any(
            c["rule"] == "read_only_profile" and not c["passed"]
            for c in blocked_buy["risk"]["checks"]
        )

        # Verify ZERO plaintext OKX secrets in .env
        env_text = (tmp_path / ".env").read_text(encoding="utf-8")
        assert "live_ro_key_88889999" not in env_text
        assert "live_ro_secret_ccc" not in env_text
        assert "live_ro_pass_ddd" not in env_text

        # 4. Delete active live-observer -> wipes Keychain secrets & falls back to paper-default
        del_res = client.delete("/api/profiles/live-observer")
        assert del_res.status_code == 200
        assert del_res.json()["deleted"] == "live-observer"
        assert store.get("profile:live-observer:api_key") == ""
        assert store.get("profile:live-observer:api_secret") == ""
        assert store.get("profile:live-observer:passphrase") == ""

        after = client.get("/api/profiles").json()
        assert after["active_profile_id"] == "paper-default"

        # 5. Built-in paper profile cannot be deleted
        bad_del = client.delete("/api/profiles/paper-default")
        assert bad_del.status_code == 400


def test_manual_approval_queue_approve_and_reject(tmp_path: Path) -> None:
    with _make_test_client(tmp_path) as client:
        # 1. Enable manual approval gate
        patch = client.patch("/api/risk", json={"require_manual_approval": True})
        assert patch.status_code == 200
        assert patch.json()["require_manual_approval"] is True

        # 2. Submit BUY -> queued as PENDING without executing immediately
        sub1 = client.post(
            "/api/decisions/submit",
            json={
                "symbol": "BTC-USDT",
                "action": "BUY",
                "usdt_amount": 100.0,
                "confidence": 0.85,
                "reasoning": "中長線日線回踩 EMA50 支撐",
                "source": "antigravity",
            },
        )
        assert sub1.status_code == 200
        b1 = sub1.json()
        assert b1["risk"]["approved"] is True
        assert b1["order"] is None
        assert b1["pending_approval"] is not None
        approval_1_id = b1["pending_approval"]["id"]
        assert b1["pending_approval"]["status"] == "PENDING"

        # Visible in /api/approvals and /api/status; cash not spent yet
        approvals = client.get("/api/approvals?status=PENDING").json()["approvals"]
        assert len(approvals) == 1
        assert approvals[0]["id"] == approval_1_id
        assert client.get("/api/status").json()["account"]["available_usdt"] == 10000.0

        # 3. Approve -> executes order and updates balance
        app_res = client.post(f"/api/approvals/{approval_1_id}/approve")
        assert app_res.status_code == 200
        app_body = app_res.json()
        assert app_body["executed"] is True
        assert app_body["order"]["status"] == "FILLED"
        assert app_body["approval"]["status"] == "APPROVED"
        assert client.get("/api/status").json()["account"]["available_usdt"] == 9900.0

        # Re-approving an already-resolved approval returns 400
        assert client.post(f"/api/approvals/{approval_1_id}/approve").status_code == 400

        # 4. Submit second BUY and reject it -> cash remains unchanged
        sub2 = client.post(
            "/api/decisions/submit",
            json={
                "symbol": "ETH-USDT",
                "action": "BUY",
                "usdt_amount": 120.0,
                "confidence": 0.82,
                "reasoning": "ETH 4H 動能轉強",
                "source": "antigravity",
            },
        ).json()
        approval_2_id = sub2["pending_approval"]["id"]

        rej_res = client.post(
            f"/api/approvals/{approval_2_id}/reject",
            json={"reason": "先觀察週線收盤"},
        )
        assert rej_res.status_code == 200
        assert rej_res.json()["approval"]["status"] == "REJECTED"
        assert rej_res.json()["approval"]["resolution_note"] == "先觀察週線收盤"
        assert client.get("/api/status").json()["account"]["available_usdt"] == 9900.0


def test_kline_candles_and_position_guards_api_with_csrf(tmp_path: Path) -> None:
    _, _, client = _make_runtime_and_client(tmp_path)
    with client:
        # 1. Candles endpoint returns OHLCV + EMA20/50/200 + BB series
        candles_res = client.get("/api/markets/BTC-USDT/candles?bar=1D&limit=60")
        assert candles_res.status_code == 200
        cdata = candles_res.json()
        assert cdata["symbol"] == "BTC-USDT"
        assert cdata["bar"] == "1D"
        assert len(cdata["series"]["candles"]) == 60
        assert len(cdata["series"]["ema_200"]) == 60
        assert len(cdata["series"]["bb_upper"]) == 60

        # 2. Buy BTC so position exists for guard & chart overlay
        buy = client.post(
            "/api/decisions/submit",
            json={
                "symbol": "BTC-USDT",
                "action": "BUY",
                "usdt_amount": 150.0,
                "confidence": 0.85,
                "reasoning": "建倉測試 K 線與守衛",
                "source": "antigravity",
            },
        )
        assert buy.status_code == 200
        assert buy.json()["order"]["status"] == "FILLED"

        # 3. Create position guard via POST /api/guards
        guard_res = client.post(
            "/api/guards",
            json={
                "symbol": "BTC-USDT",
                "enabled": True,
                "stop_loss_price": 80000.0,
                "take_profit_price": 110000.0,
                "take_profit_sell_pct": 0.5,
                "trailing_stop_pct": 0.1,
                "note": "跌破 80k 結構止損",
            },
        )
        assert guard_res.status_code == 200
        assert guard_res.json()["guard"]["stop_loss_price"] == 80000.0

        # Verify /api/status and /api/markets/{symbol}/candles include the guard & order
        status = client.get("/api/status").json()
        assert len(status["position_guards"]) == 1
        cdata2 = client.get("/api/markets/BTC-USDT/candles?bar=1D&limit=60").json()
        assert cdata2["guard"]["stop_loss_price"] == 80000.0
        assert cdata2["position"]["symbol"] == "BTC-USDT"
        assert len(cdata2["orders"]) == 1

        # 4. Evaluate guards (price 90000 -> safe, not triggered)
        eval_res = client.post("/api/guards/evaluate", json={})
        assert eval_res.status_code == 200
        assert eval_res.json()["events"][0]["triggered"] is False

        # 5. PIN + CSRF protects /api/guards mutations
        pin = client.post("/api/security/pin/setup", json={"pin": "4321"})
        assert pin.status_code == 200
        csrf = pin.json()["csrf_token"]

        no_csrf = client.delete("/api/guards/BTC-USDT")
        assert no_csrf.status_code == 403

        del_ok = client.delete("/api/guards/BTC-USDT", headers={"X-CSRF-Token": csrf})
        assert del_ok.status_code == 200
        assert del_ok.json()["deleted"] is True
        assert del_ok.json()["guards"] == []

