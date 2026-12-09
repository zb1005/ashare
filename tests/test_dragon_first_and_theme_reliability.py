from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from ashare_hunter.config import load_config
from ashare_hunter.engine.scanner import reconcile_unified_identity_and_t1_action
from ashare_hunter.engine.theme_reliability import (
    classify_supply_chain,
    evaluate_stock_theme_reliability,
    evaluate_theme_macro_reliability,
)
from ashare_hunter.engine.tradeability import assess_tradeability
from ashare_hunter.models import (
    BoardType,
    DailyBar,
    ExecutionPlaybook,
    KeyLevels,
    LimitPoolItem,
    MarketActionGate,
    MarketSentiment,
    ScanReport,
    ScoreBreakdown,
    SessionType,
    StockCandidate,
    StockQuote,
    TechnicalMetrics,
    ThemeHeat,
    TradeabilityAssessment,
    VolumeProfile,
)
from ashare_hunter.web.app import create_app


def test_supply_chain_classification_separates_domestic_and_overseas_cpo() -> None:
    """Sub-chain classifier separates overseas CPO/NVIDIA chains from Huawei/domestic autonomous chains cleanly."""
    tag_cpo, code_cpo = classify_supply_chain(
        matched_concepts=["CPO概念", "共封装光学", "光模块", "英伟达概念", "AI算力"],
        core_logic="800G/1.6T高速光模块核心供应商，深度绑定北美云厂商",
        name="中际旭创",
        primary_theme_id="ai",
        industry="通信设备",
    )
    assert code_cpo == "overseas_cpo"
    assert tag_cpo == "海外算力/CPO链"

    tag_hw, code_hw = classify_supply_chain(
        matched_concepts=["华为鸿蒙", "华为昇腾", "信创", "国产软件", "人工智能"],
        core_logic="鸿蒙生态与昇腾算力核心伙伴",
        name="润和软件",
        primary_theme_id="huawei",
        industry="软件开发",
    )
    assert code_hw == "domestic_core"
    assert tag_hw == "国产自主可控链"

    tag_semi, code_semi = classify_supply_chain(
        matched_concepts=["半导体", "光刻机", "国家大基金", "国产芯片"],
        core_logic="半导体前道核心设备国产替代龙头",
        name="北方华创",
        primary_theme_id="domestic_sub",
        industry="半导体",
    )
    assert code_semi == "domestic_core"
    assert tag_semi == "国产自主可控链"

    tag_ai, code_ai = classify_supply_chain(
        matched_concepts=["DeepSeek概念", "AI智能体", "AI应用", "大模型"],
        core_logic="国产大模型应用与企业级智能体落地",
        name="科大讯飞",
        primary_theme_id="ai",
        industry="软件开发",
    )
    assert code_ai == "domestic_ai"
    assert tag_ai == "国产AI模型应用链"

    tag_fr, code_fr = classify_supply_chain(
        matched_concepts=["人形机器人", "具身智能", "减速器"],
        core_logic="人形机器人精密执行器核心部件",
        name="绿的谐波",
        primary_theme_id="frontier_tech",
        industry="通用设备",
    )
    assert code_fr == "frontier"
    assert tag_fr == "前沿硬科技链"


