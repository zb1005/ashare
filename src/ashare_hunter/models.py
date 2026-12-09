from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class SessionType(str, Enum):
    AUCTION = "auction"
    MIDDAY = "midday"
    TAIL = "tail"
    CLOSE = "close"


class BoardType(str, Enum):
    MAIN = "main"        # 沪深主板 (10%)
    CHINEXT = "chinext"  # 创业板 300/301 (20%)
    STAR = "star"        # 科创板 688 (20%)
    BSE = "bse"          # 北交所 8/4/92 (30%)


def infer_board_type(code: str) -> BoardType:
    c = code.strip()
    if c.startswith(("300", "301")):
        return BoardType.CHINEXT
    if c.startswith(("688", "588")):
        return BoardType.STAR
    if c.startswith(("8", "4", "92")):
        return BoardType.BSE
    return BoardType.MAIN


def infer_market_prefix(code: str) -> str:
    c = code.strip()
    if c.startswith(("6", "9", "5")):
        return "sh"
    if c.startswith(("0", "3", "1")):
        return "sz"
    return "bj"


def limit_pct_for_board(board: BoardType) -> float:
    if board in (BoardType.CHINEXT, BoardType.STAR):
        return 20.0
    if board == BoardType.BSE:
        return 30.0
    return 10.0


class IndexQuote(BaseModel):
    code: str
    name: str
    price: float = 0.0
    prev_close: float = 0.0
    pct_chg: float = 0.0
    amount_yi: float = 0.0


class StockQuote(BaseModel):
    code: str
    name: str
    price: float = 0.0
    prev_close: float = 0.0
    open_price: float = 0.0
    high: float = 0.0
    low: float = 0.0
    pct_chg: float = 0.0
    volume_hands: float = 0.0
    amount_yi: float = 0.0          # 成交额（亿元）
    turnover_pct: float = 0.0       # 换手率（%）
    volume_ratio: float = 1.0       # 量比
    float_mv_yi: float = 0.0        # 流通市值（亿元）
    total_mv_yi: float = 0.0        # 总市值（亿元）
    limit_up_price: float = 0.0
    limit_down_price: float = 0.0
    bid1_price: float = 0.0
    bid1_vol_hands: float = 0.0
    ask1_price: float = 0.0
    ask1_vol_hands: float = 0.0
    timestamp: str = ""
    industry: str = ""

    @property
    def board(self) -> BoardType:
        return infer_board_type(self.code)

    @property
    def is_st(self) -> bool:
        upper = self.name.upper()
        return "ST" in upper or "退" in self.name

    @property
    def is_limit_up(self) -> bool:
        if self.limit_up_price > 0 and self.price > 0:
            return self.price >= self.limit_up_price - 0.015
        lp = limit_pct_for_board(self.board)
        return self.pct_chg >= (lp - 0.35)

    @property
    def is_one_word_limit_up(self) -> bool:
        return (
            self.is_limit_up
            and self.open_price > 0
            and abs(self.open_price - self.high) <= 0.015
            and abs(self.low - self.high) <= 0.015
        )

    @property
    def bid1_seal_yi(self) -> float:
        if self.bid1_price > 0 and self.bid1_vol_hands > 0:
            return round((self.bid1_price * self.bid1_vol_hands * 100.0) / 1e8, 3)
        return 0.0


class LimitPoolItem(BaseModel):
    code: str
    name: str
    pool_type: str  # ZT, ZB, DT, QS, YZT
    price: float = 0.0
    pct_chg: float = 0.0
    amount_yi: float = 0.0
    float_mv_yi: float = 0.0
    turnover_pct: float = 0.0
    limit_up_days: int = 0          # 连板数 lbc
    first_seal_time: str = ""       # 首封时间 HH:MM:SS
    last_seal_time: str = ""        # 末封时间 HH:MM:SS
    seal_amount_yi: float = 0.0     # 封板资金（亿元）
    broken_count: int = 0           # 炸板次数 zbc
    zt_stat_days: int = 0           # N天M板中的N
    zt_stat_count: int = 0          # N天M板中的M
    industry: str = ""
    is_new_high: bool = False       # QS池是否新高
    yesterday_lbc: int = 0          # 昨涨停连板数


