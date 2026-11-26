"""Tests for read-only key protection, manual approval workflow, and okx_live mandatory approval."""

from __future__ import annotations

from pathlib import Path

import pytest

from okx_agent.agent.orchestrator import TradingOrchestrator
from okx_agent.config import LIVE_TRADING_CONFIRM_PHRASE, Settings
from okx_agent.db import Database
from okx_agent.exchange.paper_exchange import PaperExchange
from okx_agent.llm.router import LLMRouter
from okx_agent.models import (
    AccountSnapshot,
    ApprovalStatus,
    Candle,
    OrderRecord,
    OrderStatus,
    RiskConfigPatch,
    SpotPosition,
    TickerSnapshot,
    TradeAction,
    TradeDecision,
)
from okx_agent.risk.engine import RiskEngine


class FakeMarketClient:
    def __init__(self, prices: dict[str, float] | None = None) -> None:
        self.prices = prices or {"BTC-USDT": 90000.0, "ETH-USDT": 3000.0, "SOL-USDT": 180.0}

    async def close(self) -> None:
        return None

    async def get_ticker(self, symbol: str) -> TickerSnapshot:
        px = self.prices[symbol.upper()]
        return TickerSnapshot(
            symbol=symbol.upper(),
            last=px,
            bid=px,
            ask=px,
            high_24h=px * 1.02,
            low_24h=px * 0.98,
            open_24h=px * 0.99,
            change_24h_pct=1.0,
        )

    async def get_candles(self, symbol: str, bar: str = "1D", limit: int = 120) -> list[Candle]:
        px = self.prices[symbol.upper()]
        return [
            Candle(
                timestamp_ms=1_700_000_000_000 + i * 3_600_000,
                open=px,
                high=px * 1.01,
                low=px * 0.99,
                close=px,
                volume=100.0,
            )
            for i in range(60)
        ]


def _make_orchestrator(
    tmp_path: Path,
    *,
    read_only_mode: bool = False,
    require_manual_approval: bool = False,
    settings_overrides: dict | None = None,
) -> tuple[TradingOrchestrator, Database, RiskEngine, PaperExchange]:
    cfg = Settings(
        _env_file=None,
        db_path=str(tmp_path / "approvals_test.db"),
        watchlist_symbols="BTC-USDT,ETH-USDT,SOL-USDT",
        risk_max_order_usdt=500.0,
        risk_min_order_usdt=10.0,
        risk_cooldown_minutes=0,
        risk_min_confidence=0.65,
        **(settings_overrides or {}),
    )
    db = Database(cfg.resolved_db_path)
    ex = PaperExchange(db=db, market_client=FakeMarketClient(), initial_usdt=10000.0)  # type: ignore[arg-type]
    risk = RiskEngine(cfg, db, read_only_mode=read_only_mode)
    if require_manual_approval:
        risk.update_config(RiskConfigPatch(require_manual_approval=True))
    router = LLMRouter.from_settings(cfg)
    orch = TradingOrchestrator(
        settings=cfg,
        db=db,
        exchange=ex,
        risk_engine=risk,
        llm_router=router,
    )
    return orch, db, risk, ex


def test_read_only_profile_blocks_buy_and_sell_but_allows_hold(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        db_path=str(tmp_path / "ro.db"),
        watchlist_symbols="BTC-USDT,ETH-USDT",
        risk_min_confidence=0.6,
    )
    db = Database(cfg.resolved_db_path)
    engine = RiskEngine(cfg, db, read_only_mode=True)

    rcfg = engine.get_config()
    assert rcfg.read_only_mode is True

    account = AccountSnapshot(
        trading_mode="okx_live",
        total_equity_usdt=10000.0,
        available_usdt=8000.0,
        positions=[
            SpotPosition(
                symbol="BTC-USDT",
                base_ccy="BTC",
                quantity=0.02,
                avg_entry_price=90000.0,
                mark_price=90000.0,
                market_value_usdt=1800.0,
                unrealized_pnl_usdt=0.0,
                unrealized_pnl_pct=0.0,
            )
        ],
    )

    # BUY blocked immediately
    buy_dec = TradeDecision(symbol="BTC-USDT", action=TradeAction.BUY, usdt_amount=100.0, confidence=0.9)
    buy_res = engine.evaluate(buy_dec, account)
    assert buy_res.approved is False
    assert buy_res.effective_action == TradeAction.HOLD
    assert len(buy_res.checks) == 1
    assert buy_res.checks[0].rule == "read_only_profile"
    assert buy_res.checks[0].passed is False
    assert buy_res.checks[0].detail == "目前使用唯讀看盤金鑰（Read-Only），嚴格禁止任何下單操作"

    # SELL blocked immediately
    sell_dec = TradeDecision(
        symbol="BTC-USDT",
        action=TradeAction.SELL,
        usdt_amount=0.0,
        sell_all=True,
        confidence=0.9,
    )
    sell_res = engine.evaluate(sell_dec, account)
    assert sell_res.approved is False
    assert sell_res.effective_action == TradeAction.HOLD
    assert sell_res.checks[0].rule == "read_only_profile"

    # HOLD is allowed
    hold_dec = TradeDecision(symbol="BTC-USDT", action=TradeAction.HOLD, usdt_amount=0.0, confidence=0.5)
    hold_res = engine.evaluate(hold_dec, account)
    assert hold_res.approved is True
    assert hold_res.effective_action == TradeAction.HOLD


