from __future__ import annotations

from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from ashare_hunter.cli import main as cli_main
from ashare_hunter.config import load_config
from ashare_hunter.etf.models import EtfQuote, EtfWatchlistItem
from ashare_hunter.etf.provider import MockEtfDataProvider
from ashare_hunter.etf_t.engine import (
    CHINA_TZ,
    build_etf_t_watch_item,
    detect_etf_t_window,
    evaluate_etf_t_signal,
)
from ashare_hunter.etf_t.models import EtfTWatchItem, detect_etf_t0_eligible
from ashare_hunter.models import MinuteBar
from ashare_hunter.storage.cache_db import HunterDatabase
from ashare_hunter.web.app import create_app


def _make_minute_series(prices: list[float], start_hhmm: str = "0930") -> list[MinuteBar]:
    bars: list[MinuteBar] = []
    cum_amt = 0.0
    cum_vol = 0.0
    h0 = int(start_hhmm[:2])
    m0 = int(start_hhmm[2:])
    for i, p in enumerate(prices):
        total_m = h0 * 60 + m0 + i
        hh, mm = total_m // 60, total_m % 60
        step_amt = 5_000_000.0
        cum_amt += step_amt
        cum_vol += step_amt / (p * 100.0)
        bars.append(
            MinuteBar(
                time=f"{hh:02d}{mm:02d}",
                price=round(p, 3),
                cum_volume_hands=round(cum_vol, 1),
                cum_amount=round(cum_amt, 1),
            )
        )
    return bars


def test_detect_etf_t0_eligible_rules() -> None:
    # True T+0 ETFs (cross-border / gold / bond)
    assert detect_etf_t0_eligible("513180", "恒生科技ETF华夏") is True
    assert detect_etf_t0_eligible("518880", "黄金ETF华安") is True
    assert detect_etf_t0_eligible("511090", "30年国债ETF") is True
    assert detect_etf_t0_eligible("159941", "纳指ETF广发") is True
    assert detect_etf_t0_eligible("159509", "纳指科技ETF") is True
    # A-share equity T+1 ETFs (require base shares for intraday T)
    assert detect_etf_t0_eligible("510300", "沪深300ETF华泰柏瑞") is False
    assert detect_etf_t0_eligible("588000", "科创50ETF华夏") is False
    assert detect_etf_t0_eligible("512480", "半导体ETF国联安") is False
    assert detect_etf_t0_eligible("159915", "创业板ETF易方达") is False


def test_detect_etf_t_window_all_sessions() -> None:
    assert detect_etf_t_window(datetime(2026, 12, 7, 9, 20, tzinfo=CHINA_TZ))[:4] == ("集合竞价", "盘前竞价观察", True, True)
    assert detect_etf_t_window(datetime(2026, 12, 7, 9, 35, tzinfo=CHINA_TZ))[:4] == ("早盘急震", "开盘博弈·提高门槛", True, True)
    assert detect_etf_t_window(datetime(2026, 12, 7, 10, 15, tzinfo=CHINA_TZ))[:5] == ("上午主攻", "上午黄金做T窗", True, False, False)
    assert detect_etf_t_window(datetime(2026, 12, 7, 12, 0, tzinfo=CHINA_TZ))[:3] == ("午间休盘", "午间休盘", False)
    assert detect_etf_t_window(datetime(2026, 12, 7, 13, 40, tzinfo=CHINA_TZ))[:5] == ("午后实操", "午后黄金做T窗", True, False, False)
    assert detect_etf_t_window(datetime(2026, 12, 7, 14, 50, tzinfo=CHINA_TZ))[:5] == ("尾盘风控", "尾盘平T窗口", True, False, True)
    assert detect_etf_t_window(datetime(2026, 12, 5, 10, 0, tzinfo=CHINA_TZ))[:3] == ("休市复盘", "休市复盘", False)


