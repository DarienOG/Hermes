"""Tests run against a fake broker - no network, no account needed."""
import csv
import importlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))


@pytest.fixture
def fx(tmp_path, monkeypatch):
    monkeypatch.setenv("FX_HOME", str(tmp_path))
    import fx as module
    return importlib.reload(module)


class Cfg:
    live = False
    risk_percent, atr_period, timeframe = 1.0, 14, "H1"
    start_mult, min_mult, tighten_per_r, interval = 3.0, 1.0, 0.5, 60
    max_open_risk, max_daily_loss_r, max_spread_pct = 3.0, 3.0, 10.0
    max_slippage_pct, max_margin_pct, friday_cutoff = 10.0, 50.0, None
    account = "101-test"


class FakeBroker:
    """EUR_USD, USD account of 100,000, every candle has a 0.0010 range -> ATR 0.0010."""

    def __init__(self):
        self.bid, self.ask = 1.1000, 1.1002
        self.trades, self.closed, self.stop_updates = {}, {}, []

    def summary(self):
        return {"NAV": "100000", "currency": "USD"}

    def instrument(self, name):
        return {"displayPrecision": 5, "pipLocation": -4, "tradeUnitsPrecision": 0, "minimumTradeSize": "1"}

    def candles(self, name, granularity, count=200):
        return [("2026-01-01T%02d:00:00.000000000Z" % (i % 24), 1.1005, 1.0995, 1.1000, True) for i in range(50)]

    def price(self, name, home):
        return self.bid, self.ask, True, 1.0

    def market_order(self, name, units, stop, bound):
        fill = self.ask if float(units) > 0 else self.bid
        self.last_bound = float(bound)
        self.trades["7"] = {"id": "7", "instrument": name, "price": str(fill), "currentUnits": units,
                            "initialUnits": units, "openTime": "2026-06-01T00:00:00.000000000Z",
                            "stopLossOrder": {"price": stop},
                            "clientExtensions": {"tag": "fxstop", "comment": "stop=" + stop}}
        return {"orderFillTransaction": {"time": "2026-06-01T00:00:00.000000000Z",
                                         "tradeOpened": {"tradeID": "7", "units": units, "price": str(fill)}}}

    def set_stop(self, tid, price):
        self.trades[tid]["stopLossOrder"] = {"price": price}
        self.stop_updates.append(float(price))

    def open_trades(self):
        return dict(self.trades)

    def trade(self, tid):
        return self.closed[tid]

    def stop_out(self, tid):
        price = self.trades.pop(tid)["stopLossOrder"]["price"]
        self.closed[tid] = {"state": "CLOSED", "averageClosePrice": price, "realizedPL": "1333.33",
                            "financing": "-33.33",
                            "closeTime": "2026-06-02T12:00:00.000000000Z"}


def test_atr_of_constant_range(fx):
    assert fx.atr([(1.1005, 1.0995, 1.1000)] * 40, 14) == pytest.approx(0.0010)


def test_position_size_risks_one_percent(fx):
    units = fx.position_size(100_000, 1.0, 0.0030, 1.0)
    assert units == 333_333                       # 333,333 x 0.0030 = $1,000
    # JPY-quoted pair: 0.45 yen stop, 1 JPY = 0.0065 USD
    units = fx.position_size(100_000, 1.0, 0.45, 0.0065)
    assert units * 0.45 * 0.0065 == pytest.approx(1000, abs=0.01)


def test_trail_tightens_and_never_loosens(fx):
    entry, stop0, a = 1.1000, 1.0970, 0.0010      # 1R = 30 pips
    # No progress: stop stays put.
    assert fx.trail_stop("long", entry, stop0, stop0, entry, a) == pytest.approx(stop0)
    # Peak at +2R: multiple is 2.0 -> stop 20 pips behind peak, i.e. +1.33R locked.
    assert fx.trail_stop("long", entry, stop0, stop0, 1.1060, a) == pytest.approx(1.1040)
    # Peak at +6R: multiple floors at 1.0.
    assert fx.trail_stop("long", entry, stop0, stop0, 1.1180, a) == pytest.approx(1.1170)
    # Volatility explodes: candidate is worse, so the stop does not move back.
    assert fx.trail_stop("long", entry, stop0, 1.1040, 1.1060, 0.0050) == 1.1040
    # Mirror image for shorts.
    assert fx.trail_stop("short", entry, 1.1030, 1.1030, 1.0940, a) == pytest.approx(1.0960)
    assert fx.trail_stop("short", entry, 1.1030, 1.0960, 1.0940, 0.0050) == 1.0960


def test_full_lifecycle_long(fx, capsys):
    api, cfg, said = FakeBroker(), Cfg(), []
    tid = fx.open_trade(api, cfg, "long", "eur/usd")
    s = fx.load_state()[tid]
    assert s["entry"] == 1.1002 and s["initial_stop"] == 1.0972     # 3 x ATR below the ask
    assert s["units"] == 333_333
    assert api.trades[tid]["stopLossOrder"]["price"] == "1.09720"   # stop went in with the order

    fx.tick(api, cfg, said.append)                 # price hasn't moved: nothing to do
    assert api.stop_updates == []

    api.bid, api.ask = 1.1062, 1.1064              # +2R
    fx.tick(api, cfg, said.append)
    assert api.stop_updates == [pytest.approx(1.1042)]

    api.bid, api.ask = 1.1050, 1.1052              # pullback: stop must not retreat
    fx.tick(api, cfg, said.append)
    assert len(api.stop_updates) == 1

    api.stop_out(tid)
    fx.tick(api, cfg, said.append)
    assert fx.load_state() == {}
    row = list(csv.DictReader(fx.JOURNAL.open()))[0]
    assert row["r"] == "1.33" and row["instrument"] == "EUR_USD" and row["hours_held"] == "36.0"
    assert row["r_net"] == "1.30"                  # (1333.33 - 33.33 financing) / 1000 at risk