class PopularityItem(BaseModel):
    code: str
    rank: int
    rank_change: int = 0            # 实时排名变化
    hist_rank_change: int = 0       # 历史排名变化


class ConceptBoard(BaseModel):
    code: str
    name: str
    pct_chg: float = 0.0
    amount_yi: float = 0.0
    net_inflow_yi: float = 0.0
    up_count: int = 0
    down_count: int = 0
    leader_name: str = ""
    leader_code: str = ""
    leader_pct: float = 0.0
    source: str = "sina"


class StockConcepts(BaseModel):
    code: str
    boards: list[str] = Field(default_factory=list)
    core_highlights: list[str] = Field(default_factory=list)


class MinuteBar(BaseModel):
    time: str       # HHMM
    price: float
    cum_volume_hands: float = 0.0
    cum_amount: float = 0.0


class DailyBar(BaseModel):
    date: str       # YYYY-MM-DD
    open: float
    close: float
    high: float
    low: float
    volume_hands: float


class MarketSnapshot(BaseModel):
    trade_date: str
    captured_at: str
    session: SessionType
    data_source: str = "live"
    indices: list[IndexQuote] = Field(default_factory=list)
    zt_pool: list[LimitPoolItem] = Field(default_factory=list)
    zb_pool: list[LimitPoolItem] = Field(default_factory=list)
    dt_pool: list[LimitPoolItem] = Field(default_factory=list)
    qs_pool: list[LimitPoolItem] = Field(default_factory=list)
    yzt_pool: list[LimitPoolItem] = Field(default_factory=list)
    popularity_rank: list[PopularityItem] = Field(default_factory=list)
    concept_boards: list[ConceptBoard] = Field(default_factory=list)
    quotes: dict[str, StockQuote] = Field(default_factory=dict)
    stock_concepts: dict[str, StockConcepts] = Field(default_factory=dict)
    minute_bars: dict[str, list[MinuteBar]] = Field(default_factory=dict)
    daily_bars: dict[str, list[DailyBar]] = Field(default_factory=dict)
    recent_zt_5d: dict[str, dict[str, Any]] = Field(default_factory=dict)  # 近5个交易日官方涨停池历史龙头档案
    warnings: list[str] = Field(default_factory=list)


class MarketActionGate(BaseModel):
    """Top-level Go / No-Go trading discipline gate separating 'when to attack' from 'when to stay in cash'."""

    gate_level: str = "精选试错"            # 积极进攻 / 精选试错 / 空仓防守
    gate_color: str = "amber"               # green / amber / red
    allow_chase_relay: bool = True          # 是否允许高位接力/半路追涨
    allow_dip_buy: bool = True              # 是否允许核心分歧低吸
    max_total_position_pct: int = 50        # 建议全市场总仓位上限 (%)
    high_board_nuclear_count: int = 0       # 昨日 ≥3 板高标今日核按钮/大面家数
    high_board_nuclear_stocks: list[str] = Field(default_factory=list)
    mainline_continuity: str = "常规轮动"    # 主线连续发酵 / 常规轮动 / 一日游电风扇警示 / 无明确主线
    macro_risk_appetite_hint: str = ""      # 联动跨资产风险偏好快照摘要
    headline: str = ""                      # 一句话总闸定调
    reasons: list[str] = Field(default_factory=list)
    execution_rule: str = ""                # 今日明确操作纪律


class DragonTigerInfo(BaseModel):
    """EastMoney Dragon-Tiger List (龙虎榜) seat quality & chip-owner structure."""

    trade_date: str = ""
    explanation: str = ""
    net_buy_yi: float = 0.0                 # 龙虎榜净买额（亿元）
    buy_total_yi: float = 0.0               # 买入总计（亿元）
    sell_total_yi: float = 0.0              # 卖出总计（亿元）
    inst_net_yi: float = 0.0                # 机构专用净买额（亿元）
    inst_buy_seats: int = 0
    inst_sell_seats: int = 0
    lasa_buy_seats: int = 0                 # 东方财富拉萨天团占买五席位数
    quant_buy_seats: int = 0                # 常见量化做T席位占买五席位数
    top_buy_seats: list[str] = Field(default_factory=list)
    top_sell_seats: list[str] = Field(default_factory=list)
    seat_verdict: str = ""                  # 🟢 机构/游资锁仓共振 / 🟡 正常游资博弈 / ⚠️ 量化做T偏多 / 🔴 拉萨散户接盘警示 / 🔴 机构大举净卖出
    seat_summary: str = ""