def test_chip_sanction_macro_reliability_boosts_domestic_and_dampens_overseas_cpo() -> None:
    """US chip restriction news & preset boost Huawei/domestic_sub reliability and penalize overseas CPO even inside AI."""
    themes = [
        ThemeHeat(theme_id="ai", theme_name="AI人工智能", heat_score=62.0, multiday_heat_score=60.0, today_heat_score=65.0, is_mainline=True, zt_count=4, avg_ret_20d_pct=8.0),
        ThemeHeat(theme_id="domestic_sub", theme_name="国产替代", heat_score=60.0, multiday_heat_score=62.0, today_heat_score=58.0, is_mainline=True, zt_count=5, avg_ret_20d_pct=11.0),
        ThemeHeat(theme_id="huawei", theme_name="华为生态", heat_score=59.0, multiday_heat_score=61.0, today_heat_score=56.0, is_mainline=False, zt_count=4, avg_ret_20d_pct=10.0),
        ThemeHeat(theme_id="frontier_tech", theme_name="泛科技前沿", heat_score=48.0, multiday_heat_score=46.0, today_heat_score=50.0, is_mainline=False, zt_count=2, avg_ret_20d_pct=2.0),
    ]
    sanction_news = [
        {"title": "美商务部升级对华芯片出口管制，扩大半导体设备与高端AI芯片限售范围", "summary": "国产替代与华为昇腾自主可控加速"},
        {"title": "海外算力与CPO光模块受关税与出口限制预期影响承压", "summary": "机构关注自主可控国产芯片链"},
    ]

    ctx = evaluate_theme_macro_reliability(
        themes=themes,
        news_items=sanction_news,
        backdrop_cfg={"preset": "chip_sanction_domestic", "custom_note": "美对华芯片封锁，强华为国产替代、弱海外CPO"},
        adjust_heat_score=True,
    )
    by_id = {t.theme_id: t for t in themes}
    assert by_id["domestic_sub"].reliability_score >= 78.0
    assert by_id["huawei"].reliability_score >= 76.0
    assert by_id["domestic_sub"].reliability_grade == "🟢 强顺风硬主线"

    # Inside the SAME `ai` theme, overseas CPO gets damped into macro headwind while domestic core gets strong tailwind!
    cpo_sc, cpo_lbl, _ = evaluate_stock_theme_reliability(
        theme_heat=by_id["ai"],
        supply_chain_tag="海外算力/CPO链",
        sub_chain_code="overseas_cpo",
        macro_ctx=ctx,
    )
    hw_sc, hw_lbl, _ = evaluate_stock_theme_reliability(
        theme_heat=by_id["huawei"],
        supply_chain_tag="国产自主可控链",
        sub_chain_code="domestic_core",
        macro_ctx=ctx,
    )
    assert hw_sc >= 82.0
    assert hw_lbl == "🟢 硬逻辑顺风"
    assert cpo_sc <= 43.0
    assert cpo_lbl == "🟠 宏观逆风承压"

    # Macro headwind blocks a stock from receiving 优选可做 in assess_tradeability
    sent = MarketSentiment(
        score=68.0, stage="发酵期", position_advice="5成", summary="",
        zt_count=75, zb_count=12, dt_count=2, broken_rate_pct=13.8, max_lbc=6,
        yzt_avg_premium_pct=2.4, yzt_win_rate_pct=72.0, promotion_rate_pct=22.0,
        height_regime="空间打开(6板)", regulation_env="宽松活跃", liquidity_regime="充裕增量",
    )
    bars = [DailyBar(date=f"2026-11-{10 + i:02d}", open=10 + i * 0.2, close=10 + i * 0.2, high=10.3 + i * 0.2, low=9.8 + i * 0.2, volume_hands=300000) for i in range(11)]
    q_cpo = StockQuote(code="300308", name="海外光模块测试", price=12.0, prev_close=11.5, pct_chg=4.35, amount_yi=40.0, turnover_pct=9.0)
    tr_cpo = assess_tradeability(
        quote=q_cpo,
        daily_bars=bars,
        sentiment=sent,
        theme_heat=by_id["ai"],
        tech=TechnicalMetrics(above_vwap_ratio=0.82, pullback_from_high_pct=0.8, bias_ma5_pct=4.0),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=68.0),
        buy_strategy="趋势中军低吸",
        buyable=True,
        zt_item=None,
        zb_item=None,
        score_breakdown=ScoreBreakdown(popularity_score=80.0, rally_score=80.0, dragon_status_score=78.0, composite_score=79.0),
        theme_reliability_score=cpo_sc,
        theme_reliability_label=cpo_lbl,
    )
    assert tr_cpo.verdict != "优选可做"
    assert "宏观" in tr_cpo.summary or "逆风" in tr_cpo.position_cap