def test_okx_live_forces_manual_approval_always_on(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        db_path=str(tmp_path / "live.db"),
        trading_mode="okx_live",
        allow_live_trading=LIVE_TRADING_CONFIRM_PHRASE,
        okx_api_key="live-key",
        okx_api_secret="live-secret",
        okx_passphrase="live-pass",
    )
    db = Database(cfg.resolved_db_path)
    engine = RiskEngine(cfg, db)

    assert engine.get_config().require_manual_approval is True

    # Attempting to turn off manual approval in okx_live still stays True
    updated = engine.update_config(RiskConfigPatch(require_manual_approval=False))
    assert updated.require_manual_approval is True


@pytest.mark.asyncio
async def test_manual_approval_queue_and_approve_pending_executes_safely(tmp_path: Path) -> None:
    orch, db, _, _ = _make_orchestrator(tmp_path, require_manual_approval=True)

    # 1. HOLD does not queue an approval
    hold_res = await orch.submit_decision(
        TradeDecision(symbol="BTC-USDT", action=TradeAction.HOLD, confidence=0.5, reasoning="觀望")
    )
    assert hold_res.order is None
    assert hold_res.pending_approval is None
    assert db.list_pending_approvals() == []

    # 2. BUY is queued into pending_approvals without touching exchange balance
    buy_res = await orch.submit_decision(
        TradeDecision(
            symbol="BTC-USDT",
            action=TradeAction.BUY,
            usdt_amount=200.0,
            confidence=0.85,
            strategy_tag="1D 多頭回踩",
            holding_horizon="2-4 週",
            reasoning="日線站穩 EMA200 且 4H 放量反轉",
            stop_loss_price=84000.0,
            take_profit_price=105000.0,
            source="antigravity",
        )
    )
    assert buy_res.risk.approved is True
    assert buy_res.order is None
    assert buy_res.pending_approval is not None
    assert buy_res.pending_approval.status == ApprovalStatus.PENDING
    assert buy_res.pending_approval.usdt_amount == 200.0
    assert buy_res.pending_approval.strategy_tag == "1D 多頭回踩"
    assert buy_res.pending_approval.holding_horizon == "2-4 週"

    # Balance untouched while pending
    acc_before = await orch.fetch_account()
    assert acc_before.available_usdt == pytest.approx(10000.0)
    assert db.list_orders() == []

    # 3. Approve pending order -> executes on PaperExchange & updates decision + approval + equity
    approval_id = buy_res.pending_approval.id
    approve_out = await orch.approve_pending(approval_id)
    assert approve_out["executed"] is True
    assert approve_out["order"] is not None
    assert approve_out["order"]["status"] == OrderStatus.FILLED.value
    assert approve_out["approval"]["status"] == ApprovalStatus.APPROVED.value
    assert approve_out["approval"]["order_id"] == approve_out["order"]["order_id"]
    assert approve_out["approval"]["resolved_at"] is not None

    # Decision row was linked with order_id and order_status
    decisions = db.list_decisions()
    linked_decision = next(d for d in decisions if d["id"] == buy_res.decision_id)
    assert linked_decision["order_id"] == approve_out["order"]["order_id"]
    assert linked_decision["order_status"] == OrderStatus.FILLED.value

    # Paper balance deducted & position opened
    acc_after = await orch.fetch_account()
    assert acc_after.available_usdt == pytest.approx(9800.0)
    assert len(acc_after.positions) == 1

    # Re-approving the same approval raises ValueError
    with pytest.raises(ValueError):
        await orch.approve_pending(approval_id)

    # 4. Queue SELL sell_all=True and approve it cleanly
    sell_res = await orch.submit_decision(
        TradeDecision(
            symbol="BTC-USDT",
            action=TradeAction.SELL,
            usdt_amount=0.0,
            sell_all=True,
            confidence=0.88,
            reasoning="獲利了結平倉",
        )
    )
    assert sell_res.order is None
    assert sell_res.pending_approval is not None
    assert sell_res.pending_approval.sell_all is True
    assert sell_res.pending_approval.usdt_amount > 0

    sell_out = await orch.approve_pending(sell_res.pending_approval.id)
    assert sell_out["executed"] is True
    assert sell_out["approval"]["status"] == ApprovalStatus.APPROVED.value
    acc_closed = await orch.fetch_account()
    assert acc_closed.positions == []


