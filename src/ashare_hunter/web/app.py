from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ashare_hunter.config import StrategyConfig, load_config
from ashare_hunter.data.live_provider import LiveMarketDataProvider
from ashare_hunter.data.mock_provider import MockMarketDataProvider
from ashare_hunter.engine.scanner import TechLeaderScanner
from ashare_hunter.etf.models import load_etf_config
from ashare_hunter.etf.provider import LiveEtfDataProvider, MockEtfDataProvider
from ashare_hunter.etf.reporting import (
    render_etf_html_report,
    render_etf_markdown_report,
    save_etf_html_report,
    save_etf_markdown_report,
)
from ashare_hunter.etf.swing_engine import EtfSwingScanner
from ashare_hunter.models import SessionType
from ashare_hunter.reporting import (
    render_html_report,
    render_markdown_report,
    save_html_report,
    save_markdown_report,
)
from ashare_hunter.storage.cache_db import HunterDatabase

STATIC_DIR = Path(__file__).resolve().parent / "static"


class ScanRequest(BaseModel):
    session: SessionType = SessionType.CLOSE
    source: str = "live"  # "live" | "mock"
    trade_date: str | None = None
    theme_ids: list[str] | None = None
    allow_main_board: bool | None = None
    allow_chinext: bool | None = None
    allow_star_market: bool | None = None
    allow_bse: bool | None = None
    export_files: bool = True


class EtfScanRequest(BaseModel):
    source: str = "live"  # "live" | "mock"
    categories: list[str] | None = None
    export_files: bool = True


