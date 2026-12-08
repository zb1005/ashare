from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
import uuid

from ashare_hunter.config import StrategyConfig
from ashare_hunter.data.live_provider import LiveMarketDataProvider
from ashare_hunter.models import BoardType, IndexQuote, MinuteBar, ScanReport, StockCandidate, StockQuote
from ashare_hunter.monitor.models import (
    ConditionCheck,
    LiveSignalItem,
    MonitorAlert,
    MonitorTickReport,
    WatchItem,
)
from ashare_hunter.storage.cache_db import HunterDatabase

CHINA_TZ = timezone(timedelta(hours=8))


def detect_market_phase(now_cn: datetime) -> tuple[str, bool, float]:
    """Return (phase_label, is_trading_time, elapsed_trading_fraction_0_to_1)."""
    if now_cn.weekday() >= 5:
        return "休市复盘", False, 1.0
    hm = now_cn.hour * 100 + now_cn.minute
    if 915 <= hm < 930:
        return "集合竞价", True, 0.06
    if 930 <= hm < 1000:
        mins = max(1, (now_cn.hour - 9) * 60 + (now_cn.minute - 30))
        # First 30 mins carry ~32% of daily volume in A-share
        return "早盘30分", True, round(0.06 + (mins / 30.0) * 0.26, 3)
    if 1000 <= hm <= 1130:
        mins = (now_cn.hour - 10) * 60 + now_cn.minute
        return "上午主攻", True, round(0.32 + (mins / 90.0) * 0.26, 3)
    if 1130 < hm < 1300:
        return "午间休盘", False, 0.58
    if 1300 <= hm < 1430:
        mins = (now_cn.hour - 13) * 60 + now_cn.minute
        return "午后实操", True, round(0.58 + (mins / 90.0) * 0.26, 3)
    if 1430 <= hm <= 1500:
        mins = (now_cn.hour - 14) * 60 + (now_cn.minute - 30)
        return "尾盘风控", True, round(0.84 + (mins / 30.0) * 0.16, 3)
    return "休市复盘", False, 1.0


def watch_item_from_candidate(
    cand: StockCandidate,
    *,
    report_id: str,
    source_session: str,
    source_date: str,
    is_benchmark: bool = False,
) -> WatchItem:
    vp = cand.volume_profile
    kl = cand.key_levels
    now_str = datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    base_amt = vp.today_amount_yi if vp.today_amount_yi > 0 else cand.amount_yi
    est_full = vp.est_full_day_amount_yi if vp.est_full_day_amount_yi > 0 else max(cand.est_amount_yi, base_amt)
    auc_min = vp.next_auction_min_yi if vp.next_auction_min_yi > 0 else round(max(est_full, 0.5) * 0.05, 2)
    auc_max = vp.next_auction_max_yi if vp.next_auction_max_yi > 0 else round(max(est_full, 0.5) * 0.12, 2)
    att_30 = vp.next_30m_attack_yi if vp.next_30m_attack_yi > 0 else round(max(est_full, 0.5) * 0.40, 2)
    dip_30 = vp.next_30m_dip_max_yi if vp.next_30m_dip_max_yi > 0 else round(max(est_full, 0.5) * 0.28, 2)
    aft_tgt = vp.afternoon_target_yi if vp.afternoon_target_yi > 0 else round(max(base_amt, 0.5) * 0.65, 2)

    return WatchItem(
        code=cand.code,
        name=cand.name,
        board=cand.board,
        board_label=cand.board_label,
        source_report_id=report_id,
        source_session=source_session,
        source_date=source_date,
        primary_theme_name=cand.primary_theme_name,
        leader_role=cand.leader_role,
        is_benchmark=is_benchmark or (cand.leader_role == "板块风向标"),
        buy_strategy=cand.buy_strategy,
        plan_price=cand.price,
        plan_vwap=kl.support_vwap or cand.tech.vwap or cand.price,
        plan_ma5=kl.support_ma5 or cand.tech.ma5 or round(cand.price * 0.96, 2),
        plan_ma10=kl.support_ma10 or cand.tech.ma10 or round(cand.price * 0.92, 2),
        plan_resistance=kl.resistance_high or round(cand.price * 1.05, 2),
        plan_stop_loss=kl.stop_loss_ref or round(cand.price * 0.94, 2),
        plan_amount_yi=round(est_full, 2),
        plan_auction_min_yi=auc_min,
        plan_auction_max_yi=auc_max,
        plan_30m_attack_yi=att_30,
        plan_30m_dip_max_yi=dip_30,
        plan_afternoon_target_yi=aft_tgt,
        plan_action_text=cand.action_plan,
        plan_volume_guide=vp.volume_guide,
        added_at=now_str,
    )


def watch_item_from_etf_candidate(
    cand: Any,
    *,
    report_id: str,
    trade_date: str,
    holding: bool = False,
    cost_price: float = 0.0,
) -> WatchItem:
    """Convert an EtfCandidate into an Intraday Live Monitor WatchItem anchored to its swing levels."""
    from ashare_hunter.models import infer_board_type

    now_str = datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    board = infer_board_type(cand.code)
    board_label = "20%科创ETF" if board == BoardType.STAR else "ETF波段"
    m = cand.metrics
    p = cand.plan
    base_amt = max(float(cand.amount_yi or 0.0), 1.0)
    strategy = (
        "趋势加速跟随"
        if p.signal_side == "右侧买点" and p.action_verb == "突破首仓"
        else "均线分歧低吸"
    )
    prem_note = f"IOPV折溢价 {m.premium_pct:+.2f}%" if m.iopv > 0 else ""
    flow_note = f"5日净流 {m.share_flow_5d_yi:+.1f}亿({m.share_flow_label})" if m.share_flow_label else ""
    notes = " · ".join(x for x in (p.priority_tier, m.weekly_trend, prem_note, flow_note) if x)

    return WatchItem(
        code=cand.code,
        name=cand.name,
        board=board,
        board_label=board_label,
        source_report_id=report_id or "etf_manual",
        source_session="etf",
        source_date=trade_date or datetime.now(CHINA_TZ).strftime("%Y-%m-%d"),
        primary_theme_name=f"{cand.sector_name} ({cand.category})",
        leader_role=f"ETF·{p.action_verb}",
        is_benchmark=False,
        buy_strategy=strategy,
        plan_price=round(cand.price, 3),
        plan_vwap=round(m.vwap or cand.price, 3),
        plan_ma5=round(m.ma5 or p.buy_zone_low or cand.price * 0.985, 3),
        plan_ma10=round(m.ma10 or m.ma20 or cand.price * 0.97, 3),
        plan_resistance=round(p.take_profit_1 or cand.price * 1.05, 3),
        plan_stop_loss=round(p.stop_loss_price or cand.price * 0.95, 3),
        plan_amount_yi=round(base_amt, 2),
        plan_auction_min_yi=round(base_amt * 0.03, 2),
        plan_auction_max_yi=round(base_amt * 0.12, 2),
        plan_30m_attack_yi=round(base_amt * 0.35, 2),
        plan_30m_dip_max_yi=round(base_amt * 0.25, 2),
        plan_afternoon_target_yi=round(base_amt * 0.65, 2),
        plan_action_text=f"{p.action_plan} | {p.sell_guidance}",
        plan_volume_guide=p.volume_guide,
        holding=holding,
        cost_price=round(cost_price, 3) if cost_price > 0 else 0.0,
        locked=True,  # Protect user-selected ETFs from being overwritten when importing stock reports
        notes=notes,
        added_at=now_str,
    )



def build_watch_items_from_report(
    report: ScanReport,
    *,
    max_picks: int = 8,
    max_benchmarks: int = 3,
    preserve_holdings: dict[str, WatchItem] | None = None,
    keep_manual: bool = True,
    keep_locked: bool = True,
    merge_mode: bool = False,
) -> list[WatchItem]:
    items: list[WatchItem] = []
    seen: set[str] = set()
    preserve = preserve_holdings or {}

    for cand in report.buyable_picks[:max_picks]:
        if cand.code in seen:
            continue
        seen.add(cand.code)
        w = watch_item_from_candidate(
            cand,
            report_id=report.report_id,
            source_session=report.session.value,
            source_date=report.trade_date,
            is_benchmark=False,
        )
        if cand.code in preserve:
            ex = preserve[cand.code]
            w.holding = ex.holding
            w.cost_price = ex.cost_price
            w.locked = ex.locked
            w.notes = ex.notes
            if ex.source_session == "manual":
                w.source_session = "manual"
        items.append(w)

    for bm in report.benchmarks[:max_benchmarks]:
        if bm.code in seen:
            continue
        seen.add(bm.code)
        w = watch_item_from_candidate(
            bm,
            report_id=report.report_id,
            source_session=report.session.value,
            source_date=report.trade_date,
            is_benchmark=True,
        )
        if bm.code in preserve:
            w.locked = preserve[bm.code].locked
        items.append(w)

    # Preserve manual custom stocks, locked stocks, active holdings (or ALL existing items when merge_mode=True)
    for code, existing in preserve.items():
        if code in seen:
            continue
        should_keep = (
            merge_mode
            or (keep_manual and existing.source_session == "manual")
            or (keep_locked and (existing.locked or existing.holding))
        )
        if should_keep:
            seen.add(code)
            items.append(existing)

    return items


