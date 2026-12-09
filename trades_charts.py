"""Plotly figures for the trade tabs (Trades & Claude Live / History, Trade Triggers History). Profit = green, loss = red everywhere.

  cum_pnl_figure      cumulative net P&L: one marker per closed trade (green win, red loss), faint connecting line
  timeline_figure     entry -> exit bar per trade on a 09:15-15:30 axis (the live board's timeline layout)
  month_calendar_figure  one square per weekday of a month, green / red by the day's net (intensity = size)
  daily_bars_figure   daily net bars, green / red
  group_bars_figure   net P&L per group (Trade Triggers History: per trigger), green / red
Calendar and bars carry the date as customdata, so a click (st.plotly_chart on_select) selects that day.
"""
import calendar as _cal
from datetime import date, datetime

import pandas as pd
import plotly.graph_objects as go

import strategy_charts as SC
import trades_core as TC

GREEN, RED, BLUE, GREY, INK = SC.GREEN, SC.RED, SC.BLUE, SC.GREY, SC.INK
OPEN_MIN, CLOSE_MIN = SC.OPEN_MIN, SC.CLOSE_MIN
rs, short_date = SC.rs, SC.short_date


def _col(x):
    return GREEN if (x or 0) > 0 else RED if (x or 0) < 0 else GREY


def _hm(t) -> str:
    return str(t or "")[:5]


def _short_money(x) -> str:
    a = abs(x)
    s = f"{a / 1e5:.1f}L" if a >= 1e5 else f"{a / 1e3:.1f}k" if a >= 1e3 else f"{a:.0f}"
    return ("+" if x > 0 else "-" if x < 0 else "") + "₹" + s


def _empty(fig, text, height):
    fig.add_annotation(text=text, showarrow=False, font=dict(size=13, color=GREY), xref="paper", yref="paper",
                       x=0.5, y=0.5)
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)
    return SC.style(fig, height)


def cum_pnl_figure(df: pd.DataFrame, height=320, unrealised=None, now=None, extra_cols=(), day=None):
    """Cumulative net, trade by trade: x = exit time, a marker per closed trade (main visual), faint line.
    unrealised: today's open P&L, drawn as a hollow blue marker at `now` ("HH:MM:SS") on top of the realised net.
    extra_cols: (column, label) pairs added to the hover (the live Trade Triggers tab: trigger, strategy).
    day: the session date, so the open-P&L point shows before the first trade has closed."""
    fig = go.Figure()
    c = TC._ordered(df)
    if not len(c) and unrealised is not None and now and day:
        xn = pd.to_datetime(f"{day} {str(now)[:8]}", errors="coerce")
        fig.add_trace(go.Scatter(x=[xn], y=[unrealised], mode="markers", showlegend=False, hoverinfo="text",
                                 hovertext=[f"open trades {rs(unrealised, True)} (nothing closed yet)"],
                                 marker=dict(size=12, color="rgba(0,0,0,0)", line=dict(width=2, color=BLUE))))
        fig.add_hline(y=0, line_color="#333", line_width=1)
        fig.update_yaxes(tickprefix="₹", tickformat=",.0f")
        return SC.style(fig, height, top=14)
    if not len(c):
        return _empty(fig, "No closed trades in this period.", height)
    x = pd.to_datetime(c["date"].astype(str) + " " + c["closed"].astype(str).str.slice(0, 8), errors="coerce")
    nets = c["net"].fillna(0.0)
    cum = nets.cumsum()
    more = lambda r: "".join(f"{lab}: {r.get(col)}<br>" for col, lab in extra_cols if r.get(col) is not None)
    strike = lambda r: f" · strike {r['strike']:,.0f}" if extra_cols and r.get("strike") == r.get("strike")         and r.get("strike") is not None else ""
    hover = [f"<b>{short_date(r['date'])} {_hm(r['closed'])}</b><br>{more(r)}{r['option']} · {r['side']}{strike(r)}<br>"
             f"entry {r['entry']:.2f} ({_hm(r['opened'])}) → exit {r['exit_price']:.2f}<br>"
             f"{r.get('exit_reason') or ''} · trade <b>{rs(n, True)}</b><br>cumulative {rs(cu, True)}"
             for (_, r), n, cu in zip(c.iterrows(), nets, cum)]
    fig.add_trace(go.Scatter(x=x, y=cum, mode="lines", line=dict(color="rgba(156,163,175,0.35)", width=1.3),
                             hoverinfo="skip", showlegend=False))
    fig.add_trace(go.Scatter(x=x, y=cum, mode="markers", name="closed trade", hovertext=hover, hoverinfo="text",
                             marker=dict(size=12, color=[_col(n) for n in nets], line=dict(width=1.2, color="#fff")),
                             showlegend=False))
    if unrealised is not None and now:
        xn = pd.to_datetime(f"{c['date'].iloc[-1]} {str(now)[:8]}", errors="coerce")
        y0 = float(cum.iloc[-1])
        fig.add_trace(go.Scatter(x=[x.iloc[-1], xn], y=[y0, y0 + unrealised], mode="lines+markers",
                                 line=dict(color=BLUE, width=1.2, dash="dot"),
                                 marker=dict(size=[0, 12], color="rgba(0,0,0,0)", line=dict(width=2, color=BLUE)),
                                 hovertext=["", f"incl. open trades {rs(y0 + unrealised, True)}"], hoverinfo="text",
                                 showlegend=False))
    fig.add_hline(y=0, line_color="#333", line_width=1)
    if c["date"].nunique() > 1:                          # skip nights and weekends on the time axis
        fig.update_xaxes(rangebreaks=[dict(bounds=["sat", "mon"]), dict(bounds=[15.6, 9.2], pattern="hour")])
    fig.update_yaxes(tickprefix="₹", tickformat=",.0f")
    return SC.style(fig, height, top=14)


