from __future__ import annotations

from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import re
import threading
import time
from typing import Any

import requests

from ashare_hunter.etf.models import EtfQuote
from ashare_hunter.etf.provider import LiveEtfDataProvider
from ashare_hunter.models import DailyBar, MinuteBar
from ashare_hunter.national_team.models import (
    EtfHolderMeta,
    NationalTeamConfig,
    QuarterlySharePoint,
)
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
    if val is None:
        return default
    s = re.sub(r"<[^>]+>", "", str(val)).replace(",", "").replace("%", "").strip()
    if not s or s in ("-", "--", "---"):
        return default
    try:
        return float(s)
    except ValueError:
        return default


class NationalTeamDataProvider(ABC):
    source_name: str = "base"

    @abstractmethod
    def fetch_bundle(
        self,
        config: NationalTeamConfig,
    ) -> tuple[
        str,                                # trade_date
        dict[str, EtfQuote],                # quotes
        dict[str, list[DailyBar]],          # daily_bars
        dict[str, list[MinuteBar]],         # minute_bars
        dict[str, dict[str, float]],        # daily_shares {code: {date: shares_yi}}
        dict[str, EtfHolderMeta],           # holder_meta
        list[str],                          # warnings
    ]:
        """Fetch all required market, official exchange share, and institutional holder data."""


