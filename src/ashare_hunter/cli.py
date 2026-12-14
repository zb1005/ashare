from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

import uvicorn

from ashare_hunter.config import load_config
from ashare_hunter.data.live_provider import LiveMarketDataProvider
from ashare_hunter.data.mock_provider import MockMarketDataProvider
from ashare_hunter.engine.scanner import TechLeaderScanner
from ashare_hunter.models import ScanReport, SessionType
from ashare_hunter.reporting import (
    save_html_report,
    save_markdown_report,
    send_notifications,
)
from ashare_hunter.scheduler import run_scheduler_loop
from ashare_hunter.storage.cache_db import HunterDatabase
from ashare_hunter.web.app import create_app

CHINA_TZ = timezone(timedelta(hours=8))


def _auto_detect_session() -> SessionType:
    now = datetime.now(CHINA_TZ)
    hm = now.hour * 100 + now.minute
    if 830 <= hm < 932:
        return SessionType.AUCTION
    if 932 <= hm < 1415:
        return SessionType.MIDDAY
    if 1415 <= hm < 1458:
        return SessionType.TAIL
    return SessionType.CLOSE


def _print_console_summary(report: ScanReport) -> None:
    s = report.sentiment
    print("=" * 88)
    print(f"A股科技主线龙头扫描 | {report.trade_date} {report.session_label} | 数据源: {report.data_source}")
    print("=" * 88)
    if report.indices:
        idx_line = "  ".join(f"{ix.name} {ix.price:.2f}({ix.pct_chg:+.2f}%)" for ix in report.indices[:4])
        print(f"核心指数: {idx_line}")
    print(f"市场情绪: {s.score:.1f}分 [{s.stage}] | 涨停 {s.zt_count} / 炸板 {s.zb_count}({s.broken_rate_pct:.1f}%) / 跌停 {s.dt_count} | 最高 {s.max_lbc}板 | 昨板溢价 {s.yzt_avg_premium_pct:+.2f}%")
    print(f"仓位建议: {s.position_advice}")
    print("-" * 88)
    print("科技主线热度:")
    for t in report.themes:
        mark = "★主线" if t.is_mainline else "  轮动"
        reps = "、".join(t.top_stocks[:3]) if t.top_stocks else "-"
        print(f"  {mark}  {t.theme_name:<8} 热度 {t.heat_score:>5.1f} | 涨停 {t.zt_count:>2} | 强势 {t.strong_count:>2} | 均涨 {t.avg_pct_chg:+6.2f}% | {reps}")

    print("-" * 88)
    print(f"精选可买入核心标的 (共 {len(report.buyable_picks)} 只):")
    if not report.buyable_picks:
        print("  (当前风控与主线筛选下无理想买点，建议轻仓观望)")
    for idx, c in enumerate(report.buyable_picks[:12], 1):
        pop = f"人气#{c.popularity_rank:<3}" if c.popularity_rank else "大资金   "
        print(
            f"  {idx:>2}. {c.name:<6}({c.code}) [{c.primary_theme_name:<5}] {c.leader_role:<5} | {c.buy_strategy:<8} | "
            f"{c.price:>7.2f} ({c.pct_chg:+6.2f}%) | 额{c.amount_yi:>5.1f}亿 | {pop} | 综合{c.score.composite_score:>5.1f}(人{c.score.popularity_score:>4.0f}/领{c.score.rally_score:>4.0f})"
        )

    if report.benchmarks:
        print("-" * 88)
        print("板块情绪风向标 (一字/封死买不到，作主线情绪锚定):")
        for b in report.benchmarks[:5]:
            print(f"  - {b.name}({b.code}) [{b.primary_theme_name}] {b.limit_up_days}连板 封单{b.seal_amount_yi:.2f}亿 | {b.unbuyable_reason}")
    print("=" * 88)


