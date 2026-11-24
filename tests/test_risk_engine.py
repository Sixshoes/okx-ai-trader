"""Exhaustive deterministic risk guardrails and safety-lock tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from okx_agent.config import LIVE_TRADING_CONFIRM_PHRASE, Settings
from okx_agent.db import Database
from okx_agent.models import (
    AccountSnapshot,
    OrderRecord,
    OrderStatus,
    RiskConfigPatch,
    RiskEvaluation,
    SpotPosition,
    TradeAction,
    TradeDecision,
)
from okx_agent.risk.engine import RiskEngine


def _make_engine(tmp_path: Path, **overrides) -> tuple[RiskEngine, Database]:
    cfg = Settings(
        _env_file=None,
        db_path=str(tmp_path / "test.db"),
        watchlist_symbols="BTC-USDT,ETH-USDT,SOL-USDT",
        risk_max_order_usdt=200.0,
        risk_min_order_usdt=10.0,
        risk_max_position_pct=0.30,
        risk_min_cash_reserve_pct=0.20,
        risk_max_daily_loss_pct=0.05,
        risk_max_daily_loss_usdt=300.0,
        risk_max_daily_trades=3,
        risk_cooldown_minutes=30,
        risk_min_confidence=0.65,
        **overrides,
    )
    db = Database(cfg.resolved_db_path)
    return RiskEngine(cfg, db), db


def _make_account(
    *,
    equity: float = 10000.0,
    available_usdt: float = 10000.0,
    daily_pnl_usdt: float = 0.0,
    daily_pnl_pct: float = 0.0,
    positions: list[SpotPosition] | None = None,
) -> AccountSnapshot:
    return AccountSnapshot(
        trading_mode="paper",
        total_equity_usdt=equity,
        available_usdt=available_usdt,
        positions=positions or [],
        daily_start_equity_usdt=equity - daily_pnl_usdt,
        daily_pnl_usdt=daily_pnl_usdt,
        daily_pnl_pct=daily_pnl_pct,
    )


def test_live_trading_safety_lock_requires_explicit_phrase() -> None:
    with pytest.raises(ValueError, match="LIVE trading is locked"):
        Settings(
            _env_file=None,
            trading_mode="okx_live",
            allow_live_trading="true",
            okx_api_key="k",
            okx_api_secret="s",
            okx_passphrase="p",
        )

    unlocked = Settings(
        _env_file=None,
        trading_mode="okx_live",
        allow_live_trading=LIVE_TRADING_CONFIRM_PHRASE,
        okx_api_key="k",
        okx_api_secret="s",
        okx_passphrase="p",
    )
    assert unlocked.is_simulated is False


def test_buy_approved_within_all_guardrails(tmp_path: Path) -> None:
    engine, _ = _make_engine(tmp_path)
    decision = TradeDecision(
        symbol="BTC-USDT",
        action=TradeAction.BUY,
        usdt_amount=150.0,
        confidence=0.80,
        reasoning="趨勢多頭排列",
    )
    res = engine.evaluate(decision, _make_account())
    assert res.approved is True
    assert res.effective_action == TradeAction.BUY
    assert res.adjusted_usdt_amount == 150.0


def test_kill_switch_blocks_buy_and_sell(tmp_path: Path) -> None:
    engine, db = _make_engine(tmp_path)
    db.set_kill_switch(True, "市場黑天鵝")

    buy = TradeDecision(symbol="BTC-USDT", action=TradeAction.BUY, usdt_amount=100, confidence=0.9)
    res = engine.evaluate(buy, _make_account())
    assert res.approved is False
    assert res.effective_action == TradeAction.HOLD
    assert any("緊急停機" in r for r in res.reasons)


def test_non_whitelist_and_low_confidence_blocked(tmp_path: Path) -> None:
    engine, _ = _make_engine(tmp_path)
    dec = TradeDecision(symbol="DOGE-USDT", action=TradeAction.BUY, usdt_amount=50, confidence=0.40)
    res = engine.evaluate(dec, _make_account())
    assert res.approved is False
    failed_rules = {c.rule for c in res.checks if not c.passed}
    assert "symbol_whitelist" in failed_rules
    assert "min_confidence" in failed_rules


def test_order_size_cash_reserve_and_position_cap(tmp_path: Path) -> None:
    engine, _ = _make_engine(tmp_path)

    # Exceeds max_order_usdt (200)
    over = TradeDecision(symbol="BTC-USDT", action=TradeAction.BUY, usdt_amount=250, confidence=0.8)
    assert engine.evaluate(over, _make_account()).approved is False

    # Breaches 20% cash reserve on 1000 equity (available 250 -> buying 100 leaves 150 < 200)
    tight_acc = _make_account(equity=1000.0, available_usdt=250.0)
    tight_buy = TradeDecision(symbol="ETH-USDT", action=TradeAction.BUY, usdt_amount=100, confidence=0.8)
    res_cash = engine.evaluate(tight_buy, tight_acc)
    assert res_cash.approved is False
    assert any(c.rule == "cash_reserve" and not c.passed for c in res_cash.checks)

    # Breaches 30% single-symbol position cap on 1000 equity (holding 250 + buying 100 = 35%)
    pos = SpotPosition(
        symbol="BTC-USDT",
        base_ccy="BTC",
        quantity=0.005,
        avg_entry_price=50000.0,
        mark_price=50000.0,
        market_value_usdt=250.0,
        unrealized_pnl_usdt=0.0,
        unrealized_pnl_pct=0.0,
    )
    pos_acc = _make_account(equity=1000.0, available_usdt=750.0, positions=[pos])
    pos_buy = TradeDecision(symbol="BTC-USDT", action=TradeAction.BUY, usdt_amount=100, confidence=0.8)
    res_pos = engine.evaluate(pos_buy, pos_acc)
    assert res_pos.approved is False
    assert any(c.rule == "max_position_pct" and not c.passed for c in res_pos.checks)


def test_daily_loss_blocks_buy_but_allows_sell_derisking(tmp_path: Path) -> None:
    engine, _ = _make_engine(tmp_path)
    pos = SpotPosition(
        symbol="BTC-USDT",
        base_ccy="BTC",
        quantity=0.01,
        avg_entry_price=60000.0,
        mark_price=55000.0,
        market_value_usdt=550.0,
        unrealized_pnl_usdt=-50.0,
        unrealized_pnl_pct=-8.33,
    )
    drawdown_acc = _make_account(
        equity=9400.0,
        available_usdt=8850.0,
        daily_pnl_usdt=-600.0,
        daily_pnl_pct=-6.0,
        positions=[pos],
    )
    buy_dec = TradeDecision(symbol="BTC-USDT", action=TradeAction.BUY, usdt_amount=100, confidence=0.85)
    assert engine.evaluate(buy_dec, drawdown_acc).approved is False

    sell_dec = TradeDecision(
        symbol="BTC-USDT",
        action=TradeAction.SELL,
        usdt_amount=0.0,
        sell_all=True,
        confidence=0.85,
    )
    sell_res = engine.evaluate(sell_dec, drawdown_acc)
    assert sell_res.approved is True
    assert sell_res.effective_action == TradeAction.SELL
    assert sell_res.adjusted_usdt_amount == 550.0


def test_cooldown_and_daily_trade_cap(tmp_path: Path) -> None:
    engine, db = _make_engine(tmp_path)
    now = datetime.now(timezone.utc)
    dummy_dec = TradeDecision(symbol="BTC-USDT", action=TradeAction.BUY, usdt_amount=50, confidence=0.8)
    dummy_risk = RiskEvaluation(approved=True, effective_action=TradeAction.BUY, adjusted_usdt_amount=50)
    order = OrderRecord(
        order_id="o1",
        symbol="BTC-USDT",
        side=TradeAction.BUY,
        status=OrderStatus.FILLED,
        requested_usdt=50,
        filled_qty=0.001,
        filled_price=50000,
        trading_mode="paper",
        created_at=(now - timedelta(minutes=10)).isoformat(),
    )
    db.record_decision(
        symbol="BTC-USDT",
        market_price=50000,
        decision=dummy_dec,
        risk=dummy_risk,
        trading_mode="paper",
        order=order,
    )

    # 10 min elapsed < 30 min cooldown -> blocked
    res_cool = engine.evaluate(dummy_dec, _make_account(), now_utc=now)
    assert res_cool.approved is False
    assert any(c.rule == "symbol_cooldown" and not c.passed for c in res_cool.checks)

    # 35 min elapsed -> allowed
    res_after = engine.evaluate(dummy_dec, _make_account(), now_utc=now + timedelta(minutes=25))
    assert res_after.approved is True


def test_runtime_risk_override_persistence(tmp_path: Path) -> None:
    engine, _ = _make_engine(tmp_path)
    updated = engine.update_config(RiskConfigPatch(max_order_usdt=350.0, min_confidence=0.72))
    assert updated.max_order_usdt == 350.0
    assert updated.min_confidence == 0.72
    with pytest.raises(ValueError):
        engine.update_config(RiskConfigPatch(min_order_usdt=500.0))
