from __future__ import annotations

from ashare_hunter.engine.buy_planner import build_execution_playbook
from ashare_hunter.engine.scanner import assign_theme_echelon
from ashare_hunter.engine.tradeability import assess_tradeability, detect_divergence_to_consensus
from ashare_hunter.models import (
    BoardType,
    DailyBar,
    KeyLevels,
    LimitPoolItem,
    MarketSentiment,
    MinuteBar,
    PopularityItem,
    RegulatoryNotice,
    ScoreBreakdown,
    SessionType,
    StockQuote,
    TechnicalMetrics,
    ThemeHeat,
    VolumeProfile,
)
from ashare_hunter.monitor.copilot import _evaluate_watch_stock, apply_signal_debounce
from ashare_hunter.monitor.models import LiveSignalItem, WatchItem


def _healthy_sentiment() -> MarketSentiment:
    return MarketSentiment(
        score=70.0,
        stage="发酵期",
        position_advice="5-7成仓",
        summary="",
        zt_count=85,
        zb_count=14,
        dt_count=3,
        broken_rate_pct=14.1,
        max_lbc=6,
        yzt_avg_premium_pct=2.6,
        yzt_win_rate_pct=72.0,
        promotion_rate_pct=26.0,
        height_regime="空间打开(6板)",
        regulation_env="宽松活跃",
        liquidity_regime="充裕增量",
        style_regime="科技主线占优",
    )


def _sample_daily_bars(end_price: float = 13.2) -> list[DailyBar]:
    dates = [
        "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27",
        "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
        "2026-12-07",
    ]
    bars: list[DailyBar] = []
    for i, d in enumerate(dates):
        p = 10.0 + i * 0.25 if i < len(dates) - 1 else end_price
        bars.append(DailyBar(date=d, open=p * 0.99, close=p, high=p * 1.01, low=p * 0.98, volume_hands=300000))
    return bars


