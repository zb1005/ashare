from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from ashare_hunter.models import ThemeHeat


def _clamp(val: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, val))


MACRO_BACKDROP_PRESETS: dict[str, dict[str, Any]] = {
    "auto": {
        "id": "auto",
        "label": "🤖 自动研判（实时要闻 + 20日资金 + AI催化）",
        "short_label": "自动研判",
        "description": "结合 7×24 实时要闻、20日资金抱团与 AI 催化剂自动评估各科技题材与产业链顺逆风。",
        "theme_deltas": {},
        "chain_deltas": {},
        "summary": "自动追踪实时要闻、20日资金趋势与大模型催化，动态识别科技主线顺逆风。",
    },
    "chip_sanction_domestic": {
        "id": "chip_sanction_domestic",
        "label": "🛡️ 芯片封锁·国产替代顺风（强华为/国产芯片 · 弱海外CPO）",
        "short_label": "芯片封锁·国产替代顺风",
        "description": "美对华芯片限制/出口管制升级周期：国产替代半导体与华为自主可控链逻辑硬度最高，海外算力/CPO出口链承压。",
        "theme_deltas": {
            "domestic_sub": 16.0,
            "huawei": 15.0,
            "ai": -2.0,
            "frontier_tech": 2.0,
        },
        "chain_deltas": {
            "domestic_core": 12.0,
            "overseas_cpo": -18.0,
            "domestic_ai": 4.0,
            "frontier": 2.0,
        },
        "summary": "🛡️ 当前大环境定调【美对华芯片封锁/国产替代加速】：华为生态与国产自主可控链逻辑最硬（强顺风），海外算力/CPO出口链逆风承压。",
    },
    "overseas_ai_boom": {
        "id": "overseas_ai_boom",
        "label": "🚀 海外算力/AI基建共振（强CPO/AI算力）",
        "short_label": "海外算力/AI共振",
        "description": "北美云资本开支超预期或外部管制缓和周期：海外算力/CPO光模块与AI基建顺风共振。",
        "theme_deltas": {
            "ai": 14.0,
            "domestic_sub": 3.0,
            "huawei": 3.0,
            "frontier_tech": 4.0,
        },
        "chain_deltas": {
            "overseas_cpo": 14.0,
            "domestic_ai": 8.0,
            "domestic_core": 2.0,
            "frontier": 4.0,
        },
        "summary": "🚀 当前大环境定调【海外AI算力/资本开支共振】：海外算力/CPO光模块与AI应用链顺风领涨，国产链稳健跟随。",
    },
    "domestic_policy_tech": {
        "id": "domestic_policy_tech",
        "label": "🏛️ 政策新质生产力主升（强国产替代/前沿科技/AI）",
        "short_label": "新质生产力政策主升",
        "description": "国内顶层政策/产业催化密集落地期：自主可控、人工智能+、人形机器人/商业航天/低空经济多点顺风。",
        "theme_deltas": {
            "domestic_sub": 10.0,
            "huawei": 8.0,
            "ai": 8.0,
            "frontier_tech": 12.0,
        },
        "chain_deltas": {
            "domestic_core": 8.0,
            "domestic_ai": 8.0,
            "frontier": 10.0,
            "overseas_cpo": -2.0,
        },
        "summary": "🏛️ 当前大环境定调【国内新质生产力政策共振】：国产自主可控、AI+应用及机器人/航天/低空等政策硬科技顺风。",
    },
    "neutral": {
        "id": "neutral",
        "label": "⚖️ 仅看盘面资金（不叠加人工宏观预设）",
        "short_label": "纯盘面资金",
        "description": "仅依据多日盘面资金趋势与涨停梯队评估题材可靠性，不叠加预设偏置。",
        "theme_deltas": {},
        "chain_deltas": {},
        "summary": "⚖️ 纯盘面资金模式：完全由 20 日资金趋势与 10 日主线底蕴决定题材强弱。",
    },
}


def default_macro_backdrop() -> dict[str, Any]:
    return {
        "preset": "auto",
        "custom_note": "",
    }


