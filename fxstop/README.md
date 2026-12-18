# fxstop

You pick the entry. It manages the exit.

A small trade manager for OANDA: one command opens a position sized to risk 1% of
the account, with a 3×ATR stop placed at the broker in the same order. A watcher
then trails that stop every minute until the market takes you out, or until an
optional take-profit you set is reached.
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

The **Hours** tab draws today's trading hours for every pair in Eastern time
(busiest, active, quiet, closed), and the line under Buy and Sell says where the
chosen pair stands right now and when it next picks up. Hours follow daylight
saving in New York, London and Sydney automatically. The confirmation warns you
when a pair is in its quiet hours.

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

## Styles and your own stop

`fx buy EUR_USD` uses the standard ("swing") settings. Two options change that per trade:

```bash
fx buy GBP_USD --style day                 # 15-minute ATR, 2x ATR first stop, 0.5% risk, checked every 15s
fx sell GBP_USD --stop 1.2900              # first stop at your price, e.g. just above resistance
fx buy GBP_USD --style day --stop 1.2740   # both
```

- **`--stop PRICE`** puts the first stop exactly there and sizes the trade so hitting it costs
  your risk percentage. It must be below the entry for a buy and above it for a sell. A stop
  tighter than one ATR is flagged: noise can reach it, and it means a bigger position.
- **`--style day`** is built in; change it in `[style.day]` in `config.ini`, or add your own
  `[style.name]` section. A style can override any `[risk]` or `[guards]` setting except the two
  account-wide limits (total open risk and the daily loss limit).
- Each trade is tagged at the broker with its style, so the watcher keeps trailing it with the
  right settings, and recovers that after a crash. The app has Style and Your stop boxes.
- The watcher polls as fast as the quickest style that has a trade open.
- **There is no automatic exit at the end of the day or before the weekend.** A day trade left
  open keeps trailing, with a weekend gap risk. Close it yourself, or ask for a timed exit.

## Support and resistance

The app detects support and resistance from the last 500 candles of the style's
timeframe: it marks swing highs and lows, groups those within about a third of an
ATR, and keeps the groups price has turned at twice or more (`levels.py`).

```bash
fx levels EUR_USD                 # list the detected levels
fx buy EUR_USD                    # asks where the first stop goes
fx buy EUR_USD --stop level       # just beyond the nearest support, no question
fx buy EUR_USD --stop atr         # the standard ATR stop, no question
fx buy EUR_USD --stop 1.0700      # your own price
```

Each time you buy or sell, in the app or on the command line, you choose the first stop:
just beyond a detected level (up to three are offered), the standard ATR distance, or a
price you type. A stop beyond a level sits `level_buffer_atr` (0.5) ATRs plus the spread
past it. The size always follows from the stop, so the risk percentage stays the same.
The app also shows the nearest resistance and support beside the pair.

The levels are found by rule from past prices. They are places to watch, not predictions,
and the detector has not been tested for whether trading them is profitable.

## Take-profit (optional)

After the stop, you're asked about a target:

```bash
fx buy EUR_USD                          # asks: none, a detected level, or a price
fx buy EUR_USD --target level           # just before the nearest resistance (support for a sell)
fx buy EUR_USD --target 1.0850          # your own price; the whole trade closes there
fx buy EUR_USD --target level --half    # half closes there, the rest keeps trailing
fx buy EUR_USD --target none            # no target, no question
```

- **None**: the trailing stop decides the exit. Best for breakouts.
- **Full**: the whole trade closes at the target. It is sent with the order and held at
  OANDA, like the stop. Suits buying support / selling resistance: aim for the other side.
- **Half**: when price reaches the target the watcher closes half and the rest keeps
  trailing. This one is held by the watcher, so it needs the app or `fx run` going.

A detected target sits `target_buffer_atr` (0.1) ATRs plus the spread before the level,
so it fills before price turns. The reward-to-risk ratio is shown before you confirm,
with a warning below 1 : 1. The journal records each trade's `style` and `exit_plan`
(trail / target / half), and `fx stats` and the Journal tab break results down by plan.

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
also shows the account id and makes you type `LIVE`. A practice token cannot
trade on the live host.

### Guards on every new trade

All in the `[guards]` section of `config.ini`. A refused trade tells you why.

| Guard | Default | Why |
|---|---|---|
| One trade per pair | always | No accidental doubles; no netting against a position you already hold |
| Total open risk | 3% | Five "1%" trades in correlated pairs are one 5% bet |
| Daily loss limit | 3R | Stops revenge trading; resets at midnight UTC |
| Spread check | 10% of stop distance | Rollover and news spreads make a bad entry |
| Slippage limit | 10% of stop distance | The order is cancelled rather than filled far from the quote |
| Margin limit | 50% of free margin | The trade is shrunk, and says so, rather than strain the account |
| Friday cutoff | 20:00 UTC | No new exposure right before the weekend gap |
| Risk per trade | max 2% live | Catches a typo in the config |

### Recovery

Every trade is tagged at OANDA with its original stop. If the local `state.json`
is lost, or you move to another computer, the watcher finds tagged trades and
takes them over. A crash between a fill and saving to disk is covered the same way.

## What it cannot protect you from

- **Gaps.** A stop is not a guarantee. Over a weekend or a news release the fill
  can be far beyond the stop, so a loss can exceed 1R. Nothing in software fixes
  this; smaller size and fewer weekend positions do.
- **Spread spikes.** OANDA triggers a long's stop on the bid. Around 5pm New York
  the spread widens and can hit a tight trailed stop without the market moving.
- **The watcher being down.** The last stop stays at OANDA, but nothing tells you
  the trailing has stopped. Check `fx status` (it shows the last pass).
- **Demo is kinder than live.** Practice fills have no slippage and no queue.
  Start live at a fraction of the risk (0.25%) and compare the journal.
- **Costs.** The journal's `r_net` column and the stats include overnight
  financing; `r` is by price only. Commission, if your account type has it, is not included.
- **The token.** It sits in plain text in `config.ini` and allows trading on the
  account. Keep the file private and revoke the token if it is ever exposed.

## Things to know

- `fx install` uses a launchd agent, which runs while you are logged in: turn on
  automatic login on the Mac mini so it survives a reboot.
- It manages only trades opened through `fx`. Others on the account are left
  alone, though they count toward the open-risk limit if they have a stop.
- Run the watcher on one computer only. Two watchers won't fight over stops, but
  each keeps its own journal.

## Tests

```bash
python3 -m pytest fxstop
```

These run against a fake broker. Nothing here has been run against a real OANDA
account yet: do a `--dry` and a small practice trade first.
