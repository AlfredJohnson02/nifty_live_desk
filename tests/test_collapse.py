"""Collapsible blocks on the two trigger tabs (collapse.py), driven through Streamlit's AppTest:
  * minimised blocks stay minimised through reruns (auto-refresh), a day change and a tab switch;
  * expanding again shows the same data; Collapse all / Expand all act on a section and on the whole tab;
  * the downloads stay available while blocks are minimised;
  * the states are remembered in data/ui_prefs.json (a new browser session starts with them).
Run:  python -m pytest tests/test_collapse.py -q"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import feeds
import history_store as HS
from test_history import NOW, journal_3_days, sig, write

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_APP = """
import sys
sys.path.insert(0, {repo!r})
import streamlit as st
import collapse, history_view, triggers_view
collapse.PREFS_PATH = {prefs!r}
history_view.inject_css()
tab = st.session_state.get("tab", "history")
if tab == "history":
    history_view.render({data!r})
elif tab == "triggers":
    s = {{"source": "SIMULATOR (seed 1, 30x)", "triggers": {{"session": "SIM-1"}}}}
    triggers_view.render(s, lambda df, **k: st.dataframe(df), lambda: st.write("chart"), data_dir={data!r})
else:
    st.write("another tab")
"""


def _app(data, prefs):
    from streamlit.testing.v1 import AppTest
    script = os.path.join(tempfile.mkdtemp(), "app.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(_APP.format(repo=REPO, data=data, prefs=prefs))
    return AppTest.from_file(script, default_timeout=90)


def _heads(at):
    return {b.key[4:]: b.label for b in at.button if b.key and b.key.startswith("hxc_")}


def _click(at, key):
    [b for b in at.button if b.key == key][0].click().run()
    assert not at.exception, [e.value for e in at.exception]


def _html(at):
    return " ".join(m.value for m in at.markdown)


def test_history_blocks_stay_minimised():
    d = tempfile.mkdtemp()
    journal_3_days(d)
    HS.ensure_archives(d, "LIVE", now=NOW)
    prefs = os.path.join(d, "ui_prefs.json")
    at = _app(d, prefs).run()
    assert not at.exception, [e.value for e in at.exception]
    trades_html = [m.value for m in at.markdown if "hx-table" in m.value]
    assert all(lbl.startswith("▾") for lbl in _heads(at).values()), "default: expanded"

    _click(at, "hxc_hist_open_trades")
    _click(at, "hxc_hist_open_per_strategy")
    for _ in range(3):                                         # auto-refreshes
        at.run()
    h = _heads(at)
    assert h["hist_open_trades"].startswith("▸ Trades (") and h["hist_open_per_strategy"].startswith("▸ Per strategy")
    assert ":gray[" in h["hist_open_per_strategy"] and "strategies, net ₹" in h["hist_open_per_strategy"]
    days = HS.list_days(d, "LIVE")                             # raw values (the box shows formatted dates)
    at.selectbox(key="hist_day_LIVE").set_value(sorted(days)[0]).run()       # change the day
    at.session_state["tab"] = "other"
    at.run()                                                   # switch to another tab...
    assert not _heads(at)
    at.session_state["tab"] = "history"
    at.run()                                                   # ...and back
    h = _heads(at)
    assert h["hist_open_trades"].startswith("▸") and h["hist_open_per_strategy"].startswith("▸")
    assert h["hist_open_signals"].startswith("▾")
    labels = {b.proto.label for b in at.get("download_button")}
    assert {"⬇ Download all data (Excel)", "⬇ Download this day (Excel)"} <= labels, "downloads while minimised"
    assert json.load(open(prefs, encoding="utf-8"))["hist_open_trades"] is False

    # a new browser session (fresh session_state) starts with the remembered states
    at2 = _app(d, prefs).run()
    assert _heads(at2)["hist_open_trades"].startswith("▸")

    # expand again: same data as before minimising (same day as at the start)
    at.selectbox(key="hist_day_LIVE").set_value(sorted(days)[-1]).run()
    _click(at, "hxc_hist_open_trades")
    _click(at, "hxc_hist_open_per_strategy")
    assert [m.value for m in at.markdown if "hx-table" in m.value] == trades_html

    # Collapse all / Expand all: one section, then the whole tab
    _click(at, "hxall_hist_day_off")
    h = _heads(at)
    import history_view as HV
    assert all(h[k].startswith("▸") for k in HV.B_DAY)
    assert h["hist_open_days"].startswith("▾") and h["hist_open_since_daily"].startswith("▾")
    _click(at, "hxall_hist_day_on")
    assert all(v.startswith("▾") for v in _heads(at).values())
    _click(at, "hxall_hist_all_off")
    assert all(v.startswith("▸") for v in _heads(at).values())
    assert "hx-kpis" in _html(at), "the since-start KPI row stays visible"
    _click(at, "hxall_hist_since_on")
    h = _heads(at)
    assert all(h[k].startswith("▾") for k in h if k.startswith("hist_open_since"))
    assert h["hist_open_trades"].startswith("▸")
    _click(at, "hxall_hist_all_on")
    assert all(v.startswith("▾") for v in _heads(at).values())


def test_trade_triggers_blocks_stay_minimised():
    d = tempfile.mkdtemp()
    today = str(feeds.today_ist())
    write(os.path.join(d, "trade_triggers.jsonl"),
          [sig(today, "10:00", "S1 ORB breakout", net=1200.0, charges=90.0, reason="TARGET 1:2"),
           sig(today, "10:30", "S4 VWAP pullback", side="PE", status="SKIPPED", shadow=True,
               skip="daily trade limit", net=-300.0, reason="STOP LOSS")])
    prefs = os.path.join(d, "ui_prefs.json")
    at = _app(d, prefs)
    at.session_state["tab"] = "triggers"
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    h = _heads(at)
    assert set(h) == {"trig_open_results", "trig_open_open", "trig_open_table", "trig_open_strategy",
                      "trig_open_shadow"}, h                    # simulator: no levels / chart blocks
    assert h["trig_open_shadow"].startswith("▾ Skipped by limits (shadow) (1)")
    _click(at, "hxc_trig_open_table")
    _click(at, "hxc_trig_open_results")
    for _ in range(3):
        at.run()
    at.session_state["tab"] = "history"
    at.run()
    at.session_state["tab"] = "triggers"
    at.run()
    h = _heads(at)
    assert h["trig_open_table"].startswith("▸ Today's triggers (2)") and h["trig_open_results"].startswith("▸")
    assert "Simulator running" in _html(at), "warnings stay visible"
    _click(at, "hxall_trig_all_off")
    assert all(v.startswith("▸") for v in _heads(at).values())
    _click(at, "hxall_trig_all_on")
    assert all(v.startswith("▾") for v in _heads(at).values())
