from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class AppConfig(BaseModel):
    name: str = "A-Share Tech Leader Hunter"
    timezone: str = "Asia/Shanghai"
    db_path: str = "data/ashare_hunter.db"
    reports_dir: str = "reports"
    f10_cache_ttl_days: int = 7
    max_workers: int = 10
    request_timeout_sec: int = 10


class UniverseConfig(BaseModel):
    allow_main_board: bool = True
    allow_chinext: bool = True
    allow_star_market: bool = True
    allow_bse: bool = False
    exclude_st: bool = True
    exclude_new_stock_days: int = 20
    min_float_mv_yi: float = 20.0
    max_float_mv_yi: float = 3000.0
    min_price: float = 3.0


class ThemeDefinition(BaseModel):
    id: str
    name: str
    priority: float = 1.0
    description: str = ""
    core_keywords: list[str] = Field(default_factory=list)
    secondary_keywords: list[str] = Field(default_factory=list)


class MiddaySessionConfig(BaseModel):
    label: str = "午盘扫描 (11:30)"
    amount_scale_factor: float = 1.70
    min_raw_amount_yi: float = 1.5
    min_est_amount_yi: float = 2.5
    halfway_main_pct_min: float = 3.0
    halfway_main_pct_max: float = 8.8
    halfway_20cm_pct_min: float = 5.0
    halfway_20cm_pct_max: float = 16.5
    trend_dip_pct_min: float = -2.0
    trend_dip_pct_max: float = 5.5
    min_above_vwap_ratio: float = 0.45
    max_pullback_from_high: float = 4.5
    max_bias_ma5: float = 16.0
    max_turnover_pct: float = 38.0


class CloseSessionConfig(BaseModel):
    label: str = "全天收盘复盘 (15:00)"
    amount_scale_factor: float = 1.00
    min_raw_amount_yi: float = 3.0
    min_est_amount_yi: float = 3.0
    relay_min_turnover: float = 3.5
    relay_max_turnover: float = 32.0
    relay_max_seal_ratio: float = 0.85
    trend_dip_pct_min: float = -3.5
    trend_dip_pct_max: float = 8.5
    max_pullback_from_high: float = 6.5
    max_bias_ma5: float = 18.0
    max_turnover_pct: float = 45.0


class AuctionSessionConfig(BaseModel):
    label: str = "盘前 / 集合竞价 (9:25)"
    amount_scale_factor: float = 12.0
    min_raw_amount_yi: float = 0.0
    min_est_amount_yi: float = 0.0
    min_auction_amount_yi: float = 0.08
    strong_open_main_min: float = 1.2
    strong_open_main_max: float = 6.5
    strong_open_20cm_min: float = 1.8
    strong_open_20cm_max: float = 10.5
    abort_low_open_pct: float = -3.0
    trend_dip_pct_min: float = -2.8
    trend_dip_pct_max: float = 6.5
    max_pullback_from_high: float = 6.5
    max_bias_ma5: float = 18.0
    max_turnover_pct: float = 45.0


class TailSessionConfig(BaseModel):
    label: str = "尾盘确认 (14:30 T+1)"
    amount_scale_factor: float = 1.12
    min_raw_amount_yi: float = 2.5
    min_est_amount_yi: float = 3.0
    trend_dip_pct_min: float = -2.5
    trend_dip_pct_max: float = 7.5
    max_pullback_from_high: float = 4.2
    max_bias_ma5: float = 14.0
    max_turnover_pct: float = 36.0


class SessionsConfig(BaseModel):
    auction: AuctionSessionConfig = Field(default_factory=AuctionSessionConfig)
    midday: MiddaySessionConfig = Field(default_factory=MiddaySessionConfig)
    tail: TailSessionConfig = Field(default_factory=TailSessionConfig)
    close: CloseSessionConfig = Field(default_factory=CloseSessionConfig)


class PopularityWeights(BaseModel):
    rank_score: float = 0.35
    liquidity_score: float = 0.30
    board_gene_score: float = 0.20
    turnover_health: float = 0.15


class RallyWeights(BaseModel):
    relative_strength: float = 0.30
    intraday_structure: float = 0.25
    pioneer_seal_quality: float = 0.20
    trend_volume_breakout: float = 0.25


