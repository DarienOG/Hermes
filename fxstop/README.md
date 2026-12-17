# fxstop

You pick the entry. It manages the exit.

A small trade manager for OANDA: one command opens a position sized to risk 1% of
the account, with a 3×ATR stop placed at the broker in the same order. A watcher
then trails that stop every minute until the market takes you out. No take-profit.
It does not pick trades.

One file, standard library only, Python 3.8+.

## The app (no commands)

`fx_app.py` is a window over the same engine: pick a pair, press Buy or Sell,
check the plan, confirm. It lists open trades with their stops, has a Close
button and a Journal tab, and takes your token in a Settings dialog.

```bash
python3 fx_app.py        # run it directly
./build_app.sh           # or, on the Mac, build a double-clickable "Hermes FX.app"
```

The build needs Python from python.org (Apple's bundled Python has an outdated
window toolkit). The built app keeps its settings and journal in
`~/Library/Application Support/fxstop`.

While the window is open it trails the stops itself. Press **Keep running 24/7**
and a background watcher takes over, so the window can be closed.

## Setup

```bash
cd fxstop
cp config.example.ini config.ini     # add your OANDA practice token + account id
python3 fx.py buy EUR_USD --dry      # shows the plan, sends nothing
python3 fx.py install                # Mac: run the watcher 24/7
```

Optional: `alias fx="python3 /path/to/fxstop/fx.py"`.

## Use

| Command | What it does |
|---|---|
| `fx buy EUR_USD` / `fx sell EUR_USD` | Open a trade with its stop attached |
| `fx status` | Open trades, current R, and the worst case if the stop is hit now |
| `fx close EUR_USD` | Exit early (still journaled) |
| `fx stats` | Win rate, expectancy and total, all in R |
| `fx run` | The watcher, in the foreground |
| `fx install` / `fx uninstall` | Mac: start the watcher at login, restart it if it dies, keep the Mac awake |

## How the stop works

- **Initial stop**: 3 × ATR(14, H1) from the entry price. Size = 1% of NAV ÷ that
  distance (converted to account currency). The spread is inside the risk.
- **Trail**: the stop hangs `k × ATR` behind the best price since entry. `k` is 3.0
  at entry and shrinks 0.5 per R of peak profit, down to 1.0 (so 2.0 at +2R, 1.0
  from +4R). The stop only ever moves in your favour.
- **At the broker**: every stop is a real OANDA order. If the Mac or the internet
  dies, the last stop stays in force; it just stops trailing until the watcher is
  back, and then it catches up from candle history.
- If a stop order goes missing at the broker, the watcher puts it back.

All numbers are in `config.ini`.

## Safety

Practice account unless `config.ini` says `live = true`. In live mode every entry
also makes you type `LIVE`. A practice token cannot trade on the live host.

## Things to know

- `fx install` uses a launchd agent, which runs while you are logged in: turn on
  automatic login on the Mac mini so it survives a reboot.
- It manages only trades opened through `fx`. Others on the account are left alone.
- A stop is not a guarantee: on a gap (weekend open, news) the fill can be worse
  than the stop price, so a loss can exceed 1R.
- If you already hold the opposite position in a pair, OANDA nets the order
  against it; `fx` reports this and manages nothing.
- `journal.csv` holds every closed trade. R is measured by price against the
  initial stop; the `pl` column is OANDA's realised P/L.

## Tests

```bash
python3 -m pytest fxstop
```

These run against a fake broker. Nothing here has been run against a real OANDA
account yet: do a `--dry` and a small practice trade first.
