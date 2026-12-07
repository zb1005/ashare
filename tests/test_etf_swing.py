from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ashare_hunter.config import load_config
from ashare_hunter.etf.models import load_etf_config
from ashare_hunter.etf.provider import MockEtfDataProvider
from ashare_hunter.etf.reporting import save_etf_html_report, save_etf_markdown_report
from ashare_hunter.etf.swing_engine import EtfSwingScanner, resolve_largest_etf_per_sector
from ashare_hunter.storage.cache_db import HunterDatabase
from ashare_hunter.web.app import create_app


def test_largest_scale_etf_selection_strictly_picks_rank1() -> None:
    etf_cfg = load_etf_config()
    mock = MockEtfDataProvider()
    quotes, _, _ = mock.fetch_universe_quotes(etf_cfg)
    resolved = resolve_largest_etf_per_sector(quotes, etf_cfg)

    by_sector = {sec.id: (q, peers, cnt) for sec, q, peers, cnt in resolved}
    # HS300: 510300 (2350亿) must beat 510310 (1320亿)
    assert by_sector["hs300"][0].code == "510300"
    assert by_sector["hs300"][2] == 2
    # Semiconductor: 588170 (590.8亿) must beat 512480 (163.6亿)
    assert by_sector["semiconductor"][0].code == "588170"
    assert by_sector["semiconductor"][2] == 2
    # Broker: 512880 (500.2亿) must beat 512000 (324.0亿)
    assert by_sector["broker"][0].code == "512880"
    assert by_sector["broker"][2] == 2

    # Ensure zero duplicate ETF codes across sectors
    codes = [q.code for _, q, _, _ in resolved]
    assert len(codes) == len(set(codes))


def test_etf_dual_mode_swing_signals_and_price_plans() -> None:
    etf_cfg = load_etf_config()
    scanner = EtfSwingScanner(etf_cfg, MockEtfDataProvider(), db=None)
    report = scanner.run_scan(save_to_db=False)

    by_sector = {c.sector_id: c for c in report.all_etfs}
    assert len(report.right_buy_picks) >= 3
    assert len(report.left_buy_picks) >= 1

    # Right-side trend pullback / breakout
    semi = by_sector["semiconductor"]
    assert semi.plan.signal_side == "右侧买点"
    assert semi.plan.actionable is True
    assert semi.plan.stop_loss_price < semi.plan.buy_zone_high
    assert semi.plan.take_profit_1 > semi.plan.buy_zone_low
    assert semi.plan.volume_guide != ""

    # Left-side oversold bounce
    broker = by_sector["broker"]
    assert broker.plan.signal_side == "左侧低吸"
    assert broker.plan.actionable is True
    assert broker.plan.take_profit_2 >= broker.plan.take_profit_1

    # Overheated profit-taking alert
    gold = by_sector["gold"]
    assert gold.plan.signal_side == "逢高止盈"
    assert gold.plan.actionable is False

    # Weak downtrend avoidance
    pv = by_sector["pv_solar"]
    assert pv.plan.signal_side == "弱势回避"
    assert pv.plan.actionable is False


def test_etf_db_reports_and_fastapi_endpoints(tmp_path: Path) -> None:
    db_path = tmp_path / "etf_test.db"
    reports_dir = tmp_path / "reports"
    cfg = load_config(overrides={"app": {"db_path": str(db_path), "reports_dir": str(reports_dir)}})

    db = HunterDatabase(db_path)
    scanner = EtfSwingScanner(load_etf_config(), MockEtfDataProvider(), db=db)
    report = scanner.run_scan(save_to_db=True)

    md = save_etf_markdown_report(report, reports_dir)
    ht = save_etf_html_report(report, reports_dir)
    assert md.exists() and "规模第一 ETF 波段日报" in md.read_text(encoding="utf-8")
    assert ht.exists() and "<svg" in ht.read_text(encoding="utf-8")

    app = create_app(cfg)
    client = TestClient(app)

    assert client.get("/api/etf/config").status_code == 200
    scan_resp = client.post("/api/etf/scan", json={"source": "mock", "export_files": True})
    assert scan_resp.status_code == 200
    rid = scan_resp.json()["report"]["report_id"]

    assert any(x["report_id"] == rid for x in client.get("/api/etf/reports").json()["items"])
    assert client.get(f"/api/etf/reports/{rid}/markdown").status_code == 200
    assert client.get(f"/api/etf/reports/{rid}/html").status_code == 200
