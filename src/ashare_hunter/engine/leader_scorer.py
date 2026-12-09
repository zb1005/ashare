from __future__ import annotations

from typing import Any

from ashare_hunter.config import StrategyConfig
from ashare_hunter.engine.theme_radar import ThemeMatchResult
from ashare_hunter.models import (
    BoardType,
    DragonTigerInfo,
    LimitPoolItem,
    MarketSentiment,
    PopularityItem,
    ScoreBreakdown,
    SessionType,
    StockQuote,
    TechnicalMetrics,
    ThemeHeat,
)


def _clamp(val: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, val))


def _first_seal_speed_score(first_seal_time: str) -> float:
    """Reward earlier limit-up sealing time (板块先锋效应)."""
    if not first_seal_time or len(first_seal_time) < 5:
        return 0.0
    hhmm = first_seal_time.replace(":", "")[:4]
    if not hhmm.isdigit():
        return 0.0
    t = int(hhmm)
    if t <= 935:
        return 96.0
    if t <= 955:
        return 88.0
    if t <= 1030:
        return 78.0
    if t <= 1130:
        return 66.0
    if t <= 1400:
        return 55.0
    return 44.0


def resolve_dragon_regime(sentiment: MarketSentiment | None) -> tuple[str, str, dict[str, float]]:
    """Select adaptive 6-dimension weights for multi-day dragon consensus based on A-share emotion & regulation regime.

    Every regime preserves ~90-91% slow multi-day consensus weight + 9-10% today health check,
    so dragon identity stays organically stable without artificial locking.
    """
    if sentiment is None:
        return (
            "均衡主升",
            "⚖️ 均衡主升共识范式（空间身位 × 多日超额趋势 × 大资金容量均衡选龙）",
            {"rps": 0.25, "capital": 0.22, "space": 0.24, "seat": 0.11, "purity": 0.09, "health": 0.09},
        )

    stage = sentiment.stage or ""
    reg = sentiment.regulation_env or ""
    h_reg = sentiment.height_regime or ""

    if stage in ("冰点期", "退潮期") or sentiment.high_board_nuclear_count >= 2 or sentiment.score < 36.0:
        return (
            "冰点退潮抗跌",
            "🧊 冰点退潮抗跌范式（弱市护盘优先：重多日逆势抗跌与超额趋势 + 机构锁仓，淡化高位连板）",
            {"rps": 0.27, "capital": 0.20, "space": 0.16, "seat": 0.16, "purity": 0.11, "health": 0.10},
        )

    if (
        sentiment.max_lbc >= 5
        and stage in ("修复期", "发酵期", "高潮期")
        and reg not in ("严控异动", "高压压制")
        and sentiment.high_board_nuclear_count == 0
    ):
        return (
            "空间连板顺风",
            "🔥 空间连板顺风范式（情绪顺风打开高度：重10日空间身位 + 多日主升超额，兼顾资金容量）",
            {"rps": 0.23, "capital": 0.18, "space": 0.30, "seat": 0.11, "purity": 0.09, "health": 0.09},
        )

    if (
        sentiment.max_lbc <= 3
        or h_reg.startswith("强压制")
        or reg in ("严控异动", "高压压制")
        or stage == "分歧期"
    ):
        return (
            "趋势中军抱团",
            "🛡️ 趋势中军抱团范式（控高/分歧周期：重5/10/20日超额主升 + 大资金堆量吸金 + 机构席位，淡化纯连板）",
            {"rps": 0.29, "capital": 0.27, "space": 0.12, "seat": 0.13, "purity": 0.10, "health": 0.09},
        )

    return (
        "均衡主升",
        "⚖️ 均衡主升共识范式（空间身位 × 多日超额趋势 × 大资金容量均衡选龙）",
        {"rps": 0.25, "capital": 0.22, "space": 0.24, "seat": 0.11, "purity": 0.09, "health": 0.09},
    )


