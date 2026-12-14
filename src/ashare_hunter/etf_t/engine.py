from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
import re
import time
from typing import Any
import uuid

from ashare_hunter.config import StrategyConfig
from ashare_hunter.data.live_provider import LiveMarketDataProvider
from ashare_hunter.etf.models import EtfQuote
from ashare_hunter.etf.provider import EtfDataProvider, LiveEtfDataProvider, MockEtfDataProvider
from ashare_hunter.etf_t.models import (
    EtfTAlert,
    EtfTCheck,
    EtfTGridLevel,
    EtfTSignalItem,
    EtfTTickReport,
    EtfTTradeRecord,
    EtfTWatchItem,
    detect_etf_t0_eligible,
)
from ashare_hunter.models import DailyBar, IndexQuote, MinuteBar
from ashare_hunter.storage.cache_db import HunterDatabase

CHINA_TZ = timezone(timedelta(hours=8))

SENSITIVITY_MULT: dict[str, float] = {
    "aggressive": 0.75,
    "balanced": 1.00,
    "conservative": 1.32,
}


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _normalize_code(raw: str) -> str:
    s = re.sub(r"[^0-9]", "", str(raw or ""))
    return s[-6:] if len(s) >= 6 else s


def detect_etf_t_window(now_cn: datetime) -> tuple[str, str, bool, bool, bool]:
    """Return (market_phase, t_window_label, is_trading_time, is_opening_turbulence, is_tail_close_window)."""
    if now_cn.weekday() >= 5:
        return "休市复盘", "休市复盘", False, False, False
    hm = now_cn.hour * 100 + now_cn.minute
    if 915 <= hm < 930:
        return "集合竞价", "盘前竞价观察", True, True, False
    if 930 <= hm <= 940:
        return "早盘急震", "开盘博弈·提高门槛", True, True, False
    if 941 <= hm <= 1125:
        return "上午主攻", "上午黄金做T窗", True, False, False
    if 1126 <= hm <= 1130:
        return "午盘收口", "午盘前收敛", True, False, False
    if 1130 < hm < 1300:
        return "午间休盘", "午间休盘", False, False, False
    if 1300 <= hm < 1445:
        return "午后实操", "午后黄金做T窗", True, False, False
    if 1445 <= hm <= 1500:
        return "尾盘风控", "尾盘平T窗口", True, False, True
    return "休市复盘", "休市复盘", False, False, False


def _safe_etf_vwap(price: float, cum_vol_hands: float, cum_amount_yuan: float) -> float:
    """Compute exact 3-decimal ETF VWAP robustly across hand vs raw-share feeds."""
    if cum_vol_hands > 0 and cum_amount_yuan > 0:
        vh = cum_amount_yuan / (cum_vol_hands * 100.0)
        if price > 0 and vh < price * 0.25:
            vs = cum_amount_yuan / cum_vol_hands
            if 0.5 * price <= vs <= 2.0 * price:
                return vs
        if price <= 0 or (0.5 * price <= vh <= 2.0 * price):
            return vh
    return price


def _compute_rsi_series(values: list[float], period: int) -> list[float]:
    n = len(values)
    if n == 0:
        return []
    if n < period + 1:
        return [50.0] * n
    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, n):
        d = values[i] - values[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))

    series = [50.0] * n
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    series[period] = 100.0 if (avg_l == 0 and avg_g > 0) else (50.0 if avg_l == 0 else round(100.0 - 100.0 / (1.0 + avg_g / avg_l), 1))

    for i in range(period, len(gains)):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
        if avg_l == 0:
            series[i + 1] = 100.0 if avg_g > 0 else 50.0
        else:
            series[i + 1] = round(100.0 - 100.0 / (1.0 + avg_g / avg_l), 1)
    return series


def _compute_daily_anchors(bars: list[DailyBar], fallback_price: float) -> dict[str, Any]:
    """Extract ATR(14)%, MA5/MA10/MA20, 20d high/low, 5d avg amount, and daily trend from daily QFQ bars."""
    closes = [b.close for b in bars if b.close > 0]
    if not closes:
        p = round(max(fallback_price, 0.1), 3)
        return {
            "atr14_pct": 1.65,
            "prev_close": p,
            "ma5": p,
            "ma10": p,
            "ma20": p,
            "high_20d": round(p * 1.05, 3),
            "low_20d": round(p * 0.95, 3),
            "avg_amount_5d_yi": 5.0,
            "daily_trend": "震荡箱体",
        }

    ref_p = closes[-1]
    ma5 = round(sum(closes[-5:]) / min(len(closes), 5), 3)
    ma10 = round(sum(closes[-10:]) / min(len(closes), 10), 3)
    ma20 = round(sum(closes[-20:]) / min(len(closes), 20), 3)

    trs: list[float] = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i].high, bars[i].low, bars[i - 1].close
        if h > 0 and l > 0 and pc > 0:
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if trs and ref_p > 0:
        win = trs[-14:]
        atr_pct = round(_clamp((sum(win) / len(win)) / ref_p * 100.0, 0.65, 5.5), 2)
    else:
        atr_pct = 1.65

    win20 = bars[-20:]
    high_20d = round(max((b.high for b in win20 if b.high > 0), default=ref_p * 1.04), 3)
    low_20d = round(min((b.low for b in win20 if b.low > 0), default=ref_p * 0.96), 3)

    prior5 = bars[-6:-1] if len(bars) >= 6 else bars[-5:]
    amts = [
        (b.volume_hands * 100.0 * ((b.open + b.close + b.high + b.low) / 4.0)) / 1e8
        for b in prior5
        if b.volume_hands > 0 and b.close > 0
    ]
    avg_amt = round(sum(amts) / len(amts), 2) if amts else 5.0

    if ref_p >= ma5 * 0.992 and ma5 >= ma20 * 0.996:
        daily_trend = "多头趋势"
    elif ref_p < ma20 * 0.985 and ma5 < ma20 * 0.992:
        daily_trend = "弱势下行"
    else:
        daily_trend = "震荡箱体"

    prev_c = round(closes[-2], 3) if len(closes) >= 2 else round(ref_p, 3)
    return {
        "atr14_pct": atr_pct,
        "prev_close": prev_c,
        "ma5": ma5,
        "ma10": ma10,
        "ma20": ma20,
        "high_20d": high_20d,
        "low_20d": low_20d,
        "avg_amount_5d_yi": max(avg_amt, 0.2),
        "daily_trend": daily_trend,
    }


