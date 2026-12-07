from __future__ import annotations

import requests

from ashare_hunter.config import StrategyConfig
from ashare_hunter.models import ScanReport


def _build_digest_text(report: ScanReport) -> str:
    lines = [
        f"【A股科技龙头扫描】{report.trade_date} {report.session_label}",
        f"情绪：{report.sentiment.score:.1f}分（{report.sentiment.stage}）| 涨停{report.sentiment.zt_count} / 跌停{report.sentiment.dt_count} / 炸板率{report.sentiment.broken_rate_pct:.1f}%",
        f"仓位建议：{report.sentiment.position_advice}",
        "",
        "科技主线热度：" + " | ".join(f"{t.theme_name}({t.heat_score:.0f})" for t in report.themes[:4]),
        "",
        "核心可买入标的 TOP 5：",
    ]
    for i, c in enumerate(report.buyable_picks[:5], 1):
        lines.append(
            f"{i}. {c.name}({c.code}) [{c.leader_role}/{c.buy_strategy}] {c.pct_chg:+.2f}% 成交{c.amount_yi:.1f}亿 "
            f"综合{c.score.composite_score:.0f}分({c.primary_theme_name})"
        )
    if not report.buyable_picks:
        lines.append("暂无符合严格标准的精选标的，建议控仓观察。")
    if report.benchmarks:
        lines.append(
            "风向标：" + "、".join(f"{b.name}({b.limit_up_days}板)" for b in report.benchmarks[:3])
        )
    return "\n".join(lines)


def send_notifications(report: ScanReport, config: StrategyConfig) -> list[str]:
    """Send digest alerts to configured Feishu / DingTalk / WeCom webhooks."""
    sent: list[str] = []
    text = _build_digest_text(report)
    ncfg = config.notifications

    feishu = ncfg.resolved_feishu()
    if feishu:
        resp = requests.post(
            feishu,
            json={"msg_type": "text", "content": {"text": text}},
            timeout=8,
        )
        resp.raise_for_status()
        sent.append("feishu")

    dingtalk = ncfg.resolved_dingtalk()
    if dingtalk:
        resp = requests.post(
            dingtalk,
            json={"msgtype": "text", "text": {"content": text}},
            timeout=8,
        )
        resp.raise_for_status()
        sent.append("dingtalk")

    wecom = ncfg.resolved_wecom()
    if wecom:
        resp = requests.post(
            wecom,
            json={"msgtype": "text", "text": {"content": text}},
            timeout=8,
        )
        resp.raise_for_status()
        sent.append("wecom")

    return sent
