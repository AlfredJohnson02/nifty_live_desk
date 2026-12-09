"""Engine A journal (strategy_journal.py):
  * a LIVE record survives a replay of the same minute (live wins);
  * replay-only trades are written and marked REPLAY; a replayed trade at a minute owned by a different live record
    is a phantom (nothing of it is written);
  * the part of a live trade that happened while the desk was down is added (REPLAY), never earlier;
  * no duplicates after a restart (full Simulator day replayed twice, and live-then-replay);
  * LIVE and SIM never mix; nothing is written before the history start date.
Run:  python -m pytest tests/test_strategy_journal.py -q"""
import json
import os
import sys
import tempfile
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import feeds
import resume as R
import session_store as SS
import strategy_history as SH
import strategy_journal as SJ
from alerts import Alerter
from config import Config
from strategy import LiveStrategy, TradePlan, trade_id

DAY = date(2026, 12, 2)
SEED = 11


def plan(hhmm="10:12", strike=26100, side="CE", entry=120.0, sl=105.0):
    ts = datetime.combine(DAY, datetime.strptime(hhmm, "%H:%M").time())
    p = TradePlan("LONG" if side == "CE" else "SHORT", side, strike, f"NIFTY {strike} {side}", entry, sl,
                  entry + 2 * (entry - sl), 26050.0, 26020.0, 0.55, ["breakout"], ts)
    p.id, p.initial_sl, p.lots, p.qty, p.capital_used = trade_id(ts, strike, side), sl, 6, 390, entry * 390
    return p, ts


