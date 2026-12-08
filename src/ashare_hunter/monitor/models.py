from __future__ import annotations

from pydantic import BaseModel, Field

from ashare_hunter.models import BoardType, IndexQuote


class WatchItem(BaseModel):
    """A stock selected from midday/close scan (or added manually) to track intraday."""

    code: str
    name: str
    board: BoardType = BoardType.MAIN
    board_label: str = "主板 10%"
    source_report_id: str = ""
    source_session: str = "close"       # midday | close | manual
    source_date: str = ""
    primary_theme_name: str = ""
    leader_role: str = ""               # 双料核心龙 / 人气龙 / 领涨龙 / 趋势中军 / 板块风向标
    is_benchmark: bool = False          # True for unbuyable one-word/mega-seal benchmarks used as sentiment anchor
    buy_strategy: str = ""              # 午盘半路领涨 / 炸板回封观察 / 次日换手接力 / 次日弱转强观察 / 均线分歧低吸 / 20cm弹性先锋 / 趋势中军低吸

    # Frozen reference anchors from the midday/close plan
    plan_price: float = 0.0             # 选出时的参考价
    plan_vwap: float = 0.0              # 选出时的分时均价
    plan_ma5: float = 0.0
    plan_ma10: float = 0.0
    plan_resistance: float = 0.0        # 压力位/前高
    plan_stop_loss: float = 0.0         # 止损参考位
    plan_amount_yi: float = 0.0         # 选出日基准成交额（亿元）
    plan_auction_min_yi: float = 0.0    # 次日 9:25 竞价达标下限（亿元）
    plan_auction_max_yi: float = 0.0    # 次日 9:25 竞价过热上限（亿元）
    plan_30m_attack_yi: float = 0.0     # 次日 10:00 前进攻放量锚（亿元）
    plan_30m_dip_max_yi: float = 0.0    # 次日 10:00 前缩量低吸上限（亿元）
    plan_afternoon_target_yi: float = 0.0  # 午盘模式：下午补量参考（亿元）
    plan_action_text: str = ""
    plan_volume_guide: str = ""

    # User personal holding & lock state
    holding: bool = False
    cost_price: float = 0.0
    locked: bool = False                # 锁定标的：重新导入最新选股时永不被替换
    notes: str = ""
    added_at: str = ""


class ConditionCheck(BaseModel):
    label: str                          # e.g. "价位区间", "分时均线", "量能进度", "风向标状态"
    status: str                         # "pass" | "warn" | "fail" | "wait"
    detail: str


class LiveSignalItem(BaseModel):
    watch: WatchItem
    price: float = 0.0
    prev_close: float = 0.0
    open_price: float = 0.0
    high: float = 0.0
    low: float = 0.0
    pct_chg: float = 0.0
    open_pct: float = 0.0
    amount_yi: float = 0.0
    turnover_pct: float = 0.0
    volume_ratio: float = 1.0
    bid1_seal_yi: float = 0.0
    is_limit_up: bool = False
    is_limit_down: bool = False

    # Intraday live structure
    live_vwap: float = 0.0
    vwap_diff_pct: float = 0.0
    pullback_from_high_pct: float = 0.0
    momentum_5m_pct: float = 0.0        # 近5分钟涨速（捕捉盘中急拉/跳水异动）
    up_vol_ratio_pct: float = 50.0
    volume_progress_pct: float = 0.0    # 当前成交额相对目标量能锚的达成百分比
    volume_status_label: str = "观察中"
    pnl_pct: float | None = None        # 若用户标记了持仓成本，实时盈亏%

    # Real-time Copilot Decision + Anti-Flicker Stability & 9:20-9:25 Auction Trajectory
    signal_code: str = "WAIT"           # BUY_NOW | READY | HOLD | TAKE_PROFIT | SELL_NOW | AVOID_CHASE | ABORT | BENCHMARK_OK | BENCHMARK_WARN
    signal_label: str = "等待确认"
    action_verb: str = "观望等待"       # 明确操作动词：买入首仓 / 分批低吸 / 先卖一半 / 立即清仓 / 继续格局 / 严禁追高 / 坚决放弃
    urgency: str = "normal"             # high | medium | warn | danger | normal
    guidance: str = ""                  # 当下最及时的一句话具体操作指导
    sell_hint: str = ""                 # 即使未标记持仓，出现派发/炸板/高潮卖点时也同步给出「若已持仓建议」
    suggested_price_range: str = ""     # e.g. "18.30~18.65"
    signal_stability_ticks: int = 1     # 当前信号连续稳态确认次数
    signal_locked: bool = False         # 是否处于买点防抖稳态锁定期（防止10秒内反复闪烁）
    stability_note: str = ""            # 稳态防抖/确认状态说明
    auction_trend: str = ""             # 9:20-9:25 竞价动态轨迹研判（阶梯抢筹 / 撤单砸盘预警 / 竞价平稳）
    auction_points: list[dict[str, float | str]] = Field(default_factory=list)
    checks: list[ConditionCheck] = Field(default_factory=list)
    intraday_points: list[dict[str, float | str]] = Field(default_factory=list)
    updated_at: str = ""


class MonitorAlert(BaseModel):
    alert_id: str
    timestamp: str
    code: str
    name: str
    severity: str                       # "buy" | "warn" | "danger" | "info"
    title: str
    message: str
    price: float = 0.0
    pct_chg: float = 0.0


class MonitorTickReport(BaseModel):
    tick_time: str
    market_phase: str                   # 集合竞价 / 早盘30分 / 上午主攻 / 午间休盘 / 午后实操 / 尾盘风控 / 休市复盘
    is_trading_time: bool = False
    is_simulated: bool = False
    sim_step: int = 0
    indices: list[IndexQuote] = Field(default_factory=list)
    benchmark_health: str = "正常"      # 稳固 / 分化 / 走弱警告 / 无风向标
    benchmark_summary: str = ""
    market_breadth_warn: bool = False   # 大盘/双创实时跳水预警（防T+1诱多）
    market_breadth_note: str = ""
    items: list[LiveSignalItem] = Field(default_factory=list)
    benchmarks: list[LiveSignalItem] = Field(default_factory=list)
    new_alerts: list[MonitorAlert] = Field(default_factory=list)
    recent_alerts: list[MonitorAlert] = Field(default_factory=list)
    stats: dict[str, int] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
