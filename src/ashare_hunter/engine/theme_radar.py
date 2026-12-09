from __future__ import annotations

from dataclasses import dataclass, field

from ashare_hunter.config import StrategyConfig, ThemeDefinition
from ashare_hunter.models import DailyBar, MarketSnapshot, StockConcepts, StockQuote, ThemeHeat


@dataclass
class ThemeMatchResult:
    is_tech: bool = False
    primary_theme_id: str = ""
    primary_theme_name: str = ""
    matched_theme_ids: list[str] = field(default_factory=list)
    matched_theme_names: list[str] = field(default_factory=list)
    matched_concepts: list[str] = field(default_factory=list)
    purity_score: float = 0.0   # 0-100: theme specificity & multi-theme resonance
    core_logic: str = ""


def _keyword_matches(board_name: str, kw: str) -> bool:
    b = board_name.strip().lower()
    k = kw.strip().lower()
    if not b or not k:
        return False
    # Avoid false positive where 2-letter ASCII keyword like "ai" matches unrelated substrings
    if len(k) <= 2 and k.isascii():
        return b == k or b.startswith(k) or f" {k}" in b or f"{k}概念" in b
    return k in b


NON_TECH_PRIMARY_INDUSTRIES = {
    "食品饮料",
    "白酒",
    "酿酒行业",
    "食品加工",
    "基础化工",
    "化学原料",
    "化学制品",
    "化肥行业",
    "农药兽药",
    "医药生物",
    "化学制药",
    "中药",
    "医药商业",
    "农林牧渔",
    "农牧饲渔",
    "家用电器",
    "纺织服饰",
    "纺织服装",
    "商贸零售",
    "商业百货",
    "美容护理",
    "房地产",
    "房地产开发",
    "非银金融",
    "银行",
    "煤炭",
    "煤炭行业",
    "石油石化",
    "石油行业",
    "钢铁",
    "钢铁行业",
    "有色金属",
    "建筑材料",
    "水泥建材",
    "建筑装饰",
    "装修装饰",
    "公用事业",
    "交通运输",
    "轨道交通",
    "铁路公路",
    "交运设备",
    "摩托车",
    "社会服务",
    "旅游酒店",
    "轻工制造",
    "环保",
    "综合",
}


