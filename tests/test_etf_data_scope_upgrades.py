from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

from ashare_hunter.etf.models import EtfQuote, load_etf_config
from ashare_hunter.etf.provider import LiveEtfDataProvider
from ashare_hunter.etf.swing_engine import (
    _estimate_intraday_vol_scale,
    compute_etf_swing_metrics,
    discover_dynamic_hot_etfs,
    resolve_largest_etf_per_sector,
)
from ashare_hunter.models import DailyBar, MinuteBar
from ashare_hunter.storage.cache_db import HunterDatabase


def test_etf_qfq_kline_primary_and_szse_implied_share_flow_day1(tmp_path: Path) -> None:
    """Tencent QFQ kline feeds clean forward-adjusted prices AND Day-1 5-day share flows for SZSE 159xxx ETFs."""
    db = HunterDatabase(tmp_path / "etf_sz_flow.db")
    lp = LiveEtfDataProvider(db=db)

    # Simulate Tencent newfqkline response for SZSE 159915 with shares growing 577 -> 600 亿份 over 5 trading days
    fake_payload = {
        "data": {
            "sz159915": {
                "qfqday": [
                    ["2026-12-01", "2.300", "2.310", "2.330", "2.290", "51562681", {}, "8.93", "1190000"],
                    ["2026-12-02", "2.310", "2.320", "2.340", "2.300", "62348747", {}, "10.76", "1440000"],
                    ["2026-12-03", "2.320", "2.340", "2.350", "2.310", "41102295", {}, "7.01", "960000"],
                    ["2026-12-04", "2.340", "2.360", "2.380", "2.330", "78085896", {}, "13.51", "1840000"],
                    ["2026-12-07", "2.350", "2.320", "2.370", "2.310", "66536603", {}, "11.38", "1550000"],
                    ["2026-12-08", "2.310", "2.350", "2.377", "2.283", "43082606", {}, "7.18", "1004487"],
                ]
            }
        }
    }
    mock_resp = MagicMock()
    mock_resp.json.return_value = fake_payload
    lp._get = MagicMock(return_value=mock_resp)  # type: ignore[method-assign]

    bars = lp._fetch_single_daily("159915", count=60)
    assert len(bars) == 6
    assert bars[-1].close == 2.350 and bars[-1].volume_hands == 43082606.0

    q_sz = EtfQuote(code="159915", name="创业板ETF易方达", price=2.350, prev_close=2.320, pct_chg=1.29, shares_yi=600.0, scale_yi=1410.0)
    trade_dates = [b.date for b in bars]
    flows = lp.fetch_share_flows(["159915"], {"159915": q_sz}, trade_dates)
    flow_yi, chg_pct, label = flows["159915"]
    assert flow_yi > 45.0  # ~+53.1亿 net creation!
    assert chg_pct > 3.5
    assert label == "机构大举申购"

    # Also test share-split outlier protection (>45% single-day jump must NOT emit fake +100% inflow)
    lp._implied_shares["515880"] = {
        "2026-12-01": 100.0,
        "2026-12-02": 101.0,
        "2026-12-03": 202.0,  # 1:2 share split!
        "2026-12-04": 203.0,
    }
    q_split = EtfQuote(code="515880", name="通信ETF", price=0.412, shares_yi=204.0, scale_yi=84.0)
    # Bypass SSE HTTP for this unit check
    lp._fetch_sse_shares_for_date = MagicMock(return_value=[])  # type: ignore[method-assign]
    sp_flows = lp.fetch_share_flows(["515880"], {"515880": q_split}, ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07"])
    _, sp_chg_pct, _ = sp_flows["515880"]
    assert abs(sp_chg_pct) < 5.0  # Split jump stripped cleanly!


def test_intraday_etf_volume_projection_fixes_midday_distortion() -> None:
    """Morning/midday ETF scans must project partial volume to full-day equivalent rather than falsely reporting '健康缩量'."""
    q_1030 = EtfQuote(
        code="588170",
        name="科创半导体ETF",
        price=1.050,
        prev_close=1.015,
        pct_chg=3.45,
        volume_hands=700_000.0,  # Already 70% of full-day avg by 10:30 AM -> huge surge!
        amount_yi=7.35,
        scale_yi=620.0,
        timestamp="20261208103000",
    )
    mb_1030 = [
        MinuteBar(time="0935", price=1.020, cum_volume_hands=200_000.0, cum_amount=2.04e8),
        MinuteBar(time="1030", price=1.050, cum_volume_hands=700_000.0, cum_amount=7.25e8),
    ]
    scale_1030 = _estimate_intraday_vol_scale(q_1030, mb_1030)
    assert 2.2 <= scale_1030 <= 3.2  # ~10:30 AM is ~34% of full-day volume -> ~2.9x projection

    # After close (15:00) or empty timestamp must stay exact 1.0x
    assert _estimate_intraday_vol_scale(q_1030.model_copy(update={"timestamp": "20261208150000"}), []) == 1.0
    assert _estimate_intraday_vol_scale(q_1030.model_copy(update={"timestamp": ""}), []) == 1.0

    # Build 30 historical full-day bars with 1,000,000 hands average volume
    start = datetime(2026, 10, 1)
    bars = [
        DailyBar(
            date=(start + timedelta(days=i)).strftime("%Y-%m-%d"),
            open=1.00,
            close=1.01,
            high=1.02,
            low=0.99,
            volume_hands=1_000_000.0,
        )
        for i in range(30)
    ]
    m_mid = compute_etf_swing_metrics(q_1030, bars, mb_1030)
    assert m_mid.vol_ratio_5d >= 1.8
    assert m_mid.volume_grade in ("健康放量", "温和放量", "放量滞涨")
    assert m_mid.volume_grade != "健康缩量"


def test_expanded_44_sectors_and_dynamic_dark_horse_radar() -> None:
    """Verify 44 orthogonal sectors (incl. Satellite, Gold Stocks, HK Pharma, Coal, Rare Earth) + Dynamic Dark-Horse Radar."""
    cfg = load_etf_config()
    assert cfg.etf.sina_pages_to_scan >= 18
    assert len(cfg.sectors) >= 42
    sec_ids = {s.id for s in cfg.sectors}
    for must_have in ("satellite", "gold_stocks", "hk_pharma", "hk_broker", "hk_dividend", "kc100", "zz2000", "coal", "rare_earth", "chemical", "sp500", "innovative_drug"):
        assert must_have in sec_ids

    quotes = {
        # Covered core sectors
        "159206": EtfQuote(code="159206", name="卫星ETF永赢", price=1.12, pct_chg=6.49, scale_yi=99.5, amount_yi=5.72),
        "517520": EtfQuote(code="517520", name="黄金股ETF永赢", price=1.66, pct_chg=5.33, scale_yi=113.2, amount_yi=6.21),
        "515220": EtfQuote(code="515220", name="煤炭ETF国泰", price=1.15, pct_chg=1.50, scale_yi=32.0, amount_yi=1.80),
        "512400": EtfQuote(code="512400", name="有色金属ETF南方", price=1.34, pct_chg=2.10, scale_yi=149.7, amount_yi=5.59),
        # Uncovered emerging thematic ETFs (two peers of 工业母机ETF + 1 bond ETF that must be ignored)
        "159667": EtfQuote(code="159667", name="工业母机ETF国泰", price=1.18, pct_chg=4.43, scale_yi=25.4, amount_yi=2.30),
        "159668": EtfQuote(code="159668", name="工业母机ETF华夏", price=1.16, pct_chg=4.30, scale_yi=14.1, amount_yi=1.20),
        "511090": EtfQuote(code="511090", name="30年国债ETF", price=118.0, pct_chg=0.20, scale_yi=180.0, amount_yi=50.0),
    }
    core = resolve_largest_etf_per_sector(quotes, cfg)
    core_map = {sec.id: q.code for sec, q, _, _ in core}
    assert core_map["satellite"] == "159206"
    assert core_map["gold_stocks"] == "517520"
    assert core_map["coal"] == "515220"  # No longer swallowed by metals!
    assert core_map["metals_coal"] == "512400"

    dyn = discover_dynamic_hot_etfs(quotes, cfg, set(core_map.values()))
    dyn_codes = [q.code for _, q, _, _ in dyn]
    assert "159667" in dyn_codes        # #1 scale Industrial Machine Tool ETF auto-discovered!
    assert "159668" not in dyn_codes    # Runner-up peer deduplicated!
    assert "511090" not in dyn_codes    # Bond ETF strictly excluded!
    assert dyn[0][0].category == "市场黑马发现"
    assert dyn[0][3] == 2               # peer_count = 2 peers compared!
