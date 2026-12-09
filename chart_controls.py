"""Streamlit controls under the 'Order flow & footprint' price chart (one set, keys <prefix>_...):

  timeframe   "Candles (minutes)" slider 1-15 + quick buttons 1m / 3m / 5m / 15m
  window      09:15-15:30 range slider + quick buttons (Last 15m, 30m, 1h, 2h, Full day) + Follow live
  profile     row size (5 / 10 / 25 pts), value area %, period (session / visible range)
  levels      VWAP, opening range, POC / VAH / VAL, previous day high / low / close
  order flow  delta bars, CVD, volume bars

Values live in st.session_state (set once with setdefault, then owned by the widgets), so they survive refreshes.
query(prefix) turns them into the chart server's query string (livechart /fig?kind=orderflow).
"""
from datetime import datetime, time as dtime, timedelta

import streamlit as st

TFS = [1, 2, 3, 5, 10, 15]
QUICK_TF = ["1m", "3m", "5m", "15m"]
QUICK_WIN = {"Last 15m": 15, "30m": 30, "1h": 60, "2h": 120, "Full day": 0}
DAY_START, DAY_END = dtime(9, 15), dtime(15, 30)
LEVELS = {"vwap": "VWAP", "or": "Opening range", "va": "POC / VAH / VAL", "pd": "Prev day H / L / C"}
PANELS = {"delta": "Delta bars", "cvd": "CVD", "vol": "Volume bars"}


def _defaults(kp):
    ss = st.session_state
    ss.setdefault(f"{kp}_tf", 3)
    ss.setdefault(f"{kp}_win", (DAY_START, DAY_END))
    ss.setdefault(f"{kp}_follow", True)
    ss.setdefault(f"{kp}_row", 5)
    ss.setdefault(f"{kp}_vap", 70)
    ss.setdefault(f"{kp}_prof", "Session")
    for k in LEVELS:
        ss.setdefault(f"{kp}_lv_{k}", True)
    for k in PANELS:
        ss.setdefault(f"{kp}_pan_{k}", True)


def _quick_tf(kp):
    v = st.session_state.get(f"{kp}_tfq")
    if v:
        st.session_state[f"{kp}_tf"] = int(v[:-1])
    st.session_state[f"{kp}_tfq"] = None


def _quick_win(kp, latest):
    v = st.session_state.get(f"{kp}_winq")
    if v:
        mins = QUICK_WIN[v]
        if mins:
            end = datetime.combine(datetime.today(), _t(latest))
            start = max(datetime.combine(end.date(), DAY_START), end - timedelta(minutes=mins))
            st.session_state[f"{kp}_win"] = (start.time(), end.time())
        else:
            st.session_state[f"{kp}_win"] = (DAY_START, DAY_END)
        st.session_state[f"{kp}_follow"] = True
    st.session_state[f"{kp}_winq"] = None


def _t(hhmm) -> dtime:
    try:
        h, m = map(int, str(hhmm)[:5].split(":"))
        t = dtime(h, m)
    except (TypeError, ValueError):
        return DAY_END
    return min(max(t, DAY_START), DAY_END)


def render(kp="of", latest="15:30"):
    """Draw the controls (call it under the chart). latest = the last candle's "HH:MM" (quick window buttons)."""
    _defaults(kp)
    pills = getattr(st, "pills", None)
    a, b = st.columns([1, 1.5], gap="large")
    with a:
        st.select_slider("Candles (minutes)", TFS, key=f"{kp}_tf")
        if pills:
            pills("Timeframe", QUICK_TF, key=f"{kp}_tfq", on_change=_quick_tf, args=(kp,), selection_mode="single",
                  label_visibility="collapsed")
    with b:
        st.slider("Time window", min_value=DAY_START, max_value=DAY_END, step=timedelta(minutes=5), format="HH:mm",
                  key=f"{kp}_win", help="Follow live on: the window keeps its width and ends at the latest candle. "
                                        "Off: it stays where you put it (scroll back to the open and stay there).")
        c1, c2 = st.columns([3, 1], vertical_alignment="center")
        with c1:
            if pills:
                pills("Window", list(QUICK_WIN), key=f"{kp}_winq", on_change=_quick_win, args=(kp, latest),
                      selection_mode="single", label_visibility="collapsed")
        with c2:
            st.toggle("Follow live", key=f"{kp}_follow")
    with st.expander("Volume profile · levels · order flow panels", expanded=False):
        p1, p2, p3 = st.columns(3)
        with p1:
            st.markdown("**Volume profile**")
            st.select_slider("Price row (points)", [5, 10, 25], key=f"{kp}_row",
                             help="The collector stores volume in 5-point levels, so 5 points is the finest row.")
            st.select_slider("Value area %", list(range(50, 95, 5)), key=f"{kp}_vap")
            st.radio("Period", ["Session", "Visible range"], key=f"{kp}_prof", horizontal=True)
        with p2:
            st.markdown("**Levels**")
            for k, lab in LEVELS.items():
                st.checkbox(lab, key=f"{kp}_lv_{k}")
        with p3:
            st.markdown("**Order flow**")
            for k, lab in PANELS.items():
                st.checkbox(lab, key=f"{kp}_pan_{k}")


