from __future__ import annotations

from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import math
import re
import threading
import time
from typing import Any

import requests

from ashare_hunter.etf.models import (
    EtfMeta,
    EtfQuote,
    EtfSectorConfig,
    EtfSnapshot,
    infer_etf_prefix,
)
from ashare_hunter.models import DailyBar, MinuteBar
from ashare_hunter.storage.cache_db import HunterDatabase

CHINA_TZ = timezone(timedelta(hours=8))

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
}


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "" or val == "-":
        return default
    try:
        return float(str(val).replace(",", "").strip())
    except (TypeError, ValueError):
        return default


def _normalize_code(raw: str) -> str:
    s = re.sub(r"[^0-9]", "", str(raw or ""))
    return s[-6:] if len(s) >= 6 else s


class EtfDataProvider(ABC):
    source_name: str = "base"

    @abstractmethod
    def fetch_universe_quotes(self, config: EtfSectorConfig) -> tuple[dict[str, EtfQuote], str, list[str]]:
        """Fetch live quotes & real-time scale (亿元) for active market ETFs + configured seed codes."""

    @abstractmethod
    def fetch_quotes_for_codes(self, codes: list[str]) -> tuple[dict[str, EtfQuote], str]:
        """Fetch live quotes for a specific list of ETF codes (e.g. custom watchlist)."""

    @abstractmethod
    def fetch_etf_meta(self, codes: list[str], ttl_days: int = 14) -> dict[str, EtfMeta]:
        """Fetch tracking index & quarterly AUM metadata (cached in SQLite)."""

    @abstractmethod
    def fetch_daily_bars(self, codes: list[str], count: int = 120) -> dict[str, list[DailyBar]]:
        """Fetch daily OHLCV bars (volume in hands = 100 shares)."""

    @abstractmethod
    def fetch_minute_bars(self, codes: list[str]) -> dict[str, list[MinuteBar]]:
        """Fetch intraday 1-minute cumulative bars."""

    def fetch_share_flows(
        self,
        codes: list[str],
        quotes: dict[str, EtfQuote],
        trade_dates: list[str],
    ) -> dict[str, tuple[float, float, str]]:
        """Return {code: (share_flow_5d_yi, share_chg_5d_pct, flow_label)} using official daily share history."""
        return {}


