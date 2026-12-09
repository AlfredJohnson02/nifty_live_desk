"""The Trades & Claude tab (strategy_view.py) through Streamlit's AppTest:
  * after hours the heading shows the SESSION's date (not the PC clock) and the grey "Market closed" note;
  * the filters (origin, CE/PE, Claude verdict, day) return the right rows;
  * minimised blocks stay minimised through reruns and filter changes.
Run:  python -m pytest tests/test_strategy_ui.py -q"""
import json
import os
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import strategy_history as SH
from test_strategy_history import NOW, journal_3_days

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_APP = """
import sys, json
sys.path.insert(0, {repo!r})
import streamlit as st
import collapse, strategy_view
collapse.PREFS_PATH = {prefs!r}
s = json.loads({state!r})
strategy_view.render(s, status={status!r}, running=False, data_dir={data!r})
"""


def _app(data, prefs, state, status="closed"):
    from streamlit.testing.v1 import AppTest
    script = os.path.join(tempfile.mkdtemp(), "app.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(_APP.format(repo=REPO, prefs=prefs, state=json.dumps(state), status=status, data=data))
    return AppTest.from_file(script, default_timeout=120)


def _html(at):
    return " ".join(m.value for m in at.markdown)


def _heads(at):
    return {b.key[4:]: b.label for b in at.button if b.key and b.key.startswith("hxc_")}


def _ok(at):
    assert not at.exception, [e.value for e in at.exception]
    return at


CLOSED_STATE = {"session_date": "2026-12-04", "time_ist": "2026-12-04 15:29:58", "updated_at": "2026-12-05T20:10:00",
                "source": "UPSTOX (last session 2026-12-04, closed)", "trades": [], "candles": []}


def _data():
    d = tempfile.mkdtemp()
    journal_3_days(d)
    SH.ensure_archives(d, "LIVE", now=NOW)
    return d


def test_heading_shows_session_date_after_hours():
    d = _data()
    at = _ok(_app(d, os.path.join(d, "ui_prefs.json"), CLOSED_STATE).run())
    html = _html(at)
    assert "Session: Friday, 4 December 2026" in html
    assert ("Market closed: showing the last session (Fri 4 Dec 2026), rebuilt from saved data. "
            "Claude and alerts are off during the rebuild.") in html
    assert "today" not in html.lower().split("history and analysis")[0]


def test_no_state_yet():
    d = _data()
    at = _ok(_app(d, os.path.join(d, "ui_prefs.json"), None, status="stopped").run())
    assert "Session: no data yet" in _html(at)
    assert "History and analysis" in _html(at)


def test_filters_return_the_right_rows():
    d = _data()
    at = _ok(_app(d, os.path.join(d, "ui_prefs.json"), CLOSED_STATE).run())
    kpi = lambda: _heads(at)["strat_open_kpis"]
    assert "· 4 trades ·" in kpi()                                       # LIVE only by default (1 trade is REPLAY)
    _ok(at.multiselect(key="sa_origin").set_value(["LIVE", "REPLAY"]).run())
    assert "· 5 trades ·" in kpi()
    _ok(at.multiselect(key="sa_side").set_value(["PE"]).run())
    assert "· 2 trades ·" in kpi() and "net +₹3,050" in kpi()
    _ok(at.multiselect(key="sa_side").set_value(["CE", "PE"]).run())
    _ok(at.multiselect(key="sa_verdict").set_value(["accepted"]).run())
    assert "· 1 trade ·" in kpi()
    _ok(at.multiselect(key="sa_verdict").set_value(["accepted", "rules-only"]).run())
    _ok(at.date_input(key="sa_day").set_value(date(2026, 12, 1)).run())
    assert "Day detail · Tue 1 Dec 2026" in _heads(at)["strat_open_day"]
    day_tables = [df.value for df in at.dataframe if "Option" in getattr(df.value, "columns", [])]
    assert day_tables and sorted(day_tables[0]["Option"]) == ["NIFTY 25950 PE", "NIFTY 26000 CE"]
    totals = [df.value for df in at.dataframe if "Date" in getattr(df.value, "columns", [])][0]
    assert str(totals["Date"].iloc[-1]).startswith("TOTAL (3 days)") and int(totals["Trades"].iloc[-1]) == 5


def test_collapsed_blocks_stay_collapsed():
    d = _data()
    prefs = os.path.join(d, "ui_prefs.json")
    at = _ok(_app(d, prefs, CLOSED_STATE).run())
    assert all(v.startswith("▾") for v in _heads(at).values())
    for k in ("hxc_strat_open_calendar", "hxc_strat_open_analysis", "hxc_strat_open_live"):
        _ok([b for b in at.button if b.key == k][0].click().run())
    for _ in range(3):                                                   # auto-refreshes
        _ok(at.run())
    _ok(at.multiselect(key="sa_side").set_value(["CE"]).run())           # a filter change
    h = _heads(at)
    assert h["strat_open_calendar"].startswith("▸") and h["strat_open_analysis"].startswith("▸")
    assert h["strat_open_live"].startswith("▸") and h["strat_open_days"].startswith("▾")
    saved = json.load(open(prefs, encoding="utf-8"))
    assert saved["strat_open_calendar"] is False and saved["strat_open_analysis"] is False
    at2 = _ok(_app(d, prefs, CLOSED_STATE).run())                       # a new browser session remembers them
    assert _heads(at2)["strat_open_calendar"].startswith("▸")