_DOMESTIC_CORE_KWS = (
    "国产芯片",
    "光刻机",
    "光刻胶",
    "国家大基金",
    "中芯概念",
    "信创",
    "国产软件",
    "国产操作系统",
    "操作系统",
    "自主可控",
    "华为昇腾",
    "昇腾",
    "华为海思",
    "海思",
    "华为鸿蒙",
    "开源鸿蒙",
    "鸿蒙概念",
    "鸿蒙",
    "华为鲲鹏",
    "鲲鹏",
    "华为欧拉",
    "华为概念",
    "EDA",
    "工业母机",
    "工业软件",
    "半导体设备",
    "半导体材料",
    "存储芯片",
    "先进封装",
    "Chiplet",
    "RISC-V",
    "国产算力",
    "第三代半导体",
    "芯片概念",
    "半导体",
    "海光",
    "寒武纪",
    "龙芯",
    "麒麟",
)

_OVERSEAS_CPO_STRONG_KWS = (
    "CPO",
    "共封装光学",
    "光模块",
    "英伟达",
    "NVIDIA",
    "海外算力",
    "北美算力",
    "果链",
    "苹果概念",
    "光通信模块",
    "800G",
    "1.6T",
)

_OVERSEAS_CPO_SOFT_KWS = (
    "铜缆高速连接",
    "高速光模块",
    "MPO",
    "光芯片",
    "特斯拉概念",
)

_DOMESTIC_AI_KWS = (
    "DeepSeek",
    "智谱",
    "豆包",
    "Kimi",
    "AI智能体",
    "AI应用",
    "大模型",
    "多模态AI",
    "算力租赁",
    "东数西算",
    "数据要素",
    "数据中心",
    "AIGC",
    "AI算力",
    "云计算",
    "AI手机",
    "AI眼镜",
    "人工智能",
)

_FRONTIER_KWS = (
    "人形机器人",
    "机器人概念",
    "具身智能",
    "减速器",
    "商业航天",
    "卫星互联网",
    "低空经济",
    "eVTOL",
    "飞行汽车",
    "固态电池",
    "脑机接口",
    "可控核聚变",
    "6G",
)


def classify_supply_chain(
    *,
    matched_concepts: list[str] | None,
    core_logic: str = "",
    name: str = "",
    primary_theme_id: str = "",
    industry: str = "",
) -> tuple[str, str]:
    """Identify sub-chain macro exposure so overseas CPO chains and domestic autonomous chains are separated cleanly.

    Returns:
        (display_tag, chain_code) where chain_code is one of:
        'overseas_cpo' | 'domestic_core' | 'domestic_ai' | 'frontier' | 'general'
    """
    concepts = list(matched_concepts or [])
    hay = " ".join(concepts + [core_logic or "", name or "", industry or ""])
    hay_low = hay.lower()

    def _count_hits(kws: tuple[str, ...]) -> int:
        cnt = 0
        for kw in kws:
            k_low = kw.lower()
            if k_low in hay_low:
                cnt += 1
        return cnt

    overseas_strong = _count_hits(_OVERSEAS_CPO_STRONG_KWS)
    overseas_soft = _count_hits(_OVERSEAS_CPO_SOFT_KWS)
    domestic_hits = _count_hits(_DOMESTIC_CORE_KWS)
    ai_hits = _count_hits(_DOMESTIC_AI_KWS)
    frontier_hits = _count_hits(_FRONTIER_KWS)

    # Pure or dominant overseas CPO / optical transceiver / NVIDIA chain
    if overseas_strong >= 1:
        # Stocks with strong domestic/Huawei autonomous footprint (e.g. 华为昇腾+国产芯片+信创) stay domestic_core
        if domestic_hits >= overseas_strong + 2 and primary_theme_id in ("huawei", "domestic_sub"):
            return ("国产自主可控链", "domestic_core")
        return ("海外算力/CPO链", "overseas_cpo")

    if overseas_soft >= 2 and domestic_hits == 0 and primary_theme_id == "ai":
        return ("海外算力/CPO链", "overseas_cpo")

    if primary_theme_id in ("domestic_sub", "huawei") or domestic_hits >= 2:
        return ("国产自主可控链", "domestic_core")

    if primary_theme_id == "frontier_tech" or (frontier_hits >= 1 and domestic_hits == 0 and ai_hits == 0):
        return ("前沿硬科技链", "frontier")

    if primary_theme_id == "ai" or ai_hits >= 1:
        return ("国产AI模型应用链", "domestic_ai")

    if domestic_hits >= 1:
        return ("国产自主可控链", "domestic_core")

    return ("泛科技链", "general")