class DragonCatalystVerdict(BaseModel):
    """Per-stock catalyst strength & theme authenticity verdict (rule baseline or LLM)."""

    code: str
    name: str = ""
    authenticity_grade: str = "产业链强受益"  # 正宗核心真龙 / 产业链强受益 / 情绪接力博弈 / 蹭概念边缘杂毛 / 逻辑证伪警示
    catalyst_level: str = "行业事件催化"     # 国家级/产业重磅 / 行业事件催化 / 纯资金情绪轮动 / 利空/证伪风险
    logic_score_delta: float = 0.0          # -10 ~ +8（绝不可突破行情红灯/监管红线/拉萨排雷/加速鱼尾护栏）
    thesis: str = ""
    falsification_point: str = ""


class StockDragonBrief(BaseModel):
    """Hybrid Market Catalyst & Dragon Authenticity Brief for the stock terminal."""

    trade_date: str
    generated_at: str
    mode: str = "rule_catalyst_engine"      # "llm" | "rule_catalyst_engine"
    model_name: str = "跨源要闻与龙虎榜规则引擎 (配置 DeepSeek/千问/Ollama 可升级大模型逻辑审查)"
    market_catalyst_verdict: str = ""
    mainline_sustainability: str = "结构轮动"  # 中期强主线 / 阶段事件催化 / 一日游电风扇 / 退潮防守
    macro_environment_summary: str = ""        # 当前宏观/地缘/政策大环境定调（如芯片封锁国产替代顺风 vs 海外算力链承压）
    theme_reliability_verdicts: list[dict[str, Any]] = Field(default_factory=list)  # 各科技主线题材可靠性研判
    subchain_bias: dict[str, Any] = Field(default_factory=dict)                     # 细分产业链顺逆风偏置（国产自主可控 vs 海外CPO等）
    key_risks: list[str] = Field(default_factory=list)
    stock_verdicts: list[DragonCatalystVerdict] = Field(default_factory=list)
    news_headlines: list[dict[str, str]] = Field(default_factory=list)
    t1_final_picks: list[dict[str, str]] = Field(default_factory=list)  # 今日最值得出手的 0–2 枪（T+1减法裁判）
    t1_skip_reasons: list[str] = Field(default_factory=list)            # 为什么其余标的宁可错过（明确淘汰理由）
    t1_next_day_plan: str = ""                                          # T+1 明日兑现与止损总纲
    warning_note: str = ""


class MarketSentiment(BaseModel):
    score: float
    stage: str                      # 冰点 / 修复 / 发酵 / 高潮 / 分歧 / 退潮
    position_advice: str            # 如 "4-6成仓，聚焦前排核心"
    summary: str
    zt_count: int = 0
    zb_count: int = 0
    dt_count: int = 0
    qs_count: int = 0
    broken_rate_pct: float = 0.0
    max_lbc: int = 0
    max_lbc_stocks: list[str] = Field(default_factory=list)
    yzt_avg_premium_pct: float = 0.0
    yzt_win_rate_pct: float = 0.0
    sh_pct: float = 0.0
    cyb_pct: float = 0.0
    kc50_pct: float = 0.0
    market_amount_yi: float = 0.0
    promotion_rate_pct: float = 0.0       # 连板晋级率 (%)
    high_board_count: int = 0             # 3板及以上高位股家数
    height_regime: str = "温和震荡(4-5板)" # 强压制(≤3板) / 温和震荡(4-5板) / 空间打开(≥6板)
    regulation_env: str = "中性可控"       # 宽松活跃 / 中性可控 / 严控异动 / 高压压制
    liquidity_regime: str = "常规均衡"     # 充裕增量 / 常规均衡 / 缩量轮动
    national_team_hint: str = ""          # 联动国家队最新姿态摘要
    style_regime: str = "科技与顺周期轮动" # 科技主线占优 / 科技与顺周期轮动 / 非科技主线(逆风警示)
    tech_zt_share_pct: float = 0.0        # 全市场涨停池中科技主线占比 (%)
    top_non_tech_industries: list[str] = Field(default_factory=list)  # 非科技领涨涨停行业前3
    style_advice: str = ""                # 全市场风格温度计提示
    high_board_nuclear_count: int = 0     # 昨日≥3板高标今日核按钮/跌停/大面家数
    high_board_nuclear_stocks: list[str] = Field(default_factory=list)
    mainline_continuity: str = "常规轮动"  # 主线连续发酵 / 常规轮动 / 一日游电风扇警示 / 无明确主线
    action_gate: MarketActionGate = Field(default_factory=MarketActionGate)


