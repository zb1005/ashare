from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import re
from typing import Any

import requests

from ashare_hunter.ai.llm_analyst import _extract_json_object
from ashare_hunter.config import LlmConfig
from ashare_hunter.etf.models import (
    EtfCandidate,
    EtfMacroBrief,
    EtfMacroRegime,
    EtfScanReport,
    EtfSectorLogicVerdict,
    EtfSingleLogicAudit,
    MacroNarrative,
    MacroNewsItem,
)

CHINA_TZ = timezone(timedelta(hours=8))

_NEWS_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
}

_TRIVIAL_NEWS_PATTERNS = (
    "聘任",
    "辞职",
    "辞任",
    "补选",
    "财务负责人",
    "证券事务代表",
    "独立董事",
    "股东大会",
    "监事会",
    "董事会决议",
    "股份质押",
    "解除质押",
    "提供担保",
    "收到政府补助",
)

_ALLOWED_LOGIC_GRADES = (
    "硬核主线逻辑",
    "景气反转催化",
    "防御对冲逻辑",
    "纯技术反抽(缺逻辑)",
    "逻辑承压警示",
)

_SECTOR_NEWS_KEYWORDS: dict[str, tuple[str, ...]] = {
    "semiconductor": ("半导体", "芯片", "光刻", "晶圆", "存储", "国产替代", "算力芯片"),
    "ai": ("人工智能", "AI", "大模型", "智能体", "Agent", "算力", "英伟达"),
    "telecom_cpo": ("光模块", "CPO", "通信", "6G", "算力网络", "交换机"),
    "software_xc": ("软件", "信创", "鸿蒙", "操作系统", "AI应用", "大模型应用"),
    "robot": ("机器人", "人形机器人", "减速器", "具身智能", "灵巧手", "触觉"),
    "satellite": ("卫星", "商业航天", "航天", "火箭", "低轨", "大飞机", "低空"),
    "consumer_elec": ("消费电子", "手机", "AI手机", "果链", "AR", "智能眼镜"),
    "cloud_data": ("云计算", "数据中心", "算力", "数据要素", "IDC"),
    "gaming_media": ("游戏", "传媒", "影视", "版号", "AI视频"),
    "nev_battery": ("新能源车", "新能源汽车", "锂电", "固态电池", "储能", "电池"),
    "pv_solar": ("光伏", "硅料", "反内卷", "组件", "新能源"),
    "defense": ("军工", "国防", "航天装备", "大飞机", "低空经济"),
    "medical": ("医疗", "医保", "集采", "医疗器械"),
    "innovative_drug": ("创新药", "BD", "出海", "FDA", "医药"),
    "power_grid": ("电网", "特高压", "电力", "绿电", "核电"),
    "chemical": ("化工", "涨价", "MDI", "钛白粉", "新材料"),
    "rare_earth": ("稀土", "小金属", "钨", "锑", "出口管制", "锂矿"),
    "auto_ev": ("汽车", "智驾", "自动驾驶", "乘联", "渗透率"),
    "broker": ("券商", "资本市场", "稳市", "并购重组", "成交额", "证监会"),
    "bank": ("银行", "降准", "LPR", "息差", "高股息"),
    "dividend": ("红利", "高股息", "险资", "长期资金", "分红", "市值管理"),
    "consumer_liquor": ("消费", "白酒", "促消费", "以旧换新", "社零"),
    "metals_coal": ("有色", "铜", "铝", "金属", "贵金属", "顺周期"),
    "coal": ("煤炭", "动力煤", "焦煤", "高股息", "迎峰度冬"),
    "oil_energy": ("原油", "石油", "油气", "OPEC", "天然气"),
    "livestock": ("生猪", "养殖", "猪价", "农业"),
    "gold": ("黄金", "金价", "央行购金", "美联储", "贵金属", "避险"),
    "gold_stocks": ("黄金", "贵金属", "金价", "金矿", "紫金"),
    "hstech": ("恒生科技", "港股", "南向资金", "互联网", "美联储"),
    "kweb": ("中概", "互联网", "港股", "电商", "外卖"),
    "hk_pharma": ("港股创新药", "创新药", "生物科技", "港股医药"),
    "hk_broker": ("港股", "香港证券", "港交所", "券商"),
    "hk_dividend": ("港股通红利", "高股息", "南向资金", "港股红利"),
    "nasdaq100": ("纳斯达克", "美股", "美联储", "科技股", "英伟达"),
    "sp500": ("标普", "美股", "美联储", "非农", "通胀"),
    "hs300": ("政治局", "稳市", "A股", "央行", "财政", "外资"),
    "kc50": ("科创", "硬科技", "国产替代", "半导体", "AI"),
    "kc100": ("科创", "硬科技", "中小盘", "医药", "半导体"),
    "cyb": ("创业板", "光模块", "新能源", "AI", "成长"),
    "zz2000": ("小盘", "微盘", "活跃资金", "并购重组", "题材"),
}