def test_notice_tested_dragon_divergence_to_consensus_and_redlines() -> None:
    sent = _healthy_sentiment()
    bars = _sample_daily_bars(end_price=13.20)
    theme = ThemeHeat(theme_id="ai_compute", theme_name="AI算力", is_mainline=True, zt_count=9, strong_count=18)
    strong_score = ScoreBreakdown(popularity_score=82.0, rally_score=85.0, composite_score=83.5)

    # 1. Yesterday abnormal/clarify notice -> today seals limit-up strongly -> 🔥 利空渡劫成功(分歧转一致)
    q_pass = StockQuote(
        code="002261", name="渡劫真龙", board=BoardType.MAIN,
        price=13.20, prev_close=12.00, open_price=11.88, high=13.20, low=11.75,
        pct_chg=10.00, amount_yi=22.0, turnover_pct=16.5, limit_up_price=13.20,
    )
    mild_prior_notice = RegulatoryNotice(
        date="2026-12-06",
        title="股票交易异常波动暨风险提示公告",
        level="abnormal",
        body_flags=["官方撇清/业务占比极小"],
        body_excerpt="公司相关业务收入占比极小",
    )
    tr_pass = assess_tradeability(
        quote=q_pass,
        daily_bars=bars,
        sentiment=sent,
        theme_heat=theme,
        tech=TechnicalMetrics(above_vwap_ratio=0.78, pullback_from_high_pct=0.0, bias_ma5_pct=6.5, vwap_diff_pct=2.2),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=66.0),
        buy_strategy="次日换手接力",
        buyable=True,
        zt_item=LimitPoolItem(code="002261", name="渡劫真龙", pool_type="ZT", limit_up_days=3, broken_count=0),
        zb_item=None,
        recent_notices=[mild_prior_notice],
        score_breakdown=strong_score,
        theme_rank=1,
        theme_position_label="题材龙一 · 空间身位",
        trade_date="2026-12-07",
        session=SessionType.CLOSE,
    )
    assert tr_pass.consensus_status.startswith("🔥 利空渡劫成功")
    assert tr_pass.regulation_risk == "监管安全"
    assert tr_pass.verdict == "优选可做"
    assert tr_pass.win_rate_score >= 82.0

    pb_pass = build_execution_playbook(
        quote=q_pass,
        session=SessionType.CLOSE,
        key_levels=KeyLevels(support_vwap=12.80, support_ma5=12.10, resistance_high=13.20, stop_loss_ref=12.40),
        vp=VolumeProfile(today_amount_yi=22.0, next_auction_min_yi=1.2, next_auction_max_yi=2.6, next_30m_attack_yi=8.5, next_30m_dip_max_yi=5.5),
        buy_strategy="次日换手接力",
        buyable=True,
        leader_role="双料核心龙",
        tradeability=tr_pass,
        score=strong_score,
    )
    assert pb_pass.priority_tier == "S级核心焦点"
    assert "利空渡劫真龙" in pb_pass.open_strong_branch

    # 2. Same notice issued TODAY AFTER CLOSE (not yet tested) -> ⏳ 公告待次日检验渡劫 & capped at B级轻仓试错
    today_notice = mild_prior_notice.model_copy(update={"date": "2026-12-07"})
    tr_untested = assess_tradeability(
        quote=q_pass,
        daily_bars=bars,
        sentiment=sent,
        theme_heat=theme,
        tech=TechnicalMetrics(above_vwap_ratio=0.78, pullback_from_high_pct=0.0, bias_ma5_pct=6.5, vwap_diff_pct=2.2),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=66.0),
        buy_strategy="次日换手接力",
        buyable=True,
        zt_item=LimitPoolItem(code="002261", name="渡劫真龙", pool_type="ZT", limit_up_days=3, broken_count=0),
        zb_item=None,
        recent_notices=[today_notice],
        score_breakdown=strong_score,
        theme_rank=1,
        theme_position_label="题材龙一 · 空间身位",
        trade_date="2026-12-07",
        session=SessionType.CLOSE,
    )
    assert tr_untested.consensus_status == "⏳ 公告待次日检验渡劫"
    assert tr_untested.verdict != "优选可做"
    pb_untested = build_execution_playbook(
        quote=q_pass,
        session=SessionType.CLOSE,
        key_levels=KeyLevels(support_vwap=12.80, support_ma5=12.10, resistance_high=13.20, stop_loss_ref=12.40),
        vp=VolumeProfile(today_amount_yi=22.0, next_auction_min_yi=1.2, next_auction_max_yi=2.6, next_30m_attack_yi=8.5, next_30m_dip_max_yi=5.5),
        buy_strategy="次日换手接力",
        buyable=True,
        leader_role="双料核心龙",
        tradeability=tr_untested,
        score=strong_score,
    )
    assert pb_untested.priority_tier == "B级轻仓试错"
    assert "9:25" in pb_untested.open_strong_branch

    # 3. Yesterday notice -> today dumps -> 💀 渡劫失败(利空兑现)
    q_fail = StockQuote(
        code="002261", name="渡劫失败股", board=BoardType.MAIN,
        price=11.70, prev_close=12.00, open_price=11.90, high=12.35, low=11.60,
        pct_chg=-2.50, amount_yi=25.0, turnover_pct=19.0,
    )
    tr_fail = assess_tradeability(
        quote=q_fail,
        daily_bars=bars,
        sentiment=sent,
        theme_heat=theme,
        tech=TechnicalMetrics(above_vwap_ratio=0.25, pullback_from_high_pct=5.2, bias_ma5_pct=1.0, vwap_diff_pct=-1.8),
        volume_profile=VolumeProfile(volume_grade="爆量分歧", up_vol_ratio_pct=38.0),
        buy_strategy="次日弱转强观察",
        buyable=True,
        zt_item=None,
        zb_item=None,
        recent_notices=[mild_prior_notice],
        score_breakdown=strong_score,
        trade_date="2026-12-07",
        session=SessionType.CLOSE,
    )
    assert tr_fail.consensus_status == "💀 渡劫失败(利空兑现)"
    assert tr_fail.win_rate_score < tr_pass.win_rate_score - 25.0

    # 4. Administrative hard red line (停牌核查 / 立案) is NEVER exempted even if limit-up!
    severe_notice = RegulatoryNotice(
        date="2026-12-06",
        title="关于股票交易严重异常波动暨停牌核查的公告",
        level="severe",
        body_flags=["停牌核查/立案警示"],
    )
    tr_admin = assess_tradeability(
        quote=q_pass,
        daily_bars=bars,
        sentiment=sent,
        theme_heat=theme,
        tech=TechnicalMetrics(above_vwap_ratio=0.90, pullback_from_high_pct=0.0, bias_ma5_pct=6.0, vwap_diff_pct=2.0),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=75.0),
        buy_strategy="次日换手接力",
        buyable=True,
        zt_item=LimitPoolItem(code="002261", name="核查红线", pool_type="ZT", limit_up_days=3),
        zb_item=None,
        recent_notices=[severe_notice],
        score_breakdown=strong_score,
        trade_date="2026-12-07",
        session=SessionType.CLOSE,
    )
    assert tr_admin.regulation_risk == "红线警戒"
    assert tr_admin.verdict == "建议放弃"

    # 5. Insider-selling notice + strong post-notice limit-up -> cautious ⚠️ 顶着减持强封 (NOT hard-veto, NEVER 优选可做)
    sell_prior_notice = RegulatoryNotice(
        date="2026-12-05",
        title="实际控制人减持股份计划提示公告",
        level="landmine",
        body_flags=["实控人/股东减持中"],
    )
    tr_sell_strong = assess_tradeability(
        quote=q_pass,
        daily_bars=bars,
        sentiment=sent,
        theme_heat=theme,
        tech=TechnicalMetrics(above_vwap_ratio=0.80, pullback_from_high_pct=0.0, bias_ma5_pct=6.0, vwap_diff_pct=2.0),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=68.0),
        buy_strategy="次日换手接力",
        buyable=True,
        zt_item=LimitPoolItem(code="002261", name="顶减持强封", pool_type="ZT", limit_up_days=3, broken_count=0),
        zb_item=None,
        recent_notices=[sell_prior_notice],
        score_breakdown=strong_score,
        trade_date="2026-12-07",
        session=SessionType.CLOSE,
    )
    assert tr_sell_strong.consensus_status == "⚠️ 顶着减持强封(筹码悬顶·仅轻仓)"
    assert tr_sell_strong.regulation_risk == "异动临近"
    assert tr_sell_strong.verdict == "谨慎试错"