def test_evaluate_positive_t_buy_and_falling_knife_guard() -> None:
    watch = EtfTWatchItem(
        code="512480",
        name="半导体ETF",
        t0_eligible=False,
        t_mode="both",
        sensitivity="balanced",
        base_shares=10000,
        base_cost=1.000,
        t_lot_shares=2000,
        atr14_pct=1.80,
        prev_close=1.000,
    )

    # Case 1: Plunging straight down with NO stabilization -> should warn PREPARE_BUY_T (not catch falling knife)
    plunge_prices = [1.002, 1.001, 1.000, 0.999, 0.998, 0.997, 0.995, 0.993, 0.990, 0.987, 0.984, 0.981, 0.978]
    bars_plunge = _make_minute_series(plunge_prices)
    q_plunge = EtfQuote(
        code="512480",
        name="半导体ETF",
        price=0.978,
        prev_close=1.000,
        open_price=1.002,
        high=1.002,
        low=0.978,
        pct_chg=-2.20,
        amount_yi=8.5,
        iopv=0.979,
        premium_pct=-0.10,
    )
    sig_plunge = evaluate_etf_t_signal(watch, q_plunge, bars_plunge)
    assert sig_plunge.signal_code == "PREPARE_BUY_T"
    assert sig_plunge.action_verb == "准备低吸"

    # Case 2: Sharp flush below VWAP + lower Bollinger + oversold RSI6 + 3-min stabilization rebound -> BUY_T!
    stabilized_prices = [
        1.002, 1.001, 1.000, 1.000, 0.999, 0.998, 0.997, 0.995, 0.992,
        0.989, 0.986, 0.983, 0.981, 0.979, 0.978, 0.979, 0.980, 0.981,
    ]
    bars_stab = _make_minute_series(stabilized_prices)
    q_stab = EtfQuote(
        code="512480",
        name="半导体ETF",
        price=0.981,
        prev_close=1.000,
        open_price=1.002,
        high=1.002,
        low=0.978,
        pct_chg=-1.90,
        amount_yi=9.2,
        iopv=0.983,
        premium_pct=-0.20,
    )
    sig_buy = evaluate_etf_t_signal(watch, q_stab, bars_stab)
    assert sig_buy.signal_code == "BUY_T"
    assert sig_buy.action_verb == "正T低吸"
    assert sig_buy.expected_pair_price > q_stab.price

    # Case 3: High IOPV premium (>= 2.0%) blocks BUY_T with RISK_HOLD
    q_prem_trap = q_stab.model_copy(update={"premium_pct": 2.65, "iopv": 0.955})
    sig_veto = evaluate_etf_t_signal(watch, q_prem_trap, bars_stab)
    assert sig_veto.signal_code == "RISK_HOLD"
    assert sig_veto.action_verb == "严禁追溢"


