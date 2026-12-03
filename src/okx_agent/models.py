"""Core domain models for public market telemetry, dual-person ledger, and calculator."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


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


class RegimeAssessment(BaseModel):
    regime: Literal["BEAR", "BULL"]
    label: str
    strategy_hint: str
    current_price: float
    ema_200: float
    dist_ema200_pct: float
    drawdown_90d_pct: float
    rsi_4h: float


class VolatilityRadar(BaseModel):
    level: Literal["CALM", "CRASH_ALERT", "SURGE_ALERT"]
    alert: bool
    label: str
    reasons: list[str] = Field(default_factory=list)
    change_24h_pct: float
    rsi_4h: float
    high_7d: float
    low_7d: float


class PrincipalRecoveryResult(BaseModel):
    valid: bool
    warning: str = ""
    cost_usdt: float
    original_qty: float
    target_price: float
    fee_rate: float
    implied_entry_price: float
    breakeven_price: float
    suggested_sell_qty: float
    free_btc: float
    net_usdt_recovered: float
    keep_pct: float


class OrderTouchStatus(BaseModel):
    touched: bool
    message: str = ""


class LimitOrderRecord(BaseModel):
    id: int
    account_id: str
    symbol: str = "BTC-USDT"
    side: Literal["BUY", "SELL"] = "SELL"
    order_price: float
    current_qty: float
    cost_usdt: float
    note: str = ""
    is_active: bool = True
    created_at: str
    updated_at: str


class PortfolioSummary(BaseModel):
    account_id: str
    display_name: str
    total_btc: float
    cash_usdt: float
    frozen_btc: float
    permanent_btc: float
    updated_at: str


class StakingTrackerRecord(BaseModel):
    symbol: str = "MERL-USDT"
    total_qty: float
    avg_cost: float
    first_unlock_date: str
    first_unlock_qty: float
    note: str = ""
    updated_at: str


class StakingValuation(BaseModel):
    symbol: str = "MERL-USDT"
    total_qty: float
    avg_cost: float
    current_price: float
    total_value_usd: float
    total_cost_usd: float
    unrealized_pnl_usd: float
    unrealized_pnl_pct: float
    first_unlock_date: str
    first_unlock_qty: float
    first_unlock_value_usd: float
    days_until_unlock: int
    note: str = ""