# Live 7x24 news / custom macro note semantic patterns
_SANCTION_PATTERNS = (
    r"芯片封锁",
    r"芯片禁令",
    r"出口管制",
    r"实体清单",
    r"对华.*(限制|制裁|封锁|关税|禁售|加征)",
    r"美(国|商务部|方).*(芯片|半导体|限制|制裁|关税|禁令|管制)",
    r"(禁止|限制).*(出口|对华|芯片|光刻机|英伟达|H20|B200)",
    r"关税升级",
    r"贸易摩擦",
    r"科技封锁",
    r"卡脖子",
    r"海外.*(CPO|光模块|算力).*(承压|走弱|利空|偏弱|砍单)",
)

_DOMESTIC_TAILWIND_PATTERNS = (
    r"国产替代",
    r"自主可控",
    r"国家大基金",
    r"信创.*(招标|采购|加速|推进)",
    r"华为.*(昇腾|鸿蒙|海思|发布|突破|芯片|新品|超预期)",
    r"国产(芯片|算力|光刻机|GPU|半导体).*(突破|量产|加速|替代|强)",
    r"(半导体|芯片).*(国产化|强|顺风)",
)

_OVERSEAS_AI_BOOM_PATTERNS = (
    r"英伟达.*(超预期|大涨|新高|放量|强劲|订单)",
    r"北美.*(云|算力|资本开支).*(上调|大增|超预期)",
    r"(光模块|CPO).*(订单|放量|大增|高景气|超预期|顺风)",
    r"(放松|放宽|解除).*(芯片|对华).*(管制|限制|禁令)",
    r"海外算力.*(共振|走强|顺风|爆发)",
)

_DOMESTIC_AI_PATTERNS = (
    r"DeepSeek",
    r"国产大模型",
    r"人工智能\+",
    r"AI智能体",
    r"算力基础设施",
    r"东数西算",
    r"(智谱|豆包|通义千问).*(发布|升级|突破)",
)

_FRONTIER_POLICY_PATTERNS = (
    r"人形机器人.*(量产|政策|突破|大会|订单)",
    r"具身智能",
    r"商业航天.*(发射|政策|组网|突破)",
    r"低空经济.*(政策|试点|基建|适航)",
    r"可控核聚变",
    r"脑机接口",
    r"未来产业",
)


@dataclass
class MacroReliabilityContext:
    """Resolved macro/geopolitical theme & sub-chain reliability context for a scan."""

    preset_id: str = "auto"
    preset_label: str = ""
    custom_note: str = ""
    source_summary: str = ""
    theme_deltas: dict[str, float] = field(default_factory=dict)
    chain_deltas: dict[str, float] = field(default_factory=dict)
    theme_reasons: dict[str, str] = field(default_factory=dict)
    chain_reasons: dict[str, str] = field(default_factory=dict)
    detected_signals: list[str] = field(default_factory=list)
    llm_macro_summary: str = ""