def timeline_figure(df: pd.DataFrame, height=None, now_min=None):
    """One horizontal bar per trade from entry to exit (the live board's timeline): green win, red loss, blue open."""
    fig = go.Figure()
    if df is None or not len(df):
        return _empty(fig, "No trades.", 160)
    t = df.sort_values("opened", key=lambda s: s.astype(str)).reset_index(drop=True)
    now_min = now_min or CLOSE_MIN
    mins = lambda v: SC._mins(v) if isinstance(v, str) and ":" in v else None
    base = [mins(v) or OPEN_MIN for v in t["opened"]]
    end = [mins(v) if isinstance(v, str) else now_min for v in t["closed"]]
    open_ = [not isinstance(v, str) for v in t["closed"]]
    cols = [BLUE if o else _col(n) for o, n in zip(open_, t["net"])]
    fig.add_trace(go.Bar(
        orientation="h", y=[f"{_hm(o)} {opt}" for o, opt in zip(t["opened"], t["option"])], base=base,
        x=[max(1, (e or b) - b) for b, e in zip(base, end)], marker=dict(color=cols, opacity=0.9, line=dict(width=0)),
        text=[f"{str(opt).replace('NIFTY ', '')} {rs(n, True)}" for opt, n in zip(t["option"], t["net"])],
        textposition="auto", insidetextanchor="start", textfont=dict(size=11.5, color="#fff"),
        hovertext=[f"<b>{r['option']}</b> {_hm(r['opened'])}–{_hm(r['closed']) if isinstance(r['closed'], str) else 'open'}"
                   f"<br>entry {r['entry']:.2f} → "
                   + (f"exit {r['exit_price']:.2f}" if r['exit_price'] == r['exit_price'] else "open")
                   + f"<br>{r.get('exit_reason') or ''} · net <b>{rs(r['net'], True)}</b>" for _, r in t.iterrows()],
        hoverinfo="text", showlegend=False))
    ticks = list(range(OPEN_MIN, CLOSE_MIN + 1, 30))
    fig.update_xaxes(range=[OPEN_MIN, CLOSE_MIN + 2], tickvals=ticks, ticktext=[SC._hm(m) for m in ticks])
    fig.update_yaxes(autorange="reversed", showticklabels=False)
    fig.add_vline(x=now_min, line=dict(color="#4b5563", width=1, dash="dot"))
    fig.update_layout(bargap=0.35)
    return SC.style(fig, height or max(170, 30 * len(t) + 60), top=8)


