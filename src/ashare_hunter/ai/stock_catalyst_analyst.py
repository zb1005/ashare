from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any

import requests

from ashare_hunter.ai.etf_macro_analyst import fetch_market_macro_news
from ashare_hunter.ai.llm_analyst import _extract_json_object
from ashare_hunter.config import LlmConfig
from ashare_hunter.engine.theme_radar import NON_TECH_PRIMARY_INDUSTRIES
from ashare_hunter.models import (
    DragonCatalystVerdict,
    ScanReport,
    StockCandidate,
    StockDragonBrief,
)

CHINA_TZ = timezone(timedelta(hours=8))

_ALLOWED_AUTH_GRADES = (
    "正宗核心真龙",
    "产业链强受益",
    "情绪接力博弈",
    "蹭概念边缘杂毛",
    "逻辑证伪警示",
)

_ALLOWED_CATALYST_LEVELS = (
    "国家级/产业重磅",
    "行业事件催化",
    "纯资金情绪轮动",
    "利空/证伪风险",
)

_THEME_NEWS_KWS: dict[str, tuple[str, ...]] = {
    "ai": ("人工智能", "AI", "大模型", "DeepSeek", "算力", "光模块", "CPO", "液冷", "智能体", "英伟达", "服务器"),
    "domestic_sub": ("半导体", "芯片", "GPU", "光刻", "存储", "信创", "国产替代", "自主可控", "晶圆", "海光"),
    "huawei": ("华为", "鸿蒙", "昇腾", "海思", "鲲鹏", "星闪", "智驾", "问界"),
    "frontier_tech": ("机器人", "人形机器人", "具身智能", "商业航天", "卫星", "航天装备", "低空", "固态电池", "脑机", "核聚变", "6G"),
}


def _match_stock_news(cand: StockCandidate, news_dicts: list[dict[str, str]]) -> list[dict[str, str]]:
    kws: list[str] = [cand.name]
    kws.extend(_THEME_NEWS_KWS.get(cand.primary_theme_id, ()))
    for concept in cand.matched_concepts[:4]:
        if len(concept) >= 2 and concept not in kws:
            kws.append(concept)
    out: list[dict[str, str]] = []
    for n in news_dicts:
        hay = f"{n.get('title', '')} {n.get('summary', '')}"
        if any(k in hay for k in kws):
            out.append(n)
        if len(out) >= 3:
            break
    return out


def _select_stocks_for_catalyst_review(report: ScanReport, max_items: int = 12) -> list[StockCandidate]:
    picked: list[StockCandidate] = []
    seen: set[str] = set()
    for pool in (report.buyable_picks, report.benchmarks):
        for c in pool:
            if c.code not in seen and len(picked) < max_items:
                seen.add(c.code)
                picked.append(c)
    return picked


def _is_hard_blocked_stock(c: StockCandidate) -> bool:
    lhb_bad = bool(c.dragon_tiger and c.dragon_tiger.seat_verdict.startswith("🔴"))
    stage_bad = c.lifecycle_stage.startswith(("⚡ 一致加速鱼尾", "💀 高位派发"))
    return (
        c.tradeability.verdict == "建议放弃"
        or c.tradeability.regulation_risk == "红线警戒"
        or lhb_bad
        or stage_bad
    )


