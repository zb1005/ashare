from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from ashare_hunter.config import load_config
from ashare_hunter.etf.models import EtfQuote, EtfSwingMetrics, load_etf_config
from ashare_hunter.etf.provider import MockEtfDataProvider
from ashare_hunter.etf.swing_engine import (
    EtfSwingScanner,
    compute_etf_swing_metrics,
    evaluate_etf_swing_plan,
)
from ashare_hunter.models import BoardType, DailyBar, infer_board_type, infer_market_prefix
from ashare_hunter.national_team.analyzer import NationalTeamAnalyzer
from ashare_hunter.national_team.models import load_national_team_config
from ashare_hunter.national_team.provider import MockNationalTeamProvider
from ashare_hunter.storage.cache_db import HunterDatabase
from ashare_hunter.web.app import create_app


def _make_bars(closes: list[float], vols: list[float] | None = None, lows: list[float] | None = None, highs: list[float] | None = None) -> list[DailyBar]:
    start = datetime(2026, 6, 1)
    out: list[DailyBar] = []
    for i, c in enumerate(closes):
        prev = closes[i - 1] if i > 0 else c
        o = round((prev + c) / 2.0, 3)
        h = round(highs[i] if highs else max(o, c) * 1.008, 3)
        l = round(lows[i] if lows else min(o, c) * 0.992, 3)
        v = vols[i] if vols else 1_500_000.0
        out.append(
            DailyBar(
                date=(start + timedelta(days=i)).strftime("%Y-%m-%d"),
                open=o,
                close=round(c, 3),
                high=h,
                low=l,
                volume_hands=v,
            )
        )
    return out


def test_etf_market_prefix_and_board_inference_for_monitor() -> None:
    assert infer_market_prefix("588170") == "sh"
    assert infer_market_prefix("510300") == "sh"
    assert infer_market_prefix("159819") == "sz"
    assert infer_market_prefix("159941") == "sz"
    assert infer_board_type("588170") == BoardType.STAR
    assert infer_board_type("510300") == BoardType.MAIN


def test_iopv_severe_premium_hard_veto_and_discount_cushion() -> None:
    q_prem = EtfQuote(
        code="159941",
        name="纳指ETF广发",
        price=1.574,
        prev_close=1.550,
        pct_chg=1.55,
        amount_yi=12.0,
        scale_yi=350.0,
        iopv=1.3205,
        premium_pct=19.20,
    )
    m_good_kline_but_high_prem = EtfSwingMetrics(
        ma5=1.560, ma10=1.545, ma20=1.520, ma60=1.450,
        bias_ma20_pct=3.55, ma20_slope_pct=0.8, weekly_trend="周线多头共振",
        trend_state="多头上升", ret_5d_pct=2.5, ret_20d_pct=6.5, rs_vs_hs300_20d=4.5,
        rsi14=60.0, macd_signal="红柱放大", pos_60d_pct=78.0, atr14_pct=1.8,
        iopv=1.3205, premium_pct=19.20, premium_status="严重溢价警戒",
        vol_ratio_5d=1.25, up_vol_ratio_pct=62.0, volume_grade="健康放量",
    )
    plan, _, _, risks = evaluate_etf_swing_plan(q_prem, m_good_kline_but_high_prem)
    assert plan.actionable is False
    assert plan.action_verb == "严禁追溢"
    assert plan.priority_tier == "逢高减仓"
    assert "高溢价回避" in plan.signal_label
    assert any(chk.label == "IOPV折溢价安全" and chk.status == "fail" for chk in plan.checks)
    assert "套利" in plan.sell_guidance or "溢价" in plan.sell_guidance
    assert any("溢价" in r for r in risks)

    # Moderate +2.0% premium caps actionable buy at B级轻仓试错
    m_mod_prem = m_good_kline_but_high_prem.model_copy(
        update={"premium_pct": 2.0, "premium_status": "溢价偏高", "iopv": 1.543}
    )
    plan_mod, _, _, _ = evaluate_etf_swing_plan(q_prem.model_copy(update={"premium_pct": 2.0}), m_mod_prem)
    assert plan_mod.actionable is True
    assert plan_mod.priority_tier == "B级轻仓试错"

    # Discount (-0.60%) gives safety cushion pass bonus
    m_disc = m_good_kline_but_high_prem.model_copy(
        update={
            "premium_pct": -0.60,
            "premium_status": "场内折价垫",
            "iopv": 1.584,
            "boll_upper": 1.680,
            "high_60d": 1.720,
            "share_flow_5d_yi": 12.0,
            "share_chg_5d_pct": 3.2,
            "share_flow_label": "机构大举申购",
        }
    )
    plan_disc, _, reasons_disc, _ = evaluate_etf_swing_plan(
        q_prem.model_copy(update={"premium_pct": -0.60}),
        m_disc,
        breadth_above_ma20_pct=68.0,
    )
    assert plan_disc.actionable is True
    assert plan_disc.priority_tier == "S级波段焦点"
    assert any("折价" in r for r in reasons_disc)


