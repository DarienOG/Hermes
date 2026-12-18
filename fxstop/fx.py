#!/usr/bin/env python3
"""fx - you pick the entry, it manages the exit.

    fx buy EUR_USD      open a long, sized to risk 1% with a 3xATR stop at the broker
    fx sell GBP_JPY     same, short
    fx status           open trades, where the stop is, how many R you're up
    fx close EUR_USD    close early (the journal still records it)
    fx stats            the journal, in R
    fx run              the watcher: trails stops every minute (runs 24/7)
    fx install          macOS: start the watcher at login and keep it alive

Standard library only. Works on Python 3.8+.
"""
from __future__ import annotations

import argparse
import configparser
import csv
import json
import math
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
try:
    import fcntl
except ImportError:                          # Windows
    fcntl = None
from datetime import datetime, timezone
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)       # True inside the built .app
import levels

HOME = Path(os.environ.get("FX_HOME") or (
    Path.home() / "Library/Application Support/fxstop" if FROZEN else Path(__file__).resolve().parent))
HOME.mkdir(parents=True, exist_ok=True)
CONFIG, STATE, JOURNAL, HEARTBEAT = (HOME / n for n in ("config.ini", "state.json", "journal.csv", "heartbeat"))
LABEL = "com.fxstop.watcher"
JOURNAL_FIELDS = ["closed_at", "trade_id", "instrument", "side", "units", "entry", "initial_stop",
                  "exit", "r", "r_net", "pl", "financing", "currency", "hours_held", "style", "exit_plan"]
EXIT_PLANS = {None: "trail", "all": "target", "half": "half"}       # how a trade was meant to exit
TAG = "fxstop"                               # marks our trades at the broker


class FxError(Exception):
    pass


# ---------------------------------------------------------------- pure math

def atr(candles, period=14):
    """Wilder's ATR from a list of (high, low, close) tuples, oldest first."""
    trs = [max(h - l, abs(h - candles[i][2]), abs(l - candles[i][2]))
           for i, (h, l, _) in enumerate(candles[1:])]
    if len(trs) < period:
        raise FxError("not enough candles to compute ATR")
    value = sum(trs[:period]) / period
    for tr in trs[period:]:
        value = (value * (period - 1) + tr) / period
    return value


def position_size(nav, risk_percent, stop_distance, quote_to_home, precision=0):
    """Units such that losing `stop_distance` costs `risk_percent` of `nav`. Rounds down."""
    raw = (nav * risk_percent / 100.0) / (stop_distance * quote_to_home)
    scale = 10 ** precision
    return math.floor(raw * scale) / scale


def trail_stop(side, entry, initial_stop, current_stop, peak, atr_now,
               start_mult=3.0, min_mult=1.0, tighten_per_r=0.5):
    """Chandelier stop that tightens with profit and never moves against you.

    The stop hangs `k x ATR` behind the best price seen since entry. k starts at
    `start_mult` and shrinks by `tighten_per_r` for each R of peak profit, down
    to `min_mult` (defaults: 3.0 at 0R, 2.0 at 2R, 1.0 from 4R on).

    The gap is never narrower than the first stop's distance, scaled down by the
    same k / start_mult: a first stop you placed wider than start_mult x ATR (beyond
    a level, say) keeps its room instead of being pulled in on the first check.
    """
    d = 1 if side == "long" else -1
    risk = abs(entry - initial_stop)
    peak_r = max(0.0, (peak - entry) * d / risk)
    k = max(min_mult, start_mult - tighten_per_r * peak_r)
    candidate = peak - d * max(k * atr_now, risk * k / start_mult)
    return candidate if (candidate - current_stop) * d > 0 else current_stop


def r_multiple(side, entry, initial_stop, price):
    d = 1 if side == "long" else -1
    return (price - entry) * d / abs(entry - initial_stop)


# ---------------------------------------------------------------- settings

# Every setting a trading style may change: config key -> (attribute, converter).
STYLE_KEYS = {
    "risk_percent": ("risk_percent", float), "atr_period": ("atr_period", int),
    "atr_timeframe": ("timeframe", str), "atr_multiple": ("start_mult", float),
    "tightest_multiple": ("min_mult", float), "tighten_per_r": ("tighten_per_r", float),
    "interval_seconds": ("interval", int), "max_spread_percent_of_stop": ("max_spread_pct", float),
    "max_slippage_percent_of_stop": ("max_slippage_pct", float), "max_margin_percent": ("max_margin_pct", float),
    "friday_cutoff_utc": ("friday_cutoff", lambda v: int(v) if v else None),
    "level_buffer_atr": ("level_buffer", float), "target_buffer_atr": ("target_buffer", float)}
BASE_VALUES = {"risk_percent": "1.0", "atr_period": "14", "atr_timeframe": "H1", "atr_multiple": "3.0",
               "tightest_multiple": "1.0", "tighten_per_r": "0.5", "interval_seconds": "60",
               "max_spread_percent_of_stop": "10.0", "max_slippage_percent_of_stop": "10.0",
               "max_margin_percent": "50.0", "friday_cutoff_utc": "20", "level_buffer_atr": "0.5", "target_buffer_atr": "0.1"}
# What `--style day` changes unless [style.day] in config.ini says otherwise.
DAY_VALUES = {"risk_percent": "0.5", "atr_timeframe": "M15", "atr_multiple": "2.0", "tighten_per_r": "0.5",
              "tightest_multiple": "1.0", "interval_seconds": "15",
              "max_spread_percent_of_stop": "15.0", "max_slippage_percent_of_stop": "15.0"}


