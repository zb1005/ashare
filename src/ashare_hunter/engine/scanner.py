from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from ashare_hunter.ai.stock_catalyst_analyst import analyze_stock_dragon_catalysts, apply_dragon_brief_to_report
from ashare_hunter.config import LlmConfig, StrategyConfig
from ashare_hunter.data.base import DataProvider
from ashare_hunter.engine.buy_planner import build_execution_playbook, build_volume_guide, plan_trade_action
from ashare_hunter.engine.leader_scorer import score_candidate
from ashare_hunter.engine.market_mood import build_market_action_gate, evaluate_market_sentiment
from ashare_hunter.engine.technicals import compute_technical_metrics, compute_volume_profile
from ashare_hunter.engine.theme_radar import ThemeMatchResult, compute_theme_heat, match_stock_themes
from ashare_hunter.engine.tradeability import assess_tradeability
from ashare_hunter.models import (
    BoardType,
    LadderTier,
    MarketSnapshot,
    ScanReport,
    SessionType,
    StockCandidate,
    StockQuote,
)
from ashare_hunter.storage.cache_db import HunterDatabase

CHINA_TZ = timezone(timedelta(hours=8))

BOARD_LABELS = {
    BoardType.MAIN: "主板 10%",
    BoardType.CHINEXT: "创业板 20%",
    BoardType.STAR: "科创板 20%",
    BoardType.BSE: "北交所 30%",
}


def assign_theme_echelon(
    records: list[dict[str, Any]],
) -> dict[str, tuple[int, str]]:
    """Same-theme leadership horse-race anchored on multi-day dragon status so crowns do not flip on 2% intraday wiggles."""
    by_theme: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        tid = rec.get("primary_theme_id") or "other"
        by_theme[tid].append(rec)

    result: dict[str, tuple[int, str]] = {}

    def _seal_num(zt_item: Any) -> int:
        if zt_item and getattr(zt_item, "first_seal_time", ""):
            digits = "".join(ch for ch in str(zt_item.first_seal_time) if ch.isdigit())
            if digits:
                return int(digits)
        return 999999

    def _dragon_score(m: dict[str, Any]) -> float:
        sc = m["score"]
        ds = getattr(sc, "dragon_status_score", 0.0)
        return ds if ds > 0 else sc.composite_score

    def _stable_amt(m: dict[str, Any]) -> float:
        avg5 = float(m.get("avg_5d_amount_yi") or 0.0)
        est = float(m.get("est_amount_yi") or 0.0)
        return round(avg5 * 0.65 + est * 0.35, 2) if avg5 > 0 else est

    def _is_intact(m: dict[str, Any]) -> bool:
        q = m["quote"]
        tech = m.get("tech")
        if q.pct_chg <= -6.5:
            return False
        if tech is not None and getattr(tech, "ma10", 0.0) > 0 and q.price < tech.ma10 * 0.96:
            return False
        return True

    for _, members in by_theme.items():
        crowned: dict[str, str] = {}

        # Crown 1: 空间身位龙一 (today's ZT leader OR intact 5-day multi-board dragon resting on trend!)
        space_pool = [
            m for m in members
            if (m["quote"].is_limit_up or m["zt_item"] is not None)
            or (
                (int(m.get("max_lbc_5d") or 0) >= 2 or int(m.get("zt_days_5d") or 0) >= 2)
                and _is_intact(m)
            )
        ]
        if space_pool:
            def _space_key(m: dict[str, Any]) -> tuple[int, int, float, int, float]:
                is_zt_today = 1 if (m["quote"].is_limit_up or m["zt_item"] is not None) else 0
                today_lbc = m["zt_item"].limit_up_days if m["zt_item"] else (1 if m["quote"].is_limit_up else 0)
                hist_lbc = int(m.get("max_lbc_5d") or 0)
                eff_h = max(today_lbc, hist_lbc if _is_intact(m) else 0)
                return (
                    eff_h,
                    is_zt_today,
                    _dragon_score(m),
                    -_seal_num(m["zt_item"]) if is_zt_today else -999999,
                    m["score"].composite_score,
                )

            space_king = max(space_pool, key=_space_key)
            crowned[space_king["code"]] = "题材龙一 · 空间身位"

        # Crown 2: 20cm弹性先锋龙一 (anchored on multi-day dragon status + 5d/20d trend, not just 1-minute +7% wiggle)
        pioneer_20_pool = []
        for m in members:
            if m["code"] in crowned or m["quote"].board not in (BoardType.CHINEXT, BoardType.STAR):
                continue
            if not _is_intact(m) or m["quote"].pct_chg <= -4.5:
                continue
            tech = m.get("tech")
            ret5 = getattr(tech, "ret_5d_pct", 0.0) if tech else 0.0
            ret20 = getattr(tech, "ret_20d_pct", 0.0) if tech else 0.0
            d_sc = _dragon_score(m)
            strong_20_cred = (
                m["quote"].is_limit_up
                or m["zt_item"] is not None
                or m["quote"].pct_chg >= 7.0
                or ret5 >= 12.0
                or ret20 >= 25.0
                or int(m.get("max_lbc_5d") or 0) >= 1
            )
            if strong_20_cred and max(d_sc, m["score"].composite_score) >= 62.0:
                pioneer_20_pool.append(m)

        if pioneer_20_pool:
            p20_king = max(
                pioneer_20_pool,
                key=lambda m: (
                    1 if (m["quote"].is_limit_up or m["zt_item"] is not None) else 0,
                    _dragon_score(m) * 0.65 + m["score"].composite_score * 0.35,
                    m["quote"].pct_chg,
                ),
            )
            crowned[p20_king["code"]] = "题材龙一 · 20cm先锋"

        # Crown 3: 容量中军龙一 (anchored on 5-day average institutional capacity, stays steady during normal washouts!)
        cap_min = 20.0 if len(members) >= 3 else 15.0
        cap_pool = [
            m for m in members
            if m["code"] not in crowned
            and _is_intact(m)
            and m["quote"].pct_chg >= -3.5
            and _stable_amt(m) >= cap_min
            and (
                m["quote"].pct_chg >= 1.5
                or float(m.get("avg_5d_amount_yi") or 0.0) >= 35.0
                or _dragon_score(m) >= 68.0
            )
            and max(_dragon_score(m), m["score"].composite_score) >= 60.0
        ]
        if cap_pool:
            cap_king = max(
                cap_pool,
                key=lambda m: (_stable_amt(m), _dragon_score(m), m["score"].composite_score),
            )
            crowned[cap_king["code"]] = "题材龙一 · 容量中军"

        # Fallback crown if theme has no ZT/20cm/capacity king yet
        if not crowned and members:
            top1 = max(
                members,
                key=lambda m: (_dragon_score(m) * 0.60 + m["score"].composite_score * 0.40, _stable_amt(m)),
            )
            if _is_intact(top1) and max(_dragon_score(top1), top1["score"].composite_score) >= 60.0:
                crowned[top1["code"]] = "题材龙一 · 领涨核心"

        for code, lbl in crowned.items():
            result[code] = (1, lbl)

        rest = [m for m in members if m["code"] not in crowned]
        rest.sort(
            key=lambda m: (
                1 if (m["quote"].is_limit_up or m["zt_item"] is not None) else 0,
                max(
                    m["zt_item"].limit_up_days if m["zt_item"] else 0,
                    int(m.get("max_lbc_5d") or 0) if _is_intact(m) else 0,
                ),
                _dragon_score(m) * 0.55 + m["score"].composite_score * 0.45,
                _stable_amt(m),
                m["quote"].pct_chg,
            ),
            reverse=True,
        )

        next_rank = 2 if crowned else 1
        for m in rest:
            rank = next_rank
            next_rank += 1
            q = m["quote"]
            comp = m["score"].composite_score
            d_sc = _dragon_score(m)
            is_zt = q.is_limit_up or (m["zt_item"] is not None)
            pop_item = m.get("pop_item")
            pop_rank = pop_item.rank if pop_item else 999
            s_amt = _stable_amt(m)
            hist_h = int(m.get("max_lbc_5d") or 0) if _is_intact(m) else 0

            if rank == 1:
                lbl = "核心前排(领涨)" if (max(d_sc, comp) >= 58.0 or q.pct_chg >= 2.0) else "后排跟风(慎追)"
            elif rank == 2:
                if not is_zt and hist_h < 2 and max(d_sc, comp) < 58.0 and q.pct_chg < 2.0 and pop_rank > 25:
                    lbl = "后排跟风(慎追)"
                else:
                    lbl = "核心前排(龙二)"
            elif rank == 3:
                if len(members) >= 4 and not is_zt and hist_h < 2 and q.pct_chg < 3.0 and pop_rank > 30 and s_amt < 15.0:
                    lbl = "后排跟风(慎追)"
                else:
                    lbl = "核心前排(龙三)"
            else:
                if pop_rank <= 15 or hist_h >= 2 or (s_amt >= 30.0 and d_sc >= 66.0 and _is_intact(m)):
                    lbl = "核心前排(人气/容量)"
                else:
                    lbl = "后排跟风(慎追)"
            result[m["code"]] = (rank, lbl)

    return result


