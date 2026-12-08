from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ashare_hunter.config import load_config
from ashare_hunter.engine.tradeability import assess_tradeability
from ashare_hunter.models import (
    BoardType,
    DailyBar,
    LimitPoolItem,
    MarketSentiment,
    RegulatoryNotice,
    StockQuote,
    TechnicalMetrics,
    ThemeHeat,
    VolumeProfile,
)
from ashare_hunter.national_team.analyzer import NationalTeamAnalyzer
from ashare_hunter.national_team.models import load_national_team_config
from ashare_hunter.national_team.provider import MockNationalTeamProvider
from ashare_hunter.storage.cache_db import HunterDatabase
from ashare_hunter.web.app import create_app


def test_etf_custom_watchlist_persistence_and_api(tmp_path: Path) -> None:
    cfg = load_config(
        overrides={
            "app": {
                "db_path": str(tmp_path / "etf_wl.db"),
                "reports_dir": str(tmp_path / "reports"),
            }
        }
    )
    app = create_app(cfg)
    client = TestClient(app)

    # Empty initially
    r0 = client.get("/api/etf/watchlist")
    assert r0.status_code == 200
    assert r0.json()["codes"] == []

    # Add a non-#1 ETF (512480 半导体ETF) + a brand-new arbitrary custom code (513100)
    r1 = client.post("/api/etf/watchlist", json={"code": "sh512480", "custom_label": "自选芯片", "source": "mock"})
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["item"]["code"] == "512480"
    assert b1["candidate"]["is_watchlist"] is True
    assert b1["candidate"]["plan"]["buy_zone_low"] > 0

    r2 = client.post("/api/etf/watchlist", json={"code": "513100", "custom_label": "纳指自选", "source": "mock"})
    assert r2.status_code == 200
    assert set(r2.json()["codes"]) == {"512480", "513100"}

    # Invalid code rejected cleanly
    bad = client.post("/api/etf/watchlist", json={"code": "123", "source": "mock"})
    assert bad.status_code == 400

    # Refresh watchlist only
    ref = client.post("/api/etf/watchlist/refresh", json={"source": "mock"})
    assert ref.status_code == 200
    assert len(ref.json()["candidates"]) == 2

    # Full ETF scan includes watchlist_etfs and marks starred sector ETFs
    scan = client.post("/api/etf/scan", json={"source": "mock", "export_files": False})
    assert scan.status_code == 200
    wl_etfs = scan.json()["report"]["watchlist_etfs"]
    assert {x["code"] for x in wl_etfs} >= {"512480", "513100"}

    # Remove one watchlist item
    rem = client.delete("/api/etf/watchlist/512480")
    assert rem.status_code == 200
    assert rem.json()["removed"] is True
    assert rem.json()["codes"] == ["513100"]


def test_national_team_analyzer_and_endpoints_e2e(tmp_path: Path) -> None:
    cfg = load_config(
        overrides={
            "app": {
                "db_path": str(tmp_path / "nt.db"),
                "reports_dir": str(tmp_path / "reports"),
            }
        }
    )
    nt_cfg = load_national_team_config()
    db = HunterDatabase(tmp_path / "nt.db")

    analyzer = NationalTeamAnalyzer(nt_cfg, MockNationalTeamProvider(), db=db)
    report = analyzer.run_scan(save_to_db=True)

    assert len(report.etfs) == 12
    assert report.stance_label == "强力护盘增持"
    assert report.total_flow_5d_yi > 50.0
    assert len(report.camps) == 2
    assert len(report.daily_aggregate_series) >= 8
    assert any(e.intraday_signal == "疑似尾盘护盘" for e in report.etfs)

    # Estimated National Team position ratio trend checks
    assert 0.0 < report.est_position_ratio_pct <= 100.0
    assert 0.0 < report.large_cap_position_pct <= 100.0
    assert 0.0 < report.small_growth_position_pct <= 100.0
    assert round(report.est_position_ratio_pct + report.remaining_ammo_pct, 1) == 100.0
    assert report.est_peak_capacity_yi > 0
    assert len(report.daily_position_series) >= 8
    assert len(report.quarterly_position_series) >= 6
    assert all(e.peak_shares_yi >= e.latest_shares_yi and 0.0 < e.est_position_pct <= 100.0 for e in report.etfs)

    # Test REST API + exports
    app = create_app(cfg)
    client = TestClient(app)

    scan_resp = client.post("/api/national-team/scan", json={"source": "mock", "export_files": True})
    assert scan_resp.status_code == 200
    body = scan_resp.json()["report"]
    rid = body["report_id"]
    assert body["est_position_ratio_pct"] > 0
    assert len(body["quarterly_position_series"]) >= 6

    assert client.get("/api/national-team/reports").status_code == 200
    assert client.get("/api/national-team/reports/latest").json()["report"]["report_id"] == rid
    md = client.get(f"/api/national-team/reports/{rid}/markdown")
    assert md.status_code == 200 and "国家队" in md.text and "预估仓位" in md.text
    ht = client.get(f"/api/national-team/reports/{rid}/html")
    assert ht.status_code == 200 and "<html" in ht.text.lower() and "预估总仓位" in ht.text


