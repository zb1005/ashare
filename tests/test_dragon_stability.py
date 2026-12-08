from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from ashare_hunter.config import load_config
from ashare_hunter.data.live_provider import LiveMarketDataProvider, SINA_TECH_CAPACITY_NODES
from ashare_hunter.data.mock_provider import MockMarketDataProvider
from ashare_hunter.engine.leader_scorer import score_candidate
from ashare_hunter.engine.scanner import TechLeaderScanner, assign_theme_echelon
from ashare_hunter.engine.theme_radar import ThemeMatchResult
from ashare_hunter.models import (
    BoardType,
    LimitPoolItem,
    PopularityItem,
    ScoreBreakdown,
    SessionType,
    StockQuote,
    TechnicalMetrics,
    ThemeHeat,
)
from ashare_hunter.storage.cache_db import HunterDatabase


def _make_theme_match(theme_id: str = "huawei_ascend", theme_name: str = "华为昇腾与鸿蒙") -> ThemeMatchResult:
    return ThemeMatchResult(
        is_tech=True,
        primary_theme_id=theme_id,
        primary_theme_name=theme_name,
        matched_theme_ids=[theme_id],
        matched_theme_names=[theme_name],
        matched_concepts=["华为昇腾", "国产算力", "鸿蒙概念"],
        core_logic="华为昇腾算力核心龙头",
    )


def _make_theme_heat(theme_id: str = "huawei_ascend", theme_name: str = "华为昇腾与鸿蒙") -> dict[str, ThemeHeat]:
    return {
        theme_id: ThemeHeat(
            theme_id=theme_id,
            theme_name=theme_name,
            heat_score=86.0,
            zt_count=9,
            max_lbc=5,
            avg_pct_chg=4.8,
            total_amount_yi=320.0,
            is_mainline=True,
        )
    }