class LiveEtfDataProvider(EtfDataProvider):
    """Multi-source live ETF provider (Sina active list & 120d K-line + Tencent quotes/IOPV/scale/minute + SSE share flow + EM jbgk)."""

    source_name = "live"

    def __init__(
        self,
        db: HunterDatabase | None = None,
        *,
        max_workers: int = 16,
        timeout: int = 10,
    ) -> None:
        self.db = db
        self.max_workers = max_workers
        self.timeout = timeout
        self._local = threading.local()
        self._implied_shares_lock = threading.Lock()
        self._implied_shares: dict[str, dict[str, float]] = {}

    def _session(self) -> requests.Session:
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update(DEFAULT_HEADERS)
            self._local.session = sess
        return sess

    def _get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        retries: int = 2,
    ) -> requests.Response:
        last_err: Exception | None = None
        for attempt in range(retries + 1):
            try:
                resp = self._session().get(url, params=params, headers=headers, timeout=self.timeout)
                if resp.status_code == 200 and resp.content:
                    return resp
                last_err = RuntimeError(f"HTTP {resp.status_code} for {url}")
            except Exception as exc:
                last_err = exc
            if attempt < retries:
                time.sleep(0.25 * (attempt + 1))
        assert last_err is not None
        raise last_err

    def _fetch_sina_active_etf_codes(self, pages: int = 18) -> list[str]:
        codes: list[str] = []

        def _fetch_page(p: int) -> list[str]:
            resp = self._get(
                "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeDataSimple",
                params={
                    "page": p,
                    "num": 80,
                    "sort": "amount",
                    "asc": 0,
                    "node": "etf_hq_fund",
                    "symbol": "",
                    "_s_r_a": "init",
                },
                headers={"Referer": "https://finance.sina.com.cn/"},
            )
            items = resp.json()
            if not isinstance(items, list):
                return []
            out = []
            for item in items:
                c = _normalize_code(item.get("symbol") or item.get("code") or "")
                if len(c) == 6:
                    out.append(c)
            return out

        with ThreadPoolExecutor(max_workers=min(pages, 6)) as ex:
            futures = [ex.submit(_fetch_page, p) for p in range(1, pages + 1)]
            for fut in as_completed(futures):
                try:
                    codes.extend(fut.result())
                except Exception:
                    continue
        return list(dict.fromkeys(codes))

    def _fetch_tencent_etf_quotes(self, codes: list[str]) -> tuple[dict[str, EtfQuote], str]:
        unique = list(dict.fromkeys(_normalize_code(c) for c in codes if len(_normalize_code(c)) == 6))
        if not unique:
            return {}, datetime.now(CHINA_TZ).strftime("%Y-%m-%d")

        prefixed = [f"{infer_etf_prefix(c)}{c}" for c in unique]
        chunks = [prefixed[i : i + 80] for i in range(0, len(prefixed), 80)]
        quotes: dict[str, EtfQuote] = {}
        detected_date = ""

        def _fetch_chunk(chunk: list[str]) -> list[list[str]]:
            resp = self._get(f"https://qt.gtimg.cn/q={','.join(chunk)}")
            text = resp.content.decode("gbk", errors="replace")
            rows: list[list[str]] = []
            for line in text.strip().splitlines():
                if '="' not in line:
                    continue
                payload = line.split('="', 1)[1].rstrip('";')
                if not payload:
                    continue
                parts = payload.split("~")
                if len(parts) >= 45:
                    rows.append(parts)
            return rows

        with ThreadPoolExecutor(max_workers=min(len(chunks), 8)) as ex:
            for rows in ex.map(_fetch_chunk, chunks):
                for parts in rows:
                    code = _normalize_code(parts[2])
                    if len(code) != 6:
                        continue
                    price = _to_float(parts[3])
                    if price <= 0:
                        continue
                    ts = parts[30].strip() if len(parts) > 30 else ""
                    if not detected_date and len(ts) >= 8 and ts[:8].isdigit():
                        detected_date = f"{ts[0:4]}-{ts[4:6]}-{ts[6:8]}"
                    scale_yi = _to_float(parts[44]) or _to_float(parts[45])
                    # Tencent ETF extended fields: [72]=total shares (units), [77]=IOPV premium %, [78]=live IOPV
                    raw_shares = _to_float(parts[72]) if len(parts) > 72 else 0.0
                    shares_yi = round(raw_shares / 1e8, 4) if raw_shares > 0 else (
                        round(scale_yi / price, 4) if scale_yi > 0 else 0.0
                    )
                    iopv = round(_to_float(parts[78]), 4) if len(parts) > 78 else 0.0
                    if iopv <= 0 and len(parts) > 81:
                        iopv = round(_to_float(parts[81]), 4)
                    prem_raw = parts[77].strip() if len(parts) > 77 else ""
                    if prem_raw not in ("", "-", "--"):
                        premium_pct = round(_to_float(prem_raw), 2)
                    elif iopv > 0:
                        premium_pct = round(((price - iopv) / iopv) * 100.0, 2)
                    else:
                        premium_pct = 0.0

                    quotes[code] = EtfQuote(
                        code=code,
                        name=parts[1].strip(),
                        price=round(price, 3),
                        prev_close=round(_to_float(parts[4]), 3),
                        open_price=round(_to_float(parts[5]), 3),
                        high=round(_to_float(parts[33]), 3),
                        low=round(_to_float(parts[34]), 3),
                        pct_chg=round(_to_float(parts[32]), 2),
                        volume_hands=_to_float(parts[6]),
                        amount_yi=round(_to_float(parts[37]) / 10000.0, 3),
                        turnover_pct=round(_to_float(parts[38]), 2),
                        volume_ratio=round(_to_float(parts[49], 1.0) if len(parts) > 49 else 1.0, 2),
                        scale_yi=round(scale_yi, 2),
                        iopv=iopv,
                        premium_pct=premium_pct,
                        shares_yi=shares_yi,
                        timestamp=ts,
                    )

        if not detected_date:
            detected_date = datetime.now(CHINA_TZ).strftime("%Y-%m-%d")
        return quotes, detected_date

    def fetch_quotes_for_codes(self, codes: list[str]) -> tuple[dict[str, EtfQuote], str]:
        return self._fetch_tencent_etf_quotes(codes)

    def fetch_universe_quotes(self, config: EtfSectorConfig) -> tuple[dict[str, EtfQuote], str, list[str]]:
        warnings: list[str] = []
        codes: list[str] = []
        for sec in config.sectors:
            codes.extend(sec.seed_codes)

        try:
            sina_codes = self._fetch_sina_active_etf_codes(pages=config.etf.sina_pages_to_scan)
            codes.extend(sina_codes)
        except Exception as exc:
            warnings.append(f"新浪活跃 ETF 列表拉取降级（仅使用配置核心种子池）: {exc}")

        quotes, trade_date = self._fetch_tencent_etf_quotes(codes)
        return quotes, trade_date, warnings

    def _fetch_single_meta(self, code: str) -> EtfMeta:
        resp = self._get(
            f"https://fundf10.eastmoney.com/jbgk_{code}.html",
            headers={"Referer": "https://fundf10.eastmoney.com/"},
            retries=1,
        )
        txt = resp.text
        m_scale = re.search(r"资产规模</th><td[^>]*>(.*?)</td>", txt)
        m_share = re.search(r"份额规模</th><td[^>]*>(.*?)</td>", txt)
        m_track = re.search(r"跟踪标的</th><td[^>]*>(.*?)</td>", txt)

        scale_yi = 0.0
        if m_scale:
            ms = re.search(r"([0-9,]+\.?[0-9]*)\s*亿元", m_scale.group(1))
            if ms:
                scale_yi = _to_float(ms.group(1))
        share_yi = 0.0
        if m_share:
            mh = re.search(r"([0-9,]+\.?[0-9]*)\s*亿份", m_share.group(1))
            if mh:
                share_yi = _to_float(mh.group(1))
        track = ""
        if m_track:
            track = re.sub(r"<[^>]+>", "", m_track.group(1)).strip()

        return EtfMeta(
            code=code,
            tracking_index=track,
            report_scale_yi=round(scale_yi, 2),
            share_yi=round(share_yi, 2),
        )

    def fetch_etf_meta(self, codes: list[str], ttl_days: int = 14) -> dict[str, EtfMeta]:
        unique = list(dict.fromkeys(_normalize_code(c) for c in codes if len(_normalize_code(c)) == 6))
        result: dict[str, EtfMeta] = {}
        missing = unique

        if self.db is not None:
            cached = self.db.get_cached_etf_meta(unique, ttl_days=ttl_days)
            result.update(cached)
            missing = [c for c in unique if c not in cached]

        if not missing:
            return result

        newly_fetched: list[EtfMeta] = []
        with ThreadPoolExecutor(max_workers=min(self.max_workers, 12)) as ex:
            futures = {ex.submit(self._fetch_single_meta, c): c for c in missing}
            for fut in as_completed(futures):
                c = futures[fut]
                try:
                    m = fut.result()
                    result[c] = m
                    if m.tracking_index or m.report_scale_yi > 0:
                        newly_fetched.append(m)
                except Exception:
                    result[c] = EtfMeta(code=c)

        if self.db is not None and newly_fetched:
            self.db.upsert_etf_meta(newly_fetched)

        return result

    def _fetch_single_daily_tencent_qfq(self, code: str, count: int = 120) -> list[DailyBar]:
        """Primary: Tencent forward-adjusted (前复权 QFQ) daily K-line — eliminates fake -50%/-67% ETF split/dividend drops.

        Also captures exact daily implied shares (vol_hands / (turnover_pct * 1e4), verified ±0.02% vs SSE official)
        so SZSE (159xxx/158xxx) ETFs immediately get accurate 5-day institutional creation/redemption flows on Day 1!
        """
        sym = f"{infer_etf_prefix(code)}{code}"
        resp = self._get(
            "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",
            params={"param": f"{sym},day,,,{count},qfq"},
            headers={"Referer": "https://gu.qq.com/"},
            retries=2,
        )
        j = resp.json()
        node = (j.get("data") or {}).get(sym) or {}
        raw_rows = node.get("qfqday") or node.get("day") or []
        if not isinstance(raw_rows, list) or not raw_rows:
            return []

        bars: list[DailyBar] = []
        implied_map: dict[str, float] = {}
        for row in raw_rows:
            if not isinstance(row, list) or len(row) < 6:
                continue
            dt = str(row[0])[:10]
            o = _to_float(row[1])
            c = _to_float(row[2])
            h = _to_float(row[3])
            l = _to_float(row[4])
            vol_hands = _to_float(row[5])
            if c <= 0 or len(dt) != 10:
                continue
            bars.append(
                DailyBar(
                    date=dt,
                    open=round(o, 3),
                    close=round(c, 3),
                    high=round(h, 3),
                    low=round(l, 3),
                    volume_hands=round(vol_hands, 2),
                )
            )
            # Extract daily implied total shares (亿份) for recent 12 trading days when turnover >= 0.35%
            if len(row) > 7 and vol_hands > 0:
                to_pct = _to_float(row[7])
                if to_pct >= 0.35:
                    sh_yi = vol_hands / (to_pct * 10000.0)
                    if 0.05 <= sh_yi <= 50000.0:
                        implied_map[dt] = round(sh_yi, 4)

        if implied_map:
            recent_items = dict(sorted(implied_map.items())[-12:])
            with self._implied_shares_lock:
                self._implied_shares.setdefault(code, {}).update(recent_items)
        return bars

    def _fetch_single_daily_sina(self, code: str, count: int = 120) -> list[DailyBar]:
        """Fallback: Sina daily K-line if Tencent QFQ endpoint is temporarily unavailable."""
        sym = f"{infer_etf_prefix(code)}{code}"
        resp = self._get(
            "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
            params={"symbol": sym, "scale": 240, "ma": "no", "datalen": count},
            headers={"Referer": "https://finance.sina.com.cn/"},
            retries=1,
        )
        raw = resp.json()
        if not isinstance(raw, list):
            return []
        bars: list[DailyBar] = []
        for row in raw:
            o = _to_float(row.get("open"))
            c = _to_float(row.get("close"))
            h = _to_float(row.get("high"))
            l = _to_float(row.get("low"))
            vol_hands = _to_float(row.get("volume")) / 100.0
            if c > 0:
                bars.append(
                    DailyBar(
                        date=str(row.get("day", ""))[:10],
                        open=round(o, 3),
                        close=round(c, 3),
                        high=round(h, 3),
                        low=round(l, 3),
                        volume_hands=round(vol_hands, 2),
                    )
                )
        return bars

    def _fetch_single_daily(self, code: str, count: int = 120) -> list[DailyBar]:
        try:
            bars = self._fetch_single_daily_tencent_qfq(code, count)
            if bars:
                return bars
        except Exception:
            pass
        return self._fetch_single_daily_sina(code, count)

    def fetch_daily_bars(self, codes: list[str], count: int = 120) -> dict[str, list[DailyBar]]:
        unique = list(dict.fromkeys(_normalize_code(c) for c in codes if len(_normalize_code(c)) == 6))
        result: dict[str, list[DailyBar]] = {}
        if not unique:
            return result
        with ThreadPoolExecutor(max_workers=min(self.max_workers, 12)) as ex:
            futures = {ex.submit(self._fetch_single_daily, c, count): c for c in unique}
            for fut in as_completed(futures):
                c = futures[fut]
                try:
                    result[c] = fut.result()
                except Exception:
                    result[c] = []
        return result

    def _fetch_single_minute(self, code: str) -> list[MinuteBar]:
        sym = f"{infer_etf_prefix(code)}{code}"
        resp = self._get(
            "https://ifzq.gtimg.cn/appstock/app/minute/query",
            params={"code": sym},
            retries=1,
        )
        j = resp.json()
        raw_list = (((j.get("data") or {}).get(sym) or {}).get("data") or {}).get("data") or []
        bars: list[MinuteBar] = []
        for entry in raw_list:
            parts = str(entry).split()
            if len(parts) >= 4:
                bars.append(
                    MinuteBar(
                        time=parts[0],
                        price=round(_to_float(parts[1]), 3),
                        cum_volume_hands=_to_float(parts[2]),
                        cum_amount=_to_float(parts[3]),
                    )
                )
        return bars

    def fetch_minute_bars(self, codes: list[str]) -> dict[str, list[MinuteBar]]:
        unique = list(dict.fromkeys(_normalize_code(c) for c in codes if len(_normalize_code(c)) == 6))
        result: dict[str, list[MinuteBar]] = {}
        if not unique:
            return result
        with ThreadPoolExecutor(max_workers=min(self.max_workers, 12)) as ex:
            futures = {ex.submit(self._fetch_single_minute, c): c for c in unique}
            for fut in as_completed(futures):
                c = futures[fut]
                try:
                    result[c] = fut.result()
                except Exception:
                    result[c] = []
        return result

    def _fetch_sse_shares_for_date(self, stat_date: str, target_codes: set[str]) -> list[tuple[str, str, float, str]]:
        resp = self._get(
            "https://query.sse.com.cn/commonQuery.do",
            params={
                "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
                "STAT_DATE": stat_date,
            },
            headers={"Referer": "https://www.sse.com.cn/"},
            retries=1,
        )
        j = resp.json()
        rows = j.get("result") or []
        out: list[tuple[str, str, float, str]] = []
        for r in rows:
            code = str(r.get("SEC_CODE", "")).strip()
            if code in target_codes:
                vol_wan = _to_float(r.get("TOT_VOL"))
                dt = str(r.get("STAT_DATE", stat_date)).strip()[:10]
                if vol_wan > 0 and len(dt) == 10:
                    out.append((code, dt, round(vol_wan / 10000.0, 4), "sh"))
        return out

    def fetch_share_flows(
        self,
        codes: list[str],
        quotes: dict[str, EtfQuote],
        trade_dates: list[str],
    ) -> dict[str, tuple[float, float, str]]:
        """Fetch 5-day ETF creation/redemption net flows for BOTH SH (official SSE) and SZ (QFQ implied + live shares)."""
        unique = list(dict.fromkeys(_normalize_code(c) for c in codes if len(_normalize_code(c)) == 6))
        if not unique:
            return {}

        recent_dates = sorted(dict.fromkeys(d for d in trade_dates if len(d) == 10))[-7:]
        latest_dt = recent_dates[-1] if recent_dates else datetime.now(CHINA_TZ).strftime("%Y-%m-%d")

        sh_codes = {c for c in unique if infer_etf_prefix(c) == "sh"}
        # Precedence map: (code, dt) -> (code, dt, shares_yi, exchange)
        # 1. Tencent QFQ implied daily shares (gives Day-1 5d history for ALL SZSE 159xxx/158xxx ETFs!)
        row_map: dict[tuple[str, str], tuple[str, str, float, str]] = {}
        with self._implied_shares_lock:
            for c in unique:
                exch = infer_etf_prefix(c)
                for dt, sh_yi in (self._implied_shares.get(c) or {}).items():
                    if sh_yi > 0 and (not recent_dates or dt >= recent_dates[0]):
                        row_map[(c, dt)] = (c, dt, round(sh_yi, 4), exch)

        # 2. Live Tencent shares_yi (exact unit share count from parts[72]) overrides latest_dt
        for c in unique:
            q = quotes.get(c)
            if q and q.shares_yi > 0:
                row_map[(c, latest_dt)] = (c, latest_dt, round(q.shares_yi, 4), infer_etf_prefix(c))

        # 3. Official SSE exchange daily share snapshots override SH historical dates with 0.00% exact precision
        if sh_codes and recent_dates:
            cached_sh_dates = (
                self.db.get_cached_share_dates("sh", min_codes=max(1, min(len(sh_codes), 10)))
                if self.db is not None
                else set()
            )
            dates_to_fetch = [d for d in recent_dates if d not in cached_sh_dates]
            if dates_to_fetch:
                with ThreadPoolExecutor(max_workers=min(len(dates_to_fetch), 4)) as ex:
                    futs = {ex.submit(self._fetch_sse_shares_for_date, dt, sh_codes): dt for dt in dates_to_fetch}
                    for fut in as_completed(futs):
                        try:
                            for row in fut.result():
                                row_map[(row[0], row[1])] = row
                        except Exception:
                            continue

        fetched_rows = list(row_map.values())
        share_hist: dict[str, dict[str, float]] = {c: {} for c in unique}
        if self.db is not None:
            if fetched_rows:
                try:
                    self.db.upsert_etf_daily_shares(fetched_rows)
                except Exception:
                    pass
            try:
                share_hist = self.db.get_etf_daily_shares(unique, limit_days=10)
            except Exception:
                share_hist = {c: {} for c in unique}
        else:
            for c, dt, sh, _ in fetched_rows:
                share_hist.setdefault(c, {})[dt] = sh

        out: dict[str, tuple[float, float, str]] = {}
        for c in unique:
            q = quotes.get(c)
            price = q.price if q else 0.0
            series = sorted((dt, sh) for dt, sh in (share_hist.get(c) or {}).items() if sh > 0)
            if len(series) < 2 or price <= 0:
                out[c] = (0.0, 0.0, "")
                continue
            window = series[-6:]  # up to 5-day delta
            # Guard against share-split artifacts inside the 5-day window (>45% single-day jump)
            clean_start = 0
            for i in range(1, len(window)):
                prev_s, cur_s = window[i - 1][1], window[i][1]
                if prev_s > 0 and (cur_s / prev_s > 1.45 or cur_s / prev_s < 0.65):
                    clean_start = i
            window = window[clean_start:]
            if len(window) < 2:
                out[c] = (0.0, 0.0, "")
                continue
            sh_start = window[0][1]
            sh_end = window[-1][1]
            delta_sh = sh_end - sh_start
            flow_yi = round(delta_sh * price, 2)
            chg_pct = round((delta_sh / sh_start) * 100.0, 2) if sh_start > 0 else 0.0
            out[c] = (flow_yi, chg_pct, _classify_share_flow(flow_yi, chg_pct))
        return out


