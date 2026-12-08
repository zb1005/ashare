from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ashare_hunter.config import load_config
from ashare_hunter.data.mock_provider import MockMarketDataProvider
from ashare_hunter.engine.scanner import TechLeaderScanner
from ashare_hunter.models import SessionType, StockConcepts
from ashare_hunter.reporting import save_html_report, save_markdown_report
from ashare_hunter.storage.cache_db import HunterDatabase
from ashare_hunter.web.app import create_app


def test_sqlite_cache_and_report_export(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    db = HunterDatabase(db_path)

    # Test F10 concept cache round-trip
    db.upsert_concepts([StockConcepts(code="300339", boards=["华为鸿蒙", "人工智能"], core_highlights=["核心逻辑"])])
    cached = db.get_cached_concepts(["300339", "999999"])
    assert "300339" in cached
    assert "999999" not in cached
    assert cached["300339"].boards == ["华为鸿蒙", "人工智能"]

    # Test end-to-end scan persistence & Markdown/HTML exports
    cfg = load_config(overrides={"app": {"db_path": str(db_path), "reports_dir": str(tmp_path / "reports")}})
    scanner = TechLeaderScanner(cfg, MockMarketDataProvider(), db=db)
    report = scanner.run_scan(SessionType.CLOSE, save_to_db=True)

    history = db.list_reports(limit=10)
    assert len(history) == 1
    assert history[0]["report_id"] == report.report_id

    loaded = db.get_report(report.report_id)
    assert loaded is not None
    assert loaded.report_id == report.report_id
    assert len(loaded.buyable_picks) == len(report.buyable_picks)

    md_path = save_markdown_report(report, tmp_path / "reports")
    html_path = save_html_report(report, tmp_path / "reports")
    assert md_path.exists() and "A股科技主线龙头复盘报告" in md_path.read_text(encoding="utf-8")
    assert html_path.exists() and "A股科技主线龙头复盘" in html_path.read_text(encoding="utf-8")


def test_fastapi_endpoints_end_to_end(tmp_path: Path) -> None:
    cfg = load_config(
        overrides={
            "app": {
                "db_path": str(tmp_path / "web.db"),
                "reports_dir": str(tmp_path / "reports"),
            }
        }
    )
    app = create_app(cfg)
    client = TestClient(app)

    assert client.get("/api/health").status_code == 200
    assert client.get("/").status_code == 200

    cfg_resp = client.get("/api/config")
    assert cfg_resp.status_code == 200
    assert len(cfg_resp.json()["themes"]) >= 4

    # Trigger mock midday scan
    scan_resp = client.post(
        "/api/scan",
        json={
            "session": "midday",
            "source": "mock",
            "allow_main_board": True,
            "allow_chinext": True,
            "allow_star_market": True,
            "export_files": True,
        },
    )
    assert scan_resp.status_code == 200
    body = scan_resp.json()
    report = body["report"]
    rid = report["report_id"]
    assert report["session"] == "midday"
    assert len(report["buyable_picks"]) >= 4

    # Fetch history & downloads
    list_resp = client.get("/api/reports")
    assert list_resp.status_code == 200
    assert any(x["report_id"] == rid for x in list_resp.json()["items"])

    md_resp = client.get(f"/api/reports/{rid}/markdown")
    assert md_resp.status_code == 200
    assert "午盘" in md_resp.text

    html_resp = client.get(f"/api/reports/{rid}/html")
    assert html_resp.status_code == 200
    assert "<html" in html_resp.text.lower()


def test_cli_help_formatting_all_subcommands() -> None:
    from ashare_hunter.cli import build_parser

    parser = build_parser()
    assert "ashare-hunter" in parser.format_help()
    for sub in ("scan", "serve", "schedule", "history", "etf", "watch", "team"):
        # Trigger full argparse help expansion for every subcommand (catches unescaped '%' on Python 3.14+)
        sub_action = next(a for a in parser._actions if getattr(a, "choices", None) and sub in a.choices)
        help_text = sub_action.choices[sub].format_help()
        assert sub in help_text

