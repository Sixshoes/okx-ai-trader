"""Core trading orchestrator uniting Market Data, AI Decisions, Risk Guardrails, and Execution."""

from __future__ import annotations

import asyncio

from typing import Any

from okx_agent.config import Settings
from okx_agent.db import Database
from okx_agent.exchange.base import ExchangeAdapter
from okx_agent.llm.router import LLMRouter
from okx_agent.models import (
    AccountSnapshot,
    ApprovalStatus,
    DecisionCycleResult,
    MarketSnapshot,
    OrderRecord,
    OrderStatus,
    PendingApproval,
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
            risk_cfg = self.risk_engine.get_config()

            order: OrderRecord | None = None
            pending_approval: PendingApproval | None = None
            is_trade_action = risk_eval.approved and risk_eval.effective_action in (
                TradeAction.BUY,
                TradeAction.SELL,
            )

            if is_trade_action and risk_cfg.require_manual_approval:
                decision_id = self.db.record_decision(
                    symbol=symbol,
                    market_price=market_price,
                    decision=normalized,
                    risk=risk_eval,
                    trading_mode=account.trading_mode,
                    order=None,
                )
                approval_row = self.db.create_pending_approval(
                    decision_id=decision_id,
                    symbol=symbol,
                    action=risk_eval.effective_action,
                    usdt_amount=risk_eval.adjusted_usdt_amount,
                    sell_all=normalized.sell_all,
                    confidence=normalized.confidence,
                    strategy_tag=normalized.strategy_tag,
                    holding_horizon=normalized.holding_horizon,
                    reasoning=normalized.reasoning,
                    stop_loss_price=normalized.stop_loss_price,
                    take_profit_price=normalized.take_profit_price,
                    market_price=market_price,
                    source=normalized.source,
                    trading_mode=account.trading_mode,
                )
                pending_approval = PendingApproval(**approval_row)
            else:
                if is_trade_action:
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
                pending_approval=pending_approval,
            )

    async def approve_pending(self, approval_id: int) -> dict[str, Any]:
        """Re-verify risk guardrails under lock and execute a queued pending approval."""
        async with self._trade_lock:
            approval = self.db.get_pending_approval(approval_id)
            if approval is None:
                raise ValueError(f"找不到待審批單 #{approval_id}")
            if approval["status"] != ApprovalStatus.PENDING.value:
                raise ValueError(
                    f"待審批單 #{approval_id} 目前狀態為 {approval['status']}，無法重複審批"
                )

            account = await self.fetch_account(record_snapshot=False)
            decision = TradeDecision(
                symbol=approval["symbol"],
                action=TradeAction(approval["action"]),
                usdt_amount=float(approval["usdt_amount"]),
                sell_all=bool(approval["sell_all"]),
                confidence=float(approval["confidence"]),
                reasoning=str(approval.get("reasoning", "")),
                strategy_tag=str(approval.get("strategy_tag", "")),
                holding_horizon=str(approval.get("holding_horizon", "")),
                stop_loss_price=approval.get("stop_loss_price"),
                take_profit_price=approval.get("take_profit_price"),
                source=str(approval.get("source", "manual_approval")),
            )
            risk_eval = self.risk_engine.evaluate(decision, account)
            if not risk_eval.approved or risk_eval.effective_action not in (
                TradeAction.BUY,
                TradeAction.SELL,
            ):
                reason_msg = "; ".join(risk_eval.reasons) or "風控複檢未通過"
                updated = self.db.resolve_pending_approval(
                    approval_id,
                    ApprovalStatus.FAILED.value,
                    note=reason_msg,
                )
                return {
                    "executed": False,
                    "approval": updated,
                    "risk": risk_eval.model_dump(),
                    "order": None,
                    "message": reason_msg,
                }

            order = await self.exchange.place_spot_market_order(
                symbol=approval["symbol"],
                side=risk_eval.effective_action,
                usdt_amount=risk_eval.adjusted_usdt_amount,
                sell_all=bool(approval["sell_all"]),
            )
            self.db.record_standalone_order(order, decision_id=int(approval["decision_id"]))

            executed = order.status in (OrderStatus.FILLED, OrderStatus.SUBMITTED)
            if executed:
                resolved_status = ApprovalStatus.APPROVED.value
                message = f"已確認送單並執行（{order.status.value}，order_id={order.order_id}）"
            else:
                resolved_status = ApprovalStatus.FAILED.value
                message = order.error_message or f"下單未成功（狀態：{order.status.value}）"

            updated = self.db.resolve_pending_approval(
                approval_id,
                resolved_status,
                order_id=order.order_id,
                note=message,
            )
            await self.fetch_account(record_snapshot=True)

            return {
                "executed": executed,
                "approval": updated,
                "risk": risk_eval.model_dump(),
                "order": order.model_dump(),
                "message": message,
            }

    async def reject_pending(self, approval_id: int, reason: str = "") -> dict[str, Any]:
        """Reject a PENDING trade approval with an optional audit note."""
        async with self._trade_lock:
            approval = self.db.get_pending_approval(approval_id)
            if approval is None:
                raise ValueError(f"找不到待審批單 #{approval_id}")
            if approval["status"] != ApprovalStatus.PENDING.value:
                raise ValueError(
                    f"待審批單 #{approval_id} 目前狀態為 {approval['status']}，無法駁回"
                )
            note = reason.strip() or "使用者手動駁回"
            updated = self.db.resolve_pending_approval(
                approval_id,
                ApprovalStatus.REJECTED.value,
                note=note,
            )
            assert updated is not None
            return updated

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
