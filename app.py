"""Nifty Options Live Desk: one page that collects Upstox data, analyses it and suggests trades.

    pip install -r requirements.txt            (once)
    streamlit run app.py                       (opens http://localhost:8501)

In the sidebar: log in to Upstox (once each morning), then press Start. Weekends: choose the Simulator.
Everything shown is a rule-based reading of the data for your own decisions, not financial advice.
"""
import os
import sys
import time
from datetime import datetime, time as dtime

import feeds

import pandas as pd
import plotly.graph_objects as go
import plotly.io as pio
import streamlit as st
from plotly.subplots import make_subplots

import candle_chart
import devreload
devreload.reload_changed()                 # display modules updated since the app started (no restart needed)
import collector as C
import footprint_view
import history_store as HS
import reset_history as RH
import livechart
import profile_view
import strategy_view
import trigger_history_view
import triggers_view
import history_view
import triggers as TRIG
import oi_analysis as OIA
from config import STRIKES_EACH_SIDE
from charts import tidy, regroup_flow, footprint_figure
import charts as charts_mod

# ----------------------------------------------------------------------------- look and feel
GREEN, RED, AMBER, BLUE, NAVY = "#22c55e", "#ef4444", "#f59e0b", "#3b82f6", "#93c5fd"
PURPLE, GREY, INK, MUTED, LINE = "#a78bfa", "#9ca3af", "#e5e7eb", "#9ca3af", "#2a2a2a"
GRID = "#1a1a1a"

st.set_page_config(page_title="Nifty Options Live Desk", layout="wide", page_icon="📈")
pio.templates.default = "plotly_dark"

st.markdown("""
<style>
/* no fade / flash while the page refreshes: keep old content fully visible until the new one is drawn */
[data-stale="true"], .stale-element, [data-testid="stElementContainer"][data-stale] {opacity: 1 !important;
    transition: none !important;}
div[data-testid="stStatusWidget"] {visibility: hidden;}
.block-container {padding-top: 3.6rem; padding-bottom: 2rem; padding-left: 1.5rem; padding-right: 1.5rem; max-width: 100%;}
h1, h2, h3 {color:#f3f4f6;}
.kpis {display:grid; grid-template-columns: repeat(var(--n, 8), minmax(0, 1fr)); gap:12px; margin: 4px 0 16px 0;}
@media (max-width: 1350px) {.kpis {grid-template-columns: repeat(4, minmax(0, 1fr));}}
@media (max-width: 700px) {.kpis {grid-template-columns: repeat(2, minmax(0, 1fr));}}
.kpi {background:#0d0d0d; border:1px solid #2a2a2a; border-radius:12px; padding:11px 14px;
      box-shadow:none;}
.kpi .lbl {font-size:11.5px; color:#9ca3af; text-transform:uppercase; letter-spacing:.05em;}
.kpi .val {font-size:21px; font-weight:700; color:#f3f4f6; margin-top:3px; white-space:nowrap;
           overflow:hidden; text-overflow:ellipsis;}
.kpi .sub {font-size:12.5px; margin-top:2px; color:#9ca3af; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;}
.up {color:#22c55e !important;} .down {color:#ef4444 !important;} .warn {color:#f59e0b !important;}
.card {background:#0d0d0d; border:1px solid #2a2a2a; border-radius:14px; padding:16px 18px;
       box-shadow:none; height:100%;}
.sec {font-size:17px; font-weight:700; color:#f3f4f6; margin:22px 0 8px 0; display:flex; gap:10px; align-items:baseline;}
.sec small {font-size:12.5px; font-weight:400; color:#9ca3af;}
.lbl {font-size:11.5px; color:#9ca3af; text-transform:uppercase; letter-spacing:.05em;}
.pill {display:inline-block; padding:3px 11px; border-radius:999px; font-size:12px; font-weight:700; color:#fff;}
.chip {display:inline-block; background:#161616; border:1px solid #2a2a2a; border-radius:999px; padding:2px 10px;
       margin:4px 5px 0 0; font-size:12.5px; color:#d1d5db;}
.stats {display:flex; gap:22px; flex-wrap:wrap; margin:10px 0 6px 0;}
.stat .l {font-size:11px; color:#9ca3af; text-transform:uppercase; letter-spacing:.05em;}
.stat .v {font-size:19px; font-weight:700; color:#f3f4f6;}
.bar {background:#1f1f1f; border-radius:999px; height:8px; width:100%; margin:6px 0 2px 0; overflow:hidden;}
.bar > div {height:8px; border-radius:999px;}
table.chk {width:100%; border-collapse:collapse; font-size:13.5px;}
table.chk td, table.chk th {padding:7px 8px; border-bottom:1px solid #222; text-align:left; vertical-align:top;}
table.chk th {color:#9ca3af; font-weight:600; font-size:11.5px; text-transform:uppercase; letter-spacing:.04em;}
.ok, .no {display:inline-block; width:22px; height:22px; line-height:22px; text-align:center; border-radius:6px;
          font-size:13px; font-weight:800;}
.ok {background:#14532d; color:#86efac;} .no {background:#1f1f1f; color:#6b7280;}
.muted {color:#9ca3af; font-size:13px;}
.banner {border-radius:12px; padding:10px 16px; margin:0 0 12px 0; font-size:14.5px; border:1px solid #2a2a2a; background:#0d0d0d;}
</style>
""", unsafe_allow_html=True)


@st.cache_resource
def get_collector():
    return C.Collector()


col = get_collector()
if not (hasattr(col, "trigger_cfg") and hasattr(col, "profile_cfg") and hasattr(col.trigger_cfg, "eff")
        and hasattr(col.trigger_cfg, "max_capital_per_day")
        and hasattr(col, "resume_note")):          # collector cached from older code (app edited while running): replace it
    import importlib
    try:
        col.stop()
    except Exception:
        pass
    importlib.reload(C)
    get_collector.clear()
    col = get_collector()
livechart.start(lambda: col.state, running=lambda: col.running(), status=lambda: col.status)


def show(fig, key):
    # A fixed key keeps the same chart on screen between refreshes, so Plotly updates it in place
    # (no blank-and-redraw flash). uirevision keeps your zoom / pan / hidden legend items too.
    fig.update_layout(uirevision=key, transition=dict(duration=0))
    cfg = {"displaylogo": False, "modeBarButtonsToRemove": ["lasso2d", "select2d"]}
    try:
        st.plotly_chart(fig, width="stretch", config=cfg, key=key)
    except TypeError:
        st.plotly_chart(fig, use_container_width=True, config=cfg, key=key)


def btn(container, label, **kw):
    try:
        return container.button(label, width="stretch", **kw)
    except TypeError:
        return container.button(label, use_container_width=True, **kw)


