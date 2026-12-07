from __future__ import annotations

from ashare_hunter.config import load_config
from ashare_hunter.data.mock_provider import MockMarketDataProvider
from ashare_hunter.engine.market_mood import evaluate_market_sentiment
from ashare_hunter.engine.scanner import TechLeaderScanner
from ashare_hunter.engine.technicals import compute_technical_metrics
from ashare_hunter.engine.theme_radar import match_stock_themes
from ashare_hunter.models import (
    BoardType,
    IndexQuote,
    LimitPoolItem,
    MarketSnapshot,
    SessionType,
    StockConcepts,
    StockQuote,
)


def test_market_sentiment_stages() -> None:
    # Cold / Ebbing market
    cold_snapshot = MarketSnapshot(
        trade_date="2026-12-07",
        captured_at="2026-12-07 15:00:00",
        session=SessionType.CLOSE,
        indices=[
            IndexQuote(code="sh000001", name="上证指数", price=3100, pct_chg=-1.9),
            IndexQuote(code="sz399006", name="创业板指", price=2000, pct_chg=-2.8),
            IndexQuote(code="sh000688", name="科创50", price=900, pct_chg=-3.1),
        ],
        zt_pool=[LimitPoolItem(code="000001", name="A", pool_type="ZT", limit_up_days=2) for _ in range(14)],
        zb_pool=[LimitPoolItem(code="000002", name="B", pool_type="ZB") for _ in range(18)],
        dt_pool=[LimitPoolItem(code="000003", name="C", pool_type="DT") for _ in range(38)],
        yzt_pool=[LimitPoolItem(code="000004", name="D", pool_type="YZT", pct_chg=-3.5) for _ in range(12)],
    )
    cold = evaluate_market_sentiment(cold_snapshot)
    assert cold.score < 35.0
    assert cold.stage in ("冰点期", "退潮期")

    # Strong bull market from mock provider
    mock = MockMarketDataProvider()
    bull = evaluate_market_sentiment(mock.fetch_market_snapshot(SessionType.CLOSE))
    assert bull.score >= 55.0
    assert bull.stage in ("发酵期", "高潮期", "高潮分歧")
    assert bull.max_lbc == 4


def test_theme_matching_precision_and_isolation() -> None:
    cfg = load_config()
    # Multi-theme Huawei + AI + Domestic substitution stock
    q_tech = StockQuote(code="300339", name="润和软件", price=60.0, pct_chg=10.5, industry="软件开发")
    c_tech = StockConcepts(
        code="300339",
        boards=["华为鸿蒙", "开源鸿蒙", "华为昇腾", "人工智能", "信创"],
        core_highlights=["开源鸿蒙核心共建，叠加昇腾算力"],
    )
    res_tech = match_stock_themes(q_tech, c_tech, cfg.themes)
    assert res_tech.is_tech is True
    assert len(res_tech.matched_theme_ids) >= 2
    assert res_tech.purity_score >= 70.0

    # Non-tech liquor stock must NOT match
    q_liquor = StockQuote(code="600519", name="贵州茅台", price=1520.0, pct_chg=0.8, industry="白酒")
    c_liquor = StockConcepts(code="600519", boards=["食品饮料", "白酒概念", "消费风格", "核心资产"])
    res_liquor = match_stock_themes(q_liquor, c_liquor, cfg.themes)
    assert res_liquor.is_tech is False

    # Non-tech industry with only 1 peripheral concept tag must NOT match
    q_chem = StockQuote(code="300741", name="华宝股份", price=20.0, pct_chg=10.0, industry="化学制品")
    c_chem = StockConcepts(code="300741", boards=["基础化工", "化学制品", "调味品概念", "AI应用"])
    res_chem = match_stock_themes(q_chem, c_chem, cfg.themes)
    assert res_chem.is_tech is False

    # Cross-industry genuine tech dragon with >= 3 core tech tags MUST match
    q_ch = StockQuote(code="600839", name="四川长虹", price=9.0, pct_chg=4.0, industry="家用电器")
    c_ch = StockConcepts(
        code="600839",
        boards=["家用电器", "DeepSeek概念", "华为概念", "信创", "芯片概念", "人工智能", "数据中心"],
    )
    res_ch = match_stock_themes(q_ch, c_ch, cfg.themes)
    assert res_ch.is_tech is True


