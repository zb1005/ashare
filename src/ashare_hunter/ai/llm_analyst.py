from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
from typing import Any

import requests

from ashare_hunter.config import LlmConfig
from ashare_hunter.models import RegulatoryNotice, StockCandidate, StockDeepAudit

CHINA_TZ = timezone(timedelta(hours=8))

LLM_PRESETS: dict[str, dict[str, str]] = {
    "deepseek": {
        "label": "DeepSeek V4.1 Flash (deepseek-flash · 官方推荐)",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-flash",
    },
    "qwen": {
        "label": "阿里通义千问 (DashScope)",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
    },
    "moonshot": {
        "label": "月之暗面 Kimi (Moonshot)",
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k",
    },
    "openai": {
        "label": "OpenAI (GPT-4o-mini)",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
    },
    "ollama": {
        "label": "本地 Ollama (零费用离线)",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:14b",
    },
}


def build_llm_chat_payload(
    llm_cfg: LlmConfig,
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 2200,
    temperature: float = 0.2,
    json_mode: bool = True,
) -> tuple[str, dict[str, str], dict[str, Any], int]:
    """Build OpenAI-compatible chat completion request tuned for DeepSeek V4.1 Flash (thinking-off JSON mode)."""
    base_url = llm_cfg.resolved_base_url()
    endpoint = f"{base_url}/chat/completions"
    model = llm_cfg.resolved_model()
    api_key = llm_cfg.resolved_api_key()

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    low_model = model.lower()
    is_deepseek_v4 = (
        "deepseek.com" in base_url.lower()
        or low_model.startswith(("deepseek-flash", "deepseek-v4"))
    )
    eff_max_tokens = max(max_tokens, 4096) if is_deepseek_v4 else max_tokens

    payload: dict[str, Any] = {
        "model": model,
        "temperature": temperature,
        "max_tokens": eff_max_tokens,
        "messages": messages,
    }
    if is_deepseek_v4:
        # DeepSeek V4.1 Flash / V4 Pro enables thinking mode by default, which can consume all max_tokens
        # in reasoning_content and leave message.content empty (causing JSONDecodeError char 0).
        payload["reasoning_effort"] = "none"
    if json_mode and llm_cfg.provider in ("deepseek", "qwen", "moonshot", "openai"):
        payload["response_format"] = {"type": "json_object"}

    timeout = max(llm_cfg.timeout_sec, 40)
    return endpoint, headers, payload, timeout


def parse_llm_json_response(resp: requests.Response) -> dict[str, Any]:
    """Validate HTTP status, decode chat-completion JSON, and extract structured JSON object with clear errors."""
    status = int(getattr(resp, "status_code", 200) or 200)
    if status >= 400:
        err_msg = ""
        try:
            err_body = resp.json()
            if isinstance(err_body, dict):
                err_obj = err_body.get("error")
                if isinstance(err_obj, dict):
                    err_msg = str(err_obj.get("message") or err_obj.get("type") or "")
                elif err_obj:
                    err_msg = str(err_obj)
                elif err_body.get("message"):
                    err_msg = str(err_body.get("message"))
        except Exception:
            err_msg = str(getattr(resp, "text", "") or "")[:120]
        raise RuntimeError(f"HTTP {status}: {err_msg or getattr(resp, 'reason', 'API Error')}")
    if hasattr(resp, "raise_for_status"):
        resp.raise_for_status()

    try:
        data = resp.json()
    except Exception as exc:
        preview = str(getattr(resp, "text", "") or "").strip()[:80].replace("\n", " ")
        raise ValueError(
            f"接口返回非 JSON 内容（请检查 API Base URL 是否为 https://api.deepseek.com/v1；返回片段：{preview or '空响应'}）"
        ) from exc

    choice = (data.get("choices") or [{}])[0] if isinstance(data, dict) else {}
    msg = choice.get("message") or {}
    content = (msg.get("content") or "").strip()
    finish_reason = choice.get("finish_reason") or ""
    if not content:
        has_reasoning = bool(msg.get("reasoning_content"))
        if has_reasoning:
            raise ValueError(f"模型思考内容占满输出导致正文为空（finish_reason={finish_reason}），请升级或关闭思考模式")
        raise ValueError(f"模型返回正文为空（finish_reason={finish_reason or 'unknown'}）")

    return _extract_json_object(content)


