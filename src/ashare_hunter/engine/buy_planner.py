from __future__ import annotations

from dataclasses import dataclass

from ashare_hunter.config import StrategyConfig
from ashare_hunter.models import (
    BoardType,
    ExecutionPlaybook,
    KeyLevels,
    LimitPoolItem,
    MarketSentiment,
    ScoreBreakdown,
    SessionType,
    StockQuote,
    TechnicalMetrics,
    TradeabilityAssessment,
    VolumeProfile,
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
    stop_ref = round(max(min(support_ma5 * 0.985, quote.price * 0.955), quote.price * 0.92), 2)
    return KeyLevels(
        support_vwap=support_vwap,
        support_ma5=support_ma5,
        support_ma10=support_ma10,
        resistance_high=resistance,
        stop_loss_ref=stop_ref,
    )


def _apply_adaptive_stop_loss(decision: TradePlanDecision, quote: StockQuote, tech: TechnicalMetrics) -> TradePlanDecision:
    """Layer stop-loss by (Strategy Type x ATR14% Volatility) so 20cm isn't whipped out and high relays cut fast."""
    p = max(quote.price, 0.01)
    is_20cm = quote.board in (BoardType.CHINEXT, BoardType.STAR)
    atr_pct = tech.atr14_pct if tech.atr14_pct > 0 else (6.5 if is_20cm else 4.5)
    kl = decision.key_levels
    strat = decision.buy_strategy

    if strat in ("次日换手接力", "竞价换手接力", "次日弱转强观察", "竞价弱转强", "炸板回封观察", "冲板确认/打板观察"):
        # Tight structural stop: breaking open/vwap/tight ATR means relay thesis failed
        width_pct = max(4.5, min(6.5, atr_pct * 0.72)) if is_20cm else max(3.0, min(4.8, atr_pct * 0.65))
        base_stop = p * (1.0 - width_pct / 100.0)
        vwap_floor = kl.support_vwap * (0.965 if is_20cm else 0.975) if kl.support_vwap > 0 else base_stop
        stop_p = round(max(min(base_stop, vwap_floor), p * (0.93 if is_20cm else 0.95)), 2)
        tag = f"接力紧止损(ATR {atr_pct:.1f}% → -{width_pct:.1f}%)"
    elif is_20cm and strat in ("20cm弹性先锋", "20cm午盘半路", "竞价抢筹先锋"):
        # 20cm stocks regularly swing 6-8% intraday; give ATR-calibrated room anchored near MA5/MA10
        width_pct = max(5.5, min(8.8, atr_pct * 0.95))
        atr_stop = p * (1.0 - width_pct / 100.0)
        ma_anchor = kl.support_ma5 * 0.98 if kl.support_ma5 > 0 else atr_stop
        stop_p = round(max(min(atr_stop, ma_anchor), p * 0.905), 2)
        tag = f"20cm ATR动态止损(ATR {atr_pct:.1f}% → -{width_pct:.1f}%)"
    else:
        # Trend / MA5 dip / Mainboard halfway: anchor below MA5 with 0.85x ATR cushion
        width_pct = max(4.2, min(7.2, atr_pct * 0.85)) if is_20cm else max(3.8, min(6.2, atr_pct * 0.85))
        atr_stop = p * (1.0 - width_pct / 100.0)
        ma_anchor = kl.support_ma5 * 0.985 if kl.support_ma5 > 0 else atr_stop
        stop_p = round(max(min(atr_stop, ma_anchor), p * (0.915 if is_20cm else 0.93)), 2)
        tag = f"均线ATR缓冲止损(ATR {atr_pct:.1f}% → -{width_pct:.1f}%)"

    kl.stop_loss_ref = stop_p
    kl.stop_loss_rule_tag = tag
    return decision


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
    amount_scale_factor: float | None = None,
) -> TradePlanDecision:
    """Determine buyability, separate unbuyable benchmarks, and generate session-specific trade plans."""
    decision = _plan_trade_action_core(
        quote=quote,
        session=session,
        config=config,
        sentiment=sentiment,
        score=score,
        tech=tech,
        zt_item=zt_item,
        zb_item=zb_item,
        amount_scale_factor=amount_scale_factor,
    )
    return _apply_adaptive_stop_loss(decision, quote, tech)


