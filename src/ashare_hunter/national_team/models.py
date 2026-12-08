from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class NationalTeamSettings(BaseModel):
    history_days: int = 10
    holder_meta_ttl_days: int = 7
    kline_days: int = 60
    vol_spike_ratio: float = 1.60
    tail_vol_ratio_pct: float = 26.0


class NationalTeamEtfDef(BaseModel):
    code: str
    name: str
    exchange: str = "sh"                # sh | sz
    index_group: str = "沪深300"
    camp: str = "large_cap"             # large_cap | small_growth
    control_tier: str = "核心重仓"
    role_desc: str = ""


class NationalTeamConfig(BaseModel):
    settings: NationalTeamSettings = Field(default_factory=NationalTeamSettings)
    etfs: list[NationalTeamEtfDef] = Field(default_factory=list)


def find_default_national_team_config_path() -> Path:
    env_path = os.getenv("ASHARE_NATIONAL_TEAM_CONFIG_PATH")
    if env_path and Path(env_path).exists():
        return Path(env_path)
    candidates = [
        Path.cwd() / "config" / "national_team.yaml",
        Path(__file__).resolve().parents[3] / "config" / "national_team.yaml",
    ]
    for p in candidates:
        if p.exists():
            return p
    return candidates[0]


def load_national_team_config(config_path: str | Path | None = None) -> NationalTeamConfig:
    path = Path(config_path) if config_path else find_default_national_team_config_path()
    raw: dict[str, Any] = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    return NationalTeamConfig.model_validate(raw)


class QuarterlySharePoint(BaseModel):
    report_date: str
    subscribe_yi: float = 0.0
    redeem_yi: float = 0.0
    end_shares_yi: float = 0.0
    end_nav_yi: float = 0.0
    nav_change_pct: float = 0.0


class EtfHolderMeta(BaseModel):
    code: str
    inst_hold_pct: float = 0.0          # 最新公告机构持有比例 (%)
    inst_hold_prev_pct: float = 0.0     # 上一期机构持有比例 (%)
    inst_report_date: str = ""          # 最新机构比例公告日期
    quarter_end_shares_yi: float = 0.0  # 最新季报期末总份额 (亿份)
    quarter_report_date: str = ""       # 最新季报日期
    quarterly_history: list[QuarterlySharePoint] = Field(default_factory=list)


class DailySharePoint(BaseModel):
    date: str
    shares_yi: float = 0.0
    delta_shares_yi: float = 0.0
    est_flow_yi: float = 0.0
    close: float = 0.0
    pct_chg: float = 0.0


class NationalTeamEtfItem(BaseModel):
    code: str
    name: str
    exchange: str
    index_group: str
    camp: str                           # large_cap | small_growth
    camp_label: str                     # 大盘蓝筹权重 | 中小盘成长托底
    control_tier: str
    role_desc: str = ""

    # Live market & scale
    price: float = 0.0
    pct_chg: float = 0.0
    amount_yi: float = 0.0
    scale_yi: float = 0.0               # 实时流通规模 (亿元)
    avg_amount_20d_yi: float = 0.0
    vol_ratio_20d: float = 1.0          # 当日成交额 / 20日均额

    # Official exchange share tracking
    latest_share_date: str = ""
    latest_shares_yi: float = 0.0
    peak_shares_yi: float = 0.0         # 近3年历史峰值份额（满仓容量参考，亿份）
    est_position_pct: float = 0.0       # 单只ETF当前预估仓位占比（当前份额 / 历史峰值份额 %）
    share_history_days: int = 0
    delta_1d_shares_yi: float = 0.0
    est_flow_1d_yi: float = 0.0
    delta_5d_shares_yi: float = 0.0
    est_flow_5d_yi: float = 0.0
    delta_10d_shares_yi: float = 0.0
    est_flow_10d_yi: float = 0.0
    share_tracking_note: str = ""       # e.g. "上交所近10日官方份额" / "深交所今日基准已建档"

    # Institutional control & quarterly anchor
    inst_hold_pct: float = 0.0
    inst_hold_prev_pct: float = 0.0
    inst_report_date: str = ""
    quarter_end_shares_yi: float = 0.0
    quarter_report_date: str = ""
    since_quarter_delta_shares_yi: float = 0.0
    since_quarter_est_flow_yi: float = 0.0
    quarterly_history: list[QuarterlySharePoint] = Field(default_factory=list)

    # Intraday National Team Footprint
    vwap: float = 0.0
    vwap_diff_pct: float = 0.0
    tail_30m_vol_pct: float = 0.0       # 14:30-15:00 尾盘成交占比 (%)
    afternoon_vol_pct: float = 0.0      # 13:00-15:00 午后成交占比 (%)
    tail_30m_lift_pct: float = 0.0      # 14:30-15:00 尾盘价格拉升 (%)
    intraday_signal: str = "常规运行"    # 疑似尾盘护盘 | 疑似盘中放量吸筹 | 疑似高位放量派发 | 常规运行
    intraday_detail: str = ""
    position_trend: str = "持仓稳定"     # 显著增持 | 温和增持 | 持仓稳定 | 温和减持 | 显著减持
    daily_share_series: list[DailySharePoint] = Field(default_factory=list)
    intraday_points: list[dict[str, float | str]] = Field(default_factory=list)


