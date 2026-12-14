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
from ashare_hunter.ai.llm_analyst import (
    LLM_PRESETS,
    analyze_stock_deep,
    build_llm_chat_payload,
    mask_api_key,
    parse_llm_json_response,
)
from ashare_hunter.ai.stock_catalyst_analyst import (
    analyze_stock_dragon_catalysts,
    apply_dragon_brief_to_report,
)
from ashare_hunter.config import LlmConfig, StrategyConfig, load_config
from ashare_hunter.data.live_provider import LiveMarketDataProvider
from ashare_hunter.data.mock_provider import MockMarketDataProvider
from ashare_hunter.engine.scanner import (
    TechLeaderScanner,
    apply_daily_focus_lock_to_report,
    reconcile_unified_identity_and_t1_action,
)
from ashare_hunter.engine.theme_reliability import MACRO_BACKDROP_PRESETS
from ashare_hunter.etf.models import EtfWatchlistItem, load_etf_config
from ashare_hunter.etf.provider import LiveEtfDataProvider, MockEtfDataProvider
from ashare_hunter.etf.reporting import (
    render_etf_html_report,
    render_etf_markdown_report,
    save_etf_html_report,
    save_etf_markdown_report,
)
from ashare_hunter.etf.swing_engine import EtfSwingScanner
from ashare_hunter.etf_t.engine import EtfTMonitorService, build_etf_t_watch_item
from ashare_hunter.etf_t.models import ETF_T_PRESETS, EtfTWatchItem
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
    model: str = "deepseek-flash"
    api_key: str = ""
    clear_api_key: bool = False
    timeout_sec: int = 35


class DeepAuditRequest(BaseModel):
    report_id: str | None = None
    code: str
    force_refresh: bool = False


class StockCatalystAuditRequest(BaseModel):
    report_id: str | None = None
    force_refresh: bool = False


class StockFocusLockRequest(BaseModel):
    report_id: str | None = None
    code: str = ""
    action: str = "pin"  # "pin" | "unpin" | "reset"


class MacroBackdropUpdateRequest(BaseModel):
    preset: str = "auto"
    custom_note: str = ""


class EtfTAddRequest(BaseModel):
    code: str                          # 单个6位代码或逗号/空格分隔批量代码
    t_mode: str = "both"               # "both" | "positive" | "reverse"
    sensitivity: str = "balanced"      # "aggressive" | "balanced" | "conservative"
    base_shares: int = 0
    base_cost: float = 0.0
    t_lot_shares: int = 0
    target_spread_pct: float = 0.0
    custom_buy_price: float = 0.0
    custom_sell_price: float = 0.0
    fee_rate_bps: float = 1.0
    t0_eligible: bool | None = None
    notes: str = ""
    source: str = "live"               # "live" | "mock"


class EtfTUpdateRequest(BaseModel):
    t_mode: str | None = None
    sensitivity: str | None = None
    base_shares: int | None = None
    base_cost: float | None = None
    t_lot_shares: int | None = None
    target_spread_pct: float | None = None
    custom_buy_price: float | None = None
    custom_sell_price: float | None = None
    fee_rate_bps: float | None = None
    t0_eligible: bool | None = None
    notes: str | None = None


class EtfTImportWatchRequest(BaseModel):
    source: str = "live"               # "live" | "mock"
    codes: list[str] | None = None


class EtfTOpenLegRequest(BaseModel):
    direction: str                     # "LONG_T" | "SHORT_T"
    price: float
    shares: int | None = None


class EtfTCloseLegRequest(BaseModel):
    close_price: float
    update_base_cost: bool = True
    note: str = ""


class EtfTTickRequest(BaseModel):
    simulate: bool = False
    sim_step: int = 1
    source: str = "live"               # "live" | "mock"
    notify_webhook: bool = False


