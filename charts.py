"""Chart builders shared by the Streamlit page (app.py) and the live chart server (livechart.py)."""
import math
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

GREEN, RED, AMBER, BLUE, NAVY = "#22c55e", "#ef4444", "#f59e0b", "#3b82f6", "#93c5fd"
PURPLE, GREY, INK, MUTED, LINE = "#a78bfa", "#9ca3af", "#e5e7eb", "#9ca3af", "#2a2a2a"
GRID = "#1a1a1a"


def tidy(fig, height, legend=True, top=34):
    fig.update_layout(height=height, template="plotly_dark", paper_bgcolor="#000000", plot_bgcolor="#000000",
                      font=dict(family="Inter, Segoe UI, Arial, sans-serif", size=14, color=INK),
                      margin=dict(l=10, r=10, t=top, b=10), showlegend=legend, hovermode="x unified",
                      legend=dict(orientation="h", yanchor="bottom", y=1.01, x=0, font=dict(size=13),
                                  bgcolor="rgba(0,0,0,0)"),
                      hoverlabel=dict(font_size=14, bgcolor="#161616", font_color="#e5e7eb"))
    fig.update_xaxes(gridcolor=GRID, linecolor=LINE, zeroline=False, tickfont=dict(size=13, color=MUTED))
    fig.update_yaxes(gridcolor=GRID, linecolor=LINE, zeroline=False, tickfont=dict(size=13, color=MUTED))
    return fig


