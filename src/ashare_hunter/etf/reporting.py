from __future__ import annotations

import html
from pathlib import Path

from ashare_hunter.etf.models import EtfCandidate, EtfScanReport


def render_etf_markdown_report(report: EtfScanReport) -> str:
    lines: list[str] = [
        f"# 全市场规模第一 ETF 波段日报 — {report.trade_date}",
        "",
        f"> 生成时间：`{report.generated_at}` | 数据源：`{report.data_source}` | 市场定调：**{report.market_regime or '结构轮动精选'}**（站上MA20占比 `{report.breadth_above_ma20_pct:.0f}%`）| 覆盖板块：`{report.total_sectors}` 个",
        "",
        "## 一、今日核心结论与总仓位建议",
        "",
    ]
    if report.position_advice:
        lines.append(f"- **仓位纪律**：{report.position_advice}")
    for n in report.summary_notes:
        lines.append(f"- {n}")

    if report.focus_picks:
        lines.extend(["", "## 二、TOP 3 多元优选执行焦点", ""])
        for c in report.focus_picks:
            p, m = c.plan, c.metrics
            lines.append(
                f"### {c.sector_name} · {c.name} (`{c.code}`) — `{p.priority_tier}` · **{p.action_verb}**（合规分 {p.win_rate_score:.0f}）"
            )
            lines.append(
                f"- **多周期 & 资金**：{m.weekly_trend} | IOPV折溢价 `{m.premium_pct:+.2f}%` ({m.premium_status}) | "
                f"5日份额净流 `{m.share_flow_5d_yi:+.1f}亿` ({m.share_flow_label or '建档中'})"
            )
            lines.append(f"- **买点 / 止盈 / 止损**：买区 `{p.buy_zone_low:.3f}~{p.buy_zone_high:.3f}` | 止盈一 `{p.take_profit_1:.3f}` | 止损 `{p.stop_loss_price:.3f}` | 盈亏比 `1:{p.risk_reward_ratio:.2f}`")
            lines.append(f"- **强势分支**：{p.strong_branch}")
            lines.append(f"- **回踩分支**：{p.dip_branch}")
            lines.append(f"- **离场红线**：{p.exit_branch}")
            lines.append(f"- **持仓卖出指南**：{p.sell_guidance}")
            lines.append("")

    lines.extend(["", "## 三、可操作波段机会汇总（右侧趋势 + 左侧低吸）", ""])
    actionable = [c for c in report.all_etfs if c.plan.actionable]
    if actionable:
        lines.append(
            "| 板块 | 规模第一 ETF | 实时规模 | 操作指令 | 优先梯队 | 周线结构 | IOPV折溢价 | 5日份额净流 | 现价 | 今日 | 参考买点区间 | 第一止盈 | 止损位 | 盈亏比 | 波段分 |"
        )
        lines.append("| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
        for c in actionable:
            p, m = c.plan, c.metrics
            lines.append(
                f"| **{c.sector_name}** | {c.name} (`{c.code}`) | {c.scale_yi:.0f}亿 | **{p.action_verb}** (`{p.signal_label}`) | `{p.priority_tier}` | "
                f"{m.weekly_trend} | `{m.premium_pct:+.2f}%` | `{m.share_flow_5d_yi:+.1f}亿` | "
                f"{c.price:.3f} | {c.pct_chg:+.2f}% | `{p.buy_zone_low:.3f}~{p.buy_zone_high:.3f}` | `{p.take_profit_1:.3f}` | `{p.stop_loss_price:.3f}` | "
                f"1:{p.risk_reward_ratio:.1f} | **{c.score.swing_score:.1f}** |"
            )

        lines.extend(["", "### 重点 ETF 波段交易计划与量能标准", ""])
        for c in actionable[:10]:
            p, m = c.plan, c.metrics
            peers_str = " / ".join(f"{x.name}({x.scale_yi:.0f}亿)" for x in c.top_peers[:3])
            lines.append(f"#### {c.sector_name} · {c.name} (`{c.code}`) — {p.action_verb} · {p.signal_label}（规模 {c.scale_yi:.1f} 亿 · 第1/{c.peer_count}只）")
            if c.tracking_index:
                lines.append(f"- **跟踪指数**：{c.tracking_index} | 同板块前3对比：{peers_str}")
            lines.append(f"- **仓位建议**：{p.position_hint}")
            lines.append(f"- **操作计划**：{p.action_plan}")
            lines.append(f"- **持仓卖出/移动止盈**：{p.sell_guidance}")
            lines.append(f"- **量能标准**：{p.volume_guide}")
            lines.append(
                f"- **精确价位**：买点 `{p.buy_zone_low:.3f}~{p.buy_zone_high:.3f}` | 加仓支撑 `{p.add_support_price:.3f}` | "
                f"止盈一 `{p.take_profit_1:.3f}` / 止盈二 `{p.take_profit_2:.3f}` | 止损 `{p.stop_loss_price:.3f}` | 估算盈亏比 `1:{p.risk_reward_ratio:.2f}`"
            )
            if c.risk_flags:
                lines.append(f"- **风险提示**：{'；'.join(c.risk_flags)}")
            lines.append("")
    else:
        lines.append("> 今日暂无理想右侧或左侧波段买点，建议保持耐心等待回踩或企稳信号。")
        lines.append("")

    lines.extend([f"## 四、全市场 {report.total_sectors} 板块规模第一 ETF 全景表", ""])
    lines.append("| 类别 | 板块 | 规模第一 ETF | 规模(亿) | 折溢价 | 5日净流 | 周线结构 | 现价 | 今日 | 20日 | 60日分位 | RSI | 4字指令 | 信号 |")
    lines.append("| :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
    for c in report.all_etfs:
        m = c.metrics
        lines.append(
            f"| {c.category} | {c.sector_name} | {c.name}(`{c.code}`) | {c.scale_yi:.0f} | `{m.premium_pct:+.2f}%` | `{m.share_flow_5d_yi:+.1f}亿` | "
            f"{m.weekly_trend} | {c.price:.3f} | {c.pct_chg:+.2f}% | {m.ret_20d_pct:+.1f}% | "
            f"{m.pos_60d_pct:.0f}% | {m.rsi14:.0f} | **{c.plan.action_verb}** | `{c.plan.signal_label}` |"
        )

    lines.extend(["", "---", "*免责声明：本报告基于公开行情、IOPV 净值与交易所份额统计自动生成，仅供个人复盘研究使用，不构成任何投资建议。*"])
    return "\n".join(lines)


def save_etf_markdown_report(report: EtfScanReport, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"etf_{report.trade_date}.md"
    path.write_text(render_etf_markdown_report(report), encoding="utf-8")
    return path


def _daily_svg(series: list[dict[str, float | str]]) -> str:
    if len(series) < 2:
        return ""
    closes = [float(x["c"]) for x in series]
    ma20s = [float(x["m20"]) for x in series]
    vals = closes + ma20s
    lo, hi = min(vals), max(vals)
    span = max(hi - lo, 0.001)
    w, h = 110, 30

    def _pts(arr: list[float]) -> str:
        n = max(len(arr) - 1, 1)
        return " ".join(f"{(i / n) * w:.1f},{h - ((v - lo) / span) * (h - 4) - 2:.1f}" for i, v in enumerate(arr))

    stroke = "#ef4444" if closes[-1] >= closes[0] else "#22c55e"
    return (
        f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
        f'<polyline fill="none" stroke="#e5a93c" stroke-width="1" stroke-dasharray="2,2" points="{_pts(ma20s)}"/>'
        f'<polyline fill="none" stroke="{stroke}" stroke-width="1.5" points="{_pts(closes)}"/>'
        f"</svg>"
    )


def render_etf_html_report(report: EtfScanReport) -> str:
    esc = html.escape
    notes_html = "".join(f"<li>{esc(n)}</li>" for n in report.summary_notes)

    def _row(c: EtfCandidate) -> str:
        m, p = c.metrics, c.plan
        cls = "up" if c.pct_chg > 0 else ("down" if c.pct_chg < 0 else "flat")
        r20_cls = "up" if m.ret_20d_pct > 0 else ("down" if m.ret_20d_pct < 0 else "flat")
        prem_cls = "up" if m.premium_pct >= 1.5 else ("down" if m.premium_pct <= -0.45 else "flat")
        flow_cls = "up" if m.share_flow_5d_yi > 0.5 else ("down" if m.share_flow_5d_yi < -0.5 else "flat")
        return f"""
        <tr>
          <td><strong>{esc(c.sector_name)}</strong><div class="sub">{esc(c.category)}</div></td>
          <td><strong>{esc(c.name)}</strong> <span class="mono">{esc(c.code)}</span><div class="sub">规模 {c.scale_yi:.0f}亿 · 折溢价 <span class="{prem_cls}">{m.premium_pct:+.2f}%</span> · 5日流 <span class="{flow_cls}">{m.share_flow_5d_yi:+.1f}亿</span></div></td>
          <td><span class="tag"><strong>{esc(p.action_verb)}</strong> · {esc(p.signal_label)}</span><div class="sub">{esc(p.priority_tier)} · {esc(m.weekly_trend)}</div></td>
          <td class="mono {cls}">{c.price:.3f}<div class="sub {cls}">{c.pct_chg:+.2f}%</div></td>
          <td>{_daily_svg(m.daily_series)}</td>
          <td class="mono {r20_cls}">{m.ret_20d_pct:+.1f}%<div class="sub">5日 {m.ret_5d_pct:+.1f}%</div></td>
          <td class="mono">{m.pos_60d_pct:.0f}%<div class="sub">RSI {m.rsi14:.0f}</div></td>
          <td class="mono">{p.buy_zone_low:.3f}~{p.buy_zone_high:.3f}<div class="sub">止损 {p.stop_loss_price:.3f}</div></td>
          <td class="mono">{p.take_profit_1:.3f}<div class="sub">盈亏比 1:{p.risk_reward_ratio:.1f}</div></td>
          <td class="mono"><strong>{c.score.swing_score:.1f}</strong><div class="sub">合规 {p.win_rate_score:.0f}</div></td>
        </tr>
        """

    rows_html = "".join(_row(c) for c in report.all_etfs)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>全市场规模第一 ETF 波段日报 · {esc(report.trade_date)}</title>
  <style>
    body {{ margin:0; background:#0b0f14; color:#e6edf5; font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Segoe UI",sans-serif; font-size:13px; }}
    .wrap {{ max-width:1320px; margin:0 auto; padding:24px 20px 44px; }}
    h1 {{ margin:0 0 6px; font-size:21px; }}
    .meta {{ color:#7d8da3; font-size:12px; margin-bottom:16px; }}
    .card {{ background:#121821; border:1px solid #232d3d; border-radius:10px; padding:14px 16px; margin-bottom:16px; }}
    ul {{ margin:0; padding-left:18px; line-height:1.7; color:#cbd5e1; }}
    table {{ width:100%; border-collapse:collapse; min-width:1040px; }}
    th, td {{ text-align:left; padding:9px 10px; border-bottom:1px solid #232d3d; vertical-align:middle; }}
    th {{ color:#7d8da3; font-size:11px; background:#0f141c; }}
    .mono {{ font-family:ui-monospace,Consolas,monospace; font-variant-numeric:tabular-nums; }}
    .sub {{ color:#7d8da3; font-size:11px; margin-top:2px; }}
    .up {{ color:#ef4444; }} .down {{ color:#22c55e; }} .flat {{ color:#7d8da3; }}
    .tag {{ display:inline-block; padding:2px 7px; border-radius:4px; background:#1c2635; border:1px solid #324056; font-size:11px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>全市场规模第一 ETF 波段日报 · {esc(report.trade_date)}</h1>
    <div class="meta">生成时间：{esc(report.generated_at)} · 数据源：{esc(report.data_source)} · 市场定调：{esc(report.market_regime or '结构轮动精选')}（站上MA20占比 {report.breadth_above_ma20_pct:.0f}%）· 共覆盖 {report.total_sectors} 个主流板块</div>
    <div class="card"><ul>{notes_html}</ul></div>
    <div class="card" style="padding:0;overflow-x:auto;">
      <table>
        <thead>
          <tr><th>板块</th><th>规模第一 ETF / 折溢价 / 5日净流</th><th>操作指令 / 梯队 / 周线</th><th>现价 / 今日</th><th>60日趋势 / MA20</th><th>20日 / 5日</th><th>60日分位 / RSI</th><th>参考买点 / 止损</th><th>第一止盈 / 盈亏比</th><th>波段分 / 合规分</th></tr>
        </thead>
        <tbody>{rows_html}</tbody>
      </table>
    </div>
  </div>
</body>
</html>
"""


def save_etf_html_report(report: EtfScanReport, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"etf_{report.trade_date}.html"
    path.write_text(render_etf_html_report(report), encoding="utf-8")
    return path