def test_weekly_bear_cap_and_share_redemption_guards() -> None:
    q = EtfQuote(
        code="588170",
        name="科创半导体ETF",
        price=1.400,
        prev_close=1.385,
        pct_chg=1.08,
        amount_yi=25.0,
        scale_yi=580.0,
    )
    m_weekly_bear = EtfSwingMetrics(
        ma5=1.390, ma10=1.380, ma20=1.375, ma60=1.480,
        bias_ma20_pct=1.8, ma20_slope_pct=0.25, weekly_trend="周线空头压制",
        trend_state="震荡整理", ret_5d_pct=2.2, ret_20d_pct=3.0, rs_vs_hs300_20d=2.5,
        rsi14=54.0, macd_signal="金叉走强", boll_upper=1.500, high_60d=1.550,
        pos_60d_pct=42.0, atr14_pct=2.1, vol_ratio_5d=1.3, up_vol_ratio_pct=60.0,
        volume_grade="健康放量",
    )
    plan_wb, _, _, risks_wb = evaluate_etf_swing_plan(q, m_weekly_bear)
    assert plan_wb.actionable is True
    assert plan_wb.priority_tier == "B级轻仓试错"
    assert any(c.label == "日周多周期共振" and c.status == "fail" for c in plan_wb.checks)
    assert any("周线" in r for r in risks_wb)

    # Severe capital flight (-6.5% 5d redemption) blocks naive left-side buy
    m_flight = EtfSwingMetrics(
        ma5=1.020, ma10=1.045, ma20=1.090, ma60=1.150,
        bias_ma20_pct=-8.2, ma20_slope_pct=-1.1, weekly_trend="周线空头压制",
        trend_state="空头下行", ret_5d_pct=-2.0, ret_20d_pct=-8.5,
        rsi14=32.0, macd_signal="绿柱缩短", boll_pos_pct=12.0, pos_60d_pct=14.0,
        share_flow_5d_yi=-14.0, share_chg_5d_pct=-6.5, share_flow_label="资金大举赎回",
        vol_ratio_prev1d=0.82, vol_ratio_5d=0.85, volume_grade="健康缩量",
    )
    q_low = EtfQuote(code="515790", name="光伏ETF", price=1.000, prev_close=1.002, pct_chg=-0.20, amount_yi=6.0, scale_yi=120.0)
    plan_fl, _, _, _ = evaluate_etf_swing_plan(q_low, m_flight)
    assert plan_fl.actionable is False
    assert plan_fl.signal_side == "弱势回避"


