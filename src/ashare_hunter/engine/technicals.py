from __future__ import annotations

from ashare_hunter.models import DailyBar, MinuteBar, SessionType, StockQuote, TechnicalMetrics


def compute_technical_metrics(
    quote: StockQuote,
    minute_bars: list[MinuteBar],
    daily_bars: list[DailyBar],
    session: SessionType,
    tech_benchmark_pct: float = 0.0,
) -> TechnicalMetrics:
    """Compute intraday VWAP structure and daily moving-average/breakout/volume factors."""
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

    if bars:
        step = max(1, len(bars) // 48)
        for idx, b in enumerate(bars):
            if b.cum_volume_hands > 0 and b.cum_amount > 0:
                cur_vwap = b.cum_amount / (b.cum_volume_hands * 100.0)
            else:
                cur_vwap = b.price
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
        if quote.volume_hands > 0 and quote.amount_yi > 0:
            vwap = (quote.amount_yi * 1e8) / (quote.volume_hands * 100.0)
        else:
            vwap = quote.price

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

    # Volume ratio vs prior 5 days (scaled if midday)
    scale = 1.70 if session == SessionType.MIDDAY else 1.0
    if len(vols) >= 6:
        avg_prev_5 = sum(vols[-6:-1]) / 5.0
        cur_vol = (quote.volume_hands or vols[-1]) * scale
        vol_ratio_5d = round(cur_vol / avg_prev_5, 2) if avg_prev_5 > 0 else quote.volume_ratio
    else:
        vol_ratio_5d = round(quote.volume_ratio, 2)

    # 5-day and 20-day return
    ret_5d_pct = 0.0
    if len(closes) >= 6 and closes[-6] > 0:
        ret_5d_pct = round(((closes[-1] - closes[-6]) / closes[-6]) * 100.0, 2)
    ret_20d_pct = 0.0
    if len(closes) >= 21 and closes[-21] > 0:
        ret_20d_pct = round(((closes[-1] - closes[-21]) / closes[-21]) * 100.0, 2)

    rps_vs_tech_pct = round(quote.pct_chg - tech_benchmark_pct, 2)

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
        is_new_high_20d=is_new_high_20d,
        is_new_high_60d=is_new_high_60d,
        zt_count_20d=zt_count_20d,
        intraday_points=sampled_points,
    )
