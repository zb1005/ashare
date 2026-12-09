from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ashare_hunter.ai.stock_catalyst_analyst import (
    analyze_stock_dragon_catalysts,
    apply_dragon_brief_to_report,
)
from ashare_hunter.config import LlmConfig, load_config
from ashare_hunter.data.mock_provider import MockMarketDataProvider
from ashare_hunter.engine.buy_planner import plan_trade_action
from ashare_hunter.engine.scanner import (
    TechLeaderScanner,
    apply_daily_focus_lock_to_report,
    reconcile_unified_identity_and_t1_action,
)
from ashare_hunter.engine.technicals import estimate_stock_intraday_vol_scale
from ashare_hunter.models import (
    BoardType,
    DragonTigerInfo,
    ExecutionPlaybook,
    MarketActionGate,
    MarketSentiment,
    MinuteBar,
    ScanReport,
    ScoreBreakdown,
    SessionType,
    StockCandidate,
    StockQuote,
    TechnicalMetrics,
    TradeabilityAssessment,
)
from ashare_hunter.storage.cache_db import HunterDatabase
from ashare_hunter.web.app import create_app


def _make_cand(
    code: str,
    name: str,
    *,
    industry: str = "半导体",
    board: BoardType = BoardType.MAIN,
    price: float = 20.0,
    pct_chg: float = 4.5,
    theme_pos: str = "题材龙一·空间身位",
    leader_role: str = "领涨龙",
    verdict: str = "优选可做",
    tier: str = "S级核心焦点",
    win_rate: float = 82.0,
    dragon_status: float = 84.0,
    composite: float = 80.0,
    landmine_flags: list[str] | None = None,
    lhb: DragonTigerInfo | None = None,
    lifecycle: str = "🔥 换手发酵主升",
    buyable: bool = True,
) -> StockCandidate:
    return StockCandidate(
        code=code,
        name=name,
        board=board,
        board_label="主板 10%" if board == BoardType.MAIN else "创业板 20%",
        industry=industry,
        price=price,
        pct_chg=pct_chg,
        amount_yi=18.0,
        est_amount_yi=18.0,
        turnover_pct=11.0,
        float_mv_yi=150.0,
        primary_theme_id="ai",
        primary_theme_name="人工智能 / 算力",
        theme_position_label=theme_pos,
        leader_role=leader_role,
        buyable=buyable,
        buy_strategy="均线分歧低吸",
        lifecycle_stage=lifecycle,
        dragon_tiger=lhb,
        score=ScoreBreakdown(
            dragon_status_score=dragon_status,
            composite_score=composite,
            popularity_score=78.0,
            rally_score=76.0,
        ),
        tradeability=TradeabilityAssessment(
            win_rate_score=win_rate,
            verdict=verdict,
            theme_position_label=theme_pos,
            lifecycle_stage=lifecycle,
            landmine_flags=list(landmine_flags or []),
            lhb_verdict=lhb.seat_verdict if lhb else "",
            risk_reward_ratio=2.1,
        ),
        execution_playbook=ExecutionPlaybook(
            priority_tier=tier,
            action_verb="核心低吸",
            buy_zone_low=round(price * 0.98, 2),
            buy_zone_high=round(price * 1.01, 2),
            take_profit_price=round(price * 1.08, 2),
            hard_stop_price=round(price * 0.95, 2),
            risk_reward_ratio=2.1,
        ),
    )


def _make_report(picks: list[StockCandidate], *, gate_color: str = "green", session: SessionType = SessionType.CLOSE) -> ScanReport:
    sent = MarketSentiment(
        score=68.0 if gate_color == "green" else 22.0,
        stage="发酵期" if gate_color == "green" else "退潮期",
        position_advice="控仓执行",
        summary="测试快照",
        action_gate=MarketActionGate(
            gate_level="积极进攻" if gate_color == "green" else "空仓防守",
            gate_color=gate_color,
            max_total_position_pct=60 if gate_color == "green" else 0,
            headline="测试总闸",
            execution_rule="测试纪律",
        ),
    )
    return ScanReport(
        report_id="20261208_close_150000",
        generated_at="2026-12-08 15:00:00",
        trade_date="2026-12-08",
        session=session,
        session_label="全天收盘复盘 (15:00)",
        data_source="mock",
        sentiment=sent,
        buyable_picks=picks,
    )