def test_divergence_squeeze_bottom_reversal_and_breakdown_clearout() -> None:
    # 1. Bullish divergence + bottom reversal (左转右)
    # Build 80 bars: steady downtrend to trough 1 around bar 55, bounce to bar 68, slight lower low at bar 76 with higher RSI, then strong volume breakout at bar 79
    closes: list[float] = []
    for i in range(45):
        closes.append(1.50 - i * 0.008)  # 1.50 -> 1.148
    # Sharp drop to trough 1 (bars 45..55)
    for i in range(11):
        closes.append(1.14 - i * 0.022)  # 1.14 -> 0.920 (deep oversold RSI)
    # Bounce (bars 56..67)
    for i in range(12):
        closes.append(0.935 + i * 0.012)  # 0.935 -> 1.067
    # Gentle drift down to marginal lower low (bars 68..77) -> higher RSI than sharp drop!
    for i in range(10):
        closes.append(1.055 - i * 0.015)  # 1.055 -> 0.920
    # Rebound + strong volume breakout (bars 78..79)
    closes.extend([0.945, 0.998])
    vols = [1_200_000.0] * len(closes)
    vols[-1] = 2_400_000.0
    bars_bull = _make_bars(closes, vols=vols)
    q_bull = EtfQuote(
        code="512880", name="证券ETF", price=0.998, prev_close=0.945,
        open_price=0.952, high=1.002, low=0.950, pct_chg=5.61,
        volume_hands=2_400_000.0, amount_yi=24.0, scale_yi=480.0,
    )
    m_bull = compute_etf_swing_metrics(q_bull, bars_bull, [], hs300_ret_20d=0.0, hs300_ret_5d=0.0, share_flow=(9.5, 2.2, "机构大举申购"))
    assert m_bull.divergence_signal == "⚡ 日线底背离"
    assert m_bull.reversal_tag == "🔥 底部转强(左转右)"
    plan_bull, _, _, _ = evaluate_etf_swing_plan(q_bull, m_bull)
    assert plan_bull.signal_side == "右侧买点"
    assert plan_bull.signal_label == "底部转强(左转右)"
    assert plan_bull.action_verb == "突破首仓"
    assert plan_bull.actionable is True

    # 2. Bearish divergence at top -> accelerates 逢高止盈
    c_bear: list[float] = []
    for i in range(45):
        c_bear.append(1.00 + i * 0.005)
    for i in range(12):  # Sharp rally to peak 1 (high RSI)
        c_bear.append(1.23 + i * 0.025)  # -> 1.505
    for i in range(10):  # Pullback
        c_bear.append(1.48 - i * 0.014)  # -> 1.354
    for i in range(12):  # Weak grind back to marginal new high -> lower RSI
        c_bear.append(1.365 + i * 0.0135)  # -> 1.5135
    bars_bear = _make_bars(c_bear)
    q_bear = EtfQuote(
        code="518880", name="黄金ETF", price=c_bear[-1], prev_close=c_bear[-2],
        pct_chg=0.9, amount_yi=35.0, scale_yi=800.0,
    )
    m_bear = compute_etf_swing_metrics(q_bear, bars_bear, [], share_flow=(-6.2, -1.8, "资金大举赎回"))
    assert m_bear.divergence_signal == "⚠️ 日线顶背离"
    plan_bear, _, _, _ = evaluate_etf_swing_plan(q_bear, m_bear)
    assert plan_bear.signal_side == "逢高止盈"
    assert plan_bear.action_verb == "先卖一半"
    assert plan_bear.actionable is False

    # 3. Bollinger Squeeze detection (wide volatility followed by tight flat compression)
    c_sq: list[float] = []
    for i in range(55):
        c_sq.append(1.20 + (0.09 if i % 6 < 3 else -0.09))
    for i in range(25):
        c_sq.append(1.20 + (0.005 if i % 2 == 0 else -0.005))
    bars_sq = _make_bars(c_sq)
    q_sq = EtfQuote(code="515880", name="通信ETF", price=c_sq[-1], prev_close=c_sq[-2], pct_chg=0.2, amount_yi=10.0, scale_yi=200.0)
    m_sq = compute_etf_swing_metrics(q_sq, bars_sq, [])
    assert m_sq.boll_squeeze is True

    # 4. Explicit Breakdown Clear-Out (破位止损 · 立即清仓)
    q_brk = EtfQuote(code="515790", name="光伏ETF", price=0.880, prev_close=0.915, pct_chg=-3.83, amount_yi=15.0, scale_yi=110.0)
    m_brk = EtfSwingMetrics(
        ma5=0.918, ma10=0.930, ma20=0.945, ma60=0.960,
        bias_ma20_pct=-6.88, ma20_slope_pct=-0.65, weekly_trend="周线空头压制",
        trend_state="空头下行", ret_5d_pct=-4.8, ret_20d_pct=-7.5,
        rsi14=36.0, macd_signal="死叉偏弱", pos_60d_pct=15.0,
        vol_ratio_5d=2.25, volume_grade="放量破位",
    )
    plan_brk, _, _, _ = evaluate_etf_swing_plan(q_brk, m_brk)
    assert plan_brk.signal_side == "弱势回避"
    assert plan_brk.action_verb == "立即清仓"
    assert plan_brk.priority_tier == "破位止损"
    assert "清仓" in plan_brk.sell_guidance


