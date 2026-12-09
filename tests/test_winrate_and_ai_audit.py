from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ashare_hunter.ai.llm_analyst import extract_notice_body_landmines
from ashare_hunter.config import load_config
from ashare_hunter.engine.buy_planner import build_execution_playbook
from ashare_hunter.engine.tradeability import assess_tradeability
from ashare_hunter.models import (
    BoardType,
    DailyBar,
    KeyLevels,
    LimitPoolItem,
    MarketSentiment,
    RegulatoryNotice,
    ScoreBreakdown,
    SessionType,
    StockQuote,
    TechnicalMetrics,
    ThemeHeat,
    VolumeProfile,
)
from ashare_hunter.web.app import create_app


def test_notice_body_landmine_extraction_real_patterns() -> None:
    # Real PDF-extracted Chinese spacing & multi-landmine notice body (like 格尔软件)
    risky_body = (
        "重要内容提示：公司2026年前三季度归属于上 市公司股东的净利润为-8,055.72万元，较上年同期亏损有所扩大。"
        "目前，公司实际控制人之一陆 海天先生处于减持期间内，减持计划尚未实施完毕。"
        "公司抗量子密码相关业务其收入占比极小，对公司利润贡献极其有限。"
    )
    flags, excerpt = extract_notice_body_landmines("股票交易风险提示公告", risky_body)
    assert "实控人/股东减持中" in flags
    assert "业绩亏损/下滑警示" in flags
    assert "官方撇清/业务占比极小" in flags
    assert "减持" in excerpt or "净利润" in excerpt

    # Normal boilerplate notice saying controlling shareholder did NOT sell -> ZERO false positive!
    clean_body = (
        "经公司核实，控股股东及实际控制人在股票交易异常波动期间不存在减持或买卖公司股票的情形，"
        "公司不存在应披露而未披露的重大事项。"
    )
    flags_clean, _ = extract_notice_body_landmines("股票交易异常波动公告", clean_body)
    assert "实控人/股东减持中" not in flags_clean
    assert flags_clean == []


def test_calibrated_8dim_winrate_separates_leaders_from_laggards() -> None:
    dates = [f"2026-11-{10 + i:02d}" for i in range(11)]
    bars = [
        DailyBar(date=d, open=10.0 + i * 0.15, close=10.0 + i * 0.15, high=10.2 + i * 0.15, low=9.8 + i * 0.15, volume_hands=300000)
        for i, d in enumerate(dates)
    ]
    sent = MarketSentiment(
        score=68.0, stage="发酵期", position_advice="5-7成仓", summary="",
        zt_count=80, zb_count=16, dt_count=4, broken_rate_pct=16.7, max_lbc=6,
        yzt_avg_premium_pct=2.5, yzt_win_rate_pct=70.0, promotion_rate_pct=25.0,
        height_regime="空间打开(6板)", regulation_env="宽松活跃", liquidity_regime="充裕增量",
    )
    q = StockQuote(code="601766", name="慢牛弱跟风", board=BoardType.MAIN, price=11.50, prev_close=11.35, pct_chg=1.32, amount_yi=12.0, turnover_pct=8.0)

    # Weak laggard score (composite 56.8, rally 45, pop 31) -> MUST fail Check #8 and NOT get 优选可做!
    tr_weak = assess_tradeability(
        quote=q,
        daily_bars=bars,
        sentiment=sent,
        theme_heat=ThemeHeat(theme_id="domestic_sub", theme_name="国产替代", is_mainline=True, zt_count=10, strong_count=20),
        tech=TechnicalMetrics(above_vwap_ratio=0.75, pullback_from_high_pct=0.8, bias_ma5_pct=3.0),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=65.0),
        buy_strategy="均线分歧低吸",
        buyable=True,
        zt_item=None,
        zb_item=None,
        score_breakdown=ScoreBreakdown(popularity_score=31.0, rally_score=45.0, composite_score=56.8),
    )
    assert len(tr_weak.checks) == 9
    chk8 = next(c for c in tr_weak.checks if c.label == "龙头辨识度")
    assert chk8.status == "fail"
    assert tr_weak.verdict != "优选可做"

    # Strong leader WITH insider selling landmine in notice body -> blocked from 优选可做!
    selling_notice = RegulatoryNotice(
        date="2026-12-07",
        title="股票交易风险提示公告",
        level="landmine",
        body_flags=["实控人/股东减持中"],
        body_excerpt="实际控制人处于减持期间内",
    )
    tr_sell = assess_tradeability(
        quote=q,
        daily_bars=bars,
        sentiment=sent,
        theme_heat=ThemeHeat(theme_id="ai", theme_name="AI", is_mainline=True, zt_count=10, strong_count=20),
        tech=TechnicalMetrics(above_vwap_ratio=0.82, pullback_from_high_pct=0.5, bias_ma5_pct=5.0),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=70.0),
        buy_strategy="次日换手接力",
        buyable=True,
        zt_item=LimitPoolItem(code="601766", name="减持测试", pool_type="ZT", limit_up_days=3),
        zb_item=None,
        recent_notices=[selling_notice],
        score_breakdown=ScoreBreakdown(popularity_score=82.0, rally_score=84.0, composite_score=82.5),
    )
    assert "实控人/股东减持中" in tr_sell.landmine_flags
    assert tr_sell.regulation_risk == "红线警戒"
    assert tr_sell.verdict == "建议放弃"