def build_custom_watch_item(
    code: str,
    *,
    config: StrategyConfig,
    db: HunterDatabase | None = None,
    buy_strategy: str = "自动智能匹配",
    holding: bool = False,
    cost_price: float = 0.0,
    custom_stop_loss: float = 0.0,
    is_benchmark: bool = False,
    notes: str = "",
    use_mock: bool = False,
) -> WatchItem:
    """Create a fully-anchored WatchItem for any arbitrary 6-digit A-share stock using live quotes, daily K-lines & F10."""
    import re
    from ashare_hunter.engine.theme_radar import match_stock_themes
    from ashare_hunter.models import infer_board_type

    norm = re.sub(r"[^0-9]", "", code)[-6:]
    if len(norm) != 6:
        raise ValueError("请输入合法的 6 位 A 股代码（如 600570 / 300059 / 000062）")

    board = infer_board_type(norm)
    board_labels = {
        BoardType.MAIN: "主板 10%",
        BoardType.CHINEXT: "创业板 20%",
        BoardType.STAR: "科创板 20%",
        BoardType.BSE: "北交所 30%",
    }
    now_cn = datetime.now(CHINA_TZ)
    now_str = now_cn.strftime("%Y-%m-%d %H:%M:%S")
    today_str = now_cn.strftime("%Y-%m-%d")

    name = f"自选{norm}"
    price = 0.0
    prev_close = 0.0
    ma5 = 0.0
    ma10 = 0.0
    res_high = 0.0
    base_amt = 10.0
    theme_name = "个人自选"
    is_20cm = board in (BoardType.CHINEXT, BoardType.STAR)
    prev_pct = 0.0

    if use_mock:
        price = round(18.5 + (int(norm[-2:]) % 30) * 0.8, 2)
        prev_close = round(price * 0.985, 2)
        ma5 = round(price * 0.97, 2)
        ma10 = round(price * 0.94, 2)
        res_high = round(price * 1.05, 2)
        base_amt = 16.0
        name = f"自选标的{norm[-3:]}"
    else:
        prov = LiveMarketDataProvider(config, db=db)
        quotes = prov.fetch_batch_quotes([norm])
        q = quotes.get(norm)
        if q is None:
            raise ValueError(f"未查到股票代码 {norm} 的实时行情，请核对 6 位 A 股代码是否正确")
        name = q.name or name
        price = q.price if q.price > 0 else q.prev_close
        prev_close = q.prev_close if q.prev_close > 0 else price

        daily_bars = prov.fetch_daily_bars([norm], count=30).get(norm, [])
        closes = [b.close for b in daily_bars if b.close > 0]
        if len(closes) >= 5:
            ma5 = round(sum(closes[-5:]) / 5.0, 2)
        if len(closes) >= 10:
            ma10 = round(sum(closes[-10:]) / 10.0, 2)
        if daily_bars:
            res_high = round(max(b.high for b in daily_bars[-15:] if b.high > 0), 2)
            # Compute recent 5-day average daily amount (亿元) as reliable volume anchor
            recent_amts = [
                (b.volume_hands * 100.0 * ((b.open + b.close + b.high + b.low) / 4.0)) / 1e8
                for b in daily_bars[-6:-1] or daily_bars[-5:]
                if b.volume_hands > 0 and b.close > 0
            ]
            if recent_amts:
                base_amt = round(max(sum(recent_amts) / len(recent_amts), 1.0), 2)
            if len(daily_bars) >= 2 and daily_bars[-2].close > 0:
                prev_pct = ((daily_bars[-1].close - daily_bars[-2].close) / daily_bars[-2].close) * 100.0
        elif q.amount_yi > 0:
            base_amt = round(max(q.amount_yi, 1.0), 2)

        # Auto-match tech theme or industry from F10 cache/live
        try:
            concepts = prov.fetch_stock_concepts([norm]).get(norm)
            tm = match_stock_themes(q, concepts, config.themes)
            if tm.is_tech and tm.primary_theme_name:
                theme_name = tm.primary_theme_name
            elif concepts and concepts.boards:
                theme_name = concepts.boards[0][:10]
            elif q.industry:
                theme_name = q.industry[:10]
        except Exception:
            pass

    if price <= 0:
        price = 10.0
    if ma5 <= 0:
        ma5 = round(price * 0.965, 2)
    if ma10 <= 0:
        ma10 = round(price * 0.93, 2)
    if res_high <= 0:
        res_high = round(price * 1.06, 2)

    # Smart auto strategy selection if user chose 自动智能匹配
    chosen_strat = (buy_strategy or "").strip()
    if not chosen_strat or chosen_strat in ("自动智能匹配", "auto"):
        if prev_pct >= (19.0 if is_20cm else 9.5):
            chosen_strat = "次日换手接力"
        elif is_20cm and prev_pct >= 5.0:
            chosen_strat = "20cm弹性先锋"
        else:
            chosen_strat = "均线分歧低吸"

    stop_loss = (
        round(custom_stop_loss, 2)
        if custom_stop_loss > 0
        else round(max(min(ma5 * 0.985, price * 0.955), price * 0.92), 2)
    )
    auc_min = round(max(base_amt * 0.05, 0.10), 2)
    auc_max = round(max(base_amt * 0.12, auc_min * 2.0), 2)
    att_30 = round(max(base_amt * 0.38, 0.40), 2)
    dip_30 = round(max(base_amt * 0.26, 0.25), 2)
    aft_tgt = round(max(base_amt * 0.45, 0.50), 2)

    action_txt = (
        f"手动自选股（策略：{chosen_strat}），已自动锚定近5日均额 {base_amt:.1f} 亿、MA5 {ma5:.2f} 元与止损位 {stop_loss:.2f} 元；"
        f"盘中实时比对分时均价承接与量能进度给出即时买卖指令。"
    )
    vol_guide = (
        f"参考近5日均额 {base_amt:.1f} 亿：9:25 竞价理想 {auc_min:.2f}~{auc_max:.2f} 亿；"
        f"10:00 前放量进攻锚 ≥ {att_30:.2f} 亿，缩量低吸上限 ≤ {dip_30:.2f} 亿。"
    )

    return WatchItem(
        code=norm,
        name=name,
        board=board,
        board_label=board_labels.get(board, "主板 10%"),
        source_report_id="manual",
        source_session="manual",
        source_date=today_str,
        primary_theme_name=theme_name,
        leader_role="板块风向标" if is_benchmark else "★ 个人自选",
        is_benchmark=is_benchmark,
        buy_strategy=chosen_strat,
        plan_price=round(price, 2),
        plan_vwap=round(price, 2),
        plan_ma5=ma5,
        plan_ma10=ma10,
        plan_resistance=res_high,
        plan_stop_loss=stop_loss,
        plan_amount_yi=base_amt,
        plan_auction_min_yi=auc_min,
        plan_auction_max_yi=auc_max,
        plan_30m_attack_yi=att_30,
        plan_30m_dip_max_yi=dip_30,
        plan_afternoon_target_yi=aft_tgt,
        plan_action_text=action_txt,
        plan_volume_guide=vol_guide,
        holding=bool(holding),
        cost_price=round(cost_price, 2) if holding and cost_price > 0 else (round(price, 2) if holding else 0.0),
        notes=notes.strip(),
        added_at=now_str,
    )


