"""The trade-history dashboard shared by "Trades & Claude – History" and "Trade Triggers History".

    render_history_dashboard(df, source=..., key_prefix=..., file_prefix=..., data_dir=..., group_col=None)

df holds REAL MARKET trades only, in trades_core's standard columns (date, opened, closed, option, strike, side, qty,
entry, exit_price, sl, target, exit_reason, gross, charges, net, capital_used, origin, ...); each tab's loader drops
simulator rows before calling this. The dashboard adds no data of its own:

  Filters      quick buttons (Today, Last 7 days, This month, Last month, All) or Custom: a single day or a range;
               origin (LIVE / REPLAY) and CE / PE; with group_col also a multi-select of its values (the trigger)
  KPIs         trades_core.compute_kpis
  Charts       cumulative net P&L (a marker per trade), [P&L by group + win-rate table], daily P&L calendar / bars
  Drill-down   click a day (or pick it): its trades, timeline, intraday cumulative P&L and the session replay chart
  Excel        the filtered trades: Trades, Daily Summary, Summary  (<file_prefix>_<start>_to_<end>.xlsx)

Every widget / session_state key starts with key_prefix, so two tabs never clash. key_prefix "th" gives exactly the
keys the Trades & Claude – History tab always had (th_quick, th_origin, th_day, _th_day_req, ...).
"""
import calendar as _cal
import math
from datetime import date, timedelta
from typing import Optional

import pandas as pd
import streamlit as st

import candle_chart as CC
import strategy_charts as SC
import strategy_history as SH
import strategy_view as SV
import trades_charts as TCH
import trades_core as TC
import trades_live_view as TLV

GREEN, RED = SC.GREEN, SC.RED
rs, short_date, long_date = SC.rs, SC.short_date, SC.long_date
QUICK = ["Today", "Last 7 days", "This month", "Last month", "All", "Custom"]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ORIGIN_HELP = ("LIVE = seen while the market was open. REPLAY = rebuilt by the catch-up replay after a restart "
               "(real market data, no Claude).")


def quick_range(quick, today: date):
    """(start, end) as dates (None = open) for a quick button."""
    if quick == "Today":
        return today, today
    if quick == "Last 7 days":
        return today - timedelta(days=6), today
    if quick == "This month":
        return today.replace(day=1), today
    if quick == "Last month":
        last = today.replace(day=1) - timedelta(days=1)
        return last.replace(day=1), last
    return None, None


def in_range(df: pd.DataFrame, start=None, end=None) -> pd.DataFrame:
    """Rows whose date is within start..end ("YYYY-MM-DD", inclusive; None = open)."""
    if df is None:
        return TC.to_frame([])
    if not len(df):
        return df.reset_index(drop=True)                 # keeps the columns (e.g. trigger)
    d = df["date"].astype(str)
    keep = pd.Series(True, index=df.index)
    if start:
        keep &= d >= str(start)
    if end:
        keep &= d <= str(end)
    return df[keep].reset_index(drop=True)


@st.cache_data(show_spinner=False, max_entries=8)
def _excel(df, start, end, extra_cols=()):
    return TC.to_excel(df, start, end, extra_cols=extra_cols)


def _pc(x):
    return GREEN if (x or 0) > 0 else RED if (x or 0) < 0 else None


def _clicked(ev):
    """The date (customdata) of the clicked point of an on_select chart, or None."""
    try:
        pts = ev.selection.points if ev is not None else []
    except AttributeError:
        pts = (ev or {}).get("selection", {}).get("points", []) if isinstance(ev, dict) else []
    for p in pts or []:
        cd = p.get("customdata") if isinstance(p, dict) else None
        cd = cd[0] if isinstance(cd, (list, tuple)) and cd else cd
        if cd:
            return str(cd)
    return None


def _select_chart(fig, key, kp="th"):
    """A chart whose click picks a day (st.plotly_chart on_select); falls back to a plain chart."""
    try:
        ev = SV._show(fig, key, on_select="rerun", selection_mode="points")
    except TypeError:
        SV._show(fig, key)
        return
    d = _clicked(ev)
    if d and st.session_state.get(f"_last_{key}") != d:
        st.session_state[f"_last_{key}"] = d
        st.session_state[f"_{kp}_day_req"] = d
        try:
            st.rerun(scope="fragment")
        except Exception:
            st.rerun()


