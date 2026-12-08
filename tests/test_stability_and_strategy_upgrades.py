from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ashare_hunter.config import load_config
from ashare_hunter.engine.buy_planner import plan_trade_action
from ashare_hunter.engine.tradeability import assess_tradeability
from ashare_hunter.etf.models import EtfQuote, EtfSwingMetrics
from ashare_hunter.etf.swing_engine import evaluate_etf_swing_plan
from ashare_hunter.models import (
    BoardType,
    DailyBar,
    LimitPoolItem,
    MarketSentiment,
    MinuteBar,
    ScoreBreakdown,
    SessionType,
    StockQuote,
    TechnicalMetrics,
    ThemeHeat,
    VolumeProfile,
)
from ashare_hunter.monitor.copilot import _evaluate_watch_stock, apply_signal_debounce
from ashare_hunter.monitor.models import LiveSignalItem, WatchItem
from ashare_hunter.web.app import create_app


def test_signal_debounce_prevents_flicker_and_respects_safety_override() -> None:
    store: dict = {}
    watch = WatchItem(code="300339", name="润和软件", buy_strategy="20cm弹性先锋")

    def _sig(code: str, vwap_diff: float = 0.1, up_ratio: float = 52.0, pb: float = 1.0) -> LiveSignalItem:
        return LiveSignalItem(
            watch=watch,
            price=50.0,
            vwap_diff_pct=vwap_diff,
            up_vol_ratio_pct=up_ratio,
            pullback_from_high_pct=pb,
            signal_code=code,
            signal_label="触发买点 · 20cm" if code == "BUY_NOW" else ("破位放弃" if code == "ABORT" else "等待确认"),
            urgency="high" if code == "BUY_NOW" else ("danger" if code == "ABORT" else "normal"),
            guidance="测试指令",
        )

    # Tick 1: first borderline BUY_NOW -> held at READY (1/2) to filter 1-tick spikes
    s1 = apply_signal_debounce(_sig("BUY_NOW", vwap_diff=0.1, up_ratio=52.0), store, now_ts=100.0)
    assert s1.signal_code == "READY"
    assert "确认中" in s1.signal_label

    # Tick 2: second consecutive BUY_NOW -> confirmed & locked for 90s
    s2 = apply_signal_debounce(_sig("BUY_NOW", vwap_diff=0.2, up_ratio=54.0), store, now_ts=110.0)
    assert s2.signal_code == "BUY_NOW"
    assert s2.signal_locked is True

    # Tick 3 (10s later): raw drops to WAIT due to -0.6% minor VWAP wiggle -> STAYS BUY_NOW stably locked!
    s3 = apply_signal_debounce(_sig("WAIT", vwap_diff=-0.6, pb=1.5), store, now_ts=120.0)
    assert s3.signal_code == "BUY_NOW"
    assert s3.signal_locked is True
    assert s3.signal_stability_ticks == 3

    # Tick 4: ABORT risk event fires -> IMMEDIATELY overrides lock with ZERO lag!
    s4 = apply_signal_debounce(_sig("ABORT", vwap_diff=-3.2, pb=5.0), store, now_ts=125.0)
    assert s4.signal_code == "ABORT"
    assert s4.signal_locked is False


def test_strategy_x_atr_adaptive_stop_loss_layering() -> None:
    cfg = load_config()
    sent = MarketSentiment(score=68.0, stage="发酵期", position_advice="5-7成", summary="")
    score = ScoreBreakdown(popularity_score=76.0, rally_score=80.0, composite_score=78.0)

    # 10cm relay stock with 5.0% ATR -> tight structural stop (-3.0% ~ -4.8%)
    q_main = StockQuote(
        code="000158", name="常山北明", board=BoardType.MAIN, price=20.00, prev_close=18.18,
        open_price=18.50, high=20.00, low=18.40, pct_chg=10.00, amount_yi=28.0, turnover_pct=12.0,
        limit_up_price=20.00,
    )
    tech_main = TechnicalMetrics(vwap=19.60, ma5=18.90, ma10=17.80, atr14_pct=5.2, is_ma_bullish=True)
    zt = LimitPoolItem(code="000158", name="常山北明", pool_type="ZT", limit_up_days=2, seal_amount_yi=1.2)
    plan_main = plan_trade_action(
        quote=q_main, session=SessionType.CLOSE, config=cfg, sentiment=sent, score=score,
        tech=tech_main, zt_item=zt, zb_item=None,
    )
    assert plan_main.buy_strategy == "次日换手接力"
    assert "接力紧止损" in plan_main.key_levels.stop_loss_rule_tag
    loss_pct_main = (1.0 - plan_main.key_levels.stop_loss_ref / q_main.price) * 100.0
    assert 2.5 <= loss_pct_main <= 5.2

    # 20cm pioneer stock with 8.5% ATR -> wider ATR room (-5.5% ~ -8.8%) so not whipped out
    q_20 = StockQuote(
        code="300339", name="润和软件", board=BoardType.CHINEXT, price=50.00, prev_close=45.00,
        open_price=46.00, high=51.00, low=45.80, pct_chg=11.11, amount_yi=42.0, turnover_pct=14.0,
        limit_up_price=54.00,
    )
    tech_20 = TechnicalMetrics(vwap=48.80, ma5=46.20, ma10=43.00, atr14_pct=8.5, is_ma_bullish=True)
    plan_20 = plan_trade_action(
        quote=q_20, session=SessionType.CLOSE, config=cfg, sentiment=sent, score=score,
        tech=tech_20, zt_item=None, zb_item=None,
    )
    assert plan_20.buy_strategy == "20cm弹性先锋"
    assert "20cm ATR动态止损" in plan_20.key_levels.stop_loss_rule_tag
    loss_pct_20 = (1.0 - plan_20.key_levels.stop_loss_ref / q_20.price) * 100.0
    assert loss_pct_20 > loss_pct_main + 1.5


