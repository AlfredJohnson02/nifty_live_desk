"""The "Trade Triggers History" tab: every finished LIVE day of automatic paper trades, browsable by date.

  Title bar: "⬇ Download all data (Excel)" (full history, respecting the filters) and the raw-data zip
  ALL DAYS: filters (date range, strategy, CE/PE, origin) and the all-days table with a totals row
  DAY DETAIL: date selector with "⬇ Download this day (Excel)", KPIs, the plain-English summary, trades,
              per-strategy table, intraday P&L charts, all signals and shadow trades
  SINCE START: daily net bars, equity curve, maximum drawdown, best / worst day, per-strategy totals and by day,
               shadow total

LIVE only (data/trade_triggers.jsonl -> data/history/). Simulator archives (data/history_SIM/) stay on disk but are
not shown here. Reads only the archives built by history_store.py; the collector doesn't need to be running.
All numbers come from history_store.py: this module only lays them out.
"""
import paths as P
import html
import os
import re
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import charts
import collapse as CL
import history_store as HS
import triggers as T

GREEN, RED, AMBER, GREY, BLUE, INK = "#22c55e", "#ef4444", "#f59e0b", "#9ca3af", "#3b82f6", "#e5e7eb"
SOURCE = "LIVE"
SIM_NOTE = "Simulator running: these tabs show live data only."
inr = T.inr

# Injected once per page (app.py calls inject_css() before drawing a view); shared by both trigger tabs.
CSS = """
<style>
.hx-title {font-size:30px; font-weight:800; color:#f3f4f6; line-height:1.15; margin:2px 0 0 0;}
.hx-subtitle {font-size:14.5px; color:#9ca3af; margin:4px 0 6px 0;}
.hx-sec {font-size:25px; font-weight:800; letter-spacing:.5px; color:#ffffff; margin:28px 0 12px 0;
         padding:2px 0 8px 12px; border-left:4px solid #3b82f6; border-bottom:1px solid #2a2a2a;
         text-transform:none;}
.hx-note {font-size:13px; color:#9ca3af; margin:-6px 0 10px 16px;}
.hx-h {font-size:18px; font-weight:700; color:#e5e7eb; margin:18px 0 8px 0;}
.hx-simnote {display:inline-block; font-size:13px; color:#f59e0b; border:1px solid #f59e0b; border-radius:8px;
             padding:3px 10px; margin:0 0 8px 0;}
.hx-kpis {display:grid; grid-template-columns:repeat(auto-fit, minmax(165px, 1fr)); gap:12px; margin:6px 0 16px 0;
          align-items:stretch;}
.hx-kpi {background:#0d0d0d; border:1px solid #2a2a2a; border-radius:10px; padding:12px 14px; height:100%;
         box-sizing:border-box; display:flex; flex-direction:column; justify-content:flex-start; min-height:96px;}
.hx-kpi .l {font-size:12px; color:#9ca3af; text-transform:uppercase; letter-spacing:.05em;}
.hx-kpi .v {font-size:24px; font-weight:700; color:#f3f4f6; margin-top:4px; white-space:nowrap; overflow:hidden;
            text-overflow:ellipsis;}
.hx-kpi .s {font-size:12.5px; color:#9ca3af; margin-top:3px; white-space:nowrap; overflow:hidden;
            text-overflow:ellipsis;}
.hx-summary {background:#111827; border:1px solid #1f2937; border-left:5px solid #9ca3af; border-radius:10px;
             padding:14px 18px; font-size:16px; line-height:1.6; color:#e5e7eb; margin:4px 0 14px 0;}
.hx-summary b {color:#ffffff;}
.hx-tablewrap {overflow-x:auto; border:1px solid #2a2a2a; border-radius:10px; margin:2px 0 12px 0;}
table.hx-table {border-collapse:collapse; width:100%; font-size:14px; color:#e5e7eb;}
table.hx-table th {background:#161b26; color:#f3f4f6; font-weight:700; text-align:left; padding:9px 10px;
                   border-bottom:1px solid #2a2a2a; white-space:nowrap; position:sticky; top:0;}
table.hx-table td {padding:7px 10px; border-bottom:1px solid #1c1c1c; white-space:nowrap;}
table.hx-table tbody tr:nth-child(even) td {background:#0f0f0f;}
table.hx-table tbody tr:nth-child(odd) td {background:#0a0a0a;}
table.hx-table td.num, table.hx-table th.num {text-align:right; font-variant-numeric:tabular-nums;}
table.hx-table tr.hx-total td {font-weight:800; border-top:2px solid #3b82f6; background:#111827 !important;}
.hx-caption {font-size:13px; color:#9ca3af; margin:2px 0 10px 0;}
div[data-testid="stDownloadButton"] button[kind="primary"] {font-weight:700;}
/* collapsible block headers (collapse.py): a full-width tertiary button styled as the 18px sub-heading */
[class*="st-key-hxc_"] {margin:10px 0 2px 0;}
[class*="st-key-hxc_"] .stButton, [class*="st-key-hxc_"] .stButton > div {width:100%;}
[class*="st-key-hxc_"] button {display:flex; justify-content:flex-start; text-align:left; width:100%;
  padding:6px 10px; border-radius:8px; border:1px solid transparent; background:transparent; min-height:0;}
[class*="st-key-hxc_"] button:hover {background:#111827; border-color:#1f2937;}
[class*="st-key-hxc_"] button > div, [class*="st-key-hxc_"] button > div > span,
[class*="st-key-hxc_"] button div[data-testid="stMarkdownContainer"] {width:100%; flex:1 1 auto; justify-content:flex-start;}
[class*="st-key-hxc_"] button p {font-size:18px; font-weight:700; color:#e5e7eb; display:flex; text-align:left;
  justify-content:space-between; align-items:baseline; gap:16px; width:100%; margin:0;}
[class*="st-key-hxc_"] button p span {font-size:13px; font-weight:400; color:#9ca3af !important;
  white-space:nowrap; overflow:hidden; text-overflow:ellipsis;}
[class*="st-key-hxall_"] button {min-height:0; padding:2px 4px; color:#9ca3af;}
[class*="st-key-hxall_"] button p {font-size:12.5px; white-space:nowrap;}
[class*="st-key-hxall_"] button:hover {color:#93c5fd;}
</style>
"""


