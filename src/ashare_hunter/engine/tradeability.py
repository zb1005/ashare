from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ashare_hunter.models import (
    BoardType,
    DailyBar,
    DragonTigerInfo,
    LimitPoolItem,
    MarketSentiment,
    RegulatoryNotice,
    ScoreBreakdown,
    SessionType,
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
    "20cm弹性先锋",
    "趋势加速跟随",
    "炸板回封观察",
    "冲板确认跟随",
    "冲板确认/打板观察",
    "竞价弱转强",
    "竞价换手接力",
    "竞价抢筹先锋",
}

DIP_STRATEGIES = {
    "均线分歧低吸",
    "趋势中军低吸",
    "竞价分歧低吸",
    "真龙分歧低吸",
    "尾盘分歧低吸",
}

ADMIN_REDLINE_TITLE_KW = ("立案", "停牌核查", "强制退市", "退市风险", "重大违法")
TESTABLE_NOTICE_TITLE_KW = ("异动", "异常波动", "风险提示", "澄清", "关注函", "监管函", "问询函")


@dataclass
class ConsensusSignal:
    """Result of notice-digestion & price-action 'divergence-to-consensus' (分歧转一致) detection."""

    status: str = ""
    bonus: float = 0.0
    exempt_mild_notice: bool = False
    selling_strong_override: bool = False
    detail: str = ""


def _parse_iso_date(text: str) -> date | None:
    s = (text or "").strip()[:10]
    if len(s) != 10:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _is_admin_redline_notice(n: RegulatoryNotice) -> bool:
    if n.level == "severe":
        return True
    if "停牌核查/立案警示" in n.body_flags:
        return True
    return any(kw in (n.title or "") for kw in ADMIN_REDLINE_TITLE_KW)


def _is_selling_or_unlock_notice(n: RegulatoryNotice) -> bool:
    if n.level == "landmine":
        return True
    return any(f in ("实控人/股东减持中", "大额限售股解禁") for f in n.body_flags)


def _is_testable_divergence_notice(n: RegulatoryNotice) -> bool:
    if n.level == "abnormal":
        return True
    if any(f in ("官方撇清/业务占比极小", "业绩亏损/下滑警示") for f in n.body_flags):
        return True
    return any(kw in (n.title or "") for kw in TESTABLE_NOTICE_TITLE_KW)