def test_non_tech_style_headwind_tightens_tradeability_gate() -> None:
    bars = [
        DailyBar(date=f"2026-11-{10+i:02d}", open=10+i*0.2, close=10+i*0.2, high=10.3+i*0.2, low=9.8+i*0.2, volume_hands=200000)
        for i in range(11)
    ]
    q = StockQuote(code="600410", name="华胜天成", board=BoardType.MAIN, price=12.0, prev_close=11.4, pct_chg=5.26, amount_yi=15.0, turnover_pct=11.0)
    sent_headwind = MarketSentiment(
        score=60.0, stage="发酵期", position_advice="控仓", summary="",
        zt_count=65, zb_count=12, dt_count=3, broken_rate_pct=15.0, max_lbc=5,
        yzt_avg_premium_pct=2.0, yzt_win_rate_pct=65.0, promotion_rate_pct=22.0,
        height_regime="温和震荡(5板)", regulation_env="中性可控", liquidity_regime="充裕增量",
        style_regime="非科技主线(逆风警示)", tech_zt_share_pct=12.0, top_non_tech_industries=["有色金属", "煤炭"],
    )
    tr = assess_tradeability(
        quote=q, daily_bars=bars, sentiment=sent_headwind,
        theme_heat=ThemeHeat(theme_id="ai", theme_name="AI人工智能", is_mainline=True, zt_count=5, strong_count=12),
        tech=TechnicalMetrics(above_vwap_ratio=0.78, pullback_from_high_pct=1.0, bias_ma5_pct=4.5),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=66.0),
        buy_strategy="午盘半路领涨", buyable=True, zt_item=None, zb_item=None,
        score_breakdown=ScoreBreakdown(popularity_score=72.0, rally_score=74.0, composite_score=73.0),
    )
    assert tr.verdict != "优选可做"
    assert any("非科技" in c.detail for c in tr.checks)


def test_etf_falling_knife_guard_blocks_left_side_buy() -> None:
    q = EtfQuote(code="512480", name="半导体ETF", price=0.820, prev_close=0.825, open_price=0.824, high=0.826, low=0.815, pct_chg=-0.61, amount_yi=18.0, scale_yi=260.0)
    m = EtfSwingMetrics(
        ma5=0.855, ma10=0.890, ma20=0.950, ma60=1.020,
        bias_ma20_pct=-13.7, ma20_slope_pct=-2.6, trend_state="空头下行",
        ret_5d_pct=-5.8, ret_20d_pct=-16.4, ret_60d_pct=-22.0, rs_vs_hs300_20d=-14.0,
        rsi14=24.0, macd_signal="死叉偏弱", boll_pos_pct=4.0, pos_60d_pct=3.0,
        atr14_pct=2.8, vol_ratio_prev1d=0.85, vol_ratio_5d=0.90, volume_grade="平量承接",
    )
    plan, _, _, risks = evaluate_etf_swing_plan(q, m)
    assert plan.signal_side == "弱势回避"
    assert "防接飞刀" in plan.signal_label
    assert plan.actionable is False
    assert any("阴跌" in r or "飞刀" in r for r in risks)


