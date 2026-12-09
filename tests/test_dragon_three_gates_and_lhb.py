from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from ashare_hunter.ai.stock_catalyst_analyst import (
    analyze_stock_dragon_catalysts,
    apply_dragon_brief_to_report,
)
from ashare_hunter.config import LlmConfig, load_config
from ashare_hunter.data.live_provider import LiveMarketDataProvider
from ashare_hunter.engine.buy_planner import build_execution_playbook, plan_trade_action
from ashare_hunter.engine.market_mood import build_market_action_gate, evaluate_market_sentiment
from ashare_hunter.engine.tradeability import RELAY_STRATEGIES, assess_tradeability, classify_dragon_lifecycle
from ashare_hunter.models import (
    BoardType,
    DailyBar,
    DragonTigerInfo,
    IndexQuote,
    KeyLevels,
    LimitPoolItem,
    MarketSentiment,
    MarketSnapshot,
    ScoreBreakdown,
    SessionType,
    StockQuote,
    TechnicalMetrics,
    ThemeHeat,
    VolumeProfile,
)
from ashare_hunter.storage.cache_db import HunterDatabase
from ashare_hunter.web.app import create_app


def test_gate1_high_board_nuclear_climax_and_electric_fan_action_gate() -> None:
    """Gate 1: High-board nuclear crash triggers Red Gate, climax blocks relay chasing, and electric-fan warns."""
    # 1. Yesterday's two 4-board/3-board high-boards nuclear-dump today (-9.8% / limit down) -> Red Gate!
    snap_nuc = MarketSnapshot(
        trade_date="2026-12-08",
        captured_at="2026-12-08 15:00:00",
        session=SessionType.CLOSE,
        indices=[IndexQuote(code="sh000001", name="上证指数", pct_chg=-0.4, amount_yi=6200.0),
                 IndexQuote(code="sz399001", name="深证成指", pct_chg=-0.9, amount_yi=7500.0),
                 IndexQuote(code="sz399006", name="创业板指", pct_chg=-1.4),
                 IndexQuote(code="sh000688", name="科创50", pct_chg=-1.6)],
        zt_pool=[LimitPoolItem(code=f"0000{i:02d}", name=f"首板{i}", pool_type="ZT", limit_up_days=1) for i in range(35)],
        zb_pool=[LimitPoolItem(code=f"0010{i:02d}", name=f"炸板{i}", pool_type="ZB") for i in range(18)],
        dt_pool=[
            LimitPoolItem(code="600111", name="高标核A", pool_type="DT", pct_chg=-10.0),
            LimitPoolItem(code="002222", name="高标核B", pool_type="DT", pct_chg=-9.9),
        ],
        yzt_pool=[
            LimitPoolItem(code="600111", name="高标核A", pool_type="YZT", yesterday_lbc=4, pct_chg=-10.0),
            LimitPoolItem(code="002222", name="高标核B", pool_type="YZT", yesterday_lbc=3, pct_chg=-8.5),
            LimitPoolItem(code="000333", name="昨首板C", pool_type="YZT", yesterday_lbc=1, pct_chg=-1.5),
        ],
    )
    sent_nuc = evaluate_market_sentiment(snap_nuc)
    assert sent_nuc.high_board_nuclear_count == 2
    assert sent_nuc.action_gate.gate_color == "red"
    assert sent_nuc.action_gate.gate_level == "空仓防守"
    assert sent_nuc.action_gate.allow_chase_relay is False
    assert sent_nuc.action_gate.max_total_position_pct <= 10

    # 2. Climax stage (情绪高潮期) -> Amber Gate with allow_chase_relay=False!
    sent_climax = MarketSentiment(
        score=80.0,
        stage="高潮期",
        position_advice="",
        summary="",
        zt_count=105,
        zb_count=12,
        dt_count=1,
        broken_rate_pct=10.3,
        max_lbc=6,
        yzt_avg_premium_pct=4.2,
        yzt_win_rate_pct=82.0,
        liquidity_regime="充裕增量",
    )
    gate_climax = build_market_action_gate(
        sentiment=sent_climax,
        themes=[ThemeHeat(theme_id="ai", theme_name="AI人工智能", heat_score=78.0, is_mainline=True, zt_count=12)],
    )
    assert gate_climax.gate_color == "amber"
    assert gate_climax.allow_chase_relay is False
    assert "高潮" in gate_climax.headline

    # 3. Electric-fan one-day rotation (昨日AI主线今天跌 -2.1% 跌出主线) -> Amber Gate + 一日游电风扇警示!
    sent_mid = MarketSentiment(
        score=60.0, stage="发酵期", position_advice="", summary="",
        zt_count=55, zb_count=12, dt_count=3, broken_rate_pct=17.9, max_lbc=4,
        yzt_avg_premium_pct=1.2, liquidity_regime="常规均衡",
    )
    gate_fan = build_market_action_gate(
        sentiment=sent_mid,
        themes=[
            ThemeHeat(theme_id="frontier_tech", theme_name="泛科技前沿", heat_score=55.0, is_mainline=True, zt_count=5, avg_pct_chg=3.1),
            ThemeHeat(theme_id="ai", theme_name="AI人工智能", heat_score=28.0, is_mainline=False, zt_count=0, avg_pct_chg=-2.1),
        ],
        prev_mainline_ids=["ai"],
    )
    assert gate_fan.mainline_continuity == "一日游电风扇警示"
    assert gate_fan.gate_color == "amber"
    assert gate_fan.allow_chase_relay is False


