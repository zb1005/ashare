from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from ashare_hunter.ai.etf_macro_analyst import fetch_market_macro_news
from ashare_hunter.config import LlmConfig, StrategyConfig
from ashare_hunter.data.base import DataProvider
from ashare_hunter.engine.buy_planner import build_execution_playbook, build_volume_guide, plan_trade_action
from ashare_hunter.engine.leader_scorer import resolve_dragon_regime, score_candidate
from ashare_hunter.engine.market_mood import build_market_action_gate, evaluate_market_sentiment
from ashare_hunter.engine.technicals import (
    compute_technical_metrics,
    compute_volume_profile,
    estimate_stock_intraday_vol_scale,
)
from ashare_hunter.engine.theme_radar import (
    ThemeMatchResult,
    compute_theme_heat,
    enrich_theme_heat_with_multiday_consensus,
    match_stock_themes,
)
from ashare_hunter.engine.theme_reliability import (
    classify_supply_chain,
    default_macro_backdrop,
    evaluate_stock_theme_reliability,
    evaluate_theme_macro_reliability,
)
from ashare_hunter.engine.tradeability import assess_tradeability
from ashare_hunter.models import (
    BoardType,
    LadderTier,
    MarketSnapshot,
    ScanReport,
    SessionType,
    StockCandidate,
    StockQuote,
)
from ashare_hunter.storage.cache_db import HunterDatabase

CHINA_TZ = timezone(timedelta(hours=8))

BOARD_LABELS = {
    BoardType.MAIN: "主板 10%",
    BoardType.CHINEXT: "创业板 20%",
    BoardType.STAR: "科创板 20%",
    BoardType.BSE: "北交所 30%",
}


def assign_theme_echelon(
    records: list[dict[str, Any]],
) -> dict[str, tuple[int, str]]:
    """Same-theme leadership horse-race anchored on multi-day dragon status so crowns do not flip on 2% intraday wiggles."""
    by_theme: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        tid = rec.get("primary_theme_id") or "other"
        by_theme[tid].append(rec)

    result: dict[str, tuple[int, str]] = {}

    def _seal_num(zt_item: Any) -> int:
        if zt_item and getattr(zt_item, "first_seal_time", ""):
            digits = "".join(ch for ch in str(zt_item.first_seal_time) if ch.isdigit())
            if digits:
                return int(digits)
        return 999999

    def _dragon_score(m: dict[str, Any]) -> float:
        sc = m["score"]
        ds = getattr(sc, "dragon_status_score", 0.0)
        return ds if ds > 0 else sc.composite_score

    def _stable_amt(m: dict[str, Any]) -> float:
        avg5 = float(m.get("avg_5d_amount_yi") or 0.0)
        est = float(m.get("est_amount_yi") or 0.0)
        return round(avg5 * 0.65 + est * 0.35, 2) if avg5 > 0 else est

    def _is_intact(m: dict[str, Any]) -> bool:
        q = m["quote"]
        tech = m.get("tech")
        if q.pct_chg <= -6.5:
            return False
        if tech is not None and getattr(tech, "ma10", 0.0) > 0 and q.price < tech.ma10 * 0.96:
            return False
        return True

    def _hist_lbc(m: dict[str, Any]) -> int:
        return max(int(m.get("max_lbc_5d") or 0), int(m.get("max_lbc_10d") or 0))

    def _hist_zt_days(m: dict[str, Any]) -> int:
        return max(int(m.get("zt_days_5d") or 0), int(m.get("zt_days_10d") or 0))

    for _, members in by_theme.items():
        crowned: dict[str, str] = {}

        # Crown 1: 空间身位龙一 (today's ZT leader OR intact 10-day multi-board dragon resting on trend!)
        space_pool = [
            m for m in members
            if (m["quote"].is_limit_up or m["zt_item"] is not None)
            or (
                (_hist_lbc(m) >= 2 or _hist_zt_days(m) >= 2)
                and _is_intact(m)
            )
        ]
        if space_pool:
            def _space_key(m: dict[str, Any]) -> tuple[int, int, float, int, float]:
                is_zt_today = 1 if (m["quote"].is_limit_up or m["zt_item"] is not None) else 0
                today_lbc = m["zt_item"].limit_up_days if m["zt_item"] else (1 if m["quote"].is_limit_up else 0)
                hist_lbc = _hist_lbc(m)
                eff_h = max(today_lbc, hist_lbc if _is_intact(m) else 0)
                return (
                    eff_h,
                    is_zt_today,
                    _dragon_score(m),
                    -_seal_num(m["zt_item"]) if is_zt_today else -999999,
                    m["score"].composite_score,
                )

            space_king = max(space_pool, key=_space_key)
            crowned[space_king["code"]] = "题材龙一 · 空间身位"

        # Crown 2: 20cm弹性先锋龙一 (anchored on multi-day dragon status + 5d/20d trend)
        pioneer_20_pool = []
        for m in members:
            if m["code"] in crowned or m["quote"].board not in (BoardType.CHINEXT, BoardType.STAR):
                continue
            if not _is_intact(m) or m["quote"].pct_chg <= -4.8:
                continue
            tech = m.get("tech")
            ret5 = getattr(tech, "ret_5d_pct", 0.0) if tech else 0.0
            ret20 = getattr(tech, "ret_20d_pct", 0.0) if tech else 0.0
            d_sc = _dragon_score(m)
            strong_20_cred = (
                m["quote"].is_limit_up
                or m["zt_item"] is not None
                or m["quote"].pct_chg >= 7.0
                or ret5 >= 12.0
                or ret20 >= 25.0
                or _hist_lbc(m) >= 1
            )
            if strong_20_cred and max(d_sc, m["score"].composite_score) >= 62.0:
                pioneer_20_pool.append(m)

        if pioneer_20_pool:
            p20_king = max(
                pioneer_20_pool,
                key=lambda m: (
                    1 if (m["quote"].is_limit_up or m["zt_item"] is not None) else 0,
                    _dragon_score(m) * 0.72 + m["score"].composite_score * 0.28,
                    m["quote"].pct_chg,
                ),
            )
            crowned[p20_king["code"]] = "题材龙一 · 20cm先锋"

        # Crown 3: 容量中军龙一 (anchored on 5-day average institutional capacity, stays steady during normal washouts!)
        cap_min = 20.0 if len(members) >= 3 else 15.0
        cap_pool = [
            m for m in members
            if m["code"] not in crowned
            and _is_intact(m)
            and m["quote"].pct_chg >= -4.2
            and _stable_amt(m) >= cap_min
            and (
                m["quote"].pct_chg >= 1.5
                or float(m.get("avg_5d_amount_yi") or 0.0) >= 30.0
                or _dragon_score(m) >= 66.0
            )
            and max(_dragon_score(m), m["score"].composite_score) >= 60.0
        ]
        if cap_pool:
            cap_king = max(
                cap_pool,
                key=lambda m: (_stable_amt(m), _dragon_score(m), m["score"].composite_score),
            )
            crowned[cap_king["code"]] = "题材龙一 · 容量中军"

        # Fallback crown if theme has no ZT/20cm/capacity king yet
        if not crowned and members:
            top1 = max(
                members,
                key=lambda m: (_dragon_score(m) * 0.72 + m["score"].composite_score * 0.28, _stable_amt(m)),
            )
            if _is_intact(top1) and max(_dragon_score(top1), top1["score"].composite_score) >= 60.0:
                crowned[top1["code"]] = "题材龙一 · 领涨核心"

        for code, lbl in crowned.items():
            result[code] = (1, lbl)

        rest = [m for m in members if m["code"] not in crowned]
        rest.sort(
            key=lambda m: (
                1 if (m["quote"].is_limit_up or m["zt_item"] is not None) else 0,
                max(
                    m["zt_item"].limit_up_days if m["zt_item"] else 0,
                    _hist_lbc(m) if _is_intact(m) else 0,
                ),
                _dragon_score(m) * 0.70 + m["score"].composite_score * 0.30,
                _stable_amt(m),
                m["quote"].pct_chg,
            ),
            reverse=True,
        )

        next_rank = 2 if crowned else 1
        for m in rest:
            rank = next_rank
            next_rank += 1
            q = m["quote"]
            comp = m["score"].composite_score
            d_sc = _dragon_score(m)
            is_zt = q.is_limit_up or (m["zt_item"] is not None)
            pop_item = m.get("pop_item")
            pop_rank = pop_item.rank if pop_item else 999
            s_amt = _stable_amt(m)
            hist_h = _hist_lbc(m) if _is_intact(m) else 0

            if rank == 1:
                lbl = "核心前排(领涨)" if (max(d_sc, comp) >= 58.0 or q.pct_chg >= 2.0) else "后排跟风(慎追)"
            elif rank == 2:
                if not is_zt and hist_h < 2 and max(d_sc, comp) < 58.0 and q.pct_chg < 2.0 and pop_rank > 25:
                    lbl = "后排跟风(慎追)"
                else:
                    lbl = "核心前排(龙二)"
            elif rank == 3:
                if len(members) >= 4 and not is_zt and hist_h < 2 and d_sc < 66.0 and q.pct_chg < 3.0 and pop_rank > 30 and s_amt < 15.0:
                    lbl = "后排跟风(慎追)"
                else:
                    lbl = "核心前排(龙三)"
            else:
                if pop_rank <= 15 or hist_h >= 2 or (s_amt >= 28.0 and d_sc >= 66.0 and _is_intact(m)):
                    lbl = "核心前排(人气/容量)"
                else:
                    lbl = "后排跟风(慎追)"
            result[m["code"]] = (rank, lbl)

    return result


def build_t1_window_hint(session: SessionType, gate_color: str, attack_count: int) -> str:
    """Return concrete A-share T+1 time-window discipline guidance."""
    now_hm = datetime.now(CHINA_TZ).hour * 100 + datetime.now(CHINA_TZ).minute
    if gate_color == "red":
        return "🔴 行情总闸亮红灯 · T+1 严守空仓防守：今天任何买入都要明天才能卖，宁可踏空也绝不逆势硬接飞刀！"
    if session == SessionType.AUCTION:
        return "⏰ 集合竞价窗口（09:15–09:30）：9:25 核验竞价额是否达标；9:30–10:00 是全天假突破最多时段，切忌开盘3分钟冲动满仓追尖峰！"
    if session == SessionType.TAIL:
        return (
            f"🌇 14:30 T+1 黄金尾盘确认窗口（当前主攻 {attack_count} 只）：全天筹码已充分博弈，只拿「全天站稳均价+无尾盘偷袭」的确定性先手，规避全天日内回撤！"
        )
    if session == SessionType.MIDDAY:
        if 930 <= now_hm < 1005:
            return "⚠️ 09:30–10:00 早盘防冲动窗：A股 T+1 容错率最低的30分钟！先看 10:00 后主线真龙是否稳住分时均线，严禁追早盘情绪尖峰。"
        if 1415 <= now_hm < 1458:
            return "🌇 已进入 14:15–14:55 尾盘黄金确认区：建议切换左上角「尾盘 14:30」一键过滤尾盘偷袭诱多、锁定最稳 T+1 先手！"
        return (
            f"☀️ 盘中博弈窗口（当前主攻 {attack_count} 只）：A股 T+1 每笔买入都锁仓至明日——只对【🔥今日主攻】出手，【🎯等回踩低吸】必须等价格回到买区！"
        )
    return (
        f"🌙 收盘深度复盘（已定次日主攻 {attack_count} 只）：买入前先看清「买区+明日卖点+硬止损」，次日早盘对照竞价锚执行，绝不盘中临时追杂毛。"
    )


