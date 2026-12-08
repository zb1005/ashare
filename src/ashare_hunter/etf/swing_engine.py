from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import math
from typing import Any

from ashare_hunter.etf.models import (
    EtfCandidate,
    EtfPeerBrief,
    EtfQuote,
    EtfScanReport,
    EtfScoreBreakdown,
    EtfSectorConfig,
    EtfSectorDef,
    EtfSwingMetrics,
    EtfSwingPlan,
)
from ashare_hunter.etf.provider import EtfDataProvider
from ashare_hunter.models import DailyBar, MinuteBar
from ashare_hunter.storage.cache_db import HunterDatabase

CHINA_TZ = timezone(timedelta(hours=8))

GLOBAL_EXCLUDED_ETF_WORDS = (
    "债",
    "货币",
    "日利",
    "添益",
    "短融",
    "现金",
    "理财",
    "同业存单",
    "政金",
    "国债",
    "城投",
    "信用",
    "豆粕",
    "能源化工",
)


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, val))


def _sma(values: list[float], period: int) -> float:
    if not values:
        return 0.0
    window = values[-period:] if len(values) >= period else values
    return sum(window) / len(window)


def _ema_series(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def _compute_rsi(closes: list[float], period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 1)


def _compute_atr_pct(bars: list[DailyBar], price: float, period: int = 14) -> float:
    if len(bars) < 2 or price <= 0:
        return 1.5
    trs: list[float] = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i].high, bars[i].low, bars[i - 1].close
        tr = max(h - l, abs(h - pc), abs(l - pc))
        trs.append(tr)
    window = trs[-period:] if len(trs) >= period else trs
    atr = sum(window) / len(window)
    return round((atr / price) * 100.0, 2)


def _matches_sector(quote: EtfQuote, sector: EtfSectorDef) -> bool:
    name = quote.name
    if any(w in name for w in GLOBAL_EXCLUDED_ETF_WORDS):
        return False
    if quote.code in sector.seed_codes:
        return True
    if any(ex in name for ex in sector.exclude_keywords):
        return False
    return any(kw in name for kw in sector.include_keywords)


def resolve_largest_etf_per_sector(
    quotes: dict[str, EtfQuote],
    config: EtfSectorConfig,
) -> list[tuple[EtfSectorDef, EtfQuote, list[EtfPeerBrief], int]]:
    """For every configured sector/theme, compare all matched ETFs and pick ONLY the #1 largest scale."""
    selected: list[tuple[EtfSectorDef, EtfQuote, list[EtfPeerBrief], int]] = []
    used_codes: set[str] = set()

    for sector in config.sectors:
        peers = [
            q for q in quotes.values()
            if _matches_sector(q, sector)
            and q.price > 0
            and (q.scale_yi >= config.etf.min_scale_yi or q.code in sector.seed_codes)
            and (q.amount_yi >= config.etf.min_daily_amount_yi or q.code in sector.seed_codes)
        ]
        # Sort strictly by live circulating scale (亿元) descending, tie-break by daily amount
        peers.sort(key=lambda q: (q.scale_yi, q.amount_yi), reverse=True)
        # Prefer an unused code so two adjacent sectors never duplicate the same ETF
        chosen: EtfQuote | None = None
        for p in peers:
            if p.code not in used_codes:
                chosen = p
                break
        if chosen is None and peers:
            chosen = peers[0]
        if chosen is None:
            continue

        used_codes.add(chosen.code)
        top_peers = [
            EtfPeerBrief(code=p.code, name=p.name, scale_yi=p.scale_yi, amount_yi=round(p.amount_yi, 2))
            for p in peers[:3]
        ]
        selected.append((sector, chosen, top_peers, len(peers)))

    return selected