def test_gate2_relay_bug_fix_climax_tail_lhb_lasa_and_overhead_rr() -> None:
    """Gate 2: Verify RELAY_STRATEGIES bug fix, climax-tail separation, LHB Lasa veto, auction gap-up block, and R/R."""
    # Bug Fix #1: Midday near-limit-up chasing + 20cm/acceleration chasing MUST be in RELAY_STRATEGIES
    assert "冲板确认/打板观察" in RELAY_STRATEGIES
    assert "20cm弹性先锋" in RELAY_STRATEGIES
    assert "趋势加速跟随" in RELAY_STRATEGIES

    # Bug Fix #2: Non-one-word auction overextended gap-up (+8.8% on main board) MUST be buyable=False!
    cfg = load_config()
    sent_bull = MarketSentiment(
        score=66.0, stage="发酵期", position_advice="", summary="",
        zt_count=75, zb_count=12, dt_count=2, broken_rate_pct=13.8, max_lbc=6,
        yzt_avg_premium_pct=2.4, yzt_win_rate_pct=72.0, promotion_rate_pct=22.0,
        liquidity_regime="充裕增量",
    )
    sent_bull.action_gate = build_market_action_gate(
        sentiment=sent_bull,
        themes=[ThemeHeat(theme_id="ai", theme_name="AI", heat_score=72.0, is_mainline=True, zt_count=10)],
    )
    q_gap = StockQuote(
        code="002261", name="高开透支股", price=21.76, prev_close=20.00, open_price=21.76,
        high=21.76, low=21.50, pct_chg=8.80, amount_yi=1.8, turnover_pct=1.2,
    )
    dec_gap = plan_trade_action(
        quote=q_gap,
        session=SessionType.AUCTION,
        config=cfg,
        sentiment=sent_bull,
        score=ScoreBreakdown(popularity_score=80.0, rally_score=80.0, dragon_status_score=78.0, composite_score=79.0),
        tech=TechnicalMetrics(ma5=19.5, ma10=18.8, vwap=21.6),
        zt_item=LimitPoolItem(code="002261", name="高开透支股", pool_type="ZT", limit_up_days=2),
        zb_item=None,
    )
    assert dec_gap.buyable is False
    assert dec_gap.buy_strategy == "竞价高开兑现警示"

    # Case A: Climax Acceleration Tail (5-board +68% 20d +12% bias_ma5) -> ⚡ 一致加速鱼尾(只持不追) & 真龙观察(不追)!
    q_tail = StockQuote(
        code="603019", name="加速鱼尾龙", price=50.0, prev_close=45.45, pct_chg=10.0,
        amount_yi=35.0, turnover_pct=4.5, limit_up_price=50.0,
    )
    bars_ok = [
        DailyBar(date=f"2026-11-{10 + i:02d}", open=35.0 + i * 1.1, close=35.0 + i * 1.1, high=35.5 + i * 1.1, low=34.5 + i * 1.1, volume_hands=200000)
        for i in range(11)
    ]
    tr_tail = assess_tradeability(
        quote=q_tail,
        daily_bars=bars_ok,
        sentiment=sent_bull,
        theme_heat=ThemeHeat(theme_id="ai", theme_name="AI", is_mainline=True, zt_count=10, strong_count=20),
        tech=TechnicalMetrics(ma5=44.2, ma10=40.0, bias_ma5_pct=13.1, ret_20d_pct=68.0, above_vwap_ratio=0.90),
        volume_profile=VolumeProfile(volume_grade="温和放量", up_vol_ratio_pct=70.0),
        buy_strategy="次日换手接力",
        buyable=True,
        zt_item=LimitPoolItem(code="603019", name="加速鱼尾龙", pool_type="ZT", limit_up_days=5),
        zb_item=None,
        score_breakdown=ScoreBreakdown(popularity_score=90.0, rally_score=92.0, dragon_status_score=92.0, composite_score=89.0),
        theme_rank=1,
        theme_position_label="题材龙一 · 空间身位",
    )
    assert tr_tail.lifecycle_stage == "⚡ 一致加速鱼尾(只持不追)"
    assert tr_tail.verdict == "建议放弃"
    pb_tail = build_execution_playbook(
        quote=q_tail,
        session=SessionType.CLOSE,
        key_levels=KeyLevels(support_vwap=49.0, support_ma5=44.2, stop_loss_ref=47.5),
        vp=VolumeProfile(today_amount_yi=35.0),
        buy_strategy="次日换手接力",
        buyable=True,
        leader_role="双料核心龙",
        tradeability=tr_tail,
        score=ScoreBreakdown(popularity_score=90.0, rally_score=92.0, dragon_status_score=92.0, composite_score=89.0),
    )
    assert pb_tail.priority_tier == "真龙观察(不追)"
    assert pb_tail.action_verb == "真龙观察(不追)"

    # Case B: Dragon-Tiger List Lasa Retail Takeover (拉萨天团霸榜) MUST veto relay chasing!
    q_lasa = StockQuote(
        code="000977", name="拉萨接盘股", price=30.0, prev_close=27.27, pct_chg=10.0,
        amount_yi=25.0, turnover_pct=16.0, limit_up_price=30.0,
    )
    lhb_lasa = DragonTigerInfo(
        trade_date="2026-12-08",
        net_buy_yi=-0.85,
        lasa_buy_seats=3,
        seat_verdict="🔴 拉萨散户接盘警示",
        seat_summary="买五含3席东方财富拉萨营业部，净买-0.85亿",
    )
    tr_lasa = assess_tradeability(
        quote=q_lasa,
        daily_bars=bars_ok,
        sentiment=sent_bull,
        theme_heat=ThemeHeat(theme_id="ai", theme_name="AI", is_mainline=True, zt_count=10, strong_count=20),
        tech=TechnicalMetrics(ma5=28.5, ma10=27.0, bias_ma5_pct=5.2, ret_20d_pct=25.0, above_vwap_ratio=0.80),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=65.0),
        buy_strategy="次日换手接力",
        buyable=True,
        zt_item=LimitPoolItem(code="000977", name="拉萨接盘股", pool_type="ZT", limit_up_days=2),
        zb_item=None,
        score_breakdown=ScoreBreakdown(popularity_score=82.0, rally_score=84.0, dragon_status_score=78.0, composite_score=82.0),
        theme_rank=1,
        theme_position_label="题材龙一 · 空间身位",
        dragon_tiger=lhb_lasa,
    )
    assert tr_lasa.verdict == "建议放弃"
    assert tr_lasa.lhb_verdict == "🔴 拉萨散户接盘警示"

    # Case C: Heavy overhead 60d supply resistance right above (+3.0% upside vs -5% stop -> R/R = 0.6) caps verdict!
    tr_rr = assess_tradeability(
        quote=q_lasa.model_copy(update={"name": "顶头套牢股", "pct_chg": 3.0}),
        daily_bars=bars_ok,
        sentiment=sent_bull,
        theme_heat=ThemeHeat(theme_id="ai", theme_name="AI", is_mainline=True, zt_count=10, strong_count=20),
        tech=TechnicalMetrics(
            ma5=29.2, ma10=28.5, bias_ma5_pct=2.7, ret_20d_pct=10.0, above_vwap_ratio=0.80,
            overhead_resistance_60d=30.90, upside_to_resistance_pct=3.0,
        ),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=65.0),
        buy_strategy="均线分歧低吸",
        buyable=True,
        zt_item=None,
        zb_item=None,
        score_breakdown=ScoreBreakdown(popularity_score=76.0, rally_score=76.0, dragon_status_score=74.0, composite_score=76.0),
        stop_loss_price=28.50,
    )
    assert tr_rr.risk_reward_ratio < 1.0
    assert tr_rr.verdict != "优选可做"


