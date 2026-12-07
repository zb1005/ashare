from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from ashare_hunter.models import ScanReport, StockConcepts


class HunterDatabase:
    """SQLite local store for F10 concept cache and daily midday/close scan snapshots."""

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
                """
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