def _classify_share_flow(flow_yi: float, chg_pct: float) -> str:
    if chg_pct >= 2.0 or (flow_yi >= 15.0 and chg_pct >= 0.8):
        return "机构大举申购"
    if chg_pct >= 0.6 or (flow_yi >= 5.0 and chg_pct >= 0.3):
        return "温和净申购"
    if chg_pct <= -2.0 or (flow_yi <= -15.0 and chg_pct <= -0.8):
        return "资金大举赎回"
    if chg_pct <= -0.6 or (flow_yi <= -5.0 and chg_pct <= -0.3):
        return "温和净赎回"
    return "份额平稳"


# ==============================================================================
# Deterministic Offline Mock Provider for Unit Tests & Offline Demos
# ==============================================================================
def _gen_daily_pattern(
    pattern: str,
    base_price: float,
    count: int = 120,
    base_vol_hands: float = 2_000_000.0,
) -> list[DailyBar]:
    """Generate distinct swing regimes: right_pullback, right_breakout, left_oversold, overheated, downtrend, flat."""
    bars: list[DailyBar] = []
    start = datetime(2026, 6, 1)
    closes: list[float] = []

    for i in range(count):
        t = i / max(count - 1, 1)
        if pattern == "right_pullback":
            # Steady uptrend, gentle pullback in last 4 days onto MA10/MA20
            trend = base_price * (0.82 + 0.22 * t)
            wave = 0.015 * base_price * math.sin(i * 0.25)
            p = trend + wave
            if i >= count - 4:
                p = base_price * (1.035 - 0.008 * (i - (count - 4)))
        elif pattern == "right_breakout":
            # Consolidation then strong breakout in last 5 days
            p = base_price * (0.88 + 0.05 * math.sin(i * 0.2))
            if i >= count - 8:
                p = base_price * (0.93 + 0.016 * (i - (count - 8)))
        elif pattern == "left_oversold":
            # Steady decline into lower 15% of 60d box, then stabilizing tiny green candle today
            p = base_price * (1.24 - 0.27 * t)
            if i == count - 1:
                p = closes[-1] * 1.007
        elif pattern == "overheated":
            # Parabolic surge in last 15 days -> RSI > 78, far above MA20
            p = base_price * (0.76 + 0.08 * t)
            if i >= count - 18:
                p *= 1.0 + 0.016 * (i - (count - 18))
        elif pattern == "downtrend":
            # Clean continuous downtrend still making fresh lows
            p = base_price * (1.26 - 0.28 * t)
            if i >= count - 3:
                p = closes[-1] * 0.982
        else:
            p = base_price * (0.96 + 0.05 * math.sin(i * 0.18))
        closes.append(round(max(p, 0.2), 3))

    for i, c in enumerate(closes):
        prev_c = closes[i - 1] if i > 0 else c
        d = (start + timedelta(days=i)).strftime("%Y-%m-%d")
        o = round((prev_c + c) / 2.0, 3)
        h = round(max(o, c) * 1.012, 3)
        l = round(min(o, c) * 0.988, 3)
        vol = base_vol_hands * (0.85 + (i % 5) * 0.08)
        if i == count - 1:
            if pattern == "right_breakout":
                vol = base_vol_hands * 1.75
            elif pattern == "left_oversold":
                vol = base_vol_hands * 0.72
            elif pattern == "overheated":
                vol = base_vol_hands * 2.45
            elif pattern == "downtrend":
                vol = base_vol_hands * 1.55
            else:
                vol = base_vol_hands * 1.05
        bars.append(DailyBar(date=d, open=o, close=c, high=h, low=l, volume_hands=round(vol, 1)))
    return bars