def _bucket(t, tf):
    h, m = map(int, t[:5].split(":"))
    x = h * 60 + m
    start = 555 + ((x - 555) // tf) * tf          # buckets anchored at 09:15
    return f"{start // 60:02d}:{start % 60:02d}"


def regroup_candles(cs, tf):
    if tf == 1:
        return cs
    out = {}
    for c in cs:
        b = _bucket(c["t"], tf)
        o = out.get(b)
        if o is None:
            out[b] = dict(t=b, o=c["o"], h=c["h"], l=c["l"], c=c["c"], v=c.get("v") or 0)
        else:
            o["h"], o["l"], o["c"] = max(o["h"], c["h"]), min(o["l"], c["l"]), c["c"]
            o["v"] += c.get("v") or 0
    return list(out.values())


def regroup_flow(bars, tf):
    if tf == 1:
        return bars
    out = {}
    for b in bars:
        key = _bucket(b["t"], tf)
        o = out.get(key)
        if o is None:
            o = out[key] = dict(t=key, buy=0, sell=0, delta=0, cvd=b["cvd"], levels={}, est=False)
        o["est"] = o["est"] or bool(b.get("est"))
        o["buy"] += b["buy"]
        o["sell"] += b["sell"]
        o["delta"] += b["delta"]
        o["cvd"] = b["cvd"]
        for p, (bv, sv) in b["levels"].items():
            lv = o["levels"].setdefault(p, [0, 0])
            lv[0] += bv
            lv[1] += sv
    for o in out.values():
        tot = o["buy"] + o["sell"]
        o["delta_pct"] = 100 * o["delta"] / tot if tot else 0
        o["poc"] = float(max(o["levels"], key=lambda p: sum(o["levels"][p]))) if o["levels"] else None
    return list(out.values())


def _in(t, a, b):
    return a <= t <= b


def resume_marks(fig, s, xs, tf=1, rows=(1,), live_label=True):
    """Subtle markers on a category time axis (xs = the "HH:MM" labels shown, in order): a grey band over
    minutes rebuilt from candles (estimated order flow / backfill) and a dotted line where live data starts."""
    info = (s or {}).get("resume") or {}
    if not xs or not info:
        return fig
    xs = list(xs)
    pos = {t: i for i, t in enumerate(xs)}
    for a, b in info.get("estimated") or []:
        a2, b2 = _bucket(a, tf), _bucket(b, tf)
        idx = [pos[t] for t in xs if _in(t, a2, b2)]
        if idx:
            for r in rows:
                fig.add_vrect(x0=min(idx) - 0.5, x1=max(idx) + 0.5, fillcolor="#9ca3af", opacity=0.07,
                              line_width=0, layer="below", **({} if r is None else {"row": r, "col": 1}))
            fig.add_annotation(x=(min(idx) + max(idx)) / 2, y=1, yref="paper", text="estimated flow (backfilled)",
                               showarrow=False, font=dict(size=10, color=MUTED), yanchor="bottom")
    lf = info.get("live_from")
    if lf:
        b = _bucket(lf, tf)
        if b in pos:
            for r in rows:
                fig.add_vline(x=pos[b] - 0.5, line=dict(color=BLUE, width=1, dash="dot"),
                              **({} if r is None else {"row": r, "col": 1}))
            if live_label:
                fig.add_annotation(x=pos[b] - 0.5, y=1, yref="paper", text=f"live from {lf}", showarrow=False,
                                   font=dict(size=10, color=BLUE), xanchor="left", yanchor="bottom")
    return fig


def price_figure(s, height, with_flow=True, tf=1, n_candles=150):
    fl = s["flow"]
    va = fl.get("value_area") or {}
    cd = pd.DataFrame(regroup_candles(s["candles"], tf)).tail(n_candles)
    fb = pd.DataFrame(regroup_flow(fl["bars"], tf))
    if not fb.empty:
        fb = fb[fb["t"].isin(set(cd["t"]))]
    prof = fl.get("profile") or {}
    rows = 2 if with_flow and not fb.empty else 1
    specs = [[{}, {}]] + ([[{"secondary_y": True}, None]] if rows == 2 else [])
    fig = make_subplots(rows=rows, cols=2, column_widths=[0.88, 0.12], horizontal_spacing=0.01,
                        row_heights=[0.75, 0.25] if rows == 2 else None, vertical_spacing=0.05,
                        shared_xaxes=True, specs=specs)
    fig.add_trace(go.Candlestick(x=cd["t"], open=cd["o"], high=cd["h"], low=cd["l"], close=cd["c"],
                                 name=f"Futures {tf}m", increasing=dict(line_color=GREEN, fillcolor="#16a34a"),
                                 decreasing=dict(line_color=RED, fillcolor="#dc2626")), 1, 1)
    if not fb.empty:
        fig.add_trace(go.Scatter(x=fb["t"], y=fb["poc"], mode="markers", name="Candle POC",
                                 marker=dict(symbol="line-ew", size=11, line=dict(width=2.5, color=NAVY))), 1, 1)
    levels = [("VWAP", s["vwap"], PURPLE, "solid"), ("OR high", s["opening_range"][1], GREY, "dot"),
              ("OR low", s["opening_range"][0], GREY, "dot"), ("POC", va.get("poc"), NAVY, "dash"),
              ("VAH", va.get("vah"), AMBER, "dot"), ("VAL", va.get("val"), AMBER, "dot")]
    for name, y, c_, dash in levels:
        if y:
            fig.add_hline(y=y, line_color=c_, line_dash=dash, line_width=1.4, row=1, col=1,
                          annotation_text=f"{name} {y:,.0f}", annotation_position="top left",
                          annotation_font=dict(size=12, color=c_))
    if prof:
        ps = sorted(prof, key=float)
        fig.add_trace(go.Bar(y=[float(p) for p in ps], x=[prof[p][0] for p in ps], orientation="h", name="Buy vol",
                             marker_color="#4ade80", showlegend=False, hovertemplate="%{y:,.0f}: buy %{x:,.0f}<extra></extra>"), 1, 2)
        fig.add_trace(go.Bar(y=[float(p) for p in ps], x=[prof[p][1] for p in ps], orientation="h", name="Sell vol",
                             marker_color="#f87171", showlegend=False, hovertemplate="%{y:,.0f}: sell %{x:,.0f}<extra></extra>"), 1, 2)
        if va.get("poc"):
            fig.add_hline(y=va["poc"], line_color=NAVY, line_dash="dash", line_width=1.4, row=1, col=2)
        fig.update_layout(barmode="stack")
        fig.update_yaxes(matches="y", showticklabels=False, row=1, col=2)
        fig.update_xaxes(showticklabels=False, row=1, col=2, title_text="Volume profile",
                         title_font=dict(size=11, color=MUTED))
    if rows == 2:
        fig.add_trace(go.Bar(x=fb["t"], y=fb["delta"], name="Delta",
                             marker_color=[GREEN if d >= 0 else RED for d in fb["delta"]], opacity=0.85), 2, 1)
        fig.add_trace(go.Scatter(x=fb["t"], y=fb["cvd"], name="CVD", line=dict(color=NAVY, width=2)), 2, 1,
                      secondary_y=True)
        fig.update_yaxes(title_text="Delta", title_font=dict(size=11, color=MUTED), row=2, col=1)
        fig.update_yaxes(title_text="CVD", title_font=dict(size=11, color=MUTED), showgrid=False, row=2, col=1,
                         secondary_y=True)
    fig.update_xaxes(type="category", rangeslider_visible=False, nticks=20, row=1, col=1)
    if rows == 2:
        fig.update_xaxes(type="category", nticks=20, row=2, col=1)
    fig.update_yaxes(title_text="Futures", title_font=dict(size=11, color=MUTED), row=1, col=1)
    resume_marks(fig, s, cd["t"].tolist() if not cd.empty else [], tf, rows=tuple(range(1, rows + 1)))
    return tidy(fig, height, top=40)


def k(x, d=1):
    if x is None or (isinstance(x, float) and pd.isna(x)):
        return "-"
    x = float(x)
    for div, suf in ((1e7, "Cr"), (1e5, "L"), (1e3, "k")):
        if abs(x) >= div:
            return f"{x / div:.{d}f}{suf}"
    return f"{x:.0f}"


def footprint_figure(s, height=None, tf=1, n_bars=12, *, row=5, cell="sxb", ratio=3, window=None, delta=False,
                     cvd=False):
    """Footprint heatmap, or None before the first candle has any levels.
    The optional keywords only add adjustments; with their defaults the chart is the original one:
      window      ("HH:MM", "HH:MM"): today's bars in that time window instead of the last n_bars
      row         price row in points (5 = the collector's levels; 10 / 25 merge whole 5-point levels)
      cell        "sxb" sell × buy (original), "delta" or "vol" (total volume) as the cell text
      ratio       imbalance mark ▲▼ when one side is >= ratio × the other (original 3)
      delta, cvd  a delta-bar / CVD panel under the footprint (same time axis)"""
    if window:
        import footprint_chart as _FC
        a_, b_ = window
        bars = [b for b in regroup_flow(_FC.today_bars(s), tf) if a_ <= b["t"] <= b_]
    else:
        bars = regroup_flow(s["flow"]["bars"], tf)[-n_bars:]
    row = row if row in (5, 10, 20, 25) else 5
    cells = {}
    for b in bars:
        for p, (bv, sv) in b["levels"].items():
            p = float(p) if row == 5 else float(math.floor(float(p) / row + 1e-9) * row)
            c0 = cells.get((b["t"], p), (0, 0))
            cells[(b["t"], p)] = (c0[0] + bv, c0[1] + sv)
    if not cells:
        return None
    prices = sorted({p for _, p in cells}, reverse=True)
    xs = [b["t"] for b in bars]
    if row == 5:
        poc = {b["t"]: b["poc"] for b in bars}
    else:                                            # the busiest merged row of each bar
        poc = {}
        for (t, p), (bv, sv) in cells.items():
            if t not in poc or bv + sv > sum(cells[(t, poc[t])]):
                poc[t] = p
    z, txt = [], []
    for p in prices:
        zr, tr = [], []
        for t in xs:
            bv, sv = cells.get((t, p), (0, 0))
            if bv + sv == 0:
                zr.append(None)
                tr.append("")
                continue
            mark = " ▲" if bv >= ratio * max(sv, 1) else " ▼" if sv >= ratio * max(bv, 1) else ""
            if poc.get(t) == p:
                mark += " ●"
            zr.append(bv - sv)
            body = (f"{'+' if bv >= sv else ''}{k(bv - sv)}" if cell == "delta" else k(bv + sv) if cell == "vol"
                    else f"{k(sv)} × {k(bv)}")
            tr.append(body + mark)
        z.append(zr)
        txt.append(tr)
    lim = max(max(abs(v) for r in z for v in r if v is not None), 1)
    cell_name = {"delta": "delta", "vol": "volume"}.get(cell, "sell × buy")
    heat = go.Heatmap(
        z=z, x=xs, y=[f"{p:,.0f}" for p in prices], text=txt, texttemplate="%{text}", textfont=dict(size=12.5, color=INK),
        zmin=-lim, zmax=lim, zmid=0, hoverongaps=False, xgap=2, ygap=2,
        colorscale=[[0, "#f87171"], [0.5, "#111111"], [1, "#4ade80"]],
        colorbar=dict(title=dict(text="Delta", font=dict(size=11)), thickness=12, len=0.8),
        hovertemplate=f"%{{x}} @ %{{y}}<br>{cell_name}  %{{text}}<br>delta %{{z:,.0f}}<extra></extra>")
    panel = delta or cvd
    h = height or min(max(450, 34 * len(prices) + 80), 1600) + (170 if panel else 0)
    if panel:
        hm = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.8, 0.2], vertical_spacing=0.03,
                           specs=[[{}], [{"secondary_y": True}]])
        hm.add_trace(heat, row=1, col=1)
        if delta:
            hm.add_trace(go.Bar(x=xs, y=[b["delta"] for b in bars], name="delta", showlegend=False,
                                marker=dict(color=[GREEN if b["delta"] >= 0 else RED for b in bars], line=dict(width=0)),
                                hovertemplate="%{x} delta %{y:,.0f}<extra></extra>"), row=2, col=1)
        if cvd:
            hm.add_trace(go.Scatter(x=xs, y=[b["cvd"] for b in bars], mode="lines+markers", name="CVD",
                                    showlegend=False, line=dict(color="#93c5fd", width=1.8), marker=dict(size=4),
                                    hovertemplate="%{x} CVD %{y:,.0f}<extra></extra>"),
                         row=2, col=1, secondary_y=bool(delta))
        hm.update_yaxes(title_text="Δ / CVD" if delta and cvd else ("Δ" if delta else "CVD"), tickformat=".2s",
                        title_font=dict(size=11, color=MUTED), row=2, col=1)
        hm.update_traces(colorbar=dict(len=0.75, y=0.6), selector=dict(type="heatmap"))
    else:
        hm = go.Figure(heat)
    tidy(hm, h, legend=False, top=30)
    hm.update_layout(hovermode="closest")
    hm.update_xaxes(type="category", side="top", showgrid=False)
    hm.update_yaxes(type="category", showgrid=False, row=1, col=1) if panel else         hm.update_yaxes(type="category", showgrid=False)
    yref = "y domain" if panel else "paper"
    est = [i for i, b in enumerate(bars) if b.get("est")]
    for i in est:                                    # rebuilt from a candle: greyed out
        hm.add_shape(type="rect", xref="x", yref=yref, x0=i - 0.5, x1=i + 0.5, y0=0, y1=1, line_width=0,
                     fillcolor="rgba(156,163,175,0.30)", layer="above")
    if est:
        hm.add_annotation(x=est[0] - 0.5, y=0, yref=yref, xanchor="left", yanchor="top", showarrow=False,
                          text="greyed = estimated from the 1-min candle (the desk was off): all volume at the "
                               "close, delta from the close's position in the range",
                          font=dict(size=11, color=MUTED))
    return hm