def test_price_action_divergence_to_consensus_patterns() -> None:
    # A) 弱转强反包: yesterday had long upper shadow & negative close, today engulfs yesterday's high cleanly
    bars_engulf = [
        DailyBar(date="2026-12-03", open=10.0, close=10.5, high=10.6, low=9.9, volume_hands=200000),
        DailyBar(date="2026-12-04", open=10.6, close=10.2, high=11.15, low=10.1, volume_hands=350000),  # upper shadow > 4.9%, chg -2.86%
        DailyBar(date="2026-12-07", open=10.3, close=11.22, high=11.22, low=10.25, volume_hands=380000),
    ]
    q_engulf = StockQuote(
        code="002371", name="反包测试", board=BoardType.MAIN,
        price=11.22, prev_close=10.20, open_price=10.30, high=11.22, low=10.25,
        pct_chg=10.0, limit_up_price=11.22, amount_yi=15.0,
    )
    cs_engulf = detect_divergence_to_consensus(
        quote=q_engulf,
        daily_bars=bars_engulf,
        tech=TechnicalMetrics(above_vwap_ratio=0.75, pullback_from_high_pct=0.0, vwap_diff_pct=2.1),
        volume_profile=VolumeProfile(volume_grade="健康放量", up_vol_ratio_pct=65.0),
        zt_item=LimitPoolItem(code="002371", name="反包测试", pool_type="ZT", limit_up_days=1),
        zb_item=None,
        notices=[],
        trade_date="2026-12-07",
        session=SessionType.CLOSE,
    )
    assert cs_engulf.status == "⚡ 弱转强反包(分歧转一致)"
    assert cs_engulf.bonus == 6.0

    # B) 盘中分歧转一致: intraday deep dip below -2%, V-reversed near high above VWAP
    bars_flat = [
        DailyBar(date="2026-12-04", open=19.8, close=20.0, high=20.2, low=19.7, volume_hands=200000),
        DailyBar(date="2026-12-07", open=20.1, close=21.1, high=21.25, low=19.50, volume_hands=320000),
    ]
    q_v = StockQuote(
        code="600570", name="盘中深V", board=BoardType.MAIN,
        price=21.10, prev_close=20.00, open_price=20.10, high=21.25, low=19.50,
        pct_chg=5.50, amount_yi=18.0,
    )
    cs_v = detect_divergence_to_consensus(
        quote=q_v,
        daily_bars=bars_flat,
        tech=TechnicalMetrics(above_vwap_ratio=0.60, pullback_from_high_pct=0.7, vwap_diff_pct=1.4),
        volume_profile=VolumeProfile(volume_grade="温和放量", up_vol_ratio_pct=60.0),
        zt_item=None,
        zb_item=None,
        notices=[],
        trade_date="2026-12-07",
        session=SessionType.MIDDAY,
    )
    assert cs_v.status == "🔄 盘中分歧转一致"
    assert cs_v.bonus == 5.0


