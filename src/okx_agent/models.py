"""Core domain models shared across Exchange, Risk, LLM, Web, CLI, and MCP."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


class InstrumentType(str, Enum):
    """Supported instrument types (SPOT active; SWAP reserved for future extension)."""

    SPOT = "SPOT"
    SWAP = "SWAP"


class TradeAction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


class OrderStatus(str, Enum):
    FILLED = "FILLED"
    SUBMITTED = "SUBMITTED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class ApprovalStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    FAILED = "FAILED"


class Candle(BaseModel):
    timestamp_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float


class TickerSnapshot(BaseModel):
    symbol: str
    last: float
    bid: float = 0.0
    ask: float = 0.0
    high_24h: float = 0.0
    low_24h: float = 0.0
    open_24h: float = 0.0
    change_24h_pct: float = 0.0
    vol_24h_usdt: float = 0.0
    timestamp_ms: int = 0


class IndicatorSnapshot(BaseModel):
    bar: str
    candle_count: int
    ema_9: float
    ema_21: float
    ema_50: float
    ema_200: float = 0.0
    dist_ema200_pct: float = 0.0
    rsi_14: float
    macd: float
    macd_signal: float
    macd_hist: float
    bb_upper: float
    bb_middle: float
    bb_lower: float
    bb_position_pct: float
    atr_14: float
    atr_pct: float
    volume_ratio_20: float
    high_lookback: float = 0.0
    low_lookback: float = 0.0
    range_position_pct: float = 50.0
    drawdown_from_high_pct: float = 0.0
    trend_label: str  # BULLISH | BEARISH | SIDEWAYS


class MarketSnapshot(BaseModel):
    symbol: str
    instrument_type: InstrumentType = InstrumentType.SPOT
    ticker: TickerSnapshot
    indicators: IndicatorSnapshot
    swing_indicators: IndicatorSnapshot | None = None
    sparkline: list[float] = Field(default_factory=list)
    fetched_at: str = Field(default_factory=utc_now_iso)


class SpotPosition(BaseModel):
    symbol: str
    base_ccy: str
    quantity: float
    avg_entry_price: float
    mark_price: float
    market_value_usdt: float
    unrealized_pnl_usdt: float
    unrealized_pnl_pct: float


class AccountSnapshot(BaseModel):
    trading_mode: str
    total_equity_usdt: float
    available_usdt: float
    positions: list[SpotPosition] = Field(default_factory=list)
    daily_start_equity_usdt: float = 0.0
    daily_pnl_usdt: float = 0.0
    daily_pnl_pct: float = 0.0
    updated_at: str = Field(default_factory=utc_now_iso)


class TradeDecision(BaseModel):
    """Structured trade proposal produced by Antigravity or external cloud LLM."""

    symbol: str
    action: TradeAction
    usdt_amount: float = Field(default=0.0, ge=0.0)
    sell_all: bool = False
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    reasoning: str = ""
    strategy_tag: str = "中長線波段"
    holding_horizon: str = "數日至數週"
    stop_loss_price: float | None = None
    take_profit_price: float | None = None
    source: str = "antigravity"
    model_name: str = ""


class RiskRuleResult(BaseModel):
    rule: str
    passed: bool
    detail: str


class RiskEvaluation(BaseModel):
    approved: bool
    effective_action: TradeAction
    adjusted_usdt_amount: float = 0.0
    reasons: list[str] = Field(default_factory=list)
    checks: list[RiskRuleResult] = Field(default_factory=list)


class OrderRecord(BaseModel):
    order_id: str
    symbol: str
    side: TradeAction
    status: OrderStatus
    requested_usdt: float = 0.0
    filled_qty: float = 0.0
    filled_price: float = 0.0
    fee_usdt: float = 0.0
    trading_mode: str
    external_order_id: str = ""
    error_message: str = ""
    created_at: str = Field(default_factory=utc_now_iso)


class PendingApproval(BaseModel):
    id: int
    decision_id: int
    symbol: str
    action: TradeAction
    usdt_amount: float
    sell_all: bool = False
    confidence: float
    strategy_tag: str = ""
    holding_horizon: str = ""
    reasoning: str = ""
    stop_loss_price: float | None = None
    take_profit_price: float | None = None
    market_price: float
    source: str
    trading_mode: str
    status: ApprovalStatus = ApprovalStatus.PENDING
    order_id: str | None = None
    resolution_note: str = ""
    created_at: str
    resolved_at: str | None = None


class DecisionCycleResult(BaseModel):
    decision_id: int
    symbol: str
    market_price: float
    decision: TradeDecision
    risk: RiskEvaluation
    order: OrderRecord | None = None
    pending_approval: PendingApproval | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class RiskConfigView(BaseModel):
    kill_switch: bool
    kill_switch_reason: str = ""
    watchlist: list[str]
    max_order_usdt: float
    min_order_usdt: float
    max_position_pct: float
    min_cash_reserve_pct: float
    max_daily_loss_pct: float
    max_daily_loss_usdt: float
    max_daily_trades: int
    cooldown_minutes: int
    min_confidence: float
    require_manual_approval: bool = False
    read_only_mode: bool = False


class RiskConfigPatch(BaseModel):
    max_order_usdt: float | None = Field(default=None, gt=0)
    min_order_usdt: float | None = Field(default=None, gt=0)
    max_position_pct: float | None = Field(default=None, gt=0, le=1.0)
    min_cash_reserve_pct: float | None = Field(default=None, ge=0, le=0.95)
    max_daily_loss_pct: float | None = Field(default=None, gt=0, le=1.0)
    max_daily_loss_usdt: float | None = Field(default=None, gt=0)
    max_daily_trades: int | None = Field(default=None, ge=1, le=500)
    cooldown_minutes: int | None = Field(default=None, ge=0, le=10080)
    min_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    require_manual_approval: bool | None = None


class PositionGuard(BaseModel):
    id: int | None = None
    symbol: str
    trading_mode: str
    enabled: bool = True
    stop_loss_price: float | None = None
    take_profit_price: float | None = None
    take_profit_sell_pct: float = Field(default=0.5, gt=0.0, le=1.0)
    trailing_stop_pct: float | None = Field(default=None, gt=0.0, le=0.5)
    peak_price: float = 0.0
    last_triggered_at: str | None = None
    note: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class PositionGuardUpsert(BaseModel):
    symbol: str
    enabled: bool = True
    stop_loss_price: float | None = Field(default=None, gt=0)
    take_profit_price: float | None = Field(default=None, gt=0)
    take_profit_sell_pct: float = Field(default=0.5, gt=0.0, le=1.0)
    trailing_stop_pct: float | None = Field(default=None, gt=0.0, le=0.5)
    note: str = ""


class DashboardStatus(BaseModel):
    trading_mode: str
    is_simulated: bool
    instrument_type: str
    kill_switch: bool
    kill_switch_reason: str
    scheduler_running: bool
    scheduler_interval_seconds: int
    configured_llm_providers: list[str]
    active_llm_ready: bool
    account: AccountSnapshot
    risk: RiskConfigView
    recent_decisions: list[dict[str, Any]]
    recent_orders: list[dict[str, Any]]
    equity_history: list[dict[str, Any]]
    pending_approvals: list[dict[str, Any]] = Field(default_factory=list)
    active_profile: dict[str, Any] | None = None
    position_guards: list[dict[str, Any]] = Field(default_factory=list)
