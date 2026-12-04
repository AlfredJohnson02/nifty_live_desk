"""Automatic paper-trading test on full Simulator days:
  * S3 disabled: no S3 signals all day; daily limits respected; the report totals equal the sum of the trades;
    data/daily_results_SIM.csv gets exactly one row per session.
  * Replay determinism: a day interrupted at 11:00 and resumed (journal restore + catch-up) gives the same trades,
    lots, limits and P&L as the uninterrupted replay, with no duplicates.
Run:  python -m pytest tests/test_paper_trading.py -q     (or: python tests/test_paper_trading.py)"""
import os
import sys
import tempfile
from datetime import date, datetime, time, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import feeds
import paper_results as PR
import resume as R
import session_store as SS
from alerts import Alerter
from config import Config
from strategy import LiveStrategy
from trigger_bridge import TriggerBridge
from triggers import TriggerConfig

DAY = date(2026, 12, 2)
SEED = 11
_MINUTES = {}


def _minutes(seed=SEED):
    if seed not in _MINUTES:
        cfg = Config()
        agg = R.MinuteAggregator(5.0)
        for ev in feeds.SimulatedFeed(cfg.strategy, seed=seed, day=DAY):
            agg.add(ev)
        _MINUTES[seed] = SS.merge_minutes({}, agg.finish())
    return _MINUTES[seed]


def _bridge(journal):
    return TriggerBridge(TriggerConfig(testing_mode=True), journal_path=journal, session_key=f"SIM-{SEED}",
                         note=lambda m: None)


def _strat():
    cfg = Config()
    cfg.alerts.dry_run = True
    return LiveStrategy(cfg.strategy, Alerter(cfg.alerts, 65, quiet=True))


def _replay(minutes, bridge, strat=None):
    R.catch_up(minutes, strat or _strat(), None, bridge)
    return bridge


def _key(g):
    return (g.id, g.status, g.shadow, g.skip_reason, g.lots, g.qty, g.capital_used, g.fill_entry, g.exit_reason,
            g.exit_premium, g.net_pnl, g.r_multiple)


def test_full_simulator_day():
    d = tempfile.mkdtemp()
    journal = os.path.join(d, "trade_triggers_SIM.jsonl")
    b = _replay(_minutes(), _bridge(journal))
    e = b.engine
    sigs = [g.to_json() for g in e.signals]
    assert sigs, "the simulator day should produce triggers"
    assert not any(g.strategy.startswith("S3") for g in e.signals), "S3 is disabled"
    trades = [g for g in e.signals if g.is_trade]
    assert trades and len(trades) <= 10
    assert e.capital_used_today() <= 500000 + 1e-6
    assert all(g.status == "EXITED" and g.exit_reason for g in trades), "every trade closed by 15:20"
    assert all(g.exit_reason in ("STOP LOSS", "TARGET 1:2", "SQUARE-OFF 15:20") for g in trades)
    assert all(g.lots >= 1 and g.qty == 65 * g.lots for g in trades)
    for g in trades:                                  # card futures / spot / premium consistent
        assert abs((g.fut_entry - g.spot_entry) - g.basis) < 0.11
        assert abs((g.opt_t1 - g.opt_entry) - 2 * (g.opt_entry - g.opt_sl)) < 0.02
    rep = PR.day_report(sigs, e.cfg)
    assert abs(rep["net"] - round(sum(g.net_pnl for g in trades), 2)) < 0.01
    assert abs(rep["gross"] - round(sum(g.gross_pnl for g in trades), 2)) < 0.01
    assert abs(rep["charges"] - round(sum(g.charges for g in trades), 2)) < 0.01
    assert rep["wins"] + rep["losses"] + rep["squared_off"] == rep["trades"] == len(trades)
    rows = PR.read_daily_csv(os.path.join(d, "daily_results_SIM.csv"))
    assert len(rows) == 1 and rows[0]["date"] == str(DAY) and rows[0]["session"] == f"SIM-{SEED}"
    assert abs(float(rows[0]["net"]) - rep["net"]) < 0.01 and int(rows[0]["trades"]) == rep["trades"]
    # a second replay of the same session (e.g. a restart after hours) replaces the row, never adds one
    again = _bridge(journal)
    end = datetime.combine(DAY, time(15, 30))
    again.engine.restore(SS.read_journal(journal, DAY, again.engine.session_key), end, end)
    _replay(_minutes(), again)
    assert again.engine.day_end_done == DAY
    assert len(PR.read_daily_csv(os.path.join(d, "daily_results_SIM.csv"))) == 1
    print(f"full day: {len(sigs)} signals, {rep['trades']} trades, net Rs {rep['net']:,.0f}, "
          f"{rep['skipped_by_limit']} skipped by limits, {rep['other_skips']} other skips")


def test_interrupted_day_rebuilds_identical_results():
    mins = _minutes()
    full = _replay(mins, _bridge(None)).engine

    d = tempfile.mkdtemp()
    journal = os.path.join(d, "trade_triggers_SIM.jsonl")
    cut = datetime.combine(DAY, time(11, 0))
    first = [m for m in mins if m.t < cut]
    _replay(first, _bridge(journal))                  # 09:15-11:00, then the app stops
    again = _bridge(journal)                          # restart: restore from the journal, then replay the day
    records = SS.read_journal(journal, DAY, again.engine.session_key)
    again.engine.restore(records, cut, cut)
    _replay(mins, again)
    ea = again.engine
    ids = [g.id for g in ea.signals]
    assert len(ids) == len(set(ids)), "no duplicated trigger"
    assert sorted(map(_key, ea.signals)) == sorted(map(_key, full.signals))
    ra = PR.day_report([g.to_json() for g in ea.signals], ea.cfg)
    rf = PR.day_report([g.to_json() for g in full.signals], full.cfg)
    for k in ("trades", "wins", "losses", "squared_off", "net", "gross", "charges", "capital_used",
              "skipped_by_limit", "shadow_net"):
        assert ra[k] == rf[k], k


if __name__ == "__main__":
    test_full_simulator_day()
    print("OK: test_full_simulator_day")
    test_interrupted_day_rebuilds_identical_results()
    print("OK: test_interrupted_day_rebuilds_identical_results")
