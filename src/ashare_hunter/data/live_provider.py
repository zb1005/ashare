from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import json
import re
import threading
import time
from typing import Any

import requests

from ashare_hunter.config import StrategyConfig
from ashare_hunter.data.base import DataProvider
from ashare_hunter.models import (
    ConceptBoard,
    DailyBar,
    DragonTigerInfo,
    IndexQuote,
    LimitPoolItem,
    MarketSnapshot,
    MinuteBar,
    PopularityItem,
    SessionType,
    StockConcepts,
    StockQuote,
    infer_market_prefix,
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

BENCHMARK_INDICES = [
    ("sh000001", "上证指数"),
    ("sz399001", "深证成指"),
    ("sz399006", "创业板指"),
    ("sh000688", "科创50"),
    ("sh000852", "中证1000"),
]

SINA_TECH_CAPACITY_NODES = [
    ("cyb", 40),          # 创业板成交额前40（光模块/AI应用/软件容量核心）
    ("kcb", 40),          # 科创板成交额前40（国产芯片/算力/AI硬件核心）
    ("sw2_270100", 25),   # 申万二级·半导体（寒武纪/海光/中芯等芯片中军）
    ("sw2_270200", 20),   # 申万二级·元件/PCB/光模块
    ("sw2_270500", 20),   # 申万二级·消费电子/AI终端硬件
    ("sw2_710100", 20),   # 申万二级·计算机设备/信创算力
    ("sw2_710200", 20),   # 申万二级·IT服务/华为昇腾鸿蒙
    ("sw2_710400", 20),   # 申万二级·软件开发/AI智能体
    ("gn_zjqrgn", 20),    # 机器人/具身智能概念
]

SINA_TECH_NODES = [
    "gn_hwhs",     # 华为海思
    "gn_hwhm",     # 华为鸿蒙
    "gn_hwgn",     # 华为概念
    "gn_gcrj",     # 国产软件
    "gn_zjqrgn",   # 机器人概念
]


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "" or val == "-":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _to_int(val: Any, default: int = 0) -> int:
    if val is None or val == "" or val == "-":
        return default
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _format_hhmmss(raw: Any) -> str:
    if not raw:
        return ""
    s = str(raw).strip().zfill(6)
    if len(s) != 6 or not s.isdigit():
        return str(raw)
    return f"{s[0:2]}:{s[2:4]}:{s[4:6]}"


def _normalize_code(raw: str) -> str:
    s = re.sub(r"[^0-9]", "", str(raw or ""))
    return s[-6:] if len(s) >= 6 else s


class LiveMarketDataProvider(DataProvider):
    """Multi-source A-share live data provider (EastMoney pools/rank/F10 + Tencent quotes/K/min + Sina rankings)."""

    source_name = "live"

    def __init__(self, config: StrategyConfig, db: HunterDatabase | None = None) -> None:
        self.config = config
        self.db = db
        self.timeout = config.app.request_timeout_sec
        self.max_workers = config.app.max_workers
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

    def _post_json(
        self,
        url: str,
        payload: dict[str, Any],
        *,
        headers: dict[str, str] | None = None,
        retries: int = 2,
    ) -> dict[str, Any]:
        last_err: Exception | None = None
        req_headers = {"Content-Type": "application/json"}
        if headers:
            req_headers.update(headers)
        for attempt in range(retries + 1):
            try:
                resp = self._session().post(url, json=payload, headers=req_headers, timeout=self.timeout)
                if resp.status_code == 200 and resp.content:
                    return resp.json()
                last_err = RuntimeError(f"HTTP {resp.status_code} for {url}")
            except Exception as exc:
                last_err = exc
            if attempt < retries:
                time.sleep(0.25 * (attempt + 1))
        assert last_err is not None
        raise last_err

    # ------------------------------------------------------------------
    # Indices & Tencent Real-Time Batch Quotes
    # ------------------------------------------------------------------
    def _fetch_tencent_raw(self, prefixed_codes: list[str]) -> list[list[str]]:
        if not prefixed_codes:
            return []
        rows: list[list[str]] = []
        chunk_size = 60
        for i in range(0, len(prefixed_codes), chunk_size):
            chunk = prefixed_codes[i : i + chunk_size]
            url = f"https://qt.gtimg.cn/q={','.join(chunk)}"
            resp = self._get(url, retries=2)
            text = resp.content.decode("gbk", errors="replace")
            for line in text.strip().splitlines():
                if '="' not in line:
                    continue
                payload = line.split('="', 1)[1].rstrip('";')
                if not payload:
                    continue
                parts = payload.split("~")
                if len(parts) >= 38:
                    rows.append(parts)
        return rows

    def _fetch_indices_and_trade_date(self, requested_date: str | None = None) -> tuple[list[IndexQuote], str]:
        codes = [c for c, _ in BENCHMARK_INDICES]
        name_map = dict(BENCHMARK_INDICES)
        indices: list[IndexQuote] = []
        detected_date = ""

        rows = self._fetch_tencent_raw(codes)
        for parts in rows:
            code = parts[2].strip()
            # Match full prefixed code by checking market prefix + code
            market_num = parts[0].strip()
            prefix = "sh" if market_num == "1" else "sz"
            full_code = f"{prefix}{code}"
            ts = parts[30].strip() if len(parts) > 30 else ""
            if full_code == "sh000001" and len(ts) >= 8 and ts[:8].isdigit():
                detected_date = ts[:8]
            indices.append(
                IndexQuote(
                    code=full_code,
                    name=name_map.get(full_code, parts[1].strip()),
                    price=_to_float(parts[3]),
                    prev_close=_to_float(parts[4]),
                    pct_chg=_to_float(parts[32]),
                    amount_yi=round(_to_float(parts[37]) / 10000.0, 2),
                )
            )

        if requested_date:
            trade_date = re.sub(r"[^0-9]", "", requested_date)[:8]
        elif detected_date:
            trade_date = detected_date
        else:
            trade_date = datetime.now(CHINA_TZ).strftime("%Y%m%d")

        return indices, trade_date

    def fetch_batch_quotes(self, codes: list[str]) -> dict[str, StockQuote]:
        unique_codes = list(dict.fromkeys(_normalize_code(c) for c in codes if len(_normalize_code(c)) == 6))
        if not unique_codes:
            return {}
        prefixed = [f"{infer_market_prefix(c)}{c}" for c in unique_codes]
        rows = self._fetch_tencent_raw(prefixed)
        quotes: dict[str, StockQuote] = {}
        for parts in rows:
            code = _normalize_code(parts[2])
            if len(code) != 6:
                continue
            price = _to_float(parts[3])
            prev_close = _to_float(parts[4])
            open_price = _to_float(parts[5])
            pct_chg = _to_float(parts[32])
            bid1_price = _to_float(parts[9]) if len(parts) > 9 else 0.0
            bid1_vol_hands = _to_float(parts[10]) if len(parts) > 10 else 0.0
            ask1_price = _to_float(parts[19]) if len(parts) > 19 else 0.0
            ask1_vol_hands = _to_float(parts[20]) if len(parts) > 20 else 0.0
            raw_vol = _to_float(parts[6])
            amount_yi = round(_to_float(parts[37]) / 10000.0, 3)

            # Call-auction (09:15-09:25) & pre-market (08:30-09:15) live price resolution:
            # Before 09:25 matching locks, parts[3] may be 0 or stale prev_close while bid1_price holds live virtual match price.
            if amount_yi <= 0 and open_price <= 0 and bid1_price > 0 and prev_close > 0:
                price = bid1_price
                open_price = bid1_price
                pct_chg = round(((bid1_price - prev_close) / prev_close) * 100.0, 2)
            elif price <= 0 and prev_close > 0:
                price = prev_close
            if price <= 0:
                continue

            # Tencent reports STAR Market (688xxx) volume in shares instead of hands (100 shares)
            vol_hands = raw_vol
            if raw_vol > 0 and amount_yi > 0:
                implied_h = (amount_yi * 1e8) / (raw_vol * 100.0)
                implied_s = (amount_yi * 1e8) / raw_vol
                if implied_h < price * 0.25 and 0.5 * price <= implied_s <= 2.0 * price:
                    vol_hands = round(raw_vol / 100.0, 2)
            quotes[code] = StockQuote(
                code=code,
                name=parts[1].strip(),
                price=price,
                prev_close=prev_close,
                open_price=open_price,
                high=_to_float(parts[33]) or price,
                low=_to_float(parts[34]) or price,
                pct_chg=pct_chg,
                volume_hands=vol_hands,
                amount_yi=amount_yi,
                turnover_pct=_to_float(parts[38]),
                volume_ratio=_to_float(parts[49], 1.0) if len(parts) > 49 else 1.0,
                float_mv_yi=_to_float(parts[44]) if len(parts) > 44 else 0.0,
                total_mv_yi=_to_float(parts[45]) if len(parts) > 45 else 0.0,
                limit_up_price=_to_float(parts[47]) if len(parts) > 47 else 0.0,
                limit_down_price=_to_float(parts[48]) if len(parts) > 48 else 0.0,
                bid1_price=bid1_price,
                bid1_vol_hands=bid1_vol_hands,
                ask1_price=ask1_price,
                ask1_vol_hands=ask1_vol_hands,
                timestamp=parts[30].strip() if len(parts) > 30 else "",
            )
        return quotes

    # ------------------------------------------------------------------
    # EastMoney 5 Sentiment Pools (ZT / ZB / DT / QS / YZT)
    # ------------------------------------------------------------------
    def _fetch_em_pool(self, endpoint: str, pool_type: str, trade_date: str, sort: str, pagesize: int = 200) -> list[LimitPoolItem]:
        url = f"https://push2ex.eastmoney.com/{endpoint}"
        params = {
            "ut": "7eea3edcaed734bea9cbfc24409ed989",
            "dpt": "wz.ztzt",
            "Pageindex": 0,
            "pagesize": pagesize,
            "sort": sort,
            "date": trade_date,
        }
        resp = self._get(url, params=params, headers={"Referer": "https://quote.eastmoney.com/"})
        data = resp.json().get("data") or {}
        pool = data.get("pool") or []
        items: list[LimitPoolItem] = []
        for raw in pool:
            code = _normalize_code(raw.get("c", ""))
            if len(code) != 6:
                continue
            zttj = raw.get("zttj") or {}
            items.append(
                LimitPoolItem(
                    code=code,
                    name=str(raw.get("n", "")).strip(),
                    pool_type=pool_type,
                    price=round(_to_float(raw.get("p")) / 1000.0, 2),
                    pct_chg=round(_to_float(raw.get("zdp")), 2),
                    amount_yi=round(_to_float(raw.get("amount")) / 1e8, 3),
                    float_mv_yi=round(_to_float(raw.get("ltsz")) / 1e8, 2),
                    turnover_pct=round(_to_float(raw.get("hs")), 2),
                    limit_up_days=_to_int(raw.get("lbc")),
                    first_seal_time=_format_hhmmss(raw.get("fbt") or raw.get("yfbt")),
                    last_seal_time=_format_hhmmss(raw.get("lbt")),
                    seal_amount_yi=round(_to_float(raw.get("fund")) / 1e8, 3),
                    broken_count=_to_int(raw.get("zbc")),
                    zt_stat_days=_to_int(zttj.get("days")),
                    zt_stat_count=_to_int(zttj.get("ct")),
                    industry=str(raw.get("hybk", "")).strip(),
                    is_new_high=bool(_to_int(raw.get("nh"))),
                    yesterday_lbc=_to_int(raw.get("ylbc")),
                )
            )
        return items

    # ------------------------------------------------------------------
    # EastMoney Real-Time Popularity Rank (Top 100)
    # ------------------------------------------------------------------
    def _fetch_popularity_rank(self, limit: int = 100) -> list[PopularityItem]:
        payload = {
            "appId": "appId01",
            "globalId": "786e4c21-70dc-435a-93bb-38",
            "marketType": "",
            "pageNo": 1,
            "pageSize": limit,
        }
        j = self._post_json(
            "https://emappdata.eastmoney.com/stockrank/getAllCurrentList",
            payload,
            headers={"Referer": "https://guba.eastmoney.com/"},
        )
        rows = j.get("data") or []
        result: list[PopularityItem] = []
        for row in rows:
            code = _normalize_code(row.get("sc", ""))
            if len(code) != 6:
                continue
            result.append(
                PopularityItem(
                    code=code,
                    rank=_to_int(row.get("rk")),
                    rank_change=_to_int(row.get("rc")),
                    hist_rank_change=_to_int(row.get("hisRc")),
                )
            )
        return result

    # ------------------------------------------------------------------
    # Sina Concept Boards & Top Market Gainers / Turnover Candidates
    # ------------------------------------------------------------------
    def _fetch_sina_concepts(self) -> list[ConceptBoard]:
        resp = self._get(
            "https://vip.stock.finance.sina.com.cn/q/view/newFLJK.php",
            params={"param": "class"},
            headers={"Referer": "https://finance.sina.com.cn/"},
        )
        text = resp.content.decode("gbk", errors="replace")
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            return []
        raw_map = json.loads(m.group(0))
        boards: list[ConceptBoard] = []
        for key, val in raw_map.items():
            parts = str(val).split(",")
            if len(parts) < 13:
                continue
            boards.append(
                ConceptBoard(
                    code=key,
                    name=parts[1].strip(),
                    pct_chg=round(_to_float(parts[5]), 2),
                    amount_yi=round(_to_float(parts[7]) / 1e8, 2),
                    leader_code=_normalize_code(parts[8]),
                    leader_pct=round(_to_float(parts[9]), 2),
                    leader_name=parts[12].strip(),
                    source="sina",
                )
            )
        boards.sort(key=lambda b: b.pct_chg, reverse=True)
        return boards

    def _fetch_sina_node_codes(self, node: str, sort: str = "changepercent", num: int = 80) -> list[str]:
        url = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
        params = {
            "page": 1,
            "num": num,
            "sort": sort,
            "asc": 0,
            "node": node,
            "symbol": "",
            "_s_r_a": "init",
        }
        resp = self._get(url, params=params, headers={"Referer": "https://finance.sina.com.cn/"})
        data = resp.json()
        if not isinstance(data, list):
            return []
        codes: list[str] = []
        for item in data:
            c = _normalize_code(item.get("code") or item.get("symbol") or "")
            if len(c) == 6:
                codes.append(c)
        return codes

    # ------------------------------------------------------------------
    # EastMoney F10 Core Conception (with SQLite cache)
    # ------------------------------------------------------------------
    def _fetch_single_f10(self, code: str) -> StockConcepts:
        prefix = infer_market_prefix(code).upper()
        if prefix not in ("SH", "SZ"):
            return StockConcepts(code=code)
        url = "https://emweb.securities.eastmoney.com/PC_HSF10/CoreConception/PageAjax"
        resp = self._get(
            url,
            params={"code": f"{prefix}{code}"},
            headers={"Referer": "https://emweb.securities.eastmoney.com/"},
            retries=1,
        )
        j = resp.json()
        boards = [
            str(x.get("BOARD_NAME", "")).strip()
            for x in (j.get("ssbk") or [])
            if str(x.get("BOARD_NAME", "")).strip()
        ]
        highlights: list[str] = []
        for row in (j.get("hxtc") or [])[:5]:
            kw = str(row.get("KEYWORD", "")).strip()
            content = str(row.get("MAINPOINT_CONTENT", "")).strip()
            if kw and kw != "经营范围":
                snippet = f"{kw}：{content[:90]}" if content else kw
                highlights.append(snippet)
        return StockConcepts(code=code, boards=boards, core_highlights=highlights)

    def fetch_stock_concepts(self, codes: list[str]) -> dict[str, StockConcepts]:
        unique_codes = list(dict.fromkeys(_normalize_code(c) for c in codes if len(_normalize_code(c)) == 6))
        result: dict[str, StockConcepts] = {}
        missing = unique_codes

        if self.db is not None:
            cached = self.db.get_cached_concepts(unique_codes, ttl_days=self.config.app.f10_cache_ttl_days)
            result.update(cached)
            missing = [c for c in unique_codes if c not in cached]

        if not missing:
            return result

        newly_fetched: list[StockConcepts] = []
        with ThreadPoolExecutor(max_workers=self.max_workers) as ex:
            futures = {ex.submit(self._fetch_single_f10, code): code for code in missing}
            for fut in as_completed(futures):
                code = futures[fut]
                try:
                    sc = fut.result()
                    result[code] = sc
                    if sc.boards or sc.core_highlights:
                        newly_fetched.append(sc)
                except Exception:
                    result[code] = StockConcepts(code=code)

        if self.db is not None and newly_fetched:
            self.db.upsert_concepts(newly_fetched)

        return result

    # ------------------------------------------------------------------
    # Intraday Minute Bars & Daily QFQ K-Lines (Tencent)
    # ------------------------------------------------------------------
    def _fetch_single_minute(self, code: str) -> list[MinuteBar]:
        prefixed = f"{infer_market_prefix(code)}{code}"
        resp = self._get(
            "https://ifzq.gtimg.cn/appstock/app/minute/query",
            params={"code": prefixed},
            retries=1,
        )
        j = resp.json()
        raw_list = (((j.get("data") or {}).get(prefixed) or {}).get("data") or {}).get("data") or []
        bars: list[MinuteBar] = []
        for entry in raw_list:
            parts = str(entry).split()
            if len(parts) >= 4:
                p_val = _to_float(parts[1])
                v_raw = _to_float(parts[2])
                a_val = _to_float(parts[3])
                if p_val > 0 and v_raw > 0 and a_val > 0:
                    implied_h = a_val / (v_raw * 100.0)
                    implied_s = a_val / v_raw
                    if implied_h < p_val * 0.25 and 0.5 * p_val <= implied_s <= 2.0 * p_val:
                        v_raw = round(v_raw / 100.0, 2)
                bars.append(
                    MinuteBar(
                        time=parts[0],
                        price=p_val,
                        cum_volume_hands=v_raw,
                        cum_amount=a_val,
                    )
                )
        return bars

    def fetch_minute_bars(self, codes: list[str]) -> dict[str, list[MinuteBar]]:
        unique_codes = list(dict.fromkeys(_normalize_code(c) for c in codes if len(_normalize_code(c)) == 6))
        result: dict[str, list[MinuteBar]] = {}
        if not unique_codes:
            return result
        with ThreadPoolExecutor(max_workers=self.max_workers) as ex:
            futures = {ex.submit(self._fetch_single_minute, code): code for code in unique_codes}
            for fut in as_completed(futures):
                code = futures[fut]
                try:
                    result[code] = fut.result()
                except Exception:
                    result[code] = []
        return result

    def _fetch_sina_daily_by_symbol(self, prefixed_symbol: str, count: int = 45) -> list[DailyBar]:
        resp = self._get(
            "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
            params={"symbol": prefixed_symbol, "scale": 240, "ma": "no", "datalen": count},
            headers={"Referer": "https://finance.sina.com.cn/"},
            retries=1,
        )
        raw = resp.json()
        if not isinstance(raw, list):
            return []
        bars: list[DailyBar] = []
        for row in raw:
            c = _to_float(row.get("close"))
            if c <= 0:
                continue
            # Sina stock daily volume is in shares; convert to hands (100 shares)
            vol_hands = round(_to_float(row.get("volume")) / 100.0, 2)
            bars.append(
                DailyBar(
                    date=str(row.get("day", ""))[:10],
                    open=_to_float(row.get("open")),
                    close=c,
                    high=_to_float(row.get("high")),
                    low=_to_float(row.get("low")),
                    volume_hands=vol_hands,
                )
            )
        return bars

    def _fetch_single_daily(self, code: str, count: int = 45) -> list[DailyBar]:
        prefixed = f"{infer_market_prefix(code)}{code}"
        bars: list[DailyBar] = []
        try:
            resp = self._get(
                "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
                params={"param": f"{prefixed},day,,,{count},qfq"},
                retries=1,
            )
            j = resp.json()
            stock_data = (j.get("data") or {}).get(prefixed) or {}
            raw_bars = stock_data.get("qfqday") or stock_data.get("day") or []
            for row in raw_bars:
                if len(row) >= 6:
                    bars.append(
                        DailyBar(
                            date=str(row[0]),
                            open=_to_float(row[1]),
                            close=_to_float(row[2]),
                            high=_to_float(row[3]),
                            low=_to_float(row[4]),
                            volume_hands=_to_float(row[5]),
                        )
                    )
        except Exception:
            bars = []
        # Automatic fallback to Sina daily K-lines if Tencent fqkline returns empty/throttled
        if not bars:
            try:
                bars = self._fetch_sina_daily_by_symbol(prefixed, count=count)
            except Exception:
                bars = []
        return bars

    def fetch_daily_bars(self, codes: list[str], count: int = 45) -> dict[str, list[DailyBar]]:
        unique_codes = list(dict.fromkeys(_normalize_code(c) for c in codes if len(_normalize_code(c)) == 6))
        result: dict[str, list[DailyBar]] = {}
        if not unique_codes:
            return result
        with ThreadPoolExecutor(max_workers=self.max_workers) as ex:
            futures = {ex.submit(self._fetch_single_daily, code, count): code for code in unique_codes}
            for fut in as_completed(futures):
                code = futures[fut]
                try:
                    result[code] = fut.result()
                except Exception:
                    result[code] = []
        return result

    def fetch_index_daily_bars(self, count: int = 35) -> dict[str, list[DailyBar]]:
        """Fetch recent daily K-lines for Shanghai/Shenzhen/ChiNext/STAR benchmark indices."""
        syms = ["sh000001", "sz399001", "sz399006", "sh000688"]
        result: dict[str, list[DailyBar]] = {}
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = {ex.submit(self._fetch_sina_daily_by_symbol, s, count): s for s in syms}
            for fut in as_completed(futs):
                s = futs[fut]
                try:
                    result[s] = fut.result()
                except Exception:
                    result[s] = []
        return result

    def fetch_notice_body(self, art_code: str) -> str:
        """Fetch full plain-text content of an official EastMoney announcement by art_code."""
        if not art_code:
            return ""
        if self.db is not None:
            cached = self.db.get_cached_notice_bodies([art_code])
            if art_code in cached:
                return cached[art_code]
        try:
            resp = self._get(
                "https://np-cnotice-stock.eastmoney.com/api/content/ann",
                params={"art_code": art_code, "client_source": "web", "page_index": 1},
                headers={"Referer": "https://data.eastmoney.com/"},
                retries=1,
            )
            txt = str((resp.json().get("data") or {}).get("notice_content") or "").strip()
            if txt and self.db is not None:
                self.db.upsert_notice_bodies({art_code: txt})
            return txt
        except Exception:
            return ""

    def _fetch_notice_bodies_batch(self, art_codes: list[str]) -> dict[str, str]:
        unique = list(dict.fromkeys(a for a in art_codes if a))
        if not unique:
            return {}
        result: dict[str, str] = {}
        missing = unique
        if self.db is not None:
            cached = self.db.get_cached_notice_bodies(unique)
            result.update(cached)
            missing = [a for a in unique if a not in cached]
        if not missing:
            return result

        newly: dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=min(len(missing), 6)) as ex:
            futs = {ex.submit(self._fetch_single_notice_body_raw, ac): ac for ac in missing}
            for fut in as_completed(futs):
                ac = futs[fut]
                try:
                    txt = fut.result()
                    if txt:
                        result[ac] = txt
                        newly[ac] = txt
                except Exception:
                    continue
        if newly and self.db is not None:
            self.db.upsert_notice_bodies(newly)
        return result

    def _fetch_single_notice_body_raw(self, art_code: str) -> str:
        resp = self._get(
            "https://np-cnotice-stock.eastmoney.com/api/content/ann",
            params={"art_code": art_code, "client_source": "web", "page_index": 1},
            headers={"Referer": "https://data.eastmoney.com/"},
            retries=1,
        )
        return str((resp.json().get("data") or {}).get("notice_content") or "").strip()

    def fetch_regulatory_notices(self, codes: list[str], days: int = 21) -> dict[str, list[Any]]:
        """Fetch official SSE/SZSE regulatory/landmine announcements AND scan their full bodies for hidden risks."""
        from ashare_hunter.ai.llm_analyst import extract_notice_body_landmines
        from ashare_hunter.models import RegulatoryNotice

        unique_codes = list(dict.fromkeys(_normalize_code(c) for c in codes if len(_normalize_code(c)) == 6))
        if not unique_codes:
            return {}
        cutoff_str = (datetime.now(CHINA_TZ) - timedelta(days=max(days, 3))).strftime("%Y-%m-%d")
        severe_kws = ("严重异常波动", "停牌核查", "停牌自查", "监管工作函", "监管函", "关注函", "问询函", "立案", "重点监控", "退市风险")
        landmine_kws = ("减持计划", "减持股份", "拟减持", "减持预披露", "解除限售", "限售股上市流通", "澄清公告", "业绩预亏", "业绩预减")
        abnormal_kws = ("异常波动", "交易风险提示", "股价异动", "股票交易风险")

        chunks = [unique_codes[i : i + 5] for i in range(0, len(unique_codes), 5)]
        result: dict[str, list[RegulatoryNotice]] = {c: [] for c in unique_codes}

        def _fetch_chunk(chunk: list[str]) -> list[tuple[str, RegulatoryNotice]]:
            found: list[tuple[str, RegulatoryNotice]] = []
            resp = self._get(
                "https://np-anotice-stock.eastmoney.com/api/security/ann",
                params={
                    "sr": -1,
                    "page_size": 50,
                    "page_index": 1,
                    "ann_type": "A",
                    "client_source": "web",
                    "stock_list": ",".join(chunk),
                },
                headers={"Referer": "https://data.eastmoney.com/"},
                retries=1,
            )
            items = (resp.json().get("data") or {}).get("list") or []
            for it in items:
                dt = str(it.get("notice_date", ""))[:10]
                if not dt or dt < cutoff_str:
                    continue
                title = str(it.get("title", "")).strip()
                if not title:
                    continue
                level = ""
                if any(k in title for k in severe_kws):
                    level = "severe"
                elif any(k in title for k in landmine_kws):
                    level = "landmine"
                elif any(k in title for k in abnormal_kws):
                    level = "abnormal"
                if not level:
                    continue
                art_code = str(it.get("art_code") or "").strip()
                for c_obj in it.get("codes") or []:
                    sc = _normalize_code(c_obj.get("stock_code", ""))
                    if sc in chunk:
                        found.append((sc, RegulatoryNotice(date=dt, title=title[:80], level=level, art_code=art_code)))
            return found

        with ThreadPoolExecutor(max_workers=min(len(chunks), 8)) as ex:
            futs = [ex.submit(_fetch_chunk, ch) for ch in chunks]
            for fut in as_completed(futs):
                try:
                    for sc, notice in fut.result():
                        bucket = result.setdefault(sc, [])
                        if not any(x.date == notice.date and x.title == notice.title for x in bucket):
                            bucket.append(notice)
                except Exception:
                    continue

        # Concurrently fetch full bodies for the latest notice(s) of flagged stocks (cached in SQLite!)
        arts_to_fetch: list[str] = []
        for sc, nlist in result.items():
            for n in nlist[:2]:
                if n.art_code and n.art_code not in arts_to_fetch:
                    arts_to_fetch.append(n.art_code)
            if len(arts_to_fetch) >= 20:
                break
        body_map = self._fetch_notice_bodies_batch(arts_to_fetch[:20])
        for nlist in result.values():
            for n in nlist:
                body = body_map.get(n.art_code, "")
                if body:
                    flags, excerpt = extract_notice_body_landmines(n.title, body)
                    n.body_flags = flags
                    n.body_excerpt = excerpt
                    if "停牌核查/立案警示" in flags:
                        n.level = "severe"
                    elif any(f in ("实控人/股东减持中", "大额限售股解禁") for f in flags) and n.level == "abnormal":
                        n.level = "landmine"

        return {k: v[:6] for k, v in result.items() if v}

    def fetch_stock_recent_announcements_with_bodies(
        self,
        code: str,
        *,
        days: int = 30,
        max_items: int = 3,
    ) -> list[tuple[Any, str]]:
        """Fetch latest high-signal announcements (risk/clarification/selling/IR/earnings) with full bodies for deep audit."""
        from ashare_hunter.ai.llm_analyst import extract_notice_body_landmines
        from ashare_hunter.models import RegulatoryNotice

        norm = _normalize_code(code)
        if len(norm) != 6:
            return []
        cutoff_str = (datetime.now(CHINA_TZ) - timedelta(days=max(days, 7))).strftime("%Y-%m-%d")
        severe_kws = ("严重异常波动", "停牌核查", "停牌自查", "监管工作函", "监管函", "关注函", "问询函", "立案", "重点监控")
        landmine_kws = ("减持", "解除限售", "限售股", "澄清", "业绩预亏", "业绩预减")
        catalyst_kws = ("异常波动", "风险提示", "投资者关系", "业绩预告", "业绩快报", "中标", "重大合同", "战略合作", "收购")

        try:
            resp = self._get(
                "https://np-anotice-stock.eastmoney.com/api/security/ann",
                params={
                    "sr": -1,
                    "page_size": 30,
                    "page_index": 1,
                    "ann_type": "A",
                    "client_source": "web",
                    "stock_list": norm,
                },
                headers={"Referer": "https://data.eastmoney.com/"},
                retries=1,
            )
            items = (resp.json().get("data") or {}).get("list") or []
        except Exception:
            return []

        picked: list[RegulatoryNotice] = []
        for it in items:
            dt = str(it.get("notice_date", ""))[:10]
            if not dt or dt < cutoff_str:
                continue
            title = str(it.get("title", "")).strip()
            art_code = str(it.get("art_code") or "").strip()
            if not title or not art_code:
                continue
            level = ""
            if any(k in title for k in severe_kws):
                level = "severe"
            elif any(k in title for k in landmine_kws):
                level = "landmine"
            elif any(k in title for k in catalyst_kws):
                level = "abnormal"
            if not level:
                continue
            if any(x.art_code == art_code for x in picked):
                continue
            picked.append(RegulatoryNotice(date=dt, title=title[:90], level=level, art_code=art_code))
            if len(picked) >= max_items:
                break

        bodies = self._fetch_notice_bodies_batch([n.art_code for n in picked])
        out: list[tuple[RegulatoryNotice, str]] = []
        for n in picked:
            b = bodies.get(n.art_code, "")
            if b:
                flags, excerpt = extract_notice_body_landmines(n.title, b)
                n.body_flags = flags
                n.body_excerpt = excerpt
            out.append((n, b))
        return out

    # ------------------------------------------------------------------
    # Full Snapshot Assembly
    # ------------------------------------------------------------------
    def _find_prev_trade_date_with_zt(self, base_yyyymmdd: str) -> tuple[str, list[LimitPoolItem]]:
        """Walk back up to 5 weekdays before base_yyyymmdd to locate the most recent trading day's ZT pool."""
        try:
            dt = datetime.strptime(base_yyyymmdd[:8], "%Y%m%d")
        except Exception:
            dt = datetime.now(CHINA_TZ).replace(tzinfo=None)
        for _ in range(7):
            dt -= timedelta(days=1)
            if dt.weekday() >= 5:
                continue
            cand = dt.strftime("%Y%m%d")
            try:
                pool = self._fetch_em_pool("getTopicZTPool", "ZT", cand, "fbt:asc", 250)
                if pool:
                    return cand, pool
            except Exception:
                continue
        return base_yyyymmdd, []

    def _fetch_recent_5d_zt_history(
        self,
        base_yyyymmdd: str,
        today_zt_pool: list[LimitPoolItem],
        *,
        lookback_trade_days: int = 4,
    ) -> dict[str, dict[str, Any]]:
        """Build a rolling 5-trading-day official ZT dragon profile (cached permanently in SQLite for past dates).

        Ensures genuine multi-board A-share dragons (e.g. 3–6连板 leaders taking a 1–2 day washout rest)
        NEVER drop out of the recall universe or lose their dragon height recognition during intraday swings.
        """
        try:
            dt = datetime.strptime(base_yyyymmdd[:8], "%Y%m%d")
        except Exception:
            dt = datetime.now(CHINA_TZ).replace(tzinfo=None)

        # Gather enough prior weekdays to cover `lookback_trade_days` trading days (handles holidays gracefully)
        target_weekdays = max(lookback_trade_days + 3, 6)
        candidate_dates: list[str] = []
        cursor = dt
        for _ in range(target_weekdays * 2 + 4):
            cursor -= timedelta(days=1)
            if cursor.weekday() >= 5:
                continue
            candidate_dates.append(cursor.strftime("%Y%m%d"))
            if len(candidate_dates) >= target_weekdays:
                break

        past_pools: dict[str, list[dict[str, Any]]] = {}
        for d in candidate_dates:
            cached = self.db.get_cached_zt_pool(d) if self.db is not None else None
            if cached is not None:
                past_pools[d] = cached

        # If the most recent `lookback_trade_days` weekdays are already cached with real trading data, 0 HTTP calls needed!
        recent_hit_cnt = sum(1 for d in candidate_dates[:lookback_trade_days] if past_pools.get(d))
        if recent_hit_cnt >= lookback_trade_days:
            needed_fetch: list[str] = []
        else:
            recent_missing = [d for d in candidate_dates[:lookback_trade_days] if d not in past_pools]
            fallback_missing = [d for d in candidate_dates[lookback_trade_days:] if d not in past_pools]
            shortfall = max(0, lookback_trade_days - sum(1 for rows in past_pools.values() if rows))
            needed_fetch = recent_missing + fallback_missing[: max(0, shortfall - len(recent_missing) + 1)]
        if needed_fetch:
            def _fetch_one(d: str) -> tuple[str, list[dict[str, Any]]]:
                try:
                    items = self._fetch_em_pool("getTopicZTPool", "ZT", d, "lbc:desc", 250)
                    compact = [
                        {
                            "code": it.code,
                            "name": it.name,
                            "lbc": it.limit_up_days,
                            "amount_yi": it.amount_yi,
                            "industry": it.industry,
                        }
                        for it in items
                    ]
                    return d, compact
                except Exception:
                    return d, []

            with ThreadPoolExecutor(max_workers=min(len(needed_fetch), 6)) as ex:
                for d, compact in ex.map(_fetch_one, needed_fetch):
                    if compact:
                        past_pools[d] = compact
                        if self.db is not None:
                            try:
                                self.db.save_cached_zt_pool(d, compact)
                            except Exception:
                                pass

        # Keep the most recent `lookback_trade_days` non-empty past trading days + today
        valid_past_dates = sorted((d for d, rows in past_pools.items() if rows), reverse=True)[:lookback_trade_days]
        recent_4_past = set(valid_past_dates[:4])

        profile: dict[str, dict[str, Any]] = {}
        # Aggregate past trading days (oldest -> newest)
        for d in sorted(valid_past_dates):
            in_5d = d in recent_4_past
            for row in past_pools[d]:
                code = _normalize_code(row.get("code", ""))
                if len(code) != 6:
                    continue
                lbc = _to_int(row.get("lbc"), 1)
                rec = profile.setdefault(
                    code,
                    {
                        "code": code,
                        "name": str(row.get("name", "")).strip(),
                        "zt_days_5d": 0,
                        "max_lbc_5d": 0,
                        "zt_days_10d": 0,
                        "max_lbc_10d": 0,
                        "latest_lbc": 0,
                        "last_zt_date": "",
                        "industry": str(row.get("industry", "")).strip(),
                    },
                )
                rec["zt_days_10d"] += 1
                rec["max_lbc_10d"] = max(rec["max_lbc_10d"], lbc)
                if in_5d:
                    rec["zt_days_5d"] += 1
                    rec["max_lbc_5d"] = max(rec["max_lbc_5d"], lbc)
                rec["latest_lbc"] = lbc
                rec["last_zt_date"] = d
                if not rec["industry"] and row.get("industry"):
                    rec["industry"] = str(row.get("industry", "")).strip()

        # Merge today's live ZT pool
        for it in today_zt_pool:
            code = it.code
            lbc = max(it.limit_up_days, 1)
            rec = profile.setdefault(
                code,
                {
                    "code": code,
                    "name": it.name,
                    "zt_days_5d": 0,
                    "max_lbc_5d": 0,
                    "zt_days_10d": 0,
                    "max_lbc_10d": 0,
                    "latest_lbc": 0,
                    "last_zt_date": "",
                    "industry": it.industry,
                },
            )
            if rec["last_zt_date"] != base_yyyymmdd:
                rec["zt_days_5d"] += 1
                rec["zt_days_10d"] += 1
            rec["max_lbc_5d"] = max(rec["max_lbc_5d"], lbc)
            rec["max_lbc_10d"] = max(rec["max_lbc_10d"], lbc)
            rec["latest_lbc"] = lbc
            rec["last_zt_date"] = base_yyyymmdd
            if not rec["industry"] and it.industry:
                rec["industry"] = it.industry

        return profile

    def fetch_market_snapshot(
        self,
        session: SessionType,
        trade_date: str | None = None,
    ) -> MarketSnapshot:
        warnings: list[str] = []
        now_dt = datetime.now(CHINA_TZ)
        now_cn = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        hm = now_dt.hour * 100 + now_dt.minute

        try:
            indices, resolved_date = self._fetch_indices_and_trade_date(trade_date)
        except Exception as exc:
            indices = []
            resolved_date = re.sub(r"[^0-9]", "", trade_date or "")[:8] or now_dt.strftime("%Y%m%d")
            warnings.append(f"大盘指数获取失败: {exc}")

        market_amt_live = sum(ix.amount_yi for ix in indices if ix.code in ("sh000001", "sz399001"))
        is_pre_or_auction_window = (session == SessionType.AUCTION) or (
            trade_date is None and hm < 930 and market_amt_live < 50.0
        )

        zt_pool: list[LimitPoolItem] = []
        zb_pool: list[LimitPoolItem] = []
        dt_pool: list[LimitPoolItem] = []
        qs_pool: list[LimitPoolItem] = []
        yzt_pool: list[LimitPoolItem] = []
        popularity_rank: list[PopularityItem] = []
        concept_boards: list[ConceptBoard] = []
        sina_candidate_codes: list[str] = []

        # Concurrent multi-channel recall:
        #   - Official EastMoney sentiment/limit pools + Top-100 popularity
        #   - Whole-market capacity (hs_a amount Top-100) + ChiNext/STAR/Shenwan Tech capacity cores
        #   - Intraday breakout discovery (hs_a gainers + tech concept gainers)
        tasks: dict[str, Any] = {}
        with ThreadPoolExecutor(max_workers=self.max_workers) as ex:
            tasks["zt"] = ex.submit(self._fetch_em_pool, "getTopicZTPool", "ZT", resolved_date, "fbt:asc", 250)
            tasks["zb"] = ex.submit(self._fetch_em_pool, "getTopicZBPool", "ZB", resolved_date, "fbt:asc", 200)
            tasks["dt"] = ex.submit(self._fetch_em_pool, "getTopicDTPool", "DT", resolved_date, "fund:asc", 200)
            tasks["qs"] = ex.submit(self._fetch_em_pool, "getTopicQSPool", "QS", resolved_date, "zdp:desc", 200)
            tasks["yzt"] = ex.submit(self._fetch_em_pool, "getYesterdayZTPool", "YZT", resolved_date, "zs:desc", 200)
            tasks["pop"] = ex.submit(self._fetch_popularity_rank, 100)
            tasks["concepts"] = ex.submit(self._fetch_sina_concepts)
            tasks["sina_amount"] = ex.submit(self._fetch_sina_node_codes, "hs_a", "amount", 100)
            tasks["sina_gainers"] = ex.submit(self._fetch_sina_node_codes, "hs_a", "changepercent", 80)
            for node, lim in SINA_TECH_CAPACITY_NODES:
                tasks[f"sina_cap_{node}"] = ex.submit(self._fetch_sina_node_codes, node, "amount", lim)
            for node in SINA_TECH_NODES:
                tasks[f"sina_chg_{node}"] = ex.submit(self._fetch_sina_node_codes, node, "changepercent", 15)

            for key, fut in tasks.items():
                try:
                    res = fut.result()
                    if key == "zt":
                        zt_pool = res
                    elif key == "zb":
                        zb_pool = res
                    elif key == "dt":
                        dt_pool = res
                    elif key == "qs":
                        qs_pool = res
                    elif key == "yzt":
                        yzt_pool = res
                    elif key == "pop":
                        popularity_rank = res
                    elif key == "concepts":
                        concept_boards = res
                    elif key.startswith("sina_"):
                        sina_candidate_codes.extend(res)
                except Exception as exc:
                    warnings.append(f"数据源 [{key}] 降级跳过: {exc}")

        # Pre-market / Call-Auction Pool Fusion:
        # Before 09:30 (or in AUCTION mode), today's ZT/ZB/DT/QS pools are empty or still forming.
        # Automatically load the previous trading day's ZT/ZB/QS pools as the active relay/gene base pool!
        prev_pool_used = ""
        if is_pre_or_auction_window and not zt_pool:
            prev_date, prev_zt = self._find_prev_trade_date_with_zt(resolved_date)
            if prev_zt:
                prev_pool_used = prev_date
                zt_pool = prev_zt
                with ThreadPoolExecutor(max_workers=3) as ex:
                    f_zb = ex.submit(self._fetch_em_pool, "getTopicZBPool", "ZB", prev_date, "fbt:asc", 200)
                    f_dt = ex.submit(self._fetch_em_pool, "getTopicDTPool", "DT", prev_date, "fund:asc", 200)
                    f_qs = ex.submit(self._fetch_em_pool, "getTopicQSPool", "QS", prev_date, "zdp:desc", 200)
                    try:
                        zb_pool = f_zb.result()
                    except Exception:
                        pass
                    try:
                        dt_pool = f_dt.result()
                    except Exception:
                        pass
                    try:
                        qs_pool = f_qs.result()
                    except Exception:
                        pass
                stage_hint = (
                    "盘前筹备(09:15前)"
                    if hm < 915
                    else ("集合竞价动态撮合(09:15–09:25)" if hm < 925 else "竞价定格锁定(09:25–09:30)")
                )
                warnings.append(
                    f"【{stage_hint}】已融合上一交易日({prev_date})涨停/炸板连板底池 + 当前实时盘前/竞价报价，绝不漏掉弱转强与竞价抢筹核心。"
                )

        # Rolling 10-trading-day official ZT dragon profile (cached in SQLite for instant subsequent scans!)
        recent_zt_5d = self._fetch_recent_5d_zt_history(resolved_date, zt_pool, lookback_trade_days=9)
        rolling_dragon_codes = [
            rec["code"]
            for rec in sorted(
                (
                    r for r in recent_zt_5d.values()
                    if r.get("max_lbc_10d", r.get("max_lbc_5d", 0)) >= 2
                    or r.get("zt_days_10d", r.get("zt_days_5d", 0)) >= 2
                ),
                key=lambda r: (
                    r.get("max_lbc_10d", r.get("max_lbc_5d", 0)),
                    r.get("zt_days_10d", r.get("zt_days_5d", 0)),
                    r.get("last_zt_date", ""),
                ),
                reverse=True,
            )[:150]
        ]

        # Merge all recalled candidate codes (prioritizing 5d multi-board dragons, pools, capacity cores & pop)
        candidate_codes: list[str] = []
        candidate_codes.extend(rolling_dragon_codes)
        for item in zt_pool + zb_pool + qs_pool + yzt_pool:
            candidate_codes.append(item.code)
        for item in popularity_rank:
            candidate_codes.append(item.code)
        candidate_codes.extend(sina_candidate_codes)
        unique_codes = list(dict.fromkeys(candidate_codes))

        quotes: dict[str, StockQuote] = {}
        try:
            quotes = self.fetch_batch_quotes(unique_codes)
        except Exception as exc:
            warnings.append(f"腾讯实时批量行情拉取失败: {exc}")

        # In pre-market / call-auction mode, if EastMoney's getYesterdayZTPool hasn't updated live auction pct yet,
        # synthesize live YZT auction premiums directly from yesterday's ZT pool + live Tencent quotes!
        if (session == SessionType.AUCTION or prev_pool_used) and zt_pool and (not yzt_pool or prev_pool_used):
            synth_yzt: list[LimitPoolItem] = []
            for item in zt_pool:
                q = quotes.get(item.code)
                if q is None:
                    continue
                synth_yzt.append(
                    item.model_copy(
                        update={
                            "pool_type": "YZT",
                            "price": q.price,
                            "pct_chg": q.pct_chg,
                            "amount_yi": q.amount_yi,
                        }
                    )
                )
            if synth_yzt:
                yzt_pool = synth_yzt

        # Attach industry hints from ZT/ZB/QS/YZT/5d-ZT pools where available
        industry_map: dict[str, str] = {}
        for item in zt_pool + zb_pool + qs_pool + yzt_pool:
            if item.industry and item.code not in industry_map:
                industry_map[item.code] = item.industry
        for code, rec in recent_zt_5d.items():
            if rec.get("industry") and code not in industry_map:
                industry_map[code] = rec["industry"]
        for code, quote in quotes.items():
            if not quote.industry and code in industry_map:
                quote.industry = industry_map[code]

        formatted_date = (
            f"{resolved_date[0:4]}-{resolved_date[4:6]}-{resolved_date[6:8]}"
            if len(resolved_date) == 8
            else resolved_date
        )

        return MarketSnapshot(
            trade_date=formatted_date,
            captured_at=now_cn,
            session=session,
            data_source=self.source_name,
            indices=indices,
            zt_pool=zt_pool,
            zb_pool=zb_pool,
            dt_pool=dt_pool,
            qs_pool=qs_pool,
            yzt_pool=yzt_pool,
            popularity_rank=popularity_rank,
            concept_boards=concept_boards,
            quotes=quotes,
            recent_zt_5d=recent_zt_5d,
            warnings=warnings,
        )

    # ------------------------------------------------------------------
    # Dragon-Tiger List (东方财富龙虎榜 + 买五/卖五席位排雷)
    # ------------------------------------------------------------------
    @staticmethod
    def _is_lasa_seat(name: str) -> bool:
        return "拉萨" in name and ("东方财富" in name or "东财" in name)

    @staticmethod
    def _is_inst_seat(name: str) -> bool:
        return "机构专用" in name or "深股通专用" in name or "沪股通专用" in name

    @staticmethod
    def _is_quant_seat(name: str) -> bool:
        quant_hints = (
            "华鑫证券有限责任公司上海",
            "华鑫证券股份有限公司上海",
            "中国国际金融股份有限公司上海",
            "瑞银证券",
            "摩根大通",
            "高盛",
            "开源证券股份有限公司西安西大街",
            "量化",
        )
        return any(h in name for h in quant_hints)

    @staticmethod
    def _shorten_seat_name(name: str) -> str:
        s = (name or "").replace("股份有限公司", "").replace("有限责任公司", "").replace("证券营业部", "")
        if "东方财富证券拉萨" in s:
            return "东财拉萨" + s.split("拉萨", 1)[-1][:5]
        return s[:16]

    def _fetch_lhb_seats_for_stock(
        self, code: str, lhb_date: str, summary_row: dict[str, Any]
    ) -> DragonTigerInfo:
        if self.db is not None:
            cached = self.db.get_cached_lhb(code, lhb_date, ttl_hours=18)
            if cached:
                try:
                    return DragonTigerInfo.model_validate(cached)
                except Exception:
                    pass

        buy_rows: list[dict[str, Any]] = []
        sell_rows: list[dict[str, Any]] = []
        for report_name, target in (
            ("RPT_BILLBOARD_DAILYDETAILSBUY", buy_rows),
            ("RPT_BILLBOARD_DAILYDETAILSSELL", sell_rows),
        ):
            try:
                r = self._get(
                    "https://datacenter-web.eastmoney.com/api/data/v1/get",
                    params={
                        "reportName": report_name,
                        "columns": "OPERATEDEPT_NAME,BUY,SELL,NET",
                        "filter": f'(SECURITY_CODE="{code}")(TRADE_DATE=\'{lhb_date}\')',
                        "pageSize": "6",
                        "pageNumber": "1",
                    },
                    retries=1,
                )
                data = ((r.json().get("result") or {}).get("data") or [])
                if isinstance(data, list):
                    target.extend(data[:5])
            except Exception:
                continue

        net_buy_yi = round(_to_float(summary_row.get("BILLBOARD_NET_AMT")) / 1e8, 2)
        buy_total_yi = round(_to_float(summary_row.get("BILLBOARD_BUY_AMT")) / 1e8, 2)
        sell_total_yi = round(_to_float(summary_row.get("BILLBOARD_SELL_AMT")) / 1e8, 2)
        explanation = str(summary_row.get("EXPLANATION") or "")[:40]

        inst_buy_amt = 0.0
        inst_sell_amt = 0.0
        inst_buy_seats = 0
        inst_sell_seats = 0
        lasa_buy_seats = 0
        quant_buy_seats = 0
        top_buy_seats: list[str] = []
        top_sell_seats: list[str] = []

        for row in buy_rows:
            sn = str(row.get("OPERATEDEPT_NAME") or "")
            b_amt = _to_float(row.get("BUY")) / 1e8
            if not sn:
                continue
            top_buy_seats.append(f"{self._shorten_seat_name(sn)}({b_amt:.2f}亿)")
            if self._is_lasa_seat(sn):
                lasa_buy_seats += 1
            if self._is_inst_seat(sn):
                inst_buy_seats += 1
                inst_buy_amt += b_amt
            if self._is_quant_seat(sn):
                quant_buy_seats += 1

        for row in sell_rows:
            sn = str(row.get("OPERATEDEPT_NAME") or "")
            s_amt = _to_float(row.get("SELL")) / 1e8
            if not sn:
                continue
            top_sell_seats.append(f"{self._shorten_seat_name(sn)}(-{s_amt:.2f}亿)")
            if self._is_inst_seat(sn):
                inst_sell_seats += 1
                inst_sell_amt += s_amt

        inst_net_yi = round(inst_buy_amt - inst_sell_amt, 2)

        # Seat structure verdict
        if lasa_buy_seats >= 2 or (lasa_buy_seats >= 1 and net_buy_yi <= -0.35 and inst_buy_seats == 0):
            verdict = "🔴 拉萨散户接盘警示"
            summary = f"龙虎榜({lhb_date})买五含 {lasa_buy_seats} 席拉萨散户天团，净买 {net_buy_yi:+.2f} 亿，筹码高度散户化易核按钮"
        elif inst_net_yi <= -0.50 and (inst_sell_seats >= 2 or net_buy_yi < 0):
            verdict = "🔴 机构大举净卖出"
            summary = f"龙虎榜({lhb_date})机构净卖出 {inst_net_yi:+.2f} 亿（卖榜 {inst_sell_seats} 席机构），谨防机构逢高派发"
        elif (inst_net_yi >= 0.35 and lasa_buy_seats == 0) or (net_buy_yi >= 0.55 and lasa_buy_seats == 0 and quant_buy_seats <= 1):
            verdict = "🟢 机构/游资锁仓共振"
            inst_part = f"机构净买 {inst_net_yi:+.2f} 亿、" if inst_buy_seats > 0 else ""
            summary = f"龙虎榜({lhb_date}){inst_part}总净买 {net_buy_yi:+.2f} 亿且买榜零拉萨散户，主买席位格局优良"
        elif quant_buy_seats >= 2 and inst_buy_seats == 0:
            verdict = "⚠️ 量化做T偏多"
            summary = f"龙虎榜({lhb_date})买榜现 {quant_buy_seats} 席量化通道（净买 {net_buy_yi:+.2f} 亿），次日冲高易兑现波动加大"
        else:
            verdict = "🟡 正常游资博弈"
            summary = f"龙虎榜({lhb_date})总净买 {net_buy_yi:+.2f} 亿（买 {buy_total_yi:.2f} / 卖 {sell_total_yi:.2f} 亿），席位正常换手"

        info = DragonTigerInfo(
            trade_date=lhb_date,
            explanation=explanation,
            net_buy_yi=net_buy_yi,
            buy_total_yi=buy_total_yi,
            sell_total_yi=sell_total_yi,
            inst_net_yi=inst_net_yi,
            inst_buy_seats=inst_buy_seats,
            inst_sell_seats=inst_sell_seats,
            lasa_buy_seats=lasa_buy_seats,
            quant_buy_seats=quant_buy_seats,
            top_buy_seats=top_buy_seats[:4],
            top_sell_seats=top_sell_seats[:3],
            seat_verdict=verdict,
            seat_summary=summary,
        )
        if self.db is not None:
            try:
                self.db.save_cached_lhb(code, lhb_date, info.model_dump())
            except Exception:
                pass
        return info

    def fetch_dragon_tiger_list(self, codes: list[str], trade_date: str = "") -> dict[str, DragonTigerInfo]:
        """Fetch recent 3-day Dragon-Tiger List (龙虎榜) seat structure for matched candidates."""
        target_set = {_normalize_code(c) for c in codes if len(_normalize_code(c)) == 6}
        if not target_set:
            return {}
        try:
            r = self._get(
                "https://datacenter-web.eastmoney.com/api/data/v1/get",
                params={
                    "sortColumns": "TRADE_DATE,SECURITY_CODE",
                    "sortTypes": "-1,1",
                    "pageSize": "220",
                    "pageNumber": "1",
                    "reportName": "RPT_DAILYBILLBOARD_DETAILSNEW",
                    "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,BILLBOARD_NET_AMT,BILLBOARD_BUY_AMT,BILLBOARD_SELL_AMT,EXPLANATION",
                },
                retries=1,
            )
            rows = ((r.json().get("result") or {}).get("data") or [])
        except Exception:
            return {}

        if not isinstance(rows, list) or not rows:
            return {}

        # Keep latest LHB entry within the most recent 3 distinct LHB trade dates for each target code
        recent_dates: list[str] = []
        matched_rows: dict[str, tuple[str, dict[str, Any]]] = {}
        for row in rows:
            td = str(row.get("TRADE_DATE") or "")[:10]
            if not td:
                continue
            if td not in recent_dates:
                if len(recent_dates) >= 3:
                    break
                recent_dates.append(td)
            code = _normalize_code(str(row.get("SECURITY_CODE") or ""))
            if code in target_set and code not in matched_rows:
                matched_rows[code] = (td, row)

        if not matched_rows:
            return {}

        out: dict[str, DragonTigerInfo] = {}
        workers = min(8, len(matched_rows))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {
                ex.submit(self._fetch_lhb_seats_for_stock, code, td, row): code
                for code, (td, row) in matched_rows.items()
            }
            for fut in as_completed(futs):
                code = futs[fut]
                try:
                    out[code] = fut.result()
                except Exception:
                    continue
        return out