@pytest.mark.asyncio
async def test_kill_switch_blocks_approve_pending(tmp_path: Path) -> None:
    orch, db, _, _ = _make_orchestrator(tmp_path, require_manual_approval=True)

    res = await orch.submit_decision(
        TradeDecision(
            symbol="ETH-USDT",
            action=TradeAction.BUY,
            usdt_amount=150.0,
            confidence=0.82,
            reasoning="突破前高",
        )
    )
    assert res.pending_approval is not None
    approval_id = res.pending_approval.id

    # Activate Kill Switch BEFORE manual approval is confirmed
    db.set_kill_switch(True, "市場突發劇烈波動")

    out = await orch.approve_pending(approval_id)
    assert out["executed"] is False
    assert out["order"] is None
    assert out["approval"]["status"] == ApprovalStatus.FAILED.value
    assert "緊急停機" in out["message"]
    assert out["risk"]["approved"] is False

    # No order placed & cash untouched
    assert db.list_orders() == []
    acc = await orch.fetch_account()
    assert acc.available_usdt == pytest.approx(10000.0)


@pytest.mark.asyncio
async def test_reject_pending_and_error_cases(tmp_path: Path) -> None:
    orch, db, _, _ = _make_orchestrator(tmp_path, require_manual_approval=True)

    res = await orch.submit_decision(
        TradeDecision(
            symbol="SOL-USDT",
            action=TradeAction.BUY,
            usdt_amount=120.0,
            confidence=0.78,
            reasoning="波段買入提案",
        )
    )
    assert res.pending_approval is not None
    approval_id = res.pending_approval.id

    rejected = await orch.reject_pending(approval_id, reason="等待聯準會會議後再進場")
    assert rejected["status"] == ApprovalStatus.REJECTED.value
    assert rejected["resolution_note"] == "等待聯準會會議後再進場"
    assert rejected["resolved_at"] is not None
    assert rejected["order_id"] is None

    # No orders were placed
    assert db.list_orders() == []
    assert db.list_pending_approvals(status=ApprovalStatus.PENDING.value) == []
    assert len(db.list_pending_approvals(status=ApprovalStatus.REJECTED.value)) == 1

    # Cannot reject or approve an already rejected item
    with pytest.raises(ValueError):
        await orch.reject_pending(approval_id, reason="重複駁回")
    with pytest.raises(ValueError):
        await orch.approve_pending(approval_id)

    # Missing ID raises ValueError
    with pytest.raises(ValueError):
        await orch.approve_pending(99999)
    with pytest.raises(ValueError):
        await orch.reject_pending(99999)


@pytest.mark.asyncio
async def test_approve_pending_marks_failed_when_exchange_order_fails(tmp_path: Path) -> None:
    orch, db, _, ex = _make_orchestrator(tmp_path, require_manual_approval=True)

    res = await orch.submit_decision(
        TradeDecision(
            symbol="BTC-USDT",
            action=TradeAction.BUY,
            usdt_amount=100.0,
            confidence=0.80,
            reasoning="測試交易所下單失敗處理",
        )
    )
    assert res.pending_approval is not None

    async def _failing_order(*args, **kwargs) -> OrderRecord:
        return OrderRecord(
            order_id="fail-order-1",
            symbol="BTC-USDT",
            side=TradeAction.BUY,
            status=OrderStatus.FAILED,
            requested_usdt=100.0,
            trading_mode="paper",
            error_message="OKX API 51008 餘額不足",
        )

    ex.place_spot_market_order = _failing_order  # type: ignore[method-assign]

    out = await orch.approve_pending(res.pending_approval.id)
    assert out["executed"] is False
    assert out["approval"]["status"] == ApprovalStatus.FAILED.value
    assert out["approval"]["order_id"] == "fail-order-1"
    assert "51008" in out["message"]

    # Standalone order still recorded and linked to decision
    orders = db.list_orders()
    assert len(orders) == 1
    assert orders[0]["order_id"] == "fail-order-1"
    decisions = db.list_decisions()
    linked = next(d for d in decisions if d["id"] == res.decision_id)
    assert linked["order_id"] == "fail-order-1"
    assert linked["order_status"] == OrderStatus.FAILED.value
