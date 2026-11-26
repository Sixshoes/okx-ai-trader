"""Deterministic hard risk guardrails engine.

Every trade decision — whether from Antigravity or an external cloud LLM API —
must pass through RiskEngine.evaluate() before any order can reach an exchange.
"""

from __future__ import annotations

from datetime import datetime, timezone

from okx_agent.config import Settings
from okx_agent.db import Database
from okx_agent.models import (
    AccountSnapshot,
    RiskConfigPatch,
    RiskConfigView,
    RiskEvaluation,
    RiskRuleResult,
    TradeAction,
    TradeDecision,
)


class RiskEngine:
    """Evaluates trade proposals against strict deterministic guardrails."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        *,
        read_only_mode: bool = False,
    ) -> None:
        self.settings = settings
        self.db = db
        self.read_only_mode = bool(read_only_mode)

    def get_config(self) -> RiskConfigView:
        """Return active risk configuration merging .env defaults with SQLite overrides."""
        kill_switch, kill_reason = self.db.get_kill_switch()
        ov = self.db.get_risk_overrides()
        require_manual_approval = (
            True
            if self.settings.trading_mode == "okx_live"
            else bool(ov.get("require_manual_approval", False))
        )
        return RiskConfigView(
            kill_switch=kill_switch,
            kill_switch_reason=kill_reason,
            watchlist=self.settings.watchlist,
            max_order_usdt=float(ov.get("max_order_usdt", self.settings.risk_max_order_usdt)),
            min_order_usdt=float(ov.get("min_order_usdt", self.settings.risk_min_order_usdt)),
            max_position_pct=float(ov.get("max_position_pct", self.settings.risk_max_position_pct)),
            min_cash_reserve_pct=float(
                ov.get("min_cash_reserve_pct", self.settings.risk_min_cash_reserve_pct)
            ),
            max_daily_loss_pct=float(
                ov.get("max_daily_loss_pct", self.settings.risk_max_daily_loss_pct)
            ),
            max_daily_loss_usdt=float(
                ov.get("max_daily_loss_usdt", self.settings.risk_max_daily_loss_usdt)
            ),
            max_daily_trades=int(ov.get("max_daily_trades", self.settings.risk_max_daily_trades)),
            cooldown_minutes=int(ov.get("cooldown_minutes", self.settings.risk_cooldown_minutes)),
            min_confidence=float(ov.get("min_confidence", self.settings.risk_min_confidence)),
            require_manual_approval=require_manual_approval,
            read_only_mode=self.read_only_mode,
        )

    def update_config(self, patch: RiskConfigPatch) -> RiskConfigView:
        """Persist validated runtime overrides to SQLite."""
        current = self.get_config()
        updates = patch.model_dump(exclude_none=True)
        new_min = float(updates.get("min_order_usdt", current.min_order_usdt))
        new_max = float(updates.get("max_order_usdt", current.max_order_usdt))
        if new_min > new_max:
            raise ValueError("min_order_usdt cannot be greater than max_order_usdt.")
        self.db.update_risk_overrides(updates)
        return self.get_config()

    def evaluate(
        self,
        decision: TradeDecision,
        account: AccountSnapshot,
        *,
        now_utc: datetime | None = None,
    ) -> RiskEvaluation:
        """Deterministically evaluate whether a TradeDecision is allowed to execute."""
        cfg = self.get_config()
        symbol = decision.symbol.upper()
        now = now_utc or datetime.now(timezone.utc)
        checks: list[RiskRuleResult] = []

        # HOLD decisions require no exchange execution
        if decision.action == TradeAction.HOLD:
            checks.append(
                RiskRuleResult(rule="action_hold", passed=True, detail="觀望 (HOLD)，不執行下單")
            )
            return RiskEvaluation(
                approved=True,
                effective_action=TradeAction.HOLD,
                adjusted_usdt_amount=0.0,
                reasons=[],
                checks=checks,
            )

        # 0. Read-only key profile hard block for BUY/SELL
        if self.read_only_mode:
            detail = "目前使用唯讀看盤金鑰（Read-Only），嚴格禁止任何下單操作"
            checks.append(
                RiskRuleResult(
                    rule="read_only_profile",
                    passed=False,
                    detail=detail,
                )
            )
            return RiskEvaluation(
                approved=False,
                effective_action=TradeAction.HOLD,
                adjusted_usdt_amount=0.0,
                reasons=[detail],
                checks=checks,
            )

        # 1. Global Kill Switch
        if cfg.kill_switch:
            checks.append(
                RiskRuleResult(
                    rule="kill_switch",
                    passed=False,
                    detail=f"緊急停機開關已啟動：{cfg.kill_switch_reason or '手動停止交易'}",
                )
            )
        else:
            checks.append(RiskRuleResult(rule="kill_switch", passed=True, detail="系統正常運行"))

        # 2. Symbol whitelist
        if symbol not in cfg.watchlist:
            checks.append(
                RiskRuleResult(
                    rule="symbol_whitelist",
                    passed=False,
                    detail=f"{symbol} 不在白名單內（允許：{', '.join(cfg.watchlist)}）",
                )
            )
        else:
            checks.append(
                RiskRuleResult(rule="symbol_whitelist", passed=True, detail=f"{symbol} 在白名單內")
            )

        # 3. Minimum AI confidence threshold
        if decision.confidence < cfg.min_confidence:
            checks.append(
                RiskRuleResult(
                    rule="min_confidence",
                    passed=False,
                    detail=(
                        f"AI 信心分數 {decision.confidence:.2f} 低於門檻 {cfg.min_confidence:.2f}"
                    ),
                )
            )
        else:
            checks.append(
                RiskRuleResult(
                    rule="min_confidence",
                    passed=True,
                    detail=f"AI 信心分數 {decision.confidence:.2f} >= {cfg.min_confidence:.2f}",
                )
            )

        # 4. Daily trade count cap
        today_trades = self.db.count_executed_orders_today(account.trading_mode)
        if today_trades >= cfg.max_daily_trades:
            checks.append(
                RiskRuleResult(
                    rule="daily_trade_limit",
                    passed=False,
                    detail=f"今日已執行 {today_trades} 筆交易，達上限 {cfg.max_daily_trades} 筆",
                )
            )
        else:
            checks.append(
                RiskRuleResult(
                    rule="daily_trade_limit",
                    passed=True,
                    detail=f"今日已執行 {today_trades}/{cfg.max_daily_trades} 筆",
                )
            )

        # 5. Per-symbol cooldown window
        if cfg.cooldown_minutes > 0:
            last_time = self.db.last_executed_order_time(symbol, account.trading_mode)
            if last_time is not None:
                elapsed_min = (now - last_time).total_seconds() / 60.0
                if elapsed_min < cfg.cooldown_minutes:
                    checks.append(
                        RiskRuleResult(
                            rule="symbol_cooldown",
                            passed=False,
                            detail=(
                                f"{symbol} 冷卻中（距離上次下單僅 {elapsed_min:.1f} 分鐘，"
                                f"需間隔 {cfg.cooldown_minutes} 分鐘）"
                            ),
                        )
                    )
                else:
                    checks.append(
                        RiskRuleResult(
                            rule="symbol_cooldown",
                            passed=True,
                            detail=f"{symbol} 已過冷卻期（{elapsed_min:.1f} 分鐘）",
                        )
                    )
            else:
                checks.append(
                    RiskRuleResult(rule="symbol_cooldown", passed=True, detail="無近期下單紀錄")
                )

        adjusted_amount = float(decision.usdt_amount)
        pos = next((p for p in account.positions if p.symbol.upper() == symbol), None)

        if decision.action == TradeAction.BUY:
            # 6. Daily loss circuit breaker (blocks new BUY risk; allows SELL de-risking)
            loss_usdt = max(0.0, -account.daily_pnl_usdt)
            loss_pct = max(0.0, -account.daily_pnl_pct / 100.0)
            if loss_usdt >= cfg.max_daily_loss_usdt or loss_pct >= cfg.max_daily_loss_pct:
                checks.append(
                    RiskRuleResult(
                        rule="daily_loss_circuit_breaker",
                        passed=False,
                        detail=(
                            f"觸發每日虧損熔斷（今日虧損 {loss_usdt:.2f} USDT / "
                            f"{loss_pct * 100:.2f}%，上限 {cfg.max_daily_loss_usdt:.2f} USDT / "
                            f"{cfg.max_daily_loss_pct * 100:.1f}%）"
                        ),
                    )
                )
            else:
                checks.append(
                    RiskRuleResult(
                        rule="daily_loss_circuit_breaker",
                        passed=True,
                        detail=f"今日損益 {account.daily_pnl_usdt:+.2f} USDT（{account.daily_pnl_pct:+.2f}%）正常",
                    )
                )

            # 7. Order size bounds
            if adjusted_amount < cfg.min_order_usdt:
                checks.append(
                    RiskRuleResult(
                        rule="order_size_bounds",
                        passed=False,
                        detail=f"下單金額 {adjusted_amount:.2f} USDT 低於下限 {cfg.min_order_usdt:.2f} USDT",
                    )
                )
            elif adjusted_amount > cfg.max_order_usdt:
                checks.append(
                    RiskRuleResult(
                        rule="order_size_bounds",
                        passed=False,
                        detail=f"下單金額 {adjusted_amount:.2f} USDT 超過單筆上限 {cfg.max_order_usdt:.2f} USDT",
                    )
                )
            else:
                checks.append(
                    RiskRuleResult(
                        rule="order_size_bounds",
                        passed=True,
                        detail=f"單筆金額 {adjusted_amount:.2f} USDT 在允許區間 [{cfg.min_order_usdt}, {cfg.max_order_usdt}]",
                    )
                )

            # 8. Cash reserve buffer
            min_reserve_usdt = account.total_equity_usdt * cfg.min_cash_reserve_pct
            remaining_usdt = account.available_usdt - adjusted_amount
            if adjusted_amount > account.available_usdt:
                checks.append(
                    RiskRuleResult(
                        rule="cash_reserve",
                        passed=False,
                        detail=f"可用 USDT 不足（可用 {account.available_usdt:.2f} < 請求 {adjusted_amount:.2f}）",
                    )
                )
            elif remaining_usdt < min_reserve_usdt:
                checks.append(
                    RiskRuleResult(
                        rule="cash_reserve",
                        passed=False,
                        detail=(
                            f"買入後現金餘額 {remaining_usdt:.2f} USDT 低於安全緩衝 "
                            f"{min_reserve_usdt:.2f} USDT（{cfg.min_cash_reserve_pct * 100:.0f}%）"
                        ),
                    )
                )
            else:
                checks.append(
                    RiskRuleResult(
                        rule="cash_reserve",
                        passed=True,
                        detail=f"買入後現金剩餘 {remaining_usdt:.2f} USDT >= 緩衝 {min_reserve_usdt:.2f} USDT",
                    )
                )

            # 9. Max single-symbol position share
            existing_val = pos.market_value_usdt if pos else 0.0
            projected_val = existing_val + adjusted_amount
            projected_pct = (
                projected_val / account.total_equity_usdt if account.total_equity_usdt > 0 else 1.0
            )
            if projected_pct > cfg.max_position_pct:
                checks.append(
                    RiskRuleResult(
                        rule="max_position_pct",
                        passed=False,
                        detail=(
                            f"買入後 {symbol} 倉位將達 {projected_pct * 100:.1f}%，"
                            f"超過單幣種上限 {cfg.max_position_pct * 100:.0f}%"
                        ),
                    )
                )
            else:
                checks.append(
                    RiskRuleResult(
                        rule="max_position_pct",
                        passed=True,
                        detail=f"買入後 {symbol} 倉位佔比 {projected_pct * 100:.1f}% <= {cfg.max_position_pct * 100:.0f}%",
                    )
                )

        elif decision.action == TradeAction.SELL:
            # 6-SELL. Must hold the asset to sell (SPOT only, no naked short)
            if pos is None or pos.quantity <= 1e-10:
                checks.append(
                    RiskRuleResult(
                        rule="position_exists",
                        passed=False,
                        detail=f"目前無 {symbol} 現貨持倉，無法賣出",
                    )
                )
            else:
                checks.append(
                    RiskRuleResult(
                        rule="position_exists",
                        passed=True,
                        detail=f"持有 {pos.quantity} {pos.base_ccy}（約 {pos.market_value_usdt:.2f} USDT）",
                    )
                )
                if decision.sell_all:
                    adjusted_amount = pos.market_value_usdt
                    checks.append(
                        RiskRuleResult(
                            rule="sell_size",
                            passed=True,
                            detail=f"全數平倉賣出約 {adjusted_amount:.2f} USDT",
                        )
                    )
                else:
                    is_guard_derisk = decision.source == "position_guard"
                    if adjusted_amount < cfg.min_order_usdt:
                        checks.append(
                            RiskRuleResult(
                                rule="sell_size",
                                passed=False,
                                detail=f"賣出金額 {adjusted_amount:.2f} USDT 低於下限 {cfg.min_order_usdt:.2f} USDT",
                            )
                        )
                    elif not is_guard_derisk and adjusted_amount > cfg.max_order_usdt:
                        checks.append(
                            RiskRuleResult(
                                rule="sell_size",
                                passed=False,
                                detail=f"賣出金額 {adjusted_amount:.2f} USDT 超過單筆上限 {cfg.max_order_usdt:.2f} USDT",
                            )
                        )
                    elif adjusted_amount > pos.market_value_usdt * 1.01:
                        checks.append(
                            RiskRuleResult(
                                rule="sell_size",
                                passed=False,
                                detail=(
                                    f"賣出金額 {adjusted_amount:.2f} USDT 超過持倉市值 "
                                    f"{pos.market_value_usdt:.2f} USDT"
                                ),
                            )
                        )
                    else:
                        checks.append(
                            RiskRuleResult(
                                rule="sell_size",
                                passed=True,
                                detail=f"賣出金額 {adjusted_amount:.2f} USDT 符合規則",
                            )
                        )

        failed = [c.detail for c in checks if not c.passed]
        if failed:
            return RiskEvaluation(
                approved=False,
                effective_action=TradeAction.HOLD,
                adjusted_usdt_amount=0.0,
                reasons=failed,
                checks=checks,
            )

        return RiskEvaluation(
            approved=True,
            effective_action=decision.action,
            adjusted_usdt_amount=round(adjusted_amount, 2),
            reasons=[],
            checks=checks,
        )
