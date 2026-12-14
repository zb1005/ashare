from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from ashare_hunter.models import IndexQuote


# Curated high-liquidity A-share ETF做T quick-add presets (covering T+0 cross-border/gold & high-elasticity equity ETFs)
ETF_T_PRESETS: list[dict[str, Any]] = [
    {
        "code": "588000",
        "name": "科创50ETF",
        "group": "高弹性宽基",
        "t0_eligible": False,
        "hint": "日均波幅高、流动性极佳，适合双向做T",
    },
    {
        "code": "159915",
        "name": "创业板ETF",
        "group": "高弹性宽基",
        "t0_eligible": False,
        "hint": "深市流动性核心宽基，日内波段结构清晰",
    },
    {
        "code": "512480",
        "name": "半导体ETF",
        "group": "科技高波",
        "t0_eligible": False,
        "hint": "科技高波动热门标的，分时均线回归特征显著",
    },
    {
        "code": "159819",
        "name": "人工智能ETF",
        "group": "科技高波",
        "t0_eligible": False,
        "hint": "AI 主线高弹性，日内经常出现 2%~4% 振幅",
    },
    {
        "code": "512880",
        "name": "证券ETF",
        "group": "金融脉冲",
        "t0_eligible": False,
        "hint": "大盘风向标，脉冲冲高后回落做反T经典标的",
    },
    {
        "code": "513180",
        "name": "恒生科技指数ETF",
        "group": "T+0 跨境/商品",
        "t0_eligible": True,
        "hint": "支持当日 T+0 回转，无底仓亦可正T（注意 IOPV 折溢价）",
    },
    {
        "code": "513050",
        "name": "中概互联网ETF",
        "group": "T+0 跨境/商品",
        "t0_eligible": True,
        "hint": "支持 T+0 回转，午后联动港股波动活跃",
    },
    {
        "code": "518880",
        "name": "黄金ETF",
        "group": "T+0 跨境/商品",
        "t0_eligible": True,
        "hint": "支持 T+0 回转，波动平滑稳健，适合低滑点做T",
    },
    {
        "code": "510300",
        "name": "沪深300ETF",
        "group": "核心底仓",
        "t0_eligible": False,
        "hint": "最大规模宽基底仓，适合低阈值稳健降成本做T",
    },
]

# Known SZSE T+0 cross-border / commodity / bond ETFs (159xxx/158xxx)
KNOWN_T0_SZ_CODES: set[str] = {
    "159920",  # 恒生ETF
    "159934",  # 黄金ETF易方达
    "159937",  # 黄金ETF博时
    "159941",  # 纳指ETF广发
    "159605",  # 中概互联ETF
    "159607",  # 中概互联网ETF
    "159612",  # 标普500ETF
    "159632",  # 纳斯达克ETF
    "159655",  # 标普ETF
    "159659",  # 纳斯达克100ETF
    "159660",  # 纳指100ETF
    "159696",  # 纳指ETF易方达
    "159740",  # 恒生科技ETF大成
    "159742",  # 恒生科技指数ETF博时
    "159792",  # 港股通互联网ETF
    "159501",  # 纳斯达克指数ETF
    "159509",  # 纳指科技ETF
    "159513",  # 纳斯达克100指数ETF
    "159518",  # 标普油气ETF
    "159529",  # 标普消费ETF
    "159570",  # 港股通创新药ETF
    "159812",  # 港股通100ETF
    "159850",  # 恒生国企ETF
    "159892",  # 恒生医药ETF
    "159980",  # 有色ETF期货
    "159981",  # 能源化工ETF
    "159985",  # 豆粕ETF
    "159649",  # 国开债ETF
    "159650",  # 国开ETF
    "159651",  # 国开债券ETF
}

T0_NAME_KEYWORDS: tuple[str, ...] = (
    "恒生",
    "港股",
    "H股",
    "纳指",
    "纳斯达克",
    "标普",
    "道琼斯",
    "日经",
    "德国",
    "法国",
    "沙特",
    "东南亚",
    "中概",
    "亚太",
    "印度",
    "越南",
    "中韩",
    "黄金",
    "白银",
    "原油",
    "油气",
    "豆粕",
    "能源化工",
    "有色期货",
    "国债",
    "政金债",
    "国开",
    "可转债",
    "城投债",
    "信用债",
    "公司债",
    "短融",
    "货币",
    "添益",
    "日利",
    "现金",
    "QDII",
)


