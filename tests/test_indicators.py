"""Unit tests for pure-Python technical indicators."""

from __future__ import annotations

import pytest

from okx_agent.market.indicators import compute_indicators
from okx_agent.models import Candle


def _make_candles(prices: list[float], base_vol: float = 100.0) -> list[Candle]:
    candles: list[Candle] = []
    for idx, close in enumerate(prices):
        candles.append(
            Candle(
                timestamp_ms=1_700_000_000_000 + idx * 3_600_000,
                open=close * 0.998,
                high=close * 1.005,
                low=close * 0.995,
                close=close,
                volume=base_vol * (1.5 if idx == len(prices) - 1 else 1.0),
            )
        )
    return candles


def test_uptrend_indicators_bullish() -> None:
    prices = [100.0 + i * 1.2 for i in range(220)]
    snap = compute_indicators(_make_candles(prices), bar="1D")
    assert snap.trend_label == "BULLISH"
    assert snap.ema_9 > snap.ema_21 > snap.ema_50 > snap.ema_200
    assert snap.dist_ema200_pct > 0
    assert snap.drawdown_from_high_pct > -2.0
    assert snap.rsi_14 > 70.0
    assert snap.macd > 0
    assert snap.bb_position_pct > 75.0
    assert snap.atr_14 > 0
    assert snap.volume_ratio_20 > 1.3


def test_downtrend_indicators_bearish() -> None:
    prices = [300.0 - i * 1.0 for i in range(220)]
    snap = compute_indicators(_make_candles(prices), bar="1D")
    assert snap.trend_label == "BEARISH"
    assert snap.ema_9 < snap.ema_21 < snap.ema_50 < snap.ema_200
    assert snap.dist_ema200_pct < 0
    assert snap.drawdown_from_high_pct < -20.0
    assert snap.rsi_14 < 30.0
    assert snap.macd < 0


def test_flat_candles_neutral() -> None:
    prices = [100.0 for _ in range(60)]
    snap = compute_indicators(_make_candles(prices), bar="1H")
    assert snap.trend_label == "SIDEWAYS"
    assert snap.rsi_14 == 50.0
    assert snap.bb_position_pct == 50.0


def test_unsorted_candles_are_ordered_chronologically() -> None:
    prices = [100.0 + i for i in range(60)]
    candles = list(reversed(_make_candles(prices)))
    snap = compute_indicators(candles, bar="1H")
    assert snap.trend_label == "BULLISH"


def test_empty_candles_raises() -> None:
    with pytest.raises(ValueError):
        compute_indicators([], bar="1H")