class LiveNationalTeamProvider(NationalTeamDataProvider):
    """Live multi-source provider: SSE official daily shares + SZSE official shares + EastMoney cyrjg/gmbd + Tencent/Sina."""

    source_name = "live"

    def __init__(
        self,
        db: HunterDatabase | None = None,
        *,
        max_workers: int = 10,
        timeout: int = 10,
    ) -> None:
        self.db = db
        self.max_workers = max_workers
        self.timeout = timeout
        self._etf_provider = LiveEtfDataProvider(db=db, max_workers=max_workers, timeout=timeout)
        self._local = threading.local()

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

    def _fetch_szse_latest_share(self, code: str) -> tuple[str, str, float, str] | None:
        resp = self._get(
            "https://www.szse.cn/api/report/ShowReport/data",
            params={
                "SHOWTYPE": "JSON",
                "CATALOGID": "1945",
                "TABKEY": "tab1",
                "txtQueryKeyAndJC": code,
            },
            headers={"Referer": "https://www.szse.cn/", "Accept": "application/json"},
            retries=1,
        )
        arr = resp.json()
        if not isinstance(arr, list) or not arr:
            return None
        meta = arr[0].get("metadata") or {}
        cols = meta.get("cols") or {}
        dqgm_header = str(cols.get("dqgm", ""))
        m_date = re.search(r"(\d{4}-\d{2}-\d{2})", dqgm_header)
        stat_date = m_date.group(1) if m_date else str(meta.get("subname", "")).strip()[:10]

        for row in arr[0].get("data") or []:
            raw_code = re.sub(r"[^0-9]", "", str(row.get("sys_key", "")))
            if raw_code.endswith(code):
                vol_wan = _to_float(row.get("dqgm"))
                if vol_wan > 0 and len(stat_date) == 10:
                    return (code, stat_date, round(vol_wan / 10000.0, 4), "sz")
        return None

    def _fetch_single_holder_meta(self, code: str) -> EtfHolderMeta:
        hdr = {"Referer": "https://fundf10.eastmoney.com/"}
        inst_pct = 0.0
        inst_prev_pct = 0.0
        inst_date = ""
        q_shares = 0.0
        q_date = ""
        q_history: list[QuarterlySharePoint] = []

        # 1. Institutional holder ratio (cyrjg)
        try:
            r1 = self._get(
                "https://fundf10.eastmoney.com/FundArchivesDatas.aspx",
                params={"type": "cyrjg", "code": code},
                headers=hdr,
                retries=1,
            )
            tr_list = re.findall(r"<tr>(.*?)</tr>", r1.text, flags=re.S)
            parsed_rows: list[tuple[str, float]] = []
            for tr in tr_list[1:]:
                tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.S)
                if len(tds) >= 2:
                    dt = re.sub(r"<[^>]+>", "", tds[0]).strip()
                    pct = _to_float(tds[1])
                    if re.match(r"\d{4}-\d{2}-\d{2}", dt) and pct > 0:
                        parsed_rows.append((dt, pct))
            if parsed_rows:
                inst_date, inst_pct = parsed_rows[0]
            if len(parsed_rows) >= 2:
                inst_prev_pct = parsed_rows[1][1]
        except Exception:
            pass

        # 2. Quarterly scale & shares history (gmbd) - fetch up to 12 quarters (3 full years) for true peak capacity
        try:
            r2 = self._get(
                "https://fundf10.eastmoney.com/FundArchivesDatas.aspx",
                params={"type": "gmbd", "code": code},
                headers=hdr,
                retries=1,
            )
            tr_list = re.findall(r"<tr>(.*?)</tr>", r2.text, flags=re.S)
            for tr in tr_list[1:13]:
                tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.S)
                if len(tds) >= 6:
                    dt = re.sub(r"<[^>]+>", "", tds[0]).strip()
                    if not re.match(r"\d{4}-\d{2}-\d{2}", dt):
                        continue
                    q_history.append(
                        QuarterlySharePoint(
                            report_date=dt,
                            subscribe_yi=round(_to_float(tds[1]), 2),
                            redeem_yi=round(_to_float(tds[2]), 2),
                            end_shares_yi=round(_to_float(tds[3]), 2),
                            end_nav_yi=round(_to_float(tds[4]), 2),
                            nav_change_pct=round(_to_float(tds[5]), 2),
                        )
                    )
            if q_history:
                q_date = q_history[0].report_date
                q_shares = q_history[0].end_shares_yi
        except Exception:
            pass

        return EtfHolderMeta(
            code=code,
            inst_hold_pct=round(inst_pct, 2),
            inst_hold_prev_pct=round(inst_prev_pct, 2),
            inst_report_date=inst_date,
            quarter_end_shares_yi=round(q_shares, 2),
            quarter_report_date=q_date,
            quarterly_history=q_history,
        )

    def _fetch_holder_meta_batch(self, codes: list[str], ttl_days: int = 7) -> dict[str, EtfHolderMeta]:
        result: dict[str, EtfHolderMeta] = {}
        missing = list(codes)
        if self.db is not None:
            cached = self.db.get_cached_holder_meta(codes, ttl_days=ttl_days)
            # Upgrade any older cached entries that only stored <= 6 quarters so we have full 3-year peak capacity
            usable = {k: v for k, v in cached.items() if len(v.quarterly_history) >= 8}
            result.update(usable)
            missing = [c for c in codes if c not in usable]
        if not missing:
            return result

        newly: list[EtfHolderMeta] = []
        with ThreadPoolExecutor(max_workers=min(len(missing), 8)) as ex:
            futs = {ex.submit(self._fetch_single_holder_meta, c): c for c in missing}
            for fut in as_completed(futs):
                c = futs[fut]
                try:
                    m = fut.result()
                    result[c] = m
                    if m.inst_hold_pct > 0 or m.quarter_end_shares_yi > 0:
                        newly.append(m)
                except Exception:
                    result[c] = EtfHolderMeta(code=c)

        if self.db is not None and newly:
            self.db.upsert_holder_meta(newly)
        return result

    def fetch_bundle(
        self,
        config: NationalTeamConfig,
    ) -> tuple[
        str,
        dict[str, EtfQuote],
        dict[str, list[DailyBar]],
        dict[str, list[MinuteBar]],
        dict[str, dict[str, float]],
        dict[str, EtfHolderMeta],
        list[str],
    ]:
        warnings: list[str] = []
        codes = [e.code for e in config.etfs]
        sh_codes = {e.code for e in config.etfs if e.exchange == "sh"}
        sz_codes = [e.code for e in config.etfs if e.exchange == "sz"]

        # Step 1: Parallel fetch of live quotes, 60d K-lines, intraday minute bars, and holder meta
        with ThreadPoolExecutor(max_workers=4) as ex:
            fut_quotes = ex.submit(self._etf_provider.fetch_quotes_for_codes, codes)
            fut_daily = ex.submit(self._etf_provider.fetch_daily_bars, codes, config.settings.kline_days)
            fut_min = ex.submit(self._etf_provider.fetch_minute_bars, codes)
            fut_holder = ex.submit(self._fetch_holder_meta_batch, codes, config.settings.holder_meta_ttl_days)

            quotes, trade_date = fut_quotes.result()
            daily_bars = fut_daily.result()
            minute_bars = fut_min.result()
            holder_meta = fut_holder.result()

        # Step 2: Determine exact recent trading dates from 510300 (or any populated daily series)
        ref_bars = daily_bars.get("510300") or next((v for v in daily_bars.values() if v), [])
        hist_n = max(config.settings.history_days, 6) + 2
        candidate_dates = [b.date for b in ref_bars[-hist_n:]] if ref_bars else []
        if trade_date and trade_date not in candidate_dates:
            candidate_dates.append(trade_date)
        candidate_dates = sorted(dict.fromkeys(d for d in candidate_dates if len(d) == 10))[-hist_n:]

        # Step 3: Fetch official SSE daily shares (skipping already-cached past dates, always checking latest 2)
        cached_sh_dates = self.db.get_cached_share_dates("sh", min_codes=max(1, len(sh_codes) - 2)) if self.db else set()
        recent_check = set(candidate_dates[-2:])
        dates_to_fetch = [d for d in candidate_dates if (d not in cached_sh_dates) or (d in recent_check)]

        fetched_share_rows: list[tuple[str, str, float, str]] = []
        if sh_codes and dates_to_fetch:
            with ThreadPoolExecutor(max_workers=min(len(dates_to_fetch), 6)) as ex:
                futs = {ex.submit(self._fetch_sse_shares_for_date, dt, sh_codes): dt for dt in dates_to_fetch}
                for fut in as_completed(futs):
                    try:
                        fetched_share_rows.extend(fut.result())
                    except Exception as exc:
                        warnings.append(f"上交所份额拉取跳过({futs[fut]}): {exc}")

        # Step 4: Fetch latest official SZSE shares sequentially to avoid SZSE rate-limit resets
        for idx, c in enumerate(sz_codes):
            if idx > 0:
                time.sleep(0.15)
            try:
                row = self._fetch_szse_latest_share(c)
                if row is not None:
                    fetched_share_rows.append(row)
            except Exception as exc:
                warnings.append(f"深交所份额拉取跳过({c}): {exc}")

        # Merge into SQLite so daily share series accumulate persistently across runs
        daily_shares: dict[str, dict[str, float]] = {c: {} for c in codes}
        if self.db is not None:
            if fetched_share_rows:
                self.db.upsert_etf_daily_shares(fetched_share_rows)
            daily_shares = self.db.get_etf_daily_shares(codes, limit_days=hist_n + 4)
        else:
            for c, dt, sh, _ in fetched_share_rows:
                daily_shares.setdefault(c, {})[dt] = sh
            daily_shares = {c: dict(sorted(d.items())) for c, d in daily_shares.items()}

        return trade_date, quotes, daily_bars, minute_bars, daily_shares, holder_meta, warnings