def test_missing_broker_stop_is_replaced(fx):
    api, cfg = FakeBroker(), Cfg()
    tid = fx.open_trade(api, cfg, "short", "EUR_USD")
    del api.trades[tid]["stopLossOrder"]
    fx.tick(api, cfg, lambda m: None)
    assert api.stop_updates == [pytest.approx(1.1030)]              # back at the initial stop


def test_live_requires_typed_confirmation(fx):
    api, cfg = FakeBroker(), Cfg()
    cfg.live = True
    with pytest.raises(fx.FxError):
        fx.open_trade(api, cfg, "long", "EUR_USD", confirm=lambda prompt: "y")
    assert api.trades == {}


def test_practice_is_the_default_host(fx):
    assert "fxpractice" in fx.Oanda("t", "a").base
    assert "fxtrade" in fx.Oanda("t", "a", live=True).base


def test_stats(fx):
    st = fx.stats([{"r": "-1.00"}, {"r": "3.00"}, {"r": "-1.00"}, {"r": "1.00"}])
    assert st["expectancy"] == 0.5 and st["win_rate"] == 0.5 and st["profit_factor"] == 2.0


def test_order_carries_a_worst_acceptable_price(fx):
    api = FakeBroker()
    fx.open_trade(api, Cfg(), "long", "EUR_USD")
    assert api.last_bound == pytest.approx(1.1005)                  # ask + 10% of the 30-pip stop


def test_one_trade_per_pair(fx):
    api, cfg = FakeBroker(), Cfg()
    fx.open_trade(api, cfg, "long", "EUR_USD")
    with pytest.raises(fx.FxError, match="already an open"):
        fx.plan_trade(api, cfg, "short", "EUR_USD")


def test_total_open_risk_is_capped(fx):
    api, cfg = FakeBroker(), Cfg()
    cfg.max_open_risk = 1.5
    fx.open_trade(api, cfg, "long", "EUR_USD")
    with pytest.raises(fx.FxError, match="already risk"):
        fx.plan_trade(api, cfg, "long", "GBP_USD")
    # Once the stop is past breakeven that trade no longer counts as risk.
    api.trades["7"]["stopLossOrder"]["price"] = "1.10500"
    fx.plan_trade(api, cfg, "long", "GBP_USD")


def test_wide_spread_blocks_entry(fx):
    api = FakeBroker()
    api.ask = 1.1010                                # 10 pips against a 30-pip stop
    with pytest.raises(fx.FxError, match="spread"):
        fx.plan_trade(api, Cfg(), "long", "EUR_USD")


def test_daily_loss_limit(fx):
    import datetime
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with fx.JOURNAL.open("w") as f:
        w = csv.DictWriter(f, fx.JOURNAL_FIELDS)
        w.writeheader()
        for _ in range(3):
            w.writerow({"closed_at": today, "r": "-1.00", "r_net": "-1.02"})
    with pytest.raises(fx.FxError, match="today"):
        fx.plan_trade(FakeBroker(), Cfg(), "long", "EUR_USD")


def test_friday_cutoff(fx):
    import datetime
    cfg = Cfg()
    cfg.friday_cutoff = 20
    friday_night = datetime.datetime(2026, 12, 18, 21, 0, tzinfo=datetime.timezone.utc)
    with pytest.raises(fx.FxError, match="weekend"):
        fx.check_guards(FakeBroker(), cfg, "EUR_USD", {"NAV": "1", "currency": "USD"}, {}, 0.0001, 0.003,
                        now=friday_night)


def test_margin_limit_shrinks_the_trade(fx):
    api = FakeBroker()
    api.summary = lambda: {"NAV": "100000", "currency": "USD", "marginAvailable": "10000"}
    api.instrument = lambda name: {"displayPrecision": 5, "pipLocation": -4, "tradeUnitsPrecision": 0,
                                   "minimumTradeSize": "1", "marginRate": "0.05"}
    p = fx.plan_trade(api, Cfg(), "long", "EUR_USD")
    assert p["reduced"] and int(p["units"]) == 90892                # 50% of 10,000 / (1.1002 x 5%)
    assert p["risk_percent"] < 0.3


def test_trade_lost_from_local_state_is_adopted(fx):
    api, cfg, said = FakeBroker(), Cfg(), []
    tid = fx.open_trade(api, cfg, "long", "EUR_USD")
    fx.STATE.unlink()                               # crash, or a different computer
    api.bid, api.ask = 1.1062, 1.1064
    fx.tick(api, cfg, said.append)
    s = fx.load_state()[tid]
    assert s["initial_stop"] == 1.0972 and s["side"] == "long" and s["risk_amount"] == pytest.approx(1000, abs=1)
    assert api.stop_updates == [pytest.approx(1.1042)]              # and it was trailed in the same pass


def test_risk_percent_is_capped_on_live(fx, tmp_path):
    cfg = tmp_path / "c.ini"
    cfg.write_text("[oanda]\ntoken=t\naccount_id=a\nlive=true\n[risk]\nrisk_percent=5\n")
    with pytest.raises(fx.FxError, match="risk_percent"):
        fx.Settings(cfg)
