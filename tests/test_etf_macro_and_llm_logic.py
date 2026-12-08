from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from ashare_hunter.ai.etf_macro_analyst import (
    analyze_etf_macro_and_logic,
    apply_macro_brief_to_report,
    infer_etf_risk_style,
)
from ashare_hunter.config import LlmConfig, load_config
from ashare_hunter.etf.models import (
    EtfCandidate,
    EtfMacroRegime,
    EtfQuote,
    EtfScanReport,
    EtfScoreBreakdown,
    EtfSectorDef,
    EtfSwingMetrics,
    EtfSwingPlan,
    MacroNewsItem,
)
from ashare_hunter.etf.swing_engine import compute_macro_risk_regime, evaluate_etf_swing_plan
from ashare_hunter.models import DailyBar
from ashare_hunter.web.app import create_app


def _make_bond_bars(ret_5d_pct: float, ret_20d_pct: float) -> list[DailyBar]:
    """Generate 25 synthetic daily bars for 30Y Treasury Bond ETF (511090) matching desired 5d/20d returns."""
    start = datetime(2026, 10, 20)
    # Build 25 bars: index -21 is 20d ago, index -6 is 5d ago, index -1 is today
    base_20 = 100.0
    end_price = base_20 * (1.0 + ret_20d_pct / 100.0)
    price_5d_ago = end_price / (1.0 + ret_5d_pct / 100.0)
    bars: list[DailyBar] = []
    for i in range(25):
        if i <= 4:
            px = base_20
        elif i < 19:
            t = (i - 4) / 15.0
            px = base_20 + (price_5d_ago - base_20) * t
        else:
            t = (i - 19) / 5.0
            px = price_5d_ago + (end_price - price_5d_ago) * t
        bars.append(
            DailyBar(
                date=(start + timedelta(days=i)).strftime("%Y-%m-%d"),
                open=round(px, 3),
                close=round(px, 3),
                high=round(px * 1.002, 3),
                low=round(px * 0.998, 3),
                volume_hands=500_000.0,
            )
        )
    return bars


def _make_resolved_item(sec_id: str, name: str, ret_5d: float, ret_20d: float) -> tuple[EtfSectorDef, EtfQuote, list, int, EtfSwingMetrics]:
    sec = EtfSectorDef(id=sec_id, name=name, category="宽基指数")
    q = EtfQuote(code="510300", name=name, price=1.0, prev_close=1.0, scale_yi=100.0, amount_yi=10.0)
    m = EtfSwingMetrics(ret_5d_pct=ret_5d, ret_20d_pct=ret_20d)
    return (sec, q, [], 1, m)