def inject_css():
    st.markdown(CSS, unsafe_allow_html=True)


# ------------------------------------------------------------------------------------------------ text helpers
def _sec(title, note=""):
    st.markdown(f"<div class='hx-sec'>{title}</div>" + (f"<div class='hx-note'>{note}</div>" if note else ""),
                unsafe_allow_html=True)


def _h(title):
    st.markdown(f"<div class='hx-h'>{title}</div>", unsafe_allow_html=True)


def _rs(x, sign=False):
    return "-" if x is None else "₹" + inr(x, sign=sign)


def _pct(x):
    return "-" if x is None else f"{x:.1f}%"


def _pnl_colour(x):
    return GREEN if (x or 0) > 0 else RED if (x or 0) < 0 else None


def _kpi(label, value, sub=None, colour=None):
    style = f" style='color:{colour}'" if colour else ""
    return (f"<div class='hx-kpi'><div class='l'>{label}</div><div class='v'{style}>{value}</div>"
            f"<div class='s'>{sub if sub else '&nbsp;'}</div></div>")


def _kpis(items):
    st.markdown("<div class='hx-kpis'>" + "".join(items) + "</div>", unsafe_allow_html=True)


def _win_colour(p):
    return None if p is None else (GREEN if p >= 50 else AMBER)


_BOLD = re.compile(r"([+-]?Rs [\d,]+(?:\.\d+)?|[+-]?\d+(?:\.\d+)?%|\b\d+\b(?= (?:trades?|targets?|stops?|"
                   r"square-offs?|other|unfinished|CE|PE|signals?)))")


def _summary_box(text, net):
    head, sep, rest = text.partition(": ")
    body = html.escape(rest) if sep else html.escape(text)
    body = _BOLD.sub(lambda m: f"<b>{m.group(1)}</b>", body)
    colour = GREEN if (net or 0) > 0 else RED if (net or 0) < 0 else GREY
    st.markdown(f"<div class='hx-summary' style='border-left-color:{colour}'><b>{html.escape(head)}</b>"
                f"{':' if sep else ''} {body}</div>", unsafe_allow_html=True)