def test_single_source_of_truth_eliminates_contradictions_and_caps_attack_picks() -> None:
    """No 后排跟风+领涨龙, no 核心前排+蹭概念, boilerplate notice on LHB core isn't buzzword, and 今日主攻 <= 2."""
    lhb_good = DragonTigerInfo(
        trade_date="2026-12-08",
        net_buy_yi=1.85,
        seat_verdict="🟢 机构/游资锁仓共振",
        seat_summary="机构净买1.85亿",
    )
    # 1. Core dragon with routine boilerplate clarification + LHB institutional lock -> MUST NOT become 蹭概念杂毛!
    core_dragon_1 = _make_cand(
        "600001", "算力真龙",
        industry="半导体",
        theme_pos="题材龙一·空间身位",
        landmine_flags=["官方撇清/业务占比极小"],
        lhb=lhb_good,
        win_rate=86.0,
    )
    # 2. Second & third strong picks -> test strict 2-gun cap on 🔥 今日主攻
    core_dragon_2 = _make_cand("300002", "弹性先锋", board=BoardType.CHINEXT, theme_pos="题材龙一·20cm先锋", win_rate=84.0)
    core_dragon_3 = _make_cand("600003", "前排备选", theme_pos="核心前排", win_rate=81.0)
    # 3. Laggard stock that previously had contradictory leader_role="领涨龙"
    laggard = _make_cand("600004", "跟风小弟", theme_pos="后排跟风", leader_role="领涨龙", verdict="谨慎试错", tier="B级轻仓试错", win_rate=64.0)
    # 4. Non-tech buzzword collector that previously had theme_position_label="核心前排"
    buzzword = _make_cand("600005", "白酒蹭AI", industry="白酒", theme_pos="核心前排", leader_role="人气龙", verdict="谨慎试错", tier="B级轻仓试错", win_rate=66.0)

    report = _make_report([core_dragon_1, core_dragon_2, core_dragon_3, laggard, buzzword])
    brief = analyze_stock_dragon_catalysts(report=report, llm_cfg=LlmConfig(enabled=False), news_items=[])
    apply_dragon_brief_to_report(report, brief)
    reconcile_unified_identity_and_t1_action(report)

    by_code = {c.code: c for c in report.buyable_picks}

    # Core dragon with routine notice + LHB good stays 正宗核心真龙 & 👑 主线真龙
    assert by_code["600001"].catalyst_grade == "正宗核心真龙"
    assert by_code["600001"].unified_identity == "👑 主线真龙"
    assert by_code["600001"].t1_action == "🔥 今日主攻"

    # Strict 2-gun cap on 🔥 今日主攻: #1 and #2 get 🔥 今日主攻, #3 becomes 🎯 等回踩低吸
    attack_picks = [c for c in report.buyable_picks if c.t1_action == "🔥 今日主攻"]
    assert len(attack_picks) == 2
    assert by_code["600003"].t1_action == "🎯 等回踩低吸"

    # Contradiction #1 eliminated: 后排跟风 never displays 领涨龙
    assert by_code["600004"].unified_identity == "🚫 后排跟风"
    assert by_code["600004"].leader_role == "后排跟风"
    assert by_code["600004"].t1_action == "🚫 淘汰回避"

    # Contradiction #2 eliminated: 白酒蹭AI demotes theme_position_label & leader_role cleanly
    assert by_code["600005"].catalyst_grade == "蹭概念边缘杂毛"
    assert by_code["600005"].unified_identity == "🚫 蹭概念杂毛"
    assert by_code["600005"].theme_position_label == "蹭概念(淘汰)"
    assert by_code["600005"].leader_role == "蹭概念杂毛"
    assert by_code["600005"].t1_action == "🚫 淘汰回避"

    # On Red Gate, 🔥 今日主攻 MUST be 0!
    red_report = _make_report([_make_cand("600010", "红灯核心", win_rate=85.0)], gate_color="red")
    reconcile_unified_identity_and_t1_action(red_report)
    assert all(c.t1_action != "🔥 今日主攻" for c in red_report.buyable_picks)
    assert red_report.stats["t1_attack_count"] == 0