def detect_news_macro_signals(
    news_items: list[dict[str, str]] | None = None,
    custom_note: str = "",
) -> dict[str, Any]:
    """Extract deterministic geopolitical/policy tailwind & headwind signals from live news and user macro note."""
    texts: list[tuple[str, float]] = []
    if custom_note and custom_note.strip():
        # User-provided current macro environment note carries stronger explicit weight
        texts.append((custom_note.strip(), 1.8))
    for n in (news_items or []):
        body = f"{n.get('title', '')} {n.get('summary', '')}".strip()
        if body:
            texts.append((body, 1.0))

    counts = {
        "sanction": 0.0,
        "domestic_policy": 0.0,
        "overseas_ai": 0.0,
        "domestic_ai": 0.0,
        "frontier_policy": 0.0,
    }
    matched_titles: dict[str, list[str]] = {k: [] for k in counts}

    for txt, weight in texts:
        short = txt[:34]
        if any(re.search(p, txt, flags=re.IGNORECASE) for p in _SANCTION_PATTERNS):
            counts["sanction"] += weight
            if len(matched_titles["sanction"]) < 2:
                matched_titles["sanction"].append(short)
        if any(re.search(p, txt, flags=re.IGNORECASE) for p in _DOMESTIC_TAILWIND_PATTERNS):
            counts["domestic_policy"] += weight
            if len(matched_titles["domestic_policy"]) < 2:
                matched_titles["domestic_policy"].append(short)
        if any(re.search(p, txt, flags=re.IGNORECASE) for p in _OVERSEAS_AI_BOOM_PATTERNS):
            counts["overseas_ai"] += weight
            if len(matched_titles["overseas_ai"]) < 2:
                matched_titles["overseas_ai"].append(short)
        if any(re.search(p, txt, flags=re.IGNORECASE) for p in _DOMESTIC_AI_PATTERNS):
            counts["domestic_ai"] += weight
            if len(matched_titles["domestic_ai"]) < 2:
                matched_titles["domestic_ai"].append(short)
        if any(re.search(p, txt, flags=re.IGNORECASE) for p in _FRONTIER_POLICY_PATTERNS):
            counts["frontier_policy"] += weight
            if len(matched_titles["frontier_policy"]) < 2:
                matched_titles["frontier_policy"].append(short)

    theme_deltas: dict[str, float] = {
        "domestic_sub": 0.0,
        "huawei": 0.0,
        "ai": 0.0,
        "frontier_tech": 0.0,
    }
    chain_deltas: dict[str, float] = {
        "domestic_core": 0.0,
        "overseas_cpo": 0.0,
        "domestic_ai": 0.0,
        "frontier": 0.0,
    }
    signals: list[str] = []

    if counts["sanction"] > 0:
        w = min(counts["sanction"], 2.5)
        theme_deltas["domestic_sub"] += round(6.5 * w, 1)
        theme_deltas["huawei"] += round(6.0 * w, 1)
        chain_deltas["domestic_core"] += round(6.0 * w, 1)
        chain_deltas["overseas_cpo"] -= round(8.5 * w, 1)
        signals.append(f"🛡️ 芯片封锁/关税管制信号（利好国产替代与华为，压制海外CPO链）")

    if counts["domestic_policy"] > 0:
        w = min(counts["domestic_policy"], 2.2)
        theme_deltas["domestic_sub"] += round(4.5 * w, 1)
        theme_deltas["huawei"] += round(4.5 * w, 1)
        chain_deltas["domestic_core"] += round(4.0 * w, 1)
        signals.append("🏛️ 自主可控/国产替代与华为生态催化活跃")

    if counts["overseas_ai"] > 0:
        w = min(counts["overseas_ai"], 2.2)
        theme_deltas["ai"] += round(5.5 * w, 1)
        chain_deltas["overseas_cpo"] += round(7.0 * w, 1)
        signals.append("🚀 海外AI算力/CPO景气度催化")

    if counts["domestic_ai"] > 0:
        w = min(counts["domestic_ai"], 2.0)
        theme_deltas["ai"] += round(4.0 * w, 1)
        chain_deltas["domestic_ai"] += round(4.5 * w, 1)
        signals.append("🤖 国产大模型/AI智能体政策与产业催化")

    if counts["frontier_policy"] > 0:
        w = min(counts["frontier_policy"], 2.0)
        theme_deltas["frontier_tech"] += round(5.0 * w, 1)
        chain_deltas["frontier"] += round(4.5 * w, 1)
        signals.append("🛰️ 前沿硬科技（机器人/商业航天/低空）产业催化")

    for k in theme_deltas:
        theme_deltas[k] = round(_clamp(theme_deltas[k], -20.0, 22.0), 1)
    for k in chain_deltas:
        chain_deltas[k] = round(_clamp(chain_deltas[k], -22.0, 20.0), 1)

    return {
        "counts": counts,
        "theme_deltas": theme_deltas,
        "chain_deltas": chain_deltas,
        "signals": signals,
        "matched_titles": matched_titles,
    }


def _reliability_grade(score: float) -> str:
    if score >= 74.0:
        return "🟢 强顺风硬主线"
    if score >= 58.0:
        return "🔵 景气顺风"
    if score >= 44.0:
        return "🟡 结构分化"
    return "🟠 宏观逆风承压"