def table(df, **kw):
    try:
        st.dataframe(df, hide_index=True, width="stretch", **kw)
    except Exception:
        st.dataframe(df, hide_index=True, use_container_width=True, **kw)


def k(x, d=1):
    if x is None or (isinstance(x, float) and pd.isna(x)):
        return "-"
    x = float(x)
    for div, suf in ((1e7, "Cr"), (1e5, "L"), (1e3, "k")):
        if abs(x) >= div:
            return f"{x / div:.{d}f}{suf}"
    return f"{x:.0f}"


def num(x, fmt="{:,.2f}"):
    return "-" if x is None else fmt.format(x)


def kpi(label, value, sub=None, tone=""):
    return (f"<div class='kpi'><div class='lbl'>{label}</div><div class='val {tone if tone == 'warn' else ''}'>{value}</div>"
            f"<div class='sub {tone}'>{sub if sub else '&nbsp;'}</div></div>")


def kpis(items):
    st.markdown(f"<div class='kpis' style='--n:{len(items)}'>" + "".join(items) + "</div>", unsafe_allow_html=True)


def sec(title, note=""):
    st.markdown(f"<div class='sec'>{title}<small>{note}</small></div>", unsafe_allow_html=True)


# ============================================================================= sidebar (controls)
st.sidebar.markdown("## 📈 Live Desk")
st.sidebar.caption("DATA")
sources = ["Upstox (live)", "Simulator (practice)"]
src = st.sidebar.radio("Data source", sources, index=1 if col.source == "sim" else 0, label_visibility="collapsed")
FEEDS = {"WebSocket": "ws", "REST polling": "rest"}
feed_mode = getattr(col, "feed_mode", "ws")
if src.startswith("Upstox"):
    feed_lbl = st.sidebar.radio("Data feed", list(FEEDS), index=0 if feed_mode != "rest" else 1, horizontal=True,
                                help="WebSocket (Upstox Market Data Feed V3): every futures update feeds the order "
                                     "flow; falls back to REST polling by itself if the stream goes stale. "
                                     "REST polling: the option chain + futures quote every ~2 s.")
    feed_mode = FEEDS[feed_lbl]
use_claude = st.sidebar.checkbox("Claude reviews setups (Pro via Claude Code)", value=col.cfg.analyst.enabled)
speed = 30.0
sim_seed, sim_start = None, None
if src.startswith("Sim"):
    speed = st.sidebar.select_slider("Simulator speed (x real time)", [1, 5, 10, 30, 60, 120], value=30)
    if "sim_start" not in st.session_state:
        st.session_state["sim_start"] = dtime(9, 15)
    if st.sidebar.button("⏩ Jump to now (IST)", help="Set the start time to the current India time; the "
                                                     "simulator fast-forwards the day up to it, then runs live"):
        n = feeds.now_ist()
        st.session_state["sim_start"] = max(dtime(9, 15), min(dtime(15, 29), dtime(n.hour, n.minute)))
    sim_start = st.sidebar.time_input("Simulator start time", key="sim_start", step=60,
                                      help="09:15 = watch the whole day. Later = fast-forward 09:15 to this time "
                                           "through the catch-up path (no alerts or Claude), then run at the speed "
                                           "above.")
    sim_seed = int(st.sidebar.number_input("Simulator seed", 0, 999, C.default_sim_seed(feeds.today_ist()), 1,
                                           help="Same seed = same synthetic day, so a restart resumes it."))

b1, b2 = st.sidebar.columns(2)
running = col.running()
ENGINE_MODULES = ("trade_block", "paper_exit", "desk_commands", "history_store", "paper_results", "triggers",
                  "trigger_bridge", "strategy_journal", "state", "orderflow", "strategy", "ws_feed", "collector")


def fresh_collector(old):
    """⟳ Restart / ▶ Start after a code update: the desk's engine modules are reloaded (in dependency order) and a
    NEW Collector is built, so the desk really runs the current code (a cached Collector keeps its old methods, and
    the engines' modules are never hot-reloaded while they run). Sidebar settings carry over."""
    import importlib
    files = [sys.modules[m].__file__ for m in ENGINE_MODULES if m in sys.modules]
    newest = max((os.path.getmtime(f) for f in files), default=0)
    if newest <= getattr(old, "created", 0) and getattr(old, "CODE_VERSION", 0) == getattr(C.Collector, "CODE_VERSION", 0):
        return old
    try:
        old.stop()
    except Exception:
        pass
    for m in ENGINE_MODULES:
        if m in sys.modules:
            importlib.reload(sys.modules[m])
    get_collector.clear()
    new = get_collector()
    for k in ("trigger_cfg", "profile_cfg"):
        if hasattr(old, k):
            setattr(new, k, getattr(old, k))
    print(f"[app] desk code updated: new collector (code {new.CODE_VERSION})")
    return new


if btn(b1, "⟳ Restart" if running else "▶ Start", type="primary"):
    col = fresh_collector(col)
    col.start("upstox" if src.startswith("Upstox") else "sim", claude=use_claude, speed=float(speed),
              seed=sim_seed, start_at=sim_start, feed_mode=feed_mode)
    time.sleep(0.3)
    st.rerun()
if btn(b2, "■ Stop", disabled=not running):
    col.stop()
    st.rerun()
want = "upstox" if src.startswith("Upstox") else "sim"
if running and col.source != want:
    st.sidebar.info(f"Press **⟳ Restart** to switch to {src}.")
elif running and want == "upstox" and getattr(col, "feed_mode", "ws") != feed_mode:
    st.sidebar.info("Press **⟳ Restart** to switch the data feed.")

with st.sidebar.expander("🔑 Log in to Upstox (each morning)", expanded=not C.saved_token(col.cfg)):
    if not (col.cfg.upstox.api_key and col.cfg.upstox.api_secret):
        st.warning("Set UPSTOX_API_KEY and UPSTOX_API_SECRET with setx, then restart this app.")
    else:
        st.markdown(f"1. [Open the Upstox login]({C.upstox_login_url(col.cfg)}) and sign in.\n"
                    "2. You land on a page that can't load: copy the **whole address** from the address bar.\n"
                    "3. Paste it here and press **Save token** (once).")
        with st.form("upstox_login", clear_on_submit=True):
            pasted = st.text_input("Redirect address", placeholder="http://127.0.0.1:5000/callback?code=...")
            submitted = st.form_submit_button("Save token")
        if submitted and pasted:
            try:
                C.upstox_exchange(col.cfg, pasted)
                st.success("Upstox token saved for today. Press ▶ Start (or ⟳ Restart).")
            except Exception as e:
                msg = str(e)
                if "UDAPI100057" in msg or "Invalid Auth code" in msg:
                    st.error("That login code was already used or has expired (each code works once). "
                             "If the note below shows a token saved today, you're fine. Otherwise click the login "
                             "link again for a fresh code.")
                else:
                    st.error(f"Upstox refused the login: {msg}")
    st.caption(C.token_age_note())