def test_same_theme_horse_race_crowns_leaders_and_blocks_laggards() -> None:
    def _rec(code: str, board: BoardType, pct: float, comp: float, est_amt: float, lbc: int = 0, pop_rank: int | None = None):
        is_zt = lbc >= 1
        q = StockQuote(
            code=code, name=f"股{code}", board=board,
            price=20.0, prev_close=20.0 / (1 + pct / 100.0), pct_chg=pct,
            amount_yi=est_amt, limit_up_price=20.0 if is_zt else 22.0,
        )
        return {
            "code": code,
            "primary_theme_id": "ai_compute",
            "quote": q,
            "score": ScoreBreakdown(popularity_score=comp, rally_score=comp, composite_score=comp),
            "zt_item": LimitPoolItem(code=code, name=q.name, pool_type="ZT", limit_up_days=lbc, first_seal_time="09:35:00") if is_zt else None,
            "pop_item": PopularityItem(code=code, name=q.name, rank=pop_rank) if pop_rank else None,
            "est_amount_yi": est_amt,
        }

    records = [
        _rec("000001", BoardType.MAIN, 10.0, 86.0, 18.0, lbc=4, pop_rank=3),      # 空间身位龙一
        _rec("300002", BoardType.CHINEXT, 14.5, 82.0, 16.0, lbc=0, pop_rank=8),   # 20cm先锋龙一
        _rec("600003", BoardType.MAIN, 5.2, 76.0, 48.0, lbc=0, pop_rank=12),      # 容量中军龙一
        _rec("000004", BoardType.MAIN, 6.0, 72.0, 12.0, lbc=0, pop_rank=22),      # 核心前排(龙二)
        _rec("000005", BoardType.MAIN, 4.1, 69.0, 9.0, lbc=0, pop_rank=45),       # 核心前排(龙三)
        _rec("000006", BoardType.MAIN, 2.8, 66.0, 6.5, lbc=0, pop_rank=88),       # 后排跟风(慎追)!
    ]
    echelon = assign_theme_echelon(records)
    assert echelon["000001"] == (1, "题材龙一 · 空间身位")
    assert echelon["300002"] == (1, "题材龙一 · 20cm先锋")
    assert echelon["600003"] == (1, "题材龙一 · 容量中军")
    assert echelon["000004"][1] == "核心前排(龙二)"
    assert echelon["000006"][1] == "后排跟风(慎追)"

    # Verify 后排跟风 is blocked from 优选可做 even when market & theme heat are strong
    sent = _healthy_sentiment()
    bars = _sample_daily_bars(end_price=20.0)
    theme = ThemeHeat(theme_id="ai_compute", theme_name="AI算力", is_mainline=True, zt_count=10, strong_count=20)
    tr_laggard = assess_tradeability(
        quote=records[-1]["quote"],
        daily_bars=bars,
        sentiment=sent,
        theme_heat=theme,
        tech=TechnicalMetrics(above_vwap_ratio=0.75, pullback_from_high_pct=1.0, bias_ma5_pct=3.5),
        volume_profile=VolumeProfile(volume_grade="温和放量", up_vol_ratio_pct=60.0),
        buy_strategy="均线分歧低吸",
        buyable=True,
        zt_item=None,
        zb_item=None,
        score_breakdown=ScoreBreakdown(popularity_score=66.0, rally_score=66.0, composite_score=66.0),
        theme_rank=echelon["000006"][0],
        theme_position_label=echelon["000006"][1],
    )
    assert tr_laggard.verdict != "优选可做"
    chk8 = next(c for c in tr_laggard.checks if c.label == "龙头辨识度")
    assert chk8.status == "fail"


