from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ashare_hunter.etf.models import EtfQuote
from ashare_hunter.models import DailyBar, MinuteBar
from ashare_hunter.national_team.models import (
    CampSummary,
    DailyAggregateFlow,
    DailySharePoint,
    EtfHolderMeta,
    NationalTeamConfig,
    NationalTeamEtfDef,
    NationalTeamEtfItem,
    NationalTeamReport,
)
from ashare_hunter.national_team.provider import NationalTeamDataProvider
from ashare_hunter.storage.cache_db import HunterDatabase

CHINA_TZ = timezone(timedelta(hours=8))

CAMP_LABELS = {
    "large_cap": "大盘蓝筹权重",
    "small_growth": "中小盘成长托底",
}


def _compute_intraday_footprint(
    quote: EtfQuote,
    minute_bars: list[MinuteBar],
) -> tuple[float, float, float, float, float, list[dict[str, float | str]]]:
    """Return (vwap, vwap_diff_pct, tail_30m_vol_pct, afternoon_vol_pct, tail_30m_lift_pct, sampled_points)."""
    if not minute_bars:
        vwap = quote.price
        return round(vwap, 3), 0.0, 0.0, 0.0, 0.0, []

    total_amt = minute_bars[-1].cum_amount
    if total_amt <= 0:
        total_amt = max(quote.amount_yi * 1e8, 1.0)

    # Locate cum_amount at 11:30 (end of morning) and 14:30 (start of tail 30 mins)
    amt_before_pm = 0.0
    amt_before_tail = 0.0
    price_at_1430 = 0.0
    last_bar = minute_bars[-1]

    points: list[dict[str, float | str]] = []
    step = max(1, len(minute_bars) // 48)
    vwap = quote.price

    for idx, b in enumerate(minute_bars):
        if b.cum_volume_hands > 0 and b.cum_amount > 0:
            vh = b.cum_amount / (b.cum_volume_hands * 100.0)
            if b.price > 0 and vh < b.price * 0.25:
                vs = b.cum_amount / b.cum_volume_hands
                cur_vwap = vs if 0.5 * b.price <= vs <= 2.0 * b.price else b.price
            else:
                cur_vwap = vh if (b.price <= 0 or 0.5 * b.price <= vh <= 2.0 * b.price) else b.price
        else:
            cur_vwap = b.price
        vwap = cur_vwap

        if b.time <= "1130":
            amt_before_pm = b.cum_amount
        if b.time <= "1430":
            amt_before_tail = b.cum_amount
            price_at_1430 = b.price

        if idx % step == 0 or idx == len(minute_bars) - 1:
            points.append(
                {
                    "t": f"{b.time[:2]}:{b.time[2:4]}" if len(b.time) == 4 else b.time,
                    "p": round(b.price, 3),
                    "v": round(cur_vwap, 3),
                }
            )

    has_pm = last_bar.time >= "1305"
    has_tail = last_bar.time >= "1435" and amt_before_tail > 0

    afternoon_vol_pct = round(max(0.0, (total_amt - amt_before_pm) / total_amt) * 100.0, 1) if has_pm and total_amt > 0 else 0.0
    tail_30m_vol_pct = round(max(0.0, (total_amt - amt_before_tail) / total_amt) * 100.0, 1) if has_tail and total_amt > 0 else 0.0
    tail_30m_lift_pct = (
        round(((last_bar.price - price_at_1430) / price_at_1430) * 100.0, 2)
        if has_tail and price_at_1430 > 0
        else 0.0
    )
    vwap_diff_pct = round(((quote.price - vwap) / vwap) * 100.0, 2) if vwap > 0 else 0.0

    return round(vwap, 3), vwap_diff_pct, tail_30m_vol_pct, afternoon_vol_pct, tail_30m_lift_pct, points


def _evaluate_single_etf(
    edef: NationalTeamEtfDef,
    quote: EtfQuote,
    daily_bars: list[DailyBar],
    minute_bars: list[MinuteBar],
    share_map: dict[str, float],
    holder: EtfHolderMeta,
    *,
    vol_spike_ratio: float,
    tail_vol_ratio_pct: float,
) -> NationalTeamEtfItem:
    # 1. 20-day average daily amount (亿元) from daily K-lines
    bar_by_date: dict[str, DailyBar] = {b.date: b for b in daily_bars}
    prev_bars = daily_bars[:-1] if len(daily_bars) >= 2 else daily_bars
    window_20 = prev_bars[-20:] if prev_bars else []
    est_amts = [(b.volume_hands * 100.0 * b.close) / 1e8 for b in window_20 if b.volume_hands > 0 and b.close > 0]
    avg_amt_20d = round(sum(est_amts) / len(est_amts), 2) if est_amts else max(quote.amount_yi, 0.1)
    vol_ratio_20d = round(quote.amount_yi / max(avg_amt_20d, 0.05), 2)

    # 2. Daily official share series & net creation/redemption flow
    sorted_dates = sorted(share_map.keys())
    share_series: list[DailySharePoint] = []
    prev_sh: float | None = None
    prev_close_val = quote.prev_close or quote.price
    for d in sorted_dates:
        sh = round(share_map[d], 3)
        b = bar_by_date.get(d)
        px = b.close if (b and b.close > 0) else quote.price
        pct_i = round(((px - prev_close_val) / prev_close_val) * 100.0, 2) if prev_close_val > 0 and b else 0.0
        if b and b.close > 0:
            prev_close_val = b.close
        delta_sh = round(sh - prev_sh, 3) if prev_sh is not None else 0.0
        flow_yi = round(delta_sh * px, 2) if prev_sh is not None else 0.0
        share_series.append(
            DailySharePoint(
                date=d,
                shares_yi=sh,
                delta_shares_yi=delta_sh,
                est_flow_yi=flow_yi,
                close=round(px, 3),
                pct_chg=pct_i,
            )
        )
        prev_sh = sh

    latest_share_date = sorted_dates[-1] if sorted_dates else ""
    latest_shares = share_series[-1].shares_yi if share_series else (round(quote.scale_yi / max(quote.price, 0.1), 2) if quote.scale_yi > 0 else 0.0)

    delta_1d = share_series[-1].delta_shares_yi if len(share_series) >= 2 else 0.0
    flow_1d = share_series[-1].est_flow_yi if len(share_series) >= 2 else 0.0

    # 5d & 10d cumulative net flow (sum of daily flows over last 5 / 10 delta points)
    delta_pts = share_series[1:] if len(share_series) >= 2 else []
    last5 = delta_pts[-5:]
    last10 = delta_pts[-10:]
    delta_5d = round(sum(p.delta_shares_yi for p in last5), 2)
    flow_5d = round(sum(p.est_flow_yi for p in last5), 2)
    delta_10d = round(sum(p.delta_shares_yi for p in last10), 2)
    flow_10d = round(sum(p.est_flow_yi for p in last10), 2)

    if len(share_series) >= 2:
        share_note = f"{'上交所' if edef.exchange == 'sh' else '深交所'}近{len(share_series)}日官方份额"
    elif len(share_series) == 1:
        share_note = f"{'上交所' if edef.exchange == 'sh' else '深交所'}官方份额已建档({latest_share_date})，次日起累计日变动"
    else:
        share_note = "暂用实时规模估算"

    # Since latest quarterly report share change
    since_q_delta = round(latest_shares - holder.quarter_end_shares_yi, 2) if (latest_shares > 0 and holder.quarter_end_shares_yi > 0) else 0.0
    since_q_flow = round(since_q_delta * quote.price, 2) if quote.price > 0 else 0.0

    # 3. Intraday National Team Footprint detection
    vwap, vwap_diff, tail_vol_pct, pm_vol_pct, tail_lift_pct, m_points = _compute_intraday_footprint(quote, minute_bars)

    intraday_signal = "常规运行"
    intraday_detail = f"成交 {quote.amount_yi:.1f}亿（20日均额 {vol_ratio_20d:.2f}x），盘口平稳无明显护盘或派发异动。"

    if (tail_vol_pct >= 38.0 and quote.amount_yi >= 10.0 and tail_lift_pct >= -0.05) or (
        vol_ratio_20d >= vol_spike_ratio and tail_vol_pct >= tail_vol_ratio_pct and tail_lift_pct >= 0.15
    ):
        intraday_signal = "疑似尾盘护盘"
        intraday_detail = (
            f"尾盘 30 分钟成交占比飙升至 {tail_vol_pct:.1f}%（全天 {quote.amount_yi:.1f}亿，20日均额 {vol_ratio_20d:.2f}x），"
            f"尾盘价格变动 {tail_lift_pct:+.2f}%，呈现典型国家队尾盘托底/护指数指纹！"
        )
    elif vol_ratio_20d >= vol_spike_ratio and (vwap_diff >= -0.25 and quote.pct_chg >= -0.45):
        intraday_signal = "疑似盘中放量吸筹"
        intraday_detail = (
            f"全天成交 {quote.amount_yi:.1f}亿（20日均额 {vol_ratio_20d:.2f}x），价格稳在分时均价 {vwap:.3f} 附近承接有力，"
            f"疑似大资金/国家队逆势或顺势托底增持。"
        )
    elif vol_ratio_20d >= vol_spike_ratio and (quote.pct_chg <= -0.50 or (vwap_diff <= -0.50 and flow_5d < -3.0)):
        intraday_signal = "疑似高位放量派发"
        intraday_detail = (
            f"成交显著放量（{vol_ratio_20d:.2f}x 20日均额）但重心跌破分时均价 {vwap:.3f}（收 {quote.pct_chg:+.2f}%），"
            f"警惕大资金逢高兑现或阶段性控盘降温。"
        )
    elif tail_vol_pct >= tail_vol_ratio_pct + 4.0 and tail_lift_pct >= 0.25:
        intraday_signal = "疑似尾盘护盘"
        intraday_detail = f"尾盘 30 分钟成交集中度飙升至 {tail_vol_pct:.1f}% 且急拉 {tail_lift_pct:+.2f}%，存在明显尾盘稳指数动作。"

    # 4. Holding position trend label (combines recent 5d flow + 1d flow + since-quarter trend)
    ref_flow = flow_5d if len(share_series) >= 2 else (since_q_flow * 0.25)
    if flow_1d >= 15.0 or ref_flow >= 25.0:
        pos_trend = "显著增持"
    elif flow_1d >= 3.0 or ref_flow >= 6.0:
        pos_trend = "温和增持"
    elif flow_1d <= -15.0 or ref_flow <= -25.0:
        pos_trend = "显著减持"
    elif flow_1d <= -3.0 or ref_flow <= -6.0:
        pos_trend = "温和减持"
    else:
        pos_trend = "持仓稳定"

    return NationalTeamEtfItem(
        code=edef.code,
        name=quote.name or edef.name,
        exchange=edef.exchange,
        index_group=edef.index_group,
        camp=edef.camp,
        camp_label=CAMP_LABELS.get(edef.camp, edef.camp),
        control_tier=edef.control_tier,
        role_desc=edef.role_desc,
        price=quote.price,
        pct_chg=quote.pct_chg,
        amount_yi=round(quote.amount_yi, 2),
        scale_yi=round(quote.scale_yi or (latest_shares * quote.price), 2),
        avg_amount_20d_yi=avg_amt_20d,
        vol_ratio_20d=vol_ratio_20d,
        latest_share_date=latest_share_date,
        latest_shares_yi=round(latest_shares, 2),
        share_history_days=len(share_series),
        delta_1d_shares_yi=round(delta_1d, 2),
        est_flow_1d_yi=round(flow_1d, 2),
        delta_5d_shares_yi=round(delta_5d, 2),
        est_flow_5d_yi=round(flow_5d, 2),
        delta_10d_shares_yi=round(delta_10d, 2),
        est_flow_10d_yi=round(flow_10d, 2),
        share_tracking_note=share_note,
        inst_hold_pct=holder.inst_hold_pct,
        inst_hold_prev_pct=holder.inst_hold_prev_pct,
        inst_report_date=holder.inst_report_date,
        quarter_end_shares_yi=holder.quarter_end_shares_yi,
        quarter_report_date=holder.quarter_report_date,
        since_quarter_delta_shares_yi=since_q_delta,
        since_quarter_est_flow_yi=since_q_flow,
        quarterly_history=holder.quarterly_history,
        vwap=vwap,
        vwap_diff_pct=vwap_diff,
        tail_30m_vol_pct=tail_vol_pct,
        afternoon_vol_pct=pm_vol_pct,
        tail_30m_lift_pct=tail_lift_pct,
        intraday_signal=intraday_signal,
        intraday_detail=intraday_detail,
        position_trend=pos_trend,
        daily_share_series=share_series,
        intraday_points=m_points,
    )


class NationalTeamAnalyzer:
    """Tracks A-share National Team (中央汇金等) holdings & flow via heavily-controlled broad-based ETFs."""

    def __init__(
        self,
        config: NationalTeamConfig,
        provider: NationalTeamDataProvider,
        db: HunterDatabase | None = None,
    ) -> None:
        self.config = config
        self.provider = provider
        self.db = db

    def run_scan(self, *, save_to_db: bool = True) -> NationalTeamReport:
        trade_date, quotes, daily_bars, minute_bars, daily_shares, holder_meta, warnings = self.provider.fetch_bundle(
            self.config
        )

        items: list[NationalTeamEtfItem] = []
        for edef in self.config.etfs:
            q = quotes.get(edef.code)
            if q is None:
                warnings.append(f"未获取到 {edef.name}({edef.code}) 实时行情，已跳过")
                continue
            item = _evaluate_single_etf(
                edef=edef,
                quote=q,
                daily_bars=daily_bars.get(edef.code, []),
                minute_bars=minute_bars.get(edef.code, []),
                share_map=daily_shares.get(edef.code, {}),
                holder=holder_meta.get(edef.code, EtfHolderMeta(code=edef.code)),
                vol_spike_ratio=self.config.settings.vol_spike_ratio,
                tail_vol_ratio_pct=self.config.settings.tail_vol_ratio_pct,
            )
            items.append(item)

        # Build camp summaries (large_cap vs small_growth)
        camps: list[CampSummary] = []
        for camp_key in ("large_cap", "small_growth"):
            grp = [x for x in items if x.camp == camp_key]
            if not grp:
                continue
            camps.append(
                CampSummary(
                    camp=camp_key,
                    camp_label=CAMP_LABELS[camp_key],
                    etf_count=len(grp),
                    total_scale_yi=round(sum(x.scale_yi for x in grp), 1),
                    total_amount_yi=round(sum(x.amount_yi for x in grp), 1),
                    avg_vol_ratio_20d=round(sum(x.vol_ratio_20d for x in grp) / len(grp), 2),
                    avg_pct_chg=round(sum(x.pct_chg for x in grp) / len(grp), 2),
                    flow_1d_yi=round(sum(x.est_flow_1d_yi for x in grp), 2),
                    flow_5d_yi=round(sum(x.est_flow_5d_yi for x in grp), 2),
                    flow_10d_yi=round(sum(x.est_flow_10d_yi for x in grp), 2),
                    since_quarter_flow_yi=round(sum(x.since_quarter_est_flow_yi for x in grp), 1),
                    anomaly_count=sum(1 for x in grp if x.intraday_signal != "常规运行"),
                )
            )

        # Aggregate daily net flow timeline (skip first anchor date where delta=0)
        date_buckets: dict[str, dict[str, float]] = {}
        for x in items:
            for pt in x.daily_share_series[1:]:
                b = date_buckets.setdefault(pt.date, {"total": 0.0, "large": 0.0, "small": 0.0, "cnt": 0.0})
                b["total"] += pt.est_flow_yi
                if x.camp == "large_cap":
                    b["large"] += pt.est_flow_yi
                else:
                    b["small"] += pt.est_flow_yi
                b["cnt"] += 1.0

        agg_series: list[DailyAggregateFlow] = []
        running_cum = 0.0
        for d in sorted(date_buckets.keys())[-10:]:
            b = date_buckets[d]
            running_cum = round(running_cum + b["total"], 2)
            agg_series.append(
                DailyAggregateFlow(
                    date=d,
                    total_flow_yi=round(b["total"], 2),
                    large_cap_flow_yi=round(b["large"], 2),
                    small_growth_flow_yi=round(b["small"], 2),
                    cum_flow_yi=running_cum,
                    etf_count=int(b["cnt"]),
                )
            )

        total_scale = round(sum(x.scale_yi for x in items), 1)
        total_amount = round(sum(x.amount_yi for x in items), 1)
        total_flow_1d = round(sum(x.est_flow_1d_yi for x in items), 2)
        total_flow_5d = round(sum(x.est_flow_5d_yi for x in items), 2)
        total_flow_10d = round(sum(x.est_flow_10d_yi for x in items), 2)
        total_since_q = round(sum(x.since_quarter_est_flow_yi for x in items), 1)
        avg_vol_ratio = round(sum(x.vol_ratio_20d for x in items) / max(len(items), 1), 2)

        latest_share_dates = [x.latest_share_date for x in items if x.latest_share_date]
        latest_share_date = max(latest_share_dates) if latest_share_dates else trade_date

        support_etfs = [x for x in items if x.intraday_signal in ("疑似尾盘护盘", "疑似盘中放量吸筹")]
        sell_etfs = [x for x in items if x.intraday_signal == "疑似高位放量派发"]
        anomaly_names = [f"{x.name}({x.intraday_signal})" for x in support_etfs + sell_etfs]

        # Compute Stance Score (-100 to +100)
        score = 0.0
        score += max(-38.0, min(38.0, total_flow_1d * 0.45))
        score += max(-40.0, min(40.0, total_flow_5d * 0.25))
        score += min(22.0, len(support_etfs) * 6.5)
        score -= min(22.0, len(sell_etfs) * 7.5)
        if avg_vol_ratio >= 1.5 and total_flow_1d >= 0:
            score += 6.0
        stance_score = round(max(-100.0, min(100.0, score)), 1)

        if stance_score >= 38.0:
            stance_label = "强力护盘增持"
        elif stance_score >= 12.0:
            stance_label = "温和托底吸筹"
        elif stance_score <= -38.0:
            stance_label = "明显撤离减仓"
        elif stance_score <= -12.0:
            stance_label = "逢高减持降温"
        else:
            stance_label = "中性观望维持"

        # Style bias diagnosis (Large Cap vs Small/Growth)
        large_camp = next((c for c in camps if c.camp == "large_cap"), None)
        small_camp = next((c for c in camps if c.camp == "small_growth"), None)
        lc_5d = large_camp.flow_5d_yi if large_camp else 0.0
        sg_5d = small_camp.flow_5d_yi if small_camp else 0.0

        if lc_5d >= 15.0 and sg_5d >= 8.0:
            style_bias = "全面托底（大小盘齐买）"
        elif lc_5d >= 15.0 and sg_5d < 3.0:
            style_bias = "护权重稳指数（主买300/50，小盘偏分化）"
        elif sg_5d >= 10.0 and lc_5d < 8.0:
            style_bias = "侧重中小盘流动性救援（主买500/1000）"
        elif lc_5d <= -15.0 and sg_5d <= -8.0:
            style_bias = "全面减持降温（宽基同步净赎回）"
        elif lc_5d <= -15.0:
            style_bias = "权重兑现控节奏（300/50净赎回）"
        elif sg_5d <= -10.0:
            style_bias = "中小盘成长兑现（500/1000/创科净赎回）"
        else:
            style_bias = "均衡观望（无明显单边倾斜）"

        # Actionable timing advice linking National Team stance to stock/ETF strategy
        if stance_label == "强力护盘增持":
            timing_advice = (
                f"核心宽基近5日大幅净申购 {total_flow_5d:+.1f} 亿（最新1日 {total_flow_1d:+.1f} 亿），且盘中出现 {len(support_etfs)} 只异常放量托底指纹。"
                f"指数向下空间被国家队托底锁死，可大胆执行「ETF左侧/右侧买点」并提高科技主线龙头仓位至 6–7 成！"
            )
        elif stance_label == "温和托底吸筹":
            timing_advice = (
                f"核心宽基维持温和净流入（近5日 {total_flow_5d:+.1f} 亿），属于震荡筑底/慢牛承接特征。"
                f"建议保持 5 成左右稳健仓位，以回踩 MA5/MA10/分时均价低吸为主，配合「{style_bias}」侧重对应风格标的。"
            )
        elif stance_label == "逢高减持降温":
            timing_advice = (
                f"监测到核心宽基出现持续净赎回（近5日 {total_flow_5d:+.1f} 亿）或高位放量派发迹象，大资金倾向于给市场降温。"
                f"切忌盲目追高连板或 RSI>74 的过热 ETF，建议将总仓位收紧至 3–4 成，逢脉冲分批落袋。"
            )
        elif stance_label == "明显撤离减仓":
            timing_advice = (
                f"核心宽基连续出现大额净赎回（近5日 {total_flow_5d:+.1f} 亿），国家队/大机构阶段性兑现力度较大。"
                f"严控总仓位在 2–3 成以内，严守每只标的止损线，回避高位接力，等待大盘充分缩量企稳后再重启。"
            )
        else:
            timing_advice = (
                f"国家队核心宽基份额与成交均处于常规平稳区（最新1日 {total_flow_1d:+.1f} 亿 / 近5日 {total_flow_5d:+.1f} 亿）。"
                f"此时市场由游资与机构自身主线轮动主导，直接按「个股科技龙头情绪周期」与「ETF波段信号」正常节奏操作即可。"
            )

        # Executive summary notes
        notes: list[str] = [
            f"【国家队姿态：{stance_label}（评分 {stance_score:+.0f}）】核心 12 只控盘宽基 ETF 总实时规模 {total_scale:.0f} 亿，最新官方份额日({latest_share_date})单日估算净申赎 {total_flow_1d:+.1f} 亿，近5日累计 {total_flow_5d:+.1f} 亿，近10日累计 {total_flow_10d:+.1f} 亿。",
            f"【风格拆解：{style_bias}】"
            + (f"大盘蓝筹阵营近5日 {lc_5d:+.1f} 亿（今日均量 {large_camp.avg_vol_ratio_20d:.2f}x）" if large_camp else "")
            + (f" vs 中小盘成长阵营近5日 {sg_5d:+.1f} 亿（今日均量 {small_camp.avg_vol_ratio_20d:.2f}x）。" if small_camp else ""),
        ]
        if anomaly_names:
            notes.append(f"【盘中实时异动指纹】今日监测到 {len(anomaly_names)} 只宽基放量/尾盘异动：" + "、".join(anomaly_names[:5]))
        else:
            notes.append("【盘中实时异动指纹】今日 12 只核心宽基均未触发 1.6x 异常巨量或尾盘突击托盘信号，属于常规市场化波动。")

        # Sort ETFs: large_cap first, then by absolute 5d flow / scale
        items.sort(key=lambda x: (0 if x.camp == "large_cap" else 1, -abs(x.est_flow_5d_yi), -x.scale_yi))

        now_cn = datetime.now(CHINA_TZ)
        report_id = f"nt_{trade_date.replace('-', '')}_{now_cn.strftime('%H%M%S')}"
        sh_tracked = sum(1 for x in items if x.share_history_days >= 2)
        report = NationalTeamReport(
            report_id=report_id,
            generated_at=now_cn.strftime("%Y-%m-%d %H:%M:%S"),
            trade_date=trade_date,
            latest_share_date=latest_share_date,
            data_source=self.provider.source_name,
            stance_score=stance_score,
            stance_label=stance_label,
            style_bias=style_bias,
            timing_advice=timing_advice,
            total_scale_yi=total_scale,
            total_amount_yi=total_amount,
            total_flow_1d_yi=total_flow_1d,
            total_flow_5d_yi=total_flow_5d,
            total_flow_10d_yi=total_flow_10d,
            total_since_quarter_flow_yi=total_since_q,
            avg_vol_ratio_20d=avg_vol_ratio,
            intraday_anomaly_etfs=anomaly_names,
            camps=camps,
            daily_aggregate_series=agg_series,
            etfs=items,
            summary_notes=notes,
            warnings=warnings,
            stats={
                "etf_count": len(items),
                "multi_day_share_tracked": sh_tracked,
                "support_anomaly_count": len(support_etfs),
                "sell_anomaly_count": len(sell_etfs),
                "large_cap_flow_5d_yi": lc_5d,
                "small_growth_flow_5d_yi": sg_5d,
            },
        )

        if save_to_db and self.db is not None:
            self.db.save_national_team_report(report)

        return report