st.sidebar.caption("DISPLAY")
def _fmt_secs(x):
    return f"{x} s" if x < 60 else f"{x // 60} min"


refresh_s = st.sidebar.select_slider("Auto-refresh the page every", [1, 2, 3, 5, 10, 15, 30, 60, 120, 180, 300, 600],
                                     value=5, format_func=_fmt_secs)
refresh_label = _fmt_secs(refresh_s)
tf = st.sidebar.select_slider("Candle timeframe (minutes)", [1, 2, 3, 5, 10, 15, 30], value=1)
n_candles = st.sidebar.slider("Price chart: candles shown", 20, 375, 150, step=5)
chart_h = st.sidebar.slider("Chart height (pixels)", 500, 1600, 850, step=50)
n_strikes = st.sidebar.slider("Option chain: strikes each side of ATM", 4, max(STRIKES_EACH_SIDE, 12), STRIKES_EACH_SIDE,
                              help="Default and maximum: STRIKES_EACH_SIDE in config.py")
n_bars = st.sidebar.slider("Footprint: candles shown", 5, 40, 12)
with st.sidebar.expander("Trade triggers settings"):
    tc = col.trigger_cfg                    # shared with the running engine: changes apply from the next candle
    st.caption("Automatic paper-trading test: every signal is taken at the breakout, up to the daily limits.")
    codes = [n.split()[0] for n in TRIG.ALL_STRATEGIES]
    names = {n.split()[0]: n for n in TRIG.ALL_STRATEGIES}
    tc.disabled_strategies = tuple(st.multiselect(
        "Disabled strategies", codes, default=[c for c in codes if c in tuple(tc.disabled_strategies or ())],
        format_func=lambda c: names[c], key="trig_disabled",
        help="The engine skips these: no signals, no trades. Default S3 (failed breakout)."))
    tc.max_trades_per_day = int(st.number_input("Max trades per day", 1, 100, int(tc.max_trades_per_day or 10), 1,
                                                key="trig_max_trades"))
    tc.max_capital_per_day = float(st.number_input("Max capital per day, Rs", 50000, 10000000,
                                                   int(tc.max_capital_per_day or 500000), 50000,
                                                   key="trig_max_cap",
                                                   help="Sum of the capital of all trades opened today (not "
                                                        "reduced when a trade exits)."))
    tc.capital_target = float(st.number_input("Capital per trade (target), Rs", 5000, 1000000,
                                              int(tc.capital_target), 5000, key="trig_cap_target"))
    tc.capital_buffer_max = float(st.number_input("Capital per trade (buffer max), Rs", int(tc.capital_target),
                                                  2000000, int(max(tc.capital_buffer_max, tc.capital_target)), 5000,
                                                  key="trig_cap_buffer",
                                                  help="Never more lots than this; 1 lot is always taken (flagged "
                                                       "if above)."))
    tc.rr_t1 = st.number_input("Target (R multiple)", 1.0, 5.0, float(tc.rr_t1), 0.5, key="trig_rr")
    tc.slippage_points = float(st.number_input("Slippage (premium points)", 0.0, 20.0, float(tc.slippage_points),
                                               0.5, key="trig_slip",
                                               help="Added to the entry and taken off the exit."))
    tc.testing_mode = st.toggle("No loss stop / cooldown / one-at-a-time (test mode)",
                                value=bool(getattr(tc, "testing_mode", True)), key="trig_testing",
                                help="On: entries 09:20-15:00, square-off 15:20, every signal its own trade (only the "
                                     "daily limits and the same-strategy guard apply). Off: the older normal limits.")
    if tc.testing_mode:
        tc.testing_entries_until = st.time_input("Entries until", tc.testing_entries_until, step=300,
                                                 help=f"Last entry. Square-off {tc.testing_square_off:%H:%M}.")
    else:
        tc.no_entries_after = st.time_input("No new entries after", tc.no_entries_after, step=300)
        tc.expiry_no_entries_after = st.time_input("Expiry day: no entries after", tc.expiry_no_entries_after, step=300)
    tc.basis_max_dev = st.number_input("Basis warning: max gap from fair (pts)", 10.0, 500.0,
                                       float(tc.basis_max_dev), 5.0)
    trig_min_score = st.slider("Show triggers with score at least", 0, 100, 0, 5)
with st.sidebar.expander("Trades & Claude: capital per trade"):
    sc = col.cfg.strategy                   # shared with the running Engine A: applies from its next trade
    st.caption("Paper sizing for Engine A (option buying only, paper trades). Lots = floor(upper limit ÷ "
               f"(premium × {sc.lot_size})). The entries, stops, 1:2 target and exits don't change.")
    sc.capital_per_trade = float(st.number_input("Capital per trade (target), Rs", 5000, 1000000,
                                                 int(sc.capital_per_trade), 5000, key="sa_cap"))
    sc.capital_buffer_pct = float(st.radio("Band around the target", [5, 10], horizontal=True,
                                           index=0 if int(sc.capital_buffer_pct) == 5 else 1, key="sa_buf",
                                           format_func=lambda v: f"±{v}%"))
    _lo, _hi = sc.capital_per_trade * (1 - sc.capital_buffer_pct / 100), sc.capital_per_trade * (1 + sc.capital_buffer_pct / 100)
    st.caption(f"Band: Rs {TRIG.inr(_lo)} to Rs {TRIG.inr(_hi)} per trade. Below the band: taken, flagged.")
    sc.allow_one_lot_over_cap = st.toggle("If 1 lot costs more than the upper limit, take 1 lot (flagged)",
                                          value=bool(sc.allow_one_lot_over_cap), key="sa_over",
                                          help="Off: the trade is skipped and the reason is saved in the journal.")