def test_layered_regulatory_redline_control_zone_for_intact_dipping_dragon() -> None:
    """Established dipping dragon at +91% 10d dev gets 控异动敏感 (<=10% dip) while chasing or >=98% stays 红线警戒/建议放弃."""
    sent = MarketSentiment(
        score=66.0, stage="发酵期", position_advice="5成", summary="",
        zt_count=70, zb_count=12, dt_count=2, broken_rate_pct=14.6, max_lbc=6,
        yzt_avg_premium_pct=2.2, yzt_win_rate_pct=70.0, promotion_rate_pct=20.0,
        height_regime="空间打开(6板)", regulation_env="中性可控", liquidity_regime="充裕增量",
    )
    # 10d gain ~ +91% (1.067^10 - 1 = 91.27%)
    bars_91 = [
        DailyBar(date=f"2026-11-{10 + i:02d}", open=10.0 * (1.067 ** i), close=10.0 * (1.067 ** i), high=10.2 * (1.067 ** i), low=9.8 * (1.067 ** i), volume_hands=400000)
        for i in range(11)
    ]
    p_91 = round(bars_91[-1].close, 2)
    q_dip = StockQuote(code="000158", name="控异动真龙", price=p_91, prev_close=round(p_91 * 1.015, 2), pct_chg=-1.48, amount_yi=55.0, turnover_pct=16.0)
    sc_dragon = ScoreBreakdown(popularity_score=92.0, rally_score=84.0, dragon_status_score=91.0, composite_score=88.0)

    # 1. Non-relay dip on established dragon at +91% -> 控异动敏感 + 谨慎试错 (NOT blanket 建议放弃!)
    tr_dip = assess_tradeability(
        quote=q_dip,
        daily_bars=bars_91,
        sentiment=sent,
        theme_heat=ThemeHeat(theme_id="huawei", theme_name="华为生态", is_mainline=True, zt_count=8, strong_count=18),
        tech=TechnicalMetrics(ma5=round(p_91 * 0.97, 2), ma10=round(p_91 * 0.88, 2), above_vwap_ratio=0.65, pullback_from_high_pct=1.8, bias_ma5_pct=3.1),
        volume_profile=VolumeProfile(volume_grade="平量承接", up_vol_ratio_pct=55.0),
        buy_strategy="真龙分歧低吸",
        buyable=True,
        zt_item=None,
        zb_item=None,
        score_breakdown=sc_dragon,
        theme_rank=1,
        theme_position_label="题材龙一 · 空间身位",
    )
    assert tr_dip.regulation_risk == "控异动敏感"
    assert tr_dip.verdict == "谨慎试错"
    assert "≤ 10%" in tr_dip.position_cap

    # 2. Chasing/relaying the SAME +91% stock -> strict 红线警戒 + 建议放弃!
    tr_chase = assess_tradeability(
        quote=q_dip.model_copy(update={"pct_chg": 9.98}),
        daily_bars=bars_91,
        sentiment=sent,
        theme_heat=ThemeHeat(theme_id="huawei", theme_name="华为生态", is_mainline=True, zt_count=8, strong_count=18),
        tech=TechnicalMetrics(ma5=round(p_91 * 0.97, 2), ma10=round(p_91 * 0.88, 2), above_vwap_ratio=0.80, pullback_from_high_pct=0.5, bias_ma5_pct=3.1),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=65.0),
        buy_strategy="次日换手接力",
        buyable=True,
        zt_item=LimitPoolItem(code="000158", name="控异动真龙", pool_type="ZT", limit_up_days=4),
        zb_item=None,
        score_breakdown=sc_dragon,
        theme_rank=1,
        theme_position_label="题材龙一 · 空间身位",
    )
    assert tr_chase.regulation_risk == "红线警戒"
    assert tr_chase.verdict == "建议放弃"

    # 3. Crossing >= 98% hard exchange ceiling -> strict 红线警戒 + 建议放弃 even on dip!
    bars_102 = [
        DailyBar(date=f"2026-11-{10 + i:02d}", open=10.0 * (1.073 ** i), close=10.0 * (1.073 ** i), high=10.2 * (1.073 ** i), low=9.8 * (1.073 ** i), volume_hands=400000)
        for i in range(11)
    ]
    p_102 = round(bars_102[-1].close, 2)
    tr_hard = assess_tradeability(
        quote=q_dip.model_copy(update={"price": p_102, "prev_close": round(p_102 * 1.01, 2), "pct_chg": -1.0}),
        daily_bars=bars_102,
        sentiment=sent,
        theme_heat=ThemeHeat(theme_id="huawei", theme_name="华为生态", is_mainline=True, zt_count=8, strong_count=18),
        tech=TechnicalMetrics(ma5=round(p_102 * 0.97, 2), ma10=round(p_102 * 0.88, 2), above_vwap_ratio=0.65, pullback_from_high_pct=1.8, bias_ma5_pct=3.1),
        volume_profile=VolumeProfile(volume_grade="平量承接", up_vol_ratio_pct=55.0),
        buy_strategy="真龙分歧低吸",
        buyable=True,
        zt_item=None,
        zb_item=None,
        score_breakdown=sc_dragon,
        theme_rank=1,
        theme_position_label="题材龙一 · 空间身位",
    )
    assert tr_hard.regulation_risk == "红线警戒"
    assert tr_hard.verdict == "建议放弃"


