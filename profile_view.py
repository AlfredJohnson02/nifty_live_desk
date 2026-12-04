"""The "Market Profile" tab: TPO profile of NIFTY 50 SPOT (today, yesterday, 5-day composite).

Reads only the published state (s["profile"], built by market_profile.py in the collector) plus s["flow"] for
the optional volume-profile overlay. Every level is shown in SPOT and FUTURES (spot + live basis).
"""
from datetime import date

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from charts import tidy

GREEN, RED, AMBER, GREY, BLUE, PURPLE = "#22c55e", "#ef4444", "#f59e0b", "#9ca3af", "#3b82f6", "#a78bfa"
YELLOW, INK, MUTED = "#facc15", "#e5e7eb", "#9ca3af"
# one blue ramp, ordered in time: early periods dim, later periods bright (period order is ordinal)
RAMP = ["#5b7cf7", "#6385f8", "#6b8ff9", "#7498fa", "#7ca1fb", "#85aafb", "#8fb3fc", "#99bcfc", "#a4c5fd",
        "#afcefd", "#bad6fe", "#c6dffe", "#d2e7ff"]


def _sec(title, note=""):
    st.markdown(f"<div class='sec'>{title}<small>{note}</small></div>", unsafe_allow_html=True)


def _f(x, d=0):
    return "-" if x is None else f"{x:,.{d}f}"


def _both(spot, basis, d=0):
    if spot is None:
        return "-"
    return f"{spot:,.{d}f} spot | {spot + basis:,.{d}f} fut" if basis is not None else f"{spot:,.{d}f} spot"


def _pretty(label):
    return (label or "-").capitalize()


def _colour(i):
    return RAMP[min(i, len(RAMP) - 1)]


def _letters_traces(fig, prof, basis, col, font, current=None, name_prefix=""):
    """Letters as text cells: row y = row middle, x = position in the row. One trace per period (legend)."""
    row = prof["row"]
    per = {}
    for price, letters in prof["rows"]:
        for j, ch in enumerate(letters):
            per.setdefault(ch, ([], [], []))
            xs, ys, hs = per[ch]
            xs.append(j + 0.5)
            ys.append(price + row / 2)
            fut = f" | {price + basis:,.0f}-{price + row + basis:,.0f} fut" if basis is not None else ""
            hs.append(f"{price:,.0f}-{price + row:,.0f} spot{fut}<br>{letters} ({len(letters)} TPOs)")
    order = [l.split()[0] for l in prof.get("letters", [])] or sorted(per)
    for i, ch in enumerate(order):
        if ch not in per:
            continue
        xs, ys, hs = per[ch]
        cur = (ch == current)
        fig.add_trace(go.Scatter(
            x=xs, y=ys, mode="text", text=[ch] * len(xs), hovertext=hs, hoverinfo="text",
            textfont=dict(size=font, color=AMBER if cur else _colour(i), family="Consolas, monospace"),
            name=f"{name_prefix}{prof['letters'][i] if i < len(prof.get('letters', [])) else ch}",
            showlegend=False), row=1, col=col)


