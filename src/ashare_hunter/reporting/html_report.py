from __future__ import annotations

import html
from pathlib import Path

from ashare_hunter.models import ScanReport, SessionType, StockCandidate


def _sparkline_svg(points: list[dict[str, float | str]]) -> str:
    if len(points) < 2:
        return '<span class="muted">暂无分时</span>'
    prices = [float(p["p"]) for p in points]
    vwaps = [float(p["v"]) for p in points]
    all_vals = prices + vwaps
    lo, hi = min(all_vals), max(all_vals)
    span = max(hi - lo, 0.01)
    w, h = 112, 30

    def _coords(arr: list[float]) -> str:
        pts = []
        n = len(arr) - 1
        for i, val in enumerate(arr):
            x = (i / max(n, 1)) * w
            y = h - ((val - lo) / span) * (h - 4) - 2
            pts.append(f"{x:.1f},{y:.1f}")
        return " ".join(pts)

    up = prices[-1] >= prices[0]
    stroke = "#ef4444" if up else "#10b981"
    return (
        f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" aria-label="分时走势">'
        f'<polyline fill="none" stroke="#eab308" stroke-width="1" stroke-dasharray="2,2" points="{_coords(vwaps)}"/>'
        f'<polyline fill="none" stroke="{stroke}" stroke-width="1.6" points="{_coords(prices)}"/>'
        f"</svg>"
    )


def _render_candidate_card(c: StockCandidate) -> str:
    esc = html.escape
    pct_cls = "up" if c.pct_chg > 0 else ("down" if c.pct_chg < 0 else "flat")
    pop_badge = f"东财人气 #{c.popularity_rank}" if c.popularity_rank else "大资金关注"
    board_badge = (
        f"{c.limit_up_days}连板"
        if c.limit_up_days > 0
        else ("盘中炸板" if c.is_broken_limit else (f"休整(近5日{c.max_lbc_5d}板)" if c.max_lbc_5d >= 2 else c.board_label))
    )
    concepts_html = "".join(f'<span class="chip">{esc(x)}</span>' for x in c.matched_concepts[:6])
    reasons_html = "".join(f"<li>{esc(r)}</li>" for r in c.reasons)
    risks_html = "".join(f'<li class="risk-item">{esc(r)}</li>' for r in c.risk_flags)
    kl = c.key_levels
    spark = _sparkline_svg(c.tech.intraday_points)

    return f"""
    <article class="pick-card" data-theme="{esc(c.primary_theme_id)}" data-role="{esc(c.leader_role)}">
      <div class="pick-head">
        <div>
          <div class="pick-title">
            <span class="stock-name">{esc(c.name)}</span>
            <span class="stock-code">{esc(c.code)}</span>
            <span class="badge role">{esc(c.leader_role)}</span>
            <span class="badge strat">{esc(c.buy_strategy)}</span>
          </div>
          <div class="pick-meta">
            <span>{esc(c.primary_theme_name)}</span> · <span>{esc(board_badge)}</span> · <span>{esc(pop_badge)}</span>
          </div>
        </div>
        <div class="pick-price-box">
          <div class="price-main {pct_cls}">{c.price:.2f} <span>{c.pct_chg:+.2f}%</span></div>
          <div class="spark-wrap">{spark}</div>
        </div>
      </div>

      <div class="metrics-strip">
        <div><label>综合分</label><strong>{c.score.composite_score:.1f}</strong></div>
        <div><label>龙头底蕴</label><strong>{c.score.dragon_status_score:.1f}</strong></div>
        <div><label>人气分</label><strong>{c.score.popularity_score:.1f}</strong></div>
        <div><label>领涨分</label><strong>{c.score.rally_score:.1f}</strong></div>
        <div><label>成交额</label><strong>{c.amount_yi:.1f}亿</strong></div>
        <div><label>换手率</label><strong>{c.turnover_pct:.1f}%</strong></div>
        <div><label>量比</label><strong>{c.volume_ratio:.2f}</strong></div>
        <div><label>5日乖离</label><strong>{c.tech.bias_ma5_pct:+.1f}%</strong></div>
      </div>

      <div class="chips-row">{concepts_html}</div>
      <p class="action-plan"><strong>操作剧本：</strong>{esc(c.action_plan)}</p>
      <p class="action-plan" style="font-size:13px;color:#cbd5e1;">
        <strong>量能诊断（{esc(c.volume_profile.volume_grade)}）：</strong>
        昨日 {c.volume_profile.vol_ratio_prev1d:.2f}x · 5日 {c.volume_profile.vol_ratio_5d:.2f}x · 早盘30分 {c.volume_profile.first_30m_amount_yi:.2f}亿({c.volume_profile.first_30m_share_pct:.0f}%) · 进攻量占比 {c.volume_profile.up_vol_ratio_pct:.0f}%。
        {esc(c.volume_profile.volume_guide)}
      </p>
      <div class="levels-bar">
        <span>分时均价 <b>{kl.support_vwap:.2f}</b></span>
        <span>MA5 <b>{kl.support_ma5:.2f}</b></span>
        <span>MA10 <b>{kl.support_ma10:.2f}</b></span>
        <span>压力位 <b>{kl.resistance_high:.2f}</b></span>
        <span>止损参考 <b>{kl.stop_loss_ref:.2f}</b></span>
      </div>
      <div class="two-col">
        <ul>{reasons_html or "<li>符合科技主线与量化评分阈值</li>"}</ul>
        <ul>{risks_html or '<li class="ok-item">无显著技术面/流动性风险红旗</li>'}</ul>
      </div>
    </article>
    """


