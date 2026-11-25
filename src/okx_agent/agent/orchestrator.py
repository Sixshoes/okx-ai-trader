"""Core trading orchestrator uniting Market Data, AI Decisions, Risk Guardrails, and Execution."""

from __future__ import annotations

import asyncio

from okx_agent.config import Settings
from okx_agent.db import Database
from okx_agent.exchange.base import ExchangeAdapter
from okx_agent.llm.router import LLMRouter
from okx_agent.models import (
    AccountSnapshot,
    DecisionCycleResult,
    MarketSnapshot,
    OrderRecord,
    TradeAction,
    TradeDecision,
)
from okx_agent.risk.engine import RiskEngine


class TradingOrchestrator:
    """Single source of truth for executing both Antigravity and Cloud LLM trading decisions."""

    def __init__(
        self,
        *,
        settings: Settings,
        db: Database,
        exchange: ExchangeAdapter,
        risk_engine: RiskEngine,
        llm_router: LLMRouter,
    ) -> None:
        self.settings = settings
        self.db = db
        self.exchange = exchange
        self.risk_engine = risk_engine
        self.llm_router = llm_router
        self._trade_lock = asyncio.Lock()

    async def fetch_market(self, symbol: str) -> MarketSnapshot:
        return await self.exchange.get_market_snapshot(
            symbol.upper(),
            bar=self.settings.candle_bar,
            limit=self.settings.candle_limit,
            swing_bar=self.settings.swing_bar,
        )

    async def fetch_all_markets(self, symbols: list[str] | None = None) -> list[MarketSnapshot]:
        targets = [s.upper() for s in (symbols or self.settings.watchlist)]
        results = await asyncio.gather(
            *(self.fetch_market(sym) for sym in targets),
            return_exceptions=False,
        )
        return list(results)

    async def fetch_account(self, *, record_snapshot: bool = False) -> AccountSnapshot:
        account = await self.exchange.get_account_snapshot(self.settings.watchlist)
        if record_snapshot:
            self.db.record_equity_snapshot(
                account.trading_mode,
                account.total_equity_usdt,
                account.available_usdt,
            )
        return account

    async def submit_decision(
        self,
        decision: TradeDecision,
        *,
        market: MarketSnapshot | None = None,
    ) -> DecisionCycleResult:
        """Validate a TradeDecision through RiskEngine, execute if approved, and persist audit trail."""
        async with self._trade_lock:
            symbol = decision.symbol.upper()
            normalized = decision.model_copy(update={"symbol": symbol})

            if market is None:
                ticker = await self.exchange.get_ticker(symbol)
                market_price = ticker.last
            else:
                market_price = market.ticker.last

            account = await self.fetch_account(record_snapshot=False)
            risk_eval = self.risk_engine.evaluate(normalized, account)

            order: OrderRecord | None = None
            if risk_eval.approved and risk_eval.effective_action in (
                TradeAction.BUY,
                TradeAction.SELL,
            ):
                order = await self.exchange.place_spot_market_order(
                    symbol=symbol,
                    side=risk_eval.effective_action,
                    usdt_amount=risk_eval.adjusted_usdt_amount,
                    sell_all=normalized.sell_all,
                )

            decision_id = self.db.record_decision(
                symbol=symbol,
                market_price=market_price,
                decision=normalized,
                risk=risk_eval,
                trading_mode=account.trading_mode,
                order=order,
            )

            # Record updated equity snapshot after decision/execution
            updated_account = await self.fetch_account(record_snapshot=True)
            _ = updated_account

            return DecisionCycleResult(
                decision_id=decision_id,
                symbol=symbol,
                market_price=market_price,
                decision=normalized,
                risk=risk_eval,
                order=order,
            )

    async def run_cloud_llm_cycle(
        self, symbols: list[str] | None = None
    ) -> list[DecisionCycleResult]:
        """Run end-to-end analysis and execution using configured external cloud LLM APIs."""
        targets = [s.upper() for s in (symbols or self.settings.watchlist)]
        results: list[DecisionCycleResult] = []
        risk_cfg = self.risk_engine.get_config()

        for symbol in targets:
            market = await self.fetch_market(symbol)
            account = await self.fetch_account(record_snapshot=False)
            decision = await self.llm_router.decide(market, account, risk_cfg)
            result = await self.submit_decision(decision, market=market)
            results.append(result)
        return results
