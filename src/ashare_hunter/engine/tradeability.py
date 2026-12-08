from __future__ import annotations

from ashare_hunter.models import (
    BoardType,
    DailyBar,
    LimitPoolItem,
    MarketSentiment,
    RegulatoryNotice,
    ScoreBreakdown,
    StockQuote,
    TechnicalMetrics,
    ThemeHeat,
    TradeabilityAssessment,
    TradeabilityCheck,
    VolumeProfile,
)

RELAY_STRATEGIES = {
    "次日换手接力",
    "次日弱转强观察",
    "午盘半路领涨",
    "20cm午盘半路",
    "炸板回封观察",
    "冲板确认跟随",
    "竞价弱转强",
    "竞价换手接力",
    "竞价抢筹先锋",
}

DIP_STRATEGIES = {
    "均线分歧低吸",
    "趋势中军低吸",
    "竞价分歧低吸",
}


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, val))


def _benchmark_symbol_for_quote(quote: StockQuote) -> str:
    if quote.board == BoardType.STAR or quote.code.startswith("688"):
        return "sh000688"
    if quote.board == BoardType.CHINEXT or quote.code.startswith("30"):
        return "sz399006"
    if quote.code.startswith(("00", "002", "003")):
        return "sz399001"
    return "sh000001"


def _compute_rolling_deviation(
    quote: StockQuote,
    daily_bars: list[DailyBar],
    *,
    window_days: int,
    index_bars: list[DailyBar] | None = None,
    today_index_pct: float = 0.0,
    fallback_index_drift_pct: float = 0.0,
) -> tuple[float, bool]:
    """Compute max rolling N-day cumulative gain excess (%) against SSE/SZSE severe-deviation rules.

    When date-aligned benchmark index daily bars are provided, computes exact
    `(stock_gain - index_gain)` across all rolling windows up to `window_days` ending at current price.
    """
    series: list[tuple[str, float]] = [(b.date, b.close) for b in daily_bars if b.close > 0]
    appended_today = False
    if quote.price > 0:
        if series:
            # If daily_bars ended yesterday (close ≈ prev_close while today moved), append today's live price
            if (
                quote.prev_close > 0
                and abs(series[-1][1] - quote.prev_close) / quote.prev_close < 0.005
                and abs(quote.price - quote.prev_close) / quote.prev_close >= 0.005
            ):
                series.append(("__LIVE__", quote.price))
                appended_today = True
            else:
                series[-1] = (series[-1][0], quote.price)
        else:
            series = [("__PREV__", quote.prev_close or quote.price), ("__LIVE__", quote.price)]
            appended_today = True

    if len(series) < 2:
        return max(0.0, round(quote.pct_chg - today_index_pct, 1)), False

    idx_map: dict[str, float] = {b.date: b.close for b in (index_bars or []) if b.close > 0}
    end_date, end_close = series[-1]
    idx_end_close = 0.0
    if idx_map:
        if end_date in idx_map:
            idx_end_close = idx_map[end_date]
        elif index_bars:
            last_idx = index_bars[-1].close
            idx_end_close = last_idx * (1.0 + today_index_pct / 100.0) if appended_today else last_idx

    lookback = series[-(window_days + 1) :]
    base_candidates = lookback[:-1]
    if not base_candidates:
        return 0.0, False

    best_dev: float | None = None
    used_exact_index = False
    for d_start, c_start in base_candidates:
        if c_start <= 0:
            continue
        stock_gain = ((end_close - c_start) / c_start) * 100.0
        if idx_end_close > 0 and d_start in idx_map and idx_map[d_start] > 0:
            idx_gain = ((idx_end_close - idx_map[d_start]) / idx_map[d_start]) * 100.0
            dev = stock_gain - idx_gain
            used_exact_index = True
        else:
            dev = stock_gain - fallback_index_drift_pct
        if best_dev is None or dev > best_dev:
            best_dev = dev

    return round(best_dev if best_dev is not None else 0.0, 1), used_exact_index