def _build_rule_dragon_brief(
    report: ScanReport,
    news_dicts: list[dict[str, str]],
    warning_note: str = "",
) -> StockDragonBrief:
    """Zero-cost deterministic catalyst + authenticity + LHB/lifecycle baseline."""
    sent = report.sentiment
    gate = sent.action_gate
    mainlines = [t for t in report.themes if t.is_mainline]
    now_str = datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")

    # 1. Market catalyst & sustainability verdict
    if gate.gate_color == "red":
        sust = "退潮防守"
    elif gate.mainline_continuity == "一日游电风扇警示":
        sust = "一日游电风扇"
    elif mainlines and gate.mainline_continuity == "主线连续发酵" and sent.stage in ("发酵期", "修复期"):
        sust = "中期强主线"
    elif mainlines:
        sust = "阶段事件催化"
    else:
        sust = "一日游电风扇"

    ml_names = "、".join(f"{t.theme_name}(热{t.heat_score:.0f}/涨停{t.zt_count}家)" for t in mainlines[:2]) or "暂无高热度科技强主线"
    market_verdict = (
        f"行情总闸定调【{gate.gate_level} · 总仓上限 {gate.max_total_position_pct}%】· 主线持续性「{gate.mainline_continuity}」："
        f"当前科技聚焦 {ml_names}；{gate.execution_rule}"
    )

    # 2. Key risks
    key_risks: list[str] = list(gate.reasons[:3])
    lasa_stocks = [
        c.name for c in report.buyable_picks
        if c.dragon_tiger and c.dragon_tiger.seat_verdict.startswith("🔴")
    ]
    if lasa_stocks:
        key_risks.append(f"龙虎榜席位预警：{'、'.join(lasa_stocks[:3])} 存在拉萨散户接盘或机构大举净卖出，谨防次日核按钮。")
    climax_stocks = [
        c.name for c in report.buyable_picks
        if c.lifecycle_stage.startswith("⚡ 一致加速鱼尾")
    ]
    if climax_stocks:
        key_risks.append(f"龙头阶段提示：{'、'.join(climax_stocks[:3])} 已进入一致加速鱼尾区，只持不追。")
    if not key_risks:
        key_risks.append("严格执行「宁做龙一分歧、不做后排跟风」，触发止损铁律绝不扛单。")

    # 3. Per-stock authenticity & catalyst verdicts
    review_pool = _select_stocks_for_catalyst_review(report, max_items=12)
    verdicts: list[DragonCatalystVerdict] = []
    for c in review_pool:
        matched_n = _match_stock_news(c, news_dicts)
        is_non_tech_ind = (c.industry or "").strip() in NON_TECH_PRIMARY_INDUSTRIES
        lhb = c.dragon_tiger
        lhb_good = bool(lhb and lhb.seat_verdict == "🟢 机构/游资锁仓共振")
        lhb_bad = bool(lhb and lhb.seat_verdict.startswith("🔴"))
        is_dragon1 = c.theme_position_label.startswith("题材龙一")
        is_laggard = "后排跟风" in c.theme_position_label

        if _is_hard_blocked_stock(c) or c.tradeability.consensus_status == "💀 渡劫失败(利空兑现)":
            grade = "逻辑证伪警示"
            cat_lv = "利空/证伪风险"
            delta = -7.0
            why = (
                lhb.seat_summary
                if lhb_bad and lhb
                else (
                    "处于一致加速鱼尾或高位派发阶段，风险收益比失衡，严禁追最后一棒。"
                    if c.lifecycle_stage.startswith(("⚡", "💀"))
                    else "触发监管红线/公告暗雷或行情总闸硬风控，当前不具备安全博弈逻辑。"
                )
            )
            falsi = "待风险出清、充分换手回调并重新获得主力资金净买入后再观察。"
        elif is_non_tech_ind or ("官方撇清/业务占比极小" in c.tradeability.landmine_flags):
            grade = "蹭概念边缘杂毛"
            cat_lv = "纯资金情绪轮动"
            delta = -5.0
            why = f"主营所属行业（{c.industry or '非核心科技'}）或公告提示与主线关联度偏弱，属情绪映射/蹭概念特征。"
            falsi = "一旦板块前排龙一分歧或炸板，此类边缘跟风股将率先掉队核按钮。"
        elif is_dragon1 and not is_laggard and (matched_n or lhb_good or c.consensus_tag.startswith("🔥")):
            grade = "正宗核心真龙"
            cat_lv = "国家级/产业重磅" if matched_n else "行业事件催化"
            delta = 5.0 if (matched_n and lhb_good) else 3.5
            news_clue = f"；实时催化呼应《{matched_n[0]['title'][:24]}》" if matched_n else ""
            lhb_clue = f"；{lhb.seat_verdict}" if lhb_good and lhb else ""
            why = f"身居{c.primary_theme_name}【{c.theme_position_label}】且处「{c.lifecycle_stage or '主升'}」{lhb_clue}{news_clue}，资金与逻辑共识度最高。"
            falsi = f"若放量跌破止损锚 {c.key_levels.stop_loss_ref:.2f} 元或次日竞价低开核按钮，则真龙逻辑证伪。"
        elif not is_laggard and (c.theme_position_label.startswith("核心前排") or matched_n):
            grade = "产业链强受益"
            cat_lv = "行业事件催化" if matched_n else "纯资金情绪轮动"
            delta = 2.0 if matched_n else 0.0
            news_clue = f"（关联要闻：{matched_n[0]['title'][:26]}）" if matched_n else ""
            why = f"属{c.primary_theme_name}核心前排（{c.lifecycle_stage or '换手发酵'}）{news_clue}，需紧盯龙一强弱节奏。"
            falsi = f"若同题材龙一封单撤单/炸板跳水，或自身破分时均线反抽无力则果断放弃。"
        else:
            grade = "情绪接力博弈" if not is_laggard else "蹭概念边缘杂毛"
            cat_lv = "纯资金情绪轮动"
            delta = -4.0 if is_laggard else 0.0
            why = "以短线资金情绪套利为主，缺乏独立硬催化，胜率高度依赖大盘情绪与龙一脸色。"
            falsi = "大盘炸板率上升或板块分歧时切忌接盘，严格止损。"

        verdicts.append(
            DragonCatalystVerdict(
                code=c.code,
                name=c.name,
                authenticity_grade=grade,
                catalyst_level=cat_lv,
                logic_score_delta=delta,
                thesis=why,
                falsification_point=falsi,
            )
        )

    return StockDragonBrief(
        trade_date=report.trade_date,
        generated_at=now_str,
        mode="rule_catalyst_engine",
        model_name="跨源要闻与龙虎榜规则引擎 (配置 DeepSeek/千问/Ollama 可升级大模型逻辑审查)",
        market_catalyst_verdict=market_verdict,
        mainline_sustainability=sust,
        key_risks=key_risks[:4],
        stock_verdicts=verdicts,
        news_headlines=news_dicts[:10],
        warning_note=warning_note,
    )