def test_tradeability_regulatory_redline_and_height_ceiling_vetoes() -> None:
    # 1. Construct a stock that surged +95% in 10 days -> MUST trigger 红线警戒 + 建议放弃
    hot_bars = [
        DailyBar(date=f"2026-11-{10 + i:02d}", open=10.0 * (1.07 ** i), close=10.0 * (1.07 ** i), high=10.2 * (1.07 ** i), low=9.8 * (1.07 ** i), volume_hands=500000)
        for i in range(11)
    ]
    hot_price = round(hot_bars[-1].close, 2)
    q_hot = StockQuote(code="000999", name="红线高标", board=BoardType.MAIN, price=hot_price, prev_close=hot_bars[-2].close, pct_chg=10.0, amount_yi=25.0, turnover_pct=22.0)
    sent_strict = MarketSentiment(
        score=42.0,
        stage="分歧期",
        position_advice="3-5成仓",
        summary="",
        zt_count=40,
        zb_count=22,
        dt_count=16,
        broken_rate_pct=35.5,
        max_lbc=3,
        yzt_avg_premium_pct=-0.5,
        yzt_win_rate_pct=42.0,
        promotion_rate_pct=10.0,
        height_regime="强压制(3板天花板)",
        regulation_env="高压压制",
        liquidity_regime="缩量轮动",
    )
    tr_hot = assess_tradeability(
        quote=q_hot,
        daily_bars=hot_bars,
        sentiment=sent_strict,
        theme_heat=ThemeHeat(theme_id="ai", theme_name="AI人工智能", is_mainline=True, zt_count=5, strong_count=12),
        tech=TechnicalMetrics(above_vwap_ratio=0.75, pullback_from_high_pct=1.0, bias_ma5_pct=14.5),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=65.0),
        buy_strategy="次日换手接力",
        buyable=True,
        zt_item=LimitPoolItem(code="000999", name="红线高标", pool_type="ZT", limit_up_days=3),
        zb_item=None,
    )
    assert tr_hot.regulation_risk == "红线警戒"
    assert tr_hot.dev_10d_pct >= 85.0
    assert tr_hot.verdict == "建议放弃"
    assert len(tr_hot.checks) == 7

    # 2. Construct a healthy 2nd-board mainline leader when max_lbc=6, loose regulation, healthy volume -> 优选可做
    healthy_bars = [
        DailyBar(date=f"2026-11-{10 + i:02d}", open=10.0 + i * 0.25, close=10.0 + i * 0.25, high=10.3 + i * 0.25, low=9.8 + i * 0.25, volume_hands=400000)
        for i in range(11)
    ]
    q_good = StockQuote(code="603019", name="主线换手龙", board=BoardType.MAIN, price=12.50, prev_close=11.36, pct_chg=10.04, amount_yi=35.0, turnover_pct=14.5)
    sent_bull = MarketSentiment(
        score=72.0,
        stage="发酵期",
        position_advice="5-8成仓",
        summary="",
        zt_count=92,
        zb_count=18,
        dt_count=4,
        broken_rate_pct=16.4,
        max_lbc=6,
        yzt_avg_premium_pct=3.2,
        yzt_win_rate_pct=74.0,
        promotion_rate_pct=28.0,
        height_regime="空间打开(6板)",
        regulation_env="宽松活跃",
        liquidity_regime="充裕增量",
    )
    tr_good = assess_tradeability(
        quote=q_good,
        daily_bars=healthy_bars,
        sentiment=sent_bull,
        theme_heat=ThemeHeat(theme_id="ai", theme_name="AI人工智能", is_mainline=True, zt_count=9, strong_count=20),
        tech=TechnicalMetrics(above_vwap_ratio=0.82, pullback_from_high_pct=0.4, bias_ma5_pct=6.5),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=72.0),
        buy_strategy="次日换手接力",
        buyable=True,
        zt_item=LimitPoolItem(code="603019", name="主线换手龙", pool_type="ZT", limit_up_days=2),
        zb_item=None,
        national_team_stance="强力护盘增持",
    )
    assert tr_good.regulation_risk == "监管安全"
    assert tr_good.verdict == "优选可做"
    assert tr_good.win_rate_score >= 78.0