def infer_etf_risk_style(sector_id: str, category: str, name: str = "") -> str:
    """Classify an ETF into its institutional macro risk-appetite style."""
    if sector_id in ("dividend", "bank", "hk_dividend", "gold") or any(k in name for k in ("红利", "银行", "黄金ETF", "金ETF")):
        if "黄金股" not in name:
            return "防御红利避险"
    if sector_id in ("nasdaq100", "sp500") or any(k in name for k in ("纳指", "纳斯达克", "标普", "日经", "德国", "中韩")):
        return "跨境外盘"
    if sector_id in (
        "kc50", "kc100", "cyb", "shuangchuang", "zz1000", "zz2000",
        "innovative_drug", "hk_pharma", "hstech", "kweb", "nev_battery", "auto_ev", "defense",
    ) or category == "科技主线" or any(k in name for k in ("科创", "创业", "半导体", "芯片", "人工智能", "机器人", "卫星", "创新药", "恒生科技")):
        return "进攻成长"
    if sector_id in (
        "metals_coal", "coal", "rare_earth", "chemical", "oil_energy",
        "broker", "hk_broker", "consumer_liquor", "livestock", "gold_stocks", "pv_solar", "power_grid",
    ) or any(k in name for k in ("有色", "煤炭", "化工", "稀土", "黄金股", "证券", "券商", "消费", "养殖", "油气", "光伏", "电网")):
        return "顺周期景气"
    return "均衡宽基"