def mask_api_key(api_key: str) -> str:
    k = (api_key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return "*" * len(k)
    return f"{k[:4]}***{k[-4:]}"


def clean_notice_text(raw: str) -> str:
    """Normalize EastMoney notice text (removes PDF-extraction gaps inside Chinese phrases)."""
    if not raw:
        return ""
    txt = raw.replace("\r", "\n").replace("\u3000", " ").replace("\xa0", " ")
    # Remove stray spaces inserted between Chinese characters or Chinese & punctuation
    txt = re.sub(r"(?<=[\u4e00-\u9fff，。、；：（）《》“”])\s+(?=[\u4e00-\u9fff，。、；：（）《》“”])", "", txt)
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r"\n{2,}", "\n", txt)
    return txt.strip()


def _split_sentences(text: str) -> list[str]:
    clean = clean_notice_text(text)
    # Collapse single line-wraps from PDF layout inside paragraphs while keeping double-newlines as boundaries
    clean = re.sub(r"(?<![。；;：:])\n(?!\s*\n)", "", clean)
    clean = re.sub(r"(?<=[\u4e00-\u9fff0-9])\s+(?=[\u4e00-\u9fff])", "", clean)
    clean = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[0-9])", "", clean)
    parts = re.split(r"[。；;]+|\n+", clean)
    return [p.strip() for p in parts if len(p.strip()) >= 8]


def _has_negative_prefix(sentence: str, kw: str) -> bool:
    idx = sentence.find(kw)
    if idx < 0:
        return False
    prefix = sentence[max(0, idx - 8) : idx]
    return any(neg in prefix for neg in ("不存在", "未曾", "没有", "无", "不涉及", "并未"))


def extract_notice_body_landmines(title: str, body: str) -> tuple[list[str], str]:
    """Deterministically extract A-share hidden landmine flags and key verbatim excerpt from official notice body."""
    combined_title = clean_notice_text(title)
    sentences = _split_sentences(body)
    flags: list[str] = []
    evidence: list[str] = []

    def _add(flag: str, sent: str = "") -> None:
        if flag not in flags:
            flags.append(flag)
        if sent and sent not in evidence:
            evidence.append(sent[:120])

    # 1. Severe regulatory halt / investigation
    halt_kws = ("停牌核查", "停牌自查", "申请停牌", "立案告知书", "立案调查", "重点监控")
    for s in sentences:
        if any(k in s for k in halt_kws):
            _add("停牌核查/立案警示", s)
            break

    # 2. Active insider / controlling shareholder selling (guarding against boilerplate "不存在减持")
    sell_kws = (
        "处于减持期间",
        "减持计划尚未实施完毕",
        "拟减持",
        "计划减持",
        "拟通过集中竞价减持",
        "拟通过大宗交易减持",
        "减持预披露",
    )
    if any(k in combined_title for k in ("减持计划", "拟减持", "减持股份预披露", "减持预披露")):
        _add("实控人/股东减持中", combined_title)
    for s in sentences:
        for k in sell_kws:
            if k in s and not _has_negative_prefix(s, k):
                _add("实控人/股东减持中", s)
                break
        if "实控人/股东减持中" in flags and evidence:
            break

    # 3. Official clarification / theme denial / tiny revenue share
    clarify_kws = (
        "未开展",
        "不涉及",
        "无直接业务合作",
        "无直接合作",
        "未达成合作",
        "尚未形成收入",
        "收入占比极小",
        "占比极小",
        "比例不到",
        "占比不足",
        "业务规模较小",
        "贡献极其有限",
        "未产生收入",
        "尚未产生营业收入",
        "不构成重大影响",
    )
    for s in sentences:
        # Ignore boilerplate "不存在应披露而未披露"
        if "应披露而未披露" in s or "筹划阶段" in s:
            continue
        if any(k in s for k in clarify_kws):
            _add("官方撇清/业务占比极小", s)
            break

    # 4. Earnings losses / expanding deficit
    loss_kws = ("净利润为-", "净利润为负", "亏损有所扩大", "业绩预亏", "由盈转亏", "持续亏损", "预计亏损")
    if any(k in combined_title for k in ("业绩预亏", "业绩预减")):
        _add("业绩亏损/下滑警示", combined_title)
    for s in sentences:
        if any(k in s for k in loss_kws):
            _add("业绩亏损/下滑警示", s)
            break

    # 5. Lock-up share expiration (解禁)
    unlock_kws = ("解除限售", "限售股上市流通", "首次公开发行前已发行股份上市流通")
    if any(k in combined_title for k in unlock_kws):
        _add("大额限售股解禁", combined_title)
    else:
        for s in sentences:
            if any(k in s for k in unlock_kws):
                _add("大额限售股解禁", s)
                break

    excerpt = "；".join(evidence[:2])
    if len(excerpt) > 190:
        excerpt = excerpt[:187] + "..."
    return flags, excerpt