def match_stock_themes(
    quote: StockQuote,
    concepts: StockConcepts | None,
    themes: list[ThemeDefinition],
) -> ThemeMatchResult:
    """Match a stock against configured tech themes using F10 boards, industry, and highlights."""
    boards = list(concepts.boards) if concepts else []
    primary_sw_industry = boards[0].strip() if boards else ""
    is_non_tech_industry = primary_sw_industry in NON_TECH_PRIMARY_INDUSTRIES

    if quote.industry and quote.industry not in boards:
        boards.append(quote.industry)
    highlights_text = " ".join(concepts.core_highlights) if concepts else ""

    theme_scores: list[tuple[ThemeDefinition, float, list[str]]] = []
    total_unique_core_hits: set[str] = set()

    for theme in themes:
        core_hits: list[str] = []
        sec_hits: list[str] = []
        for board in boards:
            if any(_keyword_matches(board, kw) for kw in theme.core_keywords):
                if board not in core_hits:
                    core_hits.append(board)
                    total_unique_core_hits.add(board)
            elif any(_keyword_matches(board, kw) for kw in theme.secondary_keywords):
                if board not in sec_hits:
                    sec_hits.append(board)

        # Also check core highlights text for core keywords if board tags are sparse
        highlight_bonus = 0.0
        if highlights_text:
            hl_hits = [kw for kw in theme.core_keywords if len(kw) >= 2 and kw.lower() in highlights_text.lower()]
            if hl_hits:
                highlight_bonus = min(len(hl_hits) * 4.0, 12.0)

        if not core_hits and len(sec_hits) < 2 and highlight_bonus < 8.0:
            continue

        # Score specificity for this theme
        t_score = (len(core_hits) * 26.0 + len(sec_hits) * 10.0 + highlight_bonus) * theme.priority
        matched = core_hits + [x for x in sec_hits if x not in core_hits]
        theme_scores.append((theme, t_score, matched))

    if not theme_scores:
        return ThemeMatchResult(is_tech=False)

    # Guard against non-tech industry stocks that merely carry 1 loose peripheral concept tag
    # (e.g. a chemical/food/brokerage stock tagged only with "AI应用"), while keeping genuine
    # cross-industry tech dragons (e.g. 四川长虹 / 常山北明 with >= 3 core tech tags).
    if is_non_tech_industry and len(total_unique_core_hits) < 3:
        return ThemeMatchResult(is_tech=False)

    theme_scores.sort(key=lambda item: item[1], reverse=True)
    primary_theme, top_score, _ = theme_scores[0]

    all_matched_concepts: list[str] = []
    for _, _, mlist in theme_scores:
        for c in mlist:
            if c not in all_matched_concepts:
                all_matched_concepts.append(c)

    # Reward pure primary-theme depth first; cap multi-theme bonus and zero it for non-tech cross-industry stocks
    # so buzzword-collectors do not outscore genuine vertical dragons.
    multi_bonus = 0.0 if is_non_tech_industry else min((len(theme_scores) - 1) * 7.0, 14.0)
    industry_factor = 0.88 if is_non_tech_industry else 1.0
    purity = min(100.0, round((min(top_score, 84.0) + multi_bonus) * industry_factor, 1))

    core_logic = ""
    if concepts and concepts.core_highlights:
        core_logic = concepts.core_highlights[0]
    elif all_matched_concepts:
        core_logic = f"核心概念：{' / '.join(all_matched_concepts[:5])}"

    return ThemeMatchResult(
        is_tech=True,
        primary_theme_id=primary_theme.id,
        primary_theme_name=primary_theme.name,
        matched_theme_ids=[t.id for t, _, _ in theme_scores],
        matched_theme_names=[t.name for t, _, _ in theme_scores],
        matched_concepts=all_matched_concepts[:8],
        purity_score=purity,
        core_logic=core_logic,
    )