def _stock_reliability_label(score: float) -> str:
    if score >= 74.0:
        return "🟢 硬逻辑顺风"
    if score >= 58.0:
        return "🔵 景气顺风"
    if score >= 44.0:
        return "🟡 中性轮动"
    return "🟠 宏观逆风承压"


def evaluate_theme_macro_reliability(
    *,
    themes: list[ThemeHeat],
    news_items: list[dict[str, str]] | None = None,
    backdrop_cfg: dict[str, Any] | None = None,
    llm_macro_cache: dict[str, Any] | None = None,
    adjust_heat_score: bool = True,
) -> MacroReliabilityContext:
    """Fuse macro preset, user note, live 7x24 news, cached LLM macro verdicts, and 20d capital persistence.

    Mutates `themes` in-place to populate `reliability_score`, `reliability_grade`,
    `macro_tailwind_reason`, and `macro_delta`, and optionally nudges `heat_score` within a safe bound (±7 pts)
    when a clear macro tailwind/headwind is active.
    """
    cfg = backdrop_cfg or default_macro_backdrop()
    preset_id = str(cfg.get("preset") or "auto").strip()
    if preset_id not in MACRO_BACKDROP_PRESETS:
        preset_id = "auto"
    preset = MACRO_BACKDROP_PRESETS[preset_id]
    custom_note = str(cfg.get("custom_note") or "").strip()

    theme_deltas: dict[str, float] = {t.theme_id: 0.0 for t in themes}
    chain_deltas: dict[str, float] = {
        "domestic_core": 0.0,
        "overseas_cpo": 0.0,
        "domestic_ai": 0.0,
        "frontier": 0.0,
        "general": 0.0,
    }
    theme_reasons: dict[str, str] = {}
    chain_reasons: dict[str, str] = {}
    detected_signals: list[str] = []

    # 1. Explicit user macro preset
    for tid, d in (preset.get("theme_deltas") or {}).items():
        theme_deltas[tid] = theme_deltas.get(tid, 0.0) + float(d)
    for cid, d in (preset.get("chain_deltas") or {}).items():
        chain_deltas[cid] = chain_deltas.get(cid, 0.0) + float(d)

    # 2. Live 7x24 news + custom macro note (skipped only in pure 'neutral' preset unless custom_note provided)
    if preset_id != "neutral" or custom_note:
        news_sig = detect_news_macro_signals(
            news_items=news_items if preset_id != "neutral" else [],
            custom_note=custom_note,
        )
        # Blend gently if an explicit non-auto preset already carries bias
        news_scale = 0.55 if preset_id not in ("auto", "neutral") else 1.0
        for tid, d in news_sig["theme_deltas"].items():
            theme_deltas[tid] = theme_deltas.get(tid, 0.0) + float(d) * news_scale
        for cid, d in news_sig["chain_deltas"].items():
            chain_deltas[cid] = chain_deltas.get(cid, 0.0) + float(d) * news_scale
        detected_signals.extend(news_sig["signals"])

    # 3. Cached DeepSeek / LLM macro theme reliability verdicts (from prior AI catalyst review)
    llm_macro_summary = ""
    if llm_macro_cache and preset_id != "neutral":
        llm_macro_summary = str(llm_macro_cache.get("macro_environment_summary") or "").strip()
        for tv in (llm_macro_cache.get("theme_reliability_verdicts") or []):
            if not isinstance(tv, dict):
                continue
            tid = str(tv.get("theme_id") or "").strip()
            if tid not in theme_deltas:
                continue
            try:
                sc = float(tv.get("reliability_score") or 60.0)
            except (TypeError, ValueError):
                sc = 60.0
            llm_delta = _clamp((sc - 60.0) * 0.45, -14.0, 14.0)
            theme_deltas[tid] += llm_delta
            r_txt = str(tv.get("reason") or "").strip()
            if r_txt:
                theme_reasons[tid] = f"AI研判：{r_txt}"

        sb = llm_macro_cache.get("subchain_bias") or {}
        if isinstance(sb, dict):
            for cid in ("domestic_core", "overseas_cpo", "domestic_ai", "frontier"):
                if cid in sb:
                    try:
                        chain_deltas[cid] += _clamp(float(sb[cid]), -15.0, 15.0) * 0.75
                    except (TypeError, ValueError):
                        pass
            sb_note = str(sb.get("note") or "").strip()
            if sb_note:
                chain_reasons["global"] = sb_note

    # Clamp final macro deltas
    for tid in theme_deltas:
        theme_deltas[tid] = round(_clamp(theme_deltas[tid], -22.0, 24.0), 1)
    for cid in chain_deltas:
        chain_deltas[cid] = round(_clamp(chain_deltas[cid], -24.0, 20.0), 1)

    # 4. Score every ThemeHeat by fusing 20d capital verification + macro reliability delta
    for item in themes:
        tid = item.theme_id
        md = item.multiday_heat_score if item.multiday_heat_score > 0 else item.heat_score
        m_delta = theme_deltas.get(tid, 0.0)

        # Base reliability verified by real multi-day money flow
        cap_part = _clamp((md - 48.0) * 0.36, -12.0, 18.0)
        ret20_part = (
            8.0
            if item.avg_ret_20d_pct >= 12.0
            else (4.0 if item.avg_ret_20d_pct >= 4.0 else (-6.0 if item.avg_ret_20d_pct <= -6.0 else 0.0))
        )
        mainline_part = 6.0 if item.is_mainline else 0.0
        rel_score = round(_clamp(54.0 + cap_part + ret20_part + mainline_part + m_delta, 15.0, 98.0), 1)

        item.macro_delta = m_delta
        item.reliability_score = rel_score
        item.reliability_grade = _reliability_grade(rel_score)

        # Build concise human-readable macro tailwind/headwind reason
        if tid in theme_reasons:
            reason = theme_reasons[tid]
        elif m_delta >= 8.0:
            if tid in ("domestic_sub", "huawei"):
                reason = "芯片封锁/自主可控大环境强顺风，政策与国产替代逻辑硬度高"
            elif tid == "ai":
                reason = "AI 算力与大模型产业催化强顺风，多日资金持续聚焦"
            else:
                reason = "政策新质生产力催化顺风，产业景气度上行"
        elif m_delta <= -6.0:
            reason = "受外部地缘/管制或宏观逆风压制，板块容错率偏低，谨防脉冲套人"
        elif item.is_mainline and md >= 55.0:
            reason = f"近10日资金持续抱团验证（多日底蕴 {md:.0f}），主线逻辑较可靠"
        elif md < 40.0 and item.avg_ret_20d_pct <= 0:
            reason = "缺连续多日资金验证，偏短线轮动博弈，逻辑硬度一般"
        else:
            reason = "宏观面中性，重点跟踪 5/20 日资金持续性与前排真龙强度"
        item.macro_tailwind_reason = reason

        # Bounded heat_score calibration when a clear macro tailwind/headwind is active
        if adjust_heat_score and abs(m_delta) >= 3.0:
            heat_nudge = _clamp(m_delta * 0.45, -10.0, 10.0)
            item.heat_score = round(_clamp(item.heat_score + heat_nudge, 0.0, 100.0), 1)

    if adjust_heat_score:
        # Reliable themes matter MORE than noisy 1-day heat spikes:
        # rank themes by 62% heat_score + 38% reliability_score so hard-logic mainlines anchor the board.
        themes.sort(
            key=lambda h: (
                0 if h.reliability_score < 44.0 else 1,
                h.heat_score * 0.62 + h.reliability_score * 0.38,
                h.reliability_score,
            ),
            reverse=True,
        )
        for item in themes:
            item.is_mainline = False
        for idx, item in enumerate(themes):
            is_headwind = item.reliability_score < 44.0
            is_hard_tailwind = item.reliability_score >= 74.0
            has_today_cluster = (item.zt_count >= 2 or item.strong_count >= 4)
            has_multiday_cluster = (
                item.zt_count_10d >= 6 and item.multiday_heat_score >= 48.0 and item.avg_pct_chg > -3.0
            )
            if is_headwind:
                # Macro-headwind themes cannot take mainline slots unless self-verified by massive breadth
                if idx < 2 and item.heat_score >= 70.0 and item.zt_count >= 5:
                    item.is_mainline = True
                continue
            if idx < 2 and (
                (item.heat_score >= 44.0 and (has_today_cluster or has_multiday_cluster))
                or (is_hard_tailwind and item.heat_score >= 38.0 and (has_today_cluster or has_multiday_cluster or item.avg_ret_20d_pct >= 3.0))
            ):
                item.is_mainline = True
            elif idx == 0 and item.heat_score >= 40.0 and (
                item.zt_count >= 3
                or item.strong_count >= 5
                or (item.zt_count_10d >= 8 and item.avg_pct_chg > -2.5)
                or is_hard_tailwind
            ):
                item.is_mainline = True

    # Build top-level summary string
    summary_parts: list[str] = []
    if preset_id != "auto":
        summary_parts.append(preset["summary"])
    if custom_note:
        summary_parts.append(f"自定义宏观锚：「{custom_note[:60]}」")
    if llm_macro_summary:
        summary_parts.append(f"AI宏观定调：{llm_macro_summary[:90]}")
    if detected_signals and preset_id == "auto":
        summary_parts.append("；".join(detected_signals[:2]))
    source_summary = " ｜ ".join(summary_parts) if summary_parts else preset["summary"]

    # Sub-chain explanations
    if chain_deltas["overseas_cpo"] <= -8.0:
        chain_reasons["overseas_cpo"] = "美对华芯片限制/关税压制海外算力与CPO出口链，逻辑承压慎追高"
    elif chain_deltas["overseas_cpo"] >= 8.0:
        chain_reasons["overseas_cpo"] = "海外AI资本开支与光模块景气共振，CPO出口链顺风"
    if chain_deltas["domestic_core"] >= 6.0:
        chain_reasons["domestic_core"] = "芯片封锁倒逼国产替代与华为自主可控加速，战略底色最硬"
    if chain_deltas["domestic_ai"] >= 5.0:
        chain_reasons["domestic_ai"] = "国产大模型/AI应用生态降本扩量，内需算力与智能体景气顺风"
    if chain_deltas["frontier"] >= 5.0:
        chain_reasons["frontier"] = "未来产业政策密集落地，机器人/航天/低空前沿科技催化活跃"

    return MacroReliabilityContext(
        preset_id=preset_id,
        preset_label=preset["short_label"],
        custom_note=custom_note,
        source_summary=source_summary,
        theme_deltas=theme_deltas,
        chain_deltas=chain_deltas,
        theme_reasons=theme_reasons,
        chain_reasons=chain_reasons,
        detected_signals=detected_signals,
        llm_macro_summary=llm_macro_summary,
    )