def test_intraday_wiggle_stability_and_dragon_dominance():
    """±2% intraday noise & retail rank jumps must NOT destabilize dragon_status_score or flip a resting 4-board dragon below a random 1-day spike."""
    cfg = load_config()
    tm = _make_theme_match()
    th = _make_theme_heat()

    # Multi-day 4-board dragon taking a healthy intraday breather (+1.5% vs +3.5% wiggle)
    q_up = StockQuote(
        code="000158",
        name="常山北明",
        board=BoardType.MAIN,
        price=31.05,
        prev_close=30.00,
        open_price=30.30,
        high=31.50,
        low=29.95,
        pct_chg=3.50,
        amount_yi=46.0,
        turnover_pct=11.2,
        volume_ratio=1.35,
        float_mv_yi=420.0,
    )
    q_wiggle = q_up.model_copy(update={"price": 30.45, "pct_chg": 1.50, "amount_yi": 41.0})

    tech_up = TechnicalMetrics(
        vwap=30.65,
        vwap_diff_pct=1.30,
        above_vwap_ratio=0.78,
        pullback_from_high_pct=1.4,
        late_30m_momentum_pct=1.2,
        ma5=28.80,
        ma10=26.20,
        ma20=23.50,
        above_ma5=True,
        above_ma10=True,
        above_ma20=True,
        ma_bullish=True,
        ret_5d_pct=28.5,
        ret_20d_pct=58.0,
        zt_count_20d=5,
        is_20d_high=True,
        relative_strength_pct=2.4,
    )
    tech_wiggle = tech_up.model_copy(
        update={
            "vwap_diff_pct": -0.65,
            "above_vwap_ratio": 0.45,
            "pullback_from_high_pct": 3.3,
            "late_30m_momentum_pct": -0.8,
            "relative_strength_pct": 0.4,
        }
    )

    sc_up, _, _ = score_candidate(
        quote=q_up,
        session=SessionType.MIDDAY,
        config=cfg,
        tech=tech_up,
        theme_match=tm,
        theme_heat_map=th,
        pop_item=PopularityItem(code="000158", rank=3, rank_change=12),
        zt_item=None,
        zb_item=None,
        qs_item=None,
        avg_5d_amount_yi=48.0,
        max_lbc_5d=4,
        zt_days_5d=4,
        multi_day_days=3,
    )
    sc_wiggle, _, _ = score_candidate(
        quote=q_wiggle,
        session=SessionType.MIDDAY,
        config=cfg,
        tech=tech_wiggle,
        theme_match=tm,
        theme_heat_map=th,
        pop_item=PopularityItem(code="000158", rank=28, rank_change=-15),
        zt_item=None,
        zb_item=None,
        qs_item=None,
        avg_5d_amount_yi=48.0,
        max_lbc_5d=4,
        zt_days_5d=4,
        multi_day_days=3,
    )

    # Slow dragon_status_score barely moves (< 3.5 pts) across ±2% wiggle + 25-place retail rank swing!
    assert abs(sc_up.dragon_status_score - sc_wiggle.dragon_status_score) < 3.5
    assert abs(sc_up.composite_score - sc_wiggle.composite_score) < 7.0
    assert sc_wiggle.dragon_status_score >= 82.0

    # Random 1-day intraday spike (no 5d ZT history, small 4亿 5d avg capacity, weak 20d trend)
    q_spike = StockQuote(
        code="002991",
        name="跟风小票",
        board=BoardType.MAIN,
        price=15.82,
        prev_close=15.00,
        open_price=15.05,
        high=15.95,
        low=15.00,
        pct_chg=5.47,
        amount_yi=4.2,
        turnover_pct=8.5,
        volume_ratio=2.4,
        float_mv_yi=45.0,
    )
    tech_spike = TechnicalMetrics(
        vwap=15.40,
        vwap_diff_pct=2.7,
        above_vwap_ratio=0.85,
        ma5=14.90,
        ma10=14.70,
        ma20=14.60,
        above_ma5=True,
        above_ma10=True,
        above_ma20=True,
        ma_bullish=True,
        ret_5d_pct=4.5,
        ret_20d_pct=6.0,
        zt_count_20d=0,
        relative_strength_pct=4.4,
    )
    sc_spike, _, _ = score_candidate(
        quote=q_spike,
        session=SessionType.MIDDAY,
        config=cfg,
        tech=tech_spike,
        theme_match=tm,
        theme_heat_map=th,
        pop_item=PopularityItem(code="002991", rank=18, rank_change=60),
        zt_item=None,
        zb_item=None,
        qs_item=None,
        avg_5d_amount_yi=3.6,
        max_lbc_5d=0,
        zt_days_5d=0,
        multi_day_days=1,
    )

    # Resting 4-board dragon MUST decisively outrank random +5.5% 1-day follower!
    assert sc_wiggle.dragon_status_score > sc_spike.dragon_status_score + 25.0
    assert sc_wiggle.composite_score > sc_spike.composite_score + 10.0