class ThemeHeat(BaseModel):
    theme_id: str
    theme_name: str
    description: str = ""
    heat_score: float = 0.0
    multiday_heat_score: float = 0.0        # 近5–10日多日持续发酵底蕴分 (0-100)
    today_heat_score: float = 0.0           # 当日瞬时盘面热度分 (0-100)
    reliability_score: float = 60.0         # 题材宏观可靠性分 (0-100)：宏观地缘顺逆风 × 20日资金持续性 × 主线逻辑硬度
    reliability_grade: str = "🔵 景气顺风"   # 🟢 强顺风硬主线 / 🔵 景气顺风 / 🟡 结构分化 / 🟠 宏观逆风承压
    macro_tailwind_reason: str = ""         # 题材背后大环境/地缘/政策顺逆风一句话定调
    macro_delta: float = 0.0                # 宏观顺逆风修正分 (-22 ~ +24)
    is_mainline: bool = False
    zt_count: int = 0
    zt_count_10d: int = 0                   # 近10个交易日累计涨停家次
    strong_count: int = 0
    candidate_count: int = 0
    avg_pct_chg: float = 0.0
    avg_ret_5d_pct: float = 0.0             # 成员股近5日均涨幅 (%)
    avg_ret_20d_pct: float = 0.0            # 成员股近20日均涨幅 (%)
    amt_5d_share_pct: float = 0.0           # 近5日成交额在科技主线中的占比 (%)
    total_amount_yi: float = 0.0
    matched_boards: list[str] = Field(default_factory=list)
    top_stocks: list[str] = Field(default_factory=list)
    co_dragon_count: int = 0                # 该题材共进真龙梯队总数（通常2-4只共同领涨）
    buyable_dragon_count: int = 0           # 该题材共进真龙中当下可买数量
    core_dragon_names: list[str] = Field(default_factory=list)  # 如 ["华丰科技·🔥主攻", "盛合晶微·🎯低吸", "电科网安·🔒封板"]


class TechnicalMetrics(BaseModel):
    vwap: float = 0.0
    vwap_diff_pct: float = 0.0
    above_vwap_ratio: float = 0.0
    pullback_from_high_pct: float = 0.0
    late_momentum_pct: float = 0.0
    ma5: float = 0.0
    ma10: float = 0.0
    ma20: float = 0.0
    bias_ma5_pct: float = 0.0
    is_ma_bullish: bool = False
    vol_ratio_5d: float = 1.0
    ret_5d_pct: float = 0.0
    ret_20d_pct: float = 0.0
    rps_vs_tech_pct: float = 0.0
    rps_5d_pct: float = 0.0                 # 5日相对双创科技指数真实超额收益 (%)
    rps_10d_pct: float = 0.0                # 10日相对双创科技指数真实超额收益 (%)
    rps_20d_pct: float = 0.0                # 20日相对双创科技指数真实超额收益 (%)
    days_above_ma10_20d: int = 0            # 近20个交易日站稳MA10的天数（趋势持久性）
    amt_20d_avg_yi: float = 0.0             # 近20日日均成交额（亿元）
    amt_5d_to_20d_ratio: float = 1.0        # 近5日均额 / 近20日均额 持续放量堆量倍比
    strong_days_10d: int = 0                # 近10日大阳/强势领涨天数
    resilience_days_10d: int = 0            # 近10日指数下跌却逆势抗跌/收红天数
    atr14_pct: float = 0.0          # 14日真实波幅占比(%)，用于策略×波动率分层动态止损
    is_new_high_20d: bool = False
    is_new_high_60d: bool = False
    zt_count_20d: int = 0
    overhead_resistance_60d: float = 0.0   # 近45-60日上方最近前高/套牢压力位（0 表示已创新高无明显套牢峰）
    upside_to_resistance_pct: float = 99.0 # 现价距上方套牢峰的潜在空间 (%)
    intraday_points: list[dict[str, float | str]] = Field(default_factory=list)


