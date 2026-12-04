"""Market Profile tests with synthetic 1-minute NIFTY spot candles.
Run:  python -m pytest tests/test_market_profile.py -q      (or: python tests/test_market_profile.py)"""
import os
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import market_profile as MP                                         # noqa: E402
from triggers import Basis, Snapshot, Strategies, TriggerConfig, TriggerEngine   # noqa: E402

DAY = date(2026, 12, 2)
S = MP.ProfileSettings()


def at(day, minute):
    return datetime.combine(day, datetime.min.time()).replace(hour=9, minute=15) + timedelta(minutes=minute)


def walk(day, legs, wiggle=2.0):
    """legs = [(minutes, from_price, to_price, half_range)] -> 1-min candles following straight lines."""
    out, m = [], 0
    for n, a, b, half in legs:
        for i in range(n):
            mid = a + (b - a) * (i + 0.5) / n
            off = half * (1 if (m // 3) % 2 else -1) * 0.8          # zig-zag inside +/- half
            c = mid + off
            out.append(MP.Candle(at(day, m), c - off / 2, max(c, mid) + wiggle, min(c, mid) - wiggle, c))
            m += 1
    return out


def balanced_day(day, centre=25900.0, half=20.0):
    return walk(day, [(375, centre, centre, half)])


def history(n=5, half=20.0):
    out, d = {}, DAY
    while len(out) < n:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            out[d] = balanced_day(d, 25850.0, half)
    return out


def make(candles, hist=None, last=None):
    mp = MP.MarketProfile(S, note=lambda *_: None)
    mp.set_history(hist or {})
    mp.day = DAY
    mp.backfill(candles)
    mp.last_spot = last if last is not None else candles[-1].c
    mp.now = candles[-1].t + timedelta(minutes=1)
    return mp


# (a) trend-up day ------------------------------------------------------------------------------------
def test_trend_up_day():
    # IB 09:15-10:15 rotates 25,900-25,940; then one-way rally to ~26,060 and closes near the high
    legs = [(60, 25920, 25920, 18)] + [(30, 25935 + 13 * k, 25948 + 13 * k, 4) for k in range(10)] + [(15, 26065, 26068, 2)]
    cs = walk(DAY, legs)
    mp = make(cs, history(half=20.0))
    a = mp.analysis()
    t = a["today"]
    ext = t.ext_up / t.ib_range
    assert ext >= 1.0, ext
    assert a["day_type"]["label"] == "TREND UP", a["day_type"]
    assert a["day_type"]["reason"].startswith("Trend up: IB broken at 10:")
    assert not a["day_type"]["provisional"]
    assert "IB high" in [l["name"] for l in mp.profile_levels()]


# (b) balanced day ------------------------------------------------------------------------------------
def test_balanced_day():
    mp = make(balanced_day(DAY, 25900, 20), history(half=20.0))
    lab = mp.analysis()["day_type"]["label"]
    assert lab in ("NORMAL", "NON-TREND"), lab
    narrow = make(balanced_day(DAY, 25900, 6), history(half=25.0))           # narrow IB vs a wide average
    assert narrow.analysis()["day_type"]["label"] == "NON-TREND"


# (c) known TPO set -> exact POC / VAH / VAL ------------------------------------------------------------
def test_known_tpo_set():
    # row counts for rows 0..6 (25,900 .. 25,930, 5-pt rows) = 1, 2, 4, 6, 3, 2, 1  (19 TPOs, 70% = 13.3)
    # POC = row 3 (25,915). Pairs: below (rows 2,1) = 6 > above (4,5) = 5 -> VAL 25,905; then above (5) > below (1)
    # -> VAH 25,925. Inside = 6 + 6 + 5 = 17 >= 13.3.
    spans = [(0, 6), (1, 5), (2, 4), (2, 3), (3, 3), (3, 3)]                # one period (letter) per span
    cs = [MP.Candle(at(DAY, 30 * k), 25900 + lo * 5 + 1, 25900 + hi * 5 + 1, 25900 + lo * 5 + 1, 25900 + hi * 5 + 1)
          for k, (lo, hi) in enumerate(spans)]
    p = MP.analyse_day(cs, S)
    assert [len(p.rows[i]) for i in sorted(p.rows)] == [1, 2, 4, 6, 3, 2, 1]
    assert p.rows[5180 + 3] == "ABCDEF"
    assert (p.poc, p.vah, p.val) == (25915.0, 25925.0, 25905.0)


def test_poc_tie_goes_to_middle():
    counts = {0: 3, 1: 1, 2: 1, 3: 1, 4: 3, 5: 1, 6: 1, 7: 1, 8: 1, 9: 1, 10: 3}
    assert MP.find_poc(counts, 5.0) == 4                                   # rows 0, 4, 10 tie; 4 is nearest the middle
    assert MP.find_poc({0: 3, 5: 3, 10: 3, 1: 1, 9: 1}, 5.0) == 5


# (d) single prints, poor high, tail ------------------------------------------------------------------
def test_single_prints_and_poor_high():
    spans = [(0, 3), (0, 3), (4, 8), (9, 12), (9, 12)]                    # C alone on rows 4-8; D+E share the top
    cs = [MP.Candle(at(DAY, 30 * k), 25900 + lo * 5 + 1, 25900 + hi * 5 + 1, 25900 + lo * 5 + 1, 25900 + hi * 5 + 1)
          for k, (lo, hi) in enumerate(spans)]
    p = MP.analyse_day(cs, S)
    assert p.single_prints == [{"low": 25920.0, "high": 25940.0, "letter": "C", "rows": 5}]
    assert p.poor_high and p.poor_low
    assert p.tail_top is None


def test_tail_at_high():
    spans = [(0, 3), (0, 6)]                                               # B alone on rows 4-6 at the high
    cs = [MP.Candle(at(DAY, 30 * k), 25900 + lo * 5 + 1, 25900 + hi * 5 + 1, 25900 + lo * 5 + 1, 25900 + hi * 5 + 1)
          for k, (lo, hi) in enumerate(spans)]
    p = MP.analyse_day(cs, S)
    assert p.tail_top == {"low": 25920.0, "high": 25930.0, "letter": "B", "rows": 3}
    assert not p.poor_high and p.single_prints == []


# (e) basis conversion ---------------------------------------------------------------------------------
def test_basis_conversion():
    b = Basis(TriggerConfig())
    b.update(spot=25_830.0, fut=25_950.0)                                  # basis +120
    assert b.to_fut(25_950) == 26_070
    snap = Snapshot(now=at(DAY, 120), fut=25_950, spot=25_830, bars=[],
                    profile_levels=[{"name": "TPO VAH", "spot": 25_950.0, "kind": "resistance"}])
    lv = [l for l in Strategies(TriggerConfig()).levels(snap, b) if l.name == "TPO VAH"][0]
    assert (lv.spot, lv.fut) == (25_950.0, 26_070.0)
    mp = make(balanced_day(DAY))
    for l in mp.to_state(120.0, 25_900.0)["levels"]:
        assert abs(l["fut"] - (l["spot"] + 120.0)) < 0.11


def test_day_type_scoring():
    e = TriggerEngine(TriggerConfig(), journal_path=None)
    assert e._day_type_adj("S1 ORB breakout", "TREND UP") == 10
    assert e._day_type_adj("S3 Failed breakout", "TREND UP") == -10
    assert e._day_type_adj("S3 Failed breakout", "NON-TREND") == 10
    assert e._day_type_adj("S1 ORB breakout", "NEUTRAL CENTRE") == -10
    assert e._day_type_adj("S1 ORB breakout", "NORMAL VARIATION UP") == 0
    assert e._day_type_adj("S5 VWAP reclaim/loss", "TREND UP") == 0


def test_live_ticks_build_minutes_and_letters():
    mp = MP.MarketProfile(S, note=lambda *_: None)
    t = at(DAY, 0)
    closed = 0
    for i in range(375 * 4):                                                # 15-second ticks for the whole day
        closed += mp.on_tick(t + timedelta(seconds=15 * i), 25900 + 30 * ((i // 120) % 3))
    mp.on_tick(at(DAY, 375), 25900)                                         # 15:30 closes the last minute
    assert len(mp.candles) == 375
    st = mp.to_state(115.0)
    assert st["today"]["letters"][0].startswith("A 09:15") and st["today"]["letters"][-1].startswith("M 15:15")


def test_open_types():
    drive = MP.open_type(walk(DAY, [(30, 25900, 26010, 2)]), now=at(DAY, 31))
    assert (drive["type"], drive["direction"]) == ("OPEN DRIVE", "up"), drive
    test_drive = MP.open_type(walk(DAY, [(8, 25900, 25865, 1), (22, 25865, 25960, 1)]), now=at(DAY, 31))
    assert (test_drive["type"], test_drive["direction"]) == ("OPEN TEST DRIVE", "up"), test_drive
    orr = MP.open_type(walk(DAY, [(8, 25900, 25940, 1), (22, 25940, 25880, 1), (1, 25888, 25888, 1)]), now=at(DAY, 31))
    assert orr["type"] in ("OPEN REJECTION REVERSE", "OPEN TEST DRIVE"), orr
    auction = MP.open_type(walk(DAY, [(30, 25900, 25900, 15)]), now=at(DAY, 31))
    assert auction["type"] == "OPEN AUCTION", auction
    assert MP.open_type(walk(DAY, [(10, 25900, 25950, 2)]), now=at(DAY, 10))["type"] == "PENDING"


def test_s11_ib_breakout():
    from triggers import Bar
    b = Basis(TriggerConfig())
    b.update(spot=25_900.0, fut=26_020.0)                                   # basis +120
    t0 = at(DAY, 0)
    bars = [Bar(t0 + timedelta(minutes=5 * i), 26000, 26010, 25990, 26005, 1000, 50, 0) for i in range(13)]
    bars.append(Bar(t0 + timedelta(minutes=65), 26038, 26072, 26036, 26070, 3000, 1200, 0))   # 10:20 breakout
    snap = Snapshot(now=t0 + timedelta(minutes=70), fut=26070, spot=25950, bars=bars,
                    profile_levels=[{"name": "IB high", "spot": 25_920.0, "kind": "resistance"},   # fut 26,040
                                    {"name": "IB low", "spot": 25_860.0, "kind": "support"}])
    st = Strategies(TriggerConfig())
    d = st.s11_ib_breakout(snap, b, st.levels(snap, b))
    assert d and d[0] == "LONG" and abs(d[1] - (26036 - 8)) < 1e-9, d
    assert st.s11_ib_breakout(Snapshot(now=snap.now, fut=26070, spot=25950, bars=bars), b, []) is None


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
    print("OK: market profile tests passed")
