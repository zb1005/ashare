from __future__ import annotations

from ashare_hunter.models import MarketActionGate, MarketSentiment, MarketSnapshot, SessionType, ThemeHeat


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def build_market_action_gate(
    *,
    sentiment: MarketSentiment,
    themes: list[ThemeHeat] | None = None,
    prev_mainline_ids: list[str] | None = None,
    macro_risk_score: float | None = None,
    macro_risk_label: str = "",
) -> MarketActionGate:
    """Top-level Go / No-Go trading discipline gate separating 'worth attacking' from 'stay in cash'."""
    reasons: list[str] = []
    theme_list = list(themes or [])
    active_mainlines = [t for t in theme_list if t.is_mainline]
    prev_ids = list(prev_mainline_ids or [])

    # 1. Mainline Continuity vs One-Day Electric-Fan Rotation (电风扇检测)
    if not active_mainlines:
        continuity = "无明确主线"
    elif prev_ids:
        cur_top_ids = [t.theme_id for t in active_mainlines]
        cur_by_id = {t.theme_id: t for t in theme_list}
        prev_leader = cur_by_id.get(prev_ids[0])
        if prev_ids[0] in cur_top_ids:
            continuity = "主线连续发酵"
        elif prev_leader is not None and prev_leader.avg_pct_chg <= -0.8:
            continuity = "一日游电风扇警示"
        else:
            continuity = "常规轮动"
    else:
        continuity = "主线连续发酵" if (active_mainlines and active_mainlines[0].heat_score >= 58.0) else "常规轮动"

    nuc_cnt = sentiment.high_board_nuclear_count
    nuc_stocks = list(sentiment.high_board_nuclear_stocks)
    is_non_tech = sentiment.style_regime == "非科技主线(逆风警示)"
    is_macro_risk_off = macro_risk_score is not None and macro_risk_score < 42.0
    macro_hint = (
        f"{macro_risk_label}({macro_risk_score:.0f}/100)"
        if (macro_risk_score is not None and macro_risk_label)
        else ""
    )

    if nuc_cnt >= 1:
        reasons.append(f"昨日高标核按钮负反馈（{nuc_cnt}只：{'、'.join(nuc_stocks[:3])}），高位接力承压")
    if sentiment.stage in ("冰点期", "退潮期"):
        reasons.append(f"短线情绪处于【{sentiment.stage}】（{sentiment.score:.0f}分，跌停 {sentiment.dt_count} 家，昨板溢价 {sentiment.yzt_avg_premium_pct:+.2f}%）")
    elif sentiment.stage in ("高潮期", "高潮分歧"):
        reasons.append(f"短线情绪进入【{sentiment.stage}】（涨停 {sentiment.zt_count} 家，一致性透支，严防次日强分歧回撤）")
    elif sentiment.stage == "分歧期":
        reasons.append(f"短线情绪处于【分歧期】（炸板率 {sentiment.broken_rate_pct:.1f}%），需去弱留强")
    if continuity == "一日游电风扇警示":
        reasons.append("昨日科技主线今日转跌变脸，呈现「电风扇一日游」特征，严禁追高接力")
    elif continuity == "无明确主线":
        reasons.append("科技四大方向均未形成高热度强主线，个股协同助攻偏弱")
    if is_non_tech:
        dom = "/".join(sentiment.top_non_tech_industries[:2]) or "非科技"
        reasons.append(f"全市场资金聚焦非科技方向（{dom}，科技涨停仅占 {sentiment.tech_zt_share_pct:.0f}%）")
    if sentiment.liquidity_regime == "缩量轮动":
        reasons.append(f"两市成交量偏缩（{sentiment.market_amount_yi:.0f}亿），缺乏增量接力资金")
    if is_macro_risk_off:
        reasons.append(f"跨资产宏观风偏处于避险状态（{macro_hint}），不利于高弹性题材持续溢价")

    # 2. Gate Decision: Red (空仓防守) / Amber (精选试错) / Green (积极进攻)
    is_red = (
        sentiment.stage in ("冰点期", "退潮期")
        or nuc_cnt >= 2
        or (nuc_cnt >= 1 and sentiment.yzt_avg_premium_pct <= -1.0)
        or (sentiment.dt_count >= 25 and sentiment.yzt_avg_premium_pct <= -0.8)
        or (is_non_tech and sentiment.tech_zt_share_pct < 16.0 and not active_mainlines)
    )
    is_amber = (
        sentiment.stage in ("高潮期", "高潮分歧", "分歧期")
        or continuity in ("一日游电风扇警示", "无明确主线")
        or is_non_tech
        or sentiment.liquidity_regime == "缩量轮动"
        or nuc_cnt >= 1
        or is_macro_risk_off
        or sentiment.yzt_avg_premium_pct < 0.0
    )

    if is_red:
        gate_level = "空仓防守"
        gate_color = "red"
        allow_relay = False
        allow_dip = sentiment.stage != "冰点期" and nuc_cnt < 3
        max_pos = 10 if allow_dip else 0
        headline = "🔴 今日行情亮红灯：不值得追高，建议空仓防守为主（禁止矮子拔将军硬买）"
        exec_rule = (
            "严禁任何高位接力/半路追涨！持仓逢反抽减仓控回撤；空仓者耐心管住手，"
            "等高标核按钮出清或情绪冰点放量反核后再出手。"
        )
    elif is_amber:
        gate_level = "精选试错"
        gate_color = "amber"
        allow_relay = not (
            sentiment.stage in ("高潮期", "高潮分歧")
            or continuity in ("一日游电风扇警示", "无明确主线")
            or is_non_tech
            or nuc_cnt >= 1
            or is_macro_risk_off
            or sentiment.liquidity_regime == "缩量轮动"
        )
        allow_dip = True
        max_pos = 30 if not allow_relay else 45
        if sentiment.stage in ("高潮期", "高潮分歧"):
            headline = "🟡 情绪高潮警示：只持不追高、防次日强分歧（严禁追后排补涨与接力）"
            exec_rule = "高潮期切忌盲目追涨接力！已有先手核心持仓看承接锁仓，新开仓仅等次日强分歧回踩核心龙头低吸。"
        elif continuity == "一日游电风扇警示":
            headline = "🟡 电风扇轮动警示：主线持续性存疑，严禁追高只做前排核心缩量低吸"
            exec_rule = "单日脉冲极易次日闷杀，严控总仓 ≤ 30%，只看主线龙一分歧回踩 MA5/均价线低吸，绝不半路追涨。"
        else:
            headline = f"🟡 结构精选窗口（总仓上限 {max_pos}%）：只做前排真龙，过滤后排杂毛与高危接力"
            exec_rule = (
                "市场存在结构性制约因素，仅在【题材龙一 + 正宗逻辑 + 龙虎榜干净】的核心分歧买点轻仓试错，绝不追高。"
                if not allow_relay
                else "结构轮动为主，优先核心前排分歧低吸，接力仅限主线龙一换手晋级。"
            )
    else:
        gate_level = "积极进攻"
        gate_color = "green"
        allow_relay = True
        allow_dip = True
        max_pos = 70 if sentiment.liquidity_regime == "充裕增量" else 60
        if not reasons:
            reasons.append(
                f"情绪处于【{sentiment.stage}】（{sentiment.score:.0f}分，昨板溢价 {sentiment.yzt_avg_premium_pct:+.2f}%），"
                f"高标无核按钮且{continuity}，两市量能【{sentiment.liquidity_regime}】"
            )
        headline = f"🟢 短线顺风进攻窗口（总仓上限 {max_pos}%）：主线清晰、接力正反馈顺畅"
        exec_rule = "黄金做多周期：优先执行 S/A 级真龙核心的分歧低吸与健康换手接力，严守单票止损与高标加速不追铁律。"

    return MarketActionGate(
        gate_level=gate_level,
        gate_color=gate_color,
        allow_chase_relay=allow_relay,
        allow_dip_buy=allow_dip,
        max_total_position_pct=max_pos,
        high_board_nuclear_count=nuc_cnt,
        high_board_nuclear_stocks=nuc_stocks[:5],
        mainline_continuity=continuity,
        macro_risk_appetite_hint=macro_hint,
        headline=headline,
        reasons=reasons[:4],
        execution_rule=exec_rule,
    )


