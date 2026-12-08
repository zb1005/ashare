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
    sina_pages_to_scan: int = 6
    meta_cache_ttl_days: int = 14
    kline_days: int = 120
    min_scale_yi: float = 5.0
    min_daily_amount_yi: float = 0.2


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


class EtfSwingMetrics(BaseModel):
    ma5: float = 0.0
    ma10: float = 0.0
    ma20: float = 0.0
    ma60: float = 0.0
    bias_ma20_pct: float = 0.0
    bias_ma60_pct: float = 0.0
    ma20_slope_pct: float = 0.0       # MA20 近5日斜率（%）
    trend_state: str = "震荡整理"     # 多头上升 / 震荡筑底 / 震荡整理 / 高位钝化 / 空头下行
    ret_5d_pct: float = 0.0
    ret_20d_pct: float = 0.0
    ret_60d_pct: float = 0.0
    rs_vs_hs300_20d: float = 0.0      # 近20日相对沪深300超额收益（%）
    rsi14: float = 50.0
    macd_dif: float = 0.0
    macd_dea: float = 0.0
    macd_hist: float = 0.0
    macd_signal: str = "中性"         # 金叉走强 / 红柱放大 / 绿柱缩短 / 死叉偏弱
    boll_upper: float = 0.0
    boll_mid: float = 0.0
    boll_lower: float = 0.0
    boll_pos_pct: float = 50.0        # 布林带位置 0%=下轨 50%=中轨 100%=上轨
    pos_60d_pct: float = 50.0         # 60日高低箱体百分位 0%-100%
    high_60d: float = 0.0
    low_60d: float = 0.0
    atr14_pct: float = 1.5            # ATR(14) 日均波动幅度（%）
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
    signal_label: str = "震荡观察"    # 右侧趋势低吸 / 右侧突破启动 / 左侧超跌低吸 / 箱体下沿低吸 / 趋势持有勿追高 / 高位分批止盈 / 弱势空仓回避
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
    volume_guide: str = ""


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
    right_buy_picks: list[EtfCandidate] = Field(default_factory=list)
    left_buy_picks: list[EtfCandidate] = Field(default_factory=list)
    all_etfs: list[EtfCandidate] = Field(default_factory=list)
    watchlist_etfs: list[EtfCandidate] = Field(default_factory=list)
    momentum_ranking: list[dict[str, Any]] = Field(default_factory=list)
    oversold_ranking: list[dict[str, Any]] = Field(default_factory=list)
    summary_notes: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)
