"""Trade Triggers tests: the AUTOMATIC PAPER-TRADING TEST.
  * Replay of a synthetic 5-min futures day shaped like 1 Dec 2026 (basis ~ +120): S1 fires; S3 fires only when it
    is switched back on (it is disabled by default).
  * Lot sizing (lot size 65, ~Rs 50,000 a trade, buffer Rs 60,000, never skipped for size).
  * Daily limits (10 trades, Rs 5,00,000 capital) with shadow trades kept out of the day's P&L.
  * Exits: stop loss / target 1:2 / square-off 15:20 on the option BID; no T2, breakeven, trailing or time stop.
  * Charges, the daily report and data/daily_results.csv.
Run:  python test_triggers.py      (or: python -m pytest test_triggers.py)"""
import json
import math
import os
import tempfile
from datetime import datetime, timedelta, time
from triggers import (TriggerEngine, TriggerConfig, Snapshot, Bar, ChainContext, OptionQuote, position_size,
                      estimate_charges, inr)
import paper_results as PR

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

def run(disabled=("S3",)):
    eng = TriggerEngine(TriggerConfig(testing_mode=True, disabled_strategies=disabled), journal_path=None,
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
                  f" | {s.option} entry {s.opt_entry} SL {s.opt_sl} T1 {s.opt_t1} | {s.lots} lots Rs {inr(s.capital_used)}"
                  f" | score {s.score} | {s.status} {s.skip_reason or ''}")
    return eng, snap


def test_replay_s3_disabled_by_default():
    eng, _ = run()
    assert any(s.strategy.startswith("S1") for s in eng.signals), "ORB should fire"
    assert not any(s.strategy.startswith("S3") for s in eng.signals), "S3 is disabled by default"
    traded = [s for s in eng.signals if s.is_trade]
    assert traded and all(s.lots >= 1 and s.qty == s.lots * 65 and s.capital_used for s in traded)


def test_replay_s3_still_works_when_enabled():
    eng, snap = run(disabled=())
    print("\nLevels at the close (futures and spot):")
    for row in eng.levels_table(snap)[:6]:
        print("  ", row)
    print("\nTRADE CARDS:")
    for s in eng.signals[:3]:
        print(eng.trade_card(s)); print()
    assert any(s.strategy.startswith("S1") for s in eng.signals), "ORB should fire"
    assert any(s.strategy.startswith("S3") for s in eng.signals), "failed breakout should fire when enabled"
    print("OK: replay finished, S1 and S3 fired (S3 only when switched on).")


# ----------------------------------------------------------------------------------------------------------------
# Stub-strategy harness: full control over which strategy fires on which candle and over the option quote
# ----------------------------------------------------------------------------------------------------------------

def stub(direction, fire_at, risk=10.0):
    """A strategy that fires on the bars STARTING at the given times. Target room = 10R (always passes)."""
    times = {time(*map(int, x.split(":"))) for x in fire_at}
    sg = 1 if direction == "LONG" else -1

    def fn(s, basis, L):
        b = s.bars[-1]
        if b.t.time() in times:
            return direction, b.c - sg * risk, b.c + sg * 10 * risk, ["stub rule"]
        return None
    return fn


STRIKE = 25900


def flat_chain(spot, ask, bid=None, quote=True):
    """One strike each side, delta 0.55, no theta: entry = ask exactly; bid defaults to ask - 0.5."""
    q = {}
    if quote:
        for side, dl in (("CE", 0.55), ("PE", -0.55)):
            q[(STRIKE, side)] = OptionQuote(STRIKE, side, ask - 0.25, bid if bid is not None else ask - 0.5, ask,
                                            dl, 0.0, 13.0, 1e7, 0)
    else:                                      # a quote for another strike only (the trade's strike is missing)
        q[(STRIKE + 1000, "CE")] = OptionQuote(STRIKE + 1000, "CE", 5, 4.9, 5.1, 0.55, 0.0, 13.0, 1e7, 0)
    return ChainContext(spot=spot, call_wall=26500, put_wall=25500, max_pain=26000, pcr=1.0, quotes=q)