def evaluate_market_sentiment(snapshot: MarketSnapshot) -> MarketSentiment:
    """Quantify A-share short-term market sentiment cycle (0-100), high-board feedback, and actionable position guidance."""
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

    # Yesterday limit-up today's average premium & win rate + High-Board Nuclear Feedback (昨日≥3板高标核按钮监测)
    dt_codes = {x.code for x in snapshot.dt_pool}
    nuclear_stocks: list[str] = []
    seen_nuc: set[str] = set()
    if snapshot.yzt_pool:
        yzt_avg_premium = round(
            sum(x.pct_chg for x in snapshot.yzt_pool) / len(snapshot.yzt_pool), 2
        )
        yzt_win_rate = round(
            (sum(1 for x in snapshot.yzt_pool if x.pct_chg > 0) / len(snapshot.yzt_pool)) * 100.0, 1
        )
        for x in snapshot.yzt_pool:
            prev_h = max(x.yesterday_lbc, x.limit_up_days)
            if prev_h >= 3 and (x.code in dt_codes or x.pct_chg <= -6.0):
                if x.code not in seen_nuc:
                    seen_nuc.add(x.code)
                    nuclear_stocks.append(f"{x.name}({prev_h}板→{x.pct_chg:+.1f}%)")
    else:
        yzt_avg_premium = 0.0
        yzt_win_rate = 50.0

    # Also cross-check 5-day rolling ZT high-boards (3+ boards) dumping hard today
    for code, rec in (snapshot.recent_zt_5d or {}).items():
        if code in seen_nuc:
            continue
        hist_h = int(rec.get("max_lbc_5d") or 0)
        q = snapshot.quotes.get(code)
        if hist_h >= 3 and q is not None and (code in dt_codes or q.pct_chg <= -7.5):
            seen_nuc.add(code)
            nuclear_stocks.append(f"{q.name}({hist_h}板→{q.pct_chg:+.1f}%)")
    nuclear_count = len(nuclear_stocks)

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
    if nuclear_count >= 1:
        raw_score -= min(nuclear_count * 6.5, 16.0)
    mood_score = round(_clamp(raw_score), 1)

    # Stage classification with A-share cycle nuances (incl. high-board nuclear crash!)
    is_ebbing = (
        (dt_count >= 20 and yzt_avg_premium <= -1.0)
        or (broken_rate_pct >= 42.0 and yzt_avg_premium < 0.0 and tech_idx_avg < -0.5)
        or (nuclear_count >= 2 and yzt_avg_premium < 0.5)
    )

    if mood_score < 26.0:
        stage = "冰点期"
        position_advice = "0-1成仓防守，严禁追高，空仓等待情绪冰点放量反核信号"
    elif is_ebbing and mood_score < 54.0:
        stage = "退潮期"
        position_advice = "0-2成极轻仓防守，高标负反馈蔓延，严禁接力与追高，宁缺毋滥"
    elif mood_score >= 76.0 and broken_rate_pct >= 33.0:
        stage = "高潮分歧"
        position_advice = "3-5成仓去弱留强，禁止追后排杂毛，聚焦前排真龙强分歧低吸"
    elif mood_score >= 74.0:
        stage = "高潮期"
        position_advice = "持仓锁盈、新开仓严控追高（高潮一致次日必强分歧），仅等龙头分歧低吸"
    elif mood_score >= 54.0:
        stage = "发酵期"
        position_advice = "5-7成仓积极进攻，黄金做多窗口，重点锁定科技主线真龙与领涨先锋"
    elif mood_score >= 38.0 and (broken_rate_pct >= 32.0 or dt_count >= 15 or nuclear_count >= 1):
        stage = "分歧期"
        position_advice = "3-4成仓精选前排，等待分歧转一致确认，以核心低吸承接为主"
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
    elif (max_lbc >= 5 and (broken_rate_pct >= 32.0 or dt_count >= 18)) or (dt_count >= 25) or nuclear_count >= 2:
        regulation_env = "严控异动"
    elif max_lbc >= 5 and broken_rate_pct < 30.0 and yzt_avg_premium >= 1.5 and promotion_rate_pct >= 18.0 and nuclear_count == 0:
        regulation_env = "宽松活跃"
    else:
        regulation_env = "中性可控"

    # Two-market liquidity watermark (auction vs midday vs tail vs full-day thresholds)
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
    elif snapshot.session == SessionType.TAIL:
        liquidity_regime = "充裕增量" if market_amount_yi >= 13500.0 else ("缩量轮动" if market_amount_yi < 9000.0 else "常规均衡")
    else:
        liquidity_regime = "充裕增量" if market_amount_yi >= 15000.0 else ("缩量轮动" if market_amount_yi < 10000.0 else "常规均衡")

    session_tag = (
        "竞价"
        if snapshot.session == SessionType.AUCTION
        else (
            "午盘"
            if snapshot.session == SessionType.MIDDAY
            else ("尾盘" if snapshot.session == SessionType.TAIL else "全天")
        )
    )
    nuc_part = f" · 高标核按钮 {nuclear_count} 家" if nuclear_count > 0 else ""
    summary = (
        f"{session_tag}情绪 {mood_score} 分（{stage}）：涨停 {zt_count} 家 / 炸板 {zb_count} 家"
        f"（炸板率 {broken_rate_pct}%）/ 跌停 {dt_count} 家{nuc_part}，最高连板 {max_lbc} 板"
        f"{'（' + '、'.join(max_lbc_stocks) + '）' if max_lbc_stocks else ''}，"
        f"晋级率 {promotion_rate_pct}% · 监管环境【{regulation_env}】· 高度【{height_regime}】· 流动性【{liquidity_regime}】；"
        f"昨日涨停今日均溢价 {yzt_avg_premium:+.2f}%（胜率 {yzt_win_rate}%）。"
    )

    sent = MarketSentiment(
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
        high_board_nuclear_count=nuclear_count,
        high_board_nuclear_stocks=nuclear_stocks[:5],
    )
    sent.action_gate = build_market_action_gate(sentiment=sent)
    return sent
