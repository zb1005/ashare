from __future__ import annotations

from dataclasses import dataclass, field

from ashare_hunter.config import StrategyConfig, ThemeDefinition
from ashare_hunter.models import MarketSnapshot, StockConcepts, StockQuote, ThemeHeat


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
    """Combine top-down concept board strength and bottom-up active stock clustering for each tech theme."""
    zt_codes = {x.code for x in snapshot.zt_pool}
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
        for code, match in stock_matches.items():
            if not match.is_tech or theme.id not in match.matched_theme_ids:
                continue
            q = snapshot.quotes.get(code)
            if q and not q.is_st:
                member_quotes.append(q)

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

        # Composite heat score (0-100)
        zt_part = min(len(zt_in_theme) * 7.5, 36.0)
        strong_part = min(len(strong_in_theme) * 2.8, 24.0)
        pct_part = max(0.0, min((avg_pct + 2.0) * 3.8, 22.0))
        board_part = max(0.0, min((board_pct_avg + 2.0) * 2.5, 10.0)) if matched_boards else pct_part * 0.35
        amt_part = min(total_amt / 80.0, 8.0)

        heat_score = round(min(100.0, (zt_part + strong_part + pct_part + board_part + amt_part) * theme.priority), 1)

        heat_list.append(
            ThemeHeat(
                theme_id=theme.id,
                theme_name=theme.name,
                description=theme.description,
                heat_score=heat_score,
                is_mainline=False,
                zt_count=len(zt_in_theme),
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
