from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ashare_hunter.ai.etf_macro_analyst import (
    analyze_etf_macro_and_logic,
    analyze_single_etf_logic,
    apply_macro_brief_to_report,
)
from ashare_hunter.ai.llm_analyst import LLM_PRESETS, analyze_stock_deep, mask_api_key
from ashare_hunter.ai.stock_catalyst_analyst import (
    analyze_stock_dragon_catalysts,
    apply_dragon_brief_to_report,
)
from ashare_hunter.config import LlmConfig, StrategyConfig, load_config
from ashare_hunter.data.live_provider import LiveMarketDataProvider
from ashare_hunter.data.mock_provider import MockMarketDataProvider
from ashare_hunter.engine.scanner import TechLeaderScanner
from ashare_hunter.etf.models import EtfWatchlistItem, load_etf_config
from ashare_hunter.etf.provider import LiveEtfDataProvider, MockEtfDataProvider
from ashare_hunter.etf.reporting import (
    render_etf_html_report,
    render_etf_markdown_report,
    save_etf_html_report,
    save_etf_markdown_report,
)
from ashare_hunter.etf.swing_engine import EtfSwingScanner
from ashare_hunter.models import SessionType, StockDeepAudit
from ashare_hunter.monitor.copilot import (
    IntradayMonitorService,
    build_custom_watch_item,
    build_watch_items_from_report,
    watch_item_from_candidate,
    watch_item_from_etf_candidate,
)
from ashare_hunter.monitor.models import WatchItem
from ashare_hunter.national_team.analyzer import NationalTeamAnalyzer
from ashare_hunter.national_team.models import load_national_team_config
from ashare_hunter.national_team.provider import LiveNationalTeamProvider, MockNationalTeamProvider
from ashare_hunter.national_team.reporting import (
    render_national_team_html,
    render_national_team_markdown,
    save_national_team_html,
    save_national_team_markdown,
)
from ashare_hunter.reporting import (
    render_html_report,
    render_markdown_report,
    save_html_report,
    save_markdown_report,
)
from ashare_hunter.storage.cache_db import HunterDatabase

STATIC_DIR = Path(__file__).resolve().parent / "static"
CHINA_TZ = timezone(timedelta(hours=8))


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


class EtfWatchlistAddRequest(BaseModel):
    code: str
    custom_label: str = ""
    source: str = "live"  # "live" | "mock"


class EtfWatchlistRefreshRequest(BaseModel):
    source: str = "live"


class EtfMacroAuditRequest(BaseModel):
    report_id: str | None = None
    force_refresh: bool = False


class EtfSingleLogicRequest(BaseModel):
    report_id: str | None = None
    code: str
    force_refresh: bool = False


class NationalTeamScanRequest(BaseModel):
    source: str = "live"  # "live" | "mock"
    export_files: bool = True


class MonitorImportRequest(BaseModel):
    report_id: str | None = None
    session: str | None = None
    max_picks: int = 8
    max_benchmarks: int = 3
    replace_all: bool = True
    keep_manual: bool = True
    keep_locked: bool = True
    merge_mode: bool = False


class MonitorAddFromReportRequest(BaseModel):
    report_id: str
    code: str


class MonitorAddEtfRequest(BaseModel):
    code: str
    report_id: str | None = None
    holding: bool = False
    cost_price: float = 0.0
    source: str = "live"               # "live" | "mock"


class MonitorAddCustomRequest(BaseModel):
    code: str                          # 支持单个6位代码或逗号/空格分隔批量添加
    buy_strategy: str = "自动智能匹配"
    holding: bool = False
    cost_price: float = 0.0
    plan_stop_loss: float = 0.0
    is_benchmark: bool = False
    notes: str = ""
    source: str = "live"               # "live" | "mock"


class MonitorUpdateWatchRequest(BaseModel):
    holding: bool | None = None
    cost_price: float | None = None
    plan_stop_loss: float | None = None
    buy_strategy: str | None = None
    locked: bool | None = None
    notes: str | None = None


