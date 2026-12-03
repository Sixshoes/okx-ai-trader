"""Deterministic calculators: BTC bull/bear regime, volatility radar, principal-recovery & MERL staking."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP

from okx_agent.models import (
    Candle,
    OrderTouchStatus,
    PrincipalRecoveryResult,
    RegimeAssessment,
    StakingTrackerRecord,
    StakingValuation,
    TickerSnapshot,
    VolatilityRadar,
)

SATOSHI = Decimal("0.00000001")


def ceil_8dp(value: Decimal | float | int | str) -> Decimal:
    """Round up (ceiling) to 8 decimal places (1 Satoshi precision)."""
    d = value if isinstance(value, Decimal) else Decimal(str(value))
    return d.quantize(SATOSHI, rounding=ROUND_CEILING)


def calculate_principal_recovery(
    *,
    cost_usdt: float,
    original_qty: float,
    target_price: float,
    fee_rate: float = 0.001,
    entry_price: float | None = None,
) -> PrincipalRecoveryResult:
    """Compute minimum BTC to sell to recover principal after fees, enforcing zero-loss principle."""
    if cost_usdt <= 0:
        raise ValueError("投入本金 cost_usdt 必須大於 0。")
    if original_qty <= 0:
        raise ValueError("原買入顆數 original_qty 必須大於 0。")
    if target_price <= 0:
        raise ValueError("目標止盈價 target_price 必須大於 0。")
    if fee_rate < 0 or fee_rate >= 1:
        raise ValueError("手續費率 fee_rate 必須介於 0 與 1 之間。")

    d_cost = Decimal(str(cost_usdt))
    d_orig = Decimal(str(original_qty)).quantize(SATOSHI, rounding=ROUND_HALF_UP)
    d_target = Decimal(str(target_price))
    d_fee = Decimal(str(fee_rate))

    implied_entry = d_cost / d_orig
    breakeven = implied_entry / (Decimal("1") - d_fee)
    floor_entry = (
        Decimal(str(entry_price))
        if entry_price is not None and entry_price > 0
        else implied_entry
    )

    if d_target < floor_entry:
        return PrincipalRecoveryResult(
            valid=False,
            warning="目標止盈價低於買入均價，違反「現貨絕不賣虧」原則！",
            cost_usdt=round(float(d_cost), 4),
            original_qty=float(d_orig),
            target_price=float(d_target),
            fee_rate=float(d_fee),
            implied_entry_price=round(float(implied_entry), 2),
            breakeven_price=round(float(breakeven), 2),
            suggested_sell_qty=0.0,
            free_btc=0.0,
            net_usdt_recovered=0.0,
            keep_pct=0.0,
        )

    raw_sell = d_cost / (d_target * (Decimal("1") - d_fee))
    suggested = ceil_8dp(raw_sell)

    if suggested > d_orig:
        return PrincipalRecoveryResult(
            valid=False,
            warning="扣除手續費後無法回本，目標止盈價需高於含費保本價。",
            cost_usdt=round(float(d_cost), 4),
            original_qty=float(d_orig),
            target_price=float(d_target),
            fee_rate=float(d_fee),
            implied_entry_price=round(float(implied_entry), 2),
            breakeven_price=round(float(breakeven), 2),
            suggested_sell_qty=float(suggested),
            free_btc=0.0,
            net_usdt_recovered=0.0,
            keep_pct=0.0,
        )

    free_btc = (d_orig - suggested).quantize(SATOSHI)
    net_usdt = suggested * d_target * (Decimal("1") - d_fee)
    keep_pct = (free_btc / d_orig) * Decimal("100") if d_orig > 0 else Decimal("0")

    return PrincipalRecoveryResult(
        valid=True,
        warning="",
        cost_usdt=round(float(d_cost), 4),
        original_qty=float(d_orig),
        target_price=float(d_target),
        fee_rate=float(d_fee),
        implied_entry_price=round(float(implied_entry), 2),
        breakeven_price=round(float(breakeven), 2),
        suggested_sell_qty=float(suggested),
        free_btc=float(free_btc),
        net_usdt_recovered=round(float(net_usdt), 4),
        keep_pct=round(float(keep_pct), 2),
    )


def classify_btc_regime(
    *,
    current_price: float,
    ema_200_1d: float,
    drawdown_90d_pct: float,
    rsi_4h: float,
) -> RegimeAssessment:
    """Step 1: Determine Bull vs Bear macro stance based on 1D EMA200."""
    dist_pct = (
        round(((current_price - ema_200_1d) / ema_200_1d) * 100.0, 2)
        if ema_200_1d > 1e-12
        else 0.0
    )
    if current_price < ema_200_1d:
        return RegimeAssessment(
            regime="BEAR",
            label="技術性熊市（執行：買多賣少／回本留幣）",
            strategy_hint="買多賣少／回本留幣",
            current_price=round(current_price, 2),
            ema_200=round(ema_200_1d, 2),
            dist_ema200_pct=dist_pct,
            drawdown_90d_pct=round(drawdown_90d_pct, 2),
            rsi_4h=round(rsi_4h, 2),
        )
    return RegimeAssessment(
        regime="BULL",
        label="多頭牛市（執行：買少賣多）",
        strategy_hint="買少賣多",
        current_price=round(current_price, 2),
        ema_200=round(ema_200_1d, 2),
        dist_ema200_pct=dist_pct,
        drawdown_90d_pct=round(drawdown_90d_pct, 2),
        rsi_4h=round(rsi_4h, 2),
    )


def compute_7d_high_low(
    candles_1d: list[Candle], ticker: TickerSnapshot | None = None
) -> tuple[float, float]:
    """Compute recent 7-day high & low from 1D candles (plus live ticker bounds)."""
    if not candles_1d:
        if ticker is None:
            return 0.0, 0.0
        high = max(v for v in (ticker.high_24h, ticker.last) if v > 0) if (ticker.high_24h > 0 or ticker.last > 0) else 0.0
        low_candidates = [v for v in (ticker.low_24h, ticker.last) if v > 0]
        low = min(low_candidates) if low_candidates else 0.0
        return round(high, 2), round(low, 2)

    ordered = sorted(candles_1d, key=lambda c: c.timestamp_ms)
    window = ordered[-7:] if len(ordered) >= 7 else ordered
    highs = [c.high for c in window if c.high > 0]
    lows = [c.low for c in window if c.low > 0]
    if ticker is not None:
        for val in (ticker.high_24h, ticker.last):
            if val > 0:
                highs.append(val)
        for val in (ticker.low_24h, ticker.last):
            if val > 0:
                lows.append(val)
    high_7d = max(highs) if highs else 0.0
    low_7d = min(lows) if lows else 0.0
    return round(high_7d, 2), round(low_7d, 2)


def evaluate_volatility_radar(
    *,
    change_24h_pct: float,
    rsi_4h: float,
    high_7d: float,
    low_7d: float,
) -> VolatilityRadar:
    """Detect extreme crash/surge events only (±8% daily move or 4H RSI <= 28 / >= 75)."""
    crash_reasons: list[str] = []
    surge_reasons: list[str] = []

    if change_24h_pct <= -8.0:
        crash_reasons.append(f"24h 暴跌達 {change_24h_pct:+.2f}%")
    if rsi_4h <= 28.0:
        crash_reasons.append(f"4H RSI 超賣 ({rsi_4h:.1f} <= 28)")

    if change_24h_pct >= 8.0:
        surge_reasons.append(f"24h 暴漲達 {change_24h_pct:+.2f}%")
    if rsi_4h >= 75.0:
        surge_reasons.append(f"4H RSI 過熱 ({rsi_4h:.1f} >= 75)")

    if crash_reasons:
        return VolatilityRadar(
            level="CRASH_ALERT",
            alert=True,
            label="暴跌超賣警示（可留意分批低吸）",
            reasons=crash_reasons,
            change_24h_pct=round(change_24h_pct, 2),
            rsi_4h=round(rsi_4h, 2),
            high_7d=round(high_7d, 2),
            low_7d=round(low_7d, 2),
        )

    if surge_reasons:
        return VolatilityRadar(
            level="SURGE_ALERT",
            alert=True,
            label="暴漲過熱警示（留意掛單止盈）",
            reasons=surge_reasons,
            change_24h_pct=round(change_24h_pct, 2),
            rsi_4h=round(rsi_4h, 2),
            high_7d=round(high_7d, 2),
            low_7d=round(low_7d, 2),
        )

    return VolatilityRadar(
        level="CALM",
        alert=False,
        label="盤面平穩，無須盯盤",
        reasons=[],
        change_24h_pct=round(change_24h_pct, 2),
        rsi_4h=round(rsi_4h, 2),
        high_7d=round(high_7d, 2),
        low_7d=round(low_7d, 2),
    )


def detect_order_touch(
    *,
    side: str,
    order_price: float,
    high_7d: float,
    low_7d: float,
    is_active: bool = True,
) -> OrderTouchStatus:
    """Check whether 7-day price range has touched an active limit order."""
    if not is_active or order_price <= 0:
        return OrderTouchStatus(touched=False, message="")

    normalized_side = side.upper()
    if normalized_side == "SELL" and high_7d >= order_price:
        return OrderTouchStatus(
            touched=True,
            message="⚡ 區間內疑似已觸價成交，請開 OKX 確認！",
        )
    if normalized_side == "BUY" and low_7d > 0 and low_7d <= order_price:
        return OrderTouchStatus(
            touched=True,
            message="⚡ 區間內疑似已觸價成交，請開 OKX 確認！",
        )
    return OrderTouchStatus(touched=False, message="")


def evaluate_staking(
    record: StakingTrackerRecord,
    current_price: float,
    *,
    today: date | None = None,
) -> StakingValuation:
    """Compute live USD valuation and unlock countdown for MERL staking."""
    ref_today = today or date.today()
    unlock_dt = date.fromisoformat(record.first_unlock_date)
    days_until = (unlock_dt - ref_today).days

    total_value = record.total_qty * current_price
    total_cost = record.total_qty * record.avg_cost
    pnl_usd = total_value - total_cost
    pnl_pct = ((pnl_usd / total_cost) * 100.0) if total_cost > 1e-12 else 0.0
    first_unlock_val = record.first_unlock_qty * current_price

    return StakingValuation(
        symbol=record.symbol,
        total_qty=round(record.total_qty, 4),
        avg_cost=round(record.avg_cost, 6),
        current_price=round(current_price, 6),
        total_value_usd=round(total_value, 2),
        total_cost_usd=round(total_cost, 2),
        unrealized_pnl_usd=round(pnl_usd, 2),
        unrealized_pnl_pct=round(pnl_pct, 2),
        first_unlock_date=record.first_unlock_date,
        first_unlock_qty=round(record.first_unlock_qty, 4),
        first_unlock_value_usd=round(first_unlock_val, 2),
        days_until_unlock=days_until,
        note=record.note,
    )
