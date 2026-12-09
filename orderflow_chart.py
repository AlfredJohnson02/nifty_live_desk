"""'Order flow & footprint' tab, section 1: Price + Volume Profile + Order Flow, one Plotly figure.

    figure(s, height, tf, w0, w1, follow, levels, row, va_pct, prof, panels)

Data = the desk's LIVE state, Nifty FUTURES only (the index has no volume), aggregated with the shared functions:
  candles + session VWAP + volume   strategy_charts.regroup (the Overview / Session replay chart's aggregation)
  buy / sell / delta / CVD / levels footprint_chart.today_bars + footprint_chart.regroup (the footprint's)
  profile, POC / VAH / VAL          footprint_chart._profile + value_area (rows of 5 / 10 / 25 points)
Each aggregation is computed once per poll (state object) and timeframe and cached (_agg).

Layout: price (candles, toggleable levels: VWAP, opening range, session POC / VAH / VAL, previous day high / low /
close) with the volume profile docked on the right (same y-axis); below, sharing the x-axis: delta bars + CVD, and
volume bars. The time window (w0..w1, or Follow live: same width ending at the latest candle) sets the x range; all
candles stay in the figure so the chart can be panned back to the open.
"""
from typing import Dict, Iterable, Optional, Tuple

import candle_chart as CC
import footprint_chart as FC
import strategy_charts as SC

TFS = (1, 2, 3, 5, 10, 15)
ROWS = (5, 10, 25)                   # the collector stores 5-point levels: finer rows are not available
LEVELS = ("vwap", "or", "va", "pd")
PANELS = ("delta", "cvd", "vol")
GREEN, RED, PURPLE, AMBER, BLUE, NAVY, GREY = SC.GREEN, SC.RED, SC.PURPLE, "#f59e0b", "#3b82f6", "#93c5fd", SC.GREY
POC_C, VA_C, OUT_C = AMBER, "rgba(59,130,246,0.75)", "rgba(107,114,128,0.55)"

_agg: Dict[tuple, object] = {}
_agg_state: list = [None]


def _cached(s, key, fn):
    """Per-poll cache: everything is rebuilt only when a new state object arrives."""
    if _agg_state[0] is not s:
        _agg.clear()
        _agg_state[0] = s
    if key not in _agg:
        _agg[key] = fn()
    return _agg[key]


def aggregate(s, tf):
    """(candles at tf with VWAP, {bar time: flow bar at tf}) for the state's session day."""
    def run():
        cs = SC.regroup(CC.live_candles(s), tf)
        day = str(s.get("time_ist") or "")[:10]
        flow = {b["t"]: b for b in FC.regroup(FC.today_bars(s, day), tf)}
        return cs, flow
    return _cached(s, ("agg", tf), run)


def prev_day(s) -> Optional[dict]:
    """Previous day high / low / close as FUTURES prices (market profile's spot levels + today's basis)."""
    p = (s or {}).get("profile") or {}
    y, basis = p.get("yesterday") or {}, p.get("basis")
    if not y or basis is None:
        return None
    out = {k: round(y[k] + basis, 1) for k in ("high", "low", "close") if y.get(k) is not None}
    return out or None


def _row_centre(p, row):
    """A row's centre: rows hold whole 5-point levels from their lower edge (footprint_chart.row_of)."""
    return p + (row - FC.BASE_ROW) / 2