def filters(today: date, kp="th", groups=None, group_label="Trigger"):
    """The filter bar. Returns (start, end) "YYYY-MM-DD" or None, origins, sides, and the chosen groups (None when
    the tab has no group filter)."""
    c1, c2 = st.columns([3.4, 2.6])
    with c1:
        if hasattr(st, "pills"):
            quick = st.pills("Period", QUICK, default="All", key=f"{kp}_quick", selection_mode="single") or "All"
        else:
            quick = st.radio("Period", QUICK, index=4, key=f"{kp}_quick", horizontal=True)
    with c2:
        if quick == "Custom":
            mode = st.radio("Pick", ["Single day", "Date range"], key=f"{kp}_mode", horizontal=True,
                            label_visibility="collapsed")
            if mode == "Single day":
                d = st.date_input("Day", value=today, key=f"{kp}_one", format="YYYY-MM-DD")
                start = end = d
            else:
                rng = st.date_input("From – to", value=(today - timedelta(days=6), today), key=f"{kp}_range",
                                    format="YYYY-MM-DD")
                rng = list(rng) if isinstance(rng, (list, tuple)) else [rng]
                start, end = (rng[0], rng[-1]) if rng else (None, None)
        else:
            start, end = quick_range(quick, today)
            txt = "all days" if start is None else (short_date(start) if start == end
                                                    else f"{short_date(start)} to {short_date(end)}")
            st.markdown(f"<div class='sa-muted' style='padding-top:34px'>{txt}</div>", unsafe_allow_html=True)
    cols = st.columns(2 if groups is None else [1, 1, 1.6])
    with cols[0]:
        origins = st.multiselect("Origin", ["LIVE", "REPLAY"], default=["LIVE", "REPLAY"], key=f"{kp}_origin",
                                 help=ORIGIN_HELP)
    with cols[1]:
        sides = st.multiselect("CE / PE", ["CE", "PE"], default=["CE", "PE"], key=f"{kp}_side")
    picked = None
    if groups is not None:
        with cols[2]:
            picked = st.multiselect(group_label, list(groups), default=list(groups), key=f"{kp}_group",
                                    help=f"Only the trades of these {group_label.lower()}s.")
    s = str(start) if start else None
    e = str(end) if end else None
    return s, e, origins, sides, picked


def kpi_cards(k):
    pf = k["profit_factor"]
    bd, wd = k["best_day"], k["worst_day"]
    SV._kpis([
        SV._kpi("Net P&L", rs(k["net"], True), "after charges", _pc(k["net"])),
        SV._kpi("Gross P&L", rs(k["gross"], True), "before charges", _pc(k["gross"])),
        SV._kpi("Charges", rs(k["charges"]) if k["charges"] is not None else "-", "brokerage, STT, fees"),
        SV._kpi("Trades", str(k["trades"]), f"<span style='color:{GREEN}'>{k['wins']} won</span> · "
                                           f"<span style='color:{RED}'>{k['losses']} lost</span>"),
        SV._kpi("Win rate", "-" if k["win_rate"] is None else f"{k['win_rate']:.0f}%", "net > 0",
                extra=SV._ring(k["win_rate"])),
        SV._kpi("Average win", rs(k["avg_win"], True) if k["avg_win"] is not None else "-", "per winning trade",
                GREEN if k["avg_win"] else None),
        SV._kpi("Average loss", rs(k["avg_loss"], True) if k["avg_loss"] is not None else "-", "per losing trade",
                RED if k["avg_loss"] else None),
        SV._kpi("Profit factor", "-" if pf is None else ("∞" if pf == math.inf else f"{pf:.2f}"),
                "gross wins ÷ gross losses"),
        SV._kpi("Max drawdown", rs(k["max_drawdown"], True), "from the running peak",
                RED if k["max_drawdown"] < 0 else None),
        SV._kpi("Best day", rs(bd["net"], True) if bd else "-", short_date(bd["date"]) if bd else "", _pc(bd and bd["net"])),
        SV._kpi("Worst day", rs(wd["net"], True) if wd else "-", short_date(wd["date"]) if wd else "",
                _pc(wd and wd["net"])),
        SV._kpi("Avg capital deployed", rs(k["avg_capital"]) if k["avg_capital"] is not None else "-", "per trade"),
        SV._kpi("Trading days", str(k["trading_days"]), "days with closed trades"),
    ])


