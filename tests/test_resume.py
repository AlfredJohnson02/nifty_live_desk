"""Resume-the-day tests: gap detection and merging, the candle-based order-flow estimate, a Simulator
restart that must rebuild the same day, and silence (no alerts / toasts / Claude) during the catch-up replay.
Run:  python -m pytest tests/test_resume.py -q"""
import json
import os
import sys
import tempfile
import threading
from datetime import date, datetime, time, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import collector as C
import feeds
import resume as R
import session_store as SS
import trigger_bridge as TB
from alerts import Alerter
from config import Config
from orderflow import OrderFlow, estimate_from_candle, load_footprint_csv
from strategy import LiveStrategy
from trigger_bridge import TriggerBridge
from triggers import TriggerConfig

DAY = date(2026, 12, 2)
T = lambda hhmm: datetime.combine(DAY, datetime.strptime(hhmm, "%H:%M").time())


def _minute(t, px=26000.0, source="saved"):
    return SS.Minute(t, px, px + 2, px - 2, px + 1, 100.0, (px + 1) * 100.0, source=source)


def _range(a, b):
    out, t = [], T(a)
    while t <= T(b):
        out.append(t)
        t += timedelta(minutes=1)
    return out


# ------------------------------------------------------------------------------------------- unit tests
def test_gap_detected_and_filled_merge_is_ordered_without_duplicates():
    saved = {t: _minute(t) for t in _range("09:15", "10:40")}
    assert SS.find_gaps(saved, DAY, T("11:59")) == [(T("10:41"), T("11:58"))]
    # the backfill overlaps the saved part on purpose (10:35-10:40): saved minutes must win
    back = {t: _minute(t, 25000.0, "backfill") for t in _range("10:35", "11:58")}
    merged = SS.merge_minutes(saved, back)
    ts = [m.t for m in merged]
    assert ts == sorted(ts) and len(ts) == len(set(ts)) == len(_range("09:15", "11:58"))
    assert all(m.source == "saved" for m in merged if m.t <= T("10:40"))
    assert all(m.source == "backfill" for m in merged if m.t >= T("10:41"))
    assert SS.find_gaps([m.t for m in merged], DAY, T("11:59")) == []
    assert SS.fmt_runs(SS.runs(back)) == "10:35-11:58"


def test_candle_delta_estimate_and_flag():
    fb = estimate_from_candle("10:41", 100.0, 110.0, 90.0, 105.0, 1000.0, prev_cvd=50.0, bucket=5.0)
    assert round(fb.delta, 6) == 1000 * (2 * (105 - 90) / (110 - 90) - 1) == 500
    assert (fb.buy, fb.sell) == (750.0, 250.0) and fb.levels == {105.0: [750.0, 250.0]}
    assert fb.cvd_end == 550.0 and fb.estimated is True
    flat = estimate_from_candle("10:42", 100.0, 100.0, 100.0, 100.0, 800.0)
    assert flat.delta == 0 and flat.estimated
    # the footprint CSV gets an "estimated" column and reads it back
    path = os.path.join(tempfile.mkdtemp(), "fp.csv")
    of = OrderFlow(5.0)
    of.log_path = path
    of._log(fb)
    real = OrderFlow(5.0)
    real.log_path = path
    from orderflow import FlowBar
    real._log(FlowBar("10:43", 1, 2, 0.5, 1.5, buy=10, sell=5, levels={0.0: [10, 5]}))
    rows = load_footprint_csv(path)
    assert rows["10:41"].estimated is True and rows["10:43"].estimated is False
    assert open(path).readline().strip().endswith("estimated,source")          # source: rest / ws / estimated


def test_session_store_round_trip():
    root = tempfile.mkdtemp()
    st = SS.SessionStore(root, DAY)
    import analytics as A
    ch = A.Chain(spot=25880.0)
    ch.strikes[25900] = {"CE": A.Leg(ltp=101.5, bid=101.0, ask=102.0, oi=1e6, oi_prev=9e5, iv=0.13, delta=0.48,
                                     theta=-9.0, volume=5e4)}
    st.write_fut(T("09:15"), 1, 2, 0.5, 1.5, 100, 150.123456789, 12345, "live")
    st.write_spot(T("09:15"), 1, 2, 0.5, 1.5)
    st.write_chain(T("09:15"), ch, 1.5)
    st.write_fut(T("09:15"), 9, 9, 9, 9, 9, 9, None, "live")       # a duplicate minute: the first copy wins
    st.flush()
    got = st.load_minutes(T("09:16"))
    m = got[T("09:15")]
    assert (m.o, m.c, m.v, m.pv, m.oi) == (1.0, 1.5, 100.0, 150.123456789, 12345.0)
    assert m.spot == (1.0, 2.0, 0.5, 1.5)
    leg = m.chain.strikes[25900]["CE"]
    assert (leg.ltp, leg.bid, leg.oi_prev, leg.delta) == (101.5, 101.0, 9e5, 0.48)
    assert st.load_minutes(T("09:15")) == {}          # nothing at or after `until`