class Settings:
    """Everything in config.ini. A *style* is a named set of overrides (`swing` is
    the plain config; `day` is built in; add your own as [style.name])."""

    def __init__(self, path=CONFIG, style="swing"):
        cp = configparser.ConfigParser()
        cp.read(path)
        self.path, self.style = path, style
        o = cp["oanda"] if cp.has_section("oanda") else {}
        self.token = os.environ.get("OANDA_TOKEN") or o.get("token", "").strip()
        self.account = o.get("account_id", "").strip()
        # Live trading only if the config says exactly `live = true`.
        self.live = o.get("live", "false").strip().lower() == "true"
        g = dict(cp["guards"]) if cp.has_section("guards") else {}
        values = dict(BASE_VALUES)
        if cp.has_section("risk"):
            values.update(cp["risk"])
        values.update(g)
        if style != "swing":
            section = "style." + style
            if style == "day":
                values.update(DAY_VALUES)
            elif not cp.has_section(section):
                raise FxError("unknown style '%s' - add a [%s] section to config.ini" % (style, section))
            if cp.has_section(section):
                values.update(cp[section])
        for key, (attr, cast) in STYLE_KEYS.items():
            setattr(self, attr, cast(str(values[key]).strip()))
        # Account-wide limits are the same for every style.
        self.max_open_risk = float(g.get("max_open_risk_percent", 3.0))
        self.max_daily_loss_r = float(g.get("max_daily_loss_r", 3.0))
        if not 0 < self.risk_percent <= (2.0 if self.live else 10.0):
            raise FxError("risk_percent = %g is outside the allowed range (max 2 on a live account)"
                          % self.risk_percent)
        if not self.token or not self.account:
            raise FxError("No credentials. Copy config.example.ini to %s and fill in "
                          "your OANDA token and account id." % path)

    def for_style(self, name):
        return self if name == self.style else Settings(self.path, name)


_WARNED = set()


def style_settings(cfg, name):
    """The settings a trade should be managed with; swing if its style has vanished from the config."""
    try:
        return cfg.for_style(name)
    except FxError as e:
        if name not in _WARNED:
            _WARNED.add(name)
            log("%s - managing those trades with the swing settings" % e)
        return cfg


def save_credentials(token, account, path=CONFIG):
    cp = configparser.ConfigParser()
    cp.read(path)
    if not cp.has_section("oanda"):
        cp["oanda"] = {"live": "false"}
    cp["oanda"]["token"], cp["oanda"]["account_id"] = token.strip(), account.strip()
    with open(path, "w") as f:
        cp.write(f)
    os.chmod(path, 0o600)


# ---------------------------------------------------------------- broker

class Oanda:
    """Thin OANDA v20 REST client. The host is the safety switch: a practice
    token cannot trade on the live host and vice versa."""

    def __init__(self, token, account, live=False):
        self.base = "https://api-fx%s.oanda.com/v3" % ("trade" if live else "practice")
        self.token, self.acct = token, "/accounts/" + account

    def request(self, method, path, params=None, body=None):
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(
            url, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            try:
                msg = json.load(e).get("errorMessage", e.reason)
            except ValueError:
                msg = e.reason
            raise FxError("OANDA %s: %s" % (e.code, msg))
        except OSError as e:
            raise FxError("network: %s" % e)

    def summary(self):
        return self.request("GET", self.acct + "/summary")["account"]

    def instrument(self, name):
        found = self.request("GET", self.acct + "/instruments", {"instruments": name})["instruments"]
        if not found:
            raise FxError("unknown instrument " + name)
        return found[0]

    def candles(self, name, granularity, count=200):
        """[(time, high, low, close, complete)] oldest first, mid prices."""
        raw = self.request("GET", "/instruments/%s/candles" % name,
                           {"granularity": granularity, "count": count, "price": "M"})["candles"]
        return [(c["time"], float(c["mid"]["h"]), float(c["mid"]["l"]), float(c["mid"]["c"]), c["complete"])
                for c in raw]

    def price(self, name, home_currency):
        """(bid, ask, tradeable, quote->home conversion rate)."""
        r = self.request("GET", self.acct + "/pricing",
                         {"instruments": name, "includeHomeConversions": "true"})
        p = r["prices"][0]
        bid = float(p["bids"][0]["price"] if p.get("bids") else p["closeoutBid"])
        ask = float(p["asks"][0]["price"] if p.get("asks") else p["closeoutAsk"])
        quote = name.split("_")[1]
        conv = 1.0 if quote == home_currency else None
        for h in r.get("homeConversions", []):
            if h["currency"] == quote:
                conv = float(h["accountLoss"])
        if conv is None:
            raise FxError("no %s->%s conversion rate from OANDA" % (quote, home_currency))
        return bid, ask, p.get("tradeable", True), conv

    def stream_prices(self, instruments):
        """Yield (instrument, bid, ask) as OANDA publishes each price change, and
        None for its keep-alive message every 5 seconds. Prices are strings."""
        url = (self.base.replace("//api-", "//stream-") + self.acct + "/pricing/stream?"
               + urllib.parse.urlencode({"instruments": ",".join(instruments)}))
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + self.token})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                for line in resp:
                    msg = json.loads(line)
                    if msg.get("type") == "PRICE" and msg.get("bids") and msg.get("asks"):
                        yield msg["instrument"], msg["bids"][0]["price"], msg["asks"][0]["price"]
                    else:
                        yield None
        except (OSError, ValueError) as e:
            raise FxError("price stream: %s" % e)

    def market_order(self, name, units, stop_price, price_bound, comment, take_profit=None):
        """Fill-or-kill at no worse than `price_bound`, stop attached, trade tagged as ours."""
        order = {
            "type": "MARKET", "instrument": name, "units": units, "timeInForce": "FOK",
            "positionFill": "DEFAULT", "priceBound": price_bound,
            "stopLossOnFill": {"price": stop_price, "timeInForce": "GTC"},
            "tradeClientExtensions": {"tag": TAG, "comment": comment}}
        if take_profit:                 # a target held at the broker: closes the whole trade there
            order["takeProfitOnFill"] = {"price": take_profit, "timeInForce": "GTC"}
        return self.request("POST", self.acct + "/orders", body={"order": order})

    def tag_trade(self, trade_id, stop_price, style="swing"):
        return self.request("PUT", self.acct + "/trades/%s/clientExtensions" % trade_id,
                            body={"clientExtensions": {"tag": TAG, "comment": "stop=%s;style=%s" % (stop_price, style)}})

    def set_stop(self, trade_id, stop_price):
        return self.request("PUT", self.acct + "/trades/%s/orders" % trade_id,
                            body={"stopLoss": {"price": stop_price, "timeInForce": "GTC"}})

    def open_trades(self):
        return {t["id"]: t for t in self.request("GET", self.acct + "/openTrades")["trades"]}

    def trade(self, trade_id):
        return self.request("GET", self.acct + "/trades/" + trade_id)["trade"]

    def close_trade(self, trade_id, units=None):
        """Close a trade, or just `units` of it."""
        return self.request("PUT", self.acct + "/trades/%s/close" % trade_id,
                            body={"units": units} if units else None)