# ==============================================================================
# Deterministic Offline Mock Provider for Unit Tests & Demos
# ==============================================================================
class MockNationalTeamProvider(NationalTeamDataProvider):
    """Offline mock simulating realistic 10-day National Team ETF accumulation + tail-end support."""

    source_name = "mock"

    def fetch_bundle(
        self,
        config: NationalTeamConfig,
    ) -> tuple[
        str,
        dict[str, EtfQuote],
        dict[str, list[DailyBar]],
        dict[str, list[MinuteBar]],
        dict[str, dict[str, float]],
        dict[str, EtfHolderMeta],
        list[str],
    ]:
        trade_dates = [
            "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-28",
            "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07",
        ]
        # (price, pct_chg, amount_yi, avg20_amt_yi, base_shares_yi, daily_deltas, inst_pct, prev_inst_pct, q_shares, tail_spike)
        specs: dict[str, tuple[float, float, float, float, float, list[float], float, float, float, bool]] = {
            "510300": (4.070, 0.45, 118.5, 48.0, 540.0, [1.2, 0.8, -0.5, 2.5, 1.5, 3.0, 2.2, 4.5, 18.0, 6.2], 82.5, 79.1, 460.0, True),
            "510310": (3.920, 0.42, 64.2, 26.5, 310.0, [0.8, 0.4, -0.3, 1.8, 1.0, 2.0, 1.5, 3.2, 12.5, 4.1], 88.2, 85.4, 270.0, True),
            "510330": (4.150, 0.38, 32.0, 16.0, 228.0, [0.3, 0.2, 0.1, 0.6, 0.5, 0.9, 0.8, 1.4, 4.2, 1.5], 91.6, 89.0, 205.0, True),
            "159919": (4.240, 0.40, 28.5, 14.2, 204.0, [0.2, 0.1, 0.0, 0.5, 0.4, 0.8, 0.7, 1.1, 3.8, 1.2], 93.4, 91.2, 175.0, False),
            "510050": (2.780, 0.52, 54.0, 24.0, 242.0, [0.5, -0.2, 0.3, 1.0, 0.6, 1.1, 0.8, 1.9, 5.4, 2.0], 76.8, 74.0, 218.0, True),
            "510180": (3.420, 0.35, 6.5, 3.8, 72.0, [0.1, 0.0, 0.0, 0.2, 0.1, 0.2, 0.1, 0.3, 0.8, 0.3], 94.1, 93.5, 66.0, False),
            "510500": (6.120, 0.68, 42.0, 22.0, 136.0, [0.2, -0.3, 0.1, 0.4, 0.5, 0.8, 0.9, 1.2, 4.5, 1.8], 79.3, 76.5, 118.0, True),
            "512100": (2.680, 0.85, 39.5, 21.0, 320.0, [-0.5, -0.4, 0.2, 0.5, 0.6, 1.0, 1.2, 1.5, 6.0, 2.4], 71.2, 68.4, 285.0, False),
            "159845": (2.540, 0.72, 16.4, 11.2, 128.0, [-0.2, 0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.8, 2.2, 0.9], 74.0, 72.1, 112.0, False),
            "560010": (2.490, 0.64, 11.8, 8.6, 94.0, [0.0, -0.1, 0.1, 0.1, 0.2, 0.3, 0.2, 0.4, 1.4, 0.5], 69.5, 68.0, 84.0, False),
            "159915": (2.280, -0.35, 48.0, 46.0, 206.0, [-0.8, -0.6, 0.2, -0.4, 0.1, -0.3, -0.5, 0.2, -1.2, -0.4], 63.2, 65.1, 208.0, False),
            "588000": (1.120, -0.50, 36.0, 39.0, 820.0, [-1.5, -1.0, 0.5, -0.8, -0.4, 0.2, -0.9, -0.6, -2.5, -1.0], 58.4, 60.2, 835.0, False),
        }

        quotes: dict[str, EtfQuote] = {}
        daily_bars: dict[str, list[DailyBar]] = {}
        minute_bars: dict[str, list[MinuteBar]] = {}
        daily_shares: dict[str, dict[str, float]] = {}
        holder_meta: dict[str, EtfHolderMeta] = {}

        for edef in config.etfs:
            code = edef.code
            price, pct, amt, avg20, base_sh, deltas, inst_p, prev_inst, q_sh, tail_spike = specs.get(
                code, (3.0, 0.2, 15.0, 12.0, 100.0, [0.1] * 10, 75.0, 74.0, 95.0, False)
            )
            cur_sh = base_sh
            sh_map: dict[str, float] = {}
            for d, delta in zip(trade_dates, deltas):
                cur_sh = round(cur_sh + delta, 2)
                sh_map[d] = cur_sh
            daily_shares[code] = sh_map

            scale_yi = round(cur_sh * price, 2)
            prev_c = round(price / (1.0 + pct / 100.0), 3)
            quotes[code] = EtfQuote(
                code=code,
                name=edef.name,
                price=price,
                prev_close=prev_c,
                open_price=round(prev_c * 0.996, 3),
                high=round(price * 1.005, 3),
                low=round(prev_c * 0.991, 3),
                pct_chg=pct,
                volume_hands=round((amt * 1e8) / max(price * 100.0, 1.0), 1),
                amount_yi=amt,
                turnover_pct=round((amt / max(scale_yi, 1.0)) * 100.0, 2),
                volume_ratio=round(amt / max(avg20, 0.1), 2),
                scale_yi=scale_yi,
                timestamp="20261207150000",
            )

            # 25 daily bars so 20d avg amount matches avg20_amt_yi
            dbars: list[DailyBar] = []
            start_dt = datetime(2026, 11, 2)
            for i in range(25):
                d_str = trade_dates[i - 15] if i >= 15 else (start_dt + timedelta(days=i)).strftime("%Y-%m-%d")
                p_i = round(price * (0.985 + 0.0006 * i), 3) if i < 24 else price
                a_i = amt if i == 24 else avg20 * (0.92 + (i % 4) * 0.05)
                v_h = round((a_i * 1e8) / max(p_i * 100.0, 1.0), 1)
                dbars.append(DailyBar(date=d_str, open=round(p_i * 0.998, 3), close=p_i, high=round(p_i * 1.006, 3), low=round(p_i * 0.994, 3), volume_hands=v_h))
            daily_bars[code] = dbars

            # Intraday 1-min bars (240 points: 09:30-11:30 & 13:00-15:00) with realistic tail-end support wave
            mbars: list[MinuteBar] = []
            cum_a = 0.0
            cum_v = 0.0
            times: list[str] = []
            for m in range(120):
                t = datetime(2026, 12, 7, 9, 30) + timedelta(minutes=m)
                times.append(t.strftime("%H%M"))
            for m in range(120):
                t = datetime(2026, 12, 7, 13, 0) + timedelta(minutes=m)
                times.append(t.strftime("%H%M"))

            total_yuan = amt * 1e8
            for idx, hhmm in enumerate(times):
                is_tail = idx >= 210  # 14:30 - 15:00
                if tail_spike:
                    w = (0.34 / 30.0) if is_tail else (0.66 / 210.0)
                    p_now = round(prev_c * (0.994 + (0.010 * (idx - 210) / 29.0 if is_tail else 0.0)), 3)
                else:
                    w = 1.0 / 240.0
                    p_now = round(prev_c + (price - prev_c) * (idx / 239.0), 3)
                step_a = total_yuan * w
                cum_a += step_a
                cum_v += step_a / max(p_now * 100.0, 1.0)
                mbars.append(MinuteBar(time=hhmm, price=p_now, cum_volume_hands=round(cum_v, 1), cum_amount=round(cum_a, 1)))
            minute_bars[code] = mbars

            q_dates_mult = [
                ("2026-09-30", 1.00),
                ("2026-06-30", 0.78),
                ("2026-03-31", 1.15),
                ("2025-12-31", 1.48),
                ("2025-09-30", 1.52),
                ("2025-06-30", 1.58),
                ("2025-03-31", 1.42),
                ("2024-12-31", 1.46),
            ]
            holder_meta[code] = EtfHolderMeta(
                code=code,
                inst_hold_pct=inst_p,
                inst_hold_prev_pct=prev_inst,
                inst_report_date="2026-06-30",
                quarter_end_shares_yi=q_sh,
                quarter_report_date="2026-09-30",
                quarterly_history=[
                    QuarterlySharePoint(
                        report_date=qd,
                        subscribe_yi=round(q_sh * mult * 0.22, 1),
                        redeem_yi=round(q_sh * mult * 0.19, 1),
                        end_shares_yi=round(q_sh * mult, 1),
                        end_nav_yi=round(q_sh * mult * price, 1),
                        nav_change_pct=4.2 if idx % 2 == 0 else -1.8,
                    )
                    for idx, (qd, mult) in enumerate(q_dates_mult)
                ],
            )

        return "2026-12-07", quotes, daily_bars, minute_bars, daily_shares, holder_meta, []