def _build_cand(
    code: str,
    name: str,
    *,
    theme_id: str = "huawei",
    theme_pos: str = "题材龙一 · 空间身位",
    ds: float = 88.0,
    verdict: str = "优选可做",
    tier: str = "S级核心焦点",
    reg_risk: str = "监管安全",
    buyable: bool = True,
    is_limit_up: bool = False,
    price: float = 30.0,
    pct_chg: float = 2.0,
) -> StockCandidate:
    return StockCandidate(
        code=code,
        name=name,
        board=BoardType.MAIN,
        board_label="主板 10%",
        industry="半导体",
        price=price,
        pct_chg=pct_chg,
        amount_yi=35.0,
        est_amount_yi=40.0,
        turnover_pct=12.0,
        float_mv_yi=260.0,
        is_limit_up=is_limit_up,
        limit_up_days=3 if is_limit_up else 0,
        seal_amount_yi=3.2 if is_limit_up else 0.0,
        primary_theme_id=theme_id,
        primary_theme_name="华为生态" if theme_id == "huawei" else "AI人工智能",
        theme_position_label=theme_pos,
        leader_role="板块风向标" if (is_limit_up and not buyable) else "双料核心龙",
        buyable=buyable,
        buy_strategy="情绪风向标" if not buyable else "真龙分歧低吸",
        key_levels=KeyLevels(support_vwap=round(price * 0.99, 2), support_ma5=round(price * 0.96, 2), support_ma10=round(price * 0.92, 2), resistance_high=round(price * 1.08, 2), stop_loss_ref=round(price * 0.94, 2)),
        score=ScoreBreakdown(dragon_status_score=ds, composite_score=ds - 2.0, popularity_score=80.0, rally_score=80.0),
        tech=TechnicalMetrics(ma5=round(price * 0.96, 2), ma10=round(price * 0.92, 2), vwap=round(price * 0.99, 2), bias_ma5_pct=4.1),
        volume_profile=VolumeProfile(today_amount_yi=35.0, avg_5d_amount_yi=32.0, next_auction_min_yi=1.6, next_auction_max_yi=3.8),
        tradeability=TradeabilityAssessment(win_rate_score=82.0, verdict=verdict, regulation_risk=reg_risk, dev_10d_pct=91.0 if reg_risk == "控异动敏感" else 35.0, theme_position_label=theme_pos, risk_reward_ratio=2.0),
        execution_playbook=ExecutionPlaybook(priority_tier=tier, buy_zone_low=round(price * 0.97, 2), buy_zone_high=round(price * 1.01, 2), take_profit_price=round(price * 1.09, 2), hard_stop_price=round(price * 0.94, 2), risk_reward_ratio=2.0),
        supply_chain_tag="国产自主可控链",
        theme_reliability_score=84.0,
        theme_reliability_label="🟢 硬逻辑顺风",
    )