def detect_etf_t0_eligible(code: str, name: str = "", tracking_index: str = "") -> bool:
    """Detect whether an A-share listed ETF supports true intraday T+0 turnaround trading."""
    c = (code or "").strip()
    if c.startswith(("513", "518", "511", "520")):
        return True
    if c in KNOWN_T0_SZ_CODES:
        return True
    haystack = f"{name or ''} {tracking_index or ''}".upper()
    for kw in T0_NAME_KEYWORDS:
        if kw.upper() in haystack:
            return True
    return False


class EtfTWatchItem(BaseModel):
    """A user-selected ETF tracked for intraday T+0 / base-position swing-T trading."""

    code: str
    name: str = ""
    tracking_index: str = ""
    t0_eligible: bool = False               # True=跨境/黄金/债等真T+0；False=A股股票ETF(T+1需底仓做T)
    t_mode: str = "both"                    # "both"(双向做T) | "positive"(仅正T) | "reverse"(仅反T)
    sensitivity: str = "balanced"           # "aggressive"(激进) | "balanced"(均衡) | "conservative"(稳健)

    # Position & execution parameters
    base_shares: int = 0                    # 底仓股数（T+1 ETF 当日可卖上限）
    base_cost: float = 0.0                  # 底仓持仓成本价（3位小数）
    t_lot_shares: int = 1000                # 单笔做T股数（100的整数倍）
    target_spread_pct: float = 0.0          # 目标做T价差%（0=按14日ATR自动自适应）
    custom_buy_price: float = 0.0           # 可选手动低吸提醒价（0=不启用）
    custom_sell_price: float = 0.0          # 可选手动高抛提醒价（0=不启用）
    fee_rate_bps: float = 1.0               # 单边佣金（万分之几，默认万1；ETF免印花税）

    # Active open intraday T-leg state (for real-time pairing & closure alert)
    active_leg: str = ""                    # "" | "LONG_T"(已低吸待高抛) | "SHORT_T"(已高抛待接回)
    active_leg_price: float = 0.0
    active_leg_shares: int = 0
    active_leg_time: str = ""

    # Cached daily structure anchors (refreshed on add / daily rollover)
    atr14_pct: float = 1.65                 # 14日ATR日均波幅(%)，用于自适应做T阈值
    prev_close: float = 0.0
    ma5: float = 0.0
    ma10: float = 0.0
    ma20: float = 0.0
    high_20d: float = 0.0
    low_20d: float = 0.0
    avg_amount_5d_yi: float = 5.0
    daily_trend: str = "震荡箱体"            # 多头趋势 | 震荡箱体 | 弱势下行
    anchors_date: str = ""

    notes: str = ""
    added_at: str = ""


class EtfTCheck(BaseModel):
    label: str
    status: str = "wait"                    # "pass" | "warn" | "fail" | "wait"
    detail: str = ""


class EtfTGridLevel(BaseModel):
    """Adaptive intraday reference price grid for 做T execution."""

    strong_buy: float = 0.0                 # 极值强低吸位
    buy_zone: float = 0.0                   # 正T低吸参考位（VWAP下方ATR动态锚）
    vwap: float = 0.0                       # 实时分时均价线
    sell_zone: float = 0.0                  # 反T高抛参考位（VWAP上方ATR动态锚）
    strong_sell: float = 0.0                # 极值强高抛位
    boll_lower: float = 0.0                 # 分时布林下轨
    boll_upper: float = 0.0                 # 分时布林上轨
    prev_close: float = 0.0
    intraday_high: float = 0.0
    intraday_low: float = 0.0
    vwap_buy_thresh_pct: float = -0.65      # 动态触发低吸的VWAP负偏离阈值(%)
    vwap_sell_thresh_pct: float = 0.65      # 动态触发高抛的VWAP正偏离阈值(%)
    target_spread_pct: float = 0.90         # 动态/自定义期望单次做T毛价差(%)
    effective_buy_trigger: float = 0.0      # 最终生效低吸触发价（融合手动预警价）
    effective_sell_trigger: float = 0.0     # 最终生效高抛触发价（融合手动预警价）


