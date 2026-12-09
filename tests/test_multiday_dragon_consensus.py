from __future__ import annotations

from pathlib import Path

from ashare_hunter.config import load_config
from ashare_hunter.data.mock_provider import MockMarketDataProvider
from ashare_hunter.engine.buy_planner import plan_trade_action
from ashare_hunter.engine.leader_scorer import resolve_dragon_regime, score_candidate
from ashare_hunter.engine.scanner import (
    TechLeaderScanner,
    reconcile_unified_identity_and_t1_action,
)
from ashare_hunter.engine.technicals import compute_technical_metrics
from ashare_hunter.engine.theme_radar import (
    ThemeMatchResult,
    compute_theme_heat,
    enrich_theme_heat_with_multiday_consensus,
)
from ashare_hunter.models import (
    BoardType,
    DailyBar,
    DragonTigerInfo,
    ExecutionPlaybook,
    KeyLevels,
    LimitPoolItem,
    MarketActionGate,
    MarketSentiment,
    MarketSnapshot,
    PopularityItem,
    ScanReport,
    ScoreBreakdown,
    SessionType,
    StockCandidate,
    StockQuote,
    TechnicalMetrics,
    ThemeHeat,
    TradeabilityAssessment,
)
from ashare_hunter.storage.cache_db import HunterDatabase


def _make_daily_series(
    closes: list[float],
    volumes_hands: list[float] | None = None,
) -> list[DailyBar]:
    bars: list[DailyBar] = []
    for idx, c in enumerate(closes):
        v = volumes_hands[idx] if volumes_hands else 120000.0
        o = closes[idx - 1] if idx > 0 else c
        bars.append(
            DailyBar(
                date=f"2026-04-{idx + 1:02d}",
                open=round(o, 2),
                close=round(c, 2),
                high=round(max(o, c) * 1.015, 2),
                low=round(min(o, c) * 0.985, 2),
                volume_hands=v,
            )
        )
    return bars


def test_multiday_rps_ma10_persistence_volume_accum_and_resilience() -> None:
    """compute_technical_metrics calculates real 5/10/20d RPS vs CYB/KC50, MA10 persistence, 5d/20d accum & resilience."""
    # Build 30 bars: stock trends up steadily from 20 -> 34 (+70%), with recent 5d double volume
    # Index stays mostly flat (~2000 -> ~2020) with 3 down days in the last 10 where stock closed up!
    stock_closes: list[float] = []
    stock_vols: list[float] = []
    idx_closes: list[float] = []
    p = 20.0
    ix = 2000.0
    for i in range(30):
        # Last 10 days include 3 index down days (i=21, 24, 27) where stock rises +2.5%
        if i in (21, 24, 27):
            ix *= 0.985
            p *= 1.028
        elif i >= 20:
            ix *= 1.004
            p *= 1.022
        else:
            ix *= 1.001
            p *= 1.012
        stock_closes.append(round(p, 2))
        idx_closes.append(round(ix, 2))
        stock_vols.append(280000.0 if i >= 25 else 110000.0)

    stock_bars = _make_daily_series(stock_closes, stock_vols)
    cyb_bars = _make_daily_series(idx_closes)
    kc50_bars = _make_daily_series(idx_closes)

    last_close = stock_bars[-1].close
    prev_close = stock_bars[-2].close
    q = StockQuote(
        code="300308",
        name="中际旭创",
        price=last_close,
        prev_close=prev_close,
        open_price=prev_close * 1.005,
        high=last_close * 1.01,
        low=prev_close * 0.995,
        pct_chg=round((last_close - prev_close) / prev_close * 100.0, 2),
        amount_yi=42.0,
        turnover_pct=8.5,
        float_mv_yi=620.0,
    )

    tech = compute_technical_metrics(
        quote=q,
        minute_bars=[],
        daily_bars=stock_bars,
        session=SessionType.CLOSE,
        tech_benchmark_pct=0.2,
        index_daily_bars={"sz399006": cyb_bars, "sh000688": kc50_bars},
    )

    assert tech.rps_5d_pct > 5.0
    assert tech.rps_10d_pct > 12.0
    assert tech.rps_20d_pct > 25.0
    assert tech.days_above_ma10_20d >= 16
    assert tech.amt_20d_avg_yi > 0
    assert tech.amt_5d_to_20d_ratio > 1.7
    assert tech.resilience_days_10d >= 3


