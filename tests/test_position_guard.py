"""Tests for chart series calculation and deterministic PositionGuardEngine."""

from __future__ import annotations

from pathlib import Path

import pytest

from okx_agent.agent.orchestrator import TradingOrchestrator
from okx_agent.agent.position_guard import PositionGuardEngine
from okx_agent.config import Settings
from okx_agent.db import Database
from okx_agent.exchange.paper_exchange import PaperExchange
from okx_agent.llm.router import LLMRouter
from okx_agent.market.indicators import build_chart_series
from okx_agent.models import ApprovalStatus, Candle, RiskConfigPatch, TickerSnapshot, TradeAction


class MutableMarketClient:
    def __init__(self, initial_prices: dict[str, float]) -> None:
        self.prices = dict(initial_prices)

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
            open_24h=px,
            change_24h_pct=0.0,
        )

    async def get_candles(self, symbol: str, bar: str = "1D", limit: int = 180) -> list[Candle]:
        px = self.prices[symbol.upper()]
        return [
            Candle(
                timestamp_ms=1_700_000_000_000 + i * 86_400_000,
                open=px * 0.98,
                high=px * 1.02,
                low=px * 0.97,
                close=px,
                volume=1000.0,
            )
            for i in range(60)
        ]


def _setup_guard_env(tmp_path: Path, **setting_overrides):
    cfg = Settings(
        _env_file=None,
        db_path=str(tmp_path / "guard_test.db"),
        watchlist_symbols="BTC-USDT,ETH-USDT,SOL-USDT",
        risk_max_order_usdt=300.0,
        risk_min_order_usdt=10.0,
        risk_cooldown_minutes=0,
        **setting_overrides,
    )
    db = Database(cfg.resolved_db_path)
    mkt = MutableMarketClient({"BTC-USDT": 100000.0, "ETH-USDT": 3000.0, "SOL-USDT": 150.0})
    ex = PaperExchange(db=db, market_client=mkt, initial_usdt=10000.0, fee_rate=0.0)  # type: ignore[arg-type]
    from okx_agent.risk.engine import RiskEngine

    risk = RiskEngine(cfg, db)
    router = LLMRouter.from_settings(cfg)
    orch = TradingOrchestrator(settings=cfg, db=db, exchange=ex, risk_engine=risk, llm_router=router)
    guard_engine = PositionGuardEngine(orch)
    return db, mkt, ex, risk, orch, guard_engine


def test_build_chart_series_chronological_and_aligned() -> None:
    unsorted = [
        Candle(timestamp_ms=1_700_000_000_000 + i * 86_400_000, open=100 + i, high=102 + i, low=99 + i, close=101 + i, volume=500 + i)
        for i in reversed(range(210))
    ]
    series = build_chart_series(unsorted)
    assert len(series["candles"]) == 210
    assert series["candles"][0]["t"] < series["candles"][-1]["t"]
    for key in ("ema_20", "ema_50", "ema_200", "bb_upper", "bb_middle", "bb_lower"):
        assert len(series[key]) == 210
    assert series["ema_20"][-1] > series["ema_50"][-1] > series["ema_200"][-1]
    assert series["bb_upper"][-1] > series["bb_middle"][-1] > series["bb_lower"][-1]


@pytest.mark.asyncio
async def test_position_guard_stop_loss_full_exit_and_disables(tmp_path: Path) -> None:
    db, mkt, ex, _, orch, guard_engine = _setup_guard_env(tmp_path)
    await ex.place_spot_market_order("BTC-USDT", TradeAction.BUY, 200.0)

    db.upsert_position_guard(
        symbol="BTC-USDT",
        trading_mode="paper",
        stop_loss_price=92000.0,
        take_profit_price=120000.0,
        peak_price=100000.0,
    )

    # Price above SL and below TP -> no trigger
    mkt.prices["BTC-USDT"] = 98000.0
    ev1 = await guard_engine.evaluate_all()
    assert len(ev1) == 1
    assert ev1[0]["triggered"] is False

    # Price drops below SL -> full exit & guard disabled
    mkt.prices["BTC-USDT"] = 91000.0
    ev2 = await guard_engine.evaluate_all()
    assert ev2[0]["triggered"] is True
    assert ev2[0]["trigger_type"] == "STOP_LOSS"
    assert ev2[0]["result"]["order"]["status"] == "FILLED"

    acc = await orch.fetch_account()
    assert len(acc.positions) == 0
    guard_after = db.get_position_guard("BTC-USDT", "paper")
    assert guard_after is not None
    assert guard_after["enabled"] is False
    assert guard_after["last_triggered_at"] is not None


