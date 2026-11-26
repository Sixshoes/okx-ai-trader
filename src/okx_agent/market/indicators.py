"""Pure-Python deterministic technical indicator computation (including medium/long-term EMA200 & drawdown)."""

from __future__ import annotations

import math
from typing import Any

from okx_agent.models import Candle, IndicatorSnapshot


def compute_ema_series(values: list[float], period: int) -> list[float]:
    """Compute Exponential Moving Average series."""
    if not values:
        return []
    if period <= 1:
        return list(values)
    k = 2.0 / (period + 1)
    if len(values) < period:
        ema = values[0]
        series = [ema]
        for val in values[1:]:
            ema = val * k + ema * (1.0 - k)
            series.append(ema)
        return series

    sma = sum(values[:period]) / period
    series = [sma] * period
    ema = sma
    for val in values[period:]:
        ema = val * k + ema * (1.0 - k)
        series.append(ema)
    return series


def compute_rsi(closes: list[float], period: int = 14) -> float:
    """Compute Wilder's RSI(14). Returns 50.0 when insufficient bars exist."""
    if len(closes) < period + 1:
        return 50.0
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in deltas]
    losses = [max(-d, 0.0) for d in deltas]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def compute_macd(
    closes: list[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[float, float, float]:
    """Compute MACD line, signal line, and histogram."""
    if len(closes) < slow:
        return 0.0, 0.0, 0.0
    ema_fast = compute_ema_series(closes, fast)
    ema_slow = compute_ema_series(closes, slow)
    macd_series = [f - s for f, s in zip(ema_fast, ema_slow)]
    signal_series = compute_ema_series(macd_series, signal)
    macd_val = macd_series[-1]
    sig_val = signal_series[-1]
    return macd_val, sig_val, macd_val - sig_val


def compute_bollinger(
    closes: list[float], period: int = 20, num_std: float = 2.0
) -> tuple[float, float, float, float]:
    """Compute Bollinger Bands (upper, middle, lower) and %B position."""
    window = closes[-period:] if len(closes) >= period else closes
    if not window:
        return 0.0, 0.0, 0.0, 50.0
    mid = sum(window) / len(window)
    variance = sum((x - mid) ** 2 for x in window) / len(window)
    std = math.sqrt(variance)
    upper = mid + num_std * std
    lower = mid - num_std * std
    last = closes[-1]
    band_width = upper - lower
    pos_pct = ((last - lower) / band_width * 100.0) if band_width > 1e-12 else 50.0
    return upper, mid, lower, pos_pct


def compute_bollinger_series(
    closes: list[float], period: int = 20, num_std: float = 2.0
) -> tuple[list[float], list[float], list[float]]:
    """Compute aligned Bollinger Band series (upper, middle, lower) across all bars."""
    if not closes:
        return [], [], []
    uppers: list[float] = []
    middles: list[float] = []
    lowers: list[float] = []
    for idx in range(len(closes)):
        start = max(0, idx - period + 1)
        window = closes[start : idx + 1]
        mid = sum(window) / len(window)
        variance = sum((x - mid) ** 2 for x in window) / len(window)
        std = math.sqrt(variance)
        uppers.append(mid + num_std * std)
        middles.append(mid)
        lowers.append(mid - num_std * std)
    return uppers, middles, lowers


def build_chart_series(candles: list[Candle]) -> dict[str, Any]:
    """Build chronological OHLCV + EMA20/50/200 + Bollinger series for the K-line chart drawer."""
    if not candles:
        return {
            "candles": [],
            "ema_20": [],
            "ema_50": [],
            "ema_200": [],
            "bb_upper": [],
            "bb_middle": [],
            "bb_lower": [],
        }
    ordered = sorted(candles, key=lambda c: c.timestamp_ms)
    closes = [c.close for c in ordered]
    ema_20 = compute_ema_series(closes, 20)
    ema_50 = compute_ema_series(closes, 50)
    ema_200 = compute_ema_series(closes, 200)
    bb_upper, bb_middle, bb_lower = compute_bollinger_series(closes, 20, 2.0)

    return {
        "candles": [
            {
                "t": c.timestamp_ms,
                "o": round(c.open, 6),
                "h": round(c.high, 6),
                "l": round(c.low, 6),
                "c": round(c.close, 6),
                "v": round(c.volume, 6),
            }
            for c in ordered
        ],
        "ema_20": [round(v, 6) for v in ema_20],
        "ema_50": [round(v, 6) for v in ema_50],
        "ema_200": [round(v, 6) for v in ema_200],
        "bb_upper": [round(v, 6) for v in bb_upper],
        "bb_middle": [round(v, 6) for v in bb_middle],
        "bb_lower": [round(v, 6) for v in bb_lower],
    }


def compute_atr(candles: list[Candle], period: int = 14) -> float:
    """Compute Average True Range (Wilder smoothing)."""
    if len(candles) < 2:
        return 0.0
    trs: list[float] = []
    for i in range(1, len(candles)):
        cur = candles[i]
        prev_close = candles[i - 1].close
        tr = max(
            cur.high - cur.low,
            abs(cur.high - prev_close),
            abs(cur.low - prev_close),
        )
        trs.append(tr)
    if len(trs) < period:
        return sum(trs) / len(trs)
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


def compute_indicators(candles: list[Candle], bar: str) -> IndicatorSnapshot:
    """Compute full medium-to-long-term technical indicator snapshot from chronological candles."""
    if not candles:
        raise ValueError("Cannot compute indicators from empty candle list.")

    ordered = sorted(candles, key=lambda c: c.timestamp_ms)
    closes = [c.close for c in ordered]
    volumes = [c.volume for c in ordered]
    last_close = closes[-1]

    ema_9 = compute_ema_series(closes, 9)[-1]
    ema_21 = compute_ema_series(closes, 21)[-1]
    ema_50 = compute_ema_series(closes, 50)[-1]
    ema_200 = compute_ema_series(closes, 200)[-1]
    dist_ema200_pct = ((last_close - ema_200) / ema_200 * 100.0) if ema_200 > 1e-12 else 0.0

    rsi_14 = compute_rsi(closes, 14)
    macd, macd_signal, macd_hist = compute_macd(closes)
    bb_upper, bb_middle, bb_lower, bb_pos = compute_bollinger(closes, 20, 2.0)
    atr_14 = compute_atr(ordered, 14)
    atr_pct = (atr_14 / last_close * 100.0) if last_close > 0 else 0.0

    # Lookback structural range (up to 90 bars, i.e., ~90 days on 1D or ~15 days on 4H)
    lookback = ordered[-90:] if len(ordered) >= 90 else ordered
    high_lb = max(c.high for c in lookback)
    low_lb = min(c.low for c in lookback)
    span = high_lb - low_lb
    range_pos_pct = ((last_close - low_lb) / span * 100.0) if span > 1e-12 else 50.0
    drawdown_pct = ((last_close - high_lb) / high_lb * 100.0) if high_lb > 1e-12 else 0.0

    vol_window = volumes[-20:] if len(volumes) >= 20 else volumes
    avg_vol = sum(vol_window) / len(vol_window) if vol_window else 0.0
    vol_ratio = (volumes[-1] / avg_vol) if avg_vol > 1e-12 else 1.0

    # Trend classification: use EMA alignment (and EMA200 confirmation when >= 200 bars)
    if ema_9 > ema_21 > ema_50 and (len(closes) < 200 or last_close >= ema_200):
        trend_label = "BULLISH"
    elif ema_9 < ema_21 < ema_50 and (len(closes) < 200 or last_close <= ema_200):
        trend_label = "BEARISH"
    else:
        trend_label = "SIDEWAYS"

    return IndicatorSnapshot(
        bar=bar,
        candle_count=len(ordered),
        ema_9=round(ema_9, 6),
        ema_21=round(ema_21, 6),
        ema_50=round(ema_50, 6),
        ema_200=round(ema_200, 6),
        dist_ema200_pct=round(dist_ema200_pct, 2),
        rsi_14=round(rsi_14, 2),
        macd=round(macd, 6),
        macd_signal=round(macd_signal, 6),
        macd_hist=round(macd_hist, 6),
        bb_upper=round(bb_upper, 6),
        bb_middle=round(bb_middle, 6),
        bb_lower=round(bb_lower, 6),
        bb_position_pct=round(bb_pos, 2),
        atr_14=round(atr_14, 6),
        atr_pct=round(atr_pct, 3),
        volume_ratio_20=round(vol_ratio, 2),
        high_lookback=round(high_lb, 6),
        low_lookback=round(low_lb, 6),
        range_position_pct=round(range_pos_pct, 2),
        drawdown_from_high_pct=round(drawdown_pct, 2),
        trend_label=trend_label,
    )