def test_tradeability_exact_index_deviation_and_official_notices() -> None:
    # Stock gained +92% over 10 days (10.0 -> 19.2), while benchmark index sz399001 gained +15% (100 -> 115)
    # Exact index-adjusted deviation = +92% - +15% = +77% -> should be "异动临近", NOT "红线警戒"!
    dates = [f"2026-11-{10 + i:02d}" for i in range(11)]
    stock_bars = [
        DailyBar(date=d, open=10.0 + i * 0.92, close=10.0 + i * 0.92, high=10.2 + i * 0.92, low=9.8 + i * 0.92, volume_hands=300000)
        for i, d in enumerate(dates)
    ]
    idx_bars = [
        DailyBar(date=d, open=100.0 + i * 1.5, close=100.0 + i * 1.5, high=101.0 + i * 1.5, low=99.0 + i * 1.5, volume_hands=1000000)
        for i, d in enumerate(dates)
    ]
    q = StockQuote(code="000158", name="常山示例", board=BoardType.MAIN, price=19.20, prev_close=18.28, pct_chg=5.03, amount_yi=40.0, turnover_pct=18.0)
    sent = MarketSentiment(
        score=68.0, stage="发酵期", position_advice="5-7成仓", summary="",
        zt_count=80, zb_count=16, dt_count=4, broken_rate_pct=16.7, max_lbc=6,
        yzt_avg_premium_pct=2.5, yzt_win_rate_pct=70.0, promotion_rate_pct=25.0,
        height_regime="空间打开(6板)", regulation_env="宽松活跃", liquidity_regime="充裕增量",
    )
    tr_idx = assess_tradeability(
        quote=q,
        daily_bars=stock_bars,
        sentiment=sent,
        theme_heat=ThemeHeat(theme_id="huawei", theme_name="华为鸿蒙", is_mainline=True, zt_count=5, strong_count=10),
        tech=TechnicalMetrics(above_vwap_ratio=0.75, pullback_from_high_pct=1.2, bias_ma5_pct=7.0),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=64.0),
        buy_strategy="均线分歧低吸",
        buyable=True,
        zt_item=None,
        zb_item=None,
        index_daily_bars={"sz399001": idx_bars},
    )
    assert 74.0 <= tr_idx.dev_10d_pct <= 80.0
    assert tr_idx.regulation_risk == "异动临近"
    assert "指数精确偏离" in tr_idx.checks[0].detail

    # Official severe regulatory notice ("停牌核查" / "严重异常波动") MUST force hard veto even on a mild +25% stock!
    mild_bars = [
        DailyBar(date=d, open=10.0 + i * 0.25, close=10.0 + i * 0.25, high=10.2 + i * 0.25, low=9.8 + i * 0.25, volume_hands=300000)
        for i, d in enumerate(dates)
    ]
    q_mild = StockQuote(code="603019", name="监管核查测试", board=BoardType.MAIN, price=12.50, prev_close=12.25, pct_chg=2.04, amount_yi=20.0, turnover_pct=12.0)
    severe_notice = RegulatoryNotice(date="2026-11-20", title="关于股票交易严重异常波动暨停牌核查的公告", level="severe")
    tr_sev = assess_tradeability(
        quote=q_mild,
        daily_bars=mild_bars,
        sentiment=sent,
        theme_heat=ThemeHeat(theme_id="ai", theme_name="AI", is_mainline=True, zt_count=8, strong_count=15),
        tech=TechnicalMetrics(above_vwap_ratio=0.80, pullback_from_high_pct=0.5, bias_ma5_pct=4.0),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=68.0),
        buy_strategy="均线分歧低吸",
        buyable=True,
        zt_item=None,
        zb_item=None,
        recent_notices=[severe_notice],
    )
    assert tr_sev.regulation_risk == "红线警戒"
    assert tr_sev.verdict == "建议放弃"
    assert len(tr_sev.recent_notices) == 1
    assert "停牌核查" in tr_sev.checks[0].detail

    # Two abnormal notices upgrade an otherwise safe stock to "异动临近"
    abn_notices = [
        RegulatoryNotice(date="2026-11-20", title="股票交易异常波动公告", level="abnormal"),
        RegulatoryNotice(date="2026-11-17", title="股票交易异常波动公告", level="abnormal"),
    ]
    tr_abn = assess_tradeability(
        quote=q_mild,
        daily_bars=mild_bars,
        sentiment=sent,
        theme_heat=ThemeHeat(theme_id="ai", theme_name="AI", is_mainline=True, zt_count=8, strong_count=15),
        tech=TechnicalMetrics(above_vwap_ratio=0.80, pullback_from_high_pct=0.5, bias_ma5_pct=4.0),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=68.0),
        buy_strategy="均线分歧低吸",
        buyable=True,
        zt_item=None,
        zb_item=None,
        recent_notices=abn_notices,
    )
    assert tr_abn.regulation_risk == "异动临近"
    assert len(tr_abn.recent_notices) == 2
