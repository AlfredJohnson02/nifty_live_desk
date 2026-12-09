"""Engine A history (strategy_history.py): per-day archives built from the journal, and the range analytics.
  * a 3-day synthetic journal gives summaries equal to the sums of its trades;
  * profit factor, expectancy (Rs and R), drawdown and streaks are right;
  * building is idempotent, and a late event rebuilds its day;
  * filters return the right rows; LIVE and SIM archives stay apart.
Run:  python -m pytest tests/test_strategy_history.py -q"""
import json
import os
import sys
import tempfile
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import strategy_history as SH

NOW = datetime(2026, 12, 5, 10, 0)
CHARGES = 100.0


def trade_events(day, hhmm, strike, side, exit_px, reason, origin="LIVE", session="LIVE", entry=100.0, sl=90.0,
                 lots=5, claude="off", conf=2, sl_move=None):
    """ENTRY (+ SL_MOVED) + EXIT records of one trade, shaped like strategy_journal.trade_record."""
    tid = f"{day}_{hhmm.replace(':', '')}_{strike}{side}"
    qty = lots * 65
    base = {"id": tid, "session": session, "origin": origin, "date": day, "opened": hhmm + ":00",
            "option": f"NIFTY {strike} {side}", "strike": strike, "side": side, "entry": entry, "sl": sl,
            "initial_sl": sl, "target": entry + 2 * (entry - sl), "lots": lots, "qty": qty,
            "capital_used": entry * qty, "reasons": ["breakout", "VWAP"], "confirmations": conf,
            "claude": {"verdict": claude}, "fut_entry": 26000.0, "sl_moves": [], "premium_path": [[hhmm, entry]]}
    out = [dict(base, event="ENTRY", time=hhmm + ":00")]
    if sl_move:
        base = dict(base, sl=entry, sl_moves=[{"time": sl_move + ":00", "from": sl, "to": entry, "note": "+1R"}])
        out.append(dict(base, event="SL_MOVED", time=sl_move + ":00"))
    h, m = map(int, hhmm.split(":"))
    closed = f"{h + 1:02d}:{m:02d}:00"
    gross = round((exit_px - entry) * qty, 2)
    out.append(dict(base, event="EXIT", time=closed, closed=closed, status=reason, exit_price=exit_px,
                    exit_reason=reason, gross=gross, charges=CHARGES, net=round(gross - CHARGES, 2),
                    r_multiple=round((exit_px - entry) / (entry - sl), 2), fut_exit=26010.0))
    return out


def journal_3_days(data_dir, name="strategy_journal.jsonl", session="LIVE"):
    ev = []
    ev += trade_events("2026-12-01", "10:00", 26000, "CE", 120, "TARGET", session=session, sl_move="10:20")
    ev += trade_events("2026-12-01", "11:00", 25950, "PE", 90, "STOPPED", session=session)
    ev += [{"event": "SKIPPED", "id": "2026-12-01_1230_26100CE", "session": session, "origin": "LIVE",
            "date": "2026-12-01", "time": "12:30:00", "option": "NIFTY 26100 CE", "side": "CE", "strike": 26100,
            "reason": "Claude vetoed: confidence LOW", "claude": {"verdict": "vetoed"}}]
    ev += trade_events("2026-12-02", "09:45", 26050, "CE", 95, "STOPPED", session=session)
    ev += trade_events("2026-12-02", "13:00", 26100, "CE", 110, "SQUARED_OFF", session=session, claude="accepted",
                       conf=3)
    ev += trade_events("2026-12-03", "10:30", 25900, "PE", 120, "TARGET", origin="REPLAY", session=session)
    write(data_dir, ev, name)
    return ev


def write(data_dir, events, name="strategy_journal.jsonl", mode="w"):
    with open(os.path.join(data_dir, name), mode, encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e) + "\n")


NETS = [6400.0, -3350.0, -1725.0, 3150.0, 6400.0]


