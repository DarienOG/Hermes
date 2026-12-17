#!/usr/bin/env python3
"""Hermes FX - a window for fx.py. You pick the entry. It manages the exit.

Run it:    python3 fx_app.py
Build it:  ./build_app.sh   (makes a double-clickable Mac app)

Prices are streamed from OANDA as they change. While the window is open it
trails the stops itself. If the background
watcher is installed ("Keep running 24/7"), that does the trailing and the
window just shows what is going on.
"""
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

import fx

PAIRS = ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD", "USD_CHF", "NZD_USD",
         "EUR_JPY", "GBP_JPY", "EUR_GBP", "AUD_JPY", "EUR_AUD", "XAU_USD"]
GREEN, RED, GREY = "#1a7f37", "#cf222e", "#6e7781"
REFRESH_MS = 5000


class App:
    def __init__(self, root):
        self.root, self.results = root, queue.Queue()
        self.cfg = self.api = None
        self.busy = False
        self.last_tick = 0.0
        self.started = False
        self.rows = []                    # open trades from the last refresh
        self.prices = {}                  # instrument -> (bid, ask) strings, live
        self.streaming = ()               # instruments the current stream covers
        self.stream_id = 0
        self.last_beat = 0.0              # last time the stream said anything
        root.title("Hermes FX")
        root.geometry("760x520")
        root.minsize(680, 440)
        self.build()
        self.root.after(100, self.pump)
        self.connect()

    # ------------------------------------------------------------ layout

    def build(self):
        pad = ttk.Frame(self.root, padding=18)
        pad.pack(fill="both", expand=True)

        head = ttk.Frame(pad)
        head.pack(fill="x")
        self.nav = ttk.Label(head, text="-", font=("Helvetica", 26, "bold"))
        self.nav.pack(side="left")
        self.mode = tk.Label(head, text="", font=("Helvetica", 11, "bold"), padx=8, pady=2)
        self.mode.pack(side="left", padx=12)
        ttk.Button(head, text="Settings", command=self.settings).pack(side="right")
        self.forever = ttk.Button(head, text="Keep running 24/7", command=self.toggle_forever)
        self.forever.pack(side="right", padx=8)
        self.watch = ttk.Label(pad, text="", foreground=GREY)
        self.watch.pack(anchor="w", pady=(2, 14))

        entry = ttk.Frame(pad)
        entry.pack(fill="x", pady=(0, 14))
        self.pair = ttk.Combobox(entry, values=PAIRS, width=12, font=("Helvetica", 14))
        self.pair.set(PAIRS[0])
        self.pair.pack(side="left")
        self.buy = ttk.Button(entry, text="Buy", command=lambda: self.plan("long"))
        self.buy.pack(side="left", padx=(12, 4))
        self.sell = ttk.Button(entry, text="Sell", command=lambda: self.plan("short"))
        self.sell.pack(side="left")
        self.quote = ttk.Label(entry, text="", font=("Menlo", 15))
        self.quote.pack(side="left", padx=(16, 0))
        self.spread = ttk.Label(entry, text="", foreground=GREY)
        self.spread.pack(side="left", padx=10)
        self.pair.bind("<<ComboboxSelected>>", lambda e: self.follow())
        self.pair.bind("<Return>", lambda e: self.follow())
        self.pair.bind("<FocusOut>", lambda e: self.follow())
        self.risk = ttk.Label(pad, text="", foreground=GREY)
        self.risk.pack(anchor="w", pady=(0, 10))

        tabs = ttk.Notebook(pad)
        tabs.pack(fill="both", expand=True)

        open_tab = ttk.Frame(tabs, padding=(0, 8, 0, 0))
        tabs.add(open_tab, text="  Open trades  ")
        self.trades = self.table(open_tab, [("pair", "Pair", 80), ("side", "Side", 55), ("units", "Units", 85),
                                            ("entry", "Entry", 85), ("now", "Now", 85), ("r", "Result", 70),
                                            ("stop", "Stop", 85), ("worst", "If stopped now", 110)])
        ttk.Button(open_tab, text="Close selected trade", command=self.close).pack(anchor="e", pady=(8, 0))

        journal_tab = ttk.Frame(tabs, padding=(0, 8, 0, 0))
        tabs.add(journal_tab, text="  Journal  ")
        self.summary = ttk.Label(journal_tab, text="No closed trades yet", foreground=GREY)
        self.summary.pack(anchor="w", pady=(0, 8))
        self.journal = self.table(journal_tab, [("date", "Closed", 95), ("pair", "Pair", 80), ("side", "Side", 55),
                                                ("r", "Result", 70), ("pl", "P/L", 90), ("held", "Held", 70)])

        self.status = ttk.Label(pad, text="", foreground=GREY)
        self.status.pack(anchor="w", pady=(10, 0))

    def table(self, parent, columns):
        tree = ttk.Treeview(parent, columns=[c[0] for c in columns], show="headings", height=6, selectmode="browse")
        for key, title, width in columns:
            tree.heading(key, text=title, anchor="w")
            tree.column(key, width=width, anchor="w")
        tree.tag_configure("up", foreground=GREEN)
        tree.tag_configure("down", foreground=RED)
        tree.pack(fill="both", expand=True)
        return tree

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
                    self.status.config(text="Can't reach OANDA: %s" % error, foreground=RED)
                else:
                    self.enable(True)
                    messagebox.showerror("Hermes FX", str(error))
        except queue.Empty:
            pass
        self.root.after(100, self.pump)

    def enable(self, on):
        for b in (self.buy, self.sell):
            b.config(state="normal" if on else "disabled")

    # ------------------------------------------------------------ account

    def connect(self):
        try:
            self.cfg = fx.Settings()
        except fx.FxError:
            self.status.config(text="Add your OANDA token and account id in Settings.", foreground=RED)
            self.root.after(300, self.settings)
            return
        self.api = fx.Oanda(self.cfg.token, self.cfg.account, self.cfg.live)
        live = self.cfg.live
        self.mode.config(text="LIVE - REAL MONEY" if live else "PRACTICE",
                         bg=RED if live else "#ddf4ff", fg="white" if live else "#0969da")
        self.risk.config(text="Each trade risks %g%% of the account, first stop at %gx ATR"
                         % (self.cfg.risk_percent, self.cfg.start_mult))
        self.follow()
        if not self.started:              # the loops start once, even if settings are saved again
            self.started = True
            self.refresh()
            self.paint()

    def settings(self):
        win = tk.Toplevel(self.root)
        win.title("Settings")
        win.transient(self.root)
        box = ttk.Frame(win, padding=18)
        box.pack()
        ttk.Label(box, text="OANDA API token").grid(row=0, column=0, sticky="w")
        token = ttk.Entry(box, width=52, show="*")
        token.grid(row=1, column=0, pady=(2, 10))
        ttk.Label(box, text="Account id  (like 101-001-1234567-001)").grid(row=2, column=0, sticky="w")
        account = ttk.Entry(box, width=52)
        account.grid(row=3, column=0, pady=(2, 10))
        if self.cfg:
            token.insert(0, self.cfg.token)
            account.insert(0, self.cfg.account)
        ttk.Label(box, foreground=GREY, justify="left", text=(
            "Saved on this computer only, in:\n%s\n\nRisk settings and the live-trading switch are in the same file."
            % fx.CONFIG)).grid(row=4, column=0, sticky="w")

        def save():
            if not token.get().strip() or not account.get().strip():
                return
            fx.save_credentials(token.get(), account.get())
            win.destroy()
            self.connect()
        ttk.Button(box, text="Save", command=save).grid(row=5, column=0, sticky="e", pady=(12, 0))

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
        live = time.time() - self.last_beat < 15
        if name in self.prices and live:
            bid, ask = self.prices[name]
            pip = 10.0 ** -(len(bid.partition(".")[2]) - 1)
            self.quote.config(text="%s / %s" % (bid, ask))
            self.spread.config(text="spread %.1f pips" % ((float(ask) - float(bid)) / pip))
        else:
            self.quote.config(text="")
            self.spread.config(text="connecting to live prices..." if name else "")
        for t in self.rows:
            if t["instrument"] in self.prices and self.trades.exists(t["id"]):
                bid, ask = self.prices[t["instrument"]]
                now = bid if t["side"] == "long" else ask
                r = fx.r_multiple(t["side"], t["entry"], t["initial_stop"], float(now))
                self.trades.set(t["id"], "now", now)
                self.trades.set(t["id"], "r", "%+.2fR" % r)
                self.trades.item(t["id"], tags=("up" if r > 0 else "down",))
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
        if not other and time.time() - self.last_tick >= self.cfg.interval:
            self.last_tick = time.time()
            fx.tick(self.api, self.cfg, say=lambda m: None)
        return fx.snapshot(self.api, self.cfg), fx.journal_rows(), other

    def show(self, data):
        snap, journal, other = data
        self.busy = False
        self.rows = snap["rows"]
        self.follow()
        self.nav.config(text="{:,.2f} {}".format(snap["nav"], snap["currency"]))
        self.watch.config(text="Stops are being trailed by the background watcher - you can close this window."
                          if other else "Stops are being trailed while this window is open.")
        if sys.platform == "darwin":
            self.forever.config(text="Stop running 24/7" if fx.watcher_installed() else "Keep running 24/7")
        else:
            self.forever.config(state="disabled")
        self.status.config(text="Prices are live. Account and stops updated %s" % time.strftime("%H:%M:%S"),
                           foreground=GREY)

        chosen = self.trades.selection()
        self.trades.delete(*self.trades.get_children())
        for t in snap["rows"]:
            p = t["prec"]
            self.trades.insert("", "end", iid=t["id"], tags=("up" if t["r"] > 0 else "down",), values=(
                t["instrument"], t["side"], "{:,.0f}".format(t["units"]), "%.*f" % (p, t["entry"]),
                "%.*f" % (p, t["now"]), "%+.2fR" % t["r"],
                "%.*f" % (p, t["stop"]) if t["stop"] else "MISSING",
                "%+.2fR" % t["worst"] if t["worst"] is not None else "-"))
        if chosen and self.trades.exists(chosen[0]):
            self.trades.selection_set(chosen[0])

        self.journal.delete(*self.journal.get_children())
        for x in reversed(journal[-200:]):
            r = fx.row_r(x)
            self.journal.insert("", "end", tags=("up" if r > 0 else "down",), values=(
                x["closed_at"][:10], x["instrument"], x["side"], "%+.2fR" % r,
                "%s %s" % (x["pl"], x["currency"]), "%sh" % x["hours_held"]))
        if journal:
            st = fx.stats(journal)
            self.summary.config(foreground="black", text=(
                "%d trades    %.0f%% winners    %+.2fR per trade    %+.2fR total%s" % (
                    st["trades"], 100 * st["win_rate"], st["expectancy"], st["total"],
                    "    (too few to judge - aim for 30+)" if st["trades"] < 30 else "")))

    # ------------------------------------------------------------ actions

    def plan(self, side):
        if not self.api:
            return self.settings()
        pair = self.pair.get()
        self.enable(False)
        self.background(lambda: fx.plan_trade(self.api, self.cfg, side, pair), self.confirm)

    def confirm(self, p):
        self.enable(True)
        text = ("%s %s %s\n\nEntry    about %.*f\nStop     %.*f   (%.*f away)\nRisk     %.2f %s   (%.2f%% of the account)"
                "\n\nThe stop is placed at OANDA with the order." % (
                    "Buy" if p["side"] == "long" else "Sell", "{:,}".format(int(float(p["units"]))), p["name"],
                    p["prec"], p["entry"], p["prec"], p["stop"], p["prec"], p["distance"],
                    p["risk"], p["currency"], p["risk_percent"]))
        if p["reduced"]:
            text += "\n\nSize reduced to stay within the margin limit."
        if self.cfg.live:
            typed = simpledialog.askstring("REAL MONEY", text + "\n\nREAL MONEY, account %s.\nType LIVE to send this order."
                                           % self.cfg.account, parent=self.root)
            if (typed or "").strip() != "LIVE":
                return
        elif not messagebox.askokcancel("Send this practice order?", text, parent=self.root):
            return
        self.enable(False)
        self.background(lambda: fx.send_trade(self.api, p), self.sent)

    def sent(self, result):
        self.enable(True)
        self.status.config(text="Filled at %s - stop is live at the broker." % result[1], foreground=GREEN)
        self.last_tick = 0.0

    def close(self):
        chosen = self.trades.selection()
        if not chosen:
            return messagebox.showinfo("Hermes FX", "Select a trade in the list first.")
        tid = chosen[0]
        pair = self.trades.set(tid, "pair")
        if not messagebox.askyesno("Close trade", "Close the %s trade now at market?" % pair, parent=self.root):
            return

        def work():
            self.api.close_trade(tid)
            fx.tick(self.api, self.cfg, say=lambda m: None)   # journal it straight away
        self.background(work, lambda _: self.status.config(text="%s closed." % pair, foreground=GREY))

    def toggle_forever(self):
        try:
            fx.cmd_install(remove=fx.watcher_installed())
        except Exception as e:
            messagebox.showerror("Hermes FX", str(e))


def main():
    if "run" in sys.argv[1:]:          # the built app doubles as the background watcher
        return fx.main(["run"])
    root = tk.Tk()
    try:
        ttk.Style().theme_use("aqua" if sys.platform == "darwin" else "clam")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