class DailyAggregateFlow(BaseModel):
    date: str
    total_flow_yi: float = 0.0
    large_cap_flow_yi: float = 0.0
    small_growth_flow_yi: float = 0.0
    cum_flow_yi: float = 0.0
    etf_count: int = 0


class PositionTrendPoint(BaseModel):
    date: str
    position_pct: float = 0.0           # 国家队核心池预估总仓位占比（当前仓位 / 历史满仓容量 %）
    large_cap_pct: float = 0.0          # 大盘蓝筹阵营预估仓位占比 (%)
    small_growth_pct: float = 0.0       # 中小盘成长阵营预估仓位占比 (%)
    est_value_yi: float = 0.0           # 恒定价口径估算当前持仓市值（亿元）


class CampSummary(BaseModel):
    camp: str
    camp_label: str
    etf_count: int = 0
    total_scale_yi: float = 0.0
    total_amount_yi: float = 0.0
    avg_vol_ratio_20d: float = 1.0
    avg_pct_chg: float = 0.0
    flow_1d_yi: float = 0.0
    flow_5d_yi: float = 0.0
    flow_10d_yi: float = 0.0
    since_quarter_flow_yi: float = 0.0
    est_position_pct: float = 0.0
    anomaly_count: int = 0


class NationalTeamReport(BaseModel):
    report_id: str
    generated_at: str
    trade_date: str
    latest_share_date: str = ""
    data_source: str = "live"

    # Overall stance & style verdict
    stance_score: float = 0.0           # -100 to +100
    stance_label: str = "中性观望维持"   # 强力护盘增持 / 温和托底吸筹 / 中性观望维持 / 逢高减持降温 / 明显撤离减仓
    style_bias: str = "均衡观望"
    timing_advice: str = ""

    # Estimated National Team Position Ratio (% of 3-year historical peak capacity)
    est_position_ratio_pct: float = 0.0
    est_position_delta_1d_pct: float = 0.0
    est_position_delta_10d_pct: float = 0.0
    large_cap_position_pct: float = 0.0
    small_growth_position_pct: float = 0.0
    remaining_ammo_pct: float = 0.0
    est_peak_capacity_yi: float = 0.0
    position_formula_note: str = ""
    daily_position_series: list[PositionTrendPoint] = Field(default_factory=list)
    quarterly_position_series: list[PositionTrendPoint] = Field(default_factory=list)

    # Aggregate flow totals
    total_scale_yi: float = 0.0
    total_amount_yi: float = 0.0
    total_flow_1d_yi: float = 0.0
    total_flow_5d_yi: float = 0.0
    total_flow_10d_yi: float = 0.0
    total_since_quarter_flow_yi: float = 0.0
    avg_vol_ratio_20d: float = 1.0
    intraday_anomaly_etfs: list[str] = Field(default_factory=list)

    camps: list[CampSummary] = Field(default_factory=list)
    daily_aggregate_series: list[DailyAggregateFlow] = Field(default_factory=list)
    etfs: list[NationalTeamEtfItem] = Field(default_factory=list)
    summary_notes: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)