def compute_theme_heat(
    snapshot: MarketSnapshot,
    stock_matches: dict[str, ThemeMatchResult],
    config: StrategyConfig,
) -> list[ThemeHeat]:
    """Combine top-down concept board strength, bottom-up stock clustering, and 10d ZT persistence for each tech theme."""
    zt_codes = {x.code for x in snapshot.zt_pool}
    recent_zt = snapshot.recent_zt_5d or {}
    heat_list: list[ThemeHeat] = []

    for theme in config.themes:
        # 1. Top-down concept board matching
        matched_boards = [
            b for b in snapshot.concept_boards
            if any(_keyword_matches(b.name, kw) for kw in (theme.core_keywords + theme.secondary_keywords))
        ]
        board_pct_avg = (
            sum(b.pct_chg for b in matched_boards) / len(matched_boards)
            if matched_boards
            else 0.0
        )

        # 2. Bottom-up active stocks belonging to this theme
        member_quotes: list[StockQuote] = []
        zt_count_10d = 0
        for code, match in stock_matches.items():
            if not match.is_tech or theme.id not in match.matched_theme_ids:
                continue
            q = snapshot.quotes.get(code)
            if q and not q.is_st:
                member_quotes.append(q)
                rec = recent_zt.get(code)
                if rec:
                    zt_count_10d += int(rec.get("zt_days_10d") or rec.get("zt_days_5d") or 0)
                elif q.code in zt_codes or q.is_limit_up:
                    zt_count_10d += 1

        zt_in_theme = [q for q in member_quotes if q.code in zt_codes or q.is_limit_up]
        strong_in_theme = [q for q in member_quotes if q.pct_chg >= 5.0]
        avg_pct = (
            round(sum(q.pct_chg for q in member_quotes) / len(member_quotes), 2)
            if member_quotes
            else round(board_pct_avg, 2)
        )
        total_amt = round(sum(q.amount_yi for q in member_quotes), 1)

        # Rank top active representatives inside this theme
        member_quotes.sort(
            key=lambda q: (1 if (q.code in zt_codes or q.is_limit_up) else 0, q.pct_chg, q.amount_yi),
            reverse=True,
        )
        top_stocks = [f"{q.name}({q.pct_chg:+.1f}%)" for q in member_quotes[:5]]

        # Today's intraday composite heat score (0-100)
        zt_part = min(len(zt_in_theme) * 7.5, 36.0)
        strong_part = min(len(strong_in_theme) * 2.8, 24.0)
        pct_part = max(0.0, min((avg_pct + 2.0) * 3.8, 22.0))
        board_part = max(0.0, min((board_pct_avg + 2.0) * 2.5, 10.0)) if matched_boards else pct_part * 0.35
        amt_part = min(total_amt / 80.0, 8.0)

        today_heat = round(min(100.0, (zt_part + strong_part + pct_part + board_part + amt_part) * theme.priority), 1)
        # Initial multi-day baseline (upgraded to full 60/40 consensus once 65d daily bars arrive)
        if recent_zt and zt_count_10d > 0:
            md_prelim = round(
                min(
                    100.0,
                    (min(zt_count_10d * 2.8, 44.0) + min(len(member_quotes) * 1.4, 22.0) + min(total_amt / 60.0, 22.0))
                    * theme.priority,
                ),
                1,
            )
        else:
            md_prelim = today_heat

        heat_list.append(
            ThemeHeat(
                theme_id=theme.id,
                theme_name=theme.name,
                description=theme.description,
                heat_score=today_heat,
                multiday_heat_score=md_prelim,
                today_heat_score=today_heat,
                is_mainline=False,
                zt_count=len(zt_in_theme),
                zt_count_10d=zt_count_10d,
                strong_count=len(strong_in_theme),
                candidate_count=len(member_quotes),
                avg_pct_chg=avg_pct,
                total_amount_yi=total_amt,
                matched_boards=[f"{b.name}({b.pct_chg:+.2f}%)" for b in matched_boards[:4]],
                top_stocks=top_stocks,
            )
        )

    heat_list.sort(key=lambda h: h.heat_score, reverse=True)
    # Mark top 1-2 themes as active mainlines ONLY when real clustering exists (never manufacture fake mainlines in dead markets!)
    for idx, item in enumerate(heat_list):
        if item.heat_score >= 42.0 and (item.zt_count >= 2 or item.strong_count >= 5) and idx < 2:
            item.is_mainline = True
        elif idx == 0 and item.heat_score >= 38.0 and (item.zt_count >= 3 or item.strong_count >= 6):
            item.is_mainline = True

    return heat_list