def group_section(df, col, label, kp):
    """P&L per group (trigger): green / red bars, and a table of trades, wins, losses and win rate per group."""
    stats = TC.group_stats(df, col)
    st.markdown(f"<div class='hx-h'>P&amp;L by {label.lower()} <span class='sa-muted'>net after charges · "
                f"green profit · red loss</span></div>", unsafe_allow_html=True)
    a, b = st.columns([1.15, 1])
    with a:
        SV._show(TCH.group_bars_figure(stats, col), f"{kp}_groups")
    with b:
        t = pd.DataFrame({label: stats[col], "Trades": stats["trades"], "Won": stats["wins"], "Lost": stats["losses"],
                          "Win rate": stats["win_rate"], "Net P&L": stats["net"], "Avg per trade": stats["avg_net"]})
        sty = TLV._tint(t, "Net P&L").format({"Win rate": "{:.0f}%", "Net P&L": TLV._money,
                                              "Avg per trade": TLV._money}, na_rep="-")
        SV._dataframe(sty, height=min(38 * len(t) + 40, 420))


def day_detail(df, day, data_dir, kp="th", replay_source="LIVE", extra_cols=()):
    """One day: KPIs, trades (timeline details), timeline, intraday cumulative P&L, session replay chart."""
    d = df[df["date"].astype(str) == day].reset_index(drop=True)
    k = TC.compute_kpis(d)
    st.markdown(f"<div class='hx-h'>{long_date(day)}</div>", unsafe_allow_html=True)
    SV._kpis([
        SV._kpi("Net P&L", rs(k["net"], True), f"gross {rs(k['gross'], True)}", _pc(k["net"])),
        SV._kpi("Trades", str(k["trades"]), f"{k['wins']} won · {k['losses']} lost"),
        SV._kpi("Win rate", "-" if k["win_rate"] is None else f"{k['win_rate']:.0f}%", "", extra=SV._ring(k["win_rate"])),
        SV._kpi("Charges", rs(k["charges"]) if k["charges"] is not None else "-", ""),
    ])
    if not len(d):
        st.info("No trades on this day.")
        return
    if extra_cols:
        TLV.closed_table(d, extra_cols=extra_cols)
    else:
        TLV.closed_table(d)
    a, b = st.columns(2)
    with a:
        st.markdown("<div class='hx-h'>Trade timeline <span class='sa-muted'>entry → exit</span></div>",
                    unsafe_allow_html=True)
        SV._show(TCH.timeline_figure(d), f"{kp}_day_timeline")
    with b:
        st.markdown("<div class='hx-h'>Intraday cumulative P&amp;L</div>", unsafe_allow_html=True)
        SV._show(TCH.cum_pnl_figure(d, height=max(170, 30 * len(d) + 60)), f"{kp}_day_cum")
    st.markdown("<div class='hx-h'>Session replay <span class='sa-muted'>Nifty futures · VWAP · opening range · "
                "▲▼ entries · ● exits (green win, red loss)</span></div>", unsafe_allow_html=True)
    rows = d.where(d.notna(), None).to_dict("records")
    candles = SH.day_candles(data_dir, replay_source, day, rows[0].get("session"))
    CC.render_candle_chart(candles, rows, f"{kp}_day", live=False, default_tf=5, height=440)
    if not candles:
        st.caption("No saved minute data for this day: trades only.")