def _marks(fig, prof, col, xmax, detailed=True):
    row = prof["row"]
    # value area band and POC row
    fig.add_shape(type="rect", x0=0, x1=xmax, y0=prof["val"], y1=prof["vah"] + row, fillcolor="rgba(59,130,246,0.10)",
                  line_width=0, layer="below", row=1, col=col)
    fig.add_shape(type="rect", x0=0, x1=xmax, y0=prof["poc"], y1=prof["poc"] + row, fillcolor="rgba(250,204,21,0.28)",
                  line_width=0, layer="below", row=1, col=col)
    if not detailed:
        return
    # IB bracket on the left (A + B)
    if prof.get("ib_high") is not None:
        for y0, y1 in ((prof["ib_low"], prof["ib_high"]),):
            fig.add_shape(type="line", x0=-0.35, x1=-0.35, y0=y0, y1=y1, line=dict(color=AMBER, width=3), row=1, col=col)
            for y in (y0, y1):
                fig.add_shape(type="line", x0=-0.35, x1=0, y0=y, y1=y, line=dict(color=AMBER, width=2), row=1, col=col)
    # single prints
    for z in prof.get("single_prints") or []:
        fig.add_shape(type="rect", x0=0, x1=1.2, y0=z["low"], y1=z["high"] + row, fillcolor="rgba(167,139,250,0.30)",
                      line=dict(color=PURPLE, width=1), layer="below", row=1, col=col)
    # poor high / low (unfinished auction)
    if prof.get("poor_high"):
        fig.add_shape(type="line", x0=0, x1=xmax, y0=prof["high"], y1=prof["high"],
                      line=dict(color=RED, width=1.5, dash="dash"), row=1, col=col)
    if prof.get("poor_low"):
        fig.add_shape(type="line", x0=0, x1=xmax, y0=prof["low"], y1=prof["low"],
                      line=dict(color=RED, width=1.5, dash="dash"), row=1, col=col)
    # tails (excess)
    for key, txt in (("tail_top", "tail ▲ rejection"), ("tail_bottom", "tail ▼ rejection")):
        t = prof.get(key)
        if t:
            fig.add_shape(type="rect", x0=0, x1=1.2, y0=t["low"], y1=t["high"] + row, fillcolor="rgba(34,197,94,0.22)",
                          line=dict(color=GREEN, width=1), layer="below", row=1, col=col)
            fig.add_annotation(x=1.4, y=(t["low"] + t["high"] + row) / 2, text=txt, showarrow=False, xanchor="left",
                               font=dict(size=11, color=GREEN), row=1, col=col)


def profile_figure(p, height, overlay_flow=None):
    today, yday = p.get("today"), p.get("yesterday")
    basis = p.get("basis")
    cols = [("Yesterday " + (yday["day"][5:] if yday else ""), yday, 0.24)] if yday else []
    cols.append(("Today (live)", today, 0.56))
    if overlay_flow:
        cols.append(("Futures volume → spot", None, 0.20))
    w = [c[2] for c in cols]
    fig = make_subplots(rows=1, cols=len(cols), shared_yaxes=True, horizontal_spacing=0.02,
                        column_widths=[x / sum(w) for x in w], subplot_titles=[c[0] for c in cols])
    for a in fig.layout.annotations:
        a.font = dict(size=13, color=INK)
    cur_letter = today["letters"][-1].split()[0] if today and today.get("letters") else None
    # keep letters readable: >= 9 px per row (the chart grows taller on very wide days), font sized to the row
    row = p["settings"]["row_size"]
    prices = [r[0] for c in cols if c[1] for r in c[1]["rows"]]
    n_rows = int((max(prices) - min(prices)) / row) + 2 if prices else 1
    height = int(min(max(height, n_rows * 9 + 90), 3200))
    font = int(max(7, min(13, (height - 90) / n_rows * 0.85)))
    for k, (title, prof, _) in enumerate(cols, start=1):
        if prof is None and title.startswith("Futures"):
            ys, xs, hs = [], [], []
            for price, vol in overlay_flow:
                ys.append(price + p["settings"]["row_size"] / 2)
                xs.append(vol)
                hs.append(f"{price:,.0f} spot | {price + (basis or 0):,.0f} fut<br>volume {vol:,.0f}")
            fig.add_trace(go.Bar(x=xs, y=ys, orientation="h", marker_color=GREY, hovertext=hs, hoverinfo="text",
                                 width=p["settings"]["row_size"] * 0.8, showlegend=False), row=1, col=k)
            fig.update_xaxes(showticklabels=False, row=1, col=k)
            continue
        if not prof:
            continue
        widest = max((len(v) for _, v in prof["rows"]), default=1)
        xmax = max(widest + 0.5, 4)
        detailed = title.startswith("Today")
        _marks(fig, prof, k, xmax, detailed)
        _letters_traces(fig, prof, basis, k, font if detailed else max(7, font - 2), cur_letter if detailed else None)
        fig.update_xaxes(range=[-0.8 if detailed else 0, xmax + (3 if detailed else 0.5)], showticklabels=False,
                         showgrid=False, row=1, col=k)
    # current price line, with its futures equivalent in the hover
    spot = p.get("spot")
    if spot is not None:
        for k in range(1, len(cols) + 1):
            fig.add_hline(y=spot, line=dict(color=AMBER, width=1.2, dash="dot"), row=1, col=k)
        fut_txt = f" | {spot + basis:,.1f} fut (basis {basis:+.0f})" if basis is not None else ""
        tcol = 2 if yday else 1
        fig.add_trace(go.Scatter(x=[0], y=[spot], mode="markers", marker=dict(size=9, color=AMBER, symbol="triangle-right"),
                                 hovertext=[f"Now {spot:,.1f} spot{fut_txt}"], hoverinfo="text", showlegend=False),
                      row=1, col=tcol)
    tidy(fig, height, legend=False, top=40)
    fig.update_layout(hovermode="closest", bargap=0)
    fig.update_yaxes(tickformat=",.0f", dtick=max(p["settings"]["row_size"] * 4, 20))
    return fig


