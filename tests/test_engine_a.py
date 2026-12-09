"""Engine A after the Trades & Claude rework:
  * the trades (entries, strikes, stops incl. breakeven / trailing, targets, exits) and alerts on full Simulator days
    are IDENTICAL to the ones recorded from the code before the change (tests/fixtures/engine_a_golden.json), live
    and replayed, with the journal attached: the trading logic did not change;
  * the chart server serves /strategy.json; a full day's payload builds in < 200 ms and stays < 300 KB.
Run:  python -m pytest tests/test_engine_a.py -q"""
import json
import os
import socket
import sys
import tempfile
import time
import urllib.request
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import feeds
import resume as R
import session_store as SS
import state as STATE
import strategy_charts as SC
import strategy_journal as SJ
from alerts import Alerter
from config import Config
from strategy import LiveStrategy

GOLDEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "engine_a_golden.json")


def run(seed, day, mode, data_dir):
    cfg = Config()
    cfg.alerts.dry_run = True
    log = []
    al = Alerter(cfg.alerts, 65, quiet=True)

    def alert(kind, p, ts, note=""):
        log.append([kind, ts.strftime("%H:%M:%S"), p.symbol, p.sl])
        al(kind, p, ts, note)
    s = LiveStrategy(cfg.strategy, alert)
    j = SJ.StrategyJournal(SJ.journal_path(data_dir, "SIM"), f"SIM-{seed}", day, data_dir=data_dir,
                           note=lambda m: None)
    s.on_trade = j.record
    last = None
    if mode == "live":
        for ev in feeds.SimulatedFeed(cfg.strategy, seed=seed, day=day):
            s.on_event(ev)
            last = ev
    else:
        agg = R.MinuteAggregator(5.0)
        for ev in feeds.SimulatedFeed(cfg.strategy, seed=seed, day=day):
            agg.add(ev)
        last = R.catch_up(SS.merge_minutes({}, agg.finish()), s)
    trades = [{"opened": t.opened_at.strftime("%H:%M:%S"), "symbol": t.symbol, "side": t.side, "strike": t.strike,
               "entry": t.entry, "sl": t.sl, "target": t.target, "status": t.status, "exit": t.exit_price,
               "breakeven": t.breakeven_done, "reasons": t.reasons} for t in s.trades]
    return {"trades": trades, "alerts": log, "losses": s.losses}, s, last, cfg, al


CASES = list(json.load(open(GOLDEN, encoding="utf-8")).items())


@pytest.mark.parametrize("key,expected", CASES, ids=[k for k, _ in CASES])
def test_trades_identical_to_before_the_change(key, expected):
    seed, day, mode = key.split("|")
    got, s, _, _, _ = run(int(seed), date.fromisoformat(day), mode, tempfile.mkdtemp())
    assert got == expected
    assert all(t.lots > 0 and t.qty == t.lots * 65 for t in s.trades)            # sized, never skipped here


def _full_day_state():
    got, s, last, cfg, al = run(7, date(2026, 12, 4), "live", tempfile.mkdtemp())
    return STATE.build(s, last, cfg.strategy, "SIMULATOR (seed 7, 30x)", al)


def test_payload_size_and_speed():
    st = _full_day_state()
    assert st["session_date"] == "2026-12-04" and st["trades"][0]["lots"] > 0
    for tf in ("1", "5"):
        SC._cache.clear()
        SC._cache_state[0] = None
        t0 = time.perf_counter()
        body = SC.payload(st, {"tf": tf}, running=True, live=True)
        dt = time.perf_counter() - t0
        assert dt < 0.2, f"{dt * 1000:.0f} ms"
        assert len(body) < 300_000, len(body)
        d = json.loads(body)
        assert d["status"] == "ok" and d["day_long"] == "Friday, 4 December 2026"
        assert len(d["trades"]) == len(st["trades"]) and d["kpi"]["trades"] == len(st["trades"])
        assert abs(d["kpi"]["net"] - sum(t["net"] for t in st["trades"] if t["net"] is not None)) < 0.01
        assert d["paths"]["net"][-1][1] == d["kpi"]["net"]
    assert SC.payload(st, {"tf": "5"}, running=True, live=True) is body          # cached per state + timeframe
    assert SC.payload(None, {}, running=False) == b'{"status":"stopped"}'


def test_chart_server_serves_strategy_json():
    import livechart
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]
    reg = livechart._registry()
    saved = dict(reg)
    old_port = livechart.PORT
    st = _full_day_state()
    try:
        reg.update(server=None)
        livechart.PORT = port
        livechart.start(lambda: st, running=lambda: True, status=lambda: "simulating")
        srv = reg["server"]
        assert srv not in (None, "external")
        d = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/strategy.json?tf=5", timeout=10).read())
        assert d["status"] == "ok" and d["tf"] == 5 and d["live"] is True and d["trades"]
        srv.shutdown()
        srv.server_close()
    finally:
        livechart.PORT = old_port
        reg.clear()
        reg.update(saved)