# ------------------------------------------------------------------------------------------------ tables
SIGNED_MONEY = {"Gross P&L", "Net P&L", "Shadow net (skipped by limits)", "Expectancy per trade"}
MONEY = SIGNED_MONEY | {"Capital used", "Capital deployed", "Peak capital in use", "Charges"}
PRICE = {"Entry", "Stop", "Target", "Exit price"}
ONE_DEC = {"Win %", "Loss %", "Return on capital %", "R multiple", "Average R"}
COLOURED = {"Net P&L", "Gross P&L", "R multiple", "Average R", "Expectancy per trade",
            "Shadow net (skipped by limits)"}


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and not pd.isna(v)


def _cell(col, v):
    """(display text, is numeric, css colour)."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "-", col in MONEY or col in PRICE or col in ONE_DEC, ""
    colour = ""
    if col in COLOURED and _is_num(v):
        colour = GREEN if v > 0 else RED if v < 0 else GREY
    elif col == "Side":
        colour = GREEN if v == "CE" else RED if v == "PE" else ""
    elif col == "Flags" and v:
        colour = AMBER
    if not _is_num(v):
        return html.escape(str(v)), False, colour
    if col in MONEY:
        return "₹" + inr(v, sign=col in SIGNED_MONEY), True, colour
    if col in PRICE:
        return f"{v:,.2f}", True, colour
    if col in ONE_DEC:
        return (f"{v:+.1f}" if col in ("R multiple", "Average R") else f"{v:.1f}"), True, colour
    if col == "Return on capital":
        return f"{100 * v:+.1f}%", True, colour
    if float(v).is_integer():
        return f"{int(v):,}", True, colour
    return f"{v:,.1f}", True, colour


def _html_table(df, total_rows=(), max_height=None):
    """A readable HTML table: bold dark header, zebra rows, right-aligned numbers, ₹ money, coloured P&L, totals
    row bold with a top border."""
    if df is None or df.empty and not total_rows:
        st.markdown("<div class='hx-caption'>Nothing to show.</div>", unsafe_allow_html=True)
        return
    cols = list(df.columns)
    rows = df.to_dict("records")
    num_cols = {c for c in cols if any(_is_num(r.get(c)) for r in rows + list(total_rows))}
    out = ["<table class='hx-table'><thead><tr>"]
    out += [f"<th class='{'num' if c in num_cols else ''}'>{html.escape(str(c))}</th>" for c in cols]
    out.append("</tr></thead><tbody>")
    for r, cls in [(r, "") for r in rows] + [(r, "hx-total") for r in total_rows]:
        out.append(f"<tr class='{cls}'>")
        for c in cols:
            text, num, colour = _cell(c, r.get(c))
            style = f" style='color:{colour}'" if colour else ""
            out.append(f"<td class='{'num' if num or c in num_cols else ''}'{style}>{text}</td>")
        out.append("</tr>")
    out.append("</tbody></table>")
    h = f"max-height:{max_height}px;" if max_height else ""
    st.markdown(f"<div class='hx-tablewrap' style='{h}'>" + "".join(out) + "</div>", unsafe_allow_html=True)


def _df(rows, fields):
    df = pd.DataFrame(rows, columns=fields)
    return df.drop(columns=[c for c in df.columns if c.startswith("_")], errors="ignore").rename(columns=HS.LABELS)


def _days_styler(df):
    """The interactive all-days table (sortable, click a row): zebra rows, ₹ money, coloured P&L, 1-decimal %."""
    fmt = {}
    for c in df.columns:
        if c in MONEY:
            fmt[c] = (lambda signed: (lambda x: "-" if x is None or pd.isna(x) else "₹" + inr(x, sign=signed)))(
                c in SIGNED_MONEY)
        elif c in ONE_DEC:
            fmt[c] = "{:.1f}"

    def colour(row):
        zebra = "background-color:#0f0f0f" if row.name % 2 else "background-color:#0a0a0a"
        out = []
        for k in row.index:
            v = row[k]
            css = zebra
            if k in COLOURED and _is_num(v):
                css += f";color:{GREEN if v > 0 else RED if v < 0 else GREY}"
            out.append(css)
        return out
    return df.style.format(fmt, na_rep="-").apply(colour, axis=1)


def _dataframe(obj, key=None, select=False, height=None):
    kw = {"hide_index": True}
    if height:
        kw["height"] = height
    if select:
        kw.update(on_select="rerun", selection_mode="single-row", key=key)
    try:
        return st.dataframe(obj, width="stretch", **kw)
    except TypeError:
        return st.dataframe(obj, use_container_width=True, **kw)


# ------------------------------------------------------------------------------------------------ charts
def _fig(xs, ys, title, bars=False, colour=BLUE, height=280):
    fig = go.Figure()
    labels = [("+" if (y or 0) > 0 else "") + inr(y) for y in ys]
    if bars:
        fig.add_trace(go.Bar(x=xs, y=ys, marker_color=[GREEN if (y or 0) >= 0 else RED for y in ys],
                             marker_line_width=0, customdata=labels,
                             hovertemplate="%{x}: ₹%{customdata}<extra></extra>"))
    else:
        fig.add_trace(go.Scatter(x=xs, y=ys, mode="lines+markers", line=dict(width=2, color=colour),
                                 marker=dict(size=8, color=colour), line_shape="hv" if len(xs) > 1 else "linear",
                                 customdata=labels, hovertemplate="%{x}: ₹%{customdata}<extra></extra>"))
    fig.add_hline(y=0, line_color=GREY, line_width=1)
    charts.tidy(fig, height, legend=False, top=44)
    fig.update_layout(hovermode="closest",
                      title=dict(text=f"<b>{title}</b>", font=dict(size=16, color=INK), x=0, xanchor="left"))
    fig.update_xaxes(type="category", tickfont=dict(size=13))
    fig.update_yaxes(title_text="Net P&L (₹)", title_font=dict(size=13, color=GREY), tickfont=dict(size=13))
    return fig


def _chart(fig, key):
    fig.update_layout(uirevision=key)
    try:
        st.plotly_chart(fig, width="stretch", key=key, config={"displaylogo": False})
    except TypeError:
        st.plotly_chart(fig, use_container_width=True, key=key, config={"displaylogo": False})


# ------------------------------------------------------------------------------------------------ data (cached)
@st.cache_data(show_spinner=False, ttl=600)
def _ensure(data_dir, source, journal_mtime, today, after_close):
    return HS.ensure_archives(data_dir, source)


@st.cache_data(show_spinner=False)
def _load(data_dir, source, mtime):
    return HS.load_all(data_dir, source)


@st.cache_data(show_spinner=False)
def _day_xlsx(data_dir, source, day, mtime):
    return HS.day_excel(data_dir, source, day)


@st.cache_data(show_spinner=False)
def _hist_xlsx(key, _days, _trades, _shadows, _signals):     # only key is hashed
    return HS.history_excel(_days, _trades, _shadows, _signals)


def _refresh(data_dir, source=SOURCE):
    p = HS.paths(data_dir, source)
    try:
        jm = os.path.getmtime(p["journal"])
    except OSError:
        jm = 0.0
    now = HS._now_ist()
    _ensure(data_dir, source, jm, str(now.date()), now.time() >= HS.DAY_CLOSE)
    return _load(data_dir, source, HS.history_mtime(data_dir, source))


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _wide(fn, *a, **kw):
    """Full-width button on any Streamlit version (width= on new ones, use_container_width= on older)."""
    try:
        return fn(*a, width="stretch", **kw)
    except TypeError:
        return fn(*a, use_container_width=True, **kw)


# ------------------------------------------------------------------------------------------------ sections
def _filters(data):
    days = sorted(s["date"] for s in data["days"])
    strategies = sorted({t["strategy"] for t in data["signals"] if t.get("strategy")},
                        key=lambda n: (int(n.split()[0][1:]) if n.split()[0][1:].isdigit() else 99, n))
    c1, c2, c3, c4 = st.columns([2, 3, 1.2, 1.2])
    lo, hi = datetime.fromisoformat(days[0]).date(), datetime.fromisoformat(days[-1]).date()
    with c1:
        rng = st.date_input("Date range", (lo, hi), min_value=lo, max_value=hi, key="hist_range")
    with c2:
        strat = st.multiselect("Strategy", strategies, key="hist_strat", placeholder="All strategies")
    with c3:
        side = st.multiselect("CE / PE", ["CE", "PE"], key="hist_side", placeholder="Both")
    with c4:
        origin = st.multiselect("Origin", ["LIVE", "REPLAY"], key="hist_origin", placeholder="Both",
                                help="LIVE = found while the desk ran; REPLAY = found on catch-up after a (re)start")
    if isinstance(rng, (list, tuple)) and len(rng) == 2:
        start, end = str(rng[0]), str(rng[1])
    elif isinstance(rng, (list, tuple)) and rng:
        start = end = str(rng[0])
    else:
        start, end = str(lo), str(hi)
    return {"start": start, "end": end, "strategies": strat or None, "sides": side or None, "origins": origin or None}


# ------------------------------------------------------------------------------------------------ collapsible blocks
B_DAYS = "hist_open_days"
B_DAY = ["hist_open_day_summary", "hist_open_trades", "hist_open_per_strategy", "hist_open_charts",
         "hist_open_signals", "hist_open_shadow"]
B_SINCE = ["hist_open_since_daily", "hist_open_since_equity", "hist_open_since_strategy",
           "hist_open_since_by_day"]
B_ALL = [B_DAYS] + B_DAY + B_SINCE


def _all_days(data, f):
    trades = HS.apply_filters(data["trades"], f["start"], f["end"], f["strategies"], f["sides"], f["origins"])
    shadows = HS.apply_filters(data["shadows"], f["start"], f["end"], f["strategies"], f["sides"], f["origins"])
    signals = HS.apply_filters(data["signals"], f["start"], f["end"], f["strategies"], f["sides"], f["origins"])
    summ = HS.daily_rows(data["days"], trades, shadows, f["start"], f["end"])
    filtered = any(f[k] for k in ("strategies", "sides", "origins"))
    if not summ:
        st.markdown("<div class='hx-caption'>No archived days in this range.</div>", unsafe_allow_html=True)
        return None, trades, shadows, signals, summ
    tot = HS.totals(summ)
    if not CL.header(B_DAYS, f"All days ({len(summ)})",
                     f"{tot['trades']} trades · net {_rs(tot['net'], True)}" + (" · FILTERED" if filtered else "")):
        return None, trades, shadows, signals, summ
    st.markdown("<div class='hx-caption'>Newest first · click a row (or pick a date below) for the day's detail · "
                "win = net P&L &gt; 0, loss = net P&L &lt; 0 (square-offs count by their net result)"
                + (" · <b style='color:#f59e0b'>FILTERED</b>" if filtered else "") + "</div>", unsafe_allow_html=True)
    df = pd.DataFrame([HS.table_row(s) for s in summ])
    ev = _dataframe(_days_styler(df), key=f"hist_days_{SOURCE}", select=True, height=min(40 + 35 * len(df), 470))
    _html_table(pd.DataFrame(columns=df.columns), total_rows=[HS.totals_row(tot)])
    st.markdown(f"<div class='hx-caption'>All days combined: <b>{tot['trades']}</b> trades, win rate "
                f"<b>{_pct(tot['win_pct'])}</b>, total net <b>{_rs(tot['net'], True)}</b>, average net per day "
                f"<b>{_rs(tot['avg_net_per_day'], True)}</b>, capital deployed <b>{_rs(tot['capital_deployed'])}</b>, "
                f"overall return <b>{_pct(tot['return_pct'])}</b>.</div>", unsafe_allow_html=True)
    picked = None
    try:
        rows = ev.selection.rows if ev is not None else []
        if rows:
            picked = df.iloc[rows[0]]["Date"]
    except Exception:
        pass
    return picked, trades, shadows, signals, summ


NO_DATA_TIP = "Available once the first trading day has been archived (after the 15:20 square-off)."


def _title_bar(data_dir, f, summ, trades, shadows, signals, slot_all, slot_zip):
    """Fill the title-bar download buttons (placed before the filters were drawn). Disabled until there is data."""
    names = HS.file_names(SOURCE, start=f["start"], end=f["end"]) if f else HS.file_names(SOURCE)
    if not summ:
        with slot_all:
            _wide(st.download_button, "⬇ Download all data (Excel)", b"", file_name=names["history"], mime=XLSX,
                  key="dl_hist_off", type="primary", disabled=True, help=NO_DATA_TIP)
        with slot_zip:
            _wide(st.button, "📦 Raw data (zip)", key="prep_zip_off", type="secondary", disabled=True,
                  help=NO_DATA_TIP)
        return
    with slot_all:
        if summ:
            key = (SOURCE, f["start"], f["end"], str(f["strategies"]), str(f["sides"]), str(f["origins"]),
                   HS.history_mtime(data_dir, SOURCE))
            _wide(st.download_button, "⬇ Download all data (Excel)", _hist_xlsx(key, summ, trades, shadows, signals),
                  file_name=names["history"], mime=XLSX, key="dl_hist", type="primary",
                  help="Full history workbook: all days in the filters (Daily summary, All trades, "
                                    "All signals, Per strategy, Per strategy by day, Equity curve, Shadow trades).")
    with slot_zip:
        zkey = "_raw_zip_LIVE"
        z = st.session_state.get(zkey)
        if not z and _wide(st.button, "📦 Raw data (zip)", key="prep_zip", type="secondary",
                           help="Builds a zip of the live journal, data/history, daily results and minute data "
                                "(data/session). Never the Upstox token."):
            with st.spinner("Zipping..."):
                z = st.session_state[zkey] = HS.raw_zip(data_dir, SOURCE)
        if z:
            _wide(st.download_button, f"⬇ Raw data (zip, {len(z) / 1e6:.1f} MB)", z, file_name=names["zip"],
                  mime="application/zip", key="dl_zip", type="secondary")


def _day_detail(data_dir, days, picked):
    key = "hist_day_LIVE"
    if picked and picked in days:
        st.session_state[key] = picked
    if st.session_state.get(key) not in days:
        st.session_state[key] = days[0]
    c1, c2, _ = st.columns([2.2, 2, 3])
    with c1:
        day = st.selectbox("Day", days, key=key,
                           format_func=lambda d: datetime.fromisoformat(d).strftime("%a %d %b %Y"))
    s = HS.load_summary(data_dir, SOURCE, day)
    with c2:
        st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
        _wide(st.download_button, "⬇ Download this day (Excel)",
              _day_xlsx(data_dir, SOURCE, day, s.get("source_hash")),
              file_name=HS.file_names(SOURCE, day=day)["day"], mime=XLSX, key=f"dl_day_{day}", type="primary",
              help="Summary, Trades, Per strategy, All signals, Shadow trades, Raw journal.")
    if CL.header("hist_open_day_summary", "Day summary",
                 f"{s['trades']} trades · {s['wins']}W / {s['losses']}L · net {_rs(s['net'], True)}"):
        _kpis([
            _kpi("Trades", s["trades"], f"{s['ce']} CE · {s['pe']} PE"),
            _kpi("Wins", s["wins"], "net P&L > 0"),
            _kpi("Losses", s["losses"], "net P&L < 0"),
            _kpi("Win %", _pct(s["win_pct"]), None, _win_colour(s["win_pct"])),
            _kpi("Loss %", _pct(s["loss_pct"])),
            _kpi("Capital deployed", _rs(s["capital_deployed"]), "sum of trades opened"),
            _kpi("Peak capital", _rs(s["peak_capital"]), "in use at one moment"),
            _kpi("Gross P&L", _rs(s["gross"], True), None, _pnl_colour(s["gross"])),
            _kpi("Charges", _rs(s["charges"]), "estimated"),
            _kpi("NET P&L", _rs(s["net"], True), None, _pnl_colour(s["net"])),
            _kpi("Return", _pct(s["return_pct"]), "net / capital deployed", _pnl_colour(s["return_pct"])),
        ])
        _summary_box(s["text"], s["net"])
        ex = s["exits_by_reason"]
        st.markdown(f"<div class='hx-caption'>Exits by reason: TARGET <b>{ex['TARGET']}</b> · STOP <b>{ex['STOP']}</b> · "
                    f"SQUARE-OFF <b>{ex['SQUARE-OFF']}</b>" + (f" · OTHER <b>{ex['OTHER']}</b>" if ex["OTHER"] else "")
                    + f" · day type {html.escape(str(s.get('day_type') or '-'))} · {s['signals']} signals, "
                    f"{s['skipped']} skipped ({s['shadow_trades']} by the daily limits, shadow net "
                    f"{_rs(s['shadow_net'], True)})</div>", unsafe_allow_html=True)

    trades = HS.load_rows(data_dir, SOURCE, day, "trades.csv")
    if CL.header("hist_open_trades", f"Trades ({len(trades)})", f"net {_rs(s['net'], True)}" if trades else "none"):
        if trades:
            _html_table(_df(trades, HS.TRADE_FIELDS), max_height=520)
        else:
            st.markdown("<div class='hx-caption'>No trades this day.</div>", unsafe_allow_html=True)
    ps_rows = s.get("per_strategy") or []
    if CL.header("hist_open_per_strategy", "Per strategy",
                 f"{len(ps_rows)} strategies, net {_rs(s['net'], True)}" if ps_rows else "no trades"):
        ps = pd.DataFrame(ps_rows, columns=["strategy", "trades", "wins", "losses", "win_pct", "net_pnl", "avg_r"])
        _html_table(ps.rename(columns=HS.LABELS))
    closed = sorted((t for t in trades if t.get("exit_time") and t.get("net_pnl") is not None),
                    key=lambda t: t["exit_time"])
    priced = [t for t in trades if t.get("net_pnl") is not None]
    if CL.header("hist_open_charts", "Intraday P&L charts", "cumulative net and each trade" if priced else "no trades"):
        if not priced:
            st.markdown("<div class='hx-caption'>No priced trades this day.</div>", unsafe_allow_html=True)
        c1, c2 = st.columns(2)
        with c1:
            if closed:
                run, xs, ys = 0.0, [], []
                for t in closed:
                    run += t["net_pnl"]
                    xs.append(t["exit_time"][:5])
                    ys.append(round(run, 2))
                _chart(_fig(xs, ys, "Cumulative net P&L (by exit time)"), "hist_curve")
        with c2:
            if priced:
                _chart(_fig([f"{t['signal_time'][:5]} {t['strategy'].split()[0]} {t['side']}" for t in priced],
                            [t["net_pnl"] for t in priced], "Net P&L of each trade", bars=True), "hist_bars")
    if CL.header("hist_open_signals", f"All signals ({s['signals']})",
                 f"taken, skipped and shadow · {s['skipped']} skipped"):
        _html_table(_df(HS.load_rows(data_dir, SOURCE, day, "signals.csv"), HS.SIGNAL_FIELDS), max_height=480)
    if CL.header("hist_open_shadow", f"Shadow trades ({s['shadow_trades']})",
                 f"skipped by the daily limits · shadow net {_rs(s['shadow_net'], True)}"):
        _html_table(_df(HS.load_rows(data_dir, SOURCE, day, "shadow.csv"), HS.SHADOW_FIELDS))


def _since_start(summ, trades):
    ss = HS.since_start(summ, trades)
    tot, b, w = ss["totals"], ss["best"], ss["worst"]
    _kpis([
        _kpi("Net P&L", _rs(tot["net"], True), f"{tot['trades']} trades, {tot['days']} days", _pnl_colour(tot["net"])),
        _kpi("Win %", _pct(tot["win_pct"]), f"{tot['wins']} wins / {tot['losses']} losses",
             _win_colour(tot["win_pct"])),
        _kpi("Best day", _rs(b["net"], True) if b else "-", b["date"] if b else None,
             _pnl_colour(b["net"]) if b else None),
        _kpi("Worst day", _rs(w["net"], True) if w else "-", w["date"] if w else None,
             _pnl_colour(w["net"]) if w else None),
        _kpi("Max drawdown", _rs(ss["max_drawdown"]), "of the cumulative net equity",
             RED if ss["max_drawdown"] < 0 else None),
        _kpi("Shadow total", _rs(tot["shadow_net"], True), "skipped by limits, for comparison"),
    ])
    eq = ss["equity"]
    if CL.header("hist_open_since_daily", "Daily net P&L", f"{len(eq)} days · net {_rs(tot['net'], True)}"):
        if eq:
            _chart(_fig([e["Date"] for e in eq], [e["Net P&L"] for e in eq], "Daily net P&L", bars=True),
                   "hist_daily")
    if CL.header("hist_open_since_equity", "Equity curve and drawdown",
                 f"max drawdown {_rs(ss['max_drawdown'])}"):
        if eq:
            _chart(_fig([e["Date"] for e in eq], [e["Cumulative"] for e in eq], "Cumulative equity (net)"),
                   "hist_equity")
            st.markdown(f"<div class='hx-caption'>Maximum drawdown of the cumulative net equity: "
                        f"<b>{_rs(ss['max_drawdown'])}</b>.</div>", unsafe_allow_html=True)
    cols = ["strategy", "trades", "wins", "losses", "win_pct", "net_pnl", "avg_r", "expectancy"]
    if CL.header("hist_open_since_strategy", "Per-strategy totals",
                 f"{len(ss['per_strategy'])} strategies, net {_rs(tot['net'], True)}"):
        _html_table(pd.DataFrame(ss["per_strategy"], columns=cols).rename(columns=HS.LABELS))
    by_day = HS.per_strategy_by_day(trades)
    if CL.header("hist_open_since_by_day", "Per strategy by day", f"{len(by_day)} rows"):
        _html_table(pd.DataFrame(by_day, columns=["date"] + cols).rename(columns=HS.LABELS), max_height=520)


def _long_date(d):
    try:
        return datetime.fromisoformat(d).strftime("%d %b %Y")
    except (TypeError, ValueError):
        return str(d)


def render(data_dir=P.DATA_DIR, sim_running=False):
    head, slot_all, slot_zip = st.columns([6, 2.4, 1.6], vertical_alignment="center")
    with head:
        st.markdown("<div class='hx-title'>Trade Triggers History</div>"
                    "<div class='hx-subtitle'>Live paper trades, all signals taken automatically</div>",
                    unsafe_allow_html=True)
    if sim_running:
        st.markdown(f"<div class='hx-simnote'>🧪 {SIM_NOTE}</div>", unsafe_allow_html=True)
    data = _refresh(data_dir)
    start = HS.start_date(data_dir)
    if not data["days"]:
        if start:
            st.info(f"No history yet: started fresh on {_long_date(start)}. A day is added here after its 15:20 "
                    "square-off (or on the next start of the desk).")
        else:
            st.info("No finished live days archived yet. A day is archived after the 15:20 square-off, or on the "
                    f"next start of the desk. Folder: {HS.paths(data_dir, SOURCE)['history']}")
        _title_bar(data_dir, None, [], [], [], [], slot_all, slot_zip)
        return
    _, tab_ctl = st.columns([7.4, 2.4])
    with tab_ctl:
        CL.controls(B_ALL, "hist_all", whole_tab=True)                # every block of the tab
    CL.heading("ALL DAYS", "", [B_DAYS], "hist_days")
    f = _filters(data)
    picked, trades, shadows, signals, summ = _all_days(data, f)
    _title_bar(data_dir, f, summ, trades, shadows, signals, slot_all, slot_zip)
    CL.heading("DAY DETAIL", "the whole day, unfiltered", B_DAY, "hist_day")
    days = [s["date"] for s in sorted(data["days"], key=lambda s: s["date"], reverse=True)]
    _day_detail(data_dir, days, picked)
    if summ:
        since = max(start or "", f["start"], min(s["date"] for s in summ))
        CL.heading(f"SINCE {_long_date(since).upper()}", "all days in the range, respecting the filters"
                   + (f" · history started fresh on {_long_date(start)}" if start else ""), B_SINCE, "hist_since")
        _since_start(summ, trades)
    st.markdown(f"<div class='hx-caption' style='margin-top:18px'>Archive: {HS.paths(data_dir, SOURCE)['history']} "
                "(rebuilt automatically when a day's journal changes). Paper trades only; charges are estimates. "
                "Not financial advice.</div>", unsafe_allow_html=True)
