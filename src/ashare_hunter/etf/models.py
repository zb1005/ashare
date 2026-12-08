from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from ashare_hunter.models import DailyBar, MinuteBar


def infer_etf_prefix(code: str) -> str:
    c = code.strip()
    if c.startswith(("5", "6")):
        return "sh"
    return "sz"


class EtfSettings(BaseModel):
    sina_pages_to_scan: int = 18
    meta_cache_ttl_days: int = 14
    kline_days: int = 120
    min_scale_yi: float = 5.0
    min_daily_amount_yi: float = 0.2
    dynamic_radar_max: int = 6
    dynamic_radar_min_scale_yi: float = 12.0
    dynamic_radar_min_amount_yi: float = 1.0


class EtfSectorDef(BaseModel):
    id: str
    name: str
    category: str
    include_keywords: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=list)
    seed_codes: list[str] = Field(default_factory=list)


class EtfSectorConfig(BaseModel):
    etf: EtfSettings = Field(default_factory=EtfSettings)
    sectors: list[EtfSectorDef] = Field(default_factory=list)


def find_default_etf_config_path() -> Path:
    env_path = os.getenv("ASHARE_ETF_CONFIG_PATH")
    if env_path and Path(env_path).exists():
        return Path(env_path)
    candidates = [
        Path.cwd() / "config" / "etf_sectors.yaml",
        Path(__file__).resolve().parents[3] / "config" / "etf_sectors.yaml",
    ]
    for p in candidates:
        if p.exists():
            return p
    return candidates[0]


def load_etf_config(config_path: str | Path | None = None) -> EtfSectorConfig:
    path = Path(config_path) if config_path else find_default_etf_config_path()
    raw: dict[str, Any] = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    return EtfSectorConfig.model_validate(raw)


class EtfMeta(BaseModel):
    code: str
    tracking_index: str = ""
    report_scale_yi: float = 0.0
    share_yi: float = 0.0


class EtfQuote(BaseModel):
    code: str
    name: str
    price: float = 0.0
    prev_close: float = 0.0
    open_price: float = 0.0
    high: float = 0.0
    low: float = 0.0
    pct_chg: float = 0.0
    volume_hands: float = 0.0
    amount_yi: float = 0.0
    turnover_pct: float = 0.0
    volume_ratio: float = 1.0
    scale_yi: float = 0.0          # 实时流通规模（亿元，来自腾讯实时份额×现价）
    iopv: float = 0.0              # 实时参考净值 IOPV
    premium_pct: float = 0.0       # 场内实时折溢价率（%，正=溢价，负=折价）
    shares_yi: float = 0.0         # 实时总份额（亿份）
    timestamp: str = ""


class EtfSnapshot(BaseModel):
    trade_date: str
    captured_at: str
    data_source: str = "live"
    quotes: dict[str, EtfQuote] = Field(default_factory=dict)
    meta: dict[str, EtfMeta] = Field(default_factory=dict)
    daily_bars: dict[str, list[DailyBar]] = Field(default_factory=dict)
    minute_bars: dict[str, list[MinuteBar]] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class EtfPeerBrief(BaseModel):
    code: str
    name: str
    scale_yi: float = 0.0
    amount_yi: float = 0.0


class EtfSwingCheck(BaseModel):
    label: str
    status: str = "pass"           # pass | warn | fail
    detail: str = ""
    impact: float = 0.0