def test_dragon_first_anti_filler_gating_and_roadmaps() -> None:
    """Core dragons rank first & take 今日主攻; valid dragon-2 substitute is capped <=10%; weak filler is eliminated; sealed dragons get roadmaps."""
    sealed_king = _build_cand("002268", "封板总龙", ds=95.0, verdict="仅作情绪锚", tier="情绪风向标", buyable=False, is_limit_up=True, pct_chg=10.0)
    dip_king = _build_cand("688629", "分歧真龙", ds=89.0, verdict="优选可做", tier="S级核心焦点", buyable=True, pct_chg=-2.2)
    ctrl_king = _build_cand("000158", "控异动真龙", ds=92.0, verdict="谨慎试错", tier="B级轻仓试错", reg_risk="控异动敏感", buyable=True, pct_chg=-1.1)
    valid_sub = _build_cand("600100", "同主线龙二", ds=70.0, theme_pos="核心前排(龙二)", verdict="优选可做", tier="A级优选执行", buyable=True, pct_chg=2.5)
    weak_filler = _build_cand("600999", "低辨识度补涨", ds=58.0, theme_pos="核心前排(龙三)", verdict="谨慎试错", tier="B级轻仓试错", buyable=True, pct_chg=1.2)

    sent = MarketSentiment(
        score=66.0, stage="发酵期", position_advice="5成", summary="发酵",
        action_gate=MarketActionGate(gate_level="积极进攻", gate_color="green", max_total_position_pct=60),
    )
    report = ScanReport(
        report_id="20261209_midday_113000",
        generated_at="2026-12-09 11:30:00",
        trade_date="2026-12-09",
        session=SessionType.MIDDAY,
        session_label="午盘扫描 (11:30)",
        data_source="mock",
        sentiment=sent,
        themes=[ThemeHeat(theme_id="huawei", theme_name="华为生态", heat_score=78.0, is_mainline=True, zt_count=6)],
        core_dragons=[sealed_king.model_copy(deep=True), ctrl_king.model_copy(deep=True), dip_king.model_copy(deep=True)],
        buyable_picks=[weak_filler, valid_sub, ctrl_king, dip_king],
        benchmarks=[sealed_king.model_copy(deep=True)],
    )
    reconcile_unified_identity_and_t1_action(report)

    # Buyable picks order MUST place core dragons ahead of substitutes and weak fillers!
    assert [c.code for c in report.buyable_picks[:2]] == ["688629", "000158"]
    by_code = {c.code: c for c in report.buyable_picks}

    assert by_code["688629"].dragon_buy_tier == "👑 共识真龙·当下可买"
    assert by_code["688629"].t1_action == "🔥 今日主攻"

    assert by_code["000158"].dragon_buy_tier == "👑 共识真龙·当下可买"
    assert by_code["000158"].t1_action == "🎯 等回踩低吸"
    assert by_code["000158"].intraday_status == "⚠️ 控异动区·仅低吸"
    assert "控异动" in by_code["000158"].dragon_roadmap

    # Valid mainline dragon-2 substitute is explicitly tagged & capped <=10%, never steals 🔥 今日主攻!
    assert by_code["600100"].dragon_buy_tier == "🔁 同主线核心替补(轻仓)"
    assert by_code["600100"].t1_action == "🎯 等回踩低吸"
    assert "≤ 10%" in by_code["600100"].tradeability.position_cap

    # Weak non-core filler is rejected as anti-filler!
    assert by_code["600999"].dragon_buy_tier == "🚫 非真龙跟风(不凑数)"
    assert by_code["600999"].t1_action == "🚫 淘汰回避"

    # Sealed core dragon in core_dragons gets explicit why_not_buy_now + 3-path dragon_roadmap!
    sealed_out = next(c for c in report.core_dragons if c.code == "002268")
    assert sealed_out.dragon_buy_tier == "👑 共识真龙·等待买点"
    assert "封板" in sealed_out.why_not_buy_now
    assert "回封" in sealed_out.dragon_roadmap and "弱转强" in sealed_out.dragon_roadmap and "MA5" in sealed_out.dragon_roadmap

    # During Climax (高潮期), even valid substitutes MUST be banned so user never chases laggard catch-up!
    report_climax = report.model_copy(deep=True)
    report_climax.sentiment.stage = "高潮期"
    reconcile_unified_identity_and_t1_action(report_climax)
    sub_climax = next(c for c in report_climax.buyable_picks if c.code == "600100")
    assert sub_climax.t1_action == "🚫 淘汰回避"
    assert sub_climax.dragon_buy_tier == "🚫 非真龙跟风(不凑数)"