class Driver:
    def __init__(self, eng, prem=150.0):
        self.eng, self.bars, self.prem, self.bid = eng, [], prem, None

    def _snap(self, now, px, quote=True):
        return Snapshot(now=now, fut=px, spot=px - BASIS, bars=list(self.bars),
                        chain=flat_chain(px - BASIS, self.prem, self.bid, quote))

    def bar(self, hhmm, c=26000):
        """Close the 5-min bar starting at hhmm with close c (evaluates the strategies)."""
        t = datetime.combine(D, time(*map(int, hhmm.split(":"))))
        self.bars.append(Bar(t, c, c + 2, c - 2, c, 1000, 0, 0))
        return self.eng.on_snapshot(self._snap(t + timedelta(minutes=5), c))

    def tick(self, hhmm_ss, px=26000, bid=None, quote=True):
        """A price update between bars (manages open trades only). bid = the option bid now."""
        h, m, sec = map(int, hhmm_ss.split(":"))
        old = self.bid
        self.bid = bid
        self.eng.on_snapshot(self._snap(datetime.combine(D, time(h, m, sec)), px, quote))
        self.bid = old


def make(strats, prem=150.0, journal=None, results=None, **cfg_kw):
    cfg_kw.setdefault("testing_mode", True)
    eng = TriggerEngine(TriggerConfig(**cfg_kw), journal_path=journal, results_path=results)
    eng.strats.all = lambda: strats
    drv = Driver(eng, prem)
    drv.bar("09:15")                             # first candle (the engine needs 2 closed bars)
    return eng, drv


# ---------------------------------------------------------------------------------------------- sizing
def test_lot_sizing_lot_65():
    cfg = TriggerConfig()
    assert cfg.lot_size == 65
    cases = {150: (5, 48750, None), 180: (4, 46800, None), 250: (3, 48750, None), 800: (1, 52000, None),
             1000: (1, 65000, "1 lot above Rs 60,000 buffer")}
    for prem, (lots, cap, flag) in cases.items():
        got = position_size(prem, cfg)
        assert (got[0], got[2], got[3]) == (lots, cap, flag), (prem, got)
    assert inr(500000) == "5,00,000" and inr(48750) == "48,750" and inr(-1234567.5, 1) == "-12,34,567.5"


def test_never_skipped_for_size():
    for prem in (150, 1000, 2500):
        eng, d = make([("SA", stub("LONG", ["10:00"]))], prem=prem)
        sig = d.bar("10:00")[0]
        assert sig.status == "ACTIVE" and sig.lots >= 1 and sig.qty == sig.lots * 65
        assert sig.capital_used == sig.lots * prem * 65
        if prem * 65 > 60000:
            assert sig.lots == 1 and sig.size_flag == "1 lot above Rs 60,000 buffer"
            assert "1 lot above Rs 60,000 buffer" in eng.trade_card(sig)


# ---------------------------------------------------------------------------------------------- daily limits
def eleven(direction="LONG"):
    return [(f"S{i} stub", stub(direction, ["10:00"])) for i in range(1, 12)]


def test_eleventh_signal_skipped_by_trade_limit_and_shadowed():
    eng, d = make(eleven(), prem=150, disabled_strategies=())
    new = d.bar("10:00")
    taken = [s for s in new if s.status == "ACTIVE"]
    skipped = [s for s in new if s.status == "SKIPPED"]
    assert len(taken) == 10 and len(skipped) == 1
    sh = skipped[0]
    assert sh.skip_reason == "daily limit: 10 trades" and sh.shadow is True and sh in eng.shadow_trades
    assert eng.capital_used_today() == 10 * 48750


def test_capital_limit_and_shadow_kept_out_of_pnl():
    eng, d = make(eleven(), prem=150, disabled_strategies=(), max_trades_per_day=20)
    new = d.bar("10:00")
    sk = [s for s in new if s.status == "SKIPPED"]
    assert len(sk) == 1 and sk[0].shadow
    assert sk[0].skip_reason == "daily limit: capital Rs 4,87,500 of 5,00,000 used"
    target = new[0].opt_t1
    d.tick("10:06:00", 26100, bid=target + 1)        # every trade (and the shadow) reaches the target
    assert all(s.exit_reason == "TARGET 1:2" for s in new)
    rep = PR.day_report([s.to_json() for s in eng.signals], eng.cfg)
    real = [s for s in new if s.is_trade]
    assert rep["trades"] == 10 and rep["wins"] == 10
    assert abs(rep["net"] - sum(s.net_pnl for s in real)) < 0.01, "report net = sum of the real trades"
    assert abs(rep["shadow_net"] - sk[0].net_pnl) < 0.01 and sk[0].net_pnl > 0
    assert abs(rep["net"] - 10 * sk[0].net_pnl) < 0.05, "shadow result not included in the day's P&L"
    assert rep["skipped_by_limit"] == 1 and len(rep["shadow_table"]) == 1 and len(rep["trades_table"]) == 10


