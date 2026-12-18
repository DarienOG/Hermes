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
    style = "swing"
    level_buffer, target_buffer = 0.5, 0.1

    def for_style(self, name):
        return self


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

    def market_order(self, name, units, stop, bound, comment, take_profit=None):
        fill = self.ask if float(units) > 0 else self.bid
        self.last_bound, self.last_tp = float(bound), take_profit
        self.trades["7"] = {"id": "7", "instrument": name, "price": str(fill), "currentUnits": units,
                            "initialUnits": units, "openTime": "2026-06-01T00:00:00.000000000Z",
                            "stopLossOrder": {"price": stop},
                            "clientExtensions": {"tag": "fxstop", "comment": comment}}
        return {"orderFillTransaction": {"time": "2026-06-01T00:00:00.000000000Z",
                                         "tradeOpened": {"tradeID": "7", "units": units, "price": str(fill)}}}

    def set_stop(self, tid, price):
        self.trades[tid]["stopLossOrder"] = {"price": price}
        self.stop_updates.append(float(price))

    def close_trade(self, tid, units=None):
        self.partial = (tid, units)
        t = self.trades[tid]
        t["currentUnits"] = str(float(t["currentUnits"]) - float(units) * (1 if float(t["currentUnits"]) > 0 else -1))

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


def test_own_stop_is_sized_to_the_risk(fx):
    api, cfg = FakeBroker(), Cfg()
    cfg.max_spread_pct = 20.0
    p = fx.plan_trade(api, cfg, "long", "EUR_USD", stop="1.0990")
    assert p["custom"] and p["stop"] == 1.099 and not p["tight"]
    assert int(p["units"]) == 833_333                               # 1,000 / 0.0012
    assert p["risk_percent"] == pytest.approx(1.0, abs=0.01)
    p = fx.plan_trade(api, cfg, "short", "EUR_USD", stop=1.1020)
    assert p["stop"] == 1.102 and p["entry"] == 1.1000


def test_own_stop_must_be_on_the_right_side(fx):
    api, cfg = FakeBroker(), Cfg()
    with pytest.raises(fx.FxError, match="below the entry"):
        fx.plan_trade(api, cfg, "long", "EUR_USD", stop="1.1010")
    with pytest.raises(fx.FxError, match="above the entry"):
        fx.plan_trade(api, cfg, "short", "EUR_USD", stop="1.0990")
    with pytest.raises(fx.FxError, match="price"):
        fx.plan_trade(api, cfg, "long", "EUR_USD", stop="support")


def test_stop_tighter_than_one_atr_is_flagged(fx):
    api, cfg = FakeBroker(), Cfg()
    cfg.max_spread_pct = 40.0
    assert fx.plan_trade(api, cfg, "long", "EUR_USD", stop="1.0995")["tight"]


def day_and_swing(fx, tmp_path):
    ini = tmp_path / "c.ini"
    ini.write_text("[oanda]\ntoken=t\naccount_id=a\n[guards]\nfriday_cutoff_utc =\n")
    return fx.Settings(ini), fx.Settings(ini, "day")


def test_day_style_settings(fx, tmp_path):
    swing, day = day_and_swing(fx, tmp_path)
    assert (swing.timeframe, swing.start_mult, swing.risk_percent, swing.interval) == ("H1", 3.0, 1.0, 60)
    assert (day.timeframe, day.start_mult, day.risk_percent, day.interval) == ("M15", 2.0, 0.5, 15)
    assert day.max_open_risk == swing.max_open_risk == 3.0          # account-wide limits are shared
    with pytest.raises(fx.FxError, match="unknown style"):
        fx.Settings(tmp_path / "c.ini", "scalp")


def test_a_trade_keeps_its_own_style(fx, tmp_path):
    swing, day = day_and_swing(fx, tmp_path)
    api, said = FakeBroker(), []
    tid = fx.open_trade(api, day, "long", "EUR_USD")
    s = fx.load_state()[tid]
    assert s["style"] == "day" and s["initial_stop"] == 1.0982      # 2 x ATR, not 3
    assert fx.watch_interval(swing) == 15                           # the day trade sets the pace
    api.bid, api.ask = 1.1042, 1.1044                               # +2R: day trail is 1 ATR behind
    fx.tick(api, swing, said.append)                                # watcher runs on the swing config
    assert api.stop_updates == [pytest.approx(1.1032)]              # swing rules would have said 1.1022


def test_adopted_trade_gets_its_style_back(fx, tmp_path):
    swing, day = day_and_swing(fx, tmp_path)
    api = FakeBroker()
    tid = fx.open_trade(api, day, "long", "EUR_USD")
    fx.STATE.unlink()
    fx.tick(api, swing, lambda m: None)
    assert fx.load_state()[tid]["style"] == "day"