def build_etf_t_watch_item(
    code: str,
    *,
    provider: EtfDataProvider,
    t_mode: str = "both",
    sensitivity: str = "balanced",
    base_shares: int = 0,
    base_cost: float = 0.0,
    t_lot_shares: int = 0,
    target_spread_pct: float = 0.0,
    custom_buy_price: float = 0.0,
    custom_sell_price: float = 0.0,
    fee_rate_bps: float = 1.0,
    t0_eligible: bool | None = None,
    notes: str = "",
) -> EtfTWatchItem:
    """Create a daily-anchored ETF做T watch item by fetching live/mock quote, metadata, and 35d QFQ bars."""
    norm = _normalize_code(code)
    if len(norm) != 6:
        raise ValueError(f"请输入合法的 6 位 ETF 代码（如 512480 / 588000 / 513180），当前输入: {code}")

    quotes, trade_date = provider.fetch_quotes_for_codes([norm])
    q = quotes.get(norm)
    if q is None:
        raise ValueError(f"未查到 ETF {norm} 的实时行情，请核对 6 位代码是否正确")

    daily_map = provider.fetch_daily_bars([norm], count=35)
    daily_bars = daily_map.get(norm) or []
    meta_map = provider.fetch_etf_meta([norm], ttl_days=14)
    meta = meta_map.get(norm)
    tracking_index = meta.tracking_index if meta else ""

    anchors = _compute_daily_anchors(daily_bars, q.price or q.prev_close)
    is_t0 = detect_etf_t0_eligible(norm, q.name, tracking_index) if t0_eligible is None else bool(t0_eligible)

    clean_mode = t_mode if t_mode in ("both", "positive", "reverse") else "both"
    clean_sens = sensitivity if sensitivity in ("aggressive", "balanced", "conservative") else "balanced"
    clean_base = max(0, int(base_shares or 0))
    clean_cost = round(max(0.0, float(base_cost or 0.0)), 3)
    if clean_base > 0 and clean_cost <= 0:
        clean_cost = round(q.price or q.prev_close, 3)

    if t_lot_shares and t_lot_shares > 0:
        clean_lot = max(100, (int(t_lot_shares) // 100) * 100)
    elif clean_base >= 300:
        clean_lot = max(100, ((clean_base // 3) // 100) * 100)
    elif clean_base >= 100:
        clean_lot = (clean_base // 100) * 100
    else:
        clean_lot = 1000

    now_str = datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    return EtfTWatchItem(
        code=norm,
        name=q.name or f"ETF({norm})",
        tracking_index=tracking_index,
        t0_eligible=is_t0,
        t_mode=clean_mode,
        sensitivity=clean_sens,
        base_shares=clean_base,
        base_cost=clean_cost,
        t_lot_shares=clean_lot,
        target_spread_pct=round(max(0.0, float(target_spread_pct or 0.0)), 2),
        custom_buy_price=round(max(0.0, float(custom_buy_price or 0.0)), 3),
        custom_sell_price=round(max(0.0, float(custom_sell_price or 0.0)), 3),
        fee_rate_bps=round(_clamp(float(fee_rate_bps if fee_rate_bps is not None else 1.0), 0.0, 30.0), 2),
        atr14_pct=anchors["atr14_pct"],
        prev_close=round(q.prev_close or anchors["prev_close"], 3),
        ma5=anchors["ma5"],
        ma10=anchors["ma10"],
        ma20=anchors["ma20"],
        high_20d=anchors["high_20d"],
        low_20d=anchors["low_20d"],
        avg_amount_5d_yi=anchors["avg_amount_5d_yi"],
        daily_trend=anchors["daily_trend"],
        anchors_date=trade_date,
        notes=(notes or "").strip(),
        added_at=now_str,
    )


def compute_intraday_t_metrics(
    quote: EtfQuote,
    minute_bars: list[MinuteBar],
) -> dict[str, Any]:
    """Compute intraday VWAP, 20-bar Bollinger bands, RSI-6/14, 3m/5m velocity, divergence & chart points."""
    price = round(quote.price or quote.prev_close or 1.0, 3)
    vwap = price
    up_vol = 0.0
    down_vol = 0.0
    above_cnt = 0
    valid_cnt = 0

    prices: list[float] = []
    vwaps: list[float] = []
    times: list[str] = []

    if minute_bars:
        for idx, b in enumerate(minute_bars):
            p = round(b.price, 3)
            if p <= 0:
                continue
            cur_vwap = _safe_etf_vwap(p, b.cum_volume_hands, b.cum_amount)
            vwap = cur_vwap
            prices.append(p)
            vwaps.append(round(cur_vwap, 3))
            t_lbl = f"{b.time[:2]}:{b.time[2:4]}" if len(b.time) == 4 else str(b.time)
            times.append(t_lbl)
            valid_cnt += 1
            if p >= cur_vwap * 0.9992:
                above_cnt += 1
            if idx > 0:
                dv = max(0.0, b.cum_volume_hands - minute_bars[idx - 1].cum_volume_hands)
                if dv > 0:
                    prev_p = minute_bars[idx - 1].price
                    if p > prev_p:
                        up_vol += dv
                    elif p < prev_p:
                        down_vol += dv
                    elif p >= cur_vwap * 0.9992:
                        up_vol += dv * 0.65
                        down_vol += dv * 0.35
                    else:
                        up_vol += dv * 0.35
                        down_vol += dv * 0.65

    if not prices:
        vwap = _safe_etf_vwap(price, quote.volume_hands, quote.amount_yi * 1e8)
        prices = [round(quote.open_price or price, 3), price]
        vwaps = [round(vwap, 3), round(vwap, 3)]
        times = ["09:30", "15:00"]
    else:
        # Align final point with live tick price if slightly fresher than last 1-min bar
        if price > 0 and abs(prices[-1] - price) / max(price, 0.01) >= 0.0005:
            prices.append(price)
            vwaps.append(round(vwap, 3))
            times.append(times[-1])

    vwap = round(vwap if vwap > 0 else price, 3)
    vwap_diff_pct = round(((price - vwap) / vwap) * 100.0, 2) if vwap > 0 else 0.0

    # Rolling 20-bar intraday Bollinger Bands (2.0 std)
    boll_u_arr: list[float] = []
    boll_m_arr: list[float] = []
    boll_l_arr: list[float] = []
    boll_pos_arr: list[float] = []
    win_n = 20
    for i in range(len(prices)):
        w_slice = prices[max(0, i - win_n + 1) : i + 1]
        mean = sum(w_slice) / len(w_slice)
        var = sum((x - mean) ** 2 for x in w_slice) / len(w_slice)
        std = math.sqrt(var)
        # Ensure sensible minimum band width (0.12% of price) so flat periods don't divide by ~0
        min_std = mean * 0.0012
        eff_std = max(std, min_std)
        bu_i = round(mean + 2.0 * eff_std, 3)
        bl_i = round(mean - 2.0 * eff_std, 3)
        boll_m_arr.append(round(mean, 3))
        boll_u_arr.append(bu_i)
        boll_l_arr.append(bl_i)
        span_i = max(bu_i - bl_i, 0.001)
        boll_pos_arr.append(round(_clamp(((prices[i] - bl_i) / span_i) * 100.0, -20.0, 120.0), 1))

    boll_upper = boll_u_arr[-1]
    boll_mid = boll_m_arr[-1]
    boll_lower = boll_l_arr[-1]
    boll_pos_pct = boll_pos_arr[-1]

    rsi6_series = _compute_rsi_series(prices, period=6)
    rsi14_series = _compute_rsi_series(prices, period=14)
    rsi6 = rsi6_series[-1] if rsi6_series else 50.0
    rsi14 = rsi14_series[-1] if rsi14_series else 50.0
    recent_rsi6 = rsi6_series[-5:] if rsi6_series else [50.0]
    recent_boll = boll_pos_arr[-5:] if boll_pos_arr else [50.0]
    recent_min_rsi6 = min(recent_rsi6)
    recent_max_rsi6 = max(recent_rsi6)
    recent_min_boll_pos = min(recent_boll)
    recent_max_boll_pos = max(recent_boll)

    # Short-term 3-min & 5-min velocity (detect turning point vs still crashing/rocketing)
    mom_3m = 0.0
    if len(prices) >= 4 and prices[-4] > 0:
        mom_3m = round(((prices[-1] - prices[-4]) / prices[-4]) * 100.0, 2)
    mom_5m = 0.0
    if len(prices) >= 6 and prices[-6] > 0:
        mom_5m = round(((prices[-1] - prices[-6]) / prices[-6]) * 100.0, 2)

    day_high = max(quote.high or 0.0, max(prices))
    day_low = min((x for x in [quote.low, min(prices)] if x and x > 0), default=price)
    pullback_from_high = round(max(0.0, ((day_high - price) / day_high) * 100.0), 2) if day_high > 0 else 0.0
    rebound_from_low = round(max(0.0, ((price - day_low) / day_low) * 100.0), 2) if day_low > 0 else 0.0

    above_vwap_ratio = round((above_cnt / valid_cnt) * 100.0, 1) if valid_cnt > 0 else (65.0 if vwap_diff_pct >= 0 else 35.0)
    up_vol_ratio = (
        round((up_vol / (up_vol + down_vol)) * 100.0, 1)
        if (up_vol + down_vol) > 0
        else (58.0 if quote.pct_chg > 0.3 else (42.0 if quote.pct_chg < -0.3 else 50.0))
    )

    # Intraday RSI-6 divergence detection (recent 12 bars vs earlier 15..55 bars)
    divergence = ""
    if len(prices) >= 24 and len(rsi6_series) == len(prices):
        prev_slice_p = prices[max(0, len(prices) - 55) : len(prices) - 10]
        prev_slice_r = rsi6_series[max(0, len(prices) - 55) : len(prices) - 10]
        rec_slice_p = prices[-10:]
        rec_slice_r = rsi6_series[-10:]
        if prev_slice_p and rec_slice_p:
            prev_min_p = min(prev_slice_p)
            rec_min_p = min(rec_slice_p)
            prev_min_r = min(prev_slice_r)
            rec_min_r = min(rec_slice_r)
            if rec_min_p <= prev_min_p * 1.0015 and rec_min_r >= prev_min_r + 6.5 and prev_min_r <= 34.0 and vwap_diff_pct < -0.15:
                divergence = "分时底背离"

            prev_max_p = max(prev_slice_p)
            rec_max_p = max(rec_slice_p)
            prev_max_r = max(prev_slice_r)
            rec_max_r = max(rec_slice_r)
            if not divergence and rec_max_p >= prev_max_p * 0.9985 and rec_max_r <= prev_max_r - 6.5 and prev_max_r >= 66.0 and vwap_diff_pct > 0.15:
                divergence = "分时顶背离"

    # Sample up to 60 points for smooth SVG chart
    step = max(1, len(prices) // 60)
    points: list[dict[str, float | str]] = []
    for i in range(len(prices)):
        if i % step == 0 or i == len(prices) - 1:
            points.append(
                {
                    "t": times[i],
                    "p": round(prices[i], 3),
                    "v": round(vwaps[i], 3),
                    "bu": round(boll_u_arr[i], 3),
                    "bl": round(boll_l_arr[i], 3),
                }
            )

    return {
        "live_vwap": vwap,
        "vwap_diff_pct": vwap_diff_pct,
        "intraday_boll_upper": boll_upper,
        "intraday_boll_mid": boll_mid,
        "intraday_boll_lower": boll_lower,
        "intraday_boll_pos_pct": boll_pos_pct,
        "intraday_rsi6": rsi6,
        "intraday_rsi14": rsi14,
        "recent_min_rsi6": recent_min_rsi6,
        "recent_max_rsi6": recent_max_rsi6,
        "recent_min_boll_pos": recent_min_boll_pos,
        "recent_max_boll_pos": recent_max_boll_pos,
        "bar_count": len(prices),
        "mom_3m_pct": mom_3m,
        "mom_5m_pct": mom_5m,
        "pullback_from_high_pct": pullback_from_high,
        "rebound_from_low_pct": rebound_from_low,
        "above_vwap_ratio_pct": above_vwap_ratio,
        "up_vol_ratio_pct": up_vol_ratio,
        "intraday_divergence": divergence,
        "day_high": round(day_high, 3),
        "day_low": round(day_low, 3),
        "intraday_points": points,
    }


def _classify_iopv_premium(iopv: float, prem_pct: float) -> str:
    if iopv <= 0 and abs(prem_pct) < 0.001:
        return "无IOPV"
    if prem_pct >= 2.0:
        return "严重溢价警戒"
    if prem_pct >= 1.0:
        return "溢价偏高"
    if prem_pct <= -0.35:
        return "场内折价垫"
    return "折溢价正常"


def evaluate_etf_t_signal(
    watch: EtfTWatchItem,
    quote: EtfQuote,
    minute_bars: list[MinuteBar],
    *,
    is_opening_turbulence: bool = False,
    is_tail_close_window: bool = False,
    now_str: str = "",
) -> EtfTSignalItem:
    """Evaluate real-time ETF做T timing across VWAP, Intraday Bollinger, RSI-6 turning point, Trend Guard & IOPV."""
    price = round(quote.price or quote.prev_close or watch.prev_close or 1.0, 3)
    prev_close = round(quote.prev_close or watch.prev_close or price, 3)
    open_price = round(quote.open_price or price, 3)
    pct_chg = round(quote.pct_chg, 2)
    open_pct = round(((open_price - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

    m = compute_intraday_t_metrics(quote, minute_bars)
    day_high = m["day_high"]
    day_low = m["day_low"]
    amplitude_pct = round(((day_high - day_low) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

    vwap = m["live_vwap"]
    vwap_diff = m["vwap_diff_pct"]
    boll_pos = m["intraday_boll_pos_pct"]
    rsi6 = m["intraday_rsi6"]
    rsi14 = m["intraday_rsi14"]
    recent_min_rsi6 = m.get("recent_min_rsi6", rsi6)
    recent_max_rsi6 = m.get("recent_max_rsi6", rsi6)
    recent_min_boll = m.get("recent_min_boll_pos", boll_pos)
    recent_max_boll = m.get("recent_max_boll_pos", boll_pos)
    bar_count = int(m.get("bar_count", 0))
    mom_3m = m["mom_3m_pct"]
    mom_5m = m["mom_5m_pct"]
    rebound_low = m["rebound_from_low_pct"]
    pullback_high = m["pullback_from_high_pct"]
    above_vwap_ratio = m["above_vwap_ratio_pct"]
    up_vol_ratio = m["up_vol_ratio_pct"]
    divergence = m["intraday_divergence"]

    iopv = round(quote.iopv, 4)
    prem_pct = round(quote.premium_pct, 2)
    prem_status = _classify_iopv_premium(iopv, prem_pct)

    # 1. Dynamic ATR-adaptive thresholds calibrated to this ETF's volatility & user sensitivity
    sens_mult = SENSITIVITY_MULT.get(watch.sensitivity, 1.0)
    open_mult = 1.35 if is_opening_turbulence else 1.0
    base_atr = _clamp(watch.atr14_pct or 1.65, 0.75, 4.5)
    round_trip_fee_pct = round((2.0 * watch.fee_rate_bps) / 100.0, 4)  # e.g. 1 bps each side -> 0.02%

    vwap_thresh = round(_clamp(base_atr * 0.36 * sens_mult * open_mult, 0.35, 1.85), 2)
    vwap_buy_thresh = -vwap_thresh
    vwap_sell_thresh = vwap_thresh
    target_spread = (
        round(watch.target_spread_pct, 2)
        if watch.target_spread_pct > 0
        else round(_clamp(base_atr * 0.52 * sens_mult, 0.45, 2.20), 2)
    )
    vwap_z = round(vwap_diff / max(vwap_thresh, 0.25), 2)

    buy_zone_px = round(vwap * (1.0 + vwap_buy_thresh / 100.0), 3)
    strong_buy_px = round(vwap * (1.0 + (vwap_buy_thresh * 1.45) / 100.0), 3)
    sell_zone_px = round(vwap * (1.0 + vwap_sell_thresh / 100.0), 3)
    strong_sell_px = round(vwap * (1.0 + (vwap_sell_thresh * 1.45) / 100.0), 3)
    eff_buy_trigger = round(watch.custom_buy_price, 3) if watch.custom_buy_price > 0 else buy_zone_px
    eff_sell_trigger = round(watch.custom_sell_price, 3) if watch.custom_sell_price > 0 else sell_zone_px

    levels = EtfTGridLevel(
        strong_buy=strong_buy_px,
        buy_zone=buy_zone_px,
        vwap=vwap,
        sell_zone=sell_zone_px,
        strong_sell=strong_sell_px,
        boll_lower=m["intraday_boll_lower"],
        boll_upper=m["intraday_boll_upper"],
        prev_close=prev_close,
        intraday_high=day_high,
        intraday_low=day_low,
        vwap_buy_thresh_pct=vwap_buy_thresh,
        vwap_sell_thresh_pct=vwap_sell_thresh,
        target_spread_pct=target_spread,
        effective_buy_trigger=eff_buy_trigger,
        effective_sell_trigger=eff_sell_trigger,
    )

    # 2. Single-side intraday trend guard (prevent selling out in breakout or catching falling knife)
    single_side_regime = "震荡做T佳"
    enough_session_for_trend = bar_count >= 25 or abs(pct_chg) >= max(2.4, base_atr * 1.35)
    if (
        enough_session_for_trend
        and above_vwap_ratio >= 78.0
        and pct_chg >= max(1.15, base_atr * 0.80)
        and pullback_high <= max(0.32, base_atr * 0.16)
        and up_vol_ratio >= 60.0
    ):
        single_side_regime = "单边强势·防卖飞"
    elif (
        enough_session_for_trend
        and above_vwap_ratio <= 22.0
        and pct_chg <= -max(1.15, base_atr * 0.80)
        and rebound_low <= max(0.25, base_atr * 0.14)
        and up_vol_ratio <= 40.0
    ):
        single_side_regime = "单边弱势·防接飞刀"

    # 3. Suitability score for doing T today (0-100)
    suit = 55.0
    if 1.0 <= amplitude_pct <= 4.8:
        suit += 18.0
    elif amplitude_pct >= 0.7:
        suit += 8.0
    else:
        suit -= 12.0
    if quote.amount_yi >= 3.0 or watch.avg_amount_5d_yi >= 3.0:
        suit += 12.0
    elif quote.amount_yi < 0.3 and watch.avg_amount_5d_yi < 0.5:
        suit -= 14.0
    if single_side_regime == "震荡做T佳":
        suit += 12.0
    else:
        suit -= 15.0
    if prem_pct >= 2.0:
        suit -= 15.0
    if watch.t0_eligible:
        suit += 5.0
    t_suitability = round(_clamp(suit, 15.0, 99.0), 1)

    # 4. Base position PnL & Active T-Leg live calculations
    base_pnl_pct: float | None = None
    if watch.base_shares > 0 and watch.base_cost > 0:
        base_pnl_pct = round(((price - watch.base_cost) / watch.base_cost) * 100.0, 2)

    active_spread: float | None = None
    active_net: float | None = None
    active_profit_yuan: float | None = None
    projected_new_cost: float | None = None

    if watch.active_leg in ("LONG_T", "SHORT_T") and watch.active_leg_price > 0 and watch.active_leg_shares > 0:
        leg_p = watch.active_leg_price
        leg_sh = watch.active_leg_shares
        if watch.active_leg == "LONG_T":
            gross = ((price - leg_p) / leg_p) * 100.0
            fee_yuan = (leg_p + price) * leg_sh * (watch.fee_rate_bps / 10000.0)
            profit_yuan = (price - leg_p) * leg_sh - fee_yuan
        else:
            gross = ((leg_p - price) / leg_p) * 100.0
            fee_yuan = (leg_p + price) * leg_sh * (watch.fee_rate_bps / 10000.0)
            profit_yuan = (leg_p - price) * leg_sh - fee_yuan
        active_spread = round(gross, 2)
        active_net = round(gross - round_trip_fee_pct, 2)
        active_profit_yuan = round(profit_yuan, 2)
        if watch.base_shares > 0 and watch.base_cost > 0:
            projected_new_cost = round(max(0.001, watch.base_cost - (profit_yuan / watch.base_shares)), 3)

    # 5. Build 6-Dimension做T Condition Checks
    checks: list[EtfTCheck] = []
    # Check 1: VWAP Deviation
    if vwap_diff <= vwap_buy_thresh:
        checks.append(EtfTCheck(label="均线偏离", status="pass", detail=f"低于均价 {vwap_diff:+.2f}%（触发线 {vwap_buy_thresh:+.2f}%，进入低吸区）"))
    elif vwap_diff >= vwap_sell_thresh:
        checks.append(EtfTCheck(label="均线偏离", status="warn", detail=f"高于均价 {vwap_diff:+.2f}%（触发线 +{vwap_sell_thresh:.2f}%，进入高抛区）"))
    else:
        checks.append(EtfTCheck(label="均线偏离", status="wait", detail=f"贴近分时均价 {vwap_diff:+.2f}%（动态带 {vwap_buy_thresh:+.2f}% ~ +{vwap_sell_thresh:.2f}%）"))

    # Check 2: Intraday Bollinger
    if boll_pos <= 16.0:
        checks.append(EtfTCheck(label="分时布林", status="pass", detail=f"触及下轨 {boll_pos:.0f}%（下轨 {m['intraday_boll_lower']:.3f}）"))
    elif boll_pos >= 84.0:
        checks.append(EtfTCheck(label="分时布林", status="warn", detail=f"触及上轨 {boll_pos:.0f}%（上轨 {m['intraday_boll_upper']:.3f}）"))
    else:
        checks.append(EtfTCheck(label="分时布林", status="wait", detail=f"轨内位置 {boll_pos:.0f}%（{m['intraday_boll_lower']:.3f} ~ {m['intraday_boll_upper']:.3f}）"))

    # Check 3: Intraday RSI-6 & Turning Point
    buy_stabilized = rebound_low >= max(0.10, base_atr * 0.06) or mom_3m >= -0.04 or divergence == "分时底背离"
    sell_stalled = pullback_high >= max(0.10, base_atr * 0.06) or mom_3m <= 0.04 or divergence == "分时顶背离" or prem_pct >= 1.8
    if rsi6 <= 28.0 or divergence == "分时底背离":
        st_txt = "已出现企稳拐头" if buy_stabilized else "仍在急跌，等止跌拐头"
        checks.append(EtfTCheck(label="RSI与拐点", status="pass" if buy_stabilized else "warn", detail=f"分时RSI6={rsi6:.0f}{f' · {divergence}' if divergence == '分时底背离' else ''}，3分速 {mom_3m:+.2f}%（{st_txt}）"))
    elif rsi6 >= 72.0 or divergence == "分时顶背离":
        st_txt = "已现滞涨回落" if sell_stalled else "仍在加速上冲，防卖飞"
        checks.append(EtfTCheck(label="RSI与拐点", status="warn", detail=f"分时RSI6={rsi6:.0f}{f' · {divergence}' if divergence == '分时顶背离' else ''}，3分速 {mom_3m:+.2f}%（{st_txt}）"))
    else:
        checks.append(EtfTCheck(label="RSI与拐点", status="wait", detail=f"分时RSI6={rsi6:.0f} / 3分速 {mom_3m:+.2f}% / 距低+{rebound_low:.2f}% 距高-{pullback_high:.2f}%"))

    # Check 4: Single-side Trend Guard
    if single_side_regime == "震荡做T佳":
        checks.append(EtfTCheck(label="日内趋势护栏", status="pass", detail=f"震荡结构（站稳均线 {above_vwap_ratio:.0f}% · 日线{watch.daily_trend}），适合高抛低吸"))
    elif single_side_regime == "单边强势·防卖飞":
        checks.append(EtfTCheck(label="日内趋势护栏", status="warn", detail=f"单边强势（站稳均线 {above_vwap_ratio:.0f}% · 攻量 {up_vol_ratio:.0f}%），慎做反T防卖飞"))
    else:
        checks.append(EtfTCheck(label="日内趋势护栏", status="fail", detail=f"单边杀跌（站稳均线 {above_vwap_ratio:.0f}% · 攻量 {up_vol_ratio:.0f}%），严防接飞刀"))

    # Check 5: IOPV Premium Guard
    if prem_pct >= 2.0:
        checks.append(EtfTCheck(label="IOPV折溢价", status="fail", detail=f"🚨 溢价 {prem_pct:+.2f}%（IOPV {iopv:.4f}），严禁低吸正T，反T高抛有溢价红利"))
    elif prem_pct >= 1.0:
        checks.append(EtfTCheck(label="IOPV折溢价", status="warn", detail=f"溢价偏高 {prem_pct:+.2f}%（IOPV {iopv:.4f}），正T谨慎、利好高抛"))
    elif prem_pct <= -0.35:
        checks.append(EtfTCheck(label="IOPV折溢价", status="pass", detail=f"场内折价 {prem_pct:+.2f}%（IOPV {iopv:.4f}），低吸正T自带安全垫"))
    else:
        detail_iopv = f"折溢价 {prem_pct:+.2f}%（IOPV {iopv:.4f}）正常" if iopv > 0 else "实时折溢价平稳"
        checks.append(EtfTCheck(label="IOPV折溢价", status="pass", detail=detail_iopv))

    # Check 6: Liquidity & T+0 / Base position
    t_rule_note = (
        "真T+0回转（无底仓可做）"
        if watch.t0_eligible
        else (f"T+1需底仓（当前底仓 {watch.base_shares}股）" if watch.base_shares > 0 else "T+1需底仓（未填底仓，仅作建仓低吸参考）")
    )
    checks.append(
        EtfTCheck(
            label="振幅与T规则",
            status="pass" if amplitude_pct >= 0.8 else "wait",
            detail=f"日内振幅 {amplitude_pct:.2f}% / 14日ATR {base_atr:.2f}% · {t_rule_note}",
        )
    )

    # 6. Decision Engine
    signal_code = "WAIT"
    signal_label = "中枢震荡 · 耐心等待"
    action_verb = "耐心等待"
    urgency = "normal"
    confidence = 45.0
    guidance = ""
    suggested_price = f"低吸 ≤ {eff_buy_trigger:.3f} / 高抛 ≥ {eff_sell_trigger:.3f}"
    expected_pair_price = vwap
    expected_net_spread = max(0.0, round(target_spread - round_trip_fee_pct, 2))

    # ---- BRANCH A: Active Open T-Leg Closure Management (Highest Priority!) ----
    if watch.active_leg == "LONG_T" and watch.active_leg_price > 0 and active_net is not None:
        leg_p = watch.active_leg_price
        target_close_px = round(leg_p * (1.0 + (target_spread + round_trip_fee_pct) / 100.0), 3)
        stop_loss_thresh = -round(max(target_spread * 1.15, 1.05), 2)
        expected_pair_price = target_close_px
        expected_net_spread = active_net

        if is_tail_close_window:
            signal_code = "TAIL_CLOSE_T"
            signal_label = f"尾盘平T提醒 · 正T净价差 {active_net:+.2f}%"
            action_verb = "尾盘平T"
            urgency = "close"
            confidence = 92.0
            suggested_price = f"{price:.3f} 附近"
            guidance = (
                f"【14:45 尾盘平T窗口】你于 {watch.active_leg_time or '盘中'} 以 {leg_p:.3f} 正T买入 {watch.active_leg_shares} 股，"
                f"当前 {price:.3f}（净价差 {active_net:+.2f}% / 预估盈亏 {active_profit_yuan:+.1f} 元）。"
                f"建议尾盘前决定是否卖出等量份额完成闭环，避免做T变成被动加仓过夜！"
            )
        elif active_net >= target_spread or (
            active_net >= target_spread * 0.72 and (vwap_diff >= 0.15 or sell_stalled or rsi6 >= 65.0)
        ):
            signal_code = "CLOSE_LONG_T"
            signal_label = f"正T高抛兑现 · 净赚 {active_net:+.2f}%"
            action_verb = "正T兑现"
            urgency = "close"
            confidence = round(_clamp(82.0 + min(active_net * 6.0, 15.0), 80.0, 98.0), 1)
            suggested_price = f"{round(price * 0.999, 3):.3f} ~ {round(max(price, target_close_px), 3):.3f}"
            guidance = (
                f"🎯【正T兑现触发】买入成本 {leg_p:.3f} → 现价 {price:.3f}，扣除双边万{watch.fee_rate_bps:.1f}佣金净赚 {active_net:+.2f}%"
                f"（预计落袋 {active_profit_yuan:+.1f} 元"
                f"{f'，摊薄底仓成本至 {projected_new_cost:.3f}' if projected_new_cost else ''}）。"
                f"{'已现冲高滞涨迹象，建议果断高抛锁利闭环！' if sell_stalled else '已达目标价差，可分批或一次性高抛闭环！'}"
            )
        elif active_net <= stop_loss_thresh:
            signal_code = "TAIL_CLOSE_T"
            signal_label = f"正T止损警戒 · 浮亏 {active_net:+.2f}%"
            action_verb = "止损平T"
            urgency = "warn"
            confidence = 85.0
            suggested_price = f"{price:.3f}（严控仓位）"
            guidance = (
                f"⚠️【正T防守警戒】低吸价 {leg_p:.3f} 后继续下探至 {price:.3f}（净浮亏 {active_net:+.2f}%），"
                f"已触发日内防守线 {stop_loss_thresh:.2f}%！严禁不断补仓拉低均价，反抽均价 {vwap:.3f} 附近或直接择机减出防套牢。"
            )
        else:
            signal_code = "WAIT"
            signal_label = f"正T持仓待抛 · 当前 {active_net:+.2f}%"
            action_verb = "持有待抛"
            urgency = "normal"
            confidence = 62.0
            suggested_price = f"目标高抛 ≥ {target_close_px:.3f}"
            guidance = (
                f"正T进行中：已于 {leg_p:.3f} 低吸 {watch.active_leg_shares} 股，当前 {price:.3f}（净价差 {active_net:+.2f}% / {active_profit_yuan:+.1f} 元）。"
                f"耐心等待反弹至均价 {vwap:.3f} 上方或目标高抛位 {target_close_px:.3f} 附近兑现闭环。"
            )

    elif watch.active_leg == "SHORT_T" and watch.active_leg_price > 0 and active_net is not None:
        leg_p = watch.active_leg_price
        target_close_px = round(leg_p * (1.0 - (target_spread + round_trip_fee_pct) / 100.0), 3)
        stop_loss_thresh = -round(max(target_spread * 1.15, 1.05), 2)
        expected_pair_price = target_close_px
        expected_net_spread = active_net

        if is_tail_close_window:
            signal_code = "TAIL_CLOSE_T"
            signal_label = f"尾盘接回提醒 · 反T净价差 {active_net:+.2f}%"
            action_verb = "尾盘接回"
            urgency = "close"
            confidence = 92.0
            suggested_price = f"{price:.3f} 附近"
            guidance = (
                f"【14:45 尾盘接回窗口】你于 {watch.active_leg_time or '盘中'} 以 {leg_p:.3f} 反T高抛 {watch.active_leg_shares} 股，"
                f"当前 {price:.3f}（净价差 {active_net:+.2f}% / 预估省回 {active_profit_yuan:+.1f} 元）。"
                f"若仍看好中线趋势，请于尾盘前决定是否买回底仓完成闭环，避免踏空次日跳空！"
            )
        elif active_net >= target_spread or (
            active_net >= target_spread * 0.72 and (vwap_diff <= -0.15 or buy_stabilized or rsi6 <= 35.0)
        ):
            signal_code = "CLOSE_SHORT_T"
            signal_label = f"反T低吸接回 · 净赚 {active_net:+.2f}%"
            action_verb = "反T接回"
            urgency = "close"
            confidence = round(_clamp(82.0 + min(active_net * 6.0, 15.0), 80.0, 98.0), 1)
            suggested_price = f"{round(min(price, target_close_px), 3):.3f} ~ {round(price * 1.001, 3):.3f}"
            guidance = (
                f"🎯【反T接回触发】高抛价 {leg_p:.3f} → 现价 {price:.3f}，扣除双边佣金净降本 {active_net:+.2f}%"
                f"（预计净赚 {active_profit_yuan:+.1f} 元"
                f"{f'，摊薄底仓成本至 {projected_new_cost:.3f}' if projected_new_cost else ''}）。"
                f"{'下方承接企稳，建议果断买回等量底仓锁住价差！' if buy_stabilized else '已达目标接回价差，可果断低吸接回闭环！'}"
            )
        elif active_net <= stop_loss_thresh:
            signal_code = "TAIL_CLOSE_T"
            signal_label = f"反T踏空预警 · 高于卖价 {abs(active_net):.2f}%"
            action_verb = "防卖飞"
            urgency = "warn"
            confidence = 85.0
            suggested_price = f"{price:.3f}（防踏空）"
            guidance = (
                f"⚠️【反T踏空预警】高抛价 {leg_p:.3f} 后行情继续上攻至 {price:.3f}（偏离 {active_net:+.2f}%），"
                f"若为单边突破切忌硬扛死等，回踩分时均线 {vwap:.3f} 不破时可评估接回或顺势减仓落袋。"
            )
        else:
            signal_code = "WAIT"
            signal_label = f"反T待接回 · 当前 {active_net:+.2f}%"
            action_verb = "等待接回"
            urgency = "normal"
            confidence = 62.0
            suggested_price = f"目标接回 ≤ {target_close_px:.3f}"
            guidance = (
                f"反T进行中：已于 {leg_p:.3f} 高抛 {watch.active_leg_shares} 股，当前 {price:.3f}（净价差 {active_net:+.2f}% / {active_profit_yuan:+.1f} 元）。"
                f"耐心等待回落至均价 {vwap:.3f} 下方或目标接回位 {target_close_px:.3f} 附近买回闭环。"
            )

    # ---- BRANCH B: Scanning for Fresh Positive-T (Buy) or Reverse-T (Sell) Entry ----
    else:
        allow_pos = watch.t_mode in ("both", "positive")
        allow_rev = watch.t_mode in ("both", "reverse")

        custom_buy_hit = watch.custom_buy_price > 0 and price <= watch.custom_buy_price * 1.0005
        custom_sell_hit = watch.custom_sell_price > 0 and price >= watch.custom_sell_price * 0.9995

        # Quantitative dip score (0..100): preserve recent 5-bar oversold extreme while still below VWAP
        eff_boll_low = min(boll_pos, recent_min_boll) if vwap_diff <= vwap_buy_thresh * 0.60 else boll_pos
        eff_rsi_low = min(rsi6, recent_min_rsi6) if vwap_diff <= vwap_buy_thresh * 0.60 else rsi6
        dip_score = 0.0
        if vwap_diff <= vwap_buy_thresh * 1.35:
            dip_score += 42.0
        elif vwap_diff <= vwap_buy_thresh:
            dip_score += 32.0
        elif vwap_diff <= vwap_buy_thresh * 0.72:
            dip_score += 18.0
        if eff_boll_low <= 12.0:
            dip_score += 24.0
        elif eff_boll_low <= 22.0:
            dip_score += 15.0
        if eff_rsi_low <= 25.0:
            dip_score += 22.0
        elif eff_rsi_low <= 33.0:
            dip_score += 14.0
        if divergence == "分时底背离":
            dip_score += 18.0
        if prem_pct <= -0.35:
            dip_score += 10.0
        if watch.daily_trend == "多头趋势":
            dip_score += 6.0

        # Quantitative spike score (0..100): preserve recent 5-bar overbought extreme while still above VWAP
        eff_boll_high = max(boll_pos, recent_max_boll) if vwap_diff >= vwap_sell_thresh * 0.60 else boll_pos
        eff_rsi_high = max(rsi6, recent_max_rsi6) if vwap_diff >= vwap_sell_thresh * 0.60 else rsi6
        spike_score = 0.0
        if vwap_diff >= vwap_sell_thresh * 1.35:
            spike_score += 42.0
        elif vwap_diff >= vwap_sell_thresh:
            spike_score += 32.0
        elif vwap_diff >= vwap_sell_thresh * 0.72:
            spike_score += 18.0
        if eff_boll_high >= 88.0:
            spike_score += 24.0
        elif eff_boll_high >= 78.0:
            spike_score += 15.0
        if eff_rsi_high >= 75.0:
            spike_score += 22.0
        elif eff_rsi_high >= 67.0:
            spike_score += 14.0
        if divergence == "分时顶背离":
            spike_score += 18.0
        if prem_pct >= 1.5:
            spike_score += 18.0
        elif prem_pct >= 1.0:
            spike_score += 10.0
        if watch.daily_trend == "弱势下行":
            spike_score += 6.0

        # Veto / Guard adjustments
        buy_blocked_by_prem = prem_pct >= 2.0
        buy_threshold = 72.0 if single_side_regime == "单边弱势·防接飞刀" else 56.0
        sell_threshold = 74.0 if single_side_regime == "单边强势·防卖飞" else 56.0
        prep_threshold = 38.0

        # Priority 1: Positive-T Buy Signal
        if allow_pos and (custom_buy_hit or dip_score >= prep_threshold):
            pair_sell_px = round(max(vwap, price * (1.0 + (target_spread + round_trip_fee_pct) / 100.0)), 3)
            est_net = round(((pair_sell_px - price) / price) * 100.0 - round_trip_fee_pct, 2) if price > 0 else target_spread
            expected_pair_price = pair_sell_px
            expected_net_spread = max(0.0, est_net)

            if buy_blocked_by_prem and not custom_buy_hit:
                signal_code = "RISK_HOLD"
                signal_label = f"高溢价回避正T · 溢价 {prem_pct:+.2f}%"
                action_verb = "严禁追溢"
                urgency = "warn"
                confidence = 80.0
                guidance = (
                    f"🚨 虽有日内回落，但当前场内溢价高达 {prem_pct:+.2f}%（IOPV {iopv:.4f}），"
                    f"低吸正T容易遭遇溢价回撤双杀，建议观望待溢价收敛至 1% 以内。"
                )
            elif custom_buy_hit or (dip_score >= buy_threshold and buy_stabilized):
                signal_code = "BUY_T"
                reason_tag = "触及手动预警价" if custom_buy_hit else ("分时底背离企稳" if divergence == "分时底背离" else "偏离均线止跌拐头")
                signal_label = f"正T低吸触发 · {reason_tag}"
                action_verb = "正T低吸"
                urgency = "buy"
                confidence = round(_clamp(max(dip_score, 76.0 if custom_buy_hit else dip_score), 68.0, 97.0), 1)
                suggested_price = f"{round(price * 0.999, 3):.3f} ~ {round(price * 1.001, 3):.3f}"
                t1_warn = ""
                if not watch.t0_eligible and watch.base_shares <= 0:
                    t1_warn = "（提示：此为T+1股票ETF且未填底仓，今日买入不可当日卖出，仅作建仓参考）"
                elif single_side_regime == "单边弱势·防接飞刀":
                    t1_warn = "（弱势日建议将单笔T股数减半，反弹不及预期果断止损）"
                guidance = (
                    f"📈【正T低吸机会】现价 {price:.3f} 低于分时均价 {vwap:.3f}（{vwap_diff:+.2f}%），"
                    f"分时RSI6={rsi6:.0f}、布林位 {boll_pos:.0f}%，3分速 {mom_3m:+.2f}% 出现企稳拐头！"
                    f"建议低吸 {watch.t_lot_shares} 股，反弹目标看 {pair_sell_px:.3f}（预计净价差 +{expected_net_spread:.2f}%）。{t1_warn}"
                )
            elif dip_score >= prep_threshold:
                signal_code = "PREPARE_BUY_T"
                signal_label = "接近低吸区 · 等待企稳拐头"
                action_verb = "准备低吸"
                urgency = "warn"
                confidence = round(_clamp(dip_score, 45.0, 75.0), 1)
                suggested_price = f"关注 {strong_buy_px:.3f} ~ {eff_buy_trigger:.3f}"
                guidance = (
                    f"⏳ 已进入低吸观察带（低于均价 {vwap_diff:+.2f}%，RSI6={rsi6:.0f}），"
                    f"{'但当前呈单边杀跌态势，严防接飞刀！' if single_side_regime == '单边弱势·防接飞刀' else '但3分钟仍在下探（' + f'{mom_3m:+.2f}%' + '），'}"
                    f"建议挂好观察单，等待停止创新低且分时拐头后再动手正T。"
                )

        # Priority 2: Reverse-T Sell Signal (if Buy didn't fire, or Sell is clearly stronger)
        if signal_code in ("WAIT",) and allow_rev and (custom_sell_hit or spike_score >= prep_threshold):
            pair_buy_px = round(min(vwap, price * (1.0 - (target_spread + round_trip_fee_pct) / 100.0)), 3)
            est_net = round(((price - pair_buy_px) / price) * 100.0 - round_trip_fee_pct, 2) if price > 0 else target_spread
            expected_pair_price = pair_buy_px
            expected_net_spread = max(0.0, est_net)

            if custom_sell_hit or (spike_score >= sell_threshold and sell_stalled):
                signal_code = "SELL_T"
                reason_tag = (
                    "触及手动预警价"
                    if custom_sell_hit
                    else (
                        f"溢价{prem_pct:+.1f}%高抛"
                        if prem_pct >= 1.8
                        else ("分时顶背离回落" if divergence == "分时顶背离" else "冲高偏离均线滞涨")
                    )
                )
                signal_label = f"反T高抛触发 · {reason_tag}"
                action_verb = "反T高抛"
                urgency = "sell"
                confidence = round(_clamp(max(spike_score, 76.0 if custom_sell_hit else spike_score), 68.0, 97.0), 1)
                suggested_price = f"{round(price * 0.999, 3):.3f} ~ {round(price * 1.001, 3):.3f}"
                extra_warn = ""
                if watch.base_shares <= 0:
                    extra_warn = "（提示：需持有底仓方可先卖后买反T，可在卡片设置底仓股数）"
                elif single_side_regime == "单边强势·防卖飞":
                    extra_warn = "（强势日建议仅减半份做T仓，防主升卖飞）"
                guidance = (
                    f"📉【反T高抛机会】现价 {price:.3f} 高于分时均价 {vwap:.3f}（{vwap_diff:+.2f}%），"
                    f"分时RSI6={rsi6:.0f}、布林位 {boll_pos:.0f}%，自高点回落 -{pullback_high:.2f}% 出现滞涨拐头！"
                    f"建议高抛 {watch.t_lot_shares} 股底仓，回踩目标接回位 {pair_buy_px:.3f}（预计净降本 +{expected_net_spread:.2f}%）。{extra_warn}"
                )
            elif spike_score >= prep_threshold:
                signal_code = "PREPARE_SELL_T"
                signal_label = "接近高抛区 · 等滞涨防卖飞"
                action_verb = "准备高抛"
                urgency = "warn"
                confidence = round(_clamp(spike_score, 45.0, 75.0), 1)
                suggested_price = f"关注 {eff_sell_trigger:.3f} ~ {strong_sell_px:.3f}"
                guidance = (
                    f"⏳ 已进入高抛观察带（高于均价 {vwap_diff:+.2f}%，RSI6={rsi6:.0f}），"
                    f"{'当前属单边强势主升，切勿过早反T卖飞！' if single_side_regime == '单边强势·防卖飞' else '但短线仍在加速上冲，'}"
                    f"建议紧盯高点回撤与3分钟拐头信号，待滞涨后再动手高抛。"
                )

        # Default WAIT / RISK_HOLD guidance
        if signal_code == "WAIT":
            if single_side_regime == "单边强势·防卖飞" and watch.t_mode == "reverse":
                signal_code = "RISK_HOLD"
                signal_label = "单边强势 · 暂停反T防卖飞"
                action_verb = "风控观望"
                urgency = "normal"
                guidance = (
                    f"当前全天 {above_vwap_ratio:.0f}% 时间站稳分时均价 {vwap:.3f} 上方，属单边强趋势，"
                    f"已自动提高反T门槛防止卖飞主升浪；建议耐心持有底仓，等出现滞涨回落再考虑高抛。"
                )
            elif single_side_regime == "单边弱势·防接飞刀" and watch.t_mode == "positive":
                signal_code = "RISK_HOLD"
                signal_label = "单边弱势 · 暂停正T防飞刀"
                action_verb = "风控观望"
                urgency = "normal"
                guidance = (
                    f"当前全天受制于分时均价 {vwap:.3f} 下方（站稳仅 {above_vwap_ratio:.0f}%），属单边阴跌，"
                    f"已自动提高正T门槛防止越T越套；请耐心等待强放量企稳或底背离再出手。"
                )
            else:
                mode_lbl = {"both": "双向做T", "positive": "仅正T", "reverse": "仅反T"}.get(watch.t_mode, "双向做T")
                guidance = (
                    f"现价 {price:.3f} 围绕分时均价 {vwap:.3f}（{vwap_diff:+.2f}%）中枢震荡，未触及 {mode_lbl} 触发带。"
                    f"动态参考：低吸区 ≤ {eff_buy_trigger:.3f}，高抛区 ≥ {eff_sell_trigger:.3f}（14日ATR {base_atr:.2f}%，目标净差 ≥ {max(0.2, target_spread - round_trip_fee_pct):.2f}%）。"
                )

    return EtfTSignalItem(
        watch=watch,
        price=price,
        prev_close=prev_close,
        open_price=open_price,
        high=day_high,
        low=day_low,
        pct_chg=pct_chg,
        open_pct=open_pct,
        amplitude_pct=amplitude_pct,
        amount_yi=round(quote.amount_yi, 3),
        turnover_pct=round(quote.turnover_pct, 2),
        volume_ratio=round(quote.volume_ratio, 2),
        iopv=iopv,
        premium_pct=prem_pct,
        premium_status=prem_status,
        live_vwap=vwap,
        vwap_diff_pct=vwap_diff,
        vwap_zscore=vwap_z,
        intraday_boll_upper=m["intraday_boll_upper"],
        intraday_boll_mid=m["intraday_boll_mid"],
        intraday_boll_lower=m["intraday_boll_lower"],
        intraday_boll_pos_pct=boll_pos,
        intraday_rsi6=rsi6,
        intraday_rsi14=rsi14,
        mom_3m_pct=mom_3m,
        mom_5m_pct=mom_5m,
        pullback_from_high_pct=pullback_high,
        rebound_from_low_pct=rebound_low,
        above_vwap_ratio_pct=above_vwap_ratio,
        up_vol_ratio_pct=up_vol_ratio,
        intraday_divergence=divergence,
        single_side_regime=single_side_regime,
        t_suitability_score=t_suitability,
        levels=levels,
        signal_code=signal_code,
        signal_label=signal_label,
        action_verb=action_verb,
        urgency=urgency,
        confidence_score=confidence,
        guidance=guidance,
        suggested_price=suggested_price,
        expected_pair_price=expected_pair_price,
        expected_net_spread_pct=expected_net_spread,
        base_pnl_pct=base_pnl_pct,
        active_leg_spread_pct=active_spread,
        active_leg_net_pct=active_net,
        active_leg_est_profit_yuan=active_profit_yuan,
        projected_new_cost=projected_new_cost,
        checks=checks,
        intraday_points=m["intraday_points"],
        updated_at=now_str,
    )


def _simulate_etf_t_tick(
    items: list[EtfTWatchItem],
    sim_step: int,
) -> tuple[str, str, bool, bool, bool, list[IndexQuote], dict[str, EtfQuote], dict[str, list[MinuteBar]]]:
    """Synthesize 4 realistic intraday ETF做T scenarios for off-hours testing & demo.

    Step 1 (09:52): Sharp morning flush below VWAP & lower Bollinger + stabilization -> triggers BUY_T (正T低吸)
    Step 2 (10:48): Mid-morning pulse rally above VWAP & upper Bollinger + stall -> triggers CLOSE_LONG_T / SELL_T (反T高抛)
    Step 3 (13:45): Afternoon pullback with bullish divergence -> triggers CLOSE_SHORT_T / BUY_T (午后二次低吸)
    Step 4 (14:48): Tail close-out window -> triggers TAIL_CLOSE_T for any open leg & closing balance
    """
    step = ((max(1, sim_step) - 1) % 4) + 1
    configs = {
        1: ("上午主攻", "上午黄金做T窗 · 演练1/4(急跌企稳)", True, False, False, -0.58, -0.92, -1.05),
        2: ("上午主攻", "上午黄金做T窗 · 演练2/4(冲高滞涨)", True, False, False, 0.76, 1.48, 1.85),
        3: ("午后实操", "午后黄金做T窗 · 演练3/4(回踩背离)", True, False, False, -0.22, -0.45, -0.55),
        4: ("尾盘风控", "尾盘平T窗口 · 演练4/4(尾盘闭环)", True, False, True, 0.35, 0.62, 0.78),
    }
    phase, win_lbl, is_tr, is_open_turb, is_tail, sh_p, cyb_p, kc_p = configs[step]

    indices = [
        IndexQuote(code="sh000001", name="上证指数", price=round(3380.0 * (1 + sh_p / 100), 2), pct_chg=sh_p, amount_yi=3200.0 + step * 950.0),
        IndexQuote(code="sz399006", name="创业板指", price=round(2240.0 * (1 + cyb_p / 100), 2), pct_chg=cyb_p, amount_yi=2400.0 + step * 720.0),
        IndexQuote(code="sh000688", name="科创50", price=round(1040.0 * (1 + kc_p / 100), 2), pct_chg=kc_p, amount_yi=920.0 + step * 310.0),
    ]

    quotes: dict[str, EtfQuote] = {}
    minutes: dict[str, list[MinuteBar]] = {}

    for w in items:
        base = w.prev_close if w.prev_close > 0 else (w.base_cost if w.base_cost > 0 else 1.250)
        atr = _clamp(w.atr14_pct or 1.8, 1.0, 3.8)
        scale = atr / 1.8
        # Deterministic per-ETF variation (independent of watchlist order):
        # T+0 cross-border/gold ETFs (or codes ending in 3/6/9) lead with a morning spike (SELL_T) in Step 1,
        # while A-share equity ETFs lead with a morning flush + stabilization (BUY_T) in Step 1!
        alt = 2 if w.t0_eligible else (int(w.code[-1]) % 2)

        # Build realistic 1-min intraday trajectory up to current step
        pct_path: list[tuple[str, float]] = []
        # Segment 1: 09:30 -> 09:52 (first 10 bars anchor VWAP near flat, then sharp liquidity flush + 2-bar stabilization!)
        if alt == 2:
            # Make 3rd ETF show a morning pulse spike + stall for reverse-T variety in Step 1!
            seg1_raw = [
                -0.05, 0.02, 0.05, 0.00, 0.04, 0.08, 0.05, 0.02, 0.06, 0.12,
                0.42, 0.78, 1.12, 1.45, 1.72, 1.82, 1.68, 1.54,
            ]
        else:
            seg1_raw = [
                0.08, 0.05, 0.10, 0.06, 0.02, 0.04, 0.00, -0.04, -0.02, -0.08,
                -0.38, -0.74, -1.10, -1.42, -1.68, -1.78, -1.62, -1.48,
            ]
        for k, v in enumerate(seg1_raw):
            mm = 30 + k + (k // 4)
            pct_path.append((f"{9 + mm // 60:02d}{mm % 60:02d}", v * scale))

        if step >= 2:
            # Segment 2: 09:58 -> 10:48 (strong recovery & pulse rally above VWAP, then slight stall pullback)
            seg2_raw = [
                -1.10, -0.72, -0.35, 0.02, 0.25, 0.45, 0.65, 0.90, 1.18, 1.45,
                1.72, 1.98, 2.15, 2.22, 2.05, 1.90,
            ]
            if alt == 2:
                seg2_raw = [
                    1.20, 0.85, 0.48, 0.12, -0.15, -0.40, -0.65, -0.92, -1.18, -1.40,
                    -1.58, -1.72, -1.60, -1.45,
                ]
            for k, v in enumerate(seg2_raw):
                total_m = 60 + k * 3
                hh = 9 + total_m // 60
                mm = total_m % 60
                pct_path.append((f"{hh:02d}{mm:02d}", v * scale))

        if step >= 3:
            # Segment 3: 11:00 -> 13:45 (give back rally & drop into afternoon lower band with bounce)
            seg3_raw = [
                1.45, 1.05, 0.65, 0.28, -0.05, -0.35, -0.65, -0.95, -1.25, -1.52,
                -1.72, -1.80, -1.64, -1.48,
            ]
            for k, v in enumerate(seg3_raw):
                hh = 13 if k >= 5 else 11
                mm = (k - 5) * 4 if k >= 5 else k * 5
                pct_path.append((f"{hh:02d}{mm:02d}", v * scale))

        if step >= 4:
            # Segment 4: 13:50 -> 14:48 (gentle mean reversion into tail close window)
            seg4_raw = [-1.05, -0.75, -0.45, -0.20, 0.02, 0.15, 0.24, 0.30, 0.34, 0.26, 0.20, 0.16]
            for k, v in enumerate(seg4_raw):
                total_m = 50 + k * 5
                hh = 13 + total_m // 60
                mm = total_m % 60
                pct_path.append((f"{hh:02d}{mm:02d}", v * scale))

        # Construct MinuteBars & EtfQuote
        m_bars: list[MinuteBar] = []
        cum_vol = 0.0
        cum_amt = 0.0
        base_amt_yi = max(w.avg_amount_5d_yi, 3.0)
        step_amt_yuan = (base_amt_yi * 1e8 * (0.25 * step)) / max(len(pct_path), 1)
        all_px: list[float] = []
        for t_str, p_chg in pct_path:
            px = round(base * (1.0 + p_chg / 100.0), 3)
            all_px.append(px)
            cum_amt += step_amt_yuan
            cum_vol += step_amt_yuan / max(px * 100.0, 1.0)
            m_bars.append(
                MinuteBar(
                    time=t_str,
                    price=px,
                    cum_volume_hands=round(cum_vol, 1),
                    cum_amount=round(cum_amt, 1),
                )
            )

        cur_p = all_px[-1]
        cur_pct = round(((cur_p - base) / base) * 100.0, 2)
        prem = 0.12 if not w.t0_eligible else (1.35 if step == 2 else (-0.42 if step == 1 else 0.18))
        iopv = round(cur_p / (1.0 + prem / 100.0), 4)
        quotes[w.code] = EtfQuote(
            code=w.code,
            name=w.name,
            price=cur_p,
            prev_close=base,
            open_price=all_px[0],
            high=max(all_px),
            low=min(all_px),
            pct_chg=cur_pct,
            volume_hands=round(cum_vol, 1),
            amount_yi=round(cum_amt / 1e8, 3),
            turnover_pct=round(2.4 + step * 1.1, 2),
            volume_ratio=round(1.15 + 0.12 * step, 2),
            scale_yi=max(base_amt_yi * 15.0, 60.0),
            iopv=iopv,
            premium_pct=prem,
            timestamp=f"20261207{pct_path[-1][0]}00",
        )
        minutes[w.code] = m_bars

    return phase, win_lbl, is_tr, is_open_turb, is_tail, indices, quotes, minutes


class EtfTMonitorService:
    """Real-time ETF做T tracking service with ATR-adaptive signals, active T-leg pairing, alerts & webhook push."""

    def __init__(
        self,
        config: StrategyConfig,
        db: HunterDatabase,
        etf_provider: EtfDataProvider | None = None,
        index_provider: LiveMarketDataProvider | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.etf_provider = etf_provider or LiveEtfDataProvider(
            db=db,
            max_workers=min(config.app.max_workers, 12),
            timeout=config.app.request_timeout_sec,
        )
        self.index_provider = index_provider or LiveMarketDataProvider(config, db=db)
        self._last_signal_code: dict[str, str] = {}
        self._last_alert_ts: dict[str, float] = {}
        self._alert_cooldown_sec: int = 180

    def reset_state(self) -> None:
        self._last_signal_code.clear()
        self._last_alert_ts.clear()

    def _refresh_stale_daily_anchors(
        self,
        items: list[EtfTWatchItem],
        provider: EtfDataProvider,
        today_str: str,
    ) -> list[EtfTWatchItem]:
        stale = [w for w in items if w.anchors_date != today_str or w.atr14_pct <= 0]
        if not stale:
            return items
        try:
            daily_map = provider.fetch_daily_bars([w.code for w in stale], count=35)
        except Exception:
            return items
        updated: list[EtfTWatchItem] = []
        for w in stale:
            bars = daily_map.get(w.code) or []
            if not bars:
                continue
            anc = _compute_daily_anchors(bars, w.prev_close or w.base_cost or 1.0)
            w.atr14_pct = anc["atr14_pct"]
            w.ma5 = anc["ma5"]
            w.ma10 = anc["ma10"]
            w.ma20 = anc["ma20"]
            w.high_20d = anc["high_20d"]
            w.low_20d = anc["low_20d"]
            w.avg_amount_5d_yi = anc["avg_amount_5d_yi"]
            w.daily_trend = anc["daily_trend"]
            w.anchors_date = today_str
            updated.append(w)
        if updated:
            self.db.upsert_etf_t_watch_items(updated, replace_all=False)
        return items

    def open_t_leg(
        self,
        code: str,
        *,
        direction: str,
        price: float,
        shares: int | None = None,
    ) -> EtfTWatchItem:
        norm = _normalize_code(code)
        item = self.db.get_etf_t_watch_item(norm)
        if item is None:
            raise ValueError(f"做T跟踪池中未找到 {norm}")
        clean_dir = direction.strip().upper()
        if clean_dir not in ("LONG_T", "SHORT_T"):
            raise ValueError("direction 必须为 LONG_T（正T买入）或 SHORT_T（反T卖出）")
        px = round(float(price), 3)
        if px <= 0:
            raise ValueError("开仓做T成交价必须大于 0")
        sh = int(shares) if (shares and int(shares) > 0) else max(100, item.t_lot_shares)
        sh = max(100, (sh // 100) * 100)
        item.active_leg = clean_dir
        item.active_leg_price = px
        item.active_leg_shares = sh
        item.active_leg_time = datetime.now(CHINA_TZ).strftime("%H:%M:%S")
        self.db.upsert_etf_t_watch_items([item], replace_all=False)
        self._last_signal_code.pop(norm, None)
        return item

    def close_t_leg(
        self,
        code: str,
        *,
        close_price: float,
        update_base_cost: bool = True,
        note: str = "",
    ) -> tuple[EtfTWatchItem, EtfTTradeRecord]:
        norm = _normalize_code(code)
        item = self.db.get_etf_t_watch_item(norm)
        if item is None:
            raise ValueError(f"做T跟踪池中未找到 {norm}")
        if item.active_leg not in ("LONG_T", "SHORT_T") or item.active_leg_price <= 0:
            raise ValueError(f"{item.name}({norm}) 当前没有进行中的做T开仓单")
        c_px = round(float(close_price), 3)
        if c_px <= 0:
            raise ValueError("平仓做T成交价必须大于 0")

        now_cn = datetime.now(CHINA_TZ)
        sh = max(100, item.active_leg_shares or item.t_lot_shares)
        if item.active_leg == "LONG_T":
            direction_cn = "正T"
            buy_px = item.active_leg_price
            sell_px = c_px
            gross_pct = ((sell_px - buy_px) / buy_px) * 100.0
        else:
            direction_cn = "反T"
            sell_px = item.active_leg_price
            buy_px = c_px
            gross_pct = ((sell_px - buy_px) / sell_px) * 100.0

        fee_yuan = round((buy_px + sell_px) * sh * (item.fee_rate_bps / 10000.0), 2)
        net_profit = round((sell_px - buy_px) * sh - fee_yuan, 2)
        round_trip_fee_pct = (2.0 * item.fee_rate_bps) / 100.0
        net_pct = round(gross_pct - round_trip_fee_pct, 2)

        cost_delta = 0.0
        if item.base_shares > 0 and item.base_cost > 0:
            cost_delta = round(-(net_profit / item.base_shares), 4)
            if update_base_cost:
                item.base_cost = round(max(0.001, item.base_cost + cost_delta), 3)

        rec = EtfTTradeRecord(
            trade_id=f"etft_{norm}_{now_cn.strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:5]}",
            trade_date=now_cn.strftime("%Y-%m-%d"),
            code=norm,
            name=item.name,
            direction=direction_cn,
            buy_price=buy_px,
            sell_price=sell_px,
            shares=sh,
            gross_spread_pct=round(gross_pct, 2),
            net_spread_pct=net_pct,
            fee_yuan=fee_yuan,
            net_profit_yuan=net_profit,
            cost_delta=cost_delta,
            opened_at=item.active_leg_time,
            closed_at=now_cn.strftime("%H:%M:%S"),
            note=(note or "").strip(),
        )
        self.db.save_etf_t_trade(rec)

        item.active_leg = ""
        item.active_leg_price = 0.0
        item.active_leg_shares = 0
        item.active_leg_time = ""
        self.db.upsert_etf_t_watch_items([item], replace_all=False)
        self._last_signal_code.pop(norm, None)
        return item, rec

    def cancel_t_leg(self, code: str) -> EtfTWatchItem:
        norm = _normalize_code(code)
        item = self.db.get_etf_t_watch_item(norm)
        if item is None:
            raise ValueError(f"做T跟踪池中未找到 {norm}")
        item.active_leg = ""
        item.active_leg_price = 0.0
        item.active_leg_shares = 0
        item.active_leg_time = ""
        self.db.upsert_etf_t_watch_items([item], replace_all=False)
        self._last_signal_code.pop(norm, None)
        return item

    def _compute_today_summary(self, watch_items: list[EtfTWatchItem], today_str: str) -> dict[str, Any]:
        all_trades = self.db.list_etf_t_trades(limit=500)
        today_trades = [t for t in all_trades if t.trade_date == today_str]
        today_profit = round(sum(t.net_profit_yuan for t in today_trades), 2)
        today_wins = sum(1 for t in today_trades if t.net_profit_yuan > 0)
        today_win_rate = round((today_wins / len(today_trades)) * 100.0, 1) if today_trades else 0.0
        cum_profit = round(sum(t.net_profit_yuan for t in all_trades), 2)
        cum_wins = sum(1 for t in all_trades if t.net_profit_yuan > 0)
        cum_win_rate = round((cum_wins / len(all_trades)) * 100.0, 1) if all_trades else 0.0
        open_legs = sum(1 for w in watch_items if w.active_leg in ("LONG_T", "SHORT_T"))
        return {
            "today_count": len(today_trades),
            "today_profit_yuan": today_profit,
            "today_win_rate_pct": today_win_rate,
            "total_count": len(all_trades),
            "total_profit_yuan": cum_profit,
            "total_win_rate_pct": cum_win_rate,
            "open_legs": open_legs,
        }

    def tick(
        self,
        *,
        simulate: bool = False,
        sim_step: int = 1,
        source: str = "live",
        notify_webhook: bool = False,
    ) -> EtfTTickReport:
        now_cn = datetime.now(CHINA_TZ)
        now_str = now_cn.strftime("%Y-%m-%d %H:%M:%S")
        today_str = now_cn.strftime("%Y-%m-%d")
        watch_items = self.db.list_etf_t_watchlist()
        warnings: list[str] = []

        if not watch_items:
            phase, win_lbl, is_tr, _, _ = detect_etf_t_window(now_cn)
            return EtfTTickReport(
                tick_time=now_str,
                market_phase=phase,
                t_window_label=win_lbl,
                is_trading_time=is_tr,
                is_simulated=simulate,
                sim_step=sim_step if simulate else 0,
                recent_alerts=self.db.list_etf_t_alerts(limit=40),
                today_summary=self._compute_today_summary([], today_str),
                stats={"total": 0, "buy_t": 0, "sell_t": 0, "close_t": 0, "prepare": 0, "open_legs": 0, "t0_count": 0},
            )

        if simulate:
            phase, win_lbl, is_tr, is_open_turb, is_tail, indices, quotes, minutes = _simulate_etf_t_tick(
                watch_items, sim_step
            )
        else:
            phase, win_lbl, is_tr, is_open_turb, is_tail = detect_etf_t_window(now_cn)
            provider = MockEtfDataProvider() if source == "mock" else self.etf_provider
            codes = [w.code for w in watch_items]
            indices = []
            quotes = {}
            minutes = {}

            if source != "mock":
                try:
                    indices, _ = self.index_provider._fetch_indices_and_trade_date()
                except Exception as exc:
                    warnings.append(f"核心指数刷新失败: {exc}")
            try:
                quotes, detected_dt = provider.fetch_quotes_for_codes(codes)
                if detected_dt:
                    watch_items = self._refresh_stale_daily_anchors(watch_items, provider, detected_dt)
            except Exception as exc:
                warnings.append(f"ETF 实时行情与 IOPV 刷新失败: {exc}")
            try:
                minutes = provider.fetch_minute_bars(codes)
            except Exception as exc:
                warnings.append(f"ETF 分钟分时拉取失败: {exc}")

        signals: list[EtfTSignalItem] = []
        for w in watch_items:
            q = quotes.get(w.code)
            if q is None:
                continue
            # Keep ETF name synced if previously blank
            if q.name and (not w.name or w.name.startswith("ETF(")):
                w.name = q.name
            sig = evaluate_etf_t_signal(
                w,
                q,
                minutes.get(w.code, []),
                is_opening_turbulence=is_open_turb,
                is_tail_close_window=is_tail,
                now_str=now_str,
            )
            signals.append(sig)

        # Priority ordering: active T closure FIRST -> active buy/sell trigger -> prepare -> wait/risk
        priority = {
            "CLOSE_LONG_T": 0,
            "CLOSE_SHORT_T": 0,
            "TAIL_CLOSE_T": 1,
            "BUY_T": 2,
            "SELL_T": 2,
            "PREPARE_BUY_T": 3,
            "PREPARE_SELL_T": 3,
            "RISK_HOLD": 4,
            "WAIT": 5,
        }
        signals.sort(
            key=lambda s: (
                priority.get(s.signal_code, 9),
                0 if s.watch.active_leg else 1,
                -s.confidence_score,
                s.watch.code,
            )
        )

        # Detect meaningful transitions & rapid 3-min anomalies with cooldown deduplication
        now_ts = time.time()
        new_alerts: list[EtfTAlert] = []
        for sig in signals:
            code = sig.watch.code
            prev_sig = self._last_signal_code.get(code)
            self._last_signal_code[code] = sig.signal_code
            last_ts = self._last_alert_ts.get(code, 0.0)
            cooldown_ok = simulate or ((now_ts - last_ts) >= self._alert_cooldown_sec)

            should_alert = False
            severity = "info"
            title = f"{sig.watch.name} · 【{sig.action_verb}】{sig.signal_label}"

            if prev_sig != sig.signal_code:
                if sig.signal_code in ("CLOSE_LONG_T", "CLOSE_SHORT_T", "TAIL_CLOSE_T"):
                    should_alert, severity = True, "close"
                elif sig.signal_code == "BUY_T":
                    should_alert, severity = True, "buy"
                elif sig.signal_code == "SELL_T":
                    should_alert, severity = True, "sell"
                elif sig.signal_code in ("PREPARE_BUY_T", "PREPARE_SELL_T") and cooldown_ok:
                    should_alert, severity = True, "warn"
            elif cooldown_ok and abs(sig.mom_3m_pct) >= max(0.75, (sig.watch.atr14_pct or 1.6) * 0.45):
                should_alert = True
                severity = "sell" if sig.mom_3m_pct > 0 else "buy"
                direction_txt = "3分钟脉冲急拉" if sig.mom_3m_pct > 0 else "3分钟急跌砸盘"
                title = f"{sig.watch.name} · {direction_txt} {sig.mom_3m_pct:+.2f}%（留意做T拐点）"

            if should_alert:
                self._last_alert_ts[code] = now_ts
                new_alerts.append(
                    EtfTAlert(
                        alert_id=f"etft_{code}_{now_cn.strftime('%H%M%S')}_{uuid.uuid4().hex[:6]}",
                        timestamp=now_cn.strftime("%H:%M:%S"),
                        code=code,
                        name=sig.watch.name,
                        signal_code=sig.signal_code,
                        severity=severity,
                        title=title,
                        message=sig.guidance,
                        price=sig.price,
                        pct_chg=sig.pct_chg,
                        vwap_diff_pct=sig.vwap_diff_pct,
                    )
                )

        if new_alerts:
            self.db.save_etf_t_alerts(new_alerts)
            if notify_webhook:
                self._dispatch_webhooks(new_alerts, win_lbl)

        recent_alerts = self.db.list_etf_t_alerts(limit=40)
        return EtfTTickReport(
            tick_time=now_str,
            market_phase=phase,
            t_window_label=win_lbl,
            is_trading_time=is_tr,
            is_simulated=simulate,
            sim_step=sim_step if simulate else 0,
            indices=indices,
            items=signals,
            new_alerts=new_alerts,
            recent_alerts=recent_alerts,
            today_summary=self._compute_today_summary(watch_items, today_str),
            stats={
                "total": len(signals),
                "buy_t": sum(1 for x in signals if x.signal_code == "BUY_T"),
                "sell_t": sum(1 for x in signals if x.signal_code == "SELL_T"),
                "close_t": sum(1 for x in signals if x.signal_code in ("CLOSE_LONG_T", "CLOSE_SHORT_T", "TAIL_CLOSE_T")),
                "prepare": sum(1 for x in signals if x.signal_code in ("PREPARE_BUY_T", "PREPARE_SELL_T")),
                "open_legs": sum(1 for x in signals if x.watch.active_leg in ("LONG_T", "SHORT_T")),
                "t0_count": sum(1 for x in signals if x.watch.t0_eligible),
            },
            warnings=warnings,
        )

    def _dispatch_webhooks(self, alerts: list[EtfTAlert], window_label: str) -> None:
        import requests

        actionable = [a for a in alerts if a.severity in ("buy", "sell", "close", "warn")]
        if not actionable:
            return
        lines = [f"【ETF 做T即时时机提醒 · {window_label}】"]
        for a in actionable[:6]:
            lines.append(
                f"• [{a.timestamp}] {a.title} | 现价 {a.price:.3f}({a.pct_chg:+.2f}%, 偏离均价 {a.vwap_diff_pct:+.2f}%)：{a.message}"
            )
        text = "\n".join(lines)
        ncfg = self.config.notifications
        for url, body in [
            (ncfg.resolved_feishu(), {"msg_type": "text", "content": {"text": text}}),
            (ncfg.resolved_dingtalk(), {"msgtype": "text", "text": {"content": text}}),
            (ncfg.resolved_wecom(), {"msgtype": "text", "text": {"content": text}}),
        ]:
            if url:
                try:
                    requests.post(url, json=body, timeout=6)
                except Exception:
                    continue