def test_macro_backdrop_endpoints_and_llm_theme_reliability_persistence(tmp_path: Path) -> None:
    """GET/POST /api/stock/macro-backdrop persists backdrop & /api/stock/ai-catalyst saves LLM theme reliability cache."""
    cfg = load_config(overrides={"app": {"db_path": str(tmp_path / "rel.db"), "reports_dir": str(tmp_path / "reports")}})
    app = create_app(cfg)
    client = TestClient(app)

    # 1. Save chip_sanction_domestic backdrop via API
    r_get0 = client.get("/api/stock/macro-backdrop")
    assert r_get0.status_code == 200
    assert r_get0.json()["preset"] == "auto"

    r_post = client.post(
        "/api/stock/macro-backdrop",
        json={"preset": "chip_sanction_domestic", "custom_note": "美对华芯片封锁升级，强华为国产替代、弱海外CPO"},
    )
    assert r_post.status_code == 200
    assert r_post.json()["ok"] is True

    # 2. Scan picks up saved macro backdrop and populates theme reliability & supply-chain tags
    r_scan = client.post("/api/scan", json={"session": "close", "source": "mock", "export_files": False})
    assert r_scan.status_code == 200
    rep = r_scan.json()["report"]
    assert "芯片封锁" in rep["macro_backdrop_summary"]
    themes_by_id = {t["theme_id"]: t for t in rep["themes"]}
    assert themes_by_id["huawei"]["reliability_score"] > themes_by_id["ai"]["reliability_score"]
    assert all(c["dragon_roadmap"] for c in rep["core_dragons"])

    # 3. Configure LLM and mock /api/stock/ai-catalyst returning theme_reliability_verdicts + subchain_bias
    client.post(
        "/api/ai/config",
        json={"enabled": True, "provider": "deepseek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": "sk-test-rel"},
    )
    fake_llm_payload = {
        "market_catalyst_verdict": "国产替代与华为生态顺风共振，优先聚焦前排真龙分歧低吸。",
        "mainline_sustainability": "中期强主线",
        "macro_environment_summary": "美芯片封锁倒逼国内自主可控加速，海外CPO链情绪承压。",
        "theme_reliability_verdicts": [
            {"theme_id": "huawei", "reliability_score": 92, "stance": "强顺风", "reason": "昇腾与鸿蒙替代加速"},
            {"theme_id": "domestic_sub", "reliability_score": 90, "stance": "强顺风", "reason": "国产芯片与设备政策确定性高"},
            {"theme_id": "ai", "reliability_score": 52, "stance": "结构分化", "reason": "内部剧烈分化，国产算力强而海外CPO弱"},
            {"theme_id": "frontier_tech", "reliability_score": 60, "stance": "景气顺风", "reason": "机器人与商业航天政策催化"},
        ],
        "subchain_bias": {
            "domestic_core": 12,
            "overseas_cpo": -14,
            "domestic_ai": 4,
            "frontier": 2,
            "note": "国产自主可控与华为链强顺风，海外CPO光模块链逆风承压",
        },
        "key_risks": ["谨防高潮追后排跟风", "警惕海外算力映射链受出口管制消息冲击"],
        "t1_final_picks": [],
        "t1_skip_reasons": ["只做共识真龙分歧低吸"],
        "t1_next_day_plan": "次日冲高兑现一半，破止损位无条件认错。",
        "stock_verdicts": [],
    }
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "choices": [{"message": {"content": json.dumps(fake_llm_payload, ensure_ascii=False)}}]
    }
    with patch("ashare_hunter.ai.stock_catalyst_analyst.requests.post", return_value=mock_resp):
        r_ai = client.post("/api/stock/ai-catalyst", json={"report_id": rep["report_id"], "force_refresh": True})
    assert r_ai.status_code == 200
    body = r_ai.json()
    assert body["brief"]["mode"] == "llm"
    assert "芯片封锁" in body["brief"]["macro_environment_summary"]
    assert body["brief"]["subchain_bias"]["overseas_cpo"] == -14.0

    # Confirm LLM theme macro cache persisted in SQLite
    r_get1 = client.get("/api/stock/macro-backdrop")
    assert r_get1.json()["llm_macro_cache"] is not None
    assert r_get1.json()["llm_macro_cache"]["subchain_bias"]["domestic_core"] == 12.0


