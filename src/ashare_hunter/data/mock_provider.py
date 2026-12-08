from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ashare_hunter.data.base import DataProvider
from ashare_hunter.models import (
    ConceptBoard,
    DailyBar,
    IndexQuote,
    LimitPoolItem,
    MarketSnapshot,
    MinuteBar,
    PopularityItem,
    SessionType,
    StockConcepts,
    StockQuote,
)

CHINA_TZ = timezone(timedelta(hours=8))


def _make_minute_series(
    open_p: float,
    end_p: float,
    high_p: float,
    low_p: float,
    total_amount_yi: float,
    *,
    strong_vwap: bool = True,
    fade_late: bool = False,
    midday_only: bool = False,
) -> list[MinuteBar]:
    """Generate realistic 1-minute cumulative intraday price/volume bars."""
    times: list[str] = []
    for hour, start_m, end_m in [(9, 30, 59), (10, 0, 59), (11, 0, 30)]:
        for m in range(start_m, end_m + 1):
            times.append(f"{hour:02d}{m:02d}")
    if not midday_only:
        for hour, start_m, end_m in [(13, 0, 59), (14, 0, 59), (15, 0, 0)]:
            for m in range(start_m, end_m + 1):
                times.append(f"{hour:02d}{m:02d}")

    n = len(times)
    bars: list[MinuteBar] = []
    cum_vol = 0.0
    cum_amt = 0.0
    total_amt_yuan = total_amount_yi * 1e8

    for idx, t in enumerate(times):
        frac = idx / max(n - 1, 1)
        if fade_late:
            if frac < 0.35:
                p = open_p + (high_p - open_p) * (frac / 0.35)
            else:
                p = high_p - (high_p - end_p) * ((frac - 0.35) / 0.65)
        elif strong_vwap:
            if frac < 0.25:
                p = open_p + (end_p - open_p) * 0.65 * (frac / 0.25)
            elif frac < 0.70:
                p = open_p + (end_p - open_p) * (0.65 + 0.25 * ((frac - 0.25) / 0.45))
            else:
                p = open_p + (end_p - open_p) * (0.90 + 0.10 * ((frac - 0.70) / 0.30))
        else:
            p = open_p + (end_p - open_p) * frac

        p = round(max(low_p, min(high_p, p)), 2)
        step_amt = total_amt_yuan / n
        step_vol_hands = step_amt / max(p * 100.0, 1.0)
        cum_amt += step_amt
        cum_vol += step_vol_hands
        bars.append(
            MinuteBar(
                time=t,
                price=p,
                cum_volume_hands=round(cum_vol, 2),
                cum_amount=round(cum_amt, 2),
            )
        )
    return bars


def _make_daily_series(
    end_close: float,
    *,
    trend_up: bool = True,
    zt_days_recent: int = 1,
    vol_base_hands: float = 400000.0,
    today_vol_mult: float = 1.8,
    breakout_new_high: bool = True,
    count: int = 45,
) -> list[DailyBar]:
    """Generate realistic QFQ daily K-line history ending on latest day."""
    bars: list[DailyBar] = []
    start_date = datetime(2026, 10, 1)
    # Build backwards-consistent price path
    closes: list[float] = [end_close]
    for i in range(1, count):
        prev = closes[-1]
        if i <= zt_days_recent:
            prev_day = prev / 1.095
        elif trend_up:
            step = 0.012 if breakout_new_high else 0.005
            prev_day = prev / (1.0 + step)
        else:
            prev_day = prev * 1.006
        closes.append(round(max(prev_day, 1.5), 2))
    closes.reverse()

    for idx, c in enumerate(closes):
        d = (start_date + timedelta(days=idx)).strftime("%Y-%m-%d")
        prev_c = closes[idx - 1] if idx > 0 else round(c * 0.99, 2)
        o = round(prev_c * 1.004, 2)
        h = round(max(o, c) * 1.015, 2)
        l = round(min(o, c) * 0.988, 2)
        v = vol_base_hands * (today_vol_mult if idx == count - 1 else (0.85 + (idx % 5) * 0.08))
        bars.append(DailyBar(date=d, open=o, close=c, high=h, low=l, volume_hands=round(v, 1)))
    return bars


