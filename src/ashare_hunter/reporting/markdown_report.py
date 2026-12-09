from __future__ import annotations

from pathlib import Path

from ashare_hunter.models import ScanReport, SessionType, StockCandidate


def _fmt_stock_row(idx: int, s: StockCandidate) -> str:
    pop_str = f"#{s.popularity_rank}" if s.popularity_rank else "-"
    board_tag = (
        f"{s.limit_up_days}板"
        if s.limit_up_days > 0
        else ("炸板" if s.is_broken_limit else (f"5日{s.max_lbc_5d}板" if s.max_lbc_5d >= 2 else "-"))
    )
    return (
        f"| {idx} | **{s.name}** (`{s.code}`) | {s.board_label} | {s.primary_theme_name} | "
        f"**{s.leader_role}** | `{s.buy_strategy}` | {s.price:.2f} | **{s.pct_chg:+.2f}%** | "
        f"{s.amount_yi:.1f}亿 | {s.turnover_pct:.1f}% | {pop_str} | {board_tag} | "
        f"**{s.score.composite_score:.1f}** (底{s.score.dragon_status_score:.0f}/人{s.score.popularity_score:.0f}/领{s.score.rally_score:.0f}) |"
    )


def render_markdown_report(report: ScanReport) -> str:
    """Render a structured A-share auction, midday, or post-close review briefing in Markdown."""
    horizon = (
        "09:30 开盘前 15 分钟竞价抢筹/弱转强执行"
        if report.session == SessionType.AUCTION
        else (
            "下午 13:00–15:00 实操候选"
            if report.session == SessionType.MIDDAY
            else ("14:30–14:55 尾盘 T+1 确认先手" if report.session == SessionType.TAIL else "次日竞价 / 盘中交易计划")
        )
    )
    lines: list[str] = [
        f"# A股科技主线龙头复盘报告 — {report.trade_date} {report.session_label}",
        "",
        f"> 生成时间：`{report.generated_at}` | 数据源：`{report.data_source}` | 报告编号：`{report.report_id}`",
        "",
        "## 一、核心结论与策略定调",
        "",
    ]
    for note in report.summary_notes:
        lines.append(f"- {note}")

    lines.extend(["", "## 二、市场情绪周期与指数概览", ""])
    s = report.sentiment
    lines.append(f"- **情绪评分**：**{s.score:.1f} / 100**（**{s.stage}**）")
    lines.append(f"- **仓位建议**：{s.position_advice}")
    lines.append(f"- **盘面明细**：{s.summary}")
    if report.indices:
        idx_str = " | ".join(
            f"{ix.name} `{ix.price:.2f}` (**{ix.pct_chg:+.2f}%**, {ix.amount_yi:.0f}亿)"
            for ix in report.indices
        )
        lines.append(f"- **核心指数**：{idx_str}")

    lines.extend(["", "## 三、科技主线热力 × 题材宏观可靠性雷达", ""])
    if report.macro_backdrop_summary:
        lines.append(f"> 🌍 **当前宏观顺逆风定调**：{report.macro_backdrop_summary}")
        lines.append("")
    lines.append("| 科技主线 | 热度分 | 宏观可靠性 | 状态 | 涨停数 | 强势股(≥5%) | 平均涨幅 | 共进真龙梯队 / 代表标的 |")
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |")
    for t in report.themes:
        flag = "主线共振" if t.is_mainline else "轮动跟踪"
        reps = " / ".join(t.core_dragon_names[:4]) if t.core_dragon_names else ("、".join(t.top_stocks[:3]) if t.top_stocks else "-")
        lines.append(
            f"| **{t.theme_name}** | **{t.heat_score:.1f}** | {t.reliability_grade} ({t.reliability_score:.0f}) | {flag} | {t.zt_count} | {t.strong_count} | "
            f"{t.avg_pct_chg:+.2f}% | {reps} |"
        )

    if report.core_dragons:
        lines.extend(["", "## 三（续）、👑 靠谱主线共进真龙池与专属上车路线图（能买龙就买龙）", ""])
        for i, cd in enumerate(report.core_dragons[:12], 1):
            lines.append(
                f"{i}. **{cd.name}** (`{cd.code}`) — `{cd.dragon_buy_tier or cd.unified_identity}` | "
                f"{cd.primary_theme_name} · `{cd.supply_chain_tag or '泛科技链'}` {cd.theme_reliability_label} | "
                f"共识 **{cd.score.dragon_status_score:.1f}** | 现价 `{cd.price:.2f}` ({cd.pct_chg:+.2f}%) | `{cd.intraday_status}`"
            )
            if cd.why_not_buy_now:
                lines.append(f"   - ⏳ **为什么此刻不买**：{cd.why_not_buy_now}")
            if cd.dragon_roadmap:
                lines.append(f"   - 🗺️ **真龙上车路线图**：{cd.dragon_roadmap}")

    lines.extend(["", f"## 四、精选可买入核心标的（{horizon}）", ""])
    if report.buyable_picks:
        lines.append(
            "| # | 标的 | 板块 | 主线题材 | 龙头角色 | 买点策略 | 现价 | 涨幅 | 成交额 | 换手 | 东财人气 | 连板 | 综合分(人气/领涨) |"
        )
        lines.append("| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
        for idx, cand in enumerate(report.buyable_picks, 1):
            lines.append(_fmt_stock_row(idx, cand))

        lines.extend(["", "### 重点标的精确执行卡与 9 维风控拆解", ""])
        for cand in report.buyable_picks[:8]:
            kl = cand.key_levels
            tr = cand.tradeability
            pb = cand.execution_playbook
            lines.append(
                f"#### {cand.name} (`{cand.code}`) — 【{cand.dragon_buy_tier or pb.priority_tier} · {tr.verdict} {tr.win_rate_score:.0f}分】{cand.leader_role} · {cand.buy_strategy}（共识 {cand.score.dragon_status_score:.1f} / 综合 {cand.score.composite_score:.1f}）"
            )
            if cand.dragon_roadmap:
                lines.append(f"- **🗺️ 真龙上车路线图**：{cand.dragon_roadmap}")
            if cand.supply_chain_tag:
                lines.append(f"- **🌍 产业链可靠性**：`{cand.supply_chain_tag}` · {cand.theme_reliability_label} ({cand.theme_reliability_score:.0f}分) — {cand.theme_reliability_note}")
            lines.append(
                f"- **能否做体检**：**{tr.verdict}**（{tr.position_cap}）| 监管红线：`{tr.regulation_risk}`（10日指数偏离 `{tr.dev_10d_pct:+.1f}%` / 余 `{tr.headroom_to_100_pct:.1f}%`）| 高度：{tr.height_status}"
            )
            if tr.landmine_flags:
                lines.append(f"- **公告正文排雷警示**：`{'` / `'.join(tr.landmine_flags)}`")
            lines.append(
                f"- **精确执行区间**：买入区 **`{pb.buy_zone_low:.2f} ~ {pb.buy_zone_high:.2f} 元`** | 第一止盈 **`{pb.take_profit_price:.2f}`** | 硬止损铁律 **`{pb.hard_stop_price:.2f}`** | {pb.position_split}"
            )
            lines.append(f"  - 🟢 **强势达标剧本**：{pb.open_strong_branch}")
            lines.append(f"  - 🟡 **分歧回踩剧本**：{pb.open_normal_branch}")
            lines.append(f"  - 🔴 **直接放弃红线**：{pb.open_abort_branch}")
            lines.append(
                f"- **题材归属**：{cand.primary_theme_name} | 概念：`{' / '.join(cand.matched_concepts[:6])}`"
            )
            if cand.core_logic:
                lines.append(f"- **核心逻辑**：{cand.core_logic}")
            vp = cand.volume_profile
            lines.append(
                f"- **量能诊断**：`{vp.volume_grade}` | 昨日量比 `{vp.vol_ratio_prev1d:.2f}x` | 5日均量比 `{vp.vol_ratio_5d:.2f}x` | "
                f"早盘30分 `{vp.first_30m_amount_yi:.2f}亿` ({vp.first_30m_share_pct:.0f}%) | 进攻量占比 `{vp.up_vol_ratio_pct:.0f}%`"
            )
            if vp.volume_guide:
                lines.append(f"- **量能实操锚**：{vp.volume_guide}")
            if cand.risk_flags:
                lines.append(f"- **风险提示**：{'；'.join(cand.risk_flags)}")
            lines.append("")
    else:
        lines.append("> 当前过滤条件下暂无符合标准的精选可买入标的，建议控制仓位、耐心等待主线分歧转一致。")
        lines.append("")

    # Split Popularity vs Rally Quick Lists
    lines.extend(["## 五、双轨榜：人气龙 vs 领涨龙", ""])
    lines.append("### 人气龙 TOP（辨识度 + 东财人气 + 大资金容量）")
    if report.popularity_leaders:
        for i, c in enumerate(report.popularity_leaders[:6], 1):
            pop_txt = f"东财人气#{c.popularity_rank}" if c.popularity_rank else "大资金活跃"
            lines.append(
                f"{i}. **{c.name}** (`{c.code}`) — 人气分 **{c.score.popularity_score:.1f}** | "
                f"{c.primary_theme_name} | {c.pct_chg:+.2f}% | 成交 {c.amount_yi:.1f}亿 | {pop_txt} | 策略：`{c.buy_strategy}`"
            )
    else:
        lines.append("- 暂无入选标的")

    lines.extend(["", "### 领涨龙 TOP（相对强度 + 分时均线 + 放量突破）"])
    if report.rally_leaders:
        for i, c in enumerate(report.rally_leaders[:6], 1):
            lines.append(
                f"{i}. **{c.name}** (`{c.code}`) — 领涨分 **{c.score.rally_score:.1f}** | "
                f"{c.primary_theme_name} | {c.pct_chg:+.2f}% | 均线偏离 {c.tech.vwap_diff_pct:+.2f}% | "
                f"量比 {c.volume_ratio:.2f} | 策略：`{c.buy_strategy}`"
            )
    else:
        lines.append("- 暂无入选标的")

    if report.benchmarks:
        lines.extend(["", "## 六、板块情绪风向标（一字板/买不到，仅作情绪锚定）", ""])
        for b in report.benchmarks:
            lines.append(
                f"- **{b.name}** (`{b.code}`) | {b.primary_theme_name} | {b.limit_up_days}板 | "
                f"封单 {b.seal_amount_yi:.2f}亿 | 说明：{b.unbuyable_reason}"
            )

    if report.ladder:
        lines.extend(["", "## 七、市场连板梯队（2板及以上）", ""])
        for tier in report.ladder[:6]:
            names = "、".join(
                f"**{x['name']}**[{x['theme']}]" if x["is_tech"] else f"{x['name']}({x['theme']})"
                for x in tier.stocks[:8]
            )
            lines.append(f"- **{tier.boards} 连板**：{names}")

    if report.warnings:
        lines.extend(["", "## 附录：数据采集提示", ""])
        for w in report.warnings:
            lines.append(f"- {w}")

    lines.extend(
        [
            "",
            "---",
            "*免责声明：本报告基于公开行情与量化规则自动生成，仅供个人复盘研究使用，不构成任何投资建议。股市有风险，入市需谨慎。*",
        ]
    )
    return "\n".join(lines)


def save_markdown_report(report: ScanReport, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{report.trade_date}_{report.session.value}.md"
    path = output_dir / filename
    path.write_text(render_markdown_report(report), encoding="utf-8")
    return path
