#!/usr/bin/env python3
"""Hermes FX - a window for fx.py. You pick the entry. It manages the exit.

Run it:    python3 fx_app.py
Build it:  ./build_app.sh   (makes a double-clickable Mac app)

Prices are streamed from OANDA as they change. While the window is open it
trails the stops itself. If the background watcher is installed ("Run 24/7"),
that does the trailing and the window just shows what is going on.
"""
import os
import queue
import sys
import threading
import time
import tkinter as tk
from datetime import datetime, timezone
from tkinter import font as tkfont
from tkinter import ttk

import fx
import hours

PAIRS = ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD", "USD_CHF", "NZD_USD",
         "EUR_JPY", "GBP_JPY", "EUR_GBP", "AUD_JPY", "EUR_AUD", "XAU_USD"]
STYLES = ["swing", "day"]
REFRESH_MS = 5000

# Palette
BG, CARD, RAISED, LINE = "#0b0e14", "#131823", "#1b2231", "#232b3b"
TEXT, MUTE, FAINT = "#e9edf5", "#8a93a6", "#59627a"
GREEN, GREEN_HI, RED, RED_HI = "#1fa97a", "#27c08d", "#e5484d", "#f2585d"
BLUE, AMBER = "#4c8dff", "#f5b93a"
UP, DOWN = "#2fd39a", "#ff6369"                 # text colours for gains and losses

SANS = MONO = "TkDefaultFont"


def pick_fonts(root):
    global SANS, MONO
    have = set(tkfont.families(root))
    SANS = next((f for f in ("SF Pro Display", "Inter", "Helvetica Neue", "Segoe UI", "DejaVu Sans") if f in have), SANS)
    MONO = next((f for f in ("SF Mono", "JetBrains Mono", "Menlo", "Consolas", "DejaVu Sans Mono") if f in have), MONO)


def label(parent, text="", size=12, color=TEXT, weight="normal", mono=False, **kw):
    return tk.Label(parent, text=text, bg=kw.pop("bg", parent["bg"]), fg=color,
                    font=(MONO if mono else SANS, size, weight), **kw)


class Button(tk.Canvas):
    """A flat rounded button, optionally with a second line (used for the price)."""

    def __init__(self, parent, text, command, width=120, height=36, fill=RAISED, hover=LINE,
                 fg=TEXT, size=11, radius=9, sub=None):
        super().__init__(parent, width=width, height=height, bg=parent["bg"], highlightthickness=0, cursor="hand2")
        self.command, self.fill, self.hover, self.fg, self.enabled = command, fill, hover, fg, True
        w, h, r = width, height, radius
        points = [r, 0, w - r, 0, w, 0, w, r, w, h - r, w, h, w - r, h, r, h, 0, h, 0, h - r, 0, r, 0, 0]
        self.shape = self.create_polygon(points, smooth=True, fill=fill, outline="")
        two = sub is not None
        self.title = self.create_text(w / 2, h * (0.30 if two else 0.5), text=text, fill=fg,
                                      font=(SANS, size, "bold"))
        self.sub = self.create_text(w / 2, h * 0.66, text=sub or "", fill=fg, font=(MONO, 14, "bold")) if two else None
        self.bind("<Enter>", lambda e: self.enabled and self.itemconfig(self.shape, fill=self.hover))
        self.off = fill if fill == parent["bg"] else RAISED     # text-only buttons stay flat when disabled
        self.bind("<Leave>", lambda e: self.itemconfig(self.shape, fill=self.fill if self.enabled else self.off))
        self.bind("<Button-1>", lambda e: self.enabled and self.command())

    def set_text(self, text):
        self.itemconfig(self.title, text=text)

    def set_sub(self, text):
        self.itemconfig(self.sub, text=text)

    def set_enabled(self, on):
        self.enabled = on
        self.itemconfig(self.shape, fill=self.fill if on else self.off)
        for item in (self.title, self.sub):
            if item:
                self.itemconfig(item, fill=self.fg if on else FAINT)
        self.config(cursor="hand2" if on else "arrow")


def card(parent, **pack):
    frame = tk.Frame(parent, bg=CARD, highlightthickness=1, highlightbackground=LINE)
    if pack:
        frame.pack(**pack)
    return frame