def triggers_figure(s, height):
    """5-min futures candles with OI walls (converted to futures), trigger arrows and the active trade's lines."""
    tr = s.get("triggers") or {}
    # full day of closed 5-min candles from the engine (includes the Upstox backfill), plus the one forming now
    closed = tr.get("candles_5m") or []
    live = regroup_candles(s["candles"], 5)
    done = {c["t"] for c in closed}
    cd = pd.DataFrame(closed + [c for c in live if c["t"] not in done and (not closed or c["t"] > closed[-1]["t"])])
    fig = go.Figure()
    if cd.empty:
        return tidy(fig, height)
    fig.add_trace(go.Candlestick(x=cd["t"], open=cd["o"], high=cd["h"], low=cd["l"], close=cd["c"], name="Futures 5m",
                                 increasing=dict(line_color=GREEN, fillcolor="#16a34a"),
                                 decreasing=dict(line_color=RED, fillcolor="#dc2626")))
    if s.get("vwap"):
        fig.add_hline(y=s["vwap"], line_color=PURPLE, line_width=1.4,
                      annotation_text=f"VWAP {s['vwap']:,.0f}", annotation_position="top left",
                      annotation_font=dict(size=12, color=PURPLE))
    wall_col = {"Call wall": RED, "Put wall": GREEN, "Max pain": AMBER}
    for w in tr.get("walls", []):
        c_ = wall_col.get(w["name"], GREY)
        fig.add_hline(y=w["fut"], line_color=c_, line_dash="dash", line_width=1.4,
                      annotation_text=f"{w['name']} {w['spot']:,} (fut {w['fut']:,.0f})", annotation_position="top right",
                      annotation_font=dict(size=12, color=c_))
    hi = dict(zip(cd["t"], cd["h"]))
    lo = dict(zip(cd["t"], cd["l"]))
    for kind in ("LONG", "SHORT", "SKIPPED"):
        xs, ys, tx = [], [], []
        for g in tr.get("signals", []):
            skipped = g["status"] == "SKIPPED"
            if (kind == "SKIPPED") != skipped or (not skipped and g["direction"] != kind):
                continue
            hh, mm = map(int, g["created"][11:16].split(":"))
            m = hh * 60 + mm - 5
            t = f"{m // 60:02d}:{m % 60:02d}"
            if t not in hi:
                continue
            up = g["direction"] == "LONG"
            xs.append(t)
            ys.append(lo[t] - 8 if up else hi[t] + 8)
            tx.append(f"{g['strategy']}<br>{'CE' if up else 'PE'} {g.get('option') or ''}<br>{g['status']}"
                      + (f" ({g['exit_reason']})" if g.get("exit_reason") else ""))
        if xs:
            colour = {"LONG": GREEN, "SHORT": RED, "SKIPPED": GREY}[kind]
            sym = {"LONG": "triangle-up", "SHORT": "triangle-down", "SKIPPED": "circle-open"}[kind]
            fig.add_trace(go.Scatter(x=xs, y=ys, mode="markers", name={"LONG": "CE trigger", "SHORT": "PE trigger",
                                                                       "SKIPPED": "Skipped"}[kind],
                                     marker=dict(symbol=sym, size=16, color=colour, line=dict(width=1, color="#000")),
                                     text=tx, hovertemplate="%{text}<extra></extra>"))
    a = tr.get("active")
    if a:
        use_t2 = (tr.get("config") or {}).get("use_t2", False)
        lines = [("Entry", a["fut_entry"], BLUE, "solid"), ("Stop", a.get("trail") or a["fut_stop"], RED, "solid"),
                 ("Target", a["fut_t1"], GREEN, "dot")] + ([("T2", a["fut_t2"], GREEN, "dash")] if use_t2 else [])
        for name, y, c_, dash in lines:
            fig.add_hline(y=y, line_color=c_, line_dash=dash, line_width=2,
                          annotation_text=f"{name} {y:,.0f}", annotation_position="bottom right",
                          annotation_font=dict(size=12, color=c_))
    fig.update_xaxes(type="category", rangeslider_visible=False, nticks=20)
    fig.update_yaxes(title_text="Futures", title_font=dict(size=11, color=MUTED))
    resume_marks(fig, s, cd["t"].tolist(), 5, rows=(None,))
    return tidy(fig, height, top=40)