def evaluate_stock_theme_reliability(
    *,
    theme_heat: ThemeHeat | None,
    supply_chain_tag: str,
    sub_chain_code: str,
    macro_ctx: MacroReliabilityContext | None,
) -> tuple[float, str, str]:
    """Compute stock-level theme & sub-chain macro reliability score (0-100), badge label, and note."""
    base = theme_heat.reliability_score if theme_heat is not None else 56.0
    chain_delta = (macro_ctx.chain_deltas.get(sub_chain_code, 0.0) if macro_ctx else 0.0)
    # Apply sub-chain delta on top of theme reliability (so overseas CPO inside AI gets cleanly separated from domestic AI/Huawei)
    eff_chain_adj = chain_delta * 0.85
    if sub_chain_code == "overseas_cpo" and chain_delta <= -8.0:
        # Overseas CPO under chip sanctions faces direct headwind even if domestic AI theme stays warm
        eff_chain_adj = min(eff_chain_adj, chain_delta * 1.15)
    elif sub_chain_code == "domestic_core" and chain_delta >= 6.0:
        eff_chain_adj = max(eff_chain_adj, chain_delta * 0.70)

    final_score = round(_clamp(base + eff_chain_adj, 15.0, 98.0), 1)
    label = _stock_reliability_label(final_score)

    if macro_ctx and sub_chain_code in macro_ctx.chain_reasons:
        note = f"{supply_chain_tag}：{macro_ctx.chain_reasons[sub_chain_code]}"
    elif theme_heat and theme_heat.macro_tailwind_reason:
        note = f"{supply_chain_tag} · {theme_heat.macro_tailwind_reason}"
    else:
        note = f"{supply_chain_tag} · 宏观面中性，重点看多日资金与真龙身位"

    return final_score, label, note