def guide(cfg):
    """The Guide tab's text as (style, text) pairs, using the current settings."""
    risk = cfg.risk_percent if cfg else 1.0
    start = cfg.start_mult if cfg else 3.0
    tight = cfg.min_mult if cfg else 1.0
    per_r = cfg.tighten_per_r if cfg else 0.5
    frame = cfg.timeframe if cfg else "H1"
    period = cfg.atr_period if cfg else 14
    open_cap = cfg.max_open_risk if cfg else 3.0
    day_cap = cfg.max_daily_loss_r if cfg else 3.0
    full_at = (start - tight) / per_r if per_r else 0
    try:
        day = cfg.for_style("day") if cfg else None
    except Exception:
        day = None
    day_frame, day_mult = (day.timeframe, day.start_mult) if day else ("M15", 2.0)
    day_risk, day_interval = (day.risk_percent, day.interval) if day else (0.5, 15)
    buffer = cfg.level_buffer if cfg else 0.5
    now = datetime.now(timezone.utc)
    cutoff = cfg.friday_cutoff if cfg else 20
    friday = ("Friday from %s: the app takes no new trades, because of the weekend gap."
              % hours.utc_hour_in_et(cutoff, now) if cutoff is not None else "")
    return [
        ("section", "THE BASICS"),
        ("term", "Pair"),
        ("body", "Two currencies priced against each other. EUR / USD at 1.0730 means one euro costs 1.0730 dollars. "
                 "The first currency is what you buy or sell; the second is what the price, and your profit, is counted in."),
        ("term", "Long and short"),
        ("body", "Long (Buy) makes money when the price rises. Short (Sell) makes money when it falls."),
        ("term", "Pip"),
        ("body", "The standard unit of price movement: the fourth decimal place for most pairs, the second for yen pairs."),
        ("example", "EUR / USD  1.0730 -> 1.0731 is 1 pip        USD / JPY  161.50 -> 161.51 is 1 pip"),
        ("term", "Bid, ask and spread"),
        ("body", "There are always two prices. You sell at the bid (the lower one) and buy at the ask (the higher one). "
                 "The gap is the spread: the broker's fee, paid the moment you enter. That is why a new trade starts slightly negative."),
        ("example", "Sell 1.07303   Buy 1.07317   ->   spread 1.4 pips"),
        ("term", "Units"),
        ("body", "The size of the trade, in the first currency. 10,000 units of EUR / USD is 10,000 euros' worth, "
                 "and each pip is then worth about 1 dollar. You never choose this: the app works it out from your risk."),

        ("section", "RISK"),
        ("term", "Stop (stop loss)"),
        ("body", "A standing order at OANDA to close the trade if price reaches a set level. It lives at the broker, "
                 "so it still works if this computer is off."),
        ("term", "R"),
        ("body", "The amount you risked on a trade: the distance from entry to the first stop. Every result is measured "
                 "in it, so trades of any size compare directly. Losing the full stop is -1R. Making three times your risk is +3R."),
        ("example", "Risk 10 dollars.   Stopped out: -1R (-10).   Exit at +2.5R: +25."),
        ("term", "Risk per trade"),
        ("body", "Every trade is sized so that hitting the first stop costs %g%% of the account value. "
                 "A wider stop means fewer units, not a bigger loss." % risk),
        ("term", "ATR (average true range)"),
        ("body", "How far price typically moves in one candle, averaged over the last %d. It measures current volatility. "
                 "The app uses %s candles. A calm market has a small ATR, a wild one a large ATR, "
                 "so stops are placed relative to what is normal right now." % (period, frame)),
        ("example", "ATR 10 pips  ->  first stop %g x ATR = %g pips from entry" % (start, start * 10)),

        ("section", "THE TRAILING STOP"),
        ("term", "How the stop moves"),
        ("body", "The stop hangs a set number of ATRs behind the best price reached since entry, and only ever moves in "
                 "your favour. It starts %g ATRs back so normal noise doesn't knock you out. For each R of profit the gap "
                 "shrinks by %g ATR, down to %g ATR once the trade has reached +%gR." % (start, per_r, tight, full_at)),
        ("term", "Take-profit (optional)"),
        ("body", "After the stop, the app asks whether to set a target. With none, a winner runs until the trailing "
                 "stop catches it: many small losses and scratches, and a few large wins that pay for them."),
        ("example", "None    the trailing stop decides the exit (best for breakouts)"),
        ("example", "Full    the whole trade closes at the target, held at OANDA like the stop"),
        ("example", "Half    half closes at the target, the rest keeps trailing"),
        ("body", "The app offers the nearest level ahead (resistance for a buy, support for a sell), set slightly "
                 "before it so the order fills before price turns. Full suits buying support and selling resistance: "
                 "aim for the other side of the range. Half is held by the app, so it needs the app or the 24/7 "
                 "watcher running."),
        ("term", "Reward : risk"),
        ("body", "How far the target is compared with the stop. 2 : 1 means a win pays twice what a loss costs. "
                 "Below 1 : 1 you need to win most trades just to break even, so the app warns you. "
                 "The journal records each trade's exit plan, so you can see which one works for you."),
        ("example", "Win 40% at 2 : 1   ->   0.4 x 2  -  0.6 x 1   =   +0.2R per trade"),
        ("term", "Gap and slippage"),
        ("body", "A stop is not a guaranteed price. If the market jumps past it, over a weekend or on news, the trade "
                 "closes at the next available price, which can be worse. Slippage is that difference. "
                 "A loss can therefore be larger than 1R."),

        ("section", "THIS SCREEN"),
        ("term", "Account value"),
        ("body", "Your balance plus the running profit or loss of open trades."),
        ("term", "Open risk"),
        ("body", "What you would lose if every open trade hit its stop right now, as a share of the account. "
                 "New trades are refused once this would pass %g%%. A trade whose stop is beyond its entry no longer counts." % open_cap),
        ("term", "Today"),
        ("body", "The total of today's closed trades in R. After a loss of %gR the app takes no new trades until "
                 "midnight UTC." % day_cap),
        ("term", "Expectancy"),
        ("body", "Your average result per closed trade, in R. This is the number that says whether you have an edge. "
                 "Above zero means the wins outweigh the losses. It means little before about 30 trades."),
        ("example", "10 trades:  7 x -1R  and  3 x +4R   ->   +5R total   ->   +0.5R per trade"),
        ("term", "Result"),
        ("body", "Where an open trade stands at the current price, in R."),
        ("term", "If stopped now"),
        ("body", "The result you are left with if the stop is hit at its current level. It starts at -1R and climbs "
                 "as the stop trails. Once it is positive, the trade can no longer lose, gaps aside."),

        ("section", "STYLES AND YOUR OWN STOP"),
        ("term", "Style"),
        ("body", "A named set of settings. Swing is the standard set: 1-hour candles, a first stop %g ATR away, checked "
                 "every %ds. Day uses %s candles, a first stop %g ATR away, risks %g%% per trade and checks every %ds, "
                 "so it suits trades that last minutes to hours. Each trade keeps the style it was opened with. "
                 "Change either set in config.ini." % (start, cfg.interval if cfg else 60, day_frame, day_mult, day_risk, day_interval)),
        ("term", "Support and resistance"),
        ("body", "Support is a price where falling markets have turned back up; resistance is where rising markets "
                 "have turned back down. The app finds them from the last 500 candles of the style's timeframe: "
                 "it marks every swing high and swing low, groups the ones within about a third of an ATR of each "
                 "other, and keeps the groups price has turned at twice or more. The same level counts either way, "
                 "because old resistance often becomes support once price is above it."),
        ("body", "The nearest level above and below the price is shown beside the pair, with its number of touches. "
                 "More touches and more recent touches make a level more meaningful. These are found by rule from "
                 "past prices: they are places to watch, not predictions."),
        ("term", "Choosing the first stop"),
        ("body", "Each time you press Buy or Sell, the app asks where the first stop should go:"),
        ("example", "Beyond a level   just past the nearest support (for a buy) or resistance (for a sell)"),
        ("example", "Standard         the style's ATR distance from the entry"),
        ("example", "Your own level   any price you type"),
        ("body", "A stop beyond a level sits %g ATR plus the spread past it, so a brief poke through the level "
                 "does not end the trade. Whichever you pick, the size is worked out so that hitting the stop "
                 "costs your risk percentage. If price breaks the level, the idea was wrong and the trade is out." % buffer),
        ("body", "A stop tighter than one ATR is flagged, because normal movement can reach it. "
                 "A tight stop also means a big position for the same risk, so more leverage."),
        ("term", "The trail still applies"),
        ("body", "After entry the stop trails behind the best price exactly as before, measured in your own R. "
                 "There is no automatic exit at the end of the day or before the weekend."),

        ("section", "TRADING HOURS  (EASTERN TIME)"),
        ("body", "Forex trades from Sunday 5pm to Friday 5pm, following the business day around the world. Each pair is busiest "
                 "when the markets of its two currencies are open together. The Hours tab draws today's hours for "
                 "every pair, and the line under Buy and Sell says where the chosen pair stands right now."),
    ] + [("example", "%-9s %s" % (name, span)) for name, span in hours.session_hours(now)] + [
        ("term", "When to trade what"),
        ("body", "Breakouts: the London open (about 3am) and the New York open (about 8am), when volume arrives. "
                 "Support and resistance: quieter hours, when price tends to bounce inside a range."),
        ("term", "Times to be careful"),
        ("body", "8:30am: major US data such as jobs (first Friday of the month) and inflation.  2pm: Federal Reserve "
                 "decisions, about eight times a year.  Around 5pm: rollover, when spreads widen.  " + friday),
    ] + [item for pair, (_, _, note) in hours.PAIRS.items() for item in (
        ("term", pair.replace("_", " / ")),
        ("body", "Busiest %s.  %s" % (", ".join(hours.windows(pair, now)), note)))] + [

        ("section", "COSTS AND LIMITS"),
        ("term", "Margin"),
        ("body", "The deposit OANDA holds while a trade is open, a small percentage of its size. If a trade would use "
                 "too much of your free margin, the app makes it smaller and tells you."),
        ("term", "Financing"),
        ("body", "Interest charged or paid for holding a trade past 5 pm New York. Small per day, but it adds up on "
                 "long holds. The journal's results include it."),
        ("term", "Practice and live"),
        ("body", "Practice uses OANDA's demo money. Live trading has to be switched on in the settings file, "
                 "and every live order then asks you to type LIVE."),
    ]