class MonitorTickRequest(BaseModel):
    simulate: bool = False
    sim_step: int = 1
    notify_webhook: bool = False


class LlmConfigUpdateRequest(BaseModel):
    enabled: bool = False
    provider: str = "deepseek"
    base_url: str = "https://api.deepseek.com/v1"
    model: str = "deepseek-chat"
    api_key: str = ""
    clear_api_key: bool = False
    timeout_sec: int = 25


class DeepAuditRequest(BaseModel):
    report_id: str | None = None
    code: str
    force_refresh: bool = False


class StockCatalystAuditRequest(BaseModel):
    report_id: str | None = None
    force_refresh: bool = False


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
                "auction": cfg.sessions.auction.label,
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

    @app.get("/api/reports/performance")
    def get_performance_journal(
        top_k: int = Query(default=5, ge=1, le=15),
        include_mock: bool = Query(default=False),
        source: str = Query(default="live"),
    ) -> dict[str, Any]:
        from ashare_hunter.engine.performance_journal import build_performance_journal

        provider = MockMarketDataProvider() if source == "mock" else LiveMarketDataProvider(cfg, db=db)
        return build_performance_journal(db, provider, limit_reports=30, top_k=top_k, include_mock=include_mock)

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

    # ------------------------------------------------------------------
    # Intraday Live Monitor & Real-Time Trading Copilot API
    # ------------------------------------------------------------------
    monitor_service = IntradayMonitorService(cfg, db=db)

    @app.get("/api/monitor/watchlist")
    def get_watchlist() -> dict[str, Any]:
        items = db.list_watchlist()
        return {"items": [x.model_dump() for x in items]}

    @app.post("/api/monitor/import-latest")
    def import_latest_to_watchlist(req: MonitorImportRequest) -> dict[str, Any]:
        report = db.get_report(req.report_id) if req.report_id else db.get_latest_report(session=req.session)
        if report is None:
            raise HTTPException(status_code=404, detail="尚未找到可导入的竞价/午盘/收盘扫描报告，请先执行一次个股扫描")
        existing = {x.code: x for x in db.list_watchlist()}
        new_items = build_watch_items_from_report(
            report,
            max_picks=req.max_picks,
            max_benchmarks=req.max_benchmarks,
            preserve_holdings=existing,
            keep_manual=req.keep_manual,
            keep_locked=req.keep_locked,
            merge_mode=req.merge_mode,
        )
        db.upsert_watch_items(new_items, replace_all=req.replace_all)
        monitor_service.reset_state()
        return {
            "imported_count": len(new_items),
            "source_report_id": report.report_id,
            "source_label": f"{report.trade_date} {report.session_label}",
            "items": [x.model_dump() for x in db.list_watchlist()],
        }

    @app.post("/api/monitor/add-from-report")
    def add_stock_from_report(req: MonitorAddFromReportRequest) -> dict[str, Any]:
        report = db.get_report(req.report_id)
        if report is None:
            raise HTTPException(status_code=404, detail="未找到指定扫描报告")
        all_cands = list(report.buyable_picks) + list(report.benchmarks)
        target = next((c for c in all_cands if c.code == req.code), None)
        if target is None:
            raise HTTPException(status_code=404, detail=f"报告中未找到标的 {req.code}")
        item = watch_item_from_candidate(
            target,
            report_id=report.report_id,
            source_session=report.session.value,
            source_date=report.trade_date,
            is_benchmark=(target.leader_role == "板块风向标"),
        )
        existing = db.get_watch_item(req.code)
        if existing:
            item.holding = existing.holding
            item.cost_price = existing.cost_price
            item.locked = existing.locked
            item.notes = existing.notes
        db.upsert_watch_items([item], replace_all=False)
        return {"item": item.model_dump(), "total": len(db.list_watchlist())}

    @app.post("/api/monitor/add-etf")
    def add_etf_to_monitor(req: MonitorAddEtfRequest) -> dict[str, Any]:
        clean_code = re.sub(r"[^0-9]", "", req.code or "")[-6:]
        if len(clean_code) != 6:
            raise HTTPException(status_code=400, detail="请输入有效的 6 位 ETF 代码")

        report = db.get_etf_report(req.report_id) if req.report_id else db.get_latest_etf_report()
        target = None
        rep_id = ""
        trade_dt = datetime.now(CHINA_TZ).strftime("%Y-%m-%d")
        if report is not None:
            pool = list(report.all_etfs) + list(report.watchlist_etfs)
            target = next((c for c in pool if c.code == clean_code), None)
            rep_id = report.report_id
            trade_dt = report.trade_date

        if target is None:
            provider = (
                MockEtfDataProvider()
                if req.source == "mock"
                else LiveEtfDataProvider(db=db, max_workers=cfg.app.max_workers, timeout=cfg.app.request_timeout_sec)
            )
            scanner = EtfSwingScanner(etf_cfg, provider, db=db)
            analyzed = scanner.analyze_watchlist([EtfWatchlistItem(code=clean_code)])
            if not analyzed:
                raise HTTPException(status_code=404, detail=f"未找到 ETF {clean_code} 的有效行情")
            target = analyzed[0]

        item = watch_item_from_etf_candidate(
            target,
            report_id=rep_id or "etf_live",
            trade_date=trade_dt,
            holding=req.holding,
            cost_price=req.cost_price,
        )
        existing = db.get_watch_item(clean_code)
        if existing:
            if not req.holding:
                item.holding = existing.holding
            if req.cost_price <= 0:
                item.cost_price = existing.cost_price
            item.locked = True
        db.upsert_watch_items([item], replace_all=False)
        return {"item": item.model_dump(), "total": len(db.list_watchlist())}

    @app.post("/api/monitor/add-custom")
    def add_custom_stock_to_monitor(req: MonitorAddCustomRequest) -> dict[str, Any]:
        raw_tokens = [t.strip() for t in re.split(r"[,，;；\s]+", req.code or "") if t.strip()]
        if not raw_tokens:
            raise HTTPException(status_code=400, detail="请输入至少一个 6 位 A 股代码（支持逗号分隔批量添加）")

        added: list[WatchItem] = []
        errors: list[str] = []
        for tok in raw_tokens[:10]:
            try:
                item = build_custom_watch_item(
                    tok,
                    config=cfg,
                    db=db,
                    buy_strategy=req.buy_strategy,
                    holding=req.holding,
                    cost_price=req.cost_price,
                    custom_stop_loss=req.plan_stop_loss,
                    is_benchmark=req.is_benchmark,
                    notes=req.notes,
                    use_mock=(req.source == "mock"),
                )
                added.append(item)
            except Exception as exc:
                errors.append(f"{tok}: {exc}")

        if not added:
            raise HTTPException(status_code=400, detail="；".join(errors) or "未能识别有效的 A 股代码")

        db.upsert_watch_items(added, replace_all=False)
        return {
            "added": [x.model_dump() for x in added],
            "errors": errors,
            "total": len(db.list_watchlist()),
        }

    @app.patch("/api/monitor/watchlist/{code}")
    def update_watch_item(code: str, req: MonitorUpdateWatchRequest) -> dict[str, Any]:
        item = db.get_watch_item(code)
        if item is None:
            raise HTTPException(status_code=404, detail=f"盯盘池中未找到 {code}")
        if req.holding is not None:
            item.holding = req.holding
        if req.cost_price is not None:
            item.cost_price = max(0.0, req.cost_price)
        if req.plan_stop_loss is not None and req.plan_stop_loss > 0:
            item.plan_stop_loss = round(req.plan_stop_loss, 2)
        if req.buy_strategy is not None and req.buy_strategy.strip():
            item.buy_strategy = req.buy_strategy.strip()
        if req.locked is not None:
            item.locked = req.locked
        if req.notes is not None:
            item.notes = req.notes
        db.upsert_watch_items([item], replace_all=False)
        monitor_service._signal_state.pop(code, None)
        return {"item": item.model_dump()}

    @app.delete("/api/monitor/watchlist/{code}")
    def delete_watch_item(code: str) -> dict[str, Any]:
        removed = db.remove_watch_item(code)
        monitor_service._last_signal_code.pop(code, None)
        monitor_service._signal_state.pop(code, None)
        return {"removed": removed, "total": len(db.list_watchlist())}

    @app.delete("/api/monitor/watchlist")
    def clear_watchlist() -> dict[str, Any]:
        db.clear_watchlist()
        monitor_service.reset_state()
        return {"cleared": True}

    @app.post("/api/monitor/tick")
    def run_monitor_tick(req: MonitorTickRequest) -> dict[str, Any]:
        tick = monitor_service.tick(
            simulate=req.simulate,
            sim_step=req.sim_step,
            notify_webhook=req.notify_webhook,
        )
        return {"tick": tick.model_dump()}

    @app.get("/api/monitor/alerts")
    def get_monitor_alerts(limit: int = Query(default=40, ge=1, le=200)) -> dict[str, Any]:
        return {"items": [a.model_dump() for a in db.list_alerts(limit=limit)]}

    @app.delete("/api/monitor/alerts")
    def clear_monitor_alerts() -> dict[str, Any]:
        db.clear_alerts()
        return {"cleared": True}

    # ------------------------------------------------------------------
    # ETF Custom Watchlist API
    # ------------------------------------------------------------------
    @app.get("/api/etf/watchlist")
    def get_etf_watchlist() -> dict[str, Any]:
        items = db.list_etf_watchlist()
        return {
            "items": [x.model_dump() for x in items],
            "codes": [x.code for x in items],
        }

    @app.post("/api/etf/watchlist")
    def add_etf_watchlist(req: EtfWatchlistAddRequest) -> dict[str, Any]:
        code = re.sub(r"[^0-9]", "", req.code or "")
        if len(code) > 6:
            code = code[-6:]
        if len(code) != 6:
            raise HTTPException(status_code=400, detail="请输入有效的 6 位 ETF 证券代码（如 512480、159915）")

        provider = (
            MockEtfDataProvider()
            if req.source == "mock"
            else LiveEtfDataProvider(db=db, max_workers=cfg.app.max_workers, timeout=cfg.app.request_timeout_sec)
        )
        scanner = EtfSwingScanner(etf_cfg, provider, db=db)
        now_str = datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
        temp_item = EtfWatchlistItem(code=code, name="", custom_label=req.custom_label.strip(), added_at=now_str)
        analyzed = scanner.analyze_watchlist([temp_item])
        if not analyzed:
            raise HTTPException(status_code=404, detail=f"未查询到代码 {code} 的有效行情，请确认该 ETF 代码正确")

        cand = analyzed[0]
        saved_item = EtfWatchlistItem(
            code=code,
            name=cand.name,
            custom_label=req.custom_label.strip(),
            added_at=now_str,
        )
        db.upsert_etf_watchlist(saved_item)
        all_items = db.list_etf_watchlist()
        return {
            "item": saved_item.model_dump(),
            "candidate": cand.model_dump(),
            "codes": [x.code for x in all_items],
        }

    @app.delete("/api/etf/watchlist/{code}")
    def remove_etf_watchlist(code: str) -> dict[str, Any]:
        clean_code = re.sub(r"[^0-9]", "", code or "")[-6:]
        removed = db.remove_etf_watchlist(clean_code)
        all_items = db.list_etf_watchlist()
        return {"removed": removed, "codes": [x.code for x in all_items]}

    @app.post("/api/etf/watchlist/refresh")
    def refresh_etf_watchlist(req: EtfWatchlistRefreshRequest) -> dict[str, Any]:
        items = db.list_etf_watchlist()
        if not items:
            return {"candidates": [], "codes": []}
        provider = (
            MockEtfDataProvider()
            if req.source == "mock"
            else LiveEtfDataProvider(db=db, max_workers=cfg.app.max_workers, timeout=cfg.app.request_timeout_sec)
        )
        scanner = EtfSwingScanner(etf_cfg, provider, db=db)
        candidates = scanner.analyze_watchlist(items)
        return {
            "candidates": [c.model_dump() for c in candidates],
            "codes": [x.code for x in items],
        }

    # ------------------------------------------------------------------
    # National Team (国家队) Broad-Based ETF Flow Tracker API
    # ------------------------------------------------------------------
    nt_cfg = load_national_team_config()

    @app.get("/api/national-team/config")
    def get_national_team_config() -> dict[str, Any]:
        return {
            "etfs": [e.model_dump() for e in nt_cfg.etfs],
            "settings": nt_cfg.settings.model_dump(),
        }

    @app.post("/api/national-team/scan")
    def trigger_national_team_scan(req: NationalTeamScanRequest) -> dict[str, Any]:
        provider = (
            MockNationalTeamProvider()
            if req.source == "mock"
            else LiveNationalTeamProvider(db=db, max_workers=min(cfg.app.max_workers, 10), timeout=cfg.app.request_timeout_sec)
        )
        analyzer = NationalTeamAnalyzer(nt_cfg, provider, db=db)
        report = analyzer.run_scan(save_to_db=True)

        exported: dict[str, str] = {}
        if req.export_files:
            reports_dir = cfg.resolve_path(cfg.app.reports_dir)
            md_path = save_national_team_markdown(report, reports_dir)
            html_path = save_national_team_html(report, reports_dir)
            exported = {"markdown": str(md_path), "html": str(html_path)}

        return {"report": report.model_dump(), "exported": exported}

    @app.get("/api/national-team/reports")
    def list_national_team_reports(limit: int = Query(default=30, ge=1, le=200)) -> dict[str, Any]:
        return {"items": db.list_national_team_reports(limit=limit)}

    @app.get("/api/national-team/reports/latest")
    def latest_national_team_report() -> dict[str, Any]:
        report = db.get_latest_national_team_report()
        if report is None:
            return {"report": None}
        return {"report": report.model_dump()}

    @app.get("/api/national-team/reports/{report_id}")
    def get_national_team_report(report_id: str) -> dict[str, Any]:
        report = db.get_national_team_report(report_id)
        if report is None:
            raise HTTPException(status_code=404, detail="National Team report not found")
        return {"report": report.model_dump()}

    @app.get("/api/national-team/reports/{report_id}/markdown", response_class=PlainTextResponse)
    def download_national_team_markdown(report_id: str) -> PlainTextResponse:
        report = db.get_national_team_report(report_id)
        if report is None:
            raise HTTPException(status_code=404, detail="National Team report not found")
        content = render_national_team_markdown(report)
        filename = f"national_team_{report.trade_date}.md"
        return PlainTextResponse(
            content=content,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/national-team/reports/{report_id}/html", response_class=HTMLResponse)
    def download_national_team_html(report_id: str) -> HTMLResponse:
        report = db.get_national_team_report(report_id)
        if report is None:
            raise HTTPException(status_code=404, detail="National Team report not found")
        content = render_national_team_html(report)
        filename = f"national_team_{report.trade_date}.html"
        return HTMLResponse(
            content=content,
            headers={"Content-Disposition": f'inline; filename="{filename}"'},
        )

    # ------------------------------------------------------------------
    # Hybrid Notice-Body & Optional LLM Deep Analyst API
    # ------------------------------------------------------------------
    def _resolve_llm_config() -> LlmConfig:
        base = cfg.llm.model_copy()
        saved = db.get_setting("llm_config")
        if saved:
            try:
                base = LlmConfig.model_validate(saved)
            except Exception:
                pass
        return base

    def _public_llm_payload(llm_cfg: LlmConfig) -> dict[str, Any]:
        resolved_key = llm_cfg.resolved_api_key()
        active_llm = bool(llm_cfg.enabled and (resolved_key or llm_cfg.provider == "ollama"))
        return {
            "enabled": llm_cfg.enabled,
            "active_llm": active_llm,
            "provider": llm_cfg.provider,
            "base_url": llm_cfg.resolved_base_url(),
            "model": llm_cfg.resolved_model(),
            "has_api_key": bool(resolved_key),
            "api_key_masked": mask_api_key(resolved_key),
            "timeout_sec": llm_cfg.timeout_sec,
            "presets": LLM_PRESETS,
        }

    @app.get("/api/ai/config")
    def get_ai_config() -> dict[str, Any]:
        return _public_llm_payload(_resolve_llm_config())

    @app.post("/api/ai/config")
    def update_ai_config(req: LlmConfigUpdateRequest) -> dict[str, Any]:
        prev = _resolve_llm_config()
        if req.clear_api_key:
            new_key = ""
        elif req.api_key.strip():
            new_key = req.api_key.strip()
        else:
            new_key = prev.api_key

        updated = LlmConfig(
            enabled=req.enabled,
            provider=(req.provider or "deepseek").strip().lower(),
            base_url=(req.base_url or "https://api.deepseek.com/v1").strip().rstrip("/"),
            model=(req.model or "deepseek-chat").strip(),
            api_key=new_key,
            timeout_sec=max(8, min(req.timeout_sec, 60)),
        )
        db.set_setting("llm_config", updated.model_dump())
        return _public_llm_payload(updated)

    @app.post("/api/ai/analyze-stock")
    def analyze_stock_endpoint(req: DeepAuditRequest) -> dict[str, Any]:
        norm_code = re.sub(r"[^0-9]", "", req.code)[-6:]
        if len(norm_code) != 6:
            raise HTTPException(status_code=400, detail="请输入 6 位股票代码")

        report = db.get_report(req.report_id) if req.report_id else db.get_latest_report()
        if report is None:
            raise HTTPException(status_code=404, detail="未找到扫描报告，请先执行一次个股扫描")

        pool = report.buyable_picks + report.benchmarks + report.popularity_leaders + report.rally_leaders
        cand = next((c for c in pool if c.code == norm_code), None)
        if cand is None:
            raise HTTPException(status_code=404, detail=f"当前报告中未找到标的 {norm_code}")

        llm_cfg = _resolve_llm_config()
        resolved_key = llm_cfg.resolved_api_key()
        target_mode = "llm" if (llm_cfg.enabled and (resolved_key or llm_cfg.provider == "ollama")) else "rule_body_audit"
        cache_key = f"{report.trade_date}:{norm_code}:{target_mode}:{llm_cfg.resolved_model() if target_mode == 'llm' else 'rule'}"

        if not req.force_refresh:
            cached = db.get_stock_deep_audit(cache_key, ttl_hours=12)
            if cached:
                return {"audit": cached, "cached": True}

        # Fetch live official announcements + full body text (skip network in mock reports if already populated)
        notices_with_bodies: list[tuple[Any, str]] = []
        core_highlights: list[str] = []
        if report.data_source == "live":
            live_prov = LiveMarketDataProvider(cfg, db=db)
            notices_with_bodies = live_prov.fetch_stock_recent_announcements_with_bodies(norm_code, days=30, max_items=3)
            cached_f10 = db.get_cached_concepts([norm_code], ttl_days=cfg.app.f10_cache_ttl_days)
            if norm_code in cached_f10:
                core_highlights = cached_f10[norm_code].core_highlights
        else:
            notices_with_bodies = [(n, n.body_excerpt or n.title) for n in cand.tradeability.recent_notices]

        audit: StockDeepAudit = analyze_stock_deep(
            cand=cand,
            trade_date=report.trade_date,
            notices_with_bodies=notices_with_bodies,
            core_highlights=core_highlights,
            llm_cfg=llm_cfg,
        )
        # Only cache if it succeeded in the requested mode (don't cache transient LLM fallback errors)
        if not audit.warning_note:
            db.save_stock_deep_audit(cache_key, norm_code, report.trade_date, audit.mode, audit.model_dump_json())
        return {"audit": audit.model_dump(), "cached": False}

    @app.post("/api/etf/ai-macro")
    def analyze_etf_macro_endpoint(req: EtfMacroAuditRequest) -> dict[str, Any]:
        report = db.get_etf_report(req.report_id) if req.report_id else db.get_latest_etf_report()
        if report is None:
            raise HTTPException(status_code=404, detail="未找到 ETF 扫描报告，请先执行一次「扫描全市场 ETF」")

        llm_cfg = _resolve_llm_config()
        resolved_key = llm_cfg.resolved_api_key()
        active_llm = bool(llm_cfg.enabled and (resolved_key or llm_cfg.provider == "ollama"))

        # Return existing LLM brief on this report unless force_refresh is requested
        if not req.force_refresh and active_llm and report.macro_brief and report.macro_brief.mode == "llm":
            return {
                "brief": report.macro_brief.model_dump(),
                "report": report.model_dump(),
                "active_llm": active_llm,
                "cached": True,
            }

        brief = analyze_etf_macro_and_logic(report=report, llm_cfg=llm_cfg)
        apply_macro_brief_to_report(report, brief)
        db.save_etf_report(report)
        return {
            "brief": brief.model_dump(),
            "report": report.model_dump(),
            "active_llm": active_llm,
            "cached": False,
        }

    @app.post("/api/etf/ai-analyze-single")
    def analyze_single_etf_endpoint(req: EtfSingleLogicRequest) -> dict[str, Any]:
        clean_code = re.sub(r"[^0-9]", "", req.code or "")[-6:]
        if len(clean_code) != 6:
            raise HTTPException(status_code=400, detail="请输入有效的 6 位 ETF 代码")

        report = db.get_etf_report(req.report_id) if req.report_id else db.get_latest_etf_report()
        if report is None:
            raise HTTPException(status_code=404, detail="未找到 ETF 扫描报告，请先执行一次「扫描全市场 ETF」")

        pool = list(report.all_etfs) + list(report.watchlist_etfs)
        cand = next((c for c in pool if c.code == clean_code), None)
        if cand is None:
            raise HTTPException(status_code=404, detail=f"当前 ETF 报告中未找到标的 {clean_code}")

        llm_cfg = _resolve_llm_config()
        resolved_key = llm_cfg.resolved_api_key()
        target_mode = "llm" if (llm_cfg.enabled and (resolved_key or llm_cfg.provider == "ollama")) else "rule_macro_engine"
        cache_key = f"etf_logic:{report.trade_date}:{clean_code}:{target_mode}:{llm_cfg.resolved_model() if target_mode == 'llm' else 'rule'}"

        if not req.force_refresh:
            cached = db.get_stock_deep_audit(cache_key, ttl_hours=8)
            if cached:
                return {"audit": cached, "cached": True}

        audit = analyze_single_etf_logic(cand=cand, report=report, llm_cfg=llm_cfg)
        if not audit.warning_note:
            db.save_stock_deep_audit(cache_key, clean_code, report.trade_date, audit.mode, audit.model_dump_json())
        return {"audit": audit.model_dump(), "cached": False}

    @app.post("/api/stock/ai-catalyst")
    def analyze_stock_catalyst_endpoint(req: StockCatalystAuditRequest) -> dict[str, Any]:
        report = db.get_report(req.report_id) if req.report_id else db.get_latest_report()
        if report is None:
            raise HTTPException(status_code=404, detail="未找到个股扫描报告，请先执行一次个股扫描")

        llm_cfg = _resolve_llm_config()
        resolved_key = llm_cfg.resolved_api_key()
        active_llm = bool(llm_cfg.enabled and (resolved_key or llm_cfg.provider == "ollama"))

        if not req.force_refresh and active_llm and report.dragon_brief and report.dragon_brief.mode == "llm":
            return {
                "brief": report.dragon_brief.model_dump(),
                "report": report.model_dump(),
                "active_llm": active_llm,
                "cached": True,
            }

        brief = analyze_stock_dragon_catalysts(report=report, llm_cfg=llm_cfg)
        apply_dragon_brief_to_report(report, brief)
        db.save_report(report)
        return {
            "brief": brief.model_dump(),
            "report": report.model_dump(),
            "active_llm": active_llm,
            "cached": False,
        }

    return app