def test_daily_focus_lock_prevents_intraday_jitter_and_allows_decisive_takeover(tmp_path: Path) -> None:
    """TOP 3 stays locked on minor wiggles, replaces on breakdown or >= +10 score takeover."""
    db = HunterDatabase(tmp_path / "lock_test.db")

    # Scan 1: A, B, C lock into TOP 3
    a1 = _make_cand("600001", "核心A", dragon_status=82.0, composite=80.0, win_rate=80.0)
    b1 = _make_cand("600002", "核心B", dragon_status=80.0, composite=78.0, win_rate=78.0)
    c1 = _make_cand("600003", "核心C", dragon_status=78.0, composite=76.0, win_rate=76.0)
    d1 = _make_cand("600004", "备选D", dragon_status=75.0, composite=74.0, win_rate=74.0, verdict="谨慎试错", tier="B级轻仓试错")
    rep1 = _make_report([a1, b1, c1, d1])
    reconcile_unified_identity_and_t1_action(rep1)
    apply_daily_focus_lock_to_report(rep1, db, master_scores={"600001": 82.0, "600002": 79.0, "600003": 76.0, "600004": 73.0})
    assert rep1.locked_focus_codes == ["600001", "600002", "600003"]

    # Scan 2: D wiggles up by +3 points above C (not >= +10!) -> A, B, C MUST stay locked!
    a2 = _make_cand("600001", "核心A", dragon_status=81.0, composite=79.0, win_rate=79.0)
    b2 = _make_cand("600002", "核心B", dragon_status=79.0, composite=77.0, win_rate=77.0)
    c2 = _make_cand("600003", "核心C", dragon_status=76.0, composite=74.0, win_rate=74.0, verdict="谨慎试错", tier="B级轻仓试错")
    d2 = _make_cand("600004", "备选D", dragon_status=79.0, composite=78.0, win_rate=76.0, verdict="谨慎试错", tier="B级轻仓试错")
    rep2 = _make_report([d2, a2, b2, c2])
    reconcile_unified_identity_and_t1_action(rep2)
    apply_daily_focus_lock_to_report(rep2, db, master_scores={"600001": 81.0, "600002": 78.0, "600003": 75.0, "600004": 78.0})
    assert rep2.locked_focus_codes == ["600001", "600002", "600003"]
    assert [c.code for c in rep2.buyable_picks[:3]] == ["600001", "600002", "600003"]

    # Scan 3: E surges decisively (+14 points over C) -> E cleanly takes over C's slot with 强势接棒 note!
    e3 = _make_cand("600005", "新龙E", dragon_status=92.0, composite=90.0, win_rate=88.0)
    rep3 = _make_report([e3, a2, b2, c2])
    reconcile_unified_identity_and_t1_action(rep3)
    apply_daily_focus_lock_to_report(rep3, db, master_scores={"600001": 81.0, "600002": 78.0, "600003": 75.0, "600005": 91.0})
    assert "600005" in rep3.locked_focus_codes
    e_cand = next(c for c in rep3.buyable_picks if c.code == "600005")
    assert e_cand.focus_locked is True
    assert "强势接棒" in e_cand.focus_lock_note