def analyze_stock_dragon_catalysts(
    *,
    report: ScanReport,
    llm_cfg: LlmConfig,
    news_items: list[dict[str, str]] | None = None,
) -> StockDragonBrief:
    """Hybrid Short-Term Catalyst & Authenticity Strategist (live news + LHB + ActionGate + optional LLM)."""
    if news_items is not None:
        news_dicts = news_items
    elif report.data_source == "live":
        raw_news = fetch_market_macro_news(limit=18)
        news_dicts = [
            {"time": n.time, "source": n.source, "category": n.category, "title": n.title, "summary": n.summary}
            for n in raw_news
        ]
    else:
        news_dicts = []

    rule_brief = _build_rule_dragon_brief(report, news_dicts)

    api_key = llm_cfg.resolved_api_key()
    is_ollama = llm_cfg.provider == "ollama"
    if not llm_cfg.enabled or (not api_key and not is_ollama):
        return rule_brief

    sent = report.sentiment
    gate = sent.action_gate
    review_pool = _select_stocks_for_catalyst_review(report, max_items=12)

    gate_block = (
        f"交易日：{report.trade_date}（{report.session_label}）\n"
        f"行情总闸：{gate.gate_level}（总仓上限 {gate.max_total_position_pct}% · 允许接力={gate.allow_chase_relay}）\n"
        f"情绪周期：{sent.stage}（{sent.score}分）| 涨停{sent.zt_count} / 炸板{sent.zb_count}(炸板率{sent.broken_rate_pct}%) / 跌停{sent.dt_count} | 昨板溢价 {sent.yzt_avg_premium_pct:+.2f}%\n"
        f"高标核按钮：{sent.high_board_nuclear_count}家（{'、'.join(sent.high_board_nuclear_stocks) or '无'}）| 最高连板 {sent.max_lbc}板 | 主线持续性：{gate.mainline_continuity}\n"
        f"市场风格：{sent.style_regime}（科技涨停占比 {sent.tech_zt_share_pct:.0f}%）| 跨资产风偏：{gate.macro_risk_appetite_hint or '未联动'}"
    )
    news_block = "\n".join(
        f"- [{n.get('time', '')} {n.get('category', '')}] {n.get('title', '')}：{n.get('summary', '')[:95]}"
        for n in news_dicts[:16]
    ) or "（当前为离线快照，无实时财经快讯）"

    stock_lines: list[str] = []
    for c in review_pool:
        lhb_txt = c.dragon_tiger.seat_verdict if c.dragon_tiger else "近期未上龙虎榜"
        stock_lines.append(
            f"- {c.code} {c.name}（行业:{c.industry or '未知'} | 主线:{c.primary_theme_name} | 身位:{c.theme_position_label or '普通'}）: "
            f"今日{c.pct_chg:+.2f}% / {c.limit_up_days}连板(5日最高{c.max_lbc_5d}板) / 成交{c.amount_yi:.1f}亿 / 换手{c.turnover_pct:.1f}% | "
            f"阶段:{c.lifecycle_stage or '常规'} | 龙虎榜:{lhb_txt} | 监管:{c.tradeability.regulation_risk}(暗雷:{','.join(c.tradeability.landmine_flags) or '无'}) | "
            f"量化结论:{c.tradeability.verdict}(分{c.tradeability.win_rate_score:.0f}, 盈亏比1:{c.execution_playbook.risk_reward_ratio:.1f}) | "
            f"F10核心逻辑:{(c.core_logic or '')[:80]}"
        )
    stocks_block = "\n".join(stock_lines)

    system_prompt = (
        "你是A股顶级短线游资与产业基本面双修的首席策略审查官。你的核心职责是帮交易员提高胜率、严防踩坑：\n"
        "1. 严格区分「国家级/产业重磅真催化」vs「一日游电风扇/小作文情绪套利」；\n"
        "2. 严格区分「正宗核心真龙」vs「蹭概念边缘杂毛」（主营无关、仅蹭标签的股必须大胆定级为蹭概念边缘杂毛并扣分！）；\n"
        "3. 绝对风控铁律：凡是量化已判「建议放弃」「红线警戒」「拉萨散户接盘警示」「机构大举净卖出」「一致加速鱼尾(只持不追)」「高位派发」的股票，"
        "你只能给 '逻辑证伪警示' 或 '蹭概念边缘杂毛'，且 logic_score_delta 必须 <= 0，绝不可鼓动追高！\n"
        "严禁编造未提供的事实！只输出一个合法 JSON 对象，含以下键：\n"
        "1. market_catalyst_verdict: 字符串(2句话，明确回答今天这波行情值不值得追、核心催化成色如何)\n"
        "2. mainline_sustainability: 必须为 '中期强主线'|'阶段事件催化'|'一日游电风扇'|'退潮防守' 之一\n"
        "3. key_risks: 字符串数组(2-3条，当下最要命的吃面风险点)\n"
        "4. stock_verdicts: 数组(覆盖上面列出的股票代码)，每条含 {"
        "code, name, "
        "authenticity_grade('正宗核心真龙'|'产业链强受益'|'情绪接力博弈'|'蹭概念边缘杂毛'|'逻辑证伪警示'), "
        "catalyst_level('国家级/产业重磅'|'行业事件催化'|'纯资金情绪轮动'|'利空/证伪风险'), "
        "logic_score_delta(浮点数 -10 到 +8), "
        "thesis(1句话讲透正宗度、催化真伪与筹码质量), "
        "falsification_point(1句话写明次日或盘中逻辑证伪信号)}"
    )
    user_prompt = (
        f"【一、短线行情总闸与情绪周期】\n{gate_block}\n\n"
        f"【二、实时重磅财经与行业快讯】\n{news_block}\n\n"
        f"【三、核心候选龙头明细】\n{stocks_block}"
    )

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        resp = requests.post(
            f"{llm_cfg.resolved_base_url()}/chat/completions",
            headers=headers,
            json={
                "model": llm_cfg.resolved_model(),
                "temperature": 0.2,
                "max_tokens": 2000,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            },
            timeout=max(llm_cfg.timeout_sec, 20),
        )
        resp.raise_for_status()
        content = (((resp.json().get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
        parsed = _extract_json_object(content)

        cand_map = {c.code: c for c in (list(report.buyable_picks) + list(report.benchmarks))}
        verdicts: list[DragonCatalystVerdict] = []
        seen_v: set[str] = set()
        for rv in (parsed.get("stock_verdicts") or []):
            if not isinstance(rv, dict):
                continue
            code = re.sub(r"[^0-9]", "", str(rv.get("code") or ""))[-6:]
            if len(code) != 6 or code in seen_v:
                continue
            seen_v.add(code)
            grade = str(rv.get("authenticity_grade") or "产业链强受益").strip()
            if grade not in _ALLOWED_AUTH_GRADES:
                grade = "产业链强受益"
            cat_lv = str(rv.get("catalyst_level") or "行业事件催化").strip()
            if cat_lv not in _ALLOWED_CATALYST_LEVELS:
                cat_lv = "行业事件催化"
            try:
                delta = max(-10.0, min(8.0, float(rv.get("logic_score_delta") or 0.0)))
            except (TypeError, ValueError):
                delta = 0.0

            # Hard Guardrail: LLM can NEVER upgrade hard-blocked/Lasa/climax-tail/red-gate stocks!
            c_ref = cand_map.get(code)
            if c_ref and _is_hard_blocked_stock(c_ref):
                grade = "逻辑证伪警示"
                cat_lv = "利空/证伪风险"
                delta = min(delta, -4.0)
            elif gate.gate_color == "red":
                delta = min(delta, 0.0)

            verdicts.append(
                DragonCatalystVerdict(
                    code=code,
                    name=str(rv.get("name") or (c_ref.name if c_ref else "")).strip(),
                    authenticity_grade=grade,
                    catalyst_level=cat_lv,
                    logic_score_delta=round(delta, 1),
                    thesis=str(rv.get("thesis") or "").strip()[:160],
                    falsification_point=str(rv.get("falsification_point") or "").strip()[:140],
                )
            )

        for rb_v in rule_brief.stock_verdicts:
            if rb_v.code not in seen_v:
                verdicts.append(rb_v)

        sust = str(parsed.get("mainline_sustainability") or rule_brief.mainline_sustainability).strip()
        if sust not in ("中期强主线", "阶段事件催化", "一日游电风扇", "退潮防守"):
            sust = rule_brief.mainline_sustainability
        if gate.gate_color == "red":
            sust = "退潮防守"

        key_risks = [str(x).strip() for x in (parsed.get("key_risks") or []) if str(x).strip()][:4] or rule_brief.key_risks
        return StockDragonBrief(
            trade_date=report.trade_date,
            generated_at=datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S"),
            mode="llm",
            model_name=f"{llm_cfg.provider} / {llm_cfg.resolved_model()}",
            market_catalyst_verdict=str(parsed.get("market_catalyst_verdict") or rule_brief.market_catalyst_verdict).strip(),
            mainline_sustainability=sust,
            key_risks=key_risks,
            stock_verdicts=verdicts,
            news_headlines=news_dicts[:10],
        )
    except Exception as exc:
        rule_brief.warning_note = (
            f"大模型催化审查调用失败（{exc.__class__.__name__}: {str(exc)[:80]}），已自动降级为内置要闻与龙虎榜规则引擎。"
        )
        return rule_brief


def apply_dragon_brief_to_report(report: ScanReport, brief: StockDragonBrief) -> ScanReport:
    """Apply StockDragonBrief verdicts idempotently onto a ScanReport without violating hard risk guardrails."""
    v_map = {v.code: v for v in brief.stock_verdicts}
    is_red_gate = report.sentiment.action_gate.gate_color == "red"

    def _apply_list(items: list[StockCandidate]) -> None:
        for c in items:
            v = v_map.get(c.code)
            if v is None:
                continue
            prev_delta = c.catalyst_score_delta
            new_delta = round(max(-10.0, min(8.0, v.logic_score_delta)), 1)
            c.catalyst_grade = v.authenticity_grade
            c.catalyst_thesis = v.thesis
            c.catalyst_falsification = v.falsification_point
            c.catalyst_score_delta = new_delta

            if not _is_hard_blocked_stock(c):
                adj = (new_delta - prev_delta) * 0.55
                if is_red_gate and adj > 0:
                    adj = 0.0
                c.tradeability.win_rate_score = round(max(0.0, min(100.0, c.tradeability.win_rate_score + adj)), 1)
                # If flagged as buzzword collector or falsified logic, cap at B级轻仓试错 / 谨慎试错!
                if v.authenticity_grade in ("蹭概念边缘杂毛", "逻辑证伪警示"):
                    if c.tradeability.verdict == "优选可做":
                        c.tradeability.verdict = "谨慎试错"
                        c.tradeability.position_cap = "单票 ≤ 10%（逻辑纯度偏弱，严控仓位）"
                    if c.execution_playbook.priority_tier in ("S级核心焦点", "A级优选执行"):
                        c.execution_playbook.priority_tier = "B级轻仓试错"

    _apply_list(report.buyable_picks)
    _apply_list(report.popularity_leaders)
    _apply_list(report.rally_leaders)
    _apply_list(report.benchmarks)
    report.dragon_brief = brief
    return report