def cmd_scan(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    db = HunterDatabase(cfg.resolve_path(cfg.app.db_path))
    provider = MockMarketDataProvider() if args.mock else LiveMarketDataProvider(cfg, db=db)
    scanner = TechLeaderScanner(cfg, provider, db=db)

    session = _auto_detect_session() if args.session == "auto" else SessionType(args.session)
    board_overrides: dict[str, bool] = {}
    if args.main_only:
        board_overrides = {
            "allow_main_board": True,
            "allow_chinext": False,
            "allow_star_market": False,
            "allow_bse": False,
        }
    elif args.no_star:
        board_overrides["allow_star_market"] = False

    theme_filter = [t.strip() for t in args.themes.split(",") if t.strip()] if args.themes else None
    report = scanner.run_scan(
        session=session,
        trade_date=args.date,
        theme_filter=theme_filter,
        board_overrides=board_overrides or None,
        save_to_db=not args.no_save,
    )

    _print_console_summary(report)

    reports_dir = Path(args.output_dir) if args.output_dir else cfg.resolve_path(cfg.app.reports_dir)
    if not args.no_export:
        md_path = save_markdown_report(report, reports_dir)
        html_path = save_html_report(report, reports_dir)
        print(f"Markdown 研报已导出: {md_path}")
        print(f"HTML 独立报告已导出: {html_path}")

    if args.notify:
        sent = send_notifications(report, cfg)
        print(f"Webhook 推送结果: {', '.join(sent) if sent else '未配置 Webhook，跳过'}")

    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    app = create_app(cfg)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def cmd_schedule(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    run_scheduler_loop(cfg, use_mock=args.mock)
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    db = HunterDatabase(cfg.resolve_path(cfg.app.db_path))
    rows = db.list_reports(limit=args.limit)
    if not rows:
        print("暂无历史复盘存档。")
        return 0
    print(f"{'Report ID':<28} {'交易日':<12} {'时段':<8} {'情绪':<12} {'主线':<10} {'可买数':<6}")
    print("-" * 82)
    for r in rows:
        sess = "竞价" if r["session"] == "auction" else ("午盘" if r["session"] == "midday" else "收盘")
        mood = f"{r['mood_score']:.1f}({r['mood_stage']})"
        print(f"{r['report_id']:<28} {r['trade_date']:<12} {sess:<8} {mood:<12} {r['top_theme']:<10} {r['buyable_count']:<6}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ashare-hunter",
        description="A股科技主线龙头选股与竞价/午盘/收盘复盘系统（AI / 国产替代 / 华为生态）",
    )
    parser.add_argument("--config", default=None, help="自定义策略配置文件路径（默认 config/strategy.yaml）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="执行一次竞价、午盘或全天收盘科技龙头扫描")
    p_scan.add_argument("--session", choices=["auto", "auction", "midday", "close"], default="auto", help="扫描模式：auto/auction(竞价9:25)/midday(午盘)/close(收盘)")
    p_scan.add_argument("--date", default=None, help="可选交易日 YYYYMMDD，默认自动探测最新交易日")
    p_scan.add_argument("--themes", default=None, help="限定主线 ID，逗号分隔（ai,domestic_sub,huawei,frontier_tech）")
    p_scan.add_argument("--main-only", action="store_true", help="仅筛选主板 10%% 标的（适合无双创权限账户）")
    p_scan.add_argument("--no-star", action="store_true", help="排除科创板 688 标的")
    p_scan.add_argument("--mock", action="store_true", help="使用离线模拟行情测试完整流程")
    p_scan.add_argument("--output-dir", default=None, help="自定义 Markdown/HTML 报告输出目录")
    p_scan.add_argument("--no-export", action="store_true", help="不导出 Markdown/HTML 文件")
    p_scan.add_argument("--no-save", action="store_true", help="不写入本地 SQLite 历史存档")
    p_scan.add_argument("--notify", action="store_true", help="推送摘要至已配置的飞书/钉钉/企微 Webhook")
    p_scan.set_defaults(func=cmd_scan)

    p_serve = sub.add_parser("serve", help="启动 Web 复盘终端服务")
    p_serve.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    p_serve.add_argument("--port", type=int, default=8000, help="监听端口（默认 8000）")
    p_serve.set_defaults(func=cmd_serve)

    p_sched = sub.add_parser("schedule", help="启动交易日自动定时扫描守护（11:32 午盘 / 15:05 收盘）")
    p_sched.add_argument("--mock", action="store_true", help="使用离线模拟源运行调度器")
    p_sched.set_defaults(func=cmd_schedule)

    p_hist = sub.add_parser("history", help="查看本地 SQLite 历史复盘存档列表")
    p_hist.add_argument("--limit", type=int, default=20, help="显示条数")
    p_hist.set_defaults(func=cmd_history)

    p_etf = sub.add_parser("etf", help="扫描全市场主流板块规模第一 ETF 并输出右侧/左侧波段买点")
    p_etf.add_argument("--etf-config", default=None, help="自定义 ETF 板块配置文件路径（默认 config/etf_sectors.yaml）")
    p_etf.add_argument("--category", default=None, help="限定大类，逗号分隔（宽基指数,科技主线,制造医药,金融消费红利,黄金跨境）")
    p_etf.add_argument("--mock", action="store_true", help="使用离线模拟 ETF 行情测试完整流程")
    p_etf.add_argument("--add-watch", default=None, help="添加自选 ETF 代码（如 512480，多只用逗号分隔）")
    p_etf.add_argument("--remove-watch", default=None, help="移除自选 ETF 代码（如 512480）")
    p_etf.add_argument("--output-dir", default=None, help="自定义 Markdown/HTML 报告输出目录")
    p_etf.add_argument("--no-export", action="store_true", help="不导出 Markdown/HTML 文件")
    p_etf.add_argument("--no-save", action="store_true", help="不写入本地 SQLite 历史存档")
    p_etf.set_defaults(func=cmd_etf)

    p_watch = sub.add_parser("watch", help="盘中实时盯盘与即时操作指导（基于午盘/收盘选出标的）")
    p_watch.add_argument("--interval", type=int, default=10, help="自动刷新间隔秒数（默认 10 秒）")
    p_watch.add_argument("--import-latest", action="store_true", help="启动前自动导入最新一次午盘/收盘选股结果")
    p_watch.add_argument("--once", action="store_true", help="仅刷新一次并退出")
    p_watch.add_argument("--simulate", action="store_true", help="使用盘中演练模式（休市也可体验信号触发）")
    p_watch.add_argument("--notify", action="store_true", help="触发买点或破位警报时自动推送至已配置 Webhook")
    p_watch.set_defaults(func=cmd_watch)

    p_team = sub.add_parser("team", help="跟踪 A 股国家队核心控盘宽基 ETF 份额变动与盘中护盘指纹")
    p_team.add_argument("--team-config", default=None, help="自定义国家队 ETF 配置文件路径（默认 config/national_team.yaml）")
    p_team.add_argument("--mock", action="store_true", help="使用离线模拟数据（无网络环境测试）")
    p_team.add_argument("--output-dir", default=None, help="自定义 Markdown/HTML 报告输出目录")
    p_team.add_argument("--no-export", action="store_true", help="不导出 Markdown/HTML 文件")
    p_team.add_argument("--no-save", action="store_true", help="不写入本地 SQLite 历史存档")
    p_team.set_defaults(func=cmd_team)

    p_etft = sub.add_parser("etf-t", help="ETF 日内做T实时跟踪与时机提醒（支持自选添加、正T/反T信号与 Webhook 推送）")
    p_etft.add_argument("--add", default=None, help="添加自选做T ETF 代码（6位，逗号分隔，如 512480,588000,513180）")
    p_etft.add_argument("--remove", default=None, help="移出做T ETF 代码（逗号分隔）")
    p_etft.add_argument("--import-watch", action="store_true", help="从「ETF 波段自选」池一键导入到做T跟踪池")
    p_etft.add_argument("--interval", type=int, default=10, help="自动刷新间隔秒数（默认 10 秒）")
    p_etft.add_argument("--once", action="store_true", help="仅刷新一次并退出")
    p_etft.add_argument("--simulate", action="store_true", help="演练模拟模式（休市时段也可体验正T低吸/反T高抛提醒）")
    p_etft.add_argument("--mock", action="store_true", help="使用离线模拟 ETF 行情")
    p_etft.add_argument("--notify", action="store_true", help="触发做T时机时实时推送至飞书/钉钉/企微 Webhook")
    p_etft.set_defaults(func=cmd_etf_t)

    return parser


def cmd_team(args: argparse.Namespace) -> int:
    from ashare_hunter.national_team.analyzer import NationalTeamAnalyzer
    from ashare_hunter.national_team.models import load_national_team_config
    from ashare_hunter.national_team.provider import LiveNationalTeamProvider, MockNationalTeamProvider
    from ashare_hunter.national_team.reporting import save_national_team_html, save_national_team_markdown

    cfg = load_config(args.config)
    nt_cfg = load_national_team_config(args.team_config)
    db = HunterDatabase(cfg.resolve_path(cfg.app.db_path))
    provider = (
        MockNationalTeamProvider()
        if args.mock
        else LiveNationalTeamProvider(db=db, max_workers=min(cfg.app.max_workers, 10), timeout=cfg.app.request_timeout_sec)
    )
    analyzer = NationalTeamAnalyzer(nt_cfg, provider, db=db)
    report = analyzer.run_scan(save_to_db=not args.no_save)

    print("=" * 112)
    print(
        f"A股国家队宽基ETF动向追踪 | {report.trade_date} (官方份额基准: {report.latest_share_date}) | "
        f"综合姿态: {report.stance_label} ({report.stance_score:+.0f}) | 风格: {report.style_bias}"
    )
    print(
        f"预估总仓位占比: {report.est_position_ratio_pct:.1f}% "
        f"(较上日 {report.est_position_delta_1d_pct:+.1f}% / 近10日 {report.est_position_delta_10d_pct:+.1f}%) | "
        f"大盘 {report.large_cap_position_pct:.1f}% / 中小盘 {report.small_growth_position_pct:.1f}% | "
        f"剩余弹药 {report.remaining_ammo_pct:.1f}%"
    )
    print("=" * 112)
    for note in report.summary_notes:
        print(f"  * {note}")
    print(f"  * 择时建议: {report.timing_advice}")
    print("-" * 112)
    print(f"{'代码':<8} {'名称':<14} {'指数':<7} {'仓位':>6} {'机构':>6} {'规模':>7} {'1日净流':>8} {'5日净流':>8} {'较季末份额':>9} {'量比':>6} {'尾盘30m':>7} {'盘中指纹':<10} {'趋势'}")
    print("-" * 112)
    for e in report.etfs:
        inst_s = f"{e.inst_hold_pct:>5.1f}%" if e.inst_hold_pct > 0 else "     -"
        pos_s = f"{e.est_position_pct:>5.1f}%" if e.est_position_pct > 0 else "     -"
        tail_s = f"{e.tail_30m_vol_pct:>5.1f}%" if e.tail_30m_vol_pct > 0 else "     -"
        print(
            f"{e.code:<8} {e.name[:12]:<14} {e.index_group:<7} {pos_s:>6} {inst_s:>6} {e.scale_yi:>6.0f}亿 "
            f"{e.est_flow_1d_yi:>+7.1f}亿 {e.est_flow_5d_yi:>+7.1f}亿 {e.since_quarter_delta_shares_yi:>+7.1f}亿份 "
            f"{e.vol_ratio_20d:>5.2f}x {tail_s:>7} {e.intraday_signal:<10} {e.position_trend}"
        )
    print("=" * 112)

    if not args.no_export:
        reports_dir = Path(args.output_dir) if args.output_dir else cfg.resolve_path(cfg.app.reports_dir)
        md_path = save_national_team_markdown(report, reports_dir)
        html_path = save_national_team_html(report, reports_dir)
        print(f"国家队动向 Markdown 报告已导出: {md_path}")
        print(f"国家队动向 HTML 独立报告已导出: {html_path}")
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    import time

    from ashare_hunter.monitor.copilot import IntradayMonitorService, build_watch_items_from_report

    cfg = load_config(args.config)
    db = HunterDatabase(cfg.resolve_path(cfg.app.db_path))

    if args.import_latest or not db.list_watchlist():
        latest = db.get_latest_report()
        if latest is not None:
            existing = {x.code: x for x in db.list_watchlist()}
            items = build_watch_items_from_report(latest, preserve_holdings=existing)
            db.upsert_watch_items(items, replace_all=True)
            print(f"已自动导入盯盘计划：{latest.trade_date} {latest.session_label}（共 {len(items)} 只标的）")

    svc = IntradayMonitorService(cfg, db=db)
    step = 1
    while True:
        tick = svc.tick(simulate=args.simulate, sim_step=step, notify_webhook=args.notify)
        print("=" * 100)
        print(
            f"盘中实时盯盘 | {tick.tick_time} | 时段: {tick.market_phase} | "
            f"风向标: {tick.benchmark_health} | 触发买点: {tick.stats.get('buy_now', 0)} | "
            f"准备: {tick.stats.get('ready', 0)} | 警报/放弃: {tick.stats.get('abort', 0)}"
        )
        print(f"风向标状态: {tick.benchmark_summary}")
        print("-" * 100)
        for item in tick.items:
            w = item.watch
            hold_tag = f"[持仓{item.pnl_pct:+.1f}%]" if w.holding and item.pnl_pct is not None else ""
            print(
                f"  [{item.signal_label:<10}] {w.name:<6}({w.code}) {hold_tag} 现价 {item.price:>6.2f}({item.pct_chg:+6.2f}%) "
                f"均价 {item.live_vwap:>6.2f}({item.vwap_diff_pct:+5.2f}%) 额{item.amount_yi:>5.1f}亿({item.volume_status_label})"
            )
            print(f"      -> {item.guidance}")
        if tick.new_alerts:
            print("-" * 100)
            print("★ 新触发即时提醒:")
            for a in tick.new_alerts:
                print(f"  [{a.timestamp}] {a.title}: {a.message}")
        print("=" * 100)
        if args.once:
            break
        step += 1
        time.sleep(max(3, args.interval))
    return 0


def cmd_etf(args: argparse.Namespace) -> int:
    from datetime import datetime, timedelta, timezone
    import re

    from ashare_hunter.etf.models import EtfWatchlistItem, load_etf_config
    from ashare_hunter.etf.provider import LiveEtfDataProvider, MockEtfDataProvider
    from ashare_hunter.etf.reporting import save_etf_html_report, save_etf_markdown_report
    from ashare_hunter.etf.swing_engine import EtfSwingScanner

    cfg = load_config(args.config)
    etf_cfg = load_etf_config(args.etf_config)
    db = HunterDatabase(cfg.resolve_path(cfg.app.db_path))

    if getattr(args, "add_watch", None):
        now_s = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
        for raw in str(args.add_watch).split(","):
            code = re.sub(r"[^0-9]", "", raw)[-6:]
            if len(code) == 6:
                db.upsert_etf_watchlist(EtfWatchlistItem(code=code, added_at=now_s))
                print(f"已添加自选 ETF: {code}")
    if getattr(args, "remove_watch", None):
        for raw in str(args.remove_watch).split(","):
            code = re.sub(r"[^0-9]", "", raw)[-6:]
            if len(code) == 6:
                db.remove_etf_watchlist(code)
                print(f"已移出自选 ETF: {code}")

    provider = (
        MockEtfDataProvider()
        if args.mock
        else LiveEtfDataProvider(db=db, max_workers=cfg.app.max_workers, timeout=cfg.app.request_timeout_sec)
    )
    scanner = EtfSwingScanner(etf_cfg, provider, db=db)
    categories = [x.strip() for x in args.category.split(",") if x.strip()] if args.category else None
    report = scanner.run_scan(categories=categories, save_to_db=not args.no_save)

    print("=" * 98)
    print(f"全市场规模第一 ETF 波段扫描 | {report.trade_date} | 覆盖 {report.total_sectors} 个主流板块 | 自选 {len(report.watchlist_etfs)} 只 | 数据源: {report.data_source}")
    print("=" * 98)
    for note in report.summary_notes:
        print(f"  * {note}")
    print("-" * 98)
    print(f"{'板块':<10} {'规模第一ETF':<16} {'代码':<8} {'规模':>7} {'现价':>7} {'今日':>7} {'20日':>7} {'60日位':>6} {'RSI':>5} {'波段信号':<10} {'参考买点':<15} {'波段分':>5}")
    print("-" * 98)
    for c in report.all_etfs:
        m, p = c.metrics, c.plan
        bz = f"{p.buy_zone_low:.3f}~{p.buy_zone_high:.3f}"
        star = "★" if c.is_watchlist else " "
        print(
            f"{star}{c.sector_name:<9} {c.name[:12]:<14} {c.code:<8} {c.scale_yi:>6.0f}亿 {c.price:>7.3f} "
            f"{c.pct_chg:>+6.2f}% {m.ret_20d_pct:>+6.1f}% {m.pos_60d_pct:>5.0f}% {m.rsi14:>5.0f} "
            f"{p.signal_label:<10} {bz:<15} {c.score.swing_score:>5.1f}"
        )
    print("=" * 98)

    if not args.no_export:
        reports_dir = Path(args.output_dir) if args.output_dir else cfg.resolve_path(cfg.app.reports_dir)
        md_path = save_etf_markdown_report(report, reports_dir)
        html_path = save_etf_html_report(report, reports_dir)
        print(f"ETF Markdown 日报已导出: {md_path}")
        print(f"ETF HTML 独立报告已导出: {html_path}")
    return 0


def cmd_etf_t(args: argparse.Namespace) -> int:
    import re
    import time

    from ashare_hunter.etf.provider import LiveEtfDataProvider, MockEtfDataProvider
    from ashare_hunter.etf_t.engine import EtfTMonitorService, build_etf_t_watch_item

    cfg = load_config(args.config)
    db = HunterDatabase(cfg.resolve_path(cfg.app.db_path))
    provider = (
        MockEtfDataProvider()
        if args.mock
        else LiveEtfDataProvider(db=db, max_workers=min(cfg.app.max_workers, 12), timeout=cfg.app.request_timeout_sec)
    )

    if getattr(args, "add", None):
        for raw in re.split(r"[,，;；\s]+", str(args.add)):
            if not raw.strip():
                continue
            try:
                it = build_etf_t_watch_item(raw.strip(), provider=provider)
                db.upsert_etf_t_watch_items([it], replace_all=False)
                t_badge = "T+0回转" if it.t0_eligible else "T+1需底仓"
                print(f"已添加自选做T ETF: {it.name}({it.code}) [{t_badge}] 14日ATR={it.atr14_pct:.2f}%")
            except Exception as exc:
                print(f"添加 {raw} 失败: {exc}")

    if getattr(args, "remove", None):
        for raw in re.split(r"[,，;；\s]+", str(args.remove)):
            code = re.sub(r"[^0-9]", "", raw)[-6:]
            if len(code) == 6:
                db.remove_etf_t_watch_item(code)
                print(f"已移出做T ETF: {code}")

    if getattr(args, "import_watch", False):
        existing = {x.code for x in db.list_etf_t_watchlist()}
        for w in db.list_etf_watchlist():
            if w.code in existing:
                continue
            try:
                it = build_etf_t_watch_item(w.code, provider=provider)
                db.upsert_etf_t_watch_items([it], replace_all=False)
                print(f"已从自选导入做T池: {it.name}({it.code})")
            except Exception as exc:
                print(f"导入 {w.code} 失败: {exc}")

    svc = EtfTMonitorService(cfg, db=db, etf_provider=provider)
    step = 1
    while True:
        tick = svc.tick(
            simulate=args.simulate,
            sim_step=step,
            source="mock" if args.mock else "live",
            notify_webhook=args.notify,
        )
        st = tick.stats
        print("=" * 108)
        print(
            f"ETF 做T实时跟踪 | {tick.tick_time} | {tick.t_window_label} | "
            f"跟踪 {st.get('total', 0)} 只 | 正T低吸 {st.get('buy_t', 0)} | 反T高抛 {st.get('sell_t', 0)} | 闭环兑现 {st.get('close_t', 0)}"
        )
        print("-" * 108)
        if not tick.items:
            print("  当前做T自选池为空，可使用 --add 512480,588000,513180 或 --import-watch 添加 ETF。")
        for s in tick.items:
            w = s.watch
            t_tag = "T+0" if w.t0_eligible else "T+1"
            leg_tag = f"[{w.active_leg}@{w.active_leg_price:.3f} {s.active_leg_net_pct:+.2f}%]" if w.active_leg and s.active_leg_net_pct is not None else ""
            print(
                f"  [{s.action_verb:<4}] {w.name[:10]:<10}({w.code}·{t_tag}) {leg_tag} "
                f"现价 {s.price:>6.3f}({s.pct_chg:+6.2f}%) 均价 {s.live_vwap:>6.3f}({s.vwap_diff_pct:+5.2f}%) "
                f"RSI6 {s.intraday_rsi6:>4.0f} 布林 {s.intraday_boll_pos_pct:>4.0f}% | {s.single_side_regime}"
            )
            print(f"      -> {s.guidance}")
        if tick.new_alerts:
            print("-" * 108)
            print("★ 新触发做T时机提醒:")
            for a in tick.new_alerts:
                print(f"  [{a.timestamp}] {a.title}: {a.message}")
        print("=" * 108)
        if args.once:
            break
        step += 1
        time.sleep(max(3, args.interval))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