def test_multiday_mainline_consensus_survives_morning_washout() -> None:
    """60% multi-day consensus + 40% today heat keeps established AI mainline stable during a -1.2% morning washout."""
    cfg = load_config()

    # AI theme: 3 strong multi-day members with 10d ZT persistence (+35% 20d, +14% 5d), currently taking a -1.2% morning washout
    # Frontier theme: 2 weak multi-day members (-4% 20d, 0 past ZT) bouncing +3.5% today
    quotes = {
        "300308": StockQuote(code="300308", name="光模块A", price=135.0, prev_close=136.6, pct_chg=-1.17, amount_yi=45.0),
        "000977": StockQuote(code="000977", name="算力B", price=54.0, prev_close=54.7, pct_chg=-1.28, amount_yi=38.0),
        "002230": StockQuote(code="002230", name="AI核C", price=61.0, prev_close=61.5, pct_chg=-0.81, amount_yi=26.0),
        "600701": StockQuote(code="600701", name="轮动甲", price=12.4, prev_close=11.98, pct_chg=3.51, amount_yi=6.5),
        "600702": StockQuote(code="600702", name="轮动乙", price=15.5, prev_close=14.95, pct_chg=3.68, amount_yi=5.2),
    }
    matches = {
        "300308": ThemeMatchResult(is_tech=True, primary_theme_id="ai", primary_theme_name="AI人工智能", matched_theme_ids=["ai"], matched_theme_names=["AI人工智能"], purity_score=90.0),
        "000977": ThemeMatchResult(is_tech=True, primary_theme_id="ai", primary_theme_name="AI人工智能", matched_theme_ids=["ai"], matched_theme_names=["AI人工智能"], purity_score=88.0),
        "002230": ThemeMatchResult(is_tech=True, primary_theme_id="ai", primary_theme_name="AI人工智能", matched_theme_ids=["ai"], matched_theme_names=["AI人工智能"], purity_score=85.0),
        "600701": ThemeMatchResult(is_tech=True, primary_theme_id="frontier_tech", primary_theme_name="泛科技前沿", matched_theme_ids=["frontier_tech"], matched_theme_names=["泛科技前沿"], purity_score=72.0),
        "600702": ThemeMatchResult(is_tech=True, primary_theme_id="frontier_tech", primary_theme_name="泛科技前沿", matched_theme_ids=["frontier_tech"], matched_theme_names=["泛科技前沿"], purity_score=70.0),
    }
    snapshot = MarketSnapshot(
        trade_date="2026-04-21",
        captured_at="2026-04-21 10:20:00",
        session=SessionType.MIDDAY,
        quotes=quotes,
        recent_zt_5d={
            "300308": {"code": "300308", "zt_days_5d": 2, "max_lbc_5d": 2, "zt_days_10d": 5, "max_lbc_10d": 3},
            "000977": {"code": "000977", "zt_days_5d": 2, "max_lbc_5d": 2, "zt_days_10d": 4, "max_lbc_10d": 2},
            "002230": {"code": "002230", "zt_days_5d": 1, "max_lbc_5d": 1, "zt_days_10d": 3, "max_lbc_10d": 2},
        },
    )

    ai_closes = [100.0 + i * 1.75 for i in range(25)]
    weak_closes = [13.2 - i * 0.04 for i in range(25)]
    daily_map = {
        "300308": _make_daily_series(ai_closes, [420000.0] * 25),
        "000977": _make_daily_series([c * 0.4 for c in ai_closes], [900000.0] * 25),
        "002230": _make_daily_series([c * 0.45 for c in ai_closes], [550000.0] * 25),
        "600701": _make_daily_series(weak_closes, [45000.0] * 25),
        "600702": _make_daily_series([c * 1.2 for c in weak_closes], [35000.0] * 25),
    }

    base_heats = compute_theme_heat(snapshot, matches, cfg)
    enriched = enrich_theme_heat_with_multiday_consensus(base_heats, snapshot, matches, daily_map, cfg)
    by_id = {t.theme_id: t for t in enriched}

    assert enriched[0].theme_id == "ai"
    assert by_id["ai"].is_mainline is True
    assert by_id["ai"].zt_count_10d == 12
    assert by_id["ai"].multiday_heat_score > by_id["frontier_tech"].multiday_heat_score + 25.0
    assert by_id["ai"].heat_score > by_id["frontier_tech"].heat_score


