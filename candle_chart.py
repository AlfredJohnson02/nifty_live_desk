"""The session candle chart (Nifty futures candles · VWAP · opening range band · ▲▼ entries · ● exits), shared by
"Session replay" (Trades & Claude – History drill-down) and the Overview tab's "Live chart".

  render_candle_chart(candles, trades, key_prefix, live=False, default_tf=5)
        Session replay: the "Candles (minutes)" slider (<key_prefix>_tf) and strategy_charts.session_figure as a
        Streamlit chart (<key_prefix>_replay). Unchanged look and keys.
  render_overview(s, status, data_dir, height, every)
        Overview: the same figure on today's LIVE data, plus volume bars under the candles, a "Candles (minutes)"
        slider (default 3), a time window 09:15-15:30 and "Follow live".
        Live data = the desk's state: its 1-min Nifty FUTURES candles (backfill from 09:15 + live ticks; the last
        candle is the one forming) and today's Engine A trades. Drawn by the self-updating chart component
        (livechart.py /fig?kind=session): it redraws in place on the desk's refresh with Plotly.react and a fixed
        uirevision, so zoom / pan survive refreshes (a Streamlit chart is re-created whenever its data changes).
        Desk stopped / no candles: the last saved session (data/session/<day>/futures_1m.csv), with a note.
"""
import importlib
import inspect
import os
from datetime import time as dtime, timedelta
from typing import List, Optional

import streamlit as st

import paths as P
import strategy_charts as SC
import strategy_history as SH
import strategy_view as SV

TFS = [1, 3, 5, 15]
DAY_START, DAY_END = dtime(9, 15), dtime(15, 30)


def render_candle_chart(candles: List[dict], trades: List[dict], key_prefix: str, live: bool = False,
                        default_tf: int = 5, height: int = 440):
    """Session replay's slider + chart (live=False). Returns the chosen candle minutes."""
    tf = st.select_slider("Candles (minutes)", TFS, value=default_tf, key=f"{key_prefix}_tf")
    if not live:
        SV._show(SC.session_figure(candles, trades, tf=tf, height=height), f"{key_prefix}_replay")
    return tf


# --------------------------------------------------------------------------------------------- data (pure)
def live_candles(s: Optional[dict]) -> List[dict]:
    """The state's 1-min futures candles of the session, 09:15 onwards (the forming candle is the last one)."""
    out = []
    for c in (s or {}).get("candles") or []:
        try:
            if SC.OPEN_MIN <= SC._mins(c["t"]) <= SC.CLOSE_MIN:
                out.append(c)
        except (KeyError, TypeError, ValueError):
            continue
    return out


def live_trades(s: Optional[dict]) -> List[dict]:
    """Today's Engine A trades (closed + the open one) as session_figure rows: entry ▲▼ at fut_entry, exit ● at
    fut_exit (closed trades only), coloured by net P&L."""
    s = s or {}
    rows = list(s.get("trades") or [])
    op = s.get("open_trade")
    if op and not any(t.get("id") and t.get("id") == op.get("id") for t in rows):
        rows.append(op)
    out = []
    for t in rows:
        closed = t.get("exit") is not None and t.get("closed")
        out.append({"opened": t.get("opened_s") or t.get("opened"), "closed": t.get("closed") if closed else None,
                    "fut_entry": t.get("fut_entry"), "fut_exit": t.get("fut_exit") if closed else None,
                    "side": t.get("side"), "net": t.get("net"), "option": t.get("symbol"), "entry": t.get("entry"),
                    "lots": t.get("lots"), "capital_used": t.get("capital_used"),
                    "exit_reason": t.get("status") if closed else "OPEN"})
    return out


def trigger_trades(s: Optional[dict]) -> List[dict]:
    """Today's Trade Triggers trades (taken, not shadow; open + closed) as session_figure rows (entry ▲▼ at the
    futures entry, exit ● at the futures exit), from the engine's published state."""
    import trigger_trades as TT
    tr = (s or {}).get("triggers") or {}
    day = (s or {}).get("session_date") or str((s or {}).get("time_ist", ""))[:10]
    sigs = [g for g in tr.get("signals") or [] if str(g.get("created", ""))[:10] == day]
    df = TT.live_frame(sigs, tr.get("open_trades") or [])
    if not len(df):
        return []
    return [{k: (None if v != v else v) for k, v in r.items()} for r in df.to_dict("records")]


def window_for(candles: List[dict], w0: str, w1: str, follow: bool):
    """("HH:MM", "HH:MM") to show. Follow live: the same width, ending at the latest candle (never before 09:15)."""
    if not follow or not candles:
        return w0, w1
    width = SC._mins(w1) - SC._mins(w0)
    end = SC._mins(candles[-1]["t"])
    return SC._hm(max(SC.OPEN_MIN, end - width)), SC._hm(end)


def figure(candles, trades, tf=3, height=440, w0="09:15", w1="15:30", follow=True):
    """The Overview chart: session_figure with volume bars and the time window."""
    if not candles:
        return None
    tf = int(tf) if int(tf) in TFS else 3
    return SC.session_figure(candles, trades or [], tf=tf, height=height, volume=True,
                             window=window_for(candles, w0, w1, follow))


def live_figure(s: Optional[dict], height: int = 440, tf: int = 3, w0="09:15", w1="15:30", follow=True,
                who: str = "engine"):
    """For the chart server: the Overview chart from the desk's latest state, or None before the first candle.
    who: whose entries / exits are marked: "engine" (Engine A, the Overview) or "triggers" (Trade Triggers)."""
    trades = trigger_trades(s) if who == "triggers" else live_trades(s)
    return figure(live_candles(s), trades, tf, height, w0, w1, follow)