class ScoreBreakdown(BaseModel):
    popularity_score: float = 0.0
    popularity_rank_part: float = 0.0
    popularity_liquidity_part: float = 0.0
    popularity_gene_part: float = 0.0
    popularity_turnover_part: float = 0.0

    rally_score: float = 0.0
    rally_strength_part: float = 0.0
    rally_intraday_part: float = 0.0
    rally_pioneer_part: float = 0.0
    rally_trend_part: float = 0.0

    dragon_status_score: float = 0.0   # 6维多日真龙共识分 (0-100)：90%慢变量多日共识 + 10%当日健康度，情绪范式自适应
    dragon_regime_mode: str = ""       # 当前情绪范式：空间连板顺风 / 趋势中军抱团 / 冰点退潮抗跌 / 均衡主升
    multi_rps_score: float = 0.0       # 维度1：5/10/20日超额主升 + MA10趋势持久度
    capital_dom_score: float = 0.0     # 维度2：5日均额 + 5日/20日堆量 + 主线吸金占比
    space_resilience_score: float = 0.0 # 维度3：10日空间身位 + 抗跌韧性 + 活跃基因
    seat_quality_score: float = 0.0    # 维度4：龙虎榜机构/游资席位与换手质量
    purity_catalyst_score: float = 0.0 # 维度5：产业正宗度与跨日催化锚
    today_health_score: float = 0.0    # 维度6：当日健康度校验（防核按钮，仅占10%权重）
    theme_resonance_score: float = 0.0
    buyability_score: float = 0.0
    risk_penalty: float = 0.0
    composite_score: float = 0.0


class KeyLevels(BaseModel):
    support_vwap: float = 0.0
    support_ma5: float = 0.0
    support_ma10: float = 0.0
    resistance_high: float = 0.0
    stop_loss_ref: float = 0.0
    stop_loss_rule_tag: str = ""    # 如 "20cm ATR动态止损(6.8%)" / "连板接力紧止损(3.8%)"


class VolumeProfile(BaseModel):
    today_amount_yi: float = 0.0          # 当前实际成交额（亿元）
    est_full_day_amount_yi: float = 0.0   # 全天等效成交额（午盘按1.7x折算，亿元）
    prev_day_amount_yi: float = 0.0       # 昨日全天成交额（亿元）
    avg_5d_amount_yi: float = 0.0         # 近5日日均成交额（亿元）
    vol_ratio_prev1d: float = 1.0         # 相对昨日量比（折算全天 / 昨日）
    vol_ratio_5d: float = 1.0             # 相对5日均量倍比（折算全天 / 5日均）
    first_30m_amount_yi: float = 0.0      # 早盘前30分钟（09:30-10:00）成交额（亿元）
    first_30m_share_pct: float = 0.0      # 早盘30分钟占当日成交额比例（%）
    up_vol_ratio_pct: float = 50.0        # 进攻量能占比（上涨/均线上方分钟成交量占比，%）
    volume_grade: str = "平量承接"        # 健康放量 / 温和放量 / 平量承接 / 健康缩量 / 爆量分歧 / 天量滞涨 / 缩量一字
    volume_comment: str = ""              # 当日量能直白诊断
    next_auction_min_yi: float = 0.0      # 次日9:25竞价达标参考下限（亿元）
    next_auction_max_yi: float = 0.0      # 次日9:25竞价过热预警上限（亿元）
    next_30m_attack_yi: float = 0.0       # 次日10:00前放量进攻参考额（亿元）
    next_30m_dip_max_yi: float = 0.0      # 次日10:00前缩量低吸上限额（亿元）
    afternoon_target_yi: float = 0.0      # 午盘模式：下午13:00-15:00健康补量参考（亿元）
    volume_guide: str = ""                # 按策略定制的具体量能实操标准（精确到亿）