def test_emotion_regime_adaptive_weights_and_washout_identity_decoupling() -> None:
    """Emotion regime adapts consensus weights cleanly and intraday -2.6% washout does NOT evict an intact dragon."""
    cfg = load_config()

    sent_trend = MarketSentiment(
        score=54.0,
        stage="分歧期",
        position_advice="控仓低吸",
        summary="控高分歧",
        max_lbc=3,
        height_regime="强压制(≤3板)",
        regulation_env="严控异动",
    )
    mode_t, label_t, w_t = resolve_dragon_regime(sent_trend)
    assert mode_t == "趋势中军抱团"
    assert "趋势中军抱团" in label_t
    assert w_t["capital"] > w_t["space"]
    assert abs(sum(w_t.values()) - 1.0) < 1e-6

    sent_space = MarketSentiment(
        score=76.0,
        stage="发酵期",
        position_advice="积极",
        summary="空间打开",
        max_lbc=6,
        height_regime="空间打开(≥6板)",
        regulation_env="宽松活跃",
    )
    mode_s, _, w_s = resolve_dragon_regime(sent_space)
    assert mode_s == "空间连板顺风"
    assert w_s["space"] > w_s["capital"]

    sent_ice = MarketSentiment(
        score=28.0,
        stage="冰点期",
        position_advice="空仓防守",
        summary="冰点",
        max_lbc=2,
        high_board_nuclear_count=3,
    )
    mode_i, _, _ = resolve_dragon_regime(sent_ice)
    assert mode_i == "冰点退潮抗跌"

    # Under 趋势中军抱团, institutional trend core (washing out -2.6% on MA5/MA10) outscores weak-cap 3-board cap stock
    tm = ThemeMatchResult(
        is_tech=True,
        primary_theme_id="ai",
        primary_theme_name="AI人工智能",
        matched_theme_ids=["ai"],
        matched_theme_names=["AI人工智能"],
        purity_score=88.0,
    )
    th_map = {
        "ai": ThemeHeat(
            theme_id="ai",
            theme_name="AI人工智能",
            heat_score=76.0,
            multiday_heat_score=82.0,
            today_heat_score=67.0,
            is_mainline=True,
        )
    }

    q_core = StockQuote(
        code="300308",
        name="算力中军",
        price=146.1,
        prev_close=150.0,
        open_price=149.0,
        high=150.2,
        low=145.5,
        pct_chg=-2.60,
        amount_yi=44.0,
        turnover_pct=7.2,
        float_mv_yi=680.0,
    )
    tech_core = TechnicalMetrics(
        vwap=147.8,
        vwap_diff_pct=-1.15,
        above_vwap_ratio=0.35,
        pullback_from_high_pct=2.7,
        ma5=144.5,
        ma10=138.0,
        ma20=126.0,
        is_ma_bullish=True,
        ret_5d_pct=16.0,
        ret_20d_pct=42.0,
        rps_5d_pct=14.5,
        rps_10d_pct=24.0,
        rps_20d_pct=38.0,
        days_above_ma10_20d=19,
        amt_20d_avg_yi=28.0,
        amt_5d_to_20d_ratio=1.85,
        strong_days_10d=4,
        resilience_days_10d=3,
        is_new_high_60d=True,
    )
    lhb_good = DragonTigerInfo(seat_verdict="🟢 机构/游资锁仓共振", net_buy_yi=3.2, inst_net_yi=2.1)

    sc_core, _, _ = score_candidate(
        quote=q_core,
        session=SessionType.MIDDAY,
        config=cfg,
        tech=tech_core,
        theme_match=tm,
        theme_heat_map=th_map,
        pop_item=PopularityItem(code="300308", rank=12),
        zt_item=None,
        zb_item=None,
        qs_item=None,
        avg_5d_amount_yi=52.0,
        multi_day_days=3,
        sentiment=sent_trend,
        dragon_tiger=lhb_good,
        cached_purity={"authenticity_grade": "正宗核心真龙"},
        theme_amt_share_pct=22.0,
    )

    q_cap3 = StockQuote(
        code="002888",
        name="小票三板",
        price=14.3,
        prev_close=13.0,
        pct_chg=10.0,
        amount_yi=4.5,
        turnover_pct=26.0,
        float_mv_yi=38.0,
    )
    tech_cap3 = TechnicalMetrics(
        vwap=14.1,
        vwap_diff_pct=1.4,
        ma5=12.4,
        ma10=11.5,
        ma20=11.2,
        is_ma_bullish=True,
        rps_5d_pct=22.0,
        rps_10d_pct=18.0,
        rps_20d_pct=16.0,
        days_above_ma10_20d=8,
        amt_20d_avg_yi=2.0,
        amt_5d_to_20d_ratio=1.2,
    )
    lhb_lasa = DragonTigerInfo(seat_verdict="🔴 拉萨散户接盘警示", net_buy_yi=-0.2, lasa_buy_seats=3)

    sc_cap3, _, _ = score_candidate(
        quote=q_cap3,
        session=SessionType.MIDDAY,
        config=cfg,
        tech=tech_cap3,
        theme_match=tm,
        theme_heat_map=th_map,
        pop_item=PopularityItem(code="002888", rank=20),
        zt_item=LimitPoolItem(code="002888", name="小票三板", pool_type="ZT", limit_up_days=3),
        zb_item=None,
        qs_item=None,
        avg_5d_amount_yi=3.2,
        max_lbc_5d=3,
        zt_days_5d=3,
        max_lbc_10d=3,
        zt_days_10d=3,
        sentiment=sent_trend,
        dragon_tiger=lhb_lasa,
        theme_amt_share_pct=2.0,
    )

    assert sc_core.dragon_regime_mode == "趋势中军抱团"
    assert sc_core.dragon_status_score >= 82.0
    assert sc_core.dragon_status_score > sc_cap3.dragon_status_score + 15.0

    # Intact multi-day dragon dipping -2.6% midday MUST stay buyable as 真龙分歧低吸 instead of vanishing!
    dec = plan_trade_action(
        quote=q_core,
        session=SessionType.MIDDAY,
        config=cfg,
        sentiment=sent_trend,
        score=sc_core,
        tech=tech_core,
        zt_item=None,
        zb_item=None,
    )
    assert dec.buyable is True
    assert dec.buy_strategy == "真龙分歧低吸"

    # Reconcile assigns decoupled intraday_status = 💧 分歧洗盘盯MA5 while preserving identity
    cand = StockCandidate(
        code="300308",
        name="算力中军",
        board=BoardType.CHINEXT,
        board_label="创业板 20%",
        price=q_core.price,
        pct_chg=q_core.pct_chg,
        float_mv_yi=680.0,
        primary_theme_id="ai",
        primary_theme_name="AI人工智能",
        theme_position_label="题材龙一 · 容量中军",
        leader_role=dec.leader_role,
        buyable=dec.buyable,
        buy_strategy=dec.buy_strategy,
        key_levels=dec.key_levels,
        score=sc_core,
        tech=tech_core,
        tradeability=TradeabilityAssessment(verdict="谨慎试错", win_rate_score=74.0),
        execution_playbook=ExecutionPlaybook(
            priority_tier="B级轻仓试错",
            buy_zone_low=144.0,
            buy_zone_high=147.0,
            hard_stop_price=139.0,
        ),
    )
    rep = ScanReport(
        report_id="test_washout",
        generated_at="2026-04-21 11:00:00",
        trade_date="2026-04-21",
        session=SessionType.MIDDAY,
        session_label="午盘 11:30",
        data_source="mock",
        sentiment=sent_trend,
        core_dragons=[cand.model_copy(deep=True)],
        buyable_picks=[cand],
    )
    reconcile_unified_identity_and_t1_action(rep)
    assert rep.buyable_picks[0].unified_identity in ("⚡ 20cm弹性核心", "🛡️ 容量中军", "👑 主线真龙")
    assert rep.buyable_picks[0].intraday_status == "💧 分歧洗盘盯MA5"
    assert rep.core_dragons[0].intraday_status == "💧 分歧洗盘盯MA5"


