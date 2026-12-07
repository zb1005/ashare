from __future__ import annotations

from dataclasses import dataclass

from ashare_hunter.config import StrategyConfig
from ashare_hunter.models import (
    BoardType,
    KeyLevels,
    LimitPoolItem,
    MarketSentiment,
    ScoreBreakdown,
    SessionType,
    StockQuote,
    TechnicalMetrics,
)


@dataclass
class TradePlanDecision:
    leader_role: str
    buyable: bool
    unbuyable_reason: str
    buy_strategy: str
    action_plan: str
    key_levels: KeyLevels
    extra_risk_flags: list[str]


def _classify_leader_role(
    score: ScoreBreakdown,
    quote: StockQuote,
    est_amount_yi: float,
    tech: TechnicalMetrics,
    is_benchmark: bool,
) -> str:
    if is_benchmark:
        return "板块风向标"
    if score.popularity_score >= 70.0 and score.rally_score >= 70.0:
        return "双料核心龙"
    if est_amount_yi >= 35.0 and quote.float_mv_yi >= 500.0 and tech.is_ma_bullish and not quote.is_limit_up:
        if score.popularity_score >= score.rally_score + 8.0:
            return "人气龙"
        return "趋势中军"
    if score.popularity_score >= score.rally_score + 4.0:
        return "人气龙"
    if score.rally_score >= score.popularity_score + 4.0:
        return "领涨龙"
    return "双料核心龙" if score.composite_score >= 70.0 else "领涨龙"


def _compute_key_levels(quote: StockQuote, tech: TechnicalMetrics) -> KeyLevels:
    support_vwap = round(tech.vwap, 2) if tech.vwap > 0 else round(quote.price * 0.985, 2)
    support_ma5 = round(tech.ma5, 2) if tech.ma5 > 0 else round(quote.price * 0.96, 2)
    support_ma10 = round(tech.ma10, 2) if tech.ma10 > 0 else round(quote.price * 0.93, 2)
    resistance = round(max(quote.high, quote.limit_up_price if quote.limit_up_price > 0 else quote.high), 2)
    # Conservative stop-loss reference: tighter of MA5 * 0.985 or -5% from current price
    stop_ref = round(max(min(support_ma5 * 0.985, quote.price * 0.955), quote.price * 0.92), 2)
    return KeyLevels(
        support_vwap=support_vwap,
        support_ma5=support_ma5,
        support_ma10=support_ma10,
        resistance_high=resistance,
        stop_loss_ref=stop_ref,
    )


