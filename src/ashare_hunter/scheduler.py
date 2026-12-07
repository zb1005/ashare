from __future__ import annotations

from datetime import datetime, timedelta, timezone
import time

from ashare_hunter.config import StrategyConfig
from ashare_hunter.data.live_provider import LiveMarketDataProvider
from ashare_hunter.data.mock_provider import MockMarketDataProvider
from ashare_hunter.engine.scanner import TechLeaderScanner
from ashare_hunter.models import SessionType
from ashare_hunter.reporting import save_html_report, save_markdown_report, send_notifications
from ashare_hunter.storage.cache_db import HunterDatabase

CHINA_TZ = timezone(timedelta(hours=8))


def is_trading_weekday(dt: datetime) -> bool:
    """Return True on Monday-Friday (China timezone)."""
    return dt.weekday() < 5


def run_scheduled_job(
    config: StrategyConfig,
    session: SessionType,
    *,
    use_mock: bool = False,
) -> str:
    db = HunterDatabase(config.resolve_path(config.app.db_path))
    provider = MockMarketDataProvider() if use_mock else LiveMarketDataProvider(config, db=db)
    scanner = TechLeaderScanner(config, provider, db=db)
    report = scanner.run_scan(session=session, save_to_db=True)

    reports_dir = config.resolve_path(config.app.reports_dir)
    if config.scheduler.auto_export_markdown:
        save_markdown_report(report, reports_dir)
    if config.scheduler.auto_export_html:
        save_html_report(report, reports_dir)
    if config.scheduler.auto_notify:
        try:
            send_notifications(report, config)
        except Exception as exc:
            print(f"[WARN] Webhook notification failed: {exc}")

    return report.report_id


def run_scheduler_loop(config: StrategyConfig, *, use_mock: bool = False) -> None:
    """Run blocking Beijing-time trading-day scheduler for 11:32 midday & 15:05 close scans."""
    midday_hm = config.scheduler.midday_time.strip()
    close_hm = config.scheduler.close_time.strip()
    executed_keys: set[str] = set()

    print(
        f"[A-Share Tech Leader Scheduler] Started (Asia/Shanghai). "
        f"Midday={midday_hm}, Close={close_hm}. Press Ctrl+C to exit."
    )

    while True:
        now = datetime.now(CHINA_TZ)
        if is_trading_weekday(now):
            day_str = now.strftime("%Y-%m-%d")
            hm = now.strftime("%H:%M")
            for target_hm, sess in [(midday_hm, SessionType.MIDDAY), (close_hm, SessionType.CLOSE)]:
                key = f"{day_str}:{sess.value}"
                if hm == target_hm and key not in executed_keys:
                    executed_keys.add(key)
                    print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')}] Running {sess.value} scan...")
                    try:
                        rid = run_scheduled_job(config, sess, use_mock=use_mock)
                        print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')}] Completed report {rid}")
                    except Exception as exc:
                        print(f"[ERROR] Scheduled {sess.value} scan failed: {exc}")
        time.sleep(20)