def test_cross_asset_macro_risk_regime_and_style_check() -> None:
    """Verify Cross-Asset Risk Appetite (30Y Bond + Growth/Value + Small/Large) and Check #8 Risk-Off growth breakout cap."""
    # 1. Risk-Off Scenario: 30Y Bond rallies +1.2% in 5d, HS300 drops -1.8%, Dividend/Gold lead, Growth lags badly
    risk_off_items = [
        _make_resolved_item("kc50", "科创50", -4.5, -7.5),
        _make_resolved_item("cyb", "创业板", -3.8, -6.0),
        _make_resolved_item("kc100", "科创100", -4.0, -7.0),
        _make_resolved_item("dividend", "红利低波", 1.8, 4.2),
        _make_resolved_item("bank", "银行", 1.2, 3.5),
        _make_resolved_item("zz1000", "中证1000", -3.2, -5.5),
        _make_resolved_item("zz2000", "中证2000", -4.1, -6.8),
        _make_resolved_item("hs300", "沪深300", -1.8, -2.0),
        _make_resolved_item("sz50", "上证50", -1.1, -0.8),
        _make_resolved_item("gold", "黄金", 2.4, 6.5),
        _make_resolved_item("hstech", "恒生科技", -3.5, -8.2),
        _make_resolved_item("nasdaq100", "纳指100", -1.2, -2.5),
    ]
    regime_off = compute_macro_risk_regime(
        risk_off_items,
        breadth_above_ma20_pct=28.0,
        hs300_ret_5d=-1.8,
        hs300_ret_20d=-2.0,
        bond_30y_bars=_make_bond_bars(ret_5d_pct=1.2, ret_20d_pct=2.1),
    )
    assert regime_off.risk_appetite_score < 42.0
    assert regime_off.risk_appetite_label == "防御避险偏好(Risk-Off)"
    assert regime_off.equity_bond_signal == "债强股弱(Risk-Off避险)"
    assert regime_off.dominant_style == "红利避险防御"
    assert regime_off.growth_vs_value_20d < -8.0

    # High-beta 进攻成长 right-side buy under Risk-Off must be flagged by Check #8 & capped at B级轻仓试错
    q_semi = EtfQuote(
        code="512480",
        name="半导体ETF",
        price=1.180,
        prev_close=1.160,
        pct_chg=1.72,
        scale_yi=280.0,
        amount_yi=18.5,
    )
    m_right = EtfSwingMetrics(
        ma5=1.165,
        ma10=1.150,
        ma20=1.135,
        ma60=1.060,
        ma20_slope_pct=1.2,
        dist_ma20_pct=3.9,
        dist_ma60_pct=11.3,
        rsi14=59.0,
        macd_dif=0.018,
        macd_dea=0.012,
        macd_hist=0.012,
        atr14_pct=2.4,
        vol_ratio_5d=1.35,
        ret_5d_pct=4.2,
        ret_20d_pct=9.8,
        ret_60d_pct=18.0,
        pos_60d_pct=62.0,
        rel_strength_20d=11.8,
        premium_pct=0.15,
        premium_status="折溢价正常",
        share_flow_5d_yi=4.2,
        share_flow_pct_5d=1.5,
        share_flow_label="机构大举申购",
        weekly_trend="周线多头共振",
        volume_grade="健康放量",
        trend_stage="多头主升",
    )
    plan_off, _, _, risks_off = evaluate_etf_swing_plan(
        q_semi,
        m_right,
        breadth_above_ma20_pct=48.0,
        macro_regime=regime_off,
        risk_style=infer_etf_risk_style("semiconductor", "科技主线", "半导体ETF"),
    )
    assert plan_off.signal_side == "右侧买点"
    assert plan_off.priority_tier == "B级轻仓试错"  # Risk-Off guardrail caps growth chasing!
    chk8_off = next(ch for ch in plan_off.checks if ch.label == "风险偏好与风格契合")
    assert chk8_off.status == "fail"
    assert any("Risk-Off" in r for r in risks_off)

    # Defensive 红利低波 ETF under Risk-Off must pass Check #8 cleanly
    q_div = EtfQuote(code="512890", name="红利低波ETF", price=1.180, prev_close=1.170, pct_chg=0.85, scale_yi=220.0, amount_yi=6.0)
    plan_div, _, _, _ = evaluate_etf_swing_plan(
        q_div,
        m_right,
        breadth_above_ma20_pct=48.0,
        macro_regime=regime_off,
        risk_style=infer_etf_risk_style("dividend", "防御红利", "红利低波ETF"),
    )
    chk8_div = next(ch for ch in plan_div.checks if ch.label == "风险偏好与风格契合")
    assert chk8_div.status == "pass"

    # 2. Risk-On Scenario: 30Y Bond retreats -0.7%, Growth & Small-Cap lead strongly, breadth 76%
    risk_on_items = [
        _make_resolved_item("kc50", "科创50", 5.2, 12.5),
        _make_resolved_item("cyb", "创业板", 4.6, 10.8),
        _make_resolved_item("kc100", "科创100", 5.8, 13.4),
        _make_resolved_item("dividend", "红利低波", 0.2, 1.0),
        _make_resolved_item("bank", "银行", -0.3, 0.5),
        _make_resolved_item("zz1000", "中证1000", 4.9, 11.2),
        _make_resolved_item("zz2000", "中证2000", 5.5, 13.0),
        _make_resolved_item("hs300", "沪深300", 1.8, 4.5),
        _make_resolved_item("sz50", "上证50", 1.1, 2.8),
        _make_resolved_item("gold", "黄金", -0.4, 1.2),
        _make_resolved_item("hstech", "恒生科技", 3.2, 8.5),
        _make_resolved_item("nasdaq100", "纳指100", 1.8, 5.4),
    ]
    regime_on = compute_macro_risk_regime(
        risk_on_items,
        breadth_above_ma20_pct=76.0,
        hs300_ret_5d=1.8,
        hs300_ret_20d=4.5,
        bond_30y_bars=_make_bond_bars(ret_5d_pct=-0.7, ret_20d_pct=-1.2),
    )
    assert regime_on.risk_appetite_score >= 65.0
    assert regime_on.risk_appetite_label == "进攻风险偏好(Risk-On)"
    assert regime_on.equity_bond_signal == "股强债弱(Risk-On进攻)"

    plan_on, _, _, _ = evaluate_etf_swing_plan(
        q_semi,
        m_right,
        breadth_above_ma20_pct=76.0,
        macro_regime=regime_on,
        risk_style="进攻成长",
    )
    chk8_on = next(ch for ch in plan_on.checks if ch.label == "风险偏好与风格契合")
    assert chk8_on.status == "pass"
    assert plan_on.priority_tier in ("S级波段焦点", "A级优选波段")
    assert plan_on.win_rate_score > plan_off.win_rate_score