def test_no_loss_stop_no_cooldown_same_strategy_guard_kept():
    hm = lambda m: f"{m // 60:02d}:{m % 60:02d}"
    starts = list(range(9 * 60 + 20, 9 * 60 + 20 + 8 * 15, 15))       # 8 signals, each stopped out
    eng, d = make([("SA", stub("LONG", [hm(m) for m in starts]))])
    for m in starts:
        sig = d.bar(hm(m))[0]
        assert sig.status == "ACTIVE", sig.skip_reason
        d.tick(hm(m + 6) + ":00", bid=sig.opt_sl - 1)
        d.bar(hm(m + 5)); d.bar(hm(m + 10))
    assert eng.losses == 8 and all(s.exit_reason == "STOP LOSS" for s in eng.signals)
    eng, d = make([("SA", stub("LONG", ["10:00", "10:05"]))])
    d.bar("10:00"); d.bar("10:05")
    assert eng.signals[1].skip_reason == "same strategy already open" and not eng.signals[1].shadow


# ---------------------------------------------------------------------------------------------- exits
def test_target_first():
    eng, d = make([("SA", stub("LONG", ["10:00"], risk=20))], prem=150)
    g = d.bar("10:00")[0]
    R = g.opt_entry - g.opt_sl
    assert g.opt_entry == 150 and abs(g.opt_t1 - (150 + 2 * R)) < 0.01 and g.lots == 5 and g.qty == 325
    d.tick("10:06:00", bid=g.opt_t1 - 0.05)          # not yet
    assert g.status == "ACTIVE"
    d.tick("10:07:00", bid=g.opt_t1 + 3)            # bid above the target: exit AT the target
    assert g.status == "EXITED" and g.exit_reason == "TARGET 1:2" and g.exit_premium == g.opt_t1
    ch = estimate_charges(150, g.opt_t1, 325, eng.cfg)["total"]
    assert abs(g.gross_pnl - 2 * R * 325) < 0.05 and abs(g.net_pnl - (2 * R * 325 - ch)) < 0.05
    assert g.r_multiple == 2.0 and abs(g.return_on_capital - g.net_pnl / g.capital_used) < 1e-4
    assert abs(g.pnl_per_lot - g.net_pnl / 5) < 0.01


def test_stop_first():
    eng, d = make([("SA", stub("LONG", ["10:00"], risk=20))], prem=150)
    g = d.bar("10:00")[0]
    d.tick("10:06:00", bid=g.opt_sl - 4)            # gap through the stop: exit AT the stop price
    assert g.exit_reason == "STOP LOSS" and g.exit_premium == g.opt_sl and g.r_multiple == -1.0
    assert g.net_pnl < g.gross_pnl < 0


def test_square_off_at_the_bid_and_no_t2_trail_breakeven_time_stop():
    eng, d = make([("SA", stub("LONG", ["10:00"], risk=20))], prem=150)
    g = d.bar("10:00")[0]
    hm = lambda m: f"{m // 60:02d}:{m % 60:02d}"
    for m in range(10 * 60 + 5, 15 * 60 + 15, 5):    # hours of candles with no progress: no time stop
        d.bar(hm(m))
        if m == 12 * 60:
            d.tick("12:01:00", bid=g.opt_t1 - 0.1)  # nearly at the target: no T1_HIT / breakeven / trail
    assert g.status == "ACTIVE" and g.opt_sl_now == g.opt_sl
    d.tick("15:19:59", bid=155.0)
    assert g.status == "ACTIVE"
    d.tick("15:20:00", bid=156.0)
    assert g.exit_reason == "SQUARE-OFF 15:20" and g.exit_premium == 156.0
    assert -1 < g.r_multiple < 2 and "T2" not in eng.trade_card(g) and "Target 2" not in eng.trade_card(g)


def test_missing_quote_uses_delta_estimate_and_marks_it():
    eng, d = make([("SA", stub("LONG", ["10:00"], risk=20))], prem=150)
    g = d.bar("10:00")[0]
    d.tick("10:06:00", px=26000 - 200, quote=False)  # no quote for the strike: delta estimate, flagged
    assert g.exit_reason == "STOP LOSS" and g.exit_est is True


def test_slippage_setting():
    eng, d = make([("SA", stub("LONG", ["10:00"], risk=20))], prem=150, slippage_points=1.0)
    g = d.bar("10:00")[0]
    assert g.fill_entry == 151.0
    d.tick("10:06:00", bid=g.opt_t1 + 1)
    assert g.fill_exit == round(g.opt_t1 - 1, 2) and g.r_multiple < 2.0


def test_entry_cutoff_1500():
    eng, d = make([("SA", stub("LONG", ["14:50", "15:00"]))])
    g = d.bar("14:50")[0]
    d.tick("14:56:00", bid=g.opt_sl - 1)
    d.bar("14:55")
    d.bar("15:00")
    first, second = eng.signals
    assert first.created.time() == time(14, 55) and first.status == "EXITED"
    assert second.status == "SKIPPED" and second.skip_reason == "after 15:00 cut-off" and not second.shadow