def test_stock_purity_cache_llm_outranks_rule_and_anchors_scoring(tmp_path: Path) -> None:
    """SQLite stock_purity_cache persists LLM authenticity verdicts and prevents rule baseline from overwriting them."""
    db = HunterDatabase(tmp_path / "purity.db")

    # Save an LLM verdict marking 600999 as 蹭概念边缘杂毛 and 300308 as 正宗核心真龙
    db.upsert_cached_purity(
        [
            {
                "code": "600999",
                "authenticity_grade": "蹭概念边缘杂毛",
                "catalyst_level": "纯资金情绪轮动",
                "logic_score_delta": -8.0,
                "thesis": "主营与算力无关，仅参股边缘蹭热点",
                "source_mode": "llm",
                "trade_date": "2026-04-21",
            },
            {
                "code": "300308",
                "authenticity_grade": "正宗核心真龙",
                "catalyst_level": "国家级/产业重磅",
                "logic_score_delta": 6.0,
                "thesis": "800G/1.6T光模块全球出货核心龙头",
                "source_mode": "llm",
                "trade_date": "2026-04-21",
            },
        ]
    )

    # Subsequent rule-engine scan tries to write a generic grade -> MUST NOT overwrite LLM verdict!
    db.upsert_cached_purity(
        [
            {
                "code": "600999",
                "authenticity_grade": "产业链强受益",
                "catalyst_level": "行业事件催化",
                "logic_score_delta": 2.0,
                "thesis": "规则回退默认",
                "source_mode": "rule",
                "trade_date": "2026-04-21",
            }
        ]
    )

    cached = db.get_cached_purity(["600999", "300308"], ttl_days=5)
    assert cached["600999"]["source_mode"] == "llm"
    assert cached["600999"]["authenticity_grade"] == "蹭概念边缘杂毛"
    assert cached["300308"]["authenticity_grade"] == "正宗核心真龙"

    # Verify cached_purity demotes buzzword stock cleanly inside score_candidate
    cfg = load_config()
    q = StockQuote(code="600999", name="蹭热点", price=20.0, prev_close=19.2, pct_chg=4.17, amount_yi=12.0, turnover_pct=11.0, float_mv_yi=120.0)
    tech = TechnicalMetrics(ma5=19.2, ma10=18.5, ma20=18.0, is_ma_bullish=True, rps_5d_pct=8.0, rps_20d_pct=15.0, days_above_ma10_20d=14)
    tm = ThemeMatchResult(is_tech=True, primary_theme_id="ai", primary_theme_name="AI人工智能", matched_theme_ids=["ai"], matched_theme_names=["AI人工智能"], purity_score=75.0)
    th = {"ai": ThemeHeat(theme_id="ai", theme_name="AI人工智能", heat_score=70.0, multiday_heat_score=72.0, is_mainline=True)}

    sc_core, _, _ = score_candidate(
        quote=q, session=SessionType.MIDDAY, config=cfg, tech=tech, theme_match=tm, theme_heat_map=th,
        pop_item=None, zt_item=None, zb_item=None, qs_item=None, avg_5d_amount_yi=12.0,
        cached_purity=cached["300308"],
    )
    sc_buzz, _, _ = score_candidate(
        quote=q, session=SessionType.MIDDAY, config=cfg, tech=tech, theme_match=tm, theme_heat_map=th,
        pop_item=None, zt_item=None, zb_item=None, qs_item=None, avg_5d_amount_yi=12.0,
        cached_purity=cached["600999"],
    )
    assert sc_core.purity_catalyst_score >= 85.0
    assert sc_buzz.purity_catalyst_score <= 26.0
    assert sc_core.dragon_status_score > sc_buzz.dragon_status_score + 18.0


