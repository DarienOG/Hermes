"""Support and resistance detection from price candles.

A level is a price the market has turned at more than once. The method:

1. Find swing points: a candle whose high (or low) is the extreme of the
   `wing` candles on each side of it.
2. Group swing points that sit within a fraction of an ATR of each other.
   Highs and lows are grouped together, because old resistance often becomes
   support once price is above it, and the other way round.
3. Keep the groups with at least `min_touches` swing points.

Whether a level is support or resistance depends only on where price is now:
below the price it is support, above it is resistance.
"""


def swing_points(candles, wing=5):
    """[(index, price)] of swing highs and swing lows. `candles` is [(high, low, close)]."""
    points = []
    for i in range(wing, len(candles) - wing):
        highs = [c[0] for c in candles[i - wing:i + wing + 1]]
        lows = [c[1] for c in candles[i - wing:i + wing + 1]]
        if highs.index(max(highs)) == wing:          # the first candle to reach the extreme
            points.append((i, candles[i][0]))
        if lows.index(min(lows)) == wing:
            points.append((i, candles[i][1]))
    return points


def detect(candles, atr, wing=5, tolerance=0.35, min_touches=2):
    """Levels as dicts {price, touches, age}, lowest price first.

    `tolerance` is how close two turns must be to count as the same level, in
    ATRs. `age` is how many candles ago the level was last touched.
    """
    groups = []
    for index, price in sorted(swing_points(candles, wing), key=lambda p: p[1]):
        if groups and price - groups[-1]["sum"] / groups[-1]["touches"] <= tolerance * atr:
            g = groups[-1]
            g["sum"], g["touches"], g["last"] = g["sum"] + price, g["touches"] + 1, max(g["last"], index)
        else:
            groups.append({"sum": price, "touches": 1, "last": index})
    newest = len(candles) - 1
    return [{"price": g["sum"] / g["touches"], "touches": g["touches"], "age": newest - g["last"]}
            for g in groups if g["touches"] >= min_touches]


def nearest(found, price):
    """(support, resistance): the closest level below and above `price`; either may be None."""
    below = [lv for lv in found if lv["price"] < price]
    above = [lv for lv in found if lv["price"] > price]
    return (below[-1] if below else None), (above[0] if above else None)