def test_no_chain_is_an_other_skip():
    eng = TriggerEngine(TriggerConfig(), journal_path=None)
    eng.strats.all = lambda: [("SA", stub("LONG", ["10:00"]))]
    bars = []
    for hhmm in ("09:15", "10:00"):
        t = datetime.combine(D, time(*map(int, hhmm.split(":"))))
        bars.append(Bar(t, 26000, 26002, 25998, 26000, 1000))
        eng.on_snapshot(Snapshot(now=t + timedelta(minutes=5), fut=26000, spot=25880, bars=list(bars)))
    g = eng.signals[0]
    assert g.status == "SKIPPED" and "no option chain" in g.skip_reason and not g.shadow


def test_disabled_strategy_produces_nothing():
    eng, d = make([("S3 Failed breakout", stub("LONG", ["10:00"])), ("S4 stub", stub("LONG", ["10:00"]))])
    new = d.bar("10:00")
    assert [s.strategy for s in new] == ["S4 stub"]
    from triggers import strategy_summary
    rows = strategy_summary([s.to_json() for s in eng.signals], eng.cfg.disabled_strategies)
    assert "S3 Failed breakout: disabled" in [r["Strategy"] for r in rows]


# ---------------------------------------------------------------------------------------------- journal / results
def test_journal_exit_fields_and_daily_results_csv():
    tmp = tempfile.mkdtemp()
    path, results = os.path.join(tmp, "j.jsonl"), os.path.join(tmp, "daily_results.csv")
    eng, d = make(eleven(), prem=150, journal=path, results=results, disabled_strategies=())
    new = d.bar("10:00")
    d.tick("10:06:00", bid=new[0].opt_sl - 1)        # all stopped, the shadow too
    d.bar("10:05")
    d.tick("15:20:00")                                # end of the session
    recs = [json.loads(x) for x in open(path, encoding="utf-8")]
    ex = [r for r in recs if r["event"] == "EXIT"]
    assert len(ex) == 11 and sum(1 for r in ex if r["shadow"]) == 1
    for r in ex:
        for k in ("lots", "qty", "capital_used", "gross_pnl", "charges", "net_pnl", "pnl_per_lot", "r_multiple",
                  "return_on_capital", "exit_premium", "fill_entry", "fill_exit", "lot_size"):
            assert r[k] is not None, k
    rows = PR.read_daily_csv(results)
    assert len(rows) == 1 and rows[0]["date"] == str(D.date()) and rows[0]["trades"] == "10"
    assert rows[0]["losses"] == "10" and rows[0]["skipped_by_limit"] == "1"
    assert abs(float(rows[0]["net"]) - sum(r["net_pnl"] for r in ex if not r["shadow"])) < 0.05
    assert abs(float(rows[0]["peak_capital"]) - 487500) < 0.01
    d.tick("15:25:00")                                # later polls: still one row
    eng2, d2 = make(eleven(), prem=150, results=results, disabled_strategies=())   # same day rebuilt: replaced
    n2 = d2.bar("10:00")
    d2.tick("10:06:00", bid=n2[0].opt_sl - 1)
    d2.tick("15:20:00")
    assert len(PR.read_daily_csv(results)) == 1


def test_charges_formula():
    cfg = TriggerConfig()
    c = estimate_charges(100.0, 120.0, 325, cfg)
    buy, sell = 32500.0, 39000.0
    exch = (buy + sell) * 0.03503 / 100
    sebi = (buy + sell) * 10 / 1e7
    assert c["brokerage"] == 40 and abs(c["stt"] - sell * 0.001) < 0.01 and abs(c["exchange"] - exch) < 0.01
    assert abs(c["stamp"] - buy * 0.00003) < 0.01 and abs(c["gst"] - 0.18 * (40 + exch + sebi)) < 0.01
    assert abs(c["total"] - (40 + sell * 0.001 + exch + sebi + buy * 0.00003 + 0.18 * (40 + exch + sebi))) < 0.02


def test_peak_capital():
    t = lambda hm: f"{D.date()}T{hm}:00"
    trades = [{"created": t("10:00"), "exit_time": t("10:30"), "capital_used": 50000},
              {"created": t("10:30"), "exit_time": t("11:00"), "capital_used": 40000},
              {"created": t("10:10"), "exit_time": None, "capital_used": 30000}]
    assert PR.peak_capital(trades) == 80000


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"OK: {t.__name__}")
    print("OK: all Trade Triggers tests passed")