class RegulatoryNotice(BaseModel):
    date: str
    title: str
    level: str = "abnormal"               # "severe" (严重异动/停牌核查/监管函/立案) | "landmine" (减持/解禁/澄清/预亏) | "abnormal" (一般异常波动/风险提示)
    art_code: str = ""                    # 东财公告唯一ID，用于抓取完整正文
    body_flags: list[str] = Field(default_factory=list)   # 公告正文自动识别出的暗雷标签（如 实控人减持中 / 官方撇清 / 业绩亏损）
    body_excerpt: str = ""                # 公告正文核心原话摘录


class TradeabilityCheck(BaseModel):
    label: str
    status: str = "pass"                  # "pass" | "warn" | "fail"
    detail: str = ""
    impact: float = 0.0


class TradeabilityAssessment(BaseModel):
    win_rate_score: float = 65.0          # 综合可做性/胜率评分 (0-100)
    verdict: str = "谨慎试错"              # 优选可做 / 谨慎试错 / 建议放弃 / 仅作情绪锚
    position_cap: str = "单票 ≤ 10%"       # 仓位上限建议
    regulation_risk: str = "监管安全"      # 监管安全 / 异动临近 / 红线警戒
    dev_10d_pct: float = 0.0              # 近10日指数修正涨幅偏离 (%)，红线 +100%
    dev_30d_pct: float = 0.0              # 近30日指数修正涨幅偏离 (%)，红线 +200%
    headroom_to_100_pct: float = 100.0    # 距 10日+100% 严重异动红线剩余空间 (%)
    height_status: str = ""               # 连板高度相对市场天花板状态
    summary: str = ""                     # 一句话可做性结论
    consensus_status: str = ""            # 利空渡劫成功 / 弱转强反包 / 盘中分歧转一致 / 公告待次日检验 / 渡劫失败
    theme_rank: int = 0                   # 同主线内身位排名 (1=题材龙一, 2=龙二, 4+=后排跟风)
    theme_position_label: str = ""        # 题材龙一·空间身位 / 题材龙一·20cm先锋 / 题材龙一·容量中军 / 核心前排 / 后排跟风
    lifecycle_stage: str = ""             # 🌱 底部/首板启动 | 🔥 换手发酵主升 | 🎯 真龙分歧低吸 | ⚡ 一致加速鱼尾(只持不追) | 💀 高位派发/破位退潮
    lhb_verdict: str = ""                 # 龙虎榜席位评级摘要
    risk_reward_ratio: float = 0.0        # 上方压力与下方止损测算的真实盈亏比 (R/R)
    landmine_flags: list[str] = Field(default_factory=list)   # 公告正文排雷识别出的实质暗雷
    recent_notices: list[RegulatoryNotice] = Field(default_factory=list)
    checks: list[TradeabilityCheck] = Field(default_factory=list)


class ExecutionPlaybook(BaseModel):
    """Unambiguous If-Then execution card for high-clarity trading discipline."""

    priority_tier: str = "B级轻仓试错"     # S级核心焦点 / A级优选执行 / B级轻仓试错 / 真龙观察(不追) / 情绪风向标 / 放弃观望
    action_verb: str = ""                 # 核心低吸 / 分歧接力 / 弹性跟随 / 真龙观察(不追) / 空仓回避
    lifecycle_stage: str = ""
    risk_reward_ratio: float = 0.0
    buy_zone_low: float = 0.0
    buy_zone_high: float = 0.0
    open_strong_branch: str = ""          # 🟢 强势达标开盘/走势剧本
    open_normal_branch: str = ""          # 🟡 分歧回踩承接剧本
    open_abort_branch: str = ""           # 🔴 直接放弃红线（什么情况绝不买）
    position_split: str = ""              # 分批建仓比例与节奏
    take_profit_price: float = 0.0        # 第一止盈目标参考位
    take_profit_rule: str = ""            # 止盈与锁仓纪律
    hard_stop_price: float = 0.0          # 硬止损铁律价
    hard_stop_rule: str = ""              # 止损执行铁律