def test_gate3_stock_ai_catalyst_endpoint_and_hard_guardrails(tmp_path: Path) -> None:
    """Gate 3: End-to-end /api/scan + /api/stock/ai-catalyst (rule + mocked LLM + hard guardrails against Lasa/Red-Gate)."""
    cfg = load_config(overrides={"app": {"db_path": str(tmp_path / "three_gates.db"), "reports_dir": str(tmp_path / "reports")}})
    app = create_app(cfg)
    client = TestClient(app)

    # 1. Mock scan produces action_gate, lifecycle_stage, 9 checks, and baseline dragon_brief
    res = client.post("/api/scan", json={"session": "close", "source": "mock", "export_files": False})
    assert res.status_code == 200
    rep = res.json()["report"]
    assert rep["sentiment"]["action_gate"]["gate_level"] in ("积极进攻", "精选试错", "空仓防守")
    assert rep["dragon_brief"]["mode"] == "rule_catalyst_engine"
    assert len(rep["buyable_picks"]) >= 1
    first = rep["buyable_picks"][0]
    assert len(first["tradeability"]["checks"]) == 9
    assert first["lifecycle_stage"] != ""
    assert first["execution_playbook"]["action_verb"] != ""

    # 2. Enable LLM and call /api/stock/ai-catalyst: verify buzzword-collector downgrade & hard guardrail!
    client.post(
        "/api/ai/config",
        json={
            "enabled": True,
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "sk-mock-catalyst-test",
            "timeout_sec": 20,
        },
    )
    second = rep["buyable_picks"][1] if len(rep["buyable_picks"]) > 1 else first
    fake_llm_resp = MagicMock()
    fake_llm_resp.raise_for_status.return_value = None
    fake_llm_resp.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "market_catalyst_verdict": "国产算力重磅发布形成强主线催化，可聚焦前排真龙低吸。",
                            "mainline_sustainability": "中期强主线",
                            "key_risks": ["警惕后排蹭概念杂毛次日闷杀"],
                            "stock_verdicts": [
                                {
                                    "code": first["code"],
                                    "name": first["name"],
                                    "authenticity_grade": "正宗核心真龙",
                                    "catalyst_level": "国家级/产业重磅",
                                    "logic_score_delta": 6.0,
                                    "thesis": "正宗算力核心受益标的，主营高度契合。",
                                    "falsification_point": "放量跌破MA5且龙虎榜转拉萨接盘。",
                                },
                                {
                                    "code": second["code"],
                                    "name": second["name"],
                                    "authenticity_grade": "蹭概念边缘杂毛",
                                    "catalyst_level": "纯资金情绪轮动",
                                    "logic_score_delta": -7.0,
                                    "thesis": "主营业务与AI核心算力无关，纯属蹭标签情绪套利。",
                                    "falsification_point": "前排龙一分歧即率先掉队核按钮。",
                                },
                            ],
                        },
                        ensure_ascii=False,
                    )
                }
            }
        ]
    }
    with patch("ashare_hunter.ai.stock_catalyst_analyst.requests.post", return_value=fake_llm_resp):
        cat_res = client.post("/api/stock/ai-catalyst", json={"report_id": rep["report_id"], "force_refresh": True})
    assert cat_res.status_code == 200
    c_data = cat_res.json()
    assert c_data["brief"]["mode"] == "llm"
    assert c_data["brief"]["mainline_sustainability"] == "中期强主线"
    updated_map = {x["code"]: x for x in c_data["report"]["buyable_picks"]}
    if second["code"] != first["code"]:
        assert updated_map[second["code"]]["catalyst_grade"] == "蹭概念边缘杂毛"
        assert updated_map[second["code"]]["tradeability"]["verdict"] != "优选可做"
        assert updated_map[second["code"]]["execution_playbook"]["priority_tier"] not in ("S级核心焦点", "A级优选执行")