def assess_tradeability(
    *,
    quote: StockQuote,
    daily_bars: list[DailyBar],
    sentiment: MarketSentiment,
    theme_heat: ThemeHeat | None,
    tech: TechnicalMetrics,
    volume_profile: VolumeProfile,
    buy_strategy: str,
    buyable: bool,
    zt_item: LimitPoolItem | None,
    zb_item: LimitPoolItem | None,
    national_team_stance: str = "",
    index_daily_bars: dict[str, list[DailyBar]] | None = None,
    recent_notices: list[RegulatoryNotice] | None = None,
    score_breakdown: ScoreBreakdown | None = None,
) -> TradeabilityAssessment:
    """8-dimension practical win-rate & feasibility gate for A-share theme leaders.

    Explicitly evaluates:
      1. Exchange regulatory severe-deviation red lines + official notice full-body landmine scan
      2. Market consecutive-board height ceiling & spatial headroom
      3. Market relay money-making effect (yesterday limit-up premium, promotion rate, broken rate)
      4. Theme echelon completeness (mainline depth vs lone wolf)
      5. Chip structure & turnover health (dead turnover / MA5 bias / shrunk-vol trap)
      6. Intraday VWAP support & volume-price confirmation
      7. Market sentiment cycle, two-market liquidity & National Team backdrop
      8. Leader recognition & capital strength (separates genuine A/S-grade leaders from weak laggards)
    """
    is_20cm = quote.board in (BoardType.CHINEXT, BoardType.STAR)
    is_relay = buy_strategy in RELAY_STRATEGIES
    is_dip = buy_strategy in DIP_STRATEGIES
    lbc = zt_item.limit_up_days if zt_item else 0
    broken_cnt = (zt_item.broken_count if zt_item else (zb_item.broken_count if zb_item else 0))

    bench_sym = _benchmark_symbol_for_quote(quote)
    bench_bars = (index_daily_bars or {}).get(bench_sym, [])
    today_idx_pct = (
        sentiment.kc50_pct
        if bench_sym == "sh000688"
        else (sentiment.cyb_pct if bench_sym == "sz399006" else sentiment.sh_pct)
    )
    idx_fallback = max(0.0, today_idx_pct)
    dev_10d, exact_10d = _compute_rolling_deviation(
        quote,
        daily_bars,
        window_days=10,
        index_bars=bench_bars,
        today_index_pct=today_idx_pct,
        fallback_index_drift_pct=idx_fallback * 0.5,
    )
    dev_30d, _ = _compute_rolling_deviation(
        quote,
        daily_bars,
        window_days=30,
        index_bars=bench_bars,
        today_index_pct=today_idx_pct,
        fallback_index_drift_pct=idx_fallback,
    )
    headroom_100 = round(100.0 - dev_10d, 1)
    idx_tag = "指数精确偏离" if exact_10d else "估算偏离"

    notices = list(recent_notices or [])
    severe_notices = [n for n in notices if n.level == "severe"]
    landmine_notices = [n for n in notices if n.level == "landmine"]
    abnormal_notices = [n for n in notices if n.level == "abnormal"]

    # Collect unique body-level landmines detected inside real official notice texts
    body_landmines: list[str] = []
    for n in notices:
        for fl in n.body_flags:
            if fl not in body_landmines:
                body_landmines.append(fl)
    has_selling_or_unlock = any(f in ("实控人/股东减持中", "大额限售股解禁") for f in body_landmines) or bool(landmine_notices)
    has_clarify_or_loss = any(f in ("官方撇清/业务占比极小", "业绩亏损/下滑警示") for f in body_landmines)

    checks: list[TradeabilityCheck] = []
    # Calibrated base score when full 8-dim leader strength is passed so genuine S/A leaders stand out cleanly
    score = 54.0 if score_breakdown is not None else 62.0
    hard_veto = False
    veto_reasons: list[str] = []

    # ------------------------------------------------------------------
    # 1. Regulatory Red-Line & Official Announcement Body Landmine Check
    # ------------------------------------------------------------------
    if (
        severe_notices
        or "停牌核查/立案警示" in body_landmines
        or dev_10d >= 85.0
        or dev_30d >= 175.0
        or (has_selling_or_unlock and (dev_10d >= 65.0 or lbc >= 3))
        or (lbc >= 7 and sentiment.regulation_env in ("高压压制", "严控异动"))
    ):
        reg_risk = "红线警戒"
        hard_veto = True
        if severe_notices:
            top_n = severe_notices[0]
            veto_reasons.append(f"官方已发重点监管/严重异动公告({top_n.date})")
            detail = (
                f"近21日披露官方重点监管公告「{top_n.date} {top_n.title[:32]}」；"
                f"{idx_tag} 10日 {dev_10d:+.1f}%（距+100%红线余 {headroom_100:.1f}%），面临停牌核查/重点监控砸盘风险！"
            )
        elif has_selling_or_unlock and (dev_10d >= 65.0 or lbc >= 3):
            veto_reasons.append("高位叠加实控人/股东减持或解禁暗雷")
            detail = (
                f"公告正文检出【{'、'.join(body_landmines[:2])}】且 10日偏离已达 {dev_10d:+.1f}%（{lbc}板），高位筹码兑现风险极大！"
            )
        else:
            veto_reasons.append("逼近交易所严重异动/停牌核查红线")
            detail = (
                f"{idx_tag} 10日 {dev_10d:+.1f}%（距+100%红线仅余 {headroom_100:.1f}%），30日 {dev_30d:+.1f}%；"
                f"随时面临重点监控/控异动砸盘！"
            )
        imp = -22.0
        checks.append(
            TradeabilityCheck(
                label="监管红线与公告排雷",
                status="fail",
                detail=detail,
                impact=imp,
            )
        )
    elif (
        has_selling_or_unlock
        or len(abnormal_notices) >= 2
        or dev_10d >= 62.0
        or dev_30d >= 135.0
        or (lbc >= 5 and sentiment.regulation_env != "宽松活跃")
    ):
        reg_risk = "异动临近"
        imp = -12.0 if has_selling_or_unlock else (-10.0 if has_clarify_or_loss else -8.0)
        parts: list[str] = []
        if body_landmines:
            parts.append(f"公告正文检出【{'、'.join(body_landmines)}】")
        elif landmine_notices:
            parts.append(f"近期披露减持/解禁/澄清类公告({landmine_notices[0].date})")
        elif abnormal_notices:
            parts.append(f"近21日已发 {len(abnormal_notices)} 次官方异动/风险公告(最新 {abnormal_notices[0].date})")
        parts.append(f"{idx_tag} 10日 {dev_10d:+.1f}%（距+100%红线余 {headroom_100:.1f}%），属监管/筹码敏感区，仅可轻仓快进快出。")
        checks.append(
            TradeabilityCheck(
                label="监管红线与公告排雷",
                status="warn",
                detail="；".join(parts),
                impact=imp,
            )
        )
    else:
        reg_risk = "监管安全"
        imp = 2.0 if has_clarify_or_loss else 7.0
        status_1 = "warn" if has_clarify_or_loss else "pass"
        if has_clarify_or_loss:
            detail_1 = (
                f"虽距+100%红线尚远（10日偏离 {dev_10d:+.1f}%），但公告正文提示【{'、'.join(body_landmines)}】，"
                f"属情绪博弈特征，切忌盲目格局！"
            )
        else:
            notice_hint = (
                f"近21日有1次常规异动公告({abnormal_notices[0].date})且正文无减持/辟谣暗雷，"
                if abnormal_notices
                else "近21日无严重异动/减持/监管函公告，"
            )
            detail_1 = f"{notice_hint}{idx_tag} 10日 {dev_10d:+.1f}% / 30日 {dev_30d:+.1f}%，距+100%红线余量充裕（余 {headroom_100:.1f}%）。"
        checks.append(
            TradeabilityCheck(
                label="监管红线与公告排雷",
                status=status_1,
                detail=detail_1,
                impact=imp,
            )
        )
    score += imp

    # ------------------------------------------------------------------
    # 2. Consecutive-Board Height Ceiling & Spatial Headroom (市场连板高度)
    # ------------------------------------------------------------------
    max_lbc = sentiment.max_lbc
    if lbc == 0:
        if max_lbc <= 3:
            height_status = f"规避高度压制（市场天花板仅{max_lbc}板，趋势/20cm更具性价比）"
            imp = 7.0
            checks.append(
                TradeabilityCheck(
                    label="连板高度空间",
                    status="pass",
                    detail=f"当前市场连板高度压制在 {max_lbc} 板，非高连板趋势/弹性先锋反而规避了断板核按钮。",
                    impact=imp,
                )
            )
        else:
            height_status = f"趋势/低位启动（市场最高 {max_lbc} 板托底）"
            imp = 5.0
            checks.append(
                TradeabilityCheck(
                    label="连板高度空间",
                    status="pass",
                    detail=f"全市场最高 {max_lbc} 板打开做多空间，当前非高位连板，上方阻力小。",
                    impact=imp,
                )
            )
    elif max_lbc <= 3 and lbc >= 3:
        height_status = f"触顶天花板（已达市场压制上限 {max_lbc} 板）"
        hard_veto = True
        veto_reasons.append(f"全市场高度被压在{max_lbc}板，接力高危")
        imp = -18.0
        checks.append(
            TradeabilityCheck(
                label="连板高度空间",
                status="fail",
                detail=f"当前已 {lbc} 连板，直接撞上全市场 {max_lbc} 板压制天花板（监管环境：{sentiment.regulation_env}），接力断板风险极高！",
                impact=imp,
            )
        )
    elif lbc >= max_lbc and max_lbc >= 4:
        if broken_cnt >= 2 or sentiment.broken_rate_pct >= 35.0:
            height_status = f"最高标剧烈分歧（{lbc}板领涨但分歧加大）"
            imp = -10.0
            checks.append(
                TradeabilityCheck(
                    label="连板高度空间",
                    status="warn",
                    detail=f"身处全市场最高 {lbc} 板且炸板 {broken_cnt} 次，属于情绪博弈巅峰区，切忌重仓硬接。",
                    impact=imp,
                )
            )
        else:
            height_status = f"空间最高标（{lbc}板，需防次日分歧）"
            imp = 2.0
            checks.append(
                TradeabilityCheck(
                    label="连板高度空间",
                    status="warn",
                    detail=f"当前为全市场最高 {lbc} 板龙头，辨识度极强但缺乏更高标兜底，仅适合轻仓分歧转一致。",
                    impact=imp,
                )
            )
    else:
        # 1 <= lbc < max_lbc: healthy echelon cushion underneath a higher board!
        height_status = f"梯队卡位空间足（当前{lbc}板 < 市场最高{max_lbc}板）"
        imp = 9.0 if max_lbc >= 4 else 4.0
        checks.append(
            TradeabilityCheck(
                label="连板高度空间",
                status="pass",
                detail=f"当前 {lbc} 连板且上方有 {max_lbc} 板空间龙打开天花板，高低切/补涨接力容错率较高。",
                impact=imp,
            )
        )
    score += imp

    # ------------------------------------------------------------------
    # 3. Relay Money-Making Feedback (昨日涨停溢价 / 晋级率 / 炸板核按钮)
    # ------------------------------------------------------------------
    yzt_p = sentiment.yzt_avg_premium_pct
    promo = sentiment.promotion_rate_pct
    br = sentiment.broken_rate_pct
    if (yzt_p <= -0.8 or sentiment.dt_count >= 22 or br >= 42.0) and is_relay:
        imp = -15.0
        if sentiment.dt_count >= 28 and yzt_p <= -1.2:
            hard_veto = True
            veto_reasons.append("全市场接力亏钱效应爆发")
        checks.append(
            TradeabilityCheck(
                label="接力赚钱效应",
                status="fail",
                detail=f"昨涨停今溢价 {yzt_p:+.2f}% / 炸板率 {br:.1f}% / 跌停 {sentiment.dt_count} 家，短线接力极易吃面！",
                impact=imp,
            )
        )
    elif yzt_p >= 1.5 and br <= 32.0 and sentiment.dt_count <= 12:
        imp = 9.0
        checks.append(
            TradeabilityCheck(
                label="接力赚钱效应",
                status="pass",
                detail=f"昨涨停今均溢价 {yzt_p:+.2f}%（胜率 {sentiment.yzt_win_rate_pct:.0f}%，晋级率 {promo:.0f}%），接力溢价顺畅。",
                impact=imp,
            )
        )
    else:
        imp = 2.0 if is_dip else -2.0
        checks.append(
            TradeabilityCheck(
                label="接力赚钱效应",
                status="warn",
                detail=f"昨板溢价 {yzt_p:+.2f}% / 晋级率 {promo:.0f}% / 炸板率 {br:.1f}%，接力分化明显，宜精选前排或等分歧低吸。",
                impact=imp,
            )
        )
    score += imp

    # ------------------------------------------------------------------
    # 4. Theme Echelon Completeness (主线板块梯队 vs 光杆司令)
    # ------------------------------------------------------------------
    if theme_heat and theme_heat.is_mainline and (theme_heat.zt_count >= 3 or theme_heat.strong_count >= 6):
        imp = 9.0
        checks.append(
            TradeabilityCheck(
                label="板块梯队助攻",
                status="pass",
                detail=f"{theme_heat.theme_name} 为当前强主线（涨停 {theme_heat.zt_count} 家 / 强势 {theme_heat.strong_count} 家），后排跟风助攻完整。",
                impact=imp,
            )
        )
    elif theme_heat is None or (theme_heat.zt_count <= 1 and theme_heat.strong_count <= 2):
        imp = -11.0
        checks.append(
            TradeabilityCheck(
                label="板块梯队助攻",
                status="fail",
                detail=f"所属主线仅涨停 {theme_heat.zt_count if theme_heat else 0} 家，属于光杆独苗行情，缺乏板块协同极易次日闷杀。",
                impact=imp,
            )
        )
    else:
        imp = 2.0
        checks.append(
            TradeabilityCheck(
                label="板块梯队助攻",
                status="warn",
                detail=f"{theme_heat.theme_name} 梯队中等（涨停 {theme_heat.zt_count} / 强势 {theme_heat.strong_count}），只做前排核心不看后排。",
                impact=imp,
            )
        )
    score += imp

    # ------------------------------------------------------------------
    # 5. Chip Structure & Turnover Health (筹码结构 / 死亡换手 / 乖离率)
    # ------------------------------------------------------------------
    dead_turn = 45.0 if is_20cm else 36.0
    max_bias = 18.0 if is_20cm else 13.0
    if quote.turnover_pct >= dead_turn or tech.bias_ma5_pct >= max_bias:
        imp = -13.0
        checks.append(
            TradeabilityCheck(
                label="筹码换手健康",
                status="fail",
                detail=f"换手 {quote.turnover_pct:.1f}% / 偏离MA5达 {tech.bias_ma5_pct:+.1f}%，短期筹码过度发散或获利盘透支，接盘风险大。",
                impact=imp,
            )
        )
    elif lbc >= 3 and quote.turnover_pct < 5.0:
        imp = -10.0
        checks.append(
            TradeabilityCheck(
                label="筹码换手健康",
                status="warn",
                detail=f"{lbc} 连板但换手仅 {quote.turnover_pct:.1f}%，缩量加速积累大量获利堰塞湖，一旦开板易踩踏。",
                impact=imp,
            )
        )
    elif (5.0 <= quote.turnover_pct <= (28.0 if is_20cm else 24.0)) and (-3.0 <= tech.bias_ma5_pct <= (12.0 if is_20cm else 9.0)):
        imp = 7.0
        checks.append(
            TradeabilityCheck(
                label="筹码换手健康",
                status="pass",
                detail=f"换手 {quote.turnover_pct:.1f}% 充分良性，偏离 MA5 仅 {tech.bias_ma5_pct:+.1f}%，筹码结构健康。",
                impact=imp,
            )
        )
    else:
        imp = 1.0
        checks.append(
            TradeabilityCheck(
                label="筹码换手健康",
                status="warn",
                detail=f"换手 {quote.turnover_pct:.1f}% / 偏离 MA5 {tech.bias_ma5_pct:+.1f}%，需结合次日分时承接控制入场成本。",
                impact=imp,
            )
        )
    score += imp

    # ------------------------------------------------------------------
    # 6. Intraday VWAP Support & Volume-Price Resonance (分时与量能)
    # ------------------------------------------------------------------
    v_grade = volume_profile.volume_grade
    if v_grade in ("健康放量", "温和放量", "平量承接") and tech.above_vwap_ratio >= 0.62 and tech.pullback_from_high_pct <= 3.5:
        imp = 8.0
        checks.append(
            TradeabilityCheck(
                label="量价分时承接",
                status="pass",
                detail=f"量能评级【{v_grade}】（攻量 {volume_profile.up_vol_ratio_pct:.0f}%），分时均价站稳率 {tech.above_vwap_ratio * 100:.0f}%。",
                impact=imp,
            )
        )
    elif v_grade in ("天量滞涨", "爆量分歧") or tech.pullback_from_high_pct >= 5.5 or tech.above_vwap_ratio < 0.35:
        imp = -12.0
        checks.append(
            TradeabilityCheck(
                label="量价分时承接",
                status="fail",
                detail=f"量能【{v_grade}】且高点回撤 {tech.pullback_from_high_pct:.1f}% / 均价站稳率仅 {tech.above_vwap_ratio * 100:.0f}%，筹码松动。",
                impact=imp,
            )
        )
    else:
        imp = 1.0
        checks.append(
            TradeabilityCheck(
                label="量价分时承接",
                status="warn",
                detail=f"量能【{v_grade}】，均价站稳率 {tech.above_vwap_ratio * 100:.0f}%，盘中仍需确认回踩不破均线。",
                impact=imp,
            )
        )
    score += imp

    # ------------------------------------------------------------------
    # 7. Market Sentiment Cycle, Tech Style Regime, Liquidity & National Team
    # ------------------------------------------------------------------
    nt_bonus = 0.0
    nt_note = ""
    if "强力护盘" in national_team_stance or "温和托底" in national_team_stance:
        nt_bonus = 4.0
        nt_note = f"；国家队「{national_team_stance}」提供底部支撑"
    elif "明显撤离" in national_team_stance or "减持降温" in national_team_stance:
        nt_bonus = -5.0
        nt_note = f"；注意国家队「{national_team_stance}」控节奏"

    is_non_tech_headwind = sentiment.style_regime == "非科技主线(逆风警示)"
    style_bonus = -8.0 if is_non_tech_headwind else (2.0 if sentiment.style_regime == "科技主线占优" else 0.0)
    style_note = (
        f"；⚠️ 全市场风格【{sentiment.style_regime}】（科技涨停占比仅 {sentiment.tech_zt_share_pct:.0f}%，主线在 {'/'.join(sentiment.top_non_tech_industries[:2]) or '非科技'}）"
        if is_non_tech_headwind
        else (f"；风格【{sentiment.style_regime}】" if sentiment.style_regime else "")
    )

    if sentiment.stage in ("冰点期", "退潮期"):
        if is_relay:
            hard_veto = True
            veto_reasons.append(f"大盘处于{sentiment.stage}，严禁高位接力")
            imp = -16.0 + nt_bonus + style_bonus
            checks.append(
                TradeabilityCheck(
                    label="周期风格与量能",
                    status="fail",
                    detail=f"当前处于【{sentiment.stage}】（{sentiment.liquidity_regime}），短线接力胜率骤降{style_note}{nt_note}。",
                    impact=imp,
                )
            )
        else:
            imp = -6.0 + nt_bonus + style_bonus
            checks.append(
                TradeabilityCheck(
                    label="周期风格与量能",
                    status="warn",
                    detail=f"市场处于【{sentiment.stage}】，仅可极轻仓做核心低吸博弈反抽{style_note}{nt_note}。",
                    impact=imp,
                )
            )
    elif is_non_tech_headwind:
        imp = -6.0 + nt_bonus
        checks.append(
            TradeabilityCheck(
                label="周期风格与量能",
                status="fail" if is_relay else "warn",
                detail=f"情绪【{sentiment.stage}】但全市场资金聚焦非科技方向{style_note}{nt_note}，科技逆风严控仓位。",
                impact=imp,
            )
        )
    elif sentiment.stage in ("发酵期", "修复期", "高潮期") and sentiment.liquidity_regime != "缩量轮动":
        imp = 8.0 + nt_bonus + style_bonus
        checks.append(
            TradeabilityCheck(
                label="周期风格与量能",
                status="pass",
                detail=f"情绪【{sentiment.stage}】叠加两市【{sentiment.liquidity_regime}】{style_note}{nt_note}，顺周期做多胜率占优。",
                impact=imp,
            )
        )
    else:
        imp = (-4.0 if sentiment.liquidity_regime == "缩量轮动" else 2.0) + nt_bonus + style_bonus
        checks.append(
            TradeabilityCheck(
                label="周期风格与量能",
                status="warn",
                detail=f"情绪【{sentiment.stage}】· 两市【{sentiment.liquidity_regime}】{style_note}{nt_note}，宜控制仓位去弱留强。",
                impact=imp,
            )
        )
    score += imp

    # ------------------------------------------------------------------
    # 8. Leader Recognition & Capital Strength (真龙头辨识度 vs 跟风杂毛)
    # ------------------------------------------------------------------
    if score_breakdown is not None:
        comp = score_breakdown.composite_score
        pop_s = score_breakdown.popularity_score
        ral_s = score_breakdown.rally_score
        if comp >= 74.0 or (ral_s >= 74.0 and pop_s >= 55.0):
            imp8 = 8.0
            checks.append(
                TradeabilityCheck(
                    label="龙头辨识度",
                    status="pass",
                    detail=f"双轨综合分 {comp:.1f}（人气 {pop_s:.0f} / 领涨 {ral_s:.0f}），市场资金聚焦的核心前排，次日溢价预期高。",
                    impact=imp8,
                )
            )
        elif comp < 63.0 or (ral_s < 58.0 and pop_s < 46.0):
            imp8 = -14.0
            checks.append(
                TradeabilityCheck(
                    label="龙头辨识度",
                    status="fail",
                    detail=f"双轨综合分仅 {comp:.1f}（人气 {pop_s:.0f} / 领涨 {ral_s:.0f}），属弱势跟风或慢牛非核心，短线胜率与弹性不足。",
                    impact=imp8,
                )
            )
        else:
            imp8 = 0.0
            checks.append(
                TradeabilityCheck(
                    label="龙头辨识度",
                    status="warn",
                    detail=f"双轨综合分 {comp:.1f}（人气 {pop_s:.0f} / 领涨 {ral_s:.0f}），具一定活跃度但非绝对焦点，优先排在前排龙头之后。",
                    impact=imp8,
                )
            )
        score += imp8

    win_rate_score = round(_clamp(score), 1)
    fail_cnt = sum(1 for c in checks if c.status == "fail")

    # Verdict classification with hard risk vetoes
    min_good_score = 82.0 if is_non_tech_headwind else 72.0
    if not buyable:
        verdict = "仅作情绪锚"
        pos_cap = "不直接追买（风向标参考）"
    elif hard_veto or fail_cnt >= 3 or win_rate_score < 54.0:
        verdict = "建议放弃"
        pos_cap = "建议 0 仓观望（回避高危吃面）"
    elif win_rate_score >= min_good_score and fail_cnt == 0 and reg_risk == "监管安全" and not has_selling_or_unlock:
        verdict = "优选可做"
        pos_cap = "单票 15%–20%（高合规核心，分批执行）"
    else:
        verdict = "谨慎试错"
        pos_cap = "单票 ≤ 10%（等分歧确认轻仓试错）"

    if veto_reasons:
        summary = f"【{verdict} · 合规分 {win_rate_score:.0f}】触发硬风控：{'；'.join(veto_reasons)}。"
    elif verdict == "优选可做":
        summary = f"【{verdict} · 合规分 {win_rate_score:.0f}】监管安全、辨识度强且梯队共振，{pos_cap}。"
    else:
        warns = [c.label for c in checks if c.status in ("warn", "fail")][:2]
        summary = f"【{verdict} · 合规分 {win_rate_score:.0f}】存在「{'、'.join(warns)}」制约，建议{pos_cap}。"

    return TradeabilityAssessment(
        win_rate_score=win_rate_score,
        verdict=verdict,
        position_cap=pos_cap,
        regulation_risk=reg_risk,
        dev_10d_pct=dev_10d,
        dev_30d_pct=dev_30d,
        headroom_to_100_pct=headroom_100,
        height_status=height_status,
        summary=summary,
        landmine_flags=body_landmines,
        recent_notices=notices,
        checks=checks,
    )