@pytest.mark.asyncio
async def test_position_guard_trailing_stop_updates_peak_and_triggers(tmp_path: Path) -> None:
    db, mkt, ex, _, orch, guard_engine = _setup_guard_env(tmp_path)
    await ex.place_spot_market_order("ETH-USDT", TradeAction.BUY, 300.0)

    db.upsert_position_guard(
        symbol="ETH-USDT",
        trading_mode="paper",
        trailing_stop_pct=0.10,
        peak_price=3000.0,
    )

    # Rally to 4000 -> peak_price advances to 4000 without triggering
    mkt.prices["ETH-USDT"] = 4000.0
    ev1 = await guard_engine.evaluate_all()
    assert ev1[0]["triggered"] is False
    assert ev1[0]["peak_price"] == 4000.0
    assert db.get_position_guard("ETH-USDT", "paper")["peak_price"] == 4000.0  # type: ignore[index]

    # Pullback 12% from 4000 -> 3520 <= 3600 -> triggers TRAILING_STOP
    mkt.prices["ETH-USDT"] = 3520.0
    ev2 = await guard_engine.evaluate_all()
    assert ev2[0]["triggered"] is True
    assert ev2[0]["trigger_type"] == "TRAILING_STOP"
    assert ev2[0]["result"]["order"]["status"] == "FILLED"
    acc = await orch.fetch_account()
    assert len(acc.positions) == 0


@pytest.mark.asyncio
async def test_position_guard_partial_take_profit_keeps_stop_loss_active(tmp_path: Path) -> None:
    db, mkt, ex, _, orch, guard_engine = _setup_guard_env(tmp_path)
    await ex.place_spot_market_order("BTC-USDT", TradeAction.BUY, 500.0)

    db.upsert_position_guard(
        symbol="BTC-USDT",
        trading_mode="paper",
        stop_loss_price=90000.0,
        take_profit_price=120000.0,
        take_profit_sell_pct=0.5,
        peak_price=100000.0,
    )

    # Rally to 125000 -> triggers 50% partial take profit even though sell amount (~312.5 USDT) > max_order_usdt (300)
    mkt.prices["BTC-USDT"] = 125000.0
    ev = await guard_engine.evaluate_all()
    assert ev[0]["triggered"] is True
    assert ev[0]["trigger_type"] == "TAKE_PROFIT"
    assert ev[0]["result"]["risk"]["approved"] is True
    assert ev[0]["result"]["order"]["status"] == "FILLED"

    # Remaining 50% position still exists; TP cleared while SL remains enabled
    acc = await orch.fetch_account()
    assert len(acc.positions) == 1
    assert acc.positions[0].market_value_usdt == pytest.approx(312.5, rel=1e-2)
    guard_after = db.get_position_guard("BTC-USDT", "paper")
    assert guard_after is not None
    assert guard_after["enabled"] is True
    assert guard_after["take_profit_price"] is None
    assert guard_after["stop_loss_price"] == 90000.0


@pytest.mark.asyncio
async def test_position_guard_respects_manual_approval_and_kill_switch(tmp_path: Path) -> None:
    db, mkt, ex, risk, orch, guard_engine = _setup_guard_env(tmp_path)
    await ex.place_spot_market_order("SOL-USDT", TradeAction.BUY, 150.0)
    risk.update_config(RiskConfigPatch(require_manual_approval=True))

    db.upsert_position_guard(
        symbol="SOL-USDT",
        trading_mode="paper",
        stop_loss_price=135.0,
        peak_price=150.0,
    )

    # Trigger SL under manual approval -> queues PENDING approval rather than direct fill
    mkt.prices["SOL-USDT"] = 130.0
    ev = await guard_engine.evaluate_all()
    assert ev[0]["triggered"] is True
    assert ev[0]["result"]["order"] is None
    assert ev[0]["result"]["pending_approval"]["status"] == ApprovalStatus.PENDING.value

    # Re-enable guard & turn Kill Switch ON -> blocked by RiskEngine
    db.upsert_position_guard(symbol="SOL-USDT", trading_mode="paper", enabled=True, stop_loss_price=135.0)
    db.set_kill_switch(True, "急停阻擋守衛下單測試")
    ev_blocked = await guard_engine.evaluate_all()
    assert ev_blocked[0]["triggered"] is True
    assert ev_blocked[0]["result"]["risk"]["approved"] is False
    assert ev_blocked[0]["result"]["order"] is None
    assert ev_blocked[0]["result"]["pending_approval"] is None