class EtfTSignalItem(BaseModel):
    """Real-time evaluated ETF做T battle card."""

    watch: EtfTWatchItem
    price: float = 0.0
    prev_close: float = 0.0
    open_price: float = 0.0
    high: float = 0.0
    low: float = 0.0
    pct_chg: float = 0.0
    open_pct: float = 0.0
    amplitude_pct: float = 0.0              # 当日振幅 = (high - low) / prev_close * 100
    amount_yi: float = 0.0
    turnover_pct: float = 0.0
    volume_ratio: float = 1.0
    iopv: float = 0.0
    premium_pct: float = 0.0
    premium_status: str = "折溢价正常"

    # Intraday quant indicators for 做T
    live_vwap: float = 0.0
    vwap_diff_pct: float = 0.0
    vwap_zscore: float = 0.0
    intraday_boll_upper: float = 0.0
    intraday_boll_mid: float = 0.0
    intraday_boll_lower: float = 0.0
    intraday_boll_pos_pct: float = 50.0     # 0%=下轨, 50%=中轨, 100%=上轨
    intraday_rsi6: float = 50.0
    intraday_rsi14: float = 50.0
    mom_3m_pct: float = 0.0
    mom_5m_pct: float = 0.0
    pullback_from_high_pct: float = 0.0
    rebound_from_low_pct: float = 0.0
    above_vwap_ratio_pct: float = 50.0
    up_vol_ratio_pct: float = 50.0
    intraday_divergence: str = ""           # "" | "分时底背离" | "分时顶背离"
    single_side_regime: str = "震荡做T佳"    # 震荡做T佳 | 单边强势·防卖飞 | 单边弱势·防接飞刀
    t_suitability_score: float = 60.0       # 0-100 今日做T适宜度

    levels: EtfTGridLevel = Field(default_factory=EtfTGridLevel)

    # Actionable real-time 做T decision
    signal_code: str = "WAIT"               # CLOSE_LONG_T | CLOSE_SHORT_T | TAIL_CLOSE_T | BUY_T | SELL_T | PREPARE_BUY_T | PREPARE_SELL_T | RISK_HOLD | WAIT
    signal_label: str = "中枢震荡 · 耐心等待"
    action_verb: str = "耐心等待"            # 正T低吸 | 反T高抛 | 正T兑现 | 反T接回 | 尾盘平T | 准备低吸 | 准备高抛 | 风控观望 | 耐心等待
    urgency: str = "normal"                 # "close" | "buy" | "sell" | "warn" | "normal"
    confidence_score: float = 50.0
    guidance: str = ""
    suggested_price: str = ""
    expected_pair_price: float = 0.0
    expected_net_spread_pct: float = 0.0

    # Position & active T-leg metrics
    base_pnl_pct: float | None = None
    active_leg_spread_pct: float | None = None
    active_leg_net_pct: float | None = None
    active_leg_est_profit_yuan: float | None = None
    projected_new_cost: float | None = None

    checks: list[EtfTCheck] = Field(default_factory=list)
    intraday_points: list[dict[str, float | str]] = Field(default_factory=list)
    updated_at: str = ""


class EtfTAlert(BaseModel):
    alert_id: str
    timestamp: str
    code: str
    name: str
    signal_code: str = "WAIT"
    severity: str = "info"                  # "buy" | "sell" | "close" | "warn" | "info"
    title: str
    message: str
    price: float = 0.0
    pct_chg: float = 0.0
    vwap_diff_pct: float = 0.0


class EtfTTradeRecord(BaseModel):
    """Completed intraday做T round-trip trade record for ledger & cost-reduction analytics."""

    trade_id: str
    trade_date: str
    code: str
    name: str
    direction: str                          # "正T" | "反T"
    buy_price: float
    sell_price: float
    shares: int
    gross_spread_pct: float = 0.0
    net_spread_pct: float = 0.0
    fee_yuan: float = 0.0
    net_profit_yuan: float = 0.0
    cost_delta: float = 0.0                 # 摊薄到底仓后的每股成本变动（负数表示成本下降）
    opened_at: str = ""
    closed_at: str = ""
    note: str = ""


class EtfTTickReport(BaseModel):
    tick_time: str
    market_phase: str
    t_window_label: str                     # 开盘博弈·提高门槛 | 上午黄金做T窗 | 午间休盘 | 午后黄金做T窗 | 尾盘平T窗口 | 休市复盘
    is_trading_time: bool = False
    is_simulated: bool = False
    sim_step: int = 0
    indices: list[IndexQuote] = Field(default_factory=list)
    items: list[EtfTSignalItem] = Field(default_factory=list)
    new_alerts: list[EtfTAlert] = Field(default_factory=list)
    recent_alerts: list[EtfTAlert] = Field(default_factory=list)
    today_summary: dict[str, Any] = Field(default_factory=dict)
    stats: dict[str, int] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
