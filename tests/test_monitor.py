from __future__ import annotations

from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from ashare_hunter.config import load_config
from ashare_hunter.data.mock_provider import MockMarketDataProvider
from ashare_hunter.engine.scanner import TechLeaderScanner
from ashare_hunter.models import BoardType, MinuteBar, SessionType, StockQuote
from ashare_hunter.monitor.copilot import (
    CHINA_TZ,
    IntradayMonitorService,
    _evaluate_watch_stock,
    build_watch_items_from_report,
    detect_market_phase,
)
from ashare_hunter.monitor.models import WatchItem
from ashare_hunter.storage.cache_db import HunterDatabase
from ashare_hunter.web.app import create_app


def test_detect_market_phase_all_windows() -> None:
    # Monday 2026-12-07
    assert detect_market_phase(datetime(2026, 12, 7, 9, 20, tzinfo=CHINA_TZ))[:2] == ("集合竞价", True)
    assert detect_market_phase(datetime(2026, 12, 7, 9, 45, tzinfo=CHINA_TZ))[:2] == ("早盘30分", True)
    assert detect_market_phase(datetime(2026, 12, 7, 10, 30, tzinfo=CHINA_TZ))[:2] == ("上午主攻", True)
    assert detect_market_phase(datetime(2026, 12, 7, 12, 0, tzinfo=CHINA_TZ))[:2] == ("午间休盘", False)
    assert detect_market_phase(datetime(2026, 12, 7, 13, 30, tzinfo=CHINA_TZ))[:2] == ("午后实操", True)
    assert detect_market_phase(datetime(2026, 12, 7, 14, 45, tzinfo=CHINA_TZ))[:2] == ("尾盘风控", True)
    assert detect_market_phase(datetime(2026, 12, 7, 16, 0, tzinfo=CHINA_TZ))[:2] == ("休市复盘", False)
    # Saturday 2026-12-05
    assert detect_market_phase(datetime(2026, 12, 5, 10, 0, tzinfo=CHINA_TZ))[:2] == ("休市复盘", False)


def test_build_watch_items_preserves_anchors_and_holdings(tmp_path: Path) -> None:
    db = HunterDatabase(tmp_path / "m.db")
    cfg = load_config(overrides={"app": {"db_path": str(tmp_path / "m.db")}})
    scanner = TechLeaderScanner(cfg, MockMarketDataProvider(), db=db)
    report = scanner.run_scan(SessionType.CLOSE, save_to_db=True)

    items = build_watch_items_from_report(report, max_picks=6, max_benchmarks=3)
    targets = [x for x in items if not x.is_benchmark]
    benchmarks = [x for x in items if x.is_benchmark]

    assert len(targets) >= 4
    assert len(benchmarks) >= 1
    for t in targets:
        assert t.plan_price > 0
        assert t.plan_stop_loss > 0
        assert t.plan_auction_min_yi > 0
        assert t.plan_30m_attack_yi > 0

    # Simulate user marking first target as held with cost price, then re-importing
    first = targets[0].model_copy(update={"holding": True, "cost_price": 19.88, "notes": "早盘底仓"})
    reimported = build_watch_items_from_report(
        report,
        max_picks=6,
        max_benchmarks=3,
        preserve_holdings={first.code: first},
    )
    found = next(x for x in reimported if x.code == first.code)
    assert found.holding is True
    assert found.cost_price == 19.88
    assert found.notes == "早盘底仓"


def test_holding_copilot_take_profit_and_stop_loss() -> None:
    w = WatchItem(
        code="300474",
        name="算力测试龙",
        board=BoardType.CHINEXT,
        board_label="创业板 20%",
        primary_theme_name="AI算力",
        buy_strategy="20cm弹性先锋",
        plan_price=20.0,
        plan_vwap=19.8,
        plan_ma5=19.2,
        plan_resistance=22.5,
        plan_stop_loss=18.8,
        plan_amount_yi=20.0,
        plan_auction_min_yi=1.0,
        plan_auction_max_yi=2.5,
        plan_30m_attack_yi=8.0,
        plan_30m_dip_max_yi=5.0,
        holding=True,
        cost_price=20.0,
    )

    # Case 1: Price drops below stop-loss -> SELL_NOW (立即清仓)
    q_stop = StockQuote(
        code=w.code,
        name=w.name,
        board=w.board,
        price=18.50,
        prev_close=20.0,
        open_price=19.60,
        high=19.70,
        low=18.45,
        pct_chg=-7.50,
        amount_yi=14.0,
        volume_hands=730000,
        turnover_pct=11.0,
    )
    bars_stop = [
        MinuteBar(time="0930", price=19.60, cum_volume_hands=100000, cum_amount=1.96e8),
        MinuteBar(time="1015", price=18.50, cum_volume_hands=730000, cum_amount=13.9e8),
    ]
    sig_stop = _evaluate_watch_stock(
        w, q_stop, bars_stop, phase="上午主攻", elapsed_frac=0.45, theme_bm_warn=False, now_str="2026-12-07 10:15:00"
    )
    assert sig_stop.signal_code == "SELL_NOW"
    assert sig_stop.action_verb == "立即清仓"
    assert sig_stop.pnl_pct is not None and sig_stop.pnl_pct < -5.0

    # Case 2: Price rallies sharply (+12% from cost) with high pullback -> TAKE_PROFIT
    q_tp = StockQuote(
        code=w.code,
        name=w.name,
        board=w.board,
        price=22.40,
        prev_close=20.0,
        open_price=20.50,
        high=23.50,
        low=20.40,
        pct_chg=12.0,
        amount_yi=26.0,
        volume_hands=1180000,
        turnover_pct=16.0,
    )
    bars_tp = [
        MinuteBar(time="0930", price=20.50, cum_volume_hands=150000, cum_amount=3.08e8),
        MinuteBar(time="1030", price=22.40, cum_volume_hands=1180000, cum_amount=26.0e8),
    ]
    sig_tp = _evaluate_watch_stock(
        w, q_tp, bars_tp, phase="上午主攻", elapsed_frac=0.50, theme_bm_warn=False, now_str="2026-12-07 10:30:00"
    )
    assert sig_tp.signal_code == "TAKE_PROFIT"
    assert sig_tp.action_verb == "先卖一半"
    assert sig_tp.pnl_pct is not None and sig_tp.pnl_pct > 10.0