def _compute_live_intraday(
    quote: StockQuote,
    minute_bars: list[MinuteBar],
) -> tuple[float, float, float, float, list[dict[str, float | str]]]:
    """Return (live_vwap, momentum_5m_pct, up_vol_ratio_pct, pullback_from_high_pct, sampled_points)."""
    vwap = 0.0
    up_vol = 0.0
    down_vol = 0.0
    points: list[dict[str, float | str]] = []

    def _safe_vwap(price: float, vol_hands: float, amount_yuan: float) -> float:
        if vol_hands > 0 and amount_yuan > 0:
            vh = amount_yuan / (vol_hands * 100.0)
            if price > 0 and vh < price * 0.25:
                vs = amount_yuan / vol_hands
                if 0.5 * price <= vs <= 2.0 * price:
                    return vs
            if price <= 0 or (0.5 * price <= vh <= 2.0 * price):
                return vh
        return price

    if minute_bars:
        step = max(1, len(minute_bars) // 48)
        for idx, b in enumerate(minute_bars):
            cur_vwap = _safe_vwap(b.price, b.cum_volume_hands, b.cum_amount)
            vwap = cur_vwap
            if idx > 0:
                dv = max(0.0, b.cum_volume_hands - minute_bars[idx - 1].cum_volume_hands)
                if dv > 0:
                    if b.price > minute_bars[idx - 1].price:
                        up_vol += dv
                    elif b.price < minute_bars[idx - 1].price:
                        down_vol += dv
                    elif b.price >= cur_vwap * 0.999:
                        up_vol += dv * 0.70
                        down_vol += dv * 0.30
                    else:
                        up_vol += dv * 0.30
                        down_vol += dv * 0.70
            if idx % step == 0 or idx == len(minute_bars) - 1:
                points.append(
                    {
                        "t": f"{b.time[:2]}:{b.time[2:4]}" if len(b.time) == 4 else b.time,
                        "p": round(b.price, 2),
                        "v": round(cur_vwap, 2),
                    }
                )

    if vwap <= 0:
        vwap = _safe_vwap(quote.price, quote.volume_hands, quote.amount_yi * 1e8)

    mom_5m = 0.0
    if len(minute_bars) >= 6 and minute_bars[-6].price > 0:
        mom_5m = round(((minute_bars[-1].price - minute_bars[-6].price) / minute_bars[-6].price) * 100.0, 2)

    up_ratio = (
        round((up_vol / (up_vol + down_vol)) * 100.0, 1)
        if (up_vol + down_vol) > 0
        else (60.0 if quote.pct_chg > 0.5 else (40.0 if quote.pct_chg < -0.5 else 50.0))
    )
    pb_high = round(max(0.0, ((quote.high - quote.price) / quote.high) * 100.0), 2) if quote.high > 0 else 0.0
    return round(vwap, 2), mom_5m, up_ratio, pb_high, points


def _evaluate_volume_progress(
    watch: WatchItem,
    quote: StockQuote,
    phase: str,
    elapsed_frac: float,
) -> tuple[float, str, ConditionCheck]:
    """Compare live amount against the strategy's frozen volume anchors for the current phase."""
    amt = round(quote.amount_yi, 2)
    is_dip_strat = watch.buy_strategy in ("均线分歧低吸", "趋势中军低吸", "竞价分歧低吸")

    if phase == "集合竞价":
        lo = max(watch.plan_auction_min_yi, 0.05)
        hi = max(watch.plan_auction_max_yi, lo * 2.0)
        if amt <= 0.005:
            return 0.0, "竞价撮合中", ConditionCheck(label="量能进度", status="wait", detail=f"09:15–09:24 虚拟撮合中，09:25 竞价成交额目标 {lo:.2f}~{hi:.2f}亿")
        pct = round((amt / lo) * 100.0, 1)
        if lo <= amt <= hi:
            return pct, "竞价达标", ConditionCheck(label="量能进度", status="pass", detail=f"竞价 {amt:.2f}亿，落在理想区间 {lo:.2f}~{hi:.2f}亿")
        if amt > hi * 1.4:
            return pct, "竞价爆量", ConditionCheck(label="量能进度", status="warn", detail=f"竞价 {amt:.2f}亿 超过过热警戒线 {hi:.2f}亿，防高开兑现")
        if amt < lo * 0.65:
            return pct, "竞价缩量", ConditionCheck(label="量能进度", status="warn" if not is_dip_strat else "pass", detail=f"竞价 {amt:.2f}亿 偏缩量（目标 {lo:.2f}亿）")
        return pct, "竞价偏温和", ConditionCheck(label="量能进度", status="wait", detail=f"竞价 {amt:.2f}亿（参考 {lo:.2f}~{hi:.2f}亿）")

    if phase == "早盘30分":
        if is_dip_strat:
            cap = max(watch.plan_30m_dip_max_yi, 0.2)
            pct = round((amt / cap) * 100.0, 1)
            if amt <= cap:
                return pct, "缩量合格", ConditionCheck(label="量能进度", status="pass", detail=f"早盘成交 {amt:.2f}亿 ≤ 缩量低吸上限 {cap:.2f}亿")
            return pct, "早盘放量", ConditionCheck(label="量能进度", status="warn", detail=f"早盘成交 {amt:.2f}亿 超过缩量上限 {cap:.2f}亿，留意是否承接放量或砸盘")
        target = max(watch.plan_30m_attack_yi * min(1.0, max(elapsed_frac / 0.32, 0.35)), 0.15)
        pct = round((amt / target) * 100.0, 1)
        if 80.0 <= pct <= 220.0:
            return pct, "早盘放量达标", ConditionCheck(label="量能进度", status="pass", detail=f"早盘成交 {amt:.2f}亿（达成节奏 {pct:.0f}%，目标 {watch.plan_30m_attack_yi:.2f}亿）")
        if pct > 220.0:
            return pct, "早盘爆量", ConditionCheck(label="量能进度", status="warn", detail=f"早盘成交 {amt:.2f}亿 放量过猛（{pct:.0f}%），谨防剧烈分歧")
        return pct, "早盘量能偏弱", ConditionCheck(label="量能进度", status="wait", detail=f"早盘成交 {amt:.2f}亿（节奏 {pct:.0f}%，偏慢）")

    # Intraday / afternoon / close progress against full-day baseline
    expected = max(watch.plan_amount_yi * max(elapsed_frac, 0.25), 0.3)
    pct = round((amt / expected) * 100.0, 1)
    if is_dip_strat:
        if 45.0 <= pct <= 115.0:
            return pct, "缩量/平量健康", ConditionCheck(label="量能进度", status="pass", detail=f"当前成交 {amt:.2f}亿（计划节奏 {pct:.0f}%），符合低吸温和量能")
        if pct > 180.0 and quote.pct_chg < 0:
            return pct, "放量下砸", ConditionCheck(label="量能进度", status="fail", detail=f"当前成交 {amt:.2f}亿（{pct:.0f}%）放量下跌，回避接飞刀")
        return pct, "温和放量", ConditionCheck(label="量能进度", status="pass" if quote.pct_chg >= 0 else "warn", detail=f"当前成交 {amt:.2f}亿（计划节奏 {pct:.0f}%）")

    if 85.0 <= pct <= 210.0:
        return pct, "量能健康达标", ConditionCheck(label="量能进度", status="pass", detail=f"当前成交 {amt:.2f}亿（达成基准 {pct:.0f}%），量价配合健康")
    if pct > 210.0:
        return pct, "爆量分歧", ConditionCheck(label="量能进度", status="warn", detail=f"当前成交 {amt:.2f}亿（{pct:.0f}%）大幅爆量，防冲高回落")
    return pct, "缩量观望", ConditionCheck(label="量能进度", status="wait", detail=f"当前成交 {amt:.2f}亿（基准节奏 {pct:.0f}%），需补量确认")


def _evaluate_benchmark(
    watch: WatchItem,
    quote: StockQuote,
    minute_bars: list[MinuteBar],
    now_str: str,
) -> LiveSignalItem:
    vwap, mom_5m, up_ratio, pb_high, points = _compute_live_intraday(quote, minute_bars)
    open_pct = round(((quote.open_price - quote.prev_close) / quote.prev_close) * 100.0, 2) if quote.prev_close > 0 else 0.0
    vwap_diff = round(((quote.price - vwap) / vwap) * 100.0, 2) if vwap > 0 else 0.0
    seal_yi = quote.bid1_seal_yi

    if quote.is_limit_up and seal_yi >= 0.35:
        sig_code, sig_label, action_verb, urgency = "BENCHMARK_OK", "风向标封单稳固", "主线稳固", "normal"
        guidance = f"买一封单 {seal_yi:.2f} 亿坚挺封死，{watch.primary_theme_name} 主线情绪稳固，同主线可买标的胜率提升。"
        checks = [ConditionCheck(label="封板状态", status="pass", detail=f"封死涨停，买一封单 {seal_yi:.2f} 亿")]
    elif quote.is_limit_up:
        sig_code, sig_label, action_verb, urgency = "BENCHMARK_OK", "风向标封板偏薄", "留意封单", "medium"
        guidance = f"虽封涨停但封单偏薄（{seal_yi:.2f} 亿），密切留意是否随时开板分歧。"
        checks = [ConditionCheck(label="封板状态", status="warn", detail=f"封单仅 {seal_yi:.2f} 亿，注意分歧")]
    elif quote.pct_chg >= 4.0 and vwap_diff >= -0.5:
        sig_code, sig_label, action_verb, urgency = "BENCHMARK_WARN", "风向标开板换手", "控仓防分歧", "warn"
        guidance = f"风向标开板分歧（现涨 {quote.pct_chg:+.2f}%），同主线标的切忌盲目追高，观察能否回封稳住板块。"
        checks = [ConditionCheck(label="封板状态", status="warn", detail=f"已开板换手，现涨 {quote.pct_chg:+.2f}%")]
    else:
        sig_code, sig_label, action_verb, urgency = "BENCHMARK_WARN", "风向标走弱预警", "防范退潮", "danger"
        guidance = f"风向标大幅回落/核按钮（现 {quote.pct_chg:+.2f}%），{watch.primary_theme_name} 板块有退潮风险，立刻收紧同主线买入仓位！"
        checks = [ConditionCheck(label="封板状态", status="fail", detail=f"走弱至 {quote.pct_chg:+.2f}%，板块承压")]

    return LiveSignalItem(
        watch=watch,
        price=quote.price,
        prev_close=quote.prev_close,
        open_price=quote.open_price,
        high=quote.high,
        low=quote.low,
        pct_chg=quote.pct_chg,
        open_pct=open_pct,
        amount_yi=round(quote.amount_yi, 2),
        turnover_pct=quote.turnover_pct,
        volume_ratio=quote.volume_ratio,
        bid1_seal_yi=seal_yi,
        is_limit_up=quote.is_limit_up,
        is_limit_down=quote.limit_down_price > 0 and quote.price <= quote.limit_down_price + 0.015,
        live_vwap=vwap,
        vwap_diff_pct=vwap_diff,
        pullback_from_high_pct=pb_high,
        momentum_5m_pct=mom_5m,
        up_vol_ratio_pct=up_ratio,
        volume_progress_pct=100.0,
        volume_status_label=f"封单{seal_yi:.2f}亿" if quote.is_limit_up else "开板换手",
        signal_code=sig_code,
        signal_label=sig_label,
        action_verb=action_verb,
        urgency=urgency,
        guidance=guidance,
        checks=checks,
        intraday_points=points,
        updated_at=now_str,
    )


def _evaluate_watch_stock(
    watch: WatchItem,
    quote: StockQuote,
    minute_bars: list[MinuteBar],
    *,
    phase: str,
    elapsed_frac: float,
    theme_bm_warn: bool,
    now_str: str,
    market_breadth_warn: bool = False,
    is_early_trap_window: bool = False,
) -> LiveSignalItem:
    vwap, mom_5m, up_ratio, pb_high, points = _compute_live_intraday(quote, minute_bars)
    eff_open = quote.open_price if quote.open_price > 0 else quote.price
    open_pct = round(((eff_open - quote.prev_close) / quote.prev_close) * 100.0, 2) if quote.prev_close > 0 else 0.0
    vwap_diff = round(((quote.price - vwap) / vwap) * 100.0, 2) if vwap > 0 else 0.0
    is_20cm = watch.board in (BoardType.CHINEXT, BoardType.STAR)
    is_limit_down = quote.limit_down_price > 0 and quote.price <= quote.limit_down_price + 0.015
    limit_up_p = (
        quote.limit_up_price
        if quote.limit_up_price > 0
        else (round(quote.prev_close * (1.20 if is_20cm else 1.10), 2) if quote.prev_close > 0 else 0.0)
    )
    touched_limit_up = limit_up_p > 0 and quote.high >= limit_up_p * 0.996 and not quote.is_limit_up
    is_tail_session = phase == "尾盘风控"

    vol_pct, vol_label, vol_check = _evaluate_volume_progress(watch, quote, phase, elapsed_frac)

    # Core structural condition checks
    vwap_check = (
        ConditionCheck(label="分时均线", status="pass", detail=f"站稳均价 {vwap:.2f} 上方（{vwap_diff:+.2f}%）")
        if vwap_diff >= -0.35
        else (
            ConditionCheck(label="分时均线", status="warn", detail=f"略低于均价 {vwap:.2f}（{vwap_diff:+.2f}%）")
            if vwap_diff >= -1.5
            else ConditionCheck(label="分时均线", status="fail", detail=f"明显跌破均价 {vwap:.2f}（{vwap_diff:+.2f}%）")
        )
    )
    bm_check = (
        ConditionCheck(label="风向标状态", status="warn", detail=f"{watch.primary_theme_name}风向标开板/走弱，需控仓防分歧")
        if theme_bm_warn
        else (
            ConditionCheck(label="风向标/大盘", status="warn", detail="双创指数盘中显著走弱，谨防 T+1 午后回落")
            if market_breadth_warn
            else ConditionCheck(label="风向标状态", status="pass", detail="主线情绪正常，无风向标核按钮警报")
        )
    )

    pnl_pct: float | None = None
    if watch.holding and watch.cost_price > 0:
        pnl_pct = round(((quote.price - watch.cost_price) / watch.cost_price) * 100.0, 2)

    stop_ref = watch.plan_stop_loss if watch.plan_stop_loss > 0 else round(quote.prev_close * 0.94, 2)
    ma5_ref = watch.plan_ma5 if watch.plan_ma5 > 0 else round(quote.prev_close * 0.97, 2)
    res_ref = watch.plan_resistance if watch.plan_resistance > 0 else round(quote.prev_close * 1.06, 2)

    sig_code = "WAIT"
    sig_label = "等待确认"
    action_verb = "观望等待"
    urgency = "normal"
    guidance = ""
    sell_hint = ""
    suggested_range = f"{min(vwap, quote.price):.2f}~{max(vwap, quote.price):.2f}"
    price_check = ConditionCheck(label="价位条件", status="wait", detail=f"现价 {quote.price:.2f}（{quote.pct_chg:+.2f}%）观察中")

    # ==================================================================
    # BRANCH A: User is HOLDING this stock -> Complete 8-Scenario Sell / Take-Profit Engine
    # ==================================================================
    if watch.holding:
        pnl_txt = f"当前浮盈 {pnl_pct:+.2f}%" if pnl_pct is not None else f"今日 {quote.pct_chg:+.2f}%"
        eff_pnl = pnl_pct if pnl_pct is not None else quote.pct_chg
        stop_pnl_cap = -7.5 if is_20cm else -6.0

        # Sell #1: Hard stop-loss / limit-down / deep drawdown -> SELL_NOW
        if quote.price <= stop_ref or (pnl_pct is not None and pnl_pct <= stop_pnl_cap) or is_limit_down:
            sig_code, sig_label, action_verb, urgency = "SELL_NOW", "触及止损 · 立即清仓", "立即清仓", "danger"
            price_check = ConditionCheck(label="止损红线", status="fail", detail=f"击穿止损位 {stop_ref:.2f}（{pnl_txt}）")
            guidance = (
                f"【立即止损清仓】现价 {quote.price:.2f} 已跌破计划止损线 {stop_ref:.2f}（{pnl_txt}），"
                f"严禁幻想扛单或补仓，按纪律果断清仓保住本金！"
            )

        # Sell #2: Heavy-volume breakdown / post-broken-board plunge -> SELL_NOW
        elif (
            not quote.is_limit_up
            and vwap_diff <= -1.6
            and (pb_high >= 4.5 or (touched_limit_up and pb_high >= 3.0))
            and (vol_pct >= 125.0 or up_ratio <= 46.0)
        ):
            sig_code, sig_label, action_verb, urgency = "SELL_NOW", "放量破位 · 立即清仓", "立即清仓", "danger"
            price_check = ConditionCheck(label="破位风控", status="fail", detail=f"高点回撤 {pb_high:.1f}% 且破均价 {vwap:.2f}（{vwap_diff:+.1f}%）")
            guidance = (
                f"【放量破位清仓】自高点 {quote.high:.2f} 剧烈回撤 {pb_high:.1f}% 并有效跌破分时均价 {vwap:.2f}（{pnl_txt}），"
                f"主力派发信号明确，立即清仓止盈/止损，严防尾盘踩踏！"
            )

        # Sell #3: Deep weak low-open failing to reclaim VWAP after morning confirmation -> SELL_NOW
        elif (
            not quote.is_limit_up
            and open_pct <= (-4.0 if is_20cm else -3.0)
            and vwap_diff <= -0.8
            and phase in ("上午主攻", "午后实操", "尾盘风控")
            and quote.pct_chg <= -2.0
        ):
            sig_code, sig_label, action_verb, urgency = "SELL_NOW", "低开反抽无力 · 清仓", "立即清仓", "danger"
            price_check = ConditionCheck(label="低开风控", status="fail", detail=f"低开 {open_pct:+.1f}% 且持续压制在均价 {vwap:.2f} 下方")
            guidance = (
                f"【低开破位清仓】今日大幅低开 {open_pct:+.1f}% 且至今无力站回分时均价 {vwap:.2f}（现 {quote.pct_chg:+.2f}%，{pnl_txt}），"
                f"资金离场意愿坚决，反抽均价附近果断清仓离场！"
            )

        # Sell #4: Tail-session (14:30+) breakdown below both MA5 and VWAP -> SELL_NOW
        elif not quote.is_limit_up and is_tail_session and quote.price < ma5_ref * 0.992 and vwap_diff <= -0.8:
            sig_code, sig_label, action_verb, urgency = "SELL_NOW", "尾盘破位 · 清仓避核", "立即清仓", "danger"
            price_check = ConditionCheck(label="尾盘风控", status="fail", detail=f"14:30后同时失守均价 {vwap:.2f} 与 MA5({ma5_ref:.2f})")
            guidance = (
                f"【尾盘破位清仓】尾盘同时失守分时均价 {vwap:.2f} 与 5日线 {ma5_ref:.2f}（{pnl_txt}），"
                f"次日极易低开核按钮，尾盘果断清仓回避隔夜风险！"
            )

        # Hold / Thin-seal alert when currently sealed at Limit-Up
        elif quote.is_limit_up:
            if quote.bid1_seal_yi > 0 and quote.bid1_seal_yi < 0.25 and vol_pct >= 150.0:
                sig_code, sig_label, action_verb, urgency = "TAKE_PROFIT", "封单变薄 · 警惕炸板", "准备减半", "warn"
                price_check = ConditionCheck(label="封板风控", status="warn", detail=f"封单仅 {quote.bid1_seal_yi:.2f}亿 且量能放大({vol_pct:.0f}%)")
                guidance = (
                    f"【涨停封单变薄预警】虽在涨停板（{pnl_txt}），但买一封单已减至 {quote.bid1_seal_yi:.2f} 亿，"
                    f"请盯紧盘口随时做好炸板先兑现一半利润的准备！"
                )
            else:
                sig_code, sig_label, action_verb, urgency = "HOLD", "涨停持仓 · 继续格局", "继续格局", "normal"
                price_check = ConditionCheck(label="持仓状态", status="pass", detail=f"涨停封死（封单 {quote.bid1_seal_yi:.2f}亿，{pnl_txt}）")
                guidance = (
                    f"【持仓享受溢价】已封死涨停（买一封单 {quote.bid1_seal_yi:.2f} 亿，{pnl_txt}），继续格局锁仓；"
                    f"仅在反复放巨量炸板回封无力时减半锁利。"
                )

        # Sell #5: Broken limit-up (盘中触板后炸板开板) -> TAKE_PROFIT
        elif touched_limit_up:
            sig_code, sig_label, action_verb, urgency = "TAKE_PROFIT", "炸板分歧 · 先卖一半", "先卖一半", "warn"
            price_check = ConditionCheck(label="炸板卖出", status="warn", detail=f"触及涨停 {limit_up_p:.2f} 后炸板，回撤 {pb_high:.1f}%")
            guidance = (
                f"【炸板减半锁利】盘中冲板未封住（高点回撤 {pb_high:.1f}%，{pnl_txt}），立刻先卖出一半锁定利润；"
                f"余仓若 15 分钟内无法放量回封或跌破分时均价 {vwap:.2f} 则全部清仓！"
            )

        # Sell #6: Active spike-into-profit / target-hit high-sell (主动卖在一致高潮!) -> TAKE_PROFIT
        elif (
            eff_pnl >= (11.0 if is_20cm else 6.5)
            or quote.pct_chg >= (12.0 if is_20cm else 7.2)
            or (quote.price >= res_ref * 1.005 and eff_pnl >= 4.0)
        ) and (
            vwap_diff >= 3.2
            or pb_high >= 2.2
            or quote.price >= res_ref * 1.005
            or vol_pct >= 185.0
            or theme_bm_warn
        ):
            sig_code, sig_label, action_verb, urgency = "TAKE_PROFIT", "冲高止盈 · 先卖一半", "先卖一半", "warn"
            price_check = ConditionCheck(label="主动止盈", status="warn", detail=f"{pnl_txt}，偏离均价 {vwap_diff:+.1f}% / 回撤 {pb_high:.1f}%")
            guidance = (
                f"【主动高抛止盈】{pnl_txt}（现价 {quote.price:.2f}，高点 {quote.high:.2f}，偏均价 {vwap_diff:+.1f}%），"
                f"已进入一致冲高/阻力兑现区，建议主动先卖一半落袋为安，余仓以分时均价 {vwap:.2f} 做移动止盈！"
            )

        # Sell #7a: Profit pullback -> TAKE_PROFIT
        elif eff_pnl >= 2.0 and pb_high >= 2.8 and (vwap_diff < 0.0 or up_ratio < 48.0):
            sig_code, sig_label, action_verb, urgency = "TAKE_PROFIT", "冲高回落 · 分批止盈", "先卖一半", "warn"
            price_check = ConditionCheck(label="止盈触发", status="warn", detail=f"高点回撤 {pb_high:.1f}%，攻量 {up_ratio:.0f}%（{pnl_txt}）")
            guidance = (
                f"【冲高回落止盈】{pnl_txt}，自高点 {quote.high:.2f} 回撤 {pb_high:.1f}% 且承接转弱，"
                f"建议先卖一半保住利润，余仓跌破均价 {vwap:.2f} 全部止盈。"
            )

        # Sell #7b: Blow-off volume stall (天量/爆量滞涨) -> TAKE_PROFIT
        elif vol_pct >= 195.0 and pb_high >= 2.2 and (up_ratio < 52.0 or vwap_diff < 0.5):
            sig_code, sig_label, action_verb, urgency = "TAKE_PROFIT", "爆量滞涨 · 逢高减仓", "逢高减仓", "warn"
            price_check = ConditionCheck(label="量价背离", status="warn", detail=f"量能达基准 {vol_pct:.0f}% 但滞涨回撤 {pb_high:.1f}%")
            guidance = (
                f"【爆量滞涨减仓】成交放巨量（计划进度 {vol_pct:.0f}%）却滞涨回撤 {pb_high:.1f}%（{pnl_txt}），"
                f"警惕主力高位派发，建议逢反抽先减仓一半，跌破 {vwap:.2f} 清仓！"
            )

        # Sell #7c: Theme benchmark warning (板块风向标退潮连带减仓) -> TAKE_PROFIT
        elif theme_bm_warn:
            sig_code, sig_label, action_verb, urgency = "TAKE_PROFIT", "风向标走弱 · 锁利减半", "先卖一半", "warn"
            price_check = ConditionCheck(label="板块风控", status="warn", detail=f"{watch.primary_theme_name}风向标走弱，防后排补跌")
            guidance = (
                f"【板块退潮防守】{watch.primary_theme_name}情绪风向标已炸板/走弱（{pnl_txt}），"
                f"避免主线分歧被带崩，建议先减半锁定主动权，余仓严守均价 {vwap:.2f}！"
            )

        # Sell #7d: Tail-session unsealed profit fade -> TAKE_PROFIT
        elif is_tail_session and eff_pnl >= 3.0 and pb_high >= 1.8:
            sig_code, sig_label, action_verb, urgency = "TAKE_PROFIT", "尾盘不封板 · 兑现一半", "先卖一半", "warn"
            price_check = ConditionCheck(label="尾盘止盈", status="warn", detail=f"14:30后未封板且回撤 {pb_high:.1f}%（{pnl_txt}）")
            guidance = (
                f"【尾盘兑现止盈】14:30 尾盘未能封板且自高点回撤 {pb_high:.1f}%（{pnl_txt}），"
                f"防尾盘获利盘抢跑，先卖一半落袋，余仓留底看次日溢价！"
            )

        # Healthy hold above VWAP & MA5
        elif vwap_diff >= -0.45 and quote.price >= ma5_ref * 0.992:
            sig_code, sig_label, action_verb, urgency = "HOLD", "持仓健康 · 沿均线格局", "继续格局", "normal"
            price_check = ConditionCheck(label="持仓状态", status="pass", detail=f"站稳分时均价 {vwap:.2f} 与 MA5({ma5_ref:.2f})（{pnl_txt}）")
            guidance = (
                f"【继续持有格局】{pnl_txt}，现价稳居分时均价 {vwap:.2f} 与 MA5({ma5_ref:.2f}) 上方，"
                f"移动止盈锚 {vwap:.2f}、硬止损防守 {stop_ref:.2f}。"
            )

        # Sell #8: Below VWAP / MA5 defensive trim -> TAKE_PROFIT
        else:
            sig_code, sig_label, action_verb, urgency = "TAKE_PROFIT", "跌破均线 · 减仓防守", "减仓防守", "warn"
            price_check = ConditionCheck(label="均线防守", status="warn", detail=f"跌破分时均价 {vwap:.2f}（{vwap_diff:+.2f}%，{pnl_txt}）")
            guidance = (
                f"【均线破位减仓】{pnl_txt}，现价已跌破分时均价 {vwap:.2f}，若 10 分钟内反抽均价无力翻上立刻减半防守，"
                f"有效跌破 {stop_ref:.2f} 无条件清仓！"
            )

    # ==================================================================
    # BRANCH B: Looking for BUY ENTRY + Proactive Sell Hint if user holds it
    # ==================================================================
    elif quote.is_limit_up:
        sig_code, sig_label, action_verb, urgency = "HOLD", "已封涨停 · 勿硬排", "勿硬排板", "normal"
        price_check = ConditionCheck(label="价位条件", status="warn", detail=f"已涨停封死（买一封单 {quote.bid1_seal_yi:.2f}亿）")
        guidance = f"现已封死涨停（买一封单 {quote.bid1_seal_yi:.2f} 亿），普通通道排板难成交；作为同主线强弱锚，若开板回踩均价 {vwap:.2f} 承接强再观察回封。"

    elif quote.price <= stop_ref or is_limit_down or quote.pct_chg <= (-7.0 if is_20cm else -5.0):
        sig_code, sig_label, action_verb, urgency = "ABORT", "破位/核按钮 · 放弃", "坚决放弃", "danger"
        price_check = ConditionCheck(label="价位条件", status="fail", detail=f"跌破计划止损位 {stop_ref:.2f}（现 {quote.pct_chg:+.2f}%）")
        guidance = f"【放弃介入】现价 {quote.price:.2f}（{quote.pct_chg:+.2f}%）已跌破防守位 {stop_ref:.2f}，明显不及预期，坚决回避接飞刀！"
        sell_hint = f"若已持有该股：已击穿止损位 {stop_ref:.2f}（现 {quote.pct_chg:+.2f}%），触发立即清仓红线，切忌扛单！"

    elif (not is_20cm and (open_pct >= 7.5 or quote.pct_chg >= 8.9)) or (is_20cm and (open_pct >= 13.0 or quote.pct_chg >= 17.0)) or vwap_diff >= 4.2:
        sig_code, sig_label, action_verb, urgency = "AVOID_CHASE", "高开/急拉 · 严禁追高", "严禁追高", "warn"
        suggested_range = f"{vwap:.2f}~{round(vwap * 1.015, 2):.2f}"
        if vwap_diff >= 4.2:
            price_check = ConditionCheck(label="价位条件", status="warn", detail=f"偏离均价 {vwap_diff:+.2f}%（涨幅 {quote.pct_chg:+.2f}%）过远")
            guidance = f"【切忌直线追高】当前偏离分时均价线 {vwap:.2f} 已达 {vwap_diff:+.2f}%，短线拉升过急；耐心等回踩 {suggested_range} 缩量承接再看。"
        else:
            price_check = ConditionCheck(label="价位条件", status="warn", detail=f"开盘 {open_pct:+.2f}% / 现涨 {quote.pct_chg:+.2f}% 过高")
            guidance = f"【切忌直线追高】当前高开/涨幅已达 {quote.pct_chg:+.2f}%（开盘 {open_pct:+.2f}%），直接追高盈亏比极差；耐心等回踩分时均价 {suggested_range} 缩量承接再看。"
        sell_hint = f"若已持有该股：当前急拉冲高（现涨 {quote.pct_chg:+.2f}% / 偏均价 {vwap_diff:+.1f}%），正是主动高抛先卖一半落袋的良机！"

    else:
        strat = watch.buy_strategy
        # --- Strategy 1: 次日换手接力 / 竞价换手接力 ---
        if strat in ("次日换手接力", "竞价换手接力"):
            if phase == "集合竞价":
                if 1.2 <= open_pct <= 5.8 and vol_check.status == "pass":
                    sig_code, sig_label, action_verb, urgency = "READY", "竞价达标 · 准备接力", "准备介入", "medium"
                    price_check = ConditionCheck(label="竞价开幅", status="pass", detail=f"竞价高开 {open_pct:+.2f}%（理想 +1.5%~+5.5%）")
                    guidance = f"【竞价达标】高开 {open_pct:+.2f}% 且竞价量能 {quote.amount_yi:.2f} 亿落在理想区间；开盘后盯住分时均价 {vwap:.2f} 承接，不破均线或放量翻红可博弈接力。"
                elif open_pct < -2.0:
                    sig_code, sig_label, action_verb, urgency = "ABORT", "竞价低开 · 不及预期", "坚决放弃", "danger"
                    price_check = ConditionCheck(label="竞价开幅", status="fail", detail=f"低开 {open_pct:+.2f}%，接力承接偏弱")
                    guidance = f"【放弃接力】昨日涨停但今日竞价低开 {open_pct:+.2f}%，属不及预期；除非开盘 10 分钟内放量强力翻红，否则直接放弃。"
                else:
                    price_check = ConditionCheck(label="竞价开幅", status="wait", detail=f"竞价 {open_pct:+.2f}%，等待 9:25 最终定型")
                    guidance = f"竞价变动中（{open_pct:+.2f}%），9:25 确认开幅在 +1.5%~+5.5% 且成交达 {watch.plan_auction_min_yi:.2f} 亿以上再准备操作。"
            else:
                if quote.pct_chg >= 1.5 and vwap_diff >= -0.4 and vol_check.status == "pass" and not theme_bm_warn:
                    sig_code, sig_label, action_verb, urgency = "BUY_NOW", "触发买点 · 换手接力", "买入首仓", "high"
                    price_check = ConditionCheck(label="价位条件", status="pass", detail=f"红盘走强 {quote.pct_chg:+.2f}%，站稳均价 {vwap:.2f}")
                    suggested_range = f"{vwap:.2f}~{round(min(quote.price * 1.008, vwap * 1.022), 2):.2f}"
                    guidance = f"【触发换手接力买点】放量站稳均价 {vwap:.2f} 且板块风向标稳定，可在 {suggested_range} 附近分批半路/承接介入，防守止损 {stop_ref:.2f}。"
                elif quote.pct_chg < -1.5 and vwap_diff < -1.0:
                    sig_code, sig_label, action_verb, urgency = "ABORT", "接力走弱 · 放弃", "坚决放弃", "danger"
                    price_check = ConditionCheck(label="价位条件", status="fail", detail=f"翻绿走弱 {quote.pct_chg:+.2f}% 且破均线")
                    guidance = f"【放弃接力】高开低走或翻绿跌破分时均价 {vwap:.2f}，接力资金兑现明显，放弃操作。"
                else:
                    price_check = ConditionCheck(label="价位条件", status="wait", detail=f"现涨 {quote.pct_chg:+.2f}%，等待站稳均线与量能配合")
                    guidance = f"换手分歧中，耐心等股价重新放量站稳均价 {vwap:.2f} 上方（且量能达标）再动手，不提前左侧猜底。"

        # --- Strategy 2: 次日弱转强观察 / 竞价弱转强 ---
        elif strat in ("次日弱转强观察", "竞价弱转强"):
            if open_pct <= -2.5 and quote.pct_chg < -0.5:
                sig_code, sig_label, action_verb, urgency = "ABORT", "低开核按钮 · 放弃", "坚决放弃", "danger"
                price_check = ConditionCheck(label="弱转强确认", status="fail", detail=f"低开 {open_pct:+.2f}% 且未反抽翻红")
                guidance = "【弱转强失败】今日低开低走核按钮，说明昨日分歧资金全面离场，坚决拉黑不抄底！"
            elif (open_pct >= 0.3 or quote.price >= watch.plan_vwap) and quote.pct_chg >= 1.2 and vwap_diff >= -0.3 and vol_check.status == "pass":
                sig_code, sig_label, action_verb, urgency = "BUY_NOW", "触发买点 · 弱转强确认", "买入首仓", "high"
                price_check = ConditionCheck(label="弱转强确认", status="pass", detail=f"超预期走强 {quote.pct_chg:+.2f}%，突破昨日均价 {watch.plan_vwap:.2f}")
                suggested_range = f"{vwap:.2f}~{round(quote.price * 1.008, 2):.2f}"
                guidance = f"【弱转强触发】今日超预期承接并站稳昨日均价 {watch.plan_vwap:.2f} / 今日均价 {vwap:.2f}，量能达标，可在 {suggested_range} 试错介入，破 {stop_ref:.2f} 止损。"
            elif open_pct >= 0.3 and phase == "集合竞价":
                sig_code, sig_label, action_verb, urgency = "READY", "竞价超预期 · 准备弱转强", "准备介入", "medium"
                price_check = ConditionCheck(label="竞价状态", status="pass", detail=f"竞价红盘高开 {open_pct:+.2f}%（超预期）")
                guidance = f"【竞价超预期】昨日炸板分歧但今日竞价红盘高开 {open_pct:+.2f}%；开盘后 5–15 分钟若放量站上昨日均价 {watch.plan_vwap:.2f} 即触发弱转强买点。"
            else:
                price_check = ConditionCheck(label="弱转强确认", status="wait", detail=f"现价 {quote.price:.2f}（昨日均价 {watch.plan_vwap:.2f}）")
                guidance = f"弱转强尚未确认：需放量突破昨日均价 {watch.plan_vwap:.2f} 并稳在实时均价 {vwap:.2f} 上方，否则观望。"

        # --- Strategy 3: 均线分歧低吸 / 趋势中军低吸 / 竞价分歧低吸 ---
        elif strat in ("均线分歧低吸", "趋势中军低吸", "竞价分歧低吸"):
            near_ma5 = abs(quote.price - ma5_ref) / max(ma5_ref, 0.01) <= 0.022
            near_vwap = abs(vwap_diff) <= 1.2
            if (near_ma5 or near_vwap) and quote.price > stop_ref and -2.8 <= quote.pct_chg <= 2.8 and vol_check.status != "fail":
                if up_ratio >= 46.0 or quote.pct_chg >= -0.8:
                    sig_code, sig_label, action_verb, urgency = "BUY_NOW", "触发买点 · 支撑低吸", "分批低吸", "high"
                    price_check = ConditionCheck(label="支撑位置", status="pass", detail=f"回踩均线支撑区（MA5={ma5_ref:.2f} / 均价={vwap:.2f}）")
                    suggested_range = f"{min(ma5_ref, vwap):.2f}~{quote.price:.2f}"
                    guidance = f"【触发均线低吸】现价 {quote.price:.2f} 位于 MA5({ma5_ref:.2f}) / 分时均价({vwap:.2f}) 支撑区且量能温和，适合分批低吸潜伏，止损防守 {stop_ref:.2f}。"
                else:
                    sig_code, sig_label, action_verb, urgency = "READY", "逼近支撑 · 等企稳", "准备低吸", "medium"
                    price_check = ConditionCheck(label="支撑位置", status="warn", detail=f"接近 MA5({ma5_ref:.2f})，但卖盘略多，等分时止跌")
                    guidance = f"已回踩至支撑区 {ma5_ref:.2f} 附近，等分时不再创新低且缩量走平后再下手低吸。"
            elif quote.pct_chg > 4.2:
                sig_code, sig_label, action_verb, urgency = "AVOID_CHASE", "冲高偏离 · 勿追高", "严禁追高", "warn"
                price_check = ConditionCheck(label="支撑位置", status="warn", detail=f"已拉升 +{quote.pct_chg:.2f}%，偏离低吸位")
                guidance = f"低吸标的不追脉冲急拉！等回踩分时均价 {vwap:.2f} 或 MA5({ma5_ref:.2f}) 附近再考虑。"
            else:
                price_check = ConditionCheck(label="支撑位置", status="wait", detail=f"现价 {quote.price:.2f}，低吸参考 MA5={ma5_ref:.2f} / 均价={vwap:.2f}")
                guidance = f"耐心等待分歧回踩 MA5({ma5_ref:.2f}) 或分时均价 {vwap:.2f} 缩量企稳时分批低吸。"

        # --- Strategy 4: 炸板回封观察 ---
        elif strat == "炸板回封观察":
            if vwap_diff >= 0.0 and quote.price >= res_ref * 0.965 and (vol_check.status == "pass" or mom_5m >= 0.8):
                sig_code, sig_label, action_verb, urgency = "BUY_NOW", "触发买点 · 资金回流", "买入首仓", "high"
                price_check = ConditionCheck(label="回流确认", status="pass", detail=f"放量上攻逼近前高 {res_ref:.2f}（5分涨速 {mom_5m:+.2f}%）")
                suggested_range = f"{vwap:.2f}~{res_ref:.2f}"
                guidance = f"【资金回流触发】站稳分时均价 {vwap:.2f} 并放量冲击前高 {res_ref:.2f}，可关注半路跟随或封板确认，防守 {stop_ref:.2f}。"
            elif vwap_diff < -1.5 and quote.pct_chg < 0.5:
                sig_code, sig_label, action_verb, urgency = "ABORT", "回流失败 · 放弃回封", "坚决放弃", "danger"
                price_check = ConditionCheck(label="回流确认", status="fail", detail=f"持续跌破分时均价 {vwap:.2f}")
                guidance = f"【放弃回封】未能重回分时均价 {vwap:.2f} 上方，分歧转弱明显，直接放弃。"
            else:
                price_check = ConditionCheck(label="回流确认", status="wait", detail=f"现价 {quote.price:.2f}，盯住均价 {vwap:.2f} 与前高 {res_ref:.2f}")
                guidance = f"等待回踩均价 {vwap:.2f} 不破后再度放量突破 {res_ref:.2f} 确认资金回流。"

        # --- Strategy 5: 午盘半路 / 20cm半路 / 20cm弹性先锋 / 趋势加速 / 冲板确认 ---
        else:
            pct_lo = 3.5 if is_20cm else 2.2
            pct_hi = 16.0 if is_20cm else 8.6
            if pct_lo <= quote.pct_chg <= pct_hi and vwap_diff >= -0.35 and vol_check.status == "pass" and up_ratio >= 50.0:
                if quote.price >= res_ref * 0.985 or vwap_diff <= 1.6:
                    sig_code, sig_label, action_verb, urgency = "BUY_NOW", f"触发买点 · {strat[:4]}", "买入首仓", "high"
                    price_check = ConditionCheck(label="半路/突破", status="pass", detail=f"涨幅 {quote.pct_chg:+.2f}%，站稳均价 {vwap:.2f}，进攻量 {up_ratio:.0f}%")
                    suggested_range = f"{vwap:.2f}~{round(quote.price * 1.008, 2):.2f}"
                    guidance = f"【触发{strat}买点】量价共振且站稳分时均价 {vwap:.2f}，可在 {suggested_range} 附近分批介入（压力 {res_ref:.2f} / 止损 {stop_ref:.2f}）。"
                else:
                    sig_code, sig_label, action_verb, urgency = "READY", "趋势走强 · 等回踩均线", "准备介入", "medium"
                    price_check = ConditionCheck(label="半路/突破", status="pass", detail=f"涨幅 {quote.pct_chg:+.2f}% 走强，略高于均价 {vwap:.2f}")
                    guidance = f"主线领涨节奏健康，建议等小幅回踩分时均价 {vwap:.2f} 附近承接不破时介入，或放量突破 {res_ref:.2f} 确认跟随。"
            elif vwap_diff < -1.6 and quote.pct_chg < 0:
                sig_code, sig_label, action_verb, urgency = "ABORT", "跌破均线 · 暂缓", "坚决放弃", "danger"
                price_check = ConditionCheck(label="半路/突破", status="fail", detail=f"跌破均价 {vwap:.2f} 且翻绿（{quote.pct_chg:+.2f}%）")
                guidance = f"【放弃半路】分时承接转弱已跌破均价 {vwap:.2f}，暂不介入，防午后/尾盘补跌。"
            else:
                price_check = ConditionCheck(label="半路/突破", status="wait", detail=f"现涨 {quote.pct_chg:+.2f}%，盯紧均价 {vwap:.2f} 与前高 {res_ref:.2f}")
                guidance = f"观察分时承接：回踩均价 {vwap:.2f} 不破且放量启动（或突破前高 {res_ref:.2f}）时再出手。"

    # Proactive sell_hint for non-held stocks when clear exit/distribution patterns appear intraday
    if not watch.holding and not sell_hint and not quote.is_limit_up:
        if touched_limit_up:
            sell_hint = f"若已持有该股：盘中触板后炸板（高点回撤 {pb_high:.1f}%），建议先卖一半锁利，不回封或破均价 {vwap:.2f} 清仓！"
        elif vol_pct >= 195.0 and pb_high >= 2.2:
            sell_hint = f"若已持有该股：爆量滞涨（量能进度 {vol_pct:.0f}%、回撤 {pb_high:.1f}%），警惕高位派发，建议逢高先减一半！"
        elif quote.pct_chg >= (12.0 if is_20cm else 7.2) and (pb_high >= 2.2 or vwap_diff >= 3.2):
            sell_hint = f"若已持有该股：日内大幅冲高（现涨 {quote.pct_chg:+.2f}%），可主动高抛先卖一半落袋，余仓盯均价 {vwap:.2f}！"
        elif vwap_diff <= -1.6 and pb_high >= 4.0:
            sell_hint = f"若已持有该股：高点回撤 {pb_high:.1f}% 且跌破分时均价 {vwap:.2f}，走势明显转弱，建议减仓/止损！"
        elif theme_bm_warn and quote.pct_chg > 0:
            sell_hint = f"若已持有该股：{watch.primary_theme_name}风向标走弱分歧，可顺势先兑现一半防范补跌。"
        elif is_tail_session and quote.pct_chg >= 3.0 and pb_high >= 1.8:
            sell_hint = f"若已持有该股：14:30 尾盘冲高未封板且回撤 {pb_high:.1f}%，建议先兑现一半利润。"

    if theme_bm_warn and sig_code == "BUY_NOW":
        sig_code, sig_label, action_verb, urgency = "READY", "买点触发 · 但风向标分歧", "暂缓观望", "warn"
        guidance = f"【注意风向标分歧】该股自身形态达标，但 {watch.primary_theme_name} 风向标已开板/走弱，建议减半仓位或等板块回流确认再进！"
    elif is_early_trap_window and sig_code == "BUY_NOW" and (pb_high >= 2.2 or vwap_diff >= 2.5 or market_breadth_warn):
        sig_code, sig_label, action_verb, urgency = "READY", "早盘防诱多 · 等9:42确认", "等9:42确认", "warn"
        guidance = f"【T+1 早盘防诱多】09:30–09:42 量化脉冲易冲高回落（高点回撤 {pb_high:.1f}% / 偏均价 {vwap_diff:+.1f}%），暂不抢跑，等 9:42 后仍稳住均价 {vwap:.2f} 再下手！"
    elif market_breadth_warn and sig_code == "BUY_NOW" and vwap_diff < 0.3:
        sig_code, sig_label, action_verb, urgency = "READY", "大盘走弱 · 严控仓位", "轻仓观察", "warn"
        guidance = f"【大盘实时走弱预警】双创指数盘中跌幅较大，为防 T+1 午后补跌，需放量稳站均价 {vwap:.2f} 上方 +0.3% 再小仓试错。"

    if sig_code in ("ABORT", "WAIT"):
        suggested_range = ""
    elif sig_code == "SELL_NOW":
        suggested_range = f"现价 {quote.price:.2f} 果断清仓（止损锚 {stop_ref:.2f}）"
    elif sig_code == "HOLD":
        suggested_range = f"均价支撑 {vwap:.2f} / 止损防守 {stop_ref:.2f}"
    elif sig_code == "TAKE_PROFIT":
        suggested_range = f"逢高先卖一半 · 均价移动止盈 {vwap:.2f} / 清仓线 {stop_ref:.2f}"
    elif sig_code == "AVOID_CHASE":
        suggested_range = f"等回踩 {vwap:.2f}~{round(vwap * 1.015, 2):.2f}"

    return LiveSignalItem(
        watch=watch,
        price=quote.price,
        prev_close=quote.prev_close,
        open_price=quote.open_price,
        high=quote.high,
        low=quote.low,
        pct_chg=quote.pct_chg,
        open_pct=open_pct,
        amount_yi=round(quote.amount_yi, 2),
        turnover_pct=quote.turnover_pct,
        volume_ratio=quote.volume_ratio,
        bid1_seal_yi=quote.bid1_seal_yi,
        is_limit_up=quote.is_limit_up,
        is_limit_down=is_limit_down,
        live_vwap=vwap,
        vwap_diff_pct=vwap_diff,
        pullback_from_high_pct=pb_high,
        momentum_5m_pct=mom_5m,
        up_vol_ratio_pct=up_ratio,
        volume_progress_pct=vol_pct,
        volume_status_label=vol_label,
        pnl_pct=pnl_pct,
        signal_code=sig_code,
        signal_label=sig_label,
        action_verb=action_verb,
        urgency=urgency,
        guidance=guidance,
        sell_hint=sell_hint,
        suggested_price_range=suggested_range,
        checks=[price_check, vwap_check, vol_check, bm_check],
        intraday_points=points,
        updated_at=now_str,
    )


def _simulate_tick_data(
    watch_items: list[WatchItem],
    step: int,
) -> tuple[str, bool, float, list[IndexQuote], dict[str, StockQuote], dict[str, list[MinuteBar]]]:
    """Generate realistic progressive intraday simulation ticks (1=9:24, 2=9:42, 3=10:12, 4=13:35) for off-hours practice."""
    s = ((step - 1) % 4) + 1
    phase_map = {
        1: ("集合竞价", True, 0.06),
        2: ("早盘30分", True, 0.24),
        3: ("上午主攻", True, 0.42),
        4: ("午后实操", True, 0.68),
    }
    phase, is_trading, frac = phase_map[s]
    indices = [
        IndexQuote(code="sh000001", name="上证指数", price=3598.4 + s * 6.2, prev_close=3593.0, pct_chg=round(0.15 + s * 0.17, 2), amount_yi=round(6200 * frac, 1)),
        IndexQuote(code="sz399006", name="创业板指", price=2305.0 + s * 11.5, prev_close=2294.0, pct_chg=round(0.48 + s * 0.50, 2), amount_yi=round(3400 * frac, 1)),
        IndexQuote(code="sh000688", name="科创50", price=1338.0 + s * 7.8, prev_close=1331.0, pct_chg=round(0.52 + s * 0.58, 2), amount_yi=round(950 * frac, 1)),
    ]

    quotes: dict[str, StockQuote] = {}
    minutes: dict[str, list[MinuteBar]] = {}
    for idx, w in enumerate(watch_items):
        prev_c = w.plan_price if w.plan_price > 0 else 15.0
        lp = round(prev_c * (1.20 if w.board in (BoardType.CHINEXT, BoardType.STAR) else 1.10), 2)
        ld = round(prev_c * (0.80 if w.board in (BoardType.CHINEXT, BoardType.STAR) else 0.90), 2)
        base_amt = max(w.plan_amount_yi, 8.0)

        if w.is_benchmark:
            # Benchmark holds tight for steps 1-3, opens slightly in step 4 to showcase warning!
            if s <= 3:
                p, op, hi, lo, seal_hands = lp, lp, lp, lp, int((2.8 * 1e8) / max(lp * 100, 1))
                amt = round(base_amt * frac * 0.35, 2)
            else:
                p, op, hi, lo, seal_hands = round(prev_c * 1.055, 2), lp, lp, round(prev_c * 1.04, 2), 0
                amt = round(base_amt * frac * 1.3, 2)
        elif w.holding:
            # Held stock showcase: Step 1-2 healthy HOLD -> Step 3 active TAKE_PROFIT spike -> Step 4 stop-loss SELL_NOW
            is_20 = w.board in (BoardType.CHINEXT, BoardType.STAR)
            stop_p = w.plan_stop_loss if w.plan_stop_loss > 0 else round(prev_c * 0.94, 2)
            if s == 1:
                p, op = round(prev_c * 1.022, 2), round(prev_c * 1.022, 2)
                hi, lo = round(p * 1.006, 2), round(prev_c * 1.01, 2)
                amt = round(base_amt * frac * 1.15, 2)
            elif s == 2:
                p, op = round(prev_c * 1.042, 2), round(prev_c * 1.022, 2)
                hi, lo = round(p * 1.01, 2), round(prev_c * 1.015, 2)
                amt = round(base_amt * frac * 1.25, 2)
            elif s == 3:
                mult = 1.135 if is_20 else 1.078
                p = round(min(lp - 0.02, prev_c * mult), 2)
                op = round(prev_c * 1.022, 2)
                hi = round(min(lp, p * 1.032), 2)
                lo = round(prev_c * 1.015, 2)
                amt = round(base_amt * frac * 2.05, 2)
            else:
                p = round(max(ld + 0.02, min(stop_p * 0.985, prev_c * 0.93)), 2)
                op = round(prev_c * 0.98, 2)
                hi, lo = round(prev_c * 1.01, 2), p
                amt = round(base_amt * frac * 1.85, 2)
            seal_hands = 0
        else:
            # Diversify scenarios across watchlist items so user sees BUY_NOW, READY, AVOID_CHASE, ABORT
            bucket = idx % 4
            if bucket == 0:
                # Textbook trigger at step 2-3 (strong VWAP & volume达标)
                mults = {1: 1.028, 2: 1.036, 3: 1.058, 4: 1.072}
                p = round(prev_c * mults[s], 2)
                op = round(prev_c * 1.028, 2)
                hi, lo = round(p * 1.008, 2), round(prev_c * 1.015, 2)
                amt = round(base_amt * frac * 1.25, 2)
                seal_hands = 0
            elif bucket == 1:
                # Pullback onto MA5/VWAP low-buy trigger
                mults = {1: 1.005, 2: 0.992, 3: 1.008, 4: 1.024}
                p = round(prev_c * mults[s], 2)
                op = round(prev_c * 1.005, 2)
                hi, lo = round(prev_c * 1.028, 2), round(prev_c * 0.986, 2)
                amt = round(base_amt * frac * 0.85, 2)
                seal_hands = 0
            elif bucket == 2:
                # Overheated chase warning (+ proactive sell_hint for holders)
                mults = {1: 1.078, 2: 1.084, 3: 1.091, 4: 1.062}
                p = round(min(lp - 0.02, prev_c * mults[s]), 2)
                op = round(prev_c * 1.078, 2)
                hi, lo = round(min(lp, p * 1.01), 2), round(prev_c * 1.05, 2)
                amt = round(base_amt * frac * 2.35, 2)
                seal_hands = 0
            else:
                # Weak breakdown / abort warning (+ proactive stop-loss sell_hint)
                mults = {1: 0.972, 2: 0.955, 3: 0.938, 4: 0.925}
                p = round(max(ld + 0.02, prev_c * mults[s]), 2)
                op = round(prev_c * 0.972, 2)
                hi, lo = round(prev_c * 0.985, 2), p
                amt = round(base_amt * frac * 1.5, 2)
                seal_hands = 0

        pct = round(((p - prev_c) / prev_c) * 100.0, 2)
        vol_hands = round((amt * 1e8) / max(p * 100.0, 1.0), 1)
        quotes[w.code] = StockQuote(
            code=w.code,
            name=w.name,
            price=p,
            prev_close=prev_c,
            open_price=op,
            high=hi,
            low=lo,
            pct_chg=pct,
            volume_hands=vol_hands,
            amount_yi=amt,
            turnover_pct=round(6.5 * frac, 2),
            volume_ratio=round(1.1 + (0.45 if idx % 4 in (0, 2) else 0.0), 2),
            limit_up_price=lp,
            limit_down_price=ld,
            bid1_price=p if seal_hands else round(p - 0.01, 2),
            bid1_vol_hands=seal_hands,
        )
        # Synthesize crisp minute curve up to current simulated step
        n_pts = 12 + s * 10
        mbars: list[MinuteBar] = []
        cum_a = 0.0
        cum_v = 0.0
        for i in range(n_pts):
            f = i / max(n_pts - 1, 1)
            mp = round(op + (p - op) * f, 2)
            sa = (amt * 1e8) / n_pts
            cum_a += sa
            cum_v += sa / max(mp * 100.0, 1.0)
            mbars.append(MinuteBar(time=f"{9 + (i // 30):02d}{(30 + i) % 60:02d}", price=mp, cum_volume_hands=round(cum_v, 1), cum_amount=round(cum_a, 1)))
        minutes[w.code] = mbars

    return phase, is_trading, frac, indices, quotes, minutes


import time as _time


def apply_signal_debounce(
    sig: LiveSignalItem,
    state_store: dict[str, dict[str, Any]],
    *,
    now_ts: float | None = None,
    lock_ttl_sec: float = 90.0,
) -> LiveSignalItem:
    """Anti-flicker hysteresis state machine for live intraday signals.

    Prevents a stock from flapping BUY_NOW <-> WAIT every 10 seconds on +/-0.05% VWAP noise:
      1. Risk/exit signals (SELL_NOW, TAKE_PROFIT, ABORT, AVOID_CHASE, HOLD) ALWAYS fire immediately (zero lag!).
      2. Entry BUY_NOW from WAIT/READY requires 2 consecutive ticks (unless overwhelmingly strong) to avoid 1-tick spikes.
      3. Once BUY_NOW is confirmed, minor wiggles inside the wider tolerance band (vwap_diff >= -1.0%, pullback < 3.6%)
         keep BUY_NOW stably locked for up to `lock_ttl_sec` seconds instead of flashing back to WAIT.
    """
    ts = _time.monotonic() if now_ts is None else now_ts
    code = sig.watch.code
    st = state_store.get(code)
    raw = sig.signal_code

    # Rule 1: Safety-first immediate override for sell/exit/risk/holding/limit/benchmark signals
    immediate_codes = {"SELL_NOW", "ABORT", "AVOID_CHASE", "TAKE_PROFIT", "HOLD", "BENCHMARK_OK", "BENCHMARK_WARN"}
    if raw in immediate_codes:
        prev_code = st["stable_code"] if st else None
        cnt = (st["confirmed_ticks"] + 1) if (st and prev_code == raw) else 1
        state_store[code] = {
            "stable_code": raw,
            "stable_label": sig.signal_label,
            "stable_verb": sig.action_verb,
            "stable_urgency": sig.urgency,
            "stable_guidance": sig.guidance,
            "stable_range": sig.suggested_price_range,
            "confirmed_ticks": cnt,
            "locked_until_ts": 0.0,
            "pending_buy_ticks": 0,
        }
        sig.signal_stability_ticks = cnt
        sig.signal_locked = False
        sig.stability_note = (
            "卖出/止损信号零延迟即时响应"
            if raw in ("SELL_NOW", "TAKE_PROFIT")
            else ("风控/持仓信号即时响应" if raw in ("ABORT", "AVOID_CHASE") else "")
        )
        return sig

    if st is None:
        # First observation on this ticker
        if raw == "BUY_NOW":
            strong_instant = sig.vwap_diff_pct >= 0.6 and sig.up_vol_ratio_pct >= 58.0
            if strong_instant:
                state_store[code] = {
                    "stable_code": "BUY_NOW",
                    "stable_label": sig.signal_label,
                    "stable_verb": sig.action_verb,
                    "stable_urgency": sig.urgency,
                    "stable_guidance": sig.guidance,
                    "stable_range": sig.suggested_price_range,
                    "confirmed_ticks": 1,
                    "locked_until_ts": ts + lock_ttl_sec,
                    "pending_buy_ticks": 2,
                }
                sig.signal_stability_ticks = 1
                sig.signal_locked = True
                sig.stability_note = "强势共振直通 · 买点稳态锁定(90s防抖)"
                return sig
            # Require 2nd tick confirmation to filter 1-tick spikes
            state_store[code] = {
                "stable_code": "READY",
                "stable_label": "买点初现 · 确认中(1/2)",
                "stable_verb": "确认中(1/2)",
                "stable_urgency": "medium",
                "stable_guidance": sig.guidance,
                "stable_range": sig.suggested_price_range,
                "confirmed_ticks": 1,
                "locked_until_ts": 0.0,
                "pending_buy_ticks": 1,
            }
            sig.signal_code = "READY"
            sig.signal_label = "买点初现 · 确认中(1/2)"
            sig.action_verb = "确认中(1/2)"
            sig.urgency = "medium"
            sig.signal_stability_ticks = 1
            sig.signal_locked = False
            sig.stability_note = "防单次脉冲误报：连续2次刷新站稳即锁定买点"
            return sig

        state_store[code] = {
            "stable_code": raw,
            "stable_label": sig.signal_label,
            "stable_verb": sig.action_verb,
            "stable_urgency": sig.urgency,
            "stable_guidance": sig.guidance,
            "stable_range": sig.suggested_price_range,
            "confirmed_ticks": 1,
            "locked_until_ts": 0.0,
            "pending_buy_ticks": 0,
        }
        sig.signal_stability_ticks = 1
        return sig

    prev_code = st["stable_code"]

    # Rule 2: Incoming raw BUY_NOW
    if raw == "BUY_NOW":
        if prev_code == "BUY_NOW":
            cnt = st["confirmed_ticks"] + 1
            st.update(
                stable_label=sig.signal_label,
                stable_verb=sig.action_verb,
                stable_urgency=sig.urgency,
                stable_guidance=sig.guidance,
                stable_range=sig.suggested_price_range,
                confirmed_ticks=cnt,
                locked_until_ts=ts + lock_ttl_sec,
                pending_buy_ticks=st.get("pending_buy_ticks", 1) + 1,
            )
            sig.signal_stability_ticks = cnt
            sig.signal_locked = True
            sig.stability_note = f"买点稳态确认（已连续 {cnt} 次达标）"
            return sig

        pending = st.get("pending_buy_ticks", 0) + 1
        strong_instant = sig.vwap_diff_pct >= 0.6 and sig.up_vol_ratio_pct >= 58.0
        if pending >= 2 or strong_instant:
            st.update(
                stable_code="BUY_NOW",
                stable_label=sig.signal_label,
                stable_verb=sig.action_verb,
                stable_urgency=sig.urgency,
                stable_guidance=sig.guidance,
                stable_range=sig.suggested_price_range,
                confirmed_ticks=2 if pending >= 2 else 1,
                locked_until_ts=ts + lock_ttl_sec,
                pending_buy_ticks=pending,
            )
            sig.signal_stability_ticks = st["confirmed_ticks"]
            sig.signal_locked = True
            sig.stability_note = "买点二次确认通过 · 已进入90秒防抖稳态锁定"
            return sig

        st["pending_buy_ticks"] = pending
        st["stable_code"] = "READY"
        st["stable_verb"] = "确认中(1/2)"
        st["confirmed_ticks"] = 1
        sig.signal_code = "READY"
        sig.signal_label = "买点初现 · 确认中(1/2)"
        sig.action_verb = "确认中(1/2)"
        sig.urgency = "medium"
        sig.signal_stability_ticks = 1
        sig.signal_locked = False
        sig.stability_note = "防单次脉冲误报：连续2次刷新站稳即锁定买点"
        return sig

    # Rule 3: Asymmetric Hysteresis — if previously confirmed BUY_NOW, don't instantly flip back to WAIT on tiny wiggles
    if prev_code == "BUY_NOW" and raw in ("WAIT", "READY"):
        still_intact = (
            ts <= st.get("locked_until_ts", 0.0)
            and sig.vwap_diff_pct >= -1.0
            and sig.pullback_from_high_pct < 3.6
        )
        if still_intact:
            cnt = st["confirmed_ticks"] + 1
            st["confirmed_ticks"] = cnt
            sig.signal_code = "BUY_NOW"
            sig.signal_label = st["stable_label"]
            sig.action_verb = st.get("stable_verb") or "买入首仓"
            sig.urgency = st["stable_urgency"]
            if st.get("stable_range"):
                sig.suggested_price_range = st["stable_range"]
            sig.guidance = st["stable_guidance"]
            sig.signal_stability_ticks = cnt
            sig.signal_locked = True
            sig.stability_note = f"防抖稳态锁定中（均价容忍带内波动不误撤，稳态 {cnt} 次）"
            return sig

    # Standard transition / hold for WAIT or READY
    cnt = (st["confirmed_ticks"] + 1) if prev_code == raw else 1
    st.update(
        stable_code=raw,
        stable_label=sig.signal_label,
        stable_verb=sig.action_verb,
        stable_urgency=sig.urgency,
        stable_guidance=sig.guidance,
        stable_range=sig.suggested_price_range,
        confirmed_ticks=cnt,
        locked_until_ts=0.0,
        pending_buy_ticks=0,
    )
    sig.signal_stability_ticks = cnt
    sig.signal_locked = False
    if prev_code == "BUY_NOW":
        sig.stability_note = "已解除买点锁定（脱离支撑带或锁定期满）"
    return sig


class IntradayMonitorService:
    """Stateful real-time monitor service tracking watchlist stocks with anti-flicker hysteresis & 9:20-9:25 auction trace."""

    def __init__(self, config: StrategyConfig, db: HunterDatabase) -> None:
        self.config = config
        self.db = db
        self.provider = LiveMarketDataProvider(config, db=db)
        self._last_signal_code: dict[str, str] = {}
        self._signal_state: dict[str, dict[str, Any]] = {}
        self._auction_traces: dict[str, list[dict[str, Any]]] = {}
        self._auction_trace_date: str = ""

    def reset_state(self) -> None:
        self._last_signal_code.clear()
        self._signal_state.clear()

    def _record_and_eval_auction_trajectory(
        self,
        sig: LiveSignalItem,
        *,
        phase: str,
        now_cn: datetime,
        simulate: bool,
    ) -> None:
        """Record 09:15-09:26 call-auction trajectory points to detect 9:20+ order pull / ramp patterns."""
        if phase != "集合竞价":
            return

        today_str = now_cn.strftime("%Y-%m-%d")
        if self._auction_trace_date != today_str:
            self._auction_traces.clear()
            self._auction_trace_date = today_str

        code = sig.watch.code
        if simulate:
            # Synthesize realistic 09:20 -> 09:24 trajectory so users can inspect it off-hours
            base_pct = sig.open_pct
            if base_pct >= 1.5:
                pts = [
                    {"t": "09:20:05", "p": round(sig.prev_close * (1 + (base_pct - 1.1) / 100.0), 2), "pct": round(base_pct - 1.1, 2)},
                    {"t": "09:21:30", "p": round(sig.prev_close * (1 + (base_pct - 0.7) / 100.0), 2), "pct": round(base_pct - 0.7, 2)},
                    {"t": "09:23:00", "p": round(sig.prev_close * (1 + (base_pct - 0.3) / 100.0), 2), "pct": round(base_pct - 0.3, 2)},
                    {"t": "09:24:30", "p": sig.price, "pct": base_pct},
                ]
            elif base_pct <= -1.5:
                pts = [
                    {"t": "09:20:05", "p": round(sig.prev_close * (1 + (base_pct + 2.0) / 100.0), 2), "pct": round(base_pct + 2.0, 2)},
                    {"t": "09:22:00", "p": round(sig.prev_close * (1 + (base_pct + 0.9) / 100.0), 2), "pct": round(base_pct + 0.9, 2)},
                    {"t": "09:24:30", "p": sig.price, "pct": base_pct},
                ]
            else:
                pts = [
                    {"t": "09:20:05", "p": round(sig.prev_close * (1 + (base_pct - 0.2) / 100.0), 2), "pct": round(base_pct - 0.2, 2)},
                    {"t": "09:24:30", "p": sig.price, "pct": base_pct},
                ]
        else:
            pts = self._auction_traces.setdefault(code, [])
            t_lbl = now_cn.strftime("%H:%M:%S")
            if not pts or pts[-1]["t"] != t_lbl:
                pts.append({"t": t_lbl, "p": sig.price, "pct": sig.open_pct})
                if len(pts) > 40:
                    del pts[:-40]

        sig.auction_points = list(pts[-12:])
        if len(pts) < 2:
            sig.auction_trend = "竞价轨迹采集中（9:20–9:25 自动追踪抢筹/撤单演变）"
            return

        # Focus on post-09:20 non-cancelable matching points if available
        post_920 = [x for x in pts if str(x["t"]) >= "09:20:00"] or pts
        if len(post_920) < 2:
            post_920 = pts
        first_pct = float(post_920[0]["pct"])
        last_pct = float(post_920[-1]["pct"])
        peak_pct = max(float(x["pct"]) for x in post_920)
        delta = round(last_pct - first_pct, 2)
        drop_from_peak = round(peak_pct - last_pct, 2)

        if drop_from_peak >= 1.5:
            sig.auction_trend = f"⚠️ 9:20后自高点回落 -{drop_from_peak:.1f}%（防撤单砸盘骗线）"
            if sig.signal_code in ("READY", "BUY_NOW") and not sig.watch.holding:
                sig.signal_code = "WAIT"
                sig.signal_label = "竞价回落 · 防撤单骗线"
                sig.action_verb = "观望等待"
                sig.urgency = "warn"
                sig.guidance = f"【竞价轨迹预警】9:20后竞价涨幅自高点回落 -{drop_from_peak:.1f}%，疑似试盘撤单/兑现，先放弃竞价抢跑，等 9:35 后看真金白银承接！"
        elif delta >= 0.8 and drop_from_peak <= 0.5:
            sig.auction_trend = f"🔥 9:20后阶梯抢筹 ({delta:+.1f}%)"
        else:
            sig.auction_trend = f"竞价轨迹平稳 ({delta:+.1f}%)"

    def tick(
        self,
        *,
        simulate: bool = False,
        sim_step: int = 1,
        notify_webhook: bool = False,
    ) -> MonitorTickReport:
        now_cn = datetime.now(CHINA_TZ)
        now_str = now_cn.strftime("%Y-%m-%d %H:%M:%S")
        hm = now_cn.hour * 100 + now_cn.minute
        watch_items = self.db.list_watchlist()
        warnings: list[str] = []

        if not watch_items:
            phase, is_trading, _ = detect_market_phase(now_cn)
            return MonitorTickReport(
                tick_time=now_str,
                market_phase=phase,
                is_trading_time=is_trading,
                is_simulated=simulate,
                sim_step=sim_step,
                benchmark_health="无风向标",
                benchmark_summary="盯盘池为空，请先点击「导入最新选股」或在下方手动添加自选股。",
                recent_alerts=self.db.list_alerts(limit=30),
                stats={"total": 0, "sell_now": 0, "take_profit": 0, "buy_now": 0, "ready": 0, "warn": 0, "abort": 0},
            )

        if simulate:
            phase, is_trading, elapsed_frac, indices, quotes, minutes = _simulate_tick_data(watch_items, sim_step)
        else:
            phase, is_trading, elapsed_frac = detect_market_phase(now_cn)
            codes = [w.code for w in watch_items]
            indices = []
            quotes = {}
            minutes = {}
            try:
                indices, _ = self.provider._fetch_indices_and_trade_date()
            except Exception as exc:
                warnings.append(f"大盘指数刷新失败: {exc}")
            try:
                quotes = self.provider.fetch_batch_quotes(codes)
            except Exception as exc:
                warnings.append(f"实时批量行情刷新失败: {exc}")
            try:
                minutes = self.provider.fetch_minute_bars(codes)
            except Exception as exc:
                warnings.append(f"分时均价拉取失败: {exc}")

        # 0. Evaluate live market breadth / tech index dive warning (T+1 bull-trap defense)
        cyb_pct = next((ix.pct_chg for ix in indices if ix.code == "sz399006"), 0.0)
        kc50_pct = next((ix.pct_chg for ix in indices if ix.code == "sh000688"), 0.0)
        sh_pct = next((ix.pct_chg for ix in indices if ix.code == "sh000001"), 0.0)
        market_breadth_warn = (cyb_pct <= -1.6 and kc50_pct <= -1.6) or (sh_pct <= -1.2 and (cyb_pct + kc50_pct) / 2.0 <= -1.8)
        market_breadth_note = (
            f"⚠️ 双创与大盘盘中显著走弱（创业板 {cyb_pct:+.2f}% / 科创50 {kc50_pct:+.2f}%），已自动提高 T+1 买点确认门槛防午后补跌！"
            if market_breadth_warn
            else ""
        )
        is_early_trap_window = (not simulate) and is_trading and (930 <= hm <= 942)

        # 1. Evaluate benchmarks first so theme-level sentiment warnings flow into target stocks
        bm_watches = [w for w in watch_items if w.is_benchmark]
        target_watches = [w for w in watch_items if not w.is_benchmark]

        bm_signals: list[LiveSignalItem] = []
        warn_themes: set[str] = set()
        for bw in bm_watches:
            q = quotes.get(bw.code)
            if not q:
                continue
            sig = _evaluate_benchmark(bw, q, minutes.get(bw.code, []), now_str)
            self._record_and_eval_auction_trajectory(sig, phase=phase, now_cn=now_cn, simulate=simulate)
            bm_signals.append(sig)
            if sig.signal_code == "BENCHMARK_WARN" and bw.primary_theme_name:
                warn_themes.add(bw.primary_theme_name)

        if not bm_signals:
            bm_health = "无风向标"
            bm_summary = "未配置板块情绪风向标，按个股自身量价结构判断。"
        elif all(b.signal_code == "BENCHMARK_OK" for b in bm_signals):
            bm_health = "稳固"
            bm_summary = "全部情绪风向标封板稳固：" + "、".join(f"{b.watch.name}(封{b.bid1_seal_yi:.2f}亿)" for b in bm_signals)
        elif all(b.signal_code == "BENCHMARK_WARN" for b in bm_signals):
            bm_health = "走弱警告"
            bm_summary = "风向标集体炸板/走弱，警惕主线退潮：" + "、".join(f"{b.watch.name}({b.pct_chg:+.1f}%)" for b in bm_signals)
        else:
            bm_health = "分化"
            bm_summary = "风向标分化：" + "、".join(f"{b.watch.name}[{b.signal_label}]" for b in bm_signals)

        # 2. Evaluate target watchlist stocks + auction trace + live anti-flicker debounce
        target_signals: list[LiveSignalItem] = []
        for tw in target_watches:
            q = quotes.get(tw.code)
            if not q:
                continue
            sig = _evaluate_watch_stock(
                tw,
                q,
                minutes.get(tw.code, []),
                phase=phase,
                elapsed_frac=elapsed_frac,
                theme_bm_warn=(tw.primary_theme_name in warn_themes),
                now_str=now_str,
                market_breadth_warn=market_breadth_warn,
                is_early_trap_window=is_early_trap_window,
            )
            self._record_and_eval_auction_trajectory(sig, phase=phase, now_cn=now_cn, simulate=simulate)
            if not simulate:
                sig = apply_signal_debounce(sig, self._signal_state)
            target_signals.append(sig)

        # Stable card ordering: urgent sells FIRST (protect capital!), then active buys, then hold/watch
        priority_rank = {
            "SELL_NOW": 0,
            "TAKE_PROFIT": 1,
            "BUY_NOW": 2,
            "READY": 3,
            "HOLD": 4,
            "AVOID_CHASE": 5,
            "WAIT": 6,
            "ABORT": 7,
        }
        target_signals.sort(
            key=lambda s: (
                priority_rank.get(s.signal_code, 9),
                0 if (s.watch.holding or s.watch.locked) else 1,
                0 if s.watch.source_session == "manual" else 1,
                s.watch.code,
            )
        )

        # 3. Detect meaningful state transitions & rapid intraday moves -> emit alerts
        new_alerts: list[MonitorAlert] = []
        for sig in bm_signals + target_signals:
            code = sig.watch.code
            prev_sig = self._last_signal_code.get(code)
            self._last_signal_code[code] = sig.signal_code

            should_alert = False
            severity = "info"
            title = f"{sig.watch.name} · [{sig.action_verb}] {sig.signal_label}"

            if prev_sig != sig.signal_code:
                if sig.signal_code == "SELL_NOW":
                    should_alert, severity = True, "danger"
                elif sig.signal_code in ("BUY_NOW", "READY"):
                    should_alert, severity = True, "buy"
                elif sig.signal_code in ("TAKE_PROFIT", "BENCHMARK_WARN", "AVOID_CHASE"):
                    should_alert, severity = True, "warn"
                elif sig.signal_code == "ABORT":
                    should_alert, severity = True, "danger"
            elif abs(sig.momentum_5m_pct) >= 2.2:
                should_alert = True
                severity = "buy" if sig.momentum_5m_pct > 0 else "danger"
                title = f"{sig.watch.name} · 5分钟{'急拉' if sig.momentum_5m_pct > 0 else '急跌'} {sig.momentum_5m_pct:+.2f}%"

            if should_alert:
                new_alerts.append(
                    MonitorAlert(
                        alert_id=f"{code}_{now_cn.strftime('%H%M%S')}_{uuid.uuid4().hex[:6]}",
                        timestamp=now_cn.strftime("%H:%M:%S"),
                        code=code,
                        name=sig.watch.name,
                        severity=severity,
                        title=title,
                        message=sig.guidance,
                        price=sig.price,
                        pct_chg=sig.pct_chg,
                    )
                )

        if new_alerts:
            self.db.save_alerts(new_alerts)
            if notify_webhook:
                self._dispatch_alert_webhooks(new_alerts, phase)

        recent_alerts = self.db.list_alerts(limit=30)

        return MonitorTickReport(
            tick_time=now_str,
            market_phase=phase,
            is_trading_time=is_trading,
            is_simulated=simulate,
            sim_step=sim_step if simulate else 0,
            indices=indices,
            benchmark_health=bm_health,
            benchmark_summary=bm_summary,
            market_breadth_warn=market_breadth_warn,
            market_breadth_note=market_breadth_note,
            items=target_signals,
            benchmarks=bm_signals,
            new_alerts=new_alerts,
            recent_alerts=recent_alerts,
            stats={
                "total": len(target_signals),
                "sell_now": sum(1 for x in target_signals if x.signal_code == "SELL_NOW"),
                "take_profit": sum(1 for x in target_signals if x.signal_code == "TAKE_PROFIT"),
                "buy_now": sum(1 for x in target_signals if x.signal_code == "BUY_NOW"),
                "ready": sum(1 for x in target_signals if x.signal_code == "READY"),
                "warn": sum(1 for x in target_signals if x.signal_code in ("TAKE_PROFIT", "AVOID_CHASE")),
                "abort": sum(1 for x in target_signals if x.signal_code == "ABORT"),
                "benchmarks": len(bm_signals),
            },
            warnings=warnings,
        )

    def _dispatch_alert_webhooks(self, alerts: list[MonitorAlert], phase: str) -> None:
        import requests

        high_alerts = [a for a in alerts if a.severity in ("buy", "danger", "warn")]
        if not high_alerts:
            return
        lines = [f"【盘中即时操作提醒 · {phase}】"]
        for a in high_alerts[:5]:
            lines.append(f"• [{a.timestamp}] {a.title} ({a.price:.2f}, {a.pct_chg:+.2f}%)：{a.message}")
        text = "\n".join(lines)
        ncfg = self.config.notifications
        for url, body in [
            (ncfg.resolved_feishu(), {"msg_type": "text", "content": {"text": text}}),
            (ncfg.resolved_dingtalk(), {"msgtype": "text", "text": {"content": text}}),
            (ncfg.resolved_wecom(), {"msgtype": "text", "text": {"content": text}}),
        ]:
            if url:
                try:
                    requests.post(url, json=body, timeout=6)
                except Exception:
                    continue