with st.sidebar.expander("Reset history"):
    _start = HS.start_date(col.data_dir)
    st.caption("Start the paper-trading test fresh from today. Everything recorded so far (trade triggers, paper "
               "trades, Engine A (Trades & Claude) journal and history, History archives, daily results, saved minute and order-flow data, the last desk state, "
               "Claude's past views) is first zipped into backups/, then removed. Kept: the Upstox login, settings, "
               "and data/profile_history (market data for the Market Profile). The desk is stopped first."
               + (f" History currently starts on {_start}." if _start else ""))
    _items = RH.plan()
    st.caption(f"Would remove {sum(len(i['files']) for i in _items)} files "
               f"({sum(i['bytes'] for i in _items) / 1e6:.1f} MB) in {len(_items)} places.")
    _typed = st.text_input("Type RESET to confirm", key="reset_confirm", placeholder="RESET")
    if st.button("Back up and reset", key="reset_go", disabled=_typed.strip() != "RESET", type="primary"):
        if col.running():
            col.stop()
            if col._thread is not None:
                col._thread.join(timeout=15)       # let the old run finish its last write
        col.state, col.resume_info, col.notice = None, None, None
        col.strat = col.bridge = col.profile = col.store = None   # no old session left in memory
        try:
            _res = RH.reset()
        except Exception as _e:
            st.error(f"Backup failed, nothing was deleted: {_e}")
        else:
            st.session_state.pop("_raw_zip_LIVE", None)
            st.session_state.pop("reset_confirm", None)
            st.cache_data.clear()
            st.cache_resource.clear()               # a fresh collector object on the next run
            st.session_state["_reset_done"] = _res
            st.rerun()
    if st.session_state.get("_reset_done"):
        _res = st.session_state["_reset_done"]
        st.success(f"History reset. Press Start. ({_res['files']} files removed; history now starts from "
                   f"{_res['start']['start_date']}.)")
        if _res["backup"]:
            st.code(_res["backup"], language=None)
        for _p in _res["problems"]:
            st.warning(f"Could not remove {_p}")
with st.sidebar.expander("Market Profile"):
    pc = col.profile_cfg                    # shared with the running profile: recomputed on the next candle
    pc.row_size = float(st.select_slider("Row size (points)", [5, 10, 20], value=int(pc.row_size)))
    pc.period_minutes = int(st.number_input("Period (minutes per letter)", 15, 60, int(pc.period_minutes), 15))
    pc.value_area_pct = st.slider("Value area (%)", 50, 90, int(round(pc.value_area_pct * 100)), 5) / 100
    pc.ib_minutes = int(st.number_input("Initial balance (minutes from 09:15)", 30, 120, int(pc.ib_minutes), 30))
    pc.composite_days = int(st.slider("Composite days", 1, 5, int(pc.composite_days)))
with st.sidebar.expander("Collector log"):
    for t, m in col.log[-25:][::-1]:
        st.text(f"{t} {m}")
st.sidebar.caption("Data is collected every ~2 s in the background; the refresh setting only changes how often "
                   "this page redraws. Rule-based tool for your own decisions. You place every order yourself. "
                   "Not financial advice.")


# ============================================================================= page sections
STATUS_COLOUR = {"live": GREEN, "simulating": BLUE, "error": RED, "stopped": GREY, "starting": AMBER,
                 "connecting": AMBER, "resuming": AMBER, "closed": GREY, "offline": AMBER,
                 "simulation finished": GREY}


def feed_badge():
    """Live Upstox data feed: WebSocket / REST fallback / REST polling, updates per second, last update age, and a
    red "Feed stale" badge when the stream stopped delivering (the desk then polls REST by itself)."""
    fi = getattr(col, "feed_info", None)
    if not fi or col.source != "upstox" or col.status != "live":
        return ""
    parts = [f"Feed: <b>{fi['type']}</b>"]
    if fi.get("ups") is not None:
        parts.append(f"{fi['ups']:.1f} updates/s")
    if fi.get("age") is not None:
        parts.append(f"last futures update {fi['age']:.1f}s ago")
    if fi.get("reconnects"):
        parts.append(f"{fi['reconnects']} reconnects")
    out = "&nbsp;&nbsp;<span class='muted'>" + " · ".join(parts) + "</span>"
    if fi.get("stale"):
        out += f"&nbsp;&nbsp;<span class='pill' style='background:{RED}'>Feed stale</span>"
    elif fi.get("reason") == "WebSocket connecting":
        out += f"&nbsp;&nbsp;<span class='pill' style='background:{AMBER}'>WebSocket connecting</span>"
    return out


def status_strip(s):
    status = col.status or "stopped"
    colour = STATUS_COLOUR.get(status, AMBER)
    age = (datetime.now() - datetime.fromisoformat(s["updated_at"])).total_seconds() if s else None
    left, right = st.columns([6, 1.3])
    with left:
        meta = (f"{s['source']} · market time {s['time_ist'][11:]} IST · data {age:.0f}s old · {col.polls} polls · "
                f"page refresh every {refresh_label}") if s else "no data yet"
        label = col.status_label() if hasattr(col, "status_label") else status.upper()
        st.markdown(f"<span class='pill' style='background:{colour}'>{label}</span>"
                    f"&nbsp;&nbsp;<span class='muted'>{meta}</span>{feed_badge()}", unsafe_allow_html=True)
        if getattr(col, "resume_note", ""):
            st.markdown(f"<div class='muted' style='font-size:12.5px;margin-top:2px'>{col.resume_note}</div>",
                        unsafe_allow_html=True)
    with right:
        btn(st, "🔄 Refresh now", key="refresh_now")
    if age is not None and age > 60 and status == "live":
        st.warning("No fresh data for over a minute. Check the collector log in the sidebar.")
    if col.error:
        st.error(col.error)
    if getattr(col, "notice", None):
        st.warning(col.notice)


def main_kpis(s):
    c = s["context"]
    fut, vwap, spot = s["fut"], s["vwap"], s["spot"]
    chg = c.get("vs_prev_close_pct")
    bias = c.get("bias") or "-"
    btone = "up" if "BULL" in bias else "down" if "BEAR" in bias else ""
    mp = c.get("max_pain")
    kpis([
        kpi("Nifty spot", num(spot), f"{chg:+.2f}% vs prev close" if chg is not None else None,
            "up" if (chg or 0) > 0 else "down" if (chg or 0) < 0 else ""),
        kpi("Futures", num(fut), f"{fut - vwap:+.1f} vs VWAP" if vwap else None,
            "up" if vwap and fut > vwap else "down" if vwap else ""),
        kpi("VWAP", num(vwap)),
        kpi("PCR (OI)", num(c.get("pcr")), "puts ÷ calls OI"),
        kpi("Max pain", num(mp, "{:,.0f}"), f"{mp - spot:+,.0f} pts from spot" if mp else None),
        kpi("ATM IV", f"{c['atm_iv']:.1f}%" if c.get("atm_iv") else "-"),
        kpi("Expected move", f"±{c['expected_move_pts']:,.0f} pts" if c.get("expected_move_pts") else "-",
            f"ATM straddle {num(c.get('atm_straddle'), '{:,.1f}')}"),
        kpi("Chain bias", f"<span class='{btone}'>{bias}</span>", f"score {c.get('bias_score', 0):+d}"),
    ])