def test_execution_playbook_exact_zones_and_branches() -> None:
    q = StockQuote(code="300686", name="智动力", board=BoardType.CHINEXT, price=15.32, prev_close=13.75, pct_chg=11.42, amount_yi=6.5, turnover_pct=15.0)
    kl = KeyLevels(support_vwap=14.90, support_ma5=14.20, support_ma10=13.40, resistance_high=15.80, stop_loss_ref=13.99)
    vp = VolumeProfile(today_amount_yi=6.5, next_auction_min_yi=0.35, next_auction_max_yi=0.78, next_30m_attack_yi=2.6, next_30m_dip_max_yi=1.8)
    sent = MarketSentiment(
        score=70.0, stage="发酵期", position_advice="5-7成仓", summary="",
        zt_count=85, zb_count=15, dt_count=3, broken_rate_pct=15.0, max_lbc=6,
        yzt_avg_premium_pct=2.8, yzt_win_rate_pct=72.0, promotion_rate_pct=26.0,
        height_regime="空间打开(6板)", regulation_env="宽松活跃", liquidity_regime="充裕增量",
    )
    score = ScoreBreakdown(popularity_score=74.0, rally_score=82.0, composite_score=78.5)
    tr = assess_tradeability(
        quote=q,
        daily_bars=[DailyBar(date=f"2026-11-{10+i:02d}", open=12+i*0.3, close=12+i*0.3, high=12.5+i*0.3, low=11.8+i*0.3, volume_hands=200000) for i in range(11)],
        sentiment=sent,
        theme_heat=ThemeHeat(theme_id="huawei", theme_name="华为生态", is_mainline=True, zt_count=12, strong_count=25),
        tech=TechnicalMetrics(above_vwap_ratio=0.85, pullback_from_high_pct=1.0, bias_ma5_pct=6.5),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=70.0),
        buy_strategy="20cm弹性先锋",
        buyable=True,
        zt_item=None,
        zb_item=None,
        score_breakdown=score,
    )
    pb = build_execution_playbook(
        quote=q,
        session=SessionType.CLOSE,
        key_levels=kl,
        vp=vp,
        buy_strategy="20cm弹性先锋",
        buyable=True,
        leader_role="双料核心龙",
        tradeability=tr,
        score=score,
    )
    assert pb.priority_tier == "S级核心焦点"
    assert 0 < pb.buy_zone_low <= pb.buy_zone_high
    assert pb.hard_stop_price < pb.take_profit_price
    assert "元" in pb.open_strong_branch
    assert "放弃" in pb.open_abort_branch


def test_ai_config_and_deep_audit_endpoints_e2e(tmp_path: Path) -> None:
    cfg = load_config(
        overrides={
            "app": {
                "db_path": str(tmp_path / "ai_test.db"),
                "reports_dir": str(tmp_path / "reports"),
            }
        }
    )
    app = create_app(cfg)
    client = TestClient(app)

    # 1. Default AI config: disabled, zero-cost built-in mode
    r0 = client.get("/api/ai/config")
    assert r0.status_code == 200
    assert r0.json()["active_llm"] is False
    assert "deepseek" in r0.json()["presets"]

    # 2. Run mock scan and call /api/ai/analyze-stock in built-in rule_body_audit mode
    scan = client.post("/api/scan", json={"session": "close", "source": "mock", "export_files": False})
    assert scan.status_code == 200
    rep = scan.json()["report"]
    first_pick = rep["buyable_picks"][0]
    assert first_pick["execution_playbook"]["buy_zone_low"] > 0
    assert first_pick["execution_playbook"]["open_abort_branch"]

    audit_resp = client.post("/api/ai/analyze-stock", json={"report_id": rep["report_id"], "code": first_pick["code"]})
    assert audit_resp.status_code == 200
    audit = audit_resp.json()["audit"]
    assert audit["mode"] == "rule_body_audit"
    assert audit["landmine_level"] in ("无实质暗雷", "需警惕暗雷", "存在实质利空")
    assert audit["tactical_advice"]

    # 3. Save masked LLM config & confirm raw key is NEVER returned
    upd = client.post(
        "/api/ai/config",
        json={
            "enabled": True,
            "provider": "deepseek",
            "base_url": "http://127.0.0.1:19999/v1",
            "model": "deepseek-chat",
            "api_key": "sk-secret-test-key-9876",
            "timeout_sec": 8,
        },
    )
    assert upd.status_code == 200
    body_u = upd.json()
    assert body_u["active_llm"] is True
    assert body_u["has_api_key"] is True
    assert "secret-test" not in body_u["api_key_masked"]
    assert body_u["api_key_masked"].endswith("9876")

    # 4. Graceful fallback to rule_body_audit when LLM endpoint is unreachable
    fb = client.post(
        "/api/ai/analyze-stock",
        json={"report_id": rep["report_id"], "code": first_pick["code"], "force_refresh": True},
    )
    assert fb.status_code == 200
    fb_audit = fb.json()["audit"]
    assert fb_audit["mode"] == "rule_body_audit"
    assert "自动降级" in fb_audit["warning_note"]