def test_technical_vwap_and_breakout_metrics() -> None:
    mock = MockMarketDataProvider()
    snap = mock.fetch_market_snapshot(SessionType.CLOSE)
    mins = mock.fetch_minute_bars(["300339", "300888"])
    dailys = mock.fetch_daily_bars(["300339", "300888"])

    strong_tech = compute_technical_metrics(
        snap.quotes["300339"], mins["300339"], dailys["300339"], SessionType.CLOSE, tech_benchmark_pct=2.0
    )
    assert strong_tech.vwap > 0
    assert strong_tech.vwap_diff_pct > 0
    assert strong_tech.above_vwap_ratio >= 0.7
    assert strong_tech.is_ma_bullish is True
    assert strong_tech.is_new_high_20d is True

    fade_tech = compute_technical_metrics(
        snap.quotes["300888"], mins["300888"], dailys["300888"], SessionType.CLOSE, tech_benchmark_pct=2.0
    )
    assert fade_tech.pullback_from_high_pct > 10.0
    assert fade_tech.vwap_diff_pct < 0


def test_midday_and_close_buyability_and_guardrails() -> None:
    cfg = load_config()
    mock = MockMarketDataProvider()
    scanner = TechLeaderScanner(cfg, mock, db=None)

    # 1. Close scan
    close_report = scanner.run_scan(SessionType.CLOSE, save_to_db=False)
    buyable_codes = {c.code for c in close_report.buyable_picks}
    benchmark_codes = {b.code for b in close_report.benchmarks}

    # One-word limit-up 002999 must be in benchmarks, NEVER in buyable_picks
    assert "002999" in benchmark_codes
    assert "002999" not in buyable_codes
    # ST stock & non-tech & severe distribution stock must NOT be buyable
    assert "000888" not in buyable_codes
    assert "600519" not in buyable_codes
    assert "300888" not in buyable_codes
    # Core tech leaders should appear in buyable picks
    assert "300339" in buyable_codes
    assert "000158" in buyable_codes
    cs_close = next(c for c in close_report.buyable_picks if c.code == "000158")
    assert cs_close.buy_strategy == "次日换手接力"

    # 2. Midday scan
    midday_report = scanner.run_scan(SessionType.MIDDAY, save_to_db=False)
    mid_buyable_codes = {c.code for c in midday_report.buyable_picks}
    mid_bm_codes = {b.code for b in midday_report.benchmarks}
    # At midday, already-sealed 002405 & 002999 are routed to benchmarks (cannot buy right now)
    assert "002999" in mid_bm_codes
    assert "002405" in mid_bm_codes
    assert "002405" not in mid_buyable_codes
    # Non-sealed strong 000158 (+6.11%) is actionable as 午盘半路领涨
    assert "000158" in mid_buyable_codes
    cs_mid = next(c for c in midday_report.buyable_picks if c.code == "000158")
    assert cs_mid.buy_strategy == "午盘半路领涨"

    # 3. Board permissions: main-board only
    main_only = scanner.run_scan(
        SessionType.CLOSE,
        board_overrides={"allow_main_board": True, "allow_chinext": False, "allow_star_market": False, "allow_bse": False},
        save_to_db=False,
    )
    assert all(c.board == BoardType.MAIN for c in main_only.buyable_picks)
    assert len(main_only.buyable_picks) > 0


def test_volume_profile_metrics_and_action_anchors() -> None:
    cfg = load_config()
    scanner = TechLeaderScanner(cfg, MockMarketDataProvider(), db=None)

    close_report = scanner.run_scan(SessionType.CLOSE, save_to_db=False)
    cs = next(c for c in close_report.buyable_picks if c.code == "000158")
    vp = cs.volume_profile
    assert vp.today_amount_yi > 0
    assert vp.prev_day_amount_yi > 0
    assert vp.avg_5d_amount_yi > 0
    assert vp.vol_ratio_prev1d > 0
    assert vp.first_30m_amount_yi > 0
    assert 0.0 < vp.first_30m_share_pct <= 100.0
    assert 0.0 <= vp.up_vol_ratio_pct <= 100.0
    assert vp.next_auction_min_yi > 0 and vp.next_auction_max_yi > vp.next_auction_min_yi
    assert vp.next_30m_attack_yi > vp.next_30m_dip_max_yi > 0
    assert "9:25" in vp.volume_guide and "10:00" in vp.volume_guide

    midday_report = scanner.run_scan(SessionType.MIDDAY, save_to_db=False)
    cs_mid = next(c for c in midday_report.buyable_picks if c.code == "000158")
    vp_mid = cs_mid.volume_profile
    assert vp_mid.est_full_day_amount_yi > vp_mid.today_amount_yi
    assert vp_mid.afternoon_target_yi > 0
    assert "13:00–15:00" in vp_mid.volume_guide