def render_history_dashboard(df: pd.DataFrame, source: str = "Trades & Claude", key_prefix: str = "th",
                             file_prefix: str = "nifty_trades", data_dir: Optional[str] = None,
                             today: Optional[date] = None, group_col: Optional[str] = None,
                             group_label: str = "Trigger", replay_source: str = "LIVE"):
    """The whole dashboard below the tab title. df = every REAL MARKET trade of the source (any date, open or closed)
    in trades_core's columns. The page's CSS (history_view.inject_css + strategy_view.CSS) must be on the page."""
    kp = key_prefix
    today = today or SH._now_ist().date()
    all_closed = TC.closed_only(df if df is not None else TC.to_frame([]))
    groups = None
    if group_col and group_col not in all_closed.columns:      # an empty frame has only the standard columns
        all_closed[group_col] = None
    if group_col:
        vals = all_closed[group_col].dropna().astype(str).unique() if group_col in all_closed.columns else []
        groups = sorted(vals, key=_group_order)
    start, end, origins, sides, picked = filters(today, kp, groups, group_label)

    loaded = in_range(all_closed, start, end)
    keep = loaded["origin"].fillna("LIVE").isin(origins or ["none"]) & loaded["side"].isin(sides or ["none"])
    if group_col:
        keep &= loaded[group_col].astype(str).isin(picked or ["none"])
    df = loaded[keep].reset_index(drop=True)
    extra_cols = ((group_col, group_label),) if group_col else ()

    title = "all days" if not start else (short_date(start) if start == end else f"{short_date(start)} – {short_date(end)}")
    st.markdown(f"<div class='hx-h'>Results · {title}</div>", unsafe_allow_html=True)
    if not len(df):
        hidden = len(loaded)
        names = "Origin / CE-PE" + (f" / {group_label}" if group_col else "")
        st.info("No trades in this period." + (f" ({hidden} trade{'' if hidden == 1 else 's'} hidden by the {names} "
                                               f"filters.)" if hidden else ""))
        return
    k = TC.compute_kpis(df)
    kpi_cards(k)
    try:
        st.download_button("⬇ Download Excel", _excel(df, start, end, extra_cols),
                           file_name=TC.excel_name(start or df["date"].min(), end or df["date"].max(), file_prefix),
                           mime=XLSX, key=f"{kp}_xlsx", type="primary")
    except Exception as e:                               # never break the page over a download
        st.caption(f"Excel export unavailable: {e}")

    st.markdown("<div class='hx-h'>Cumulative net P&amp;L <span class='sa-muted'>one point per closed trade · "
                "green win · red loss · hover for details</span></div>", unsafe_allow_html=True)
    SV._show(TCH.cum_pnl_figure(df, height=340), f"{kp}_cum")

    if group_col:
        group_section(df, group_col, group_label, kp)

    daily = TC.daily_pnl(df)
    st.markdown("<div class='hx-h'>Daily P&amp;L <span class='sa-muted'>click a day to open it below</span></div>",
                unsafe_allow_html=True)
    v1, v2 = st.columns([2, 2])
    with v1:
        view = st.radio("View", ["Calendar", "Daily bars"], key=f"{kp}_cal_view", horizontal=True,
                        label_visibility="collapsed")
    if view == "Calendar":
        months = TCH.months_in(start, end, daily)
        if st.session_state.get(f"{kp}_month") not in months:
            st.session_state[f"{kp}_month"] = months[0]
        with v2:
            month = st.selectbox("Month", months, key=f"{kp}_month", label_visibility="collapsed",
                                 format_func=lambda m: f"{_cal.month_name[int(m[5:])]} {m[:4]}")
        _select_chart(TCH.month_calendar_figure(daily, month), f"{kp}_calendar", kp)
    else:
        _select_chart(TCH.daily_bars_figure(daily), f"{kp}_bars", kp)

    days = sorted((str(x) for x in daily["date"]), reverse=True)
    req = st.session_state.pop(f"_{kp}_day_req", None)
    if req in days:
        st.session_state[f"{kp}_day"] = req
    if st.session_state.get(f"{kp}_day") not in days:
        st.session_state[f"{kp}_day"] = days[0]
    st.markdown("<div class='hx-h'>Day drill-down</div>", unsafe_allow_html=True)
    day = st.selectbox("Day", days, key=f"{kp}_day", format_func=short_date,
                       help="Click a day in the calendar or the bars, or pick it here.")
    day_detail(df, day, data_dir, kp, replay_source, extra_cols)


