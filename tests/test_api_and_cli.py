"""Integration tests for zero-key FastAPI routes, CLI commands, and static zero-private-API audit."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from okx_agent.cli import build_parser, format_status_report
from okx_agent.config import Settings
from okx_agent.db import Database
from okx_agent.exchange.base import PublicExchangeAdapter
from okx_agent.models import Candle, TickerSnapshot
from okx_agent.runtime import AppRuntime
from okx_agent.web.app import create_app


class FakePublicClient(PublicExchangeAdapter):
    async def get_ticker(self, symbol: str) -> TickerSnapshot:
        sym = symbol.upper()
        if sym == "MERL-USDT":
            return TickerSnapshot(symbol=sym, last=0.0412, change_24h_pct=2.5, high_24h=0.043, low_24h=0.039)
        return TickerSnapshot(
            symbol="BTC-USDT",
            last=69500.0,
            high_24h=73600.0,  # Triggers 7D touch on 72,800 (gf) and 73,500 (mine)
            low_24h=66800.0,
            open_24h=68500.0,
            change_24h_pct=1.46,
        )

    async def get_candles(self, symbol: str, bar: str = "1D", limit: int = 240) -> list[Candle]:
        sym = symbol.upper()
        if sym == "MERL-USDT":
            return [
                Candle(
                    timestamp_ms=1_700_000_000_000 + i * 86_400_000,
                    open=0.04,
                    high=0.045,
                    low=0.038,
                    close=0.041 + i * 0.0001,
                    volume=10000.0,
                )
                for i in range(min(limit, 60))
            ]
        if bar == "4H":
            count = min(limit, 180)
            return [
                Candle(
                    timestamp_ms=1_700_000_000_000 + i * 14_400_000,
                    open=69500.0,
                    high=69900.0,
                    low=69100.0,
                    close=69500.0 + (200.0 if i % 2 == 0 else -200.0),
                    volume=250.0,
                )
                for i in range(count)
            ]
        # Downtrend -> EMA200 > 69500 -> BEAR regime
        count = min(limit, 220)
        return [
            Candle(
                timestamp_ms=1_700_000_000_000 + i * 86_400_000,
                open=90000.0 - i * 90.0,
                high=90500.0 - i * 90.0,
                low=89500.0 - i * 90.0,
                close=90000.0 - i * 90.0,
                volume=500.0,
            )
            for i in range(count)
        ]


def _make_runtime(tmp_path: Path) -> AppRuntime:
    cfg = Settings(_env_file=None, db_path=str(tmp_path / "test.db"))
    return AppRuntime(settings=cfg, db=Database(cfg.resolved_db_path), client=FakePublicClient())


def test_zero_key_dashboard_and_crud_routes(tmp_path: Path) -> None:
    rt = _make_runtime(tmp_path)
    app = create_app(runtime=rt)
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        health = client.get("/api/health").json()
        assert health == {"status": "ok", "mode": "zero-key-public"}

        dash = client.get("/api/dashboard").json()
        assert dash["btc"]["regime"]["regime"] == "BEAR"
        assert dash["btc"]["radar"]["level"] == "CALM"
        assert len(dash["accounts"]) == 2
        assert dash["accounts"][0]["touched_order_count"] >= 1
        assert dash["merl"]["staking"]["total_qty"] == 26000.0

        candles = client.get("/api/markets/BTC-USDT/candles?bar=1D&limit=120").json()
        assert candles["symbol"] == "BTC-USDT"
        assert len(candles["limit_orders"]) == 10

        calc = client.post(
            "/api/calc",
            json={"cost_usdt": 4.5, "original_qty": 0.00006786, "target_price": 73500.0},
        ).json()
        assert calc["valid"] is True
        assert calc["suggested_sell_qty"] == 0.00006129

        patched = client.patch(
            "/api/portfolios/mine", json={"total_btc": 0.00200000, "cash_usdt": 10.0}
        ).json()
        assert patched["portfolio"]["total_btc"] == 0.002

        created = client.post(
            "/api/orders",
            json={
                "account_id": "gf",
                "side": "BUY",
                "order_price": 62000.0,
                "current_qty": 0.00010000,
                "cost_usdt": 6.20,
                "note": "低吸測試",
            },
        ).json()
        oid = created["order"]["id"]
        assert client.post(f"/api/orders/{oid}/settle", json={"apply_to_balance": False}).status_code == 200
        assert client.delete(f"/api/orders/{oid}").status_code == 200

        staking = client.patch(
            "/api/staking",
            json={"first_unlock_date": "2027-02-01", "first_unlock_qty": 2500},
        ).json()
        assert staking["staking"]["first_unlock_date"] == "2027-02-01"


async def test_cli_status_report_and_parser(tmp_path: Path) -> None:
    parser = build_parser()
    args = parser.parse_args(["calc", "--cost", "4.5", "--qty", "0.00006786", "--target", "73500"])
    assert args.command == "calc"

    rt = _make_runtime(tmp_path)
    snapshot = await rt.build_dashboard_snapshot()
    report = format_status_report(snapshot)
    assert "【一、牛熊趨勢 ＆ 暴跌暴漲雷達】" in report
    assert "【二、雙人倉位與掛單算單表】" in report
    assert "【三、MERL 質押一行巡檢】" in report
    assert "區間內疑似已觸價成交" in report


def test_static_audit_zero_private_api_or_secret_deps() -> None:
    src_root = Path(__file__).resolve().parent.parent / "src" / "okx_agent"
    forbidden = (
        "/api/v5/account",
        "/api/v5/trade",
        "_sign_headers",
        "OK-ACCESS-",
        "place_spot_market_order",
        "import keyring",
        "import cryptography",
    )
    for py_file in src_root.rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in content, f"Forbidden private/secret token '{token}' found in {py_file}"
