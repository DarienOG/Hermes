"""Forex trading hours in Eastern time, for the pairs the app offers.

Each session is defined in its own city's business hours, so daylight saving
in New York, London and Sydney is handled by the time zone database and the
Eastern-time windows shift on their own when the clocks change.
"""
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo

    def _zone(name):
        return ZoneInfo(name)
    _zone("America/New_York")
except Exception:                       # no time zone database: fixed winter offsets
    _FIXED = {"America/New_York": -5, "Europe/London": 0, "Asia/Tokyo": 9, "Australia/Sydney": 11}

    def _zone(name):
        return timezone(timedelta(hours=_FIXED[name]))

ET = _zone("America/New_York")
SY, TK, LN, NY = "Sydney", "Tokyo", "London", "New York"
SESSIONS = ((SY, "Australia/Sydney", 7, 16), (TK, "Asia/Tokyo", 9, 18),
            (LN, "Europe/London", 8, 17), (NY, "America/New_York", 8, 17))
_ZONES = {name: _zone(zone) for name, zone, _, _ in SESSIONS}

# pair -> (sessions it is active in, session combinations that are its busiest, note)
PAIRS = {
    "EUR_USD": ((LN, NY), ((LN, NY),),
                "The most traded pair, with the tightest spread. Slow and range-bound in the Asian evening."),
    "GBP_USD": ((LN, NY), ((LN, NY),),
                "Big moves at the London open and in the overlap. UK data comes out at 2am."),
    "USD_JPY": ((TK, LN, NY), ((TK, LN), (LN, NY)),
                "Trades in all three sessions. Japanese data comes out at 6:50pm."),
    "AUD_USD": ((SY, TK, LN, NY), ((SY, TK), (LN, NY)),
                "Active in the Asian evening, when Australian data comes out, and again in the overlap."),
    "USD_CAD": ((LN, NY), ((LN, NY),),
                "A New York pair: Canadian and US data at 8:30am, and it follows the oil price."),
    "USD_CHF": ((LN, NY), ((LN, NY),),
                "Moves mostly in European and US hours, often as a mirror image of EUR/USD."),
    "NZD_USD": ((SY, TK, LN, NY), ((SY, TK), (LN, NY)),
                "Like AUD/USD but thinner, so spreads are wider. New Zealand data comes out around 4:45pm."),
    "EUR_JPY": ((TK, LN, NY), ((TK, LN), (LN, NY)),
                "Moves with risk appetite. Busiest from the London open through the overlap."),
    "GBP_JPY": ((TK, LN, NY), ((TK, LN), (LN, NY)),
                "One of the most volatile pairs: a large ATR means wide stops and small positions."),
    "EUR_GBP": ((LN,), ((LN,),),
                "Only really moves in London hours. Tends to range, which suits support and resistance trading."),
    "AUD_JPY": ((SY, TK, LN), ((SY, TK), (TK, LN)),
                "The Asian-session pair. Moves with risk appetite."),
    "EUR_AUD": ((SY, TK, LN), ((TK, LN),),
                "Moves most when Asia hands over to Europe."),
    "XAU_USD": ((LN, NY), ((LN, NY),),
                "Gold. Very sensitive to US data at 8:30am and Federal Reserve decisions at 2pm."),
}
DEFAULT = ((LN, NY), ((LN, NY),), "")
STATUS_WORDS = {"best": "busiest", "active": "active", "quiet": "quiet", "closed": "closed"}


def market_open(t):
    """Forex trades from Sunday 5pm to Friday 5pm, New York time."""
    e = t.astimezone(ET)
    if e.weekday() == 5:
        return False
    if e.weekday() == 6:
        return e.hour >= 17
    if e.weekday() == 4:
        return e.hour < 17
    return True


def open_sessions(t):
    if not market_open(t):
        return set()
    names = set()
    for name, _, start, end in SESSIONS:
        local = t.astimezone(_ZONES[name])
        if local.weekday() < 5 and start <= local.hour < end:
            names.add(name)
    return names


def status(pair, t):
    """'closed', 'quiet', 'active' or 'best' for this pair at time t."""
    if not market_open(t):
        return "closed"
    active, best, _ = PAIRS.get(pair, DEFAULT)
    now = open_sessions(t)
    if any(set(combo) <= now for combo in best):
        return "best"
    return "active" if now & set(active) else "quiet"