def detect_divergence_to_consensus(
    *,
    quote: StockQuote,
    daily_bars: list[DailyBar],
    tech: TechnicalMetrics,
    volume_profile: VolumeProfile,
    zt_item: LimitPoolItem | None,
    zb_item: LimitPoolItem | None,
    notices: list[RegulatoryNotice],
    dev_10d: float = 0.0,
    trade_date: str = "",
    session: SessionType | None = None,
) -> ConsensusSignal:
    """Detect genuine A-share '真龙渡劫 · 分歧转一致' (notice-digested & price-action reversal).

    Philosophy:
      - Administrative red lines (立案/停牌核查/退市/10日严重异动红线) are physical circuit breakers -> NEVER exempted.
      - General abnormal / clarification / earnings-warning notices become a *litmus test*:
        * If issued *before* today's trading (or pre-market) and capital still absorbs selling and turns decisively
          strong -> '🔥 利空渡劫成功(分歧转一致)' (exempt mild notice penalty & award dragon bonus).
        * If issued *today after close* (not yet market-tested) -> '⏳ 公告待次日检验渡劫' (wait for tomorrow 9:25–9:45).
        * If post-notice stock dumps/fades -> '💀 渡劫失败(利空兑现)' (heavy penalty).
      - Insider selling / unlock notices: still vetoed when weak; if stock *actually* seals limit-up cleanly post-notice
        -> downgrade from hard-kill to cautious '⚠️ 顶着减持强封(筹码悬顶·仅轻仓)' (never S-grade).
      - Without notices, also detect classic price-action '⚡ 弱转强反包(分歧转一致)' and '🔄 盘中分歧转一致'.
    """
    is_20cm = quote.board in (BoardType.CHINEXT, BoardType.STAR)
    is_real_zt = quote.is_limit_up or (
        zt_item is not None and quote.pct_chg >= (19.0 if is_20cm else 9.5)
    )
    broken_cnt = zt_item.broken_count if zt_item else (zb_item.broken_count if zb_item else 0)
    is_auction = session == SessionType.AUCTION

    ref_date_str = (trade_date or "").strip()[:10]
    if not ref_date_str and daily_bars:
        ref_date_str = (daily_bars[-1].date or "").strip()[:10]
    ref_dt = _parse_iso_date(ref_date_str)

    # Filter notices to recent window (within 7 calendar days ~ 5 trading days)
    admin_redlines = [n for n in notices if _is_admin_redline_notice(n)]
    if admin_redlines:
        return ConsensusSignal()

    tested_selling: list[RegulatoryNotice] = []
    untested_selling: list[RegulatoryNotice] = []
    tested_mild: list[RegulatoryNotice] = []
    untested_mild: list[RegulatoryNotice] = []

    for n in notices:
        n_dt = _parse_iso_date(n.date)
        if ref_dt is not None and n_dt is not None:
            days_ago = (ref_dt - n_dt).days
            if days_ago > 7:
                continue
            # Notice published today after close (or future date relative to bars) hasn't been traded yet
            if days_ago <= 0:
                is_tested = session in (SessionType.AUCTION, SessionType.MIDDAY, SessionType.TAIL)
            else:
                is_tested = True
        else:
            is_tested = session != SessionType.CLOSE

        if _is_selling_or_unlock_notice(n):
            (tested_selling if is_tested else untested_selling).append(n)
        elif _is_testable_divergence_notice(n):
            (tested_mild if is_tested else untested_mild).append(n)

    # 1. Market-tested insider-selling / unlock notice
    if tested_selling:
        latest = tested_selling[0]
        strong_seal_post_sell = (
            is_real_zt
            and dev_10d < 85.0
            and tech.above_vwap_ratio >= 0.70
            and volume_profile.up_vol_ratio_pct >= 56.0
            and broken_cnt <= 1
            and volume_profile.volume_grade != "天量滞涨"
        )
        if strong_seal_post_sell:
            return ConsensusSignal(
                status="⚠️ 顶着减持强封(筹码悬顶·仅轻仓)",
                bonus=0.0,
                exempt_mild_notice=False,
                selling_strong_override=True,
                detail=(
                    f"减持/解禁公告({latest.date})后仍强封涨停（均价站稳 {tech.above_vwap_ratio * 100:.0f}% / 攻量 "
                    f"{volume_profile.up_vol_ratio_pct:.0f}%），短线承接极强但筹码悬顶，降级为谨慎轻仓试错、严禁格局！"
                ),
            )
        if quote.pct_chg < 1.5 or tech.vwap_diff_pct < -0.5 or tech.pullback_from_high_pct >= 4.0:
            return ConsensusSignal(
                status="💀 渡劫失败(利空兑现)",
                bonus=-8.0,
                detail=f"减持/解禁公告({latest.date})后走势偏弱（{quote.pct_chg:+.1f}%），利空兑现坚决回避。",
            )
        return ConsensusSignal()

    # 2. Untested selling notice issued today after close -> still keep strict Check #1 rules
    if untested_selling:
        return ConsensusSignal()

    # 3. Market-tested general abnormal / clarification / earnings-warning notice
    if tested_mild:
        latest = tested_mild[0]
        if is_auction:
            strong_pass = (
                is_real_zt
                or (
                    quote.pct_chg >= (4.0 if is_20cm else 2.5)
                    and tech.pullback_from_high_pct <= 1.5
                    and volume_profile.volume_grade != "天量滞涨"
                )
            )
        else:
            strong_pass = (
                (
                    is_real_zt
                    and broken_cnt <= 1
                    and tech.above_vwap_ratio >= 0.50
                    and volume_profile.up_vol_ratio_pct >= 54.0
                )
                or (
                    quote.pct_chg >= (8.0 if is_20cm else 5.0)
                    and tech.above_vwap_ratio >= 0.60
                    and tech.pullback_from_high_pct <= 2.8
                    and volume_profile.up_vol_ratio_pct >= 54.0
                )
            ) and volume_profile.volume_grade != "天量滞涨"

        if strong_pass and dev_10d < 78.0:
            return ConsensusSignal(
                status="🔥 利空渡劫成功(分歧转一致)",
                bonus=8.0,
                exempt_mild_notice=True,
                detail=(
                    f"公告({latest.date}「{latest.title[:16]}」)后市场用真金白银承接转强"
                    f"（现 {quote.pct_chg:+.1f}% / 均价站稳 {tech.above_vwap_ratio * 100:.0f}% / 攻量 "
                    f"{volume_profile.up_vol_ratio_pct:.0f}%），完成「分歧转一致」真龙渡劫认证！"
                ),
            )
        if quote.pct_chg < 1.5 or tech.vwap_diff_pct < -0.5 or tech.pullback_from_high_pct >= 4.0:
            return ConsensusSignal(
                status="💀 渡劫失败(利空兑现)",
                bonus=-8.0,
                detail=(
                    f"公告({latest.date}「{latest.title[:16]}」)后资金兑现走弱"
                    f"（现 {quote.pct_chg:+.1f}% / 均价差 {tech.vwap_diff_pct:+.1f}% / 回撤 {tech.pullback_from_high_pct:.1f}%），"
                    f"渡劫失败切忌左侧抄底。"
                ),
            )
        return ConsensusSignal()

    # 4. Untested mild notice just issued today after close
    if untested_mild:
        latest = untested_mild[0]
        return ConsensusSignal(
            status="⏳ 公告待次日检验渡劫",
            bonus=-4.0,
            detail=(
                f"今日盘后新披露「{latest.title[:20]}」尚未经市场抛压考验；切忌盲目顶一字，"
                f"等次日 9:25 竞价不核按钮 + 9:45 放量翻红转一致再确认真龙！"
            ),
        )

    # 5. Non-notice price-action 「弱转强反包(分歧转一致)」
    if len(daily_bars) >= 2 and not is_auction:
        last_bar = daily_bars[-1]
        same_day_last = (
            (ref_date_str and last_bar.date == ref_date_str)
            or (quote.price > 0 and last_bar.close > 0 and abs(last_bar.close - quote.price) / quote.price < 0.005)
        )
        prev_bar = daily_bars[-2] if same_day_last else last_bar
        prev2_bar = (daily_bars[-3] if len(daily_bars) >= 3 else None) if same_day_last else daily_bars[-2]

        prev_body_top = max(prev_bar.open, prev_bar.close)
        prev_upper_shadow_pct = (
            ((prev_bar.high - prev_body_top) / prev_bar.high) * 100.0 if prev_bar.high > 0 else 0.0
        )
        prev_day_chg = (
            ((prev_bar.close - prev2_bar.close) / prev2_bar.close) * 100.0
            if (prev2_bar is not None and prev2_bar.close > 0)
            else 0.0
        )
        had_prev_divergence = (
            prev_upper_shadow_pct >= 3.0
            or prev_day_chg <= -1.5
            or (prev_bar.open > 0 and prev_bar.close < prev_bar.open * 0.985)
        )
        engulfed_strong = (
            (is_real_zt or quote.pct_chg >= (7.0 if is_20cm else 4.5))
            and prev_bar.high > 0
            and quote.price >= prev_bar.high * 0.99
            and tech.above_vwap_ratio >= 0.62
            and tech.pullback_from_high_pct <= 2.5
            and volume_profile.up_vol_ratio_pct >= 55.0
            and volume_profile.volume_grade != "天量滞涨"
        )
        if had_prev_divergence and engulfed_strong:
            return ConsensusSignal(
                status="⚡ 弱转强反包(分歧转一致)",
                bonus=6.0,
                detail=(
                    f"昨日分歧洗盘（上影 {prev_upper_shadow_pct:.1f}% / 昨涨跌 {prev_day_chg:+.1f}%），"
                    f"今日强势反包昨高 {prev_bar.high:.2f}（现 {quote.pct_chg:+.1f}% / 攻量 {volume_profile.up_vol_ratio_pct:.0f}%），"
                    f"典型弱转强分歧转一致！"
                ),
            )

    # 6. Non-notice intraday V-reversal 「盘中分歧转一致」
    if not is_auction:
        dipped_deep = (
            (quote.prev_close > 0 and quote.low > 0 and quote.low <= quote.prev_close * 0.985)
            or (quote.open_price > 0 and quote.low > 0 and ((quote.open_price - quote.low) / quote.open_price) * 100.0 >= 2.2)
        )
        reversed_strong = (
            (is_real_zt or quote.pct_chg >= (5.5 if is_20cm else 3.5))
            and tech.vwap_diff_pct >= 0.5
            and tech.pullback_from_high_pct <= 1.8
            and volume_profile.up_vol_ratio_pct >= 55.0
            and volume_profile.volume_grade != "天量滞涨"
        )
        if dipped_deep and reversed_strong:
            return ConsensusSignal(
                status="🔄 盘中分歧转一致",
                bonus=5.0,
                detail=(
                    f"盘中深洗至 {quote.low:.2f} 后强力深V翻红站稳均价上方（现 {quote.pct_chg:+.1f}% / "
                    f"回撤仅 {tech.pullback_from_high_pct:.1f}% / 攻量 {volume_profile.up_vol_ratio_pct:.0f}%），"
                    f"筹码盘中完成换手转一致！"
                ),
            )

    return ConsensusSignal()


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