def test_evaluate_reverse_t_sell_and_active_leg_closure() -> None:
    watch = EtfTWatchItem(
        code="513180",
        name="恒生科技ETF",
        t0_eligible=True,
        t_mode="both",
        sensitivity="balanced",
        base_shares=10000,
        base_cost=0.720,
        t_lot_shares=2000,
        atr14_pct=1.80,
        prev_close=0.720,
    )

    # Spike well above VWAP + upper Bollinger + slight pullback from high -> SELL_T
    spike_prices = [
        0.719, 0.720, 0.720, 0.721, 0.721, 0.722, 0.723, 0.725, 0.727,
        0.730, 0.733, 0.736, 0.738, 0.740, 0.741, 0.739, 0.738, 0.737,
    ]
    bars_spike = _make_minute_series(spike_prices)
    q_spike = EtfQuote(
        code="513180",
        name="恒生科技ETF",
        price=0.737,
        prev_close=0.720,
        open_price=0.719,
        high=0.741,
        low=0.719,
        pct_chg=2.36,
        amount_yi=16.0,
        iopv=0.728,
        premium_pct=1.24,
    )
    sig_sell = evaluate_etf_t_signal(watch, q_spike, bars_spike)
    assert sig_sell.signal_code == "SELL_T"
    assert sig_sell.action_verb == "反T高抛"

    # Active LONG_T opened at 0.722, price rallied to 0.737 (+2.08% > target) -> CLOSE_LONG_T!
    watch_long = watch.model_copy(
        update={
            "active_leg": "LONG_T",
            "active_leg_price": 0.722,
            "active_leg_shares": 2000,
            "active_leg_time": "09:50:00",
        }
    )
    sig_close = evaluate_etf_t_signal(watch_long, q_spike, bars_spike)
    assert sig_close.signal_code == "CLOSE_LONG_T"
    assert sig_close.action_verb == "正T兑现"
    assert sig_close.active_leg_net_pct is not None and sig_close.active_leg_net_pct > 1.8
    assert sig_close.active_leg_est_profit_yuan is not None and sig_close.active_leg_est_profit_yuan > 25.0
    assert sig_close.projected_new_cost is not None and sig_close.projected_new_cost < 0.720

    # Tail window with open leg -> TAIL_CLOSE_T reminder
    sig_tail = evaluate_etf_t_signal(watch_long, q_spike, bars_spike, is_tail_close_window=True)
    assert sig_tail.signal_code == "TAIL_CLOSE_T"
    assert sig_tail.action_verb == "尾盘平T"