def test_lhb_live_provider_seat_parsing_and_sqlite_cache(tmp_path: Path) -> None:
    """Verify LiveMarketDataProvider parses LHB buy/sell seats accurately and caches in SQLite."""
    db = HunterDatabase(tmp_path / "lhb_test.db")
    lp = LiveMarketDataProvider(load_config(), db=db)

    summary_resp = MagicMock()
    summary_resp.json.return_value = {
        "result": {
            "data": [
                {
                    "SECURITY_CODE": "002261",
                    "SECURITY_NAME_ABBR": "拓维信息",
                    "TRADE_DATE": "2026-12-08 00:00:00",
                    "BILLBOARD_NET_AMT": 120_000_000.0,
                    "BILLBOARD_BUY_AMT": 320_000_000.0,
                    "BILLBOARD_SELL_AMT": 200_000_000.0,
                    "EXPLANATION": "日涨幅偏离值达7%",
                },
                {
                    "SECURITY_CODE": "300474",
                    "SECURITY_NAME_ABBR": "拉萨测试股",
                    "TRADE_DATE": "2026-12-08 00:00:00",
                    "BILLBOARD_NET_AMT": -60_000_000.0,
                    "BILLBOARD_BUY_AMT": 110_000_000.0,
                    "BILLBOARD_SELL_AMT": 170_000_000.0,
                    "EXPLANATION": "日换手率达到20%",
                },
            ]
        }
    }
    buy_good = MagicMock()
    buy_good.json.return_value = {
        "result": {
            "data": [
                {"OPERATEDEPT_NAME": "机构专用", "BUY": 95_000_000.0, "SELL": 0.0},
                {"OPERATEDEPT_NAME": "深股通专用", "BUY": 60_000_000.0, "SELL": 0.0},
            ]
        }
    }
    sell_good = MagicMock()
    sell_good.json.return_value = {"result": {"data": [{"OPERATEDEPT_NAME": "某营业部", "BUY": 0.0, "SELL": 30_000_000.0}]}}

    buy_lasa = MagicMock()
    buy_lasa.json.return_value = {
        "result": {
            "data": [
                {"OPERATEDEPT_NAME": "东方财富证券股份有限公司拉萨东环路第二证券营业部", "BUY": 30_000_000.0, "SELL": 0.0},
                {"OPERATEDEPT_NAME": "东方财富证券股份有限公司拉萨团结路第一证券营业部", "BUY": 28_000_000.0, "SELL": 0.0},
            ]
        }
    }
    sell_lasa = MagicMock()
    sell_lasa.json.return_value = {"result": {"data": [{"OPERATEDEPT_NAME": "机构专用", "BUY": 0.0, "SELL": 80_000_000.0}]}}

    def _fake_get(url: str, params: dict | None = None, **kwargs):
        rn = (params or {}).get("reportName", "")
        flt = (params or {}).get("filter", "")
        if rn == "RPT_DAILYBILLBOARD_DETAILSNEW":
            return summary_resp
        if rn == "RPT_BILLBOARD_DAILYDETAILSBUY":
            return buy_good if "002261" in flt else buy_lasa
        return sell_good if "002261" in flt else sell_lasa

    lp._get = MagicMock(side_effect=_fake_get)  # type: ignore[method-assign]
    lhb_map = lp.fetch_dragon_tiger_list(["002261", "300474"], "2026-12-08")
    assert lhb_map["002261"].seat_verdict == "🟢 机构/游资锁仓共振"
    assert lhb_map["002261"].inst_net_yi > 1.0
    assert lhb_map["300474"].seat_verdict == "🔴 拉萨散户接盘警示"
    assert lhb_map["300474"].lasa_buy_seats == 2

    # Confirm cached in SQLite
    cached = db.get_cached_lhb("002261", "2026-12-08")
    assert cached is not None
    assert cached["seat_verdict"] == "🟢 机构/游资锁仓共振"