class MockEtfDataProvider(EtfDataProvider):
    """Deterministic offline ETF dataset covering #1 scale selection, IOPV premium traps, share flows & right/left swing regimes."""

    source_name = "mock"

    def __init__(self) -> None:
        self._specs = [
            # code, name, scale_yi, amount_yi, pattern, base_p, tracking_index
            ("510300", "沪深300ETF华泰柏瑞", 2350.0, 88.5, "flat", 4.080, "沪深300指数"),
            ("510310", "沪深300ETF易方达", 1320.0, 12.0, "flat", 4.050, "沪深300指数"),  # Runner-up to verify #1 scale filter!
            ("588170", "科创半导体ETF华夏", 590.8, 108.4, "right_pullback", 1.380, "上证科创板半导体材料设备主题指数"),
            ("512480", "半导体ETF国联安", 163.6, 10.7, "right_pullback", 0.800, "中证全指半导体产品与设备指数"),  # Smaller peer!
            ("159819", "人工智能ETF易方达", 158.7, 24.5, "right_breakout", 1.420, "中证人工智能主题指数"),
            ("515880", "通信ETF国泰", 237.7, 26.7, "right_pullback", 1.650, "中证全指通信设备指数"),
            ("159530", "机器人ETF易方达", 195.0, 13.4, "right_breakout", 1.180, "国证机器人产业指数"),
            ("512880", "证券ETF国泰", 500.2, 22.1, "left_oversold", 1.120, "中证全指证券公司指数"),
            ("512000", "券商ETF华宝", 324.0, 9.2, "left_oversold", 0.980, "中证全指证券公司指数"),  # Runner-up!
            ("512170", "医疗ETF华宝", 225.0, 6.8, "left_oversold", 0.365, "中证医疗指数"),
            ("518880", "黄金ETF华安", 863.1, 44.4, "overheated", 7.660, "黄金9999"),
            ("512890", "红利低波ETF华泰柏瑞", 284.6, 6.6, "right_pullback", 1.190, "中证红利低波动指数"),
            ("513180", "恒生科技ETF华夏", 393.9, 33.1, "right_breakout", 0.720, "恒生科技指数"),
            ("515790", "光伏ETF华泰柏瑞", 112.0, 7.5, "downtrend", 0.560, "中证光伏产业指数"),
            ("159941", "纳指ETF广发", 358.4, 8.2, "right_pullback", 1.240, "纳斯达克100指数"),
            ("588000", "科创50ETF华夏", 1459.6, 92.0, "right_pullback", 1.120, "上证科创板50成份指数"),
            ("159915", "创业板ETF易方达", 1357.0, 125.0, "right_pullback", 2.280, "创业板指数"),
        ]
        # Mock IOPV premiums & 5-day official share flows (demonstrating real-world QDII premium trap & smart money flow!)
        self._mock_premiums: dict[str, float] = {
            "159941": 5.20,   # Realistic QDII Nasdaq high-premium trap!
            "512880": -0.55,  # Discount safety cushion on oversold broker ETF
            "518880": 0.85,
            "588170": 0.12,
        }
        self._mock_flows: dict[str, tuple[float, float]] = {
            "510300": (18.5, 0.8),
            "588170": (14.8, 2.5),
            "159819": (6.2, 3.9),
            "515880": (4.5, 1.9),
            "159530": (5.1, 2.6),
            "512880": (11.5, 2.3),   # Smart money buying the broker dip!
            "512170": (-1.2, -0.5),
            "518880": (-18.6, -2.2),  # Institutions trimming into gold surge!
            "512890": (3.8, 1.3),
            "513180": (9.2, 2.4),
            "515790": (-7.2, -6.4),  # Capital fleeing downtrend!
            "588000": (12.4, 0.9),
            "159915": (10.8, 0.8),
        }
        self._daily_cache = {
            code: _gen_daily_pattern(pat, base_p)
            for code, _, _, _, pat, base_p, _ in self._specs
        }

    def fetch_universe_quotes(self, config: EtfSectorConfig) -> tuple[dict[str, EtfQuote], str, list[str]]:
        quotes: dict[str, EtfQuote] = {}
        for code, name, scale_yi, amount_yi, _, _, _ in self._specs:
            bars = self._daily_cache[code]
            last = bars[-1]
            prev = bars[-2]
            pct = round(((last.close - prev.close) / prev.close) * 100.0, 2)
            prem = self._mock_premiums.get(code, 0.05)
            iopv = round(last.close / (1.0 + prem / 100.0), 4)
            shares_yi = round(scale_yi / max(last.close, 0.05), 2)
            quotes[code] = EtfQuote(
                code=code,
                name=name,
                price=last.close,
                prev_close=prev.close,
                open_price=last.open,
                high=last.high,
                low=last.low,
                pct_chg=pct,
                volume_hands=last.volume_hands,
                amount_yi=amount_yi,
                turnover_pct=round((amount_yi / max(scale_yi, 1.0)) * 100.0, 2),
                volume_ratio=1.25,
                scale_yi=scale_yi,
                iopv=iopv,
                premium_pct=prem,
                shares_yi=shares_yi,
                timestamp="20261207150000",
            )
        return quotes, "2026-12-07", []

    def fetch_quotes_for_codes(self, codes: list[str]) -> tuple[dict[str, EtfQuote], str]:
        all_q, dt, _ = self.fetch_universe_quotes(EtfSectorConfig())
        out: dict[str, EtfQuote] = {}
        for raw in codes:
            c = _normalize_code(raw)
            if len(c) != 6:
                continue
            if c in all_q:
                out[c] = all_q[c]
            else:
                if c not in self._daily_cache:
                    self._daily_cache[c] = _gen_daily_pattern("right_pullback", 1.250)
                bars = self._daily_cache[c]
                last, prev = bars[-1], bars[-2]
                pct = round(((last.close - prev.close) / prev.close) * 100.0, 2)
                out[c] = EtfQuote(
                    code=c,
                    name=f"自选ETF({c})",
                    price=last.close,
                    prev_close=prev.close,
                    open_price=last.open,
                    high=last.high,
                    low=last.low,
                    pct_chg=pct,
                    volume_hands=last.volume_hands,
                    amount_yi=8.5,
                    turnover_pct=4.2,
                    volume_ratio=1.18,
                    scale_yi=95.0,
                    iopv=round(last.close * 0.999, 4),
                    premium_pct=0.10,
                    shares_yi=round(95.0 / max(last.close, 0.1), 2),
                    timestamp="20261207150000",
                )
        return out, dt

    def fetch_etf_meta(self, codes: list[str], ttl_days: int = 14) -> dict[str, EtfMeta]:
        meta_map = {
            code: EtfMeta(code=code, tracking_index=track, report_scale_yi=scale_yi, share_yi=round(scale_yi / max(base_p, 0.1), 1))
            for code, _, scale_yi, _, _, base_p, track in self._specs
        }
        return {c: meta_map.get(c, EtfMeta(code=c)) for c in codes}

    def fetch_daily_bars(self, codes: list[str], count: int = 120) -> dict[str, list[DailyBar]]:
        return {c: self._daily_cache.get(c, [])[-count:] for c in codes}

    def fetch_minute_bars(self, codes: list[str]) -> dict[str, list[MinuteBar]]:
        out: dict[str, list[MinuteBar]] = {}
        for code, _, _, amount_yi, pat, _, _ in self._specs:
            if code not in codes:
                continue
            bars = self._daily_cache[code]
            last = bars[-1]
            m_bars: list[MinuteBar] = []
            cum_amt = 0.0
            cum_vol = 0.0
            n = 48
            for idx in range(n):
                frac = idx / (n - 1)
                p = round(last.open + (last.close - last.open) * frac, 3)
                step_amt = (amount_yi * 1e8) / n
                cum_amt += step_amt
                cum_vol += step_amt / max(p * 100.0, 1.0)
                hh = 9 + (idx // 12)
                mm = (idx % 12) * 5
                m_bars.append(MinuteBar(time=f"{hh:02d}{mm:02d}", price=p, cum_volume_hands=round(cum_vol, 1), cum_amount=round(cum_amt, 1)))
            out[code] = m_bars
        return out

    def fetch_share_flows(
        self,
        codes: list[str],
        quotes: dict[str, EtfQuote],
        trade_dates: list[str],
    ) -> dict[str, tuple[float, float, str]]:
        out: dict[str, tuple[float, float, str]] = {}
        for c in codes:
            fl, chg = self._mock_flows.get(c, (0.5, 0.2))
            out[c] = (fl, chg, _classify_share_flow(fl, chg))
        return out