# ------------------------------------------------------------------------------------------- Simulator restart
def _run(data_dir, seed, start, stop_at):
    col = C.Collector()
    col.data_dir = data_dir
    col.note = lambda m: None
    col._gen += 1
    col._run_sim(speed=1e9, seed=seed, gen=col._gen, stop=threading.Event(), start_at=start, stop_at=stop_at)
    assert col.error is None, col.error
    return col


def test_simulator_restart_rebuilds_the_same_day():
    seed = 7
    day = feeds.today_ist()
    at = lambda hhmm: datetime.combine(day, datetime.strptime(hhmm, "%H:%M").time())
    full = _run(tempfile.mkdtemp(), seed, time(9, 15), at("12:00"))          # uninterrupted 09:15-12:00
    d = tempfile.mkdtemp()
    _run(d, seed, time(9, 15), at("11:00"))                                    # 09:15-11:00, then stopped
    again = _run(d, seed, time(12, 0), at("12:00"))                             # restart at 12:00

    assert (again.strat.or_low, again.strat.or_high) == (full.strat.or_low, full.strat.or_high)
    assert abs(again.strat.fut.vwap - full.strat.fut.vwap) < 0.01
    pa, pf = again.profile.analysis()["today"], full.profile.analysis()["today"]
    assert (pa.ib_high, pa.ib_low) == (pf.ib_high, pf.ib_low)

    ea, ef = again.bridge.engine, full.bridge.engine
    ids = [g.id for g in ea.signals]
    assert len(ids) == len(set(ids)), "no trigger duplicated in the engine"
    early = lambda eng: {g.id: g for g in eng.signals if g.created < at("11:00")}
    sa, sf = early(ea), early(ef)
    assert sa.keys() == sf.keys() and sa, "same triggers up to 11:00"
    for k, g in sf.items():
        h = sa[k]
        assert (h.strategy, h.direction, h.opt_entry, h.fut_entry, h.origin) == \
               (g.strategy, g.direction, g.opt_entry, g.fut_entry, "LIVE")
        if g.exit_time and g.exit_time < at("10:59"):
            assert (h.status, h.exit_reason, h.result_points) == (g.status, g.exit_reason, g.result_points)
            assert (h.lots, h.capital_used, h.shadow, h.net_pnl) == (g.lots, g.capital_used, g.shadow, g.net_pnl)
    assert all(g.origin == "REPLAY" for g in ea.signals if g.created > at("11:00"))
    # the journal has one SIGNAL / SKIPPED record per trigger (none written twice)
    recs = [json.loads(x) for x in open(os.path.join(d, "trade_triggers_SIM.jsonl"), encoding="utf-8")]
    firsts = [r["id"] for r in recs if r["event"] in ("SIGNAL", "SKIPPED")]
    assert len(firsts) == len(set(firsts))
    assert again.resume_info["restored"][0][0] == "09:15" and again.resume_info["backfilled"]
    assert again.status_label().startswith("SIMULATION FINISHED") or again.status in ("stopped",
                                                                                       "simulation finished")


# ------------------------------------------------------------------------------------------- silence in replay
class _FakeAnalyst:
    calls = 0

    def ask(self, *a, **k):
        _FakeAnalyst.calls += 1
        return {"error": True}