def month_calendar_figure(daily: pd.DataFrame, month: str, height=None):
    """Calendar of one month ("YYYY-MM"): a square per weekday, green profit / red loss, intensity by size.
    customdata = the date for trading days ("" otherwise), so a click opens that day."""
    y, m = map(int, month.split("-"))
    by = {str(r["date"]): r for _, r in daily.iterrows()} if len(daily) else {}
    big = max((abs(float(r["net"])) for r in by.values()), default=1.0) or 1.0
    first_wd = date(y, m, 1).weekday()
    xs, ys, cols, texts, hov, cd = [], [], [], [], [], []
    for d in range(1, _cal.monthrange(y, m)[1] + 1):
        dt = date(y, m, d)
        if dt.weekday() > 4:
            continue
        r = by.get(dt.isoformat())
        xs.append(dt.weekday())
        ys.append((d - 1 + first_wd) // 7)
        if r is not None:
            net = float(r["net"])
            a = 0.3 + 0.7 * min(1.0, abs(net) / big)
            cols.append(f"rgba(34,197,94,{a:.2f})" if net > 0 else f"rgba(239,68,68,{a:.2f})" if net < 0 else "#374151")
            texts.append(f"<b>{d}</b><br>{_short_money(net)}")
            hov.append(f"<b>{short_date(dt)}</b><br>net <b>{rs(net, True)}</b><br>{int(r['trades'])} trades · "
                       f"{int(r['wins'])} won / {int(r['losses'])} lost<br>click to open the day")
            cd.append(dt.isoformat())
        else:
            cols.append("#111111")
            texts.append(f"<span style='color:#4b5563'>{d}</span>")
            hov.append(f"{short_date(dt)}: no trades")
            cd.append("")
    weeks = max(ys) + 1 if ys else 5
    fig = go.Figure(go.Scatter(x=xs, y=ys, mode="markers+text", text=texts, textfont=dict(size=11, color="#fff"),
                               customdata=cd, hovertext=hov, hoverinfo="text", showlegend=False,
                               marker=dict(symbol="square", size=52, color=cols, line=dict(width=1, color="#2a2a2a"))))
    fig.update_xaxes(tickvals=[0, 1, 2, 3, 4], ticktext=["Mon", "Tue", "Wed", "Thu", "Fri"], side="top",
                     showgrid=False, range=[-0.6, 4.6])
    fig.update_yaxes(visible=False, autorange=False, range=[weeks - 0.4, -0.6], showgrid=False)
    fig.update_layout(clickmode="event+select", dragmode=False)
    return SC.style(fig, height or 70 * weeks + 50, top=28)


def daily_bars_figure(daily: pd.DataFrame, height=300):
    """Daily net bars (green / red); customdata = the date for click selection."""
    fig = go.Figure()
    if not len(daily):
        return _empty(fig, "No trading days in this period.", height)
    nets = daily["net"].astype(float)
    fig.add_trace(go.Bar(x=[short_date(d)[:-5] for d in daily["date"]], y=nets, customdata=list(daily["date"]),
                         marker_color=[_col(n) for n in nets],
                         hovertext=[f"<b>{short_date(r['date'])}</b><br>net <b>{rs(float(r['net']), True)}</b><br>"
                                    f"{int(r['trades'])} trades · click to open" for _, r in daily.iterrows()],
                         hoverinfo="text", showlegend=False))
    fig.add_hline(y=0, line_color="#333", line_width=1)
    fig.update_xaxes(type="category")
    fig.update_yaxes(tickprefix="₹", tickformat=",.0f")
    fig.update_layout(clickmode="event+select", dragmode=False)
    return SC.style(fig, height, top=14)


def group_bars_figure(stats: pd.DataFrame, col: str, height=None):
    """Net P&L per group (TC.group_stats rows, e.g. per trigger): one horizontal bar each, green profit / red loss."""
    fig = go.Figure()
    if stats is None or not len(stats):
        return _empty(fig, "No closed trades in this period.", height or 160)
    nets = stats["net"].astype(float)
    fig.add_trace(go.Bar(orientation="h", y=[str(x) for x in stats[col]], x=nets, marker_color=[_col(n) for n in nets],
                         text=[_short_money(n) for n in nets], textposition="auto",
                         hovertext=[f"<b>{r[col]}</b><br>net <b>{rs(float(r['net']), True)}</b><br>{int(r['trades'])} "
                                    f"trades · {int(r['wins'])} won · {int(r['losses'])} lost · win rate "
                                    f"{float(r['win_rate']):.0f}%" for _, r in stats.iterrows()],
                         hoverinfo="text", showlegend=False))
    fig.add_vline(x=0, line_color="#333", line_width=1)
    fig.update_yaxes(autorange="reversed", type="category")
    fig.update_xaxes(tickprefix="₹", tickformat=",.0f")
    return SC.style(fig, height or max(170, 34 * len(stats) + 60), top=10)


def months_in(start, end, daily: pd.DataFrame):
    """["YYYY-MM", ...] newest first: the months of the range (or of the trading days when the range is open)."""
    ds = [str(d) for d in daily["date"]] if len(daily) else []
    lo = str(start) if start else (min(ds) if ds else None)
    hi = str(end) if end else (max(ds) if ds else None)
    if not lo or not hi:
        return [datetime.now().strftime("%Y-%m")]
    y, m = int(lo[:4]), int(lo[5:7])
    out = []
    while f"{y:04d}-{m:02d}" <= hi[:7]:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out[::-1] or [hi[:7]]