# ---------------------------------------------------------------- state & journal

def load_state():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(state):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(STATE)


def update_state(change):
    """Load, change and save the state under a lock, so the watcher, the app
    and the command line can't overwrite each other's trades."""
    with open(str(HOME / "state.lock"), "w") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        state = load_state()
        change(state)
        save_state(state)


def journal_close(s, trade_id, closed):
    """Append a closed trade to the journal. Returns its R.

    `r` is measured by price. `r_net` is what the account actually made or lost,
    overnight financing included, divided by the money that was at risk."""
    exit_price = float(closed["averageClosePrice"])
    r = r_multiple(s["side"], s["entry"], s["initial_stop"], exit_price)
    financing = float(closed.get("financing") or 0)
    net = ""
    if s.get("risk_amount") and closed.get("realizedPL") not in (None, ""):
        net = "%.2f" % ((float(closed["realizedPL"]) + financing) / s["risk_amount"])
    hours = (parse_time(closed["closeTime"]) - parse_time(s["opened"])).total_seconds() / 3600
    old = journal_rows()
    if old and list(old[0]) != JOURNAL_FIELDS:       # written by an earlier version: add the new columns
        with JOURNAL.open("w", newline="") as f:
            w = csv.DictWriter(f, JOURNAL_FIELDS, restval="", extrasaction="ignore")
            w.writeheader()
            w.writerows(old)
    new = not JOURNAL.exists()
    with JOURNAL.open("a", newline="") as f:
        w = csv.DictWriter(f, JOURNAL_FIELDS)
        if new:
            w.writeheader()
        w.writerow({"closed_at": closed["closeTime"][:19] + "Z", "trade_id": trade_id,
                    "instrument": s["instrument"], "side": s["side"], "units": s["units"],
                    "entry": s["entry"], "initial_stop": s["initial_stop"], "exit": exit_price,
                    "r": "%.2f" % r, "r_net": net, "pl": closed.get("realizedPL", ""),
                    "financing": "%.2f" % financing, "currency": s["currency"],
                    "hours_held": "%.1f" % hours, "style": s.get("style", "swing"),
                    "exit_plan": EXIT_PLANS.get(s.get("target_mode"), "trail")})
    return r


def row_r(row):
    """A journal row's R: net of costs when known, else by price."""
    return float(row.get("r_net") or row["r"])


