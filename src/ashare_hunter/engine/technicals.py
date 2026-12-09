from __future__ import annotations

from ashare_hunter.models import (
    DailyBar,
    MinuteBar,
    SessionType,
    StockQuote,
    TechnicalMetrics,
    VolumeProfile,
)


def estimate_stock_intraday_vol_scale(
    quote: StockQuote,
    minute_bars: list[MinuteBar],
    session: SessionType,
    default_scale: float = 1.0,
) -> float:
    """Estimate full-day volume multiplier along the A-share intraday U-shaped volume curve.

    Only applies dynamic scaling during active live intraday trading (09:31–14:57) when minute bars
    or live timestamp indicate an in-progress session; post-close and offline/mock runs keep default_scale.
    """
    if session == SessionType.AUCTION:
        return default_scale

    # Determine latest intraday HHMM from minute bars or quote timestamp
    hhmm = ""
    if minute_bars:
        last_t = (minute_bars[-1].time or "").replace(":", "")[:4]
        if last_t.isdigit() and len(last_t) == 4:
            hhmm = last_t
    if not hhmm and quote.timestamp and len(quote.timestamp) >= 12:
        cand = quote.timestamp[8:12]
        if cand.isdigit():
            hhmm = cand

    if not hhmm:
        return default_scale

    t = int(hhmm)
    # Full-day already closed (>= 14:58) -> exact 1.0x (unless midday mode explicitly slices morning)
    if t >= 1458:
        return 1.70 if session == SessionType.MIDDAY else 1.0
    if t <= 930:
        return default_scale

    # Compute elapsed trading minutes (0..240)
    hh, mm = t // 100, t % 100
    if t <= 1130:
        elapsed = max(1, (hh - 9) * 60 + (mm - 30))
    elif t < 1300:
        elapsed = 120
    else:
        elapsed = 120 + max(0, (hh - 13) * 60 + mm)
    elapsed = min(240, max(1, elapsed))

    # Empirical A-share cumulative intraday volume curve (U-shaped: heavy open 30m + tail 30m)
    # Breakpoints: (elapsed_min, cum_volume_fraction)
    curve = (
        (0, 0.00),
        (15, 0.14),
        (30, 0.26),
        (60, 0.40),
        (90, 0.50),
        (120, 0.58),   # 11:30 midday ≈ 58% -> ~1.72x
        (150, 0.68),   # 13:30
        (180, 0.77),   # 14:00
        (210, 0.88),   # 14:30 -> ~1.14x
        (225, 0.94),   # 14:45 -> ~1.06x
        (240, 1.00),   # 15:00 -> 1.00x
    )
    frac = 1.0
    for i in range(1, len(curve)):
        m0, f0 = curve[i - 1]
        m1, f1 = curve[i]
        if elapsed <= m1:
            ratio = (elapsed - m0) / max(m1 - m0, 1)
            frac = f0 + (f1 - f0) * ratio
            break
    if frac <= 0.05:
        return default_scale
    return round(min(10.0, max(1.0, 1.0 / frac)), 2)