def last_session_day(data_dir: str, before: Optional[str] = None) -> Optional[str]:
    """The newest LIVE session folder with saved 1-min futures (data/session/<day>/futures_1m.csv)."""
    root = SH.paths(data_dir, "LIVE")["session"]
    try:
        days = sorted((d for d in os.listdir(root) if os.path.exists(os.path.join(root, d, "futures_1m.csv"))),
                      reverse=True)
    except OSError:
        return None
    for d in days:
        if not before or d <= before:
            return d
    return None


def saved_session(data_dir: str, day: str):
    """(candles, trades) of a saved LIVE day: futures_1m.csv and Engine A's real trades of that day."""
    import trades_core as TC
    candles = SH.day_candles(data_dir, "LIVE", day)
    try:
        df = TC.load_real_trades(day, day, data_dir)
        trades = df.where(df.notna(), None).to_dict("records")
    except Exception as e:
        print(f"[chart] trades of {day}: {e}")
        trades = []
    return candles, trades


# --------------------------------------------------------------------------------------------- Overview
def _ensure_current():
    """A long-running app keeps modules it imported before an update (runOnSave = false): this module can then be
    new while livechart / strategy_charts are old, and the calls below fail ("unexpected keyword argument 'extra'").
    Reload exactly those two when they lack what this module needs; the reloaded livechart then replaces a chart
    server started by its old code (livechart.render -> SERVER_VERSION)."""
    import livechart
    for mod, func, param in ((SC, "session_figure", "volume"), (livechart, "render", "extra")):
        try:
            if param not in inspect.signature(getattr(mod, func)).parameters:
                importlib.reload(mod)
        except Exception as e:                       # never break the page over this check
            print(f"[chart] could not reload {mod.__name__}: {e}")


def _closed(s, status) -> bool:
    if not s:
        return True
    if status in ("live", "simulating"):
        return False
    return status in ("closed", "offline", "stopped", None) or SC.market_closed(s)


def controls(key_prefix="ov_chart"):
    """Candles (minutes), time window, Follow live. Returns (tf, "HH:MM", "HH:MM", follow)."""
    a, b, c = st.columns([1.3, 3, 0.9], vertical_alignment="bottom")
    with a:
        tf = st.select_slider("Candles (minutes)", TFS, value=3, key=f"{key_prefix}_tf")
    with b:
        w = st.slider("Time window", min_value=DAY_START, max_value=DAY_END, value=(DAY_START, DAY_END),
                      step=timedelta(minutes=5), format="HH:mm", key=f"{key_prefix}_window",
                      help="The part of the day on screen. With Follow live on, the window keeps its width and "
                           "ends at the latest candle. Drag / zoom the chart to look further back.")
    with c:
        follow = st.toggle("Follow live", value=True, key=f"{key_prefix}_follow")
    return tf, w[0].strftime("%H:%M"), w[1].strftime("%H:%M"), follow


def render_overview(s: Optional[dict], status: Optional[str] = None, data_dir: Optional[str] = None,
                    height: int = 440, every: int = 5):
    """live (the desk has today's candles): the self-updating chart; else the last saved session (static)."""
    data_dir = data_dir or P.DATA_DIR
    _ensure_current()
    st.markdown(SV.CSS, unsafe_allow_html=True)       # .sa-* classes only (the "market closed" note)
    candles = live_candles(s)
    if candles:
        day, live, trades = s.get("session_date") or str(s.get("time_ist", ""))[:10], True, None
        closed = _closed(s, status)
    else:                                              # desk stopped / no ticks yet: the last saved session
        day, live, closed = last_session_day(data_dir), False, True
        candles, trades = saved_session(data_dir, day) if day else ([], [])
    if closed and day:
        st.markdown(f"<div class='sa-closed'>Market closed – last session ({SC.short_date(day)})</div>",
                    unsafe_allow_html=True)
    if not candles:
        st.info("No futures candles yet: the chart starts with the first ticks after 09:15.")
        return
    tf, w0, w1, follow = controls()
    if live:
        import livechart
        livechart.render(height, every, False, tf, 0, kind="session",
                         extra=f"w0={w0}&w1={w1}&follow={1 if follow else 0}")
    else:
        SV._show(figure(candles, trades, tf, height, w0, w1, follow), "ov_chart_saved")


def render_live_chart(s: Optional[dict], key_prefix: str, status: Optional[str] = None, height: int = 440,
                      every: int = 5, who: str = "triggers"):
    """The Overview's simple live chart (candles, VWAP, opening range, entry / exit markers, volume bars, candle
    slider, time window, Follow live) for another tab, with its own widget keys (<key_prefix>_tf / _window / _follow)
    and the entries / exits of `who`. Nothing when the desk has no candles of today."""
    _ensure_current()
    if not live_candles(s):
        st.info("The live chart starts with the first futures ticks after 09:15.")
        return
    if _closed(s, status):
        st.markdown(f"<div class='sa-closed'>Market closed – last session "
                    f"({SC.short_date(s.get('session_date') or str(s.get('time_ist', ''))[:10])})</div>",
                    unsafe_allow_html=True)
    tf, w0, w1, follow = controls(key_prefix)
    import livechart
    livechart.render(height, every, False, tf, 0, kind="session",
                     extra=f"w0={w0}&w1={w1}&follow={1 if follow else 0}&who={who}")