def render_html_report(report: ScanReport) -> str:
    """Render a standalone, self-contained HTML review report shareable offline."""
    esc = html.escape
    horizon = (
        "早盘 9:30–10:00 开盘竞价承接计划"
        if report.session == SessionType.AUCTION
        else (
            "下午 13:00–15:00 实操候选"
            if report.session == SessionType.MIDDAY
            else ("14:30–14:55 尾盘 T+1 确认先手" if report.session == SessionType.TAIL else "次日竞价 / 盘中交易计划")
        )
    )

    indices_html = "".join(
        f'<div class="idx-pill"><span class="idx-name">{esc(ix.name)}</span>'
        f'<strong class="{"up" if ix.pct_chg > 0 else ("down" if ix.pct_chg < 0 else "flat")}">'
        f'{ix.price:.2f} ({ix.pct_chg:+.2f}%)</strong></div>'
        for ix in report.indices
    )

    themes_html = "".join(
        f"""
        <div class="theme-card {'mainline' if t.is_mainline else ''}">
          <div class="theme-top">
            <span class="theme-name">{esc(t.theme_name)}</span>
            <span class="theme-score">{t.heat_score:.1f}</span>
          </div>
          <div class="theme-bar"><div style="width:{min(100.0, t.heat_score):.1f}%"></div></div>
          <div class="theme-stats">涨停 {t.zt_count} · 强势 {t.strong_count} · 均涨 {t.avg_pct_chg:+.2f}% · 成交 {t.total_amount_yi:.0f}亿</div>
          <div class="theme-reps">{esc(' / '.join(t.top_stocks[:3]) or '暂无活跃标的')}</div>
        </div>
        """
        for t in report.themes
    )

    picks_html = "".join(_render_candidate_card(c) for c in report.buyable_picks)
    if not picks_html:
        picks_html = '<div class="empty-box">当前风控与主线过滤下无符合标准的精选可买入标的，建议控制仓位等待情绪修复。</div>'

    benchmarks_html = "".join(
        f"""
        <tr>
          <td><strong>{esc(b.name)}</strong> <span class="muted">{esc(b.code)}</span></td>
          <td>{esc(b.primary_theme_name)}</td>
          <td>{b.limit_up_days}连板</td>
          <td>{b.seal_amount_yi:.2f}亿</td>
          <td>{b.turnover_pct:.1f}%</td>
          <td>{esc(b.unbuyable_reason)}</td>
        </tr>
        """
        for b in report.benchmarks
    )

    notes_html = "".join(f"<li>{esc(n)}</li>" for n in report.summary_notes)
    s = report.sentiment

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>A股科技龙头复盘 · {esc(report.trade_date)} {esc(report.session_label)}</title>
  <style>
    :root {{
      --bg: #0b0f14; --surface: #121821; --surface-2: #18202c; --border: #253041;
      --text: #e6edf5; --muted: #8b9bb0; --up: #ef4444; --down: #10b981;
      --amber: #f59e0b; --accent: #38bdf8;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; background: var(--bg); color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Noto Sans SC", "Segoe UI", sans-serif;
      font-size: 14px; line-height: 1.55;
    }}
    .wrap {{ max-width: 1180px; margin: 0 auto; padding: 24px 20px 48px; }}
    header {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end;
      gap: 16px; border-bottom: 1px solid var(--border); padding-bottom: 16px; margin-bottom: 20px;
    }}
    h1 {{ margin: 0; font-size: 22px; letter-spacing: -0.02em; }}
    .sub {{ color: var(--muted); font-size: 12px; margin-top: 4px; }}
    .idx-bar {{ display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 18px; }}
    .idx-pill {{
      background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
      padding: 8px 12px; display: flex; gap: 8px; align-items: baseline; font-variant-numeric: tabular-nums;
    }}
    .idx-name {{ color: var(--muted); font-size: 12px; }}
    .up {{ color: var(--up); }} .down {{ color: var(--down); }} .flat {{ color: var(--muted); }}
    .muted {{ color: var(--muted); }}
    .panel {{
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
      padding: 16px 18px; margin-bottom: 18px;
    }}
    .panel h2 {{ margin: 0 0 12px; font-size: 15px; letter-spacing: 0.01em; }}
    .mood-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-bottom: 12px; }}
    .stat-box {{ background: var(--surface-2); border-radius: 8px; padding: 10px 12px; }}
    .stat-box label {{ display: block; color: var(--muted); font-size: 12px; }}
    .stat-box strong {{ font-size: 18px; font-variant-numeric: tabular-nums; }}
    .notes {{ margin: 8px 0 0; padding-left: 18px; color: #cbd5e1; }}
    .theme-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; }}
    .theme-card {{ background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px; padding: 12px 14px; }}
    .theme-card.mainline {{ border-color: #ef444480; }}
    .theme-top {{ display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 6px; }}
    .theme-name {{ font-weight: 600; }}
    .theme-score {{ font-weight: 700; color: var(--amber); font-variant-numeric: tabular-nums; }}
    .theme-bar {{ height: 5px; background: #263244; border-radius: 99px; overflow: hidden; margin-bottom: 8px; }}
    .theme-bar > div {{ height: 100%; background: linear-gradient(90deg, #f59e0b, #ef4444); }}
    .theme-stats, .theme-reps {{ font-size: 12px; color: var(--muted); }}
    .theme-reps {{ margin-top: 4px; color: #cbd5e1; }}
    .pick-card {{
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
      padding: 16px 18px; margin-bottom: 14px;
    }}
    .pick-head {{ display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; align-items: center; }}
    .pick-title {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
    .stock-name {{ font-size: 17px; font-weight: 700; }}
    .stock-code {{ color: var(--muted); font-family: ui-monospace, monospace; font-size: 13px; }}
    .badge {{ font-size: 11px; padding: 2px 8px; border-radius: 99px; font-weight: 600; }}
    .badge.role {{ background: #ef444424; color: #fca5a5; }}
    .badge.strat {{ background: #38bdf822; color: #7dd3fc; }}
    .pick-meta {{ font-size: 12px; color: var(--muted); margin-top: 4px; }}
    .pick-price-box {{ text-align: right; }}
    .price-main {{ font-size: 18px; font-weight: 700; font-variant-numeric: tabular-nums; }}
    .price-main span {{ font-size: 14px; margin-left: 4px; }}
    .metrics-strip {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(96px, 1fr)); gap: 8px;
      background: var(--surface-2); border-radius: 8px; padding: 10px 12px; margin: 12px 0;
    }}
    .metrics-strip label {{ display: block; font-size: 11px; color: var(--muted); }}
    .metrics-strip strong {{ font-size: 14px; font-variant-numeric: tabular-nums; }}
    .chips-row {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }}
    .chip {{ background: #1e293b; color: #cbd5e1; border-radius: 6px; padding: 2px 8px; font-size: 12px; }}
    .action-plan {{ margin: 8px 0; color: #e2e8f0; }}
    .levels-bar {{
      display: flex; flex-wrap: wrap; gap: 14px; font-size: 12px; color: var(--muted);
      padding: 8px 10px; background: #0f151e; border-radius: 6px; font-variant-numeric: tabular-nums;
    }}
    .levels-bar b {{ color: var(--text); }}
    .two-col {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 12px; margin-top: 10px; }}
    .two-col ul {{ margin: 0; padding-left: 18px; font-size: 13px; color: #cbd5e1; }}
    .risk-item {{ color: #fbbf24; }}
    .ok-item {{ color: #34d399; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); }}
    th {{ color: var(--muted); font-weight: 600; }}
    .empty-box {{ padding: 24px; text-align: center; color: var(--muted); background: var(--surface-2); border-radius: 8px; }}
    footer {{ margin-top: 28px; color: var(--muted); font-size: 12px; text-align: center; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1>A股科技主线龙头复盘 · {esc(report.trade_date)} {esc(report.session_label)}</h1>
        <div class="sub">聚焦 AI人工智能 / 国产替代 / 华为生态 / 泛科技 · {esc(horizon)}</div>
      </div>
      <div class="sub">生成时间：{esc(report.generated_at)} · 数据源：{esc(report.data_source)}</div>
    </header>

    <div class="idx-bar">{indices_html}</div>

    <section class="panel">
      <h2>市场情绪周期与操作策略</h2>
      <div class="mood-grid">
        <div class="stat-box"><label>情绪评分 / 阶段</label><strong>{s.score:.1f} · {esc(s.stage)}</strong></div>
        <div class="stat-box"><label>涨停 / 跌停</label><strong><span class="up">{s.zt_count}</span> / <span class="down">{s.dt_count}</span></strong></div>
        <div class="stat-box"><label>炸板数 / 炸板率</label><strong>{s.zb_count} ({s.broken_rate_pct:.1f}%)</strong></div>
        <div class="stat-box"><label>最高连板高度</label><strong>{s.max_lbc} 板</strong></div>
        <div class="stat-box"><label>昨涨停今日溢价</label><strong class="{'up' if s.yzt_avg_premium_pct >= 0 else 'down'}">{s.yzt_avg_premium_pct:+.2f}%</strong></div>
      </div>
      <ul class="notes">{notes_html}</ul>
    </section>

    <section class="panel">
      <h2>科技主线热力雷达</h2>
      <div class="theme-grid">{themes_html}</div>
    </section>

    <section>
      <h2 style="font-size:16px;margin:18px 0 12px;">精选可买入核心龙头（共 {len(report.buyable_picks)} 只）</h2>
      {picks_html}
    </section>

    {"" if not benchmarks_html else f'''
    <section class="panel">
      <h2>板块情绪风向标（一字板/封死买不到，仅作情绪锚定）</h2>
      <div style="overflow-x:auto;">
        <table>
          <thead><tr><th>标的</th><th>主线题材</th><th>高度</th><th>封单</th><th>换手</th><th>风向标说明</th></tr></thead>
          <tbody>{benchmarks_html}</tbody>
        </table>
      </div>
    </section>
    '''}

    <footer>免责声明：本报告基于公开市场数据与量化模型自动生成，仅供个人复盘研究使用，不构成任何投资建议。</footer>
  </div>
</body>
</html>
"""


def save_html_report(report: ScanReport, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{report.trade_date}_{report.session.value}.html"
    path = output_dir / filename
    path.write_text(render_html_report(report), encoding="utf-8")
    return path