def test_intraday_8_scenario_sell_engine_and_proactive_sell_hint() -> None:
    base_watch = WatchItem(
        code="002261",
        name="算力龙头",
        board=BoardType.MAIN,
        board_label="主板 10%",
        primary_theme_name="AI算力",
        buy_strategy="次日换手接力",
        plan_price=20.0,
        plan_vwap=19.8,
        plan_ma5=19.4,
        plan_resistance=21.2,
        plan_stop_loss=18.9,
        plan_amount_yi=20.0,
        plan_auction_min_yi=1.0,
        plan_auction_max_yi=2.5,
        plan_30m_attack_yi=8.0,
        plan_30m_dip_max_yi=5.0,
        holding=True,
        cost_price=20.0,
    )

    # 1. Active spike into profit / resistance (冲高止盈 · 先卖一半)
    q_spike = StockQuote(
        code="002261", name="算力龙头", board=BoardType.MAIN,
        price=21.65, prev_close=20.0, open_price=20.30, high=21.85, low=20.20,
        pct_chg=8.25, amount_yi=19.0, volume_hands=920000, turnover_pct=14.0, limit_up_price=22.0,
    )
    bars_spike = [
        MinuteBar(time="0930", price=20.30, cum_volume_hands=200000, cum_amount=4.06e8),
        MinuteBar(time="1025", price=21.65, cum_volume_hands=920000, cum_amount=19.0e8),
    ]
    sig_spike = _evaluate_watch_stock(
        base_watch, q_spike, bars_spike, phase="上午主攻", elapsed_frac=0.45, theme_bm_warn=False, now_str="2026-12-07 10:25:00"
    )
    assert sig_spike.signal_code == "TAKE_PROFIT"
    assert sig_spike.action_verb == "先卖一半"
    assert "主动高抛" in sig_spike.guidance

    # 2. Broken limit-up (炸板分歧 · 先卖一半)
    q_broken = StockQuote(
        code="002261", name="算力龙头", board=BoardType.MAIN,
        price=21.45, prev_close=20.0, open_price=20.50, high=22.00, low=20.45,
        pct_chg=7.25, amount_yi=22.0, volume_hands=1030000, turnover_pct=15.0, limit_up_price=22.00,
    )
    bars_broken = [
        MinuteBar(time="0930", price=20.50, cum_volume_hands=200000, cum_amount=4.10e8),
        MinuteBar(time="1040", price=21.45, cum_volume_hands=1030000, cum_amount=22.0e8),
    ]
    sig_broken = _evaluate_watch_stock(
        base_watch, q_broken, bars_broken, phase="上午主攻", elapsed_frac=0.48, theme_bm_warn=False, now_str="2026-12-07 10:40:00"
    )
    assert sig_broken.signal_code == "TAKE_PROFIT"
    assert "炸板" in sig_broken.signal_label
    assert sig_broken.action_verb == "先卖一半"

    # 3. Heavy-volume breakdown below VWAP -> SELL_NOW (立即清仓) even above hard stop!
    q_dump = StockQuote(
        code="002261", name="算力龙头", board=BoardType.MAIN,
        price=19.35, prev_close=20.0, open_price=20.40, high=20.85, low=19.30,
        pct_chg=-3.25, amount_yi=16.0, volume_hands=790000, turnover_pct=13.5, limit_up_price=22.00,
    )
    bars_dump = [
        MinuteBar(time="0930", price=20.40, cum_volume_hands=250000, cum_amount=5.10e8),
        MinuteBar(time="1030", price=19.35, cum_volume_hands=790000, cum_amount=16.0e8),
    ]
    sig_dump = _evaluate_watch_stock(
        base_watch, q_dump, bars_dump, phase="上午主攻", elapsed_frac=0.45, theme_bm_warn=False, now_str="2026-12-07 10:30:00"
    )
    assert sig_dump.signal_code == "SELL_NOW"
    assert sig_dump.action_verb == "立即清仓"

    # 4. Tail-session unsealed profit fade -> TAKE_PROFIT
    q_tail = StockQuote(
        code="002261", name="算力龙头", board=BoardType.MAIN,
        price=20.75, prev_close=20.0, open_price=20.20, high=21.20, low=20.15,
        pct_chg=3.75, amount_yi=19.0, volume_hands=925000, turnover_pct=12.0, limit_up_price=22.00,
    )
    bars_tail = [
        MinuteBar(time="0930", price=20.20, cum_volume_hands=200000, cum_amount=4.04e8),
        MinuteBar(time="1440", price=20.75, cum_volume_hands=925000, cum_amount=19.0e8),
    ]
    sig_tail = _evaluate_watch_stock(
        base_watch, q_tail, bars_tail, phase="尾盘风控", elapsed_frac=0.90, theme_bm_warn=False, now_str="2026-12-07 14:40:00"
    )
    assert sig_tail.signal_code == "TAKE_PROFIT"
    assert "尾盘" in sig_tail.signal_label

    # 5. Proactive sell_hint even when watch.holding == False!
    unheld_watch = base_watch.model_copy(update={"holding": False, "cost_price": 0.0})
    sig_unheld_broken = _evaluate_watch_stock(
        unheld_watch, q_broken, bars_broken, phase="上午主攻", elapsed_frac=0.48, theme_bm_warn=False, now_str="2026-12-07 10:40:00"
    )
    assert sig_unheld_broken.sell_hint
    assert "炸板" in sig_unheld_broken.sell_hint

    # 6. Debounce state machine NEVER delays SELL_NOW even if ticker was locked in BUY_NOW!
    state: dict = {}
    buy_sig = LiveSignalItem(
        watch=unheld_watch, price=20.6, prev_close=20.0, pct_chg=3.0,
        vwap_diff_pct=1.0, up_vol_ratio_pct=65.0,
        signal_code="BUY_NOW", signal_label="触发买点", action_verb="买入首仓", urgency="high",
    )
    s1 = apply_signal_debounce(buy_sig, state, now_ts=100.0)
    assert s1.signal_code == "BUY_NOW" and s1.signal_locked is True

    sell_sig = LiveSignalItem(
        watch=base_watch, price=18.5, prev_close=20.0, pct_chg=-7.5,
        vwap_diff_pct=-3.5, up_vol_ratio_pct=30.0,
        signal_code="SELL_NOW", signal_label="触及止损 · 立即清仓", action_verb="立即清仓", urgency="danger",
    )
    s2 = apply_signal_debounce(sell_sig, state, now_ts=110.0)
    assert s2.signal_code == "SELL_NOW"
    assert s2.signal_locked is False
    assert "零延迟" in s2.stability_note
