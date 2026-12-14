from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from ashare_hunter.etf.models import EtfMeta, EtfScanReport, EtfWatchlistItem
from ashare_hunter.etf_t.models import EtfTAlert, EtfTTradeRecord, EtfTWatchItem
from ashare_hunter.models import ScanReport, StockConcepts
from ashare_hunter.monitor.models import MonitorAlert, WatchItem
from ashare_hunter.national_team.models import EtfHolderMeta, NationalTeamReport


class HunterDatabase:
    """SQLite local store for F10/ETF caches, daily scan snapshots, intraday watchlist, and National Team tracker."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS f10_concepts_cache (
                    code TEXT PRIMARY KEY,
                    boards_json TEXT NOT NULL,
                    highlights_json TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS scan_reports (
                    report_id TEXT PRIMARY KEY,
                    trade_date TEXT NOT NULL,
                    session TEXT NOT NULL,
                    data_source TEXT NOT NULL,
                    generated_at TEXT NOT NULL,
                    mood_score REAL NOT NULL,
                    mood_stage TEXT NOT NULL,
                    top_theme TEXT NOT NULL,
                    buyable_count INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_scan_reports_date_session
                    ON scan_reports(trade_date DESC, generated_at DESC);

                CREATE TABLE IF NOT EXISTS etf_meta_cache (
                    code TEXT PRIMARY KEY,
                    tracking_index TEXT NOT NULL,
                    report_scale_yi REAL NOT NULL,
                    share_yi REAL NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS etf_scan_reports (
                    report_id TEXT PRIMARY KEY,
                    trade_date TEXT NOT NULL,
                    data_source TEXT NOT NULL,
                    generated_at TEXT NOT NULL,
                    sector_count INTEGER NOT NULL,
                    right_buy_count INTEGER NOT NULL,
                    left_buy_count INTEGER NOT NULL,
                    top_sector TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_etf_reports_date
                    ON etf_scan_reports(trade_date DESC, generated_at DESC);

                CREATE TABLE IF NOT EXISTS etf_watchlist (
                    code TEXT PRIMARY KEY,
                    name TEXT NOT NULL DEFAULT '',
                    custom_label TEXT NOT NULL DEFAULT '',
                    added_at TEXT NOT NULL DEFAULT '',
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS intraday_watchlist (
                    code TEXT PRIMARY KEY,
                    is_benchmark INTEGER NOT NULL DEFAULT 0,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS intraday_alerts (
                    alert_id TEXT PRIMARY KEY,
                    created_at INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_intraday_alerts_time
                    ON intraday_alerts(created_at DESC);

                CREATE TABLE IF NOT EXISTS etf_daily_shares (
                    code TEXT NOT NULL,
                    stat_date TEXT NOT NULL,
                    shares_yi REAL NOT NULL,
                    exchange TEXT NOT NULL DEFAULT 'sh',
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (code, stat_date)
                );

                CREATE INDEX IF NOT EXISTS idx_etf_daily_shares_date
                    ON etf_daily_shares(stat_date DESC);

                CREATE TABLE IF NOT EXISTS etf_holder_meta (
                    code TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS national_team_reports (
                    report_id TEXT PRIMARY KEY,
                    trade_date TEXT NOT NULL,
                    latest_share_date TEXT NOT NULL,
                    data_source TEXT NOT NULL,
                    generated_at TEXT NOT NULL,
                    stance_label TEXT NOT NULL,
                    flow_1d_yi REAL NOT NULL,
                    flow_5d_yi REAL NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_nt_reports_date
                    ON national_team_reports(trade_date DESC, generated_at DESC);

                CREATE TABLE IF NOT EXISTS notice_body_cache (
                    art_code TEXT PRIMARY KEY,
                    body_text TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS stock_deep_audits (
                    cache_key TEXT PRIMARY KEY,
                    code TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS historical_zt_pools (
                    trade_date TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS lhb_cache (
                    cache_key TEXT PRIMARY KEY,
                    code TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS daily_focus_locks (
                    lock_key TEXT PRIMARY KEY,
                    trade_date TEXT NOT NULL,
                    data_source TEXT NOT NULL,
                    codes_json TEXT NOT NULL,
                    manual_codes_json TEXT NOT NULL,
                    notes_json TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS stock_purity_cache (
                    code TEXT PRIMARY KEY,
                    authenticity_grade TEXT NOT NULL,
                    catalyst_level TEXT NOT NULL,
                    logic_score_delta REAL NOT NULL,
                    thesis TEXT NOT NULL,
                    source_mode TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS etf_t_watchlist (
                    code TEXT PRIMARY KEY,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS etf_t_alerts (
                    alert_id TEXT PRIMARY KEY,
                    created_at INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_etf_t_alerts_time
                    ON etf_t_alerts(created_at DESC);

                CREATE TABLE IF NOT EXISTS etf_t_trades (
                    trade_id TEXT PRIMARY KEY,
                    trade_date TEXT NOT NULL,
                    code TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    net_profit_yuan REAL NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_etf_t_trades_time
                    ON etf_t_trades(created_at DESC);
                """
            )

    def get_cached_purity(self, codes: list[str], ttl_days: int = 5) -> dict[str, dict[str, Any]]:
        if not codes:
            return {}
        cutoff = int(time.time()) - max(ttl_days, 1) * 86400
        placeholders = ",".join("?" for _ in codes)
        out: dict[str, dict[str, Any]] = {}
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT code, authenticity_grade, catalyst_level, logic_score_delta, thesis, source_mode, trade_date
                FROM stock_purity_cache
                WHERE code IN ({placeholders}) AND updated_at >= ?
                """,
                (*codes, cutoff),
            ).fetchall()
            for r in rows:
                out[r["code"]] = {
                    "code": r["code"],
                    "authenticity_grade": r["authenticity_grade"],
                    "catalyst_level": r["catalyst_level"],
                    "logic_score_delta": float(r["logic_score_delta"]),
                    "thesis": r["thesis"],
                    "source_mode": r["source_mode"],
                    "trade_date": r["trade_date"],
                }
        return out

    def upsert_cached_purity(self, items: list[dict[str, Any]]) -> None:
        if not items:
            return
        now_ts = int(time.time())
        rows = [
            (
                str(x.get("code") or "").strip(),
                str(x.get("authenticity_grade") or "").strip(),
                str(x.get("catalyst_level") or "").strip(),
                float(x.get("logic_score_delta") or 0.0),
                str(x.get("thesis") or "").strip()[:200],
                str(x.get("source_mode") or "rule").strip(),
                str(x.get("trade_date") or "").strip(),
                now_ts,
            )
            for x in items
            if len(str(x.get("code") or "").strip()) == 6 and str(x.get("authenticity_grade") or "").strip()
        ]
        if not rows:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO stock_purity_cache (
                    code, authenticity_grade, catalyst_level, logic_score_delta,
                    thesis, source_mode, trade_date, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    authenticity_grade = CASE
                        WHEN excluded.source_mode = 'llm' OR stock_purity_cache.source_mode != 'llm'
                        THEN excluded.authenticity_grade ELSE stock_purity_cache.authenticity_grade END,
                    catalyst_level = CASE
                        WHEN excluded.source_mode = 'llm' OR stock_purity_cache.source_mode != 'llm'
                        THEN excluded.catalyst_level ELSE stock_purity_cache.catalyst_level END,
                    logic_score_delta = CASE
                        WHEN excluded.source_mode = 'llm' OR stock_purity_cache.source_mode != 'llm'
                        THEN excluded.logic_score_delta ELSE stock_purity_cache.logic_score_delta END,
                    thesis = CASE
                        WHEN excluded.source_mode = 'llm' OR stock_purity_cache.source_mode != 'llm'
                        THEN excluded.thesis ELSE stock_purity_cache.thesis END,
                    source_mode = CASE
                        WHEN excluded.source_mode = 'llm' THEN 'llm' ELSE stock_purity_cache.source_mode END,
                    trade_date = excluded.trade_date,
                    updated_at = excluded.updated_at
                """,
                rows,
            )

    def get_daily_focus_lock(self, trade_date: str, data_source: str = "live") -> dict[str, Any]:
        key = f"{data_source}:{trade_date}"
        with self._connect() as conn:
            row = conn.execute(
                "SELECT codes_json, manual_codes_json, notes_json FROM daily_focus_locks WHERE lock_key = ?",
                (key,),
            ).fetchone()
            if not row:
                return {"codes": [], "manual_codes": [], "notes": {}}
            try:
                return {
                    "codes": list(json.loads(row["codes_json"]) or []),
                    "manual_codes": list(json.loads(row["manual_codes_json"]) or []),
                    "notes": dict(json.loads(row["notes_json"]) or {}),
                }
            except Exception:
                return {"codes": [], "manual_codes": [], "notes": {}}

    def save_daily_focus_lock(
        self,
        trade_date: str,
        data_source: str,
        codes: list[str],
        manual_codes: list[str],
        notes: dict[str, str],
    ) -> None:
        key = f"{data_source}:{trade_date}"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO daily_focus_locks (lock_key, trade_date, data_source, codes_json, manual_codes_json, notes_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(lock_key) DO UPDATE SET
                    codes_json = excluded.codes_json,
                    manual_codes_json = excluded.manual_codes_json,
                    notes_json = excluded.notes_json,
                    updated_at = excluded.updated_at
                """,
                (
                    key,
                    trade_date,
                    data_source,
                    json.dumps(codes, ensure_ascii=False),
                    json.dumps(manual_codes, ensure_ascii=False),
                    json.dumps(notes, ensure_ascii=False),
                    int(time.time()),
                ),
            )

    def get_cached_lhb(self, code: str, trade_date: str, ttl_hours: int = 12) -> dict[str, Any] | None:
        key = f"{trade_date}:{code}"
        cutoff = int(time.time()) - ttl_hours * 3600
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json, updated_at FROM lhb_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if not row or int(row["updated_at"]) < cutoff:
                return None
            try:
                data = json.loads(row["payload_json"])
                return data if isinstance(data, dict) else None
            except Exception:
                return None

    def save_cached_lhb(self, code: str, trade_date: str, payload: dict[str, Any]) -> None:
        key = f"{trade_date}:{code}"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO lhb_cache (cache_key, code, trade_date, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (key, code, trade_date, json.dumps(payload, ensure_ascii=False), int(time.time())),
            )

    def get_cached_zt_pool(self, trade_date: str) -> list[dict[str, Any]] | None:
        key = str(trade_date or "").strip()
        if not key:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM historical_zt_pools WHERE trade_date = ?",
                (key,),
            ).fetchone()
            if not row:
                return None
            try:
                data = json.loads(row["payload_json"])
                return data if isinstance(data, list) else None
            except Exception:
                return None

    def save_cached_zt_pool(self, trade_date: str, items: list[dict[str, Any]]) -> None:
        key = str(trade_date or "").strip()
        if not key or not items:
            return
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO historical_zt_pools (trade_date, payload_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(trade_date) DO UPDATE SET
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                (key, json.dumps(items, ensure_ascii=False), now),
            )

    def get_cached_concepts(self, codes: list[str], ttl_days: int = 7) -> dict[str, StockConcepts]:
        if not codes:
            return {}
        cutoff = int(time.time()) - max(ttl_days, 1) * 86400
        placeholders = ",".join("?" for _ in codes)
        result: dict[str, StockConcepts] = {}
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT code, boards_json, highlights_json FROM f10_concepts_cache "
                f"WHERE code IN ({placeholders}) AND updated_at >= ?",
                (*codes, cutoff),
            ).fetchall()
            for row in rows:
                try:
                    result[row["code"]] = StockConcepts(
                        code=row["code"],
                        boards=json.loads(row["boards_json"]),
                        core_highlights=json.loads(row["highlights_json"]),
                    )
                except Exception:
                    continue
        return result

    def upsert_concepts(self, items: list[StockConcepts]) -> None:
        if not items:
            return
        now = int(time.time())
        rows = [
            (
                item.code,
                json.dumps(item.boards, ensure_ascii=False),
                json.dumps(item.core_highlights, ensure_ascii=False),
                now,
            )
            for item in items
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO f10_concepts_cache (code, boards_json, highlights_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    boards_json=excluded.boards_json,
                    highlights_json=excluded.highlights_json,
                    updated_at=excluded.updated_at
                """,
                rows,
            )

    def save_report(self, report: ScanReport) -> None:
        top_theme = report.themes[0].theme_name if report.themes else "无明显主线"
        payload = report.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO scan_reports (
                    report_id, trade_date, session, data_source, generated_at,
                    mood_score, mood_stage, top_theme, buyable_count, payload_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(report_id) DO UPDATE SET
                    generated_at=excluded.generated_at,
                    mood_score=excluded.mood_score,
                    mood_stage=excluded.mood_stage,
                    top_theme=excluded.top_theme,
                    buyable_count=excluded.buyable_count,
                    payload_json=excluded.payload_json
                """,
                (
                    report.report_id,
                    report.trade_date,
                    report.session.value,
                    report.data_source,
                    report.generated_at,
                    report.sentiment.score,
                    report.sentiment.stage,
                    top_theme,
                    len(report.buyable_picks),
                    payload,
                ),
            )

    def list_reports(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT report_id, trade_date, session, data_source, generated_at,
                       mood_score, mood_stage, top_theme, buyable_count
                FROM scan_reports
                ORDER BY generated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_report(self, report_id: str) -> ScanReport | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM scan_reports WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            if not row:
                return None
            return ScanReport.model_validate_json(row["payload_json"])

    def get_latest_report(self, session: str | None = None) -> ScanReport | None:
        with self._connect() as conn:
            if session:
                row = conn.execute(
                    "SELECT payload_json FROM scan_reports WHERE session = ? ORDER BY generated_at DESC LIMIT 1",
                    (session,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT payload_json FROM scan_reports ORDER BY generated_at DESC LIMIT 1"
                ).fetchone()
            if not row:
                return None
            return ScanReport.model_validate_json(row["payload_json"])

    # ------------------------------------------------------------------
    # ETF Meta Cache & ETF Swing Scan Reports
    # ------------------------------------------------------------------
    def get_cached_etf_meta(self, codes: list[str], ttl_days: int = 14) -> dict[str, EtfMeta]:
        if not codes:
            return {}
        cutoff = int(time.time()) - max(ttl_days, 1) * 86400
        placeholders = ",".join("?" for _ in codes)
        result: dict[str, EtfMeta] = {}
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT code, tracking_index, report_scale_yi, share_yi FROM etf_meta_cache "
                f"WHERE code IN ({placeholders}) AND updated_at >= ?",
                (*codes, cutoff),
            ).fetchall()
            for row in rows:
                result[row["code"]] = EtfMeta(
                    code=row["code"],
                    tracking_index=row["tracking_index"],
                    report_scale_yi=float(row["report_scale_yi"]),
                    share_yi=float(row["share_yi"]),
                )
        return result

    def upsert_etf_meta(self, items: list[EtfMeta]) -> None:
        if not items:
            return
        now = int(time.time())
        rows = [(x.code, x.tracking_index, x.report_scale_yi, x.share_yi, now) for x in items]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO etf_meta_cache (code, tracking_index, report_scale_yi, share_yi, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    tracking_index=excluded.tracking_index,
                    report_scale_yi=excluded.report_scale_yi,
                    share_yi=excluded.share_yi,
                    updated_at=excluded.updated_at
                """,
                rows,
            )

    def save_etf_report(self, report: EtfScanReport) -> None:
        top_sector = report.momentum_ranking[0]["sector_name"] if report.momentum_ranking else "-"
        payload = report.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO etf_scan_reports (
                    report_id, trade_date, data_source, generated_at,
                    sector_count, right_buy_count, left_buy_count, top_sector, payload_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(report_id) DO UPDATE SET
                    generated_at=excluded.generated_at,
                    sector_count=excluded.sector_count,
                    right_buy_count=excluded.right_buy_count,
                    left_buy_count=excluded.left_buy_count,
                    top_sector=excluded.top_sector,
                    payload_json=excluded.payload_json
                """,
                (
                    report.report_id,
                    report.trade_date,
                    report.data_source,
                    report.generated_at,
                    report.total_sectors,
                    len(report.right_buy_picks),
                    len(report.left_buy_picks),
                    top_sector,
                    payload,
                ),
            )

    def list_etf_reports(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT report_id, trade_date, data_source, generated_at,
                       sector_count, right_buy_count, left_buy_count, top_sector
                FROM etf_scan_reports
                ORDER BY generated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_etf_report(self, report_id: str) -> EtfScanReport | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM etf_scan_reports WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            if not row:
                return None
            return EtfScanReport.model_validate_json(row["payload_json"])

    def get_latest_etf_report(self) -> EtfScanReport | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM etf_scan_reports ORDER BY generated_at DESC LIMIT 1"
            ).fetchone()
            if not row:
                return None
            return EtfScanReport.model_validate_json(row["payload_json"])

    # ------------------------------------------------------------------
    # Intraday Watchlist & Live Alert Persistence
    # ------------------------------------------------------------------
    def list_watchlist(self) -> list[WatchItem]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM intraday_watchlist ORDER BY is_benchmark ASC, sort_order ASC, updated_at DESC"
            ).fetchall()
            out: list[WatchItem] = []
            for row in rows:
                try:
                    out.append(WatchItem.model_validate_json(row["payload_json"]))
                except Exception:
                    continue
            return out

    def get_watch_item(self, code: str) -> WatchItem | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM intraday_watchlist WHERE code = ?",
                (code,),
            ).fetchone()
            if not row:
                return None
            return WatchItem.model_validate_json(row["payload_json"])

    def upsert_watch_items(self, items: list[WatchItem], *, replace_all: bool = False) -> None:
        now = int(time.time())
        with self._connect() as conn:
            if replace_all:
                conn.execute("DELETE FROM intraday_watchlist")
            rows = [
                (item.code, 1 if item.is_benchmark else 0, idx, now, item.model_dump_json())
                for idx, item in enumerate(items)
            ]
            if rows:
                conn.executemany(
                    """
                    INSERT INTO intraday_watchlist (code, is_benchmark, sort_order, updated_at, payload_json)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(code) DO UPDATE SET
                        is_benchmark=excluded.is_benchmark,
                        sort_order=excluded.sort_order,
                        updated_at=excluded.updated_at,
                        payload_json=excluded.payload_json
                    """,
                    rows,
                )

    def remove_watch_item(self, code: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM intraday_watchlist WHERE code = ?", (code,))
            return cur.rowcount > 0

    def clear_watchlist(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM intraday_watchlist")

    def save_alerts(self, alerts: list[MonitorAlert]) -> None:
        if not alerts:
            return
        now = int(time.time())
        rows = [(a.alert_id, now, a.code, a.severity, a.model_dump_json()) for a in alerts]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO intraday_alerts (alert_id, created_at, code, severity, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                rows,
            )

    def list_alerts(self, limit: int = 50) -> list[MonitorAlert]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM intraday_alerts ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out: list[MonitorAlert] = []
            for r in rows:
                try:
                    out.append(MonitorAlert.model_validate_json(r["payload_json"]))
                except Exception:
                    continue
            return out

    def clear_alerts(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM intraday_alerts")

    # ------------------------------------------------------------------
    # ETF Custom Watchlist Persistence
    # ------------------------------------------------------------------
    def list_etf_watchlist(self) -> list[EtfWatchlistItem]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT code, name, custom_label, added_at FROM etf_watchlist ORDER BY updated_at DESC"
            ).fetchall()
            return [
                EtfWatchlistItem(
                    code=r["code"],
                    name=r["name"],
                    custom_label=r["custom_label"],
                    added_at=r["added_at"],
                )
                for r in rows
            ]

    def upsert_etf_watchlist(self, item: EtfWatchlistItem) -> None:
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO etf_watchlist (code, name, custom_label, added_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    name=CASE WHEN excluded.name != '' THEN excluded.name ELSE etf_watchlist.name END,
                    custom_label=excluded.custom_label,
                    updated_at=excluded.updated_at
                """,
                (item.code, item.name, item.custom_label, item.added_at, now),
            )

    def remove_etf_watchlist(self, code: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM etf_watchlist WHERE code = ?", (code,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # National Team ETF Daily Shares, Holder Meta & Reports
    # ------------------------------------------------------------------
    def upsert_etf_daily_shares(self, rows: list[tuple[str, str, float, str]]) -> None:
        """Upsert (code, stat_date, shares_yi, exchange) rows."""
        if not rows:
            return
        now = int(time.time())
        data = [(c, d, float(s), ex, now) for c, d, s, ex in rows if s > 0]
        if not data:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO etf_daily_shares (code, stat_date, shares_yi, exchange, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(code, stat_date) DO UPDATE SET
                    shares_yi=excluded.shares_yi,
                    exchange=excluded.exchange,
                    updated_at=excluded.updated_at
                """,
                data,
            )

    def get_etf_daily_shares(self, codes: list[str], limit_days: int = 20) -> dict[str, dict[str, float]]:
        """Return {code: {stat_date: shares_yi}} ordered chronologically."""
        if not codes:
            return {}
        placeholders = ",".join("?" for _ in codes)
        out: dict[str, dict[str, float]] = {c: {} for c in codes}
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT code, stat_date, shares_yi FROM etf_daily_shares "
                f"WHERE code IN ({placeholders}) ORDER BY stat_date DESC",
                (*codes,),
            ).fetchall()
            for r in rows:
                bucket = out.setdefault(r["code"], {})
                if len(bucket) < limit_days:
                    bucket[r["stat_date"]] = float(r["shares_yi"])
        # Re-sort chronologically per code
        return {c: dict(sorted(d.items())) for c, d in out.items()}

    def get_cached_share_dates(self, exchange: str = "sh", min_codes: int = 4) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT stat_date, COUNT(*) AS cnt
                FROM etf_daily_shares
                WHERE exchange = ?
                GROUP BY stat_date
                HAVING cnt >= ?
                """,
                (exchange, min_codes),
            ).fetchall()
            return {r["stat_date"] for r in rows}

    def get_cached_holder_meta(self, codes: list[str], ttl_days: int = 7) -> dict[str, EtfHolderMeta]:
        if not codes:
            return {}
        cutoff = int(time.time()) - max(ttl_days, 1) * 86400
        placeholders = ",".join("?" for _ in codes)
        out: dict[str, EtfHolderMeta] = {}
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT code, payload_json FROM etf_holder_meta "
                f"WHERE code IN ({placeholders}) AND updated_at >= ?",
                (*codes, cutoff),
            ).fetchall()
            for r in rows:
                try:
                    out[r["code"]] = EtfHolderMeta.model_validate_json(r["payload_json"])
                except Exception:
                    continue
        return out

    def upsert_holder_meta(self, items: list[EtfHolderMeta]) -> None:
        if not items:
            return
        now = int(time.time())
        rows = [(x.code, x.model_dump_json(), now) for x in items]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO etf_holder_meta (code, payload_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                rows,
            )

    def save_national_team_report(self, report: NationalTeamReport) -> None:
        payload = report.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO national_team_reports (
                    report_id, trade_date, latest_share_date, data_source, generated_at,
                    stance_label, flow_1d_yi, flow_5d_yi, payload_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(report_id) DO UPDATE SET
                    generated_at=excluded.generated_at,
                    latest_share_date=excluded.latest_share_date,
                    stance_label=excluded.stance_label,
                    flow_1d_yi=excluded.flow_1d_yi,
                    flow_5d_yi=excluded.flow_5d_yi,
                    payload_json=excluded.payload_json
                """,
                (
                    report.report_id,
                    report.trade_date,
                    report.latest_share_date,
                    report.data_source,
                    report.generated_at,
                    report.stance_label,
                    report.total_flow_1d_yi,
                    report.total_flow_5d_yi,
                    payload,
                ),
            )

    def list_national_team_reports(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT report_id, trade_date, latest_share_date, data_source, generated_at,
                       stance_label, flow_1d_yi, flow_5d_yi
                FROM national_team_reports
                ORDER BY generated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_national_team_report(self, report_id: str) -> NationalTeamReport | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM national_team_reports WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            if not row:
                return None
            return NationalTeamReport.model_validate_json(row["payload_json"])

    def get_latest_national_team_report(self) -> NationalTeamReport | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM national_team_reports ORDER BY generated_at DESC LIMIT 1"
            ).fetchone()
            if not row:
                return None
            return NationalTeamReport.model_validate_json(row["payload_json"])

    # ------------------------------------------------------------------
    # Announcement Full-Body Cache (EastMoney art_code -> clean text)
    # ------------------------------------------------------------------
    def get_cached_notice_bodies(self, art_codes: list[str], ttl_days: int = 30) -> dict[str, str]:
        if not art_codes:
            return {}
        cutoff = int(time.time()) - max(ttl_days, 1) * 86400
        placeholders = ",".join("?" for _ in art_codes)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT art_code, body_text FROM notice_body_cache "
                f"WHERE art_code IN ({placeholders}) AND updated_at >= ?",
                (*art_codes, cutoff),
            ).fetchall()
            return {r["art_code"]: r["body_text"] for r in rows}

    def upsert_notice_bodies(self, bodies: dict[str, str]) -> None:
        if not bodies:
            return
        now_ts = int(time.time())
        rows = [(k, v, now_ts) for k, v in bodies.items() if k and v]
        if not rows:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO notice_body_cache (art_code, body_text, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(art_code) DO UPDATE SET
                    body_text=excluded.body_text,
                    updated_at=excluded.updated_at
                """,
                rows,
            )

    # ------------------------------------------------------------------
    # Local App Settings (e.g. Optional LLM Provider Config)
    # ------------------------------------------------------------------
    def get_setting(self, key: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = ?",
                (key,),
            ).fetchone()
            if not row:
                return None
            try:
                val = json.loads(row["value_json"])
                return val if isinstance(val, dict) else None
            except Exception:
                return None

    def set_setting(self, key: str, value: dict[str, Any]) -> None:
        now_ts = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json=excluded.value_json,
                    updated_at=excluded.updated_at
                """,
                (key, json.dumps(value, ensure_ascii=False), now_ts),
            )

    # ------------------------------------------------------------------
    # Stock Deep Audit Cache (Rule Body Audit / Optional LLM)
    # ------------------------------------------------------------------
    def get_stock_deep_audit(self, cache_key: str, ttl_hours: int = 12) -> dict[str, Any] | None:
        cutoff = int(time.time()) - max(ttl_hours, 1) * 3600
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM stock_deep_audits WHERE cache_key = ? AND updated_at >= ?",
                (cache_key, cutoff),
            ).fetchone()
            if not row:
                return None
            try:
                return json.loads(row["payload_json"])
            except Exception:
                return None

    def save_stock_deep_audit(self, cache_key: str, code: str, trade_date: str, mode: str, payload_json: str) -> None:
        now_ts = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO stock_deep_audits (cache_key, code, trade_date, mode, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                (cache_key, code, trade_date, mode, payload_json, now_ts),
            )

    # ------------------------------------------------------------------
    # Theme Macro Backdrop & Cached LLM Macro Verdicts
    # ------------------------------------------------------------------
    def get_macro_backdrop(self) -> dict[str, Any]:
        saved = self.get_setting("macro_theme_backdrop") or {}
        preset = str(saved.get("preset") or "auto").strip() or "auto"
        custom_note = str(saved.get("custom_note") or "").strip()
        return {"preset": preset, "custom_note": custom_note}

    def save_macro_backdrop(self, preset: str, custom_note: str = "") -> dict[str, Any]:
        val = {
            "preset": (preset or "auto").strip() or "auto",
            "custom_note": (custom_note or "").strip()[:240],
        }
        self.set_setting("macro_theme_backdrop", val)
        return val

    def get_llm_theme_macro_cache(self, ttl_days: int = 3) -> dict[str, Any] | None:
        saved = self.get_setting("llm_theme_macro_cache")
        if not saved:
            return None
        updated_at = int(saved.get("updated_at") or 0)
        if updated_at > 0 and (int(time.time()) - updated_at) > max(ttl_days, 1) * 86400:
            return None
        return saved

    def save_llm_theme_macro_cache(self, payload: dict[str, Any]) -> None:
        data = dict(payload or {})
        data["updated_at"] = int(time.time())
        self.set_setting("llm_theme_macro_cache", data)

    # ------------------------------------------------------------------
    # ETF Intraday 做T (T+0 / Swing-T) Watchlist, Alerts & Trade Ledger
    # ------------------------------------------------------------------
    def list_etf_t_watchlist(self) -> list[EtfTWatchItem]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM etf_t_watchlist ORDER BY sort_order ASC, updated_at DESC"
            ).fetchall()
            out: list[EtfTWatchItem] = []
            for r in rows:
                try:
                    out.append(EtfTWatchItem.model_validate_json(r["payload_json"]))
                except Exception:
                    continue
            return out

    def get_etf_t_watch_item(self, code: str) -> EtfTWatchItem | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM etf_t_watchlist WHERE code = ?",
                (code,),
            ).fetchone()
            if not row:
                return None
            try:
                return EtfTWatchItem.model_validate_json(row["payload_json"])
            except Exception:
                return None

    def upsert_etf_t_watch_items(self, items: list[EtfTWatchItem], *, replace_all: bool = False) -> None:
        now = int(time.time())
        with self._connect() as conn:
            if replace_all:
                conn.execute("DELETE FROM etf_t_watchlist")
            rows = [(it.code, idx, now, it.model_dump_json()) for idx, it in enumerate(items)]
            if rows:
                conn.executemany(
                    """
                    INSERT INTO etf_t_watchlist (code, sort_order, updated_at, payload_json)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(code) DO UPDATE SET
                        updated_at=excluded.updated_at,
                        payload_json=excluded.payload_json
                    """,
                    rows,
                )

    def remove_etf_t_watch_item(self, code: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM etf_t_watchlist WHERE code = ?", (code,))
            return cur.rowcount > 0

    def clear_etf_t_watchlist(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM etf_t_watchlist")

    def save_etf_t_alerts(self, alerts: list[EtfTAlert]) -> None:
        if not alerts:
            return
        now = int(time.time())
        rows = [(a.alert_id, now, a.code, a.severity, a.model_dump_json()) for a in alerts]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO etf_t_alerts (alert_id, created_at, code, severity, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                rows,
            )

    def list_etf_t_alerts(self, limit: int = 50) -> list[EtfTAlert]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM etf_t_alerts ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out: list[EtfTAlert] = []
            for r in rows:
                try:
                    out.append(EtfTAlert.model_validate_json(r["payload_json"]))
                except Exception:
                    continue
            return out

    def clear_etf_t_alerts(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM etf_t_alerts")

    def save_etf_t_trade(self, trade: EtfTTradeRecord) -> None:
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO etf_t_trades (
                    trade_id, trade_date, code, created_at, net_profit_yuan, payload_json
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (trade.trade_id, trade.trade_date, trade.code, now, trade.net_profit_yuan, trade.model_dump_json()),
            )

    def list_etf_t_trades(self, limit: int = 100) -> list[EtfTTradeRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM etf_t_trades ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out: list[EtfTTradeRecord] = []
            for r in rows:
                try:
                    out.append(EtfTTradeRecord.model_validate_json(r["payload_json"]))
                except Exception:
                    continue
            return out

    def remove_etf_t_trade(self, trade_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM etf_t_trades WHERE trade_id = ?", (trade_id,))
            return cur.rowcount > 0

    def clear_etf_t_trades(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM etf_t_trades")