class EtfSwingMetrics(BaseModel):
    ma5: float = 0.0
    ma10: float = 0.0
    ma20: float = 0.0
    ma60: float = 0.0
    bias_ma20_pct: float = 0.0
    bias_ma60_pct: float = 0.0
    ma20_slope_pct: float = 0.0       # MA20 近5日斜率（%）
    ma60_slope_pct: float = 0.0       # MA60 近10日斜率（%）
    weekly_trend: str = "周线震荡"    # 周线多头共振 / 周线筑底拐头 / 周线震荡 / 周线空头压制
    trend_state: str = "震荡整理"     # 多头上升 / 震荡筑底 / 震荡整理 / 高位钝化 / 空头下行
    ret_5d_pct: float = 0.0
    ret_20d_pct: float = 0.0
    ret_60d_pct: float = 0.0
    rs_vs_hs300_5d: float = 0.0       # 近5日相对沪深300超额收益（%）
    rs_vs_hs300_20d: float = 0.0      # 近20日相对沪深300超额收益（%）
    rs_accel_pct: float = 0.0         # 相对强弱加速度（短期RS相对中期RS加速值）
    rsi14: float = 50.0
    macd_dif: float = 0.0
    macd_dea: float = 0.0
    macd_hist: float = 0.0
    macd_signal: str = "中性"         # 金叉走强 / 红柱放大 / 绿柱缩短 / 死叉偏弱
    divergence_signal: str = ""       # ⚡ 日线底背离 / ⚠️ 日线顶背离
    boll_upper: float = 0.0
    boll_mid: float = 0.0
    boll_lower: float = 0.0
    boll_pos_pct: float = 50.0        # 布林带位置 0%=下轨 50%=中轨 100%=上轨
    boll_squeeze: bool = False        # 布林带极致收口变盘窗口
    pos_60d_pct: float = 50.0         # 60日高低箱体百分位 0%-100%
    high_60d: float = 0.0
    low_60d: float = 0.0
    atr14_pct: float = 1.5            # ATR(14) 日均波动幅度（%）
    iopv: float = 0.0                 # 实时参考净值 IOPV
    premium_pct: float = 0.0          # 实时折溢价率（%）
    premium_status: str = "折溢价正常"  # 严重溢价警戒 / 溢价偏高 / 折溢价正常 / 场内折价垫
    share_flow_5d_yi: float = 0.0     # 近5日官方份额净申赎资金估算（亿元）
    share_chg_5d_pct: float = 0.0     # 近5日份额变动率（%）
    share_flow_label: str = ""        # 机构大举申购 / 温和净申购 / 份额平稳 / 温和净赎回 / 资金大举赎回
    reversal_tag: str = ""            # 🔥 底部转强(左转右) / 💥 布林收口变盘 / ⚡ 日线底背离 / ⚠️ 日线顶背离 / 🚨 高溢价陷阱
    vwap: float = 0.0
    vwap_diff_pct: float = 0.0
    vol_ratio_prev1d: float = 1.0
    vol_ratio_5d: float = 1.0
    vol_ratio_20d: float = 1.0
    up_vol_ratio_pct: float = 50.0
    volume_grade: str = "平量承接"
    daily_series: list[dict[str, float | str]] = Field(default_factory=list)
    intraday_points: list[dict[str, float | str]] = Field(default_factory=list)


class EtfSwingPlan(BaseModel):
    signal_side: str = "观望"         # 右侧买点 / 左侧低吸 / 持有观望 / 逢高止盈 / 弱势回避
    signal_label: str = "震荡观察"    # 右侧趋势低吸 / 右侧突破启动 / 底部转强(左转右) / 左侧超跌低吸 / 破位止损 · 立即清仓 / 高位分批止盈 / 高溢价回避 ...
    action_verb: str = "观望等待"     # 明确4字指令：右侧低吸 / 突破首仓 / 左侧试错 / 先卖一半 / 立即清仓 / 严禁追溢 / 继续格局 / 空仓回避
    priority_tier: str = "持有观望"   # S级波段焦点 / A级优选波段 / B级轻仓试错 / 逢高减仓 / 破位止损 / 持有观望
    win_rate_score: float = 60.0      # 7维波段胜率合规分 (0-100)
    actionable: bool = False          # 是否属于当前可操作买点（右侧或左侧）
    buy_zone_low: float = 0.0
    buy_zone_high: float = 0.0
    add_support_price: float = 0.0    # 二次加仓/强支撑参考位
    take_profit_1: float = 0.0        # 第一分批止盈位
    take_profit_2: float = 0.0        # 波段高目标位
    stop_loss_price: float = 0.0      # 波段止损参考位
    risk_reward_ratio: float = 0.0    # 估算盈亏比（目标收益 / 止损空间）
    position_hint: str = ""           # 仓位建议，如 "单板块 10%-15%，分2批介入"
    action_plan: str = ""
    sell_guidance: str = ""           # 持仓者专属卖出/移动止盈/清仓指导（每只 ETF 都有！）
    strong_branch: str = ""           # 如果-那么分支1：强势突破/确认
    dip_branch: str = ""              # 如果-那么分支2：回踩低吸/分批加仓
    exit_branch: str = ""             # 如果-那么分支3：破位止损/高溢价放弃红线
    volume_guide: str = ""
    checks: list[EtfSwingCheck] = Field(default_factory=list)


