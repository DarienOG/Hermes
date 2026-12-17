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

    def market_order(self, name, units, stop):
        fill = self.ask if float(units) > 0 else self.bid
        self.trades["7"] = {"id": "7", "stopLossOrder": {"price": stop}}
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
        self.closed[tid] = {"state": "CLOSED", "averageClosePrice": price, "realizedPL": "0",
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