class StockDeepAudit(BaseModel):
    """Hybrid Notice-Body & Optional LLM Deep Audit result for single-stock landmine/logic verification."""

    code: str
    name: str
    trade_date: str
    analyzed_at: str
    mode: str = "rule_body_audit"         # "llm" | "rule_body_audit"
    model_name: str = "内置公告正文排雷引擎"
    landmine_level: str = "无实质暗雷"      # 无实质暗雷 / 需警惕暗雷 / 存在实质利空
    theme_purity: str = "主线核心关联"      # 主线真核心 / 产业链受益 / 概念蹭热点 / 主线核心关联
    notice_count: int = 0
    notice_digest: list[str] = Field(default_factory=list)
    landmine_flags: list[str] = Field(default_factory=list)
    bull_case: str = ""
    bear_risk: str = ""
    tactical_advice: str = ""
    warning_note: str = ""


class StockCandidate(BaseModel):
    code: str
    name: str
    board: BoardType
    board_label: str
    industry: str = ""
    price: float = 0.0
    pct_chg: float = 0.0
    amount_yi: float = 0.0
    est_amount_yi: float = 0.0
    turnover_pct: float = 0.0
    volume_ratio: float = 1.0
    float_mv_yi: float = 0.0

    # Pool & Popularity Signals
    popularity_rank: int | None = None
    popularity_rank_change: int = 0
    is_limit_up: bool = False
    is_one_word_limit_up: bool = False
    is_broken_limit: bool = False
    limit_up_days: int = 0
    zt_stat_label: str = ""         # e.g. "5天3板"
    first_seal_time: str = ""
    seal_amount_yi: float = 0.0
    broken_count: int = 0

    # Theme Attributes
    primary_theme_id: str = ""
    primary_theme_name: str = ""
    matched_themes: list[str] = Field(default_factory=list)
    matched_concepts: list[str] = Field(default_factory=list)
    core_logic: str = ""
    theme_rank: int = 0
    theme_position_label: str = ""  # 同题材身位：题材龙一 / 核心前排 / 后排跟风
    consensus_tag: str = ""         # 分歧转一致/渡劫认证标签
    lifecycle_stage: str = ""       # 龙头生命周期阶段
    dragon_tiger: DragonTigerInfo | None = None  # 近3日龙虎榜席位结构
    catalyst_grade: str = ""        # AI/规则逻辑纯度评级：正宗核心真龙 / 产业链强受益 / 情绪接力博弈 / 蹭概念边缘杂毛 / 逻辑证伪警示
    catalyst_thesis: str = ""       # 一句话催化与逻辑纯度研判
    catalyst_falsification: str = "" # 逻辑证伪红线
    catalyst_score_delta: float = 0.0

    # Leader Classification & Action Plan
    leader_role: str = ""           # 双料核心龙 / 人气龙 / 领涨龙 / 趋势中军 / 板块风向标
    buyable: bool = True
    unbuyable_reason: str = ""
    buy_strategy: str = ""          # 午盘半路 / 炸板回封观察 / 趋势中军低吸 / 次日换手接力 / 次日弱转强 / 均线分歧低吸 / 20cm弹性先锋
    action_plan: str = ""
    key_levels: KeyLevels = Field(default_factory=KeyLevels)
    reasons: list[str] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)

    score: ScoreBreakdown = Field(default_factory=ScoreBreakdown)
    tech: TechnicalMetrics = Field(default_factory=TechnicalMetrics)
    volume_profile: VolumeProfile = Field(default_factory=VolumeProfile)
    tradeability: TradeabilityAssessment = Field(default_factory=TradeabilityAssessment)
    execution_playbook: ExecutionPlaybook = Field(default_factory=ExecutionPlaybook)
    continuity_count: int = 1       # 同交易日内连续入选核心池次数（防盘中频繁换血）
    continuity_tag: str = ""        # 如 "跨3日主线核心 · 当日留存" / "核心留存(连续2次)" / "盘中新晋"
    max_lbc_5d: int = 0             # 近5个交易日最高连板高度（休整日仍保留真实空间身位）
    zt_days_5d: int = 0             # 近5个交易日涨停天数
    max_lbc_10d: int = 0            # 近10个交易日最高连板高度
    zt_days_10d: int = 0            # 近10个交易日累计涨停天数
    theme_amt_share_pct: float = 0.0 # 该股近5日均额占所属主线核心成交比例 (%)
    multi_day_days: int = 1         # 近5个交易日跨日留存天数

    # Unified Single-Source-of-Truth T+1 Identity & Decoupled Intraday Action State
    unified_identity: str = ""      # 👑 主线真龙 / ⚡ 20cm弹性核心 / 🛡️ 容量中军 / 👀 情绪风向标 / 👀 前排备选 / 🚫 后排跟风 / 🚫 蹭概念杂毛
    intraday_status: str = ""       # 解耦实时状态：🔥 已入买区 / 🎯 偏高待回踩 / 💧 分歧洗盘盯MA5 / 🔒 已封板(主线锚) / ⚠️ 控异动区·仅低吸 / ⏳ 等待确认 / 💀 破位退潮
    t1_action: str = ""             # 🔥 今日主攻 / 🎯 等回踩低吸 / 👀 只看不买(风向标) / 🚫 淘汰回避
    t1_trigger_summary: str = ""    # 一句话买点触发价/距离/条件（不再全是"谨慎试错"）
    t1_next_day_exit: str = ""      # T+1 明日兑现与硬止损铁律（买入前就写清明天怎么卖）
    focus_locked: bool = False      # 是否被用户手动收藏置顶（不再依赖人为自动硬锁）
    focus_lock_note: str = ""       # 如 "📌 手动置顶" / "👑 多日真龙共识"

    # Dragon-First Tiering, Exclusive Onboarding Roadmap & Theme Macro Reliability
    is_core_dragon: bool = False        # 是否位列全市场多日共识真龙池 TOP 10
    dragon_buy_tier: str = ""           # 👑 共识真龙·当下可买 / 👑 共识真龙·等待买点 / 🔁 同主线核心替补(轻仓) / 🚫 非真龙跟风(不凑数)
    why_not_buy_now: str = ""           # 为什么此刻不买（为空表示已入理想买区）
    dragon_roadmap: str = ""            # 该真龙专属上车路线图（封板回封/次日弱转强竞价区间/回踩MA5低吸价位）
    supply_chain_tag: str = ""          # 细分产业链属性：国产自主可控链 / 海外算力/CPO链 / 国产AI模型应用链 / 前沿硬科技链
    theme_reliability_score: float = 0.0  # 个股背后题材与细分产业链宏观可靠性分 (0-100)
    theme_reliability_label: str = ""     # 🟢 硬逻辑顺风 / 🔵 景气顺风 / 🟡 中性轮动 / 🟠 宏观逆风承压
    theme_reliability_note: str = ""      # 一句话题材宏观顺逆风说明