def test_llm_macro_brief_parsing_and_hard_safety_guardrails() -> None:
    """Verify LLM structured macro JSON parsing, pure-technical bounce capping, idempotency, and hard IOPV>=3% guardrail."""
    c_semi = EtfCandidate(
        code="512480",
        name="半导体ETF",
        sector_id="semiconductor",
        sector_name="半导体芯片",
        category="科技主线",
        risk_style="进攻成长",
        price=1.20,
        pct_chg=2.1,
        scale_yi=280.0,
        amount_yi=22.0,
        metrics=EtfSwingMetrics(
            ret_5d_pct=4.5,
            ret_20d_pct=11.0,
            pos_60d_pct=65.0,
            premium_pct=0.12,
            share_flow_5d_yi=5.6,
            share_flow_label="机构大举申购",
            weekly_trend="周线多头共振",
        ),
        plan=EtfSwingPlan(
            action_verb="右侧低吸",
            signal_label="右侧趋势回踩低吸",
            signal_side="右侧买点",
            actionable=True,
            priority_tier="A级优选波段",
            win_rate_score=78.0,
            stop_loss_price=1.12,
        ),
        scores=EtfScoreBreakdown(composite_score=80.0),
    )
    c_bounce = EtfCandidate(
        code="159915",
        name="创业板ETF",
        sector_id="cyb",
        sector_name="创业板",
        category="宽基指数",
        risk_style="进攻成长",
        price=2.30,
        pct_chg=1.5,
        scale_yi=800.0,
        amount_yi=40.0,
        metrics=EtfSwingMetrics(
            ret_5d_pct=2.0,
            ret_20d_pct=3.5,
            pos_60d_pct=52.0,
            premium_pct=0.05,
            share_flow_5d_yi=-6.2,
            share_flow_label="资金大举赎回",
            weekly_trend="周线震荡磨底",
        ),
        plan=EtfSwingPlan(
            action_verb="右侧低吸",
            signal_label="右侧趋势回踩低吸",
            signal_side="右侧买点",
            actionable=True,
            priority_tier="A级优选波段",
            win_rate_score=74.0,
            stop_loss_price=2.18,
        ),
        scores=EtfScoreBreakdown(composite_score=72.0),
    )
    c_trapped = EtfCandidate(
        code="513100",
        name="纳指ETF",
        sector_id="nasdaq100",
        sector_name="纳指100",
        category="跨境核心",
        risk_style="跨境外盘",
        price=1.85,
        pct_chg=3.2,
        scale_yi=190.0,
        amount_yi=15.0,
        metrics=EtfSwingMetrics(
            ret_5d_pct=5.5,
            ret_20d_pct=12.0,
            pos_60d_pct=92.0,
            premium_pct=4.85,  # Severe IOPV premium trap!
            premium_status="严重溢价警戒",
        ),
        plan=EtfSwingPlan(
            action_verb="严禁追溢",
            signal_label="高溢价风险一票否决",
            signal_side="风控观望",
            actionable=False,
            priority_tier="D级严禁追溢",
            win_rate_score=32.0,
            stop_loss_price=1.70,
        ),
        scores=EtfScoreBreakdown(composite_score=45.0),
    )

    report = EtfScanReport(
        report_id="etf-guardrail-test",
        trade_date="2026-12-08",
        generated_at="2026-12-08 15:05:00",
        data_source="mock",
        total_sectors=3,
        breadth_above_ma20_pct=62.0,
        macro_regime=EtfMacroRegime(risk_appetite_score=66.0, risk_appetite_label="进攻风险偏好(Risk-On)", dominant_style="科技成长进攻"),
        all_etfs=[c_semi, c_bounce, c_trapped],
        focus_picks=[c_semi, c_bounce],
    )

    llm_json = {
        "risk_appetite_verdict": "当前市场风偏顺风，科技成长主线与机构申购共振。",
        "main_narratives": [
            {
                "title": "国产算力与自主可控主升",
                "driver": "海外出口限制倒逼国产晶圆与算力芯片加速替代，半导体ETF获机构持续净申购。",
                "sustainability": "中期主升逻辑",
                "beneficiary_sectors": ["半导体芯片", "AI人工智能"],
            }
        ],
        "allocation_strategy": "建议进攻成长50% + 红利/黄金底仓25% + 现金25%。",
        "macro_risks": ["警惕跨境高溢价回落双杀风险"],
        "sector_verdicts": [
            {
                "code": "512480",
                "name": "半导体ETF",
                "logic_grade": "硬核主线逻辑",
                "logic_score_delta": 8.0,
                "logic_thesis": "国产替代政策催化叠加5日机构净申购5.6亿，量价与逻辑完美共振。",
                "falsification_point": "若连续3日机构净赎回或放量跌破MA20则主线证伪。",
            },
            {
                "code": "159915",
                "name": "创业板ETF",
                "logic_grade": "纯技术反抽(缺逻辑)",
                "logic_score_delta": -6.0,
                "logic_thesis": "指数反弹但近5日份额大举净赎回6.2亿，缺乏增量主线资金承接。",
                "falsification_point": "若份额无法转正净申购，遇前高压力位应果断兑现。",
            },
            {
                # Hallucinated LLM trying to override severe IOPV >= 3% veto!
                "code": "513100",
                "name": "纳指ETF",
                "logic_grade": "硬核主线逻辑",
                "logic_score_delta": 10.0,
                "logic_thesis": "美股科技强势，建议追高。",
                "falsification_point": "美联储加息。",
            },
        ],
    }

    fake_resp = MagicMock()
    fake_resp.raise_for_status.return_value = None
    fake_resp.json.return_value = {
        "choices": [{"message": {"content": json.dumps(llm_json, ensure_ascii=False)}}]
    }
    llm_cfg = LlmConfig(enabled=True, provider="deepseek", api_key="sk-fake-key", model="deepseek-chat")

    with patch("ashare_hunter.ai.etf_macro_analyst.requests.post", return_value=fake_resp):
        brief = analyze_etf_macro_and_logic(
            report=report,
            llm_cfg=llm_cfg,
            news_items=[MacroNewsItem(time="12-08 14:30", source="新浪7x24", category="行业景气", title="国产芯片订单饱满", summary="国产替代加速")],
        )

    assert brief.mode == "llm"
    assert len(brief.main_narratives) == 1
    assert brief.main_narratives[0].title == "国产算力与自主可控主升"

    apply_macro_brief_to_report(report, brief)
    by_code = {c.code: c for c in report.all_etfs}

    # 1. Semiconductor boosted cleanly
    assert by_code["512480"].logic_grade == "硬核主线逻辑"
    assert by_code["512480"].plan.win_rate_score == 82.8  # 78.0 + 8.0 * 0.6

    # 2. Pure technical bounce capped down to B级轻仓试错
    assert by_code["159915"].logic_grade == "纯技术反抽(缺逻辑)"
    assert by_code["159915"].plan.priority_tier == "B级轻仓试错"
    assert by_code["159915"].plan.win_rate_score == 70.4  # 74.0 - 6.0 * 0.6

    # 3. Hard Guardrail: IOPV >= 3% trapped ETF CANNOT be upgraded by LLM!
    assert by_code["513100"].logic_grade == "逻辑承压警示"
    assert by_code["513100"].logic_score_delta <= -5.0
    assert by_code["513100"].plan.actionable is False
    assert by_code["513100"].plan.win_rate_score == 32.0  # Unchanged!

    # 4. Idempotency check: re-applying same brief must NOT double-count win_rate_score
    apply_macro_brief_to_report(report, brief)
    assert by_code["512480"].plan.win_rate_score == 82.8
    assert by_code["159915"].plan.win_rate_score == 70.4