def parse_time(t):
    return datetime.strptime(t[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- display

TTY = sys.stdout.isatty()


def paint(text, code):
    return "\033[%sm%s\033[0m" % (code, text) if TTY else text


def dim(t): return paint(t, "2")
def bold(t): return paint(t, "1")
def signed(r): return paint("%+.2fR" % r, "32" if r > 0 else "31" if r < 0 else "0")


def banner(cfg):
    return paint(" LIVE ", "1;41") if cfg.live else dim("practice")


def log(msg):
    print(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def normalise(pair):
    p = pair.upper().replace("/", "").replace("_", "").replace("-", "")
    if len(p) != 6:
        raise FxError("pair should look like EUR_USD")
    return p[:3] + "_" + p[3:]


# ---------------------------------------------------------------- commands

def check_guards(api, cfg, name, acct, open_now, spread, distance, now=None):
    """Refuse a new trade that breaks one of the account-level rules."""
    now = now or datetime.now(timezone.utc)
    if any(t.get("instrument") == name for t in open_now.values()):
        raise FxError("there is already an open %s trade (one per pair)" % name)
    if cfg.friday_cutoff is not None and now.weekday() == 4 and now.hour >= cfg.friday_cutoff:
        raise FxError("no new trades this close to the weekend (gap risk)")
    if spread > cfg.max_spread_pct / 100 * distance:
        raise FxError("the %s spread is unusually wide right now (%.0f%% of the stop distance) - try later"
                      % (name, 100 * spread / distance))
    today = now.strftime("%Y-%m-%d")
    lost = -sum(row_r(x) for x in journal_rows() if x["closed_at"][:10] == today)
    if cfg.max_daily_loss_r and lost >= cfg.max_daily_loss_r:
        raise FxError("down %.1fR today - no new trades until tomorrow (UTC)" % lost)
    nav, cur, at_risk = float(acct["NAV"]), acct["currency"], 0.0
    for t in open_now.values():
        order = t.get("stopLossOrder")
        if order:
            units = float(t["currentUnits"])
            per_unit = (float(t["price"]) - float(order["price"])) * (1 if units > 0 else -1)
            if per_unit > 0:
                at_risk += per_unit * abs(units) * api.price(t["instrument"], cur)[3]
    if 100 * at_risk / nav + cfg.risk_percent > cfg.max_open_risk + 0.1 * cfg.risk_percent:
        raise FxError("open trades already risk %.1f%% of the account (limit %g%%)"
                      % (100 * at_risk / nav, cfg.max_open_risk))


BAR_MINUTES = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H2": 120, "H4": 240, "H8": 480, "D": 1440}


def find_levels(api, cfg, pair):
    """Support and resistance for a pair, from the last 500 candles of the style's timeframe."""
    name = normalise(pair)
    meta = api.instrument(name)
    raw = api.candles(name, cfg.timeframe, 500)
    done = [(h, l, c) for _, h, l, c, complete in raw if complete]
    vol = atr(done, cfg.atr_period)
    return {"name": name, "prec": meta["displayPrecision"], "pip": 10 ** meta["pipLocation"], "atr": vol,
            "mid": raw[-1][3], "timeframe": cfg.timeframe, "bar_minutes": BAR_MINUTES.get(cfg.timeframe, 60),
            "levels": levels.detect(done, vol)}


def stop_choices(api, cfg, side, pair):
    """The ways to place the first stop for a new trade: just beyond each nearby
    detected level, or the standard ATR distance. Sends nothing."""
    info = find_levels(api, cfg, pair)
    d = 1 if side == "long" else -1
    prec, vol = info["prec"], info["atr"]
    bid, ask, _, _ = api.price(info["name"], api.summary()["currency"])
    entry = ask if side == "long" else bid
    # The stop goes a buffer beyond the level, so a brief poke through it does not
    # end the trade. The spread is added because a stop triggers on the far side of it.
    buffer = cfg.level_buffer * vol + (ask - bid)
    beyond = [lv for lv in info["levels"] if (bid - lv["price"] if d > 0 else lv["price"] - ask) > 0]
    choices = []
    for lv in sorted(beyond, key=lambda lv: abs(entry - lv["price"]))[:3]:
        stop = round(lv["price"] - d * buffer, prec)
        choices.append({"level": lv["price"], "touches": lv["touches"], "stop": stop,
                        "age_minutes": lv["age"] * info["bar_minutes"],
                        "distance": (entry - stop) * d, "tight": (entry - stop) * d < vol})
    # Targets sit a little before the level on the profit side, so they fill before price turns.
    early = cfg.target_buffer * vol + (ask - bid)
    ahead = [lv for lv in info["levels"] if (lv["price"] - ask if d > 0 else bid - lv["price"]) > 0]
    targets = []
    for lv in sorted(ahead, key=lambda lv: abs(entry - lv["price"])):
        price = round(lv["price"] - d * early, prec)
        if (price - entry) * d > 0 and len(targets) < 3:
            targets.append({"level": lv["price"], "touches": lv["touches"], "price": price,
                            "age_minutes": lv["age"] * info["bar_minutes"], "distance": (price - entry) * d})
    atr_stop = round(entry - d * cfg.start_mult * vol, prec)
    return {"targets": targets, "target_kind": "resistance" if d > 0 else "support",
            "name": info["name"], "side": side, "entry": entry, "prec": prec, "pip": info["pip"], "atr": vol,
            "timeframe": cfg.timeframe, "start_mult": cfg.start_mult, "kind": "support" if d > 0 else "resistance",
            "levels": choices, "atr_stop": atr_stop, "atr_distance": (entry - atr_stop) * d}


def ago(minutes):
    return "%dd ago" % (minutes // 1440) if minutes >= 2880 else "%dh ago" % (minutes // 60) if minutes >= 60 \
        else "under an hour ago"


def ask_stop(ch, ask=input):
    """Command line: ask where the first stop should go. Returns a price, or None for the ATR stop."""
    prec, pip = ch["prec"], ch["pip"]
    where = "below" if ch["side"] == "long" else "above"
    print("\n  Where should the first stop go?")
    for i, lv in enumerate(ch["levels"], 1):
        print("    %d  %s %s %.*f   %s   stop %.*f   %.1f pips%s" % (
            i, where, ch["kind"], prec, lv["level"],
            dim("%d touches, last %s" % (lv["touches"], ago(lv["age_minutes"]))), prec, lv["stop"],
            lv["distance"] / pip, paint("   tighter than 1 ATR", "33") if lv["tight"] else ""))
    if not ch["levels"]:
        print(dim("       no clear %s found %s the price" % (ch["kind"], where)))
    print("    a  %gx ATR (%s)   stop %.*f   %.1f pips   %s" % (
        ch["start_mult"], ch["timeframe"], prec, ch["atr_stop"], ch["atr_distance"] / pip, dim("the standard stop")))
    answer = ask("       or type a price  > ").strip().lower()
    if answer in ("", "a"):
        return None
    if answer.isdigit() and 1 <= int(answer) <= len(ch["levels"]):
        return ch["levels"][int(answer) - 1]["stop"]
    return answer


def ask_target(ch, stop, ask=input):
    """Command line: ask for a take-profit. Returns (price or None, close only half there?)."""
    prec, pip = ch["prec"], ch["pip"]
    d = 1 if ch["side"] == "long" else -1
    try:
        risk = ch["atr_distance"] if stop is None else (ch["entry"] - float(stop)) * d
    except ValueError:
        risk = 0
    where = "before"
    print("\n  Take profit?")
    print("    n  no target   %s" % dim("the trailing stop decides the exit (best for breakouts)"))
    for i, lv in enumerate(ch["targets"], 1):
        print("    %d  %s %s %.*f   %s   target %.*f   %.1f pips%s" % (
            i, where, ch["target_kind"], prec, lv["level"],
            dim("%d touches, last %s" % (lv["touches"], ago(lv["age_minutes"]))), prec, lv["price"],
            lv["distance"] / pip, "   reward %.1fx the risk" % (lv["distance"] / risk) if risk > 0 else ""))
    answer = ask("       or type a price; add h to close only half there (1h)  > ").strip().lower()
    half = answer.endswith("h")
    answer = answer.rstrip("h").strip()
    if answer in ("", "n"):
        return None, False
    if answer.isdigit() and 1 <= int(answer) <= len(ch["targets"]):
        return ch["targets"][int(answer) - 1]["price"], half
    return answer, half


def plan_trade(api, cfg, side, pair, stop=None, target=None, target_mode="all"):
    """Work out size and stop for a new trade. Sends nothing.

    `stop` is an optional price for the first stop (just beyond support or
    resistance, say). Without it the stop is start_mult x ATR from the entry.
    `target` is an optional take-profit price; `target_mode` is "all" (the whole
    trade closes there) or "half" (half closes, the rest keeps trailing)."""
    name = normalise(pair)
    d = 1 if side == "long" else -1
    meta = api.instrument(name)
    prec = meta["displayPrecision"]
    acct = api.summary()
    nav, cur = float(acct["NAV"]), acct["currency"]
    candles = [(h, l, c) for _, h, l, c, done in api.candles(name, cfg.timeframe) if done]
    vol = atr(candles, cfg.atr_period)
    bid, ask, tradeable, conv = api.price(name, cur)

    entry = ask if side == "long" else bid          # exits happen on the other side,
    custom = stop not in (None, "")
    if custom:
        try:
            stop = round(float(stop), prec)
        except (TypeError, ValueError):
            raise FxError("the stop should be a price, like %.*f" % (prec, entry - d * vol * cfg.start_mult))
        distance = (entry - stop) * d
        if distance <= 0:
            raise FxError("a %s stop has to be %s the entry price (%.*f)"
                          % (side, "below" if d > 0 else "above", prec, entry))
    else:                                           # so the spread is inside the risk
        distance = cfg.start_mult * vol
        stop = round(entry - d * distance, prec)
    check_guards(api, cfg, name, acct, api.open_trades(), ask - bid, distance)
    ratio = None
    if target in (None, ""):
        target = None
    else:
        try:
            target = round(float(target), prec)
        except (TypeError, ValueError):
            raise FxError("the target should be a price, like %.*f" % (prec, entry + d * 2 * distance))
        if (target - entry) * d <= 0:
            raise FxError("a %s target has to be %s the entry price (%.*f)"
                          % (side, "above" if d > 0 else "below", prec, entry))
        ratio = (target - entry) * d / abs(entry - stop)

    unit_prec = meta.get("tradeUnitsPrecision", 0)
    units = position_size(nav, cfg.risk_percent, abs(entry - stop), conv, unit_prec)
    # Never let one trade take more than a set share of the free margin.
    reduced = False
    if meta.get("marginRate") and acct.get("marginAvailable"):
        ceiling = (cfg.max_margin_pct / 100 * float(acct["marginAvailable"])
                   / (entry * conv * float(meta["marginRate"])))
        if units > ceiling:
            units, reduced = math.floor(ceiling * 10 ** unit_prec) / 10 ** unit_prec, True
    if units < float(meta.get("minimumTradeSize", 1)):
        raise FxError("account too small for the minimum %s trade at this risk" % name)
    # Worst fill we accept: past this the order is cancelled instead of filled.
    bound = round(entry + d * cfg.max_slippage_pct / 100 * distance, prec)
    risk = units * abs(entry - stop) * conv
    return {"name": name, "side": side, "units": ("%f" % units).rstrip("0").rstrip("."),
            "entry": entry, "stop": stop, "bound": bound, "prec": prec, "distance": distance,
            "tradeable": tradeable, "reduced": reduced, "conv": conv, "style": cfg.style,
            "target": target, "target_mode": target_mode if target is not None else None, "reward_ratio": ratio,
            "custom": custom, "tight": distance < vol, "atr": vol, "pip": 10 ** meta["pipLocation"],
            "risk": risk, "risk_percent": 100 * risk / nav, "currency": cur, "nav": nav}


def send_trade(api, plan):
    """Send the market order with its stop attached. Returns (trade id, fill price)."""
    if not plan["tradeable"]:
        raise FxError("%s is not tradeable right now (market closed?)" % plan["name"])
    prec = plan["prec"]
    stop_text = "%.*f" % (prec, plan["stop"])
    comment = "stop=%s;style=%s" % (stop_text, plan["style"])
    if plan["target"] is not None:
        comment += ";tp=%.*f;tpm=%s" % (prec, plan["target"], plan["target_mode"])
    resp = api.market_order(plan["name"], ("-" if plan["side"] == "short" else "") + plan["units"],
                            stop_text, "%.*f" % (prec, plan["bound"]), comment,
                            "%.*f" % (prec, plan["target"]) if plan["target_mode"] == "all" else None)
    opened = (resp.get("orderFillTransaction") or {}).get("tradeOpened")
    if not opened:
        cancel = resp.get("orderCancelTransaction") or resp.get("orderRejectTransaction") or {}
        reason = cancel.get("reason") or cancel.get("rejectReason") or "unknown reason"
        if reason == "BOUNDS_VIOLATION":
            reason = "price moved too far before the order could fill - nothing was traded"
        raise FxError("order not opened: %s" % reason)
    fill = float(opened["price"])
    units = float(opened["units"])
    record = {"instrument": plan["name"], "side": plan["side"], "units": units,
              "entry": fill, "initial_stop": plan["stop"], "peak": fill, "currency": plan["currency"],
              "style": plan["style"], "target": plan["target"], "target_mode": plan["target_mode"],
              "target_done": False, "risk_amount": abs(units) * abs(fill - plan["stop"]) * plan["conv"],
              "opened": resp["orderFillTransaction"]["time"]}
    update_state(lambda state: state.__setitem__(opened["tradeID"], record))
    return opened["tradeID"], fill


def adopt_orphans(api, state, open_now, say):
    """Take over trades that carry our tag at the broker but are missing from the
    local state: a crash right after a fill, or a move to another computer."""
    cur = None
    for tid, t in open_now.items():
        ext = t.get("clientExtensions") or {}
        note = dict(p.split("=", 1) for p in ext.get("comment", "").split(";") if "=" in p)
        if tid in state or ext.get("tag") != TAG or "stop" not in note:
            continue
        cur = cur or api.summary()["currency"]
        units, entry, stop = float(t["initialUnits"]), float(t["price"]), float(note["stop"])
        record = {"instrument": t["instrument"], "side": "long" if units > 0 else "short", "units": units,
                  "entry": entry, "initial_stop": stop, "peak": entry, "currency": cur,
                  "style": note.get("style", "swing"),
                  "target": float(note["tp"]) if "tp" in note else None, "target_mode": note.get("tpm"),
                  "target_done": abs(float(t["currentUnits"])) < abs(units),
                  "risk_amount": abs(units) * abs(entry - stop) * api.price(t["instrument"], cur)[3],
                  "opened": t["openTime"]}
        state[tid] = record
        update_state(lambda fresh: fresh.setdefault(tid, record))
        say("%s %s found at the broker - now managing it" % (record["instrument"], record["side"]))


def open_trade(api, cfg, side, pair, dry=False, confirm=input, stop=None, ask=None, target=None, half=False):
    """`stop` is a price, "atr" for the standard stop, or "level" for the nearest
    detected level. `target` is a price, "level" or "none". Where one is not
    given, `ask` (if given) asks."""
    wanted = stop == "level" or target == "level" or (ask and (stop is None or target is None))
    ch = stop_choices(api, cfg, side, pair) if wanted else None
    if stop == "level":
        if not ch["levels"]:
            raise FxError("no clear %s found %s the price" % (ch["kind"], "below" if side == "long" else "above"))
        stop = ch["levels"][0]["stop"]
    elif stop == "atr":
        stop = None
    elif stop is None and ask:
        stop = ask_stop(ch, ask)
    if target == "level":
        if not ch["targets"]:
            raise FxError("no clear %s found to aim for" % ch["target_kind"])
        target = ch["targets"][0]["price"]
    elif target == "none":
        target = None
    elif target is None and ask:
        target, half = ask_target(ch, stop, ask)
    p = plan_trade(api, cfg, side, pair, stop, target, "half" if half else "all")
    prec = p["prec"]
    print()
    print("  %s  %s %s   %s%s" % (bold(p["name"]), side, p["units"], banner(cfg),
                                  "" if cfg.style == "swing" else dim("   " + cfg.style + " style")))
    print("  entry  ~%.*f" % (prec, p["entry"]))
    if p["custom"]:
        print("  stop    %.*f   %s" % (prec, p["stop"], dim("chosen level, %.1f pips away (ATR %s is %.1f pips)" % (
            p["distance"] / p["pip"], cfg.timeframe, p["atr"] / p["pip"]))))
    else:
        print("  stop    %.*f   %s" % (prec, p["stop"], dim("%.1fx ATR(%d, %s) = %.*f away" % (
            cfg.start_mult, cfg.atr_period, cfg.timeframe, prec, p["distance"]))))
    if p["tight"]:
        print("  " + paint("this stop is tighter than one ATR - ordinary noise can hit it", "33"))
    if p["target"] is not None:
        print("  target  %.*f   %s" % (prec, p["target"], dim("%s, reward %.1fx the risk" % (
            "the whole trade closes there" if p["target_mode"] == "all" else "half closes there, the rest trails",
            p["reward_ratio"]))))
        if p["reward_ratio"] < 1:
            print("  " + paint("the target is closer than the stop: you risk more than you can make", "33"))
    print("  risk    %.2f %s   %s" % (p["risk"], p["currency"], dim("%.2f%% of %.2f" % (p["risk_percent"], p["nav"]))))
    if p["reduced"]:
        print("  " + paint("size reduced to stay within the margin limit", "33"))
    if dry:
        print(dim("\n  dry run - nothing sent\n"))
        return None
    if cfg.live and confirm("\n  REAL MONEY, account %s. Type LIVE to send: " % cfg.account).strip() != "LIVE":
        raise FxError("cancelled")
    tid, fill = send_trade(api, p)
    print("\n  %s filled at %.*f - stop is live at the broker.\n" % (paint("OK", "32"), prec, fill))
    beat = heartbeat_age()
    # Until this trade, the watcher may have been pacing itself for slower styles.
    if beat is None or beat > 3 * max(cfg.interval, cfg.for_style("swing").interval):
        print(dim("  note: the watcher isn't running, so the stop won't trail. Start it with `fx run`.\n"))
    return tid


def tick(api, cfg, say=log):
    """One pass: journal anything that closed, trail everything still open."""
    state = load_state()
    live = api.open_trades()
    adopt_orphans(api, state, live, say)
    if state:
        cur, peaks = None, {}
        for tid, s in state.items():
            try:
                if tid not in live:
                    closed = api.trade(tid)
                    if closed["state"] != "OPEN":
                        finish(tid, closed, say)
                    continue
                cur = cur or api.summary()["currency"]
                trail_one(api, cfg, tid, s, live[tid], cur, say)
                peaks[tid] = s["peak"]
            except Exception as e:               # one bad trade must not stop the others
                say("%s: %s" % (s["instrument"], e if isinstance(e, FxError) else repr(e)))

        def remember(fresh):
            for tid, peak in peaks.items():
                if tid in fresh:
                    fresh[tid]["peak"] = peak
                    if state[tid].get("target_done"):
                        fresh[tid]["target_done"] = True
        update_state(remember)
    HEARTBEAT.write_text("%s %s" % (time.time(), os.getpid()))


def finish(tid, closed, say):
    """Move a closed trade from the state to the journal - once, whoever sees it first."""
    def move(fresh):
        s = fresh.pop(tid, None)
        if s:
            r = journal_close(s, tid, closed)
            say("%s %s closed at %s  %+.2fR" % (s["instrument"], s["side"], closed["averageClosePrice"], r))
    update_state(move)


def trail_one(api, cfg, tid, s, broker_trade, cur, say):
    cfg = style_settings(cfg, s.get("style", "swing"))
    name, side = s["instrument"], s["side"]
    d = 1 if side == "long" else -1
    meta = api.instrument(name)
    prec, pip = meta["displayPrecision"], 10 ** meta["pipLocation"]
    bid, ask, tradeable, _ = api.price(name, cur)
    if not tradeable:
        return
    candles = api.candles(name, cfg.timeframe)
    vol = atr([(h, l, c) for _, h, l, c, done in candles if done], cfg.atr_period)

    # Best price since entry: remembered peak, candles since entry (covers any
    # time the watcher was down), and the price right now.
    now = bid if side == "long" else ask
    since = [(h if side == "long" else l) for t, h, l, _, _ in candles if t >= s["opened"]]
    s["peak"] = max([s["peak"], now] + since) if side == "long" else min([s["peak"], now] + since)

    # Half-off target: once price is there, close half and let the rest trail.
    if s.get("target") is not None and s.get("target_mode") == "half" and not s.get("target_done") \
            and (now - s["target"]) * d >= 0:
        scale = 10 ** meta.get("tradeUnitsPrecision", 0)
        half = math.floor(abs(float(broker_trade["currentUnits"])) / 2 * scale) / scale
        if half >= float(meta.get("minimumTradeSize", 1)):
            api.close_trade(tid, ("%f" % half).rstrip("0").rstrip("."))
            say("%s %s reached its target %.*f - closed half, trailing the rest" % (name, side, prec, s["target"]))
        s["target_done"] = True

    order = broker_trade.get("stopLossOrder")
    current = float(order["price"]) if order else None
    target = trail_stop(side, s["entry"], s["initial_stop"], current if order else s["initial_stop"],
                        s["peak"], vol, cfg.start_mult, cfg.min_mult, cfg.tighten_per_r)
    target = round(target, prec)
    if (now - target) * d <= 0:
        return                                   # would be through the market; wait
    if order and (target - current) * d < pip:
        return                                   # ignore moves smaller than a pip
    api.set_stop(tid, "%.*f" % (prec, target))
    locked = r_multiple(side, s["entry"], s["initial_stop"], target)
    say("%s %s stop %s -> %.*f  (locks %+.2fR)" % (
        name, side, "%.*f" % (prec, current) if order else "MISSING", prec, target, locked))


def heartbeat():
    """(seconds since the last watcher pass, pid of that watcher) or (None, None)."""
    try:
        parts = HEARTBEAT.read_text().split()
        return time.time() - float(parts[0]), int(parts[1]) if len(parts) > 1 else None
    except (OSError, ValueError, IndexError):
        return None, None


def heartbeat_age():
    return heartbeat()[0]


def watch_interval(cfg):
    """Seconds between passes: the quickest of the styles that have a trade open."""
    names = {s.get("style", "swing") for s in load_state().values()}
    return min([cfg.interval] + [style_settings(cfg, n).interval for n in names])


def cmd_run(api, cfg):
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    log("watcher started (%s, every %ds)" % ("LIVE" if cfg.live else "practice", cfg.interval))
    while True:
        started = time.time()
        try:
            tick(api, cfg)
        except FxError as e:
            log("error: %s" % e)
        except Exception as e:                   # never die; the broker stop still protects
            log("unexpected: %r" % e)
        while time.time() - started < watch_interval(cfg):
            time.sleep(1)


def snapshot(api, cfg):
    """Everything the status view shows, as plain data."""
    acct = api.summary()
    state, live = load_state(), api.open_trades()
    rows = []
    for tid, s in state.items():
        if tid not in live:
            continue
        bid, ask, _, _ = api.price(s["instrument"], acct["currency"])
        now = bid if s["side"] == "long" else ask
        order = live[tid].get("stopLossOrder")
        stop = float(order["price"]) if order else None
        rows.append({"id": tid, "instrument": s["instrument"], "side": s["side"], "units": abs(s["units"]),
                     "entry": s["entry"], "now": now, "stop": stop, "initial_stop": s["initial_stop"],
                     "risk_amount": s.get("risk_amount", 0.0), "style": s.get("style", "swing"),
                     "target": s.get("target"), "target_mode": s.get("target_mode"),
                     "target_done": bool(s.get("target_done")),
                     "prec": api.instrument(s["instrument"])["displayPrecision"],
                     "r": r_multiple(s["side"], s["entry"], s["initial_stop"], now),
                     "worst": r_multiple(s["side"], s["entry"], s["initial_stop"], stop) if stop else None})
    age = heartbeat_age()
    return {"nav": float(acct["NAV"]), "currency": acct["currency"], "rows": rows, "age": age,
            "watching": age is not None and age < 3 * cfg.interval}


def cmd_status(api, cfg):
    snap = snapshot(api, cfg)
    watcher = (paint("watching", "32") + dim(" (%ds ago)" % snap["age"]) if snap["watching"]
               else paint("watcher not running", "33"))
    print("\n  %s   NAV %s %s   %s\n" % (banner(cfg), "{:,.2f}".format(snap["nav"]), snap["currency"], watcher))
    if not snap["rows"]:
        print(dim("  no open trades\n"))
        return
    for t in snap["rows"]:
        prec = t["prec"]
        print("  %s  %-5s %10s   entry %.*f   now %.*f   %s" % (
            bold(t["instrument"]), t["side"], "{:,.0f}".format(t["units"]), prec, t["entry"], prec, t["now"],
            signed(t["r"])))
        if t["stop"] is None:
            print("           " + paint("NO STOP AT BROKER - the watcher will replace it", "31"))
        else:
            print("           stop %.*f   %s" % (prec, t["stop"], dim("worst case %+.2fR" % t["worst"])))
        if t["target"] is not None:
            print("           target %.*f   %s" % (prec, t["target"], dim(
                "whole trade" if t["target_mode"] == "all" else "half taken" if t["target_done"] else "half, rest trails")))
    print()


def cmd_levels(api, cfg, pair):
    info = find_levels(api, cfg, pair)
    prec = info["prec"]
    print("\n  %s   %s candles   now %.*f\n" % (bold(info["name"]), info["timeframe"], prec, info["mid"]))
    if not info["levels"]:
        print(dim("  no clear levels found\n"))
    for lv in reversed(info["levels"]):
        above = lv["price"] > info["mid"]
        print("  %s  %.*f   %s" % (paint("resistance", "31") if above else paint("support   ", "32"), prec, lv["price"],
                                 dim("%d touches, last %s, %.1f pips away" % (
                                     lv["touches"], ago(lv["age"] * info["bar_minutes"]),
                                     abs(lv["price"] - info["mid"]) / info["pip"]))))
    print()


def cmd_close(api, cfg, pair):
    name = normalise(pair)
    ids = [tid for tid, s in load_state().items() if s["instrument"] == name]
    if not ids:
        raise FxError("no managed %s trade" % name)
    for tid in ids:
        api.close_trade(tid)
    tick(api, cfg, say=lambda m: print("  " + m))


def stats(rows):
    rs = [row_r(x) for x in rows]
    wins, losses = [r for r in rs if r > 0], [r for r in rs if r <= 0]
    return {"trades": len(rs), "win_rate": len(wins) / len(rs), "expectancy": sum(rs) / len(rs),
            "total": sum(rs), "avg_win": sum(wins) / len(wins) if wins else 0.0,
            "avg_loss": sum(losses) / len(losses) if losses else 0.0,
            "profit_factor": sum(wins) / -sum(losses) if sum(losses) < 0 else float("inf"),
            "best": max(rs), "worst": min(rs)}


def journal_rows():
    if not JOURNAL.exists():
        return []
    with JOURNAL.open() as f:
        return list(csv.DictReader(f))


def cmd_stats():
    rows = journal_rows()
    if not rows:
        print(dim("\n  no closed trades yet\n"))
        return
    print()
    for x in rows[-10:]:
        print("  %s  %s %-5s  %s  %s" % (x["closed_at"][:10], x["instrument"], x["side"],
                                         signed(row_r(x)), dim("%sh" % x["hours_held"])))
    st = stats(rows)
    print("\n  %s trades   %.0f%% winners   avg win %s   avg loss %s" % (
        bold(str(st["trades"])), 100 * st["win_rate"], signed(st["avg_win"]), signed(st["avg_loss"])))
    print("  expectancy %s per trade   total %s   profit factor %.2f" % (
        signed(st["expectancy"]), signed(st["total"]), st["profit_factor"]))
    plans = sorted({x.get("exit_plan") or "trail" for x in rows})
    if len(plans) > 1:
        for plan in plans:
            sub = stats([x for x in rows if (x.get("exit_plan") or "trail") == plan])
            print("  %-7s %3d trades   %.0f%% winners   %s per trade" % (
                plan, sub["trades"], 100 * sub["win_rate"], signed(sub["expectancy"])))
    if st["trades"] < 30:
        print(dim("  (%d trades is too few to judge an edge - aim for 30+)" % st["trades"]))
    print()


def cmd_install(remove=False):
    if sys.platform != "darwin":
        raise FxError("install is for macOS (launchd). Elsewhere, just keep `fx run` running.")
    import plistlib
    plist = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
    if plist.exists():
        subprocess.call(["launchctl", "unload", str(plist)])
    if remove:
        if plist.exists():
            plist.unlink()
        print("  watcher removed")
        return
    plist.parent.mkdir(parents=True, exist_ok=True)
    logfile = str(HOME / "watcher.log")
    with plist.open("wb") as f:
        plistlib.dump({
            "Label": LABEL,
            # caffeinate keeps the Mac awake for as long as the watcher lives
            "ProgramArguments": ["/usr/bin/caffeinate", "-s", sys.executable]
                                + ([] if FROZEN else [str(Path(__file__).resolve())]) + ["run"],
            "EnvironmentVariables": {"FX_HOME": str(HOME)},
            "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 30,
            "StandardOutPath": logfile, "StandardErrorPath": logfile}, f)
    subprocess.check_call(["launchctl", "load", "-w", str(plist)])
    print("  watcher installed - starts at login, restarts if it dies.\n  log: " + logfile)


def watcher_installed():
    return (Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")).exists()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fx", description="You pick the entry. It manages the exit.")
    sub = ap.add_subparsers(dest="cmd", metavar="command")
    for side in ("buy", "sell"):
        p = sub.add_parser(side, help="open a %s with a volatility stop" % ("long" if side == "buy" else "short"))
        p.add_argument("pair")
        p.add_argument("--dry", action="store_true", help="show the plan, send nothing")
        p.add_argument("--style", default="swing", help="swing (default), day, or your own [style.name]")
        p.add_argument("--stop", help="first stop: a price, 'level' (nearest detected support or resistance) "
                                      "or 'atr' (the standard stop). Without it you are asked.")
        p.add_argument("--target", help="take-profit: a price, 'level' (just before the nearest level ahead) "
                                        "or 'none'. Without it you are asked.")
        p.add_argument("--half", action="store_true", help="close only half at the target; the rest keeps trailing")
    lv = sub.add_parser("levels", help="detected support and resistance for a pair")
    lv.add_argument("pair")
    lv.add_argument("--style", default="swing")
    sub.add_parser("status", help="open trades and their stops")
    sub.add_parser("close", help="close a managed trade now").add_argument("pair")
    sub.add_parser("stats", help="journal summary in R")
    sub.add_parser("run", help="the watcher: trail stops every minute")
    sub.add_parser("install", help="macOS: run the watcher 24/7")
    sub.add_parser("uninstall", help="macOS: stop the 24/7 watcher")
    args = ap.parse_args(argv)
    try:
        if args.cmd in (None, "stats"):
            return ap.print_help() if args.cmd is None else cmd_stats()
        if args.cmd in ("install", "uninstall"):
            return cmd_install(remove=args.cmd == "uninstall")
        cfg = Settings(style=getattr(args, "style", "swing"))
        api = Oanda(cfg.token, cfg.account, cfg.live)
        if args.cmd in ("buy", "sell"):
            open_trade(api, cfg, "long" if args.cmd == "buy" else "short", args.pair, args.dry, stop=args.stop,
                       ask=input if sys.stdin.isatty() else None, target=args.target, half=args.half)
        elif args.cmd == "levels":
            cmd_levels(api, cfg, args.pair)
        elif args.cmd == "status":
            cmd_status(api, cfg)
        elif args.cmd == "close":
            cmd_close(api, cfg, args.pair)
        elif args.cmd == "run":
            cmd_run(api, cfg)
    except FxError as e:
        sys.exit("  " + paint("x", "31") + " " + str(e))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
