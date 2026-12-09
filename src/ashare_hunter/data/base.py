from __future__ import annotations

from abc import ABC, abstractmethod

from ashare_hunter.models import (
    DailyBar,
    DragonTigerInfo,
    MarketSnapshot,
    MinuteBar,
    RegulatoryNotice,
    SessionType,
    StockConcepts,
)


class DataProvider(ABC):
    """Abstract market data provider interface for live and mock/replay backends."""

    source_name: str = "base"

    @abstractmethod
    def fetch_market_snapshot(
        self,
        session: SessionType,
        trade_date: str | None = None,
    ) -> MarketSnapshot:
        """Fetch market indices, sentiment pools, popularity ranks, concept boards, and candidate quotes."""

    @abstractmethod
    def fetch_stock_concepts(self, codes: list[str]) -> dict[str, StockConcepts]:
        """Fetch concept board tags and core theme highlights for given stock codes."""

    @abstractmethod
    def fetch_minute_bars(self, codes: list[str]) -> dict[str, list[MinuteBar]]:
        """Fetch intraday 1-minute cumulative volume/amount series for VWAP and structure metrics."""

    @abstractmethod
    def fetch_daily_bars(self, codes: list[str], count: int = 45) -> dict[str, list[DailyBar]]:
        """Fetch daily forward-adjusted (QFQ) OHLCV bars for trend, MA, bias, and RPS metrics."""

    def fetch_index_daily_bars(self, count: int = 35) -> dict[str, list[DailyBar]]:
        """Fetch benchmark index daily bars (sh000001/sz399001/sz399006/sh000688) for exact deviation calc."""
        return {}

    def fetch_regulatory_notices(self, codes: list[str], days: int = 14) -> dict[str, list[RegulatoryNotice]]:
        """Fetch recent official exchange abnormal-fluctuation / suspension / regulatory notices."""
        return {}

    def fetch_dragon_tiger_list(self, codes: list[str], trade_date: str = "") -> dict[str, DragonTigerInfo]:
        """Fetch recent Dragon-Tiger List (龙虎榜) institutional/Lasa/quant seat structure for given codes."""
        return {}