def test_etf_ai_macro_and_single_logic_fastapi_endpoints(tmp_path: Path) -> None:
    """End-to-end API test for /api/etf/scan -> /api/etf/ai-macro -> /api/etf/ai-analyze-single (rule + mocked LLM + cache)."""
    cfg = load_config(overrides={"app": {"db_path": str(tmp_path / "etf_macro_api.db"), "reports_dir": str(tmp_path / "reports")}})
    app = create_app(cfg)
    client = TestClient(app)

    # 1. Mock ETF scan includes cross-asset macro_regime & baseline rule macro_brief
    scan_res = client.post("/api/etf/scan", json={"source": "mock", "export_files": False})
    assert scan_res.status_code == 200
    rep = scan_res.json()["report"]
    assert "macro_regime" in rep
    assert 10.0 <= rep["macro_regime"]["risk_appetite_score"] <= 95.0
    assert rep["macro_brief"]["mode"] == "rule_macro_engine"
    assert len(rep["all_etfs"]) >= 10
    first_etf = rep["all_etfs"][0]
    assert first_etf["risk_style"] in ("进攻成长", "顺周期景气", "防御红利避险", "均衡宽基", "跨境外盘")

    # 2. Trigger /api/etf/ai-macro without LLM configured -> deterministic rule engine response
    macro_res = client.post("/api/etf/ai-macro", json={"report_id": rep["report_id"], "force_refresh": True})
    assert macro_res.status_code == 200
    m_data = macro_res.json()
    assert m_data["active_llm"] is False
    assert m_data["brief"]["mode"] == "rule_macro_engine"

    # 3. Single-ETF logic audit endpoint + 8h SQLite caching
    s1 = client.post(
        "/api/etf/ai-analyze-single",
        json={"code": first_etf["code"], "report_id": rep["report_id"], "force_refresh": False},
    )
    assert s1.status_code == 200
    d1 = s1.json()
    assert d1["cached"] is False
    assert d1["audit"]["code"] == first_etf["code"]
    assert d1["audit"]["macro_fit"] in ("顺风契合", "风格中性", "逆风博弈", "防御对冲")
    assert d1["audit"]["falsification_risk"]
    assert d1["audit"]["core_logic"]

    s2 = client.post(
        "/api/etf/ai-analyze-single",
        json={"code": first_etf["code"], "report_id": rep["report_id"], "force_refresh": False},
    )
    assert s2.status_code == 200
    assert s2.json()["cached"] is True

    # 4. Enable LLM config via /api/ai/config and verify LLM mode on both endpoints
    cfg_res = client.post(
        "/api/ai/config",
        json={
            "enabled": True,
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "sk-mock-etf-test",
            "timeout_sec": 20,
        },
    )
    assert cfg_res.status_code == 200
    assert cfg_res.json()["active_llm"] is True

    fake_macro_resp = MagicMock()
    fake_macro_resp.raise_for_status.return_value = None
    fake_macro_resp.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "risk_appetite_verdict": "测试宏观风偏结论",
                            "main_narratives": [
                                {
                                    "title": "AI算力资本开支主线",
                                    "driver": "云厂商 capex 上修催化硬件景气。",
                                    "sustainability": "中期主升逻辑",
                                    "beneficiary_sectors": [first_etf["sector_name"]],
                                }
                            ],
                            "allocation_strategy": "核心主线50% + 防御底仓30% + 现金20%",
                            "macro_risks": ["关注海外利率波动"],
                            "sector_verdicts": [
                                {
                                    "code": first_etf["code"],
                                    "name": first_etf["name"],
                                    "logic_grade": "硬核主线逻辑",
                                    "logic_score_delta": 6.5,
                                    "logic_thesis": "主线逻辑清晰且资金持续承接。",
                                    "falsification_point": "跌破 MA20 且份额连续净赎回。",
                                }
                            ],
                        },
                        ensure_ascii=False,
                    )
                }
            }
        ]
    }

    fake_single_resp = MagicMock()
    fake_single_resp.raise_for_status.return_value = None
    fake_single_resp.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "logic_grade": "硬核主线逻辑",
                            "macro_fit": "顺风契合",
                            "core_logic": "该标的处于主线顺风周期，机构份额净申购与基本面催化形成共振。",
                            "catalyst_watch": "重点跟踪未来1-4周 AI 算力资本开支指引与月度产业出货数据。",
                            "falsification_risk": "若放量跌破 MA20 或机构份额连续3日转净赎回则波段逻辑证伪。",
                            "tactical_advice": "按计划价位分批右侧低吸，严格执行止损。",
                        },
                        ensure_ascii=False,
                    )
                }
            }
        ]
    }

    with patch("ashare_hunter.ai.etf_macro_analyst.requests.post", side_effect=[fake_macro_resp, fake_single_resp]):
        lm_res = client.post("/api/etf/ai-macro", json={"report_id": rep["report_id"], "force_refresh": True})
        assert lm_res.status_code == 200
        assert lm_res.json()["brief"]["mode"] == "llm"
        assert lm_res.json()["active_llm"] is True

        ls_res = client.post(
            "/api/etf/ai-analyze-single",
            json={"code": first_etf["code"], "report_id": rep["report_id"], "force_refresh": True},
        )
        assert ls_res.status_code == 200
        assert ls_res.json()["audit"]["mode"] == "llm"
        assert ls_res.json()["audit"]["logic_grade"] == "硬核主线逻辑"
        assert "资本开支" in ls_res.json()["audit"]["catalyst_watch"]