def test_etf_t_fastapi_endpoints_full_lifecycle(tmp_path: Path) -> None:
    cfg = load_config(
        overrides={
            "app": {
                "db_path": str(tmp_path / "etft_e2e.db"),
                "reports_dir": str(tmp_path / "reports"),
            }
        }
    )
    app = create_app(cfg)
    client = TestClient(app)

    # 1. Presets endpoint
    pres = client.get("/api/etf-t/presets")
    assert pres.status_code == 200
    assert len(pres.json()["presets"]) >= 6

    # 2. Empty tick works cleanly
    empty = client.post("/api/etf-t/tick", json={"simulate": False, "source": "mock"})
    assert empty.status_code == 200
    assert empty.json()["tick"]["stats"]["total"] == 0

    # 3. Batch add custom ETFs (mix of T+1 equity ETF & T+0 cross-border/gold ETF)
    add_res = client.post(
        "/api/etf-t/watchlist",
        json={
            "code": "588000, 512480, 513180",
            "t_mode": "both",
            "sensitivity": "balanced",
            "base_shares": 10000,
            "base_cost": 1.120,
            "t_lot_shares": 2000,
            "source": "mock",
        },
    )
    assert add_res.status_code == 200
    added = add_res.json()["added"]
    assert len(added) == 3
    by_code = {x["code"]: x for x in added}
    assert by_code["513180"]["t0_eligible"] is True
    assert by_code["588000"]["t0_eligible"] is False
    assert by_code["512480"]["atr14_pct"] > 0

    # 4. Seed ETF swing watchlist and verify 1-click import into做T pool
    db = HunterDatabase(tmp_path / "etft_e2e.db")
    db.upsert_etf_watchlist(EtfWatchlistItem(code="518880", name="黄金ETF华安", added_at="2026-12-07 09:30:00"))
    imp = client.post("/api/etf-t/import-from-etf-watchlist", json={"source": "mock"})
    assert imp.status_code == 200
    assert imp.json()["total"] == 4
    assert any(x["code"] == "518880" and x["t0_eligible"] is True for x in imp.json()["added"])

    # 5. Update custom price triggers & sensitivity via PATCH
    patch = client.patch(
        "/api/etf-t/watchlist/588000",
        json={"sensitivity": "aggressive", "target_spread_pct": 0.85, "custom_buy_price": 1.095},
    )
    assert patch.status_code == 200
    assert patch.json()["item"]["sensitivity"] == "aggressive"
    assert patch.json()["item"]["custom_buy_price"] == 1.095

    # 6. Run 4-stage intraday simulation and verify alerts & active T-leg open/close ledger flow
    sim1 = client.post("/api/etf-t/tick", json={"simulate": True, "sim_step": 1, "source": "mock"})
    assert sim1.status_code == 200
    t1 = sim1.json()["tick"]
    assert len(t1["items"]) == 4
    assert any(x["signal_code"] in ("BUY_T", "SELL_T") for x in t1["items"])
    assert len(t1["new_alerts"]) >= 1

    # Open LONG_T leg on 512480 at Step 1 price
    item_512480 = next(x for x in t1["items"] if x["watch"]["code"] == "512480")
    buy_px = item_512480["price"]
    open_res = client.post(
        "/api/etf-t/watchlist/512480/open-leg",
        json={"direction": "LONG_T", "price": buy_px, "shares": 2000},
    )
    assert open_res.status_code == 200
    assert open_res.json()["item"]["active_leg"] == "LONG_T"

    # Advance to Step 2 (pulse rally) -> should trigger CLOSE_LONG_T on 512480!
    sim2 = client.post("/api/etf-t/tick", json={"simulate": True, "sim_step": 2, "source": "mock"})
    assert sim2.status_code == 200
    t2 = sim2.json()["tick"]
    item_512480_s2 = next(x for x in t2["items"] if x["watch"]["code"] == "512480")
    assert item_512480_s2["signal_code"] == "CLOSE_LONG_T"
    sell_px = item_512480_s2["price"]
    assert sell_px > buy_px

    # Close LONG_T leg -> records trade in ledger & reduces base_cost!
    orig_cost = item_512480_s2["watch"]["base_cost"]
    close_res = client.post(
        "/api/etf-t/watchlist/512480/close-leg",
        json={"close_price": sell_px, "update_base_cost": True, "note": "演练正T闭环"},
    )
    assert close_res.status_code == 200
    trade = close_res.json()["trade"]
    assert trade["direction"] == "正T"
    assert trade["net_profit_yuan"] > 0
    assert close_res.json()["item"]["active_leg"] == ""
    assert close_res.json()["item"]["base_cost"] < orig_cost

    # Verify trades ledger & alerts endpoints
    trades_res = client.get("/api/etf-t/trades")
    assert trades_res.status_code == 200
    assert len(trades_res.json()["items"]) == 1
    assert trades_res.json()["summary"]["today_count"] == 1
    assert trades_res.json()["summary"]["today_profit_yuan"] > 0

    alerts_res = client.get("/api/etf-t/alerts")
    assert alerts_res.status_code == 200
    assert len(alerts_res.json()["items"]) >= 1

    # Open & cancel leg, delete trade, remove single & clear watchlist
    assert client.post("/api/etf-t/watchlist/513180/open-leg", json={"direction": "SHORT_T", "price": 0.740, "shares": 2000}).status_code == 200
    cancel_res = client.post("/api/etf-t/watchlist/513180/cancel-leg")
    assert cancel_res.status_code == 200
    assert cancel_res.json()["item"]["active_leg"] == ""

    assert client.delete(f"/api/etf-t/trades/{trade['trade_id']}").status_code == 200
    assert client.delete("/api/etf-t/alerts").status_code == 200
    assert client.delete("/api/etf-t/watchlist/518880").json()["removed"] is True
    assert client.delete("/api/etf-t/watchlist").status_code == 200
    assert client.get("/api/etf-t/watchlist").json()["total"] == 0


def test_etf_t_cli_command_smoke(tmp_path: Path) -> None:
    cfg_path = tmp_path / "strategy_test.yaml"
    cfg_path.write_text(
        f"app:\n  db_path: '{(tmp_path / 'cli_etft.db').as_posix()}'\n  reports_dir: '{(tmp_path / 'rep').as_posix()}'\n",
        encoding="utf-8",
    )
    rc = cli_main(["--config", str(cfg_path), "etf-t", "--mock", "--add", "588000,513180", "--simulate", "--once"])
    assert rc == 0