def test_full_etf_scan_breadth_national_team_focus_cards_and_monitor_handoff(tmp_path: Path) -> None:
    db_path = tmp_path / "etf_upgrade_e2e.db"
    reports_dir = tmp_path / "reports"
    cfg = load_config(overrides={"app": {"db_path": str(db_path), "reports_dir": str(reports_dir)}})
    db = HunterDatabase(db_path)

    # Seed National Team report so ETF scanner picks up National Team linkage!
    nt_analyzer = NationalTeamAnalyzer(load_national_team_config(), MockNationalTeamProvider(), db=db)
    nt_analyzer.run_scan(save_to_db=True)

    etf_scanner = EtfSwingScanner(load_etf_config(), MockEtfDataProvider(), db=db)
    report = etf_scanner.run_scan(save_to_db=True)

    assert report.market_regime in ("全市场顺风做多", "结构轮动精选", "偏弱防守低吸")
    assert 0.0 <= report.breadth_above_ma20_pct <= 100.0
    assert "国家队姿态" in report.national_team_hint
    assert len(report.focus_picks) == 3
    # TOP 3 focus picks are diversified across distinct categories!
    assert len({c.category for c in report.focus_picks}) == 3

    # 159941 in MockEtfDataProvider has +5.20% QDII premium -> MUST be vetoed!
    by_code = {c.code: c for c in report.all_etfs}
    nasdaq = by_code["159941"]
    assert nasdaq.metrics.premium_pct == 5.20
    assert nasdaq.plan.actionable is False
    assert nasdaq.plan.action_verb == "严禁追溢"
    assert all(c.code != "159941" for c in report.focus_picks)

    # Every ETF has 8 checks (incl. Cross-Asset Risk Appetite & Style fit), action_verb, sell_guidance & 3 branches
    for c in report.all_etfs:
        assert len(c.plan.checks) == 8
        assert c.plan.action_verb != ""
        assert c.plan.sell_guidance != ""
        assert c.plan.strong_branch != ""
        assert c.plan.dip_branch != ""
        assert c.plan.exit_branch != ""

    # Test 1-click ETF -> Intraday Monitor API handoff & monitor tick compatibility
    app = create_app(cfg)
    client = TestClient(app)

    target_code = report.focus_picks[0].code
    add_resp = client.post(
        "/api/monitor/add-etf",
        json={"code": target_code, "report_id": report.report_id, "source": "mock"},
    )
    assert add_resp.status_code == 200
    payload = add_resp.json()
    assert payload["item"]["code"] == target_code
    assert payload["item"]["locked"] is True
    assert payload["item"]["source_session"] == "etf"
    assert payload["item"]["plan_stop_loss"] > 0

    # Verify Intraday Monitor tick runs cleanly with the ETF in watchlist
    tick_resp = client.post("/api/monitor/tick", json={"simulate": True, "sim_step": 2})
    assert tick_resp.status_code == 200
    tick_items = tick_resp.json()["tick"]["items"]
    assert any(x["watch"]["code"] == target_code for x in tick_items)