def test_missing_style_falls_back_to_swing(fx, tmp_path):
    swing, day = day_and_swing(fx, tmp_path)
    api = FakeBroker()
    tid = fx.open_trade(api, day, "long", "EUR_USD")
    fx.update_state(lambda st: st[tid].__setitem__("style", "ghost"))
    api.bid, api.ask = 1.1062, 1.1064
    fx.tick(api, swing, lambda m: None)
    assert api.stop_updates == [pytest.approx(1.1047)]              # +3R: swing trail is 1.5 ATR behind the peak
    assert fx.watch_interval(swing) == 60


def zigzag(bars=200, low=1.0950, high=1.1050, period=40):
    """Price swinging between two levels: candles of (time, high, low, close, complete)."""
    out = []
    for i in range(bars):
        phase = (i % period) / period
        mid = low + (high - low) * (2 * phase if phase < 0.5 else 2 - 2 * phase)
        out.append(("2026-01-01T00:00:00.000000000Z", mid + 0.0003, mid - 0.0003, mid, True))
    return out


def test_detector_finds_the_turning_points(fx):
    import levels
    candles = [(h, l, c) for _, h, l, c, _ in zigzag()]
    found = levels.detect(candles, atr=0.0010)
    assert [round(lv["price"], 4) for lv in found] == [1.0947, 1.1053]
    assert found[0]["touches"] == 4 and found[1]["touches"] == 5
    support, resistance = levels.nearest(found, 1.1000)
    assert round(support["price"], 4) == 1.0947 and round(resistance["price"], 4) == 1.1053
    assert levels.detect([(1.1005, 1.0995, 1.1000)] * 100, atr=0.0010) == []      # flat market: no levels


def test_stop_choices_put_the_stop_beyond_the_level(fx):
    api, cfg = FakeBroker(), Cfg()
    api.candles = lambda name, granularity, count=200: zigzag()
    ch = fx.stop_choices(api, cfg, "long", "EUR_USD")                # bid 1.1000, ask 1.1002
    assert ch["kind"] == "support" and len(ch["levels"]) == 1
    lv = ch["levels"][0]
    assert round(lv["level"], 4) == 1.0947 and lv["touches"] == 4
    half_atr_plus_spread = 0.5 * ch["atr"] + 0.0002
    assert lv["stop"] == pytest.approx(lv["level"] - half_atr_plus_spread, abs=1e-5)
    ch = fx.stop_choices(api, cfg, "short", "EUR_USD")
    assert ch["kind"] == "resistance" and ch["levels"][0]["stop"] > 1.1053
    assert ch["atr_stop"] == pytest.approx(1.1000 + 3 * ch["atr"], abs=1e-5)


def test_stop_level_option_and_asking(fx):
    api, cfg = FakeBroker(), Cfg()
    api.candles = lambda name, granularity, count=200: zigzag()
    level_stop = fx.stop_choices(api, cfg, "long", "EUR_USD")["levels"][0]["stop"]
    tid = fx.open_trade(api, cfg, "long", "EUR_USD", stop="level")
    assert fx.load_state()[tid]["initial_stop"] == level_stop
    # Asked on the command line: "1" picks the first level, "a" the ATR stop, anything else is a price.
    ch = fx.stop_choices(api, cfg, "short", "GBP_USD")
    assert fx.ask_stop(ch, ask=lambda prompt: "1") > 1.1053
    assert fx.ask_stop(ch, ask=lambda prompt: "a") is None
    assert fx.ask_stop(ch, ask=lambda prompt: "1.1100") == "1.1100"


def test_no_level_on_that_side(fx):
    api, cfg = FakeBroker(), Cfg()                                   # flat candles: nothing to find
    assert fx.stop_choices(api, cfg, "long", "EUR_USD")["levels"] == []
    with pytest.raises(fx.FxError, match="no clear support"):
        fx.open_trade(api, cfg, "long", "EUR_USD", stop="level")


def test_targets_sit_just_before_the_level_ahead(fx):
    api, cfg = FakeBroker(), Cfg()
    api.candles = lambda name, granularity, count=200: zigzag()
    ch = fx.stop_choices(api, cfg, "long", "EUR_USD")
    assert ch["target_kind"] == "resistance" and len(ch["targets"]) == 1
    t = ch["targets"][0]
    assert round(t["level"], 4) == 1.1053
    assert t["price"] == pytest.approx(t["level"] - (0.1 * ch["atr"] + 0.0002), abs=1e-5)
    ch = fx.stop_choices(api, cfg, "short", "EUR_USD")
    assert ch["target_kind"] == "support" and ch["targets"][0]["price"] > ch["targets"][0]["level"]


