from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any

import requests

from ashare_hunter.ai.etf_macro_analyst import fetch_market_macro_news
from ashare_hunter.ai.llm_analyst import (
    _extract_json_object,
    build_llm_chat_payload,
    parse_llm_json_response,
)
from ashare_hunter.config import LlmConfig
from ashare_hunter.engine.theme_radar import NON_TECH_PRIMARY_INDUSTRIES
from ashare_hunter.engine.theme_reliability import (
    classify_supply_chain,
    detect_news_macro_signals,
)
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


def _select_stocks_for_catalyst_review(report: ScanReport, max_items: int = 14) -> list[StockCandidate]:
    picked: list[StockCandidate] = []
    seen: set[str] = set()
    for pool in (report.core_dragons, report.buyable_picks, report.benchmarks):
        for c in pool:
            if c.code not in seen and len(picked) < max_items:
                seen.add(c.code)
                picked.append(c)
    return picked


def _is_logic_broken_stock(c: StockCandidate) -> bool:
    """True only when the stock's thesis/structure is genuinely broken or falsified (not merely overextended/sealed)."""
    lhb_bad = bool(c.dragon_tiger and c.dragon_tiger.seat_verdict.startswith("🔴"))
    distributing = c.lifecycle_stage.startswith("💀 高位派发")
    failed_trial = c.tradeability.consensus_status == "💀 渡劫失败(利空兑现)"
    severe_landmine = any(
        any(k in flag for k in ("减持", "立案", "处罚", "业绩暴雷", "退市", "ST"))
        for flag in (c.tradeability.landmine_flags or [])
    )
    return lhb_bad or distributing or failed_trial or severe_landmine