def test_overextended_core_dragon_preserved_and_take_profit_above_buy_zone() -> None:
    """Overextended/climax-tail dragons stay in core_dragons (not 逻辑证伪警示) and buy_zone_high < take_profit_price."""
    from ashare_hunter.ai.stock_catalyst_analyst import analyze_stock_dragon_catalysts, apply_dragon_brief_to_report
    from ashare_hunter.config import LlmConfig
    from ashare_hunter.engine.buy_planner import build_execution_playbook

    # 1. Playbook invariant when 60d overhead sits only +2% above current price
    q = StockQuote(
        code="688820",
        name="盛合晶微",
        board=BoardType.STAR,
        price=155.6,
        pre_close=156.87,
        open_price=155.0,
        high=158.0,
        low=153.5,
        pct_chg=-0.81,
        amount_yi=55.0,
        turnover_pct=11.0,
        float_mv_yi=320.0,
    )
    tech = TechnicalMetrics(
        ma5=152.0,
        ma10=140.0,
        vwap=156.0,
        bias_ma5_pct=2.3,
        ret_10d_pct=66.0,
        ret_20d_pct=78.0,
        overhead_resistance_60d=158.5,
    )
    sc = ScoreBreakdown(dragon_status_score=88.5, composite_score=82.0, popularity_score=84.0, rally_score=85.0)
    tr = TradeabilityAssessment(
        verdict="谨慎试错",
        win_rate_score=69.0,
        position_cap="单票 ≤ 10%",
        regulation_risk="异动临近",
        dev_10d_pct=66.7,
    )
    pb = build_execution_playbook(
        quote=q,
        session=SessionType.MIDDAY,
        score=sc,
        tech=tech,
        tradeability=tr,
        key_levels=KeyLevels(support_vwap=156.0, support_ma5=152.0, support_ma10=140.0, resistance_high=160.0, stop_loss_ref=144.4),
        vp=VolumeProfile(today_amount_yi=55.0, afternoon_target_yi=35.0),
        buyable=True,
        buy_strategy="均线分歧低吸",
        leader_role="双料核心龙",
    )
    assert pb.buy_zone_low <= pb.buy_zone_high < pb.take_profit_price

    # 2. Climax-tail / 建议放弃 core dragon stays in core_dragons with wait roadmap, not 逻辑证伪警示
    sent = MarketSentiment(
        score=66.0, stage="发酵期", position_advice="5成", summary="发酵",
        action_gate=MarketActionGate(gate_level="积极进攻", gate_color="green", max_total_position_pct=60),
    )
    themes = [ThemeHeat(theme_id="huawei", theme_name="华为生态", heat_score=85.0, is_mainline=True, zt_count=7)]
    climax_dragon = _build_cand(
        "000158", "常山北明", ds=86.0, verdict="建议放弃", tier="真龙观察(不追)", buyable=False, pct_chg=8.5
    )
    climax_dragon.lifecycle_stage = "⚡ 一致加速鱼尾(只持不追)"
    buyable_dragon = _build_cand(
        "300339", "润和软件", ds=83.0, verdict="优选可做", tier="A级优选执行", buyable=True, pct_chg=1.2
    )
    rep = ScanReport(
        report_id="r_preserve",
        generated_at="2026-12-09 11:30:00",
        trade_date="2026-12-09",
        session=SessionType.MIDDAY,
        session_label="午盘扫描",
        data_source="mock",
        sentiment=sent,
        themes=themes,
        core_dragons=[climax_dragon.model_copy(deep=True), buyable_dragon.model_copy(deep=True)],
        buyable_picks=[buyable_dragon],
        benchmarks=[climax_dragon.model_copy(deep=True)],
    )
    brief = analyze_stock_dragon_catalysts(report=rep, llm_cfg=LlmConfig(enabled=False), news_items=[])
    apply_dragon_brief_to_report(rep, brief)
    reconcile_unified_identity_and_t1_action(rep)

    core_map = {c.code: c for c in rep.core_dragons}
    assert "000158" in core_map
    assert core_map["000158"].catalyst_grade != "逻辑证伪警示"
    assert core_map["000158"].dragon_buy_tier == "👑 共识真龙·等待买点"
    assert "一致加速鱼尾" in core_map["000158"].why_not_buy_now
    assert "MA5" in core_map["000158"].dragon_roadmap
    assert "已入买区" not in core_map["000158"].dragon_roadmap