def test_auction_session_scan_and_execution_playbook(tmp_path: Path) -> None:
    cfg = load_config(
        overrides={
            "app": {
                "db_path": str(tmp_path / "auction_test.db"),
                "reports_dir": str(tmp_path / "reports"),
            }
        }
    )
    app = create_app(cfg)
    client = TestClient(app)

    # /api/config exposes auction session label
    cfg_resp = client.get("/api/config")
    assert cfg_resp.status_code == 200
    assert "auction" in cfg_resp.json()["sessions"]

    # Run AUCTION (9:25) scan on mock provider
    resp = client.post("/api/scan", json={"session": "auction", "source": "mock", "export_files": False})
    assert resp.status_code == 200
    rep = resp.json()["report"]
    assert rep["session"] == "auction"
    assert len(rep["buyable_picks"]) >= 2

    # Check AUCTION strategies, 9:30-9:45 playbook branches, and non-zero volume anchors
    strategies = {p["buy_strategy"] for p in rep["buyable_picks"]}
    assert any(s.startswith("竞价") for s in strategies)

    first = rep["buyable_picks"][0]
    pb = first["execution_playbook"]
    assert pb["buy_zone_low"] > 0 and pb["buy_zone_high"] >= pb["buy_zone_low"]
    assert "9:30" in pb["open_strong_branch"] or "9:30" in pb["open_normal_branch"]
    vp = first["volume_profile"]
    assert vp["next_auction_min_yi"] > 0
    assert vp["next_30m_attack_yi"] > vp["next_auction_min_yi"]
    assert "竞价" in vp["volume_guide"]

    # Standalone HTML & Markdown exports work cleanly for AUCTION report
    rid = rep["report_id"]
    md_resp = client.get(f"/api/reports/{rid}/markdown")
    assert md_resp.status_code == 200 and "开盘" in md_resp.text
    html_resp = client.get(f"/api/reports/{rid}/html")
    assert html_resp.status_code == 200 and "早盘 9:30" in html_resp.text


def test_monitor_custom_watchlist_batch_and_preserve_on_import(tmp_path: Path) -> None:
    cfg = load_config(
        overrides={
            "app": {
                "db_path": str(tmp_path / "monitor_custom.db"),
                "reports_dir": str(tmp_path / "reports"),
            }
        }
    )
    app = create_app(cfg)
    client = TestClient(app)

    # 1. Batch-add two custom stocks (comma-separated) with holding + cost + stop-loss
    add_resp = client.post(
        "/api/monitor/add-custom",
        json={
            "code": "600570, 300059",
            "buy_strategy": "均线分歧低吸",
            "holding": True,
            "cost_price": 32.50,
            "plan_stop_loss": 30.80,
            "source": "mock",
        },
    )
    assert add_resp.status_code == 200
    data = add_resp.json()
    assert len(data["added"]) == 2
    assert data["total"] == 2
    assert all(x["source_session"] == "manual" for x in data["added"])
    assert data["added"][0]["holding"] is True
    assert data["added"][0]["cost_price"] == 32.50
    assert data["added"][0]["plan_stop_loss"] == 30.80

    # 2. Invalid code returns 400 with readable message
    bad_resp = client.post("/api/monitor/add-custom", json={"code": "abc", "source": "mock"})
    assert bad_resp.status_code == 400

    # 3. Run a scan & import-latest (replace_all=True, keep_manual=True) -> manual stocks MUST survive!
    scan_resp = client.post("/api/scan", json={"session": "auction", "source": "mock", "export_files": False})
    assert scan_resp.status_code == 200
    imp_resp = client.post(
        "/api/monitor/import-latest",
        json={"report_id": scan_resp.json()["report"]["report_id"], "replace_all": True, "keep_manual": True},
    )
    assert imp_resp.status_code == 200
    codes_after = {x["code"] for x in imp_resp.json()["items"]}
    assert "600570" in codes_after
    assert "300059" in codes_after

    # 4. Simulated tick evaluates both imported AUCTION picks and manual custom stocks cleanly
    tick_resp = client.post("/api/monitor/tick", json={"simulate": True, "sim_step": 1})
    assert tick_resp.status_code == 200
    tick = tick_resp.json()["tick"]
    tick_codes = {x["watch"]["code"] for x in tick["items"]}
    assert "600570" in tick_codes
    assert "300059" in tick_codes