def _is_hard_blocked_stock(c: StockCandidate) -> bool:
    """True when the stock must be blocked from immediate buy recommendations (t1_final_picks / positive delta)."""
    stage_bad = c.lifecycle_stage.startswith(("⚡ 一致加速鱼尾", "💀 高位派发"))
    return (
        _is_logic_broken_stock(c)
        or c.tradeability.verdict == "建议放弃"
        or c.tradeability.regulation_risk == "红线警戒"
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
    review_pool = _select_stocks_for_catalyst_review(report, max_items=14)
    verdicts: list[DragonCatalystVerdict] = []
    for c in review_pool:
        matched_n = _match_stock_news(c, news_dicts)
        is_non_tech_ind = (c.industry or "").strip() in NON_TECH_PRIMARY_INDUSTRIES
        lhb = c.dragon_tiger
        lhb_good = bool(lhb and lhb.seat_verdict == "🟢 机构/游资锁仓共振")
        lhb_bad = bool(lhb and lhb.seat_verdict.startswith("🔴"))
        is_dragon1 = c.theme_position_label.startswith("题材龙一")
        is_laggard = "后排跟风" in c.theme_position_label

        has_boilerplate_clarify = "官方撇清/业务占比极小" in c.tradeability.landmine_flags

        if _is_logic_broken_stock(c):
            grade = "逻辑证伪警示"
            cat_lv = "利空/证伪风险"
            delta = -7.0
            why = (
                lhb.seat_summary
                if lhb_bad and lhb
                else (
                    "处于高位派发/利空兑现阶段，筹码结构受损，严禁接飞刀。"
                    if c.lifecycle_stage.startswith("💀") or c.tradeability.consensus_status == "💀 渡劫失败(利空兑现)"
                    else "触发实质公告暗雷/筹码排雷硬风控，当前不具备安全博弈逻辑。"
                )
            )
            falsi = "待风险出清、充分换手回调并重新获得主力资金净买入后再观察。"
        elif is_non_tech_ind and not lhb_good:
            grade = "蹭概念边缘杂毛"
            cat_lv = "纯资金情绪轮动"
            delta = -5.0
            why = f"主营所属行业（{c.industry or '非核心科技'}）与主线偏离较远且无机构锁仓背书，属典型情绪映射/蹭概念特征。"
            falsi = "一旦板块前排龙一分歧或炸板，此类边缘跟风股将率先掉队核按钮。"
        elif has_boilerplate_clarify and not is_dragon1 and not lhb_good:
            # Routine abnormal-fluctuation clarification on non-core stock -> demote to emotion relay or buzzword if laggard
            if is_laggard:
                grade = "蹭概念边缘杂毛"
                delta = -4.5
                why = "公告澄清相关业务占比极小且同题材身位落于后排，仅属边缘情绪映射，不值得消耗 T+1 仓位。"
                falsi = "主线稍有分歧即易率先掉队，严禁追高。"
            else:
                grade = "情绪接力博弈"
                delta = -1.5
                why = "含例行异动公告撇清提示，虽暂具资金活跃度但偏情绪博弈属性，需谨防澄清兑现，严控仓位。"
                falsi = f"若次日低开核按钮或放量破止损锚 {c.key_levels.stop_loss_ref:.2f} 元，立刻离场。"
            cat_lv = "纯资金情绪轮动"
        elif is_dragon1 and not is_laggard and (matched_n or lhb_good or c.consensus_tag.startswith("🔥")):
            grade = "正宗核心真龙"
            cat_lv = "国家级/产业重磅" if matched_n else "行业事件催化"
            delta = 5.0 if (matched_n and lhb_good) else 3.5
            news_clue = f"；实时催化呼应《{matched_n[0]['title'][:24]}》" if matched_n else ""
            lhb_clue = f"；{lhb.seat_verdict}" if lhb_good and lhb else ""
            clarify_note = "（已消化例行异动澄清）" if has_boilerplate_clarify else ""
            why = f"身居{c.primary_theme_name}【{c.theme_position_label}】且处「{c.lifecycle_stage or '主升'}」{lhb_clue}{news_clue}{clarify_note}，资金与逻辑共识度最高。"
            falsi = f"若放量跌破止损锚 {c.key_levels.stop_loss_ref:.2f} 元或次日竞价低开核按钮，则真龙逻辑证伪。"
        elif not is_laggard and (c.theme_position_label.startswith(("题材龙一", "核心前排")) or matched_n):
            grade = "产业链强受益" if not has_boilerplate_clarify else "情绪接力博弈"
            cat_lv = "行业事件催化" if matched_n else "纯资金情绪轮动"
            delta = (2.0 if matched_n else 0.0) if not has_boilerplate_clarify else -0.5
            news_clue = f"（关联要闻：{matched_n[0]['title'][:26]}）" if matched_n else ""
            clarify_clue = "（含例行异动公告提示，重资金承接与纪律）" if has_boilerplate_clarify else ""
            why = f"属{c.primary_theme_name}核心前排（{c.lifecycle_stage or '换手发酵'}）{news_clue}{clarify_clue}，需紧盯龙一强弱节奏。"
            falsi = f"若同题材龙一封单撤单/炸板跳水，或自身破分时均线反抽无力则果断放弃。"
        else:
            grade = "情绪接力博弈"
            cat_lv = "纯资金情绪轮动"
            delta = -4.0 if is_laggard else 0.0
            why = (
                "属同主线后排跟风梯队，资金与辨识度弱于前排龙一，T+1 容错率偏低。"
                if is_laggard
                else "以短线资金情绪套利为主，缺乏独立硬催化，胜率高度依赖大盘情绪与龙一脸色。"
            )
            falsi = "大盘炸板率上升或板块分歧时切忌接盘，严格止损。"

        if _is_hard_blocked_stock(c) and not _is_logic_broken_stock(c):
            delta = min(delta, 0.0)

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

    # 4. T+1 Final Subtraction Referee (strictly 0–2 guns worth firing!)
    v_by_code = {v.code: v for v in verdicts}
    t1_final_picks: list[dict[str, str]] = []
    t1_skip_reasons: list[str] = []

    if gate.gate_color == "red":
        t1_skip_reasons.append(f"行情总闸亮红灯（{gate.gate_level}）：今日强制 0 枪空仓防守，宁可错过、绝不逆势硬买！")
    else:
        for c in report.buyable_picks:
            v = v_by_code.get(c.code)
            grade = v.authenticity_grade if v else ""
            if (
                len(t1_final_picks) < 2
                and not _is_hard_blocked_stock(c)
                and grade not in ("蹭概念边缘杂毛", "逻辑证伪警示")
                and "后排跟风" not in c.theme_position_label
                and c.tradeability.verdict == "优选可做"
            ):
                pb = c.execution_playbook
                t1_final_picks.append(
                    {
                        "code": c.code,
                        "name": c.name,
                        "action": c.t1_action or "🔥 今日主攻",
                        "buy_zone": f"{pb.buy_zone_low:.2f}~{pb.buy_zone_high:.2f}元",
                        "reason": f"{c.unified_identity or c.theme_position_label} · {grade or '核心主线'} · 胜率{c.tradeability.win_rate_score:.0f}分 · 盈亏比1:{pb.risk_reward_ratio:.1f}",
                        "next_day_exit": c.t1_next_day_exit or f"止损锚 {pb.hard_stop_price:.2f}元 / 目标 {pb.take_profit_price:.2f}元",
                    }
                )
            elif len(t1_skip_reasons) < 4:
                if _is_hard_blocked_stock(c):
                    t1_skip_reasons.append(f"{c.name}：触发风控/加速鱼尾/席位排雷，宁可错过不接最后一棒。")
                elif "后排跟风" in c.theme_position_label or grade == "蹭概念边缘杂毛":
                    t1_skip_reasons.append(f"{c.name}：身位靠后或偏蹭概念映射，T+1 容错率太低，直接淘汰。")
                elif c.tradeability.verdict != "优选可做":
                    t1_skip_reasons.append(f"{c.name}：当前尚在试错区（{c.tradeability.win_rate_score:.0f}分），等回踩买区 {c.execution_playbook.buy_zone_low:.2f} 元再看，不主动追高。")

    if not t1_final_picks and gate.gate_color != "red":
        t1_skip_reasons.insert(
            0,
            "今日无同时满足「非红灯总闸 + 优选可做 + 前排正宗」的必出手主攻枪，建议耐心等回踩低吸或切至 ETF 波段寻找更稳主线。",
        )

    t1_next_day_plan = (
        "T+1 铁律：买入前先定死卖点——① 次日 09:30–10:00 冲高至第一目标位或拉升无量滞涨先兑现一半锁定先手利润；"
        "② 次日若低开跌破止损锚且 15 分钟反抽不过分时均价，无条件认错离场，绝不把短线做成被动长线！"
    )

    news_macro = detect_news_macro_signals(news_items=news_dicts)
    theme_rel_verdicts: list[dict[str, Any]] = [
        {
            "theme_id": t.theme_id,
            "theme_name": t.theme_name,
            "reliability_score": round(float(t.reliability_score or 60.0), 1),
            "stance": (
                "强顺风"
                if (t.reliability_score or 60.0) >= 74.0
                else ("景气顺风" if (t.reliability_score or 60.0) >= 58.0 else ("结构分化" if (t.reliability_score or 60.0) >= 44.0 else "逆风承压"))
            ),
            "reason": t.macro_tailwind_reason or "结合20日资金持续性与实时要闻评估",
        }
        for t in report.themes
    ]
    macro_summary = (
        report.macro_backdrop_summary
        or ("；".join(news_macro["signals"][:2]) if news_macro["signals"] else "当前无极端地缘事件冲击，以20日主线资金趋势与龙一强度为锚。")
    )
    subchain_bias = dict(news_macro["chain_deltas"])
    if news_macro["signals"]:
        subchain_bias["note"] = "；".join(news_macro["signals"][:2])

    return StockDragonBrief(
        trade_date=report.trade_date,
        generated_at=now_str,
        mode="rule_catalyst_engine",
        model_name="跨源要闻与龙虎榜规则引擎 (配置 DeepSeek/千问/Ollama 可升级大模型逻辑审查)",
        market_catalyst_verdict=market_verdict,
        mainline_sustainability=sust,
        macro_environment_summary=macro_summary,
        theme_reliability_verdicts=theme_rel_verdicts,
        subchain_bias=subchain_bias,
        key_risks=key_risks[:4],
        stock_verdicts=verdicts,
        news_headlines=news_dicts[:10],
        t1_final_picks=t1_final_picks,
        t1_skip_reasons=t1_skip_reasons[:4],
        t1_next_day_plan=t1_next_day_plan,
        warning_note=warning_note,
    )


def analyze_stock_dragon_catalysts(
    *,
    report: ScanReport,
    llm_cfg: LlmConfig,
    news_items: list[dict[str, str]] | None = None,
    macro_backdrop: dict[str, Any] | None = None,
) -> StockDragonBrief:
    """Hybrid Short-Term Catalyst, Theme Macro Reliability & Authenticity Strategist (live news + LHB + ActionGate + optional LLM)."""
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
    review_pool = _select_stocks_for_catalyst_review(report, max_items=14)

    backdrop_txt = report.macro_backdrop_summary or ""
    if macro_backdrop:
        cn = str(macro_backdrop.get("custom_note") or "").strip()
        pr = str(macro_backdrop.get("preset") or "auto").strip()
        if cn or pr != "auto":
            backdrop_txt = f"用户设定宏观模式={pr}；备注={cn or '无'}；系统摘要={backdrop_txt}"

    theme_lines = [
        f"- {t.theme_id} ({t.theme_name}): 热度{t.heat_score:.1f}(多日{t.multiday_heat_score:.0f}/今{t.today_heat_score:.0f}) | 10日涨停{t.zt_count_10d}家次 | 20日均涨{t.avg_ret_20d_pct:+.1f}% | 现可靠性{t.reliability_score:.0f}({t.reliability_grade})"
        for t in report.themes
    ]
    themes_block = "\n".join(theme_lines) or "（无主线明细）"

    gate_block = (
        f"交易日：{report.trade_date}（{report.session_label}）\n"
        f"行情总闸：{gate.gate_level}（总仓上限 {gate.max_total_position_pct}% · 允许接力={gate.allow_chase_relay}）\n"
        f"情绪周期：{sent.stage}（{sent.score}分）| 涨停{sent.zt_count} / 炸板{sent.zb_count}(炸板率{sent.broken_rate_pct}%) / 跌停{sent.dt_count} | 昨板溢价 {sent.yzt_avg_premium_pct:+.2f}%\n"
        f"高标核按钮：{sent.high_board_nuclear_count}家（{'、'.join(sent.high_board_nuclear_stocks) or '无'}）| 最高连板 {sent.max_lbc}板 | 主线持续性：{gate.mainline_continuity}\n"
        f"市场风格：{sent.style_regime}（科技涨停占比 {sent.tech_zt_share_pct:.0f}%）| 跨资产风偏：{gate.macro_risk_appetite_hint or '未联动'}\n"
        f"当前宏观与地缘背景：{backdrop_txt or '请结合实时要闻与当前中美科技/芯片博弈大环境自主研判'}"
    )
    news_block = "\n".join(
        f"- [{n.get('time', '')} {n.get('category', '')}] {n.get('title', '')}：{n.get('summary', '')[:95]}"
        for n in news_dicts[:16]
    ) or "（当前为离线快照，无实时财经快讯）"

    stock_lines: list[str] = []
    for c in review_pool:
        lhb_txt = c.dragon_tiger.seat_verdict if c.dragon_tiger else "近期未上龙虎榜"
        sc_tag = c.supply_chain_tag or "泛科技链"
        rel_txt = f"{c.theme_reliability_label or '中性'}({c.theme_reliability_score:.0f}分)"
        stock_lines.append(
            f"- {c.code} {c.name}（行业:{c.industry or '未知'} | 主线:{c.primary_theme_name} | 产业链:{sc_tag}·{rel_txt} | 真龙分层:{c.dragon_buy_tier or c.unified_identity or c.theme_position_label or '普通'}）: "
            f"今日{c.pct_chg:+.2f}% / {c.limit_up_days}连板(10日最高{max(c.max_lbc_10d, c.max_lbc_5d)}板) / 成交{c.amount_yi:.1f}亿 / 换手{c.turnover_pct:.1f}% | "
            f"阶段:{c.lifecycle_stage or '常规'} | 龙虎榜:{lhb_txt} | 监管:{c.tradeability.regulation_risk}(暗雷:{','.join(c.tradeability.landmine_flags) or '无'}) | "
            f"量化结论:{c.tradeability.verdict}(分{c.tradeability.win_rate_score:.0f}, T+1动作:{c.t1_action or '-'}, 买区:{c.execution_playbook.buy_zone_low:.2f}~{c.execution_playbook.buy_zone_high:.2f}, 盈亏比1:{c.execution_playbook.risk_reward_ratio:.1f}) | "
            f"F10核心逻辑:{(c.core_logic or '')[:80]}"
        )
    stocks_block = "\n".join(stock_lines)

    system_prompt = (
        "你是A股顶级短线游资与宏观产业基本面双修的首席 T+1 减法裁判官。A股实行 T+1（今天买了明天才能卖），每一次出手都极其宝贵。\n"
        "你的核心职责是遵循「能买龙就买龙、绝不拿后排凑数、重视题材背后的宏观可靠性」三大铁律，帮交易员提高胜率：\n"
        "1. 评估四大科技主线（domestic_sub国产替代 / huawei华为生态 / ai AI人工智能 / frontier_tech泛科技前沿）及细分产业链（国产自主可控链 vs 海外算力/CPO链 vs 国产AI模型应用链 vs 前沿硬科技链）的宏观与地缘顺逆风可靠性——例如美对华芯片封锁/关税升级时，华为与国产替代逻辑最硬（强顺风），而海外CPO出口链往往逆风承压；若海外算力资本开支超预期且管制缓和，则海外CPO顺风。\n"
        "2. 严格区分「正宗核心真龙」vs「蹭概念边缘杂毛」（注意：A股连板龙头的例行异动公告几乎都会写“主营未变/业务占比小”，不要把有机构共振或真实产业链地位的龙一误判成杂毛，但主营完全无关的伪概念股必须大胆淘汰！）；\n"
        "3. 绝对风控铁律：凡是量化已判「建议放弃」「红线警戒」「拉萨散户接盘警示」「机构大举净卖出」「一致加速鱼尾(只持不追)」「高位派发」的股票，"
        "你只能给 '逻辑证伪警示' 或 '蹭概念边缘杂毛'，且 logic_score_delta 必须 <= 0，绝不可放进 t1_final_picks！行情总闸红灯时 t1_final_picks 必须为空数组 []！\n"
        "4. t1_final_picks 最多只选 0~2 只今天最值得扣动扳机的真龙股票（宁缺毋滥，没有好买点就返回 []，严禁用后排跟风凑数！），并在 t1_skip_reasons 中写明为什么其余标的宁可错过。\n"
        "严禁编造未提供的事实！只输出一个合法 JSON 对象，含以下键：\n"
        "1. market_catalyst_verdict: 字符串(2句话，明确回答今天这波行情值不值得出手、核心催化成色如何)\n"
        "2. mainline_sustainability: 必须为 '中期强主线'|'阶段事件催化'|'一日游电风扇'|'退潮防守' 之一\n"
        "3. macro_environment_summary: 字符串(1-2句话，明确当前地缘/政策/中美科技博弈大环境对A股科技各细分产业链的顺逆风影响)\n"
        "4. theme_reliability_verdicts: 数组，覆盖 domestic_sub / huawei / ai / frontier_tech，每条含 {theme_id, reliability_score(0-100浮点数), stance('强顺风'|'景气顺风'|'结构分化'|'逆风承压'), reason(1句话讲透题材背后宏观逻辑可靠性)}\n"
        "5. subchain_bias: 对象，含 {domestic_core(-15到+15), overseas_cpo(-15到+15), domestic_ai(-15到+15), frontier(-15到+15), note(1句话对比国产自主可控链 vs 海外CPO链等强弱)}\n"
        "6. key_risks: 字符串数组(2-3条，当下最要命的吃面风险点)\n"
        "7. t1_final_picks: 数组(0~2条)，每条含 {code, name, action('🔥 今日主攻'|'🎯 等回踩低吸'), buy_zone, reason(1句话讲透为什么它是今天最值得出手的1枪), next_day_exit(1句话写死明天怎么卖/怎么止损)}\n"
        "8. t1_skip_reasons: 字符串数组(2-3条，明确解释为什么其他候选宁可错过不乱出手)\n"
        "9. t1_next_day_plan: 字符串(1-2句话，T+1次日早盘兑现与止损总纲)\n"
        "10. stock_verdicts: 数组(覆盖上面列出的股票代码)，每条含 {"
        "code, name, "
        "authenticity_grade('正宗核心真龙'|'产业链强受益'|'情绪接力博弈'|'蹭概念边缘杂毛'|'逻辑证伪警示'), "
        "catalyst_level('国家级/产业重磅'|'行业事件催化'|'纯资金情绪轮动'|'利空/证伪风险'), "
        "logic_score_delta(浮点数 -10 到 +8), "
        "thesis(1句话讲透正宗度、催化真伪、产业链顺逆风与筹码质量), "
        "falsification_point(1句话写明次日或盘中逻辑证伪信号)}"
    )
    user_prompt = (
        f"【一、短线行情总闸、情绪周期与宏观背景】\n{gate_block}\n\n"
        f"【二、四大科技主线当前多日资金与热度】\n{themes_block}\n\n"
        f"【三、实时重磅财经与行业快讯】\n{news_block}\n\n"
        f"【四、核心真龙与候选标的明细】\n{stocks_block}"
    )

    endpoint, headers, payload, timeout = build_llm_chat_payload(
        llm_cfg,
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        max_tokens=3200,
        temperature=0.2,
        json_mode=True,
    )

    try:
        resp = requests.post(
            endpoint,
            headers=headers,
            json=payload,
            timeout=timeout,
        )
        parsed = parse_llm_json_response(resp)

        cand_map = {
            c.code: c
            for c in (list(report.core_dragons) + list(report.buyable_picks) + list(report.benchmarks))
        }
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

            # Hard Guardrail: LLM can NEVER upgrade logic-broken or hard-blocked/climax-tail/red-gate stocks!
            c_ref = cand_map.get(code)
            if c_ref and _is_logic_broken_stock(c_ref):
                grade = "逻辑证伪警示"
                cat_lv = "利空/证伪风险"
                delta = min(delta, -4.0)
            elif c_ref and _is_hard_blocked_stock(c_ref):
                delta = min(delta, 0.0)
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

        # Parse LLM theme reliability verdicts & subchain_bias safely
        theme_name_by_id = {t.theme_id: t.theme_name for t in report.themes}
        llm_theme_verdicts: list[dict[str, Any]] = []
        seen_tids: set[str] = set()
        for tv in (parsed.get("theme_reliability_verdicts") or []):
            if not isinstance(tv, dict):
                continue
            tid = str(tv.get("theme_id") or "").strip()
            if not tid or tid in seen_tids:
                continue
            seen_tids.add(tid)
            try:
                r_sc = round(max(15.0, min(98.0, float(tv.get("reliability_score") or 60.0))), 1)
            except (TypeError, ValueError):
                r_sc = 60.0
            st = str(tv.get("stance") or "结构分化").strip()
            if st not in ("强顺风", "景气顺风", "结构分化", "逆风承压"):
                st = "强顺风" if r_sc >= 74 else ("景气顺风" if r_sc >= 58 else ("结构分化" if r_sc >= 44 else "逆风承压"))
            llm_theme_verdicts.append(
                {
                    "theme_id": tid,
                    "theme_name": theme_name_by_id.get(tid, str(tv.get("theme_name") or tid)),
                    "reliability_score": r_sc,
                    "stance": st,
                    "reason": str(tv.get("reason") or "").strip()[:120],
                }
            )
        if not llm_theme_verdicts:
            llm_theme_verdicts = rule_brief.theme_reliability_verdicts

        raw_sb = parsed.get("subchain_bias") if isinstance(parsed.get("subchain_bias"), dict) else {}
        llm_subchain: dict[str, Any] = {}
        for k in ("domestic_core", "overseas_cpo", "domestic_ai", "frontier"):
            try:
                llm_subchain[k] = round(max(-15.0, min(15.0, float(raw_sb.get(k) or 0.0))), 1)
            except (TypeError, ValueError):
                llm_subchain[k] = 0.0
        if raw_sb.get("note"):
            llm_subchain["note"] = str(raw_sb.get("note")).strip()[:160]
        elif rule_brief.subchain_bias.get("note"):
            llm_subchain["note"] = rule_brief.subchain_bias["note"]

        macro_env_summary = str(parsed.get("macro_environment_summary") or rule_brief.macro_environment_summary).strip()[:200]

        # Sanitize T+1 Final Referee picks (hard guardrail: max 2, never hard-blocked, empty on Red Gate)
        t1_final_picks: list[dict[str, str]] = []
        if gate.gate_color != "red":
            for rp in (parsed.get("t1_final_picks") or []):
                if not isinstance(rp, dict) or len(t1_final_picks) >= 2:
                    continue
                p_code = re.sub(r"[^0-9]", "", str(rp.get("code") or ""))[-6:]
                c_ref = cand_map.get(p_code)
                if c_ref is None or _is_hard_blocked_stock(c_ref) or not c_ref.buyable:
                    continue
                t1_final_picks.append(
                    {
                        "code": p_code,
                        "name": str(rp.get("name") or c_ref.name).strip(),
                        "action": str(rp.get("action") or c_ref.t1_action or "🔥 今日主攻").strip()[:20],
                        "buy_zone": str(rp.get("buy_zone") or f"{c_ref.execution_playbook.buy_zone_low:.2f}~{c_ref.execution_playbook.buy_zone_high:.2f}元").strip()[:40],
                        "reason": str(rp.get("reason") or "").strip()[:140],
                        "next_day_exit": str(rp.get("next_day_exit") or c_ref.t1_next_day_exit or "").strip()[:140],
                    }
                )
        t1_skip_reasons = [
            str(x).strip()[:140] for x in (parsed.get("t1_skip_reasons") or []) if str(x).strip()
        ][:4] or rule_brief.t1_skip_reasons
        t1_next_day_plan = str(parsed.get("t1_next_day_plan") or rule_brief.t1_next_day_plan).strip()[:240]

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
            macro_environment_summary=macro_env_summary,
            theme_reliability_verdicts=llm_theme_verdicts,
            subchain_bias=llm_subchain,
            key_risks=key_risks,
            stock_verdicts=verdicts,
            news_headlines=news_dicts[:10],
            t1_final_picks=t1_final_picks,
            t1_skip_reasons=t1_skip_reasons,
            t1_next_day_plan=t1_next_day_plan,
        )
    except Exception as exc:
        rule_brief.warning_note = (
            f"大模型催化审查调用失败（{exc.__class__.__name__}: {str(exc)[:80]}），已自动降级为内置要闻与龙虎榜规则引擎。"
        )
        return rule_brief