class TechLeaderScanner:
    """Orchestrates the full midday (11:30) and close (15:00) A-share tech leader discovery pipeline."""

    def __init__(
        self,
        config: StrategyConfig,
        provider: DataProvider,
        db: HunterDatabase | None = None,
    ) -> None:
        self.config = config
        self.provider = provider
        self.db = db

    def _board_allowed(self, board: BoardType, board_overrides: dict[str, bool] | None = None) -> bool:
        u = self.config.universe
        allow_main = board_overrides.get("allow_main_board", u.allow_main_board) if board_overrides else u.allow_main_board
        allow_chinext = board_overrides.get("allow_chinext", u.allow_chinext) if board_overrides else u.allow_chinext
        allow_star = board_overrides.get("allow_star_market", u.allow_star_market) if board_overrides else u.allow_star_market
        allow_bse = board_overrides.get("allow_bse", u.allow_bse) if board_overrides else u.allow_bse
        if board == BoardType.MAIN:
            return allow_main
        if board == BoardType.CHINEXT:
            return allow_chinext
        if board == BoardType.STAR:
            return allow_star
        return allow_bse

    def _passes_universe_filter(
        self,
        quote: StockQuote,
        session: SessionType,
        board_overrides: dict[str, bool] | None = None,
        *,
        is_pre_open_zero_amt: bool = False,
        has_pool_gene: bool = False,
    ) -> bool:
        u = self.config.universe
        if u.exclude_st and quote.is_st:
            return False
        if u.exclude_new_stock_days > 0:
            nm = (quote.name or "").strip().upper()
            if len(nm) >= 2 and nm[0] in ("N", "C") and "\u4e00" <= nm[1] <= "\u9fff":
                return False
        if not self._board_allowed(quote.board, board_overrides):
            return False
        if quote.price < u.min_price:
            return False
        if quote.float_mv_yi > 0:
            if quote.float_mv_yi < u.min_float_mv_yi or quote.float_mv_yi > u.max_float_mv_yi:
                return False
        if session == SessionType.AUCTION or is_pre_open_zero_amt:
            # Before 09:30 or in 9:25 call auction, live amount is naturally 0 or 0.05–3亿;
            # keep stocks with auction funding, meaningful gap, or yesterday ZT/ZB/QS/Popularity gene.
            if (
                quote.amount_yi >= 0.05
                or quote.bid1_seal_yi >= 0.08
                or abs(quote.pct_chg) >= 0.8
                or has_pool_gene
            ):
                return True
            return False
        sess_cfg = self.config.sessions.midday if session == SessionType.MIDDAY else self.config.sessions.close
        est_amount = quote.amount_yi * sess_cfg.amount_scale_factor
        # Keep one-word limit-ups even if morning amount is small so they appear as Benchmarks
        if not quote.is_one_word_limit_up:
            if quote.amount_yi < sess_cfg.min_raw_amount_yi and est_amount < sess_cfg.min_est_amount_yi:
                return False
        return True

    def _build_ladder(
        self,
        snapshot: MarketSnapshot,
        stock_matches: dict[str, ThemeMatchResult],
    ) -> list[LadderTier]:
        grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for item in snapshot.zt_pool:
            if item.limit_up_days < 2:
                continue
            tm = stock_matches.get(item.code)
            grouped[item.limit_up_days].append(
                {
                    "code": item.code,
                    "name": item.name,
                    "lbc": item.limit_up_days,
                    "first_seal_time": item.first_seal_time,
                    "amount_yi": item.amount_yi,
                    "industry": item.industry,
                    "is_tech": bool(tm and tm.is_tech),
                    "theme": tm.primary_theme_name if (tm and tm.is_tech) else (item.industry or "其他"),
                }
            )
        tiers: list[LadderTier] = []
        for boards in sorted(grouped.keys(), reverse=True):
            rows = sorted(grouped[boards], key=lambda x: (not x["is_tech"], x["first_seal_time"] or "99:99:99"))
            tiers.append(LadderTier(boards=boards, stocks=rows[:12]))
        return tiers

    def _load_dragon_memory(
        self, trade_date: str, data_source: str
    ) -> tuple[dict[str, int], dict[str, int], int]:
        """Load both intraday core memory (same trade_date) and cross-day dragon memory (prior 4 trade dates).

        Returns:
            same_day_counts: {code -> count of earlier scans on trade_date where stock was in top-8 buyable or top-4 benchmarks}
            prior_day_counts: {code -> number of distinct prior trading dates (within last 4 dates) where stock was core}
            prev_same_day_scans: number of earlier scans found on trade_date
        """
        if self.db is None:
            return {}, {}, 0
        same_day_counts: dict[str, int] = defaultdict(int)
        prior_dates_by_code: dict[str, set[str]] = defaultdict(set)
        seen_prior_dates: list[str] = []
        prior_date_rep_cnt: dict[str, int] = defaultdict(int)
        prev_same_day_scans = 0
        try:
            metas = self.db.list_reports(limit=35)
            for m in metas:
                if m.get("data_source") != data_source:
                    continue
                r_date = str(m.get("trade_date") or "")
                if not r_date:
                    continue
                if r_date == trade_date:
                    if prev_same_day_scans >= 5:
                        continue
                    rep = self.db.get_report(m["report_id"])
                    if rep is None:
                        continue
                    prev_same_day_scans += 1
                    seen_in_rep: set[str] = set()
                    for c in list(rep.buyable_picks[:8]) + list(rep.benchmarks[:4]):
                        if c.code not in seen_in_rep:
                            same_day_counts[c.code] += 1
                            seen_in_rep.add(c.code)
                elif r_date < trade_date:
                    if r_date not in seen_prior_dates:
                        if len(seen_prior_dates) >= 4:
                            continue
                        seen_prior_dates.append(r_date)
                    if prior_date_rep_cnt[r_date] >= 2:
                        continue
                    rep = self.db.get_report(m["report_id"])
                    if rep is None:
                        continue
                    prior_date_rep_cnt[r_date] += 1
                    for c in list(rep.buyable_picks[:8]) + list(rep.benchmarks[:4]):
                        prior_dates_by_code[c.code].add(r_date)
        except Exception:
            return {}, {}, 0
        prior_day_counts = {code: len(dates) for code, dates in prior_dates_by_code.items()}
        return dict(same_day_counts), prior_day_counts, prev_same_day_scans

    def _evaluate_style_regime(
        self,
        snapshot: MarketSnapshot,
        stock_matches: dict[str, ThemeMatchResult],
        sentiment: Any,
    ) -> None:
        """Whole-market style radar: detect whether today's real money is in Tech vs Non-Tech sectors."""
        from collections import Counter

        zt_items = snapshot.zt_pool or []
        total_zt = len(zt_items)
        tech_zt = 0
        non_tech_ind: Counter[str] = Counter()
        for item in zt_items:
            tm = stock_matches.get(item.code)
            if tm and tm.is_tech:
                tech_zt += 1
            else:
                ind = (item.industry or "").strip()
                if ind and ind not in ("其他", "综合"):
                    non_tech_ind[ind] += 1

        # In mock mode, synthetic breadth ZT codes 609xxx have industry="电子" (which is tech-adjacent)
        if snapshot.data_source == "mock":
            tech_zt += sum(1 for item in zt_items if item.industry == "电子" and item.code not in stock_matches)

        tech_share = round((tech_zt / max(total_zt, 1)) * 100.0, 1) if total_zt > 0 else 35.0
        top_non_tech = [ind for ind, _ in non_tech_ind.most_common(3)]
        tech_idx_spread = round(((sentiment.cyb_pct + sentiment.kc50_pct) / 2.0) - sentiment.sh_pct, 2)

        if tech_share >= 36.0 or (tech_share >= 26.0 and tech_idx_spread >= 0.7):
            regime = "科技主线占优"
            advice = f"全市场涨停中科技占比 {tech_share:.0f}%（双创相对上证 {tech_idx_spread:+.2f}%），处于科技顺风周期，聚焦前排核心。"
        elif total_zt >= 15 and tech_share < 22.0 and tech_idx_spread <= 0.2:
            regime = "非科技主线(逆风警示)"
            dom = "、".join(top_non_tech[:3]) if top_non_tech else "周期/红利/消费"
            advice = (
                f"⚠️ 今日市场涨停集中在【{dom}】，科技仅占 {tech_share:.0f}%（双创相对上证 {tech_idx_spread:+.2f}%）！"
                f"逆风格硬做科技易吃面，建议严控仓位/空仓观察，或切至「ETF 波段」把握领涨非科技板块。"
            )
        else:
            regime = "科技与顺周期轮动"
            dom_part = f"（非科技活跃：{'、'.join(top_non_tech[:2])}）" if top_non_tech else ""
            advice = f"全市场科技涨停占比 {tech_share:.0f}%{dom_part}，属板块快速轮动市，只做前排核心低吸/承接，忌追后排跟风。"

        sentiment.style_regime = regime
        sentiment.tech_zt_share_pct = tech_share
        sentiment.top_non_tech_industries = top_non_tech
        sentiment.style_advice = advice

    def run_scan(
        self,
        session: SessionType,
        *,
        trade_date: str | None = None,
        theme_filter: list[str] | None = None,
        board_overrides: dict[str, bool] | None = None,
        save_to_db: bool = True,
    ) -> ScanReport:
        """Execute end-to-end scan and return a structured ScanReport."""
        # 1. Fetch base market snapshot (includes 5-day rolling ZT history & Shenwan tech capacity leaders)
        snapshot = self.provider.fetch_market_snapshot(session=session, trade_date=trade_date)

        # 1b. Load same-day + 5-day cross-day core dragon memory so resting leaders never vanish from universe
        prev_core_counts, prior_day_counts, prev_scan_count = self._load_dragon_memory(
            snapshot.trade_date, snapshot.data_source
        )
        memory_codes = list(dict.fromkeys(list(prev_core_counts.keys()) + list(prior_day_counts.keys())))
        missing_core = [c for c in memory_codes if c not in snapshot.quotes]
        if missing_core and hasattr(self.provider, "fetch_batch_quotes"):
            try:
                extra_quotes = self.provider.fetch_batch_quotes(missing_core[:30])
                for code, q in extra_quotes.items():
                    if code not in snapshot.quotes:
                        snapshot.quotes[code] = q
            except Exception:
                pass

        # 2. Evaluate market sentiment cycle
        sentiment = evaluate_market_sentiment(snapshot)

        # 3. Enrich concepts (F10 with SQLite cache) for recalled universe
        all_quote_codes = [
            code for code, q in snapshot.quotes.items()
            if not (self.config.universe.exclude_st and q.is_st)
        ]
        concepts_map = self.provider.fetch_stock_concepts(all_quote_codes)
        snapshot.stock_concepts = concepts_map

        # 4. Match every recalled stock against configured tech themes
        stock_matches: dict[str, ThemeMatchResult] = {}
        for code in all_quote_codes:
            q = snapshot.quotes[code]
            stock_matches[code] = match_stock_themes(q, concepts_map.get(code), self.config.themes)

        # 4b. Whole-market Style Regime Radar (Tech vs Non-Tech)
        self._evaluate_style_regime(snapshot, stock_matches, sentiment)

        # 5. Compute tech theme heat radar & top-level Market Action Gate (Go / No-Go)
        theme_heats = compute_theme_heat(snapshot, stock_matches, self.config)
        theme_heat_map = {t.theme_id: t for t in theme_heats}

        prev_mainline_ids: list[str] = []
        macro_risk_score: float | None = None
        macro_risk_label = ""
        if self.db is not None:
            try:
                for m in self.db.list_reports(limit=20):
                    if m.get("data_source") == snapshot.data_source and str(m.get("trade_date") or "") < snapshot.trade_date:
                        prev_rep = self.db.get_report(m["report_id"])
                        if prev_rep and prev_rep.themes:
                            prev_mainline_ids = [t.theme_id for t in prev_rep.themes if t.is_mainline]
                            break
            except Exception:
                pass
            try:
                latest_etf = self.db.get_latest_etf_report()
                if latest_etf is not None and latest_etf.macro_regime and latest_etf.macro_regime.risk_appetite_label:
                    macro_risk_score = latest_etf.macro_regime.risk_appetite_score
                    macro_risk_label = latest_etf.macro_regime.risk_appetite_label
            except Exception:
                pass

        sentiment.action_gate = build_market_action_gate(
            sentiment=sentiment,
            themes=theme_heats,
            prev_mainline_ids=prev_mainline_ids,
            macro_risk_score=macro_risk_score,
            macro_risk_label=macro_risk_label,
        )
        sentiment.mainline_continuity = sentiment.action_gate.mainline_continuity

        # 6. Pre-filter tech candidates that pass universe rules before fetching minute/daily bars
        pop_map = {p.code: p for p in snapshot.popularity_rank}
        zt_map = {x.code: x for x in snapshot.zt_pool}
        zb_map = {x.code: x for x in snapshot.zb_pool}
        qs_map = {x.code: x for x in snapshot.qs_pool}
        recent_zt_5d = snapshot.recent_zt_5d or {}
        is_pre_open_zero_amt = sentiment.market_amount_yi < 50.0

        tech_pool_codes: list[str] = []
        allowed_theme_ids = set(theme_filter) if theme_filter else None
        for code, tm in stock_matches.items():
            if not tm.is_tech:
                continue
            if allowed_theme_ids and not (set(tm.matched_theme_ids) & allowed_theme_ids):
                continue
            q = snapshot.quotes.get(code)
            if not q:
                continue
            has_gene = (
                (code in zt_map)
                or (code in zb_map)
                or (code in qs_map)
                or (code in pop_map)
                or (code in prev_core_counts)
                or (code in prior_day_counts)
                or (code in recent_zt_5d)
            )
            if not self._passes_universe_filter(
                q,
                session,
                board_overrides=board_overrides,
                is_pre_open_zero_amt=is_pre_open_zero_amt,
                has_pool_gene=has_gene,
            ):
                continue
            tech_pool_codes.append(code)

        # Prioritize top 70 tech stocks using SLOW multi-day dragon identity + capacity anchors + damped today activity
        def _prelim_rank(code: str) -> float:
            q = snapshot.quotes[code]
            p = pop_map.get(code)
            zt5 = recent_zt_5d.get(code) or {}
            hist_lbc = max(zt_map[code].limit_up_days if code in zt_map else 0, int(zt5.get("max_lbc_5d") or 0))
            hist_days = max(1 if code in zt_map else 0, int(zt5.get("zt_days_5d") or 0))

            hist_b = min(hist_lbc * 15.0 + hist_days * 8.0, 62.0)
            cont_b = min(prev_core_counts.get(code, 0) * 12.0 + prior_day_counts.get(code, 0) * 18.0, 52.0)
            amt_part = min(q.amount_yi * 8.0, 40.0) if session == SessionType.AUCTION else min(q.amount_yi, 80.0) * 0.85
            today_pool_b = 34.0 if code in zt_map else (20.0 if code in zb_map else (12.0 if code in qs_map else 0.0))
            pop_b = max(0.0, 32.0 - p.rank * 0.32) if p else 0.0
            pct_part = max(-8.0, min(q.pct_chg * 1.1, 20.0))
            return hist_b + cont_b + amt_part + today_pool_b + pop_b + pct_part

        tech_pool_codes.sort(key=_prelim_rank, reverse=True)
        selected_for_tech = tech_pool_codes[:70]

        # 7. Fetch minute bars, daily QFQ K-lines, benchmark index bars, regulatory notices & Dragon-Tiger List concurrently
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=5) as ex:
            fut_min = ex.submit(self.provider.fetch_minute_bars, selected_for_tech)
            fut_day = ex.submit(self.provider.fetch_daily_bars, selected_for_tech, 45)
            fut_idx = ex.submit(self.provider.fetch_index_daily_bars, 35)
            fut_not = ex.submit(self.provider.fetch_regulatory_notices, selected_for_tech[:40], 21)
            fut_lhb = ex.submit(self.provider.fetch_dragon_tiger_list, selected_for_tech[:45], snapshot.trade_date)
            minute_map = fut_min.result()
            daily_map = fut_day.result()
            try:
                index_daily_map = fut_idx.result()
            except Exception:
                index_daily_map = {}
            try:
                notice_map = fut_not.result()
            except Exception:
                notice_map = {}
            try:
                lhb_map = fut_lhb.result()
            except Exception:
                lhb_map = {}
        snapshot.minute_bars = minute_map
        snapshot.daily_bars = daily_map

        tech_benchmark_pct = round((sentiment.cyb_pct + sentiment.kc50_pct) / 2.0, 2)
        sess_cfg = (
            self.config.sessions.auction
            if session == SessionType.AUCTION
            else (self.config.sessions.midday if session == SessionType.MIDDAY else self.config.sessions.close)
        )
        scale = sess_cfg.amount_scale_factor

        # Optional synergy: read latest National Team stance & estimated position ratio from SQLite if available
        nt_stance = ""
        if self.db is not None:
            try:
                latest_nt = self.db.get_latest_national_team_report()
                if latest_nt is not None:
                    nt_stance = latest_nt.stance_label
                    pos_part = (
                        f" · 预估仓位 {latest_nt.est_position_ratio_pct:.1f}%"
                        if latest_nt.est_position_ratio_pct > 0
                        else ""
                    )
                    sentiment.national_team_hint = (
                        f"{latest_nt.stance_label}（5日净流 {latest_nt.total_flow_5d_yi:+.1f}亿{pos_part} · {latest_nt.style_bias}）"
                    )
            except Exception:
                pass

        # 8. Two-pass candidate scoring:
        #    Pass 1 computes technicals, 5d volume profile, slow+fast dual-track score & trade plan.
        #    Horse-race assigns per-theme echelon (题材龙一 vs 核心前排 vs 后排跟风) anchored by slow dragon status.
        #    Pass 2 runs 8-dim win-rate assessment (incl. 真龙渡劫分歧转一致) & builds ExecutionPlaybook.
        prelim_records: list[dict[str, Any]] = []
        for code in selected_for_tech:
            q = snapshot.quotes[code]
            tm = stock_matches[code]
            pop_item = pop_map.get(code)
            zt_item = zt_map.get(code)
            zb_item = zb_map.get(code)
            qs_item = qs_map.get(code)

            tech = compute_technical_metrics(
                quote=q,
                minute_bars=minute_map.get(code, []),
                daily_bars=daily_map.get(code, []),
                session=session,
                tech_benchmark_pct=tech_benchmark_pct,
            )

            vol_profile = compute_volume_profile(
                quote=q,
                minute_bars=minute_map.get(code, []),
                daily_bars=daily_map.get(code, []),
                session=session,
                tech=tech,
                amount_scale_factor=scale,
            )

            zt5 = recent_zt_5d.get(code) or {}
            max_lbc_5d = max(zt_item.limit_up_days if zt_item else 0, int(zt5.get("max_lbc_5d") or 0))
            zt_days_5d = max(1 if zt_item else 0, int(zt5.get("zt_days_5d") or 0))
            md_days = prior_day_counts.get(code, 0) + 1

            score, reasons, risk_flags = score_candidate(
                quote=q,
                session=session,
                config=self.config,
                tech=tech,
                theme_match=tm,
                theme_heat_map=theme_heat_map,
                pop_item=pop_item,
                zt_item=zt_item,
                zb_item=zb_item,
                qs_item=qs_item,
                avg_5d_amount_yi=vol_profile.avg_5d_amount_yi,
                max_lbc_5d=max_lbc_5d,
                zt_days_5d=zt_days_5d,
                multi_day_days=md_days,
            )

            plan = plan_trade_action(
                quote=q,
                session=session,
                config=self.config,
                sentiment=sentiment,
                score=score,
                tech=tech,
                zt_item=zt_item,
                zb_item=zb_item,
            )
            vol_profile.volume_guide = build_volume_guide(session, plan.buy_strategy, vol_profile)

            prelim_records.append(
                {
                    "code": code,
                    "quote": q,
                    "tm": tm,
                    "primary_theme_id": tm.primary_theme_id,
                    "pop_item": pop_item,
                    "zt_item": zt_item,
                    "zb_item": zb_item,
                    "qs_item": qs_item,
                    "tech": tech,
                    "score": score,
                    "reasons": reasons,
                    "risk_flags": risk_flags,
                    "plan": plan,
                    "vol_profile": vol_profile,
                    "est_amount_yi": round(q.amount_yi * scale, 2),
                    "avg_5d_amount_yi": vol_profile.avg_5d_amount_yi,
                    "max_lbc_5d": max_lbc_5d,
                    "zt_days_5d": zt_days_5d,
                    "multi_day_days": md_days,
                }
            )

        echelon_map = assign_theme_echelon(prelim_records)

        all_candidates: list[StockCandidate] = []
        for rec in prelim_records:
            code = rec["code"]
            q = rec["quote"]
            tm = rec["tm"]
            pop_item = rec["pop_item"]
            zt_item = rec["zt_item"]
            zb_item = rec["zb_item"]
            qs_item = rec["qs_item"]
            tech = rec["tech"]
            score = rec["score"]
            reasons = list(rec["reasons"])
            risk_flags = list(rec["risk_flags"])
            plan = rec["plan"]
            vol_profile = rec["vol_profile"]
            theme_rank, theme_pos_label = echelon_map.get(code, (0, ""))

            lhb_info = lhb_map.get(code)
            tradeability = assess_tradeability(
                quote=q,
                daily_bars=daily_map.get(code, []),
                sentiment=sentiment,
                theme_heat=theme_heat_map.get(tm.primary_theme_id),
                tech=tech,
                volume_profile=vol_profile,
                buy_strategy=plan.buy_strategy,
                buyable=plan.buyable,
                zt_item=zt_item,
                zb_item=zb_item,
                national_team_stance=nt_stance,
                index_daily_bars=index_daily_map,
                recent_notices=notice_map.get(code, []),
                score_breakdown=score,
                theme_rank=theme_rank,
                theme_position_label=theme_pos_label,
                trade_date=snapshot.trade_date,
                session=session,
                dragon_tiger=lhb_info,
                max_lbc_5d=int(rec["max_lbc_5d"]),
                stop_loss_price=plan.key_levels.stop_loss_ref,
            )

            playbook = build_execution_playbook(
                quote=q,
                session=session,
                key_levels=plan.key_levels,
                vp=vol_profile,
                buy_strategy=plan.buy_strategy,
                buyable=plan.buyable,
                leader_role=plan.leader_role,
                tradeability=tradeability,
                score=score,
                tech=tech,
            )

            if lhb_info and lhb_info.seat_verdict == "🟢 机构/游资锁仓共振":
                reasons.insert(0, f"🐉 {lhb_info.seat_verdict}（净买 {lhb_info.net_buy_yi:+.2f} 亿）")
            if tradeability.consensus_status.startswith(("🔥", "⚡", "🔄")):
                reasons.insert(0, tradeability.consensus_status)
            if theme_pos_label.startswith("题材龙一"):
                reasons.insert(0, f"👑 {theme_pos_label}（{tm.primary_theme_name}）")

            combined_risks = list(dict.fromkeys(risk_flags + plan.extra_risk_flags))
            if lhb_info and lhb_info.seat_verdict.startswith(("🔴", "⚠️")):
                combined_risks.insert(0, f"{lhb_info.seat_verdict}：{lhb_info.seat_summary}")
            if tradeability.lifecycle_stage.startswith(("⚡ 一致加速鱼尾", "💀 高位派发")):
                combined_risks.insert(0, f"龙头阶段警示：{tradeability.lifecycle_stage}")
            if "后排跟风" in theme_pos_label:
                combined_risks.insert(0, f"同题材身位靠后({theme_pos_label})，宁做龙一分歧、慎追后排跟风")
            if tradeability.consensus_status == "⏳ 公告待次日检验渡劫":
                combined_risks.insert(0, "盘后新发公告待次日 9:25–9:45 检验渡劫，确认分歧转一致再动手")
            elif tradeability.consensus_status.startswith(("💀", "⚠️")):
                combined_risks.insert(0, tradeability.consensus_status)

            severe_n = [n for n in tradeability.recent_notices if n.level == "severe"]
            if tradeability.landmine_flags and not tradeability.consensus_status.startswith("🔥 利空渡劫成功"):
                combined_risks.insert(0, f"公告正文排雷警示：{'、'.join(tradeability.landmine_flags[:3])}")
            if severe_n:
                combined_risks.insert(0, f"官方重点监管公告({severe_n[0].date})：{severe_n[0].title[:36]}")
            elif tradeability.regulation_risk == "红线警戒":
                combined_risks.insert(0, f"交易所监管红线警戒：10日偏离 {tradeability.dev_10d_pct:+.1f}%（距+100%红线余 {tradeability.headroom_to_100_pct:.1f}%）")
            elif tradeability.regulation_risk == "异动临近":
                combined_risks.append(f"临近异动敏感区：10日偏离 {tradeability.dev_10d_pct:+.1f}%，谨防控异动压盘")

            lbc = zt_item.limit_up_days if zt_item else 0
            max_lbc_5d = int(rec["max_lbc_5d"])
            zt_days_5d = int(rec["zt_days_5d"])
            md_days = int(rec["multi_day_days"])

            zt_stat_label = ""
            stat_src = zt_item or zb_item or qs_item
            if stat_src and stat_src.zt_stat_days > 0 and stat_src.zt_stat_count > 0:
                zt_stat_label = f"{stat_src.zt_stat_days}天{stat_src.zt_stat_count}板"
            elif max_lbc_5d >= 2 and lbc == 0:
                zt_stat_label = f"近5日最高{max_lbc_5d}板"

            prior_hits = prev_core_counts.get(code, 0)
            cont_count = prior_hits + 1
            if md_days >= 2 and prior_hits >= 1:
                cont_tag = f"跨{md_days}日主线核心 · 核心留存(连续{cont_count}次)"
            elif md_days >= 2:
                cont_tag = f"跨{md_days}日主线核心"
            elif prior_hits >= 1:
                cont_tag = f"核心留存(连续{cont_count}次)"
            elif prev_scan_count >= 1:
                cont_tag = "盘中新晋"
            else:
                cont_tag = ""

            candidate = StockCandidate(
                code=code,
                name=q.name,
                board=q.board,
                board_label=BOARD_LABELS[q.board],
                industry=q.industry,
                price=round(q.price, 2),
                pct_chg=round(q.pct_chg, 2),
                amount_yi=round(q.amount_yi, 2),
                est_amount_yi=rec["est_amount_yi"],
                turnover_pct=round(q.turnover_pct, 2),
                volume_ratio=round(q.volume_ratio, 2),
                float_mv_yi=round(q.float_mv_yi, 1),
                popularity_rank=pop_item.rank if pop_item else None,
                popularity_rank_change=pop_item.rank_change if pop_item else 0,
                is_limit_up=q.is_limit_up or (zt_item is not None),
                is_one_word_limit_up=q.is_one_word_limit_up,
                is_broken_limit=zb_item is not None,
                limit_up_days=lbc,
                max_lbc_5d=max_lbc_5d,
                zt_days_5d=zt_days_5d,
                zt_stat_label=zt_stat_label,
                first_seal_time=(zt_item.first_seal_time if zt_item else (zb_item.first_seal_time if zb_item else "")),
                seal_amount_yi=round(max(zt_item.seal_amount_yi if zt_item else 0.0, q.bid1_seal_yi), 2),
                broken_count=(zt_item.broken_count if zt_item else (zb_item.broken_count if zb_item else 0)),
                primary_theme_id=tm.primary_theme_id,
                primary_theme_name=tm.primary_theme_name,
                matched_themes=tm.matched_theme_names,
                matched_concepts=tm.matched_concepts,
                core_logic=tm.core_logic,
                theme_rank=theme_rank,
                theme_position_label=theme_pos_label,
                consensus_tag=tradeability.consensus_status,
                lifecycle_stage=tradeability.lifecycle_stage,
                dragon_tiger=lhb_info,
                leader_role=plan.leader_role,
                buyable=plan.buyable,
                unbuyable_reason=plan.unbuyable_reason,
                buy_strategy=plan.buy_strategy,
                action_plan=plan.action_plan,
                key_levels=plan.key_levels,
                reasons=reasons[:6],
                risk_flags=combined_risks[:5],
                score=score,
                tech=tech,
                volume_profile=vol_profile,
                tradeability=tradeability,
                execution_playbook=playbook,
                continuity_count=cont_count,
                continuity_tag=cont_tag,
                multi_day_days=md_days,
            )
            all_candidates.append(candidate)

        # 9. Smooth safety-gated master ranking:
        #    Hard safety boundary keeps "建议放弃" & "真龙观察(不追)" below playable golden-buypoint stocks;
        #    within playable stocks, blend slow dragon_status_score + composite + win_rate smoothly.
        limits = self.config.scoring.output_limits
        buyable_all = [c for c in all_candidates if c.buyable]

        tier_smooth = {
            "S级核心焦点": 4.5,
            "A级优选执行": 2.5,
            "B级轻仓试错": 0.0,
            "情绪风向标": -1.5,
            "真龙观察(不追)": -5.0,
            "放弃观望": -8.0,
        }
        verdict_smooth = {"优选可做": 3.5, "谨慎试错": 0.0, "仅作情绪锚": -1.0, "建议放弃": -12.0}

        def _stability_and_dragon_bonus(c: StockCandidate) -> float:
            b = 0.0
            if c.tradeability.verdict != "建议放弃":
                if c.multi_day_days >= 2:
                    b += min((c.multi_day_days - 1) * 2.5, 6.0)
                if c.continuity_count > 1:
                    b += min((c.continuity_count - 1) * 2.0, 4.5)
            if c.theme_position_label.startswith("题材龙一"):
                b += 5.0
            elif "后排跟风" in c.theme_position_label:
                b -= 5.5
            if c.consensus_tag.startswith("🔥"):
                b += 4.5
            elif c.consensus_tag.startswith(("⚡", "🔄")):
                b += 2.5
            if c.dragon_tiger:
                if c.dragon_tiger.seat_verdict == "🟢 机构/游资锁仓共振":
                    b += 3.0
                elif c.dragon_tiger.seat_verdict.startswith("🔴"):
                    b -= 6.0
            if c.lifecycle_stage.startswith("🎯"):
                b += 2.0
            elif c.lifecycle_stage.startswith("⚡ 一致加速鱼尾"):
                b -= 5.0
            return b

        def _master_rank_key(c: StockCandidate) -> tuple[int, float]:
            is_playable = 1 if (c.tradeability.verdict != "建议放弃" and c.execution_playbook.priority_tier != "真龙观察(不追)") else 0
            continuous = (
                c.score.dragon_status_score * 0.38
                + c.score.composite_score * 0.32
                + c.tradeability.win_rate_score * 0.30
                + tier_smooth.get(c.execution_playbook.priority_tier, 0.0)
                + verdict_smooth.get(c.tradeability.verdict, 0.0)
                + _stability_and_dragon_bonus(c)
            )
            return (is_playable, continuous)

        buyable_all.sort(key=_master_rank_key, reverse=True)
        buyable_picks = buyable_all[: limits.top_buyable_total]

        popularity_leaders = sorted(
            buyable_all,
            key=lambda c: (
                1 if c.tradeability.verdict != "建议放弃" else 0,
                c.score.popularity_score * 0.50
                + c.score.dragon_status_score * 0.25
                + c.tradeability.win_rate_score * 0.25
                + _stability_and_dragon_bonus(c) * 0.45,
                c.score.composite_score,
            ),
            reverse=True,
        )[: limits.top_popularity]

        rally_leaders = sorted(
            buyable_all,
            key=lambda c: (
                1 if c.tradeability.verdict != "建议放弃" else 0,
                c.score.rally_score * 0.50
                + c.score.dragon_status_score * 0.25
                + c.tradeability.win_rate_score * 0.25
                + _stability_and_dragon_bonus(c) * 0.45,
                c.score.composite_score,
            ),
            reverse=True,
        )[: limits.top_rally]

        benchmarks = [c for c in all_candidates if c.leader_role == "板块风向标" or c.execution_playbook.priority_tier == "真龙观察(不追)"]
        benchmarks.sort(
            key=lambda c: (c.limit_up_days, c.max_lbc_5d, c.seal_amount_yi, c.score.dragon_status_score),
            reverse=True,
        )
        benchmarks = benchmarks[: limits.top_benchmarks]

        # 10. Build consecutive-board ladder & executive summary notes
        ladder = self._build_ladder(snapshot, stock_matches)
        summary_notes = self._build_summary_notes(
            session=session,
            sentiment=sentiment,
            themes=theme_heats,
            buyable_picks=buyable_picks,
            benchmarks=benchmarks,
        )

        now_cn = datetime.now(CHINA_TZ)
        report_id = f"{snapshot.trade_date.replace('-', '')}_{session.value}_{now_cn.strftime('%H%M%S')}"
        high_wr_cnt = sum(1 for c in buyable_picks if c.tradeability.verdict == "优选可做")
        caution_cnt = sum(1 for c in buyable_picks if c.tradeability.verdict == "谨慎试错")
        avoid_cnt = sum(1 for c in buyable_picks if c.tradeability.verdict == "建议放弃")
        retained_cnt = sum(1 for c in buyable_picks if c.continuity_count >= 2 or c.multi_day_days >= 2)
        dragon_cnt = sum(1 for c in buyable_picks if c.theme_position_label.startswith("题材龙一"))
        consensus_cnt = sum(1 for c in buyable_picks if c.consensus_tag.startswith(("🔥", "⚡", "🔄")))
        lhb_matched_cnt = sum(1 for c in all_candidates if c.dragon_tiger is not None)
        report = ScanReport(
            report_id=report_id,
            generated_at=now_cn.strftime("%Y-%m-%d %H:%M:%S"),
            trade_date=snapshot.trade_date,
            session=session,
            session_label=sess_cfg.label,
            data_source=snapshot.data_source,
            indices=snapshot.indices,
            sentiment=sentiment,
            themes=theme_heats,
            buyable_picks=buyable_picks,
            popularity_leaders=popularity_leaders,
            rally_leaders=rally_leaders,
            benchmarks=benchmarks,
            ladder=ladder,
            summary_notes=summary_notes,
            warnings=snapshot.warnings,
            stats={
                "recalled_total": len(snapshot.quotes),
                "rolling_5d_zt_pool_size": len(recent_zt_5d),
                "tech_matched_total": len(tech_pool_codes),
                "deep_analyzed_total": len(selected_for_tech),
                "buyable_total": len(buyable_all),
                "high_winrate_count": high_wr_cnt,
                "caution_count": caution_cnt,
                "avoid_count": avoid_cnt,
                "retained_core_count": retained_cnt,
                "theme_dragon_count": dragon_cnt,
                "consensus_dragon_count": consensus_cnt,
                "lhb_matched_count": lhb_matched_cnt,
                "benchmark_total": len(benchmarks),
                "action_gate_level": sentiment.action_gate.gate_level,
            },
        )

        # 11. Attach fast zero-cost baseline Catalyst & Authenticity Brief (LLM upgrade available on-demand / auto via API)
        try:
            base_brief = analyze_stock_dragon_catalysts(report=report, llm_cfg=LlmConfig(enabled=False))
            apply_dragon_brief_to_report(report, base_brief)
        except Exception:
            pass

        if save_to_db and self.db is not None:
            self.db.save_report(report)

        return report

    def _build_summary_notes(
        self,
        *,
        session: SessionType,
        sentiment: Any,
        themes: list[Any],
        buyable_picks: list[StockCandidate],
        benchmarks: list[StockCandidate],
    ) -> list[str]:
        notes: list[str] = []
        gate = getattr(sentiment, "action_gate", None)
        if gate and gate.headline:
            notes.append(f"短线行情总闸：{gate.headline} — {gate.execution_rule}")
        if sentiment.market_amount_yi < 50.0 and not buyable_picks:
            notes.append(
                "当前处于盘前/集合竞价时段（两市尚未正式开盘成交），量能与买点筛选将在 09:30 开盘后自动生效；如需查看上一交易日复盘与执行卡，请在下方「历史复盘」中一键载入。"
            )
        if getattr(sentiment, "style_advice", ""):
            notes.append(f"全市场风格雷达（{sentiment.style_regime}）：{sentiment.style_advice}")
        notes.append(
            f"情绪与监管定调：{sentiment.stage}（{sentiment.score}分）· 监管【{sentiment.regulation_env}】· "
            f"高度【{sentiment.height_regime}】· 晋级率 {sentiment.promotion_rate_pct:.0f}% · 流动性【{sentiment.liquidity_regime}】 — {sentiment.position_advice}"
        )
        if sentiment.national_team_hint:
            notes.append(f"国家队宽基联动：{sentiment.national_team_hint}")

        mainlines = [t for t in themes if t.is_mainline]
        if mainlines:
            ml_txt = " / ".join(f"{t.theme_name}(热度{t.heat_score}, 涨停{t.zt_count}家)" for t in mainlines)
            notes.append(f"科技主线聚焦（{getattr(sentiment, 'mainline_continuity', '常规轮动')}）：{ml_txt}")
        else:
            notes.append("科技主线暂无高热度一致大主线，严禁在弱势震荡中强行制造假主线，以观察或极轻仓核心低吸为主。")

        if benchmarks:
            bm_txt = "、".join(f"{b.name}({b.limit_up_days}板)" for b in benchmarks[:3])
            notes.append(f"真龙风向标 / 只持不追观察（看情绪不盲追）：{bm_txt}")

        if buyable_picks:
            good_picks = [p for p in buyable_picks if p.tradeability.verdict == "优选可做"]
            caution_picks = [p for p in buyable_picks if p.tradeability.verdict == "谨慎试错"]
            avoid_picks = [p for p in buyable_picks if p.tradeability.verdict == "建议放弃"]
            if gate and gate.gate_color == "red" and not good_picks:
                notes.append(
                    f"🔴 行情红灯保护生效：今日「优选可做 0 只」（谨慎试错 {len(caution_picks)} 只 · 建议放弃 {len(avoid_picks)} 只），"
                    f"宁可空仓错过、绝不逆势矮子拔将军硬追！"
                )
            else:
                focus_pool = good_picks or caution_picks or buyable_picks
                top3 = "、".join(
                    f"{p.name}[{p.execution_playbook.action_verb or p.theme_position_label}/胜率{p.tradeability.win_rate_score:.0f}/买区{p.execution_playbook.buy_zone_low:.2f}~{p.execution_playbook.buy_zone_high:.2f}]"
                    for p in focus_pool[:3]
                )
                horizon = (
                    "09:30 开盘前15分钟"
                    if session == SessionType.AUCTION
                    else ("下午 13:00-15:00" if session == SessionType.MIDDAY else "次日竞价/盘中")
                )
                notes.append(
                    f"9维胜率与真龙身位赛马（优选可做 {len(good_picks)} 只 · 谨慎试错 {len(caution_picks)} 只 · 建议放弃 {len(avoid_picks)} 只）"
                    f" — {horizon}核心焦点：{top3}"
                )
            cons_stars = [p for p in buyable_picks if p.consensus_tag.startswith(("🔥", "⚡", "🔄"))]
            if cons_stars:
                c_txt = "、".join(f"{p.name}({p.consensus_tag})" for p in cons_stars[:3])
                notes.append(f"真龙渡劫 / 分歧转一致亮点：{c_txt}")
        else:
            notes.append("当前严格风控与科技主线过滤下无理想买点，建议空仓或轻仓等待情绪回暖。")
        return notes