def _build_dragon_roadmap(c: StockCandidate, session: SessionType) -> tuple[str, str]:
    """Generate per-dragon explicit 'why not buy right now' and concrete 'how to board THIS dragon' roadmap."""
    pb = c.execution_playbook
    kl = c.key_levels
    vp = c.volume_profile
    p = max(c.price, 0.01)
    is_20cm = c.board in (BoardType.CHINEXT, BoardType.STAR)
    lo, hi = pb.buy_zone_low, pb.buy_zone_high
    vwap = kl.support_vwap if kl.support_vwap > 0 else round(p * 0.985, 2)
    ma5 = kl.support_ma5 if kl.support_ma5 > 0 else round(p * 0.96, 2)
    ma10 = kl.support_ma10 if kl.support_ma10 > 0 else round(p * 0.93, 2)
    stop_p = pb.hard_stop_price if pb.hard_stop_price > 0 else (kl.stop_loss_ref or round(p * 0.95, 2))
    tp_p = pb.take_profit_price if pb.take_profit_price > 0 else (kl.resistance_high or round(p * 1.08, 2))
    auc_lo = max(vp.next_auction_min_yi, round(max(vp.avg_5d_amount_yi, c.est_amount_yi, 2.0) * 0.05, 2))
    auc_hi = max(vp.next_auction_max_yi, round(auc_lo * 2.2, 2))
    open_range = "+3%~+7%" if is_20cm else "+2%~+5%"
    lhb_bad = bool(c.dragon_tiger and c.dragon_tiger.seat_verdict.startswith("🔴"))
    is_climax_tail = c.lifecycle_stage.startswith("⚡ 一致加速鱼尾")
    is_broken = (
        c.lifecycle_stage.startswith("💀 高位派发")
        or (c.tech.ma10 > 0 and p < c.tech.ma10 * 0.96)
        or c.pct_chg <= -7.5
    )

    # 1. Hard veto / broken / buzzword / LHB bad / severe red-line
    if c.unified_identity in ("🚫 蹭概念杂毛", "🚫 后排跟风") or c.dragon_buy_tier == "🚫 非真龙跟风(不凑数)":
        why = (
            "蹭概念/逻辑纯度不足，非主线正宗标的"
            if c.unified_identity == "🚫 蹭概念杂毛"
            else "非多日共识真龙且非同主线核心龙二/中军，严禁拿跟风补涨凑数"
        )
        road = "直接放弃，不浪费 T+1 仓位；退潮期后排最先掉队，宁可空仓等待真龙共识池里的主线真龙给分歧买点。"
        return why, road

    if is_broken:
        why = f"已破位/进入退潮派发（当日 {c.pct_chg:+.1f}%，MA10={ma10:.2f} 元），筹码结构受损"
        road = f"严禁左侧接飞刀！须待放量止跌并重新站稳 MA5({ma5:.2f}) / MA10({ma10:.2f}) 且主线回流后再重新评估。"
        return why, road

    if c.tradeability.regulation_risk == "红线警戒" or lhb_bad or c.catalyst_grade == "逻辑证伪警示":
        if c.tradeability.regulation_risk == "红线警戒":
            why = f"触发交易所监管硬红线（10日偏离 {c.tradeability.dev_10d_pct:+.1f}%），面临停牌核查/重点监控无容错风险"
        elif lhb_bad and c.dragon_tiger:
            why = f"龙虎榜筹码排雷（{c.dragon_tiger.seat_verdict}），防次日接盘核按钮"
        else:
            why = c.catalyst_thesis or "触发硬风控/逻辑证伪警示，当前不具备安全赔率"
        road = f"触发无容错红线，暂停规划买点；须待风险出清、换手回调至 MA5({ma5:.2f}) 附近企稳且主力重新净买入后再观察。"
        return why, road

    # 2. Sealed limit-up dragon (currently unbuyable -> give concrete 3-path dragon boarding plan!)
    if c.is_limit_up and not c.buyable:
        lbc_txt = f"{c.limit_up_days}板" if c.limit_up_days > 0 else "涨停"
        if c.is_one_word_limit_up:
            why = f"一字顶死（{lbc_txt}，买一封单 {c.seal_amount_yi:.2f} 亿），此刻排单买不到，排到往往是炸板分歧"
        else:
            why = f"盘中已封板（{lbc_txt}，封单 {c.seal_amount_yi:.2f} 亿），此刻高位排单难成交且盈亏比不佳"
        if session == SessionType.CLOSE:
            road = (
                f"① 次日开板回封：盯 9:25 封单若松动开板、回踩均价承接不破再看大单回封；"
                f"② 首阴低吸真龙：后续首次分歧回踩 MA5({ma5:.2f}元) 缩量止跌企稳再低吸；"
                f"③ 若次日继续一字顶死，仅看同主线唯一 20cm/容量中军分歧低吸，绝不买后排跟风。"
            )
        else:
            road = (
                f"① 盘中开口回封：若炸板回踩分时均价({vwap:.2f}元)承接有力且板块回流大单扫板时确认回封；"
                f"② 次日弱转强：盯次日 9:25 竞价高开 {open_range}（额 {auc_lo:.2f}~{auc_hi:.2f}亿）不破开盘价换手接力；"
                f"③ 首阴低吸：后续首次分歧回踩 MA5({ma5:.2f}元) 缩量企稳低吸。"
            )
        return why, road

    # 3. Climax acceleration tail dragon (hold if owned, never chase last leg!)
    if is_climax_tail:
        why = f"处一致加速鱼尾（5日乖离 {c.tech.bias_ma5_pct:+.1f}% / 近20日 +{c.tech.ret_20d_pct:.0f}%），有先手可持、无先手绝不追最后一棒"
        road = (
            f"管住手等 1–3 日首次强分歧释放获利盘：回踩 MA5({ma5:.2f}元) 或分时均价({vwap:.2f}元) 缩量止跌企稳、"
            f"次日早盘弱转强翻红再低吸；若放量破 MA10({ma10:.2f}元) 则主升结束放弃。"
        )
        return why, road

    # 4. Layered Dragon Control-Zone Dip (控异动敏感: 82%~98% 10d dev intact dragon dipping -> <=10% light dip only!)
    if c.tradeability.regulation_risk == "控异动敏感":
        why = f"10日偏离 {c.tradeability.dev_10d_pct:+.1f}% 进入真龙控异动敏感区，严禁追高打板防压盘砸盘"
        road = (
            f"真龙控异动期仅允许 ≤1成极轻仓分歧低吸：等主力压盘回踩买区 {lo:.2f}~{hi:.2f}元（MA5 {ma5:.2f}元）"
            f"缩量企稳翻上均价({vwap:.2f}元)再轻仓快进快出，破 {stop_p:.2f}元无条件止损；逼近+98%或发核查公告立刻清仓。"
        )
        return why, road

    # 5. Macro headwind dragon/stock (e.g., overseas CPO under chip sanctions)
    if c.theme_reliability_label == "🟠 宏观逆风承压":
        why = f"所属{c.supply_chain_tag or c.primary_theme_name}处宏观/地缘逆风承压区（可靠性 {c.theme_reliability_score:.0f}分），严禁追高"
        road = (
            f"仅在缩量深回踩买区 {lo:.2f}~{hi:.2f}元（MA5 {ma5:.2f}元）企稳时轻仓(≤8%)博弈反抽，破 {stop_p:.2f}元快走；"
            f"优先把主攻仓位留给🟢硬逻辑顺风主线真龙。"
        )
        return why, road

    # 5.5 Temporarily unbuyable / 建议放弃 core dragon (e.g. bad RR, red gate, chase risk) -> clear wait roadmap!
    if c.tradeability.verdict == "建议放弃" or c.t1_action not in ("🔥 今日主攻", "🎯 等回踩低吸"):
        fail_items = [
            f"{getattr(ck, 'label', '')}({getattr(ck, 'detail', '')})"
            for ck in (c.tradeability.checks or [])
            if getattr(ck, "status", "") in ("fail", "warn")
        ]
        reason_hint = fail_items[0][:68] if fail_items else (c.unbuyable_reason or "当前位置/赔率暂不达标")
        why = f"暂不具备直接出手赔率：{reason_hint}"
        road = (
            f"真龙底蕴仍在但此刻不宜硬冲！等分歧回踩 MA5({ma5:.2f}元) / 低吸区 {lo:.2f}~{hi:.2f}元 缩量止跌企稳、"
            f"次日早盘弱转强翻上分时均价({vwap:.2f}元)再重新评估上车；跌破 {stop_p:.2f}元放弃。"
        )
        return why, road

    # 6. Actionable buyable dragon / core substitute
    if lo > 0 and hi >= lo:
        if lo <= p <= hi:
            why = ""
            prefix = "🔥 真龙本人已入买区" if c.is_core_dragon else "🔁 同主线核心替补已入买区(轻仓≤10%)"
            road = (
                f"{prefix} {lo:.2f}~{hi:.2f}元！确认站稳分时均价({vwap:.2f}元)且量能健康即可分批执行，"
                f"硬止损 {stop_p:.2f}元，次日冲高 {tp_p:.2f}元先兑现一半锁利润。"
            )
            return why, road
        if p > hi:
            dist_pct = ((p - hi) / p) * 100.0
            why = f"现价 {p:.2f} 元高于买区上沿 {hi:.2f} 元约 {dist_pct:.1f}%，盘中急拉不追尖峰"
            road = (
                f"等分歧回踩买区 {lo:.2f}~{hi:.2f}元（分时均价 {vwap:.2f} / MA5 {ma5:.2f}）缩量企稳不破再低吸，"
                f"或 14:30 尾盘确认全天站稳均价无偷袭再拿 T+1 先手；破 {stop_p:.2f}元放弃。"
            )
            return why, road
        why = f"盘中分歧洗盘（{c.pct_chg:+.1f}%，现价低于买区下沿 {lo:.2f} 元），严禁左侧下跌途中接飞刀"
        road = (
            f"盯守 MA5({ma5:.2f}元) / 买区 {lo:.2f}~{hi:.2f}元：等缩量止跌不再创新低、右侧放量翻上分时均价({vwap:.2f}元)"
            f"确认承接再低吸，有效跌破 {stop_p:.2f}元果断放弃。"
        )
        return why, road

    return "", f"盯守分时均价({vwap:.2f}元)与 MA5({ma5:.2f}元)缩量承接机会，硬止损 {stop_p:.2f}元。"


def _format_t1_trigger_and_exit(c: StockCandidate) -> tuple[str, str]:
    """Generate crisp, actionable T+1 buy trigger summary and next-day exit discipline."""
    pb = c.execution_playbook
    p = max(c.price, 0.01)
    lo, hi = pb.buy_zone_low, pb.buy_zone_high
    stop_p = pb.hard_stop_price if pb.hard_stop_price > 0 else c.key_levels.stop_loss_ref
    tp_p = pb.take_profit_price if pb.take_profit_price > 0 else c.key_levels.resistance_high

    if c.t1_action == "🚫 淘汰回避":
        if c.unified_identity == "🚫 蹭概念杂毛":
            trig = "蹭概念/逻辑纯度偏弱，直接淘汰不消耗 T+1 仓位"
        elif c.unified_identity == "🚫 后排跟风":
            trig = "同题材身位靠后（后排跟风），宁等龙一分歧不追后排"
        elif c.dragon_buy_tier == "🚫 非真龙跟风(不凑数)":
            trig = "非多日共识真龙且非同主线龙二/中军，严禁拿跟风补涨凑数，宁等真龙分歧或空仓"
        elif c.tradeability.regulation_risk == "红线警戒":
            trig = f"触及交易所监管红线警戒（10日偏离 {c.tradeability.dev_10d_pct:+.1f}%），严防停牌/压盘直接回避"
        elif c.dragon_tiger and c.dragon_tiger.seat_verdict.startswith("🔴"):
            trig = f"龙虎榜席位排雷（{c.dragon_tiger.seat_verdict}），防次日核按钮直接回避"
        elif c.lifecycle_stage.startswith("💀"):
            trig = f"进入{c.lifecycle_stage}，筹码松动退潮直接回避"
        elif c.catalyst_grade == "逻辑证伪警示":
            trig = f"逻辑证伪/硬风控警示：{c.catalyst_thesis or '不具备安全 T+1 赔率'}"
        else:
            trig = c.unbuyable_reason or "触发硬风控/赔率不达标，直接回避"
        exit_rule = f"不建议新开仓；若已持有，反抽无力或跌破 {stop_p:.2f} 元果断止损离场"
        return trig[:105], exit_rule

    if c.t1_action == "👀 只看不买(风向标)":
        if c.is_limit_up:
            trig = f"已封板（封单 {c.seal_amount_yi:.2f} 亿），作情绪锚不硬排；盯盘中开板回封或次日竞价弱转强"
        elif c.lifecycle_stage.startswith("⚡ 一致加速鱼尾"):
            trig = f"一致加速鱼尾只持不追，耐心等 1–3 日回踩 MA5 ({c.key_levels.support_ma5:.2f}) 再评估"
        else:
            trig = c.unbuyable_reason or f"暂作主线风向标观察，待回踩 {lo:.2f}~{hi:.2f} 元重新确认"
        exit_rule = f"持仓者沿分时均线/MA5 锁盈，跌破 {stop_p:.2f} 元清仓；空仓者按上车路线图等买点"
        return trig[:105], exit_rule

    if c.tradeability.regulation_risk == "控异动敏感":
        trig = f"⚠️ 真龙控异动区（10日{c.tradeability.dev_10d_pct:+.1f}%）：严禁追高打板，仅限回踩 {lo:.2f}~{hi:.2f} 元≤1成低吸"
        exit_rule = f"控异动区快进快出：次日冲高 {tp_p:.2f} 元果断兑现，破 {stop_p:.2f} 元或发核查公告立刻止损"
        return trig[:105], exit_rule

    # Actionable picks: 🔥 今日主攻 or 🎯 等回踩低吸
    if lo > 0 and hi >= lo:
        if lo <= p <= hi:
            trig = f"现价 {p:.2f} 已落入买区 {lo:.2f}~{hi:.2f}（盈亏比 1:{pb.risk_reward_ratio:.1f}），放量站稳均价可出手"
        elif p > hi:
            dist_pct = ((hi - p) / p) * 100.0
            trig = f"距买区上沿 {hi:.2f} 偏高 {abs(dist_pct):.1f}%（低吸区 {lo:.2f}~{hi:.2f}），不追高、等回踩再吸"
        else:
            dist_pct = ((lo - p) / p) * 100.0
            trig = f"现价低于买区 {dist_pct:.1f}%（企稳区 {lo:.2f}~{hi:.2f}），等放量翻上分时均线 {c.key_levels.support_vwap:.2f} 再确认"
    else:
        trig = f"关注分时均价 {c.key_levels.support_vwap:.2f} / MA5 {c.key_levels.support_ma5:.2f} 承接"

    exit_rule = f"明日冲高 {tp_p:.2f} 元兑现一半；次日低开破 {stop_p:.2f} 元反抽无力无条件止损"
    return trig[:105], exit_rule


