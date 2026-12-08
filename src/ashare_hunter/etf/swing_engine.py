from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import math
from typing import Any

from ashare_hunter.etf.models import (
    EtfCandidate,
    EtfMacroRegime,
    EtfPeerBrief,
    EtfQuote,
    EtfScanReport,
    EtfScoreBreakdown,
    EtfSectorConfig,
    EtfSectorDef,
    EtfSwingCheck,
    EtfSwingMetrics,
    EtfSwingPlan,
)
from ashare_hunter.ai.etf_macro_analyst import (
    analyze_etf_macro_and_logic,
    apply_macro_brief_to_report,
    infer_etf_risk_style,
)
from ashare_hunter.config import LlmConfig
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


def _compute_rsi_series(closes: list[float], period: int = 14) -> list[float]:
    """Return Wilder RSI(period) series aligned 1:1 with closes."""
    n = len(closes)
    if n == 0:
        return []
    if n < period + 1:
        return [50.0] * n

    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, n):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))

    series = [50.0] * n
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    if avg_loss == 0:
        series[period] = 100.0 if avg_gain > 0 else 50.0
    else:
        series[period] = round(100.0 - (100.0 / (1.0 + avg_gain / avg_loss)), 1)

    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        if avg_loss == 0:
            series[i + 1] = 100.0 if avg_gain > 0 else 50.0
        else:
            series[i + 1] = round(100.0 - (100.0 / (1.0 + avg_gain / avg_loss)), 1)
    return series


def _compute_rsi(closes: list[float], period: int = 14) -> float:
    series = _compute_rsi_series(closes, period)
    return series[-1] if series else 50.0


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


def _compute_weekly_trend(
    bars: list[DailyBar],
    price: float,
    ma60: float,
    ma60_slope: float,
) -> str:
    """Resample daily bars into ISO weekly candles to diagnose Weekly multi-timeframe structure."""
    weekly_map: dict[tuple[int, int], float] = {}
    for b in bars:
        if b.close <= 0 or len(b.date) < 10:
            continue
        try:
            dt = datetime.strptime(b.date[:10], "%Y-%m-%d")
            iso = dt.isocalendar()
            key = (iso[0], iso[1])
            weekly_map[key] = b.close
        except ValueError:
            continue

    w_closes = [weekly_map[k] for k in sorted(weekly_map.keys())]
    if len(w_closes) >= 12:
        w_ma5 = _sma(w_closes, 5)
        w_ma10 = _sma(w_closes, 10)
        w_ma10_prev = _sma(w_closes[:-2], 10) if len(w_closes) >= 12 else w_ma10
        w_slope = ((w_ma10 - w_ma10_prev) / w_ma10_prev * 100.0) if w_ma10_prev > 0 else 0.0

        w_ema6 = _ema_series(w_closes, 6)
        w_ema13 = _ema_series(w_closes, 13)
        w_dif = [a - b for a, b in zip(w_ema6, w_ema13)]
        w_dea = _ema_series(w_dif, 5)
        w_hist = (w_dif[-1] - w_dea[-1]) * 2.0
        w_prev_hist = (w_dif[-2] - w_dea[-2]) * 2.0 if len(w_dif) >= 2 else w_hist

        if price >= w_ma5 * 0.988 and w_ma5 >= w_ma10 * 0.992 and (w_slope >= -0.15 or w_dif[-1] >= w_dea[-1]):
            return "周线多头共振"
        if price < w_ma10 * 0.985 and w_ma5 < w_ma10 * 0.995 and w_slope < -0.35 and w_hist <= w_prev_hist:
            return "周线空头压制"
        if price < w_ma10 and (w_hist > w_prev_hist or (price >= w_ma5 * 0.99 and w_slope > -0.6)):
            return "周线筑底拐头"
        return "周线震荡"

    # Graceful fallback for short history
    if ma60 > 0 and price >= ma60 * 0.99 and ma60_slope >= -0.05:
        return "周线多头共振"
    if ma60 > 0 and price < ma60 * 0.96 and ma60_slope < -0.5:
        return "周线空头压制"
    return "周线震荡"


def _detect_rsi_macd_divergence(
    bars: list[DailyBar],
    rsi_series: list[float],
    dif_series: list[float],
    pos_60d: float,
) -> str:
    """Detect classic swing-window Daily RSI/MACD Bullish or Bearish Divergence."""
    n = len(bars)
    if n < 35 or len(rsi_series) != n or len(dif_series) != n:
        return ""

    prior_start = n - 35
    split = n - 12

    # 1. Bullish Divergence (⚡ 日线底背离): lower region, price tests/breaks prior low while RSI/MACD refuses to follow
    if pos_60d <= 46.0:
        i1 = min(range(prior_start, split), key=lambda idx: bars[idx].low)
        i2 = min(range(split, n), key=lambda idx: bars[idx].low)
        if bars[i1].low > 0 and bars[i2].low <= bars[i1].low * 1.012:
            rsi_div = rsi_series[i2] >= rsi_series[i1] + 3.5 and rsi_series[i1] <= 42.0
            macd_div = dif_series[i2] > dif_series[i1] and dif_series[i1] < 0 and rsi_series[i2] >= rsi_series[i1] + 1.5
            not_crashing = bars[-1].close >= bars[i2].low * 0.995
            if (rsi_div or macd_div) and not_crashing:
                return "⚡ 日线底背离"

    # 2. Bearish Divergence (⚠️ 日线顶背离): upper region, price tests/makes new high while RSI/MACD fades
    if pos_60d >= 72.0:
        j1 = max(range(prior_start, split), key=lambda idx: bars[idx].high)
        j2 = max(range(split, n), key=lambda idx: bars[idx].high)
        if bars[j1].high > 0 and bars[j2].high >= bars[j1].high * 0.992:
            rsi_div = rsi_series[j2] <= rsi_series[j1] - 4.5 and rsi_series[j1] >= 62.0
            macd_div = (
                dif_series[j1] > 0
                and dif_series[j2] < dif_series[j1] * 0.88
                and rsi_series[j2] <= rsi_series[j1] - 2.0
            )
            if rsi_div or macd_div:
                return "⚠️ 日线顶背离"

    return ""


def _classify_premium_status(premium_pct: float) -> str:
    if premium_pct >= 3.0:
        return "严重溢价警戒"
    if premium_pct >= 1.5:
        return "溢价偏高"
    if premium_pct <= -0.45:
        return "场内折价垫"
    return "折溢价正常"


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


_DYNAMIC_EXCLUDE_WORDS = (
    "增强",
    "上证指数",
    "上证180",
    "上证380",
    "中证800",
    "深证",
    "创业板50",
    "中证A50",
    "价值",
    "成长",
    "质量",
    "ESG",
    "央企",
    "国企",
    "基准",
)


def _normalize_etf_theme_stem(name: str) -> str:
    """Strip fund manager suffix after 'ETF' (e.g. '卫星ETF永赢' -> '卫星ETF') to group same-theme ETFs."""
    s = name.strip()
    idx = s.upper().find("ETF")
    if idx > 0:
        return s[: idx + 3]
    return s


def discover_dynamic_hot_etfs(
    quotes: dict[str, EtfQuote],
    config: EtfSectorConfig,
    existing_codes: set[str],
) -> list[tuple[EtfSectorDef, EtfQuote, list[EtfPeerBrief], int]]:
    """Full-Market Dark-Horse Radar: auto-discover top uncovered thematic ETFs (#1 scale per stem) outside fixed sectors."""
    max_picks = max(0, int(config.etf.dynamic_radar_max))
    if max_picks == 0:
        return []

    min_scale = float(config.etf.dynamic_radar_min_scale_yi)
    min_amt = float(config.etf.dynamic_radar_min_amount_yi)

    # Group all unmatched, non-bond/non-money, thematic ETFs by normalized theme stem
    by_stem: dict[str, list[EtfQuote]] = {}
    for q in quotes.values():
        if q.code in existing_codes or q.price <= 0:
            continue
        if q.scale_yi < min_scale or q.amount_yi < min_amt:
            continue
        if any(w in q.name for w in GLOBAL_EXCLUDED_ETF_WORDS):
            continue
        if any(w in q.name for w in _DYNAMIC_EXCLUDE_WORDS):
            continue
        # Skip peers that already belong to any configured core sector (they already have a #1 leader!)
        if any(_matches_sector(q, sec) for sec in config.sectors):
            continue
        stem = _normalize_etf_theme_stem(q.name)
        if not stem:
            continue
        by_stem.setdefault(stem, []).append(q)

    ranked_groups: list[tuple[float, str, EtfQuote, list[EtfPeerBrief], int]] = []
    for stem, peers in by_stem.items():
        peers.sort(key=lambda x: (x.scale_yi, x.amount_yi), reverse=True)
        king = peers[0]
        # Balanced discovery score: real institutional scale + active liquidity + positive momentum
        # (never pure 1-minute tiny-ETF spike; requires >= 12亿 scale and >= 1亿 turnover)
        disc_score = (
            min(king.scale_yi, 160.0) * 0.35
            + min(king.amount_yi, 40.0) * 1.35
            + max(-2.0, min(king.pct_chg, 8.0)) * 4.5
        )
        top_peers = [
            EtfPeerBrief(code=p.code, name=p.name, scale_yi=p.scale_yi, amount_yi=round(p.amount_yi, 2))
            for p in peers[:3]
        ]
        ranked_groups.append((disc_score, stem, king, top_peers, len(peers)))

    ranked_groups.sort(key=lambda x: x[0], reverse=True)
    discovered: list[tuple[EtfSectorDef, EtfQuote, list[EtfPeerBrief], int]] = []
    for _, stem, king, top_peers, peer_cnt in ranked_groups[:max_picks]:
        label = stem[:-3] if stem.upper().endswith("ETF") and len(stem) > 3 else stem
        sec = EtfSectorDef(
            id=f"radar_{king.code}",
            name=f"{label}(黑马)",
            category="市场黑马发现",
            seed_codes=[king.code],
        )
        discovered.append((sec, king, top_peers, peer_cnt))
    return discovered


def _estimate_intraday_vol_scale(quote: EtfQuote, minute_bars: list[MinuteBar]) -> float:
    """Project live intraday cumulative ETF volume to full-day equivalent using empirical A-share U-shaped curve.

    Returns 1.0 after close (>=14:55), on historical/mock snapshots, or if intraday clock cannot be determined.
    Prevents 10:30/11:30 scans from falsely labeling surging ETFs as '健康缩量 (0.4x)'!
    """
    hhmm = 0
    # Prefer live minute bar last timestamp if present; fallback to Tencent quote timestamp (YYYYMMDDHHMMSS)
    if minute_bars:
        last_t = str(minute_bars[-1].time or "").replace(":", "")[:4]
        if last_t.isdigit():
            hhmm = int(last_t)
    elif len(quote.timestamp) >= 12 and quote.timestamp[:12].isdigit():
        hhmm = int(quote.timestamp[8:12])

    if hhmm < 932 or hhmm >= 1455:
        return 1.0

    hh, mm = divmod(hhmm, 100)
    if mm >= 60:
        return 1.0
    total_min = hh * 60 + mm
    if total_min < 9 * 60 + 30:
        return 1.0
    if total_min <= 11 * 60 + 30:
        elapsed = total_min - (9 * 60 + 30)
    elif total_min < 13 * 60:
        elapsed = 120
    else:
        elapsed = 120 + min(total_min - 13 * 60, 120)

    # Empirical A-share U-shaped cumulative daily volume profile
    if elapsed <= 30:
        frac = 0.02 + (elapsed / 30.0) * 0.22        # 09:30 -> 10:00: 2%..24%
    elif elapsed <= 120:
        frac = 0.24 + ((elapsed - 30) / 90.0) * 0.31  # 10:00 -> 11:30: 24%..55%
    elif elapsed <= 210:
        frac = 0.55 + ((elapsed - 120) / 90.0) * 0.27 # 13:00 -> 14:30: 55%..82%
    else:
        frac = 0.82 + ((elapsed - 210) / 30.0) * 0.18 # 14:30 -> 15:00: 82%..100%

    frac = max(frac, 0.22)  # Cap projection at <= 4.55x to prevent 09:32 spikes distorting volume ratios
    return round(min(1.0 / frac, 4.55), 3)