def test_asking_for_a_target(fx):
    api, cfg = FakeBroker(), Cfg()
    api.candles = lambda name, granularity, count=200: zigzag()
    ch = fx.stop_choices(api, cfg, "long", "EUR_USD")
    first = ch["targets"][0]["price"]
    assert fx.ask_target(ch, None, ask=lambda p: "n") == (None, False)
    assert fx.ask_target(ch, None, ask=lambda p: "") == (None, False)
    assert fx.ask_target(ch, None, ask=lambda p: "1") == (first, False)
    assert fx.ask_target(ch, None, ask=lambda p: "1h") == (first, True)
    assert fx.ask_target(ch, None, ask=lambda p: "1.1100") == ("1.1100", False)


def test_target_checks_and_reward_ratio(fx):
    api, cfg = FakeBroker(), Cfg()
    p = fx.plan_trade(api, cfg, "long", "EUR_USD", target="1.1062")     # entry 1.1002, stop 1.0972
    assert p["target"] == 1.1062 and p["target_mode"] == "all"
    assert p["reward_ratio"] == pytest.approx(2.0)
    assert fx.plan_trade(api, cfg, "long", "EUR_USD")["target_mode"] is None
    with pytest.raises(fx.FxError, match="above the entry"):
        fx.plan_trade(api, cfg, "long", "EUR_USD", target="1.0990")
    with pytest.raises(fx.FxError, match="should be a price"):
        fx.plan_trade(api, cfg, "long", "EUR_USD", target="soon")


def test_full_target_goes_to_the_broker(fx):
    api, cfg = FakeBroker(), Cfg()
    tid = fx.open_trade(api, cfg, "long", "EUR_USD", target="1.1062")
    assert api.last_tp == "1.10620"
    s = fx.load_state()[tid]
    assert s["target"] == 1.1062 and s["target_mode"] == "all"
    assert "tp=1.10620;tpm=all" in api.trades[tid]["clientExtensions"]["comment"]


def test_half_target_closes_half_then_trails(fx):
    api, cfg = FakeBroker(), Cfg()
    tid = fx.open_trade(api, cfg, "long", "EUR_USD", target="1.1032", half=True)
    assert api.last_tp is None                                      # held by the watcher, not OANDA
    units = float(api.trades[tid]["currentUnits"])
    fx.tick(api, cfg, say=lambda m: None)
    assert not hasattr(api, "partial")                              # not there yet
    api.bid, api.ask = 1.1033, 1.1035
    fx.tick(api, cfg, say=lambda m: None)
    assert api.partial == (tid, "%d" % (units // 2))
    assert fx.load_state()[tid]["target_done"] is True
    api.bid, api.ask = 1.1040, 1.1042
    fx.tick(api, cfg, say=lambda m: None)
    assert api.partial == (tid, "%d" % (units // 2))                # only once
    # Lost from state: adoption sees the smaller size and knows half is gone.
    fx.save_state({})
    fx.tick(api, cfg, say=lambda m: None)
    s = fx.load_state()[tid]
    assert s["target"] == 1.1032 and s["target_mode"] == "half" and s["target_done"] is True


def test_journal_records_style_and_exit_plan(fx):
    import csv as _csv
    fx.JOURNAL.write_text("closed_at,trade_id,instrument,side,units,entry,initial_stop,exit,r,r_net,pl,"
                          "financing,currency,hours_held\n"
                          "2026-05-01T00:00:00Z,3,EUR_USD,long,1000,1.1,1.09,1.12,2.00,,20,0.00,USD,5.0\n")
    api, cfg = FakeBroker(), Cfg()
    tid = fx.open_trade(api, cfg, "long", "EUR_USD", target="1.1062")
    api.stop_out(tid)
    fx.tick(api, cfg, say=lambda m: None)
    rows = list(_csv.DictReader(fx.JOURNAL.open()))
    assert rows[0]["trade_id"] == "3" and rows[0]["exit_plan"] == ""      # old row kept, new columns blank
    assert rows[1]["style"] == "swing" and rows[1]["exit_plan"] == "target"


def test_a_wide_first_stop_keeps_its_room(fx):
    # Stop placed 60 pips away beyond a level, ATR only 10 pips, start_mult 3.
    entry, stop0, a = 1.1000, 1.0940, 0.0010
    assert fx.trail_stop("long", entry, stop0, stop0, entry, a) == stop0        # not pulled in to 30 pips
    assert 1.1005 - fx.trail_stop("long", entry, stop0, stop0, 1.1005, a) > 0.0059   # follows about 60 pips back
    # At +2R (peak 1.1120) k is 2.0, so the gap is 60 x 2/3 = 40 pips.
    assert fx.trail_stop("long", entry, stop0, stop0, 1.1120, a) == pytest.approx(1.1080)
    assert fx.trail_stop("short", entry, 1.1060, 1.1060, entry, a) == 1.1060