def compute_technical_metrics(
    quote: StockQuote,
    minute_bars: list[MinuteBar],
    daily_bars: list[DailyBar],
    session: SessionType,
    tech_benchmark_pct: float = 0.0,
    amount_scale_factor: float | None = None,
    index_daily_bars: dict[str, list[DailyBar]] | None = None,
) -> TechnicalMetrics:
    """Compute intraday VWAP structure and multi-day (5d/10d/20d/60d) slow trend, RPS, accumulation & resilience factors."""
    # ------------------------------------------------------------------
    # 1. Intraday VWAP & Tape Structure (from Tencent 1-min series)
    # ------------------------------------------------------------------
    bars = minute_bars
    # If running midday analysis after lunch, slice morning session if bars exist up to 1130
    if session == SessionType.MIDDAY and bars:
        morning_bars = [b for b in bars if b.time <= "1130"]
        if len(morning_bars) >= 15 and quote.timestamp and len(quote.timestamp) >= 12:
            hhmm = quote.timestamp[8:12]
            if hhmm <= "1259":
                bars = morning_bars

    vwap = 0.0
    above_vwap_count = 0
    valid_vwap_count = 0
    sampled_points: list[dict[str, float | str]] = []

    def _safe_vwap(price: float, vol_hands: float, amount_yuan: float) -> float:
        if vol_hands > 0 and amount_yuan > 0:
            vh = amount_yuan / (vol_hands * 100.0)
            if price > 0 and vh < price * 0.25:
                vs = amount_yuan / vol_hands
                if 0.5 * price <= vs <= 2.0 * price:
                    return vs
            if price <= 0 or (0.5 * price <= vh <= 2.0 * price):
                return vh
        return price

    if bars:
        step = max(1, len(bars) // 48)
        for idx, b in enumerate(bars):
            cur_vwap = _safe_vwap(b.price, b.cum_volume_hands, b.cum_amount)
            vwap = cur_vwap
            valid_vwap_count += 1
            if b.price >= cur_vwap * 0.999:
                above_vwap_count += 1
            if idx % step == 0 or idx == len(bars) - 1:
                sampled_points.append(
                    {
                        "t": f"{b.time[:2]}:{b.time[2:4]}" if len(b.time) == 4 else b.time,
                        "p": round(b.price, 2),
                        "v": round(cur_vwap, 2),
                    }
                )

    if vwap <= 0:
        # Fallback approximation from live quote
        vwap = _safe_vwap(quote.price, quote.volume_hands, quote.amount_yi * 1e8)

    vwap_diff_pct = round(((quote.price - vwap) / vwap) * 100.0, 2) if vwap > 0 else 0.0
    above_vwap_ratio = round(above_vwap_count / valid_vwap_count, 3) if valid_vwap_count > 0 else (
        0.7 if vwap_diff_pct >= 0 else 0.3
    )

    # Pullback from intraday high
    if quote.high > 0 and quote.price > 0:
        pullback_from_high_pct = round(max(0.0, ((quote.high - quote.price) / quote.high) * 100.0), 2)
    else:
        pullback_from_high_pct = 0.0

    # Late-session (last 30 mins) momentum
    late_momentum_pct = 0.0
    if len(bars) >= 25:
        ref_p = bars[-25].price
        if ref_p > 0:
            late_momentum_pct = round(((bars[-1].price - ref_p) / ref_p) * 100.0, 2)

    # ------------------------------------------------------------------
    # 2. Daily Trend, MA5/MA10/MA20, Bias, New Highs, 20D ZT Gene
    # ------------------------------------------------------------------
    closes = [b.close for b in daily_bars if b.close > 0]
    highs = [b.high for b in daily_bars if b.high > 0]
    vols = [b.volume_hands for b in daily_bars if b.volume_hands >= 0]

    # Ensure latest live price is reflected as the last close if needed
    if closes and quote.price > 0:
        closes[-1] = quote.price
    elif not closes and quote.price > 0:
        closes = [quote.prev_close or quote.price, quote.price]

    def _ma(arr: list[float], n: int) -> float:
        if not arr:
            return 0.0
        window = arr[-n:] if len(arr) >= n else arr
        return round(sum(window) / len(window), 2)

    ma5 = _ma(closes, 5)
    ma10 = _ma(closes, 10)
    ma20 = _ma(closes, 20)
    bias_ma5_pct = round(((quote.price - ma5) / ma5) * 100.0, 2) if ma5 > 0 else 0.0
    is_ma_bullish = bool(ma5 > 0 and ma10 > 0 and ma20 > 0 and quote.price >= ma5 >= ma10 >= ma20 * 0.985)

    # Volume ratio vs prior 5 days (uses dynamic intraday U-curve scale if supplied)
    if amount_scale_factor is not None and amount_scale_factor > 0:
        scale = amount_scale_factor
    else:
        scale = 1.70 if session == SessionType.MIDDAY else (1.12 if session == SessionType.TAIL else 1.0)
    if len(vols) >= 6:
        avg_prev_5 = sum(vols[-6:-1]) / 5.0
        cur_vol = (quote.volume_hands or vols[-1]) * scale
        vol_ratio_5d = round(cur_vol / avg_prev_5, 2) if avg_prev_5 > 0 else quote.volume_ratio
    else:
        vol_ratio_5d = round(quote.volume_ratio, 2)

    # 5-day, 10-day, and 20-day return
    ret_5d_pct = 0.0
    if len(closes) >= 6 and closes[-6] > 0:
        ret_5d_pct = round(((closes[-1] - closes[-6]) / closes[-6]) * 100.0, 2)
    ret_10d_pct = 0.0
    if len(closes) >= 11 and closes[-11] > 0:
        ret_10d_pct = round(((closes[-1] - closes[-11]) / closes[-11]) * 100.0, 2)
    ret_20d_pct = 0.0
    if len(closes) >= 21 and closes[-21] > 0:
        ret_20d_pct = round(((closes[-1] - closes[-21]) / closes[-21]) * 100.0, 2)

    rps_vs_tech_pct = round(quote.pct_chg - tech_benchmark_pct, 2)

    # Multi-day true excess returns (RPS 5d / 10d / 20d) & counter-trend resilience vs Tech Benchmark (CYB/KC50)
    def _bench_ret_n(n: int) -> float:
        if not index_daily_bars:
            return 0.0
        vals: list[float] = []
        for sym in ("sz399006", "sh000688", "sh000001"):
            ib = index_daily_bars.get(sym) or []
            if len(ib) >= n + 1 and ib[-(n + 1)].close > 0:
                vals.append(((ib[-1].close - ib[-(n + 1)].close) / ib[-(n + 1)].close) * 100.0)
            if len(vals) >= 2:
                break
        return (sum(vals) / len(vals)) if vals else 0.0

    rps_5d_pct = round(ret_5d_pct - _bench_ret_n(5), 2)
    rps_10d_pct = round(ret_10d_pct - _bench_ret_n(10), 2)
    rps_20d_pct = round(ret_20d_pct - _bench_ret_n(20), 2)

    # Trend persistence: how many of the last 20 trading days closed on/above MA10
    days_above_ma10_20d = 0
    if len(closes) >= 12:
        start_i = max(9, len(closes) - 20)
        for i in range(start_i, len(closes)):
            m10_i = sum(closes[i - 9 : i + 1]) / 10.0
            if m10_i > 0 and closes[i] >= m10_i * 0.995:
                days_above_ma10_20d += 1

    # Multi-day capital accumulation: prior 5d avg amount vs prior 20d avg amount
    prior_daily = daily_bars[:-1] if len(daily_bars) >= 2 else daily_bars
    amt_20d_avg_yi = 0.0
    amt_5d_to_20d_ratio = 1.0
    if prior_daily:
        amts_20 = [_estimate_bar_amount_yi(b) for b in prior_daily[-20:]]
        amts_5 = [_estimate_bar_amount_yi(b) for b in prior_daily[-5:]]
        valid_20 = [a for a in amts_20 if a > 0]
        valid_5 = [a for a in amts_5 if a > 0]
        if valid_20:
            amt_20d_avg_yi = round(sum(valid_20) / len(valid_20), 2)
        if valid_5 and amt_20d_avg_yi > 0:
            avg5_a = sum(valid_5) / len(valid_5)
            amt_5d_to_20d_ratio = round(avg5_a / amt_20d_avg_yi, 2)

    # 10-day strong active leadership days & counter-trend resilience days
    strong_thresh = 6.0 if quote.board.value in ("chinext", "star") else 4.0
    strong_days_10d = 0
    resilience_days_10d = 0
    idx_daily_ret_by_date: dict[str, float] = {}
    if index_daily_bars:
        date_rets: dict[str, list[float]] = {}
        for sym in ("sz399006", "sh000688"):
            ib = index_daily_bars.get(sym) or []
            for j in range(1, len(ib)):
                pc = ib[j - 1].close
                if pc > 0 and ib[j].date:
                    date_rets.setdefault(ib[j].date, []).append(((ib[j].close - pc) / pc) * 100.0)
        for d, arr in date_rets.items():
            idx_daily_ret_by_date[d] = sum(arr) / len(arr)

    recent_10 = daily_bars[-11:]
    for i in range(1, len(recent_10)):
        prev_c = recent_10[i - 1].close
        if prev_c <= 0:
            continue
        day_chg = ((recent_10[i].close - prev_c) / prev_c) * 100.0
        if day_chg >= strong_thresh:
            strong_days_10d += 1
        idx_chg = idx_daily_ret_by_date.get(recent_10[i].date)
        if idx_chg is not None and idx_chg <= -0.35:
            if day_chg > 0.0 or (day_chg - idx_chg) >= 2.2:
                resilience_days_10d += 1

    # 20D & 60D Breakout check (comparing current price/high vs prior bars)
    is_new_high_20d = False
    is_new_high_60d = False
    if len(highs) >= 15:
        prior_20 = max(highs[-21:-1]) if len(highs) >= 21 else max(highs[:-1])
        is_new_high_20d = max(quote.price, quote.high) >= prior_20 * 0.995
    if len(highs) >= 35:
        prior_all = max(highs[:-1])
        is_new_high_60d = max(quote.price, quote.high) >= prior_all * 0.995

    # Count limit-up days in recent 20 bars ("股性 / 妖股基因")
    zt_threshold = 19.3 if quote.board.value in ("chinext", "star") else 9.5
    zt_count_20d = 0
    recent = daily_bars[-21:]
    for i in range(1, len(recent)):
        prev_c = recent[i - 1].close
        if prev_c > 0:
            chg = ((recent[i].close - prev_c) / prev_c) * 100.0
            if chg >= zt_threshold:
                zt_count_20d += 1

    # 14-day Average True Range (ATR14%) for volatility-adaptive stop-loss sizing
    trs: list[float] = []
    atr_bars = daily_bars[-15:]
    for i in range(1, len(atr_bars)):
        cur_b = atr_bars[i]
        prev_c = atr_bars[i - 1].close
        if cur_b.high > 0 and cur_b.low > 0 and prev_c > 0:
            tr = max(cur_b.high - cur_b.low, abs(cur_b.high - prev_c), abs(cur_b.low - prev_c))
            trs.append(tr)
    if trs and quote.price > 0:
        atr14_pct = round(((sum(trs) / len(trs)) / quote.price) * 100.0, 2)
    else:
        atr14_pct = 6.5 if quote.board.value in ("chinext", "star") else 4.5

    # Overhead supply resistance peak (nearest major swing high above current price in recent 45-60 bars)
    overhead_resistance_60d = 0.0
    upside_to_resistance_pct = 99.0
    if quote.price > 0 and len(highs) >= 10:
        prior_highs = highs[:-1]
        if prior_highs:
            max_prior = max(prior_highs)
            if quote.price < max_prior * 0.992:
                # Find nearest cluster/peak above current price (at least +1.5% overhead)
                candidates_hi = [
                    h for h in prior_highs
                    if h >= quote.price * 1.015
                ]
                if candidates_hi:
                    # Use upper-quartile / peak resistance so tiny noise bars don't create false ceilings
                    sorted_hi = sorted(candidates_hi)
                    idx_70 = min(len(sorted_hi) - 1, int(len(sorted_hi) * 0.70))
                    overhead_resistance_60d = round(sorted_hi[idx_70], 2)
                    upside_to_resistance_pct = round(
                        ((overhead_resistance_60d - quote.price) / quote.price) * 100.0, 2
                    )

    return TechnicalMetrics(
        vwap=round(vwap, 2),
        vwap_diff_pct=vwap_diff_pct,
        above_vwap_ratio=above_vwap_ratio,
        pullback_from_high_pct=pullback_from_high_pct,
        late_momentum_pct=late_momentum_pct,
        ma5=ma5,
        ma10=ma10,
        ma20=ma20,
        bias_ma5_pct=bias_ma5_pct,
        is_ma_bullish=is_ma_bullish,
        vol_ratio_5d=vol_ratio_5d,
        ret_5d_pct=ret_5d_pct,
        ret_20d_pct=ret_20d_pct,
        rps_vs_tech_pct=rps_vs_tech_pct,
        rps_5d_pct=rps_5d_pct,
        rps_10d_pct=rps_10d_pct,
        rps_20d_pct=rps_20d_pct,
        days_above_ma10_20d=days_above_ma10_20d,
        amt_20d_avg_yi=amt_20d_avg_yi,
        amt_5d_to_20d_ratio=amt_5d_to_20d_ratio,
        strong_days_10d=strong_days_10d,
        resilience_days_10d=resilience_days_10d,
        atr14_pct=atr14_pct,
        is_new_high_20d=is_new_high_20d,
        is_new_high_60d=is_new_high_60d,
        zt_count_20d=zt_count_20d,
        overhead_resistance_60d=overhead_resistance_60d,
        upside_to_resistance_pct=upside_to_resistance_pct,
        intraday_points=sampled_points,
    )


def _estimate_bar_amount_yi(bar: DailyBar) -> float:
    avg_p = (bar.open + bar.close + bar.high + bar.low) / 4.0
    if avg_p <= 0 or bar.volume_hands <= 0:
        return 0.0
    return round((bar.volume_hands * 100.0 * avg_p) / 1e8, 2)


def compute_volume_profile(
    quote: StockQuote,
    minute_bars: list[MinuteBar],
    daily_bars: list[DailyBar],
    session: SessionType,
    tech: TechnicalMetrics,
    amount_scale_factor: float = 1.0,
) -> VolumeProfile:
    """Quantify concrete intraday volume benchmarks, attack-volume share, and actionable thresholds."""
    today_amt = round(quote.amount_yi, 2)
    est_full_amt = round(quote.amount_yi * amount_scale_factor, 2)

    # 1. Historical volume baseline (yesterday & prior 5-day average)
    prev_bars = daily_bars[:-1] if len(daily_bars) >= 2 else daily_bars
    if prev_bars:
        prev_day_bar = prev_bars[-1]
        prev_day_amt = _estimate_bar_amount_yi(prev_day_bar)
        prev_day_vol = prev_day_bar.volume_hands
        prior5 = prev_bars[-5:]
        avg_5d_amt = round(sum(_estimate_bar_amount_yi(b) for b in prior5) / len(prior5), 2)
        avg_5d_vol = sum(b.volume_hands for b in prior5) / len(prior5)
    else:
        prev_day_amt = round(today_amt / max(quote.volume_ratio, 0.2), 2)
        prev_day_vol = 0.0
        avg_5d_amt = prev_day_amt
        avg_5d_vol = 0.0

    cur_vol_scaled = quote.volume_hands * amount_scale_factor
    if prev_day_vol > 0 and cur_vol_scaled > 0:
        vol_ratio_prev1d = round(cur_vol_scaled / prev_day_vol, 2)
    elif prev_day_amt > 0:
        vol_ratio_prev1d = round(est_full_amt / prev_day_amt, 2)
    else:
        vol_ratio_prev1d = round(quote.volume_ratio, 2)

    if avg_5d_vol > 0 and cur_vol_scaled > 0:
        vol_ratio_5d = round(cur_vol_scaled / avg_5d_vol, 2)
    else:
        vol_ratio_5d = round(tech.vol_ratio_5d or quote.volume_ratio, 2)

    # 2. Intraday minute volume structure: first 30m share & buying-pressure (up-minute) volume share
    bars = minute_bars
    if session == SessionType.MIDDAY and bars:
        morning_bars = [b for b in bars if b.time <= "1130"]
        if len(morning_bars) >= 15 and quote.timestamp and len(quote.timestamp) >= 12 and quote.timestamp[8:12] <= "1259":
            bars = morning_bars

    first_30m_amt = 0.0
    up_vol = 0.0
    down_vol = 0.0

    if bars:
        first_30_candidates = [b for b in bars if b.time <= "1000"]
        if first_30_candidates:
            first_30m_amt = round(first_30_candidates[-1].cum_amount / 1e8, 2)

        for i in range(1, len(bars)):
            dv = max(0.0, bars[i].cum_volume_hands - bars[i - 1].cum_volume_hands)
            if dv <= 0:
                continue
            cur_vwap = (
                bars[i].cum_amount / (bars[i].cum_volume_hands * 100.0)
                if bars[i].cum_volume_hands > 0 and bars[i].cum_amount > 0
                else bars[i].price
            )
            if bars[i].price > bars[i - 1].price:
                up_vol += dv
            elif bars[i].price < bars[i - 1].price:
                down_vol += dv
            else:
                if bars[i].price >= cur_vwap * 0.999:
                    up_vol += dv * 0.72
                    down_vol += dv * 0.28
                else:
                    up_vol += dv * 0.28
                    down_vol += dv * 0.72

    if first_30m_amt <= 0 and today_amt > 0:
        first_30m_amt = round(today_amt * (0.42 if session == SessionType.MIDDAY else 0.28), 2)
    first_30m_share = round(min(100.0, (first_30m_amt / max(today_amt, 0.01)) * 100.0), 1)
    up_vol_ratio = (
        round((up_vol / (up_vol + down_vol)) * 100.0, 1)
        if (up_vol + down_vol) > 0
        else (65.0 if quote.pct_chg >= 2.0 else (42.0 if quote.pct_chg < -1.0 else 52.0))
    )

    # 3. Classify intraday volume quality grade
    ref_ratio = max(vol_ratio_prev1d, vol_ratio_5d * 0.9)
    if session == SessionType.AUCTION:
        auc_share_pct = round((today_amt / max(prev_day_amt, 0.2)) * 100.0, 1) if today_amt > 0 else 0.0
        seal_yi = quote.bid1_seal_yi
        if today_amt <= 0 and seal_yi >= 0.8 and quote.pct_chg >= 9.0:
            grade = "缩量一字"
            comment = f"竞价一字顶死涨停（买一封单约 {seal_yi:.2f} 亿），难直接买入，作板块强弱风向标。"
        elif today_amt <= 0:
            grade = "平量承接"
            comment = f"当前处于 9:25 前竞价撮合/盘前筹备阶段（昨全天 {prev_day_amt:.1f} 亿），9:25 竞价定格后重点核验成交达 {round(prev_day_amt * 0.05, 2):.2f}~{round(prev_day_amt * 0.12, 2):.2f} 亿区间。"
        elif auc_share_pct >= 18.0:
            grade = "爆量分歧"
            comment = f"9:25 竞价爆量 {today_amt:.2f} 亿（占昨日全天 {auc_share_pct:.1f}%），筹码换手剧烈，高开过多谨防开盘兑现！"
        elif 4.5 <= auc_share_pct < 18.0:
            grade = "健康放量"
            comment = f"9:25 竞价成交 {today_amt:.2f} 亿（占昨日全天 {auc_share_pct:.1f}%），落在黄金抢筹区间，开盘承接动能充足！"
        elif 2.0 <= auc_share_pct < 4.5:
            grade = "温和放量"
            comment = f"9:25 竞价成交 {today_amt:.2f} 亿（占昨日全天 {auc_share_pct:.1f}%），量能温和，9:30 开盘后需看前 15 分钟是否补量。"
        else:
            grade = "健康缩量"
            comment = f"9:25 竞价偏缩量 {today_amt:.2f} 亿（仅占昨日 {auc_share_pct:.1f}%），开盘切忌急追，宜等回踩均价线确认承接。"
    elif quote.is_one_word_limit_up:
        grade = "缩量一字"
        comment = f"无量一字封死（相对昨日 {vol_ratio_prev1d:.2f}x），筹码高度锁仓但难以直接买入。"
    elif ref_ratio >= 2.6 and (tech.pullback_from_high_pct >= 5.0 or (not quote.is_limit_up and up_vol_ratio < 48.0)):
        grade = "天量滞涨"
        comment = f"放量过猛且承接走弱（昨日 {vol_ratio_prev1d:.2f}x / 5日 {vol_ratio_5d:.2f}x，进攻量占比仅 {up_vol_ratio:.0f}%），警惕高位筹码松动。"
    elif ref_ratio >= 2.4:
        grade = "爆量分歧"
        comment = f"大幅爆量换手（昨日 {vol_ratio_prev1d:.2f}x / 5日 {vol_ratio_5d:.2f}x，进攻量占比 {up_vol_ratio:.0f}%），分歧充分但需防次日承接力不足。"
    elif 1.3 <= ref_ratio < 2.4 and up_vol_ratio >= 52.0:
        grade = "健康放量"
        comment = f"黄金倍量区间（昨日 {vol_ratio_prev1d:.2f}x / 5日 {vol_ratio_5d:.2f}x），上涨放量回调缩量（进攻量占比 {up_vol_ratio:.0f}%），量价配合理想。"
    elif 1.15 <= ref_ratio < 2.4:
        grade = "温和放量"
        comment = f"温和放大成交（昨日 {vol_ratio_prev1d:.2f}x / 5日 {vol_ratio_5d:.2f}x，进攻量占比 {up_vol_ratio:.0f}%），资金主动性提升。"
    elif 0.75 <= ref_ratio < 1.15:
        grade = "平量承接"
        comment = f"量能与前期基本持平（昨日 {vol_ratio_prev1d:.2f}x / 5日 {vol_ratio_5d:.2f}x），筹码结构平稳，适合沿均线顺势跟踪。"
    else:
        grade = "健康缩量"
        comment = f"较昨日明显缩量（昨日 {vol_ratio_prev1d:.2f}x / 5日 {vol_ratio_5d:.2f}x），抛压减轻，适合回踩支撑缩量低吸，突破需等补量。"

    # 4. Concrete actionable numeric volume anchors (in 亿元)
    if session == SessionType.AUCTION:
        anchor_base = max(prev_day_amt, avg_5d_amt, est_full_amt, 1.0)
        if est_full_amt <= 0.01:
            est_full_amt = round(anchor_base, 2)
    elif session == SessionType.MIDDAY:
        anchor_base = max(est_full_amt, 0.5)
    else:
        anchor_base = max(today_amt, 0.5)
    next_auction_min = round(anchor_base * 0.05, 2)
    next_auction_max = round(anchor_base * 0.12, 2)
    next_30m_attack = round(anchor_base * 0.40, 2)
    next_30m_dip_max = round(anchor_base * 0.28, 2)
    afternoon_target = round(today_amt * 0.65, 2)  # Typical healthy afternoon补量 ≈ 60%~75% of morning amount

    return VolumeProfile(
        today_amount_yi=today_amt,
        est_full_day_amount_yi=est_full_amt,
        prev_day_amount_yi=prev_day_amt,
        avg_5d_amount_yi=avg_5d_amt,
        vol_ratio_prev1d=vol_ratio_prev1d,
        vol_ratio_5d=vol_ratio_5d,
        first_30m_amount_yi=first_30m_amt,
        first_30m_share_pct=first_30m_share,
        up_vol_ratio_pct=up_vol_ratio,
        volume_grade=grade,
        volume_comment=comment,
        next_auction_min_yi=next_auction_min,
        next_auction_max_yi=next_auction_max,
        next_30m_attack_yi=next_30m_attack,
        next_30m_dip_max_yi=next_30m_dip_max,
        afternoon_target_yi=afternoon_target,
    )