def create_app(config: StrategyConfig | None = None) -> FastAPI:
    cfg = config or load_config()
    db = HunterDatabase(cfg.resolve_path(cfg.app.db_path))

    app = FastAPI(
        title="A股科技主线龙头复盘终端",
        version="0.1.0",
        description="竞价 (9:25) / 午盘 (11:30) / 尾盘 (14:30 T+1) / 收盘 (15:00) AI · 国产替代 · 华为科技龙头选股系统",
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
                "tail": cfg.sessions.tail.label,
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
        all_cands = list(report.buyable_picks) + list(report.core_dragons) + list(report.benchmarks)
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
    # ETF Intraday 做T (T+0 / Swing-T) Live Tracker & Alerting API
    # ------------------------------------------------------------------
    etf_t_service = EtfTMonitorService(cfg, db=db)

    @app.get("/api/etf-t/presets")
    def get_etf_t_presets() -> dict[str, Any]:
        return {"presets": ETF_T_PRESETS}

    @app.get("/api/etf-t/watchlist")
    def get_etf_t_watchlist() -> dict[str, Any]:
        items = db.list_etf_t_watchlist()
        return {"items": [x.model_dump() for x in items], "total": len(items)}

    @app.post("/api/etf-t/watchlist")
    def add_etf_t_watchlist(req: EtfTAddRequest) -> dict[str, Any]:
        raw_tokens = [t.strip() for t in re.split(r"[,，;；\s]+", req.code or "") if t.strip()]
        if not raw_tokens:
            raise HTTPException(status_code=400, detail="请输入至少一个 6 位 ETF 代码（支持逗号批量添加，如 512480, 588000, 513180）")

        provider = (
            MockEtfDataProvider()
            if req.source == "mock"
            else LiveEtfDataProvider(db=db, max_workers=min(cfg.app.max_workers, 12), timeout=cfg.app.request_timeout_sec)
        )
        added: list[EtfTWatchItem] = []
        errors: list[str] = []
        for tok in raw_tokens[:12]:
            try:
                item = build_etf_t_watch_item(
                    tok,
                    provider=provider,
                    t_mode=req.t_mode,
                    sensitivity=req.sensitivity,
                    base_shares=req.base_shares,
                    base_cost=req.base_cost,
                    t_lot_shares=req.t_lot_shares,
                    target_spread_pct=req.target_spread_pct,
                    custom_buy_price=req.custom_buy_price,
                    custom_sell_price=req.custom_sell_price,
                    fee_rate_bps=req.fee_rate_bps,
                    t0_eligible=req.t0_eligible,
                    notes=req.notes,
                )
                existing = db.get_etf_t_watch_item(item.code)
                if existing and existing.active_leg:
                    item.active_leg = existing.active_leg
                    item.active_leg_price = existing.active_leg_price
                    item.active_leg_shares = existing.active_leg_shares
                    item.active_leg_time = existing.active_leg_time
                added.append(item)
            except Exception as exc:
                errors.append(f"{tok}: {exc}")

        if not added:
            raise HTTPException(status_code=400, detail="；".join(errors) or "未能识别有效的 ETF 代码")

        db.upsert_etf_t_watch_items(added, replace_all=False)
        for it in added:
            etf_t_service._last_signal_code.pop(it.code, None)
        return {
            "added": [x.model_dump() for x in added],
            "errors": errors,
            "total": len(db.list_etf_t_watchlist()),
        }

    @app.post("/api/etf-t/import-from-etf-watchlist")
    def import_etf_watchlist_to_etf_t(req: EtfTImportWatchRequest) -> dict[str, Any]:
        if req.codes:
            target_codes = [re.sub(r"[^0-9]", "", c)[-6:] for c in req.codes if len(re.sub(r"[^0-9]", "", c)) >= 6]
        else:
            wl = db.list_etf_watchlist()
            target_codes = [x.code for x in wl]
        if not target_codes:
            raise HTTPException(status_code=404, detail="「ETF 波段自选」池中暂无自选标的，请先收藏或直接输入 ETF 代码添加")

        existing_codes = {x.code for x in db.list_etf_t_watchlist()}
        to_add = [c for c in dict.fromkeys(target_codes) if c not in existing_codes]
        if not to_add:
            cur = db.list_etf_t_watchlist()
            return {"added": [], "skipped": len(target_codes), "total": len(cur), "items": [x.model_dump() for x in cur]}

        provider = (
            MockEtfDataProvider()
            if req.source == "mock"
            else LiveEtfDataProvider(db=db, max_workers=min(cfg.app.max_workers, 12), timeout=cfg.app.request_timeout_sec)
        )
        added: list[EtfTWatchItem] = []
        errors: list[str] = []
        for c in to_add[:15]:
            try:
                added.append(build_etf_t_watch_item(c, provider=provider))
            except Exception as exc:
                errors.append(f"{c}: {exc}")

        if added:
            db.upsert_etf_t_watch_items(added, replace_all=False)
        cur = db.list_etf_t_watchlist()
        return {
            "added": [x.model_dump() for x in added],
            "skipped": len(target_codes) - len(to_add),
            "errors": errors,
            "total": len(cur),
            "items": [x.model_dump() for x in cur],
        }

    @app.patch("/api/etf-t/watchlist/{code}")
    def update_etf_t_watch_item(code: str, req: EtfTUpdateRequest) -> dict[str, Any]:
        clean_code = re.sub(r"[^0-9]", "", code or "")[-6:]
        item = db.get_etf_t_watch_item(clean_code)
        if item is None:
            raise HTTPException(status_code=404, detail=f"做T跟踪池中未找到 {clean_code}")
        if req.t_mode is not None and req.t_mode in ("both", "positive", "reverse"):
            item.t_mode = req.t_mode
        if req.sensitivity is not None and req.sensitivity in ("aggressive", "balanced", "conservative"):
            item.sensitivity = req.sensitivity
        if req.base_shares is not None:
            item.base_shares = max(0, int(req.base_shares))
        if req.base_cost is not None:
            item.base_cost = round(max(0.0, float(req.base_cost)), 3)
        if req.t_lot_shares is not None and req.t_lot_shares > 0:
            item.t_lot_shares = max(100, (int(req.t_lot_shares) // 100) * 100)
        if req.target_spread_pct is not None:
            item.target_spread_pct = round(max(0.0, float(req.target_spread_pct)), 2)
        if req.custom_buy_price is not None:
            item.custom_buy_price = round(max(0.0, float(req.custom_buy_price)), 3)
        if req.custom_sell_price is not None:
            item.custom_sell_price = round(max(0.0, float(req.custom_sell_price)), 3)
        if req.fee_rate_bps is not None:
            item.fee_rate_bps = round(max(0.0, min(30.0, float(req.fee_rate_bps))), 2)
        if req.t0_eligible is not None:
            item.t0_eligible = bool(req.t0_eligible)
        if req.notes is not None:
            item.notes = req.notes.strip()
        db.upsert_etf_t_watch_items([item], replace_all=False)
        etf_t_service._last_signal_code.pop(clean_code, None)
        return {"item": item.model_dump()}

    @app.delete("/api/etf-t/watchlist/{code}")
    def delete_etf_t_watch_item(code: str) -> dict[str, Any]:
        clean_code = re.sub(r"[^0-9]", "", code or "")[-6:]
        removed = db.remove_etf_t_watch_item(clean_code)
        etf_t_service._last_signal_code.pop(clean_code, None)
        etf_t_service._last_alert_ts.pop(clean_code, None)
        return {"removed": removed, "total": len(db.list_etf_t_watchlist())}

    @app.delete("/api/etf-t/watchlist")
    def clear_etf_t_watchlist() -> dict[str, Any]:
        db.clear_etf_t_watchlist()
        etf_t_service.reset_state()
        return {"cleared": True}

    @app.post("/api/etf-t/watchlist/{code}/open-leg")
    def open_etf_t_leg(code: str, req: EtfTOpenLegRequest) -> dict[str, Any]:
        try:
            item = etf_t_service.open_t_leg(code, direction=req.direction, price=req.price, shares=req.shares)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"item": item.model_dump()}

    @app.post("/api/etf-t/watchlist/{code}/close-leg")
    def close_etf_t_leg(code: str, req: EtfTCloseLegRequest) -> dict[str, Any]:
        try:
            item, record = etf_t_service.close_t_leg(
                code,
                close_price=req.close_price,
                update_base_cost=req.update_base_cost,
                note=req.note,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"item": item.model_dump(), "trade": record.model_dump()}

    @app.post("/api/etf-t/watchlist/{code}/cancel-leg")
    def cancel_etf_t_leg(code: str) -> dict[str, Any]:
        try:
            item = etf_t_service.cancel_t_leg(code)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"item": item.model_dump()}

    @app.post("/api/etf-t/tick")
    def run_etf_t_tick(req: EtfTTickRequest) -> dict[str, Any]:
        tick = etf_t_service.tick(
            simulate=req.simulate,
            sim_step=req.sim_step,
            source=req.source,
            notify_webhook=req.notify_webhook,
        )
        return {"tick": tick.model_dump()}

    @app.get("/api/etf-t/alerts")
    def get_etf_t_alerts(limit: int = Query(default=40, ge=1, le=200)) -> dict[str, Any]:
        return {"items": [a.model_dump() for a in db.list_etf_t_alerts(limit=limit)]}

    @app.delete("/api/etf-t/alerts")
    def clear_etf_t_alerts() -> dict[str, Any]:
        db.clear_etf_t_alerts()
        return {"cleared": True}

    @app.get("/api/etf-t/trades")
    def get_etf_t_trades(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
        trades = db.list_etf_t_trades(limit=limit)
        today_str = datetime.now(CHINA_TZ).strftime("%Y-%m-%d")
        summary = etf_t_service._compute_today_summary(db.list_etf_t_watchlist(), today_str)
        return {
            "items": [t.model_dump() for t in trades],
            "summary": summary,
        }

    @app.delete("/api/etf-t/trades/{trade_id}")
    def delete_etf_t_trade(trade_id: str) -> dict[str, Any]:
        removed = db.remove_etf_t_trade(trade_id)
        return {"removed": removed}

    @app.delete("/api/etf-t/trades")
    def clear_etf_t_trades() -> dict[str, Any]:
        db.clear_etf_t_trades()
        return {"cleared": True}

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
    # Hybrid Notice-Body & Optional LLM Deep Analyst API (with Per-Provider Profile Persistence)
    # ------------------------------------------------------------------
    def _load_llm_profiles() -> dict[str, dict[str, Any]]:
        raw = db.get_setting("llm_profiles")
        return dict(raw) if isinstance(raw, dict) else {}

    def _resolve_llm_config() -> LlmConfig:
        base = cfg.llm.model_copy()
        saved = db.get_setting("llm_config")
        if saved:
            try:
                base = LlmConfig.model_validate(saved)
            except Exception:
                pass
        # Backfill api_key from per-provider profile if missing in active record
        profiles = _load_llm_profiles()
        prov = (base.provider or "deepseek").strip().lower()
        if not base.api_key and isinstance(profiles.get(prov), dict):
            prof_key = str(profiles[prov].get("api_key") or "").strip()
            if prof_key:
                base.api_key = prof_key
        return base

    def _public_llm_payload(llm_cfg: LlmConfig) -> dict[str, Any]:
        resolved_key = llm_cfg.resolved_api_key()
        active_llm = bool(llm_cfg.enabled and (resolved_key or llm_cfg.provider == "ollama"))
        profiles_raw = _load_llm_profiles()
        public_profiles: dict[str, dict[str, Any]] = {}
        all_provs = list(dict.fromkeys(list(LLM_PRESETS.keys()) + list(profiles_raw.keys()) + [llm_cfg.provider]))
        for prov in all_provs:
            preset = LLM_PRESETS.get(prov) or {}
            saved_p = profiles_raw.get(prov) if isinstance(profiles_raw.get(prov), dict) else {}
            if prov == llm_cfg.provider and not saved_p:
                p_url = llm_cfg.resolved_base_url()
                p_model = llm_cfg.resolved_model()
                p_key = llm_cfg.api_key
                p_timeout = llm_cfg.timeout_sec
            else:
                p_url = str(saved_p.get("base_url") or preset.get("base_url") or "")
                p_model = str(saved_p.get("model") or preset.get("model") or "")
                p_key = str(saved_p.get("api_key") or "")
                p_timeout = int(saved_p.get("timeout_sec") or llm_cfg.timeout_sec or 25)
            public_profiles[prov] = {
                "base_url": p_url,
                "model": p_model,
                "has_api_key": bool(p_key),
                "api_key_masked": mask_api_key(p_key),
                "timeout_sec": p_timeout,
            }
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
            "profiles": public_profiles,
        }

    @app.get("/api/ai/config")
    def get_ai_config() -> dict[str, Any]:
        return _public_llm_payload(_resolve_llm_config())

    @app.post("/api/ai/config")
    def update_ai_config(req: LlmConfigUpdateRequest) -> dict[str, Any]:
        prev = _resolve_llm_config()
        profiles = _load_llm_profiles()
        prev_prov = (prev.provider or "deepseek").strip().lower()
        target_prov = (req.provider or "deepseek").strip().lower()

        # Preserve previous provider's existing profile if not yet recorded in llm_profiles
        if prev_prov and prev_prov not in profiles and (prev.api_key or prev.base_url or prev.model):
            profiles[prev_prov] = {
                "base_url": prev.base_url,
                "model": prev.model,
                "api_key": prev.api_key,
                "timeout_sec": prev.timeout_sec,
            }

        target_saved = profiles.get(target_prov) if isinstance(profiles.get(target_prov), dict) else {}
        if req.clear_api_key:
            new_key = ""
        elif req.api_key.strip():
            new_key = req.api_key.strip()
        elif target_saved.get("api_key"):
            new_key = str(target_saved.get("api_key") or "").strip()
        elif target_prov == prev_prov:
            new_key = prev.api_key
        else:
            new_key = ""

        preset = LLM_PRESETS.get(target_prov) or {}
        clean_url = (req.base_url or target_saved.get("base_url") or preset.get("base_url") or "https://api.deepseek.com/v1").strip().rstrip("/")
        if clean_url.lower().endswith("/chat/completions"):
            clean_url = clean_url[: -len("/chat/completions")].rstrip("/")
        clean_model = (req.model or target_saved.get("model") or preset.get("model") or "deepseek-flash").strip()
        clean_timeout = max(8, min(req.timeout_sec, 60))

        updated = LlmConfig(
            enabled=req.enabled,
            provider=target_prov,
            base_url=clean_url,
            model=clean_model,
            api_key=new_key,
            timeout_sec=clean_timeout,
        )
        profiles[target_prov] = {
            "base_url": clean_url,
            "model": clean_model,
            "api_key": new_key,
            "timeout_sec": clean_timeout,
        }
        db.set_setting("llm_profiles", profiles)
        db.set_setting("llm_config", updated.model_dump())
        return _public_llm_payload(updated)

    @app.post("/api/ai/test")
    def test_ai_connection() -> dict[str, Any]:
        import time as _time
        import requests as _req

        llm_cfg = _resolve_llm_config()
        api_key = llm_cfg.resolved_api_key()
        if not api_key and llm_cfg.provider != "ollama":
            return {"ok": False, "error": f"当前服务商（{llm_cfg.provider}）尚未配置 API Key，请先填写 sk- 密钥"}

        endpoint, headers, payload, timeout = build_llm_chat_payload(
            llm_cfg,
            [
                {"role": "system", "content": "只输出合法 JSON 对象：{\"status\":\"ok\"}"},
                {"role": "user", "content": "ping"},
            ],
            max_tokens=256,
            temperature=0.0,
            json_mode=True,
        )
        t0 = _time.monotonic()
        try:
            resp = _req.post(endpoint, headers=headers, json=payload, timeout=min(timeout, 30))
            parsed = parse_llm_json_response(resp)
            elapsed = round(_time.monotonic() - t0, 2)
            return {
                "ok": True,
                "provider": llm_cfg.provider,
                "model": llm_cfg.resolved_model(),
                "endpoint": endpoint,
                "elapsed_sec": elapsed,
                "reply": parsed,
            }
        except Exception as exc:
            elapsed = round(_time.monotonic() - t0, 2)
            return {
                "ok": False,
                "provider": llm_cfg.provider,
                "model": llm_cfg.resolved_model(),
                "endpoint": endpoint,
                "elapsed_sec": elapsed,
                "error": f"{exc.__class__.__name__}: {str(exc)[:180]}",
            }

    @app.post("/api/ai/analyze-stock")
    def analyze_stock_endpoint(req: DeepAuditRequest) -> dict[str, Any]:
        norm_code = re.sub(r"[^0-9]", "", req.code)[-6:]
        if len(norm_code) != 6:
            raise HTTPException(status_code=400, detail="请输入 6 位股票代码")

        report = db.get_report(req.report_id) if req.report_id else db.get_latest_report()
        if report is None:
            raise HTTPException(status_code=404, detail="未找到扫描报告，请先执行一次个股扫描")

        pool = report.buyable_picks + report.core_dragons + report.benchmarks + report.popularity_leaders + report.rally_leaders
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

        brief = analyze_stock_dragon_catalysts(
            report=report,
            llm_cfg=llm_cfg,
            macro_backdrop=db.get_macro_backdrop(),
        )
        apply_dragon_brief_to_report(report, brief)
        if brief.stock_verdicts:
            try:
                db.upsert_cached_purity(
                    [
                        {
                            "code": v.code,
                            "authenticity_grade": v.authenticity_grade,
                            "catalyst_level": v.catalyst_level,
                            "logic_score_delta": v.logic_score_delta,
                            "thesis": v.thesis,
                            "source_mode": "llm" if brief.mode == "llm" else "rule",
                            "trade_date": report.trade_date,
                        }
                        for v in brief.stock_verdicts
                    ]
                )
            except Exception:
                pass
        if brief.mode == "llm" and (brief.theme_reliability_verdicts or brief.subchain_bias):
            try:
                db.save_llm_theme_macro_cache(
                    {
                        "trade_date": report.trade_date,
                        "model_name": brief.model_name,
                        "macro_environment_summary": brief.macro_environment_summary,
                        "theme_reliability_verdicts": brief.theme_reliability_verdicts,
                        "subchain_bias": brief.subchain_bias,
                    }
                )
            except Exception:
                pass
        reconcile_unified_identity_and_t1_action(report)
        apply_daily_focus_lock_to_report(report, db, save_lock=True, manual_only=True)
        db.save_report(report)
        return {
            "brief": brief.model_dump(),
            "report": report.model_dump(),
            "active_llm": active_llm,
            "cached": False,
        }

    @app.get("/api/stock/macro-backdrop")
    def get_stock_macro_backdrop() -> dict[str, Any]:
        saved = db.get_macro_backdrop()
        llm_cache = db.get_llm_theme_macro_cache(ttl_days=3)
        return {
            "preset": saved["preset"],
            "custom_note": saved["custom_note"],
            "presets": [
                {
                    "id": v["id"],
                    "label": v["label"],
                    "short_label": v["short_label"],
                    "description": v["description"],
                }
                for v in MACRO_BACKDROP_PRESETS.values()
            ],
            "llm_macro_cache": llm_cache,
        }

    @app.post("/api/stock/macro-backdrop")
    def update_stock_macro_backdrop(req: MacroBackdropUpdateRequest) -> dict[str, Any]:
        preset_id = (req.preset or "auto").strip()
        if preset_id not in MACRO_BACKDROP_PRESETS:
            raise HTTPException(status_code=400, detail=f"不支持的宏观预设: {preset_id}")
        saved = db.save_macro_backdrop(preset=preset_id, custom_note=req.custom_note)
        return {
            "ok": True,
            "preset": saved["preset"],
            "custom_note": saved["custom_note"],
            "preset_label": MACRO_BACKDROP_PRESETS[preset_id]["short_label"],
            "summary": MACRO_BACKDROP_PRESETS[preset_id]["summary"],
        }

    @app.post("/api/stock/focus-lock")
    def update_stock_focus_lock(req: StockFocusLockRequest) -> dict[str, Any]:
        report = db.get_report(req.report_id) if req.report_id else db.get_latest_report()
        if report is None:
            raise HTTPException(status_code=404, detail="未找到个股扫描报告，请先执行一次个股扫描")

        action = (req.action or "pin").strip().lower()
        clean_code = re.sub(r"[^0-9]", "", req.code or "")[-6:]
        lock_state = db.get_daily_focus_lock(report.trade_date, report.data_source)
        prev_codes: list[str] = list(lock_state.get("codes") or [])
        manual_codes: list[str] = list(lock_state.get("manual_codes") or [])
        notes: dict[str, str] = dict(lock_state.get("notes") or {})

        if action == "reset":
            prev_codes = []
            manual_codes = []
            notes = {}
        elif action == "pin":
            if len(clean_code) != 6:
                raise HTTPException(status_code=400, detail="请提供有效的 6 位股票代码")
            if clean_code not in {c.code for c in report.buyable_picks}:
                raise HTTPException(status_code=404, detail=f"当前扫描报告候选池中未找到 {clean_code}")
            manual_codes = [clean_code] + [x for x in manual_codes if x != clean_code]
            manual_codes = manual_codes[:3]
            if clean_code not in prev_codes:
                prev_codes = [clean_code] + prev_codes
        elif action == "unpin":
            if len(clean_code) != 6:
                raise HTTPException(status_code=400, detail="请提供有效的 6 位股票代码")
            manual_codes = [x for x in manual_codes if x != clean_code]
            prev_codes = [x for x in prev_codes if x != clean_code]
            notes.pop(clean_code, None)
        else:
            raise HTTPException(status_code=400, detail="action 必须为 pin / unpin / reset")

        db.save_daily_focus_lock(report.trade_date, report.data_source, prev_codes, manual_codes, notes)
        apply_daily_focus_lock_to_report(report, db, save_lock=True, manual_only=True)
        db.save_report(report)
        updated_lock = db.get_daily_focus_lock(report.trade_date, report.data_source)
        return {
            "report": report.model_dump(),
            "locked_focus_codes": report.locked_focus_codes,
            "manual_codes": updated_lock.get("manual_codes") or [],
        }

    return app