def plan_trade_action(
    *,
    quote: StockQuote,
    session: SessionType,
    config: StrategyConfig,
    sentiment: MarketSentiment,
    score: ScoreBreakdown,
    tech: TechnicalMetrics,
    zt_item: LimitPoolItem | None,
    zb_item: LimitPoolItem | None,
) -> TradePlanDecision:
    """Determine buyability, separate unbuyable benchmarks, and generate session-specific trade plans."""
    is_midday = session == SessionType.MIDDAY
    is_20cm = quote.board in (BoardType.CHINEXT, BoardType.STAR)
    scale = config.sessions.midday.amount_scale_factor if is_midday else config.sessions.close.amount_scale_factor
    est_amount_yi = round(quote.amount_yi * scale, 2)
    est_turnover = round(quote.turnover_pct * scale, 2)
    seal_amt = max(zt_item.seal_amount_yi if zt_item else 0.0, quote.bid1_seal_yi)
    seal_ratio = (seal_amt / max(quote.amount_yi, 0.1)) if quote.is_limit_up else 0.0
    key_levels = _compute_key_levels(quote, tech)
    extra_risks: list[str] = []

    if sentiment.stage in ("冰点期", "退潮期"):
        extra_risks.append(f"当前市场处于{sentiment.stage}，务必严控仓位与止损纪律")

    # ------------------------------------------------------------------
    # Rule 1: Severe distribution / crash-from-high filter (避雷)
    # ------------------------------------------------------------------
    if (
        not quote.is_limit_up
        and tech.pullback_from_high_pct >= 7.0
        and tech.vwap_diff_pct <= -1.2
        and est_turnover >= 28.0
    ):
        role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
        return TradePlanDecision(
            leader_role=role,
            buyable=False,
            unbuyable_reason="高位巨量冲高回落且跌破分时均线，疑似资金派发，暂不介入",
            buy_strategy="观望避雷",
            action_plan="盘中派发特征明显，回避接飞刀，仅等待缩量止跌企稳后再观察。",
            key_levels=key_levels,
            extra_risk_flags=extra_risks,
        )

    # ------------------------------------------------------------------
    # Rule 2: Deep intraday decline filter (不接下跌飞刀)
    # ------------------------------------------------------------------
    min_dip = config.sessions.midday.trend_dip_pct_min if is_midday else config.sessions.close.trend_dip_pct_min
    if quote.pct_chg < min_dip:
        role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
        return TradePlanDecision(
            leader_role=role,
            buyable=False,
            unbuyable_reason=f"当日跌幅 {quote.pct_chg:.2f}% 偏弱，尚未出现企稳转强信号",
            buy_strategy="等待企稳",
            action_plan=f"暂不左侧抄底，关注 {key_levels.support_ma5:.2f}/{key_levels.support_ma10:.2f} 均线支撑企稳后的弱转强信号。",
            key_levels=key_levels,
            extra_risk_flags=extra_risks,
        )

    # ==================================================================
    # SESSION A: 午盘扫描 (11:30 -> 面向下午 13:00-15:00 实操)
    # ==================================================================
    if is_midday:
        mcfg = config.sessions.midday
        # Already sealed limit-up at 11:30 -> Benchmark (cannot directly buy right now)
        if quote.is_limit_up or zt_item is not None:
            lbc = zt_item.limit_up_days if zt_item else 1
            reason = (
                f"午盘已一字封死涨停（{lbc}板，封单 {seal_amt:.2f} 亿），当前无法直接买入，作板块情绪风向标"
                if quote.is_one_word_limit_up
                else f"午盘已封涨停（封单 {seal_amt:.2f} 亿），当前排板难成交；可作为主线情绪锚定，若下午开板回踩不破均线再盯回封"
            )
            return TradePlanDecision(
                leader_role="板块风向标",
                buyable=False,
                unbuyable_reason=reason,
                buy_strategy="情绪风向标",
                action_plan="以该标的封单稳定性判断下午主线强弱；若坚挺封死，优先切入同主线半路/20cm弹性标的。",
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        # Case M1: 炸板回封/分歧承接观察
        if zb_item is not None and quote.pct_chg >= 2.0 and tech.vwap_diff_pct >= -1.2:
            role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
            return TradePlanDecision(
                leader_role=role,
                buyable=True,
                unbuyable_reason="",
                buy_strategy="炸板回封观察",
                action_plan=(
                    f"上午曾触及涨停后分歧换手，现价 {quote.price:.2f}（分时均价 {key_levels.support_vwap:.2f}）。"
                    f"下午开盘观察分时均价线承接，若板块回流且放量突破前高 {key_levels.resistance_high:.2f} 可考虑半路/回封跟随。"
                ),
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        # Case M2: 午盘半路 / 强势领涨
        pct_lo = mcfg.halfway_20cm_pct_min if is_20cm else mcfg.halfway_main_pct_min
        pct_hi = mcfg.halfway_20cm_pct_max if is_20cm else mcfg.halfway_main_pct_max
        if pct_lo <= quote.pct_chg <= pct_hi and tech.vwap_diff_pct >= -0.8:
            role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
            strategy_name = "20cm午盘半路" if is_20cm else "午盘半路领涨"
            return TradePlanDecision(
                leader_role=role,
                buyable=True,
                unbuyable_reason="",
                buy_strategy=strategy_name,
                action_plan=(
                    f"上午量价共振且站稳分时均线 {key_levels.support_vwap:.2f} 附近。"
                    f"下午 13:00-14:00 若回踩均价线不破或放量突破上午高点 {key_levels.resistance_high:.2f}，可顺势分批介入，止损参考 {key_levels.stop_loss_ref:.2f}。"
                ),
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        # Case M3: 接近涨停的强攻标的（未封死）
        if quote.pct_chg > pct_hi:
            role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
            return TradePlanDecision(
                leader_role=role,
                buyable=True,
                unbuyable_reason="",
                buy_strategy="冲板确认/打板观察",
                action_plan=(
                    f"午盘涨幅已达 {quote.pct_chg:+.2f}%，逼近涨停位 {quote.limit_up_price:.2f}。"
                    f"切忌盲目高位挂单，下午仅在放量封板确认或回踩分时均线 {key_levels.support_vwap:.2f} 承接有力时小仓博弈。"
                ),
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        # Case M4: 趋势中军 / 均线低吸
        if mcfg.trend_dip_pct_min <= quote.pct_chg < pct_lo and (
            tech.is_ma_bullish or est_amount_yi >= 12.0 or score.popularity_score >= 60.0
        ):
            role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
            return TradePlanDecision(
                leader_role=role,
                buyable=True,
                unbuyable_reason="",
                buy_strategy="趋势中军低吸",
                action_plan=(
                    f"科技核心趋势走稳（MA5={key_levels.support_ma5:.2f}，分时均价={key_levels.support_vwap:.2f}）。"
                    f"下午若随大盘分歧回踩均价线或5日线缩量企稳，适合低吸潜伏，不追急拉。"
                ),
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        # Fallback non-compelling midday stock
        role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
        return TradePlanDecision(
            leader_role=role,
            buyable=False,
            unbuyable_reason="上午弹性与分时承接未达午盘介入标准",
            buy_strategy="观察跟踪",
            action_plan="暂列观察池，待放量站上分时均线后再评估。",
            key_levels=key_levels,
            extra_risk_flags=extra_risks,
        )

    # ==================================================================
    # SESSION B: 全天收盘复盘 (15:00 -> 面向次日竞价/盘中交易计划)
    # ==================================================================
    ccfg = config.sessions.close

    # Case C1: 今日涨停标的 -> 区分“一字/巨封风向标” vs “健康换手次日接力”
    if quote.is_limit_up or zt_item is not None:
        lbc = zt_item.limit_up_days if zt_item else 1
        if quote.is_one_word_limit_up or (
            quote.turnover_pct < ccfg.relay_min_turnover and seal_ratio >= 0.45
        ) or seal_ratio > ccfg.relay_max_seal_ratio:
            return TradePlanDecision(
                leader_role="板块风向标",
                buyable=False,
                unbuyable_reason=(
                    f"无量一字板/封单过重（{lbc}板，换手 {quote.turnover_pct:.1f}%，封单 {seal_amt:.2f} 亿），"
                    f"次日大概率一字顶死买不到，列为主线情绪风向标"
                ),
                buy_strategy="情绪风向标",
                action_plan="次日 9:25 观察其竞价封单增减：若维持巨单封死则主线延续，寻找同主线换手龙/20cm弹性标的。",
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        if quote.turnover_pct > ccfg.relay_max_turnover:
            extra_risks.append(f"涨停换手偏大（{quote.turnover_pct:.1f}%），次日需严防高开兑现")

        role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
        return TradePlanDecision(
            leader_role=role,
            buyable=True,
            unbuyable_reason="",
            buy_strategy="次日换手接力",
            action_plan=(
                f"今日充分换手涨停（换手 {quote.turnover_pct:.1f}%，{lbc}板，封单 {seal_amt:.2f} 亿）。"
                f"次日 9:25 竞价理想高开 +2%~+5% 且量能匹配；若小幅低开快速翻红站稳均价线，可博弈换手晋级，忌无量一字追高。"
            ),
            key_levels=key_levels,
            extra_risk_flags=extra_risks,
        )

    # Case C2: 今日炸板或强势分歧核心 -> 次日弱转强/反包观察
    if zb_item is not None and quote.pct_chg >= 1.5:
        role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
        return TradePlanDecision(
            leader_role=role,
            buyable=True,
            unbuyable_reason="",
            buy_strategy="次日弱转强观察",
            action_plan=(
                f"今日盘中冲板分歧（收盘 {quote.pct_chg:+.2f}%，成交 {quote.amount_yi:.1f} 亿）。"
                f"次日重点看竞价是否超预期高开（红盘开盘且高开幅度优于板块）并快速突破今日均价 {key_levels.support_vwap:.2f}，符合则弱转强试错，低开核按钮则直接放弃。"
            ),
            key_levels=key_levels,
            extra_risk_flags=extra_risks,
        )

    # Case C3: 20cm 高弹性领涨先锋（创业板/科创板非涨停大涨）
    if is_20cm and quote.pct_chg >= 7.0 and tech.vwap_diff_pct >= -0.8:
        role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
        return TradePlanDecision(
            leader_role=role,
            buyable=True,
            unbuyable_reason="",
            buy_strategy="20cm弹性先锋",
            action_plan=(
                f"20cm 科技核心放量领涨（{quote.pct_chg:+.2f}%，站稳均价 {key_levels.support_vwap:.2f}）。"
                f"次日避免早盘无脑追高，等待分时回踩均价线或 5日线 {key_levels.support_ma5:.2f} 承接企稳时低吸，或突破今日高点 {key_levels.resistance_high:.2f} 顺势跟随。"
            ),
            key_levels=key_levels,
            extra_risk_flags=extra_risks,
        )

    # Case C4: 趋势中军 / 人气核心 均线分歧低吸
    if ccfg.trend_dip_pct_min <= quote.pct_chg <= ccfg.trend_dip_pct_max and (
        tech.is_ma_bullish or quote.price >= tech.ma5 > 0 or score.popularity_score >= 62.0
    ):
        role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
        strat = "均线分歧低吸" if quote.pct_chg < 5.0 else "趋势加速跟随"
        return TradePlanDecision(
            leader_role=role,
            buyable=True,
            unbuyable_reason="",
            buy_strategy=strat,
            action_plan=(
                f"主线趋势结构健康（MA5={key_levels.support_ma5:.2f} / MA10={key_levels.support_ma10:.2f}，成交 {quote.amount_yi:.1f} 亿）。"
                f"次日优选早盘分歧回踩 5日线 {key_levels.support_ma5:.2f} 或分时均线缩量承接低吸，跌破 {key_levels.stop_loss_ref:.2f} 严格止损。"
            ),
            key_levels=key_levels,
            extra_risk_flags=extra_risks,
        )

    # Default: watch list
    role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
    return TradePlanDecision(
        leader_role=role,
        buyable=False,
        unbuyable_reason="未满足次日精选买点结构（涨幅或均线位置暂不理想）",
        buy_strategy="观察跟踪",
        action_plan="暂列观察池，待出现明确放量突破或主线回流确认后再行介入。",
        key_levels=key_levels,
        extra_risk_flags=extra_risks,
    )