def test_tail_session_golden_confirm_vs_ambush_trap_and_u_curve_scaler() -> None:
    """TAIL (14:30) rewards full-day VWAP endurance, rejects late-day ambush traps, and U-curve scales intraday bars."""
    cfg = load_config()
    sent = MarketSentiment(score=65.0, stage="发酵期", position_advice="正常", summary="ok")
    sc = ScoreBreakdown(dragon_status_score=80.0, composite_score=78.0, popularity_score=76.0, rally_score=77.0)

    # 1. Golden T+1 Tail Confirmation: strong all day above VWAP, small pullback
    q_good = StockQuote(code="600100", name="稳健真龙", price=25.0, prev_close=24.0, open_price=24.2, high=25.4, low=24.1, pct_chg=4.17, amount_yi=22.0, turnover_pct=9.5, float_mv_yi=200.0)
    tech_good = TechnicalMetrics(vwap=24.7, vwap_diff_pct=1.21, above_vwap_ratio=0.82, pullback_from_high_pct=1.57, late_momentum_pct=0.8, ma5=23.9, ma10=23.0, ma20=21.8, is_ma_bullish=True)
    dec_good = plan_trade_action(quote=q_good, session=SessionType.TAIL, config=cfg, sentiment=sent, score=sc, tech=tech_good, zt_item=None, zb_item=None)
    assert dec_good.buyable is True
    assert dec_good.buy_strategy == "尾盘T+1确认"

    # 2. Classic A-share Late-Day Ambush Trap: weak underwater all day (above_vwap_ratio=0.22), sudden +5.8% spike at 14:30
    q_trap = StockQuote(code="600101", name="尾盘偷袭股", price=15.8, prev_close=15.0, open_price=14.9, high=15.9, low=14.5, pct_chg=5.33, amount_yi=10.0, turnover_pct=12.0, float_mv_yi=80.0)
    tech_trap = TechnicalMetrics(vwap=15.1, vwap_diff_pct=4.6, above_vwap_ratio=0.22, pullback_from_high_pct=0.6, late_momentum_pct=5.8, ma5=14.9)
    dec_trap = plan_trade_action(quote=q_trap, session=SessionType.TAIL, config=cfg, sentiment=sent, score=sc, tech=tech_trap, zt_item=None, zb_item=None)
    assert dec_trap.buyable is False
    assert dec_trap.buy_strategy == "尾盘偷袭诱多避雷"

    # 3. U-curve intraday volume scaler: 10:00 (~26% cum vol -> ~3.85x), 11:30 (~58% -> ~1.72x), 14:30 (~88% -> ~1.14x), 15:00 -> 1.0x
    s_1000 = estimate_stock_intraday_vol_scale(q_good, [MinuteBar(time="1000", price=25.0)], SessionType.MIDDAY, default_scale=1.7)
    s_1130 = estimate_stock_intraday_vol_scale(q_good, [MinuteBar(time="1130", price=25.0)], SessionType.MIDDAY, default_scale=1.7)
    s_1430 = estimate_stock_intraday_vol_scale(q_good, [MinuteBar(time="1430", price=25.0)], SessionType.TAIL, default_scale=1.12)
    s_1500 = estimate_stock_intraday_vol_scale(q_good, [MinuteBar(time="1500", price=25.0)], SessionType.CLOSE, default_scale=1.0)
    assert 3.2 <= s_1000 <= 4.3
    assert 1.6 <= s_1130 <= 1.85
    assert 1.08 <= s_1430 <= 1.22
    assert s_1500 == 1.0