def _compute_intraday_status(
    c: StockCandidate,
    *,
    is_buzzword: bool,
    is_falsified: bool,
    is_distributing: bool,
    is_climax_tail: bool,
) -> str:
    """Compute decoupled fast intraday trading state independent of slow multi-day dragon identity."""
    if is_buzzword or is_falsified:
        return "🚫 逻辑淘汰"
    is_broken = (
        is_distributing
        or (c.tech.ma10 > 0 and c.price < c.tech.ma10 * 0.96)
        or (c.pct_chg <= -7.5)
    )
    if is_broken:
        return "💀 破位退潮"
    if c.is_limit_up:
        return "🔒 已封板(主线锚)"
    if is_climax_tail:
        return "⚡ 加速偏高(不追)"
    if c.tradeability.regulation_risk == "控异动敏感":
        return "⚠️ 控异动区·仅低吸"

    pb = c.execution_playbook
    p = max(c.price, 0.01)
    lo, hi = pb.buy_zone_low, pb.buy_zone_high

    if c.t1_action in ("🔥 今日主攻", "🎯 等回踩低吸"):
        if c.pct_chg <= -1.2 or c.buy_strategy == "真龙分歧低吸" or c.tech.vwap_diff_pct < -0.8:
            return "💧 分歧洗盘盯MA5"
        if lo > 0 and hi >= lo:
            if lo <= p <= hi:
                return "🔥 已入买区"
            if p > hi * 1.002:
                return "🎯 偏高待回踩"
            return "💧 分歧洗盘盯MA5"
        return "⏳ 等待确认"
    if c.tradeability.regulation_risk == "红线警戒" or (c.dragon_tiger and c.dragon_tiger.seat_verdict.startswith("🔴")):
        return "⚠️ 红线/席位警示(不追)"
    return "👀 观察跟踪"


def reconcile_unified_identity_and_t1_action(report: ScanReport) -> ScanReport:
    """Single-Source-of-Truth reconciliation pass enforcing Dragon-First discipline, anti-filler gating, and per-dragon roadmaps."""
    gate = report.sentiment.action_gate
    is_red_gate = gate.gate_color == "red"
    stage = report.sentiment.stage or ""
    ban_substitutes_by_cycle = is_red_gate or stage in ("冰点期", "退潮期", "高潮期", "高潮分歧")

    # Pre-clean core_dragons of buzzwords/laggards/broken stocks before establishing core_codes
    if report.core_dragons:
        pre_cleaned_core = [
            c for c in report.core_dragons
            if c.catalyst_grade not in ("蹭概念边缘杂毛", "逻辑证伪警示")
            and "后排跟风" not in (c.theme_position_label or "")
            and c.theme_position_label != "蹭概念(淘汰)"
            and not c.lifecycle_stage.startswith("💀 高位派发")
            and not (c.tech.ma10 > 0 and c.price < c.tech.ma10 * 0.96)
            and c.pct_chg > -7.5
        ]
        if pre_cleaned_core:
            report.core_dragons = pre_cleaned_core

    has_core_pool = bool(report.core_dragons)
    core_codes = {c.code for c in report.core_dragons}
    mainline_ids = {t.theme_id for t in report.themes if t.is_mainline}
    if not mainline_ids and report.themes:
        mainline_ids = {report.themes[0].theme_id}

    # Ensure buyable core dragons are always evaluated BEFORE non-core substitutes so 🔥 今日主攻 strictly favors dragons
    if has_core_pool and report.buyable_picks:
        report.buyable_picks.sort(
            key=lambda c: (1 if c.code in core_codes else 0),
            reverse=True,
        )

    attack_assigned = 0

    def _reconcile_one(c: StockCandidate, allow_attack: bool) -> None:
        nonlocal attack_assigned
        lhb_bad = bool(c.dragon_tiger and c.dragon_tiger.seat_verdict.startswith("🔴"))
        is_climax_tail = c.lifecycle_stage.startswith("⚡ 一致加速鱼尾")
        is_distributing = c.lifecycle_stage.startswith("💀 高位派发")
        is_buzzword = (c.catalyst_grade == "蹭概念边缘杂毛") or (c.theme_position_label == "蹭概念(淘汰)")
        is_falsified = c.catalyst_grade == "逻辑证伪警示"
        is_laggard = "后排跟风" in (c.theme_position_label or "")
        is_control_zone = c.tradeability.regulation_risk == "控异动敏感"
        is_macro_headwind = bool(
            c.theme_reliability_label == "🟠 宏观逆风承压"
            or (0.0 < c.theme_reliability_score <= 43.0)
        )
        is_benchmark = (
            c.leader_role == "板块风向标"
            or c.execution_playbook.priority_tier in ("情绪风向标", "真龙观察(不追)")
            or (c.is_limit_up and not c.buyable)
        )

        # 1. Unified Single Identity (eliminates 后排跟风+领涨龙 and 核心前排+蹭概念 contradictions)
        if is_buzzword:
            c.unified_identity = "🚫 蹭概念杂毛"
            c.leader_role = "蹭概念杂毛"
            c.theme_position_label = "蹭概念(淘汰)"
            c.tradeability.theme_position_label = "蹭概念(淘汰)"
        elif is_laggard:
            c.unified_identity = "🚫 后排跟风"
            c.leader_role = "后排跟风"
        elif is_benchmark:
            c.unified_identity = "👀 情绪风向标"
            if c.leader_role not in ("板块风向标",):
                c.leader_role = "板块风向标"
        elif c.theme_position_label.startswith("题材龙一·20cm") or (
            c.board in (BoardType.CHINEXT, BoardType.STAR) and c.theme_position_label.startswith("题材龙一")
        ):
            c.unified_identity = "⚡ 20cm弹性核心"
        elif c.theme_position_label.startswith("题材龙一·容量") or (
            c.leader_role == "趋势中军" and c.float_mv_yi >= 300.0
        ):
            c.unified_identity = "🛡️ 容量中军"
        elif c.theme_position_label.startswith("题材龙一"):
            c.unified_identity = "👑 主线真龙"
        elif c.board in (BoardType.CHINEXT, BoardType.STAR) and c.score.rally_score >= 68.0:
            c.unified_identity = "⚡ 20cm弹性核心"
        elif has_core_pool and c.code in core_codes and not is_macro_headwind:
            c.unified_identity = "👑 主线共进龙"
        else:
            c.unified_identity = "👀 前排备选"

        # 2. Dragon-First Core Identity & Strict Substitute Qualification (anti-filler rule!)
        c.is_core_dragon = (
            (c.code in core_codes)
            if has_core_pool
            else (c.unified_identity in ("👑 主线真龙", "👑 主线共进龙", "⚡ 20cm弹性核心", "🛡️ 容量中军"))
        )
        in_mainline = (not mainline_ids) or (not c.primary_theme_id) or (c.primary_theme_id in mainline_ids)
        strong_sub_identity = (
            c.unified_identity in ("👑 主线真龙", "👑 主线共进龙", "⚡ 20cm弹性核心", "🛡️ 容量中军")
            or ("龙二" in (c.theme_position_label or "") and c.score.dragon_status_score >= 65.0)
            or ("龙三" in (c.theme_position_label or "") and c.score.dragon_status_score >= 68.0 and c.theme_reliability_score >= 70.0)
        )
        is_valid_substitute = (
            (not c.is_core_dragon)
            and (not ban_substitutes_by_cycle)
            and in_mainline
            and strong_sub_identity
            and (c.score.dragon_status_score >= 64.0)
            and (c.tradeability.verdict != "建议放弃")
            and (not is_macro_headwind)
        )

        # 3. Mutually Exclusive 4-Tier T+1 Action (🔥 今日主攻 strictly 0-2 scarce picks, Dragon-First!)
        can_attack_role = c.is_core_dragon if has_core_pool else True
        if is_buzzword or is_falsified or is_laggard or is_distributing:
            c.t1_action = "🚫 淘汰回避"
        elif is_benchmark or not c.buyable or is_climax_tail:
            if c.tradeability.verdict == "建议放弃" and not is_benchmark and not is_climax_tail:
                c.t1_action = "🚫 淘汰回避"
            else:
                c.t1_action = "👀 只看不买(风向标)"
        elif c.tradeability.verdict == "建议放弃" or c.execution_playbook.priority_tier == "放弃观望" or lhb_bad:
            c.t1_action = "🚫 淘汰回避"
        elif has_core_pool and (not c.is_core_dragon) and (not is_valid_substitute):
            # Refuse to pad buyable recommendations with weak non-core followers/fillers!
            c.t1_action = "🚫 淘汰回避"
        elif is_control_zone:
            # Intact dragon in 82%-98% control zone: allowed ONLY as light dip-buy, never attack or blanket eliminated
            c.t1_action = "🎯 等回踩低吸"
        elif (
            allow_attack
            and can_attack_role
            and not is_red_gate
            and not is_macro_headwind
            and attack_assigned < 2
            and c.tradeability.verdict == "优选可做"
            and c.execution_playbook.priority_tier in ("S级核心焦点", "A级优选执行")
        ):
            c.t1_action = "🔥 今日主攻"
            attack_assigned += 1
        elif (
            allow_attack
            and can_attack_role
            and not is_red_gate
            and not is_macro_headwind
            and attack_assigned < 2
            and report.session == SessionType.TAIL
            and c.buy_strategy == "尾盘T+1确认"
            and c.tradeability.win_rate_score >= 68.0
            and c.unified_identity in ("👑 主线真龙", "👑 主线共进龙", "⚡ 20cm弹性核心", "🛡️ 容量中军")
        ):
            c.t1_action = "🔥 今日主攻"
            attack_assigned += 1
        else:
            c.t1_action = "🎯 等回踩低吸"

        # 4. Explicit Dragon Buy Tier & Substitute Position Cap Separation
        if c.is_core_dragon:
            if c.t1_action in ("🔥 今日主攻", "🎯 等回踩低吸"):
                c.dragon_buy_tier = "👑 共识真龙·当下可买"
            else:
                c.dragon_buy_tier = "👑 共识真龙·等待买点"
        elif is_valid_substitute and c.t1_action in ("🔥 今日主攻", "🎯 等回踩低吸"):
            c.dragon_buy_tier = "🔁 同主线核心替补(轻仓)"
            c.tradeability.position_cap = "替补轻仓 ≤ 10%（非真龙本人，严禁重仓）"
            c.execution_playbook.position_split = (
                "同主线核心替补轻仓 5%–10%（龙一封板/偏高时的次优核心替补，绝不重仓）"
            )
        elif c.t1_action == "👀 只看不买(风向标)":
            c.dragon_buy_tier = "👀 主线风向标"
        else:
            c.dragon_buy_tier = "🚫 非真龙跟风(不凑数)"

        # 5. Decoupled fast intraday status + per-dragon onboarding roadmap + crisp trigger/exit
        c.intraday_status = _compute_intraday_status(
            c,
            is_buzzword=is_buzzword,
            is_falsified=is_falsified,
            is_distributing=is_distributing,
            is_climax_tail=is_climax_tail,
        )
        c.why_not_buy_now, c.dragon_roadmap = _build_dragon_roadmap(c, report.session)
        c.t1_trigger_summary, c.t1_next_day_exit = _format_t1_trigger_and_exit(c)

    def _copy_reconciled(dst: StockCandidate, src: StockCandidate) -> None:
        dst.unified_identity = src.unified_identity
        dst.intraday_status = src.intraday_status
        dst.leader_role = src.leader_role
        dst.theme_position_label = src.theme_position_label
        dst.tradeability.theme_position_label = src.tradeability.theme_position_label
        dst.tradeability.position_cap = src.tradeability.position_cap
        dst.execution_playbook.position_split = src.execution_playbook.position_split
        dst.t1_action = src.t1_action
        dst.t1_trigger_summary = src.t1_trigger_summary
        dst.t1_next_day_exit = src.t1_next_day_exit
        dst.is_core_dragon = src.is_core_dragon
        dst.dragon_buy_tier = src.dragon_buy_tier
        dst.why_not_buy_now = src.why_not_buy_now
        dst.dragon_roadmap = src.dragon_roadmap

    # Reconcile buyable_picks in Dragon-First priority order so 🔥 今日主攻 goes to top 0-2 core dragons
    by_code: dict[str, StockCandidate] = {}
    for c in report.buyable_picks:
        _reconcile_one(c, allow_attack=True)
        by_code[c.code] = c

    # Mirror reconciled identity/action/roadmap/intraday_status to benchmarks, core_dragons & sub-lists
    for pool in (report.benchmarks, report.core_dragons, report.popularity_leaders, report.rally_leaders):
        for c in pool:
            src = by_code.get(c.code)
            if src is not None:
                _copy_reconciled(c, src)
            else:
                _reconcile_one(c, allow_attack=False)
                by_code[c.code] = c

    # Filter out buzzwords / falsified / broken stocks from core_dragons after catalyst reconciliation
    if report.core_dragons:
        cleaned_core = [
            c for c in report.core_dragons
            if c.unified_identity not in ("🚫 蹭概念杂毛", "🚫 后排跟风")
            and c.intraday_status not in ("🚫 逻辑淘汰", "💀 破位退潮")
        ]
        if cleaned_core:
            report.core_dragons = cleaned_core

    # Final Dragon-First ordering of buyable_picks:
    # 👑 共识真龙·当下可买 > 🔁 同主线核心替补(轻仓) > 👀 风向标 > 🚫 淘汰/非真龙跟风
    if has_core_pool and report.buyable_picks:
        tier_order = {
            "👑 共识真龙·当下可买": 4,
            "🔁 同主线核心替补(轻仓)": 3,
            "👑 共识真龙·等待买点": 2,
            "👀 主线风向标": 1,
            "🚫 非真龙跟风(不凑数)": 0,
        }
        act_order = {"🔥 今日主攻": 3, "🎯 等回踩低吸": 2, "👀 只看不买(风向标)": 1, "🚫 淘汰回避": 0}
        report.buyable_picks.sort(
            key=lambda c: (
                tier_order.get(c.dragon_buy_tier, 0),
                act_order.get(c.t1_action, 0),
                c.theme_reliability_score,
                c.score.dragon_status_score,
            ),
            reverse=True,
        )

    # Populate per-theme co-leading dragon echelon summaries on ThemeHeat so reliable themes show their 2-4 co-dragons!
    if report.themes:
        theme_core_map: dict[str, list[StockCandidate]] = defaultdict(list)
        for cd in report.core_dragons:
            if cd.primary_theme_id:
                theme_core_map[cd.primary_theme_id].append(cd)
        for t in report.themes:
            members = theme_core_map.get(t.theme_id, [])
            members_sorted = sorted(
                members,
                key=lambda x: (
                    2 if x.t1_action == "🔥 今日主攻" else (1 if x.dragon_buy_tier == "👑 共识真龙·当下可买" else 0),
                    x.score.dragon_status_score,
                ),
                reverse=True,
            )
            t.co_dragon_count = len(members_sorted)
            t.buyable_dragon_count = sum(
                1 for x in members_sorted if x.dragon_buy_tier == "👑 共识真龙·当下可买"
            )
            labels: list[str] = []
            for x in members_sorted[:4]:
                if x.t1_action == "🔥 今日主攻":
                    st = "🔥主攻"
                elif x.t1_action == "🎯 等回踩低吸":
                    st = "🎯低吸"
                elif x.is_limit_up:
                    st = f"🔒{x.limit_up_days}板" if x.limit_up_days >= 2 else "🔒封板"
                elif x.tradeability.regulation_risk == "红线警戒":
                    st = "⚠️红线"
                else:
                    st = "⏳等买点"
                labels.append(f"{x.name}·{st}")
            t.core_dragon_names = labels

    # Update report stats & T+1 window hint
    report.stats["t1_attack_count"] = sum(1 for c in report.buyable_picks if c.t1_action == "🔥 今日主攻")
    report.stats["t1_dip_count"] = sum(1 for c in report.buyable_picks if c.t1_action == "🎯 等回踩低吸")
    report.stats["t1_watch_count"] = sum(1 for c in report.buyable_picks if c.t1_action == "👀 只看不买(风向标)")
    report.stats["t1_avoid_count"] = sum(1 for c in report.buyable_picks if c.t1_action == "🚫 淘汰回避")
    report.stats["core_buyable_count"] = sum(
        1 for c in report.buyable_picks if c.dragon_buy_tier == "👑 共识真龙·当下可买"
    )
    report.stats["substitute_count"] = sum(
        1 for c in report.buyable_picks if c.dragon_buy_tier == "🔁 同主线核心替补(轻仓)"
    )
    report.stats["core_dragons_total"] = len(report.core_dragons)
    report.t1_window_hint = build_t1_window_hint(
        report.session, gate.gate_color, report.stats["t1_attack_count"]
    )
    return report