class App:
    def __init__(self, root):
        self.root, self.results = root, queue.Queue()
        self.cfg = self.api = None
        self.busy = self.started = False
        self.last_tick = 0.0
        self.rows = []                    # open trades from the last refresh
        self.journal = []
        self.live_cells = {}              # trade id -> (now label, result label)
        self.shown = None                 # what the trades table currently shows
        self.prices = {}                  # instrument -> (bid, ask) strings, live
        self.streaming = ()
        self.stream_id = 0
        self.last_beat = 0.0
        self.tab = "open"
        self.sheet_frame = None
        self.stop_label = "Stop"
        root.title("Hermes FX")
        root.geometry("1040x800")
        root.minsize(1020, 760)
        root.configure(bg=BG)
        pick_fonts(root)
        self.style()
        self.build()
        self.root.after(100, self.pump)
        self.hours_loop()
        self.connect()

    # ------------------------------------------------------------ layout

    def style(self):
        st = ttk.Style()
        st.theme_use("clam")              # the one theme that honours colours on every platform
        st.configure("TCombobox", fieldbackground=RAISED, background=RAISED, foreground=TEXT, arrowcolor=MUTE,
                     bordercolor=LINE, lightcolor=RAISED, darkcolor=RAISED, padding=7,
                     selectbackground=RAISED, selectforeground=TEXT)
        st.map("TCombobox", fieldbackground=[("readonly", RAISED)], bordercolor=[("focus", BLUE)])
        for key, value in (("background", RAISED), ("foreground", TEXT), ("selectBackground", BLUE),
                           ("selectForeground", "white"), ("font", (SANS, 12))):
            self.root.option_add("*TCombobox*Listbox." + key, value)

    def build(self):
        page = tk.Frame(self.root, bg=BG, padx=26, pady=20)
        page.pack(fill="both", expand=True)
        self.page = page

        # top bar
        bar = tk.Frame(page, bg=BG)
        bar.pack(fill="x")
        label(bar, "H E R M E S", 11, TEXT, "bold").pack(side="left")
        label(bar, "  F X", 11, BLUE, "bold").pack(side="left")
        self.mode = tk.Label(bar, text="", font=(SANS, 9, "bold"), padx=9, pady=3, bg=BG, fg=BG)
        self.mode.pack(side="left", padx=16)
        Button(bar, "Settings", self.settings, 86, 30, fill=BG, hover=RAISED, fg=MUTE, size=10).pack(side="right")
        self.forever = Button(bar, "Run 24/7", self.toggle_forever, 96, 30, fill=BG, hover=RAISED, fg=MUTE, size=10)
        self.forever.pack(side="right", padx=4)
        self.watch = label(bar, "", 10, MUTE)
        self.watch.pack(side="right", padx=(0, 10))
        self.dot = label(bar, "\u25cf", 9, FAINT)
        self.dot.pack(side="right", padx=(0, 5))

        # tiles
        tiles = tk.Frame(page, bg=BG)
        tiles.pack(fill="x", pady=(18, 12))
        self.tile_value, self.tile_note = {}, {}
        for i, (key, caption) in enumerate((("nav", "ACCOUNT VALUE"), ("risk", "OPEN RISK"),
                                            ("today", "TODAY"), ("edge", "EXPECTANCY"))):
            tiles.columnconfigure(i, weight=3 if key == "nav" else 2, uniform="tiles")
            box = card(tiles)
            box.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 10, 0))
            inner = tk.Frame(box, bg=CARD, padx=16, pady=13)
            inner.pack(fill="both")
            label(inner, caption, 8, FAINT, "bold").pack(anchor="w")
            self.tile_value[key] = label(inner, "\u2014", 21, TEXT, "bold", mono=True)
            self.tile_value[key].pack(anchor="w", pady=(5, 1))
            self.tile_note[key] = label(inner, " ", 9, MUTE)
            self.tile_note[key].pack(anchor="w")

        # order ticket
        ticket = card(page, fill="x")
        inner = tk.Frame(ticket, bg=CARD, padx=18, pady=14)
        inner.pack(fill="x")
        top = tk.Frame(inner, bg=CARD)
        top.pack(fill="x")

        def column(title):
            box = tk.Frame(top, bg=CARD)
            box.pack(side="left", padx=(0, 22))
            label(box, title, 8, FAINT, "bold").pack(anchor="w")
            return box

        self.pair = ttk.Combobox(column("PAIR"), values=PAIRS, width=8, font=(SANS, 14, "bold"))
        self.pair.set(PAIRS[0])
        self.pair.pack(anchor="w", pady=(6, 0))
        for event in ("<<ComboboxSelected>>", "<Return>", "<FocusOut>"):
            self.pair.bind(event, lambda e: (self.follow(), self.update_hours(), self.load_levels()))

        self.style_pick = ttk.Combobox(column("STYLE"), values=STYLES, width=6, state="readonly",
                                       font=(SANS, 14, "bold"))
        self.style_pick.set("swing")
        self.style_pick.pack(anchor="w", pady=(6, 0))
        self.style_pick.bind("<<ComboboxSelected>>", lambda e: (self.restyle(), self.load_levels()))

        box = column("RESISTANCE  /  SUPPORT")
        self.resistance = label(box, "\u2014", 11, DOWN, mono=True)
        self.resistance.pack(anchor="w", pady=(5, 0))
        self.support = label(box, "\u2014", 11, UP, mono=True)
        self.support.pack(anchor="w")

        self.spread = label(column("SPREAD"), "\u2014", 14, TEXT, "bold", mono=True)
        self.spread.pack(anchor="w", pady=(11, 0))

        self.buy = Button(top, "BUY", lambda: self.plan("long"), 150, 58, GREEN, GREEN_HI, "white", 9, sub="\u2014")
        self.buy.pack(side="right")
        self.sell = Button(top, "SELL", lambda: self.plan("short"), 150, 58, RED, RED_HI, "white", 9, sub="\u2014")
        self.sell.pack(side="right", padx=10)
        self.risk = label(inner, "", 10, MUTE)
        self.risk.pack(anchor="w", pady=(12, 0))
        line = tk.Frame(inner, bg=CARD)
        line.pack(anchor="w", pady=(4, 0))
        self.hours_dot = label(line, "\u25cf", 9, FAINT)
        self.hours_dot.pack(side="left", padx=(0, 6))
        self.hours_text = label(line, "", 10, TEXT)
        self.hours_text.pack(side="left")

        # tabs
        tabs = tk.Frame(page, bg=BG)
        tabs.pack(fill="x", pady=(20, 8))
        self.tab_labels = {}
        for key, title in (("open", "Open trades"), ("journal", "Journal"), ("hours", "Hours"), ("guide", "Guide")):
            t = label(tabs, title, 12, MUTE, "bold", cursor="hand2")
            t.pack(side="left", padx=(0, 22))
            t.bind("<Button-1>", lambda e, k=key: self.show_tab(k))
            self.tab_labels[key] = t
        self.summary = label(tabs, "", 10, MUTE)
        self.summary.pack(side="right")

        self.status = label(page, "", 9, FAINT)
        self.status.pack(side="bottom", anchor="w", pady=(10, 0))
        self.table = card(page, fill="both", expand=True)
        self.body = None
        self.show_tab("open")

    def show_tab(self, key):
        self.tab = key
        for k, t in self.tab_labels.items():
            t.config(fg=TEXT if k == key else FAINT)
        self.shown = None
        self.draw_table()

    # ------------------------------------------------------------ tables

    def fresh_body(self):
        if self.body:
            self.body.destroy()
        self.live_cells = {}
        self.body = tk.Frame(self.table, bg=CARD, padx=18, pady=12)
        self.body.pack(fill="both", expand=True)
        return self.body

    def grid_header(self, titles):
        body = self.fresh_body()
        for c, (title, weight) in enumerate(titles):
            body.columnconfigure(c, weight=weight)
            label(body, title.upper(), 8, FAINT, "bold").grid(row=0, column=c, sticky="w", pady=(0, 6))
        tk.Frame(body, bg=LINE, height=1).grid(row=1, column=0, columnspan=len(titles), sticky="ew")

    def empty(self, text):
        label(self.fresh_body(), text, 11, FAINT).pack(expand=True, pady=40)

    def draw_guide(self):
        """The Guide tab: what every word and number in the app means."""
        body = self.fresh_body()
        body.config(padx=0, pady=0)
        st = ttk.Style()
        st.configure("Guide.Vertical.TScrollbar", background=LINE, troughcolor=CARD, bordercolor=CARD,
                     arrowcolor=CARD, lightcolor=LINE, darkcolor=LINE, gripcount=0, width=8)
        st.map("Guide.Vertical.TScrollbar", background=[("active", FAINT)])
        bar = ttk.Scrollbar(body, orient="vertical", style="Guide.Vertical.TScrollbar")
        bar.pack(side="right", fill="y", pady=6, padx=(0, 4))
        text = tk.Text(body, bg=CARD, fg="#c3cad8", bd=0, highlightthickness=0, wrap="word", padx=22, pady=14,
                       font=(SANS, 11), spacing1=2, spacing3=3, cursor="arrow", yscrollcommand=bar.set)
        text.pack(side="left", fill="both", expand=True)
        bar.config(command=text.yview)
        text.tag_configure("section", font=(SANS, 8, "bold"), foreground=BLUE, spacing1=14, spacing3=8)
        text.tag_configure("term", font=(SANS, 12, "bold"), foreground=TEXT, spacing1=10)
        text.tag_configure("body", rmargin=150)
        text.tag_configure("example", font=(MONO, 10), foreground=MUTE, rmargin=150, spacing3=4)
        for kind, content in guide(self.cfg):
            text.insert("end", content + "\n", kind)
        text.config(state="disabled")

    # ------------------------------------------------------------ support and resistance

    def levels_loop(self):
        self.load_levels()
        self.root.after(60000, self.levels_loop)

    def load_levels(self):
        """Fetch the nearest support and resistance for the chosen pair and style."""
        pair = self.chosen_pair()
        if not (self.api and pair):
            return
        try:
            cfg = self.style_cfg()
        except fx.FxError:
            return

        def work():
            try:
                return pair, cfg.style, fx.find_levels(self.api, cfg, pair)
            except Exception:
                return pair, cfg.style, None
        self.background(work, self.show_levels)

    def show_levels(self, result):
        pair, style, info = result
        if pair != self.chosen_pair() or style != self.style_pick.get():
            return                            # the choice changed while this was loading
        if not info:
            self.resistance.config(text="\u2014")
            self.support.config(text="\u2014")
            return
        import levels
        support, resistance = levels.nearest(info["levels"], info["mid"])
        for widget, lv in ((self.resistance, resistance), (self.support, support)):
            widget.config(text="%.*f  \u00d7%d" % (info["prec"], lv["price"], lv["touches"]) if lv else "none found")

    def stop_sheet(self, ch, cfg):
        """Ask where the first stop goes: beyond a detected level, the standard ATR distance, or a typed price."""
        self.enable(True)
        self.dismiss()
        buy = ch["side"] == "long"
        prec, pip = ch["prec"], ch["pip"]
        frame = tk.Frame(self.page, bg=RAISED, highlightthickness=1, highlightbackground=FAINT)
        frame.place(relx=0.5, rely=0.47, anchor="center")
        self.sheet_frame = frame
        inner = tk.Frame(frame, bg=RAISED, padx=28, pady=24)
        inner.pack()
        label(inner, "Where should the first stop go?", 16, TEXT, "bold").pack(anchor="w")
        label(inner, "%s %s   \u00b7   entry about %.*f   \u00b7   size follows from the stop you pick" % (
            "Buy" if buy else "Sell", ch["name"].replace("_", " / "), prec, ch["entry"]), 10, MUTE).pack(
            anchor="w", pady=(4, 12))
        grid = tk.Frame(inner, bg=RAISED)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)

        def go(stop, described):
            self.stop_label = described
            self.target_sheet(ch, cfg, stop)

        def option(r, title, sub, sub_colour=MUTE):
            box = tk.Frame(grid, bg=RAISED)
            box.grid(row=r, column=0, sticky="w", pady=7, padx=(0, 34))
            label(box, title, 12, TEXT, "bold").pack(anchor="w")
            label(box, sub, 9, sub_colour).pack(anchor="w")

        def stop_cell(r, stop, distance, command):
            label(grid, "stop %.*f    %.1f pips" % (prec, stop, distance / pip), 11, TEXT, mono=True).grid(
                row=r, column=1, sticky="e", padx=(0, 18))
            Button(grid, "Use", command, 64, 30, LINE, FAINT, TEXT, 10, radius=7).grid(row=r, column=2, sticky="e")

        where, kind = ("Below", "support") if buy else ("Above", "resistance")
        r = 0
        for lv in ch["levels"]:
            sub = "%d touches, last %s" % (lv["touches"], fx.ago(lv["age_minutes"]))
            option(r, "%s %s %.*f" % (where, kind, prec, lv["level"]),
                   sub + ("   \u00b7   tighter than 1 ATR" if lv["tight"] else ""), AMBER if lv["tight"] else MUTE)
            stop_cell(r, lv["stop"], lv["distance"],
                      lambda lv=lv: go(lv["stop"], "Stop, %s %s" % (where.lower(), kind)))
            r += 1
        if not ch["levels"]:
            option(r, "No clear %s %s the price" % (kind, where.lower()),
                   "Nothing turned price there at least twice in the last 500 %s candles" % ch["timeframe"])
            r += 1
        option(r, "Standard distance", "%g\u00d7 ATR (%s), the usual first stop" % (ch["start_mult"], ch["timeframe"]))
        stop_cell(r, ch["atr_stop"], ch["atr_distance"], lambda: go(None, "Stop"))
        r += 1
        option(r, "Your own level", "Type the price for the stop")
        own = tk.Entry(grid, width=10, bg=BG, fg=TEXT, insertbackground=TEXT, relief="flat", font=(MONO, 12),
                       highlightthickness=1, highlightbackground=LINE, highlightcolor=BLUE, justify="right")
        own.grid(row=r, column=1, sticky="e", padx=(0, 18), ipady=4)

        def use_own():
            if own.get().strip():
                go(own.get().strip(), "Stop, your level")
        own.bind("<Return>", lambda e: use_own())
        Button(grid, "Use", use_own, 64, 30, LINE, FAINT, TEXT, 10, radius=7).grid(row=r, column=2, sticky="e")
        buttons = tk.Frame(inner, bg=RAISED)
        buttons.pack(fill="x", pady=(16, 0))
        Button(buttons, "Cancel", self.dismiss, 92, 36, RAISED, LINE, MUTE, 11).pack(side="right")

    def target_sheet(self, ch, cfg, stop):
        """Ask about a take-profit: none, just before a detected level, or a typed price.
        Each can close the whole trade there, or only half and let the rest trail."""
        self.dismiss()
        buy = ch["side"] == "long"
        d = 1 if buy else -1
        prec, pip = ch["prec"], ch["pip"]
        try:
            risk = ch["atr_distance"] if stop is None else (ch["entry"] - float(stop)) * d
        except ValueError:
            risk = 0
        frame = tk.Frame(self.page, bg=RAISED, highlightthickness=1, highlightbackground=FAINT)
        frame.place(relx=0.5, rely=0.47, anchor="center")
        self.sheet_frame = frame
        inner = tk.Frame(frame, bg=RAISED, padx=28, pady=24)
        inner.pack()
        label(inner, "Take profit?", 16, TEXT, "bold").pack(anchor="w")
        label(inner, "Full closes the whole trade at the target.  Half closes half there and trails the rest.",
              10, MUTE).pack(anchor="w", pady=(4, 12))
        grid = tk.Frame(inner, bg=RAISED)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)

        def go(target, mode):
            self.dismiss()
            self.enable(False)
            self.background(lambda: fx.plan_trade(self.api, cfg, ch["side"], ch["name"], stop, target, mode),
                            self.confirm)

        def option(r, title, sub, sub_colour=MUTE):
            box = tk.Frame(grid, bg=RAISED)
            box.grid(row=r, column=0, sticky="w", pady=7, padx=(0, 34))
            label(box, title, 12, TEXT, "bold").pack(anchor="w")
            label(box, sub, 9, sub_colour).pack(anchor="w")

        def two_buttons(r, pick):
            Button(grid, "Full", lambda: pick("all"), 56, 30, LINE, FAINT, TEXT, 10, radius=7).grid(
                row=r, column=2, sticky="e", padx=(0, 6))
            Button(grid, "Half", lambda: pick("half"), 56, 30, LINE, FAINT, TEXT, 10, radius=7).grid(
                row=r, column=3, sticky="e")

        option(0, "No target", "The trailing stop decides the exit.  Best for breakouts.")
        Button(grid, "Use", lambda: go(None, "all"), 118, 30, LINE, FAINT, TEXT, 10, radius=7).grid(
            row=0, column=2, columnspan=2, sticky="e")
        r = 1
        kind = ch["target_kind"]
        for lv in ch["targets"]:
            ratio = lv["distance"] / risk if risk > 0 else None
            option(r, "Before %s %.*f" % (kind, prec, lv["level"]),
                   "%d touches, last %s" % (lv["touches"], fx.ago(lv["age_minutes"])) +
                   ("   \u00b7   reward under the risk" if ratio is not None and ratio < 1 else ""),
                   AMBER if ratio is not None and ratio < 1 else MUTE)
            label(grid, "%.*f   %.1f pips%s" % (prec, lv["price"], lv["distance"] / pip,
                                                "   %.1f\u00d7" % ratio if ratio else ""), 11, TEXT, mono=True).grid(
                row=r, column=1, sticky="e", padx=(0, 18))
            two_buttons(r, lambda mode, lv=lv: go(lv["price"], mode))
            r += 1
        if not ch["targets"]:
            option(r, "No clear %s ahead" % kind,
                   "Nothing turned price there at least twice in the last 500 %s candles" % ch["timeframe"])
            r += 1
        option(r, "Your own price", "Type the target")
        own = tk.Entry(grid, width=10, bg=BG, fg=TEXT, insertbackground=TEXT, relief="flat", font=(MONO, 12),
                       highlightthickness=1, highlightbackground=LINE, highlightcolor=BLUE, justify="right")
        own.grid(row=r, column=1, sticky="e", padx=(0, 18), ipady=4)

        def use_own(mode):
            if own.get().strip():
                go(own.get().strip(), mode)
        own.bind("<Return>", lambda e: use_own("all"))
        two_buttons(r, use_own)
        buttons = tk.Frame(inner, bg=RAISED)
        buttons.pack(fill="x", pady=(16, 0))
        Button(buttons, "Cancel", self.dismiss, 92, 36, RAISED, LINE, MUTE, 11).pack(side="right")
        Button(buttons, "Back", lambda: self.stop_sheet(ch, cfg), 92, 36, RAISED, LINE, MUTE, 11).pack(
            side="right", padx=8)

    # ------------------------------------------------------------ trading hours

    def chosen_pair(self):
        try:
            return fx.normalise(self.pair.get())
        except fx.FxError:
            return None

    def choose_pair(self, pair):
        self.pair.set(pair)
        self.follow()
        self.update_hours()
        self.load_levels()

    def hours_loop(self):
        self.update_hours()
        self.root.after(30000, self.hours_loop)

    def update_hours(self):
        """The session line under the order ticket, and the Hours tab if it is showing."""
        now = datetime.now(timezone.utc)
        pair = self.chosen_pair()
        if pair:
            state, text = hours.describe(pair, now)
            self.hours_dot.config(fg={"best": UP, "active": BLUE, "quiet": FAINT, "closed": DOWN}[state])
            self.hours_text.config(text="%s ET   \u00b7   %s   \u00b7   %s" % (
                hours.clock(now), hours.sessions_text(now)[:1].upper() + hours.sessions_text(now)[1:], text))
        if self.tab == "hours":
            self.draw_table()

    def draw_hours(self):
        body = self.fresh_body()
        canvas = tk.Canvas(body, bg=CARD, highlightthickness=0, cursor="hand2")
        canvas.pack(fill="both", expand=True)
        canvas.bind("<Configure>", lambda e: self.paint_hours(canvas))
        self.paint_hours(canvas)

    def paint_hours(self, c):
        """Today, midnight to midnight Eastern time: when each pair is busiest, active or quiet."""
        c.delete("all")
        width = c.winfo_width()
        if width < 300:
            return
        now = datetime.now(timezone.utc)
        day = now.astimezone(hours.ET).replace(hour=0, minute=0, second=0, microsecond=0)
        x0, x1, top, row = 92, width - 6, 24, 17
        span = x1 - x0
        bottom = top + row * len(PAIRS)
        colours = {"best": GREEN, "active": "#2b4f86", "quiet": RAISED, "closed": "#2a1c23"}
        c.create_text(0, 8, text=day.strftime("%A").upper() + ", ET", fill=FAINT, font=(SANS, 8, "bold"), anchor="w")
        for h in range(0, 24, 3):
            x = x0 + span * h / 24
            c.create_line(x, top - 2, x, bottom, fill=LINE)
            c.create_text(x + 3, 8, text="%d%s" % (h % 12 or 12, "am" if h < 12 else "pm"),
                          fill=FAINT, font=(SANS, 8, "bold"), anchor="w")
        chosen = self.chosen_pair()
        for i, pair in enumerate(PAIRS):
            y = top + i * row
            mine = pair == chosen
            if mine:
                c.create_rectangle(-1, y, width, y + row, fill=RAISED, outline="")
            c.create_text(0, y + row / 2, text=pair.replace("_", " / "), anchor="w",
                          fill=TEXT if mine else MUTE, font=(SANS, 9, "bold" if mine else "normal"))
            slots = hours.timeline(pair, day)
            start = 0
            for j in range(1, len(slots) + 1):
                if j == len(slots) or slots[j] != slots[start]:
                    c.create_rectangle(x0 + span * start / 96 + 1, y + 4, x0 + span * j / 96 - 1, y + row - 4,
                                       fill=colours[slots[start]], outline="")
                    start = j
        minutes = (now.astimezone(hours.ET) - day).total_seconds() / 60
        xn = x0 + span * minutes / 1440
        c.create_line(xn, top - 4, xn, bottom + 2, fill=TEXT, width=2)
        c.create_text(xn, bottom + 11, text="now " + hours.clock(now), fill=TEXT, font=(SANS, 8, "bold"))
        x = x1
        for name in ("closed", "quiet", "active", "best"):
            word = hours.STATUS_WORDS[name].capitalize()
            x -= 8 + 7 * len(word)
            c.create_text(x, bottom + 26, text=word, fill=MUTE, font=(SANS, 9), anchor="w")
            x -= 16
            c.create_rectangle(x, bottom + 21, x + 11, bottom + 31, fill=colours[name], outline="")
            x -= 6
        if chosen in hours.PAIRS:
            note = hours.PAIRS[chosen][2]
            c.create_text(0, bottom + 26, anchor="w", fill=TEXT, font=(SANS, 10, "bold"),
                          text="%s   busiest %s" % (chosen.replace("_", " / "), ", ".join(hours.windows(chosen, now))))
            c.create_text(0, bottom + 44, anchor="nw", fill=MUTE, font=(SANS, 10), width=x - 20, text=note)

        def click(e):
            i = int((e.y - top) // row)
            if e.y >= top and 0 <= i < len(PAIRS):
                self.choose_pair(PAIRS[i])
        c.bind("<Button-1>", click)

    def draw_table(self):
        if self.tab == "hours":
            now = datetime.now(timezone.utc)
            signature = ("hours", hours.clock(now), self.chosen_pair())
            if signature != self.shown:
                self.shown = signature
                self.summary.config(text="Click a pair to choose it")
                self.draw_hours()
        elif self.tab == "guide":
            if self.shown != ("guide",):
                self.shown = ("guide",)
                self.summary.config(text="")
                self.draw_guide()
        elif self.tab == "open":
            signature = ("open", [(t["id"], t["stop"], t.get("target_done")) for t in self.rows])
            if signature == self.shown:
                return
            self.shown = signature
            self.summary.config(text="")
            if not self.rows:
                return self.empty("No open trades.  Choose a pair, then Buy or Sell.")
            self.grid_header([("Pair", 3), ("Side", 2), ("Style", 2), ("Units", 3), ("Entry", 3), ("Now", 3), ("Result", 3),
                              ("Stop", 3), ("If stopped", 3), ("Target", 3), ("", 2)])
            for i, t in enumerate(self.rows):
                row, p = 2 + i, t["prec"]
                long = t["side"] == "long"

                def cell(col, text, size=12, color=TEXT, weight="normal", mono=True):
                    w = label(self.body, text, size, color, weight, mono=mono)
                    w.grid(row=row, column=col, sticky="w", pady=11)
                    return w
                cell(0, t["instrument"].replace("_", " / "), weight="bold", mono=False)
                cell(1, "LONG" if long else "SHORT", size=9, weight="bold", color=UP if long else DOWN, mono=False)
                cell(2, t.get("style", "swing"), size=10, color=MUTE, mono=False)
                cell(3, "{:,.0f}".format(t["units"]), color=MUTE)
                cell(4, "%.*f" % (p, t["entry"]), color=MUTE)
                now = cell(5, "%.*f" % (p, t["now"]))
                result = cell(6, "%+.2fR" % t["r"], weight="bold", color=UP if t["r"] > 0 else DOWN)
                self.live_cells[t["id"]] = (now, result)
                if t["stop"] is None:
                    cell(7, "MISSING", color=AMBER, weight="bold")
                    cell(8, "\u2014", color=MUTE)
                else:
                    cell(7, "%.*f" % (p, t["stop"]))
                    cell(8, "%+.2fR" % t["worst"], color=UP if t["worst"] > 0 else MUTE)
                if t.get("target") is None:
                    cell(9, "\u2014", color=MUTE)
                elif t.get("target_mode") == "half":
                    cell(9, "%.*f \u00bd" % (p, t["target"]) if not t.get("target_done") else "\u00bd taken",
                         color=UP if t.get("target_done") else TEXT)
                else:
                    cell(9, "%.*f" % (p, t["target"]))
                Button(self.body, "Close", lambda t=t: self.close(t), 64, 28, fill=RAISED, hover=LINE,
                       fg=TEXT, size=9, radius=7).grid(row=row, column=10, sticky="e")
        else:
            signature = ("journal", len(self.journal))
            if signature == self.shown:
                return
            self.shown = signature
            if not self.journal:
                self.summary.config(text="")
                return self.empty("No closed trades yet.  Every exit is recorded here in R.")
            st = fx.stats(self.journal)
            plans = sorted({x.get("exit_plan") or "trail" for x in self.journal})
            by_plan = ""
            if len(plans) > 1:
                by_plan = "   \u00b7   " + ",  ".join("%s %+.2fR" % (
                    plan, fx.stats([x for x in self.journal if (x.get("exit_plan") or "trail") == plan])["expectancy"])
                    for plan in plans) + " each"
            self.summary.config(text="%d trades   \u00b7   %.0f%% winners   \u00b7   %+.2fR total%s" % (
                st["trades"], 100 * st["win_rate"], st["total"],
                by_plan or ("   \u00b7   too few to judge yet" if st["trades"] < 30 else "")))
            self.grid_header([("Closed", 3), ("Pair", 3), ("Side", 2), ("Result", 3), ("Profit / loss", 4), ("Held", 2)])
            for i, x in enumerate(reversed(self.journal[-7:])):
                r, long = fx.row_r(x), x["side"] == "long"
                values = [(x["closed_at"][:10], MUTE, "normal", True),
                          (x["instrument"].replace("_", " / "), TEXT, "bold", False),
                          ("LONG" if long else "SHORT", UP if long else DOWN, "bold", False),
                          ("%+.2fR" % r, UP if r > 0 else DOWN, "bold", True),
                          ("%s %s" % (x["pl"], x["currency"]), TEXT, "normal", True),
                          ("%sh" % x["hours_held"], MUTE, "normal", True)]
                for c, (text, colour, weight, mono) in enumerate(values):
                    label(self.body, text, 9 if c == 2 else 12, colour, weight, mono=mono).grid(
                        row=2 + i, column=c, sticky="w", pady=7)

    # ------------------------------------------------------------ sheets (in-window dialogs)

    def sheet(self, title, lines, action=None, on_action=None, colour=BLUE, hover=BLUE, type_live=False, note=None):
        """A dialog drawn inside the window. `lines` is a list of (caption, value)."""
        self.dismiss()
        frame = tk.Frame(self.page, bg=RAISED, highlightthickness=1, highlightbackground=FAINT)
        frame.place(relx=0.5, rely=0.46, anchor="center")
        self.sheet_frame = frame
        inner = tk.Frame(frame, bg=RAISED, padx=28, pady=24)
        inner.pack()
        label(inner, title, 16, TEXT, "bold", wraplength=380, justify="left").pack(anchor="w")
        if lines:
            grid = tk.Frame(inner, bg=RAISED)
            grid.pack(anchor="w", pady=(16, 0), fill="x")
            for r, (caption, value) in enumerate(lines):
                label(grid, caption, 11, MUTE).grid(row=r, column=0, sticky="w", pady=4, padx=(0, 36))
                label(grid, value, 12, TEXT, mono=True).grid(row=r, column=1, sticky="e", pady=4)
            grid.columnconfigure(1, weight=1)
        if note:
            label(inner, note, 10, MUTE, wraplength=380, justify="left").pack(anchor="w", pady=(14, 0))
        typed = None
        if type_live:
            label(inner, "REAL MONEY.  Type LIVE to send.", 10, DOWN, "bold").pack(anchor="w", pady=(16, 4))
            typed = tk.Entry(inner, bg=BG, fg=TEXT, insertbackground=TEXT, relief="flat", font=(MONO, 13),
                             highlightthickness=1, highlightbackground=LINE, highlightcolor=RED)
            typed.pack(fill="x", ipady=5)
            typed.focus_set()
        buttons = tk.Frame(inner, bg=RAISED)
        buttons.pack(fill="x", pady=(22, 0))

        def go():
            if typed is not None and typed.get().strip() != "LIVE":
                return
            self.dismiss()
            on_action()
        if action:
            Button(buttons, action, go, 150, 38, colour, hover, "white", 11).pack(side="right")
            Button(buttons, "Cancel", self.dismiss, 92, 38, RAISED, LINE, MUTE, 11).pack(side="right", padx=8)
        else:
            Button(buttons, "OK", self.dismiss, 92, 38, LINE, FAINT, TEXT, 11).pack(side="right")

    def dismiss(self):
        if self.sheet_frame:
            self.sheet_frame.destroy()
            self.sheet_frame = None

    # ------------------------------------------------------------ plumbing

    def background(self, work, done, quiet=False):
        """Run `work` off the UI thread, then `done(result)` back on it."""
        def run():
            try:
                self.results.put((done, work(), None, quiet))
            except Exception as e:
                self.results.put((done, None, e, quiet))
        threading.Thread(target=run, daemon=True).start()

    def pump(self):
        try:
            while True:
                done, result, error, quiet = self.results.get_nowait()
                if error is None:
                    done(result)
                elif quiet:
                    self.busy = False
                    self.status.config(text="Can't reach OANDA: %s" % error, fg=DOWN)
                else:
                    self.enable(True)
                    self.sheet("That didn't go through", [], note=str(error)[:1].upper() + str(error)[1:] + ".")
        except queue.Empty:
            pass
        self.root.after(100, self.pump)

    def enable(self, on):
        self.buy.set_enabled(on)
        self.sell.set_enabled(on)

    # ------------------------------------------------------------ account

    def connect(self):
        try:
            self.cfg = fx.Settings()
        except fx.FxError as e:
            self.status.config(text=str(e) if "risk_percent" in str(e) else
                               "Add your OANDA token and account id in Settings.", fg=DOWN)
            self.root.after(300, self.settings)
            return
        self.api = fx.Oanda(self.cfg.token, self.cfg.account, self.cfg.live)
        live = self.cfg.live
        self.mode.config(text="LIVE  \u00b7  REAL MONEY" if live else "PRACTICE",
                         bg=RED if live else "#16263f", fg="white" if live else "#7fb0ff")
        self.restyle()
        self.follow()
        if not self.started:              # the loops start once, even if settings are saved again
            self.started = True
            self.levels_loop()
            self.refresh()
            self.paint()

    def style_cfg(self):
        return self.cfg.for_style(self.style_pick.get())

    def restyle(self):
        """Keep the caption under the order ticket in step with the chosen style and stop."""
        if not self.cfg:
            return
        try:
            c = self.style_cfg()
        except fx.FxError as e:
            return self.risk.config(text=str(e), fg=DOWN)
        self.risk.config(fg=MUTE, text="Risks %g%% of the account   \u00b7   first stop: a level, %g\u00d7 ATR (%s) "
                                       "or your price, you choose   \u00b7   checked every %ds   \u00b7   target optional"
                                       % (c.risk_percent, c.start_mult, c.timeframe, c.interval))

    def settings(self):
        win = tk.Toplevel(self.root, bg=CARD)
        win.title("Settings")
        win.transient(self.root)
        box = tk.Frame(win, bg=CARD, padx=26, pady=22)
        box.pack()
        label(box, "Connection", 16, TEXT, "bold").pack(anchor="w", pady=(0, 14))
        fields = {}
        for key, caption, hidden in (("token", "OANDA API TOKEN", True), ("account", "ACCOUNT ID", False)):
            label(box, caption, 8, FAINT, "bold").pack(anchor="w")
            e = tk.Entry(box, width=46, bg=BG, fg=TEXT, insertbackground=TEXT, relief="flat", font=(MONO, 11),
                         show="\u2022" if hidden else "", highlightthickness=1, highlightbackground=LINE,
                         highlightcolor=BLUE)
            e.pack(anchor="w", pady=(5, 14), ipady=6)
            fields[key] = e
        if self.cfg:
            fields["token"].insert(0, self.cfg.token)
            fields["account"].insert(0, self.cfg.account)
        label(box, "Saved on this computer only:\n%s\n\nRisk limits and the live-trading switch are in the same file."
              % fx.CONFIG, 9, MUTE, justify="left").pack(anchor="w")

        def save():
            if fields["token"].get().strip() and fields["account"].get().strip():
                fx.save_credentials(fields["token"].get(), fields["account"].get())
                win.destroy()
                self.connect()
        Button(box, "Save", save, 100, 36, BLUE, "#6aa1ff", "white", 11).pack(anchor="e", pady=(16, 0))

    # ------------------------------------------------------------ live prices

    def follow(self):
        """Stream prices for the chosen pair and every open trade."""
        if not self.api:
            return
        wanted = {t["instrument"] for t in self.rows}
        try:
            wanted.add(fx.normalise(self.pair.get()))
        except fx.FxError:
            pass
        wanted = tuple(sorted(wanted))
        if wanted and wanted != self.streaming:
            self.streaming = wanted
            self.stream_id += 1
            threading.Thread(target=self.feed, args=(self.stream_id, wanted), daemon=True).start()

    def feed(self, stream_id, instruments):
        """Background thread: keep self.prices current until a newer stream replaces this one."""
        while stream_id == self.stream_id:
            try:
                for tick in self.api.stream_prices(instruments):
                    if stream_id != self.stream_id:
                        return
                    self.last_beat = time.time()
                    if tick:
                        self.prices[tick[0]] = (tick[1], tick[2])
            except Exception:
                pass
            time.sleep(2)                 # dropped: wait a moment, then reconnect

    def paint(self):
        """Ten times a second: put the newest prices on screen."""
        try:
            name = fx.normalise(self.pair.get())
        except fx.FxError:
            name = None
        fresh = time.time() - self.last_beat < 15
        if name in self.prices and fresh:
            bid, ask = self.prices[name]
            pip = 10.0 ** -(len(bid.partition(".")[2]) - 1)
            self.sell.set_sub(bid)
            self.buy.set_sub(ask)
            self.spread.config(text="%.1f pips" % ((float(ask) - float(bid)) / pip), fg=TEXT)
        else:                             # never leave a stale number looking current
            self.sell.set_sub("\u2014")
            self.buy.set_sub("\u2014")
            self.spread.config(text="connecting\u2026" if name else "\u2014", fg=MUTE)
        for t in self.rows:
            cells = self.live_cells.get(t["id"])
            if cells and fresh and t["instrument"] in self.prices:
                bid, ask = self.prices[t["instrument"]]
                now = bid if t["side"] == "long" else ask
                r = fx.r_multiple(t["side"], t["entry"], t["initial_stop"], float(now))
                cells[0].config(text=now)
                cells[1].config(text="%+.2fR" % r, fg=UP if r > 0 else DOWN)
        self.root.after(100, self.paint)

    # ------------------------------------------------------------ refresh

    def refresh(self):
        if self.api and not self.busy:
            self.busy = True
            self.background(self.collect, self.show, quiet=True)
        self.root.after(REFRESH_MS, self.refresh)

    def collect(self):
        # Trail the stops ourselves unless another watcher is already doing it.
        age, pid = fx.heartbeat()
        other = age is not None and age < 2 * self.cfg.interval and pid != os.getpid()
        if not other and time.time() - self.last_tick >= fx.watch_interval(self.cfg):
            self.last_tick = time.time()
            fx.tick(self.api, self.cfg, say=lambda m: None)
        return fx.snapshot(self.api, self.cfg), fx.journal_rows(), other

    def show(self, data):
        snap, self.journal, other = data
        self.busy = False
        self.rows = snap["rows"]
        self.follow()
        cfg = self.cfg

        self.tile_value["nav"].config(text="{:,.2f}".format(snap["nav"]))
        self.tile_note["nav"].config(text=snap["currency"])
        at_risk = sum(-t["worst"] * t["risk_amount"] for t in self.rows if t["worst"] is not None and t["worst"] < 0)
        pct = 100 * at_risk / snap["nav"] if snap["nav"] else 0
        self.tile_value["risk"].config(text="%.2f%%" % pct,
                                       fg=AMBER if pct > cfg.max_open_risk - cfg.risk_percent else TEXT)
        self.tile_note["risk"].config(text="limit %g%%" % cfg.max_open_risk)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        day = sum(fx.row_r(x) for x in self.journal if x["closed_at"][:10] == today)
        self.tile_value["today"].config(text="%+.2fR" % day, fg=UP if day > 0 else DOWN if day < 0 else TEXT)
        self.tile_note["today"].config(text="trading stops at \u2212%gR" % cfg.max_daily_loss_r)
        if self.journal:
            st = fx.stats(self.journal)
            self.tile_value["edge"].config(text="%+.2fR" % st["expectancy"], fg=UP if st["expectancy"] > 0 else DOWN)
            self.tile_note["edge"].config(text="per trade, over %d" % st["trades"])
        else:
            self.tile_value["edge"].config(text="\u2014", fg=TEXT)
            self.tile_note["edge"].config(text="no closed trades yet")

        self.dot.config(fg=UP)
        self.watch.config(text="Trailing in the background" if other else "Trailing while this window is open")
        if sys.platform == "darwin":
            self.forever.set_text("Stop 24/7" if fx.watcher_installed() else "Run 24/7")
        else:
            self.forever.set_enabled(False)
        self.status.config(text="Prices live from OANDA   \u00b7   account and stops checked %s" % time.strftime("%H:%M:%S"),
                           fg=FAINT)
        self.draw_table()

    # ------------------------------------------------------------ actions

    def plan(self, side):
        if not self.api:
            return self.settings()
        pair = self.pair.get()
        try:
            cfg = self.style_cfg()
        except fx.FxError as e:
            return self.sheet("That didn't go through", [], note=str(e))
        self.enable(False)
        self.background(lambda: fx.stop_choices(self.api, cfg, side, pair), lambda ch: self.stop_sheet(ch, cfg))

    def confirm(self, p):
        self.enable(True)
        buy = p["side"] == "long"
        note = "The stop is placed at OANDA together with the order." + (
            "  So is the target." if p["target_mode"] == "all" else
            "  The app closes half at the target, so keep it or the 24/7 watcher running." if p["target"] else "")
        if hours.status(p["name"], datetime.now(timezone.utc)) == "quiet":
            note = ("%s is in its quiet hours: smaller moves, and the stop is sized from a quiet ATR.  "
                    % p["name"].replace("_", "/")) + note
        if p["target"] is not None and p["reward_ratio"] < 1:
            note = "The target is closer than the stop: a win pays less than a loss costs.  " + note
        if p["tight"]:
            note = "This stop is tighter than one ATR, so ordinary noise can hit it.  " + note
        if p["reduced"]:
            note = "Size reduced to stay within the margin limit.  " + note
        if self.cfg.live:
            note += "  Account %s." % self.cfg.account

        def send():
            self.enable(False)
            self.background(lambda: fx.send_trade(self.api, p), self.sent)
        self.sheet("%s %s %s" % ("Buy" if buy else "Sell", "{:,}".format(int(float(p["units"]))),
                                 p["name"].replace("_", " / ")),
                   ([("Style", p["style"])] if p["style"] != "swing" else []) +
                   [("Entry, about", "%.*f" % (p["prec"], p["entry"])),
                    (self.stop_label, "%.*f" % (p["prec"], p["stop"])),
                    ("Distance to stop", "%.1f pips" % (p["distance"] / p["pip"])),
                    ("At risk", "%.2f %s  (%.2f%%)" % (p["risk"], p["currency"], p["risk_percent"]))] +
                   ([("Target" if p["target_mode"] == "all" else "Target, half", "%.*f" % (p["prec"], p["target"])),
                     ("Reward : risk", "%.1f : 1" % p["reward_ratio"])] if p["target"] is not None else
                    [("Target", "none, the stop trails")]),
                   action="Send live order" if self.cfg.live else "Send order", on_action=send,
                   colour=GREEN if buy else RED, hover=GREEN_HI if buy else RED_HI,
                   type_live=self.cfg.live, note=note)

    def sent(self, result):
        self.enable(True)
        self.status.config(text="Filled at %s. The stop is live at OANDA." % result[1], fg=UP)
        self.last_tick = 0.0

    def close(self, t):
        name = t["instrument"].replace("_", " / ")

        def work():
            self.api.close_trade(t["id"])
            fx.tick(self.api, self.cfg, say=lambda m: None)   # journal it straight away
        self.sheet("Close %s now?" % name, [("Result at last check", "%+.2fR" % t["r"])],
                   action="Close at market", colour=RED, hover=RED_HI,
                   note="This exits the whole trade at the current price.",
                   on_action=lambda: self.background(work, lambda _: self.status.config(text="%s closed." % name, fg=MUTE)))

    def toggle_forever(self):
        try:
            fx.cmd_install(remove=fx.watcher_installed())
        except Exception as e:
            self.sheet("Couldn't change the background watcher", [], note=str(e))


def main():
    if "run" in sys.argv[1:]:          # the built app doubles as the background watcher
        return fx.main(["run"])
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
