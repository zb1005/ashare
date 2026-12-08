from __future__ import annotations

from ashare_hunter.models import MarketSentiment, MarketSnapshot, SessionType


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def evaluate_market_sentiment(snapshot: MarketSnapshot) -> MarketSentiment:
    """Quantify A-share short-term market sentiment cycle (0-100) and actionable position guidance."""
    zt_count = len(snapshot.zt_pool)
    zb_count = len(snapshot.zb_pool)
    dt_count = len(snapshot.dt_pool)
    qs_count = len(snapshot.qs_pool)

    # Broken limit rate = ZB / (ZT + ZB)
    denom = zt_count + zb_count
    broken_rate_pct = round((zb_count / denom) * 100.0, 1) if denom > 0 else 0.0

    # Max consecutive board height
    max_lbc = 0
    max_lbc_stocks: list[str] = []
    for item in snapshot.zt_pool:
        if item.limit_up_days > max_lbc:
            max_lbc = item.limit_up_days
            max_lbc_stocks = [item.name]
        elif item.limit_up_days == max_lbc and max_lbc > 0:
            if len(max_lbc_stocks) < 4:
                max_lbc_stocks.append(item.name)

    # Yesterday limit-up today's average premium & win rate
    if snapshot.yzt_pool:
        yzt_avg_premium = round(
            sum(x.pct_chg for x in snapshot.yzt_pool) / len(snapshot.yzt_pool), 2
        )
        yzt_win_rate = round(
            (sum(1 for x in snapshot.yzt_pool if x.pct_chg > 0) / len(snapshot.yzt_pool)) * 100.0, 1
        )
    else:
        yzt_avg_premium = 0.0
        yzt_win_rate = 50.0

    # Index snapshot
    idx_map = {idx.code: idx for idx in snapshot.indices}
    sh_pct = idx_map.get("sh000001").pct_chg if "sh000001" in idx_map else 0.0
    cyb_pct = idx_map.get("sz399006").pct_chg if "sz399006" in idx_map else 0.0
    kc50_pct = idx_map.get("sh000688").pct_chg if "sh000688" in idx_map else 0.0
    sh_amt = idx_map.get("sh000001").amount_yi if "sh000001" in idx_map else 0.0
    sz_amt = idx_map.get("sz399001").amount_yi if "sz399001" in idx_map else 0.0
    market_amount_yi = round(sh_amt + sz_amt, 1)

    # Midday ZT count is naturally smaller than full day; scale threshold slightly
    zt_target = 60.0 if snapshot.session == SessionType.MIDDAY else 85.0

    # Component scores (0-100)
    zt_score = _clamp((zt_count / zt_target) * 78.0 + min(max_lbc, 7) * 3.5)
    dt_penalty = _clamp(dt_count * 2.2, 0.0, 55.0)
    broken_score = _clamp(100.0 - max(broken_rate_pct - 18.0, 0.0) * 2.2)
    yzt_score = _clamp(50.0 + yzt_avg_premium * 9.5 + (yzt_win_rate - 50.0) * 0.45)
    tech_idx_avg = (cyb_pct + kc50_pct) / 2.0
    index_score = _clamp(50.0 + sh_pct * 12.0 + tech_idx_avg * 14.0)

    raw_score = (
        zt_score * 0.30
        + yzt_score * 0.25
        + index_score * 0.20
        + broken_score * 0.15
        + _clamp(100.0 - dt_penalty * 1.6) * 0.10
    )
    if dt_count >= 25:
        raw_score -= min((dt_count - 20) * 0.6, 15.0)
    mood_score = round(_clamp(raw_score), 1)

    # Stage classification with A-share cycle nuances
    is_ebbing = (
        (dt_count >= 20 and yzt_avg_premium <= -1.0)
        or (broken_rate_pct >= 42.0 and yzt_avg_premium < 0.0 and tech_idx_avg < -0.5)
    )

    if mood_score < 26.0:
        stage = "冰点期"
        position_advice = "0-2成仓防守，严控追高，仅观察抗跌核心活口或等待放量反核信号"
    elif is_ebbing and mood_score < 52.0:
        stage = "退潮期"
        position_advice = "1-3成轻仓防守，回避中位跟风股与高位放量滞涨股，宁缺毋滥"
    elif mood_score >= 76.0 and broken_rate_pct >= 33.0:
        stage = "高潮分歧"
        position_advice = "4-6成仓去弱留强，严防后排掉队，聚焦双料核心龙分歧低吸"
    elif mood_score >= 74.0:
        stage = "高潮期"
        position_advice = "5-7成仓顺势做多前排核心，不追后排补涨杂毛，谨防次日强分歧"
    elif mood_score >= 54.0:
        stage = "发酵期"
        position_advice = "5-8成仓积极进攻，黄金做多窗口，重点锁定科技主线人气龙与领涨先锋"
    elif mood_score >= 38.0 and (broken_rate_pct >= 32.0 or dt_count >= 15):
        stage = "分歧期"
        position_advice = "3-5成仓精选前排，等待分歧转一致确认，以低吸承接和弱转强为主"
    else:
        stage = "修复期"
        position_advice = "3-5成仓试错新主线先锋，优先选择率先走强、放量站稳均线的领涨龙"

    # Consecutive-board promotion rate & high-board thickness (3+ boards)
    lbc2_plus = sum(1 for x in snapshot.zt_pool if x.limit_up_days >= 2)
    high_board_count = sum(1 for x in snapshot.zt_pool if x.limit_up_days >= 3)
    if snapshot.yzt_pool:
        promotion_rate_pct = round(min(100.0, (lbc2_plus / len(snapshot.yzt_pool)) * 100.0), 1)
    else:
        promotion_rate_pct = round(min(100.0, (lbc2_plus / max(zt_count, 1)) * 100.0), 1)

    # Height ceiling regime
    if max_lbc <= 3:
        height_regime = f"强压制({max_lbc}板天花板)"
    elif max_lbc <= 5:
        height_regime = f"温和震荡({max_lbc}板)"
    else:
        height_regime = f"空间打开({max_lbc}板)"

    # Regulatory atmosphere inferred from height cap + broken limit rate + relay feedback
    if max_lbc <= 3 and (broken_rate_pct >= 34.0 or yzt_avg_premium < 0.0 or promotion_rate_pct < 12.0):
        regulation_env = "高压压制"
    elif (max_lbc >= 5 and (broken_rate_pct >= 32.0 or dt_count >= 18)) or (dt_count >= 25):
        regulation_env = "严控异动"
    elif max_lbc >= 5 and broken_rate_pct < 30.0 and yzt_avg_premium >= 1.5 and promotion_rate_pct >= 18.0:
        regulation_env = "宽松活跃"
    else:
        regulation_env = "中性可控"

    # Two-market liquidity watermark (auction vs midday vs full-day thresholds)
    if snapshot.session == SessionType.AUCTION:
        if market_amount_yi <= 0:
            liquidity_regime = "盘前未撮合"
        elif market_amount_yi >= 180.0:
            liquidity_regime = "竞价放量"
        elif market_amount_yi >= 80.0:
            liquidity_regime = "竞价温和"
        else:
            liquidity_regime = "竞价偏缩"
    elif market_amount_yi <= 0:
        liquidity_regime = "常规均衡"
    elif snapshot.session == SessionType.MIDDAY:
        liquidity_regime = "充裕增量" if market_amount_yi >= 9500.0 else ("缩量轮动" if market_amount_yi < 6500.0 else "常规均衡")
    else:
        liquidity_regime = "充裕增量" if market_amount_yi >= 15000.0 else ("缩量轮动" if market_amount_yi < 10000.0 else "常规均衡")

    session_tag = (
        "竞价"
        if snapshot.session == SessionType.AUCTION
        else ("午盘" if snapshot.session == SessionType.MIDDAY else "全天")
    )
    summary = (
        f"{session_tag}情绪 {mood_score} 分（{stage}）：涨停 {zt_count} 家 / 炸板 {zb_count} 家"
        f"（炸板率 {broken_rate_pct}%）/ 跌停 {dt_count} 家，最高连板 {max_lbc} 板"
        f"{'（' + '、'.join(max_lbc_stocks) + '）' if max_lbc_stocks else ''}，"
        f"晋级率 {promotion_rate_pct}% · 监管环境【{regulation_env}】· 高度【{height_regime}】· 流动性【{liquidity_regime}】；"
        f"昨日涨停今日均溢价 {yzt_avg_premium:+.2f}%（胜率 {yzt_win_rate}%）。"
    )

    return MarketSentiment(
        score=mood_score,
        stage=stage,
        position_advice=position_advice,
        summary=summary,
        zt_count=zt_count,
        zb_count=zb_count,
        dt_count=dt_count,
        qs_count=qs_count,
        broken_rate_pct=broken_rate_pct,
        max_lbc=max_lbc,
        max_lbc_stocks=max_lbc_stocks,
        yzt_avg_premium_pct=yzt_avg_premium,
        yzt_win_rate_pct=yzt_win_rate,
        sh_pct=round(sh_pct, 2),
        cyb_pct=round(cyb_pct, 2),
        kc50_pct=round(kc50_pct, 2),
        market_amount_yi=market_amount_yi,
        promotion_rate_pct=promotion_rate_pct,
        high_board_count=high_board_count,
        height_regime=height_regime,
        regulation_env=regulation_env,
        liquidity_regime=liquidity_regime,
    )