def test_resting_5board_dragon_retains_space_crown_until_true_breakdown():
    """A 5-board dragon resting smoothly on MA5 retains '题材龙一 · 空间身位' over a random 1-board stock, and cleanly loses it on true breakdown."""
    dragon_q = StockQuote(
        code="000158", name="五板总龙", board=BoardType.MAIN, price=30.24, prev_close=30.00, pct_chg=0.80, amount_yi=45.0
    )
    dragon_tech_ok = TechnicalMetrics(ma5=29.20, ma10=27.10, above_ma5=True, above_ma10=True, vwap_diff_pct=0.2)
    one_board_q = StockQuote(
        code="002100", name="首板小弟", board=BoardType.MAIN, price=11.00, prev_close=10.00, pct_chg=10.00, amount_yi=9.0, is_limit_up=True
    )
    one_board_tech = TechnicalMetrics(ma5=10.10, ma10=9.90, above_ma5=True, above_ma10=True, vwap_diff_pct=3.5)

    records_resting = [
        {
            "code": "000158",
            "primary_theme_id": "ai_compute",
            "quote": dragon_q,
            "zt_item": None,
            "tech": dragon_tech_ok,
            "score": ScoreBreakdown(dragon_status_score=91.0, composite_score=84.0),
            "est_amount_yi": 45.0,
            "avg_5d_amount_yi": 50.0,
            "max_lbc_5d": 5,
            "zt_days_5d": 5,
            "multi_day_days": 4,
        },
        {
            "code": "002100",
            "primary_theme_id": "ai_compute",
            "quote": one_board_q,
            "zt_item": LimitPoolItem(code="002100", name="首板小弟", pool_type="ZT", limit_up_days=1, first_seal_time="09:42:00"),
            "tech": one_board_tech,
            "score": ScoreBreakdown(dragon_status_score=58.0, composite_score=74.0),
            "est_amount_yi": 9.0,
            "avg_5d_amount_yi": 5.0,
            "max_lbc_5d": 1,
            "zt_days_5d": 1,
            "multi_day_days": 1,
        },
    ]
    echelon_resting = assign_theme_echelon(records_resting)
    assert echelon_resting["000158"] == (1, "题材龙一 · 空间身位")
    assert echelon_resting["002100"][0] == 2

    # Now simulate genuine breakdown (-8.5% crashing below MA10) -> dragon MUST lose the crown!
    dragon_q_crash = dragon_q.model_copy(update={"price": 27.45, "pct_chg": -8.50})
    dragon_tech_broken = TechnicalMetrics(ma5=29.20, ma10=28.80, above_ma5=False, above_ma10=False, vwap_diff_pct=-3.5)
    records_broken = [
        {**records_resting[0], "quote": dragon_q_crash, "tech": dragon_tech_broken},
        records_resting[1],
    ]
    echelon_broken = assign_theme_echelon(records_broken)
    assert echelon_broken["002100"] == (1, "题材龙一 · 空间身位")
    assert not echelon_broken["000158"][1].startswith("题材龙一")


def test_capacity_core_keeps_crown_on_healthy_washout():
    """A 55亿/day 5-day average institutional capacity core resting at -1.0% above MA10 keeps '题材龙一 · 容量中军'."""
    big_core = {
        "code": "300308",
        "primary_theme_id": "ai_compute",
        "quote": StockQuote(code="300308", name="中际旭创", board=BoardType.CHINEXT, price=160.0, prev_close=161.6, pct_chg=-0.99, amount_yi=52.0),
        "zt_item": None,
        "tech": TechnicalMetrics(ma5=158.0, ma10=154.0, above_ma5=True, above_ma10=True),
        "score": ScoreBreakdown(dragon_status_score=82.0, composite_score=78.0),
        "est_amount_yi": 52.0,
        "avg_5d_amount_yi": 58.0,
        "max_lbc_5d": 0,
        "zt_days_5d": 0,
        "multi_day_days": 3,
    }
    small_tick = {
        "code": "002500",
        "primary_theme_id": "ai_compute",
        "quote": StockQuote(code="002500", name="小盘脉冲", board=BoardType.MAIN, price=10.22, prev_close=10.00, pct_chg=2.20, amount_yi=8.0),
        "zt_item": None,
        "tech": TechnicalMetrics(ma5=10.05, ma10=9.95, above_ma5=True, above_ma10=True),
        "score": ScoreBreakdown(dragon_status_score=52.0, composite_score=64.0),
        "est_amount_yi": 8.0,
        "avg_5d_amount_yi": 7.5,
        "max_lbc_5d": 0,
        "zt_days_5d": 0,
        "multi_day_days": 1,
    }
    echelon = assign_theme_echelon([big_core, small_tick])
    assert echelon["300308"] == (1, "题材龙一 · 容量中军")
    assert echelon["002500"][0] >= 2