def test_roadmap_tradeability_check_label_no_crash_and_theme_co_dragons() -> None:
    """Regression: TradeabilityCheck uses .label (never .name), and ThemeHeat summarizes 2-4 co-leading dragons per reliable theme."""
    from ashare_hunter.models import TradeabilityCheck

    # 1. Dragon hitting branch #5.5 (verdict=建议放弃, not limit-up/climax/red-line) WITH real TradeabilityCheck entries
    blocked_dragon = _build_cand(
        "600701", "赔率暂缺龙", ds=81.0, verdict="建议放弃", tier="放弃观望", buyable=True, pct_chg=5.8
    )
    blocked_dragon.tradeability.checks = [
        TradeabilityCheck(label="盈亏比校验", status="fail", detail="上方60日套牢峰近，盈亏比仅0.7x", impact=-12.0),
    ]
    sealed_co1 = _build_cand(
        "002268", "封板共进龙1", ds=90.0, verdict="仅作情绪锚", tier="情绪风向标", buyable=False, is_limit_up=True, pct_chg=10.0
    )
    buyable_co2 = _build_cand(
        "688629", "低吸共进龙2", ds=85.0, theme_pos="核心前排(龙二)", verdict="优选可做", tier="A级优选执行", buyable=True, pct_chg=-1.5
    )
    buyable_co3 = _build_cand(
        "688820", "回踩共进龙3", ds=82.0, theme_pos="核心前排(龙三)", verdict="谨慎试错", tier="B级轻仓试错", buyable=True, pct_chg=-0.6
    )

    sent = MarketSentiment(
        score=68.0, stage="发酵期", position_advice="5成", summary="发酵",
        action_gate=MarketActionGate(gate_level="积极进攻", gate_color="green", max_total_position_pct=60),
    )
    themes = [
        ThemeHeat(
            theme_id="huawei",
            theme_name="华为生态",
            heat_score=86.0,
            reliability_score=92.0,
            reliability_grade="🟢 强顺风硬主线",
            is_mainline=True,
            zt_count=6,
        ),
    ]
    rep = ScanReport(
        report_id="r_codragons",
        generated_at="2026-12-09 11:30:00",
        trade_date="2026-12-09",
        session=SessionType.MIDDAY,
        session_label="午盘扫描",
        data_source="mock",
        sentiment=sent,
        themes=themes,
        core_dragons=[
            sealed_co1.model_copy(deep=True),
            buyable_co2.model_copy(deep=True),
            buyable_co3.model_copy(deep=True),
            blocked_dragon.model_copy(deep=True),
        ],
        buyable_picks=[buyable_co2, buyable_co3, blocked_dragon],
        benchmarks=[sealed_co1.model_copy(deep=True)],
    )
    reconcile_unified_identity_and_t1_action(rep)

    # Confirm zero crash and exact .label detail in why_not_buy_now
    by_code = {c.code: c for c in rep.core_dragons}
    assert "盈亏比校验" in by_code["600701"].why_not_buy_now
    assert "已入买区" not in by_code["600701"].dragon_roadmap

    # Confirm co-leading dragons #2 and #3 in reliable theme both get 👑 主线共进龙 & 👑 共识真龙·当下可买
    assert by_code["688629"].unified_identity == "👑 主线共进龙"
    assert by_code["688629"].dragon_buy_tier == "👑 共识真龙·当下可买"
    assert by_code["688629"].t1_action == "🔥 今日主攻"
    assert by_code["688820"].dragon_buy_tier == "👑 共识真龙·当下可买"
    assert by_code["688820"].t1_action == "🎯 等回踩低吸"

    # Confirm ThemeHeat summarizes the multi-dragon echelon cleanly
    hw = rep.themes[0]
    assert hw.co_dragon_count == 4
    assert hw.buyable_dragon_count == 2
    assert any("低吸共进龙2" in x and "主攻" in x for x in hw.core_dragon_names)
    assert any("封板共进龙1" in x for x in hw.core_dragon_names)