def apply_daily_focus_lock_to_report(
    report: ScanReport,
    db: HunterDatabase | None,
    master_scores: dict[str, float] | None = None,
    *,
    save_lock: bool = True,
    manual_only: bool = False,
) -> ScanReport:
    """Order TOP 3 Focus Cards with optional manual user pins (`📌 手动置顶`).

    When `manual_only=True` (default in run_scan):
      - No artificial auto-locking! Organic stability comes from the 6-dimension multi-day consensus engine.
      - Core dragons always outrank substitutes; user manual pins (`📌 手动置顶`) stay at the front.
    When `manual_only=False` (backward-compatible legacy hysteresis mode):
      - Previously auto-locked incumbents stay pinned unless broken/hard-vetoed or overtaken by >= +10.0 pts.
    """
    if not report.buyable_picks:
        report.locked_focus_codes = []
        return report

    def _score_of(c: StockCandidate) -> float:
        if master_scores and c.code in master_scores:
            return master_scores[c.code]
        return (
            c.score.dragon_status_score * 0.56
            + c.score.composite_score * 0.22
            + c.tradeability.win_rate_score * 0.22
        )

    def _is_clean_focus(c: StockCandidate) -> bool:
        return (
            c.t1_action in ("🔥 今日主攻", "🎯 等回踩低吸")
            and c.tradeability.verdict != "建议放弃"
            and c.pct_chg > -5.5
        )

    lock_state = (
        db.get_daily_focus_lock(report.trade_date, report.data_source)
        if db is not None
        else {"codes": [], "manual_codes": [], "notes": {}}
    )
    prev_codes: list[str] = list(lock_state.get("codes") or [])
    manual_codes: list[str] = list(lock_state.get("manual_codes") or [])

    pick_map = {c.code: c for c in report.buyable_picks}
    for c in report.buyable_picks:
        c.focus_locked = False
        c.focus_lock_note = ""

    action_rank = {"🔥 今日主攻": 3, "🎯 等回踩低吸": 2, "👀 只看不买(风向标)": 1, "🚫 淘汰回避": 0}
    has_core_pool = bool(report.core_dragons)
    ordered_pool = sorted(
        report.buyable_picks,
        key=lambda c: (
            (1 if (has_core_pool and c.dragon_buy_tier == "👑 共识真龙·当下可买") else 0),
            action_rank.get(c.t1_action, 0),
            _score_of(c),
        ),
        reverse=True,
    )

    if manual_only:
        pinned_codes: list[str] = []
        notes: dict[str, str] = {}
        for code in manual_codes:
            if code in pick_map and code not in pinned_codes and len(pinned_codes) < 3:
                pinned_codes.append(code)
                notes[code] = "📌 手动锁定"

        pinned_cands: list[StockCandidate] = []
        for code in pinned_codes:
            c = pick_map[code]
            c.focus_locked = True
            c.focus_lock_note = "📌 手动锁定"
            pinned_cands.append(c)

        rest_cands = [c for c in ordered_pool if c.code not in set(pinned_codes)]
        # Label organic TOP 3 slots clearly without artificial lock
        organic_slots = max(0, 3 - len(pinned_cands))
        for c in rest_cands[:organic_slots]:
            if _is_clean_focus(c):
                c.focus_lock_note = (
                    "👑 共识真龙·当下可买"
                    if (has_core_pool and c.is_core_dragon)
                    else ("🔁 同主线核心替补" if c.dragon_buy_tier.startswith("🔁") else "👑 多日真龙共识")
                )

        report.buyable_picks = pinned_cands + rest_cands
        report.locked_focus_codes = pinned_codes

        if save_lock and db is not None:
            clean_manual = [code for code in manual_codes if code in pick_map]
            db.save_daily_focus_lock(report.trade_date, report.data_source, clean_manual, clean_manual, notes)
        return report

    locked: list[str] = []
    notes = {}

    # 1. Manual pins always take priority (up to 3)
    for code in manual_codes:
        if code in pick_map and code not in locked and len(locked) < 3:
            locked.append(code)
            notes[code] = "📌 手动锁定"

    # 2. Evaluate auto-locked incumbents from earlier scans today
    incumbents = [
        code for code in prev_codes
        if code in pick_map and code not in locked and _is_clean_focus(pick_map[code])
    ]
    challengers = [
        c for c in ordered_pool
        if c.code not in locked and c.code not in incumbents and _is_clean_focus(c)
    ]

    for code in incumbents:
        if len(locked) >= 3:
            break
        inc = pick_map[code]
        inc_score = _score_of(inc)
        takeover = None
        for ch in challengers:
            ch_score = _score_of(ch)
            decisive_gap = (ch_score >= inc_score + 10.0) or (
                ch.t1_action == "🔥 今日主攻" and inc.t1_action != "🔥 今日主攻" and ch_score >= inc_score + 5.0
            )
            if decisive_gap:
                takeover = (ch, ch_score - inc_score)
                break
        if takeover is not None:
            ch, gap = takeover
            challengers = [x for x in challengers if x.code != ch.code]
            locked.append(ch.code)
            notes[ch.code] = f"🚀 强势接棒(+{gap:.0f}分)"
        else:
            locked.append(code)
            notes[code] = "🔒 当日焦点锁定"

    # 3. Fill remaining TOP 3 slots with best clean candidates
    for c in ordered_pool:
        if len(locked) >= 3:
            break
        if c.code not in locked and _is_clean_focus(c):
            locked.append(c.code)
            notes[c.code] = "🔒 当日焦点锁定"

    locked_cands: list[StockCandidate] = []
    for code in locked:
        c = pick_map[code]
        c.focus_locked = True
        c.focus_lock_note = notes.get(code, "🔒 当日焦点锁定")
        locked_cands.append(c)

    rest_cands = [c for c in ordered_pool if c.code not in set(locked)]
    report.buyable_picks = locked_cands + rest_cands
    report.locked_focus_codes = locked

    if save_lock and db is not None:
        clean_manual = [code for code in manual_codes if code in pick_map]
        db.save_daily_focus_lock(report.trade_date, report.data_source, locked, clean_manual, notes)

    return report