class EtfScoreBreakdown(BaseModel):
    trend_score: float = 0.0          # 右侧趋势与动量得分 (0-100)
    value_pos_score: float = 0.0      # 左侧位置与赔率得分 (0-100)
    volume_score: float = 0.0         # 量价承接与流动性得分 (0-100)
    swing_score: float = 0.0          # 波段综合评分 (0-100)


class EtfWatchlistItem(BaseModel):
    code: str
    name: str = ""
    custom_label: str = ""
    added_at: str = ""


class EtfMacroRegime(BaseModel):
    """Cross-asset quantitative market risk appetite & style regime (Equity-Bond + Growth/Value + Small/Large + Global)."""

    risk_appetite_score: float = 50.0             # 0-100: >=65 Risk-On 进攻, 42-64 结构均衡, <42 Risk-Off 防御避险
    risk_appetite_label: str = "结构均衡"          # 进攻风险偏好(Risk-On) / 结构轮动均衡 / 防御避险偏好(Risk-Off)
    dominant_style: str = "均衡轮动"               # 科技成长进攻 / 中小盘高弹性 / 顺周期景气 / 红利避险防御 / 均衡轮动
    bond_30y_ret_5d: float = 0.0                  # 30年国债ETF(511090) 近5日涨幅（股债跷跷板核心锚）
    bond_30y_ret_20d: float = 0.0                 # 30年国债ETF 近20日涨幅
    equity_bond_signal: str = "股债中性"           # 股强债弱(Risk-On) / 股债双强(宽流动性) / 债强股弱(Risk-Off避险) / 股债中性
    growth_vs_value_5d: float = 0.0               # (科创50+创业板+科创100) vs (红利低波+银行) 5日剪刀差
    growth_vs_value_20d: float = 0.0              # 成长 vs 红利 20日剪刀差
    small_vs_large_20d: float = 0.0               # (中证1000+中证2000) vs (沪深300+上证50) 20日剪刀差
    gold_ret_20d: float = 0.0                     # 黄金实物 20日涨幅（地缘/避险温度计）
    hstech_ret_20d: float = 0.0                   # 恒生科技 20日涨幅（外资风险偏好锚）
    nasdaq_ret_20d: float = 0.0                   # 纳指100 20日涨幅（全球科技风偏锚）
    style_summary: str = ""
    allocation_hint: str = ""


class MacroNewsItem(BaseModel):
    time: str = ""
    source: str = ""
    category: str = ""
    title: str = ""
    summary: str = ""


class MacroNarrative(BaseModel):
    title: str                                    # 主线叙事名，如「政治局稳市定调 + 科技自主可控」
    driver: str                                   # 核心驱动逻辑（政策/景气/资金/海外）
    sustainability: str = "阶段政策催化"           # 中期主升逻辑 / 阶段政策催化 / 短期情绪轮动
    beneficiary_sectors: list[str] = Field(default_factory=list)


class EtfSectorLogicVerdict(BaseModel):
    code: str
    name: str = ""
    logic_grade: str = "景气反转催化"              # 硬核主线逻辑 / 景气反转催化 / 防御对冲逻辑 / 纯技术反抽(缺逻辑) / 逻辑承压警示
    logic_score_delta: float = 0.0                # -10 ~ +10 逻辑置信度校准（不可突破 IOPV/破位硬风控！）
    logic_thesis: str = ""                        # 1句话核心波段逻辑
    falsification_point: str = ""                 # 1句话逻辑证伪信号


