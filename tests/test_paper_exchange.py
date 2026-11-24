"""Tests for PaperExchange spot execution and LLMRouter automatic fallback."""

from __future__ import annotations

from pathlib import Path

import pytest

from okx_agent.db import Database
from okx_agent.exchange.paper_exchange import PaperExchange
from okx_agent.llm.base import LLMProvider, LLMProviderError, parse_decision_json
from okx_agent.llm.router import LLMRouter
from okx_agent.models import (
    AccountSnapshot,
    Candle,
    IndicatorSnapshot,
    MarketSnapshot,
    OrderStatus,
    RiskConfigView,
    TickerSnapshot,
    TradeAction,
    TradeDecision,
)


class FakeMarketClient:
    def __init__(self, prices: dict[str, float]) -> None:
        self.prices = prices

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
            change_24h_pct=1.01,
        )

    async def get_candles(self, symbol: str, bar: str = "1H", limit: int = 120) -> list[Candle]:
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


@pytest.mark.asyncio
async def test_paper_exchange_buy_and_sell_lifecycle(tmp_path: Path) -> None:
    db = Database(tmp_path / "paper.db")
    fake = FakeMarketClient({"BTC-USDT": 100000.0})
    ex = PaperExchange(db=db, market_client=fake, initial_usdt=10000.0, fee_rate=0.001)  # type: ignore[arg-type]

    # Buy 200 USDT worth of BTC
    buy_order = await ex.place_spot_market_order("BTC-USDT", TradeAction.BUY, 200.0)
    assert buy_order.status == OrderStatus.FILLED
    assert buy_order.fee_usdt == pytest.approx(0.2, rel=1e-3)
    assert buy_order.filled_qty == pytest.approx(199.8 / 100000.0, rel=1e-4)

    # Price rallies 10%
    fake.prices["BTC-USDT"] = 110000.0
    acc = await ex.get_account_snapshot(["BTC-USDT"])
    assert acc.available_usdt == pytest.approx(9800.0, rel=1e-3)
    assert len(acc.positions) == 1
    assert acc.positions[0].unrealized_pnl_pct == pytest.approx(10.0, rel=1e-2)

    # Sell all BTC
    sell_order = await ex.place_spot_market_order("BTC-USDT", TradeAction.SELL, 0.0, sell_all=True)
    assert sell_order.status == OrderStatus.FILLED
    acc_after = await ex.get_account_snapshot(["BTC-USDT"])
    assert len(acc_after.positions) == 0
    assert acc_after.available_usdt > 10015.0  # Made ~19.5 USDT net profit


class FailingProvider(LLMProvider):
    name = "gemini"
    model_name = "gemini-4-hydrogen"

    def is_configured(self) -> bool:
        return True

    async def decide(self, market, account, risk_cfg) -> TradeDecision:
        raise LLMProviderError("429 Quota exhausted")


class BackupProvider(LLMProvider):
    name = "openai_compat"
    model_name = "deepseek-chat"

    def is_configured(self) -> bool:
        return True

    async def decide(self, market, account, risk_cfg) -> TradeDecision:
        return TradeDecision(
            symbol=market.symbol,
            action=TradeAction.HOLD,
            usdt_amount=0.0,
            confidence=0.6,
            reasoning="備援模型接管成功，目前震盪觀望。",
            source="openai_compat:deepseek-chat",
            model_name=self.model_name,
        )


@pytest.mark.asyncio
async def test_llm_router_automatic_fallback() -> None:
    router = LLMRouter([FailingProvider(), BackupProvider()])
    market = MarketSnapshot(
        symbol="BTC-USDT",
        ticker=TickerSnapshot(symbol="BTC-USDT", last=95000.0),
        indicators=IndicatorSnapshot(
            bar="1H",
            candle_count=60,
            ema_9=95000,
            ema_21=94800,
            ema_50=94000,
            rsi_14=55,
            macd=10,
            macd_signal=8,
            macd_hist=2,
            bb_upper=96000,
            bb_middle=95000,
            bb_lower=94000,
            bb_position_pct=50,
            atr_14=500,
            atr_pct=0.52,
            volume_ratio_20=1.0,
            trend_label="BULLISH",
        ),
    )
    acc = AccountSnapshot(trading_mode="paper", total_equity_usdt=10000, available_usdt=10000)
    rcfg = RiskConfigView(
        kill_switch=False,
        watchlist=["BTC-USDT"],
        max_order_usdt=200,
        min_order_usdt=10,
        max_position_pct=0.3,
        min_cash_reserve_pct=0.2,
        max_daily_loss_pct=0.05,
        max_daily_loss_usdt=300,
        max_daily_trades=10,
        cooldown_minutes=30,
        min_confidence=0.65,
    )
    decision = await router.decide(market, acc, rcfg)
    assert decision.source == "openai_compat:deepseek-chat"
    assert decision.action == TradeAction.HOLD


def test_parse_decision_json_strips_fences() -> None:
    raw = """```json
    {
      "action": "buy",
      "usdt_amount": 120,
      "sell_all": false,
      "confidence": 0.82,
      "reasoning": "突破均線放量"
    }
    ```"""
    d = parse_decision_json(raw, symbol="ETH-USDT", source="gemini", model_name="gemini-4-hydrogen")
    assert d.action == TradeAction.BUY
    assert d.usdt_amount == 120.0
    assert d.confidence == 0.82