def test_scanner_e2e_produces_decoupled_core_dragons_and_organic_top3(tmp_path: Path) -> None:
    """End-to-end TechLeaderScanner populates decoupled core_dragons, dragon_regime_label, intraday_status, and organic TOP 3."""
    cfg = load_config()
    db = HunterDatabase(tmp_path / "scanner_consensus.db")
    scanner = TechLeaderScanner(cfg, MockMarketDataProvider(), db=db)

    report = scanner.run_scan(session=SessionType.MIDDAY, save_to_db=True)

    assert report.dragon_regime_label
    assert len(report.core_dragons) > 0
    assert report.stats.get("core_dragons_total") == len(report.core_dragons)
    # Organic stability mode: no artificial auto-lock codes when user hasn't manually pinned anything
    assert report.locked_focus_codes == []

    for c in report.core_dragons:
        assert c.intraday_status != ""
        assert c.score.dragon_regime_mode != ""
        assert c.score.dragon_status_score >= 52.0
        assert c.unified_identity not in ("🚫 蹭概念杂毛", "🚫 后排跟风")
        assert c.intraday_status not in ("🚫 逻辑淘汰", "💀 破位退潮")

    for c in report.buyable_picks:
        assert c.intraday_status != ""
        assert c.unified_identity != ""
        assert c.t1_action in ("🔥 今日主攻", "🎯 等回踩低吸", "👀 只看不买(风向标)", "🚫 淘汰回避")
