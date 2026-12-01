"""Replay test: a synthetic 5-min futures day shaped like 1 Dec 2026 (basis ~ +120).
Run:  python test_triggers.py"""
import math
from datetime import datetime, timedelta, time
from triggers import (TriggerEngine, TriggerConfig, Snapshot, Bar, ChainContext, OptionQuote)

BASIS = 120.0
D = datetime(2026, 12, 2)          # a non-expiry Wednesday

def ncdf(x): return 0.5 * (1 + math.erf(x / math.sqrt(2)))
def bs(S, K, t, v, kind):
    d1 = (math.log(S / K) + 0.5 * v * v * t) / (v * math.sqrt(t)); d2 = d1 - v * math.sqrt(t)
    if kind == "CE": return S * ncdf(d1) - K * ncdf(d2), ncdf(d1)
    return K * ncdf(-d2) - S * ncdf(-d1), ncdf(d1) - 1

def chain(spot, now, call_oi_chg=+5e5, put_oi_chg=+5e5, shift=0.0):
    t = (6 * 24 * 60 + (datetime.combine(now.date(), time(15, 30)) - now).seconds / 60) / (365 * 24 * 60)
    q = {}
    for k in range(int(spot // 50 * 50) - 300, int(spot // 50 * 50) + 350, 50):
        for s in ("CE", "PE"):
            px, dl = bs(spot, k, t, 0.13, s)
            th = -spot * 0.13 * math.exp(-0.5 * ((math.log(spot / k)) / (0.13 * math.sqrt(t))) ** 2) / (2 * math.sqrt(2 * math.pi * t)) / 365
            q[(k, s)] = OptionQuote(k, s, round(px, 2), round(px - 0.3, 2), round(px + 0.3, 2), dl, th, 13.0,
                                    1e7, call_oi_chg if s == "CE" else put_oi_chg)
    return ChainContext(spot=spot, call_wall=26000, put_wall=25900, max_pain=25950, pcr=0.85,
                        pcr_chg_15m=shift / 1e7, oi_shift_15m=shift, is_expiry=False, quotes=q)

# 5-min path (futures): (open, high, low, close, volume, delta)
path = []
def seg(n, start, end, vol=40000, dshare=0.0, wick=6):
    for i in range(n):
        o = start + (end - start) * i / n; c = start + (end - start) * (i + 1) / n
        path.append((o, max(o, c) + wick, min(o, c) - wick, c, vol, dshare * vol))
seg(3, 26060, 26075, 50000, 0.05, 12)                   # 09:15-09:30 opening range ~26,048-26,087
path.append((26075, 26112, 26072, 26108, 95000, 0.35 * 95000))   # 09:30 strong ORB breakout
seg(5, 26108, 26118, 45000, 0.05)                       # drift up toward the call wall (26,000 spot -> 26,120 fut)
seg(8, 26118, 26050, 50000, -0.15)                      # fades
seg(10, 26050, 25990, 60000, -0.25)                     # sell-off to the day low
seg(6, 25990, 26020, 35000, 0.05, 4)                    # base
seg(4, 26020, 26100, 70000, 0.30)                       # rally
path.append((26100, 26132, 26098, 26126, 90000, 0.25 * 90000))   # pokes the call wall (26,120)
path.append((26126, 26128, 26070, 26076, 100000, -0.35 * 100000))  # REJECTION back below -> S3
seg(6, 26076, 26025, 55000, -0.2)                       # falls to VWAP area
seg(25, 26025, 26050, 30000, 0.0, 10)                   # afternoon range

def run():
    eng = TriggerEngine(TriggerConfig(), journal_path="test_journal.jsonl",
                        on_signal=lambda ev, s: print(f"   >> {ev:<7} {s.strategy:<22} {s.status:<8} {s.exit_reason or ''}"))
    bars, cvd, pv, vv = [], 0.0, 0.0, 0.0
    t0 = datetime.combine(D, time(9, 15))
    for i, (o, h, l, c, v, dl) in enumerate(path):
        bt = t0 + timedelta(minutes=5 * i)
        # intra-bar ticks: open -> high/low -> close (lets the engine manage stops/targets)
        for k, px in enumerate((o, (o + h) / 2, h, l, c) if c >= o else (o, (o + l) / 2, l, h, c)):
            now = bt + timedelta(seconds=60 * k + 30)
            snap = Snapshot(now=now, fut=px, spot=px - BASIS, bars=list(bars),
                            vwap=(pv / vv) if vv else None, chain=chain(px - BASIS, now, shift=dl * 30))
            eng.on_snapshot(snap)
        cvd += dl; pv += c * v; vv += v
        bars.append(Bar(bt, o, h, l, c, v, dl, cvd))
        now = bt + timedelta(minutes=5)
        vwap = pv / vv
        snap = Snapshot(now=now, fut=c, spot=c - BASIS, bars=list(bars), vwap=vwap, poc=26050, vah=26070, val=26000,
                        prev_high=26140, prev_low=25960, prev_vah=26090, prev_val=26010,
                        fut_expiry=datetime(2026, 12, 29, 15, 30), chain=chain(c - BASIS, now, shift=dl * 30,
                        call_oi_chg=+5e5))
        new = eng.on_snapshot(snap)
        for s in new:
            print(f"{now:%H:%M} {s.strategy:<22} {s.direction:<5} fut {s.fut_entry:,.0f} SL {s.fut_stop:,.0f} T1 {s.fut_t1:,.0f}"
                  f" | spot {s.spot_entry:,.0f} | basis {s.basis:+.0f} | {s.option} entry {s.opt_entry} SL {s.opt_sl} "
                  f"T1 {s.opt_t1} | score {s.score} | {s.status} {s.exit_reason or ''}")
            for r in s.reasons[:3]:
                print("      -", r)
    print("\nLevels at the close (futures and spot):")
    for row in eng.levels_table(snap)[:8]:
        print("  ", row)
    print("\nTRADE CARDS:")
    for s in eng.signals:
        print(eng.trade_card(s)); print()
    print("\nToday's journal:")
    for s in eng.signals:
        print(f"  {s.created:%H:%M} {s.strategy:<22} {s.direction:<5} {s.status:<8} exit {s.exit_reason or '-'} "
              f"result {s.result_points} pts, est. option exit {s.est_opt_exit} (entry {s.opt_entry})")
    assert any(s.strategy.startswith("S1") for s in eng.signals), "ORB should fire"
    assert any(s.strategy.startswith("S3") for s in eng.signals), "failed breakout should fire"
    print("\nOK: replay finished, S1 and S3 fired.")

if __name__ == "__main__":
    run()