class MockMarketDataProvider(DataProvider):
    """Deterministic offline mock provider for unit tests, CI, and strategy demos."""

    source_name = "mock"

    def __init__(self) -> None:
        self._last_session: SessionType = SessionType.CLOSE
        self._concepts: dict[str, StockConcepts] = {
            "300339": StockConcepts(
                code="300339",
                boards=["华为鸿蒙", "开源鸿蒙", "华为昇腾", "人工智能", "信创", "国产软件", "AI智能体"],
                core_highlights=["开源鸿蒙核心共建单位，深度参与华为昇腾AI推理与国产操作系统生态"],
            ),
            "000158": StockConcepts(
                code="000158",
                boards=["华为概念", "华为鸿蒙", "华为鲲鹏", "信创", "算力概念", "人工智能"],
                core_highlights=["华为多维核心合作伙伴，深度布局鸿蒙、鲲鹏及行业信创解决方案"],
            ),
            "688256": StockConcepts(
                code="688256",
                boards=["AI芯片", "人工智能", "算力概念", "国产芯片", "半导体", "芯片概念"],
                core_highlights=["国产AI算力芯片核心龙头，受益于大模型训练与推理算力国产替代"],
            ),
            "300308": StockConcepts(
                code="300308",
                boards=["CPO", "光模块", "AI算力", "算力概念", "数据中心", "人工智能"],
                core_highlights=["全球高速光模块龙头，800G/1.6T产品深度受益于AI算力基建"],
            ),
            "688981": StockConcepts(
                code="688981",
                boards=["半导体", "国产芯片", "中芯概念", "先进封装", "自主可控", "芯片概念"],
                core_highlights=["中国大陆晶圆代工绝对龙头，半导体国产替代核心中军"],
            ),
            "000977": StockConcepts(
                code="000977",
                boards=["AI算力", "服务器", "液冷", "数据中心", "人工智能", "东数西算"],
                core_highlights=["AI服务器核心厂商，液冷与智算中心交付领跑行业"],
            ),
            "603019": StockConcepts(
                code="603019",
                boards=["算力概念", "液冷", "信创", "国产芯片", "人工智能", "数据中心"],
                core_highlights=["高端计算与浸没液冷领军企业，参股国产算力芯片形成生态协同"],
            ),
            "300474": StockConcepts(
                code="300474",
                boards=["AI芯片", "国产芯片", "半导体", "信创", "华为昇腾"],
                core_highlights=["国产GPU芯片核心标的，适配国产操作系统与信创生态"],
            ),
            "002405": StockConcepts(
                code="002405",
                boards=["华为汽车", "华为智驾", "无人驾驶", "人工智能", "车联网"],
                core_highlights=["智能驾驶与高精地图核心供应商，深度协同国产智驾生态"],
            ),
            "300024": StockConcepts(
                code="300024",
                boards=["人形机器人", "机器人概念", "具身智能", "人工智能"],
                core_highlights=["工业与具身智能机器人标杆企业"],
            ),
            "600519": StockConcepts(
                code="600519",
                boards=["白酒概念", "消费风格", "核心资产"],
                core_highlights=["高端白酒龙头（非科技题材，用于测试主线过滤）"],
            ),
            "002999": StockConcepts(
                code="002999",
                boards=["华为海思", "光刻机", "半导体", "国产芯片"],
                core_highlights=["一字板连续涨停标的（用于测试不可买入风向标分流）"],
            ),
            "000888": StockConcepts(
                code="000888",
                boards=["人工智能", "算力概念"],
                core_highlights=["ST风险股（用于测试风控强制过滤）"],
            ),
            "300888": StockConcepts(
                code="300888",
                boards=["AI应用", "大模型", "人工智能"],
                core_highlights=["高位炸板大跌出货样本（用于测试风险扣分与避雷）"],
            ),
        }

    def fetch_market_snapshot(
        self,
        session: SessionType,
        trade_date: str | None = None,
    ) -> MarketSnapshot:
        self._last_session = session
        tdate = trade_date or "2026-12-07"
        auc = session == SessionType.AUCTION
        mid = session == SessionType.MIDDAY
        scale = 0.085 if auc else (0.58 if mid else 1.0)

        indices = [
            IndexQuote(code="sh000001", name="上证指数", price=3395.80 if auc else 3412.55, prev_close=3384.20, pct_chg=0.34 if auc else 0.84, amount_yi=round(6850 * scale, 1)),
            IndexQuote(code="sz399001", name="深证成指", price=10928.40 if auc else 11045.80, prev_close=10862.40, pct_chg=0.61 if auc else 1.69, amount_yi=round(9420 * scale, 1)),
            IndexQuote(code="sz399006", name="创业板指", price=2280.10 if auc else 2318.60, prev_close=2256.30, pct_chg=1.05 if auc else 2.76, amount_yi=round(4680 * scale, 1)),
            IndexQuote(code="sh000688", name="科创50", price=1026.50 if auc else 1048.20, prev_close=1014.10, pct_chg=1.22 if auc else 3.36, amount_yi=round(1690 * scale, 1)),
            IndexQuote(code="sh000852", name="中证1000", price=6245.10 if auc else 6320.40, prev_close=6205.00, pct_chg=0.65 if auc else 1.86, amount_yi=round(3920 * scale, 1)),
        ]

        quotes: dict[str, StockQuote] = {
            # 1. 润和软件：20cm 人气+领涨双料核心龙（竞价抢筹 / 午盘半路 / 盘后强势突破）
            "300339": StockQuote(
                code="300339", name="润和软件",
                price=57.65 if auc else 61.80, prev_close=55.00, open_price=57.65 if auc else 56.20,
                high=57.65 if auc else 62.50, low=57.65 if auc else 55.80,
                pct_chg=4.82 if auc else 12.36, volume_hands=1280000 * scale,
                amount_yi=round(76.5 * scale, 2), turnover_pct=round(16.2 * scale, 2),
                volume_ratio=2.45, float_mv_yi=478.0, total_mv_yi=492.0,
                limit_up_price=66.00, limit_down_price=44.00, bid1_price=57.65 if auc else 61.79, bid1_vol_hands=1800,
                industry="软件开发",
            ),
            # 2. 常山北明：主板人气龙（竞价换手接力 / 午盘强势冲板 / 换手涨停）
            "000158": StockQuote(
                code="000158", name="常山北明",
                price=28.05 if auc else (28.65 if mid else 29.70),
                prev_close=27.00, open_price=28.05 if auc else 27.35,
                high=28.05 if auc else (28.90 if mid else 29.70), low=28.05 if auc else 27.10,
                pct_chg=3.89 if auc else (6.11 if mid else 10.00),
                volume_hands=1850000 * scale,
                amount_yi=round(54.2 * scale, 2), turnover_pct=round(13.8 * scale, 2),
                volume_ratio=2.15, float_mv_yi=435.0, total_mv_yi=474.0,
                limit_up_price=29.70, limit_down_price=24.30,
                bid1_price=28.05 if auc else (28.64 if mid else 29.70),
                bid1_vol_hands=4200 if auc else (3500 if mid else 92000),
                industry="软件开发",
            ),
            # 3. 寒武纪：科创板 20cm 国产AI算力领涨先锋
            "688256": StockQuote(
                code="688256", name="寒武纪-U",
                price=606.50 if auc else 648.00, prev_close=582.00, open_price=606.50 if auc else 592.00,
                high=606.50 if auc else 656.00, low=606.50 if auc else 588.00,
                pct_chg=4.21 if auc else 11.34, volume_hands=122000 * scale,
                amount_yi=round(78.4 * scale, 2), turnover_pct=round(5.4 * scale, 2),
                volume_ratio=1.95, float_mv_yi=2680.0, total_mv_yi=2680.0,
                limit_up_price=698.40, limit_down_price=465.60,
                industry="半导体",
            ),
            # 4. 中际旭创：AI算力 CPO 大容量趋势中军（稳健低吸/沿均线上行）
            "300308": StockQuote(
                code="300308", name="中际旭创", price=148.60, prev_close=142.20, open_price=143.50,
                high=150.20, low=142.80, pct_chg=4.50, volume_hands=420000 * scale,
                amount_yi=round(62.1 * scale, 2), turnover_pct=round(4.1 * scale, 2),
                volume_ratio=1.62, float_mv_yi=1620.0, total_mv_yi=1660.0,
                limit_up_price=170.64, limit_down_price=113.76,
                industry="通信设备",
            ),
            # 5. 中芯国际：国产替代半导体绝对中军
            "688981": StockQuote(
                code="688981", name="中芯国际", price=102.80, prev_close=96.50, open_price=97.60,
                high=104.10, low=97.10, pct_chg=6.53, volume_hands=980000 * scale,
                amount_yi=round(99.5 * scale, 2), turnover_pct=round(5.8 * scale, 2),
                volume_ratio=2.10, float_mv_yi=2010.0, total_mv_yi=2010.0,
                limit_up_price=115.80, limit_down_price=77.20,
                industry="半导体",
            ),
            # 6. 浪潮信息：AI服务器 炸板分歧/弱转强观察
            "000977": StockQuote(
                code="000977", name="浪潮信息", price=55.80, prev_close=52.10, open_price=53.00,
                high=57.31, low=52.90, pct_chg=7.10, volume_hands=920000 * scale,
                amount_yi=round(50.8 * scale, 2), turnover_pct=round(6.8 * scale, 2),
                volume_ratio=2.30, float_mv_yi=818.0, total_mv_yi=822.0,
                limit_up_price=57.31, limit_down_price=46.89,
                industry="计算机设备",
            ),
            # 7. 中科曙光：信创+液冷算力主板领涨龙
            "603019": StockQuote(
                code="603019", name="中科曙光", price=76.80, prev_close=71.80, open_price=72.50,
                high=77.40, low=72.10, pct_chg=6.96, volume_hands=680000 * scale,
                amount_yi=round(51.4 * scale, 2), turnover_pct=round(4.9 * scale, 2),
                volume_ratio=1.88, float_mv_yi=1120.0, total_mv_yi=1120.0,
                limit_up_price=78.98, limit_down_price=64.62,
                industry="计算机设备",
            ),
            # 8. 景嘉微：国产GPU 20cm 补涨先锋
            "300474": StockQuote(
                code="300474", name="景嘉微", price=98.40, prev_close=89.90, open_price=91.00,
                high=99.60, low=90.50, pct_chg=9.45, volume_hands=210000 * scale,
                amount_yi=round(20.1 * scale, 2), turnover_pct=round(7.6 * scale, 2),
                volume_ratio=2.25, float_mv_yi=320.0, total_mv_yi=448.0,
                limit_up_price=107.88, limit_down_price=71.92,
                industry="半导体",
            ),
            # 9. 四维图新：华为智驾低位首板换手
            "002405": StockQuote(
                code="002405", name="四维图新", price=11.00, prev_close=10.00, open_price=10.18,
                high=11.00, low=10.12, pct_chg=10.00, volume_hands=1800000 * scale,
                amount_yi=round(19.2 * scale, 2), turnover_pct=round(8.2 * scale, 2),
                volume_ratio=2.60, float_mv_yi=258.0, total_mv_yi=261.0,
                limit_up_price=11.00, limit_down_price=9.00,
                bid1_price=11.00, bid1_vol_hands=150000,
                industry="软件开发",
            ),
            # 10. 机器人：泛科技前沿人形机器人弹性标的
            "300024": StockQuote(
                code="300024", name="机器人", price=21.60, prev_close=19.80, open_price=20.10,
                high=21.95, low=19.95, pct_chg=9.09, volume_hands=860000 * scale,
                amount_yi=round(18.2 * scale, 2), turnover_pct=round(6.1 * scale, 2),
                volume_ratio=1.92, float_mv_yi=332.0, total_mv_yi=338.0,
                limit_up_price=23.76, limit_down_price=15.84,
                industry="自动化设备",
            ),
            # 11. 华芯光刻(模拟)：一字4连板风向标（买不到，必须分流到 benchmarks！）
            "002999": StockQuote(
                code="002999", name="华芯光刻", price=44.00, prev_close=40.00, open_price=44.00,
                high=44.00, low=44.00, pct_chg=10.00, volume_hands=42000 * scale,
                amount_yi=round(1.85 * scale, 2), turnover_pct=round(0.95 * scale, 2),
                volume_ratio=0.55, float_mv_yi=195.0, total_mv_yi=220.0,
                limit_up_price=44.00, limit_down_price=36.00,
                bid1_price=44.00, bid1_vol_hands=450000,
                industry="半导体",
            ),
            # 12. 贵州茅台：非科技股（用于验证主线隔离）
            "600519": StockQuote(
                code="600519", name="贵州茅台", price=1520.00, prev_close=1510.00, open_price=1512.00,
                high=1525.00, low=1508.00, pct_chg=0.66, volume_hands=28000 * scale,
                amount_yi=round(42.5 * scale, 2), turnover_pct=0.22,
                volume_ratio=0.95, float_mv_yi=19000.0, total_mv_yi=19000.0,
                industry="白酒",
            ),
            # 13. ST样例（必须被过滤）
            "000888": StockQuote(
                code="000888", name="ST智算", price=6.20, prev_close=5.90, open_price=6.00,
                high=6.20, low=5.95, pct_chg=5.08, volume_hands=200000,
                amount_yi=1.2, turnover_pct=4.5, volume_ratio=1.5, float_mv_yi=35.0,
                industry="软件开发",
            ),
            # 14. 高位天量冲高回落避雷样本
            "300888": StockQuote(
                code="300888", name="云媒智联", price=31.20, prev_close=30.80, open_price=34.50,
                high=36.96, low=30.60, pct_chg=1.30, volume_hands=920000 * scale,
                amount_yi=round(31.2 * scale, 2), turnover_pct=round(46.5 * scale, 2),
                volume_ratio=3.8, float_mv_yi=68.0, total_mv_yi=80.0,
                limit_up_price=36.96, limit_down_price=24.64,
                industry="互联网服务",
            ),
        }

        zt_pool = [
            LimitPoolItem(
                code="002999", name="华芯光刻", pool_type="ZT", price=44.00, pct_chg=10.00,
                amount_yi=round(1.85 * scale, 2), float_mv_yi=195.0, turnover_pct=0.95,
                limit_up_days=4, first_seal_time="09:25:00", last_seal_time="09:25:00",
                seal_amount_yi=19.8, broken_count=0, zt_stat_days=4, zt_stat_count=4, industry="半导体",
            ),
            LimitPoolItem(
                code="002405", name="四维图新", pool_type="ZT", price=11.00, pct_chg=10.00,
                amount_yi=round(19.2 * scale, 2), float_mv_yi=258.0, turnover_pct=round(8.2 * scale, 2),
                limit_up_days=1, first_seal_time="10:12:30", last_seal_time="10:12:30",
                seal_amount_yi=1.65, broken_count=0, zt_stat_days=1, zt_stat_count=1, industry="软件开发",
            ),
        ]
        if not mid:
            zt_pool.append(
                LimitPoolItem(
                    code="000158", name="常山北明", pool_type="ZT", price=29.70, pct_chg=10.00,
                    amount_yi=54.2, float_mv_yi=435.0, turnover_pct=13.8,
                    limit_up_days=2, first_seal_time="10:28:15", last_seal_time="14:05:10",
                    seal_amount_yi=2.73, broken_count=1, zt_stat_days=5, zt_stat_count=3, industry="软件开发",
                )
            )
        # Add synthetic breadth ZT items for realistic market mood stats
        for i in range(1, 56):
            zt_pool.append(
                LimitPoolItem(
                    code=f"609{i:03d}", name=f"模拟涨停{i}", pool_type="ZT",
                    price=15.0, pct_chg=10.0, amount_yi=4.2, float_mv_yi=50.0,
                    turnover_pct=8.5, limit_up_days=2 if i <= 8 else 1,
                    first_seal_time="10:30:00", seal_amount_yi=0.8, industry="电子",
                )
            )

        zb_pool = [
            LimitPoolItem(
                code="000977", name="浪潮信息", pool_type="ZB", price=55.80, pct_chg=7.10,
                amount_yi=round(50.8 * scale, 2), float_mv_yi=818.0, turnover_pct=round(6.8 * scale, 2),
                first_seal_time="10:42:00", broken_count=1, zt_stat_days=3, zt_stat_count=1, industry="计算机设备",
            ),
            LimitPoolItem(
                code="300888", name="云媒智联", pool_type="ZB", price=31.20, pct_chg=1.30,
                amount_yi=round(31.2 * scale, 2), float_mv_yi=68.0, turnover_pct=round(46.5 * scale, 2),
                first_seal_time="09:45:00", broken_count=3, industry="互联网服务",
            ),
        ] + [
            LimitPoolItem(code=f"608{i:03d}", name=f"模拟炸板{i}", pool_type="ZB", price=12.0, pct_chg=4.5)
            for i in range(1, 13)
        ]

        dt_pool = [
            LimitPoolItem(code=f"607{i:03d}", name=f"模拟跌停{i}", pool_type="DT", price=8.0, pct_chg=-10.0)
            for i in range(1, 5)
        ]

        qs_pool = [
            LimitPoolItem(code="300339", name="润和软件", pool_type="QS", price=61.80, pct_chg=12.36, is_new_high=True, zt_stat_days=6, zt_stat_count=2),
            LimitPoolItem(code="688256", name="寒武纪-U", pool_type="QS", price=648.00, pct_chg=11.34, is_new_high=True),
            LimitPoolItem(code="688981", name="中芯国际", pool_type="QS", price=102.80, pct_chg=6.53, is_new_high=True),
            LimitPoolItem(code="603019", name="中科曙光", pool_type="QS", price=76.80, pct_chg=6.96, is_new_high=True),
            LimitPoolItem(code="300474", name="景嘉微", pool_type="QS", price=98.40, pct_chg=9.45, is_new_high=False),
        ]

        yzt_pool = [
            LimitPoolItem(code="000158", name="常山北明", pool_type="YZT", price=29.70, pct_chg=6.11 if mid else 10.0, yesterday_lbc=1),
            LimitPoolItem(code="002999", name="华芯光刻", pool_type="YZT", price=44.00, pct_chg=10.0, yesterday_lbc=3),
            LimitPoolItem(code="609001", name="模拟昨板A", pool_type="YZT", price=18.0, pct_chg=3.4, yesterday_lbc=1),
            LimitPoolItem(code="609002", name="模拟昨板B", pool_type="YZT", price=12.0, pct_chg=1.8, yesterday_lbc=1),
            LimitPoolItem(code="609003", name="模拟昨板C", pool_type="YZT", price=10.0, pct_chg=-1.5, yesterday_lbc=1),
        ]

        popularity_rank = [
            PopularityItem(code="000158", rank=1, rank_change=3, hist_rank_change=6),
            PopularityItem(code="300339", rank=2, rank_change=5, hist_rank_change=8),
            PopularityItem(code="688981", rank=4, rank_change=2, hist_rank_change=4),
            PopularityItem(code="000977", rank=7, rank_change=6, hist_rank_change=12),
            PopularityItem(code="688256", rank=9, rank_change=4, hist_rank_change=7),
            PopularityItem(code="603019", rank=14, rank_change=8, hist_rank_change=15),
            PopularityItem(code="300308", rank=18, rank_change=1, hist_rank_change=3),
            PopularityItem(code="002999", rank=22, rank_change=12, hist_rank_change=20),
            PopularityItem(code="300024", rank=28, rank_change=10, hist_rank_change=14),
            PopularityItem(code="002405", rank=35, rank_change=22, hist_rank_change=30),
            PopularityItem(code="300474", rank=44, rank_change=18, hist_rank_change=25),
            PopularityItem(code="300888", rank=52, rank_change=-15, hist_rank_change=-8),
        ]

        concept_boards = [
            ConceptBoard(code="gn_hwhm", name="华为鸿蒙", pct_chg=4.35, amount_yi=248.0, leader_name="润和软件", leader_code="300339", leader_pct=12.36),
            ConceptBoard(code="gn_hwhs", name="华为海思", pct_chg=3.92, amount_yi=192.0, leader_name="华芯光刻", leader_code="002999", leader_pct=10.00),
            ConceptBoard(code="gn_gcrj", name="国产软件", pct_chg=3.65, amount_yi=215.0, leader_name="常山北明", leader_code="000158", leader_pct=10.00),
            ConceptBoard(code="gn_ai", name="AI算力", pct_chg=3.80, amount_yi=320.0, leader_name="寒武纪-U", leader_code="688256", leader_pct=11.34),
            ConceptBoard(code="gn_semi", name="半导体国产替代", pct_chg=3.40, amount_yi=360.0, leader_name="中芯国际", leader_code="688981", leader_pct=6.53),
            ConceptBoard(code="gn_zjqrgn", name="机器人概念", pct_chg=2.25, amount_yi=135.0, leader_name="机器人", leader_code="300024", leader_pct=9.09),
        ]

        return MarketSnapshot(
            trade_date=tdate,
            captured_at=datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S"),
            session=session,
            data_source=self.source_name,
            indices=indices,
            zt_pool=zt_pool,
            zb_pool=zb_pool,
            dt_pool=dt_pool,
            qs_pool=qs_pool,
            yzt_pool=yzt_pool,
            popularity_rank=popularity_rank,
            concept_boards=concept_boards,
            quotes=quotes,
        )

    def fetch_stock_concepts(self, codes: list[str]) -> dict[str, StockConcepts]:
        return {c: self._concepts.get(c, StockConcepts(code=c)) for c in codes}

    def fetch_minute_bars(self, codes: list[str]) -> dict[str, list[MinuteBar]]:
        snapshot = self.fetch_market_snapshot(self._last_session)
        mid_only = self._last_session == SessionType.MIDDAY
        out: dict[str, list[MinuteBar]] = {}
        for c in codes:
            q = snapshot.quotes.get(c)
            if not q:
                out[c] = []
                continue
            fade = c == "300888"
            out[c] = _make_minute_series(
                q.open_price, q.price, q.high, q.low, max(q.amount_yi, 1.0),
                strong_vwap=not fade, fade_late=fade, midday_only=mid_only,
            )
        return out

    def fetch_daily_bars(self, codes: list[str], count: int = 45) -> dict[str, list[DailyBar]]:
        snapshot = self.fetch_market_snapshot(self._last_session)
        out: dict[str, list[DailyBar]] = {}
        for c in codes:
            q = snapshot.quotes.get(c)
            if not q:
                out[c] = []
                continue
            if c == "300888":
                out[c] = _make_daily_series(q.price, trend_up=True, zt_days_recent=3, today_vol_mult=3.5, count=count)
            elif c == "002999":
                out[c] = _make_daily_series(q.price, trend_up=True, zt_days_recent=4, today_vol_mult=0.4, count=count)
            elif c in ("300339", "000158", "688256"):
                out[c] = _make_daily_series(q.price, trend_up=True, zt_days_recent=1, today_vol_mult=2.2, breakout_new_high=True, count=count)
            else:
                out[c] = _make_daily_series(q.price, trend_up=True, zt_days_recent=0, today_vol_mult=1.6, breakout_new_high=True, count=count)
        return out