def test_summaries_equal_sum_of_trades():
    d = tempfile.mkdtemp()
    journal_3_days(d)
    built = SH.ensure_archives(d, "LIVE", now=NOW)
    assert built == ["2026-12-01", "2026-12-02", "2026-12-03"]
    data = SH.load_all(d, "LIVE")
    assert [s["date"] for s in data["days"]] == ["2026-12-03", "2026-12-02", "2026-12-01"]
    for s in data["days"]:
        ts = [t for t in data["trades"] if t["date"] == s["date"]]
        assert s["trades"] == len(ts)
        for k_s, k_t in (("net", "net"), ("gross", "gross"), ("charges", "charges"), ("capital_deployed", "capital_used")):
            assert abs(s[k_s] - sum(t[k_t] for t in ts)) < 0.01, (s["date"], k_s)
        assert s["wins"] == sum(1 for t in ts if t["net"] > 0) and s["losses"] == sum(1 for t in ts if t["net"] < 0)
        assert s["text"].startswith(datetime.fromisoformat(s["date"]).strftime("%a %d %b %Y"))
    d1 = next(s for s in data["days"] if s["date"] == "2026-12-01")
    assert d1["exits_by_reason"]["TARGET"] == 1 and d1["exits_by_reason"]["STOPPED"] == 1
    assert d1["claude"]["vetoed"] == 1 and d1["skipped"] == 1 and d1["ce"] == 1 and d1["pe"] == 1
    assert d1["peak_capital"] == 32_500.0          # 10:00-11:00 and 11:00-12:00 never overlap
    d2 = next(s for s in data["days"] if s["date"] == "2026-12-02")
    assert d2["claude"]["accepted"] == 1 and d2["exits_by_reason"]["SQUARED_OFF"] == 1
    t1 = next(t for t in data["trades"] if t["id"] == "2026-12-01_1000_26000CE")
    assert t1["sl"] == 100.0 and t1["initial_sl"] == 90.0 and "10:20 90.0→100.0" in t1["sl_moves"]
    assert next(t for t in data["trades"] if t["date"] == "2026-12-03")["origin"] == "REPLAY"
    for day in ("2026-12-01", "2026-12-02", "2026-12-03"):
        assert {"trades.csv", "summary.json", "journal.jsonl"} <= set(os.listdir(os.path.join(d, "strategy_history", day)))


def test_analytics():
    d = tempfile.mkdtemp()
    journal_3_days(d)
    SH.ensure_archives(d, "LIVE", now=NOW)
    data = SH.load_all(d, "LIVE")
    a = SH.analytics(data["trades"], data["days"])
    assert a["trades"] == 5 and a["wins"] == 3 and a["losses"] == 2 and a["win_pct"] == 60.0
    assert a["net"] == round(sum(NETS), 2)
    assert a["profit_factor"] == round(15_950 / 5_075, 2)
    assert a["expectancy"] == round(sum(NETS) / 5, 2) and a["expectancy_r"] == round((2 - 1 - 0.5 + 1 + 2) / 5, 2)
    assert a["avg_win"] == round(15_950 / 3, 2) and a["avg_loss"] == round(-5_075 / 2, 2)
    assert a["max_drawdown"] == -5_075.0              # 6,400 peak -> 1,325
    assert (a["longest_win_streak"], a["longest_loss_streak"]) == (2, 2)
    assert a["best_day"]["date"] == "2026-12-03" and a["worst_day"]["date"] == "2026-12-02"
    side = {r["key"]: r for r in a["by_side"]}
    assert side["CE"]["trades"] == 3 and side["PE"]["net"] == 3_050.0
    ex = {r["key"]: r["trades"] for r in a["by_exit"]}
    assert ex == {"TARGET": 2, "STOPPED": 2, "SQUARED_OFF": 1, "OPEN": 0}
    cl = {r["key"]: r["trades"] for r in a["by_claude"]}
    assert cl == {"accepted": 1, "rules-only": 4}
    assert {r["key"]: r["trades"] for r in a["by_confirmations"]} == {2: 4, 3: 1}
    assert {r["key"] for r in a["by_hour"]} == {"09:00", "10:00", "11:00", "13:00"}
    assert SH.range_excel(data["days"], data["trades"])[:2] == b"PK"
    assert SH.day_excel(d, "LIVE", "2026-12-01")[:2] == b"PK"
    assert SH.trades_csv(data["trades"]).decode("utf-8-sig").startswith("date,id,")


