"""Unit tests for BTC bull/bear regime, volatility radar, principal-recovery math, touch alerts, and MERL staking."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from okx_agent.calculator import (
    calculate_principal_recovery,
    ceil_8dp,
    classify_btc_regime,
    compute_7d_high_low,
    detect_order_touch,
    evaluate_staking,
    evaluate_volatility_radar,
)
from okx_agent.models import Candle, StakingTrackerRecord, TickerSnapshot


def test_ceil_8dp_rounds_up_to_satoshi() -> None:
    assert ceil_8dp("0.000061280001") == Decimal("0.00006129")
    assert ceil_8dp("0.000061280000") == Decimal("0.00006128")


def test_principal_recovery_seed_example_with_fee() -> None:
    # 4.50 / (73500 * 0.999) = 0.00006128577... -> ceil = 0.00006129
    res = calculate_principal_recovery(
        cost_usdt=4.50,
        original_qty=0.00006786,
        target_price=73500.0,
        fee_rate=0.001,
    )
    assert res.valid is True
    assert res.suggested_sell_qty == pytest.approx(0.00006129, abs=1e-12)
    assert res.free_btc == pytest.approx(0.00000657, abs=1e-12)
    assert res.net_usdt_recovered >= 4.50


def test_principal_recovery_rejects_selling_at_a_loss() -> None:
    # implied entry = 10.0 / 0.00013698 ~= 73,003.36
    below_entry = calculate_principal_recovery(
        cost_usdt=10.00,
        original_qty=0.00013698,
        target_price=72000.0,
        fee_rate=0.001,
    )
    assert below_entry.valid is False
    assert "絕不賣虧" in below_entry.warning

    # Slightly above entry (73010) but below fee-adjusted breakeven (~73,076.43)
    below_breakeven = calculate_principal_recovery(
        cost_usdt=10.00,
        original_qty=0.00013698,
        target_price=73010.0,
        fee_rate=0.001,
    )
    assert below_breakeven.valid is False
    assert "手續費" in below_breakeven.warning


def test_classify_btc_regime_ema200_bear_and_bull() -> None:
    bear = classify_btc_regime(
        current_price=68500.0,
        ema_200_1d=72000.0,
        drawdown_90d_pct=-18.5,
        rsi_4h=42.0,
    )
    assert bear.regime == "BEAR"
    assert "技術性熊市" in bear.label
    assert bear.dist_ema200_pct < 0

    bull = classify_btc_regime(
        current_price=74000.0,
        ema_200_1d=72000.0,
        drawdown_90d_pct=-5.0,
        rsi_4h=56.0,
    )
    assert bull.regime == "BULL"
    assert "多頭牛市" in bull.label
    assert bull.dist_ema200_pct > 0


def test_volatility_radar_calm_and_extremes() -> None:
    calm = evaluate_volatility_radar(
        change_24h_pct=1.8, rsi_4h=48.5, high_7d=71000.0, low_7d=66000.0
    )
    assert calm.level == "CALM"
    assert calm.alert is False
    assert "無須盯盤" in calm.label

    crash = evaluate_volatility_radar(
        change_24h_pct=-8.5, rsi_4h=25.0, high_7d=71000.0, low_7d=61000.0
    )
    assert crash.level == "CRASH_ALERT"
    assert crash.alert is True
    assert len(crash.reasons) == 2

    surge = evaluate_volatility_radar(
        change_24h_pct=8.2, rsi_4h=76.5, high_7d=78000.0, low_7d=68000.0
    )
    assert surge.level == "SURGE_ALERT"
    assert surge.alert is True
    assert len(surge.reasons) == 2


def test_7d_high_low_and_order_touch_detection() -> None:
    candles = [
        Candle(timestamp_ms=1000 + i * 86_400_000, open=67000, high=69000 + i * 500, low=65000 - i * 200, close=68000, volume=100)
        for i in range(10)
    ]
    ticker = TickerSnapshot(symbol="BTC-USDT", last=70500, high_24h=73600, low_24h=66100)
    high_7d, low_7d = compute_7d_high_low(candles, ticker)
    assert high_7d == 73600.0
    assert low_7d == 63200.0

    sell_hit = detect_order_touch(side="SELL", order_price=73500.0, high_7d=high_7d, low_7d=low_7d, is_active=True)
    assert sell_hit.touched is True
    assert "疑似已觸價成交" in sell_hit.message

    sell_miss = detect_order_touch(side="SELL", order_price=77800.0, high_7d=high_7d, low_7d=low_7d, is_active=True)
    assert sell_miss.touched is False

    buy_hit = detect_order_touch(side="BUY", order_price=63500.0, high_7d=high_7d, low_7d=low_7d, is_active=True)
    assert buy_hit.touched is True

    settled_ignored = detect_order_touch(side="SELL", order_price=73500.0, high_7d=high_7d, low_7d=low_7d, is_active=False)
    assert settled_ignored.touched is False


def test_evaluate_merl_staking_valuation_and_countdown() -> None:
    rec = StakingTrackerRecord(
        symbol="MERL-USDT",
        total_qty=26000.0,
        avg_cost=0.0228,
        first_unlock_date="2027-01-19",
        first_unlock_qty=2000.0,
        note="首筆 2,000 顆解鎖",
        updated_at="2026-12-03T00:00:00Z",
    )
    val = evaluate_staking(rec, current_price=0.05, today=date(2026, 12, 3))
    assert val.total_value_usd == pytest.approx(1300.0, abs=0.01)
    assert val.total_cost_usd == pytest.approx(592.80, abs=0.01)
    assert val.unrealized_pnl_usd == pytest.approx(707.20, abs=0.01)
    assert val.first_unlock_value_usd == pytest.approx(100.0, abs=0.01)
    assert val.days_until_unlock == 47