def composite_figure(p, height):
    c = p["composite"]
    row = p["settings"]["row_size"]
    basis = p.get("basis")
    ys = [r[0] + row / 2 for r in c["rows"]]
    xs = [r[1] for r in c["rows"]]
    colours = ["#facc15" if r[0] == c["poc"] else (BLUE if c["val"] <= r[0] <= c["vah"] else "#374151")
               for r in c["rows"]]
    hs = [f"{r[0]:,.0f} spot" + (f" | {r[0] + basis:,.0f} fut" if basis is not None else "") + f"<br>{r[1]} TPOs"
          for r in c["rows"]]
    fig = go.Figure(go.Bar(x=xs, y=ys, orientation="h", marker_color=colours, hovertext=hs, hoverinfo="text",
                           width=row * 0.85))
    if p.get("spot") is not None:
        fig.add_hline(y=p["spot"], line=dict(color=AMBER, width=1.2, dash="dot"))
    for name, y in (("VAH", c["vah"] + row), ("POC", c["poc"] + row / 2), ("VAL", c["val"])):
        fig.add_annotation(x=1, xref="paper", y=y, text=f"{name} {y:,.0f}", showarrow=False, xanchor="right",
                           font=dict(size=11, color=INK))
    tidy(fig, height, legend=False, top=20)
    fig.update_layout(hovermode="closest", bargap=0)
    fig.update_yaxes(tickformat=",.0f")
    fig.update_xaxes(title_text="TPOs", title_font=dict(size=11, color=MUTED))
    return fig


SESSION = 375                     # minutes 09:15-15:30
GAP = 20                          # blank minutes between sessions on the x-axis (no overnight gaps)
# period colours for the session histograms: early = blue, middle = purple, late = red (as in MT4-style profiles)
_STOPS = [(0.0, (59, 130, 246)), (0.5, (168, 85, 247)), (1.0, (239, 68, 68))]


LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
LETTERS_IDX = {ch: i for i, ch in enumerate(LETTERS)}


def widest_row(d):
    return max((len(v) for _, v in d["rows"]), default=1)


def datetime_label(iso):
    return date.fromisoformat(iso).strftime("%d %b")


def _grad(i, n):
    f = i / max(n - 1, 1)
    for (f0, c0), (f1, c1) in zip(_STOPS, _STOPS[1:]):
        if f <= f1:
            k = (f - f0) / (f1 - f0)
            r, g, b = (round(a + (b_ - a) * k) for a, b_ in zip(c0, c1))
            return f"rgb({r},{g},{b})"
    return "rgb(239,68,68)"