def test_profit_factor_without_losses():
    rows = [{"net": 10.0, "date": "2026-12-01", "opened": "10:00:00"}]
    assert SH.analytics(rows)["profit_factor"] == float("inf")
    assert SH.analytics([])["profit_factor"] is None


def test_idempotent_and_late_event_rebuilds():
    d = tempfile.mkdtemp()
    journal_3_days(d)
    assert SH.ensure_archives(d, "LIVE", now=NOW)
    summ = os.path.join(d, "strategy_history", "2026-12-02", "summary.json")
    before = (os.path.getmtime(summ), open(summ, encoding="utf-8").read())
    assert SH.ensure_archives(d, "LIVE", now=NOW) == []                       # nothing changed: nothing rebuilt
    assert (os.path.getmtime(summ), open(summ, encoding="utf-8").read()) == before
    write(d, trade_events("2026-12-02", "14:00", 26000, "PE", 130, "TARGET"), mode="a")     # a late event
    assert SH.ensure_archives(d, "LIVE", now=NOW) == ["2026-12-02"]
    assert SH.load_summary(d, "LIVE", "2026-12-02")["trades"] == 3
    assert SH.ensure_archives(d, "LIVE", now=NOW) == []


def test_unfinished_day_not_archived_unless_forced():
    d = tempfile.mkdtemp()
    write(d, trade_events("2026-12-05", "10:00", 26000, "CE", 120, "TARGET"))
    assert SH.ensure_archives(d, "LIVE", now=NOW) == []                       # 10:00 on the same day
    assert SH.ensure_archives(d, "LIVE", now=NOW, force_days=["2026-12-05"]) == ["2026-12-05"]


def test_filters():
    d = tempfile.mkdtemp()
    journal_3_days(d)
    SH.ensure_archives(d, "LIVE", now=NOW)
    t = SH.load_all(d, "LIVE")["trades"]
    assert len(SH.apply_filters(t, sides=["PE"])) == 2
    assert len(SH.apply_filters(t, origins=["LIVE"])) == 4
    assert len(SH.apply_filters(t, exits=["STOPPED"])) == 2
    assert [x["id"] for x in SH.apply_filters(t, verdicts=["accepted"])] == ["2026-12-02_1300_26100CE"]
    assert len(SH.apply_filters(t, start="2026-12-02", end="2026-12-02")) == 2
    summ = SH.daily_summaries(SH.load_all(d, "LIVE")["days"], SH.apply_filters(t, sides=["CE"]))
    assert [s["trades"] for s in summ] == [0, 2, 1]                          # 0-trade days stay in the range


def test_live_and_sim_archives_apart():
    d = tempfile.mkdtemp()
    journal_3_days(d)
    write(d, trade_events("2026-12-01", "10:00", 26000, "CE", 130, "TARGET", session="SIM-7"),
          name="strategy_journal_SIM.jsonl")
    SH.ensure_archives(d, "LIVE", now=NOW)
    SH.ensure_archives(d, "SIM", now=NOW)
    assert len(SH.load_all(d, "LIVE")["trades"]) == 5
    sim = SH.load_all(d, "SIM")
    assert len(sim["trades"]) == 1 and sim["trades"][0]["session"] == "SIM-7"
    assert os.path.isdir(os.path.join(d, "strategy_history_SIM", "2026-12-01"))


def test_nothing_archived_before_history_start():
    d = tempfile.mkdtemp()
    journal_3_days(d)
    with open(os.path.join(d, "history_start.json"), "w") as f:
        json.dump({"start_date": "2026-12-02", "reset_at": "2026-12-02T08:00:00+05:30", "backup": None}, f)
    assert SH.ensure_archives(d, "LIVE", now=NOW) == ["2026-12-02", "2026-12-03"]
    assert SH.list_days(d, "LIVE") == ["2026-12-03", "2026-12-02"]