def _plan_trade_action_core(
    *,
    quote: StockQuote,
    session: SessionType,
    config: StrategyConfig,
    sentiment: MarketSentiment,
    score: ScoreBreakdown,
    tech: TechnicalMetrics,
    zt_item: LimitPoolItem | None,
    zb_item: LimitPoolItem | None,
    amount_scale_factor: float | None = None,
) -> TradePlanDecision:
    is_auction = session == SessionType.AUCTION
    is_midday = session == SessionType.MIDDAY
    is_tail = session == SessionType.TAIL
    is_20cm = quote.board in (BoardType.CHINEXT, BoardType.STAR)
    default_scale = (
        config.sessions.auction.amount_scale_factor
        if is_auction
        else (
            config.sessions.midday.amount_scale_factor
            if is_midday
            else (config.sessions.tail.amount_scale_factor if is_tail else config.sessions.close.amount_scale_factor)
        )
    )
    scale = amount_scale_factor if (amount_scale_factor is not None and amount_scale_factor > 0) else default_scale
    est_amount_yi = round(quote.amount_yi * scale, 2)
    est_turnover = round(quote.turnover_pct * scale, 2)
    seal_amt = max(zt_item.seal_amount_yi if zt_item else 0.0, quote.bid1_seal_yi)
    seal_ratio = (seal_amt / max(quote.amount_yi, 0.1)) if quote.is_limit_up else 0.0
    key_levels = _compute_key_levels(quote, tech)
    extra_risks: list[str] = []

    if sentiment.stage in ("冰点期", "退潮期"):
        extra_risks.append(f"当前市场处于{sentiment.stage}，务必严控仓位与止损纪律")

    # ==================================================================
    # SESSION 0: 盘前 / 集合竞价扫描 (9:15–9:30 -> 面向 9:30 开盘前 15 分钟实操)
    # ==================================================================
    if is_auction:
        acfg = config.sessions.auction
        open_pct = (
            round(((quote.open_price - quote.prev_close) / quote.prev_close) * 100.0, 2)
            if quote.open_price > 0 and quote.prev_close > 0
            else quote.pct_chg
        )
        # If scanned slightly after 09:30, reflect live intraday surge/plunge so already-limit-up or dumping stocks aren't mislabeled
        eff_pct = quote.pct_chg if (quote.amount_yi > 0.5 and abs(quote.pct_chg - open_pct) >= 1.5) else open_pct
        limit_pct = 19.6 if is_20cm else 9.7

        if open_pct >= limit_pct or (quote.is_one_word_limit_up and seal_amt >= 0.6):
            return TradePlanDecision(
                leader_role="板块风向标",
                buyable=False,
                unbuyable_reason=f"竞价已一字顶死涨停（开 {open_pct:+.2f}%，买一封单 {quote.bid1_seal_yi:.2f} 亿），9:30 难以买到，作板块情绪锚定",
                buy_strategy="竞价一字风向标",
                action_plan="盯防 9:25–9:35 买一封单是否撤单；若封单稳固且板块发酵，优先切入同主线换手/20cm可买核心。",
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        if quote.is_limit_up:
            return TradePlanDecision(
                leader_role="板块风向标",
                buyable=False,
                unbuyable_reason=f"现已封死涨停（开 {open_pct:+.2f}% / 现 {quote.pct_chg:+.2f}%，买一封单 {quote.bid1_seal_yi:.2f} 亿），难以直接买入，作主线情绪锚定",
                buy_strategy="竞价一字风向标",
                action_plan="已封板仅作同主线强弱风向标观察；若开板回踩分时均线承接有力再由盯盘模块评估回封。",
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        if open_pct <= acfg.abort_low_open_pct or quote.pct_chg <= acfg.abort_low_open_pct:
            role = _classify_leader_role(score, quote, max(est_amount_yi, quote.amount_yi), tech, is_benchmark=False)
            return TradePlanDecision(
                leader_role=role,
                buyable=False,
                unbuyable_reason=f"竞价/早盘大幅低开下杀（开 {open_pct:+.2f}% / 现 {quote.pct_chg:+.2f}%，核按钮/兑现信号），严禁接飞刀",
                buy_strategy="竞价核按钮避雷",
                action_plan="直接放弃追买；若已持有该票，反抽分时均线无力或跌破止损位果断离场。",
                key_levels=key_levels,
                extra_risk_flags=extra_risks + [f"竞价/早盘核按钮 ({min(open_pct, quote.pct_chg):+.2f}%)"],
            )

        hi_cap = acfg.strong_open_20cm_max if is_20cm else acfg.strong_open_main_max
        lo_cap = acfg.strong_open_20cm_min if is_20cm else acfg.strong_open_main_min
        role = _classify_leader_role(score, quote, max(est_amount_yi, quote.amount_yi), tech, is_benchmark=False)

        if zb_item is not None and lo_cap <= eff_pct <= hi_cap:
            return TradePlanDecision(
                leader_role=role,
                buyable=True,
                unbuyable_reason="",
                buy_strategy="竞价弱转强",
                action_plan=(
                    f"昨日分歧炸板，今日竞价/早盘强势承接（开 {open_pct:+.2f}% / 现 {quote.pct_chg:+.2f}%，成交 {quote.amount_yi:.2f} 亿）呈弱转强抢筹！"
                    f"9:30 开盘前 15 分钟若回踩不破开盘价/分时均线 {key_levels.support_vwap:.2f} 且放量上攻，果断执行首仓。"
                ),
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        if zt_item is not None and lo_cap <= eff_pct <= hi_cap:
            return TradePlanDecision(
                leader_role=role,
                buyable=True,
                unbuyable_reason="",
                buy_strategy="竞价换手接力",
                action_plan=(
                    f"昨日 {zt_item.limit_up_days} 连板核心，今日竞价/早盘走强（开 {open_pct:+.2f}% / 现 {quote.pct_chg:+.2f}%，成交 {quote.amount_yi:.2f} 亿），落在理想换手接力区。"
                    f"9:30–9:40 确认承接不破均价线且分时放量转强时分批接力，严防缩量直线核按钮。"
                ),
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        if lo_cap <= eff_pct <= hi_cap + 2.0:
            return TradePlanDecision(
                leader_role=role,
                buyable=True,
                unbuyable_reason="",
                buy_strategy="竞价抢筹先锋",
                action_plan=(
                    f"科技主线竞价/早盘率先抢筹（开 {open_pct:+.2f}% / 现 {quote.pct_chg:+.2f}%，成交 {quote.amount_yi:.2f} 亿）。"
                    f"9:30–9:45 若站稳开盘价与分时均线上方且 10:00 前持续放量，可顺势半路跟随，止损锚 {key_levels.stop_loss_ref:.2f}。"
                ),
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        if eff_pct > (12.0 if is_20cm else 7.5):
            extra_risks.append(f"竞价/早盘高开透支 ({eff_pct:+.2f}%)，防一致兑现砸盘")
            return TradePlanDecision(
                leader_role=role,
                buyable=False,
                unbuyable_reason=f"竞价/早盘高开透支 ({eff_pct:+.2f}%)，防一致性兑现核按钮，严禁开盘盲追",
                buy_strategy="竞价高开兑现警示",
                action_plan=(
                    f"开盘透支涨幅达 {eff_pct:+.2f}%（非一字），极易高开低走兑现！"
                    f"仅作情绪观察，若开盘后充分释放分歧、回踩分时均线 {key_levels.support_vwap:.2f} 承接企稳不破，再由实时盯盘二次确认。"
                ),
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        if eff_pct > hi_cap:
            extra_risks.append(f"竞价/早盘涨幅偏高 ({eff_pct:+.2f}%)，防获利盘兑现")
            return TradePlanDecision(
                leader_role=role,
                buyable=True,
                unbuyable_reason="",
                buy_strategy="竞价换手接力" if zt_item else "竞价抢筹先锋",
                action_plan=(
                    f"当前涨幅达 {eff_pct:+.2f}%，切忌无脑满仓追高！等释放获利盘分歧、回踩分时均线 {key_levels.support_vwap:.2f} 企稳不破再小仓博弈。"
                ),
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        return TradePlanDecision(
            leader_role=role,
            buyable=True,
            unbuyable_reason="",
            buy_strategy="竞价分歧低吸",
            action_plan=(
                f"竞价/盘前平开偏温和（开 {open_pct:+.2f}% / 现 {quote.pct_chg:+.2f}%，MA5 支撑 {key_levels.support_ma5:.2f}）。"
                f"9:25 重点核验竞价额是否达标；9:30 开盘后回踩 5 日线/均价线缩量企稳不破再低吸，严禁放量破位接飞刀。"
            ),
            key_levels=key_levels,
            extra_risk_flags=extra_risks,
        )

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
    # Rule 2: Deep intraday decline filter (不接下跌飞刀; intact multi-day dragons stay tracked as 真龙分歧低吸)
    # ------------------------------------------------------------------
    is_intact_multiday_dragon = (
        score.dragon_status_score >= 68.0
        and quote.pct_chg >= -4.8
        and (tech.ma10 <= 0 or quote.price >= tech.ma10 * 0.975)
        and not (tech.pullback_from_high_pct >= 7.0 and est_turnover >= 28.0)
    )
    min_dip = (
        config.sessions.midday.trend_dip_pct_min
        if is_midday
        else (config.sessions.tail.trend_dip_pct_min if is_tail else config.sessions.close.trend_dip_pct_min)
    )
    if quote.pct_chg < min_dip:
        role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
        if is_intact_multiday_dragon:
            extra_risks.append(f"盘中正常分歧洗盘（{quote.pct_chg:+.2f}%），严禁左侧硬接飞刀，等回踩均线缩量企稳")
            return TradePlanDecision(
                leader_role=role,
                buyable=True,
                unbuyable_reason="",
                buy_strategy="真龙分歧低吸",
                action_plan=(
                    f"多日主线真龙正常分歧洗盘（当前 {quote.pct_chg:+.2f}%，MA5={key_levels.support_ma5:.2f} / MA10={key_levels.support_ma10:.2f} 未破位）。"
                    f"暂不左侧盲接飞刀，严密盯守 MA5/MA10 缩量企稳并翻上分时均线 {key_levels.support_vwap:.2f} 时低吸承接，破 {key_levels.stop_loss_ref:.2f} 放弃。"
                ),
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )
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

        # Fallback: intact multi-day dragons stay tracked as 真龙分歧低吸 rather than vanishing on a -0.9% VWAP tick
        role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
        if is_intact_multiday_dragon:
            return TradePlanDecision(
                leader_role=role,
                buyable=True,
                unbuyable_reason="",
                buy_strategy="真龙分歧低吸",
                action_plan=(
                    f"多日主线真龙盘中分歧震荡（现价 {quote.price:.2f}，分时均价 {key_levels.support_vwap:.2f}，MA5 {key_levels.support_ma5:.2f}）。"
                    f"暂不盲追，等下午回踩 MA5 缩量企稳或重新站稳均价线 {key_levels.support_vwap:.2f} 时择机低吸。"
                ),
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )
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
    # SESSION T: 尾盘确认 (14:30 T+1 -> 规避全天日内波动，锁定确定性先手)
    # ==================================================================
    if is_tail:
        tcfg = config.sessions.tail
        if quote.is_limit_up or zt_item is not None:
            lbc = zt_item.limit_up_days if zt_item else 1
            return TradePlanDecision(
                leader_role="板块风向标",
                buyable=False,
                unbuyable_reason=f"尾盘已封涨停（{lbc}板，封单 {seal_amt:.2f} 亿），14:30 后难直接买入，作主线情绪锚定",
                buy_strategy="情绪风向标",
                action_plan="盯防 14:45–15:00 封单是否稳固；若封死无漏单，代表该主线隔夜发酵概率高，次日早盘再看接力或切同主线未封核心。",
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        # Reject classic A-share late-day ambush traps (全天弱势潜水，最后30分钟偷袭急拉诱多)
        if tech.late_momentum_pct >= 4.5 and tech.above_vwap_ratio < 0.50:
            role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
            extra_risks.append(
                f"尾盘偷袭诱多警报（近30分钟急拉 {tech.late_momentum_pct:+.1f}%，但全天仅 {tech.above_vwap_ratio * 100:.0f}% 在均线上方）"
            )
            return TradePlanDecision(
                leader_role=role,
                buyable=False,
                unbuyable_reason=(
                    f"全天水下弱势（均线上方占比仅 {tech.above_vwap_ratio * 100:.0f}%），尾盘突击拉升 {tech.late_momentum_pct:+.1f}% 属典型诱多偷袭，严防次日低开核按钮"
                ),
                buy_strategy="尾盘偷袭诱多避雷",
                action_plan="坚决放弃追买！A股尾盘偷袭股次日低开兑现概率极高，切忌充当接盘侠。",
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        # Golden T+1 Tail Confirmation: endured full-day trading, holds VWAP & MA5 with low pullback
        max_tail_pct = 13.5 if is_20cm else 7.8
        if (
            tcfg.trend_dip_pct_min <= quote.pct_chg <= max_tail_pct
            and tech.vwap_diff_pct >= -0.8
            and tech.above_vwap_ratio >= 0.55
            and tech.pullback_from_high_pct <= tcfg.max_pullback_from_high
        ):
            role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
            strat = "尾盘T+1确认" if quote.pct_chg >= 1.5 else "尾盘分歧低吸"
            return TradePlanDecision(
                leader_role=role,
                buyable=True,
                unbuyable_reason="",
                buy_strategy=strat,
                action_plan=(
                    f"历经全天博弈仍牢牢站稳分时均线 {key_levels.support_vwap:.2f}（均线上方占比 {tech.above_vwap_ratio * 100:.0f}%，回撤仅 {tech.pullback_from_high_pct:.1f}%）。"
                    f"14:30–14:55 若回踩均价线不破且非突发偷袭，可拿 T+1 先手轻/中仓，次日早盘冲高兑现或破 {key_levels.stop_loss_ref:.2f} 止损。"
                ),
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        if zb_item is not None and quote.pct_chg >= 2.0 and tech.vwap_diff_pct >= -1.0:
            role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
            return TradePlanDecision(
                leader_role=role,
                buyable=True,
                unbuyable_reason="",
                buy_strategy="尾盘炸板承接观察",
                action_plan=(
                    f"今日冲板分歧换手，尾盘稳在 {quote.price:.2f}（均价 {key_levels.support_vwap:.2f}）。"
                    f"仅在 14:45 前缩量站稳均价上方且板块不跳水时小仓博弈次日弱转强，破均价直接放弃。"
                ),
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )

        role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
        if is_intact_multiday_dragon and tech.pullback_from_high_pct <= 6.5:
            return TradePlanDecision(
                leader_role=role,
                buyable=True,
                unbuyable_reason="",
                buy_strategy="真龙分歧低吸",
                action_plan=(
                    f"多日主线真龙尾盘分歧蓄势（MA5={key_levels.support_ma5:.2f} / 均价={key_levels.support_vwap:.2f}）。"
                    f"暂未触发 14:30 强势确认，不急于拿重仓隔夜，等回踩均线缩量企稳或次日早盘确认弱转强再低吸。"
                ),
                key_levels=key_levels,
                extra_risk_flags=extra_risks,
            )
        return TradePlanDecision(
            leader_role=role,
            buyable=False,
            unbuyable_reason="尾盘分时承接或涨幅位置未达 14:30 T+1 确认标准",
            buy_strategy="观察跟踪",
            action_plan="暂不拿隔夜先手，待收盘后结合龙虎榜与次日竞价再评估。",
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

    # Default: intact multi-day dragons stay tracked as 真龙分歧低吸; others go to watch list
    role = _classify_leader_role(score, quote, est_amount_yi, tech, is_benchmark=False)
    if is_intact_multiday_dragon:
        return TradePlanDecision(
            leader_role=role,
            buyable=True,
            unbuyable_reason="",
            buy_strategy="真龙分歧低吸",
            action_plan=(
                f"多日主线真龙休整蓄势（MA5={key_levels.support_ma5:.2f} / MA10={key_levels.support_ma10:.2f} 未破位）。"
                f"次日切忌无脑追高，优先盯防回踩 MA5/均价线缩量止跌企稳低吸，或早盘放量反包确认弱转强。"
            ),
            key_levels=key_levels,
            extra_risk_flags=extra_risks,
        )
    return TradePlanDecision(
        leader_role=role,
        buyable=False,
        unbuyable_reason="未满足次日精选买点结构（涨幅或均线位置暂不理想）",
        buy_strategy="观察跟踪",
        action_plan="暂列观察池，待出现明确放量突破或主线回流确认后再行介入。",
        key_levels=key_levels,
        extra_risk_flags=extra_risks,
    )


def build_volume_guide(session: SessionType, buy_strategy: str, vp: VolumeProfile) -> str:
    """Generate concrete per-stock volume thresholds (in 亿元) tailored to the session & strategy."""
    if session == SessionType.AUCTION:
        prev_amt = max(vp.prev_day_amount_yi, vp.avg_5d_amount_yi, 1.0)
        auc_lo = max(vp.next_auction_min_yi, round(prev_amt * 0.05, 2))
        auc_hi = max(vp.next_auction_max_yi, round(prev_amt * 0.14, 2))
        att_30 = max(vp.next_30m_attack_yi, round(prev_amt * 0.36, 2))
        dip_30 = max(vp.next_30m_dip_max_yi, round(prev_amt * 0.25, 2))
        if vp.today_amount_yi <= 0.005:
            return (
                f"当前处于盘前/虚拟撮合阶段（昨日成交 {vp.prev_day_amount_yi:.1f} 亿 / 5日均额 {vp.avg_5d_amount_yi:.1f} 亿）。"
                f"核心盯盘锚：① 9:25 最终竞价额落入 {auc_lo:.2f}~{auc_hi:.2f} 亿为达标承接；"
                f"② 9:30–10:00 前 30 分钟放量进攻需达 {att_30:.2f} 亿以上，分歧低吸缩量控制在 {dip_30:.2f} 亿以内。"
            )
        auc_pct = (vp.today_amount_yi / prev_amt) * 100.0
        if buy_strategy in ("竞价弱转强", "竞价换手接力", "竞价抢筹先锋"):
            return (
                f"9:25 集合竞价已成交 {vp.today_amount_yi:.2f} 亿（占昨日成交 {auc_pct:.1f}%，评级：{vp.volume_grade}；理想区间 {auc_lo:.2f}~{auc_hi:.2f} 亿）。"
                f"9:30 开盘观察锚：前 15 分钟快速换手并稳住开盘价/分时均价，10:00 前累计成交达 {att_30:.2f} 亿以上且红盘进攻量占优确认抢筹延续；若开盘放巨量砸绿则果断放弃。"
            )
        if buy_strategy == "竞价分歧低吸":
            return (
                f"9:25 集合竞价成交 {vp.today_amount_yi:.2f} 亿（占昨日 {auc_pct:.1f}%，昨日 {vp.prev_day_amount_yi:.1f} 亿）。"
                f"9:30 开盘观察锚：早盘分歧回踩 MA5/均价线时保持缩量（10:00 前成交 ≤ {dip_30:.2f} 亿）且跌幅收窄为健康承接；若开盘直接放巨量核按钮下杀则严禁接飞刀。"
            )
        return (
            f"9:25 集合竞价成交 {vp.today_amount_yi:.2f} 亿（占昨日 {auc_pct:.1f}%，评级：{vp.volume_grade}）。"
            f"开盘盯住前 15 分钟承接与 10:00 放量锚（进攻 ≥ {att_30:.2f} 亿 / 缩量低吸 ≤ {dip_30:.2f} 亿）。"
        )

    if session == SessionType.MIDDAY:
        aft_lo = round(vp.afternoon_target_yi * 0.75, 2)
        aft_hi = round(vp.afternoon_target_yi * 1.35, 2)
        if buy_strategy in ("午盘半路领涨", "20cm午盘半路", "冲板确认/打板观察"):
            return (
                f"上午已成交 {vp.today_amount_yi:.2f} 亿（早盘30分 {vp.first_30m_amount_yi:.2f} 亿，折全天约 {vp.est_full_day_amount_yi:.1f} 亿，"
                f"为昨日 {vp.vol_ratio_prev1d:.2f}x / 5日均量 {vp.vol_ratio_5d:.2f}x）。"
                f"下午观察锚：13:00–15:00 温和补量 {aft_lo:.2f}~{aft_hi:.2f} 亿且进攻量占优为健康；若 13:30 前无量横盘或单边放量砸破分时均线则放弃。"
            )
        if buy_strategy == "炸板回封观察":
            return (
                f"上午分歧换手成交 {vp.today_amount_yi:.2f} 亿（昨日 {vp.vol_ratio_prev1d:.2f}x，进攻量占比 {vp.up_vol_ratio_pct:.0f}%）。"
                f"下午观察锚：回踩均价线时要显著缩量；再次拉升冲板时 15 分钟内需放量补足 {round(vp.today_amount_yi * 0.25, 2):.2f} 亿以上，才确认资金回流回封。"
            )
        if buy_strategy in ("趋势中军低吸", "真龙分歧低吸"):
            return (
                f"上午成交 {vp.today_amount_yi:.2f} 亿（5日均量 {vp.avg_5d_amount_yi:.1f} 亿，相对昨日 {vp.vol_ratio_prev1d:.2f}x）。"
                f"下午观察锚：回踩 MA5/分时均线时缩量（下午增量不超过 {aft_lo:.2f} 亿）且跌幅收窄是理想低吸量；若突然放巨量向下砸盘则严禁接飞刀。"
            )
        return (
            f"上午成交 {vp.today_amount_yi:.2f} 亿（昨日 {vp.vol_ratio_prev1d:.2f}x，评级：{vp.volume_grade}）。"
            f"下午关注封单或分时均线处承接量能变化，避免无量空涨与放量破位。"
        )

    if session == SessionType.TAIL:
        return (
            f"14:30 尾盘确认：截至目前成交 {vp.today_amount_yi:.2f} 亿（折全天约 {vp.est_full_day_amount_yi:.1f} 亿，"
            f"昨日 {vp.vol_ratio_prev1d:.2f}x / 5日均 {vp.avg_5d_amount_yi:.1f} 亿，进攻量占比 {vp.up_vol_ratio_pct:.0f}%，评级：{vp.volume_grade}）。"
            f"T+1 尾盘纪律：14:30–14:55 保持温和换手、无异常放量砸盘即可拿先手；若最后 15 分钟突然爆量冲高回落破均价，则放弃隔夜。"
        )

    # Full-day CLOSE -> Next trading day concrete anchors (9:25 auction + 10:00 first 30m)
    if buy_strategy == "次日换手接力":
        return (
            f"今日成交 {vp.today_amount_yi:.2f} 亿（昨日 {vp.vol_ratio_prev1d:.2f}x / 5日均 {vp.avg_5d_amount_yi:.1f} 亿）。"
            f"次日量能锚：① 9:25 集合竞价理想成交 {vp.next_auction_min_yi:.2f}~{vp.next_auction_max_yi:.2f} 亿（占今日 5%~12%），"
            f"低于 {round(vp.next_auction_min_yi * 0.6, 2):.2f} 亿偏弱、高于 {round(vp.next_auction_max_yi * 1.6, 2):.2f} 亿防爆量兑现；"
            f"② 10:00 前成交达到 {vp.next_30m_attack_yi:.2f} 亿以上且股价站稳均价线，说明换手承接合格。"
        )
    if buy_strategy == "次日弱转强观察":
        return (
            f"今日分歧成交 {vp.today_amount_yi:.2f} 亿（昨日 {vp.vol_ratio_prev1d:.2f}x，进攻量占比 {vp.up_vol_ratio_pct:.0f}%）。"
            f"次日量能锚：① 9:25 竞价需放量承接，理想达 {vp.next_auction_min_yi:.2f}~{vp.next_auction_max_yi:.2f} 亿并红盘高开；"
            f"② 开盘前 30 分钟（10:00 前）成交达 {vp.next_30m_attack_yi:.2f} 亿左右并快速翻上昨日均价，才确认弱转强，缩量低开直接放弃。"
        )
    if buy_strategy == "20cm弹性先锋":
        return (
            f"今日放量成交 {vp.today_amount_yi:.2f} 亿（昨日 {vp.vol_ratio_prev1d:.2f}x / 5日 {vp.vol_ratio_5d:.2f}x）。"
            f"次日量能锚：若早盘回踩低吸，10:00 前缩量在 {vp.next_30m_dip_max_yi:.2f} 亿以内且不破 MA5 最安全；"
            f"若二波放量突破今日高点，10:00 前需达 {vp.next_30m_attack_yi:.2f} 亿以上确认资金接力。"
        )
    if buy_strategy in ("均线分歧低吸", "趋势加速跟随", "真龙分歧低吸"):
        return (
            f"今日成交 {vp.today_amount_yi:.2f} 亿（昨日 {vp.vol_ratio_prev1d:.2f}x / 5日均 {vp.avg_5d_amount_yi:.1f} 亿，评级：{vp.volume_grade}）。"
            f"次日量能锚：① 回踩 5日/10日线低吸时，10:00 前成交控制在 {vp.next_30m_dip_max_yi:.2f} 亿以内（缩量洗盘不恐慌）；"
            f"② 突破转强跟随则需 10:00 前放量至 {vp.next_30m_attack_yi:.2f} 亿以上且红盘进攻量占优。"
        )
    return (
        f"今日成交 {vp.today_amount_yi:.2f} 亿（昨日 {vp.vol_ratio_prev1d:.2f}x / 5日均 {vp.avg_5d_amount_yi:.1f} 亿）。"
        f"次日 9:25 关注竞价承接（参考 {vp.next_auction_min_yi:.2f}~{vp.next_auction_max_yi:.2f} 亿）及 10:00 前放量方向。"
    )


def build_execution_playbook(
    *,
    quote: StockQuote,
    session: SessionType,
    key_levels: KeyLevels,
    vp: VolumeProfile,
    buy_strategy: str,
    buyable: bool,
    leader_role: str,
    tradeability: TradeabilityAssessment,
    score: ScoreBreakdown,
    tech: TechnicalMetrics | None = None,
) -> ExecutionPlaybook:
    """Build an unambiguous If-Then execution card with exact RMB zones, action_verb, real R/R, 3 opening branches & stop/target rules."""
    p = max(quote.price, 0.01)
    is_20cm = quote.board in (BoardType.CHINEXT, BoardType.STAR)
    is_auction = session == SessionType.AUCTION
    is_midday = session == SessionType.MIDDAY
    is_tail = session == SessionType.TAIL
    vwap = key_levels.support_vwap if key_levels.support_vwap > 0 else round(p * 0.985, 2)
    ma5 = key_levels.support_ma5 if key_levels.support_ma5 > 0 else round(p * 0.96, 2)
    stop_p = key_levels.stop_loss_ref if key_levels.stop_loss_ref > 0 else round(p * 0.95, 2)
    res_p = key_levels.resistance_high if key_levels.resistance_high > 0 else round(p * 1.05, 2)

    wr = tradeability.win_rate_score
    comp = score.composite_score
    d_status = score.dragon_status_score
    cons_status = tradeability.consensus_status or ""
    pos_label = tradeability.theme_position_label or ""
    lifecycle = tradeability.lifecycle_stage or ""
    is_notice_passed_dragon = cons_status.startswith("🔥 利空渡劫成功")
    is_untested_notice = cons_status == "⏳ 公告待次日检验渡劫"
    is_laggard_follower = "后排跟风" in pos_label
    is_climax_tail = lifecycle.startswith("⚡ 一致加速鱼尾")
    is_lhb_bad = tradeability.lhb_verdict.startswith("🔴")
    has_blocking_landmine = bool(tradeability.landmine_flags) and not is_notice_passed_dragon

    # 1. Priority tier & unambiguous action verb
    if not buyable:
        tier = "情绪风向标" if leader_role == "板块风向标" else ("真龙观察(不追)" if d_status >= 70.0 else "放弃观望")
    elif tradeability.verdict == "建议放弃":
        tier = "真龙观察(不追)" if (is_climax_tail and d_status >= 70.0 and not is_lhb_bad) else "放弃观望"
    elif is_climax_tail:
        tier = "真龙观察(不追)"
    elif tradeability.regulation_risk == "控异动敏感":
        tier = "B级轻仓试错"
    elif is_untested_notice or is_laggard_follower or is_lhb_bad:
        tier = "B级轻仓试错"
    elif tradeability.verdict == "优选可做" and wr >= 78.0 and comp >= 70.0 and not has_blocking_landmine:
        tier = "S级核心焦点"
    elif tradeability.verdict == "优选可做":
        tier = "A级优选执行"
    else:
        tier = "B级轻仓试错"

    if tier in ("情绪风向标", "真龙观察(不追)"):
        action_verb = "真龙观察(不追)"
    elif tier == "放弃观望":
        action_verb = "空仓回避"
    elif buy_strategy in ("均线分歧低吸", "趋势中军低吸", "竞价分歧低吸", "尾盘分歧低吸", "真龙分歧低吸"):
        action_verb = "核心低吸"
    elif buy_strategy in ("尾盘T+1确认", "尾盘炸板承接观察"):
        action_verb = "尾盘确认"
    elif buy_strategy in ("次日换手接力", "竞价换手接力", "次日弱转强观察", "竞价弱转强", "炸板回封观察"):
        action_verb = "分歧接力"
    else:
        action_verb = "弹性跟随"

    rr_val = tradeability.risk_reward_ratio

    # 2. Exact RMB buy zone & take-profit target tailored by strategy
    if not buyable or tier in ("放弃观望", "真龙观察(不追)", "情绪风向标"):
        buy_lo, buy_hi = round(min(vwap, ma5), 2), round(p, 2)
        tp_p = round(res_p, 2)
        if tier == "真龙观察(不追)":
            obs_strong = "该股具真龙底蕴但当前位置/阶段已透支（只持不追），若已持仓沿 MA5/分时均线锁盈，未持仓坚决不接最后一棒！"
            obs_normal = f"耐心等待 1–3 日充分分歧换手回踩 MA5 ({ma5:.2f} 元) 附近缩量止跌后，再重新评估低吸买点。"
            obs_abort = f"若高位放巨量滞涨或有效跌破 {stop_p:.2f} 元，说明主升结束进入退潮，果断离场！"
        else:
            obs_strong = "当前不建议直接追买，仅作同主线情绪强弱锚定观察（封单稳固=主线安全）。"
            obs_normal = "若盘中出现放量分歧开板且回踩均价线承接有力，待重新扫描确认后再评估。"
            obs_abort = "直接放弃介入：触发风控红线/行情总闸红灯/龙虎榜排雷/竞价高开兑现风险，严禁情绪化追单！"
        return ExecutionPlaybook(
            priority_tier=tier,
            action_verb=action_verb,
            lifecycle_stage=lifecycle,
            risk_reward_ratio=rr_val,
            buy_zone_low=buy_lo,
            buy_zone_high=buy_hi,
            open_strong_branch=obs_strong,
            open_normal_branch=obs_normal,
            open_abort_branch=obs_abort,
            position_split="建议 0 仓观望（保留本金等更高确定性分歧买点）",
            take_profit_price=tp_p,
            take_profit_rule="空仓观望标的；若已有先手，放量滞涨或破均价线分批兑现。",
            hard_stop_price=stop_p,
            hard_stop_rule=f"若已持有该票，跌破 {stop_p:.2f} 元或低开破均价线反抽无力即果断止盈/止损。",
        )

    auc_lo = max(vp.next_auction_min_yi, 0.1)
    auc_hi = max(vp.next_auction_max_yi, auc_lo * 1.8)
    att30 = max(vp.next_30m_attack_yi, 0.5)
    dip30 = max(vp.next_30m_dip_max_yi, 0.3)

    if is_auction:
        open_p = quote.open_price if quote.open_price > 0 else p
        if buy_strategy in ("竞价弱转强", "竞价换手接力", "竞价抢筹先锋"):
            buy_lo = round(min(open_p * 0.992, p * 0.995), 2)
            buy_hi = round(p * (1.035 if is_20cm else 1.022), 2)
            tp_p = round(p * (1.14 if is_20cm else 1.095), 2)
            open_strong = (
                f"9:30–9:40 开盘 3 分钟不破竞价价 {open_p:.2f} 元且分时快速站稳均价上方、前 30 分钟朝 {att30:.2f} 亿放量"
                f" → 在 {buy_lo:.2f}~{buy_hi:.2f} 元果断切入首仓。"
            )
            open_normal = (
                f"9:30–9:45 若冲高回踩竞价开盘价 {open_p:.2f} 元或分时均价附近缩量企稳不破，分批承接低吸，不追直线拉升尖峰。"
            )
            open_abort = (
                f"9:30 开盘即放巨量单边下砸击穿开盘价 {open_p:.2f} 元或止损位 {stop_p:.2f} 元（且 5 分钟收不回均价）→ 立刻放弃，绝不接兑现盘！"
            )
        else:
            # 竞价分歧低吸
            buy_lo = round(max(ma5 * 0.995, p * 0.975), 2)
            buy_hi = round(min(p * 1.01, max(open_p * 1.005, buy_lo * 1.02)), 2)
            tp_p = round(p * (1.11 if is_20cm else 1.075), 2)
            open_strong = (
                f"9:30–9:45 放量翻红站上分时均价且 10:00 前成交趋近 {att30:.2f} 亿 → 确认分歧转一致，轻仓跟随。"
            )
            open_normal = (
                f"首选剧本：9:30–10:00 缩量回踩 {buy_lo:.2f}~{buy_hi:.2f} 元（MA5 {ma5:.2f} 支撑带），"
                f"前 30 分钟成交 ≤ {dip30:.2f} 亿且分时止跌双底时低吸。"
            )
            open_abort = (
                f"若 9:30 开盘放巨量核按钮下杀并有效跌破 {stop_p:.2f} 元 → 破位走弱，严禁抄底补仓！"
            )
    elif is_tail:
        buy_lo = round(max(vwap * 0.994, p * 0.985), 2)
        buy_hi = round(p * (1.015 if is_20cm else 1.010), 2)
        tp_p = round(p * (1.11 if is_20cm else 1.07), 2)
        open_strong = (
            f"14:30–14:55 全天站稳分时均价 {vwap:.2f} 元且无尾盘偷袭急拉 → 在 {buy_lo:.2f}~{buy_hi:.2f} 元从容拿 T+1 确定性先手！"
        )
        open_normal = (
            f"14:40 前若温和回踩分时均价 {vwap:.2f} 元不破且主线龙一封单稳固 → 逢回踩分批低吸拿先手。"
        )
        open_abort = (
            f"14:30 后放巨量砸破分时均价 {vwap:.2f} 元或主线核心突然炸板跳水 → 立刻放弃隔夜，绝不赌尾盘！"
        )
    elif is_midday:
        buy_lo = round(max(vwap * 0.995, p * 0.98), 2)
        buy_hi = round(p * (1.025 if is_20cm else 1.018), 2)
        tp_p = round(p * (1.12 if is_20cm else 1.08), 2)
        aft_lo = round(max(vp.afternoon_target_yi, vp.today_amount_yi * 0.5) * 0.85, 2)
        open_strong = (
            f"13:00–13:30 站稳分时均价 {vwap:.2f} 元上方且下午温和补量 ≥ {aft_lo:.2f} 亿"
            f" → 在 {buy_lo:.2f}~{buy_hi:.2f} 元果断介入首仓。"
        )
        open_normal = (
            f"午后若回踩 {vwap:.2f} 元附近缩量企稳不破，分批低吸；严禁单笔满仓追脉冲尖峰。"
        )
        open_abort = (
            f"若 13:30 后放量砸破分时均价 {vwap:.2f} 元且 15 分钟收不回，或高点回撤 > 4.5% → 立刻放弃！"
        )
    elif buy_strategy in ("次日换手接力", "次日弱转强观察"):
        buy_lo = round(p * (1.01 if is_20cm else 1.005), 2)
        buy_hi = round(p * (1.07 if is_20cm else 1.045), 2)
        tp_p = round(p * (1.16 if is_20cm else 1.10), 2)
        max_open_str = "+8%" if is_20cm else "+6%"
        open_strong = (
            f"次日 9:25 竞价高开 +1.5%~{max_open_str} 且竞价额达 {auc_lo:.2f}~{auc_hi:.2f} 亿"
            f" → 9:30–9:40 不破开盘价/均价在 {buy_lo:.2f}~{buy_hi:.2f} 元执行首仓。"
        )
        open_normal = (
            f"若平开或小幅低开（-1.5%~+1.5%），等 9:45 前快速翻红站上均价线且 10:00 前成交 ≥ {att30:.2f} 亿确认弱转强再接。"
        )
        open_abort = (
            f"高开超 {max_open_str} 缩量顶死（防兑现）或低开 < -2.5% 无承接、竞价额低于 {auc_lo * 0.55:.2f} 亿 → 直接拉黑放弃！"
        )
    elif buy_strategy in ("20cm弹性先锋", "趋势加速跟随"):
        buy_lo = round(max(vwap * 0.99, p * 0.98), 2)
        buy_hi = round(p * (1.045 if is_20cm else 1.03), 2)
        tp_p = round(p * (1.15 if is_20cm else 1.09), 2)
        open_strong = (
            f"次日红盘高开 +1%~+4.5% 且 10:00 前放量 ≥ {att30:.2f} 亿突破前高 {res_p:.2f} 元"
            f" → 顺势在 {buy_lo:.2f}~{buy_hi:.2f} 元跟随首仓。"
        )
        open_normal = (
            f"若早盘分歧回踩 {buy_lo:.2f} 元 / MA5({ma5:.2f}) 附近，且 10:00 前缩量 ≤ {dip30:.2f} 亿止跌 → 择机分批低吸。"
        )
        open_abort = (
            f"开盘即巨量冲高 > +8% 后直线回落破分时均线，或低开跌破 {stop_p:.2f} 元 → 绝不接飞刀，直接放弃！"
        )
    else:
        # 均线分歧低吸 / 趋势中军低吸 / 冲板确认/打板观察
        buy_lo = round(max(ma5 * 0.995, p * 0.965), 2)
        buy_hi = round(min(p * 1.012, max(vwap * 1.005, buy_lo * 1.02)), 2)
        tp_p = round(p * (1.12 if is_20cm else 1.075), 2)
        open_strong = (
            f"次日早盘放量反包（10:00 前成交 ≥ {att30:.2f} 亿）且牢牢站稳均价线上方"
            f" → 顺势轻仓切入，突破 {res_p:.2f} 元看加速。"
        )
        open_normal = (
            f"首选剧本：早盘缩量回踩 {buy_lo:.2f}~{buy_hi:.2f} 元（MA5 {ma5:.2f} 支撑带），"
            f"10:00 前成交 ≤ {dip30:.2f} 亿且分时出现双底拐头时低吸！"
        )
        open_abort = (
            f"若早盘放巨量（超昨日同时段 1.5x）单边下跌并有效击穿 {stop_p:.2f} 元 → 破位走弱，严禁补仓抄底！"
        )

    # Cap unrealistic take-profit if a heavy 60d supply resistance peak sits closer overhead
    overhead_note = ""
    overhead_capped = False
    if tech is not None and tech.overhead_resistance_60d > p * 1.035 and tech.overhead_resistance_60d < tp_p:
        tp_p = round(tech.overhead_resistance_60d * 0.992, 2)
        overhead_note = f"（已贴合 60 日前高密集成交压制 {tech.overhead_resistance_60d:.2f} 元）"
        overhead_capped = True

    if is_untested_notice:
        open_strong = f"【⏳盘后公告待次日检验】先看次日 9:25 竞价不核按钮 + 9:45 放量翻红转一致再升级真龙：{open_strong}"
    elif is_notice_passed_dragon:
        open_strong = f"【🔥利空渡劫真龙】资金已用真金白银消化公告分歧转一致：{open_strong}"

    if buy_hi < buy_lo:
        buy_lo, buy_hi = buy_hi, buy_lo
    # Guarantee buy_zone_high stays cleanly below take_profit_price
    if tp_p > 0 and buy_hi >= tp_p * 0.985:
        buy_hi = round(max(buy_lo, min(buy_hi, tp_p * 0.975)), 2)
        if tp_p <= buy_hi * 1.02:
            tp_p = round(buy_hi * 1.045, 2)

    # Recompute exact playbook Risk-Reward Ratio from buy_mid -> tp_p vs stop_p
    entry_mid = (buy_lo + buy_hi) / 2.0
    if entry_mid > stop_p > 0 and tp_p > entry_mid:
        rr_val = round((tp_p - entry_mid) / (entry_mid - stop_p), 2)
    if overhead_capped and rr_val > 0 and rr_val < 1.05 and tier in ("S级核心焦点", "A级优选执行"):
        tier = "B级轻仓试错"

    if tradeability.regulation_risk == "控异动敏感":
        pos_split = "真龙控异动区极轻仓 5%–10%（严禁追高打板，仅限回踩 MA5/均价分歧低吸、快进快出）"
    elif tier == "S级核心焦点":
        pos_split = "首仓 10%（竞价/回踩达标）+ 确认加仓 5%–10%（放量站稳均价/冲板），总上限 20%"
    elif tier == "A级优选执行":
        pos_split = "首仓 10%（触发买区）+ 确认加仓 5%（午后强势锁仓），总上限 15%"
    else:
        pos_split = "轻仓试错单笔 5%–8%，不满足放量转强绝不加仓，总上限 ≤ 10%"

    tp_rule = (
        f"第一目标 {tp_p:.2f} 元{overhead_note}分批兑现一半利润（盈亏比约 1:{rr_val:.1f}）；"
        f"若封死涨停或稳居分时均价上方锁仓博弈溢价，冲高回撤超 3.5% 破均价清仓。"
    )
    stop_tag_txt = f"【{key_levels.stop_loss_rule_tag}】" if key_levels.stop_loss_rule_tag else ""
    stop_rule = (
        f"硬止损铁律价 {stop_p:.2f} 元{stop_tag_txt}（有效跌破防守位且 15 分钟反抽无力无条件止损，绝不扛单补仓）。"
    )

    return ExecutionPlaybook(
        priority_tier=tier,
        action_verb=action_verb,
        lifecycle_stage=lifecycle,
        risk_reward_ratio=rr_val,
        buy_zone_low=round(buy_lo, 2),
        buy_zone_high=round(buy_hi, 2),
        open_strong_branch=open_strong,
        open_normal_branch=open_normal,
        open_abort_branch=open_abort,
        position_split=pos_split,
        take_profit_price=tp_p,
        take_profit_rule=tp_rule,
        hard_stop_price=stop_p,
        hard_stop_rule=stop_rule,
    )