def session_figure(p, height, tf=15, n_days=3):
    """Candles across sessions with each day's TPO profile drawn as a histogram from the session open,
    coloured by period (blue -> purple -> red), a white value-area box, a dashed POC and dotted VAH/VAL lines."""
    sess = (p.get("sessions") or [])[-n_days:]
    if not sess:
        return None
    basis = p.get("basis")
    pm = p["settings"]["period_minutes"]
    n_per = -(-SESSION // pm)
    widest = max((len(v) for d in sess for _, v in d["rows"]), default=1)
    unit = 0.55 * SESSION / max(widest, 1)                    # x-width of one TPO (widest row = 55% of a session)
    fig = go.Figure()
    per = {}                                                  # period index -> (y, base, hover)
    ticks, labels = [], []
    for k, d in enumerate(sess):
        x0 = k * (SESSION + GAP)
        row = d["row"]
        dlabel = datetime_label(d["day"])
        for price, letters in d["rows"]:
            for j, ch in enumerate(letters):
                i = LETTERS_IDX.get(ch, 0)
                ys, bs, hs = per.setdefault(i, ([], [], []))
                ys.append(price + row / 2)
                bs.append(x0 + j * unit)
                fut = f" | {price + basis:,.0f} fut" if basis is not None else ""
                hs.append(f"{dlabel} · {price:,.0f}-{price + row:,.0f} spot{fut}<br>period {ch} · {len(letters)} TPOs")
        w = widest_row(d) * unit
        # value area box, POC (dashed) and VAH / VAL (dotted) across the session
        fig.add_shape(type="rect", x0=x0, x1=x0 + w, y0=d["val"], y1=d["vah"] + row,
                      line=dict(color="rgba(255,255,255,0.85)", width=1.4), fillcolor="rgba(0,0,0,0)")
        poc_y = d["poc"] + row / 2
        fig.add_shape(type="line", x0=x0, x1=x0 + SESSION, y0=poc_y, y1=poc_y,
                      line=dict(color="#d1d5db", width=1.4, dash="dash"))
        for y in (d["vah"] + row, d["val"]):
            fig.add_shape(type="line", x0=x0, x1=x0 + SESSION, y0=y, y1=y,
                          line=dict(color="rgba(209,213,219,0.55)", width=1, dash="dot"))
        fut = f" | {d['poc'] + basis:,.0f} fut" if basis is not None else ""
        fig.add_annotation(x=x0 + SESSION, y=poc_y, text=f"POC {d['poc']:,.0f}{fut}", showarrow=False,
                           xanchor="right", yanchor="bottom", font=dict(size=11, color="#d1d5db"))
        fig.add_annotation(x=x0 + w, y=d["vah"] + row, text="Value area", showarrow=False, xanchor="left",
                           yanchor="bottom", font=dict(size=10, color=MUTED))
        if k:
            fig.add_vline(x=x0 - GAP / 2, line=dict(color="#2a2a2a", width=1))
        if d.get("today") and d.get("ib_high") is not None:                    # today's IB bracket
            fig.add_shape(type="line", x0=x0 - 4, x1=x0 - 4, y0=d["ib_low"], y1=d["ib_high"],
                          line=dict(color=AMBER, width=3))
        rs = p.get("resume") or {}
        if d.get("today") and rs:                       # where live data starts / minutes rebuilt from candles
            mins = lambda hhmm: int(hhmm[:2]) * 60 + int(hhmm[3:5]) - 555
            for a, b in rs.get("backfilled") or []:
                fig.add_vrect(x0=x0 + mins(a), x1=x0 + mins(b) + 1, fillcolor="#9ca3af", opacity=0.07,
                              line_width=0, layer="below")
            if rs.get("live_from"):
                fig.add_vline(x=x0 + mins(rs["live_from"]), line=dict(color="#3b82f6", width=1, dash="dot"))
                fig.add_annotation(x=x0 + mins(rs["live_from"]), y=1, yref="paper", showarrow=False, xanchor="left",
                                   yanchor="bottom", text=f"live from {rs['live_from']}",
                                   font=dict(size=10, color="#3b82f6"))
        for m in range(0, SESSION, 75):
            ticks.append(x0 + m)
            labels.append(f"{dlabel}<br>09:15" if m == 0 else f"{(555 + m) // 60:02d}:{(555 + m) % 60:02d}")
    for i in sorted(per):
        ys, bs, hs = per[i]
        fig.add_trace(go.Bar(orientation="h", y=ys, x=[unit] * len(ys), base=bs, width=sess[0]["row"] * 0.92,
                             marker=dict(color=_grad(i, n_per), line=dict(width=0)), opacity=0.8,
                             hovertext=hs, hoverinfo="text", name=f"period {LETTERS[i]}", showlegend=False))
    # candles on top (spot), regrouped to tf minutes
    xs, o, h, l, c = [], [], [], [], []
    for k, d in enumerate(sess):
        x0 = k * (SESSION + GAP)
        groups = {}
        for m, oo, hh, ll, cc in d["candles"]:
            g = groups.get(m // tf)
            if g is None:
                groups[m // tf] = [oo, hh, ll, cc]
            else:
                g[1], g[2], g[3] = max(g[1], hh), min(g[2], ll), cc
        for gi, (oo, hh, ll, cc) in sorted(groups.items()):
            xs.append(x0 + gi * tf + tf / 2); o.append(oo); h.append(hh); l.append(ll); c.append(cc)
    fig.add_trace(go.Candlestick(x=xs, open=o, high=h, low=l, close=c, name=f"{tf}-min spot",
                                 increasing=dict(line=dict(color="#4ade80", width=1), fillcolor="#4ade80"),
                                 decreasing=dict(line=dict(color="#f87171", width=1), fillcolor="#000000"),
                                 whiskerwidth=0.3, showlegend=False, hoverinfo="skip"))
    spot = p.get("spot")
    if spot is not None:
        fig.add_hline(y=spot, line=dict(color=AMBER, width=1.1, dash="dot"))
        fut = f" | {spot + basis:,.1f} fut" if basis is not None else ""
        fig.add_annotation(x=0, xref="paper", y=spot, text=f"now {spot:,.1f}{fut}", showarrow=False, xanchor="left",
                           yanchor="bottom", font=dict(size=11, color=AMBER), bgcolor="rgba(0,0,0,0.6)")
    tidy(fig, height, legend=False, top=20)
    fig.update_layout(barmode="overlay", bargap=0, hovermode="closest", xaxis_rangeslider_visible=False)
    fig.update_xaxes(tickvals=ticks, ticktext=labels, range=[-30, len(sess) * (SESSION + GAP) - GAP + 4], showgrid=False)
    fig.update_yaxes(tickformat=",.0f", side="right")
    return fig


def _flow_in_spot(s, basis, row):
    """Order-flow session volume profile (futures prices) -> spot rows of the TPO row size."""
    prof = ((s.get("flow") or {}).get("profile")) or {}
    if not prof or basis is None:
        return None
    out = {}
    for price, (bv, sv) in prof.items():
        sp = float(price) - basis
        k = int(sp // row) * row
        out[k] = out.get(k, 0) + bv + sv
    return sorted(out.items())


def render(s, kpis, kpi, show, table, height=850):
    p = s.get("profile")
    if not p:
        st.info("The market profile starts with the collector. Press ▶ Start (or ⟳ Restart) in the sidebar.")
        return
    for e in p.get("errors") or []:
        st.warning(f"Market profile: {e}")
    t, y, basis = p.get("today"), p.get("yesterday"), p.get("basis")
    dt, ot, ol, mg = p.get("day_type") or {}, p.get("open_type") or {}, p.get("open_location") or {}, p.get("migration") or {}
    comp, avg_ib = p.get("composite"), p.get("avg_ib")

    if t:
        tone = "up" if dt.get("direction") == "up" else "down" if dt.get("direction") == "down" else ""
        ibr = t.get("ib_range")
        ext_u = t["ext_up"] / ibr if ibr else None
        ext_d = t["ext_dn"] / ibr if ibr else None
        kpis([
            kpi("Day type" + (" (provisional)" if dt.get("provisional") else ""),
                f"<span class='{tone}'>{_pretty(dt.get('label'))}</span>", dt.get("reason")),
            kpi("Open type", _pretty(f"{ot.get('type', '-')} {ot.get('direction') or ''}".strip()), ot.get("reason")),
            kpi("Open vs yesterday", (ol.get("label") or "-").split(" yesterday")[0].capitalize(),
                ol.get("text") or ol.get("label")),
            kpi("Initial balance", f"{_f(t.get('ib_low'))} – {_f(t.get('ib_high'))}" if t.get("ib_high") else "-",
                (f"{ibr:.0f} pts" + (f" · {ibr / avg_ib:.1f}x 5-day avg ({avg_ib:.0f})" if avg_ib else "")
                 + ("" if t.get("ib_complete") else " · forming")) if ibr else None),
            kpi("Range extension", f"▲ {ext_u:.2f}x · ▼ {ext_d:.2f}x" if ibr else "-",
                f"up {t['ext_up']:.0f} pts · down {t['ext_dn']:.0f} pts" if ibr else None),
            kpi("POC / VAH / VAL", f"{t['poc']:,.0f} / {t['vah']:,.0f} / {t['val']:,.0f}",
                f"fut {t['poc'] + basis:,.0f} / {t['vah'] + basis:,.0f} / {t['val'] + basis:,.0f}" if basis is not None
                else "spot"),
            kpi("VA migration", (mg.get("label") or "-").capitalize(), mg.get("bias"),
                "up" if (mg.get("label") or "").endswith("HIGHER") else "down" if (mg.get("label") or "").endswith("LOWER") else ""),
            kpi(f"Composite ({comp['days'] if comp else 0}-day)",
                f"{comp['poc']:,.0f} · {comp['val']:,.0f}–{comp['vah']:,.0f}" if comp else "-",
                (f"fut {comp['poc'] + basis:,.0f} · {comp['val'] + basis:,.0f}–{comp['vah'] + basis:,.0f}"
                 if comp and basis is not None else "POC · VAL–VAH")),
        ])
    else:
        st.info("Today's profile starts at 09:15 IST (first 1-minute spot candle). Previous days are shown below.")

    sess = p.get("sessions") or []
    if sess:
        a, b, c = st.columns([5, 1.3, 1.3])
        with b:
            tf_mp = st.select_slider("Candles (min)", [5, 15, 30, 60], value=15, key="mp_tf")
        with c:
            n_days = st.select_slider("Sessions shown", list(range(1, len(sess) + 1)), value=min(3, len(sess)),
                                      key="mp_days") if len(sess) > 1 else 1
        with a:
            _sec("Market profile on price", f"NIFTY 50 spot · {tf_mp}-min candles · profile per session coloured by "
                                            f"period (blue = early → red = late) · white box = value area · dashed = "
                                            f"POC · dotted = VAH/VAL · amber = IB")
        show(session_figure(p, height, tf_mp, n_days), "mp_sessions")

    left, right = st.columns([5, 2])
    with right:
        overlay = st.toggle("Overlay order-flow volume profile", key="mp_overlay",
                            help="Futures volume from the Order flow tab, converted to spot with the live basis. "
                                 "Shows where time (TPO) and volume agree or disagree.")
    with left:
        b_txt = f"basis {basis:+.0f}" if basis is not None else "basis waiting"
        _sec("TPO letters (detail)", f"NIFTY 50 spot · {p['settings']['row_size']:g}-pt rows · {p['settings']['period_minutes']}-min "
                            f"letters · {b_txt} · yellow = POC · blue band = value area · amber bracket = IB · "
                            f"purple = single prints · red dashes = poor high/low · green = tail")
    flow = _flow_in_spot(s, basis, p["settings"]["row_size"]) if overlay else None
    if overlay and not flow:
        st.caption("No order-flow volume yet (or basis unknown).")
    if t or y:
        show(profile_figure(p, height, flow), "mp_tpo")
        if t and t.get("letters"):
            st.caption("Periods today: " + " · ".join(t["letters"]) + f" · last candle {t.get('last_time')} IST")

    c1, c2 = st.columns([3, 4])
    with c1:
        _sec("5-day composite", f"TPO count per row · value area in blue · POC in yellow · days: "
                                f"{', '.join(d[5:] for d in p.get('prev_days', []))}{' + today' if t else ''}")
        if comp:
            show(composite_figure(p, max(420, int(height * 0.7))), "mp_composite")
        else:
            st.caption("No previous days loaded yet.")
    with c2:
        _sec("Profile levels", "spot and futures · distance from the current price · nearest first")
        lv = p.get("levels") or []
        if lv:
            df = pd.DataFrame([{"Level": l["name"], "Spot": l["spot"], "Futures": l.get("fut"),
                                "Distance (pts)": l.get("distance"), "Kind": l["kind"]} for l in lv])
            sty = df.style.format({"Spot": "{:,.1f}", "Futures": "{:,.1f}", "Distance (pts)": "{:+.1f}"}, na_rep="-").apply(
                lambda r: [f"color:{GREEN if (r['Distance (pts)'] or 0) < 0 else RED}" if k == "Distance (pts)" else ""
                           for k in r.index], axis=1)
            table(sty, height=min(35 * len(df) + 38, 640))
        else:
            st.caption("Levels appear once candles are in.")
    notes = p.get("notes") or []
    st.caption(f"Source: {p.get('source') or '-'}. " + " · ".join(notes) +
               ". Profile levels are SPOT; futures = spot + live basis. They feed the Trade Triggers engine "
               "(S3/S8/S9 levels, S11 IB breakout, day-type scoring). Rule-based reading, not financial advice.")