class EtfMacroBrief(BaseModel):
    """Hybrid Macro Strategist output: synthesizes Cross-Asset Risk Appetite + Live Financial News + ETF Flows via LLM (or rule fallback)."""

    trade_date: str
    generated_at: str
    mode: str = "rule_macro_engine"               # "llm" | "rule_macro_engine"
    model_name: str = "跨资产量化主线引擎 (未配置大模型)"
    risk_appetite_verdict: str = ""
    main_narratives: list[MacroNarrative] = Field(default_factory=list)
    allocation_strategy: str = ""
    macro_risks: list[str] = Field(default_factory=list)
    sector_verdicts: list[EtfSectorLogicVerdict] = Field(default_factory=list)
    news_headlines: list[MacroNewsItem] = Field(default_factory=list)
    warning_note: str = ""


class EtfSingleLogicAudit(BaseModel):
    """Deep per-ETF swing logic & macro-fit audit for the ETF Detail Drawer."""

    code: str
    name: str
    sector_name: str
    trade_date: str
    analyzed_at: str
    mode: str = "rule_macro_engine"
    model_name: str = "跨资产量化主线引擎"
    logic_grade: str = "景气反转催化"
    macro_fit: str = "风格中性"                    # 顺风契合 / 防御对冲 / 逆风博弈 / 风格中性
    core_logic: str = ""
    catalyst_watch: str = ""
    falsification_risk: str = ""
    tactical_advice: str = ""
    matched_news: list[str] = Field(default_factory=list)
    warning_note: str = ""


class EtfCandidate(BaseModel):
    sector_id: str
    sector_name: str
    category: str
    code: str
    name: str
    tracking_index: str = ""
    scale_yi: float = 0.0             # 实时规模（亿元）
    report_scale_yi: float = 0.0      # 季报规模（亿元，若已拉取）
    peer_count: int = 1               # 同板块参与比对的 ETF 数量
    top_peers: list[EtfPeerBrief] = Field(default_factory=list)
    is_watchlist: bool = False        # 是否在用户自选列表中
    is_custom_only: bool = False      # 是否为用户手动添加的非板块第1自选标的
    is_dynamic_discovery: bool = False  # 是否由「全市场黑马雷达」动态发现的非预设新兴强势板块
    risk_style: str = "均衡宽基"       # 进攻成长 / 顺周期景气 / 防御红利避险 / 均衡宽基 / 跨境外盘
    logic_grade: str = ""             # AI/宏观逻辑评级：硬核主线逻辑 / 景气反转催化 / 防御对冲逻辑 / 纯技术反抽(缺逻辑) / 逻辑承压警示
    logic_thesis: str = ""            # 一句话波段核心逻辑
    logic_falsification: str = ""     # 一句话逻辑证伪红线
    logic_score_delta: float = 0.0    # 逻辑置信度校准分 (-10 ~ +10)

    price: float = 0.0
    pct_chg: float = 0.0
    amount_yi: float = 0.0
    turnover_pct: float = 0.0

    metrics: EtfSwingMetrics = Field(default_factory=EtfSwingMetrics)
    plan: EtfSwingPlan = Field(default_factory=EtfSwingPlan)
    score: EtfScoreBreakdown = Field(default_factory=EtfScoreBreakdown)
    reasons: list[str] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)


class EtfScanReport(BaseModel):
    report_id: str
    generated_at: str
    trade_date: str
    data_source: str = "live"
    total_sectors: int = 0
    market_regime: str = ""           # 全市场顺风做多 / 结构轮动精选 / 偏弱防守低吸
    breadth_above_ma20_pct: float = 50.0
    position_advice: str = ""
    national_team_hint: str = ""
    macro_regime: EtfMacroRegime = Field(default_factory=EtfMacroRegime)
    macro_brief: EtfMacroBrief | None = None
    focus_picks: list[EtfCandidate] = Field(default_factory=list)  # TOP 3 多元化高胜率执行焦点
    right_buy_picks: list[EtfCandidate] = Field(default_factory=list)
    left_buy_picks: list[EtfCandidate] = Field(default_factory=list)
    all_etfs: list[EtfCandidate] = Field(default_factory=list)
    watchlist_etfs: list[EtfCandidate] = Field(default_factory=list)
    momentum_ranking: list[dict[str, Any]] = Field(default_factory=list)
    oversold_ranking: list[dict[str, Any]] = Field(default_factory=list)
    summary_notes: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)