def enrich_theme_heat_with_multiday_consensus(
    theme_heats: list[ThemeHeat],
    snapshot: MarketSnapshot,
    stock_matches: dict[str, ThemeMatchResult],
    daily_map: dict[str, list[DailyBar]],
    config: StrategyConfig,
) -> list[ThemeHeat]:
    """Upgrade theme heat to a 60% Multi-Day Consensus + 40% Today Heat blend using 5d/20d member bars & 10d ZT persistence.

    Prevents a 1-hour morning washout from flipping an established multi-day mainline into a random small sector.
    """
    if not theme_heats or not daily_map:
        return theme_heats

    priority_map = {t.id: t.priority for t in config.themes}

    # Precompute per-stock slow multi-day return & 5-day average daily amount from daily_map
    stock_slow: dict[str, tuple[float, float, float]] = {}
    for code, bars in daily_map.items():
        if len(bars) < 5:
            continue
        q = snapshot.quotes.get(code)
        if not q or q.is_st or q.price <= 0:
            continue
        cur_p = q.price
        base_5 = bars[-5].close if len(bars) >= 5 else bars[0].close
        base_20 = bars[-20].close if len(bars) >= 20 else bars[0].close
        ret5 = ((cur_p - base_5) / base_5 * 100.0) if base_5 > 0 else 0.0
        ret20 = ((cur_p - base_20) / base_20 * 100.0) if base_20 > 0 else 0.0
        # Approximate 5d daily amount (亿元) = close * volume_hands * 100 / 1e8
        recent5 = bars[-5:]
        amts = [max((b.close * b.volume_hands * 100.0) / 1e8, 0.0) for b in recent5 if b.close > 0 and b.volume_hands > 0]
        avg_5d_amt = (sum(amts) / len(amts)) if amts else q.amount_yi
        stock_slow[code] = (ret5, ret20, avg_5d_amt)

    if not stock_slow:
        return theme_heats

    # Aggregate 5d amount across themes to calculate capital share
    theme_member_stats: dict[str, list[tuple[float, float, float]]] = {}
    theme_5d_amt: dict[str, float] = {}
    for item in theme_heats:
        tid = item.theme_id
        stats: list[tuple[float, float, float]] = []
        for code, tm in stock_matches.items():
            if not tm.is_tech or tid not in tm.matched_theme_ids:
                continue
            if code in stock_slow:
                stats.append(stock_slow[code])
        # Sort by 5d avg amount descending so core institutional stocks represent the theme's trend
        stats.sort(key=lambda x: x[2], reverse=True)
        theme_member_stats[tid] = stats
        theme_5d_amt[tid] = sum(x[2] for x in stats[:15])

    total_tech_5d_amt = max(sum(theme_5d_amt.values()), 1.0)

    for item in theme_heats:
        tid = item.theme_id
        stats = theme_member_stats.get(tid, [])
        if not stats:
            continue
        core_stats = stats[:12]
        avg_ret5 = round(sum(x[0] for x in core_stats) / len(core_stats), 2)
        avg_ret20 = round(sum(x[1] for x in core_stats) / len(core_stats), 2)
        amt_share = round((theme_5d_amt.get(tid, 0.0) / total_tech_5d_amt) * 100.0, 1)

        item.avg_ret_5d_pct = avg_ret5
        item.avg_ret_20d_pct = avg_ret20
        item.amt_5d_share_pct = amt_share

        # 4 slow multi-day theme components (0-100):
        #   1) 10d ZT persistence (max 34)
        #   2) 5d member trend return (max 24)
        #   3) 20d member trend return (max 22)
        #   4) 5d capital dominance share among tech themes (max 20)
        md_zt10 = min(item.zt_count_10d, 15) * 1.5 + min(max(item.zt_count_10d - 15, 0) * 0.14, 11.5)
        md_ret5 = max(0.0, min((avg_ret5 + 3.0) * 1.9, 24.0))
        md_ret20 = max(0.0, min((avg_ret20 + 5.0) * 0.85, 22.0))
        md_share = min(amt_share * 0.85, 20.0)
        prio = priority_map.get(tid, 1.0)

        md_score = round(min(100.0, (md_zt10 + md_ret5 + md_ret20 + md_share) * prio), 1)
        item.multiday_heat_score = md_score

        today_score = item.today_heat_score if item.today_heat_score > 0 else item.heat_score
        blended = md_score * 0.60 + today_score * 0.40
        # Soft protection if an old theme genuinely collapses across the board today
        if item.avg_pct_chg <= -3.5 and item.zt_count == 0:
            blended *= 0.82
        item.heat_score = round(min(100.0, blended), 1)

    theme_heats.sort(key=lambda h: h.heat_score, reverse=True)
    for item in theme_heats:
        item.is_mainline = False

    for idx, item in enumerate(theme_heats):
        has_today_cluster = (item.zt_count >= 2 or item.strong_count >= 4)
        has_multiday_cluster = (item.zt_count_10d >= 8 and item.multiday_heat_score >= 52.0 and item.avg_pct_chg > -2.5)
        if idx < 2 and item.heat_score >= 44.0 and (has_today_cluster or has_multiday_cluster):
            item.is_mainline = True
        elif idx == 0 and item.heat_score >= 40.0 and (
            item.zt_count >= 3 or item.strong_count >= 5 or (item.zt_count_10d >= 10 and item.avg_pct_chg > -2.0)
        ):
            item.is_mainline = True

    return theme_heats