def _group_order(name: str):
    """"S2 ORB retest" before "S10 ...": by the number after the leading letter, then by name."""
    head = str(name).split()[0] if str(name).split() else ""
    return (int(head[1:]) if head[1:].isdigit() else 99, str(name))


# ------------------------------------------------------------------------------------ today (live tabs)
TODAY_CSS = """<style>
.tt-today {border:2px solid #3b82f6; border-radius:16px; background:linear-gradient(180deg,#0b1220 0%,#070707 100%);
  padding:12px 14px 6px 14px; margin:4px 0 14px 0; box-shadow:0 0 0 1px rgba(59,130,246,.15), 0 6px 24px rgba(0,0,0,.35);}
.tt-today .hd {display:flex; align-items:baseline; gap:12px; flex-wrap:wrap; margin-bottom:8px;}
.tt-today .hd .t {font-size:18px; font-weight:800; color:#e5e7eb;}
.tt-today .hd .n {font-size:13px; color:#9ca3af;}
.tt-today .body {display:grid; grid-template-columns:minmax(220px, 1.1fr) 4fr; gap:12px; align-items:stretch;}
.tt-today .big {border-radius:14px; padding:12px 16px; border:1px solid #232323; background:#0d0d0d;
  display:flex; flex-direction:column; justify-content:center;}
.tt-today .big .l {font-size:12px; color:#9ca3af; text-transform:uppercase; letter-spacing:.06em;}
.tt-today .big .v {font-size:40px; font-weight:900; line-height:1.1; white-space:nowrap;}
.tt-today .big .s {font-size:13px; color:#9ca3af;}
.tt-today .sa-kpis {grid-template-columns:repeat(auto-fit, minmax(128px, 1fr)); gap:8px; margin:0;}
.tt-today .sa-kpi {min-height:70px; padding:8px 11px; border-radius:11px;}
.tt-today .sa-kpi .v {font-size:19px;}
.tt-today .sa-kpi .s {font-size:11.5px;}
@media (max-width: 900px) {.tt-today .body {grid-template-columns:1fr;}}
</style>"""


def _trade_label(t):
    return str((t or {}).get("option") or "").replace("NIFTY ", "")


def today_panel(k: dict, day: Optional[str], note: Optional[str] = None):
    """The highlighted 'Today – <date>' results panel (trades_core.live_kpis numbers), in one block on screen."""
    pf = k["profit_factor"]
    net = k["net_total"]
    col = GREEN if net > 0 else RED if net < 0 else "#e5e7eb"
    tiles = [
        SV._kpi("Realised", rs(k["realised"], True), f"{k['trades']} closed · after charges", _pc(k["realised"])),
        SV._kpi("Unrealised", rs(k["unrealised"], True), f"{k['open_positions']} open · live", _pc(k["unrealised"])),
        SV._kpi("Trades", str(k["trades"] + k["open_positions"]),
                f"{k['trades']} closed · {k['open_positions']} open"),
        SV._kpi("Wins", str(k["wins"]), "net &gt; 0", GREEN if k["wins"] else None),
        SV._kpi("Losses", str(k["losses"]), "net &lt; 0", RED if k["losses"] else None),
        SV._kpi("Win rate", "-" if k["win_rate"] is None else f"{k['win_rate']:.0f}%", "of closed trades"),
        SV._kpi("Avg win", rs(k["avg_win"], True) if k["avg_win"] is not None else "-", "per winner",
                GREEN if k["avg_win"] else None),
        SV._kpi("Avg loss", rs(k["avg_loss"], True) if k["avg_loss"] is not None else "-", "per loser",
                RED if k["avg_loss"] else None),
        SV._kpi("Profit factor", "-" if pf is None else ("∞" if pf == math.inf else f"{pf:.2f}"), "wins ÷ losses"),
        SV._kpi("Max drawdown", rs(k["max_drawdown"], True), "from the peak", RED if k["max_drawdown"] < 0 else None),
        SV._kpi("Best trade", rs(k["best_trade"]["net"], True) if k["best_trade"] else "-",
                _trade_label(k["best_trade"]), _pc((k["best_trade"] or {}).get("net"))),
        SV._kpi("Worst trade", rs(k["worst_trade"]["net"], True) if k["worst_trade"] else "-",
                _trade_label(k["worst_trade"]), _pc((k["worst_trade"] or {}).get("net"))),
        SV._kpi("Capital now", rs(k["capital_now"]), f"max today {rs(k['capital_peak'] or 0)}"),
        SV._kpi("Open positions", str(k["open_positions"]), "right now"),
    ]
    sub = ("realised + unrealised" if k["open_positions"] else "all trades closed") if (k["trades"] or
                                                                                       k["open_positions"]) \
        else "No trades yet today."
    st.markdown(TODAY_CSS + f"<div class='tt-today'><div class='hd'><span class='t'>Today – "
                f"{long_date(day) if day else '-'}</span><span class='n'>{note or ''}</span></div>"
                f"<div class='body'><div class='big' style='border-color:{col}55'><div class='l'>Net P&amp;L</div>"
                f"<div class='v' style='color:{col}'>{rs(net, True)}</div><div class='s'>{sub}</div></div>"
                f"<div class='sa-kpis'>{''.join(tiles)}</div></div></div>", unsafe_allow_html=True)


