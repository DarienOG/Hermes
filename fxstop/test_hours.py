import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import hours  # noqa: E402


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def test_winter_evening_is_the_asian_session():
    t = utc(2026, 12, 18, 0, 45)                       # Thursday 7:45pm ET
    assert hours.clock(t) == "7:45pm"
    assert hours.open_sessions(t) == {"Sydney", "Tokyo"}
    assert hours.status("EUR_USD", t) == "quiet"
    assert hours.status("AUD_JPY", t) == "best"
    s, text = hours.describe("EUR_USD", t)
    assert text == "EUR/USD is quiet now, with smaller moves. Picks up at 3:00am (in 7h 15m), busiest from 8:00am."


def test_overlap_is_eight_to_noon_eastern_in_winter_and_summer():
    assert hours.windows("EUR_USD", utc(2026, 12, 18)) == ["8:00am\u201312:00pm"]
    assert hours.windows("EUR_USD", utc(2026, 7, 15)) == ["8:00am\u201312:00pm"]
    assert hours.status("EUR_USD", utc(2026, 12, 16, 14, 0)) == "best"


def test_asian_overlap_wraps_past_midnight_in_summer():
    assert hours.windows("AUD_JPY", utc(2026, 12, 16)) == ["3:00am\u20134:00am", "7:00pm\u201312:00am"]
    assert hours.windows("AUD_JPY", utc(2026, 7, 15)) == ["3:00am\u20135:00am", "8:00pm\u20132:00am"]


def test_weekend():
    assert hours.status("EUR_USD", utc(2026, 12, 18, 22, 30)) == "closed"      # Friday 5:30pm ET
    assert hours.status("EUR_USD", utc(2026, 12, 19, 15, 0)) == "closed"      # Saturday
    assert hours.status("AUD_JPY", utc(2026, 12, 20, 23, 0)) == "active"      # Sunday 6pm ET: Sydney only
    assert hours.status("AUD_JPY", utc(2026, 12, 21, 0, 30)) == "best"        # 7:30pm: Tokyo joins
    s, text = hours.describe("EUR_USD", utc(2026, 12, 19, 15, 0))
    assert s == "closed" and text.startswith("Market closed. It reopens Sun 5:00pm")


def test_busiest_until():
    assert hours.describe("GBP_USD", utc(2026, 12, 16, 15, 0))[1] == "GBP/USD is in its busiest hours, until 12:00pm."


def test_session_hours_in_eastern_time():
    assert dict(hours.session_hours(utc(2026, 12, 18))) == {
        "Sydney": "3:00pm\u201312:00am", "Tokyo": "7:00pm\u20134:00am",
        "London": "3:00am\u201312:00pm", "New York": "8:00am\u20135:00pm"}
    assert hours.utc_hour_in_et(20, utc(2026, 12, 18)) == "3:00pm"
    assert hours.utc_hour_in_et(20, utc(2026, 7, 15)) == "4:00pm"


def test_every_app_pair_has_hours():
    import importlib
    app_pairs = ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD", "USD_CHF", "NZD_USD",
                 "EUR_JPY", "GBP_JPY", "EUR_GBP", "AUD_JPY", "EUR_AUD", "XAU_USD"]
    assert set(app_pairs) <= set(hours.PAIRS)
    for p in app_pairs:
        assert hours.windows(p, utc(2026, 12, 18))