def test_ai_config_persists_per_provider_profiles_and_focus_lock_api(tmp_path: Path) -> None:
    """Switching DeepSeek -> Qwen -> DeepSeek preserves each provider's saved API key, base_url, and model; /api/stock/focus-lock works."""
    cfg = load_config()
    cfg.app.db_path = str(tmp_path / "web_t1.db")
    cfg.app.reports_dir = str(tmp_path / "reports")
    app = create_app(cfg)
    client = TestClient(app)

    # 1. Save DeepSeek config with custom model & key
    r1 = client.post("/api/ai/config", json={
        "enabled": True,
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-reasoner",
        "api_key": "sk-deepseek-secret-1111",
    })
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["active_llm"] is True
    assert d1["provider"] == "deepseek"
    assert d1["model"] == "deepseek-reasoner"
    assert d1["has_api_key"] is True

    # 2. Switch to Qwen and save Qwen's own key & model
    r2 = client.post("/api/ai/config", json={
        "enabled": True,
        "provider": "qwen",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-max",
        "api_key": "sk-qwen-secret-2222",
    })
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["provider"] == "qwen"
    assert d2["model"] == "qwen-max"
    assert d2["has_api_key"] is True
    assert d2["profiles"]["deepseek"]["model"] == "deepseek-reasoner"
    assert d2["profiles"]["deepseek"]["has_api_key"] is True

    # 3. Switch back to DeepSeek WITHOUT re-entering API key -> MUST automatically restore DeepSeek's key & model!
    r3 = client.post("/api/ai/config", json={
        "enabled": True,
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-reasoner",
        "api_key": "",
    })
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["provider"] == "deepseek"
    assert d3["active_llm"] is True
    assert d3["has_api_key"] is True
    assert "1111" in d3["api_key_masked"]
    # Qwen profile is STILL preserved in profiles map!
    assert d3["profiles"]["qwen"]["has_api_key"] is True
    assert "2222" in d3["profiles"]["qwen"]["api_key_masked"]

    # 4. Run mock TAIL scan via API and verify /api/stock/focus-lock pin/unpin/reset
    s_resp = client.post("/api/scan", json={"session": "tail", "source": "mock", "export_files": False})
    assert s_resp.status_code == 200
    rep = s_resp.json()["report"]
    assert rep["session"] == "tail"
    assert rep["t1_window_hint"]
    picks = rep["buyable_picks"]
    assert len(picks) >= 1

    target_code = picks[-1]["code"]
    p_resp = client.post("/api/stock/focus-lock", json={"report_id": rep["report_id"], "code": target_code, "action": "pin"})
    assert p_resp.status_code == 200
    p_data = p_resp.json()
    assert target_code in p_data["locked_focus_codes"]
    assert target_code in p_data["manual_codes"]
    assert p_data["report"]["buyable_picks"][0]["code"] == target_code
    assert "手动锁定" in p_data["report"]["buyable_picks"][0]["focus_lock_note"]

    # Unpin & reset
    u_resp = client.post("/api/stock/focus-lock", json={"report_id": rep["report_id"], "code": target_code, "action": "unpin"})
    assert u_resp.status_code == 200
    assert target_code not in u_resp.json()["manual_codes"]


def test_deepseek_flash_payload_disables_thinking_and_cleans_url(tmp_path: Path, monkeypatch) -> None:
    """DeepSeek V4.1 Flash defaults to thinking mode; payload must set reasoning_effort='none', json_object & clean URL."""
    from ashare_hunter.ai.llm_analyst import build_llm_chat_payload, parse_llm_json_response

    cfg_llm = LlmConfig(
        enabled=True,
        provider="deepseek",
        base_url="https://api.deepseek.com/v1/chat/completions",
        model="deepseek-flash",
        api_key="sk-test-flash",
    )
    endpoint, headers, payload, timeout = build_llm_chat_payload(
        cfg_llm,
        [{"role": "user", "content": "return json"}],
        max_tokens=1200,
    )
    assert endpoint == "https://api.deepseek.com/v1/chat/completions"
    assert headers["Authorization"] == "Bearer sk-test-flash"
    assert payload["model"] == "deepseek-flash"
    assert payload["reasoning_effort"] == "none"
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["max_tokens"] >= 4096
    assert timeout >= 40

    # Verify /api/ai/test endpoint returns clear ok=True when mocked API returns JSON
    class _FakeResp:
        status_code = 200
        text = '{"choices":[{"message":{"content":"{\\"status\\":\\"ok\\"}"}}]}'
        def raise_for_status(self) -> None:
            return None
        def json(self) -> dict:
            return {"choices": [{"message": {"content": '{"status":"ok"}'}, "finish_reason": "stop"}]}

    import requests as _req
    monkeypatch.setattr(_req, "post", lambda *a, **kw: _FakeResp())

    cfg = load_config()
    cfg.app.db_path = str(tmp_path / "ai_test.db")
    app = create_app(cfg)
    client = TestClient(app)
    client.post("/api/ai/config", json={
        "enabled": True,
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-flash",
        "api_key": "sk-test-flash",
    })
    t_resp = client.post("/api/ai/test")
    assert t_resp.status_code == 200
    td = t_resp.json()
    assert td["ok"] is True
    assert td["model"] == "deepseek-flash"