def strategy_section(df, col, label, kp):
    """Per strategy: green / red P&L bars + strategy, trades, win rate, avg win / loss, net P&L, capital used."""
    stats = TC.group_detail(df, col)
    st.markdown(f"<div class='hx-h'>{label} dashboard <span class='sa-muted'>net after charges (closed trades) · "
                f"capital = all of today's trades, open ones too</span></div>", unsafe_allow_html=True)
    a, b = st.columns([1.15, 1])
    with a:
        SV._show(TCH.group_bars_figure(stats[stats["trades"] > 0].reset_index(drop=True), col), f"{kp}_strat_bars")
    with b:
        t = pd.DataFrame({label: stats[col], "Trades": stats["trades"], "Win rate": stats["win_rate"],
                          "Avg win": stats["avg_win"], "Avg loss": stats["avg_loss"], "Net P&L": stats["net"],
                          "Capital used": stats["capital"]})
        sty = TLV._tint(t, "Net P&L").format({"Win rate": "{:.0f}%", "Avg win": TLV._money, "Avg loss": TLV._money,
                                              "Net P&L": TLV._money, "Capital used": TLV._money}, na_rep="-")
        SV._dataframe(sty, height=min(38 * len(t) + 40, 420))


def render_today_dashboard(df: pd.DataFrame, day: Optional[str], key_prefix: str = "tt_live", now: Optional[str] = None,
                           group_col: str = "trigger", group_label: str = "Trigger", strategy_col: str = "strategy",
                           note: Optional[str] = None):
    """The live tabs' 'today' version of the history dashboard: no date filter, no daily calendar / bars.
    df = today's REAL MARKET trades (open + closed) in trades_core's columns, open trades' net = live P&L.
      1. Today – <date> panel (trades_core.live_kpis)       2. cumulative net P&L (+ open trades, hollow point)
      3. P&L by <group_label> (group_section)                4. <strategy> dashboard (strategy_section)"""
    kp = key_prefix
    df = df if df is not None else TC.to_frame([])
    for c in (group_col, strategy_col):
        if c not in df.columns:
            df[c] = None
    k = TC.live_kpis(df)
    today_panel(k, day, note)
    cl = TC.closed_only(df)
    st.markdown("<div class='hx-h'>Cumulative net P&amp;L today <span class='sa-muted'>one point per closed trade · "
                "green win · red loss · hollow blue = incl. open trades · hover for details</span></div>",
                unsafe_allow_html=True)
    SV._show(TCH.cum_pnl_figure(cl, height=300, unrealised=k["unrealised"] if k["open_positions"] else None, now=now,
                                extra_cols=((group_col, group_label), (strategy_col, "Strategy")), day=day),
             f"{kp}_cum")
    group_section(cl, group_col, group_label, kp)
    strategy_section(df, strategy_col, "Strategy", kp)