def create_app(config: StrategyConfig | None = None) -> FastAPI:
    cfg = config or load_config()
    db = HunterDatabase(cfg.resolve_path(cfg.app.db_path))

    app = FastAPI(
        title="A股科技主线龙头复盘终端",
        version="0.1.0",
        description="午盘 (11:30) / 全天收盘 (15:00) AI · 国产替代 · 华为科技龙头选股系统",
    )

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.middleware("http")
    async def no_cache_frontend(request: Any, call_next: Any) -> Any:
        response = await call_next(request)
        path = request.url.path
        if path == "/" or path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
        return response

    @app.get("/", response_class=HTMLResponse)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "app": cfg.app.name}

    @app.get("/api/config")
    def get_config() -> dict[str, Any]:
        return {
            "app_name": cfg.app.name,
            "universe": cfg.universe.model_dump(),
            "themes": [t.model_dump() for t in cfg.themes],
            "sessions": {
                "midday": cfg.sessions.midday.label,
                "close": cfg.sessions.close.label,
            },
            "scheduler": cfg.scheduler.model_dump(),
        }

    @app.post("/api/scan")
    def trigger_scan(req: ScanRequest) -> dict[str, Any]:
        board_overrides: dict[str, bool] = {}
        if req.allow_main_board is not None:
            board_overrides["allow_main_board"] = req.allow_main_board
        if req.allow_chinext is not None:
            board_overrides["allow_chinext"] = req.allow_chinext
        if req.allow_star_market is not None:
            board_overrides["allow_star_market"] = req.allow_star_market
        if req.allow_bse is not None:
            board_overrides["allow_bse"] = req.allow_bse

        provider = MockMarketDataProvider() if req.source == "mock" else LiveMarketDataProvider(cfg, db=db)
        scanner = TechLeaderScanner(cfg, provider, db=db)
        report = scanner.run_scan(
            session=req.session,
            trade_date=req.trade_date,
            theme_filter=req.theme_ids or None,
            board_overrides=board_overrides or None,
            save_to_db=True,
        )

        exported: dict[str, str] = {}
        if req.export_files:
            reports_dir = cfg.resolve_path(cfg.app.reports_dir)
            md_path = save_markdown_report(report, reports_dir)
            html_path = save_html_report(report, reports_dir)
            exported = {"markdown": str(md_path), "html": str(html_path)}

        return {"report": report.model_dump(), "exported": exported}

    @app.get("/api/reports")
    def list_reports(limit: int = Query(default=30, ge=1, le=200)) -> dict[str, Any]:
        return {"items": db.list_reports(limit=limit)}

    @app.get("/api/reports/latest")
    def latest_report(session: str | None = Query(default=None)) -> dict[str, Any]:
        report = db.get_latest_report(session=session)
        if report is None:
            return {"report": None}
        return {"report": report.model_dump()}

    @app.get("/api/reports/{report_id}")
    def get_report(report_id: str) -> dict[str, Any]:
        report = db.get_report(report_id)
        if report is None:
            raise HTTPException(status_code=404, detail="Report not found")
        return {"report": report.model_dump()}

    @app.get("/api/reports/{report_id}/markdown", response_class=PlainTextResponse)
    def download_markdown(report_id: str) -> PlainTextResponse:
        report = db.get_report(report_id)
        if report is None:
            raise HTTPException(status_code=404, detail="Report not found")
        content = render_markdown_report(report)
        filename = f"{report.trade_date}_{report.session.value}.md"
        return PlainTextResponse(
            content=content,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/reports/{report_id}/html", response_class=HTMLResponse)
    def download_html(report_id: str) -> HTMLResponse:
        report = db.get_report(report_id)
        if report is None:
            raise HTTPException(status_code=404, detail="Report not found")
        content = render_html_report(report)
        filename = f"{report.trade_date}_{report.session.value}.html"
        return HTMLResponse(
            content=content,
            headers={"Content-Disposition": f'inline; filename="{filename}"'},
        )

    # ------------------------------------------------------------------
    # ETF Swing Trading API (Largest-Scale ETF per Sector)
    # ------------------------------------------------------------------
    etf_cfg = load_etf_config()

    @app.get("/api/etf/config")
    def get_etf_config() -> dict[str, Any]:
        categories = list(dict.fromkeys(s.category for s in etf_cfg.sectors))
        return {
            "categories": categories,
            "sectors": [s.model_dump() for s in etf_cfg.sectors],
            "settings": etf_cfg.etf.model_dump(),
        }

    @app.post("/api/etf/scan")
    def trigger_etf_scan(req: EtfScanRequest) -> dict[str, Any]:
        provider = (
            MockEtfDataProvider()
            if req.source == "mock"
            else LiveEtfDataProvider(db=db, max_workers=cfg.app.max_workers, timeout=cfg.app.request_timeout_sec)
        )
        scanner = EtfSwingScanner(etf_cfg, provider, db=db)
        report = scanner.run_scan(categories=req.categories or None, save_to_db=True)

        exported: dict[str, str] = {}
        if req.export_files:
            reports_dir = cfg.resolve_path(cfg.app.reports_dir)
            md_path = save_etf_markdown_report(report, reports_dir)
            html_path = save_etf_html_report(report, reports_dir)
            exported = {"markdown": str(md_path), "html": str(html_path)}

        return {"report": report.model_dump(), "exported": exported}

    @app.get("/api/etf/reports")
    def list_etf_reports(limit: int = Query(default=30, ge=1, le=200)) -> dict[str, Any]:
        return {"items": db.list_etf_reports(limit=limit)}

    @app.get("/api/etf/reports/latest")
    def latest_etf_report() -> dict[str, Any]:
        report = db.get_latest_etf_report()
        if report is None:
            return {"report": None}
        return {"report": report.model_dump()}

    @app.get("/api/etf/reports/{report_id}")
    def get_etf_report(report_id: str) -> dict[str, Any]:
        report = db.get_etf_report(report_id)
        if report is None:
            raise HTTPException(status_code=404, detail="ETF report not found")
        return {"report": report.model_dump()}

    @app.get("/api/etf/reports/{report_id}/markdown", response_class=PlainTextResponse)
    def download_etf_markdown(report_id: str) -> PlainTextResponse:
        report = db.get_etf_report(report_id)
        if report is None:
            raise HTTPException(status_code=404, detail="ETF report not found")
        content = render_etf_markdown_report(report)
        filename = f"etf_{report.trade_date}.md"
        return PlainTextResponse(
            content=content,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/etf/reports/{report_id}/html", response_class=HTMLResponse)
    def download_etf_html(report_id: str) -> HTMLResponse:
        report = db.get_etf_report(report_id)
        if report is None:
            raise HTTPException(status_code=404, detail="ETF report not found")
        content = render_etf_html_report(report)
        filename = f"etf_{report.trade_date}.html"
        return HTMLResponse(
            content=content,
            headers={"Content-Disposition": f'inline; filename="{filename}"'},
        )

    return app