def _sugg_colour(g):
    act = g["action"]
    if act == "WAIT":
        return GREY
    return GREEN if "CE" in act or g.get("side") == "CE" else RED if "PE" in act or g.get("side") == "PE" else BLUE


def suggestion_banner(s):
    g = s["suggestion"]
    colour = _sugg_colour(g)
    extra = (f" · {g['symbol']} entry ~{g['entry']:.2f} · SL {g['sl']:.2f} · target {g['target']:.2f}"
             if g.get("symbol") else (" · " + "; ".join(g.get("reasons", [])[:2]) if g.get("reasons") else ""))
    st.markdown(f"<div class='banner' style='border-left:6px solid {colour}'>"
                f"<b style='color:{colour}'>{g['action']}</b>{extra}</div>", unsafe_allow_html=True)


def suggestion_card(s):
    g = s["suggestion"]
    act = g["action"]
    colour = _sugg_colour(g)
    html = (f"<div class='card' style='border-left:7px solid {colour}'>"
            f"<div class='lbl'>Suggestion now · {s['time_ist'][11:16]} IST</div>"
            f"<div style='font-size:32px;font-weight:800;color:{colour};line-height:1.2;margin-top:2px'>{act}</div>")
    if g.get("symbol"):
        html += f"<div style='font-size:16px;font-weight:700;margin-top:2px'>{g['symbol']}</div><div class='stats'>"
        for lab, v in (("Entry ~", f"{g['entry']:.2f}"), ("Stop loss", f"{g['sl']:.2f}"),
                       ("Target", f"{g['target']:.2f}"),
                       ("Risk / lot", f"₹{g['risk_per_lot']:,}" if g.get("risk_per_lot") else "-")):
            html += f"<div class='stat'><div class='l'>{lab}</div><div class='v'>{v}</div></div>"
        html += "</div>"
    if g.get("trigger"):
        html += f"<div style='font-size:14px;margin:4px 0'><b>Trigger:</b> {g['trigger']}</div>"
    if g.get("confirmations") is not None:
        n = g["confirmations"]
        html += (f"<div class='muted' style='margin-top:8px'>{n} of 6 confirmations"
                 f"{' + breakout ✔' if g.get('breakout') else ' · breakout not yet'}</div>"
                 f"<div class='bar'><div style='width:{min(n, 6) / 6 * 100:.0f}%;background:{colour}'></div></div>")
    reasons = g.get("reasons", [])
    if reasons:
        if act == "WAIT":
            html += "<ul style='margin:8px 0 0 18px;font-size:14px'>" + "".join(f"<li>{r}</li>" for r in reasons[:6]) + "</ul>"
        else:
            html += "<div style='margin-top:6px'>" + "".join(f"<span class='chip'>✔ {r}</span>" for r in reasons[:7]) + "</div>"
    o = s.get("open_trade")
    if o:
        pnl = o.get("pnl_per_lot") or 0
        html += (f"<div style='margin-top:12px;padding-top:10px;border-top:1px solid #2a2a2a;font-size:14px'>"
                 f"<b>Open trade</b> {o['symbol']} since {o['opened']} · entry {o['entry']:.2f} · now {num(o['price_now'])}"
                 f" · SL {o['sl']:.2f} · target {o['target']:.2f} · P&amp;L/lot "
                 f"<b style='color:{GREEN if pnl >= 0 else RED}'>₹{pnl:+,}</b></div>")
    st.markdown(html + "</div>", unsafe_allow_html=True)


def checklist_card(s):
    chk = s["checklist"]
    rows = ""
    for a, b in zip(chk["LONG"], chk["SHORT"]):
        req = " <span class='muted'>(required)</span>" if "required" in a["check"] else ""
        name = a["check"].replace(" (required)", "")
        rows += (f"<tr><td><b>{name}</b>{req}</td>"
                 f"<td><span class='{'ok' if a['ok'] else 'no'}'>{'✔' if a['ok'] else '✖'}</span></td>"
                 f"<td><span class='{'ok' if b['ok'] else 'no'}'>{'✔' if b['ok'] else '✖'}</span></td>"
                 f"<td class='muted'>{a['detail']}</td></tr>")
    st.markdown(
        f"<div class='card'><div style='display:flex;justify-content:space-between;align-items:baseline'>"
        f"<div style='font-size:16px;font-weight:700'>Entry checklist</div>"
        f"<div><span class='chip'>CE {chk['LONG_score']}/6</span><span class='chip'>PE {chk['SHORT_score']}/6</span></div></div>"
        f"<div class='muted' style='margin:2px 0 8px 0'>Opening-range breakout required, plus at least 2 others</div>"
        f"<table class='chk'><tr><th>Check</th><th>CE</th><th>PE</th><th>Reading</th></tr>{rows}</table></div>",
        unsafe_allow_html=True)


def candidates(s):
    sec("Best options to buy now", "ranked · lower score is better")
    c1, c2 = st.columns(2)
    for side, box in (("CE", c1), ("PE", c2)):
        rows = s["candidates"].get(side) or []
        box.markdown(f"**{'🟢 Calls — if bullish' if side == 'CE' else '🔴 Puts — if bearish'}**")
        if not rows:
            box.info("No liquid candidates right now")
            continue
        df = pd.DataFrame([{"Option": r["symbol"].replace("NIFTY ", ""), "LTP": r["ltp"], "Entry": r["entry"],
                            "SL": r["sl"], "Target": r["target"], "Risk/lot ₹": r["risk_per_lot"],
                            "Delta": r["delta"], "IV %": r["iv"], "Theta %/day": r["theta_pct_day"],
                            "Spread %": r["spread_pct"], "OI": k(r["oi"]), "Score": r["score"]} for r in rows])
        sty = (df.style.apply(lambda row: ["background-color:#172554;font-weight:700" if row.name == 0 else ""] * len(row), axis=1)
               .format({"LTP": "{:.2f}", "Entry": "{:.2f}", "SL": "{:.2f}", "Target": "{:.2f}", "Risk/lot ₹": "{:,.0f}",
                        "Delta": "{:+.2f}", "IV %": "{:.1f}", "Theta %/day": "{:.1f}", "Spread %": "{:.2f}",
                        "Score": "{:.2f}"}, na_rep="-"))
        with box:
            table(sty)
    st.caption("Score favours delta near 0.55 (ATM / 1 strike ITM), a tight spread, enough OI, low theta cost and IV "
               "not above ATM. SL from the last candle low/high via delta (8–30% of premium); target 2R.")