def lines(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def journal(d, session="LIVE", day=DAY):
    src = "SIM" if session.startswith("SIM") else "LIVE"
    return SJ.StrategyJournal(SJ.journal_path(d, src), session, day, data_dir=d, note=lambda m: None)


def test_live_record_survives_replay_of_same_minute():
    d = tempfile.mkdtemp()
    p, ts = plan(entry=120.0)
    assert journal(d).record("ENTRY", p, ts, "LIVE")
    j2 = journal(d)                                              # restart: a new journal reads the file
    p2, _ = plan(entry=118.4)                                    # the replay differs (no Claude, other prices)
    assert not j2.record("ENTRY", p2, ts, "REPLAY")
    other, _ = plan(strike=26050)                                # a different trade at the same minute: phantom
    assert not j2.record("ENTRY", other, ts, "REPLAY")
    other.exit_price, other.status = 130.0, "TARGET"
    assert not j2.record("EXIT", other, ts.replace(hour=11), "REPLAY")
    rows = lines(SJ.journal_path(d))
    assert [(r["event"], r["origin"], r["entry"]) for r in rows] == [("ENTRY", "LIVE", 120.0)]


def test_replay_only_trades_marked_replay_and_live_continuation():
    d = tempfile.mkdtemp()
    j = journal(d)
    p, ts = plan("10:12")
    assert j.record("ENTRY", p, ts, "REPLAY")                    # nothing live at 10:12: written, marked REPLAY
    live, lts = plan("11:05", strike=26000, side="PE")
    assert j.record("ENTRY", live, lts, "LIVE")
    j2 = journal(d)                                              # restart at 11:40: the replay re-runs the day
    assert not j2.record("ENTRY", p, ts, "REPLAY")               # already there: no duplicate
    assert not j2.record("ENTRY", live, lts, "REPLAY")           # the live one wins
    live.exit_price, live.status = 140.0, "TARGET"
    assert j2.record("EXIT", live, lts.replace(minute=30), "REPLAY")   # happened while the desk was down: added
    assert not j2.record("EXIT", live, lts.replace(minute=30), "REPLAY")
    rows = lines(SJ.journal_path(d))
    assert [(r["event"], r["id"][-12:], r["origin"]) for r in rows] == [
        ("ENTRY", "1012_26100CE", "REPLAY"), ("ENTRY", "1105_26000PE", "LIVE"), ("EXIT", "1105_26000PE", "REPLAY")]
    SH.ensure_archives(d, "LIVE", force_days=[str(DAY)])
    t = {x["id"][-12:]: x for x in SH.load_all(d, "LIVE")["trades"]}
    assert t["1012_26100CE"]["origin"] == "REPLAY" and t["1105_26000PE"]["origin"] == "LIVE"
    assert t["1105_26000PE"]["exit_reason"] == "TARGET"


def test_replay_never_overrides_earlier_live_events():
    d = tempfile.mkdtemp()
    j = journal(d)
    p, ts = plan("10:12")
    j.record("ENTRY", p, ts, "LIVE")
    p.sl, p.breakeven_done = p.entry, True
    p.sl_moves.append({"time": "10:20:00", "from": 105.0, "to": 120.0, "note": "+1R"})
    j.record("SL_MOVED", p, ts.replace(minute=20), "LIVE")
    j2 = journal(d)
    assert not j2.record("SL_MOVED", p, ts.replace(minute=18), "REPLAY")      # before the last live event
    p.exit_price, p.status = 100.0, "STOPPED"
    j.record("EXIT", p, ts.replace(minute=40), "LIVE")
    j3 = journal(d)
    assert not j3.record("EXIT", p, ts.replace(minute=45), "REPLAY")          # the live exit wins
    assert [r["origin"] for r in lines(SJ.journal_path(d))] == ["LIVE"] * 3


def _minutes():
    cfg = Config()
    agg = R.MinuteAggregator(5.0)
    for ev in feeds.SimulatedFeed(cfg.strategy, seed=SEED, day=DAY):
        agg.add(ev)
    return SS.merge_minutes({}, agg.finish())


def _strat(j):
    cfg = Config()
    cfg.alerts.dry_run = True
    s = LiveStrategy(cfg.strategy, Alerter(cfg.alerts, 65, quiet=True))
    s.on_trade = j.record
    return s


def test_no_duplicates_after_restart_full_sim_day():
    d = tempfile.mkdtemp()
    mins = _minutes()
    j1 = journal(d, f"SIM-{SEED}")
    R.catch_up(mins, _strat(j1))
    first = lines(SJ.journal_path(d, "SIM"))
    assert first and {r["origin"] for r in first} == {"REPLAY"}
    assert any(r["event"] == "EXIT" for r in first)
    j2 = journal(d, f"SIM-{SEED}")                              # restart: the same day replayed again
    R.catch_up(mins, _strat(j2))
    assert lines(SJ.journal_path(d, "SIM")) == first and j2.written == 0


def test_live_day_then_replay_adds_nothing():
    """Live all day (journaled LIVE), then a restart replays the day: the live records win, nothing is added."""
    d = tempfile.mkdtemp()
    cfg = Config()
    j1 = journal(d, f"SIM-{SEED}")
    s = _strat(j1)
    for ev in feeds.SimulatedFeed(cfg.strategy, seed=SEED, day=DAY):
        s.on_event(ev)
    live = lines(SJ.journal_path(d, "SIM"))
    assert live and {r["origin"] for r in live} == {"LIVE"}
    j2 = journal(d, f"SIM-{SEED}")
    R.catch_up(_minutes(), _strat(j2))
    after = lines(SJ.journal_path(d, "SIM"))
    live_min = {r["id"][:15] for r in live}
    for r in after[len(live):]:                                  # anything added must be at a minute with no live record
        assert r["origin"] == "REPLAY" and r["id"][:15] not in live_min
    SH.ensure_archives(d, "SIM", force_days=[str(DAY)])
    trades = SH.load_all(d, "SIM")["trades"]
    assert len({t["id"] for t in trades}) == len(trades)
    assert sorted(t["id"] for t in trades if t["origin"] == "LIVE") == sorted(
        {r["id"] for r in live if r["event"] == "ENTRY"})


def test_live_and_sim_never_mix():
    d = tempfile.mkdtemp()
    with pytest.raises(ValueError):
        SJ.StrategyJournal(SJ.journal_path(d, "LIVE"), "SIM-7", DAY, data_dir=d)
    with pytest.raises(ValueError):
        SJ.StrategyJournal(SJ.journal_path(d, "SIM"), "LIVE", DAY, data_dir=d)
    p, ts = plan()
    journal(d, "LIVE").record("ENTRY", p, ts, "LIVE")
    q, _ = plan(strike=26000)
    journal(d, "SIM-7").record("ENTRY", q, ts, "LIVE")
    assert [r["session"] for r in lines(SJ.journal_path(d, "LIVE"))] == ["LIVE"]
    assert [r["session"] for r in lines(SJ.journal_path(d, "SIM"))] == ["SIM-7"]
    assert journal(d, "SIM-8").record("ENTRY", p, ts, "LIVE")        # another seed: its own session, no clash


def test_nothing_written_before_history_start():
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "history_start.json"), "w") as f:
        json.dump({"start_date": "2026-12-03", "reset_at": "2026-12-03T08:00:00+05:30", "backup": None}, f)
    j = journal(d)                                               # DAY = 2026-12-02 < start
    assert j.disabled
    p, ts = plan()
    assert not j.record("ENTRY", p, ts, "LIVE")
    assert not os.path.exists(SJ.journal_path(d))
    display = SJ.StrategyJournal(None, "LIVE", date(2026, 12, 4), data_dir=d)   # display-only day
    assert display.disabled and not display.record("ENTRY", p, ts, "LIVE")


def test_record_fields():
    d = tempfile.mkdtemp()
    p, ts = plan()
    p.iv, p.confirmations, p.claude = 13.2, 3, {"verdict": "accepted", "confidence": "HIGH", "reasoning": "ok"}
    p.max_premium, p.min_premium, p.premium_path = 135.0, 112.0, [["10:12", 120.0], ["10:13", 125.0]]
    p.exit_price, p.status, p.closed_at, p.fut_exit = 135.0, "TARGET", ts.replace(minute=40), 26120.0
    journal(d).record("EXIT", p, p.closed_at, "LIVE")
    r = lines(SJ.journal_path(d))[0]
    for k in ("date", "opened", "closed", "option", "strike", "side", "delta", "iv", "entry", "sl", "initial_sl",
              "sl_moves", "target", "exit_price", "exit_reason", "lots", "qty", "capital_used", "gross", "charges",
              "net", "r_multiple", "max_favourable", "max_adverse", "reasons", "fut_entry", "fut_exit", "claude",
              "session", "origin", "id"):
        assert k in r, k
    assert r["id"] == "2026-12-02_1012_26100CE" and r["session"] == "LIVE" and r["origin"] == "LIVE"
    assert r["max_favourable"] == 15.0 and r["max_adverse"] == 8.0 and r["minutes_held"] == 28.0
    assert r["gross"] == 15.0 * 390 and r["r_multiple"] == 1.0 and r["claude"]["verdict"] == "accepted"