def extract_notice_digest_lines(notices_with_bodies: list[tuple[RegulatoryNotice, str]]) -> list[str]:
    """Build crisp bullet summaries directly from real announcement full texts."""
    digest: list[str] = []
    signal_kws = (
        "减持",
        "净利润",
        "营业收入",
        "市盈率",
        "未开展",
        "占比",
        "比例不到",
        "合作",
        "不涉及",
        "亏损",
        "停牌",
        "立案",
        "解禁",
        "合同",
        "中标",
        "订单",
    )
    for notice, body in notices_with_bodies:
        sentences = _split_sentences(body)
        picked: list[str] = []
        for s in sentences:
            if "保证信息披露" in s or "虚假记载" in s or "应披露而未披露" in s or "证券代码" in s:
                continue
            if any(k in s for k in signal_kws):
                picked.append(s[:110])
                if len(picked) >= 2:
                    break
        if picked:
            digest.append(f"[{notice.date} {notice.title[:26]}] {'；'.join(picked)}")
        else:
            digest.append(f"[{notice.date} {notice.title[:36]}] 常规信息披露，未检出明显减持/亏损/撇清条款。")
    return digest[:6]


def _build_rule_deep_audit(
    *,
    cand: StockCandidate,
    trade_date: str,
    notices_with_bodies: list[tuple[RegulatoryNotice, str]],
    core_highlights: list[str],
    warning_note: str = "",
) -> StockDeepAudit:
    now_str = datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    all_flags: list[str] = list(cand.tradeability.landmine_flags)
    for notice, body in notices_with_bodies:
        b_flags, _ = extract_notice_body_landmines(notice.title, body)
        for f in b_flags:
            if f not in all_flags:
                all_flags.append(f)

    severe_flags = {"停牌核查/立案警示", "实控人/股东减持中", "大额限售股解禁"}
    has_severe_flag = any(f in severe_flags for f in all_flags) or any(n.level == "severe" for n, _ in notices_with_bodies)
    if has_severe_flag:
        landmine_level = "存在实质利空"
    elif all_flags or any(n.level == "landmine" for n, _ in notices_with_bodies):
        landmine_level = "需警惕暗雷"
    else:
        landmine_level = "无实质暗雷"

    if "官方撇清/业务占比极小" in all_flags:
        theme_purity = "情绪博弈(官方提示占比极小)"
    elif len(cand.matched_themes) >= 2 and cand.score.theme_resonance_score >= 65:
        theme_purity = "主线真核心"
    elif cand.score.theme_resonance_score >= 50:
        theme_purity = "产业链核心受益"
    else:
        theme_purity = "主线关联跟随"

    digest = extract_notice_digest_lines(notices_with_bodies)
    if not digest:
        digest = ["近 30 日内交易所无异常波动、减持、解禁或监管函公告披露，消息面相对干净。"]

    # Bull case from quantitative strength + F10 core highlights
    f10_hint = core_highlights[0][:95] if core_highlights else (cand.core_logic[:95] if cand.core_logic else "")
    bull_parts = [
        f"归属「{cand.primary_theme_name}」{cand.leader_role}（综合分 {cand.score.composite_score:.1f} / 胜率分 {cand.tradeability.win_rate_score:.0f}）",
        f"当日 {cand.pct_chg:+.2f}% 成交 {cand.amount_yi:.1f} 亿，量能评级【{cand.volume_profile.volume_grade}】",
    ]
    if f10_hint:
        bull_parts.append(f"F10核心逻辑：{f10_hint}")
    bull_case = "；".join(bull_parts) + "。"

    # Bear risk from real body landmines + 8-dim failed/warn checks
    risk_parts: list[str] = []
    if all_flags:
        risk_parts.append(f"公告正文检出暗雷：{'、'.join(all_flags)}")
    if cand.tradeability.dev_10d_pct >= 60.0:
        risk_parts.append(f"10日指数偏离已达 {cand.tradeability.dev_10d_pct:+.1f}%（距+100%红线余 {cand.tradeability.headroom_to_100_pct:.0f}%）")
    bad_checks = [c.label for c in cand.tradeability.checks if c.status in ("fail", "warn")][:2]
    if bad_checks:
        risk_parts.append(f"量化风控扣分项：{'、'.join(bad_checks)}")
    bear_risk = "；".join(risk_parts) + "。" if risk_parts else "近 30 日未检出显著公告暗雷，重点防守大盘情绪退潮与次日竞价不及预期风险。"

    pb = cand.execution_playbook
    if landmine_level == "存在实质利空":
        tactical = f"正文检出「{'、'.join(all_flags[:2])}」等硬暗雷，哪怕盘面强势也严禁重仓格局，建议直接放弃或仅作板块情绪观察锚。"
    elif landmine_level == "需警惕暗雷":
        tactical = (
            f"虽具主线人气，但公告正文已明确提示「{'、'.join(all_flags[:2])}」，属纯情绪博弈标的——"
            f"严格按执行卡控制轻仓（≤10%），跌破硬止损 {pb.hard_stop_price:.2f} 元无条件离场。"
        )
    else:
        tactical = (
            f"消息面无明显减持/辟谣暗雷，可按「{pb.priority_tier}」执行卡在 {pb.buy_zone_low:.2f}~{pb.buy_zone_high:.2f} 元区间"
            f"依竞价与量能锚分批执行，防守止损位 {pb.hard_stop_price:.2f} 元。"
        )

    return StockDeepAudit(
        code=cand.code,
        name=cand.name,
        trade_date=trade_date,
        analyzed_at=now_str,
        mode="rule_body_audit",
        model_name="内置公告正文排雷引擎 (零费用确定性规则)",
        landmine_level=landmine_level,
        theme_purity=theme_purity,
        notice_count=len(notices_with_bodies),
        notice_digest=digest,
        landmine_flags=all_flags,
        bull_case=bull_case,
        bear_risk=bear_risk,
        tactical_advice=tactical,
        warning_note=warning_note,
    )


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    txt = (raw_text or "").strip()
    # Strip markdown code fences if model wrapped JSON
    if "```" in txt:
        m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, flags=re.S)
        if m:
            txt = m.group(1)
    start = txt.find("{")
    end = txt.rfind("}")
    if start >= 0 and end > start:
        txt = txt[start : end + 1]
    return json.loads(txt)