def apply_dragon_brief_to_report(report: ScanReport, brief: StockDragonBrief) -> ScanReport:
    """Apply StockDragonBrief verdicts (stock purity + LLM macro theme reliability) idempotently onto a ScanReport."""
    v_map = {v.code: v for v in brief.stock_verdicts}
    is_red_gate = report.sentiment.action_gate.gate_color == "red"

    # Apply LLM macro theme reliability verdicts back onto report.themes when present
    theme_map = {t.theme_id: t for t in report.themes}
    if brief.mode == "llm" and brief.theme_reliability_verdicts:
        for tv in brief.theme_reliability_verdicts:
            tid = str(tv.get("theme_id") or "").strip()
            t_obj = theme_map.get(tid)
            if t_obj is None:
                continue
            try:
                llm_sc = float(tv.get("reliability_score") or t_obj.reliability_score)
            except (TypeError, ValueError):
                llm_sc = t_obj.reliability_score
            # Blend 55% LLM macro reliability + 45% quantitative multi-day reliability
            blended = round(max(15.0, min(98.0, llm_sc * 0.55 + t_obj.reliability_score * 0.45)), 1)
            t_obj.reliability_score = blended
            t_obj.reliability_grade = (
                "🟢 强顺风硬主线"
                if blended >= 74.0
                else ("🔵 景气顺风" if blended >= 58.0 else ("🟡 结构分化" if blended >= 44.0 else "🟠 宏观逆风承压"))
            )
            r_txt = str(tv.get("reason") or "").strip()
            if r_txt:
                t_obj.macro_tailwind_reason = f"AI研判：{r_txt}"
        if brief.macro_environment_summary:
            report.macro_backdrop_summary = f"🧠 AI宏观定调：{brief.macro_environment_summary}"

    sb = brief.subchain_bias if (brief.mode == "llm" and isinstance(brief.subchain_bias, dict)) else {}

    def _apply_list(items: list[StockCandidate]) -> None:
        for c in items:
            # Refresh stock theme reliability when LLM updated themes/subchain_bias
            if brief.mode == "llm" and (brief.theme_reliability_verdicts or sb):
                t_obj = theme_map.get(c.primary_theme_id)
                sc_tag, sc_code = classify_supply_chain(
                    matched_concepts=c.matched_concepts,
                    core_logic=c.core_logic,
                    name=c.name,
                    primary_theme_id=c.primary_theme_id,
                    industry=c.industry,
                )
                c.supply_chain_tag = c.supply_chain_tag or sc_tag
                base_rel = t_obj.reliability_score if t_obj else (c.theme_reliability_score or 58.0)
                chain_d = float(sb.get(sc_code) or 0.0) if sc_code in sb else 0.0
                new_rel = round(max(15.0, min(98.0, base_rel + chain_d * 0.85)), 1)
                c.theme_reliability_score = new_rel
                c.theme_reliability_label = (
                    "🟢 硬逻辑顺风"
                    if new_rel >= 74.0
                    else ("🔵 景气顺风" if new_rel >= 58.0 else ("🟡 中性轮动" if new_rel >= 44.0 else "🟠 宏观逆风承压"))
                )
                if sb.get("note"):
                    c.theme_reliability_note = f"{c.supply_chain_tag} · {sb['note']}"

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
                # Single Source of Truth: if flagged as buzzword collector or falsified logic, demote cleanly across all tags!
                if v.authenticity_grade in ("蹭概念边缘杂毛", "逻辑证伪警示"):
                    if c.tradeability.verdict == "优选可做":
                        c.tradeability.verdict = "谨慎试错"
                        c.tradeability.position_cap = "单票 ≤ 10%（逻辑纯度偏弱，严控仓位）"
                    if c.execution_playbook.priority_tier in ("S级核心焦点", "A级优选执行"):
                        c.execution_playbook.priority_tier = "B级轻仓试错"
                    if v.authenticity_grade == "蹭概念边缘杂毛":
                        c.unified_identity = "🚫 蹭概念杂毛"
                        c.leader_role = "蹭概念杂毛"
                        c.theme_position_label = "蹭概念(淘汰)"
                        c.tradeability.theme_position_label = "蹭概念(淘汰)"
                        c.t1_action = "🚫 淘汰回避"
                        c.t1_trigger_summary = "逻辑纯度偏弱/蹭概念，宁可错过不浪费 T+1 仓位"
                    elif v.authenticity_grade == "逻辑证伪警示":
                        c.t1_action = "🚫 淘汰回避"
                        c.t1_trigger_summary = "触发逻辑证伪/风控红线，直接回避"

    _apply_list(report.buyable_picks)
    _apply_list(report.core_dragons)
    _apply_list(report.popularity_leaders)
    _apply_list(report.rally_leaders)
    _apply_list(report.benchmarks)
    report.dragon_brief = brief
    return report
