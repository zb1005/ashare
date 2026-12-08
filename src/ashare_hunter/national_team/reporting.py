from __future__ import annotations

import html
from pathlib import Path

from ashare_hunter.national_team.models import NationalTeamReport


def render_national_team_markdown(report: NationalTeamReport) -> str:
    lines: list[str] = []
    lines.append(f"# A股「国家队」核心宽基 ETF 动向追踪报告（{report.trade_date}）")
    lines.append("")
    lines.append(
        f"> 生成时间：`{report.generated_at}` | 官方份额基准日：`{report.latest_share_date}` | "
        f"综合姿态：**{report.stance_label}**（评分 `{report.stance_score:+.0f}`）| "
        f"预估仓位：**{report.est_position_ratio_pct:.1f}%**（剩余弹药 `{report.remaining_ammo_pct:.1f}%`）| 风格偏向：**{report.style_bias}**"
    )
    lines.append("")
    lines.append("## 一、核心结论、仓位占比与择时建议")
    lines.append(
        f"- **国家队预估总仓位占比**：`{report.est_position_ratio_pct:.1f}%`"
        f"（较上日 `{report.est_position_delta_1d_pct:+.1f}%`，近10日 `{report.est_position_delta_10d_pct:+.1f}%`，"
        f"大盘蓝筹 `{report.large_cap_position_pct:.1f}%` / 中小盘成长 `{report.small_growth_position_pct:.1f}%`，"
        f"对应历史满仓容量约 `{report.est_peak_capacity_yi:.0f}` 亿元，剩余潜在增持空间 `{report.remaining_ammo_pct:.1f}%`）。"
    )
    if report.position_formula_note:
        lines.append(f"- **仓位估算口径**：{report.position_formula_note}")
    for note in report.summary_notes:
        lines.append(f"- {note}")
    lines.append(f"- **实战择时建议**：{report.timing_advice}")
    lines.append("")

    if report.camps:
        lines.append("## 二、大小盘阵营资金流向与仓位对比")
        lines.append("| 阵营 | 标的数 | 预估仓位 | 合计规模(亿) | 今日成交(亿) | 20日均量比 | 1日净申赎(亿) | 5日净申赎(亿) | 10日净申赎(亿) | 较季末估算(亿) |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for c in report.camps:
            lines.append(
                f"| **{c.camp_label}** | {c.etf_count} | **{c.est_position_pct:.1f}%** | {c.total_scale_yi:.0f} | {c.total_amount_yi:.1f} | "
                f"{c.avg_vol_ratio_20d:.2f}x | {c.flow_1d_yi:+.1f} | {c.flow_5d_yi:+.1f} | "
                f"{c.flow_10d_yi:+.1f} | {c.since_quarter_flow_yi:+.1f} |"
            )
        lines.append("")

    lines.append("## 三、12大国家队核心控盘宽基 ETF 明细")
    lines.append("| 代码 | 名称 | 阵营/指数 | 预估仓位(峰值份) | 机构占比 | 实时规模(亿) | 1日估算净流(亿) | 5日估算净流(亿) | 较季末份额(亿份) | 今日成交(均量比) | 尾盘30分占比 | 盘中指纹 | 持仓趋势 |")
    lines.append("| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |")
    for e in report.etfs:
        inst_str = f"{e.inst_hold_pct:.1f}%" if e.inst_hold_pct > 0 else "-"
        tail_str = f"{e.tail_30m_vol_pct:.1f}%({e.tail_30m_lift_pct:+.2f}%)" if e.tail_30m_vol_pct > 0 else "-"
        pos_str = f"{e.est_position_pct:.1f}%({e.peak_shares_yi:.0f}亿)" if e.peak_shares_yi > 0 else "-"
        lines.append(
            f"| `{e.code}` | **{e.name}** | {e.index_group} | {pos_str} | {inst_str} | {e.scale_yi:.0f} | "
            f"{e.est_flow_1d_yi:+.1f} | {e.est_flow_5d_yi:+.1f} | {e.since_quarter_delta_shares_yi:+.1f} | "
            f"{e.amount_yi:.1f}({e.vol_ratio_20d:.2f}x) | {tail_str} | {e.intraday_signal} | **{e.position_trend}** |"
        )
    lines.append("")
    lines.append("---")
    lines.append("*免责声明：交易所 ETF 每日份额为 T+1 日公开披露，净申赎估算、预估仓位占比与盘中量价指纹仅供市场结构观察，不构成任何投资建议。*")
    return "\n".join(lines)


def render_national_team_html(report: NationalTeamReport) -> str:
    def _e(v: object) -> str:
        return html.escape(str(v))

    def _cls(v: float) -> str:
        return "up" if v > 0 else ("down" if v < 0 else "flat")

    rows = []
    for e in report.etfs:
        rows.append(
            f"<tr>"
            f"<td><code>{_e(e.code)}</code></td>"
            f"<td><strong>{_e(e.name)}</strong><div class='sub'>{_e(e.index_group)} · {_e(e.control_tier)}</div></td>"
            f"<td><strong>{e.est_position_pct:.1f}%</strong><div class='sub'>峰值 {e.peak_shares_yi:.1f}亿份</div></td>"
            f"<td>{e.inst_hold_pct:.1f}%</td>"
            f"<td>{e.scale_yi:.0f}亿</td>"
            f"<td class='{_cls(e.est_flow_1d_yi)}'>{e.est_flow_1d_yi:+.1f}亿</td>"
            f"<td class='{_cls(e.est_flow_5d_yi)}'>{e.est_flow_5d_yi:+.1f}亿</td>"
            f"<td class='{_cls(e.since_quarter_delta_shares_yi)}'>{e.since_quarter_delta_shares_yi:+.1f}亿份</td>"
            f"<td>{e.amount_yi:.1f}亿 ({e.vol_ratio_20d:.2f}x)</td>"
            f"<td>{_e(e.intraday_signal)}</td>"
            f"<td><strong>{_e(e.position_trend)}</strong></td>"
            f"</tr>"
        )

    notes_html = "".join(f"<li>{_e(n)}</li>" for n in report.summary_notes)
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8" />
<title>A股国家队宽基ETF动向追踪 - {_e(report.trade_date)}</title>
<style>
body{{background:#0b0f14;color:#e6edf3;font-family:-apple-system,"Microsoft YaHei",sans-serif;margin:0;padding:24px;}}
.wrap{{max-width:1320px;margin:0 auto;}}
.card{{background:#121821;border:1px solid #223041;border-radius:10px;padding:18px;margin-bottom:16px;}}
.up{{color:#ef4444;font-weight:700;}} .down{{color:#22c55e;font-weight:700;}} .flat{{color:#94a3b8;}}
.sub{{color:#8b9bb0;font-size:12px;}}
table{{width:100%;border-collapse:collapse;font-size:13px;}}
th,td{{padding:9px 10px;border-bottom:1px solid #1e2938;text-align:left;}}
th{{color:#8b9bb0;background:#0f141c;}}
</style></head><body><div class="wrap">
<div class="card">
  <h1 style="margin:0 0 8px;">A股「国家队」核心宽基 ETF 动向追踪（{_e(report.trade_date)}）</h1>
  <div class="sub">综合姿态：<strong>{_e(report.stance_label)}</strong>（{report.stance_score:+.0f}） · 预估总仓位：<strong>{report.est_position_ratio_pct:.1f}%</strong>（大盘 {report.large_cap_position_pct:.1f}% / 中小盘 {report.small_growth_position_pct:.1f}% · 剩余弹药 {report.remaining_ammo_pct:.1f}%） · 风格偏向：{_e(report.style_bias)} · 最新官方份额日：{_e(report.latest_share_date)}</div>
  <ul style="line-height:1.7;">{notes_html}</ul>
  <p style="background:#0b0f14;padding:10px 12px;border-radius:6px;border:1px solid #223041;"><strong>择时建议：</strong>{_e(report.timing_advice)}</p>
</div>
<div class="card">
  <h2 style="margin:0 0 12px;font-size:16px;">12 大国家队核心控盘宽基 ETF 明细</h2>
  <table><thead><tr><th>代码</th><th>名称</th><th>预估仓位</th><th>机构占比</th><th>实时规模</th><th>1日净流</th><th>5日净流</th><th>较季末份额</th><th>今日成交(均量比)</th><th>盘中指纹</th><th>持仓趋势</th></tr></thead>
  <tbody>{''.join(rows)}</tbody></table>
</div>
</div></body></html>"""


def save_national_team_markdown(report: NationalTeamReport, reports_dir: Path) -> Path:
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"national_team_{report.trade_date}.md"
    path.write_text(render_national_team_markdown(report), encoding="utf-8")
    return path


def save_national_team_html(report: NationalTeamReport, reports_dir: Path) -> Path:
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"national_team_{report.trade_date}.html"
    path.write_text(render_national_team_html(report), encoding="utf-8")
    return path