def test_t1_early_bull_trap_guard_downgrades_impulsive_buy() -> None:
    w = WatchItem(
        code="300339", name="润和软件", board=BoardType.CHINEXT, buy_strategy="20cm弹性先锋",
        plan_price=50.0, plan_vwap=49.5, plan_ma5=48.0, plan_resistance=52.0, plan_stop_loss=46.5,
        plan_amount_yi=40.0, plan_30m_attack_yi=15.0, plan_30m_dip_max_yi=10.0,
    )
    # High=54.6 -> pullback from high = 2.56% (>= 2.2%), price=53.2 > vwap~52.2, amount=8.5亿 (healthy 130% of early pace)
    q = StockQuote(
        code="300339", name="润和软件", board=BoardType.CHINEXT, price=53.2, prev_close=50.0,
        open_price=51.0, high=54.6, low=50.8, pct_chg=6.4, amount_yi=8.5, turnover_pct=4.5,
        limit_up_price=60.0, limit_down_price=40.0,
    )
    mbars = [
        MinuteBar(time="0930", price=51.0, cum_volume_hands=40000, cum_amount=2.04e8),
        MinuteBar(time="0932", price=52.0, cum_volume_hands=90000, cum_amount=4.64e8),
        MinuteBar(time="0934", price=54.6, cum_volume_hands=130000, cum_amount=6.82e8),
        MinuteBar(time="0936", price=53.2, cum_volume_hands=162000, cum_amount=8.50e8),
    ]
    # Outside 09:30-09:42 trap window -> cleanly triggers BUY_NOW
    sig_normal = _evaluate_watch_stock(
        w, q, mbars, phase="早盘30分", elapsed_frac=0.14, theme_bm_warn=False,
        now_str="2026-12-08 09:48:00", market_breadth_warn=False, is_early_trap_window=False,
    )
    assert sig_normal.signal_code == "BUY_NOW"

    # Inside 09:30-09:42 T+1 bull-trap window -> downgraded to READY (早盘防诱多)
    sig_trap = _evaluate_watch_stock(
        w, q, mbars, phase="早盘30分", elapsed_frac=0.14, theme_bm_warn=False,
        now_str="2026-12-08 09:36:00", market_breadth_warn=False, is_early_trap_window=True,
    )
    assert sig_trap.signal_code == "READY"
    assert "防诱多" in sig_trap.signal_label


def test_continuity_lock_merge_auction_trace_and_performance_journal_e2e(tmp_path: Path) -> None:
    cfg = load_config(
        overrides={
            "app": {
                "db_path": str(tmp_path / "upgrades_e2e.db"),
                "reports_dir": str(tmp_path / "reports"),
            }
        }
    )
    app = create_app(cfg)
    client = TestClient(app)

    # 1. Run 2 scans on same trade_date -> 2nd scan marks repeated core leaders as 核心留存(连续2次)
    r1 = client.post("/api/scan", json={"session": "auction", "source": "mock", "export_files": False})
    assert r1.status_code == 200
    assert r1.json()["report"]["sentiment"]["style_regime"]

    r2 = client.post("/api/scan", json={"session": "midday", "source": "mock", "export_files": False})
    assert r2.status_code == 200
    rep2 = r2.json()["report"]
    assert any(p["continuity_count"] >= 2 and "核心留存" in p["continuity_tag"] for p in rep2["buyable_picks"])

    # 2. Import scan 1, lock a non-manual stock, then import scan 2 -> locked stock survives!
    imp1 = client.post("/api/monitor/import-latest", json={"report_id": r1.json()["report"]["report_id"]})
    assert imp1.status_code == 200
    first_code = imp1.json()["items"][0]["code"]

    lock_resp = client.patch(f"/api/monitor/watchlist/{first_code}", json={"locked": True})
    assert lock_resp.status_code == 200
    assert lock_resp.json()["item"]["locked"] is True

    # Add a custom stock and also test merge_mode=True
    client.post("/api/monitor/add-custom", json={"code": "600570", "source": "mock"})
    imp_merge = client.post(
        "/api/monitor/import-latest",
        json={"report_id": rep2["report_id"], "keep_manual": True, "keep_locked": True, "merge_mode": True},
    )
    assert imp_merge.status_code == 200
    codes_merged = {x["code"] for x in imp_merge.json()["items"]}
    assert first_code in codes_merged
    assert "600570" in codes_merged

    # 3. Simulated Step 1 (9:24 竞价) generates 9:20-9:25 auction trajectory points & trend
    tick1 = client.post("/api/monitor/tick", json={"simulate": True, "sim_step": 1})
    assert tick1.status_code == 200
    t_items = tick1.json()["tick"]["items"]
    assert t_items and t_items[0]["auction_trend"]
    assert len(t_items[0]["auction_points"]) >= 2

    # 4. Performance journal endpoint returns clean summary + strategy table + records
    perf = client.get("/api/reports/performance?top_k=5&source=mock")
    assert perf.status_code == 200
    pdata = perf.json()
    assert pdata["summary"]["total_picks"] >= 1
    assert len(pdata["by_strategy"]) >= 1
    assert len(pdata["records"]) >= 1