def figure(s, height=620, tf=3, w0="09:15", w1="15:30", follow=True, levels: Iterable[str] = LEVELS, row=5,
           va_pct=70, prof="session", panels: Iterable[str] = PANELS):
    """The section 1 figure, or None before the first candle."""
    from plotly.subplots import make_subplots
    go = SC._go()
    tf = int(tf) if int(tf) in TFS else 3
    row = float(row) if int(float(row)) in ROWS else 5.0
    va_pct = min(90, max(50, int(va_pct)))
    levels, panels = set(levels or ()), set(panels or ())
    candles = CC.live_candles(s)
    if not candles:
        return None
    cs, flow = aggregate(s, tf)
    x = [c["t"] for c in cs]
    a, b = CC.window_for(candles, w0, w1, follow)
    idx = [i for i, t in enumerate(x) if a <= t <= b] or [len(x) - 1]
    i0, i1 = idx[0], idx[-1]

    lower = [p for p in ("flow", "vol") if (p == "flow" and panels & {"delta", "cvd"}) or (p == "vol" and "vol" in panels)]
    nrows = 1 + len(lower)
    heights = {1: [1.0], 2: [0.74, 0.26], 3: [0.62, 0.22, 0.16]}[nrows]
    specs = [[{}, {}]] + [[{"secondary_y": p == "flow"}, None] for p in lower]
    fig = make_subplots(rows=nrows, cols=2, column_widths=[0.86, 0.14], horizontal_spacing=0.008,
                        vertical_spacing=0.025, row_heights=heights, shared_xaxes=True, specs=specs)

    # ---- price
    fig.add_trace(go.Candlestick(
        x=x, open=[c["o"] for c in cs], high=[c["h"] for c in cs], low=[c["l"] for c in cs], close=[c["c"] for c in cs],
        name="futures", showlegend=False, increasing=dict(line=dict(color=GREEN, width=1), fillcolor=GREEN),
        decreasing=dict(line=dict(color=RED, width=1), fillcolor=RED)), row=1, col=1)
    if "vwap" in levels:
        fig.add_trace(go.Scatter(x=x, y=[c.get("vwap") for c in cs], mode="lines", name="VWAP", showlegend=True,
                                 line=dict(color=PURPLE, width=1.6), hovertemplate="VWAP %{y:,.1f}<extra></extra>"),
                      row=1, col=1)
    lines = []                                            # (y, label, colour, dash)
    if "or" in levels:
        first = [c for c in candles if SC.OPEN_MIN <= SC._mins(c["t"]) < SC.OPEN_MIN + 15]
        if first:
            lo, hi = min(c["l"] for c in first), max(c["h"] for c in first)
            fig.add_hrect(y0=lo, y1=hi, fillcolor="rgba(59,130,246,0.08)", line_width=0, name="opening range",
                          showlegend=False, row=1, col=1)
            lines += [(hi, "OR high", "rgba(147,197,253,0.7)", "dot"), (lo, "OR low", "rgba(147,197,253,0.7)", "dot")]

    # ---- volume profile (session, or the visible window)
    use = list(flow.values()) if prof != "visible" else [flow[t] for t in x[i0:i1 + 1] if t in flow]
    pr = FC._profile(use, row)
    va = FC.value_area(pr, va_pct / 100) if pr else None
    if pr:
        ps = sorted(pr)
        tot = [pr[p][0] + pr[p][1] for p in ps]
        col_ = [POC_C if p == va["poc"] else VA_C if va["val"] <= p <= va["vah"] else OUT_C for p in ps]
        fig.add_trace(go.Bar(
            y=[_row_centre(p, row) for p in ps], x=tot, orientation="h", name="volume profile", showlegend=False,
            marker=dict(color=col_, line=dict(width=0)), width=row * 0.9,
            customdata=[[pr[p][0], pr[p][1]] for p in ps],
            hovertemplate="%{y:,.1f}: volume %{x:,.0f}<br>buy %{customdata[0]:,.0f} · sell %{customdata[1]:,.0f}"
                          "<extra></extra>"), row=1, col=2)
        fig.update_yaxes(matches="y", showticklabels=False, row=1, col=2)
        fig.update_xaxes(showticklabels=False, showgrid=False, zeroline=False, row=1, col=2,
                         title_text=f"profile · {'visible' if prof == 'visible' else 'session'} · {int(row)} pt",
                         title_font=dict(size=11, color=GREY))
        if "va" in levels:
            lines += [(_row_centre(va["poc"], row), "POC", AMBER, "dash"),
                      (_row_centre(va["vah"], row), f"VAH {va_pct}%", NAVY, "dot"),
                      (_row_centre(va["val"], row), f"VAL {va_pct}%", NAVY, "dot")]
    if "pd" in levels:
        pdl = prev_day(s) or {}
        for k_, lab in (("high", "PDH"), ("low", "PDL"), ("close", "PDC")):
            if pdl.get(k_) is not None:
                lines.append((pdl[k_], lab, GREY, "dashdot"))
    for y, lab, c_, dash in lines:
        for col in ((1, 2) if pr else (1,)):
            fig.add_hline(y=y, line=dict(color=c_, width=1.2, dash=dash), name=lab, showlegend=False, row=1, col=col,
                          **({"annotation_text": f"{lab} {y:,.0f}", "annotation_position": "top left",
                              "annotation_font": dict(size=11, color=c_)} if col == 1 else {}))

    # ---- order flow below (same x-axis)
    r = 2
    if "flow" in lower:
        fb = [flow.get(t) for t in x]
        if "delta" in panels:
            d = [f["delta"] if f else None for f in fb]
            fig.add_trace(go.Bar(x=x, y=d, name="delta", showlegend=False, opacity=0.85,
                                 marker=dict(color=[GREEN if (v or 0) >= 0 else RED for v in d], line=dict(width=0)),
                                 hovertemplate="%{x} delta %{y:,.0f}<extra></extra>"), row=r, col=1)
        if "cvd" in panels:
            fig.add_trace(go.Scatter(x=x, y=[f["cvd"] if f else None for f in fb], mode="lines", name="CVD",
                                     showlegend=True, line=dict(color=NAVY, width=1.8), connectgaps=True,
                                     hovertemplate="%{x} CVD %{y:,.0f}<extra></extra>"),
                          row=r, col=1, secondary_y="delta" in panels)
        fig.update_yaxes(title_text="Δ / CVD" if panels >= {"delta", "cvd"} else ("Δ" if "delta" in panels else "CVD"),
                         title_font=dict(size=11, color=GREY), tickformat=".2s", row=r, col=1)
        r += 1
    if "vol" in lower:
        fig.add_trace(go.Bar(x=x, y=[c.get("v") or 0 for c in cs], name="volume", showlegend=False, opacity=0.8,
                             marker=dict(color=[GREEN if c["c"] >= c["o"] else RED for c in cs], line=dict(width=0)),
                             hovertemplate="%{x} volume %{y:,.0f}<extra></extra>"), row=r, col=1)
        fig.update_yaxes(title_text="Vol", title_font=dict(size=11, color=GREY), tickformat=".2s", row=r, col=1)

    # ---- axes: window, fitted y ranges, crosshair
    for rr in range(1, nrows + 1):
        fig.update_xaxes(type="category", rangeslider_visible=False, nticks=14, range=[i0 - 0.5, i1 + 0.5],
                         showspikes=True, spikemode="across", spikesnap="cursor", spikethickness=1,
                         spikecolor="#6b7280", spikedash="dot", row=rr, col=1)
    vis = cs[i0:i1 + 1]
    ys = [c["l"] for c in vis] + [c["h"] for c in vis] + [c["vwap"] for c in vis if c.get("vwap") and "vwap" in levels]
    lo, hi = min(ys), max(ys)
    pad = max(5.0, (hi - lo) * 0.06)
    fig.update_yaxes(range=[lo - pad, hi + pad], tickformat=",.0f", side="right", showspikes=True, spikemode="across",
                     spikesnap="cursor", spikethickness=1, spikecolor="#6b7280", spikedash="dot", row=1, col=1)
    fig.update_layout(bargap=0.15, hovermode="closest", dragmode="pan")
    return SC.style(fig, height, legend=True, top=30)


def from_query(s, q: dict, height: int):
    """/fig?kind=orderflow&tf=..&w0=..&w1=..&follow=1&lv=vwap,or&row=5&vap=70&prof=session&pan=delta,cvd,vol"""
    split = lambda v, dflt: tuple(x for x in str(v).split(",") if x) if v is not None else dflt
    key = ("fig", height) + tuple(sorted(q.items()))
    return _cached(s, key, lambda: figure(
        s, height, int(q.get("tf", 3)), q.get("w0", "09:15"), q.get("w1", "15:30"), q.get("follow", "1") == "1",
        split(q.get("lv"), LEVELS), float(q.get("row", 5)), int(q.get("vap", 70)), q.get("prof", "session"),
        split(q.get("pan"), PANELS)))