def values(kp="of") -> dict:
    _defaults(kp)
    ss = st.session_state
    w = ss[f"{kp}_win"]
    return {"tf": int(ss[f"{kp}_tf"]), "w0": w[0].strftime("%H:%M"), "w1": w[1].strftime("%H:%M"),
            "follow": bool(ss[f"{kp}_follow"]), "row": int(ss[f"{kp}_row"]), "vap": int(ss[f"{kp}_vap"]),
            "prof": "visible" if ss[f"{kp}_prof"] == "Visible range" else "session",
            "lv": [k for k in LEVELS if ss[f"{kp}_lv_{k}"]], "pan": [k for k in PANELS if ss[f"{kp}_pan_{k}"]]}


def query(kp="of") -> str:
    v = values(kp)
    return (f"w0={v['w0']}&w1={v['w1']}&follow={1 if v['follow'] else 0}&row={v['row']}&vap={v['vap']}"
            f"&prof={v['prof']}&lv={','.join(v['lv'])}&pan={','.join(v['pan'])}")


# ------------------------------------------------------------------ the original footprint's adjustments (fpc_)
FP_ROWS = [5, 10, 25]                # the collector stores volume in 5-point levels: 1-point rows do not exist
FP_CELLS = {"sxb": "sell × buy", "delta": "delta", "vol": "volume"}


def _fp_defaults(kp, tf, n_bars):
    """First visit: the original view (sidebar timeframe, the last n_bars bars, following live)."""
    ss = st.session_state
    ss.setdefault(f"{kp}_tf", tf if tf in TFS else 3)
    mins = max(5, -(-int(n_bars) * int(ss[f"{kp}_tf"]) // 5) * 5)
    start = datetime.combine(datetime.today(), DAY_END) - timedelta(minutes=mins)
    ss.setdefault(f"{kp}_win", (max(DAY_START, start.time()), DAY_END))
    ss.setdefault(f"{kp}_follow", True)
    ss.setdefault(f"{kp}_row", 5)
    ss.setdefault(f"{kp}_cell", "sxb")
    ss.setdefault(f"{kp}_ratio", 3)
    ss.setdefault(f"{kp}_delta", False)
    ss.setdefault(f"{kp}_cvd", False)


def render_footprint(kp="fpc", latest="15:30", tf=3, n_bars=12):
    """Controls under the Order flow tab's footprint."""
    _fp_defaults(kp, tf, n_bars)
    pills = getattr(st, "pills", None)
    a, b = st.columns([1, 1.5], gap="large")
    with a:
        st.select_slider("Footprint candles (minutes)", TFS, key=f"{kp}_tf")
        if pills:
            pills("Footprint timeframe", QUICK_TF, key=f"{kp}_tfq", on_change=_quick_tf, args=(kp,),
                  selection_mode="single", label_visibility="collapsed")
    with b:
        st.slider("Footprint time window", min_value=DAY_START, max_value=DAY_END, step=timedelta(minutes=5),
                  format="HH:mm", key=f"{kp}_win",
                  help="Follow live on: the window keeps its width and ends at the latest bar. "
                       "Off: it stays where you put it (scroll back to the open).")
        c1, c2 = st.columns([3, 1], vertical_alignment="center")
        with c1:
            if pills:
                pills("Footprint window", list(QUICK_WIN), key=f"{kp}_winq", on_change=_quick_win,
                      args=(kp, latest), selection_mode="single", label_visibility="collapsed")
        with c2:
            st.toggle("Follow live", key=f"{kp}_follow")
    c = st.columns(4)
    with c[0]:
        st.select_slider("Price row (points)", FP_ROWS, key=f"{kp}_row",
                         help="Volume is collected in 5-point price levels, so 5 points is the finest row; "
                              "10 / 25 merge whole levels.")
    with c[1]:
        st.radio("Cell display", list(FP_CELLS), format_func=FP_CELLS.get, key=f"{kp}_cell", horizontal=True)
    with c[2]:
        st.radio("Imbalance ratio", [2, 3, 4], format_func=lambda v: f"{v}x", key=f"{kp}_ratio", horizontal=True)
    with c[3]:
        st.checkbox("Delta bars", key=f"{kp}_delta")
        st.checkbox("CVD", key=f"{kp}_cvd")


def footprint_values(kp="fpc", tf=3, n_bars=12) -> dict:
    _fp_defaults(kp, tf, n_bars)
    ss = st.session_state
    w = ss[f"{kp}_win"]
    return {"tf": int(ss[f"{kp}_tf"]), "w0": w[0].strftime("%H:%M"), "w1": w[1].strftime("%H:%M"),
            "follow": bool(ss[f"{kp}_follow"]), "row": int(ss[f"{kp}_row"]), "cell": ss[f"{kp}_cell"],
            "ratio": int(ss[f"{kp}_ratio"]), "delta": bool(ss[f"{kp}_delta"]), "cvd": bool(ss[f"{kp}_cvd"])}


def footprint_query(kp="fpc", tf=3, n_bars=12) -> str:
    v = footprint_values(kp, tf, n_bars)
    return (f"fw0={v['w0']}&fw1={v['w1']}&ffollow={1 if v['follow'] else 0}&row={v['row']}&cell={v['cell']}"
            f"&ratio={v['ratio']}&delta={1 if v['delta'] else 0}&cvd={1 if v['cvd'] else 0}")
