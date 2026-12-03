"""Unit tests for the SQLite dual-person ledger, seed data, and order settlement."""

from __future__ import annotations

from pathlib import Path

import pytest

from okx_agent.calculator import calculate_principal_recovery
from okx_agent.db import Database


def test_seed_data_initialized_on_empty_db(tmp_path: Path) -> None:
    db_file = tmp_path / "ledger.db"
    db = Database(db_file)

    portfolios = {p.account_id: p for p in db.list_portfolios()}
    assert set(portfolios.keys()) == {"mine", "gf"}

    mine = portfolios["mine"]
    assert mine.total_btc == pytest.approx(0.00196203, abs=1e-12)
    assert mine.cash_usdt == pytest.approx(4.06, abs=1e-6)
    mine_orders = db.list_limit_orders("mine")
    assert len(mine_orders) == 5
    expected_mine_frozen = round(sum(o.current_qty for o in mine_orders), 8)
    assert mine.frozen_btc == pytest.approx(expected_mine_frozen, abs=1e-12)
    assert mine.permanent_btc == pytest.approx(round(0.00196203 - expected_mine_frozen, 8), abs=1e-12)

    gf = portfolios["gf"]
    assert gf.total_btc == pytest.approx(0.00114056, abs=1e-12)
    assert gf.cash_usdt == pytest.approx(2.28, abs=1e-6)
    gf_orders = db.list_limit_orders("gf")
    assert len(gf_orders) == 5
    expected_gf_frozen = round(sum(o.current_qty for o in gf_orders), 8)
    assert gf.frozen_btc == pytest.approx(expected_gf_frozen, abs=1e-12)
    assert gf.permanent_btc == pytest.approx(round(0.00114056 - expected_gf_frozen, 8), abs=1e-12)

    # All 10 seeded sell orders should satisfy valid principal recovery
    for order in mine_orders + gf_orders:
        rec = calculate_principal_recovery(
            cost_usdt=order.cost_usdt,
            original_qty=order.current_qty,
            target_price=order.order_price,
            fee_rate=0.001,
        )
        assert rec.valid is True
        assert rec.free_btc > 0

    merl = db.get_staking("MERL-USDT")
    assert merl.total_qty == 26000.0
    assert merl.avg_cost == pytest.approx(0.0228, abs=1e-8)
    assert merl.first_unlock_date == "2027-01-19"
    assert merl.first_unlock_qty == 2000.0

    # Re-opening existing DB does not duplicate seed rows
    db2 = Database(db_file)
    assert len(db2.list_limit_orders()) == 10


def test_crud_and_settle_order_updates_frozen_and_balance(tmp_path: Path) -> None:
    db = Database(tmp_path / "ledger.db")
    before_mine = db.get_portfolio("mine")
    assert before_mine is not None

    created = db.create_limit_order(
        account_id="mine",
        side="SELL",
        order_price=95000.0,
        current_qty=0.00010000,
        cost_usdt=7.00,
        note="新增測試單",
    )
    after_create = db.get_portfolio("mine")
    assert after_create is not None
    assert after_create.frozen_btc == pytest.approx(before_mine.frozen_btc + 0.00010000, abs=1e-12)
    assert after_create.permanent_btc == pytest.approx(before_mine.permanent_btc - 0.00010000, abs=1e-12)

    settled_order, after_settle = db.settle_limit_order(
        created.id, apply_to_balance=True, fee_rate=0.001
    )
    assert settled_order.is_active is False
    assert after_settle.frozen_btc == pytest.approx(before_mine.frozen_btc, abs=1e-12)
    assert after_settle.total_btc == pytest.approx(before_mine.total_btc - 0.00010000, abs=1e-12)
    expected_proceeds = 0.00010000 * 95000.0 * 0.999
    assert after_settle.cash_usdt == pytest.approx(before_mine.cash_usdt + expected_proceeds, abs=0.02)

    assert db.delete_limit_order(created.id) is True
    assert db.get_limit_order(created.id) is None