def test_sqlite_historical_zt_cache_and_cross_day_scanner_memory(tmp_path: Path):
    """Verify historical_zt_pools SQLite caching and multi-day cross-day scanner memory ('跨2日主线核心')."""
    db = HunterDatabase(tmp_path / "dragon_stability.db")

    # 1. SQLite historical_zt_pools round-trip
    assert db.get_cached_zt_pool("20261204") is None
    sample_pool = [
        {"code": "000158", "name": "常山北明", "lbc": 5, "amount_yi": 68.5, "industry": "软件开发"},
        {"code": "002261", "name": "拓维信息", "lbc": 4, "amount_yi": 52.1, "industry": "IT服务"},
    ]
    db.save_cached_zt_pool("20261204", sample_pool)
    loaded = db.get_cached_zt_pool("20261204")
    assert loaded is not None and len(loaded) == 2
    assert loaded[0]["code"] == "000158" and loaded[0]["lbc"] == 5

    # 2. Cross-day scanner memory across 2 distinct trading dates
    cfg = load_config()
    provider = MockMarketDataProvider()
    scanner = TechLeaderScanner(cfg, provider, db=db)

    rep_day1 = scanner.run_scan(SessionType.CLOSE, trade_date="2026-12-07", save_to_db=True)
    assert "rolling_5d_zt_pool_size" in rep_day1.stats
    assert all(p.score.dragon_status_score > 0 for p in rep_day1.buyable_picks)

    rep_day2 = scanner.run_scan(SessionType.MIDDAY, trade_date="2026-12-08", save_to_db=True)
    assert any(p.multi_day_days >= 2 and "跨2日主线核心" in p.continuity_tag for p in rep_day2.buyable_picks)

    # Re-scan on day 2 should show BOTH cross-day AND same-day retention
    rep_day2_b = scanner.run_scan(SessionType.CLOSE, trade_date="2026-12-08", save_to_db=True)
    assert any(
        p.multi_day_days >= 2 and p.continuity_count >= 2 and "跨2日主线核心" in p.continuity_tag and "核心留存" in p.continuity_tag
        for p in rep_day2_b.buyable_picks
    )


def test_live_provider_shenwan_nodes_and_5d_zt_warm_cache(tmp_path: Path):
    """Verify Shenwan Tier-2 Tech capacity nodes are wired and warm SQLite cache makes 0 HTTP calls for past ZT pools."""
    node_names = {n for n, _ in SINA_TECH_CAPACITY_NODES}
    for required in ("cyb", "kcb", "sw2_270100", "sw2_270200", "sw2_270500", "sw2_710100", "sw2_710200", "sw2_710400", "gn_zjqrgn"):
        assert required in node_names

    cfg = load_config()
    db = HunterDatabase(tmp_path / "zt_cache.db")
    lp = LiveMarketDataProvider(cfg, db=db)

    fake_by_date = {
        "20261204": [LimitPoolItem(code="000158", name="常山北明", pool_type="ZT", limit_up_days=5, industry="软件开发")],
        "20261203": [LimitPoolItem(code="000158", name="常山北明", pool_type="ZT", limit_up_days=4, industry="软件开发")],
        "20261202": [LimitPoolItem(code="002261", name="拓维信息", pool_type="ZT", limit_up_days=3, industry="IT服务")],
        "20261201": [LimitPoolItem(code="002261", name="拓维信息", pool_type="ZT", limit_up_days=2, industry="IT服务")],
    }
    mock_fetch = MagicMock(side_effect=lambda ep, pt, d, sort, ps: fake_by_date.get(d, []))
    lp._fetch_em_pool = mock_fetch  # type: ignore[method-assign]

    today_zt = [LimitPoolItem(code="300339", name="润和软件", pool_type="ZT", limit_up_days=2, industry="软件开发")]

    # Cold run: fetches the 4 past weekdays & caches them in SQLite
    prof1 = lp._fetch_recent_5d_zt_history("20261207", today_zt, lookback_trade_days=4)
    assert mock_fetch.call_count >= 4
    assert prof1["000158"]["max_lbc_5d"] == 5 and prof1["000158"]["zt_days_5d"] == 2
    assert prof1["002261"]["max_lbc_5d"] == 3 and prof1["002261"]["zt_days_5d"] == 2
    assert prof1["300339"]["max_lbc_5d"] == 2 and prof1["300339"]["zt_days_5d"] == 1

    # Warm run on same date: MUST hit SQLite cache with ZERO HTTP fetches!
    mock_fetch.reset_mock()
    prof2 = lp._fetch_recent_5d_zt_history("20261207", today_zt, lookback_trade_days=4)
    assert mock_fetch.call_count == 0
    assert prof2 == prof1