def classify_dragon_lifecycle(
    *,
    quote: StockQuote,
    tech: TechnicalMetrics,
    volume_profile: VolumeProfile,
    lbc: int,
    max_lbc_5d: int,
    dev_10d: float,
    consensus_status: str,
    dragon_status_score: float,
) -> tuple[str, bool, bool]:
    """Separate genuine dragon identity from its actionable lifecycle stage.

    Returns:
        (stage_label, is_climax_tail, is_broken_distribution)
    """
    is_20cm = quote.board in (BoardType.CHINEXT, BoardType.STAR)
    eff_lbc = max(lbc, max_lbc_5d)

    # 1. Broken / High-level distribution (高位派发/破位退潮)
    broken_ma10 = tech.ma10 > 0 and quote.price < tech.ma10 * 0.965
    high_dump = (
        (tech.ret_20d_pct >= 35.0 or eff_lbc >= 3)
        and (
            (volume_profile.volume_grade == "天量滞涨" and tech.vwap_diff_pct < -0.5)
            or (tech.pullback_from_high_pct >= 6.5 and tech.vwap_diff_pct < -1.0)
            or quote.pct_chg <= -6.5
        )
    )
    if broken_ma10 or high_dump:
        return "💀 高位派发/破位退潮", False, True

    # 2. Climax acceleration tail — hold if owned, DO NOT chase (一致加速鱼尾·只持不追)
    shrunk_accel = lbc >= 4 and quote.turnover_pct > 0 and quote.turnover_pct < 6.0
    overextended_tail = (
        (tech.ret_20d_pct >= (75.0 if is_20cm else 55.0) or dev_10d >= 68.0 or lbc >= 5)
        and tech.bias_ma5_pct >= (12.5 if is_20cm else 9.5)
    )
    if shrunk_accel or overextended_tail:
        return "⚡ 一致加速鱼尾(只持不追)", True, False

    # 3. Golden Dragon Dip / Divergence-to-Consensus (真龙分歧低吸·黄金买点)
    is_established_dragon = dragon_status_score >= 66.0 or eff_lbc >= 2 or tech.zt_count_20d >= 2
    near_ma5_healthy = -3.5 <= tech.bias_ma5_pct <= (8.5 if is_20cm else 6.5) and tech.vwap_diff_pct >= -1.2
    if consensus_status.startswith(("🔥", "⚡", "🔄")) or (is_established_dragon and near_ma5_healthy and not quote.is_one_word_limit_up):
        return "🎯 真龙分歧低吸(黄金买点)", False, False

    # 4. Healthy turnover main-wave fermentation (换手发酵主升)
    if (2 <= eff_lbc <= 4) or (tech.is_ma_bullish and tech.ret_20d_pct >= 12.0):
        return "🔥 换手发酵主升", False, False

    # 5. Early breakout / first-board ignition (底部/首板启动)
    return "🌱 底部/首板启动", False, False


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
    theme_rank: int = 0,
    theme_position_label: str = "",
    trade_date: str = "",
    session: SessionType | None = None,
    dragon_tiger: DragonTigerInfo | None = None,
    max_lbc_5d: int = 0,
    stop_loss_price: float = 0.0,
    theme_reliability_score: float = 0.0,
    theme_reliability_label: str = "",
) -> TradeabilityAssessment:
    """9-dimension practical win-rate & feasibility gate for A-share theme leaders.

    Explicitly evaluates:
      1. Exchange regulatory severe-deviation red lines + official notice full-body landmine & notice-digestion check
      2. Market consecutive-board height ceiling & spatial headroom
      3. Market relay money-making effect (yesterday limit-up premium, promotion rate, broken rate)
      4. Theme echelon completeness (mainline depth vs lone wolf)
      5. Chip structure & turnover health (dead turnover / MA5 bias / shrunk-vol trap)
      6. Intraday VWAP support & volume-price confirmation
      7. Market sentiment cycle, Action Gate, high-board nuclear check, style & National Team backdrop
      8. Leader recognition, same-theme echelon (龙一 vs 后排跟风) & divergence-to-consensus dragon proof
      9. Dragon lifecycle stage (启动/分歧低吸 vs 加速鱼尾不追), Dragon-Tiger List (龙虎榜席位排雷) & real R/R ratio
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
    severe_notices = [n for n in notices if _is_admin_redline_notice(n)]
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

    consensus = detect_divergence_to_consensus(
        quote=quote,
        daily_bars=daily_bars,
        tech=tech,
        volume_profile=volume_profile,
        zt_item=zt_item,
        zb_item=zb_item,
        notices=notices,
        dev_10d=dev_10d,
        trade_date=trade_date,
        session=session,
    )

    checks: list[TradeabilityCheck] = []
    # Calibrated base score when full 8-dim leader strength is passed so genuine S/A leaders stand out cleanly
    score = 54.0 if score_breakdown is not None else 62.0
    hard_veto = False
    veto_reasons: list[str] = []

    # ------------------------------------------------------------------
    # 1. Regulatory Red-Line, Official Notice Body Scan & Notice Digestion
    #    Layered discipline:
    #      - Hard red line (红线警戒 + hard_veto): official severe/suspension notices, insider selling at high,
    #        dev_10d >= 98% / dev_30d >= 195%, OR chasing/relaying/non-dragon at dev_10d >= 85% / dev_30d >= 175%.
    #      - Dragon control-zone dip tolerance (控异动敏感): intact established dragon doing non-relay dip/washout
    #        in 82% <= dev_10d < 98% (or 170% <= dev_30d < 195%) without severe/selling notices -> capped to <=10%
    #        light-position dip play rather than blanket-eliminating the dragon in favor of laggards!
    # ------------------------------------------------------------------
    is_established_dragon_for_reg = bool(
        (score_breakdown is not None and score_breakdown.dragon_status_score >= 72.0)
        or (theme_position_label or "").startswith("题材龙一")
    )
    is_dragon_control_dip = (
        not severe_notices
        and "停牌核查/立案警示" not in body_landmines
        and not has_selling_or_unlock
        and not is_relay
        and is_established_dragon_for_reg
        and dev_10d < 98.0
        and dev_30d < 195.0
        and (dev_10d >= 82.0 or dev_30d >= 170.0)
        and quote.pct_chg < (12.0 if is_20cm else 6.0)
    )
    if (
        severe_notices
        or "停牌核查/立案警示" in body_landmines
        or dev_10d >= 98.0
        or dev_30d >= 195.0
        or (not is_dragon_control_dip and (dev_10d >= 85.0 or dev_30d >= 175.0))
        or (has_selling_or_unlock and not consensus.selling_strong_override and (dev_10d >= 65.0 or lbc >= 3))
        or (lbc >= 7 and sentiment.regulation_env in ("高压压制", "严控异动"))
    ):
        reg_risk = "红线警戒"
        hard_veto = True
        if severe_notices:
            top_n = severe_notices[0]
            veto_reasons.append(f"官方已发重点监管/立案/停牌核查公告({top_n.date})")
            detail = (
                f"近21日披露官方硬监管公告「{top_n.date} {top_n.title[:32]}」；"
                f"{idx_tag} 10日 {dev_10d:+.1f}%（距+100%红线余 {headroom_100:.1f}%），属不可抗力停牌/监管红线，坚决回避！"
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
                f"随时面临重点监控/停牌核查，坚决回避追高！"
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
    elif is_dragon_control_dip:
        reg_risk = "控异动敏感"
        imp = -11.0
        detail = (
            f"真龙控异动敏感区（{idx_tag} 10日 {dev_10d:+.1f}%，距+100%停牌红线余 {headroom_100:.1f}% / 30日 {dev_30d:+.1f}%）："
            f"主力常通过压盘横盘/收小阴控制异动空间，严禁追高打板，仅限 ≤1成极轻仓分歧低吸、快进快出！"
        )
        checks.append(
            TradeabilityCheck(
                label="监管红线与公告排雷",
                status="warn",
                detail=detail,
                impact=imp,
            )
        )
    elif consensus.status == "💀 渡劫失败(利空兑现)":
        reg_risk = "红线警戒" if has_selling_or_unlock else "异动临近"
        if has_selling_or_unlock:
            hard_veto = True
            veto_reasons.append("减持/解禁公告后渡劫失败")
        imp = -16.0
        checks.append(
            TradeabilityCheck(
                label="监管红线与公告排雷",
                status="fail",
                detail=f"{consensus.detail}（{idx_tag} 10日 {dev_10d:+.1f}%）",
                impact=imp,
            )
        )
    elif consensus.selling_strong_override:
        reg_risk = "异动临近"
        imp = -10.0
        checks.append(
            TradeabilityCheck(
                label="监管红线与公告排雷",
                status="warn",
                detail=f"{consensus.detail}（{idx_tag} 10日 {dev_10d:+.1f}%，距+100%红线余 {headroom_100:.1f}%）",
                impact=imp,
            )
        )
    elif consensus.exempt_mild_notice and dev_10d < 72.0 and dev_30d < 150.0 and not has_selling_or_unlock:
        # Notice-tested dragon! Market digested abnormal/clarify/loss notice and turned strongly unanimous.
        reg_risk = "监管安全"
        imp = 9.0
        checks.append(
            TradeabilityCheck(
                label="监管红线与公告排雷",
                status="pass",
                detail=(
                    f"{consensus.detail} 已豁免常规异动/澄清扣分，"
                    f"{idx_tag} 10日 {dev_10d:+.1f}%（距+100%硬红线余 {headroom_100:.1f}%）。"
                ),
                impact=imp,
            )
        )
    elif consensus.status == "⏳ 公告待次日检验渡劫":
        reg_risk = (
            "异动临近"
            if (has_selling_or_unlock or len(abnormal_notices) >= 2 or dev_10d >= 62.0 or dev_30d >= 135.0)
            else "监管安全"
        )
        imp = -12.0 if has_selling_or_unlock else -4.0
        checks.append(
            TradeabilityCheck(
                label="监管红线与公告排雷",
                status="warn",
                detail=f"{consensus.detail}（{idx_tag} 10日 {dev_10d:+.1f}%，余 {headroom_100:.1f}%）",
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
    gate = sentiment.action_gate
    is_red_gate = gate.gate_level == "空仓防守"
    nuc_cnt = sentiment.high_board_nuclear_count
    climax_relay_cap = False

    if sentiment.stage in ("冰点期", "退潮期") or is_red_gate or (nuc_cnt >= 2 and is_relay):
        if is_relay:
            hard_veto = True
            veto_msg = (
                f"昨日高标核按钮({nuc_cnt}家)，严禁高位接力/追涨"
                if nuc_cnt >= 2
                else (f"大盘处于{sentiment.stage}，严禁高位接力" if sentiment.stage in ("冰点期", "退潮期") else "全市场行情总闸亮红灯，严禁追高接力")
            )
            veto_reasons.append(veto_msg)
            imp = -16.0 + nt_bonus + style_bonus
            checks.append(
                TradeabilityCheck(
                    label="周期风格与量能",
                    status="fail",
                    detail=f"行情总闸【{gate.gate_level}】· 情绪【{sentiment.stage}】（{sentiment.liquidity_regime}），短线接力胜率骤降{style_note}{nt_note}。",
                    impact=imp,
                )
            )
        else:
            imp = -6.0 + nt_bonus + style_bonus
            checks.append(
                TradeabilityCheck(
                    label="周期风格与量能",
                    status="warn",
                    detail=f"行情总闸【{gate.gate_level}】· 市场处于【{sentiment.stage}】，仅可极轻仓做核心低吸博弈反抽{style_note}{nt_note}。",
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
    elif sentiment.stage in ("高潮期", "高潮分歧"):
        # CRITICAL FIX: Climax consistency means next-day strong divergence -> NEVER reward chasing relays!
        if is_relay:
            climax_relay_cap = True
            imp = -6.0 + nt_bonus + style_bonus
            checks.append(
                TradeabilityCheck(
                    label="周期风格与量能",
                    status="warn",
                    detail=f"⚠️ 情绪进入【{sentiment.stage}】（涨停 {sentiment.zt_count} 家，一致性透支），次日极易强分歧，严禁追高接力与后排补涨{style_note}{nt_note}。",
                    impact=imp,
                )
            )
        else:
            imp = 2.0 + nt_bonus + style_bonus
            checks.append(
                TradeabilityCheck(
                    label="周期风格与量能",
                    status="warn",
                    detail=f"情绪【{sentiment.stage}】，仅可围绕核心前排等强分歧回踩低吸，切忌一致追高{style_note}{nt_note}。",
                    impact=imp,
                )
            )
    elif nuc_cnt >= 1 and is_relay:
        climax_relay_cap = True
        imp = -10.0 + nt_bonus + style_bonus
        checks.append(
            TradeabilityCheck(
                label="周期风格与量能",
                status="fail",
                detail=f"昨日高标现核按钮（{'、'.join(sentiment.high_board_nuclear_stocks[:2])}），负反馈压制高位接力{style_note}{nt_note}。",
                impact=imp,
            )
        )
    elif gate.mainline_continuity == "一日游电风扇警示" and is_relay:
        climax_relay_cap = True
        imp = -7.0 + nt_bonus + style_bonus
        checks.append(
            TradeabilityCheck(
                label="周期风格与量能",
                status="warn",
                detail=f"⚠️ 主线呈现「一日游电风扇」特征，追高接力次日易闷杀，仅限核心前排低吸{style_note}{nt_note}。",
                impact=imp,
            )
        )
    elif sentiment.stage in ("发酵期", "修复期") and sentiment.liquidity_regime != "缩量轮动":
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
    # 8. Leader Recognition, Theme Echelon (龙一 vs 后排跟风) & Consensus Proof
    # ------------------------------------------------------------------
    is_theme_dragon = theme_position_label.startswith("题材龙一")
    is_laggard_follower = "后排跟风" in theme_position_label
    pos_prefix = (
        f"同题材身位【{theme_position_label}" + (f" · 第{theme_rank}位" if theme_rank > 0 else "") + "】；"
        if theme_position_label
        else ""
    )
    cons_suffix = f"；{consensus.status}" if consensus.status else ""

    if score_breakdown is not None:
        comp = score_breakdown.composite_score
        pop_s = score_breakdown.popularity_score
        ral_s = score_breakdown.rally_score

        if is_laggard_follower:
            imp8 = -14.0 if (comp < 63.0 or (ral_s < 58.0 and pop_s < 46.0)) else -10.0
            checks.append(
                TradeabilityCheck(
                    label="龙头辨识度",
                    status="fail",
                    detail=(
                        f"{pos_prefix}双轨综合分 {comp:.1f}（人气 {pop_s:.0f} / 领涨 {ral_s:.0f}），"
                        f"遵循「宁做龙一分歧、不做后排跟风」铁律，禁止列为优选核心{cons_suffix}。"
                    ),
                    impact=imp8,
                )
            )
        elif (
            is_theme_dragon
            or comp >= 74.0
            or (ral_s >= 74.0 and pop_s >= 55.0)
            or consensus.status.startswith(("🔥", "⚡", "🔄"))
        ):
            base8 = 8.0 if (comp >= 74.0 or (ral_s >= 74.0 and pop_s >= 55.0)) else 5.0
            echelon_add = 4.0 if is_theme_dragon else (2.0 if theme_position_label.startswith("核心前排") else 0.0)
            cons_add = 5.0 if consensus.status.startswith("🔥") else (consensus.bonus if consensus.bonus > 0 else 0.0)
            imp8 = min(16.0, base8 + echelon_add + cons_add)
            checks.append(
                TradeabilityCheck(
                    label="龙头辨识度",
                    status="pass",
                    detail=(
                        f"{pos_prefix}双轨综合分 {comp:.1f}（人气 {pop_s:.0f} / 领涨 {ral_s:.0f}），"
                        f"市场资金聚焦的核心前排，次日溢价预期高{cons_suffix}。"
                    ),
                    impact=imp8,
                )
            )
        elif comp < 63.0 or (ral_s < 58.0 and pop_s < 46.0):
            imp8 = -14.0
            checks.append(
                TradeabilityCheck(
                    label="龙头辨识度",
                    status="fail",
                    detail=(
                        f"{pos_prefix}双轨综合分仅 {comp:.1f}（人气 {pop_s:.0f} / 领涨 {ral_s:.0f}），"
                        f"属弱势跟风或慢牛非核心，短线胜率与弹性不足{cons_suffix}。"
                    ),
                    impact=imp8,
                )
            )
        else:
            imp8 = 2.0 if theme_position_label.startswith("核心前排") else 0.0
            checks.append(
                TradeabilityCheck(
                    label="龙头辨识度",
                    status="warn",
                    detail=(
                        f"{pos_prefix}双轨综合分 {comp:.1f}（人气 {pop_s:.0f} / 领涨 {ral_s:.0f}），"
                        f"具一定活跃度但非绝对焦点，优先排在题材龙一之后{cons_suffix}。"
                    ),
                    impact=imp8,
                )
            )
        score += imp8
    else:
        # Direct assessment without score_breakdown: still reflect theme echelon & price-action consensus
        if is_laggard_follower:
            score -= 10.0
        elif is_theme_dragon:
            score += 6.0
        if consensus.status.startswith(("⚡", "🔄")):
            score += consensus.bonus
        elif consensus.status.startswith("🔥"):
            score += 5.0

    # ------------------------------------------------------------------
    # 9. Dragon Lifecycle Stage, Dragon-Tiger List (龙虎榜席位) & Real R/R
    # ------------------------------------------------------------------
    d_status_sc = score_breakdown.dragon_status_score if score_breakdown is not None else 0.0
    lifecycle_stage, is_climax_tail, is_broken_dist = classify_dragon_lifecycle(
        quote=quote,
        tech=tech,
        volume_profile=volume_profile,
        lbc=lbc,
        max_lbc_5d=max_lbc_5d,
        dev_10d=dev_10d,
        consensus_status=consensus.status,
        dragon_status_score=d_status_sc,
    )

    # Calculate real overhead Risk-Reward Ratio (R/R) against 60d supply ceiling & ATR stop
    eff_stop = stop_loss_price if stop_loss_price > 0 else round(quote.price * (0.93 if is_20cm else 0.95), 2)
    risk_pct = max(2.0, ((quote.price - eff_stop) / max(quote.price, 0.01)) * 100.0) if quote.price > 0 else 5.0
    default_reward_pct = 14.0 if is_20cm else 9.5
    if tech.overhead_resistance_60d > 0 and tech.upside_to_resistance_pct < 90.0:
        eff_reward_pct = min(default_reward_pct, max(1.0, tech.upside_to_resistance_pct))
    else:
        eff_reward_pct = default_reward_pct
    rr_ratio = round(eff_reward_pct / risk_pct, 2)
    poor_rr = tech.overhead_resistance_60d > 0 and tech.upside_to_resistance_pct < 90.0 and rr_ratio < 1.15

    lhb_verdict = dragon_tiger.seat_verdict if dragon_tiger else ""
    lhb_bad_lasa = lhb_verdict == "🔴 拉萨散户接盘警示"
    lhb_bad_inst = lhb_verdict == "🔴 机构大举净卖出"
    lhb_quant_warn = lhb_verdict == "⚠️ 量化做T偏多"
    lhb_good = lhb_verdict == "🟢 机构/游资锁仓共振"

    if score_breakdown is not None or dragon_tiger is not None:
        imp9 = 0.0
        parts9: list[str] = [f"阶段【{lifecycle_stage}】"]
        status9 = "pass"

        if is_broken_dist:
            imp9 -= 16.0
            status9 = "fail"
            hard_veto = True
            veto_reasons.append("龙头进入高位派发/破位退潮阶段")
            parts9.append("高位派发或有效破位，严禁接飞刀")
        elif is_climax_tail:
            imp9 -= 12.0 if is_relay else 6.0
            status9 = "fail" if is_relay else "warn"
            if is_relay:
                hard_veto = True
                veto_reasons.append("龙头处于一致加速鱼尾(只持不追)")
            parts9.append("累计涨幅偏大/缩量加速进入鱼尾区，有先手可持有、无先手绝不追高")
        elif lifecycle_stage.startswith("🎯"):
            imp9 += 4.0

        if lhb_bad_lasa:
            imp9 -= 14.0
            status9 = "fail"
            if is_relay:
                hard_veto = True
                veto_reasons.append("龙虎榜拉萨散户天团霸榜接盘")
            parts9.append(dragon_tiger.seat_summary if dragon_tiger else "龙虎榜拉萨接盘警示")
        elif lhb_bad_inst:
            imp9 -= 12.0
            status9 = "fail"
            parts9.append(dragon_tiger.seat_summary if dragon_tiger else "龙虎榜机构大举净卖出")
        elif lhb_good:
            imp9 += 6.0
            parts9.append(dragon_tiger.seat_summary if dragon_tiger else "龙虎榜机构/游资锁仓共振")
        elif lhb_quant_warn:
            imp9 -= 4.0
            if status9 == "pass":
                status9 = "warn"
            parts9.append(dragon_tiger.seat_summary if dragon_tiger else "龙虎榜量化席位偏多")
        elif dragon_tiger is not None:
            parts9.append(dragon_tiger.seat_summary)

        if poor_rr:
            imp9 -= 6.0
            if status9 == "pass":
                status9 = "warn"
            parts9.append(
                f"上方 {tech.overhead_resistance_60d:.2f} 元存在前期密集成交压制（空间仅 +{tech.upside_to_resistance_pct:.1f}%，盈亏比 1:{rr_ratio:.1f} 偏低）"
            )
        else:
            res_txt = (
                f"距前高压制 +{tech.upside_to_resistance_pct:.1f}%"
                if tech.overhead_resistance_60d > 0 and tech.upside_to_resistance_pct < 90.0
                else "已创阶段新高无明显套牢峰"
            )
            parts9.append(f"盈亏比 1:{rr_ratio:.1f}（{res_txt}）")

        checks.append(
            TradeabilityCheck(
                label="阶段·龙虎榜与盈亏比",
                status=status9,
                detail="；".join(parts9),
                impact=round(imp9, 1),
            )
        )
        score += imp9

    is_macro_headwind = bool(
        theme_reliability_label == "🟠 宏观逆风承压"
        or (0.0 < theme_reliability_score <= 43.0)
    )
    if is_macro_headwind:
        score -= 6.0
    elif theme_reliability_score >= 76.0:
        score += 3.0

    win_rate_score = round(_clamp(score), 1)
    fail_cnt = sum(1 for c in checks if c.status == "fail")

    # Verdict classification with hard risk vetoes, Action Gate & leader-only discipline
    min_good_score = 82.0 if is_non_tech_headwind else 72.0
    blocked_from_top = (
        is_laggard_follower
        or is_macro_headwind
        or consensus.status == "⏳ 公告待次日检验渡劫"
        or consensus.status == "💀 渡劫失败(利空兑现)"
        or consensus.selling_strong_override
        or is_climax_tail
        or is_broken_dist
        or lhb_bad_lasa
        or lhb_bad_inst
        or poor_rr
        or is_red_gate
        or (climax_relay_cap and is_relay)
        or (not gate.allow_chase_relay and is_relay)
    )
    if not buyable:
        verdict = "仅作情绪锚"
        pos_cap = "不直接追买（风向标参考）"
    elif hard_veto or fail_cnt >= 3 or win_rate_score < 54.0:
        verdict = "建议放弃"
        pos_cap = "建议 0 仓观望（回避高危吃面）"
    elif (
        win_rate_score >= min_good_score
        and fail_cnt == 0
        and reg_risk == "监管安全"
        and not has_selling_or_unlock
        and not blocked_from_top
    ):
        verdict = "优选可做"
        pos_cap = "单票 15%–20%（高合规核心，分批执行）"
    elif reg_risk == "控异动敏感":
        verdict = "谨慎试错"
        pos_cap = "真龙控异动极轻仓 ≤ 10%（仅限分歧低吸，严禁追高打板）"
    elif is_macro_headwind:
        verdict = "谨慎试错"
        pos_cap = "宏观逆风轻仓 ≤ 8%（严禁追高，优先切入顺风主线真龙）"
    else:
        verdict = "谨慎试错"
        pos_cap = "单票 ≤ 10%（等分歧确认轻仓试错）"

    highlight_tags = [
        t for t in (
            theme_position_label if is_theme_dragon else "",
            lifecycle_stage if lifecycle_stage.startswith(("🎯", "⚡", "💀")) else "",
            lhb_verdict if lhb_verdict.startswith(("🟢", "🔴")) else "",
            consensus.status,
            theme_reliability_label if theme_reliability_label in ("🟢 硬逻辑顺风", "🟠 宏观逆风承压") else "",
        ) if t
    ]
    hl_txt = f" [{' · '.join(highlight_tags)}]" if highlight_tags else ""
    if veto_reasons:
        summary = f"【{verdict} · 合规分 {win_rate_score:.0f}】{hl_txt}触发硬风控：{'；'.join(veto_reasons)}。"
    elif verdict == "优选可做":
        summary = f"【{verdict} · 合规分 {win_rate_score:.0f}】{hl_txt}监管安全、真龙身位辨识度强且盈亏比占优，{pos_cap}。"
    elif reg_risk == "控异动敏感":
        summary = f"【{verdict} · 合规分 {win_rate_score:.0f}】{hl_txt}进入真龙控异动敏感区（10日偏离 {dev_10d:+.1f}%），严禁追高打板，{pos_cap}。"
    elif is_macro_headwind:
        summary = f"【{verdict} · 合规分 {win_rate_score:.0f}】{hl_txt}背后题材/细分产业链处于宏观地缘逆风区（可靠性 {theme_reliability_score:.0f} 分），{pos_cap}。"
    elif is_red_gate:
        summary = f"【{verdict} · 合规分 {win_rate_score:.0f}】全市场行情总闸亮红灯（{gate.gate_level}），禁止盲目追买，{pos_cap}。"
    elif is_climax_tail:
        summary = f"【{verdict} · 合规分 {win_rate_score:.0f}】虽具真龙底蕴但已进入「一致加速鱼尾」，有先手持有、无先手绝不追最后一棒！"
    elif lhb_bad_lasa or lhb_bad_inst:
        summary = f"【{verdict} · 合规分 {win_rate_score:.0f}】{lhb_verdict}，主力筹码结构不佳，严控接盘风险！"
    elif consensus.status == "⏳ 公告待次日检验渡劫":
        summary = f"【{verdict} · 合规分 {win_rate_score:.0f}】盘后新发公告待次日 9:25–9:45 检验渡劫，确认分歧转一致前{pos_cap}。"
    elif is_laggard_follower:
        summary = f"【{verdict} · 合规分 {win_rate_score:.0f}】同题材排位靠后属「后排跟风」，优先聚焦题材龙一分歧机会，此股{pos_cap}。"
    else:
        warns = [c.label for c in checks if c.status in ("warn", "fail")][:2]
        summary = f"【{verdict} · 合规分 {win_rate_score:.0f}】{hl_txt}存在「{'、'.join(warns)}」制约，建议{pos_cap}。"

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
        consensus_status=consensus.status,
        theme_rank=theme_rank,
        theme_position_label=theme_position_label,
        lifecycle_stage=lifecycle_stage,
        lhb_verdict=lhb_verdict,
        risk_reward_ratio=rr_ratio,
        landmine_flags=body_landmines,
        recent_notices=notices,
        checks=checks,
    )
