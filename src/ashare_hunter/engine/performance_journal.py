from __future__ import annotations

from collections import defaultdict
from typing import Any

from ashare_hunter.data.base import DataProvider
from ashare_hunter.storage.cache_db import HunterDatabase


def build_performance_journal(
    db: HunterDatabase,
    provider: DataProvider,
    *,
    limit_reports: int = 30,
    top_k: int = 5,
    include_mock: bool = False,
) -> dict[str, Any]:
    """Evaluate forward T+1 / T+3 realized returns of historical scanned Top picks by strategy.

    Turns heuristic compliance scores into verifiable empirical win-rate & return statistics.
    """
    metas = db.list_reports(limit=limit_reports)
    filtered_metas = [m for m in metas if include_mock or m.get("data_source") == "live"]
    used_mock_fallback = False
    if not filtered_metas and metas:
        filtered_metas = metas
        used_mock_fallback = True

    # Collect unique (trade_date, code) picks in chronological order (oldest first for deduping)
    records: list[dict[str, Any]] = []
    seen_day_code: set[tuple[str, str]] = set()
    for meta in reversed(filtered_metas):
        rep = db.get_report(meta["report_id"])
        if rep is None:
            continue
        picks = [p for p in rep.buyable_picks if p.tradeability.verdict != "建议放弃"][:top_k]
        if not picks:
            picks = rep.buyable_picks[:top_k]
        for p in picks:
            key = (rep.trade_date, p.code)
            if key in seen_day_code or p.price <= 0:
                continue
            seen_day_code.add(key)
            records.append(
                {
                    "trade_date": rep.trade_date,
                    "session": rep.session.value,
                    "session_label": rep.session_label,
                    "report_id": rep.report_id,
                    "code": p.code,
                    "name": p.name,
                    "primary_theme_name": p.primary_theme_name,
                    "buy_strategy": p.buy_strategy,
                    "priority_tier": p.execution_playbook.priority_tier,
                    "verdict": p.tradeability.verdict,
                    "compliance_score": round(p.tradeability.win_rate_score, 1),
                    "entry_price": round(p.price, 2),
                    "stop_loss_ref": round(p.key_levels.stop_loss_ref, 2),
                    "t1_date": "",
                    "t1_close_pct": None,
                    "t1_high_pct": None,
                    "t3_close_pct": None,
                    "hit_stop_t1": False,
                    "status": "待次日验证",
                }
            )

    # Fetch daily K-lines in one batch for all distinct codes
    distinct_codes = list(dict.fromkeys(r["code"] for r in records))
    daily_map: dict[str, list[Any]] = {}
    if distinct_codes:
        try:
            daily_map = provider.fetch_daily_bars(distinct_codes[:80], count=40)
        except Exception:
            daily_map = {}

    for rec in records:
        bars = daily_map.get(rec["code"], [])
        tdate = rec["trade_date"]
        entry = rec["entry_price"]
        stop_p = rec["stop_loss_ref"]
        if not bars or entry <= 0:
            continue
        future = [b for b in bars if b.date > tdate and b.close > 0]
        if not future:
            continue
        b1 = future[0]
        rec["t1_date"] = b1.date
        rec["t1_close_pct"] = round(((b1.close - entry) / entry) * 100.0, 2)
        rec["t1_high_pct"] = round(((max(b1.high, b1.close) - entry) / entry) * 100.0, 2)
        rec["hit_stop_t1"] = bool(stop_p > 0 and b1.low > 0 and b1.low <= stop_p)
        if len(future) >= 3:
            b3 = future[2]
            rec["t3_close_pct"] = round(((b3.close - entry) / entry) * 100.0, 2)
            rec["status"] = "已结案(T+3)"
        else:
            rec["status"] = "已验证(T+1)"

    # Sort newest first for table display
    records.sort(key=lambda r: (r["trade_date"], r["compliance_score"]), reverse=True)

    # Aggregate overall & per-strategy empirical stats
    def _summarize(group: list[dict[str, Any]]) -> dict[str, Any]:
        settled_t1 = [r for r in group if r["t1_close_pct"] is not None]
        settled_t3 = [r for r in group if r["t3_close_pct"] is not None]
        n1 = len(settled_t1)
        n3 = len(settled_t3)
        return {
            "total_picks": len(group),
            "settled_t1_count": n1,
            "pending_count": len(group) - n1,
            "t1_close_win_rate_pct": round(sum(1 for r in settled_t1 if r["t1_close_pct"] > 0) / n1 * 100.0, 1) if n1 else None,
            "t1_premium_win_rate_pct": round(sum(1 for r in settled_t1 if (r["t1_high_pct"] or 0) >= 2.0) / n1 * 100.0, 1) if n1 else None,
            "avg_t1_close_pct": round(sum(r["t1_close_pct"] for r in settled_t1) / n1, 2) if n1 else None,
            "avg_t1_high_pct": round(sum((r["t1_high_pct"] or 0.0) for r in settled_t1) / n1, 2) if n1 else None,
            "avg_t3_close_pct": round(sum(r["t3_close_pct"] for r in settled_t3) / n3, 2) if n3 else None,
            "t3_win_rate_pct": round(sum(1 for r in settled_t3 if r["t3_close_pct"] > 0) / n3 * 100.0, 1) if n3 else None,
            "stop_hit_rate_pct": round(sum(1 for r in settled_t1 if r["hit_stop_t1"]) / n1 * 100.0, 1) if n1 else None,
        }

    by_strat_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_strat_groups[r["buy_strategy"] or "其他"].append(r)

    by_strategy = []
    for strat, grp in by_strat_groups.items():
        st = _summarize(grp)
        st["strategy"] = strat
        by_strategy.append(st)
    by_strategy.sort(key=lambda x: (x["settled_t1_count"], x["total_picks"]), reverse=True)

    return {
        "used_mock_fallback": used_mock_fallback,
        "report_count": len(filtered_metas),
        "summary": _summarize(records),
        "by_strategy": by_strategy,
        "records": records[:80],
    }