class LadderTier(BaseModel):
    boards: int
    stocks: list[dict[str, Any]] = Field(default_factory=list)


class ScanReport(BaseModel):
    report_id: str
    generated_at: str
    trade_date: str
    session: SessionType
    session_label: str
    data_source: str
    indices: list[IndexQuote] = Field(default_factory=list)
    sentiment: MarketSentiment
    themes: list[ThemeHeat] = Field(default_factory=list)
    core_dragons: list[StockCandidate] = Field(default_factory=list)  # 多日共识科技真龙池（身份与买点解耦，全天稳态）
    buyable_picks: list[StockCandidate] = Field(default_factory=list)
    popularity_leaders: list[StockCandidate] = Field(default_factory=list)
    rally_leaders: list[StockCandidate] = Field(default_factory=list)
    benchmarks: list[StockCandidate] = Field(default_factory=list)
    ladder: list[LadderTier] = Field(default_factory=list)
    summary_notes: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)
    dragon_brief: StockDragonBrief | None = None
    dragon_regime_label: str = ""   # 当前情绪周期匹配的真龙范式说明（如 趋势中军抱团 / 空间连板顺风）
    macro_backdrop_summary: str = "" # 当前生效的题材宏观顺逆风定调（实时要闻/用户设定/AI催化融合）
    t1_window_hint: str = ""        # A股 T+1 时段纪律提示（09:30防冲动 / 14:30黄金尾盘确认等）
    etf_synergy_hint: str = ""      # 当个股主攻=0时联动展示ETF波段可做机会提示
    locked_focus_codes: list[str] = Field(default_factory=list)  # 手动置顶或核心焦点代码列表