def compute_etf_swing_metrics(
    quote: EtfQuote,
    daily_bars: list[DailyBar],
    minute_bars: list[MinuteBar],
    hs300_ret_20d: float = 0.0,
) -> EtfSwingMetrics:
    """Compute trend, momentum, oscillator, Bollinger, ATR, 60D box, and volume profile for an ETF."""
    bars = list(daily_bars)
    # Sync latest quote into the final daily bar if needed
    today_date = (
        f"{quote.timestamp[0:4]}-{quote.timestamp[4:6]}-{quote.timestamp[6:8]}"
        if len(quote.timestamp) >= 8 and quote.timestamp[:8].isdigit()
        else ""
    )
    if bars:
        if today_date and bars[-1].date == today_date:
            bars[-1] = DailyBar(
                date=bars[-1].date,
                open=quote.open_price or bars[-1].open,
                close=quote.price,
                high=max(quote.high, bars[-1].high),
                low=min(quote.low, bars[-1].low) if quote.low > 0 else bars[-1].low,
                volume_hands=quote.volume_hands or bars[-1].volume_hands,
            )
        elif today_date and bars[-1].date < today_date and quote.price > 0:
            bars.append(
                DailyBar(
                    date=today_date,
                    open=quote.open_price or quote.price,
                    close=quote.price,
                    high=quote.high or quote.price,
                    low=quote.low or quote.price,
                    volume_hands=quote.volume_hands,
                )
            )
    else:
        bars = [
            DailyBar(
                date=today_date or "2026-12-07",
                open=quote.open_price or quote.price,
                close=quote.price,
                high=quote.high or quote.price,
                low=quote.low or quote.price,
                volume_hands=quote.volume_hands,
            )
        ]

    closes = [b.close for b in bars if b.close > 0]
    vols = [b.volume_hands for b in bars]
    price = quote.price if quote.price > 0 else closes[-1]

    ma5 = round(_sma(closes, 5), 3)
    ma10 = round(_sma(closes, 10), 3)
    ma20 = round(_sma(closes, 20), 3)
    ma60 = round(_sma(closes, 60), 3)

    bias_ma20 = round(((price - ma20) / ma20) * 100.0, 2) if ma20 > 0 else 0.0
    bias_ma60 = round(((price - ma60) / ma60) * 100.0, 2) if ma60 > 0 else 0.0

    # MA20 slope over past 5 trading days
    ma20_prev5 = _sma(closes[:-5], 20) if len(closes) >= 25 else ma20
    ma20_slope = round(((ma20 - ma20_prev5) / ma20_prev5) * 100.0, 2) if ma20_prev5 > 0 else 0.0

    # Returns (5d / 20d / 60d)
    def _ret(n: int) -> float:
        if len(closes) > n and closes[-(n + 1)] > 0:
            return round(((closes[-1] - closes[-(n + 1)]) / closes[-(n + 1)]) * 100.0, 2)
        return 0.0

    ret_5d = _ret(5)
    ret_20d = _ret(20)
    ret_60d = _ret(60)
    rs_vs_hs300_20d = round(ret_20d - hs300_ret_20d, 2)

    # RSI(14)
    rsi14 = _compute_rsi(closes, 14)

    # MACD(12, 26, 9)
    ema12 = _ema_series(closes, 12)
    ema26 = _ema_series(closes, 26)
    dif_series = [a - b for a, b in zip(ema12, ema26)]
    dea_series = _ema_series(dif_series, 9)
    dif = round(dif_series[-1], 4) if dif_series else 0.0
    dea = round(dea_series[-1], 4) if dea_series else 0.0
    hist = round((dif - dea) * 2.0, 4)
    prev_hist = ((dif_series[-2] - dea_series[-2]) * 2.0) if len(dif_series) >= 2 else hist

    if dif > dea and hist > prev_hist:
        macd_signal = "红柱放大" if prev_hist > 0 else "金叉走强"
    elif dif > dea:
        macd_signal = "多头钝化"
    elif hist > prev_hist:
        macd_signal = "绿柱缩短"
    else:
        macd_signal = "死叉偏弱"

    # Bollinger Bands (20, 2)
    w20 = closes[-20:] if len(closes) >= 20 else closes
    boll_mid = sum(w20) / len(w20)
    variance = sum((x - boll_mid) ** 2 for x in w20) / max(len(w20), 1)
    std20 = math.sqrt(variance)
    boll_upper = round(boll_mid + 2.0 * std20, 3)
    boll_lower = round(max(boll_mid - 2.0 * std20, 0.01), 3)
    boll_mid = round(boll_mid, 3)
    boll_span = max(boll_upper - boll_lower, 0.001)
    boll_pos = round(_clamp(((price - boll_lower) / boll_span) * 100.0, -10.0, 110.0), 1)

    # 60-day box position
    box60 = bars[-60:] if len(bars) >= 60 else bars
    high_60d = round(max(b.high for b in box60), 3)
    low_60d = round(min(b.low for b in box60), 3)
    box_span = max(high_60d - low_60d, 0.001)
    pos_60d = round(_clamp(((price - low_60d) / box_span) * 100.0, 0.0, 100.0), 1)

    # ATR(14)%
    atr14_pct = _compute_atr_pct(bars, price, 14)

    # Intraday VWAP & Up-volume share
    vwap = price
    up_vol = 0.0
    down_vol = 0.0
    intraday_points: list[dict[str, float | str]] = []
    if minute_bars:
        step = max(1, len(minute_bars) // 48)
        for idx, mb in enumerate(minute_bars):
            cur_vwap = (
                mb.cum_amount / (mb.cum_volume_hands * 100.0)
                if mb.cum_volume_hands > 0 and mb.cum_amount > 0
                else mb.price
            )
            vwap = cur_vwap
            if idx > 0:
                dv = max(0.0, mb.cum_volume_hands - minute_bars[idx - 1].cum_volume_hands)
                if dv > 0:
                    if mb.price > minute_bars[idx - 1].price:
                        up_vol += dv
                    elif mb.price < minute_bars[idx - 1].price:
                        down_vol += dv
                    elif mb.price >= cur_vwap * 0.999:
                        up_vol += dv * 0.65
                        down_vol += dv * 0.35
                    else:
                        up_vol += dv * 0.35
                        down_vol += dv * 0.65
            if idx % step == 0 or idx == len(minute_bars) - 1:
                intraday_points.append(
                    {
                        "t": f"{mb.time[:2]}:{mb.time[2:4]}" if len(mb.time) == 4 else mb.time,
                        "p": round(mb.price, 3),
                        "v": round(cur_vwap, 3),
                    }
                )
    vwap = round(vwap, 3)
    vwap_diff = round(((price - vwap) / vwap) * 100.0, 2) if vwap > 0 else 0.0
    up_vol_ratio = (
        round((up_vol / (up_vol + down_vol)) * 100.0, 1)
        if (up_vol + down_vol) > 0
        else (60.0 if quote.pct_chg > 0.3 else (40.0 if quote.pct_chg < -0.3 else 50.0))
    )

    # Volume ratios (vs prev 1d, 5d, 20d)
    cur_vol = quote.volume_hands if quote.volume_hands > 0 else (vols[-1] if vols else 0.0)
    prev_vols = vols[:-1] if len(vols) >= 2 else vols
    prev1_v = prev_vols[-1] if prev_vols else 0.0
    avg5_v = (sum(prev_vols[-5:]) / len(prev_vols[-5:])) if prev_vols else 0.0
    avg20_v = (sum(prev_vols[-20:]) / len(prev_vols[-20:])) if prev_vols else 0.0

    vol_ratio_1d = round(cur_vol / prev1_v, 2) if prev1_v > 0 and cur_vol > 0 else quote.volume_ratio
    vol_ratio_5d = round(cur_vol / avg5_v, 2) if avg5_v > 0 and cur_vol > 0 else quote.volume_ratio
    vol_ratio_20d = round(cur_vol / avg20_v, 2) if avg20_v > 0 and cur_vol > 0 else quote.volume_ratio

    # Volume grade for ETF swing
    if vol_ratio_5d >= 1.85 and quote.pct_chg <= -1.2:
        volume_grade = "放量破位"
    elif vol_ratio_5d >= 1.85 and (quote.pct_chg < 0.8 or pos_60d >= 88.0):
        volume_grade = "放量滞涨"
    elif vol_ratio_5d >= 1.25 and up_vol_ratio >= 50.0 and quote.pct_chg > 0:
        volume_grade = "健康放量"
    elif vol_ratio_5d >= 1.15:
        volume_grade = "温和放量"
    elif vol_ratio_5d <= 0.78:
        volume_grade = "健康缩量"
    else:
        volume_grade = "平量承接"

    # Trend state label
    if price >= ma20 and ma20_slope > 0.2 and (rsi14 >= 72.0 or bias_ma20 >= 7.5):
        trend_state = "高位钝化"
    elif price >= ma20 * 0.99 and ma20 >= ma60 * 0.985 and ma20_slope >= -0.1:
        trend_state = "多头上升"
    elif price < ma20 * 0.985 and ma20_slope < -0.35 and rsi14 < 42.0:
        trend_state = "空头下行"
    elif pos_60d <= 32.0 and macd_signal in ("绿柱缩短", "金叉走强"):
        trend_state = "震荡筑底"
    else:
        trend_state = "震荡整理"

    # Build compact 60-day chart series (close + rolling MA20 + Boll upper/lower)
    daily_series: list[dict[str, float | str]] = []
    start_idx = max(0, len(bars) - 60)
    for i in range(start_idx, len(bars)):
        sub = closes[max(0, i - 19) : i + 1]
        m = sum(sub) / len(sub)
        sd = math.sqrt(sum((x - m) ** 2 for x in sub) / max(len(sub), 1))
        daily_series.append(
            {
                "d": bars[i].date[5:],  # MM-DD
                "c": round(bars[i].close, 3),
                "m20": round(m, 3),
                "up": round(m + 2.0 * sd, 3),
                "lo": round(max(m - 2.0 * sd, 0.01), 3),
            }
        )

    return EtfSwingMetrics(
        ma5=ma5,
        ma10=ma10,
        ma20=ma20,
        ma60=ma60,
        bias_ma20_pct=bias_ma20,
        bias_ma60_pct=bias_ma60,
        ma20_slope_pct=ma20_slope,
        trend_state=trend_state,
        ret_5d_pct=ret_5d,
        ret_20d_pct=ret_20d,
        ret_60d_pct=ret_60d,
        rs_vs_hs300_20d=rs_vs_hs300_20d,
        rsi14=rsi14,
        macd_dif=dif,
        macd_dea=dea,
        macd_hist=hist,
        macd_signal=macd_signal,
        boll_upper=boll_upper,
        boll_mid=boll_mid,
        boll_lower=boll_lower,
        boll_pos_pct=boll_pos,
        pos_60d_pct=pos_60d,
        high_60d=high_60d,
        low_60d=low_60d,
        atr14_pct=atr14_pct,
        vwap=vwap,
        vwap_diff_pct=vwap_diff,
        vol_ratio_prev1d=vol_ratio_1d,
        vol_ratio_5d=vol_ratio_5d,
        vol_ratio_20d=vol_ratio_20d,
        up_vol_ratio_pct=up_vol_ratio,
        volume_grade=volume_grade,
        daily_series=daily_series,
        intraday_points=intraday_points,
    )


def evaluate_etf_swing_plan(
    quote: EtfQuote,
    m: EtfSwingMetrics,
) -> tuple[EtfSwingPlan, EtfScoreBreakdown, list[str], list[str]]:
    """Generate dual-mode (Right-Side Trend + Left-Side Oversold) ETF swing plan, prices, and score."""
    p = quote.price
    atr_abs = max(p * (m.atr14_pct / 100.0), p * 0.01)
    reasons: list[str] = []
    risks: list[str] = []

    # ------------------------------------------------------------------
    # 1. Sub-scores (0-100): Right-Side Trend, Left-Side Value/Position, Volume
    # ------------------------------------------------------------------
    # Trend & Momentum Score (右侧趋势分)
    trend_base = 42.0
    if p >= m.ma20:
        trend_base += 16.0
    if m.ma5 >= m.ma10 >= m.ma20 * 0.995:
        trend_base += 14.0
        reasons.append("均线多头排列（MA5 ≥ MA10 ≥ MA20）")
    if m.ma20_slope_pct > 0.2:
        trend_base += min(m.ma20_slope_pct * 4.0, 14.0)
    elif m.ma20_slope_pct < -0.5:
        trend_base -= min(abs(m.ma20_slope_pct) * 4.5, 22.0)

    if m.macd_signal in ("金叉走强", "红柱放大"):
        trend_base += 10.0
        reasons.append(f"MACD {m.macd_signal}")
    elif m.macd_signal == "绿柱缩短":
        trend_base += 4.0
    elif m.macd_signal == "死叉偏弱":
        trend_base -= 8.0

    trend_base += _clamp(m.rs_vs_hs300_20d * 1.4, -12.0, 16.0)
    if m.rs_vs_hs300_20d >= 3.0:
        reasons.append(f"近20日跑赢沪深300 +{m.rs_vs_hs300_20d:.1f}%")
    trend_score = round(_clamp(trend_base), 1)

    # Value & Position Score (左侧位置/赔率分)
    # Sweet spot for buying: low 60d percentile OR healthy pullback near MA20; overbought penalized
    pos_score = 50.0
    if m.pos_60d_pct <= 25.0:
        pos_score += 28.0
        reasons.append(f"处于近60日箱体低位区间（分位 {m.pos_60d_pct:.0f}%）")
    elif m.pos_60d_pct <= 45.0:
        pos_score += 18.0
    elif m.pos_60d_pct <= 70.0:
        pos_score += 8.0
    elif m.pos_60d_pct >= 88.0:
        pos_score -= 22.0
        risks.append(f"处于近60日高位（{m.pos_60d_pct:.0f}%），谨防波段回撤")

    if m.rsi14 <= 35.0:
        pos_score += 22.0
        reasons.append(f"RSI(14)={m.rsi14:.1f} 进入超卖区，具备左侧修复赔率")
    elif 42.0 <= m.rsi14 <= 64.0:
        pos_score += 14.0
    elif m.rsi14 >= 74.0:
        pos_score -= 24.0
        risks.append(f"RSI(14)={m.rsi14:.1f} 短线过热，不宜追高")

    if -2.0 <= m.bias_ma20_pct <= 3.5:
        pos_score += 10.0
    elif m.bias_ma20_pct >= 7.5:
        pos_score -= 16.0
        risks.append(f"偏离20日均线 +{m.bias_ma20_pct:.1f}%，乖离偏大")
    value_pos_score = round(_clamp(pos_score), 1)

    # Volume & Liquidity Score (量价与流动性分)
    vol_score = 56.0
    if quote.amount_yi >= 10.0:
        vol_score += 14.0
    elif quote.amount_yi >= 3.0:
        vol_score += 8.0
    if m.volume_grade == "健康放量":
        vol_score += 18.0
        reasons.append(f"量能健康放大（5日均量 {m.vol_ratio_5d:.2f}x，进攻量 {m.up_vol_ratio_pct:.0f}%）")
    elif m.volume_grade == "健康缩量":
        vol_score += 10.0
        reasons.append(f"温和缩量整理（5日均量 {m.vol_ratio_5d:.2f}x），抛压较轻")
    elif m.volume_grade == "温和放量":
        vol_score += 10.0
    elif m.volume_grade == "放量滞涨":
        vol_score -= 16.0
        risks.append("高位放量滞涨，警惕阶段性派发")
    elif m.volume_grade == "放量破位":
        vol_score -= 22.0
        risks.append("放量下跌破位，严禁盲目接飞刀")
    volume_score = round(_clamp(vol_score), 1)

    # ------------------------------------------------------------------
    # 2. Dual-Mode Swing Signal Classification (右侧趋势 + 左侧低吸)
    # ------------------------------------------------------------------
    signal_side = "持有观望"
    signal_label = "震荡观察"
    actionable = False

    is_overheated = (
        (m.pos_60d_pct >= 88.0 and (m.rsi14 >= 72.0 or m.bias_ma20_pct >= 7.5))
        or (m.rsi14 >= 76.0)
        or (m.boll_pos_pct >= 98.0 and m.volume_grade == "放量滞涨")
    )
    is_right_pullback = (
        not is_overheated
        and m.ma20_slope_pct >= -0.25
        and p >= m.ma20 * 0.985
        and -1.8 <= m.bias_ma20_pct <= 4.2
        and m.rsi14 <= 66.0
        and m.volume_grade != "放量破位"
        and (m.ma10 >= m.ma20 * 0.99 or m.ret_20d_pct >= 1.5)
    )
    is_right_breakout = (
        not is_overheated
        and p > m.ma20
        and m.ma20_slope_pct >= -0.2
        and m.macd_signal in ("金叉走强", "红柱放大")
        and m.ret_5d_pct >= 1.2
        and m.bias_ma20_pct <= 7.2
        and m.rsi14 <= 72.0
        and m.vol_ratio_5d >= 1.05
    )
    is_falling_knife = (
        m.ret_20d_pct <= -12.0
        and m.ma20_slope_pct <= -1.8
        and m.macd_signal == "死叉偏弱"
        and p < m.ma5 * 0.992
    )
    if is_falling_knife:
        risks.append(f"近20日深度阴跌 ({m.ret_20d_pct:.1f}%) 且 MACD 死叉未站回 MA5，严防基本面/趋势破位接飞刀")

    is_left_oversold = (
        not is_falling_knife
        and (m.rsi14 <= 38.0 or m.boll_pos_pct <= 16.0 or (m.pos_60d_pct <= 22.0 and m.bias_ma20_pct <= -3.0))
        and m.volume_grade != "放量破位"
        and quote.pct_chg >= -1.8
        and (quote.pct_chg >= -0.6 or m.vol_ratio_prev1d <= 0.90 or m.macd_signal == "绿柱缩短")
    )
    is_box_bottom = (
        not is_falling_knife
        and m.pos_60d_pct <= 36.0
        and m.rsi14 <= 46.0
        and m.volume_grade != "放量破位"
        and quote.pct_chg >= -1.6
        and (quote.pct_chg >= -0.8 or m.vol_ratio_5d <= 0.85)
    )
    is_weak_downtrend = (
        is_falling_knife
        or (
            p < m.ma20 * 0.985
            and m.ma20_slope_pct < -0.3
            and (quote.pct_chg < -0.8 or m.volume_grade == "放量破位")
        )
    )

    if is_overheated:
        signal_side = "逢高止盈"
        signal_label = "高位分批止盈"
        actionable = False
    elif is_right_breakout and m.bias_ma20_pct >= 2.0:
        signal_side = "右侧买点"
        signal_label = "右侧突破启动"
        actionable = True
    elif is_right_pullback:
        signal_side = "右侧买点"
        signal_label = "右侧趋势低吸"
        actionable = True
    elif is_right_breakout:
        signal_side = "右侧买点"
        signal_label = "右侧突破启动"
        actionable = True
    elif is_left_oversold:
        signal_side = "左侧低吸"
        signal_label = "左侧超跌低吸"
        actionable = True
    elif is_box_bottom:
        signal_side = "左侧低吸"
        signal_label = "箱体下沿低吸"
        actionable = True
    elif is_falling_knife:
        signal_side = "弱势回避"
        signal_label = "超跌阴跌(防接飞刀)"
        actionable = False
    elif p >= m.ma20 and m.ma20_slope_pct > 0.1:
        signal_side = "持有观望"
        signal_label = "趋势持有勿追高"
        actionable = False
    elif is_weak_downtrend:
        signal_side = "弱势回避"
        signal_label = "弱势空仓回避"
        actionable = False
    else:
        signal_side = "持有观望"
        signal_label = "震荡观察"
        actionable = False

    # ------------------------------------------------------------------
    # 3. Precise 3-Decimal Swing Price Plan (买点区间 / 加仓位 / 止盈 / 止损 / 盈亏比)
    # ------------------------------------------------------------------
    if signal_side == "右侧买点":
        anchor = m.ma10 if (m.ma10 > 0 and abs(p - m.ma10) / p <= 0.03) else m.ma20
        buy_lo = round(min(p, anchor) * 0.992, 3)
        buy_hi = round(max(p, anchor) * 1.006, 3)
        add_sup = round(min(m.ma20, buy_lo * 0.975), 3)
        stop_loss = round(min(buy_lo * 0.965, max(add_sup - 1.0 * atr_abs, buy_lo * 0.92)), 3)
        tp1_raw = max(m.boll_upper, min(m.high_60d, p * 1.12), p + 2.2 * atr_abs)
        tp1 = round(min(tp1_raw, p * 1.15), 3)
        tp2 = round(min(max(tp1 * 1.045, p + 3.8 * atr_abs), p * 1.24), 3)
        pos_hint = "右侧波段：单板块 12%–20%，先建底仓 60%，回踩 MA20 不破补齐"
        action_plan = (
            f"处于{m.trend_state}结构（MA20={m.ma20:.3f}，斜率 {m.ma20_slope_pct:+.2f}%）。"
            f"建议在 {buy_lo:.3f}–{buy_hi:.3f} 区间分批介入；若回踩 {add_sup:.3f} 缩量企稳可补仓；"
            f"第一止盈看 {tp1:.3f}（减半锁利），有效跌破 {stop_loss:.3f}（破20日线且3日不收回）止损。"
        )
        vol_guide = (
            f"当日成交 {quote.amount_yi:.1f} 亿（5日均量 {m.vol_ratio_5d:.2f}x，{m.volume_grade}）。"
            f"右侧介入要求：回踩均线时成交额缩至 {round(quote.amount_yi * 0.75, 1):.1f} 亿以内；"
            f"再次上攻突破前高时需放量至 {round(quote.amount_yi * 1.25, 1):.1f} 亿以上且收盘站稳均价线。"
        )
    elif signal_side == "左侧低吸":
        buy_lo = round(min(p, m.boll_lower) * 0.988, 3)
        buy_hi = round(p * 1.005, 3)
        add_sup = round(min(m.low_60d, buy_lo - 1.2 * atr_abs), 3)
        stop_loss = round(min(buy_lo * 0.955, max(add_sup - 1.1 * atr_abs, buy_lo * 0.90)), 3)
        tp1_raw = max(m.ma20, p + 2.0 * atr_abs)
        tp1 = round(min(tp1_raw, p * 1.14), 3)
        tp2 = round(min(max(m.boll_upper, tp1 * 1.05), p * 1.22), 3)
        pos_hint = "左侧低吸：单板块 10%–15%，严禁一次梭哈！按 3:3:4 分批拉大间距建仓"
        action_plan = (
            f"处于低位修复区（60日分位 {m.pos_60d_pct:.0f}%，RSI={m.rsi14:.1f}）。"
            f"建议在 {buy_lo:.3f}–{buy_hi:.3f} 轻仓试探第一批；若二次探底 {add_sup:.3f} 附近缩量止跌再加第二批；"
            f"反弹至 20日线 {tp1:.3f} 先止盈一半，看高一线至 {tp2:.3f}；放量跌破 {stop_loss:.3f} 止损。"
        )
        vol_guide = (
            f"当日成交 {quote.amount_yi:.1f} 亿（5日均量 {m.vol_ratio_5d:.2f}x，{m.volume_grade}）。"
            f"左侧低吸最看重「缩量止跌」：下跌/横盘时成交额维持在 {round(quote.amount_yi * 0.85, 1):.1f} 亿以下最安全；"
            f"一旦底部出现放量阳线（≥ {round(quote.amount_yi * 1.35, 1):.1f} 亿），即确认左侧转右侧启动。"
        )
    elif signal_side == "逢高止盈":
        buy_lo = round(min(m.ma20, p * 0.95) * 0.995, 3)
        buy_hi = round(min(m.ma10, p * 0.98) * 1.005, 3)
        if buy_hi < buy_lo:
            buy_hi = round(buy_lo * 1.015, 3)
        add_sup = round(min(m.ma20, buy_lo), 3)
        stop_loss = round(max(m.ma10 * 0.985, p - 1.5 * atr_abs), 3)
        tp1 = round(p * 1.02, 3)
        tp2 = round(p * 1.05, 3)
        pos_hint = "已有持仓：逢冲高分批减仓 30%–50%，余仓以 MA5/MA10 做移动止盈；空仓严禁追高"
        action_plan = (
            f"短期涨幅已大（60日分位 {m.pos_60d_pct:.0f}%，RSI={m.rsi14:.1f}，偏离MA20 {m.bias_ma20_pct:+.1f}%）。"
            f"持有者趁脉冲分批落袋为安，跌破移动止盈线 {stop_loss:.3f} 清仓；空仓耐心等回踩 {buy_lo:.3f}–{buy_hi:.3f} 再考虑。"
        )
        vol_guide = (
            f"当日成交 {quote.amount_yi:.1f} 亿（5日均量 {m.vol_ratio_5d:.2f}x）。"
            f"高位最怕「放巨量收长上影/阴线」：若次日成交超 {round(quote.amount_yi * 1.4, 1):.1f} 亿却滞涨回落，果断止盈兑现。"
        )
    else:
        buy_lo = round(min(m.ma20, m.boll_lower * 1.01), 3)
        buy_hi = round(max(buy_lo * 1.015, m.ma20 * 1.005), 3)
        add_sup = round(min(m.ma60, m.low_60d, buy_lo * 0.97), 3)
        stop_loss = round(min(buy_lo * 0.96, max(add_sup * 0.97, buy_lo * 0.91)), 3)
        tp1_raw = max(m.boll_upper, min(m.high_60d, buy_hi * 1.12), buy_hi * 1.06)
        tp1 = round(min(tp1_raw, buy_hi * 1.14), 3)
        tp2 = round(min(tp1 * 1.05, buy_hi * 1.22), 3)
        pos_hint = "空仓观望或轻仓底仓等待方向明朗，不急于重仓出手"
        action_plan = (
            f"当前处于「{signal_label}」（MA20={m.ma20:.3f}，60日分位 {m.pos_60d_pct:.0f}%）。"
            f"右侧需等放量重新站稳 {m.ma20:.3f} 上方；左侧需等缩量回踩 {add_sup:.3f} 附近企稳后再动手。"
        )
        vol_guide = (
            f"当日成交 {quote.amount_yi:.1f} 亿（5日均量 {m.vol_ratio_5d:.2f}x，{m.volume_grade}）。"
            f"暂不介入，等待放量突破 MA20（≥ {round(quote.amount_yi * 1.3, 1):.1f} 亿）或缩量回踩支撑企稳信号。"
        )

    # Risk/reward ratio estimate (anchored to entry midpoint vs stop_loss)
    if signal_side == "逢高止盈":
        entry_mid = max(p, 0.001)
    else:
        entry_mid = max((buy_lo + buy_hi) / 2.0, 0.001)
    reward = max(tp1 - entry_mid, 0.0)
    risk = max(entry_mid - stop_loss, entry_mid * 0.025)
    rr_ratio = round(min(reward / risk, 5.5), 2)

    # Composite swing score (tailored so actionable Right-Side & Left-Side opportunities surface at top)
    if signal_side == "右侧买点":
        composite = round(_clamp(trend_score * 0.48 + value_pos_score * 0.27 + volume_score * 0.25 + 6.0), 1)
    elif signal_side == "左侧低吸":
        composite = round(_clamp(value_pos_score * 0.50 + volume_score * 0.28 + trend_score * 0.22 + 5.0), 1)
    elif signal_side == "逢高止盈":
        composite = round(_clamp(trend_score * 0.35 + value_pos_score * 0.40 + volume_score * 0.25 - 10.0), 1)
    elif signal_side == "弱势回避":
        composite = round(_clamp(trend_score * 0.40 + value_pos_score * 0.30 + volume_score * 0.30 - 15.0), 1)
    else:
        composite = round(_clamp(trend_score * 0.40 + value_pos_score * 0.35 + volume_score * 0.25), 1)

    plan = EtfSwingPlan(
        signal_side=signal_side,
        signal_label=signal_label,
        actionable=actionable,
        buy_zone_low=buy_lo,
        buy_zone_high=buy_hi,
        add_support_price=add_sup,
        take_profit_1=tp1,
        take_profit_2=tp2,
        stop_loss_price=stop_loss,
        risk_reward_ratio=rr_ratio,
        position_hint=pos_hint,
        action_plan=action_plan,
        volume_guide=vol_guide,
    )
    score = EtfScoreBreakdown(
        trend_score=trend_score,
        value_pos_score=value_pos_score,
        volume_score=volume_score,
        swing_score=composite,
    )
    return plan, score, list(dict.fromkeys(reasons))[:5], list(dict.fromkeys(risks))[:4]


class EtfSwingScanner:
    """Orchestrates dynamic #1-scale ETF resolution and dual-mode right/left swing analysis."""

    def __init__(
        self,
        etf_config: EtfSectorConfig,
        provider: EtfDataProvider,
        db: HunterDatabase | None = None,
    ) -> None:
        self.config = etf_config
        self.provider = provider
        self.db = db

    def _infer_sector_info(self, q: EtfQuote, custom_label: str = "") -> tuple[str, str, str]:
        for sec in self.config.sectors:
            if _matches_sector(q, sec):
                return sec.id, custom_label or sec.name, sec.category
        return f"custom_{q.code}", custom_label or "自选ETF", "我的自选"

    def analyze_watchlist(
        self,
        watchlist_items: list[Any],
        *,
        hs300_ret_20d: float | None = None,
    ) -> list[EtfCandidate]:
        """Fast real-time swing analysis for user's custom ETF watchlist."""
        if not watchlist_items:
            return []
        label_map = {x.code: getattr(x, "custom_label", "") for x in watchlist_items}
        codes = list(dict.fromkeys(x.code for x in watchlist_items if x.code))
        quotes, _ = self.provider.fetch_quotes_for_codes(codes)
        valid_codes = [c for c in codes if c in quotes]
        if not valid_codes:
            return []

        fetch_daily_codes = list(dict.fromkeys(valid_codes + ([] if hs300_ret_20d is not None else ["510300"])))
        with ThreadPoolExecutor(max_workers=3) as ex:
            fut_daily = ex.submit(self.provider.fetch_daily_bars, fetch_daily_codes, self.config.etf.kline_days)
            fut_min = ex.submit(self.provider.fetch_minute_bars, valid_codes)
            fut_meta = ex.submit(self.provider.fetch_etf_meta, valid_codes, self.config.etf.meta_cache_ttl_days)
            daily_map = fut_daily.result()
            minute_map = fut_min.result()
            meta_map = fut_meta.result()

        if hs300_ret_20d is None:
            hs_bars = daily_map.get("510300", [])
            hs300_ret_20d = (
                round(((hs_bars[-1].close - hs_bars[-21].close) / hs_bars[-21].close) * 100.0, 2)
                if len(hs_bars) > 20 and hs_bars[-21].close > 0
                else 0.0
            )

        out: list[EtfCandidate] = []
        for c in valid_codes:
            q = quotes[c]
            meta = meta_map.get(c)
            metrics = compute_etf_swing_metrics(
                quote=q,
                daily_bars=daily_map.get(c, []),
                minute_bars=minute_map.get(c, []),
                hs300_ret_20d=hs300_ret_20d,
            )
            plan, score, reasons, risks = evaluate_etf_swing_plan(q, metrics)
            sec_id, sec_name, cat = self._infer_sector_info(q, label_map.get(c, ""))
            out.append(
                EtfCandidate(
                    sector_id=sec_id,
                    sector_name=sec_name,
                    category=cat,
                    code=q.code,
                    name=q.name,
                    tracking_index=meta.tracking_index if meta else "",
                    scale_yi=q.scale_yi,
                    report_scale_yi=meta.report_scale_yi if meta else 0.0,
                    peer_count=1,
                    top_peers=[EtfPeerBrief(code=q.code, name=q.name, scale_yi=q.scale_yi, amount_yi=round(q.amount_yi, 2))],
                    is_watchlist=True,
                    is_custom_only=True,
                    price=q.price,
                    pct_chg=q.pct_chg,
                    amount_yi=round(q.amount_yi, 2),
                    turnover_pct=q.turnover_pct,
                    metrics=metrics,
                    plan=plan,
                    score=score,
                    reasons=reasons,
                    risk_flags=risks,
                )
            )
        out.sort(key=lambda x: x.score.swing_score, reverse=True)
        return out

    def run_scan(
        self,
        *,
        categories: list[str] | None = None,
        save_to_db: bool = True,
    ) -> EtfScanReport:
        quotes, trade_date, warnings = self.provider.fetch_universe_quotes(self.config)
        resolved = resolve_largest_etf_per_sector(quotes, self.config)

        if categories:
            cat_set = set(categories)
            resolved = [item for item in resolved if item[0].category in cat_set]

        # Include user's custom ETF watchlist from SQLite
        saved_watchlist = self.db.list_etf_watchlist() if self.db is not None else []
        watchlist_code_set = {w.code for w in saved_watchlist}
        watchlist_label_map = {w.code: w.custom_label for w in saved_watchlist}

        target_codes = [q.code for _, q, _, _ in resolved]
        extra_watch_codes = [w.code for w in saved_watchlist if w.code not in target_codes]
        if extra_watch_codes:
            missing_q_codes = [c for c in extra_watch_codes if c not in quotes]
            if missing_q_codes:
                extra_quotes, _ = self.provider.fetch_quotes_for_codes(missing_q_codes)
                quotes.update(extra_quotes)
            extra_watch_codes = [c for c in extra_watch_codes if c in quotes]

        all_target_codes = list(dict.fromkeys(target_codes + extra_watch_codes))
        # Ensure HS300 benchmark is fetched for 20-day relative strength calculation
        hs300_code = next((q.code for sec, q, _, _ in resolved if sec.id == "hs300"), "510300")
        fetch_codes = list(dict.fromkeys(all_target_codes + [hs300_code]))

        with ThreadPoolExecutor(max_workers=3) as ex:
            fut_daily = ex.submit(self.provider.fetch_daily_bars, fetch_codes, self.config.etf.kline_days)
            fut_min = ex.submit(self.provider.fetch_minute_bars, all_target_codes)
            fut_meta = ex.submit(self.provider.fetch_etf_meta, all_target_codes, self.config.etf.meta_cache_ttl_days)
            daily_map = fut_daily.result()
            minute_map = fut_min.result()
            meta_map = fut_meta.result()

        # Compute HS300 20d benchmark return
        hs300_bars = daily_map.get(hs300_code, [])
        hs300_ret_20d = 0.0
        if len(hs300_bars) > 20 and hs300_bars[-21].close > 0:
            hs300_ret_20d = round(((hs300_bars[-1].close - hs300_bars[-21].close) / hs300_bars[-21].close) * 100.0, 2)

        candidates: list[EtfCandidate] = []
        for sector, q, top_peers, peer_count in resolved:
            meta = meta_map.get(q.code)
            metrics = compute_etf_swing_metrics(
                quote=q,
                daily_bars=daily_map.get(q.code, []),
                minute_bars=minute_map.get(q.code, []),
                hs300_ret_20d=hs300_ret_20d,
            )
            plan, score, reasons, risks = evaluate_etf_swing_plan(q, metrics)

            candidates.append(
                EtfCandidate(
                    sector_id=sector.id,
                    sector_name=sector.name,
                    category=sector.category,
                    code=q.code,
                    name=q.name,
                    tracking_index=meta.tracking_index if meta else "",
                    scale_yi=q.scale_yi,
                    report_scale_yi=meta.report_scale_yi if meta else 0.0,
                    peer_count=peer_count,
                    top_peers=top_peers,
                    is_watchlist=(q.code in watchlist_code_set),
                    is_custom_only=False,
                    price=q.price,
                    pct_chg=q.pct_chg,
                    amount_yi=round(q.amount_yi, 2),
                    turnover_pct=q.turnover_pct,
                    metrics=metrics,
                    plan=plan,
                    score=score,
                    reasons=reasons,
                    risk_flags=risks,
                )
            )

        # Build watchlist_etfs: starred sector leaders + extra custom-only ETFs
        watchlist_candidates: list[EtfCandidate] = [c for c in candidates if c.is_watchlist]
        for c_code in extra_watch_codes:
            q = quotes[c_code]
            meta = meta_map.get(c_code)
            metrics = compute_etf_swing_metrics(
                quote=q,
                daily_bars=daily_map.get(c_code, []),
                minute_bars=minute_map.get(c_code, []),
                hs300_ret_20d=hs300_ret_20d,
            )
            plan, score, reasons, risks = evaluate_etf_swing_plan(q, metrics)
            sec_id, sec_name, cat = self._infer_sector_info(q, watchlist_label_map.get(c_code, ""))
            watchlist_candidates.append(
                EtfCandidate(
                    sector_id=sec_id,
                    sector_name=sec_name,
                    category=cat,
                    code=q.code,
                    name=q.name,
                    tracking_index=meta.tracking_index if meta else "",
                    scale_yi=q.scale_yi,
                    report_scale_yi=meta.report_scale_yi if meta else 0.0,
                    peer_count=1,
                    top_peers=[EtfPeerBrief(code=q.code, name=q.name, scale_yi=q.scale_yi, amount_yi=round(q.amount_yi, 2))],
                    is_watchlist=True,
                    is_custom_only=True,
                    price=q.price,
                    pct_chg=q.pct_chg,
                    amount_yi=round(q.amount_yi, 2),
                    turnover_pct=q.turnover_pct,
                    metrics=metrics,
                    plan=plan,
                    score=score,
                    reasons=reasons,
                    risk_flags=risks,
                )
            )

        candidates.sort(key=lambda c: c.score.swing_score, reverse=True)
        watchlist_candidates.sort(key=lambda c: c.score.swing_score, reverse=True)
        right_picks = [c for c in candidates if c.plan.signal_side == "右侧买点"]
        left_picks = [c for c in candidates if c.plan.signal_side == "左侧低吸"]

        momentum_ranking = [
            {
                "sector_id": c.sector_id,
                "sector_name": c.sector_name,
                "category": c.category,
                "code": c.code,
                "name": c.name,
                "scale_yi": c.scale_yi,
                "ret_5d_pct": c.metrics.ret_5d_pct,
                "ret_20d_pct": c.metrics.ret_20d_pct,
                "pct_chg": c.pct_chg,
                "signal_label": c.plan.signal_label,
            }
            for c in sorted(candidates, key=lambda x: x.metrics.ret_20d_pct, reverse=True)[:10]
        ]

        oversold_ranking = [
            {
                "sector_id": c.sector_id,
                "sector_name": c.sector_name,
                "code": c.code,
                "name": c.name,
                "rsi14": c.metrics.rsi14,
                "pos_60d_pct": c.metrics.pos_60d_pct,
                "bias_ma20_pct": c.metrics.bias_ma20_pct,
                "signal_label": c.plan.signal_label,
            }
            for c in sorted(candidates, key=lambda x: (x.metrics.rsi14, x.metrics.pos_60d_pct))[:8]
        ]

        # Build concise executive summary notes
        notes: list[str] = []
        notes.append(
            f"全市场共覆盖 {len(candidates)} 个主流板块（每个板块均自动锁定实时规模第 1 的 ETF）："
            f"右侧买点 {len(right_picks)} 个 · 左侧低吸 {len(left_picks)} 个 · "
            f"高位止盈提示 {sum(1 for c in candidates if c.plan.signal_side == '逢高止盈')} 个 · "
            f"弱势回避 {sum(1 for c in candidates if c.plan.signal_side == '弱势回避')} 个。"
        )
        if watchlist_candidates:
            wl_act = sum(1 for c in watchlist_candidates if c.plan.actionable)
            notes.append(f"我的自选 ETF 共 {len(watchlist_candidates)} 只，其中 {wl_act} 只处于可操作买点区间。")
        if momentum_ranking:
            top3 = " / ".join(f"{x['sector_name']}(20日{x['ret_20d_pct']:+.1f}%)" for x in momentum_ranking[:3])
            notes.append(f"近20日最强轮动主线：{top3}")
        if right_picks:
            rp_txt = "、".join(f"{c.sector_name}({c.code} {c.plan.signal_label})" for c in right_picks[:3])
            notes.append(f"右侧趋势优选：{rp_txt}")
        if left_picks:
            lp_txt = "、".join(f"{c.sector_name}({c.code} RSI={c.metrics.rsi14:.0f})" for c in left_picks[:3])
            notes.append(f"左侧分批低吸关注：{lp_txt}")

        now_cn = datetime.now(CHINA_TZ)
        report_id = f"etf_{trade_date.replace('-', '')}_{now_cn.strftime('%H%M%S')}"
        report = EtfScanReport(
            report_id=report_id,
            generated_at=now_cn.strftime("%Y-%m-%d %H:%M:%S"),
            trade_date=trade_date,
            data_source=self.provider.source_name,
            total_sectors=len(candidates),
            right_buy_picks=right_picks,
            left_buy_picks=left_picks,
            all_etfs=candidates,
            watchlist_etfs=watchlist_candidates,
            momentum_ranking=momentum_ranking,
            oversold_ranking=oversold_ranking,
            summary_notes=notes,
            warnings=warnings,
            stats={
                "universe_etfs_scanned": len(quotes),
                "sectors_resolved": len(candidates),
                "watchlist_count": len(watchlist_candidates),
                "right_buy_count": len(right_picks),
                "left_buy_count": len(left_picks),
                "profit_take_count": sum(1 for c in candidates if c.plan.signal_side == "逢高止盈"),
                "avoid_count": sum(1 for c in candidates if c.plan.signal_side == "弱势回避"),
                "hs300_ret_20d": hs300_ret_20d,
            },
        )

        if save_to_db and self.db is not None:
            self.db.save_etf_report(report)

        return report