def score_candidate(
    *,
    quote: StockQuote,
    session: SessionType,
    config: StrategyConfig,
    tech: TechnicalMetrics,
    theme_match: ThemeMatchResult,
    theme_heat_map: dict[str, ThemeHeat],
    pop_item: PopularityItem | None,
    zt_item: LimitPoolItem | None,
    zb_item: LimitPoolItem | None,
    qs_item: LimitPoolItem | None,
    avg_5d_amount_yi: float = 0.0,
    max_lbc_5d: int = 0,
    zt_days_5d: int = 0,
    multi_day_days: int = 1,
    amount_scale_factor: float | None = None,
    sentiment: MarketSentiment | None = None,
    dragon_tiger: DragonTigerInfo | None = None,
    cached_purity: dict[str, Any] | None = None,
    max_lbc_10d: int = 0,
    zt_days_10d: int = 0,
    theme_amt_share_pct: float = 0.0,
    theme_reliability_score: float = 0.0,
    supply_chain_tag: str = "",
) -> tuple[ScoreBreakdown, list[str], list[str]]:
    """Compute 6-Dimension Slow Multi-Day Dragon Consensus + Dual-Track Popularity/Rally scores (0-100)."""
    reasons: list[str] = []
    risk_flags: list[str] = []

    is_midday = session == SessionType.MIDDAY
    sess_cfg = (
        config.sessions.auction
        if session == SessionType.AUCTION
        else (
            config.sessions.midday
            if is_midday
            else (config.sessions.tail if session == SessionType.TAIL else config.sessions.close)
        )
    )
    scale = amount_scale_factor if (amount_scale_factor is not None and amount_scale_factor > 0) else sess_cfg.amount_scale_factor
    est_amount_yi = round(quote.amount_yi * scale, 2)
    est_turnover = round(quote.turnover_pct * scale, 2)
    is_20cm = quote.board in (BoardType.CHINEXT, BoardType.STAR)

    # Stable multi-day institutional liquidity anchors (prevents morning volume noise from reshuffling leaders)
    stable_amt_yi = (
        round(avg_5d_amount_yi * 0.72 + est_amount_yi * 0.28, 2)
        if avg_5d_amount_yi > 0
        else est_amount_yi
    )
    slow_amt_yi = (
        round(avg_5d_amount_yi * 0.85 + est_amount_yi * 0.15, 2)
        if avg_5d_amount_yi > 0
        else est_amount_yi
    )

    lbc = zt_item.limit_up_days if zt_item else 0
    eff_max_lbc_5d = max(lbc, max_lbc_5d)
    eff_max_lbc_10d = max(eff_max_lbc_5d, max_lbc_10d)
    eff_zt_10d = max(zt_days_10d, zt_days_5d, 1 if zt_item else 0)
    is_trend_broken = (
        (tech.ma10 > 0 and quote.price < tech.ma10 * 0.96)
        or (quote.pct_chg <= -7.5 and tech.vwap_diff_pct < -2.0)
    )
    zt_stat_ct = (
        zt_item.zt_stat_count
        if zt_item
        else (zb_item.zt_stat_count if zb_item else (qs_item.zt_stat_count if qs_item else 0))
    )

    # ==================================================================
    # 6-DIMENSION SLOW MULTI-DAY DRAGON CONSENSUS (~90% SLOW + 10% TODAY)
    # ==================================================================
    regime_mode, _, w = resolve_dragon_regime(sentiment)

    # Dim 1: 多日超额主升 & MA10趋势持久度 (Multi-Day RPS + Persistence)
    has_real_rps = (tech.rps_5d_pct != 0.0 or tech.rps_10d_pct != 0.0 or tech.rps_20d_pct != 0.0)
    eff_rps5 = tech.rps_5d_pct if has_real_rps else tech.ret_5d_pct
    eff_rps10 = tech.rps_10d_pct if has_real_rps else (tech.ret_5d_pct * 0.60 + tech.ret_20d_pct * 0.40)
    eff_rps20 = tech.rps_20d_pct if has_real_rps else tech.ret_20d_pct

    r5_part = _clamp(36.0 + eff_rps5 * 2.1, 8.0, 98.0)
    r10_part = _clamp(34.0 + eff_rps10 * 1.45, 8.0, 98.0)
    r20_part = _clamp(32.0 + eff_rps20 * 1.05, 8.0, 98.0)
    rps_blend = r5_part * 0.35 + r10_part * 0.30 + r20_part * 0.35

    if tech.days_above_ma10_20d > 0:
        persist_part = _clamp(tech.days_above_ma10_20d * 4.8, 12.0, 96.0)
    elif tech.is_ma_bullish:
        persist_part = 82.0
    elif tech.ma5 > 0 and quote.price >= tech.ma5 * 0.99:
        persist_part = 65.0
    elif tech.ma10 > 0 and quote.price >= tech.ma10 * 0.985:
        persist_part = 48.0
    else:
        persist_part = 28.0

    if tech.is_new_high_60d or (qs_item and qs_item.is_new_high):
        persist_part = _clamp(persist_part + 10.0)
    elif tech.is_new_high_20d:
        persist_part = _clamp(persist_part + 6.0)

    multi_rps_score = round(_clamp(rps_blend * 0.68 + persist_part * 0.32), 1)
    if has_real_rps and tech.rps_20d_pct >= 18.0:
        reasons.append(f"20日跑赢双创科技 +{tech.rps_20d_pct:.1f}%（MA10站稳 {tech.days_above_ma10_20d}/20日）")

    # Dim 2: 多日资金统治力 (5日均额 + 5日/20日持续堆量 + 主线吸金占比)
    if slow_amt_yi >= 55.0:
        cap_base = 98.0
    elif slow_amt_yi >= 28.0:
        cap_base = 84.0 + (slow_amt_yi - 28.0) * 0.52
    elif slow_amt_yi >= 14.0:
        cap_base = 68.0 + (slow_amt_yi - 14.0) * 1.14
    elif slow_amt_yi >= 6.0:
        cap_base = 46.0 + (slow_amt_yi - 6.0) * 2.75
    else:
        cap_base = _clamp(slow_amt_yi * 7.5, 10.0, 46.0)

    accum_bonus = 0.0
    if tech.amt_20d_avg_yi > 0:
        r_amt = tech.amt_5d_to_20d_ratio
        if r_amt >= 1.80:
            accum_bonus = 10.0
            reasons.append(f"多日持续堆量（5日/20日均额 {r_amt:.2f}x）")
        elif r_amt >= 1.35:
            accum_bonus = 6.0
        elif r_amt >= 1.10:
            accum_bonus = 2.5
        elif r_amt < 0.70:
            accum_bonus = -6.0

    share_bonus = (
        10.0 if theme_amt_share_pct >= 18.0 else (6.0 if theme_amt_share_pct >= 10.0 else (2.5 if theme_amt_share_pct >= 5.0 else 0.0))
    )
    capital_dom_score = round(_clamp(cap_base + accum_bonus + share_bonus), 1)

    # Dim 3: 10日空间身位 & 逆势抗跌韧性 & 跨日记忆
    if eff_max_lbc_10d >= 5:
        height_part = 96.0
    elif eff_max_lbc_10d == 4:
        height_part = 90.0
    elif eff_max_lbc_10d == 3:
        height_part = 82.0
    elif eff_max_lbc_10d == 2:
        height_part = 70.0
    elif eff_max_lbc_10d == 1:
        height_part = 52.0
    else:
        height_part = 24.0

    gene_bonus = min(max(eff_zt_10d, zt_stat_ct) * 5.5 + tech.zt_count_20d * 3.5, 22.0)
    strong_bonus = min(tech.strong_days_10d * (4.0 if regime_mode == "趋势中军抱团" else 3.2), 16.0)
    resil_bonus = min(tech.resilience_days_10d * (7.0 if regime_mode == "冰点退潮抗跌" else 4.5), 18.0)
    persist_days_bonus = min(max(multi_day_days - 1, 0) * 5.5, 14.0) if not is_trend_broken else 0.0

    height_mult = 0.65 if regime_mode == "冰点退潮抗跌" else (0.76 if regime_mode == "趋势中军抱团" else 0.85)
    space_raw = _clamp(height_part * height_mult + gene_bonus + strong_bonus + resil_bonus + persist_days_bonus)
    if is_trend_broken:
        space_raw *= 0.48
    space_resilience_score = round(_clamp(space_raw), 1)

    if tech.resilience_days_10d >= 2 and not is_trend_broken:
        reasons.append(f"近10日大盘回踩时逆势抗跌 {tech.resilience_days_10d} 次（真龙韧性）")
    if eff_max_lbc_10d >= 2 and lbc == 0 and not is_trend_broken:
        reasons.append(f"近10日最高 {eff_max_lbc_10d} 连板真龙基因（休整未破位，保留核心身位）")
    elif multi_day_days >= 2 and not is_trend_broken:
        reasons.append(f"近5个交易日跨 {multi_day_days} 日稳居主线核心池")

    # Dim 4: 筹码席位质量 (龙虎榜机构/游资锁仓 vs 拉萨/砸盘 + 大资金稳态 + 阻尼人气共识)
    seat_raw = 50.0
    if dragon_tiger is not None:
        sv = dragon_tiger.seat_verdict or ""
        if sv == "🟢 机构/游资锁仓共振":
            seat_raw += 30.0
        elif sv == "🟡 正常游资博弈":
            seat_raw += 12.0
        elif sv.startswith("⚠️"):
            seat_raw -= 10.0
        elif "机构大举净卖出" in sv:
            seat_raw -= 34.0
        elif sv.startswith("🔴"):
            seat_raw -= 30.0
        if dragon_tiger.inst_net_yi >= 0.8:
            seat_raw += 6.0
    else:
        if slow_amt_yi >= 25.0 and quote.float_mv_yi >= 200.0:
            seat_raw += 14.0
        if eff_max_lbc_10d >= 3 and not is_trend_broken:
            seat_raw += 10.0

    if 4.5 <= est_turnover <= 24.0:
        seat_raw += 8.0
    elif est_turnover > 35.0:
        seat_raw -= 10.0

    if pop_item is not None and pop_item.rank > 0:
        seat_raw += 8.0 if pop_item.rank <= 15 else (5.0 if pop_item.rank <= 40 else (2.0 if pop_item.rank <= 80 else 0.0))
    seat_quality_score = round(_clamp(seat_raw), 1)

    # Dim 5: 产业正宗度 & 跨日催化纯度锚 (F10深度 + 多日主线热度 + SQLite跨日AI/规则纯度锚)
    primary_heat = theme_heat_map.get(theme_match.primary_theme_id)
    heat_md = (
        primary_heat.multiday_heat_score
        if (primary_heat and primary_heat.multiday_heat_score > 0)
        else (primary_heat.heat_score if primary_heat else 45.0)
    )
    purity_raw = theme_match.purity_score * 0.55 + heat_md * 0.45
    cached_grade = str((cached_purity or {}).get("authenticity_grade") or "").strip()
    purity_veto_pen = 0.0
    if cached_grade == "正宗核心真龙":
        purity_raw = max(86.0, purity_raw + 16.0)
    elif cached_grade == "产业链强受益":
        purity_raw += 7.0
    elif cached_grade == "蹭概念边缘杂毛":
        purity_raw = min(26.0, purity_raw - 35.0)
        purity_veto_pen = 16.0
    elif cached_grade == "逻辑证伪警示":
        purity_raw = min(16.0, purity_raw - 45.0)
        purity_veto_pen = 22.0
    if theme_reliability_score > 0.0:
        rel_adj = _clamp((theme_reliability_score - 58.0) * 0.28, -10.0, 9.0)
        purity_raw += rel_adj
        if theme_reliability_score >= 76.0:
            sc_part = f"({supply_chain_tag})" if supply_chain_tag else ""
            reasons.append(f"题材宏观强顺风{sc_part}（可靠性 {theme_reliability_score:.0f} 分）")
        elif theme_reliability_score <= 43.0:
            sc_part = f"({supply_chain_tag})" if supply_chain_tag else ""
            risk_flags.append(f"题材/产业链处于宏观逆风承压区{sc_part}（可靠性 {theme_reliability_score:.0f} 分），严禁盲追高")
    purity_catalyst_score = round(_clamp(purity_raw), 1)

    # Dim 6: 当日健康度校验 (仅占 9-10% 权重，防核按钮但不让盘中微波动洗牌)
    if is_trend_broken:
        today_health_score = 18.0
    elif quote.is_limit_up or zt_item is not None:
        today_health_score = 94.0
    elif quote.pct_chg >= 3.0 and tech.vwap_diff_pct >= -0.5:
        today_health_score = 86.0
    elif quote.pct_chg >= -3.5 and (tech.ma10 <= 0 or quote.price >= tech.ma10 * 0.98):
        today_health_score = round(_clamp(78.0 + max(-6.0, min(quote.pct_chg * 1.2, 6.0))), 1)
    else:
        today_health_score = 46.0

    dragon_raw = (
        multi_rps_score * w["rps"]
        + capital_dom_score * w["capital"]
        + space_resilience_score * w["space"]
        + seat_quality_score * w["seat"]
        + purity_catalyst_score * w["purity"]
        + today_health_score * w["health"]
        - purity_veto_pen
    )
    if is_trend_broken:
        dragon_raw -= 16.0
    dragon_status_score = round(_clamp(dragon_raw), 1)

    # ==================================================================
    # TRACK A: 人气龙评分 (Popularity Leader Score, 0-100)
    # ==================================================================
    if pop_item is not None and pop_item.rank > 0:
        r = pop_item.rank
        if r <= 5:
            rank_base = 96.0
        elif r <= 15:
            rank_base = 88.0 - (r - 5) * 0.75
        elif r <= 35:
            rank_base = 80.5 - (r - 15) * 0.70
        elif r <= 70:
            rank_base = 66.5 - (r - 35) * 0.60
        else:
            rank_base = max(28.0, 45.5 - (r - 70) * 0.45)
        surge_bonus = _clamp(max(pop_item.rank_change, 0) * 0.35 + max(pop_item.hist_rank_change, 0) * 0.25, 0.0, 6.0)
        pop_rank_part = _clamp(rank_base + surge_bonus)
        if r <= 20:
            reasons.append(f"东财全市场人气榜第 {r} 名（高辨识度人气核心）")
        elif r <= 50:
            reasons.append(f"东财人气榜前50（第 {r} 名，市场关注度高）")
    else:
        pop_rank_part = 42.0 if (eff_max_lbc_10d >= 2 or slow_amt_yi >= 30.0) else (26.0 if stable_amt_yi >= 18.0 else 14.0)

    if stable_amt_yi >= 55.0:
        pop_liq_part = 98.0
        reasons.append(f"大资金容量核心（5日均额 {avg_5d_amount_yi or est_amount_yi:.1f} 亿 / 今日约 {est_amount_yi:.1f} 亿）")
    elif stable_amt_yi >= 28.0:
        pop_liq_part = 85.0 + (stable_amt_yi - 28.0) * 0.48
    elif stable_amt_yi >= 14.0:
        pop_liq_part = 70.0 + (stable_amt_yi - 14.0) * 1.07
    elif stable_amt_yi >= 6.0:
        pop_liq_part = 50.0 + (stable_amt_yi - 6.0) * 2.5
    else:
        pop_liq_part = _clamp(stable_amt_yi * 8.3, 10.0, 50.0)

    gene_score = 20.0
    if lbc >= 3:
        gene_score = min(100.0, 82.0 + lbc * 4.5)
        reasons.append(f"{lbc}连板高标辨识度")
    elif lbc == 2:
        gene_score = 78.0
        reasons.append("2连板梯队晋级")
    elif lbc == 1:
        gene_score = 62.0
    elif eff_max_lbc_10d >= 3 and not is_trend_broken:
        gene_score = min(92.0, 74.0 + eff_max_lbc_10d * 3.5)
    elif eff_max_lbc_10d == 2 and not is_trend_broken:
        gene_score = 66.0
    elif zb_item is not None:
        gene_score = 54.0

    gene_score += min(max(eff_zt_10d, zt_stat_ct, tech.zt_count_20d) * 6.5, 24.0)
    if tech.zt_count_20d >= 2 and lbc == 0:
        reasons.append(f"近20日含 {tech.zt_count_20d} 次涨停，股性活跃")
    pop_gene_part = _clamp(gene_score)

    if 6.0 <= est_turnover <= 24.0:
        pop_turn_part = 90.0
    elif 3.5 <= est_turnover < 6.0:
        pop_turn_part = 72.0 + (est_turnover - 3.5) * 7.2
    elif 24.0 < est_turnover <= 35.0:
        pop_turn_part = 90.0 - (est_turnover - 24.0) * 2.4
    elif est_turnover > 35.0:
        pop_turn_part = max(25.0, 63.0 - (est_turnover - 35.0) * 2.5)
        risk_flags.append(f"换手率偏高（{'折算' if is_midday else ''}{est_turnover:.1f}%），谨防筹码松动")
    else:
        pop_turn_part = max(20.0, est_turnover * 18.0)

    pw = config.scoring.popularity_weights
    popularity_score = round(
        _clamp(
            pop_rank_part * pw.rank_score
            + pop_liq_part * pw.liquidity_score
            + pop_gene_part * pw.board_gene_score
            + pop_turn_part * pw.turnover_health
        ),
        1,
    )

    # ==================================================================
    # TRACK B: 领涨龙评分 (Rally Leader Score, 0-100)
    # ==================================================================
    norm_pct = (quote.pct_chg / 20.0) * 100.0 if is_20cm else (quote.pct_chg / 10.0) * 100.0
    pct_score = _clamp(norm_pct * 0.85 + 16.0)
    if is_20cm and quote.pct_chg >= 9.0:
        pct_score = _clamp(pct_score + 10.0)
        reasons.append(f"20cm高弹性先锋（涨幅 {quote.pct_chg:+.2f}%）")
    elif not is_20cm and quote.pct_chg >= 5.5:
        reasons.append(f"主板领涨走强（涨幅 {quote.pct_chg:+.2f}%）")

    rps_bonus = _clamp(tech.rps_vs_tech_pct * 1.8, -12.0, 16.0)
    multi_day_strength = _clamp(multi_rps_score * 0.80 + (50.0 + rps_bonus) * 0.20)
    rally_strength_part = _clamp(pct_score * 0.38 + multi_day_strength * 0.62)
    if tech.rps_vs_tech_pct >= 4.0:
        reasons.append(f"强于双创科技基准 +{tech.rps_vs_tech_pct:.1f}%")

    vwap_pos = _clamp(56.0 + tech.vwap_diff_pct * 7.5, 16.0, 94.0)
    above_part = _clamp(tech.above_vwap_ratio * 100.0)
    pullback_pen = _clamp(tech.pullback_from_high_pct * 6.5, 0.0, 42.0)
    late_bonus = _clamp(tech.late_momentum_pct * 3.0, -10.0, 10.0)
    rally_intraday_part = _clamp(vwap_pos * 0.40 + above_part * 0.36 + (100.0 - pullback_pen) * 0.24 + late_bonus * 0.4)
    if tech.vwap_diff_pct >= 0.3 and tech.above_vwap_ratio >= 0.65:
        reasons.append(f"分时承接强（全段 {int(tech.above_vwap_ratio * 100)}% 站稳均价线 {tech.vwap:.2f} 上方）")

    if zt_item is not None or quote.is_limit_up:
        seal_speed = _first_seal_speed_score(zt_item.first_seal_time if zt_item else "")
        broken_cnt = zt_item.broken_count if zt_item else 0
        seal_amt = max(zt_item.seal_amount_yi if zt_item else 0.0, quote.bid1_seal_yi)
        seal_bonus = min(seal_amt * 8.0, 14.0)
        rally_pioneer_part = _clamp((seal_speed or 72.0) + seal_bonus - broken_cnt * 7.5)
        if zt_item and zt_item.first_seal_time and zt_item.first_seal_time <= "10:15:00":
            reasons.append(f"早盘率先封板（首封 {zt_item.first_seal_time}）")
    elif zb_item is not None:
        rally_pioneer_part = _clamp(66.0 - max(tech.pullback_from_high_pct - 2.0, 0.0) * 5.5)
    else:
        vol_push = _clamp((quote.volume_ratio - 1.0) * 14.0, 0.0, 22.0)
        hist_pioneer_floor = 64.0 if (eff_max_lbc_10d >= 3 and not is_trend_broken) else (52.0 if (eff_max_lbc_10d == 2 and not is_trend_broken) else 0.0)
        rally_pioneer_part = _clamp(max(norm_pct * 0.65 + vol_push + (10.0 if qs_item else 0.0), hist_pioneer_floor))

    trend_base = 42.0
    if tech.is_ma_bullish:
        trend_base += 24.0
        reasons.append("MA5/MA10/MA20 多头排列")
    elif quote.price >= tech.ma5 > 0:
        trend_base += 12.0
    if tech.is_new_high_60d or (qs_item and qs_item.is_new_high):
        trend_base += 20.0
        reasons.append("创阶段新高突破")
    elif tech.is_new_high_20d:
        trend_base += 13.0
        reasons.append("创20日新高")
    vol_boost = _clamp((max(tech.vol_ratio_5d, quote.volume_ratio) - 1.0) * 11.0, -5.0, 18.0)
    if max(tech.vol_ratio_5d, quote.volume_ratio) >= 1.8:
        reasons.append(f"显著放量（量比 {max(tech.vol_ratio_5d, quote.volume_ratio):.2f}x）")
    rally_trend_part = _clamp(trend_base + vol_boost)

    rw = config.scoring.rally_weights
    rally_score = round(
        _clamp(
            rally_strength_part * rw.relative_strength
            + rally_intraday_part * rw.intraday_structure
            + rally_pioneer_part * rw.pioneer_seal_quality
            + rally_trend_part * rw.trend_volume_breakout
        ),
        1,
    )

    # ==================================================================
    # TRACK C: 题材共振 + 可买入健康度 - 风控扣分
    # ==================================================================
    heat_val = primary_heat.heat_score if primary_heat else 45.0
    theme_resonance_score = round(_clamp(heat_val * 0.55 + theme_match.purity_score * 0.45), 1)
    if len(theme_match.matched_theme_names) >= 2:
        reasons.append(f"多主线叠加共振（{' + '.join(theme_match.matched_theme_names[:3])}）")

    buyability = 82.0
    risk_penalty = 0.0

    max_bias = sess_cfg.max_bias_ma5
    if tech.bias_ma5_pct > max_bias:
        over = tech.bias_ma5_pct - max_bias
        pen = min(over * 1.5, 16.0)
        risk_penalty += pen
        buyability -= min(over * 2.2, 30.0)
        risk_flags.append(f"偏离5日均线较远（乖离率 +{tech.bias_ma5_pct:.1f}%），谨防短线回踩")

    max_pb = sess_cfg.max_pullback_from_high
    if tech.pullback_from_high_pct > max_pb and not quote.is_limit_up:
        over_pb = tech.pullback_from_high_pct - max_pb
        pen = min(over_pb * 2.4, 20.0)
        risk_penalty += pen
        buyability -= min(over_pb * 4.0, 32.0)
        risk_flags.append(f"盘中冲高回落 {tech.pullback_from_high_pct:.1f}%，上方存在抛压")

    if tech.vwap_diff_pct < -1.2:
        pen = min(abs(tech.vwap_diff_pct) * 3.0, 12.0)
        risk_penalty += pen
        buyability -= 18.0
        risk_flags.append(f"现价低于分时均价线 {tech.vwap_diff_pct:.1f}%，承接偏弱")

    if quote.is_one_word_limit_up:
        buyability = 10.0
        risk_flags.append("一字涨停板，买盘拥挤难以直接成交")

    if est_turnover > sess_cfg.max_turnover_pct and not quote.is_limit_up:
        risk_penalty += 10.0
        buyability -= 22.0

    if zb_item is not None and zb_item.broken_count >= 2:
        risk_penalty += min(zb_item.broken_count * 3.0, 12.0)
        risk_flags.append(f"盘中多次炸板（{zb_item.broken_count}次），分歧较大")

    buyability_score = round(_clamp(buyability), 1)
    risk_penalty = round(risk_penalty, 1)

    # Composite is anchored heavily on the 6-dim Multi-Day Dragon Consensus (58%) + Dual-Track (22%) + Theme (12%) + Buyability (8%)
    leader_core = max(popularity_score, rally_score) * 0.65 + min(popularity_score, rally_score) * 0.35
    composite = round(
        _clamp(
            dragon_status_score * 0.58
            + leader_core * 0.22
            + theme_resonance_score * 0.12
            + buyability_score * 0.08
            - risk_penalty * 0.60
        ),
        1,
    )

    breakdown = ScoreBreakdown(
        popularity_score=popularity_score,
        popularity_rank_part=round(pop_rank_part, 1),
        popularity_liquidity_part=round(pop_liq_part, 1),
        popularity_gene_part=round(pop_gene_part, 1),
        popularity_turnover_part=round(pop_turn_part, 1),
        rally_score=rally_score,
        rally_strength_part=round(rally_strength_part, 1),
        rally_intraday_part=round(rally_intraday_part, 1),
        rally_pioneer_part=round(rally_pioneer_part, 1),
        rally_trend_part=round(rally_trend_part, 1),
        dragon_status_score=dragon_status_score,
        dragon_regime_mode=regime_mode,
        multi_rps_score=multi_rps_score,
        capital_dom_score=capital_dom_score,
        space_resilience_score=space_resilience_score,
        seat_quality_score=seat_quality_score,
        purity_catalyst_score=purity_catalyst_score,
        today_health_score=today_health_score,
        theme_resonance_score=theme_resonance_score,
        buyability_score=buyability_score,
        risk_penalty=risk_penalty,
        composite_score=composite,
    )

    reasons = list(dict.fromkeys(reasons))
    risk_flags = list(dict.fromkeys(risk_flags))
    return breakdown, reasons, risk_flags