def test_monitor_simulator_and_fastapi_endpoints_e2e(tmp_path: Path) -> None:
    cfg = load_config(
        overrides={
            "app": {
                "db_path": str(tmp_path / "mon_web.db"),
                "reports_dir": str(tmp_path / "reports"),
            }
        }
    )
    app = create_app(cfg)
    client = TestClient(app)

    # Empty watchlist tick works cleanly
    empty_tick = client.post("/api/monitor/tick", json={"simulate": False, "sim_step": 1})
    assert empty_tick.status_code == 200
    assert empty_tick.json()["tick"]["stats"]["total"] == 0

    # Run mock close scan first
    scan_resp = client.post("/api/scan", json={"session": "close", "source": "mock", "export_files": False})
    assert scan_resp.status_code == 200
    report = scan_resp.json()["report"]
    rid = report["report_id"]

    # Import latest report to watchlist
    imp_resp = client.post(
        "/api/monitor/import-latest",
        json={"report_id": rid, "max_picks": 6, "max_benchmarks": 2, "replace_all": True},
    )
    assert imp_resp.status_code == 200
    imp_body = imp_resp.json()
    assert imp_body["imported_count"] >= 5
    items = imp_body["items"]
    first_target = next(x for x in items if not x["is_benchmark"])

    # Update holding & stop loss
    patch_resp = client.patch(
        f"/api/monitor/watchlist/{first_target['code']}",
        json={"holding": True, "cost_price": first_target["plan_price"], "plan_stop_loss": round(first_target["plan_price"] * 0.94, 2)},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["item"]["holding"] is True

    # Step through all 4 intraday drill stages
    seen_phases = []
    seen_signals = set()
    for step in (1, 2, 3, 4):
        resp = client.post("/api/monitor/tick", json={"simulate": True, "sim_step": step, "notify_webhook": False})
        assert resp.status_code == 200
        tick = resp.json()["tick"]
        seen_phases.append(tick["market_phase"])
        assert tick["is_simulated"] is True
        assert tick["sim_step"] == step
        assert len(tick["items"]) >= 4
        for it in tick["items"]:
            seen_signals.add(it["signal_code"])
            assert it["guidance"]
            assert len(it["checks"]) >= 3

    assert seen_phases == ["集合竞价", "早盘30分", "上午主攻", "午后实操"]
    assert len(seen_signals) >= 2

    # Alerts were persisted during simulation transitions
    alerts_resp = client.get("/api/monitor/alerts")
    assert alerts_resp.status_code == 200
    assert len(alerts_resp.json()["items"]) >= 1

    # Single-stock add from report, clear alerts, remove one, clear all
    add_resp = client.post("/api/monitor/add-from-report", json={"report_id": rid, "code": first_target["code"]})
    assert add_resp.status_code == 200

    assert client.delete("/api/monitor/alerts").status_code == 200
    assert client.get("/api/monitor/alerts").json()["items"] == []

    del_one = client.delete(f"/api/monitor/watchlist/{first_target['code']}")
    assert del_one.status_code == 200
    assert del_one.json()["removed"] is True

    del_all = client.delete("/api/monitor/watchlist")
    assert del_all.status_code == 200
    assert client.get("/api/monitor/watchlist").json()["items"] == []


def test_star_market_share_unit_vwap_normalization() -> None:
    """Ensure STAR Market (688xxx) share-denominated minute volume computes accurate VWAP (~1023, not 10.23)."""
    from ashare_hunter.monitor.copilot import _compute_live_intraday

    q = StockQuote(
        code="688256",
        name="寒武纪-U",
        board=BoardType.STAR,
        price=1005.0,
        prev_close=1011.0,
        open_price=1015.0,
        high=1035.0,
        low=998.0,
        pct_chg=-0.59,
        amount_yi=98.08,
        volume_hands=9581087.0,  # Raw shares from Tencent STAR feed
    )
    bars = [
        MinuteBar(time="0930", price=1015.0, cum_volume_hands=500000.0, cum_amount=507500000.0),
        MinuteBar(time="1500", price=1005.0, cum_volume_hands=9581087.0, cum_amount=9807975136.0),
    ]
    vwap, _, _, _, pts = _compute_live_intraday(q, bars)
    assert 980.0 <= vwap <= 1050.0
    assert all(980.0 <= float(pt["v"]) <= 1050.0 for pt in pts)

