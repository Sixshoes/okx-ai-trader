"""Deterministic Position Guard engine for Stop Loss, Partial Take Profit, and Trailing Stop."""

from __future__ import annotations

import logging
from typing import Any

from okx_agent.agent.orchestrator import TradingOrchestrator
from okx_agent.models import TradeAction, TradeDecision, utc_now_iso

logger = logging.getLogger(__name__)


class PositionGuardEngine:
    """Evaluates active spot position guards deterministically against live OKX tickers."""

    def __init__(self, orchestrator: TradingOrchestrator) -> None:
        self.orchestrator = orchestrator

    async def evaluate_all(self) -> list[dict[str, Any]]:
        """Evaluate every enabled position guard for the active trading mode."""
        trading_mode = self.orchestrator.exchange.trading_mode
        guards = [
            g for g in self.orchestrator.db.list_position_guards(trading_mode) if g.get("enabled")
        ]
        if not guards:
            return []

        account = await self.orchestrator.fetch_account(record_snapshot=False)
        pos_map = {
            p.symbol.upper(): p for p in account.positions if p.quantity > 1e-10
        }

        events: list[dict[str, Any]] = []
        for guard in guards:
            symbol = str(guard["symbol"]).upper()
            pos = pos_map.get(symbol)
            if pos is None:
                events.append(
                    {
                        "symbol": symbol,
                        "triggered": False,
                        "trigger_type": None,
                        "live_price": None,
                        "peak_price": float(guard.get("peak_price") or 0.0),
                        "reason": "無持倉",
                        "result": None,
                    }
                )
                continue

            ticker = await self.orchestrator.exchange.get_ticker(symbol)
            live_price = float(ticker.last)
            old_peak = float(guard.get("peak_price") or 0.0)
            new_peak = max(old_peak, float(pos.avg_entry_price or 0.0), live_price)
            if new_peak > old_peak:
                self.orchestrator.db.update_position_guard_runtime(
                    symbol,
                    trading_mode,
                    peak_price=new_peak,
                )

            sl = guard.get("stop_loss_price")
            tp = guard.get("take_profit_price")
            ts_pct = guard.get("trailing_stop_pct")

            decision: TradeDecision | None = None
            trigger_type: str | None = None
            is_partial_tp = False

            # 1. Structural Stop Loss (highest priority)
            if sl is not None and live_price <= float(sl):
                trigger_type = "STOP_LOSS"
                decision = TradeDecision(
                    symbol=symbol,
                    action=TradeAction.SELL,
                    usdt_amount=round(pos.market_value_usdt, 2),
                    sell_all=True,
                    confidence=1.0,
                    strategy_tag="結構止損守衛",
                    holding_horizon="風控平倉",
                    reasoning=(
                        f"觸發結構止損：現價 {live_price:,.4f} <= 止損價 {float(sl):,.4f}，"
                        "全數平倉保護本金。"
                    ),
                    stop_loss_price=float(sl),
                    source="position_guard",
                    model_name="deterministic_guard",
                )

            # 2. Trailing Stop from peak price
            elif ts_pct is not None and new_peak > 0 and live_price <= new_peak * (1.0 - float(ts_pct)):
                trigger_type = "TRAILING_STOP"
                trigger_px = new_peak * (1.0 - float(ts_pct))
                decision = TradeDecision(
                    symbol=symbol,
                    action=TradeAction.SELL,
                    usdt_amount=round(pos.market_value_usdt, 2),
                    sell_all=True,
                    confidence=1.0,
                    strategy_tag="移動止盈守衛",
                    holding_horizon="鎖定波段利潤",
                    reasoning=(
                        f"觸發移動止盈：現價 {live_price:,.4f} 自波段高點 {new_peak:,.4f} "
                        f"回撤達 {float(ts_pct) * 100:.1f}%（觸發線 {trigger_px:,.4f}），全數鎖利。"
                    ),
                    source="position_guard",
                    model_name="deterministic_guard",
                )

            # 3. Partial or Full Take Profit
            elif tp is not None and live_price >= float(tp):
                trigger_type = "TAKE_PROFIT"
                sell_pct = float(guard.get("take_profit_sell_pct") or 0.5)
                sell_all = sell_pct >= 0.99
                is_partial_tp = not sell_all
                usdt_amt = round(pos.market_value_usdt * sell_pct, 2)
                decision = TradeDecision(
                    symbol=symbol,
                    action=TradeAction.SELL,
                    usdt_amount=usdt_amt,
                    sell_all=sell_all,
                    confidence=1.0,
                    strategy_tag="分批止盈守衛",
                    holding_horizon="波段鎖利",
                    reasoning=(
                        f"觸發目標止盈：現價 {live_price:,.4f} >= 止盈價 {float(tp):,.4f}，"
                        f"{'全數平倉' if sell_all else f'分批賣出 {sell_pct * 100:.0f}% 倉位鎖利'}。"
                    ),
                    take_profit_price=float(tp),
                    source="position_guard",
                    model_name="deterministic_guard",
                )

            if decision is None:
                events.append(
                    {
                        "symbol": symbol,
                        "triggered": False,
                        "trigger_type": None,
                        "live_price": live_price,
                        "peak_price": new_peak,
                        "reason": "未觸發任何守衛線",
                        "result": None,
                    }
                )
                continue

            result = await self.orchestrator.submit_decision(decision)
            if result.risk.approved:
                now_iso = utc_now_iso()
                if is_partial_tp:
                    # Clear completed take-profit leg while keeping SL / Trailing Stop active
                    self.orchestrator.db.update_position_guard_runtime(
                        symbol,
                        trading_mode,
                        take_profit_price=None,
                        last_triggered_at=now_iso,
                    )
                else:
                    self.orchestrator.db.update_position_guard_runtime(
                        symbol,
                        trading_mode,
                        enabled=False,
                        last_triggered_at=now_iso,
                    )

            events.append(
                {
                    "symbol": symbol,
                    "triggered": True,
                    "trigger_type": trigger_type,
                    "live_price": live_price,
                    "peak_price": new_peak,
                    "result": result.model_dump(),
                }
            )

        return events