def _strip_html(text: str) -> str:
    s = re.sub(r"<[^>]+>", "", text or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _is_high_signal_news(text: str) -> bool:
    if len(text) < 12:
        return False
    if any(p in text for p in _TRIVIAL_NEWS_PATTERNS):
        return False
    return True


def fetch_market_macro_news(limit: int = 20, timeout: int = 6) -> list[MacroNewsItem]:
    """Fetch live high-signal macro, policy, and sector news from EastMoney 7x24 & Sina 7x24 concurrently."""
    items: list[MacroNewsItem] = []

    def _fetch_em_important() -> list[MacroNewsItem]:
        out: list[MacroNewsItem] = []
        r = requests.get(
            "https://np-listapi.eastmoney.com/comm/web/getFastNewsList",
            params={
                "client": "web",
                "biz": "web_724",
                "fastColumn": "101",
                "sortEnd": "",
                "pageSize": "18",
                "req_trace": "1",
            },
            headers={**_NEWS_HEADERS, "Referer": "https://kuaixun.eastmoney.com/"},
            timeout=timeout,
        )
        rows = ((r.json().get("data") or {}).get("fastNewsList") or [])
        for row in rows:
            title = _strip_html(row.get("title") or "")
            summary = _strip_html(row.get("summary") or "")
            body = summary or title
            if not _is_high_signal_news(body):
                continue
            is_red = int(row.get("titleColor") or 0) == 3
            out.append(
                MacroNewsItem(
                    time=str(row.get("showTime") or "")[5:16],
                    source="东财要闻" if is_red else "东财快讯",
                    category="重磅要闻" if is_red else "市场动态",
                    title=(title or body[:36])[:56],
                    summary=body[:160],
                )
            )
        return out

    def _fetch_sina_tag(tag_id: int, cat_label: str, page_size: int = 10) -> list[MacroNewsItem]:
        out: list[MacroNewsItem] = []
        r = requests.get(
            "https://zhibo.sina.com.cn/api/zhibo/feed",
            params={
                "page": "1",
                "page_size": str(page_size),
                "zhibo_id": "152",
                "tag_id": str(tag_id),
                "dire": "f",
                "dpc": "1",
            },
            headers={**_NEWS_HEADERS, "Referer": "https://finance.sina.com.cn/7x24/"},
            timeout=timeout,
        )
        rows = ((((r.json().get("result") or {}).get("data") or {}).get("feed") or {}).get("list") or [])
        for row in rows:
            body = _strip_html(row.get("rich_text") or "")
            if not _is_high_signal_news(body):
                continue
            m_title = re.match(r"【([^】]{4,52})】", body)
            title = m_title.group(1) if m_title else body[:42]
            out.append(
                MacroNewsItem(
                    time=str(row.get("create_time") or "")[5:16],
                    source="新浪7x24",
                    category=cat_label,
                    title=title[:56],
                    summary=body[:160],
                )
            )
        return out

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [
            ex.submit(_fetch_em_important),
            ex.submit(_fetch_sina_tag, 10, "A股焦点", 6),
            ex.submit(_fetch_sina_tag, 1, "宏观政策", 10),
            ex.submit(_fetch_sina_tag, 2, "行业景气", 10),
        ]
        for fut in futs:
            try:
                items.extend(fut.result())
            except Exception:
                continue

    # Deduplicate by normalized title prefix; prioritize 重磅要闻 & A股焦点, newest first within each tier
    prio = {"重磅要闻": 0, "A股焦点": 1, "宏观政策": 2, "行业景气": 3, "市场动态": 4}
    items.sort(key=lambda x: x.time, reverse=True)
    items.sort(key=lambda x: prio.get(x.category, 9))
    deduped: list[MacroNewsItem] = []
    seen_keys: set[str] = set()
    for it in items:
        key = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", it.title)[:16]
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        deduped.append(it)
        if len(deduped) >= limit:
            break
    return deduped


def _match_news_for_candidate(cand: EtfCandidate, news_items: list[MacroNewsItem]) -> list[MacroNewsItem]:
    kws = list(_SECTOR_NEWS_KEYWORDS.get(cand.sector_id, ()))
    # Also extract clean sector stem
    stem = re.sub(r"\(.*?\)|ETF.*", "", cand.sector_name).strip()
    for part in re.split(r"[/、\s]+", stem):
        if len(part) >= 2 and part not in kws:
            kws.append(part)
    matched: list[MacroNewsItem] = []
    for it in news_items:
        hay = f"{it.title} {it.summary}"
        if any(k in hay for k in kws):
            matched.append(it)
    return matched[:4]


def _select_candidates_for_logic_review(report: EtfScanReport, max_items: int = 16) -> list[EtfCandidate]:
    """Select the most decision-relevant ETFs (Focus Picks + Actionable Right/Left + Top Momentum + Top 5d Inflows)."""
    picked: list[EtfCandidate] = []
    seen: set[str] = set()

    def _add(c: EtfCandidate) -> None:
        if c.code not in seen and len(picked) < max_items:
            seen.add(c.code)
            picked.append(c)

    for c in report.focus_picks:
        _add(c)
    for c in sorted([x for x in report.all_etfs if x.plan.actionable], key=lambda x: x.plan.win_rate_score, reverse=True):
        _add(c)
    for c in sorted(report.all_etfs, key=lambda x: x.metrics.share_flow_5d_yi, reverse=True)[:4]:
        _add(c)
    for c in sorted(report.all_etfs, key=lambda x: x.metrics.ret_20d_pct, reverse=True)[:4]:
        _add(c)
    return picked


def _build_rule_macro_brief(
    report: EtfScanReport,
    news_items: list[MacroNewsItem],
    warning_note: str = "",
) -> EtfMacroBrief:
    """Zero-cost deterministic cross-asset + news-grounded Macro & Logic Brief (fallback when LLM is not enabled)."""
    mr: EtfMacroRegime = report.macro_regime
    now_str = datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")

    # 1. Risk appetite verdict grounded on real cross-asset numbers
    risk_verdict = (
        f"当前全市场风险偏好定调为【{mr.risk_appetite_label}（{mr.risk_appetite_score:.0f}/100）】· 主导风格「{mr.dominant_style}」："
        f"股债信号【{mr.equity_bond_signal}】（30年国债5日 {mr.bond_30y_ret_5d:+.2f}%），"
        f"成长相对红利 20日剪刀差 {mr.growth_vs_value_20d:+.1f}%（5日 {mr.growth_vs_value_5d:+.1f}%），"
        f"中小盘相对大盘 20日 {mr.small_vs_large_20d:+.1f}%，黄金 20日 {mr.gold_ret_20d:+.1f}%。"
    )

    # 2. Extract 2-3 data-driven main narratives from inflows, momentum & live headlines
    narratives: list[MacroNarrative] = []
    inflow_leaders = [
        c for c in sorted(report.all_etfs, key=lambda x: x.metrics.share_flow_5d_yi, reverse=True)
        if c.metrics.share_flow_5d_yi >= 2.0 and c.metrics.premium_pct < 3.0
    ]
    if inflow_leaders:
        names = [c.sector_name for c in inflow_leaders[:4]]
        top_flow_txt = "、".join(f"{c.sector_name}({c.metrics.share_flow_5d_yi:+.1f}亿)" for c in inflow_leaders[:3])
        narratives.append(
            MacroNarrative(
                title="机构真金白银增配主线",
                driver=f"近 5 日官方份额持续净申购集中在 {top_flow_txt}，代表机构逢低/顺势建仓的中期波段主线，可信度远高于纯游资单日脉冲。",
                sustainability="中期主升逻辑",
                beneficiary_sectors=names,
            )
        )

    # Bottom-reversal / Breakout themes
    reversal_leaders = [
        c for c in report.all_etfs
        if c.metrics.reversal_tag.startswith("🔥") or (c.plan.actionable and c.metrics.ret_5d_pct >= 2.5)
    ]
    if reversal_leaders:
        r_names = [c.sector_name for c in reversal_leaders[:4]]
        matched_titles = []
        for c in reversal_leaders[:3]:
            for it in _match_news_for_candidate(c, news_items)[:1]:
                matched_titles.append(f"《{it.title[:28]}》")
        news_part = f"；消息面催化呼应：{'、'.join(dict.fromkeys(matched_titles))}" if matched_titles else ""
        narratives.append(
            MacroNarrative(
                title="景气拐点与左转右启动主线",
                driver=f"{'、'.join(r_names)} 出现放量站回均线/底背离拐点信号{news_part}，适合作为波段弹性进攻仓位。",
                sustainability="阶段政策催化",
                beneficiary_sectors=r_names,
            )
        )

    # Defensive / Risk-Off hedge narrative
    if mr.risk_appetite_score < 62.0 or mr.bond_30y_ret_5d >= 0.4 or mr.gold_ret_20d >= 3.0:
        narratives.append(
            MacroNarrative(
                title="股债跷跷板与防御底仓对冲",
                driver=(
                    f"30年国债ETF近5日 {mr.bond_30y_ret_5d:+.2f}%、黄金20日 {mr.gold_ret_20d:+.1f}%，"
                    f"说明宏观避险资金尚未彻底撤出，组合宜保留红利低波/银行/黄金底仓以对冲成长波动。"
                ),
                sustainability="中期主升逻辑" if mr.risk_appetite_score < 45 else "阶段政策催化",
                beneficiary_sectors=["红利低波", "黄金实物", "银行", "港股通红利"],
            )
        )

    # 3. Macro risks
    macro_risks: list[str] = []
    if mr.equity_bond_signal == "债强股弱(Risk-Off避险)":
        macro_risks.append(f"30年国债近5日走强({mr.bond_30y_ret_5d:+.2f}%)压制股市风险偏好，盲目追高高弹性科技易遇冲高回落。")
    high_prem = [c for c in report.all_etfs if c.metrics.premium_pct >= 3.0]
    if high_prem:
        macro_risks.append(
            f"跨境/热点 ETF 溢价泡沫显著（{'、'.join(f'{c.name}+{c.metrics.premium_pct:.1f}%' for c in high_prem[:3])}），一旦情绪降温将面临净值+溢价双杀。"
        )
    if mr.hstech_ret_20d <= -4.0:
        macro_risks.append(f"恒生科技近20日偏弱({mr.hstech_ret_20d:+.1f}%)，外资对中国风险资产偏好尚未全面转强。")
    if not macro_risks:
        macro_risks.append("警惕轮动过快下的缩量冲高假突破，若 5 日份额转为连续净赎回则波段主逻辑开始松动。")

    # 4. Per-ETF rule logic verdicts for top decision candidates
    review_pool = _select_candidates_for_logic_review(report, max_items=16)
    verdicts: list[EtfSectorLogicVerdict] = []
    for c in review_pool:
        m = c.metrics
        matched_n = _match_news_for_candidate(c, news_items)
        has_inflow = m.share_flow_label in ("机构大举申购", "温和净申购")
        has_outflow = m.share_flow_label in ("资金大举赎回", "温和净赎回")
        style_aligned = (
            (mr.risk_appetite_score >= 60 and c.risk_style == "进攻成长")
            or (mr.risk_appetite_score < 45 and c.risk_style == "防御红利避险")
            or (45 <= mr.risk_appetite_score < 60 and c.risk_style in ("顺周期景气", "均衡宽基", "防御红利避险"))
        )

        if m.premium_pct >= 3.0 or c.plan.action_verb == "立即清仓":
            grade = "逻辑承压警示"
            delta = -8.0
            thesis = f"场内溢价 {m.premium_pct:+.1f}% 或趋势破位，脱离基本面锚定，存在显著回撤风险。"
            falsi = "唯有溢价回落至 1.5% 以内且重新放量站上 MA20 才具备重新评估价值。"
        elif has_inflow and (m.weekly_trend in ("周线多头共振", "周线筑底拐头") or style_aligned):
            grade = "硬核主线逻辑" if (m.share_flow_label == "机构大举申购" or (style_aligned and matched_n)) else "景气反转催化"
            delta = 6.0 if grade == "硬核主线逻辑" else 4.0
            news_clue = f"；实时催化：{matched_n[0].title[:28]}" if matched_n else ""
            thesis = f"属「{c.risk_style}」方向，近5日获机构净申购 {m.share_flow_5d_yi:+.1f} 亿且{m.weekly_trend}{news_clue}，资金与大趋势共振。"
            falsi = f"若连续 3 日转为净赎回或放量跌破 {c.plan.stop_loss_price:.3f} 元（MA20 支撑），则波段逻辑证伪。"
        elif c.risk_style == "防御红利避险" and mr.risk_appetite_score < 55:
            grade = "防御对冲逻辑"
            delta = 4.0
            thesis = f"当前市场风险偏好偏谨慎（{mr.risk_appetite_score:.0f}分），{c.sector_name}具备高股息/避险压舱石属性。"
            falsi = "若成长风格大幅放量突破、30年国债转弱且该ETF跑输大盘，可逐步切换至进攻主线。"
        elif has_outflow and c.plan.actionable:
            grade = "纯技术反抽(缺逻辑)"
            delta = -5.0
            thesis = f"技术面虽出买点，但近5日份额净赎回 {m.share_flow_5d_yi:+.1f} 亿（{m.share_flow_label}），谨防机构借反抽派发。"
            falsi = "若反弹无法伴随份额转正净申购，触及 MA20/前高压力位应果断兑现。"
        elif c.risk_style == "进攻成长" and mr.risk_appetite_score < 42 and c.plan.signal_side == "右侧买点":
            grade = "纯技术反抽(缺逻辑)"
            delta = -4.0
            thesis = f"当前全市场处于 Risk-Off 避险环境，进攻成长板块缺少宏观风偏共振，短线突破持续性存疑。"
            falsi = "需等待成长/红利剪刀差转正且市场广度回到 50% 以上再加码。"
        else:
            grade = "景气反转催化" if (matched_n or m.reversal_tag.startswith("🔥")) else "防御对冲逻辑" if c.risk_style == "防御红利避险" else "景气反转催化"
            delta = 2.0 if matched_n else 0.0
            news_clue = f"（消息面：{matched_n[0].title[:30]}）" if matched_n else ""
            thesis = f"「{c.risk_style}」板块当前处{m.weekly_trend}（60日分位 {m.pos_60d_pct:.0f}%）{news_clue}，按计划价位节奏跟踪。"
            falsi = f"有效跌破止损位 {c.plan.stop_loss_price:.3f} 元或机构持续赎回则退出。"

        verdicts.append(
            EtfSectorLogicVerdict(
                code=c.code,
                name=c.name,
                logic_grade=grade,
                logic_score_delta=delta,
                logic_thesis=thesis,
                falsification_point=falsi,
            )
        )

    return EtfMacroBrief(
        trade_date=report.trade_date,
        generated_at=now_str,
        mode="rule_macro_engine",
        model_name="跨资产量化主线引擎 (配置 DeepSeek/千问/Ollama 可升级大模型逻辑研判)",
        risk_appetite_verdict=risk_verdict,
        main_narratives=narratives[:3],
        allocation_strategy=mr.allocation_hint or report.position_advice,
        macro_risks=macro_risks[:3],
        sector_verdicts=verdicts,
        news_headlines=news_items[:12],
        warning_note=warning_note,
    )


def analyze_etf_macro_and_logic(
    *,
    report: EtfScanReport,
    llm_cfg: LlmConfig,
    news_items: list[MacroNewsItem] | None = None,
) -> EtfMacroBrief:
    """Hybrid Macro Strategist: combines Cross-Asset Risk Appetite + Live Financial News + ETF Flows via LLM (or rule fallback)."""
    live_news = news_items if news_items is not None else (
        fetch_market_macro_news(limit=20) if report.data_source == "live" else []
    )
    rule_brief = _build_rule_macro_brief(report, live_news)

    api_key = llm_cfg.resolved_api_key()
    is_ollama = llm_cfg.provider == "ollama"
    if not llm_cfg.enabled or (not api_key and not is_ollama):
        return rule_brief

    mr = report.macro_regime
    review_pool = _select_candidates_for_logic_review(report, max_items=15)

    macro_block = (
        f"交易日：{report.trade_date}\n"
        f"全市场核心板块站上MA20广度：{report.breadth_above_ma20_pct:.1f}%（市场定调：{report.market_regime}）\n"
        f"跨资产风险偏好量化分：{mr.risk_appetite_score:.0f}/100（{mr.risk_appetite_label} · 主导风格：{mr.dominant_style}）\n"
        f"股债跷跷板：{mr.equity_bond_signal}（30年国债ETF 5日 {mr.bond_30y_ret_5d:+.2f}% / 20日 {mr.bond_30y_ret_20d:+.2f}%；沪深300 5日 {report.stats.get('hs300_ret_5d', 0):+.2f}% / 20日 {report.stats.get('hs300_ret_20d', 0):+.2f}%）\n"
        f"风格剪刀差：成长vs红利 5日 {mr.growth_vs_value_5d:+.2f}% / 20日 {mr.growth_vs_value_20d:+.2f}%；中小盘vs大盘 20日 {mr.small_vs_large_20d:+.2f}%\n"
        f"避险与外盘锚：黄金20日 {mr.gold_ret_20d:+.2f}% | 恒生科技20日 {mr.hstech_ret_20d:+.2f}% | 纳指100 20日 {mr.nasdaq_ret_20d:+.2f}%\n"
        f"国家队宽基动向：{report.national_team_hint or '暂无近期扫描记录'}"
    )

    news_block = "\n".join(
        f"- [{n.time} {n.category}] {n.title}：{n.summary[:100]}" for n in live_news[:18]
    ) or "（当前为离线/休市快照，无实时财经快讯）"

    etf_lines: list[str] = []
    for c in review_pool:
        m, p = c.metrics, c.plan
        etf_lines.append(
            f"- {c.code} {c.name}（板块:{c.sector_name} | 风格:{c.risk_style} | 规模:{c.scale_yi:.0f}亿）: "
            f"今日{c.pct_chg:+.2f}% / 5日{m.ret_5d_pct:+.1f}% / 20日{m.ret_20d_pct:+.1f}% | "
            f"5日份额净流:{m.share_flow_5d_yi:+.1f}亿({m.share_flow_label or '平稳'}) | "
            f"周线:{m.weekly_trend} | 60日分位:{m.pos_60d_pct:.0f}% | IOPV溢价:{m.premium_pct:+.2f}% | "
            f"量化指令:{p.action_verb}/{p.signal_label}({p.priority_tier}, 合规分{p.win_rate_score:.0f})"
        )
    etfs_block = "\n".join(etf_lines)

    system_prompt = (
        "你是中国公募/私募基金首席宏观与多资产 ETF 波段策略师。你非常清楚「做ETF波段(1-6周)」与「炒A股短线题材龙头」的本质区别："
        "ETF波段必须看【整体宏观风险偏好(股债/风格/外盘)】、【当前市场核心主逻辑/政策产业主线】以及【机构申赎资金是否真金白银认可】，"
        "而不是只看单日K线形态去追一日游情绪反抽。\n"
        "请严格基于输入的【跨资产风偏数据】【今日实时财经要闻】与【候选ETF量价/份额数据】进行推演，严禁编造任何未提供的数字或政策！\n"
        "重要风控铁律：对于 IOPV 溢价>=3% 或量化已判「立即清仓」的ETF，只能评为「逻辑承压警示」且 logic_score_delta 必须<=0。\n"
        "请只输出一个合法 JSON 对象，包含以下键：\n"
        "1. risk_appetite_verdict: 字符串(2句话，精准定调当前市场整体风险偏好、股债与风格含义)\n"
        "2. main_narratives: 数组(2-3条)，每条含 {title, driver, sustainability('中期主升逻辑'|'阶段政策催化'|'短期情绪轮动'), beneficiary_sectors(字符串数组)}\n"
        "3. allocation_strategy: 字符串(1-2句话，明确给出进攻成长/顺周期/红利黄金防御的波段配置比例与操作重点)\n"
        "4. macro_risks: 字符串数组(2-3条，当前最需要警惕的宏观或逻辑证伪风险)\n"
        "5. sector_verdicts: 数组(覆盖上面列出的候选ETF代码)，每条含 {"
        "code, name, "
        "logic_grade(必须为 '硬核主线逻辑'|'景气反转催化'|'防御对冲逻辑'|'纯技术反抽(缺逻辑)'|'逻辑承压警示' 之一), "
        "logic_score_delta(浮点数 -10 到 +10，硬核主线+6~+10，景气催化+2~+5，防御对冲+1~+4，纯技术缺逻辑-4~-7，逻辑承压-6~-10), "
        "logic_thesis(1句话讲清背后核心基本面/政策/资金逻辑), "
        "falsification_point(1句话写明逻辑证伪红线)}"
    )
    user_prompt = (
        f"【一、跨资产风险偏好仪表盘】\n{macro_block}\n\n"
        f"【二、实时宏观与行业财经要闻】\n{news_block}\n\n"
        f"【三、核心候选 ETF 量价与机构份额明细】\n{etfs_block}"
    )

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    endpoint = f"{llm_cfg.resolved_base_url()}/chat/completions"
    payload: dict[str, Any] = {
        "model": llm_cfg.resolved_model(),
        "temperature": 0.2,
        "max_tokens": 2200,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }

    try:
        resp = requests.post(endpoint, headers=headers, json=payload, timeout=max(llm_cfg.timeout_sec, 20))
        resp.raise_for_status()
        content = (((resp.json().get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
        parsed = _extract_json_object(content)

        # Parse narratives
        raw_narrs = parsed.get("main_narratives") or []
        narrs: list[MacroNarrative] = []
        for rn in raw_narrs[:4]:
            if not isinstance(rn, dict) or not str(rn.get("title") or "").strip():
                continue
            sust = str(rn.get("sustainability") or "阶段政策催化").strip()
            if sust not in ("中期主升逻辑", "阶段政策催化", "短期情绪轮动"):
                sust = "阶段政策催化"
            narrs.append(
                MacroNarrative(
                    title=str(rn.get("title")).strip()[:40],
                    driver=str(rn.get("driver") or "").strip()[:180],
                    sustainability=sust,
                    beneficiary_sectors=[str(x).strip() for x in (rn.get("beneficiary_sectors") or []) if str(x).strip()][:5],
                )
            )

        # Parse per-ETF logic verdicts with hard safety guardrails
        cand_map = {c.code: c for c in report.all_etfs}
        verdicts: list[EtfSectorLogicVerdict] = []
        seen_v: set[str] = set()
        for rv in (parsed.get("sector_verdicts") or []):
            if not isinstance(rv, dict):
                continue
            code = re.sub(r"[^0-9]", "", str(rv.get("code") or ""))[-6:]
            if len(code) != 6 or code in seen_v:
                continue
            seen_v.add(code)
            grade = str(rv.get("logic_grade") or "景气反转催化").strip()
            if grade not in _ALLOWED_LOGIC_GRADES:
                grade = "景气反转催化"
            try:
                delta = max(-10.0, min(10.0, float(rv.get("logic_score_delta") or 0.0)))
            except (TypeError, ValueError):
                delta = 0.0
            # Hard guardrail: LLM can NEVER override severe IOPV premium veto or breakdown clear-out!
            c_ref = cand_map.get(code)
            if c_ref and (c_ref.metrics.premium_pct >= 3.0 or c_ref.plan.action_verb == "立即清仓"):
                grade = "逻辑承压警示"
                delta = min(delta, -5.0)
            verdicts.append(
                EtfSectorLogicVerdict(
                    code=code,
                    name=str(rv.get("name") or (c_ref.name if c_ref else "")).strip(),
                    logic_grade=grade,
                    logic_score_delta=round(delta, 1),
                    logic_thesis=str(rv.get("logic_thesis") or "").strip()[:160],
                    falsification_point=str(rv.get("falsification_point") or "").strip()[:140],
                )
            )

        # Merge any missing review_pool items from rule_brief so coverage stays complete
        for rb_v in rule_brief.sector_verdicts:
            if rb_v.code not in seen_v:
                verdicts.append(rb_v)

        macro_risks = [str(x).strip() for x in (parsed.get("macro_risks") or []) if str(x).strip()][:4] or rule_brief.macro_risks
        return EtfMacroBrief(
            trade_date=report.trade_date,
            generated_at=datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S"),
            mode="llm",
            model_name=f"{llm_cfg.provider} / {llm_cfg.resolved_model()}",
            risk_appetite_verdict=str(parsed.get("risk_appetite_verdict") or rule_brief.risk_appetite_verdict).strip(),
            main_narratives=narrs or rule_brief.main_narratives,
            allocation_strategy=str(parsed.get("allocation_strategy") or rule_brief.allocation_strategy).strip(),
            macro_risks=macro_risks,
            sector_verdicts=verdicts,
            news_headlines=live_news[:12],
        )
    except Exception as exc:
        rule_brief.warning_note = (
            f"大模型宏观逻辑接口调用失败（{exc.__class__.__name__}: {str(exc)[:80]}），已自动降级为内置跨资产量化主线引擎。"
        )
        return rule_brief


def apply_macro_brief_to_report(report: EtfScanReport, brief: EtfMacroBrief) -> EtfScanReport:
    """Apply macro/LLM logic verdicts cleanly onto an EtfScanReport without overriding hard risk guardrails."""
    from ashare_hunter.etf.swing_engine import _select_diversified_focus_picks

    v_map = {v.code: v for v in brief.sector_verdicts}

    def _apply_list(items: list[EtfCandidate]) -> None:
        for c in items:
            v = v_map.get(c.code)
            if v is None:
                continue
            prev_delta = c.logic_score_delta
            new_delta = round(max(-10.0, min(10.0, v.logic_score_delta)), 1)
            c.logic_grade = v.logic_grade
            c.logic_thesis = v.logic_thesis
            c.logic_falsification = v.falsification_point
            c.logic_score_delta = new_delta

            # Re-calibrate win_rate_score smoothly relative to previous delta (never violating hard vetoes!)
            if c.metrics.premium_pct < 3.0 and c.plan.action_verb != "立即清仓":
                adj = (new_delta - prev_delta) * 0.6
                c.plan.win_rate_score = round(max(0.0, min(100.0, c.plan.win_rate_score + adj)), 1)
                # If AI explicitly flags "纯技术反抽(缺逻辑)" on a buyable ETF, cap priority at B级轻仓试错
                if v.logic_grade == "纯技术反抽(缺逻辑)" and c.plan.actionable and c.plan.priority_tier in ("S级波段焦点", "A级优选波段"):
                    c.plan.priority_tier = "B级轻仓试错"

    _apply_list(report.all_etfs)
    _apply_list(report.watchlist_etfs)
    report.focus_picks = _select_diversified_focus_picks(report.all_etfs, top_n=3)
    report.right_buy_picks = [c for c in report.all_etfs if c.plan.signal_side == "右侧买点"]
    report.left_buy_picks = [c for c in report.all_etfs if c.plan.signal_side == "左侧低吸"]
    report.macro_brief = brief
    return report


def analyze_single_etf_logic(
    *,
    cand: EtfCandidate,
    report: EtfScanReport,
    llm_cfg: LlmConfig,
    news_items: list[MacroNewsItem] | None = None,
) -> EtfSingleLogicAudit:
    """Deep per-ETF swing logic & macro-fit audit for the ETF Detail Drawer (LLM when enabled, else rule engine)."""
    live_news = news_items if news_items is not None else (
        (report.macro_brief.news_headlines if report.macro_brief and report.macro_brief.news_headlines else None)
        or (fetch_market_macro_news(limit=18) if report.data_source == "live" else [])
    )
    matched = _match_news_for_candidate(cand, live_news)
    matched_strs = [f"[{n.time} {n.category}] {n.title}" for n in matched]
    mr = report.macro_regime
    now_str = datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")

    # Determine macro-style fit objectively
    if mr.risk_appetite_score >= 62 and cand.risk_style == "进攻成长":
        macro_fit = "顺风契合"
    elif mr.risk_appetite_score < 45 and cand.risk_style == "防御红利避险":
        macro_fit = "防御对冲"
    elif mr.risk_appetite_score < 45 and cand.risk_style == "进攻成长":
        macro_fit = "逆风博弈"
    elif mr.risk_appetite_score >= 65 and cand.risk_style == "防御红利避险":
        macro_fit = "防御对冲"
    else:
        macro_fit = "风格中性"

    m, p = cand.metrics, cand.plan
    rule_grade = cand.logic_grade or (
        "逻辑承压警示" if (m.premium_pct >= 3.0 or p.action_verb == "立即清仓")
        else ("硬核主线逻辑" if m.share_flow_label == "机构大举申购" and m.weekly_trend != "周线空头压制"
              else ("纯技术反抽(缺逻辑)" if m.share_flow_label in ("资金大举赎回", "温和净赎回") and p.actionable
                    else ("防御对冲逻辑" if cand.risk_style == "防御红利避险" else "景气反转催化")))
    )
    rule_core = cand.logic_thesis or (
        f"「{cand.sector_name}」属{cand.risk_style}方向，当前与市场风险偏好（{mr.risk_appetite_label} {mr.risk_appetite_score:.0f}分）为【{macro_fit}】；"
        f"周线【{m.weekly_trend}】，近5日机构份额净流 {m.share_flow_5d_yi:+.1f} 亿（{m.share_flow_label or '平稳'}）。"
    )
    rule_cat = (
        f"实时关联快讯：{'；'.join(matched_strs[:2])}"
        if matched_strs
        else f"当前未检出直接重磅行业快讯，波段逻辑主要依托 5 日机构份额动向（{m.share_flow_5d_yi:+.1f}亿）与{m.weekly_trend}。"
    )
    rule_falsi = cand.logic_falsification or (
        f"若有效跌破波段止损位 {p.stop_loss_price:.3f} 元，或 5 日份额转为连续净赎回 / 溢价超过 +3%，则当前波段逻辑证伪。"
    )
    rule_tactical = (
        f"量化定级【{p.priority_tier} · {p.action_verb}】，参考买区 {p.buy_zone_low:.3f}~{p.buy_zone_high:.3f} 元，"
        f"第一止盈 {p.take_profit_1:.3f} 元，止损 {p.stop_loss_price:.3f} 元。{p.position_hint}"
    )

    rule_audit = EtfSingleLogicAudit(
        code=cand.code,
        name=cand.name,
        sector_name=cand.sector_name,
        trade_date=report.trade_date,
        analyzed_at=now_str,
        mode="rule_macro_engine",
        model_name="跨资产量化主线引擎 (配置大模型后可深读行业逻辑)",
        logic_grade=rule_grade,
        macro_fit=macro_fit,
        core_logic=rule_core,
        catalyst_watch=rule_cat,
        falsification_risk=rule_falsi,
        tactical_advice=rule_tactical,
        matched_news=matched_strs,
    )

    api_key = llm_cfg.resolved_api_key()
    is_ollama = llm_cfg.provider == "ollama"
    if not llm_cfg.enabled or (not api_key and not is_ollama):
        return rule_audit

    news_ctx = "\n".join(f"- [{n.time} {n.category}] {n.title}：{n.summary[:100]}" for n in (matched + live_news[:8])[:10]) or "（暂无关联实时快讯）"
    prompt_user = (
        f"【标的概况】{cand.name}({cand.code}) | 板块:{cand.sector_name} | 跟踪指数:{cand.tracking_index or '未知'} | "
        f"规模:{cand.scale_yi:.1f}亿 | 风格:{cand.risk_style}\n"
        f"【市场风险偏好背景】{mr.risk_appetite_label}({mr.risk_appetite_score:.0f}/100) · 主导风格:{mr.dominant_style} · "
        f"{mr.equity_bond_signal}(30年国债5日{mr.bond_30y_ret_5d:+.2f}%) · 成长vs红利20日{mr.growth_vs_value_20d:+.1f}% · "
        f"全市场站上MA20广度{report.breadth_above_ma20_pct:.0f}% · 国家队:{report.national_team_hint or '无'}\n"
        f"【量化体检基准（不可篡改）】现价{cand.price:.3f}({cand.pct_chg:+.2f}%) | 5日{m.ret_5d_pct:+.1f}% / 20日{m.ret_20d_pct:+.1f}% / 60日分位{m.pos_60d_pct:.0f}% | "
        f"周线:{m.weekly_trend} | RSI:{m.rsi14:.0f} | 5日机构份额净流:{m.share_flow_5d_yi:+.1f}亿({m.share_chg_5d_pct:+.1f}% {m.share_flow_label}) | "
        f"IOPV实时溢价:{m.premium_pct:+.2f}%({m.premium_status}) | 量化指令:{p.action_verb}/{p.signal_label}({p.priority_tier}, 合规分{p.win_rate_score:.0f}) | "
        f"买区:{p.buy_zone_low:.3f}~{p.buy_zone_high:.3f} 止盈:{p.take_profit_1:.3f} 止损:{p.stop_loss_price:.3f}\n"
        f"【近期关联与宏观快讯】\n{news_ctx}"
    )
    sys_prompt = (
        "你是A股多资产 ETF 波段投研总监。请针对该只 ETF 的【1-6周波段投资逻辑】进行深度研判，重点回答："
        "它当前的走势背后有没有扎实的基本面/政策/宏观风偏逻辑支撑，还是纯技术情绪反抽？\n"
        "严禁编造未提供的价格和财务数据；不得推翻 IOPV>=3% 严禁追溢或破位止损铁律。\n"
        "只输出一个合法 JSON 对象，含以下键："
        "logic_grade('硬核主线逻辑'|'景气反转催化'|'防御对冲逻辑'|'纯技术反抽(缺逻辑)'|'逻辑承压警示'), "
        "macro_fit('顺风契合'|'防御对冲'|'逆风博弈'|'风格中性'), "
        "core_logic(2-3句话讲透行业景气/政策逻辑与资金面匹配度), "
        "catalyst_watch(1-2句话指出未来1-4周需要紧盯的核心催化事件或数据), "
        "falsification_risk(1-2句话明确指出什么情况说明波段逻辑证伪), "
        "tactical_advice(1-2句话给出结合逻辑与量化价位的明确执行建议)。"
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
                "max_tokens": 900,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": prompt_user},
                ],
            },
            timeout=max(llm_cfg.timeout_sec, 15),
        )
        resp.raise_for_status()
        content = (((resp.json().get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
        parsed = _extract_json_object(content)
        lg = str(parsed.get("logic_grade") or rule_grade).strip()
        if lg not in _ALLOWED_LOGIC_GRADES:
            lg = rule_grade
        if m.premium_pct >= 3.0 or p.action_verb == "立即清仓":
            lg = "逻辑承压警示"
        mf = str(parsed.get("macro_fit") or macro_fit).strip()
        if mf not in ("顺风契合", "防御对冲", "逆风博弈", "风格中性"):
            mf = macro_fit
        return EtfSingleLogicAudit(
            code=cand.code,
            name=cand.name,
            sector_name=cand.sector_name,
            trade_date=report.trade_date,
            analyzed_at=datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S"),
            mode="llm",
            model_name=f"{llm_cfg.provider} / {llm_cfg.resolved_model()}",
            logic_grade=lg,
            macro_fit=mf,
            core_logic=str(parsed.get("core_logic") or rule_core).strip(),
            catalyst_watch=str(parsed.get("catalyst_watch") or rule_cat).strip(),
            falsification_risk=str(parsed.get("falsification_risk") or rule_falsi).strip(),
            tactical_advice=str(parsed.get("tactical_advice") or rule_tactical).strip(),
            matched_news=matched_strs,
        )
    except Exception as exc:
        rule_audit.warning_note = f"LLM 调用失败（{exc.__class__.__name__}: {str(exc)[:80]}），已自动降级为内置跨资产量化主线引擎。"
        return rule_audit