class CompositeWeights(BaseModel):
    leader_core: float = 0.60
    theme_resonance: float = 0.25
    buyability_bonus: float = 0.15


class OutputLimits(BaseModel):
    top_buyable_total: int = 15
    top_popularity: int = 8
    top_rally: int = 8
    top_benchmarks: int = 8


class ScoringConfig(BaseModel):
    popularity_weights: PopularityWeights = Field(default_factory=PopularityWeights)
    rally_weights: RallyWeights = Field(default_factory=RallyWeights)
    composite_weights: CompositeWeights = Field(default_factory=CompositeWeights)
    output_limits: OutputLimits = Field(default_factory=OutputLimits)


class SchedulerConfig(BaseModel):
    midday_time: str = "11:32"
    close_time: str = "15:05"
    auto_export_html: bool = True
    auto_export_markdown: bool = True
    auto_notify: bool = False


class NotificationConfig(BaseModel):
    feishu_webhook: str = ""
    dingtalk_webhook: str = ""
    wecom_webhook: str = ""

    def resolved_feishu(self) -> str:
        return self.feishu_webhook or os.getenv("ASHARE_FEISHU_WEBHOOK", "")

    def resolved_dingtalk(self) -> str:
        return self.dingtalk_webhook or os.getenv("ASHARE_DINGTALK_WEBHOOK", "")

    def resolved_wecom(self) -> str:
        return self.wecom_webhook or os.getenv("ASHARE_WECOM_WEBHOOK", "")


class LlmConfig(BaseModel):
    enabled: bool = False
    provider: str = "deepseek"         # deepseek | qwen | moonshot | openai | ollama | custom
    base_url: str = "https://api.deepseek.com/v1"
    model: str = "deepseek-flash"
    api_key: str = ""
    timeout_sec: int = 35

    def resolved_api_key(self) -> str:
        return self.api_key or os.getenv("ASHARE_LLM_API_KEY", "")

    def resolved_base_url(self) -> str:
        raw = (self.base_url or os.getenv("ASHARE_LLM_BASE_URL", "") or "https://api.deepseek.com/v1").strip().rstrip("/")
        if raw.lower().endswith("/chat/completions"):
            raw = raw[: -len("/chat/completions")].rstrip("/")
        return raw

    def resolved_model(self) -> str:
        return (self.model or os.getenv("ASHARE_LLM_MODEL", "") or "deepseek-flash").strip()


class StrategyConfig(BaseModel):
    app: AppConfig = Field(default_factory=AppConfig)
    universe: UniverseConfig = Field(default_factory=UniverseConfig)
    themes: list[ThemeDefinition] = Field(default_factory=list)
    sessions: SessionsConfig = Field(default_factory=SessionsConfig)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    notifications: NotificationConfig = Field(default_factory=NotificationConfig)
    llm: LlmConfig = Field(default_factory=LlmConfig)
    project_root: Path = Field(default_factory=lambda: Path.cwd(), exclude=True)

    def resolve_path(self, rel_or_abs: str) -> Path:
        p = Path(rel_or_abs)
        return p if p.is_absolute() else (self.project_root / p)


def find_default_config_path() -> Path:
    env_path = os.getenv("ASHARE_CONFIG_PATH")
    if env_path and Path(env_path).exists():
        return Path(env_path)
    candidates = [
        Path.cwd() / "config" / "strategy.yaml",
        Path(__file__).resolve().parents[2] / "config" / "strategy.yaml",
    ]
    for path in candidates:
        if path.exists():
            return path
    return candidates[0]


def load_config(config_path: str | Path | None = None, overrides: dict[str, Any] | None = None) -> StrategyConfig:
    path = Path(config_path) if config_path else find_default_config_path()
    raw: dict[str, Any] = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}

    if overrides:
        for k, v in overrides.items():
            if isinstance(v, dict) and isinstance(raw.get(k), dict):
                raw[k] = {**raw[k], **v}
            else:
                raw[k] = v

    cfg = StrategyConfig.model_validate(raw)
    cfg.project_root = path.resolve().parent.parent if path.parent.name == "config" else path.resolve().parent
    return cfg