def order_flow_view(s):
    """Order flow & footprint: 1) price + volume profile + order flow (self-updating chart, controls below);
    2) the live footprint (same component as the Volume Footprint tab, its own settings). s may be None (desk
    stopped): both charts then show the last saved session (livechart / footprint_chart.saved_state)."""
    import chart_controls as CCTL
    import footprint_chart as FCH
    src = s if (s and candle_chart.live_candles(s)) else FCH.saved_state(col.data_dir)
    if not src:
        st.info("No futures data yet: the charts start with the first ticks after 09:15.")
        return
    day = src.get("session_date") or str(src.get("time_ist", ""))[:10]
    if src is not s or candle_chart._closed(s, col.status):
        st.markdown(strategy_view.CSS, unsafe_allow_html=True)
        st.markdown(f"<div class='sa-closed'>Market closed – last session ({SC_short(day)})</div>",
                    unsafe_allow_html=True)
    sec("Price, volume profile and order flow", "Nifty futures · from 09:15 · levels, profile and panels: see below")
    v = CCTL.values("of")
    livechart.render(int(chart_h * 1.25), refresh_s, False, v["tf"], 0, kind="orderflow", extra=CCTL.query("of"))
    CCTL.render("of", latest=(candle_chart.live_candles(src) or [{"t": "15:30"}])[-1]["t"])
    # the ORIGINAL footprint (charts.footprint_figure, as in commit 4ba1a9b), now self-updating so zoom / pan stay,
    # with adjustments below it (keys fpc_*)
    fv = CCTL.footprint_values("fpc", tf, n_bars)
    sec("Footprint", f"{CCTL.FP_CELLS[fv['cell']]} at each price · ▲▼ imbalance ≥{fv['ratio']}x · ● candle POC · "
                     f"{fv['w0']}–{fv['w1']}{' (following live)' if fv['follow'] else ''} · {fv['tf']}-min · "
                     f"{fv['row']}-pt rows")
    fq = CCTL.footprint_query("fpc", tf, n_bars)
    try:
        q = dict(x.split("=", 1) for x in fq.split("&"))
        fp = livechart.footprint_adjusted(charts_mod, src, None, fv["tf"], q)
    except Exception:
        fp = None
    if fp is None:
        st.info("The footprint appears after the first candle closes.")
    else:
        fp_h = int(-(-fp.layout.height // 100) * 100)          # in 100 px steps: the frame is rarely re-created
        livechart.render(fp_h, refresh_s, False, fv["tf"], 0, kind="footprint", extra=fq)
    CCTL.render_footprint("fpc", latest=(candle_chart.live_candles(src) or [{"t": "15:30"}])[-1]["t"], tf=tf,
                          n_bars=n_bars)
    st.caption("Order flow is estimated from 1–2 s snapshots (no exchange buy/sell flag). Use it to confirm, not alone.")


def SC_short(day):
    import strategy_charts as _SC
    return _SC.short_date(day)


CALL_C, PUT_C = OIA.CALL_COLOUR, OIA.PUT_COLOUR          # option chain tab: calls green, puts red

CHAIN_CSS = """<style>
.ocx-wrap {max-height: 770px; overflow-y: auto; border:1px solid #2a2a2a; border-radius:10px;}
table.ocx {width:100%; border-collapse:separate; border-spacing:0; font-size:12.5px; font-variant-numeric:tabular-nums;}
table.ocx td, table.ocx th {padding:2px 7px; line-height:1.35; text-align:right; white-space:nowrap;
    border-bottom:1px solid #1c1c1c;}
table.ocx th {position:sticky; z-index:2; font-weight:700; font-size:11px; text-transform:uppercase;
    letter-spacing:.04em; color:#f3f4f6;}
table.ocx tr.g th {top:0; height:20px; font-size:11.5px; text-align:center;}
table.ocx tr.h th {top:22px; height:20px;}
table.ocx td.k, table.ocx th.k {text-align:center;}
</style>"""


def _vol(x):
    """Volume: '–' when Upstox sent none for the strike."""
    return "–" if x is None or (isinstance(x, float) and pd.isna(x)) else k(x)


def _sk(v):
    return ("+" if (v or 0) > 0 else "") + k(v)


def chain_table_html(rows, atm, spot, walls, heavy):
    """Compact HTML option chain (31 rows fit one screen; sticky header if not): calls green, puts red."""
    cols = [("CE", "oi", "OI"), ("CE", "doi", "ΔOI"), ("CE", "volume", "Vol"), ("CE", "iv", "IV"),
            ("CE", "delta", "Δ"), ("CE", "theta", "Θ"), ("CE", "ltp", "LTP"), (None, "strike", "Strike"),
            ("PE", "ltp", "LTP"), ("PE", "theta", "Θ"), ("PE", "delta", "Δ"), ("PE", "iv", "IV"),
            ("PE", "volume", "Vol"), ("PE", "doi", "ΔOI"), ("PE", "oi", "OI")]
    fmt = {"oi": k, "doi": _sk, "volume": _vol, "iv": lambda v: num(v, "{:.1f}"), "delta": lambda v: num(v, "{:.2f}"),
           "theta": lambda v: num(v, "{:.1f}"), "ltp": lambda v: num(v, "{:.2f}")}
    oi_max = {sd: max([(r.get(sd) or {}).get("oi") or 0 for r in rows] + [1]) for sd in ("CE", "PE")}
    oi_rgb = {"CE": "22,163,74", "PE": "220,38,38"}
    head_bg = {"CE": "#14532d", "PE": "#7f1d1d", None: "#161616"}
    html = [CHAIN_CSS, "<div class='ocx-wrap'><table class='ocx'><thead>",
            f"<tr class='g'><th colspan='7' style='background:{head_bg['CE']};color:{CALL_C}'>Calls (CE)</th>"
            f"<th class='k' style='background:#161616'></th>"
            f"<th colspan='7' style='background:{head_bg['PE']};color:{PUT_C}'>Puts (PE)</th></tr><tr class='h'>"]
    for sd, _, lab in cols:
        cls = " class='k'" if sd is None else ""
        html.append(f"<th{cls} style='background:{head_bg[sd]}'>{lab}</th>")
    html.append("</tr></thead><tbody>")
    for r in rows:
        kk = r["strike"]
        tr = []
        for sd, f, _ in cols:
            if sd is None:
                css, txt = "background-color:#161616;font-weight:700;", f"{kk:,.0f}"
                cls = " class='k'"
            else:
                v = (r.get(sd) or {}).get(f)
                txt, css, cls = fmt[f](v), "", ""
                if (sd == "CE" and kk < spot) or (sd == "PE" and kk > spot):      # in the money
                    css = "background-color:#052e16;" if sd == "CE" else "background-color:#2a0a0a;"
                if f == "oi" and v is not None:
                    css = f"background-color:rgba({oi_rgb[sd]},{0.08 + 0.42 * v / oi_max[sd]:.2f});"
                if f == "doi" and kk in heavy.get(sd, ()):                           # heavy fresh writing
                    css += "color:#f59e0b;font-weight:700;"
            if kk == atm:
                css += "background-color:#422006;font-weight:700;"
            elif kk in walls:
                css += "font-weight:700;"
            tr.append(f"<td{cls} style='{css}'>{txt}</td>")
        html.append("<tr>" + "".join(tr) + "</tr>")
    html.append("</tbody></table></div>")
    return "".join(html)


def _lvl_table(items, side):
    if not items:
        return "<div class='muted'>No strikes with OI on this side of spot.</div>"
    colr = CALL_C if side == "CE" else PUT_C
    body = "".join(f"<tr><td><b style='color:{colr}'>{it['strike']:,}</b></td><td>{k(it['oi'])}</td>"
                   f"<td>{_sk(it['doi']) if it['doi'] is not None else '-'}</td></tr>" for it in items)
    return f"<table class='chk'><tr><th>Strike</th><th>OI</th><th>ΔOI</th></tr>{body}</table>"


def _tone(label):
    return {"Bullish": "up", "Bearish": "down"}.get(label, "")


def oi_analysis_section(s, rows, n_side):
    """Open Interest Analysis: below the chain, above the IV graph. Same live chain rows, every refresh."""
    df = OIA.chain_frame(rows)
    res = OIA.analyze_oi(df, s.get("spot"))
    try:
        age = (datetime.now() - datetime.fromisoformat(s["updated_at"])).total_seconds()
    except Exception:
        age = None
    stale = (col.status not in ("live", "simulating")) or (age is not None and age > 60)
    sec("Open Interest Analysis", f"as of {s['time_ist'][11:19]} IST · {s['time_ist'][:10]} · strikes ATM ±{n_side}"
                                  f" · updates on every refresh")
    if stale:
        st.caption(f"⚠️ Data is not live ({col.status or 'stopped'}"
                   f"{f', {age / 60:.0f} min old' if age and age >= 60 else ''}): showing the last available chain, "
                   f"as of {s['time_ist']} IST.")
    if not res["ok"]:
        st.info(res["note"] or "No open interest data yet.")
        return
    if res.get("note"):
        st.caption(res["note"])
    colour = GREEN if res["pcr_label"] == "Bullish" else RED if res["pcr_label"] == "Bearish" else AMBER
    st.markdown(f"<div class='banner' style='border-left:6px solid {colour};padding:7px 14px'>"
                f"<b>View:</b> {res['summary']}</div>", unsafe_allow_html=True)

    a, b, c_ = st.columns([1, 1, 1.25], gap="small")
    a.markdown(f"<div class='card' style='padding:10px 14px'><div class='lbl'>Key resistance · top Call OI ≥ spot"
               f"</div>{_lvl_table(res['resistance'], 'CE')}</div>", unsafe_allow_html=True)
    b.markdown(f"<div class='card' style='padding:10px 14px'><div class='lbl'>Key support · top Put OI ≤ spot"
               f"</div>{_lvl_table(res['support'], 'PE')}</div>", unsafe_allow_html=True)
    sup, rst, rng = res["imm_support"], res["imm_resistance"], res["range_pts"]
    pcr_v = num(res["pcr"]) if res["pcr"] is not None else "n/a"
    pcrc_v = num(res["pcr_chg"]) if res["pcr_chg"] is not None else "n/a"
    stats = [("Immediate support", f"<span style='color:{PUT_C}'>{sup:,}</span>" if sup else "-"),
             ("Immediate resistance", f"<span style='color:{CALL_C}'>{rst:,}</span>" if rst else "-"),
             ("Expected range", f"{sup:,} – {rst:,} ({rng:,} pts)" if rng is not None else "-"),
             ("PCR (OI)", f"{pcr_v} <span class='{_tone(res['pcr_label'])}'>{res['pcr_label']}</span>"),
             ("PCR (ΔOI)", f"{pcrc_v} <span class='{_tone(res['pcr_chg_label'])}'>{res['pcr_chg_label']}</span>"),
             ("Max pain", num(res["max_pain"], "{:,.0f}") if res["max_pain"] else "-")]
    c_.markdown("<div class='card' style='padding:10px 14px'><table class='chk'>" + "".join(
        f"<tr><td class='muted'>{l_}</td><td style='text-align:right'><b>{v_}</b></td></tr>" for l_, v_ in stats)
        + "</table><div class='muted' style='font-size:11.5px;margin-top:4px'>PCR &gt;1.2 bullish · 0.8–1.2 neutral"
          " · &lt;0.8 bearish (on the strikes shown)</div></div>", unsafe_allow_html=True)

    d, e = st.columns([2, 3], gap="medium")
    labels = ("Long Build-up", "Short Build-up", "Short Covering", "Long Unwinding")
    html = "<div class='card' style='padding:10px 14px'><div class='lbl'>OI build-up · option price vs OI change</div>"
    for side, name, colr in (("CE", "Calls", CALL_C), ("PE", "Puts", PUT_C)):
        html += f"<div style='margin-top:8px;font-weight:700;color:{colr}'>{name}</div>"
        any_ = False
        for lab in labels:
            ks = [x["strike"] for x in res["buildup"] if x[side] == lab]
            if ks:
                any_ = True
                html += (f"<div style='font-size:12.5px;margin-top:2px'><span class='muted'>{lab}:</span> "
                         + ", ".join(f"{x:,}" for x in ks) + "</div>")
        if not any_:
            html += "<div class='muted'>No price change data (needs the previous close).</div>"
        heavy = res["heavy_writing"][side]
        if heavy:
            doi = {x["strike"]: x[f"{side}_doi"] for x in res["buildup"]}
            html += ("<div style='margin-top:3px'>" + "".join(
                f"<span class='chip' style='border-color:#f59e0b;color:#fbbf24'>🔥 {x:,} {_sk(doi.get(x))}</span>"
                for x in heavy) + "</div>")
    html += ("<div class='muted' style='font-size:11.5px;margin-top:6px'>🔥 = heavy fresh writing (largest rise in OI)."
             " Price ↑ OI ↑ long build-up · price ↓ OI ↑ short build-up · price ↑ OI ↓ short covering · "
             "price ↓ OI ↓ long unwinding.</div></div>")
    d.markdown(html, unsafe_allow_html=True)
    with e:
        show(OIA.oi_butterfly(df, res, height=250), "oi_butterfly")


def chain_view(s):
    c = s["context"]
    atm = c["atm"]
    oi_shift = c.get("oi_shift_atm")
    kpis([
        kpi("ATM strike", f"{atm:,}"),
        kpi("Resistance (call wall)", num(c.get("resistance"), "{:,.0f}")),
        kpi("Support (put wall)", num(c.get("support"), "{:,.0f}")),
        kpi("OI shift ATM ±3", k(oi_shift), "put ΔOI − call ΔOI",
            "up" if (oi_shift or 0) > 0 else "down" if (oi_shift or 0) < 0 else ""),
        kpi("PCR (OI)", num(c.get("pcr"))),
        kpi("Max pain", num(c.get("max_pain"), "{:,.0f}")),
    ])
    rows = [r for r in s["chain"] if abs(r["strike"] - atm) <= n_strikes * 50]
    walls = {w[0] for w in c["call_walls"][:3]} | {w[0] for w in c["put_walls"][:3]}
    spot = s["spot"]
    heavy = OIA.analyze_oi(OIA.chain_frame(rows), spot)["heavy_writing"]
    sec("Option chain", f"ATM {atm:,} in yellow · calls green, puts red · bold = biggest OI walls · "
                        f"shaded = in the money · OI cell colour = size · amber ΔOI = heavy fresh writing")
    if not rows:
        st.info("No option chain rows yet.")
        return
    st.markdown(chain_table_html(rows, atm, spot, walls, heavy), unsafe_allow_html=True)

    oi_analysis_section(s, rows, n_strikes)

    strikes = [r["strike"] for r in rows]
    g1, g2 = st.columns([3, 2])
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.12,
                        subplot_titles=("Open interest", "Change in OI today"))
    for side, colr, name in (("CE", CALL_C, "Calls"), ("PE", PUT_C, "Puts")):
        fig.add_trace(go.Bar(x=strikes, y=[(r.get(side) or {}).get("oi") or 0 for r in rows], name=name,
                             marker_color=colr), 1, 1)
        fig.add_trace(go.Bar(x=strikes, y=[(r.get(side) or {}).get("doi") or 0 for r in rows], name=name,
                             marker_color=colr, showlegend=False), 2, 1)
    for rr in (1, 2):
        fig.add_vline(x=spot, line_dash="dash", line_color=NAVY, line_width=1.4, row=rr, col=1)
    fig.update_layout(barmode="group", bargap=0.25)
    for a in fig.layout.annotations:
        a.font = dict(size=12, color=INK)
    tidy(fig, 640, top=50)
    fig.update_layout(hovermode="x unified")
    with g1:
        sec("Open interest by strike", "dashed line = spot")
        show(fig, "oi_chart")
    iv = go.Figure()
    for side, colr in (("CE", CALL_C), ("PE", PUT_C)):
        iv.add_trace(go.Scatter(x=strikes, y=[(r.get(side) or {}).get("iv") for r in rows], mode="lines+markers",
                                name=f"{side} IV", line=dict(color=colr, width=2), marker=dict(size=6)))
    iv.add_vline(x=spot, line_dash="dash", line_color=NAVY, line_width=1.4)
    iv.update_yaxes(title_text="IV %", title_font=dict(size=11, color=MUTED))
    with g2:
        sec("IV smile", "implied volatility by strike")
        show(tidy(iv, 640, top=40), "iv_smile")


def overview_view(s):
    a, b = st.columns([5, 6], gap="medium")
    with a:
        suggestion_card(s)
    with b:
        checklist_card(s)
    candidates(s)
    sec("Live chart", "Nifty futures · VWAP · opening range · ▲▼ entries · ● exits (green win, red loss)")
    candle_chart.render_overview(s, col.status, col.data_dir, chart_h, refresh_s)


VIEWS = ["Overview", "Order flow & footprint", "Volume Footprint", "Market Profile", "Option chain", "Trade Triggers",
         "Trade Triggers History"]

# ============================================================================= layout
st.markdown("<div style='font-size:26px;font-weight:800;color:#f3f4f6;margin-top:2px'>Nifty Options Live Desk</div>",
            unsafe_allow_html=True)
# The view switcher gets its own full-width row: with 7 tabs it no longer fits beside the title,
# and in a narrow column the last tabs (Trade Triggers, Trade Triggers History) were pushed out of sight.
if hasattr(st, "segmented_control"):
    view = st.segmented_control("View", VIEWS, default="Overview", key="view", label_visibility="collapsed")
else:
    view = st.radio("View", VIEWS, horizontal=True, key="view", label_visibility="collapsed")
view = view or "Overview"


def page():
    s = col.state
    status_strip(s)
    try:                                       # kill switch 2 (trade_block.py): a banner on every tab while active
        import feeds as _F
        triggers_view.block_banner((s or {}).get("session_date") or str(_F.today_ist()), col.data_dir)
    except Exception:
        pass
    sim_running = col.running() and col.source == "sim"
    if view in ("Trade Triggers", "Trade Triggers History"):
        history_view.inject_css()               # shared heading / table styles of the two trigger tabs
    if view == "Volume Footprint":             # one self-updating component; page reruns never touch it
        footprint_view.render()
        return
    if view == "Trade Triggers History":       # works without a running collector: real-market trades only
        trigger_history_view.render(col.data_dir)
        return
    if not s:
        if col.running():
            st.info("Collecting the first data... (Upstox takes ~10 s to load its instrument list)")
        else:
            st.info("Press **▶ Start** in the sidebar. Choose **Upstox (live)** on trading days (log in first), or "
                    "**Simulator (practice)** any time to see how the page works.")
        if view == "Overview":                 # the last saved session's chart until the desk has data
            candle_chart.render_overview(None, col.status, col.data_dir, chart_h, refresh_s)
        elif view == "Order flow & footprint":
            order_flow_view(None)
        return
    if st.session_state.get("_fast"):          # first data has arrived: switch to the chosen refresh interval
        st.session_state["_fast"] = False
        st.rerun()
    triggers_view.toasts(s)
    if view == "Trade Triggers":
        triggers_view.render(s, table, None, min_score=trig_min_score, trigger_cfg=col.trigger_cfg,
                             data_dir=col.data_dir, status=col.status, chart_h=chart_h, every=refresh_s)
        return
    if view == "Order flow & footprint":       # no signal cards / banner on this tab: charts only
        order_flow_view(s)
        return
    main_kpis(s)
    if view != "Overview":
        suggestion_banner(s)
    {"Overview": overview_view, "Order flow & footprint": order_flow_view,
     "Market Profile": lambda s_: profile_view.render(s_, kpis, kpi, show, table, chart_h),
     "Option chain": chain_view}[view](s)


waiting = col.running() and col.state is None
st.session_state["_fast"] = waiting
every = min(3, refresh_s) if waiting else refresh_s

if hasattr(st, "fragment"):
    st.fragment(run_every=every)(page)()
else:
    page()