def analyze_stock_deep(
    *,
    cand: StockCandidate,
    trade_date: str,
    notices_with_bodies: list[tuple[RegulatoryNotice, str]],
    core_highlights: list[str],
    llm_cfg: LlmConfig,
) -> StockDeepAudit:
    """Run hybrid deep audit: uses OpenAI-compatible LLM when configured, else zero-cost Notice-Body Rule Auditor."""
    rule_audit = _build_rule_deep_audit(
        cand=cand,
        trade_date=trade_date,
        notices_with_bodies=notices_with_bodies,
        core_highlights=core_highlights,
    )

    api_key = llm_cfg.resolved_api_key()
    is_ollama = llm_cfg.provider == "ollama"
    if not llm_cfg.enabled or (not api_key and not is_ollama):
        return rule_audit

    # Build strictly grounded prompt combining real announcement full texts + verified quantitative metrics
    notice_blocks: list[str] = []
    for idx, (n, body) in enumerate(notices_with_bodies[:3], start=1):
        clean_b = clean_notice_text(body)[:1300]
        notice_blocks.append(f"【公告{idx}】{n.date} 《{n.title}》\n正文摘录：{clean_b}")
    notices_prompt = "\n\n".join(notice_blocks) if notice_blocks else "（近30日无异动/减持/风险提示/投资者关系公告）"

    highlights_txt = "\n".join(f"- {h}" for h in (core_highlights[:5] or [cand.core_logic]))
    quant_summary = (
        f"标的：{cand.name}({cand.code})，板块：{cand.board_label}，主线：{cand.primary_theme_name}，"
        f"现价 {cand.price:.2f}（{cand.pct_chg:+.2f}%），成交 {cand.amount_yi:.1f}亿，换手 {cand.turnover_pct:.1f}%，"
        f"连板 {cand.limit_up_days}板，双轨综合分 {cand.score.composite_score:.1f}，量化胜率分 {cand.tradeability.win_rate_score:.0f}，"
        f"10日指数偏离 {cand.tradeability.dev_10d_pct:+.1f}%（红线+100%），监管风险等级：{cand.tradeability.regulation_risk}，"
        f"内置规则已检出暗雷：{', '.join(rule_audit.landmine_flags) or '无'}，"
        f"执行买区 {cand.execution_playbook.buy_zone_low:.2f}~{cand.execution_playbook.buy_zone_high:.2f}元，硬止损 {cand.execution_playbook.hard_stop_price:.2f}元。"
    )

    system_prompt = (
        "你是A股短线风控与基本面排雷审核专家。你的唯一任务是基于提供的【交易所官方公告原文】与【F10主营要点】进行客观排雷与题材真伪辨别。"
        "严禁编造任何未提供的价格、财务数据或合作关系；所有数字必须严格引用输入文本。"
        "请只输出一个合法 JSON 对象，包含以下键："
        "landmine_level (必须为 '无实质暗雷' / '需警惕暗雷' / '存在实质利空' 之一), "
        "theme_purity (必须为 '主线真核心' / '产业链受益' / '概念蹭热点' 之一), "
        "notice_digest (字符串数组，1-4条，每条用一句话提炼公告原文里最关键的实话，例如减持期限、亏损额、热门业务收入占比或辟谣表态), "
        "landmine_flags (字符串数组，提炼出的简短暗雷标签，无则空数组), "
        "bull_case (字符串，1-2句话总结核心上涨逻辑), "
        "bear_risk (字符串，1-2句话直指最大隐蔽风险), "
        "tactical_advice (字符串，结合公告真伪与资金博弈给出一句话明确操作锦囊)。"
    )
    user_prompt = f"【量化与执行基准（不可篡改）】\n{quant_summary}\n\n【F10主营与核心概念】\n{highlights_txt}\n\n【近30日交易所官方公告原文】\n{notices_prompt}"

    endpoint, headers, payload, timeout = build_llm_chat_payload(
        llm_cfg,
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        max_tokens=1200,
        temperature=0.15,
        json_mode=True,
    )

    try:
        resp = requests.post(endpoint, headers=headers, json=payload, timeout=timeout)
        parsed = parse_llm_json_response(resp)

        # Merge deterministic landmine flags so LLM can never accidentally omit a hard insider-selling/halt flag
        merged_flags = list(dict.fromkeys(list(rule_audit.landmine_flags) + [str(x) for x in (parsed.get("landmine_flags") or []) if str(x).strip()]))
        lvl = str(parsed.get("landmine_level") or rule_audit.landmine_level)
        if lvl not in ("无实质暗雷", "需警惕暗雷", "存在实质利空"):
            lvl = rule_audit.landmine_level
        # Hard safety floor: if rule detected severe insider selling/halt, never downgrade below 存在实质利空
        if rule_audit.landmine_level == "存在实质利空":
            lvl = "存在实质利空"

        purity = str(parsed.get("theme_purity") or rule_audit.theme_purity)
        digest = [str(x).strip() for x in (parsed.get("notice_digest") or []) if str(x).strip()][:5] or rule_audit.notice_digest

        return StockDeepAudit(
            code=cand.code,
            name=cand.name,
            trade_date=trade_date,
            analyzed_at=datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S"),
            mode="llm",
            model_name=f"{llm_cfg.provider} / {llm_cfg.resolved_model()}",
            landmine_level=lvl,
            theme_purity=purity,
            notice_count=len(notices_with_bodies),
            notice_digest=digest,
            landmine_flags=merged_flags[:6],
            bull_case=str(parsed.get("bull_case") or rule_audit.bull_case),
            bear_risk=str(parsed.get("bear_risk") or rule_audit.bear_risk),
            tactical_advice=str(parsed.get("tactical_advice") or rule_audit.tactical_advice),
        )
    except Exception as exc:
        rule_audit.warning_note = f"LLM 接口调用失败（{exc.__class__.__name__}: {str(exc)[:80]}），已自动降级为内置公告正文排雷引擎。"
        return rule_audit
