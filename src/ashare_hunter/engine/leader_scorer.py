from __future__ import annotations

from ashare_hunter.config import StrategyConfig
from ashare_hunter.engine.theme_radar import ThemeMatchResult
from ashare_hunter.models import (
    BoardType,
    LimitPoolItem,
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
) -> tuple[ScoreBreakdown, list[str], list[str]]:
    """Compute dual-track Popularity Leader & Rally Leader scores (0-100) plus reasons & risk flags."""
    reasons: list[str] = []
    risk_flags: list[str] = []

    is_midday = session == SessionType.MIDDAY
    sess_cfg = config.sessions.midday if is_midday else config.sessions.close
    scale = sess_cfg.amount_scale_factor
    est_amount_yi = round(quote.amount_yi * scale, 2)
    est_turnover = round(quote.turnover_pct * scale, 2)
    is_20cm = quote.board in (BoardType.CHINEXT, BoardType.STAR)

    # ==================================================================
    # TRACK A: 人气龙评分 (Popularity Leader Score, 0-100)
    # ==================================================================
    # A1. 东财人气排名 & 排名飙升速度
    if pop_item is not None and pop_item.rank > 0:
        r = pop_item.rank
        if r <= 5:
            rank_base = 98.0
        elif r <= 15:
            rank_base = 90.0 - (r - 5) * 0.8
        elif r <= 35:
            rank_base = 82.0 - (r - 15) * 0.75
        elif r <= 70:
            rank_base = 67.0 - (r - 35) * 0.65
        else:
            rank_base = max(25.0, 44.0 - (r - 70) * 0.5)
        surge_bonus = _clamp(max(pop_item.rank_change, 0) * 0.9 + max(pop_item.hist_rank_change, 0) * 0.35, 0.0, 12.0)
        pop_rank_part = _clamp(rank_base + surge_bonus)
        if r <= 20:
            reasons.append(f"东财全市场人气榜第 {r} 名（高辨识度人气核心）")
        elif r <= 50:
            reasons.append(f"东财人气榜前50（第 {r} 名，市场关注度高）")
    else:
        # Not in top-100 popularity rank: fall back conservatively on amount/zt visibility
        pop_rank_part = 24.0 if est_amount_yi >= 20.0 else 12.0

    # A2. 成交额容量与大资金关注度
    if est_amount_yi >= 60.0:
        pop_liq_part = 98.0
        reasons.append(f"大资金容量核心（{'午盘折算' if is_midday else '全天'}成交约 {est_amount_yi:.1f} 亿）")
    elif est_amount_yi >= 30.0:
        pop_liq_part = 86.0 + (est_amount_yi - 30.0) * 0.4
    elif est_amount_yi >= 15.0:
        pop_liq_part = 72.0 + (est_amount_yi - 15.0) * 0.93
    elif est_amount_yi >= 6.0:
        pop_liq_part = 52.0 + (est_amount_yi - 6.0) * 2.2
    else:
        pop_liq_part = _clamp(est_amount_yi * 8.5, 10.0, 52.0)

    # A3. 连板辨识度 & 涨停基因
    lbc = zt_item.limit_up_days if zt_item else 0
    zt_stat_ct = (
        zt_item.zt_stat_count
        if zt_item
        else (zb_item.zt_stat_count if zb_item else (qs_item.zt_stat_count if qs_item else 0))
    )
    gene_score = 20.0
    if lbc >= 3:
        gene_score = min(100.0, 82.0 + lbc * 4.5)
        reasons.append(f"{lbc}连板高标辨识度")
    elif lbc == 2:
        gene_score = 78.0
        reasons.append("2连板梯队晋级")
    elif lbc == 1:
        gene_score = 62.0
    elif zb_item is not None:
        gene_score = 54.0

    gene_score += min(max(zt_stat_ct, tech.zt_count_20d) * 7.5, 24.0)
    if tech.zt_count_20d >= 2 and lbc == 0:
        reasons.append(f"近20日含 {tech.zt_count_20d} 次涨停，股性活跃")
    pop_gene_part = _clamp(gene_score)

    # A4. 换手率健康度（活跃换手 6%-24% 最佳；过低无流动性，过高警惕派发）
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
    # B1. 当日涨幅强度 & 相对科技基准超额强度 (RPS proxy)
    norm_pct = (quote.pct_chg / 20.0) * 100.0 if is_20cm else (quote.pct_chg / 10.0) * 100.0
    pct_score = _clamp(norm_pct * 0.88 + 14.0)
    if is_20cm and quote.pct_chg >= 9.0:
        pct_score = _clamp(pct_score + 10.0)
        reasons.append(f"20cm高弹性先锋（涨幅 {quote.pct_chg:+.2f}%）")
    elif not is_20cm and quote.pct_chg >= 5.5:
        reasons.append(f"主板领涨走强（涨幅 {quote.pct_chg:+.2f}%）")

    rps_bonus = _clamp(tech.rps_vs_tech_pct * 2.2, -14.0, 18.0)
    ret5_bonus = _clamp(tech.ret_5d_pct * 0.65, -8.0, 14.0)
    rally_strength_part = _clamp(pct_score * 0.72 + (50.0 + rps_bonus + ret5_bonus) * 0.28)
    if tech.rps_vs_tech_pct >= 4.0:
        reasons.append(f"强于双创科技基准 +{tech.rps_vs_tech_pct:.1f}%")

    # B2. 分时结构（VWAP 站稳度 + 回撤控制 + 尾段动量）
    vwap_pos = _clamp(55.0 + tech.vwap_diff_pct * 10.0, 10.0, 96.0)
    above_part = _clamp(tech.above_vwap_ratio * 100.0)
    pullback_pen = _clamp(tech.pullback_from_high_pct * 8.5, 0.0, 48.0)
    late_bonus = _clamp(tech.late_momentum_pct * 5.0, -14.0, 14.0)
    rally_intraday_part = _clamp(vwap_pos * 0.42 + above_part * 0.38 + (100.0 - pullback_pen) * 0.20 + late_bonus * 0.5)
    if tech.vwap_diff_pct >= 0.3 and tech.above_vwap_ratio >= 0.65:
        reasons.append(f"分时承接强（全段 {int(tech.above_vwap_ratio * 100)}% 站稳均价线 {tech.vwap:.2f} 上方）")

    # B3. 板块先锋 & 封板质量
    if zt_item is not None or quote.is_limit_up:
        seal_speed = _first_seal_speed_score(zt_item.first_seal_time if zt_item else "")
        broken_cnt = zt_item.broken_count if zt_item else 0
        seal_amt = max(zt_item.seal_amount_yi if zt_item else 0.0, quote.bid1_seal_yi)
        seal_bonus = min(seal_amt * 8.0, 14.0)
        rally_pioneer_part = _clamp((seal_speed or 72.0) + seal_bonus - broken_cnt * 7.5)
        if zt_item and zt_item.first_seal_time and zt_item.first_seal_time <= "10:15:00":
            reasons.append(f"早盘率先封板（首封 {zt_item.first_seal_time}）")
    elif zb_item is not None:
        # Broken limit still holding high shows strong attack intent
        rally_pioneer_part = _clamp(66.0 - max(tech.pullback_from_high_pct - 2.0, 0.0) * 6.0)
    else:
        # Intraday non-limit-up pioneer (key for midday half-way & 20cm trend leaders)
        vol_push = _clamp((quote.volume_ratio - 1.0) * 18.0, 0.0, 26.0)
        rally_pioneer_part = _clamp(norm_pct * 0.72 + vol_push + (10.0 if qs_item else 0.0))

    # B4. 均线多头趋势 + 放量倍比 + 新高突破
    trend_base = 42.0
    if tech.is_ma_bullish:
        trend_base += 22.0
        reasons.append("MA5/MA10/MA20 多头排列")
    elif quote.price >= tech.ma5 > 0:
        trend_base += 11.0
    if tech.is_new_high_60d or (qs_item and qs_item.is_new_high):
        trend_base += 20.0
        reasons.append("创阶段新高突破")
    elif tech.is_new_high_20d:
        trend_base += 13.0
        reasons.append("创20日新高")
    vol_boost = _clamp((max(tech.vol_ratio_5d, quote.volume_ratio) - 1.0) * 14.0, -6.0, 22.0)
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
    primary_heat = theme_heat_map.get(theme_match.primary_theme_id)
    heat_val = primary_heat.heat_score if primary_heat else 45.0
    theme_resonance_score = round(_clamp(heat_val * 0.55 + theme_match.purity_score * 0.45), 1)
    if len(theme_match.matched_theme_names) >= 2:
        reasons.append(f"多主线叠加共振（{' + '.join(theme_match.matched_theme_names[:3])}）")

    # Buyability health (0-100)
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
        pen = min(over_pb * 2.6, 22.0)
        risk_penalty += pen
        buyability -= min(over_pb * 4.5, 35.0)
        risk_flags.append(f"盘中冲高回落 {tech.pullback_from_high_pct:.1f}%，上方存在抛压")

    if tech.vwap_diff_pct < -1.2:
        pen = min(abs(tech.vwap_diff_pct) * 3.5, 14.0)
        risk_penalty += pen
        buyability -= 20.0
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

    cw = config.scoring.composite_weights
    leader_core = max(popularity_score, rally_score) * 0.65 + min(popularity_score, rally_score) * 0.35
    composite = round(
        _clamp(
            leader_core * cw.leader_core
            + theme_resonance_score * cw.theme_resonance
            + buyability_score * cw.buyability_bonus
            - risk_penalty * 0.85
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
        theme_resonance_score=theme_resonance_score,
        buyability_score=buyability_score,
        risk_penalty=risk_penalty,
        composite_score=composite,
    )

    # Deduplicate while preserving order
    reasons = list(dict.fromkeys(reasons))
    risk_flags = list(dict.fromkeys(risk_flags))
    return breakdown, reasons, risk_flags