def compute_etf_swing_metrics(
    quote: EtfQuote,
    daily_bars: list[DailyBar],
    minute_bars: list[MinuteBar],
    hs300_ret_20d: float = 0.0,
    hs300_ret_5d: float = 0.0,
    share_flow: tuple[float, float, str] = (0.0, 0.0, ""),
) -> EtfSwingMetrics:
    """Compute Daily×Weekly trend, RSI/MACD divergence, Bollinger squeeze, IOPV premium, 5d share flow & volume profile."""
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

    # MA20 slope over past 5 trading days & MA60 slope over past 10 trading days
    ma20_prev5 = _sma(closes[:-5], 20) if len(closes) >= 25 else ma20
    ma20_slope = round(((ma20 - ma20_prev5) / ma20_prev5) * 100.0, 2) if ma20_prev5 > 0 else 0.0
    ma60_prev10 = _sma(closes[:-10], 60) if len(closes) >= 70 else ma60
    ma60_slope = round(((ma60 - ma60_prev10) / ma60_prev10) * 100.0, 2) if ma60_prev10 > 0 else 0.0

    # Multi-timeframe Weekly Trend from 120 daily bars
    weekly_trend = _compute_weekly_trend(bars, price, ma60, ma60_slope)

    # Returns (5d / 20d / 60d) & RS Acceleration
    def _ret(n: int) -> float:
        if len(closes) > n and closes[-(n + 1)] > 0:
            return round(((closes[-1] - closes[-(n + 1)]) / closes[-(n + 1)]) * 100.0, 2)
        return 0.0

    ret_5d = _ret(5)
    ret_20d = _ret(20)
    ret_60d = _ret(60)
    rs_vs_hs300_5d = round(ret_5d - hs300_ret_5d, 2)
    rs_vs_hs300_20d = round(ret_20d - hs300_ret_20d, 2)
    rs_accel_pct = round(rs_vs_hs300_5d - (rs_vs_hs300_20d / 4.0), 2)

    # RSI(14) full series
    rsi_series = _compute_rsi_series(closes, 14)
    rsi14 = rsi_series[-1] if rsi_series else 50.0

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

    # Bollinger Bands (20, 2) + 60-day Bollinger Squeeze detection
    w20 = closes[-20:] if len(closes) >= 20 else closes
    boll_mid = sum(w20) / len(w20)
    variance = sum((x - boll_mid) ** 2 for x in w20) / max(len(w20), 1)
    std20 = math.sqrt(variance)
    boll_upper = round(boll_mid + 2.0 * std20, 3)
    boll_lower = round(max(boll_mid - 2.0 * std20, 0.01), 3)
    boll_mid = round(boll_mid, 3)
    boll_span = max(boll_upper - boll_lower, 0.001)
    boll_pos = round(_clamp(((price - boll_lower) / boll_span) * 100.0, -10.0, 110.0), 1)

    boll_squeeze = False
    if len(closes) >= 40 and boll_mid > 0:
        bws: list[float] = []
        bw_start = max(19, len(closes) - 60)
        for idx in range(bw_start, len(closes)):
            sub = closes[idx - 19 : idx + 1]
            m_sub = sum(sub) / len(sub)
            if m_sub <= 0:
                continue
            sd_sub = math.sqrt(sum((x - m_sub) ** 2 for x in sub) / len(sub))
            bws.append((4.0 * sd_sub / m_sub) * 100.0)
        if len(bws) >= 15:
            cur_bw = bws[-1]
            sorted_bws = sorted(bws)
            pct20 = sorted_bws[max(0, int(len(sorted_bws) * 0.20) - 1)]
            if cur_bw <= pct20 and cur_bw <= 11.5:
                boll_squeeze = True

    # 60-day box position
    box60 = bars[-60:] if len(bars) >= 60 else bars
    high_60d = round(max(b.high for b in box60), 3)
    low_60d = round(min(b.low for b in box60), 3)
    box_span = max(high_60d - low_60d, 0.001)
    pos_60d = round(_clamp(((price - low_60d) / box_span) * 100.0, 0.0, 100.0), 1)

    # RSI / MACD Divergence
    divergence_signal = _detect_rsi_macd_divergence(bars, rsi_series, dif_series, pos_60d)

    # ATR(14)%
    atr14_pct = _compute_atr_pct(bars, price, 14)

    # IOPV real-time premium/discount
    iopv = round(quote.iopv, 4) if quote.iopv > 0 else 0.0
    premium_pct = round(quote.premium_pct, 2)
    if premium_pct == 0.0 and iopv > 0 and price > 0:
        premium_pct = round(((price - iopv) / iopv) * 100.0, 2)
    premium_status = _classify_premium_status(premium_pct)

    # 5-day official share creation/redemption net flow
    sf_flow_yi, sf_chg_pct, sf_label = share_flow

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

    # Volume ratios (vs prev 1d, 5d, 20d) with realistic intraday U-shaped full-day volume projection
    raw_cur_vol = quote.volume_hands if quote.volume_hands > 0 else (vols[-1] if vols else 0.0)
    intraday_vol_scale = _estimate_intraday_vol_scale(quote, minute_bars)
    cur_vol = raw_cur_vol * intraday_vol_scale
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

    # Detect Bottom Reversal (左转右启动): depressed in past 15d, now reclaiming MA5 & MA10 on volume!
    recent_low_15 = min(closes[-15:]) if len(closes) >= 15 else min(closes)
    is_bottom_reversal_struct = (
        pos_60d <= 52.0
        and (recent_low_15 <= ma20 * 0.985 or divergence_signal == "⚡ 日线底背离")
        and price >= ma5 * 1.002
        and price >= ma10 * 0.995
        and quote.pct_chg >= 1.2
        and vol_ratio_5d >= 1.20
        and macd_signal in ("金叉走强", "红柱放大", "绿柱缩短")
    )

    if premium_pct >= 3.0:
        reversal_tag = "🚨 严重高溢价陷阱"
    elif is_bottom_reversal_struct:
        reversal_tag = "🔥 底部转强(左转右)"
    elif divergence_signal:
        reversal_tag = divergence_signal
    elif boll_squeeze:
        reversal_tag = "💥 布林收口变盘"
    else:
        reversal_tag = ""

    # Trend state label
    if price >= ma20 and ma20_slope > 0.2 and (rsi14 >= 72.0 or bias_ma20 >= 7.5):
        trend_state = "高位钝化"
    elif price >= ma20 * 0.99 and ma20 >= ma60 * 0.985 and ma20_slope >= -0.1:
        trend_state = "多头上升"
    elif price < ma20 * 0.985 and ma20_slope < -0.35 and rsi14 < 42.0:
        trend_state = "空头下行"
    elif pos_60d <= 35.0 and (macd_signal in ("绿柱缩短", "金叉走强") or divergence_signal == "⚡ 日线底背离"):
        trend_state = "震荡筑底"
    else:
        trend_state = "震荡整理"

    # Build compact 60-day chart series (close + rolling MA20 + Boll upper/lower)
    daily_series: list[dict[str, float | str]] = []
    start_idx = max(0, len(bars) - 60)
    for i in range(start_idx, len(bars)):
        sub = closes[max(0, i - 19) : i + 1]
        m_val = sum(sub) / len(sub)
        sd = math.sqrt(sum((x - m_val) ** 2 for x in sub) / max(len(sub), 1))
        daily_series.append(
            {
                "d": bars[i].date[5:],  # MM-DD
                "c": round(bars[i].close, 3),
                "m20": round(m_val, 3),
                "up": round(m_val + 2.0 * sd, 3),
                "lo": round(max(m_val - 2.0 * sd, 0.01), 3),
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
        ma60_slope_pct=ma60_slope,
        weekly_trend=weekly_trend,
        trend_state=trend_state,
        ret_5d_pct=ret_5d,
        ret_20d_pct=ret_20d,
        ret_60d_pct=ret_60d,
        rs_vs_hs300_5d=rs_vs_hs300_5d,
        rs_vs_hs300_20d=rs_vs_hs300_20d,
        rs_accel_pct=rs_accel_pct,
        rsi14=rsi14,
        macd_dif=dif,
        macd_dea=dea,
        macd_hist=hist,
        macd_signal=macd_signal,
        divergence_signal=divergence_signal,
        boll_upper=boll_upper,
        boll_mid=boll_mid,
        boll_lower=boll_lower,
        boll_pos_pct=boll_pos,
        boll_squeeze=boll_squeeze,
        pos_60d_pct=pos_60d,
        high_60d=high_60d,
        low_60d=low_60d,
        atr14_pct=atr14_pct,
        iopv=iopv,
        premium_pct=premium_pct,
        premium_status=premium_status,
        share_flow_5d_yi=sf_flow_yi,
        share_chg_5d_pct=sf_chg_pct,
        share_flow_label=sf_label,
        reversal_tag=reversal_tag,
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


def compute_macro_risk_regime(
    resolved_with_metrics: list[tuple[EtfSectorDef, EtfQuote, list[EtfPeerBrief], int, EtfSwingMetrics]],
    *,
    breadth_above_ma20_pct: float,
    hs300_ret_5d: float,
    hs300_ret_20d: float,
    bond_30y_bars: list[DailyBar],
) -> EtfMacroRegime:
    """Compute Cross-Asset Market Risk Appetite Gauge (30Y Treasury vs Equity + Growth/Value + Small/Large + Global)."""
    by_id = {sec.id: m for sec, _, _, _, m in resolved_with_metrics}

    def _avg_metric(ids: tuple[str, ...], attr: str) -> float:
        vals = [float(getattr(by_id[i], attr)) for i in ids if i in by_id]
        return round(sum(vals) / len(vals), 2) if vals else 0.0

    # 1. 30Y Treasury Bond ETF (511090) — Equity-Bond Seesaw
    bond_5d = 0.0
    bond_20d = 0.0
    if len(bond_30y_bars) > 5 and bond_30y_bars[-6].close > 0:
        bond_5d = round(((bond_30y_bars[-1].close - bond_30y_bars[-6].close) / bond_30y_bars[-6].close) * 100.0, 2)
    if len(bond_30y_bars) > 20 and bond_30y_bars[-21].close > 0:
        bond_20d = round(((bond_30y_bars[-1].close - bond_30y_bars[-21].close) / bond_30y_bars[-21].close) * 100.0, 2)

    if bond_5d >= 0.45 and hs300_ret_5d <= -0.3:
        eb_sig = "债强股弱(Risk-Off避险)"
    elif bond_5d <= -0.35 and hs300_ret_5d >= 0.3:
        eb_sig = "股强债弱(Risk-On进攻)"
    elif bond_5d >= 0.25 and hs300_ret_5d >= 0.5:
        eb_sig = "股债双强(宽流动性)"
    else:
        eb_sig = "股债中性"

    # 2. Style Spreads: Growth vs Dividend/Value, Small-Cap vs Large-Cap
    growth_5d = _avg_metric(("kc50", "cyb", "kc100"), "ret_5d_pct")
    growth_20d = _avg_metric(("kc50", "cyb", "kc100"), "ret_20d_pct")
    value_5d = _avg_metric(("dividend", "bank"), "ret_5d_pct")
    value_20d = _avg_metric(("dividend", "bank"), "ret_20d_pct")
    gv_5d = round(growth_5d - value_5d, 2)
    gv_20d = round(growth_20d - value_20d, 2)

    small_20d = _avg_metric(("zz1000", "zz2000", "kc100"), "ret_20d_pct")
    large_20d = _avg_metric(("hs300", "sz50"), "ret_20d_pct")
    sl_20d = round(small_20d - large_20d, 2)

    gold_20d = _avg_metric(("gold",), "ret_20d_pct")
    hstech_20d = _avg_metric(("hstech",), "ret_20d_pct")
    nasdaq_20d = _avg_metric(("nasdaq100",), "ret_20d_pct")

    # 3. Composite Risk Appetite Score (0-100)
    score = 50.0
    score += _clamp((breadth_above_ma20_pct - 50.0) * 0.45, -18.0, 18.0)
    score += _clamp(gv_20d * 1.2 + gv_5d * 1.5, -14.0, 14.0)
    score += _clamp(sl_20d * 1.0, -8.0, 8.0)
    if eb_sig == "股强债弱(Risk-On进攻)":
        score += 7.0
    elif eb_sig == "股债双强(宽流动性)":
        score += 4.0
    elif eb_sig == "债强股弱(Risk-Off避险)":
        score -= 9.0
    score += _clamp((hstech_20d * 0.5 + nasdaq_20d * 0.5) * 0.7, -6.0, 6.0)
    if gold_20d >= 5.0 and hs300_ret_20d < 0:
        score -= 4.0
    score = round(_clamp(score, 10.0, 95.0), 1)

    if score >= 65.0:
        label = "进攻风险偏好(Risk-On)"
    elif score >= 42.0:
        label = "结构轮动均衡"
    else:
        label = "防御避险偏好(Risk-Off)"

    # Dominant style classification
    if gv_20d >= 2.5 and sl_20d >= 2.0:
        dom_style = "中小盘高弹性成长"
    elif gv_20d >= 2.5 or (gv_5d >= 2.0 and score >= 60.0):
        dom_style = "科技成长进攻"
    elif gv_20d <= -2.5 or (eb_sig == "债强股弱(Risk-Off避险)" and score < 46.0):
        dom_style = "红利避险防御"
    elif sl_20d <= -2.5:
        dom_style = "大盘核心权重"
    else:
        dom_style = "哑铃结构轮动"

    if score >= 65.0:
        alloc = "风险偏好顺风（建议 进攻成长 50% + 顺周期/弹性黑马 30% + 红利/黄金底仓 20%）：主攻高景气科技/成长右侧波段。"
    elif score >= 42.0:
        alloc = "哑铃结构均衡（建议 核心主线进攻 40% + 景气反转周期 30% + 红利/黄金防御 30%）：严选有机构净申购支撑的真主线，忌追纯技术反抽。"
    else:
        alloc = "防御避险优先（建议 红利低波/黄金防御 50% + 宽基/景气底背离轻仓 20% + 现金 30%）：严控高弹性科技右侧追涨，耐心等风偏回暖。"

    summary = (
        f"全市场风险偏好 {score:.0f}/100【{label}】· 主导风格「{dom_style}」"
        f"（{eb_sig} · 成长vs红利20日 {gv_20d:+.1f}% · 中小盘vs大盘20日 {sl_20d:+.1f}% · 黄金20日 {gold_20d:+.1f}%）"
    )
    return EtfMacroRegime(
        risk_appetite_score=score,
        risk_appetite_label=label,
        dominant_style=dom_style,
        bond_30y_ret_5d=bond_5d,
        bond_30y_ret_20d=bond_20d,
        equity_bond_signal=eb_sig,
        growth_vs_value_5d=gv_5d,
        growth_vs_value_20d=gv_20d,
        small_vs_large_20d=sl_20d,
        gold_ret_20d=gold_20d,
        hstech_ret_20d=hstech_20d,
        nasdaq_ret_20d=nasdaq_20d,
        style_summary=summary,
        allocation_hint=alloc,
    )


def evaluate_etf_swing_plan(
    quote: EtfQuote,
    m: EtfSwingMetrics,
    *,
    breadth_above_ma20_pct: float = 50.0,
    national_team_stance: str = "",
    macro_regime: EtfMacroRegime | None = None,
    risk_style: str = "均衡宽基",
) -> tuple[EtfSwingPlan, EtfScoreBreakdown, list[str], list[str]]:
    """Generate dual-mode ETF swing plan with IOPV guard, 5d share flow, Weekly×Daily resonance, Macro Risk-Appetite fit & sell guidance."""
    p = quote.price
    atr_abs = max(p * (m.atr14_pct / 100.0), p * 0.01)
    reasons: list[str] = []
    risks: list[str] = []

    # ------------------------------------------------------------------
    # 1. Sub-scores (0-100): Right-Side Trend, Left-Side Value/Position, Volume & Flow
    # ------------------------------------------------------------------
    trend_base = 42.0
    if p >= m.ma20:
        trend_base += 15.0
    if m.ma5 >= m.ma10 >= m.ma20 * 0.995:
        trend_base += 12.0
        reasons.append("均线多头排列（MA5 ≥ MA10 ≥ MA20）")
    if m.ma20_slope_pct > 0.2:
        trend_base += min(m.ma20_slope_pct * 4.0, 12.0)
    elif m.ma20_slope_pct < -0.5:
        trend_base -= min(abs(m.ma20_slope_pct) * 4.5, 22.0)

    if m.weekly_trend == "周线多头共振":
        trend_base += 8.0
        reasons.append("日周双周期多头共振，大趋势顺风托举")
    elif m.weekly_trend == "周线筑底拐头":
        trend_base += 4.0
    elif m.weekly_trend == "周线空头压制":
        trend_base -= 10.0
        risks.append("周线仍处空头压制，日线反抽仅按轻仓博弈对待")

    if m.macd_signal in ("金叉走强", "红柱放大"):
        trend_base += 9.0
        reasons.append(f"MACD {m.macd_signal}")
    elif m.macd_signal == "绿柱缩短":
        trend_base += 4.0
    elif m.macd_signal == "死叉偏弱":
        trend_base -= 8.0

    trend_base += _clamp(m.rs_vs_hs300_20d * 1.3, -12.0, 14.0)
    if m.rs_vs_hs300_20d >= 3.0:
        reasons.append(f"近20日跑赢沪深300 +{m.rs_vs_hs300_20d:.1f}%")
    if m.rs_accel_pct >= 1.5:
        trend_base += 4.0
        reasons.append(f"近5日相对强弱加速（+{m.rs_accel_pct:.1f}%），主线资金正在聚焦")
    trend_score = round(_clamp(trend_base), 1)

    # Value & Position Score (左侧位置/赔率 + 背离 + IOPV 折溢价)
    pos_score = 50.0
    if m.pos_60d_pct <= 25.0:
        pos_score += 26.0
        reasons.append(f"处于近60日箱体低位区间（分位 {m.pos_60d_pct:.0f}%）")
    elif m.pos_60d_pct <= 45.0:
        pos_score += 17.0
    elif m.pos_60d_pct <= 70.0:
        pos_score += 7.0
    elif m.pos_60d_pct >= 88.0:
        pos_score -= 22.0
        risks.append(f"处于近60日高位（{m.pos_60d_pct:.0f}%），谨防波段回撤")

    if m.rsi14 <= 35.0:
        pos_score += 20.0
        reasons.append(f"RSI(14)={m.rsi14:.1f} 进入超卖区，具备左侧修复赔率")
    elif 42.0 <= m.rsi14 <= 64.0:
        pos_score += 12.0
    elif m.rsi14 >= 74.0:
        pos_score -= 24.0
        risks.append(f"RSI(14)={m.rsi14:.1f} 短线过热，不宜追高")

    if -2.0 <= m.bias_ma20_pct <= 3.5:
        pos_score += 9.0
    elif m.bias_ma20_pct >= 7.5:
        pos_score -= 16.0
        risks.append(f"偏离20日均线 +{m.bias_ma20_pct:.1f}%，乖离偏大")

    if m.divergence_signal == "⚡ 日线底背离":
        pos_score += 12.0
        reasons.append("出现日线 RSI/MACD 底背离，底部反转胜率显著抬升")
    elif m.divergence_signal == "⚠️ 日线顶背离":
        pos_score -= 16.0
        risks.append("出现日线 RSI/MACD 顶背离，量能动能衰减需警惕见顶回落")

    if m.boll_squeeze:
        pos_score += 4.0
        reasons.append("布林带极致收口，即将迎来波段方向变盘窗口")

    if m.premium_pct >= 3.0:
        pos_score -= 28.0
        risks.append(
            f"场内严重高溢价 +{m.premium_pct:.2f}%（实时参考净值 IOPV={m.iopv:.4f}），严禁高位接盘溢价泡沫"
        )
    elif m.premium_pct >= 1.5:
        pos_score -= 12.0
        risks.append(f"场内溢价偏高 +{m.premium_pct:.2f}%，压缩安全垫，严禁追高")
    elif m.premium_pct <= -0.45:
        pos_score += 6.0
        reasons.append(f"场内出现折价 {m.premium_pct:.2f}%，具备净值回归安全垫")

    value_pos_score = round(_clamp(pos_score), 1)

    # Volume, Liquidity & Official Share Creation/Redemption Score
    vol_score = 54.0
    if quote.amount_yi >= 10.0:
        vol_score += 13.0
    elif quote.amount_yi >= 3.0:
        vol_score += 7.0
    if m.volume_grade == "健康放量":
        vol_score += 16.0
        reasons.append(f"量能健康放大（5日均量 {m.vol_ratio_5d:.2f}x，进攻量 {m.up_vol_ratio_pct:.0f}%）")
    elif m.volume_grade == "健康缩量":
        vol_score += 9.0
        reasons.append(f"温和缩量整理（5日均量 {m.vol_ratio_5d:.2f}x），抛压较轻")
    elif m.volume_grade == "温和放量":
        vol_score += 9.0
    elif m.volume_grade == "放量滞涨":
        vol_score -= 16.0
        risks.append("高位放量滞涨，警惕阶段性派发")
    elif m.volume_grade == "放量破位":
        vol_score -= 22.0
        risks.append("放量下跌破位，严禁盲目接飞刀")

    if m.share_flow_label == "机构大举申购":
        vol_score += 12.0
        reasons.append(f"近5日官方份额净申购 {m.share_flow_5d_yi:+.1f} 亿（{m.share_chg_5d_pct:+.1f}%），机构真金白银加仓")
    elif m.share_flow_label == "温和净申购":
        vol_score += 6.0
        reasons.append(f"近5日份额温和净申购 {m.share_flow_5d_yi:+.1f} 亿，资金稳步承接")
    elif m.share_flow_label == "资金大举赎回":
        vol_score -= 14.0
        risks.append(f"近5日官方份额净赎回 {m.share_flow_5d_yi:+.1f} 亿（{m.share_chg_5d_pct:+.1f}%），警惕机构逢高/破位撤离")
    elif m.share_flow_label == "温和净赎回":
        vol_score -= 5.0

    volume_score = round(_clamp(vol_score), 1)

    # ------------------------------------------------------------------
    # 2. Dual-Mode + Reversal + IOPV Hard Veto + Breakdown Clear-Out Classification
    # ------------------------------------------------------------------
    signal_side = "持有观望"
    signal_label = "震荡观察"
    action_verb = "观望等待"
    actionable = False

    is_severe_premium = m.premium_pct >= 3.0
    is_bear_div_top = (
        m.divergence_signal == "⚠️ 日线顶背离"
        and m.pos_60d_pct >= 76.0
        and (m.rsi14 >= 62.0 or m.share_flow_label in ("温和净赎回", "资金大举赎回"))
    )
    is_high_redemption_top = (
        m.pos_60d_pct >= 84.0
        and m.share_flow_label == "资金大举赎回"
        and m.rsi14 >= 64.0
    )
    is_overheated = (
        (m.pos_60d_pct >= 88.0 and (m.rsi14 >= 72.0 or m.bias_ma20_pct >= 7.5))
        or (m.rsi14 >= 76.0)
        or (m.boll_pos_pct >= 98.0 and m.volume_grade == "放量滞涨")
        or is_bear_div_top
        or is_high_redemption_top
    )
    is_falling_knife = (
        m.ret_20d_pct <= -12.0
        and m.ma20_slope_pct <= -1.8
        and m.macd_signal == "死叉偏弱"
        and p < m.ma5 * 0.992
    )
    if is_falling_knife:
        risks.append(f"近20日深度阴跌 ({m.ret_20d_pct:.1f}%) 且 MACD 死叉未站回 MA5，严防基本面/趋势破位接飞刀")

    is_bottom_reversal = (
        not is_severe_premium
        and not is_overheated
        and not is_falling_knife
        and (
            m.reversal_tag == "🔥 底部转强(左转右)"
            or (
                m.pos_60d_pct <= 48.0
                and m.divergence_signal == "⚡ 日线底背离"
                and p >= m.ma5 * 1.001
                and m.vol_ratio_5d >= 1.15
                and quote.pct_chg >= 0.8
            )
        )
    )
    is_right_pullback = (
        not is_severe_premium
        and not is_overheated
        and m.ma20_slope_pct >= -0.25
        and p >= m.ma20 * 0.985
        and -1.8 <= m.bias_ma20_pct <= 4.2
        and m.rsi14 <= 66.0
        and m.volume_grade != "放量破位"
        and (m.ma10 >= m.ma20 * 0.99 or m.ret_20d_pct >= 1.5)
    )
    is_right_breakout = (
        not is_severe_premium
        and not is_overheated
        and p > m.ma20
        and m.ma20_slope_pct >= -0.2
        and m.macd_signal in ("金叉走强", "红柱放大")
        and m.ret_5d_pct >= 1.2
        and m.bias_ma20_pct <= 7.2
        and m.rsi14 <= 72.0
        and m.vol_ratio_5d >= 1.05
    )

    severe_capital_flight = (
        m.share_flow_label == "资金大举赎回"
        and m.share_chg_5d_pct <= -4.0
        and m.divergence_signal != "⚡ 日线底背离"
        and p < m.ma5
    )

    is_left_oversold = (
        not is_severe_premium
        and not is_falling_knife
        and not severe_capital_flight
        and (
            m.rsi14 <= 38.0
            or m.boll_pos_pct <= 16.0
            or (m.pos_60d_pct <= 22.0 and m.bias_ma20_pct <= -3.0)
            or (m.divergence_signal == "⚡ 日线底背离" and m.pos_60d_pct <= 36.0)
        )
        and m.volume_grade != "放量破位"
        and quote.pct_chg >= -1.8
        and (quote.pct_chg >= -0.6 or m.vol_ratio_prev1d <= 0.90 or m.macd_signal == "绿柱缩短")
    )
    is_box_bottom = (
        not is_severe_premium
        and not is_falling_knife
        and not severe_capital_flight
        and m.pos_60d_pct <= 36.0
        and m.rsi14 <= 46.0
        and m.volume_grade != "放量破位"
        and quote.pct_chg >= -1.6
        and (quote.pct_chg >= -0.8 or m.vol_ratio_5d <= 0.85)
    )
    is_breakdown_exit = (
        not is_falling_knife
        and p < m.ma20 * 0.985
        and (
            m.volume_grade == "放量破位"
            or (p < m.ma60 * 0.985 and m.ma20_slope_pct < -0.35 and quote.pct_chg <= -0.8)
            or (m.ma20_slope_pct < -0.5 and m.share_flow_label == "资金大举赎回" and quote.pct_chg < 0)
        )
    )
    is_weak_downtrend = (
        is_falling_knife
        or is_breakdown_exit
        or severe_capital_flight
        or (
            p < m.ma20 * 0.985
            and m.ma20_slope_pct < -0.3
            and (quote.pct_chg < -0.8 or m.volume_grade == "放量破位")
        )
    )

    if is_severe_premium:
        signal_side = "逢高止盈" if m.pos_60d_pct >= 72.0 else "弱势回避"
        signal_label = f"高溢价回避(+{m.premium_pct:.1f}%)"
        action_verb = "严禁追溢"
        actionable = False
    elif is_overheated:
        signal_side = "逢高止盈"
        signal_label = "顶背离/派发止盈" if (is_bear_div_top or is_high_redemption_top) else "高位分批止盈"
        action_verb = "先卖一半"
        actionable = False
    elif is_bottom_reversal:
        signal_side = "右侧买点"
        signal_label = "底部转强(左转右)"
        action_verb = "突破首仓"
        actionable = True
        reasons.insert(0, "底部放量站回短期均线，确认「左侧转右侧」启动结构")
    elif is_right_breakout and m.bias_ma20_pct >= 2.0:
        signal_side = "右侧买点"
        signal_label = "右侧突破启动"
        action_verb = "突破首仓"
        actionable = True
    elif is_right_pullback:
        signal_side = "右侧买点"
        signal_label = "右侧趋势低吸"
        action_verb = "右侧低吸"
        actionable = True
    elif is_right_breakout:
        signal_side = "右侧买点"
        signal_label = "右侧突破启动"
        action_verb = "突破首仓"
        actionable = True
    elif is_left_oversold:
        signal_side = "左侧低吸"
        signal_label = "左侧底背离低吸" if m.divergence_signal == "⚡ 日线底背离" else "左侧超跌低吸"
        action_verb = "左侧试错"
        actionable = True
    elif is_box_bottom:
        signal_side = "左侧低吸"
        signal_label = "箱体下沿低吸"
        action_verb = "左侧试错"
        actionable = True
    elif is_falling_knife:
        signal_side = "弱势回避"
        signal_label = "超跌阴跌(防接飞刀)"
        action_verb = "立即清仓"
        actionable = False
    elif is_breakdown_exit:
        signal_side = "弱势回避"
        signal_label = "破位止损 · 立即清仓"
        action_verb = "立即清仓"
        actionable = False
    elif p >= m.ma20 and m.ma20_slope_pct > 0.1:
        signal_side = "持有观望"
        signal_label = "趋势持有勿追高"
        action_verb = "继续格局"
        actionable = False
    elif is_weak_downtrend:
        signal_side = "弱势回避"
        signal_label = "资金出逃回避" if severe_capital_flight else "弱势空仓回避"
        action_verb = "空仓回避"
        actionable = False
    else:
        signal_side = "持有观望"
        signal_label = "震荡观察"
        action_verb = "观望等待"
        actionable = False

    # ------------------------------------------------------------------
    # 3. Precise 3-Decimal Swing Price Plan + 3-Branch Playbook + Sell Guidance
    # ------------------------------------------------------------------
    if signal_side == "右侧买点":
        if signal_label == "底部转强(左转右)":
            anchor = m.ma5 if m.ma5 > 0 else p
            buy_lo = round(min(p, anchor) * 0.990, 3)
            buy_hi = round(max(p, anchor) * 1.008, 3)
            add_sup = round(min(m.ma10 if m.ma10 > 0 else buy_lo * 0.975, buy_lo * 0.98), 3)
            stop_loss = round(min(buy_lo * 0.960, max(m.low_60d * 0.992, buy_lo * 0.92)), 3)
            tp1_raw = max(m.ma20 * 1.02, m.boll_upper, p + 2.2 * atr_abs)
            tp1 = round(min(tp1_raw, p * 1.15), 3)
            tp2 = round(min(max(tp1 * 1.055, p + 3.8 * atr_abs), p * 1.25), 3)
            pos_hint = "左转右首仓：单板块 10%–15%，突破放量先建 50% 底仓，站稳 MA20 回踩补齐"
        else:
            anchor = m.ma10 if (m.ma10 > 0 and abs(p - m.ma10) / p <= 0.03) else m.ma20
            buy_lo = round(min(p, anchor) * 0.992, 3)
            buy_hi = round(max(p, anchor) * 1.006, 3)
            add_sup = round(min(m.ma20, buy_lo * 0.975), 3)
            stop_loss = round(min(buy_lo * 0.965, max(add_sup - 1.0 * atr_abs, buy_lo * 0.92)), 3)
            tp1_raw = max(m.boll_upper, min(m.high_60d, p * 1.12), p + 2.2 * atr_abs)
            tp1 = round(min(tp1_raw, p * 1.15), 3)
            tp2 = round(min(max(tp1 * 1.045, p + 3.8 * atr_abs), p * 1.24), 3)
            pos_hint = (
                "周线空头压制·降档轻仓：单板块上限 8%–10%，快进快出不恋战"
                if m.weekly_trend == "周线空头压制"
                else "右侧波段：单板块 12%–20%，先建底仓 60%，回踩 MA20 不破补齐"
            )
        action_plan = (
            f"【{action_verb}】{m.weekly_trend} · {m.trend_state}（MA20={m.ma20:.3f}，斜率 {m.ma20_slope_pct:+.2f}%）。"
            f"在 {buy_lo:.3f}–{buy_hi:.3f} 分批介入；回踩 {add_sup:.3f} 缩量企稳补仓；"
            f"第一止盈 {tp1:.3f}（卖半锁利），有效跌破 {stop_loss:.3f} 止损。"
        )
        sell_guidance = (
            f"📤 持仓继续格局：冲高至 {tp1:.3f} 先卖一半锁定利润，余仓博弈 {tp2:.3f} 并用 MA10 ({m.ma10:.3f}) 移动止盈；"
            f"收盘有效跌破 {stop_loss:.3f}（或放量失守 MA20={m.ma20:.3f}）果断止损清仓。"
        )
        strong_branch = (
            f"若放量突破 {round(max(p, buy_hi) * 1.012, 3):.3f}（成交额 ≥ {round(max(quote.amount_yi, 1.0) * 1.25, 1):.1f} 亿）且折溢价 < 1.5%，"
            f"确认右侧主升，直接打满计划仓位，目标先看 {tp1:.3f}。"
        )
        dip_branch = (
            f"若盘中缩量回踩 {buy_lo:.3f}–{buy_hi:.3f} 或强支撑 {add_sup:.3f}（量缩至 {round(max(quote.amount_yi, 1.0) * 0.78, 1):.1f} 亿以内）且守住分时均价线，"
            f"执行高胜率低吸/加仓。"
        )
        exit_branch = (
            f"若放量跌破 {stop_loss:.3f}、或场内溢价飙升 ≥ +1.5% 形成追溢风险，无条件放弃加仓/执行波段止损。"
        )
        vol_guide = (
            f"当日成交 {quote.amount_yi:.1f} 亿（5日均量 {m.vol_ratio_5d:.2f}x，{m.volume_grade}）。"
            f"右侧介入要求：回踩均线时成交额缩至 {round(quote.amount_yi * 0.75, 1):.1f} 亿以内；"
            f"再次上攻突破前高时需放量至 {round(quote.amount_yi * 1.25, 1):.1f} 亿以上且收盘站稳均价线。"
        )
    elif signal_side == "左侧低吸":
        buy_lo = round(min(p, m.boll_lower) * 0.990, 3)
        buy_hi = round(p * 1.005, 3)
        add_sup = round(max(buy_lo * 0.955, min(m.low_60d, buy_lo - 1.1 * atr_abs)), 3)
        stop_loss = round(max(buy_lo * 0.930, min(buy_lo * 0.962, buy_lo - 1.9 * atr_abs)), 3)
        tp1_raw = max(m.ma20, p + 2.5 * atr_abs)
        tp1 = round(min(tp1_raw, p * 1.14), 3)
        tp2 = round(min(max(m.boll_upper, tp1 * 1.055, p + 4.0 * atr_abs), p * 1.24), 3)
        pos_hint = "左侧低吸：单板块 10%–15%，严禁一次梭哈！按 3:3:4 拉大间距分批建仓"
        action_plan = (
            f"【{action_verb}】处于低位修复区（60日分位 {m.pos_60d_pct:.0f}%，RSI={m.rsi14:.1f}"
            f"{'，' + m.divergence_signal if m.divergence_signal else ''}）。"
            f"在 {buy_lo:.3f}–{buy_hi:.3f} 轻仓试探第一批（30%）；若二次探底 {add_sup:.3f} 缩量止跌加第二批；"
            f"反弹至 MA20 ({tp1:.3f}) 先止盈一半，放量破 {stop_loss:.3f} 止损。"
        )
        sell_guidance = (
            f"📤 持仓暂不恐慌割肉：反弹至 MA20 ({tp1:.3f}) 优先减半落袋降成本，强反弹看 {tp2:.3f}；"
            f"若放量击穿左侧底线 {stop_loss:.3f}，严禁继续死扛补仓，认错止损离场。"
        )
        strong_branch = (
            f"若底部出现放量中阳线（成交额 ≥ {round(max(quote.amount_yi, 1.0) * 1.35, 1):.1f} 亿）并站回 MA5 ({m.ma5:.3f}) 上方，"
            f"确认「左转右」启动，顺势加第二批看至 {tp1:.3f}。"
        )
        dip_branch = (
            f"若继续缩量磨底回踩 {buy_lo:.3f} 或二次探底 {add_sup:.3f}（成交缩至 {round(max(quote.amount_yi, 1.0) * 0.85, 1):.1f} 亿以内），"
            f"按 3:3:4 纪律分批低吸拉低均价。"
        )
        exit_branch = (
            f"若突发利空导致放量跌破 {stop_loss:.3f} 且 5日份额转为大举净赎回，说明逻辑破坏，立即停止补仓并止损。"
        )
        vol_guide = (
            f"当日成交 {quote.amount_yi:.1f} 亿（5日均量 {m.vol_ratio_5d:.2f}x，{m.volume_grade}）。"
            f"左侧低吸最看重「缩量止跌」：下跌/横盘时成交额维持在 {round(quote.amount_yi * 0.85, 1):.1f} 亿以下最安全；"
            f"一旦底部出现放量阳线（≥ {round(quote.amount_yi * 1.35, 1):.1f} 亿），即确认左侧转右侧启动。"
        )
    elif is_severe_premium:
        iopv_ref = m.iopv if m.iopv > 0 else round(p / (1.0 + m.premium_pct / 100.0), 3)
        buy_lo = round(iopv_ref * 0.995, 3)
        buy_hi = round(iopv_ref * 1.010, 3)
        add_sup = round(iopv_ref * 0.970, 3)
        stop_loss = round(max(m.ma10 * 0.985, p - 1.5 * atr_abs), 3)
        tp1 = round(p * 1.015, 3)
        tp2 = round(p * 1.035, 3)
        pos_hint = "空仓严禁追买高溢价！已有持仓趁场内高溢价套利减仓 50%–70%，等溢价回落至 1% 内再接回"
        action_plan = (
            f"【{action_verb}】当前场内价 {p:.3f} 较实时参考净值 IOPV ({iopv_ref:.3f}) 严重溢价 +{m.premium_pct:.2f}%！"
            f"即使底层指数上涨，一旦溢价收敛仍会大幅亏钱；空仓等溢价回落至 {buy_lo:.3f}–{buy_hi:.3f} 附近再考虑。"
        )
        sell_guidance = (
            f"📤 持仓趁高溢价主动套利减仓！当前场内白送 +{m.premium_pct:.2f}% 溢价红利（IOPV={iopv_ref:.3f}），"
            f"建议现价附近先兑现 50%–70%，跌破 {stop_loss:.3f} 清仓锁定收益。"
        )
        strong_branch = f"溢价 ≥ +3% 区间拒绝任何追涨指令；宁可错过泡沫段，绝不替溢价买单。"
        dip_branch = f"只有当场内折溢价回落至 +1.0% 以内（约 {buy_lo:.3f}–{buy_hi:.3f} 贴近 IOPV）且趋势未破，才重新纳入买点评估。"
        exit_branch = f"持仓者若见放量冲高回落或跌破移动止盈线 {stop_loss:.3f}，立刻全部落袋防溢价闪崩。"
        vol_guide = (
            f"当日成交 {quote.amount_yi:.1f} 亿（溢价率 +{m.premium_pct:.2f}%）。"
            f"高溢价 ETF 极易在盘中放巨量杀溢价，警惕尾盘或次日低开套牢。"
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
        pos_hint = "已有持仓：逢冲高分批减仓 40%–50%，余仓以 MA5/MA10 做移动止盈；空仓严禁追高"
        div_txt = f" · {m.divergence_signal}" if m.divergence_signal else ""
        flow_txt = f" · {m.share_flow_label}" if "赎回" in m.share_flow_label else ""
        action_plan = (
            f"【{action_verb}】短期高位钝化（60日分位 {m.pos_60d_pct:.0f}%，RSI={m.rsi14:.1f}{div_txt}{flow_txt}）。"
            f"持有者趁脉冲先卖一半落袋，跌破移动止盈 {stop_loss:.3f} 清仓；空仓等回踩 {buy_lo:.3f}–{buy_hi:.3f} 再看。"
        )
        sell_guidance = (
            f"📤 立即逢高兑现 50%！当前 60日分位 {m.pos_60d_pct:.0f}% / RSI={m.rsi14:.0f}{div_txt}{flow_txt}，"
            f"趁日内冲高先卖一半，余仓以 {stop_loss:.3f}（MA10 附近）作为清仓移动止盈线。"
        )
        strong_branch = f"若盘中继续脉冲冲高至 {tp1:.3f}–{tp2:.3f} 区域，属于极佳的高抛减仓窗口，逢涨分批兑现而非加仓。"
        dip_branch = f"空仓者严守纪律不追高，耐心等情绪降温缩量回踩 MA10/MA20 区间 ({buy_lo:.3f}–{buy_hi:.3f}) 再重新评估。"
        exit_branch = f"若高位放巨量滞涨（≥ {round(max(quote.amount_yi, 1.0) * 1.4, 1):.1f} 亿）或收盘跌破 {stop_loss:.3f}，剩余仓位全部清仓。"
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

        if action_verb == "立即清仓":
            pos_hint = "破位/阴跌风控红线：空仓严禁接飞刀！已有持仓立即止损清仓或反抽减光，切忌摊薄成本"
            action_plan = (
                f"【{action_verb}】处于「{signal_label}」（现价 {p:.3f} < MA20 {m.ma20:.3f}，20日 {m.ret_20d_pct:+.1f}%）。"
                f"趋势已破坏，绝不盲目抄底；必须等待重新放量站回 MA5/MA20 ({m.ma20:.3f}) 或出现底背离后再观察。"
            )
            sell_guidance = (
                f"🚨 破位止损·立即清仓！当前已有效失守 MA20 ({m.ma20:.3f}) 且量价/斜率走弱，"
                f"持有者应现价或借反抽 MA5 ({m.ma5:.3f}) 附近果断清仓离场，严禁死扛或补仓接飞刀！"
            )
            strong_branch = f"仅当放量反包重新站稳 MA20 ({m.ma20:.3f}) 上方且 MACD 拐头，才解除清仓回避状态。"
            dip_branch = f"弱势下行中不预设左侧低吸区间，禁止在下跌中途补仓。"
            exit_branch = f"现价或反抽无力（低于 {m.ma5:.3f}）立即执行止损离场，保护本金等待下一波主线。"
        elif action_verb == "继续格局":
            pos_hint = "持仓继续沿均线格局，空仓暂不追高、等回踩 MA10/MA20 再接"
            action_plan = (
                f"【{action_verb}】均线多头完好但当前偏离买点区间（MA20={m.ma20:.3f}）。"
                f"已有底仓继续格局持有，空仓等回踩 {buy_lo:.3f}–{buy_hi:.3f} 附近再介入。"
            )
            sell_guidance = (
                f"📤 持仓沿 MA10 ({m.ma10:.3f}) 移动止盈格局：冲高至布林上轨 {m.boll_upper:.3f} 附近分批锁利；"
                f"收盘跌破 MA20 ({m.ma20:.3f}) 减半，跌破 {stop_loss:.3f} 清仓。"
            )
            strong_branch = f"已有持仓者若放量突破 {m.boll_upper:.3f} 可继续持有让利润奔跑，空仓者切忌追涨。"
            dip_branch = f"若缩量回踩 {buy_lo:.3f}–{buy_hi:.3f}（MA10/MA20 支撑带）企稳，将重新触发右侧买点。"
            exit_branch = f"收盘有效跌破 MA20 ({m.ma20:.3f}) 减仓防守，击穿 {stop_loss:.3f} 止损清仓。"
        else:
            pos_hint = "空仓观望或轻仓底仓等待方向明朗，不急于重仓出手"
            action_plan = (
                f"【{action_verb}】当前处于「{signal_label}」（MA20={m.ma20:.3f}，60日分位 {m.pos_60d_pct:.0f}%）。"
                f"右侧需等放量重新站稳 {m.ma20:.3f} 上方；左侧需等缩量回踩 {add_sup:.3f} 附近企稳后再动手。"
            )
            sell_guidance = (
                f"📤 若仍有持仓，借反弹至 MA20 ({m.ma20:.3f}) 或 {tp1:.3f} 附近逢高减仓降低暴露；"
                f"若放量跌破 {stop_loss:.3f} 坚决止损，切勿在震荡弱势中盲目加仓。"
            )
            strong_branch = f"等待放量阳线（≥ {round(max(quote.amount_yi, 1.0) * 1.3, 1):.1f} 亿）站稳 MA20 ({m.ma20:.3f}) 确认右侧启动。"
            dip_branch = f"若缩量回踩强支撑 {add_sup:.3f} 出现止跌或底背离，再切换左侧分批低吸。"
            exit_branch = f"跌破箱体下沿/止损位 {stop_loss:.3f} 立即离场回避。"

        vol_guide = (
            f"当日成交 {quote.amount_yi:.1f} 亿（5日均量 {m.vol_ratio_5d:.2f}x，{m.volume_grade}）。"
            f"暂不介入，等待放量突破 MA20（≥ {round(quote.amount_yi * 1.3, 1):.1f} 亿）或缩量回踩支撑企稳信号。"
        )

    # Risk/reward ratio estimate (anchored to entry midpoint vs stop_loss; blended 50% TP1 + 50% TP2 for active swing entries)
    if signal_side == "逢高止盈" or is_severe_premium:
        entry_mid = max(p, 0.001)
        blended_target = tp1
    else:
        entry_mid = max((buy_lo + buy_hi) / 2.0, 0.001)
        blended_target = (tp1 + tp2) / 2.0 if tp2 >= tp1 else tp1
    reward = max(blended_target - entry_mid, 0.0)
    risk = max(entry_mid - stop_loss, entry_mid * 0.025)
    rr_ratio = round(min(reward / risk, 5.5), 2)

    # ------------------------------------------------------------------
    # 4. 7-Dimension Win-Rate Compliance Checks & Priority Tier
    # ------------------------------------------------------------------
    checks: list[EtfSwingCheck] = []

    # Check 1: IOPV折溢价安全
    if m.premium_pct >= 3.0:
        checks.append(EtfSwingCheck(
            label="IOPV折溢价安全", status="fail", impact=-25.0,
            detail=f"严重溢价 +{m.premium_pct:.2f}%（IOPV={m.iopv:.4f}），一票否决严禁买溢价",
        ))
    elif m.premium_pct >= 1.5:
        checks.append(EtfSwingCheck(
            label="IOPV折溢价安全", status="warn", impact=-10.0,
            detail=f"溢价偏高 +{m.premium_pct:.2f}%，安全垫不足，最高降档 B 级试错",
        ))
    elif m.premium_pct <= -0.45:
        checks.append(EtfSwingCheck(
            label="IOPV折溢价安全", status="pass", impact=4.0,
            detail=f"场内折价 {m.premium_pct:.2f}%，自带净值回归安全垫",
        ))
    else:
        checks.append(EtfSwingCheck(
            label="IOPV折溢价安全", status="pass", impact=2.0,
            detail=f"实时折溢价 {m.premium_pct:+.2f}% 处于健康区间，无溢价陷阱",
        ))

    # Check 2: 日周多周期共振
    if m.weekly_trend == "周线多头共振":
        checks.append(EtfSwingCheck(
            label="日周多周期共振", status="pass", impact=8.0,
            detail="周线多头排列，与日线同向顺风共振",
        ))
    elif m.weekly_trend == "周线筑底拐头":
        checks.append(EtfSwingCheck(
            label="日周多周期共振", status="pass", impact=4.0,
            detail="周线MACD绿柱收敛/拐头，支持左侧低吸或左转右首仓",
        ))
    elif m.weekly_trend == "周线空头压制":
        checks.append(EtfSwingCheck(
            label="日周多周期共振", status="fail", impact=-12.0,
            detail="周线空头压制，日线反弹最高封顶 B 级轻仓试错",
        ))
    else:
        checks.append(EtfSwingCheck(
            label="日周多周期共振", status="warn", impact=0.0,
            detail="周线大箱体震荡，严格遵循箱体高抛低吸",
        ))

    # Check 3: 份额申赎资金流
    if m.share_flow_label == "机构大举申购":
        checks.append(EtfSwingCheck(
            label="份额申赎资金流", status="pass", impact=8.0,
            detail=f"近5日官方份额净申购 {m.share_flow_5d_yi:+.1f}亿（{m.share_chg_5d_pct:+.1f}%），主力持续流入",
        ))
    elif m.share_flow_label == "温和净申购":
        checks.append(EtfSwingCheck(
            label="份额申赎资金流", status="pass", impact=4.0,
            detail=f"近5日份额温和净申购 {m.share_flow_5d_yi:+.1f}亿（{m.share_chg_5d_pct:+.1f}%）",
        ))
    elif m.share_flow_label == "资金大举赎回":
        checks.append(EtfSwingCheck(
            label="份额申赎资金流", status="fail", impact=-10.0,
            detail=f"近5日大举净赎回 {m.share_flow_5d_yi:+.1f}亿（{m.share_chg_5d_pct:+.1f}%），资金显著撤离",
        ))
    elif m.share_flow_label == "温和净赎回":
        checks.append(EtfSwingCheck(
            label="份额申赎资金流", status="warn", impact=-4.0,
            detail=f"近5日温和净赎回 {m.share_flow_5d_yi:+.1f}亿（{m.share_chg_5d_pct:+.1f}%）",
        ))
    elif m.share_flow_label == "份额平稳":
        checks.append(EtfSwingCheck(
            label="份额申赎资金流", status="pass", impact=1.0,
            detail=f"近5日份额平稳（{m.share_chg_5d_pct:+.1f}%），筹码稳定",
        ))
    else:
        checks.append(EtfSwingCheck(
            label="份额申赎资金流", status="warn", impact=0.0,
            detail="已建档今日实时份额基准，次日起连续计算5日申赎净流",
        ))

    # Check 4: 趋势与相对强弱
    if p >= m.ma20 and m.rs_vs_hs300_20d >= 2.0:
        checks.append(EtfSwingCheck(
            label="趋势与相对强弱", status="pass", impact=6.0,
            detail=f"站稳MA20且20日跑赢沪深300 {m.rs_vs_hs300_20d:+.1f}%（5日加速 {m.rs_accel_pct:+.1f}%）",
        ))
    elif signal_side == "左侧低吸" and (m.divergence_signal == "⚡ 日线底背离" or m.rs_accel_pct >= 0.0):
        checks.append(EtfSwingCheck(
            label="趋势与相对强弱", status="pass", impact=3.0,
            detail=f"左侧低位止跌修复，5日强弱边际企稳（RS加速 {m.rs_accel_pct:+.1f}%）",
        ))
    elif p < m.ma20 * 0.985 and m.ma20_slope_pct < -0.35:
        checks.append(EtfSwingCheck(
            label="趋势与相对强弱", status="fail", impact=-8.0,
            detail=f"位于MA20下方且斜率向下 ({m.ma20_slope_pct:+.2f}%)，20日RS {m.rs_vs_hs300_20d:+.1f}%",
        ))
    else:
        checks.append(EtfSwingCheck(
            label="趋势与相对强弱", status="warn", impact=1.0,
            detail=f"趋势震荡过渡，20日相对沪深300 {m.rs_vs_hs300_20d:+.1f}%",
        ))

    # Check 5: 位置赔率与背离
    if m.divergence_signal == "⚠️ 日线顶背离" or is_overheated:
        checks.append(EtfSwingCheck(
            label="位置赔率与背离", status="fail", impact=-14.0,
            detail=f"高位过热/顶背离（60日分位 {m.pos_60d_pct:.0f}% · RSI={m.rsi14:.0f}），风险远大于收益",
        ))
    elif m.divergence_signal == "⚡ 日线底背离":
        checks.append(EtfSwingCheck(
            label="位置赔率与背离", status="pass", impact=9.0,
            detail=f"日线底背离确认 · 60日分位 {m.pos_60d_pct:.0f}% · 盈亏比 1:{rr_ratio:.1f}",
        ))
    elif rr_ratio >= 1.6 and m.pos_60d_pct <= 75.0:
        checks.append(EtfSwingCheck(
            label="位置赔率与背离", status="pass", impact=6.0,
            detail=f"60日分位 {m.pos_60d_pct:.0f}% · 估算盈亏比 1:{rr_ratio:.1f}，赔率合理",
        ))
    elif rr_ratio < 1.25:
        checks.append(EtfSwingCheck(
            label="位置赔率与背离", status="warn", impact=-6.0,
            detail=f"估算盈亏比仅 1:{rr_ratio:.1f}，上方空间收窄，耐心等回踩",
        ))
    else:
        checks.append(EtfSwingCheck(
            label="位置赔率与背离", status="pass", impact=2.0,
            detail=f"60日分位 {m.pos_60d_pct:.0f}% · 盈亏比 1:{rr_ratio:.1f}",
        ))

    # Check 6: 量价承接与流动性
    if m.volume_grade in ("放量破位", "放量滞涨"):
        checks.append(EtfSwingCheck(
            label="量价承接与流动性", status="fail", impact=-10.0,
            detail=f"{m.volume_grade}（5日量比 {m.vol_ratio_5d:.2f}x），筹码派发/松动",
        ))
    elif m.volume_grade in ("健康放量", "温和放量", "健康缩量") and quote.amount_yi >= 3.0:
        checks.append(EtfSwingCheck(
            label="量价承接与流动性", status="pass", impact=5.0,
            detail=f"{m.volume_grade} · 日额 {quote.amount_yi:.1f}亿 · 进攻量 {m.up_vol_ratio_pct:.0f}%",
        ))
    elif quote.amount_yi < 1.0:
        checks.append(EtfSwingCheck(
            label="量价承接与流动性", status="warn", impact=-5.0,
            detail=f"日成交额仅 {quote.amount_yi:.2f}亿，大资金进出滑点偏高",
        ))
    else:
        checks.append(EtfSwingCheck(
            label="量价承接与流动性", status="pass", impact=1.0,
            detail=f"{m.volume_grade} · 日额 {quote.amount_yi:.1f}亿（5日量比 {m.vol_ratio_5d:.2f}x）",
        ))

    # Check 7: 市场广度与国家队
    nt_suffix = f" · {national_team_stance}" if national_team_stance else ""
    if breadth_above_ma20_pct >= 60.0:
        checks.append(EtfSwingCheck(
            label="市场广度与国家队", status="pass", impact=5.0,
            detail=f"全市场 {breadth_above_ma20_pct:.0f}% 板块站上MA20（波段顺风）{nt_suffix}",
        ))
    elif breadth_above_ma20_pct >= 35.0:
        checks.append(EtfSwingCheck(
            label="市场广度与国家队", status="pass", impact=1.0,
            detail=f"全市场 {breadth_above_ma20_pct:.0f}% 板块站上MA20（结构轮动）{nt_suffix}",
        ))
    else:
        checks.append(EtfSwingCheck(
            label="市场广度与国家队", status="warn", impact=-5.0,
            detail=f"仅 {breadth_above_ma20_pct:.0f}% 板块站上MA20（偏弱防守），降低右侧仓位{nt_suffix}",
        ))

    # Check 8: 宏观风险偏好与风格契合 (Cross-Asset Risk Appetite Alignment)
    risk_off_growth_cap = False
    if macro_regime is not None:
        ra_sc = macro_regime.risk_appetite_score
        if ra_sc >= 64.0 and risk_style == "进攻成长":
            checks.append(EtfSwingCheck(
                label="风险偏好与风格契合", status="pass", impact=5.0,
                detail=f"全市场 Risk-On({ra_sc:.0f}分·{macro_regime.dominant_style}) 与「{risk_style}」高度顺风共振",
            ))
            reasons.append(f"宏观风险偏好顺风（{macro_regime.risk_appetite_label}），利好{risk_style}波段延续")
        elif ra_sc < 42.0 and risk_style == "防御红利避险":
            checks.append(EtfSwingCheck(
                label="风险偏好与风格契合", status="pass", impact=6.0,
                detail=f"全市场 Risk-Off({ra_sc:.0f}分·{macro_regime.equity_bond_signal})，防御红利/避险具备压舱石顺风",
            ))
            reasons.append(f"当前市场处于避险防御周期，{risk_style}具备配置对冲优势")
        elif ra_sc < 42.0 and risk_style == "进攻成长" and signal_side == "右侧买点":
            risk_off_growth_cap = True
            checks.append(EtfSwingCheck(
                label="风险偏好与风格契合", status="fail", impact=-8.0,
                detail=f"全市场 Risk-Off({ra_sc:.0f}分·{macro_regime.equity_bond_signal}) 逆风压制高弹性成长右侧追涨，封顶 B 级轻仓试错",
            ))
            risks.append(f"宏观风险偏好偏弱（{macro_regime.risk_appetite_label}），进攻成长右侧突破易反复，严控仓位")
        elif ra_sc < 42.0 and risk_style == "进攻成长":
            checks.append(EtfSwingCheck(
                label="风险偏好与风格契合", status="warn", impact=-2.0,
                detail=f"全市场 Risk-Off({ra_sc:.0f}分·{macro_regime.dominant_style})，「进攻成长」宜依托机构净申购左侧分批轻仓潜伏，切忌追高右侧",
            ))
        elif ra_sc < 42.0 and risk_style == "顺周期景气" and signal_side == "右侧买点":
            checks.append(EtfSwingCheck(
                label="风险偏好与风格契合", status="warn", impact=-3.0,
                detail=f"市场风险偏好偏弱({ra_sc:.0f}分)，顺周期右侧宜依托低位与机构净申购分批介入",
            ))
        elif ra_sc >= 64.0 and risk_style == "防御红利避险":
            checks.append(EtfSwingCheck(
                label="风险偏好与风格契合", status="warn", impact=0.0,
                detail=f"全市场 Risk-On({ra_sc:.0f}分·进攻顺风)，防御红利弹性偏弱，仅作组合底仓压舱石",
            ))
        else:
            checks.append(EtfSwingCheck(
                label="风险偏好与风格契合", status="pass", impact=2.0,
                detail=f"风偏 {ra_sc:.0f}分（{macro_regime.dominant_style}），「{risk_style}」适配当前结构轮动格局",
            ))

    win_rate_score = round(_clamp(62.0 + sum(c.impact for c in checks), 15.0, 98.0), 1)

    if signal_side == "逢高止盈" or action_verb == "严禁追溢":
        priority_tier = "逢高减仓"
    elif action_verb == "立即清仓" or signal_side == "弱势回避":
        priority_tier = "破位止损"
    elif actionable:
        capped_b = (
            m.weekly_trend == "周线空头压制"
            or m.premium_pct >= 1.5
            or m.share_flow_label == "资金大举赎回"
            or risk_off_growth_cap
        )
        if not capped_b and win_rate_score >= 78.0 and rr_ratio >= 1.5:
            priority_tier = "S级波段焦点"
        elif not capped_b and win_rate_score >= 66.0 and rr_ratio >= 1.25:
            priority_tier = "A级优选波段"
        else:
            priority_tier = "B级轻仓试错"
    else:
        priority_tier = "持有观望"

    # Composite swing score (blending sub-scores + win-rate compliance so highest-conviction ETFs rise to top)
    if signal_side == "右侧买点":
        raw_comp = trend_score * 0.44 + value_pos_score * 0.24 + volume_score * 0.22 + win_rate_score * 0.10 + 5.0
    elif signal_side == "左侧低吸":
        raw_comp = value_pos_score * 0.44 + volume_score * 0.26 + trend_score * 0.18 + win_rate_score * 0.12 + 4.0
    elif signal_side == "逢高止盈" or is_severe_premium:
        raw_comp = trend_score * 0.30 + value_pos_score * 0.40 + volume_score * 0.20 + win_rate_score * 0.10 - 12.0
    elif signal_side == "弱势回避":
        raw_comp = trend_score * 0.35 + value_pos_score * 0.30 + volume_score * 0.25 + win_rate_score * 0.10 - 16.0
    else:
        raw_comp = trend_score * 0.36 + value_pos_score * 0.34 + volume_score * 0.20 + win_rate_score * 0.10
    composite = round(_clamp(raw_comp), 1)

    plan = EtfSwingPlan(
        signal_side=signal_side,
        signal_label=signal_label,
        action_verb=action_verb,
        priority_tier=priority_tier,
        win_rate_score=win_rate_score,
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
        sell_guidance=sell_guidance,
        strong_branch=strong_branch,
        dip_branch=dip_branch,
        exit_branch=exit_branch,
        volume_guide=vol_guide,
        checks=checks,
    )
    score = EtfScoreBreakdown(
        trend_score=trend_score,
        value_pos_score=value_pos_score,
        volume_score=volume_score,
        swing_score=composite,
    )
    return plan, score, list(dict.fromkeys(reasons))[:5], list(dict.fromkeys(risks))[:4]


def _select_diversified_focus_picks(candidates: list[EtfCandidate], top_n: int = 3) -> list[EtfCandidate]:
    """Select TOP N highest-conviction actionable ETFs diversified across distinct asset categories (smooth ranking)."""
    tier_smooth = {
        "S级波段焦点": 4.0,
        "A级优选波段": 2.0,
        "B级轻仓试错": 0.0,
    }
    pool = [c for c in candidates if c.plan.actionable]
    pool.sort(
        key=lambda c: (
            c.plan.win_rate_score * 0.55
            + c.score.swing_score * 0.45
            + tier_smooth.get(c.plan.priority_tier, 0.0),
            c.scale_yi,
        ),
        reverse=True,
    )
    chosen: list[EtfCandidate] = []
    used_cats: set[str] = set()
    used_codes: set[str] = set()

    # Pass 1: diversify across distinct categories (e.g., 科技主线 + 金融消费红利 + 黄金跨境/宽基)
    for c in pool:
        if len(chosen) >= top_n:
            break
        if c.category not in used_cats:
            chosen.append(c)
            used_cats.add(c.category)
            used_codes.add(c.code)

    # Pass 2: backfill remaining slots up to top_n
    for c in pool:
        if len(chosen) >= top_n:
            break
        if c.code not in used_codes:
            chosen.append(c)
            used_codes.add(c.code)

    return chosen


class EtfSwingScanner:
    """Orchestrates dynamic #1-scale ETF resolution, IOPV & share-flow verification, and dual-mode swing analysis."""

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

    def _get_national_team_context(self) -> tuple[str, str]:
        if self.db is None:
            return "", ""
        try:
            nt = self.db.get_latest_national_team_report()
            if nt is None:
                return "", ""
            short = f"国家队{nt.stance_label}({nt.est_position_ratio_pct:.0f}%仓位)"
            full = (
                f"国家队姿态：{nt.stance_label}（预估仓位 {nt.est_position_ratio_pct:.1f}% · "
                f"偏好 {nt.style_bias} · 5日净流 {nt.total_flow_5d_yi:+.1f} 亿）"
            )
            return short, full
        except Exception:
            return "", ""

    def analyze_watchlist(
        self,
        watchlist_items: list[Any],
        *,
        hs300_ret_20d: float | None = None,
        hs300_ret_5d: float | None = None,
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

        need_hs300 = hs300_ret_20d is None or hs300_ret_5d is None
        fetch_daily_codes = list(dict.fromkeys(valid_codes + (["510300"] if need_hs300 else [])))
        with ThreadPoolExecutor(max_workers=3) as ex:
            fut_daily = ex.submit(self.provider.fetch_daily_bars, fetch_daily_codes, self.config.etf.kline_days)
            fut_min = ex.submit(self.provider.fetch_minute_bars, valid_codes)
            fut_meta = ex.submit(self.provider.fetch_etf_meta, valid_codes, self.config.etf.meta_cache_ttl_days)
            daily_map = fut_daily.result()
            minute_map = fut_min.result()
            meta_map = fut_meta.result()

        hs_bars = daily_map.get("510300", [])
        if hs300_ret_20d is None:
            hs300_ret_20d = (
                round(((hs_bars[-1].close - hs_bars[-21].close) / hs_bars[-21].close) * 100.0, 2)
                if len(hs_bars) > 20 and hs_bars[-21].close > 0
                else 0.0
            )
        if hs300_ret_5d is None:
            hs300_ret_5d = (
                round(((hs_bars[-1].close - hs_bars[-6].close) / hs_bars[-6].close) * 100.0, 2)
                if len(hs_bars) > 5 and hs_bars[-6].close > 0
                else 0.0
            )

        ref_bars = hs_bars or next((b for b in daily_map.values() if b), [])
        trade_dates = [b.date for b in ref_bars[-10:]]
        share_flows = self.provider.fetch_share_flows(valid_codes, quotes, trade_dates)
        nt_short, _ = self._get_national_team_context()

        out: list[EtfCandidate] = []
        for c in valid_codes:
            q = quotes[c]
            meta = meta_map.get(c)
            metrics = compute_etf_swing_metrics(
                quote=q,
                daily_bars=daily_map.get(c, []),
                minute_bars=minute_map.get(c, []),
                hs300_ret_20d=hs300_ret_20d,
                hs300_ret_5d=hs300_ret_5d,
                share_flow=share_flows.get(c, (0.0, 0.0, "")),
            )
            plan, score, reasons, risks = evaluate_etf_swing_plan(
                q,
                metrics,
                national_team_stance=nt_short,
            )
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
        core_resolved = resolve_largest_etf_per_sector(quotes, self.config)

        # Full-Market Dark-Horse Radar: auto-discover top uncovered thematic ETFs (#1 scale per stem)
        core_codes = {q.code for _, q, _, _ in core_resolved}
        dynamic_resolved = discover_dynamic_hot_etfs(quotes, self.config, core_codes)
        dynamic_code_set = {q.code for _, q, _, _ in dynamic_resolved}
        resolved = core_resolved + dynamic_resolved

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
        # Ensure HS300 benchmark & 30Y Treasury Bond ETF (511090, Equity-Bond Risk Appetite anchor) are fetched
        hs300_code = next((q.code for sec, q, _, _ in resolved if sec.id == "hs300"), "510300")
        bond_code = "511090"
        fetch_codes = list(dict.fromkeys(all_target_codes + [hs300_code, bond_code]))

        with ThreadPoolExecutor(max_workers=3) as ex:
            fut_daily = ex.submit(self.provider.fetch_daily_bars, fetch_codes, self.config.etf.kline_days)
            fut_min = ex.submit(self.provider.fetch_minute_bars, all_target_codes)
            fut_meta = ex.submit(self.provider.fetch_etf_meta, all_target_codes, self.config.etf.meta_cache_ttl_days)
            daily_map = fut_daily.result()
            minute_map = fut_min.result()
            meta_map = fut_meta.result()

        # Compute HS300 20d & 5d benchmark return
        hs300_bars = daily_map.get(hs300_code, [])
        hs300_ret_20d = 0.0
        hs300_ret_5d = 0.0
        if len(hs300_bars) > 20 and hs300_bars[-21].close > 0:
            hs300_ret_20d = round(((hs300_bars[-1].close - hs300_bars[-21].close) / hs300_bars[-21].close) * 100.0, 2)
        if len(hs300_bars) > 5 and hs300_bars[-6].close > 0:
            hs300_ret_5d = round(((hs300_bars[-1].close - hs300_bars[-6].close) / hs300_bars[-6].close) * 100.0, 2)

        # Fetch 5-day share creation/redemption net flows for BOTH SH (official SSE) and SZ (QFQ implied + live)
        ref_bars = hs300_bars or next((b for b in daily_map.values() if b), [])
        recent_trade_dates = [b.date for b in ref_bars[-10:]]
        share_flows = self.provider.fetch_share_flows(all_target_codes, quotes, recent_trade_dates)

        # Pass 1: Compute swing metrics for all resolved sectors; measure Market Breadth strictly on fixed core sectors
        # so dark-horse momentum picks never artificially inflate whole-market breadth!
        resolved_with_metrics: list[tuple[EtfSectorDef, EtfQuote, list[EtfPeerBrief], int, EtfSwingMetrics]] = []
        for sector, q, top_peers, peer_count in resolved:
            m = compute_etf_swing_metrics(
                quote=q,
                daily_bars=daily_map.get(q.code, []),
                minute_bars=minute_map.get(q.code, []),
                hs300_ret_20d=hs300_ret_20d,
                hs300_ret_5d=hs300_ret_5d,
                share_flow=share_flows.get(q.code, (0.0, 0.0, "")),
            )
            resolved_with_metrics.append((sector, q, top_peers, peer_count, m))

        breadth_base = [row for row in resolved_with_metrics if row[1].code not in dynamic_code_set] or resolved_with_metrics
        above_ma20_cnt = sum(
            1 for _, q, _, _, m in breadth_base if m.ma20 > 0 and q.price >= m.ma20 * 0.995
        )
        breadth_above_ma20_pct = round(
            (above_ma20_cnt / max(len(breadth_base), 1)) * 100.0, 1
        )
        if breadth_above_ma20_pct >= 62.0:
            market_regime = "全市场顺风做多"
            position_advice = "顺风进攻（总仓位 6–8 成）：优先执行 S/A 级右侧趋势焦点，分散至 2–3 个不同大类，单板块上限 20%"
        elif breadth_above_ma20_pct >= 36.0:
            market_regime = "结构轮动精选"
            position_advice = "结构精选（总仓位 4–6 成）：只做主线右侧回踩与底背离/净申购左侧试错，切忌追高轮动后排与高溢价跨境 ETF"
        else:
            market_regime = "偏弱防守低吸"
            position_advice = "防守控仓（总仓位 2–4 成）：多数板块位于 MA20 下方，严格控制右侧追涨，仅轻仓分批试错有机构净申购的左侧标的"

        # Compute Cross-Asset Risk Appetite & Style Regime (Equity-Bond + Growth/Value + Small/Large + Global)
        macro_regime = compute_macro_risk_regime(
            breadth_base,
            breadth_above_ma20_pct=breadth_above_ma20_pct,
            hs300_ret_5d=hs300_ret_5d,
            hs300_ret_20d=hs300_ret_20d,
            bond_30y_bars=daily_map.get(bond_code, []),
        )
        nt_short, nt_full = self._get_national_team_context()

        # Pass 2: Evaluate swing plan with Market Breadth, National Team & Cross-Asset Risk Appetite Style Alignment
        candidates: list[EtfCandidate] = []
        for sector, q, top_peers, peer_count, metrics in resolved_with_metrics:
            meta = meta_map.get(q.code)
            r_style = infer_etf_risk_style(sector.id, sector.category, q.name)
            plan, score, reasons, risks = evaluate_etf_swing_plan(
                q,
                metrics,
                breadth_above_ma20_pct=breadth_above_ma20_pct,
                national_team_stance=nt_short,
                macro_regime=macro_regime,
                risk_style=r_style,
            )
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
                    is_dynamic_discovery=(q.code in dynamic_code_set),
                    risk_style=r_style,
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
            sec_id, sec_name, cat = self._infer_sector_info(q, watchlist_label_map.get(c_code, ""))
            r_style = infer_etf_risk_style(sec_id, cat, q.name)
            metrics = compute_etf_swing_metrics(
                quote=q,
                daily_bars=daily_map.get(c_code, []),
                minute_bars=minute_map.get(c_code, []),
                hs300_ret_20d=hs300_ret_20d,
                hs300_ret_5d=hs300_ret_5d,
                share_flow=share_flows.get(c_code, (0.0, 0.0, "")),
            )
            plan, score, reasons, risks = evaluate_etf_swing_plan(
                q,
                metrics,
                breadth_above_ma20_pct=breadth_above_ma20_pct,
                national_team_stance=nt_short,
                macro_regime=macro_regime,
                risk_style=r_style,
            )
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
                    risk_style=r_style,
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
        focus_picks = _select_diversified_focus_picks(candidates, top_n=3)

        exit_alerts = [
            c for c in candidates if c.plan.signal_side == "逢高止盈" or c.plan.action_verb in ("立即清仓", "严禁追溢")
        ]
        high_prem_etfs = [c for c in candidates if c.metrics.premium_pct >= 3.0]
        dyn_picks = [c for c in candidates if c.is_dynamic_discovery]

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
                "action_verb": c.plan.action_verb,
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
                "action_verb": c.plan.action_verb,
            }
            for c in sorted(candidates, key=lambda x: (x.metrics.rsi14, x.metrics.pos_60d_pct))[:8]
        ]

        # Build concise executive summary notes
        notes: list[str] = []
        notes.append(
            f"市场波段定调【{market_regime}】（核心板块 {above_ma20_cnt}/{len(breadth_base)} 个站上 MA20，占比 {breadth_above_ma20_pct:.0f}% · 全市场扫描 {len(quotes)} 只 ETF）："
            f"右侧买点 {len(right_picks)} 个 · 左侧低吸 {len(left_picks)} 个 · "
            f"卖出/止盈/止损警示 {len(exit_alerts)} 个。"
        )
        notes.append(f"跨资产风险偏好：{macro_regime.style_summary}")
        if focus_picks:
            fp_txt = " / ".join(
                f"{c.sector_name}({c.code}·{c.plan.priority_tier}·{c.plan.action_verb})"
                for c in focus_picks
            )
            notes.append(f"今日 TOP 3 多元优选焦点：{fp_txt}")
        if dyn_picks:
            dp_txt = "、".join(
                f"{c.name}({c.code} 规模{c.scale_yi:.0f}亿·{c.pct_chg:+.1f}%)" for c in dyn_picks[:4]
            )
            notes.append(f"🔍 全市场黑马雷达（自动捕获未在预设清单的新兴强势 ETF）：{dp_txt}")
        if high_prem_etfs:
            hp_txt = "、".join(f"{c.name}({c.code} 溢价+{c.metrics.premium_pct:.1f}%)" for c in high_prem_etfs[:3])
            notes.append(f"🚨 IOPV 高溢价排雷警报：{hp_txt} —— 场内显著高于参考净值，已强制拦截买点，持仓建议趁高溢价套利减仓。")
        if nt_full:
            notes.append(nt_full)
        if watchlist_candidates:
            wl_act = sum(1 for c in watchlist_candidates if c.plan.actionable)
            wl_sell = sum(
                1 for c in watchlist_candidates
                if c.plan.signal_side == "逢高止盈" or c.plan.action_verb in ("立即清仓", "严禁追溢")
            )
            notes.append(f"我的自选 ETF 共 {len(watchlist_candidates)} 只：{wl_act} 只可操作买点 · {wl_sell} 只触发止盈/清仓提醒。")

        now_cn = datetime.now(CHINA_TZ)
        report_id = f"etf_{trade_date.replace('-', '')}_{now_cn.strftime('%H%M%S')}"
        flow_covered = sum(1 for c in candidates if c.metrics.share_flow_label)
        report = EtfScanReport(
            report_id=report_id,
            generated_at=now_cn.strftime("%Y-%m-%d %H:%M:%S"),
            trade_date=trade_date,
            data_source=self.provider.source_name,
            total_sectors=len(candidates),
            market_regime=market_regime,
            breadth_above_ma20_pct=breadth_above_ma20_pct,
            position_advice=position_advice,
            national_team_hint=nt_full,
            macro_regime=macro_regime,
            focus_picks=focus_picks,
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
                "core_sectors_resolved": len(breadth_base),
                "dynamic_radar_count": len(dyn_picks),
                "sectors_resolved": len(candidates),
                "share_flow_covered_count": flow_covered,
                "risk_appetite_score": macro_regime.risk_appetite_score,
                "risk_appetite_label": macro_regime.risk_appetite_label,
                "watchlist_count": len(watchlist_candidates),
                "right_buy_count": len(right_picks),
                "left_buy_count": len(left_picks),
                "profit_take_count": sum(1 for c in candidates if c.plan.signal_side == "逢高止盈"),
                "exit_alert_count": len(exit_alerts),
                "high_premium_count": len(high_prem_etfs),
                "avoid_count": sum(1 for c in candidates if c.plan.signal_side == "弱势回避"),
                "breadth_above_ma20_pct": breadth_above_ma20_pct,
                "focus_s_count": sum(1 for c in candidates if c.plan.priority_tier == "S级波段焦点"),
                "focus_a_count": sum(1 for c in candidates if c.plan.priority_tier == "A级优选波段"),
                "hs300_ret_5d": hs300_ret_5d,
                "hs300_ret_20d": hs300_ret_20d,
            },
        )

        # Attach fast cross-asset + live-news baseline Macro & Logic Brief (upgraded on-demand or auto via LLM API!)
        try:
            base_brief = analyze_etf_macro_and_logic(
                report=report,
                llm_cfg=LlmConfig(enabled=False),
            )
            apply_macro_brief_to_report(report, base_brief)
        except Exception:
            pass

        if save_to_db and self.db is not None:
            self.db.save_etf_report(report)

        return report