def next_time(pair, t, wanted, days=8):
    """The first 5-minute mark after t at which wanted(status) is true, or None."""
    probe = t - timedelta(minutes=t.minute % 5, seconds=t.second, microseconds=t.microsecond)
    for _ in range(days * 288):
        probe += timedelta(minutes=5)
        if wanted(status(pair, probe)):
            return probe
    return None


def clock(t):
    e = t.astimezone(ET)
    return "%d:%02d%s" % (e.hour % 12 or 12, e.minute, "am" if e.hour < 12 else "pm")


def when(t, later):
    if later is None:
        return "later"
    if later - t > timedelta(hours=18):
        return later.astimezone(ET).strftime("%a ") + clock(later)
    return clock(later)


def until(t, later):
    if later is None:
        return "-"
    mins = int((later - t).total_seconds() // 60)
    d, h, m = mins // 1440, mins % 1440 // 60, mins % 60
    return "%dd %dh" % (d, h) if d else "%dh %02dm" % (h, m) if h else "%dm" % m


def sessions_text(t):
    if not market_open(t):
        return "market closed"
    now = [name for name, _, _, _ in SESSIONS if name in open_sessions(t)]
    if not now:
        return "between sessions"
    return (", ".join(now[:-1]) + " and " + now[-1] if len(now) > 1 else now[0]) + " open"


def describe(pair, t):
    """(status, one sentence for the order ticket)."""
    s = status(pair, t)
    name = pair.replace("_", "/")
    if s == "closed":
        o = next_time(pair, t, lambda x: x != "closed")
        return s, "Market closed. It reopens %s (in %s)." % (when(t, o), until(t, o))
    if s == "best":
        end = next_time(pair, t, lambda x: x != "best")
        return s, "%s is in its busiest hours, until %s." % (name, when(t, end))
    best = next_time(pair, t, lambda x: x == "best")
    if s == "active":
        return s, "%s is active. Busiest from %s (in %s)." % (name, when(t, best), until(t, best))
    up = next_time(pair, t, lambda x: x in ("active", "best"))
    text = "%s is quiet now, with smaller moves. Picks up at %s (in %s)" % (name, when(t, up), until(t, up))
    if best and best != up:
        text += ", busiest from %s" % when(t, best)
    return s, text + "."


def timeline(pair, day_start, slots=96):
    """Status for each slot of one Eastern-time day, starting at midnight."""
    step = timedelta(minutes=1440 // slots)
    return [status(pair, day_start + i * step) for i in range(slots)]


def _weekday_start(t):
    """Midnight ET of a mid-week day near t, for describing a normal day."""
    e = t.astimezone(ET).replace(hour=0, minute=0, second=0, microsecond=0)
    return e + timedelta(days=(2 - e.weekday()) % 7)        # the coming Wednesday


def _ranges(flags, label_of):
    runs, start = [], None
    for i, on in enumerate(flags + [False]):
        if on and start is None:
            start = i
        elif not on and start is not None:
            runs.append([start, i])
            start = None
    if len(runs) > 1 and runs[0][0] == 0 and runs[-1][1] == len(flags):   # wraps past midnight
        runs[-1][1] += runs.pop(0)[1]
    if runs == [[0, len(flags)]]:
        return ["all day"]
    return ["%s\u2013%s" % (label_of(a), label_of(b)) for a, b in runs]


def windows(pair, t, kind="best"):
    """The pair's daily windows of one kind in Eastern time, e.g. ['8:00am-12:00pm']."""
    day = _weekday_start(t)
    slots = timeline(pair, day)
    wanted = {"best": ("best",), "active": ("best", "active")}[kind]
    return _ranges([s in wanted for s in slots], lambda i: clock(day + timedelta(minutes=15 * (i % 96))))


def session_hours(t):
    """[(session, '3:00am-12:00pm')] in Eastern time for a normal weekday near t."""
    day = _weekday_start(t)
    out = []
    for name, _, start, end in SESSIONS:
        local_day = day.astimezone(_ZONES[name]).date() + timedelta(days=1 if name in (SY, TK) else 0)
        a = datetime(local_day.year, local_day.month, local_day.day, start, tzinfo=_ZONES[name])
        b = datetime(local_day.year, local_day.month, local_day.day, end, tzinfo=_ZONES[name])
        out.append((name, "%s\u2013%s" % (clock(a), clock(b))))
    return out


def utc_hour_in_et(hour, t):
    """A UTC hour on the coming Friday, shown in Eastern time."""
    day = _weekday_start(t) + timedelta(days=2)
    utc = datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc)
    return clock(utc)