class TechLeaderScanner:
    """Orchestrates the full auction (9:25), midday (11:30), tail (14:30), and close (15:00) A-share tech leader pipeline."""

    def __init__(
        self,
        config: StrategyConfig,
        provider: DataProvider,
        db: HunterDatabase | None = None,
    ) -> None:
        self.config = config
        self.provider = provider
        self.db = db

    def _board_allowed(self, board: BoardType, board_overrides: dict[str, bool] | None = None) -> bool:
        u = self.config.universe
        allow_main = board_overrides.get("allow_main_board", u.allow_main_board) if board_overrides else u.allow_main_board
        allow_chinext = board_overrides.get("allow_chinext", u.allow_chinext) if board_overrides else u.allow_chinext
        allow_star = board_overrides.get("allow_star_market", u.allow_star_market) if board_overrides else u.allow_star_market
        allow_bse = board_overrides.get("allow_bse", u.allow_bse) if board_overrides else u.allow_bse
        if board == BoardType.MAIN:
            return allow_main
        if board == BoardType.CHINEXT:
            return allow_chinext
        if board == BoardType.STAR:
            return allow_star
        return allow_bse

    def _passes_universe_filter(
        self,
        quote: StockQuote,
        session: SessionType,
        board_overrides: dict[str, bool] | None = None,
        *,
        is_pre_open_zero_amt: bool = False,
        has_pool_gene: bool = False,
    ) -> bool:
        u = self.config.universe
        if u.exclude_st and quote.is_st:
            return False
        if u.exclude_new_stock_days > 0:
            nm = (quote.name or "").strip().upper()
            if len(nm) >= 2 and nm[0] in ("N", "C") and "\u4e00" <= nm[1] <= "\u9fff":
                return False
        if not self._board_allowed(quote.board, board_overrides):
            return False
        if quote.price < u.min_price:
            return False
        if quote.float_mv_yi > 0:
            if quote.float_mv_yi < u.min_float_mv_yi or quote.float_mv_yi > u.max_float_mv_yi:
                return False
        if session == SessionType.AUCTION or is_pre_open_zero_amt:
            # Before 09:30 or in 9:25 call auction, live amount is naturally 0 or 0.05–3亿;
            # keep stocks with auction funding, meaningful gap, or yesterday ZT/ZB/QS/Popularity gene.
            if (
                quote.amount_yi >= 0.05
                or quote.bid1_seal_yi >= 0.08
                or abs(quote.pct_chg) >= 0.8
                or has_pool_gene
            ):
                return True
            return False
        sess_cfg = (
            self.config.sessions.midday
            if session == SessionType.MIDDAY
            else (self.config.sessions.tail if session == SessionType.TAIL else self.config.sessions.close)
        )
        est_amount = quote.amount_yi * sess_cfg.amount_scale_factor
        # Keep one-word limit-ups even if morning amount is small so they appear as Benchmarks
        if not quote.is_one_word_limit_up:
            if quote.amount_yi < sess_cfg.min_raw_amount_yi and est_amount < sess_cfg.min_est_amount_yi:
                return False
        return True

    def _build_ladder(
        self,
        snapshot: MarketSnapshot,
        stock_matches: dict[str, ThemeMatchResult],
    ) -> list[LadderTier]:
        grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for item in snapshot.zt_pool:
            if item.limit_up_days < 2:
                continue
            tm = stock_matches.get(item.code)
            grouped[item.limit_up_days].append(
                {
                    "code": item.code,
                    "name": item.name,
                    "lbc": item.limit_up_days,
                    "first_seal_time": item.first_seal_time,
                    "amount_yi": item.amount_yi,
                    "industry": item.industry,
                    "is_tech": bool(tm and tm.is_tech),
                    "theme": tm.primary_theme_name if (tm and tm.is_tech) else (item.industry or "其他"),
                }
            )
        tiers: list[LadderTier] = []
        for boards in sorted(grouped.keys(), reverse=True):
            rows = sorted(grouped[boards], key=lambda x: (not x["is_tech"], x["first_seal_time"] or "99:99:99"))
            tiers.append(LadderTier(boards=boards, stocks=rows[:12]))
        return tiers

    def _load_dragon_memory(
        self, trade_date: str, data_source: str
    ) -> tuple[dict[str, int], dict[str, int], int]:
        """Load both intraday core memory (same trade_date) and cross-day dragon memory (prior 4 trade dates).

        Returns:
            same_day_counts: {code -> count of earlier scans on trade_date where stock was in top-8 buyable or top-4 benchmarks}
            prior_day_counts: {code -> number of distinct prior trading dates (within last 4 dates) where stock was core}
            prev_same_day_scans: number of earlier scans found on trade_date
        """
        if self.db is None:
            return {}, {}, 0
        same_day_counts: dict[str, int] = defaultdict(int)
        prior_dates_by_code: dict[str, set[str]] = defaultdict(set)
        seen_prior_dates: list[str] = []
        prior_date_rep_cnt: dict[str, int] = defaultdict(int)
        prev_same_day_scans = 0
        try:
            metas = self.db.list_reports(limit=35)
            for m in metas:
                if m.get("data_source") != data_source:
                    continue
                r_date = str(m.get("trade_date") or "")
                if not r_date:
                    continue
                if r_date == trade_date:
                    if prev_same_day_scans >= 5:
                        continue
                    rep = self.db.get_report(m["report_id"])
                    if rep is None:
                        continue
                    prev_same_day_scans += 1
                    seen_in_rep: set[str] = set()
                    for c in list(rep.core_dragons[:8]) + list(rep.buyable_picks[:8]) + list(rep.benchmarks[:4]):
                        if c.code not in seen_in_rep:
                            same_day_counts[c.code] += 1
                            seen_in_rep.add(c.code)
                elif r_date < trade_date:
                    if r_date not in seen_prior_dates:
                        if len(seen_prior_dates) >= 4:
                            continue
                        seen_prior_dates.append(r_date)
                    if prior_date_rep_cnt[r_date] >= 2:
                        continue
                    rep = self.db.get_report(m["report_id"])
                    if rep is None:
                        continue
                    prior_date_rep_cnt[r_date] += 1
                    for c in list(rep.core_dragons[:8]) + list(rep.buyable_picks[:8]) + list(rep.benchmarks[:4]):
                        prior_dates_by_code[c.code].add(r_date)
        except Exception:
            return {}, {}, 0
        prior_day_counts = {code: len(dates) for code, dates in prior_dates_by_code.items()}
        return dict(same_day_counts), prior_day_counts, prev_same_day_scans

    def _evaluate_style_regime(
        self,
        snapshot: MarketSnapshot,
        stock_matches: dict[str, ThemeMatchResult],
        sentiment: Any,
    ) -> None:
        """Whole-market style radar: detect whether today's real money is in Tech vs Non-Tech sectors."""
        from collections import Counter

        zt_items = snapshot.zt_pool or []
        total_zt = len(zt_items)
        tech_zt = 0
        non_tech_ind: Counter[str] = Counter()
        for item in zt_items:
            tm = stock_matches.get(item.code)
            if tm and tm.is_tech:
                tech_zt += 1
            else:
                ind = (item.industry or "").strip()
                if ind and ind not in ("其他", "综合"):
                    non_tech_ind[ind] += 1

        # In mock mode, synthetic breadth ZT codes 609xxx have industry="电子" (which is tech-adjacent)
        if snapshot.data_source == "mock":
            tech_zt += sum(1 for item in zt_items if item.industry == "电子" and item.code not in stock_matches)

        tech_share = round((tech_zt / max(total_zt, 1)) * 100.0, 1) if total_zt > 0 else 35.0
        top_non_tech = [ind for ind, _ in non_tech_ind.most_common(3)]
        tech_idx_spread = round(((sentiment.cyb_pct + sentiment.kc50_pct) / 2.0) - sentiment.sh_pct, 2)

        if tech_share >= 36.0 or (tech_share >= 26.0 and tech_idx_spread >= 0.7):
            regime = "科技主线占优"
            advice = f"全市场涨停中科技占比 {tech_share:.0f}%（双创相对上证 {tech_idx_spread:+.2f}%），处于科技顺风周期，聚焦前排核心。"
        elif total_zt >= 15 and tech_share < 22.0 and tech_idx_spread <= 0.2:
            regime = "非科技主线(逆风警示)"
            dom = "、".join(top_non_tech[:3]) if top_non_tech else "周期/红利/消费"
            advice = (
                f"⚠️ 今日市场涨停集中在【{dom}】，科技仅占 {tech_share:.0f}%（双创相对上证 {tech_idx_spread:+.2f}%）！"
                f"逆风格硬做科技易吃面，建议严控仓位/空仓观察，或切至「ETF 波段」把握领涨非科技板块。"
            )
        else:
            regime = "科技与顺周期轮动"
            dom_part = f"（非科技活跃：{'、'.join(top_non_tech[:2])}）" if top_non_tech else ""
            advice = f"全市场科技涨停占比 {tech_share:.0f}%{dom_part}，属板块快速轮动市，只做前排核心低吸/承接，忌追后排跟风。"

        sentiment.style_regime = regime
        sentiment.tech_zt_share_pct = tech_share
        sentiment.top_non_tech_industries = top_non_tech
        sentiment.style_advice = advice

    def run_scan(
        self,
        session: SessionType,
        *,
        trade_date: str | None = None,
        theme_filter: list[str] | None = None,
        board_overrides: dict[str, bool] | None = None,
        save_to_db: bool = True,
    ) -> ScanReport:
        """Execute end-to-end scan and return a structured ScanReport."""
        # 1. Fetch base market snapshot (includes 5-day rolling ZT history & Shenwan tech capacity leaders)
        snapshot = self.provider.fetch_market_snapshot(session=session, trade_date=trade_date)

        # 1b. Load same-day + 5-day cross-day core dragon memory so resting leaders never vanish from universe
        prev_core_counts, prior_day_counts, prev_scan_count = self._load_dragon_memory(
            snapshot.trade_date, snapshot.data_source
        )
        memory_codes = list(dict.fromkeys(list(prev_core_counts.keys()) + list(prior_day_counts.keys())))
        missing_core = [c for c in memory_codes if c not in snapshot.quotes]
        if missing_core and hasattr(self.provider, "fetch_batch_quotes"):
            try:
                extra_quotes = self.provider.fetch_batch_quotes(missing_core[:30])
                for code, q in extra_quotes.items():
                    if code not in snapshot.quotes:
                        snapshot.quotes[code] = q
            except Exception:
                pass

        # 2. Evaluate market sentiment cycle
        sentiment = evaluate_market_sentiment(snapshot)

        # 3. Enrich concepts (F10 with SQLite cache) for recalled universe
        all_quote_codes = [
            code for code, q in snapshot.quotes.items()
            if not (self.config.universe.exclude_st and q.is_st)
        ]
        concepts_map = self.provider.fetch_stock_concepts(all_quote_codes)
        snapshot.stock_concepts = concepts_map

        # 4. Match every recalled stock against configured tech themes
        stock_matches: dict[str, ThemeMatchResult] = {}
        for code in all_quote_codes:
            q = snapshot.quotes[code]
            stock_matches[code] = match_stock_themes(q, concepts_map.get(code), self.config.themes)

        # 4b. Whole-market Style Regime Radar (Tech vs Non-Tech)
        self._evaluate_style_regime(snapshot, stock_matches, sentiment)

        # 5. Compute tech theme heat radar & top-level Market Action Gate (Go / No-Go)
        theme_heats = compute_theme_heat(snapshot, stock_matches, self.config)
        theme_heat_map = {t.theme_id: t for t in theme_heats}

        prev_mainline_ids: list[str] = []
        macro_risk_score: float | None = None
        macro_risk_label = ""
        if self.db is not None:
            try:
                for m in self.db.list_reports(limit=20):
                    if m.get("data_source") == snapshot.data_source and str(m.get("trade_date") or "") < snapshot.trade_date:
                        prev_rep = self.db.get_report(m["report_id"])
                        if prev_rep and prev_rep.themes:
                            prev_mainline_ids = [t.theme_id for t in prev_rep.themes if t.is_mainline]
                            break
            except Exception:
                pass
            try:
                latest_etf = self.db.get_latest_etf_report()
                if latest_etf is not None and latest_etf.macro_regime and latest_etf.macro_regime.risk_appetite_label:
                    macro_risk_score = latest_etf.macro_regime.risk_appetite_score
                    macro_risk_label = latest_etf.macro_regime.risk_appetite_label
            except Exception:
                pass

        sentiment.action_gate = build_market_action_gate(
            sentiment=sentiment,
            themes=theme_heats,
            prev_mainline_ids=prev_mainline_ids,
            macro_risk_score=macro_risk_score,
            macro_risk_label=macro_risk_label,
        )
        sentiment.mainline_continuity = sentiment.action_gate.mainline_continuity

        # 6. Pre-filter tech candidates that pass universe rules before fetching minute/daily bars
        pop_map = {p.code: p for p in snapshot.popularity_rank}
        zt_map = {x.code: x for x in snapshot.zt_pool}
        zb_map = {x.code: x for x in snapshot.zb_pool}
        qs_map = {x.code: x for x in snapshot.qs_pool}
        recent_zt_5d = snapshot.recent_zt_5d or {}
        is_pre_open_zero_amt = sentiment.market_amount_yi < 50.0

        tech_pool_codes: list[str] = []
        allowed_theme_ids = set(theme_filter) if theme_filter else None
        for code, tm in stock_matches.items():
            if not tm.is_tech:
                continue
            if allowed_theme_ids and not (set(tm.matched_theme_ids) & allowed_theme_ids):
                continue
            q = snapshot.quotes.get(code)
            if not q:
                continue
            has_gene = (
                (code in zt_map)
                or (code in zb_map)
                or (code in qs_map)
                or (code in pop_map)
                or (code in prev_core_counts)
                or (code in prior_day_counts)
                or (code in recent_zt_5d)
            )
            if not self._passes_universe_filter(
                q,
                session,
                board_overrides=board_overrides,
                is_pre_open_zero_amt=is_pre_open_zero_amt,
                has_pool_gene=has_gene,
            ):
                continue
            tech_pool_codes.append(code)

        # Prioritize top 85 tech stocks using SLOW multi-day 10d dragon history + capacity anchors + damped today activity
        def _prelim_rank(code: str) -> float:
            q = snapshot.quotes[code]
            p = pop_map.get(code)
            zt5 = recent_zt_5d.get(code) or {}
            hist_lbc = max(
                zt_map[code].limit_up_days if code in zt_map else 0,
                int(zt5.get("max_lbc_5d") or 0),
                int(zt5.get("max_lbc_10d") or 0),
            )
            hist_days = max(
                1 if code in zt_map else 0,
                int(zt5.get("zt_days_5d") or 0),
                int(zt5.get("zt_days_10d") or 0),
            )

            hist_b = min(hist_lbc * 14.0 + hist_days * 7.5, 68.0)
            cont_b = min(prev_core_counts.get(code, 0) * 12.0 + prior_day_counts.get(code, 0) * 18.0, 54.0)
            amt_part = min(q.amount_yi * 8.0, 42.0) if session == SessionType.AUCTION else min(q.amount_yi, 85.0) * 0.90
            today_pool_b = 30.0 if code in zt_map else (18.0 if code in zb_map else (12.0 if code in qs_map else 0.0))
            pop_b = max(0.0, 28.0 - p.rank * 0.28) if p else 0.0
            pct_part = max(-6.0, min(q.pct_chg * 0.85, 16.0))
            return hist_b + cont_b + amt_part + today_pool_b + pop_b + pct_part

        tech_pool_codes.sort(key=_prelim_rank, reverse=True)
        selected_for_tech = tech_pool_codes[:85]

        # 7. Fetch minute bars, daily QFQ K-lines, benchmark index bars, regulatory notices, LHB & live macro news concurrently
        from concurrent.futures import ThreadPoolExecutor

        def _fetch_live_news_dicts() -> list[dict[str, str]]:
            if snapshot.data_source != "live":
                return []
            try:
                raw_news = fetch_market_macro_news(limit=18)
                return [
                    {"time": n.time, "source": n.source, "category": n.category, "title": n.title, "summary": n.summary}
                    for n in raw_news
                ]
            except Exception:
                return []

        with ThreadPoolExecutor(max_workers=6) as ex:
            fut_min = ex.submit(self.provider.fetch_minute_bars, selected_for_tech)
            fut_day = ex.submit(self.provider.fetch_daily_bars, selected_for_tech, 65)
            fut_idx = ex.submit(self.provider.fetch_index_daily_bars, 35)
            fut_not = ex.submit(self.provider.fetch_regulatory_notices, selected_for_tech[:45], 21)
            fut_lhb = ex.submit(self.provider.fetch_dragon_tiger_list, selected_for_tech[:50], snapshot.trade_date)
            fut_news = ex.submit(_fetch_live_news_dicts)
            minute_map = fut_min.result()
            daily_map = fut_day.result()
            try:
                index_daily_map = fut_idx.result()
            except Exception:
                index_daily_map = {}
            try:
                notice_map = fut_not.result()
            except Exception:
                notice_map = {}
            try:
                lhb_map = fut_lhb.result()
            except Exception:
                lhb_map = {}
            try:
                live_news_dicts = fut_news.result()
            except Exception:
                live_news_dicts = []
        snapshot.minute_bars = minute_map
        snapshot.daily_bars = daily_map

        # 7b. Upgrade Theme Heat Radar to 60% Multi-Day Consensus + 40% Today Heat using 65d member bars & 10d ZT persistence,
        #     then fuse macro/geopolitical theme reliability (live news + persisted user backdrop + cached LLM macro verdicts),
        #     and refresh Action Gate so both multi-day capital and macro tailwinds stay aligned!
        theme_heats = enrich_theme_heat_with_multiday_consensus(
            theme_heats=theme_heats,
            snapshot=snapshot,
            stock_matches=stock_matches,
            daily_map=daily_map,
            config=self.config,
        )
        backdrop_cfg = default_macro_backdrop()
        llm_macro_cache: dict[str, Any] | None = None
        if self.db is not None:
            try:
                backdrop_cfg = self.db.get_macro_backdrop()
                llm_macro_cache = self.db.get_llm_theme_macro_cache(ttl_days=3)
            except Exception:
                backdrop_cfg = default_macro_backdrop()
                llm_macro_cache = None

        macro_ctx = evaluate_theme_macro_reliability(
            themes=theme_heats,
            news_items=live_news_dicts,
            backdrop_cfg=backdrop_cfg,
            llm_macro_cache=llm_macro_cache,
            adjust_heat_score=True,
        )
        theme_heat_map = {t.theme_id: t for t in theme_heats}
        sentiment.action_gate = build_market_action_gate(
            sentiment=sentiment,
            themes=theme_heats,
            prev_mainline_ids=prev_mainline_ids,
            macro_risk_score=macro_risk_score,
            macro_risk_label=macro_risk_label,
        )
        sentiment.mainline_continuity = sentiment.action_gate.mainline_continuity

        # Load cross-day cached purity/catalyst verdicts (prior LLM DeepSeek/Qwen verdicts persist across intraday rescans)
        cached_purity_map: dict[str, dict[str, Any]] = {}
        if self.db is not None:
            try:
                cached_purity_map = self.db.get_cached_purity(selected_for_tech, ttl_days=5)
            except Exception:
                cached_purity_map = {}

        tech_benchmark_pct = round((sentiment.cyb_pct + sentiment.kc50_pct) / 2.0, 2)
        sess_cfg = (
            self.config.sessions.auction
            if session == SessionType.AUCTION
            else (
                self.config.sessions.midday
                if session == SessionType.MIDDAY
                else (self.config.sessions.tail if session == SessionType.TAIL else self.config.sessions.close)
            )
        )
        scale = sess_cfg.amount_scale_factor

        # Optional synergy: read latest National Team stance & estimated position ratio from SQLite if available
        nt_stance = ""
        if self.db is not None:
            try:
                latest_nt = self.db.get_latest_national_team_report()
                if latest_nt is not None:
                    nt_stance = latest_nt.stance_label
                    pos_part = (
                        f" · 预估仓位 {latest_nt.est_position_ratio_pct:.1f}%"
                        if latest_nt.est_position_ratio_pct > 0
                        else ""
                    )
                    sentiment.national_team_hint = (
                        f"{latest_nt.stance_label}（5日净流 {latest_nt.total_flow_5d_yi:+.1f}亿{pos_part} · {latest_nt.style_bias}）"
                    )
            except Exception:
                pass

        _, dragon_regime_label, _ = resolve_dragon_regime(sentiment)

        # 8. Two-pass candidate scoring:
        #    Pre-pass computes technicals (with real 5/10/20d RPS vs index bars) & 5d volume profiles so we can
        #    derive exact per-stock `theme_amt_share_pct` inside each theme before 6-dim slow dragon consensus scoring.
        pre_tech: dict[str, tuple[float, Any, Any]] = {}
        theme_5d_amt_sum: dict[str, float] = defaultdict(float)
        for code in selected_for_tech:
            q = snapshot.quotes[code]
            tm = stock_matches[code]
            m_bars = minute_map.get(code, [])
            d_bars = daily_map.get(code, [])

            eff_scale = (
                estimate_stock_intraday_vol_scale(q, m_bars, session, default_scale=scale)
                if snapshot.data_source == "live"
                else scale
            )

            tech = compute_technical_metrics(
                quote=q,
                minute_bars=m_bars,
                daily_bars=d_bars,
                session=session,
                tech_benchmark_pct=tech_benchmark_pct,
                amount_scale_factor=eff_scale,
                index_daily_bars=index_daily_map,
            )

            vol_profile = compute_volume_profile(
                quote=q,
                minute_bars=m_bars,
                daily_bars=d_bars,
                session=session,
                tech=tech,
                amount_scale_factor=eff_scale,
            )
            pre_tech[code] = (eff_scale, tech, vol_profile)
            amt_ref = vol_profile.avg_5d_amount_yi if vol_profile.avg_5d_amount_yi > 0 else round(q.amount_yi * eff_scale, 2)
            if tm.primary_theme_id:
                theme_5d_amt_sum[tm.primary_theme_id] += max(amt_ref, 0.0)

        prelim_records: list[dict[str, Any]] = []
        for code in selected_for_tech:
            q = snapshot.quotes[code]
            tm = stock_matches[code]
            pop_item = pop_map.get(code)
            zt_item = zt_map.get(code)
            zb_item = zb_map.get(code)
            qs_item = qs_map.get(code)
            eff_scale, tech, vol_profile = pre_tech[code]

            zt5 = recent_zt_5d.get(code) or {}
            max_lbc_5d = max(zt_item.limit_up_days if zt_item else 0, int(zt5.get("max_lbc_5d") or 0))
            zt_days_5d = max(1 if zt_item else 0, int(zt5.get("zt_days_5d") or 0))
            max_lbc_10d = max(max_lbc_5d, int(zt5.get("max_lbc_10d") or 0))
            zt_days_10d = max(zt_days_5d, int(zt5.get("zt_days_10d") or 0))
            md_days = prior_day_counts.get(code, 0) + 1

            amt_ref = vol_profile.avg_5d_amount_yi if vol_profile.avg_5d_amount_yi > 0 else round(q.amount_yi * eff_scale, 2)
            theme_tot = theme_5d_amt_sum.get(tm.primary_theme_id, 0.0)
            theme_amt_share_pct = round((amt_ref / theme_tot) * 100.0, 1) if theme_tot > 0 else 0.0

            supply_chain_tag, sub_chain_code = classify_supply_chain(
                matched_concepts=tm.matched_concepts,
                core_logic=tm.core_logic,
                name=q.name,
                primary_theme_id=tm.primary_theme_id,
                industry=q.industry,
            )
            rel_score, rel_label, rel_note = evaluate_stock_theme_reliability(
                theme_heat=theme_heat_map.get(tm.primary_theme_id),
                supply_chain_tag=supply_chain_tag,
                sub_chain_code=sub_chain_code,
                macro_ctx=macro_ctx,
            )

            score, reasons, risk_flags = score_candidate(
                quote=q,
                session=session,
                config=self.config,
                tech=tech,
                theme_match=tm,
                theme_heat_map=theme_heat_map,
                pop_item=pop_item,
                zt_item=zt_item,
                zb_item=zb_item,
                qs_item=qs_item,
                avg_5d_amount_yi=vol_profile.avg_5d_amount_yi,
                max_lbc_5d=max_lbc_5d,
                zt_days_5d=zt_days_5d,
                multi_day_days=md_days,
                amount_scale_factor=eff_scale,
                sentiment=sentiment,
                dragon_tiger=lhb_map.get(code),
                cached_purity=cached_purity_map.get(code),
                max_lbc_10d=max_lbc_10d,
                zt_days_10d=zt_days_10d,
                theme_amt_share_pct=theme_amt_share_pct,
                theme_reliability_score=rel_score,
                supply_chain_tag=supply_chain_tag,
            )

            plan = plan_trade_action(
                quote=q,
                session=session,
                config=self.config,
                sentiment=sentiment,
                score=score,
                tech=tech,
                zt_item=zt_item,
                zb_item=zb_item,
                amount_scale_factor=eff_scale,
            )
            vol_profile.volume_guide = build_volume_guide(session, plan.buy_strategy, vol_profile)

            prelim_records.append(
                {
                    "code": code,
                    "quote": q,
                    "tm": tm,
                    "primary_theme_id": tm.primary_theme_id,
                    "pop_item": pop_item,
                    "zt_item": zt_item,
                    "zb_item": zb_item,
                    "qs_item": qs_item,
                    "tech": tech,
                    "score": score,
                    "reasons": reasons,
                    "risk_flags": risk_flags,
                    "plan": plan,
                    "vol_profile": vol_profile,
                    "est_amount_yi": round(q.amount_yi * eff_scale, 2),
                    "avg_5d_amount_yi": vol_profile.avg_5d_amount_yi,
                    "max_lbc_5d": max_lbc_5d,
                    "zt_days_5d": zt_days_5d,
                    "max_lbc_10d": max_lbc_10d,
                    "zt_days_10d": zt_days_10d,
                    "theme_amt_share_pct": theme_amt_share_pct,
                    "multi_day_days": md_days,
                    "supply_chain_tag": supply_chain_tag,
                    "theme_reliability_score": rel_score,
                    "theme_reliability_label": rel_label,
                    "theme_reliability_note": rel_note,
                }
            )

        echelon_map = assign_theme_echelon(prelim_records)

        all_candidates: list[StockCandidate] = []
        for rec in prelim_records:
            code = rec["code"]
            q = rec["quote"]
            tm = rec["tm"]
            pop_item = rec["pop_item"]
            zt_item = rec["zt_item"]
            zb_item = rec["zb_item"]
            qs_item = rec["qs_item"]
            tech = rec["tech"]
            score = rec["score"]
            reasons = list(rec["reasons"])
            risk_flags = list(rec["risk_flags"])
            plan = rec["plan"]
            vol_profile = rec["vol_profile"]
            theme_rank, theme_pos_label = echelon_map.get(code, (0, ""))

            lhb_info = lhb_map.get(code)
            tradeability = assess_tradeability(
                quote=q,
                daily_bars=daily_map.get(code, []),
                sentiment=sentiment,
                theme_heat=theme_heat_map.get(tm.primary_theme_id),
                tech=tech,
                volume_profile=vol_profile,
                buy_strategy=plan.buy_strategy,
                buyable=plan.buyable,
                zt_item=zt_item,
                zb_item=zb_item,
                national_team_stance=nt_stance,
                index_daily_bars=index_daily_map,
                recent_notices=notice_map.get(code, []),
                score_breakdown=score,
                theme_rank=theme_rank,
                theme_position_label=theme_pos_label,
                trade_date=snapshot.trade_date,
                session=session,
                dragon_tiger=lhb_info,
                max_lbc_5d=max(int(rec["max_lbc_5d"]), int(rec["max_lbc_10d"])),
                stop_loss_price=plan.key_levels.stop_loss_ref,
                theme_reliability_score=float(rec["theme_reliability_score"]),
                theme_reliability_label=str(rec["theme_reliability_label"]),
            )

            playbook = build_execution_playbook(
                quote=q,
                session=session,
                key_levels=plan.key_levels,
                vp=vol_profile,
                buy_strategy=plan.buy_strategy,
                buyable=plan.buyable,
                leader_role=plan.leader_role,
                tradeability=tradeability,
                score=score,
                tech=tech,
            )

            if lhb_info and lhb_info.seat_verdict == "🟢 机构/游资锁仓共振":
                reasons.insert(0, f"🐉 {lhb_info.seat_verdict}（净买 {lhb_info.net_buy_yi:+.2f} 亿）")
            if tradeability.consensus_status.startswith(("🔥", "⚡", "🔄")):
                reasons.insert(0, tradeability.consensus_status)
            if theme_pos_label.startswith("题材龙一"):
                reasons.insert(0, f"👑 {theme_pos_label}（{tm.primary_theme_name}）")

            combined_risks = list(dict.fromkeys(risk_flags + plan.extra_risk_flags))
            if lhb_info and lhb_info.seat_verdict.startswith(("🔴", "⚠️")):
                combined_risks.insert(0, f"{lhb_info.seat_verdict}：{lhb_info.seat_summary}")
            if tradeability.lifecycle_stage.startswith(("⚡ 一致加速鱼尾", "💀 高位派发")):
                combined_risks.insert(0, f"龙头阶段警示：{tradeability.lifecycle_stage}")
            if "后排跟风" in theme_pos_label:
                combined_risks.insert(0, f"同题材身位靠后({theme_pos_label})，宁做龙一分歧、慎追后排跟风")
            if tradeability.consensus_status == "⏳ 公告待次日检验渡劫":
                combined_risks.insert(0, "盘后新发公告待次日 9:25–9:45 检验渡劫，确认分歧转一致再动手")
            elif tradeability.consensus_status.startswith(("💀", "⚠️")):
                combined_risks.insert(0, tradeability.consensus_status)

            severe_n = [n for n in tradeability.recent_notices if n.level == "severe"]
            if tradeability.landmine_flags and not tradeability.consensus_status.startswith("🔥 利空渡劫成功"):
                combined_risks.insert(0, f"公告正文排雷警示：{'、'.join(tradeability.landmine_flags[:3])}")
            if severe_n:
                combined_risks.insert(0, f"官方重点监管公告({severe_n[0].date})：{severe_n[0].title[:36]}")
            elif tradeability.regulation_risk == "红线警戒":
                combined_risks.insert(0, f"交易所监管红线警戒：10日偏离 {tradeability.dev_10d_pct:+.1f}%（距+100%红线余 {tradeability.headroom_to_100_pct:.1f}%）")
            elif tradeability.regulation_risk == "控异动敏感":
                combined_risks.insert(0, f"真龙控异动敏感区：10日偏离 {tradeability.dev_10d_pct:+.1f}%，严禁追高打板，仅限≤1成分歧低吸")
            elif tradeability.regulation_risk == "异动临近":
                combined_risks.append(f"临近异动敏感区：10日偏离 {tradeability.dev_10d_pct:+.1f}%，谨防控异动压盘")

            lbc = zt_item.limit_up_days if zt_item else 0
            max_lbc_5d = int(rec["max_lbc_5d"])
            zt_days_5d = int(rec["zt_days_5d"])
            max_lbc_10d = int(rec["max_lbc_10d"])
            zt_days_10d = int(rec["zt_days_10d"])
            md_days = int(rec["multi_day_days"])

            zt_stat_label = ""
            stat_src = zt_item or zb_item or qs_item
            if stat_src and stat_src.zt_stat_days > 0 and stat_src.zt_stat_count > 0:
                zt_stat_label = f"{stat_src.zt_stat_days}天{stat_src.zt_stat_count}板"
            elif max_lbc_10d >= 2 and lbc == 0:
                zt_stat_label = f"近10日最高{max_lbc_10d}板"

            prior_hits = prev_core_counts.get(code, 0)
            cont_count = prior_hits + 1
            if md_days >= 2 and prior_hits >= 1:
                cont_tag = f"跨{md_days}日主线核心 · 核心留存(连续{cont_count}次)"
            elif md_days >= 2:
                cont_tag = f"跨{md_days}日主线核心"
            elif prior_hits >= 1:
                cont_tag = f"核心留存(连续{cont_count}次)"
            elif prev_scan_count >= 1:
                cont_tag = "盘中新晋"
            else:
                cont_tag = ""

            candidate = StockCandidate(
                code=code,
                name=q.name,
                board=q.board,
                board_label=BOARD_LABELS[q.board],
                industry=q.industry,
                price=round(q.price, 2),
                pct_chg=round(q.pct_chg, 2),
                amount_yi=round(q.amount_yi, 2),
                est_amount_yi=rec["est_amount_yi"],
                turnover_pct=round(q.turnover_pct, 2),
                volume_ratio=round(q.volume_ratio, 2),
                float_mv_yi=round(q.float_mv_yi, 1),
                popularity_rank=pop_item.rank if pop_item else None,
                popularity_rank_change=pop_item.rank_change if pop_item else 0,
                is_limit_up=q.is_limit_up or (zt_item is not None),
                is_one_word_limit_up=q.is_one_word_limit_up,
                is_broken_limit=zb_item is not None,
                limit_up_days=lbc,
                max_lbc_5d=max_lbc_5d,
                zt_days_5d=zt_days_5d,
                max_lbc_10d=max_lbc_10d,
                zt_days_10d=zt_days_10d,
                theme_amt_share_pct=float(rec["theme_amt_share_pct"]),
                zt_stat_label=zt_stat_label,
                first_seal_time=(zt_item.first_seal_time if zt_item else (zb_item.first_seal_time if zb_item else "")),
                seal_amount_yi=round(max(zt_item.seal_amount_yi if zt_item else 0.0, q.bid1_seal_yi), 2),
                broken_count=(zt_item.broken_count if zt_item else (zb_item.broken_count if zb_item else 0)),
                primary_theme_id=tm.primary_theme_id,
                primary_theme_name=tm.primary_theme_name,
                matched_themes=tm.matched_theme_names,
                matched_concepts=tm.matched_concepts,
                core_logic=tm.core_logic,
                theme_rank=theme_rank,
                theme_position_label=theme_pos_label,
                consensus_tag=tradeability.consensus_status,
                lifecycle_stage=tradeability.lifecycle_stage,
                dragon_tiger=lhb_info,
                leader_role=plan.leader_role,
                buyable=plan.buyable,
                unbuyable_reason=plan.unbuyable_reason,
                buy_strategy=plan.buy_strategy,
                action_plan=plan.action_plan,
                key_levels=plan.key_levels,
                reasons=reasons[:6],
                risk_flags=combined_risks[:5],
                score=score,
                tech=tech,
                volume_profile=vol_profile,
                tradeability=tradeability,
                execution_playbook=playbook,
                continuity_count=cont_count,
                continuity_tag=cont_tag,
                multi_day_days=md_days,
                supply_chain_tag=str(rec["supply_chain_tag"]),
                theme_reliability_score=float(rec["theme_reliability_score"]),
                theme_reliability_label=str(rec["theme_reliability_label"]),
                theme_reliability_note=str(rec["theme_reliability_note"]),
            )
            all_candidates.append(candidate)

        # 9. Organic Slow-Dominated Multi-Day Consensus Ranking + Dragon-First `buyable_picks` Alignment:
        #    - `core_dragons`: TOP 10 intact multi-day tech dragons across ALL candidates (including sealed limit-ups
        #      & normal washout leaders) ranked purely by 6-dim multi-day consensus + theme macro reliability.
        #    - `buyable_picks`: Guaranteed to put EVERY buyable core dragon first, followed strictly by qualified
        #      same-mainline substitutes (weak followers demoted cleanly in reconciliation).
        limits = self.config.scoring.output_limits
        buyable_all = [c for c in all_candidates if c.buyable]

        tier_smooth = {
            "S级核心焦点": 4.5,
            "A级优选执行": 2.5,
            "B级轻仓试错": 0.0,
            "情绪风向标": -1.5,
            "真龙观察(不追)": -5.0,
            "放弃观望": -8.0,
        }
        verdict_smooth = {"优选可做": 3.5, "谨慎试错": 0.0, "仅作情绪锚": -1.0, "建议放弃": -12.0}

        def _stability_and_dragon_bonus(c: StockCandidate) -> float:
            b = 0.0
            if c.tradeability.verdict != "建议放弃":
                if c.multi_day_days >= 2:
                    b += min((c.multi_day_days - 1) * 2.5, 6.0)
                if c.continuity_count > 1:
                    b += min((c.continuity_count - 1) * 1.5, 3.5)
            if c.theme_position_label.startswith("题材龙一"):
                b += 5.5
            elif "后排跟风" in c.theme_position_label:
                b -= 6.5
            if c.consensus_tag.startswith("🔥"):
                b += 4.5
            elif c.consensus_tag.startswith(("⚡", "🔄")):
                b += 2.5
            if c.dragon_tiger:
                if c.dragon_tiger.seat_verdict == "🟢 机构/游资锁仓共振":
                    b += 3.0
                elif c.dragon_tiger.seat_verdict.startswith("🔴"):
                    b -= 6.5
            if c.lifecycle_stage.startswith("🎯"):
                b += 2.0
            elif c.lifecycle_stage.startswith("⚡ 一致加速鱼尾"):
                b -= 5.0
            if c.theme_reliability_score >= 74.0:
                b += 4.5
            elif c.theme_reliability_score >= 62.0:
                b += 1.5
            elif 0.0 < c.theme_reliability_score <= 43.0:
                b -= 7.5
            return b

        def _core_dragon_key(c: StockCandidate) -> tuple[int, float]:
            is_main_theme = 1 if (theme_heat_map.get(c.primary_theme_id) and theme_heat_map[c.primary_theme_id].is_mainline) else 0
            is_crown = 1 if c.theme_position_label.startswith("题材龙一") else 0
            lhb_adj = (
                2.5 if (c.dragon_tiger and c.dragon_tiger.seat_verdict == "🟢 机构/游资锁仓共振")
                else (-8.0 if (c.dragon_tiger and c.dragon_tiger.seat_verdict.startswith("🔴")) else 0.0)
            )
            rel_adj = (
                6.0 if c.theme_reliability_score >= 74.0
                else (2.5 if c.theme_reliability_score >= 62.0 else (-8.0 if (0.0 < c.theme_reliability_score <= 43.0) else 0.0))
            )
            return (
                1 if ("后排跟风" not in (c.theme_position_label or "")) else 0,
                c.score.dragon_status_score
                + is_main_theme * 4.5
                + is_crown * 4.5
                + lhb_adj
                + rel_adj
                + min(max(c.multi_day_days - 1, 0) * 1.8, 5.4),
            )

        intact_core_pool = [
            c for c in all_candidates
            if not c.lifecycle_stage.startswith("💀 高位派发")
            and not (c.tech.ma10 > 0 and c.price < c.tech.ma10 * 0.96)
            and c.pct_chg > -7.5
            and c.score.dragon_status_score >= 52.0
            and "后排跟风" not in (c.theme_position_label or "")
            and c.theme_position_label != "蹭概念(淘汰)"
        ]
        if len(intact_core_pool) < 3:
            intact_core_pool = [
                c for c in all_candidates
                if not c.lifecycle_stage.startswith("💀 高位派发")
                and not (c.tech.ma10 > 0 and c.price < c.tech.ma10 * 0.96)
                and c.pct_chg > -7.5
                and c.score.dragon_status_score >= 52.0
            ]
        intact_core_pool.sort(key=_core_dragon_key, reverse=True)

        # Reliable-Theme Co-Leading Dragon Echelon Builder (靠谱题材优先 + 每条主线 2-4 只真龙共进):
        # 1) Reserve 3-4 co-leading dragons per reliable mainline theme (e.g. 空间龙 + 20cm先锋 + 容量中军 / 共进龙二龙三).
        # 2) If all top 2-3 dragons of a reliable mainline are currently sealed/red-line/climax-tail, guarantee
        #    inclusion of that theme's #1 intact buyable co-leader so actionable entries in reliable themes surface cleanly!
        def _is_actionable_co_leader(c: StockCandidate) -> bool:
            return (
                c.buyable
                and c.tradeability.verdict != "建议放弃"
                and c.execution_playbook.priority_tier not in ("真龙观察(不追)", "情绪风向标", "放弃观望")
                and not (c.dragon_tiger and c.dragon_tiger.seat_verdict.startswith("🔴"))
                and (c.theme_reliability_score > 43.0 or c.theme_reliability_score == 0.0)
            )

        max_core_slots = 12
        selected_core: list[StockCandidate] = []
        selected_codes: set[str] = set()

        reliable_themes = [
            t for t in theme_heats
            if (t.is_mainline or t.reliability_score >= 70.0) and t.reliability_score >= 44.0
        ]
        for t_idx, th in enumerate(reliable_themes[:3]):
            theme_members = [
                c for c in intact_core_pool
                if c.primary_theme_id == th.theme_id
                and (c.theme_reliability_score > 43.0 or c.theme_reliability_score == 0.0)
            ]
            if not theme_members:
                continue
            theme_quota = 4 if (t_idx == 0 and th.is_mainline) else 3
            picked_for_theme: list[StockCandidate] = []
            for c in theme_members:
                if c.code in selected_codes:
                    continue
                if len(picked_for_theme) >= theme_quota:
                    break
                # Reserve co-leaders with genuine dragon status (or top 2 of the reliable theme)
                if len(picked_for_theme) < 2 or c.score.dragon_status_score >= 60.0 or c.theme_position_label.startswith("题材龙一"):
                    picked_for_theme.append(c)
                    selected_codes.add(c.code)

            # Guarantee at least 1 actionable buyable co-leader inside each reliable mainline when one exists!
            if not any(_is_actionable_co_leader(c) for c in picked_for_theme):
                buyable_co = [
                    c for c in theme_members
                    if c.code not in selected_codes
                    and _is_actionable_co_leader(c)
                    and c.score.dragon_status_score >= 58.0
                    and (c.theme_rank <= 4 or c.theme_position_label.startswith(("题材龙一", "核心前排")))
                ]
                if buyable_co:
                    best_co = buyable_co[0]
                    if len(picked_for_theme) >= theme_quota and len(picked_for_theme) >= 3:
                        # Swap out the lowest-ranked non-buyable slot of this theme so quota stays tight
                        removed = picked_for_theme.pop()
                        selected_codes.discard(removed.code)
                    picked_for_theme.append(best_co)
                    selected_codes.add(best_co.code)

            selected_core.extend(picked_for_theme)

        # Fill remaining slots up to max_core_slots with top intact non-headwind dragons across all themes
        for c in intact_core_pool:
            if len(selected_core) >= max_core_slots:
                break
            if c.code in selected_codes:
                continue
            if 0.0 < c.theme_reliability_score <= 43.0:
                continue
            selected_core.append(c)
            selected_codes.add(c.code)
        if len(selected_core) < min(6, len(intact_core_pool)):
            for c in intact_core_pool:
                if len(selected_core) >= max_core_slots:
                    break
                if c.code not in selected_codes:
                    selected_core.append(c)
                    selected_codes.add(c.code)

        selected_core.sort(key=_core_dragon_key, reverse=True)
        core_dragons = [c.model_copy(deep=True) for c in selected_core[:max_core_slots]]
        core_dragon_code_set = {c.code for c in core_dragons}

        def _master_rank_key(c: StockCandidate) -> tuple[int, int, float]:
            is_playable = 1 if (c.tradeability.verdict != "建议放弃" and c.execution_playbook.priority_tier != "真龙观察(不追)") else 0
            is_core = 1 if c.code in core_dragon_code_set else 0
            continuous = (
                c.score.dragon_status_score * 0.56
                + c.score.composite_score * 0.22
                + c.tradeability.win_rate_score * 0.22
                + tier_smooth.get(c.execution_playbook.priority_tier, 0.0)
                + verdict_smooth.get(c.tradeability.verdict, 0.0)
                + _stability_and_dragon_bonus(c)
            )
            return (is_playable, is_core, continuous)

        buyable_all.sort(key=_master_rank_key, reverse=True)
        # Guarantee every buyable core dragon is included in buyable_picks before slicing
        buyable_core_first = [c for c in buyable_all if c.code in core_dragon_code_set]
        buyable_non_core = [c for c in buyable_all if c.code not in core_dragon_code_set]
        buyable_picks = (buyable_core_first + buyable_non_core)[: limits.top_buyable_total]

        popularity_leaders = sorted(
            buyable_all,
            key=lambda c: (
                1 if c.tradeability.verdict != "建议放弃" else 0,
                c.score.popularity_score * 0.45
                + c.score.dragon_status_score * 0.35
                + c.tradeability.win_rate_score * 0.20
                + _stability_and_dragon_bonus(c) * 0.45,
                c.score.composite_score,
            ),
            reverse=True,
        )[: limits.top_popularity]

        rally_leaders = sorted(
            buyable_all,
            key=lambda c: (
                1 if c.tradeability.verdict != "建议放弃" else 0,
                c.score.rally_score * 0.45
                + c.score.dragon_status_score * 0.35
                + c.tradeability.win_rate_score * 0.20
                + _stability_and_dragon_bonus(c) * 0.45,
                c.score.composite_score,
            ),
            reverse=True,
        )[: limits.top_rally]

        benchmarks = [c for c in all_candidates if c.leader_role == "板块风向标" or c.execution_playbook.priority_tier == "真龙观察(不追)"]
        benchmarks.sort(
            key=lambda c: (c.limit_up_days, c.max_lbc_10d, c.seal_amount_yi, c.score.dragon_status_score),
            reverse=True,
        )
        benchmarks = benchmarks[: limits.top_benchmarks]

        # 10. Build consecutive-board ladder & executive summary notes
        ladder = self._build_ladder(snapshot, stock_matches)
        summary_notes = self._build_summary_notes(
            session=session,
            sentiment=sentiment,
            themes=theme_heats,
            buyable_picks=buyable_picks,
            benchmarks=benchmarks,
        )
        if macro_ctx.source_summary:
            summary_notes.insert(1, f"题材宏观可靠性定调（{macro_ctx.preset_label}）：{macro_ctx.source_summary}")

        now_cn = datetime.now(CHINA_TZ)
        report_id = f"{snapshot.trade_date.replace('-', '')}_{session.value}_{now_cn.strftime('%H%M%S')}"
        high_wr_cnt = sum(1 for c in buyable_picks if c.tradeability.verdict == "优选可做")
        caution_cnt = sum(1 for c in buyable_picks if c.tradeability.verdict == "谨慎试错")
        avoid_cnt = sum(1 for c in buyable_picks if c.tradeability.verdict == "建议放弃")
        retained_cnt = sum(1 for c in buyable_picks if c.continuity_count >= 2 or c.multi_day_days >= 2)
        dragon_cnt = sum(1 for c in buyable_picks if c.theme_position_label.startswith("题材龙一"))
        consensus_cnt = sum(1 for c in buyable_picks if c.consensus_tag.startswith(("🔥", "⚡", "🔄")))
        lhb_matched_cnt = sum(1 for c in all_candidates if c.dragon_tiger is not None)
        report = ScanReport(
            report_id=report_id,
            generated_at=now_cn.strftime("%Y-%m-%d %H:%M:%S"),
            trade_date=snapshot.trade_date,
            session=session,
            session_label=sess_cfg.label,
            data_source=snapshot.data_source,
            indices=snapshot.indices,
            sentiment=sentiment,
            themes=theme_heats,
            core_dragons=core_dragons,
            buyable_picks=buyable_picks,
            popularity_leaders=popularity_leaders,
            rally_leaders=rally_leaders,
            benchmarks=benchmarks,
            ladder=ladder,
            summary_notes=summary_notes,
            warnings=snapshot.warnings,
            dragon_regime_label=dragon_regime_label,
            macro_backdrop_summary=macro_ctx.source_summary,
            stats={
                "recalled_total": len(snapshot.quotes),
                "rolling_5d_zt_pool_size": len(recent_zt_5d),
                "tech_matched_total": len(tech_pool_codes),
                "deep_analyzed_total": len(selected_for_tech),
                "core_dragons_total": len(core_dragons),
                "buyable_total": len(buyable_all),
                "high_winrate_count": high_wr_cnt,
                "caution_count": caution_cnt,
                "avoid_count": avoid_cnt,
                "retained_core_count": retained_cnt,
                "theme_dragon_count": dragon_cnt,
                "consensus_dragon_count": consensus_cnt,
                "lhb_matched_count": lhb_matched_cnt,
                "benchmark_total": len(benchmarks),
                "action_gate_level": sentiment.action_gate.gate_level,
                "macro_backdrop_preset": macro_ctx.preset_id,
                "macro_backdrop_label": macro_ctx.preset_label,
            },
        )

        # 11. Attach fast zero-cost baseline Catalyst & Authenticity Brief and persist rule purity anchors
        try:
            from ashare_hunter.ai.stock_catalyst_analyst import (
                analyze_stock_dragon_catalysts,
                apply_dragon_brief_to_report,
            )

            base_brief = analyze_stock_dragon_catalysts(
                report=report,
                llm_cfg=LlmConfig(enabled=False),
                news_items=live_news_dicts,
            )
            apply_dragon_brief_to_report(report, base_brief)
            if save_to_db and self.db is not None and base_brief.stock_verdicts:
                self.db.upsert_cached_purity(
                    [
                        {
                            "code": v.code,
                            "authenticity_grade": v.authenticity_grade,
                            "catalyst_level": v.catalyst_level,
                            "logic_score_delta": v.logic_score_delta,
                            "thesis": v.thesis,
                            "source_mode": "rule",
                            "trade_date": report.trade_date,
                        }
                        for v in base_brief.stock_verdicts
                    ]
                )
        except Exception:
            pass

        # 12. Single-Source-of-Truth Reconciliation (Dragon-First + anti-filler + per-dragon roadmaps + decoupled intraday_status)
        reconcile_unified_identity_and_t1_action(report)

        # 13. Organic Multi-Day Consensus TOP 3 (no artificial auto-locking; honors user manual pins only)
        master_score_map = {c.code: _master_rank_key(c)[2] for c in report.buyable_picks}
        apply_daily_focus_lock_to_report(
            report,
            self.db,
            master_scores=master_score_map,
            save_lock=save_to_db,
            manual_only=True,
        )

        # Sync T+1 referee picks with final reconciled unified_identity & t1_action
        if report.dragon_brief is not None:
            reconciled_guns: list[dict[str, str]] = []
            for c in report.buyable_picks:
                if c.t1_action == "🔥 今日主攻" and len(reconciled_guns) < 2:
                    pb = c.execution_playbook
                    reconciled_guns.append(
                        {
                            "code": c.code,
                            "name": c.name,
                            "action": c.t1_action,
                            "buy_zone": f"{pb.buy_zone_low:.2f}~{pb.buy_zone_high:.2f}元",
                            "reason": f"{c.dragon_buy_tier or c.unified_identity} · {c.supply_chain_tag or c.primary_theme_name} · {c.catalyst_grade or '主线核心'} · 合规{c.tradeability.win_rate_score:.0f}分 · 盈亏比1:{pb.risk_reward_ratio:.1f}",
                            "next_day_exit": c.t1_next_day_exit,
                        }
                    )
            report.dragon_brief.t1_final_picks = reconciled_guns

        # 14. Stock <-> ETF Synergy Redirect when 0 primary stock guns exist
        if report.stats.get("t1_attack_count", 0) == 0:
            etf_hint = ""
            if self.db is not None:
                try:
                    latest_etf = self.db.get_latest_etf_report()
                    if latest_etf is not None:
                        etf_picks = list(latest_etf.right_buy_picks[:2]) + list(latest_etf.left_buy_picks[:1])
                        if etf_picks:
                            names = "、".join(f"{e.name}({e.code}·{e.signal_label})" for e in etf_picks[:3])
                            etf_hint = (
                                f"💡 今日个股「🔥 今日主攻」为 0（宁缺毋滥，不强行在个股里硬买）："
                                f"已为您联动最新 ETF 波段机会 → {names}，可一键切换至「ETF 波段」做低回撤顺风趋势！"
                            )
                except Exception:
                    pass
            if not etf_hint:
                etf_hint = (
                    "💡 今日个股「🔥 今日主攻」为 0（T+1 胜率不足宁可空仓）："
                    "可耐心等【🎯 等回踩低吸】核心回到买区，或一键切换至「ETF 波段」寻找全市场顺风宽基/行业波段机会。"
                )
            report.etf_synergy_hint = etf_hint

        if save_to_db and self.db is not None:
            self.db.save_report(report)

        return report

    def _build_summary_notes(
        self,
        *,
        session: SessionType,
        sentiment: Any,
        themes: list[Any],
        buyable_picks: list[StockCandidate],
        benchmarks: list[StockCandidate],
    ) -> list[str]:
        notes: list[str] = []
        gate = getattr(sentiment, "action_gate", None)
        if gate and gate.headline:
            notes.append(f"短线行情总闸：{gate.headline} — {gate.execution_rule}")
        if sentiment.market_amount_yi < 50.0 and not buyable_picks:
            notes.append(
                "当前处于盘前/集合竞价时段（两市尚未正式开盘成交），量能与买点筛选将在 09:30 开盘后自动生效；如需查看上一交易日复盘与执行卡，请在下方「历史复盘」中一键载入。"
            )
        if getattr(sentiment, "style_advice", ""):
            notes.append(f"全市场风格雷达（{sentiment.style_regime}）：{sentiment.style_advice}")
        notes.append(
            f"情绪与监管定调：{sentiment.stage}（{sentiment.score}分）· 监管【{sentiment.regulation_env}】· "
            f"高度【{sentiment.height_regime}】· 晋级率 {sentiment.promotion_rate_pct:.0f}% · 流动性【{sentiment.liquidity_regime}】 — {sentiment.position_advice}"
        )
        if sentiment.national_team_hint:
            notes.append(f"国家队宽基联动：{sentiment.national_team_hint}")

        mainlines = [t for t in themes if t.is_mainline]
        if mainlines:
            ml_txt = " / ".join(f"{t.theme_name}(热度{t.heat_score}, 涨停{t.zt_count}家)" for t in mainlines)
            notes.append(f"科技主线聚焦（{getattr(sentiment, 'mainline_continuity', '常规轮动')}）：{ml_txt}")
        else:
            notes.append("科技主线暂无高热度一致大主线，严禁在弱势震荡中强行制造假主线，以观察或极轻仓核心低吸为主。")

        if benchmarks:
            bm_txt = "、".join(f"{b.name}({b.limit_up_days}板)" for b in benchmarks[:3])
            notes.append(f"真龙风向标 / 只持不追观察（看情绪不盲追）：{bm_txt}")

        if buyable_picks:
            good_picks = [p for p in buyable_picks if p.tradeability.verdict == "优选可做"]
            caution_picks = [p for p in buyable_picks if p.tradeability.verdict == "谨慎试错"]
            avoid_picks = [p for p in buyable_picks if p.tradeability.verdict == "建议放弃"]
            if gate and gate.gate_color == "red" and not good_picks:
                notes.append(
                    f"🔴 行情红灯保护生效：今日「优选可做 0 只」（谨慎试错 {len(caution_picks)} 只 · 建议放弃 {len(avoid_picks)} 只），"
                    f"宁可空仓错过、绝不逆势矮子拔将军硬追！"
                )
            else:
                focus_pool = good_picks or caution_picks or buyable_picks
                top3 = "、".join(
                    f"{p.name}[{p.execution_playbook.action_verb or p.theme_position_label}/胜率{p.tradeability.win_rate_score:.0f}/买区{p.execution_playbook.buy_zone_low:.2f}~{p.execution_playbook.buy_zone_high:.2f}]"
                    for p in focus_pool[:3]
                )
                horizon = (
                    "09:30 开盘前15分钟"
                    if session == SessionType.AUCTION
                    else (
                        "下午 13:00-15:00"
                        if session == SessionType.MIDDAY
                        else ("14:30-14:55 尾盘确认" if session == SessionType.TAIL else "次日竞价/盘中")
                    )
                )
                notes.append(
                    f"9维胜率与真龙身位赛马（优选可做 {len(good_picks)} 只 · 谨慎试错 {len(caution_picks)} 只 · 建议放弃 {len(avoid_picks)} 只）"
                    f" — {horizon}核心焦点：{top3}"
                )
            cons_stars = [p for p in buyable_picks if p.consensus_tag.startswith(("🔥", "⚡", "🔄"))]
            if cons_stars:
                c_txt = "、".join(f"{p.name}({p.consensus_tag})" for p in cons_stars[:3])
                notes.append(f"真龙渡劫 / 分歧转一致亮点：{c_txt}")
        else:
            notes.append("当前严格风控与科技主线过滤下无理想买点，建议空仓或轻仓等待情绪回暖。")
        return notes