def test_no_alert_toast_or_claude_during_replay():
    cfg = Config()
    cfg.alerts.dry_run = True
    alerter = Alerter(cfg.alerts, 65, quiet=True)
    strat = LiveStrategy(cfg.strategy, alerter, analyst=_FakeAnalyst(), review_every_min=1)
    bridge = TriggerBridge(TriggerConfig(testing_mode=True), journal_path=None)
    feed = feeds.SimulatedFeed(cfg.strategy, seed=11, day=DAY)
    agg = R.MinuteAggregator(5.0)
    for ev in feed:
        if ev["ts"] >= T("13:00"):
            break
        agg.add(ev)
    minutes = SS.merge_minutes({}, agg.finish())
    R.catch_up(minutes, strat, None, bridge)
    assert _FakeAnalyst.calls == 0, "no Claude calls during replay"
    assert alerter.sent == [], "no alerts during replay"
    assert bridge.events == [], "no trigger events (toasts) during replay"
    assert bridge.engine.signals and all(g.origin == "REPLAY" for g in bridge.engine.signals)
    # flags restored afterwards
    assert not strat.replaying and not alerter.replay and not bridge.replay
    # the page's toast filter never announces REPLAY signals...
    sigs = [g.to_json() for g in bridge.engine.signals[::-1]]
    assert TB.toast_groups(sigs, set(), "13:00") == {}
    # ...but does announce a fresh LIVE one
    live = dict(sigs[0], id="x-live", origin="LIVE", created=f"{DAY}T12:55:00")
    assert list(TB.toast_groups([live] + sigs, set(), "13:00")) == ["12:55"]


# ------------------------------------------------------------------------------------------- Upstox backfill (mocked)
def test_upstox_backfill_builds_minutes_chain_and_caches(monkeypatch):
    import market_profile as MP
    calls = []

    def rows_for(key, day):
        out = []
        for i, t in enumerate(_range("10:00", "10:20")):
            ts = t.strftime("%Y-%m-%dT%H:%M:00+05:30")
            if key == "FUT":
                out.append([ts, 26100 + i, 26105 + i, 26095 + i, 26102 + i, 1000, 9e6])
            elif key == MP.INDEX_KEY:
                out.append([ts, 25980 + i, 25985 + i, 25975 + i, 25982 + i, 0, 0])
            else:
                k, side = key.split("|")[1].split("-")
                k = int(k)
                intrinsic = max(0, 25990 - k) if side == "CE" else max(0, k - 25990)
                out.append([ts, 0, 0, 0, intrinsic + 60.0 + i * 0.5, 500, 1e6])
        return out[::-1]                               # Upstox sends newest first

    def fake(token, key, day, today=None):
        calls.append(key)
        return [r for r in rows_for(key, day)], "v3 intraday"

    monkeypatch.setattr(MP, "fetch_candle_rows", fake)

    class Feed:
        fut_key, expiry = "FUT", "2026-12-08"

        def option_keys(self):
            return {(k, s): f"NSE_FO|{k}-{s}" for k in range(25000, 27000, 50) for s in ("CE", "PE")}

    cfg = Config().strategy
    cache = tempfile.mkdtemp()
    need = _range("10:05", "10:10")
    out, probs = R.upstox_backfill("tok", Feed(), DAY, need, cache, cfg, note=lambda m: None, today=DAY,
                                   per_second=1000)
    assert probs == [] and sorted(out) == need
    m = out[T("10:05")]
    assert (m.o, m.c, m.v, m.oi, m.source) == (26105, 26107, 1000, 9e6, "backfill")
    assert m.spot == (25985, 25990, 25980, 25987) and m.pv == (26110 + 26100 + 26107) / 3 * 1000
    ch = m.chain
    assert ch.estimated and ch.spot == 25987
    atm = round(25987 / 50) * 50
    assert set(ch.strikes) == set(range(atm - 400, atm + 401, 50))          # ATM +/-8
    leg = ch.strikes[atm]["CE"]
    assert leg.ltp is not None and leg.bid is None and 0.3 < leg.delta < 0.8 and leg.iv
    n_opt = len([c for c in calls if c.startswith("NSE_FO")])
    # second call: option candles come from the cache (only futures + spot are fetched again)
    calls.clear()
    R.upstox_backfill("tok", Feed(), DAY, need, cache, cfg, note=lambda m: None, today=DAY, per_second=1000)
    assert [c for c in calls if c.startswith("NSE_FO")] == [] and n_opt > 0


def test_rate_limiter_spaces_requests():
    import time as _t
    rl = R.RateLimiter(per_second=20)
    t0 = _t.monotonic()
    for _ in range(6):
        rl.wait()
    assert _t.monotonic() - t0 >= 5 / 20 - 0.01
