"""Charts and live data for the "Trades & Claude" tab (Engine A).

  payload(s, q, ...)   body of /strategy.json (served by livechart.py, port 8502): everything the self-updating
                       Part A component draws, built from the collector's latest state. Cached per state object and
                       timeframe (a new poll = a new state), so many browser tabs cost one build per poll.
  *_figure(...)        Plotly figures for Part B (history and analysis), one visual language: black background,
                       one accent colour, green = profit, red = loss, hover in Rs with Indian digit grouping.
"""
import json
import math
import time as _time
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional

GREEN, RED, AMBER, BLUE, NAVY, GREY, INK = "#22c55e", "#ef4444", "#f59e0b", "#3b82f6", "#93c5fd", "#9ca3af", "#e5e7eb"
PURPLE, GRID, LINE = "#a78bfa", "#161616", "#2a2a2a"
ACCENT = BLUE
OPEN_MIN, CLOSE_MIN = 9 * 60 + 15, 15 * 60 + 30


def inr(x, dec=0) -> str:
    """Indian digit grouping: 123456 -> '1,23,456'."""
    if x is None:
        return "-"
    neg = x < 0
    s = f"{abs(float(x)):.{dec}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return ("-" if neg else "") + whole + ("." + frac if frac else "")


def rs(x, sign=False, dec=0) -> str:
    if x is None:
        return "-"
    return ("+" if sign and x > 0 else "-" if x < 0 else "") + "₹" + inr(abs(x), dec)


def long_date(d) -> str:
    """'Friday, 4 December 2026'."""
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return f"{d:%A}, {d.day} {d:%B %Y}"


def short_date(d) -> str:
    """'Fri 4 Dec 2026'."""
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return f"{d:%a} {d.day} {d:%b %Y}"


def _mins(hm: str) -> int:
    h, m = str(hm)[:5].split(":")
    return int(h) * 60 + int(m)


def _hm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def bucket(hm: str, tf: int) -> str:
    x = _mins(hm)
    return _hm(OPEN_MIN + ((x - OPEN_MIN) // tf) * tf) if x >= OPEN_MIN else str(hm)[:5]


def regroup(candles: List[dict], tf: int) -> List[dict]:
    """1-min candles -> tf-min candles with the session VWAP at each candle's close."""
    out: Dict[str, dict] = {}
    pv = vol = 0.0
    for c in candles:
        v = float(c.get("v") or 0)
        p = float(c.get("pv") or 0) or (c["h"] + c["l"] + c["c"]) / 3 * v
        pv, vol = pv + p, vol + v
        b = bucket(c["t"], tf) if tf > 1 else str(c["t"])[:5]
        o = out.get(b)
        if o is None:
            out[b] = o = {"t": b, "o": c["o"], "h": c["h"], "l": c["l"], "c": c["c"], "v": v}
        else:
            o["h"], o["l"], o["c"], o["v"] = max(o["h"], c["h"]), min(o["l"], c["l"]), c["c"], o["v"] + v
        o["vwap"] = round(pv / vol, 2) if vol else None
    return list(out.values())


def fut_level(t: dict, premium: Optional[float]) -> Optional[float]:
    """An option premium level as an approximate futures price (via delta): for SL / target lines on the chart."""
    d, fe, e = t.get("delta"), t.get("fut_entry"), t.get("entry")
    if premium is None or not d or fe is None or e is None or abs(d) < 0.05:
        return None
    return round(fe + (premium - e) / d, 1)


# =============================================================================================== live payload
def market_closed(s, today=None) -> bool:
    try:
        import footprint_chart as FC
        return FC.market_closed(s, today)
    except Exception:
        return "closed" in str(s.get("source") or "").lower()


def _trade_view(t: dict) -> dict:
    """A trade from the state, trimmed for the page."""
    net = t.get("net")
    return {"id": t.get("id"), "opened": t.get("opened_s") or t.get("opened"), "closed": t.get("closed"),
            "option": (t.get("symbol") or "").replace("NIFTY ", ""), "side": t.get("side"), "strike": t.get("strike"),
            "lots": t.get("lots"), "qty": t.get("qty"), "capital": t.get("capital_used"), "flag": t.get("size_flag"),
            "entry": t.get("entry"), "sl": t.get("sl"), "initial_sl": t.get("initial_sl"), "target": t.get("target"),
            "exit": t.get("exit"), "status": t.get("status"), "now": t.get("price_now"), "gross": t.get("gross"),
            "charges": t.get("charges"), "net": net, "r": t.get("r_multiple"), "delta": t.get("delta"),
            "iv": t.get("iv"), "claude": (t.get("claude") or {}).get("verdict") or "off",
            "claude_reason": (t.get("claude") or {}).get("reasoning"), "origin": t.get("origin") or "LIVE",
            "reasons": t.get("reasons") or [], "sl_moves": t.get("sl_moves") or [],
            "path": t.get("premium_path") or [], "max": t.get("max_premium"), "min": t.get("min_premium"),
            "fut_entry": t.get("fut_entry"), "fut_exit": t.get("fut_exit"), "conf": t.get("confirmations")}


def _feed(events: List[dict], trades: Dict[str, dict]) -> List[dict]:
    out = []
    for e in events[::-1][:40]:
        k, t = e.get("kind"), trades.get(e.get("id") or "") or {}
        opt = str(e.get("symbol") or "").replace("NIFTY ", "")
        if k == "ENTRY":
            text = (f"BUY {opt} @ {t.get('entry', 0):.2f} · SL {t.get('initial_sl') or t.get('sl') or 0:.2f} · "
                    f"target {t.get('target', 0):.2f} · {t.get('lots') or 0} × 65") if t else f"BUY {opt}"
        elif k == "EXIT":
            net = e.get("net")
            text = f"EXIT {opt} ({e.get('status')})" + (f" · net {rs(net, True)}" if net is not None else "")
        elif k == "SL_MOVED":
            text = f"{opt}: {e.get('note')}"
        elif k == "SKIPPED":
            text = f"Skipped {opt}: {e.get('note')}"
        else:
            text = f"Claude: {e.get('note')}"
        out.append({"time": e.get("time"), "kind": k, "text": text, "origin": e.get("origin"), "id": e.get("id"),
                    "net": e.get("net")})
    return out


def _net_path(trades: List[dict], now_hm: str) -> List[list]:
    """Cumulative realised net, stepping at each exit: [[minute, cum], ...] from 09:15."""
    pts, run = [[OPEN_MIN, 0.0]], 0.0
    for t in sorted((t for t in trades if t.get("closed") and t.get("net") is not None), key=lambda t: t["closed"]):
        run += t["net"]
        pts.append([_mins(t["closed"]), round(run, 2)])
    end = min(max(_mins(now_hm), pts[-1][0]), CLOSE_MIN)
    pts.append([end, round(run, 2)])
    return pts


def _capital_path(trades: List[dict], now_hm: str) -> List[list]:
    ev = []
    for t in trades:
        if t.get("capital") and t.get("opened"):
            ev.append((_mins(t["opened"]), 1, t["capital"]))
            if t.get("closed"):
                ev.append((_mins(t["closed"]), 0, -t["capital"]))
    pts, run = [[OPEN_MIN, 0.0]], 0.0
    for m, _, c in sorted(ev):
        run += c
        pts.append([m, round(run, 2)])
    pts.append([max(_mins(now_hm), pts[-1][0]), round(run, 2)])
    return pts


def _peak(path) -> float:
    return max((p[1] for p in path), default=0.0)


def build(s: dict, tf: int = 1, live: bool = False, today=None) -> dict:
    """Everything Part A draws (see strategy_view.LIVE_HTML)."""
    ea = s.get("engine_a") or {}
    day = s.get("session_date") or str(s.get("time_ist", ""))[:10]
    now_hm = str(s.get("time_ist", ""))[11:16] or "15:30"
    trades = [_trade_view(t) for t in s.get("trades") or []]
    by_id = {t["id"]: t for t in trades if t.get("id")}
    closed = [t for t in trades if t.get("closed")]
    nets = [t["net"] for t in closed if t.get("net") is not None]
    rs_ = [t["r"] for t in closed if t.get("r") is not None]
    wins = sum(1 for x in nets if x > 0)
    op = next((t for t in trades if not t.get("closed")), None)
    unreal = op["net"] if op else None
    net_path = _net_path(trades, now_hm)
    cap_path = _capital_path(trades, now_hm)
    charges_path, run = [[OPEN_MIN, 0.0]], 0.0
    for t in sorted(closed, key=lambda t: t["closed"]):
        run += t.get("charges") or 0
        charges_path.append([_mins(t["closed"]), round(run, 2)])
    cs = regroup(s.get("candles") or [], max(1, int(tf)))
    if op:
        op = dict(op, sl_fut=fut_level(op, op["sl"]), tgt_fut=fut_level(op, op["target"]))
    marks = []
    for t in trades:
        hover = (f"<b>{t['option']}</b> · {t['lots'] or 0} × 65 = {t['qty'] or 0}<br>entry {t['entry']:.2f} · "
                 f"SL {(t['initial_sl'] or t['sl']):.2f} · target {t['target']:.2f}<br>capital {rs(t['capital'])}"
                 + (f"<br>{t['reasons'][0][:90]}" if t["reasons"] else ""))
        marks.append({"k": "entry", "x": bucket(t["opened"], tf), "y": t.get("fut_entry"), "side": t["side"],
                      "text": f"{t['opened'][:5]} ENTRY " + hover, "id": t["id"]})
        if t.get("closed"):
            net = t.get("net")
            marks.append({"k": "exit", "x": bucket(t["closed"], tf), "y": t.get("fut_exit"), "net": net,
                          "text": f"{t['closed'][:5]} EXIT <b>{t['option']}</b> @ {t['exit']:.2f} ({t['status']})"
                                  f"<br>net <b>{rs(net, True)}</b> · {t['r'] if t['r'] is not None else '-'}R",
                          "id": t["id"]})
    cap_total = sum(t.get("capital") or 0 for t in trades)
    return {
        "status": "ok", "day": day, "day_long": long_date(day), "day_short": short_date(day),
        "time": str(s.get("time_ist", ""))[11:19], "now_min": _mins(now_hm), "source": s.get("source"),
        "updated_at": s.get("updated_at"), "live": bool(live), "closed": market_closed(s, today), "tf": tf,
        "kpi": {"trades": len(trades), "closed": len(closed), "wins": wins, "losses": sum(1 for x in nets if x < 0),
                "win_pct": round(100 * wins / len(nets), 1) if nets else None, "net": round(sum(nets), 2),
                "unrealised": unreal, "capital": round(cap_total, 2), "peak_capital": _peak(cap_path),
                "charges": round(sum(t.get("charges") or 0 for t in closed), 2),
                "avg_r": round(sum(rs_) / len(rs_), 2) if rs_ else None},
        "paths": {"net": net_path, "capital": cap_path, "charges": charges_path},
        "open": op, "trades": trades,
        "feed": _feed(list(ea.get("events") or []), by_id),
        "claude": s.get("claude"), "sizing": ea.get("sizing"),
        "candles": {"t": [c["t"] for c in cs], "o": [c["o"] for c in cs], "h": [c["h"] for c in cs],
                    "l": [c["l"] for c in cs], "c": [c["c"] for c in cs], "vwap": [c.get("vwap") for c in cs]},
        "or": s.get("opening_range"), "marks": marks,
    }


_cache: Dict[tuple, bytes] = {}
_cache_state: list = [None]


def payload(s, q, running=True, today=None, live=False) -> bytes:
    """Body of /strategy.json. Cached per (state object, timeframe): rebuilt only when a new poll arrives."""
    if not running and not s:
        return b'{"status":"stopped"}'
    if not s:
        return b'{"status":"waiting"}'
    try:
        tf = max(1, min(30, int(q.get("tf", 1))))
    except (TypeError, ValueError):
        tf = 1
    key = (tf, bool(running), bool(live))
    if _cache_state[0] is not s:
        _cache.clear()
        _cache_state[0] = s
    body = _cache.get(key)
    if body is None:
        d = build(s, tf, live=live and running, today=today)
        d["running"] = bool(running)
        body = json.dumps(d, separators=(",", ":"), default=str).encode("utf-8")
        _cache[key] = body
    return body


# =============================================================================================== Plotly (Part B)
def _go():
    import plotly.graph_objects as go
    return go


def style(fig, height=300, legend=False, top=36):
    fig.update_layout(height=height, template="plotly_dark", paper_bgcolor="#000000", plot_bgcolor="#000000",
                      font=dict(family="Inter, Segoe UI, Arial, sans-serif", size=13, color=INK),
                      margin=dict(l=8, r=8, t=top, b=8), showlegend=legend, hovermode="closest",
                      legend=dict(orientation="h", yanchor="bottom", y=1.01, x=0, bgcolor="rgba(0,0,0,0)"),
                      hoverlabel=dict(font_size=13, bgcolor="#161616", font_color=INK, bordercolor="#333"),
                      title_font=dict(size=14, color=INK))
    fig.update_xaxes(gridcolor=GRID, linecolor=LINE, zeroline=False, tickfont=dict(size=12, color=GREY))
    fig.update_yaxes(gridcolor=GRID, linecolor=LINE, zeroline=False, tickfont=dict(size=12, color=GREY))
    return fig


def _pnl_col(x):
    return GREEN if (x or 0) > 0 else RED if (x or 0) < 0 else GREY


def calendar_figure(summaries: List[dict], height=None):
    """Daily net P&L as a calendar (weeks across, Mon-Fri down); green / red intensity. One point per day, so a
    click selects it (customdata = the date)."""
    go = _go()
    fig = go.Figure()
    days = sorted(summaries, key=lambda s: s["date"])
    if not days:
        return style(fig, 160)
    d0 = date.fromisoformat(days[0]["date"])
    monday0 = d0 - timedelta(days=d0.weekday())
    big = max((abs(s["net"]) for s in days), default=1) or 1
    xs, ys, cols, texts, cd, sizes = [], [], [], [], [], []
    for s in days:
        d = date.fromisoformat(s["date"])
        if d.weekday() > 4:
            continue
        xs.append((d - monday0).days // 7)
        ys.append(d.weekday())
        a = 0.25 + 0.75 * min(1.0, abs(s["net"]) / big)
        cols.append(f"rgba(34,197,94,{a:.2f})" if s["net"] > 0 else f"rgba(239,68,68,{a:.2f})" if s["net"] < 0
                    else "#1f2937")
        texts.append(f"<b>{short_date(d)}</b><br>net <b>{rs(s['net'], True)}</b><br>{s['trades']} trades"
                     + (f" · win {s['win_pct']:.0f}%" if s.get("win_pct") is not None else "") + "<br>click to open")
        cd.append(s["date"])
    weeks = max(xs) + 1 if xs else 1
    fig.add_trace(go.Scatter(x=xs, y=ys, mode="markers", customdata=cd, hovertext=texts, hoverinfo="text",
                             marker=dict(symbol="square", size=26, color=cols, line=dict(width=1, color="#2a2a2a")),
                             showlegend=False, name="day"))
    labels = [(monday0 + timedelta(weeks=w)) for w in range(weeks)]
    fig.update_xaxes(tickvals=list(range(weeks)), ticktext=[f"{d.day} {d:%b}" for d in labels], showgrid=False,
                     range=[-0.7, max(weeks, 6) - 0.3])
    fig.update_yaxes(tickvals=[0, 1, 2, 3, 4], ticktext=["Mon", "Tue", "Wed", "Thu", "Fri"], autorange="reversed",
                     showgrid=False, range=[4.6, -0.6])
    fig.update_layout(clickmode="event+select", dragmode=False)
    return style(fig, height or 230, top=10)


def equity_figure(eq: List[dict], height=320):
    """Cumulative net (trade by trade) with the drawdown shaded underneath."""
    go = _go()
    fig = go.Figure()
    if not eq:
        return style(fig, height)
    x = list(range(1, len(eq) + 1))
    hov = [f"<b>#{i}</b> {e['date']} {str(e['time'] or '')[:5]} · {e['option']}<br>trade {rs(e['net'], True)}"
           f"<br>cumulative <b>{rs(e['cum'], True)}</b><br>drawdown {rs(e['dd'], True)}" for i, e in zip(x, eq)]
    fig.add_trace(go.Scatter(x=x, y=[e["dd"] for e in eq], fill="tozeroy", mode="lines", name="drawdown",
                             line=dict(color="rgba(239,68,68,0.6)", width=1), fillcolor="rgba(239,68,68,0.18)",
                             hoverinfo="skip"))
    fig.add_trace(go.Scatter(x=x, y=[e["cum"] for e in eq], mode="lines+markers", name="cumulative net",
                             line=dict(color=ACCENT, width=2.5), marker=dict(size=5, color=[_pnl_col(e["net"]) for e in eq]),
                             hovertext=hov, hoverinfo="text"))
    fig.add_hline(y=0, line_color="#333", line_width=1)
    fig.update_xaxes(title_text="trade #", title_font=dict(size=11, color=GREY))
    fig.update_yaxes(tickprefix="₹", tickformat=",.0f")
    return style(fig, height, legend=True)


def daily_bars_figure(summaries: List[dict], height=280):
    go = _go()
    days = sorted(summaries, key=lambda s: s["date"])
    fig = go.Figure(go.Bar(x=[short_date(s["date"])[:-5] for s in days], y=[s["net"] for s in days],
                           marker_color=[_pnl_col(s["net"]) for s in days],
                           hovertext=[f"<b>{short_date(s['date'])}</b><br>net {rs(s['net'], True)}<br>{s['trades']} trades"
                                      for s in days], hoverinfo="text"))
    fig.update_yaxes(tickprefix="₹", tickformat=",.0f")
    fig.update_xaxes(type="category")
    return style(fig, height)


def r_histogram_figure(trades: List[dict], height=280):
    go = _go()
    rs_ = [float(t["r_multiple"]) for t in trades if t.get("r_multiple") is not None]
    fig = go.Figure()
    if rs_:
        lo, hi = math.floor(min(rs_) * 2) / 2, math.ceil(max(rs_) * 2) / 2 + 0.5
        edges = [lo + 0.5 * i for i in range(int((hi - lo) / 0.5) + 1)]
        counts = [sum(1 for r in rs_ if a <= r < b) for a, b in zip(edges, edges[1:])]
        mids = [(a + b) / 2 for a, b in zip(edges, edges[1:])]
        fig.add_trace(go.Bar(x=mids, y=counts, width=0.46, marker_color=[GREEN if m > 0 else RED for m in mids],
                             hovertext=[f"{a:+.1f}R to {b:+.1f}R: <b>{c}</b> trades"
                                        for a, b, c in zip(edges, edges[1:], counts)], hoverinfo="text"))
        fig.add_vline(x=0, line_color="#444", line_width=1)
    fig.update_xaxes(title_text="R multiple", title_font=dict(size=11, color=GREY), ticksuffix="R")
    return style(fig, height)


def outcome_donut_figure(trades: List[dict], height=280):
    go = _go()
    sq = [t for t in trades if t.get("exit_reason") == "SQUARED_OFF"]
    rest = [t for t in trades if t.get("exit_reason") not in ("SQUARED_OFF", "OPEN", None)]
    w = sum(1 for t in rest if (t.get("net") or 0) > 0)
    l = sum(1 for t in rest if (t.get("net") or 0) <= 0)
    vals, labels, cols = [w, l, len(sq)], ["Win", "Loss", "Square-off"], [GREEN, RED, AMBER]
    fig = go.Figure(go.Pie(values=vals, labels=labels, hole=0.62, marker=dict(colors=cols, line=dict(color="#000", width=2)),
                           textinfo="label+value", hovertemplate="%{label}: %{value} trades (%{percent})<extra></extra>",
                           sort=False))
    n = sum(vals)
    fig.add_annotation(text=f"<b>{n}</b><br><span style='font-size:11px;color:{GREY}'>trades</span>", showarrow=False,
                       font=dict(size=20, color=INK))
    return style(fig, height, top=10)


def group_bars_figure(rows: List[dict], height=280, label=lambda k: str(k)):
    """Net P&L by a group (entry hour, exit reason, side, Claude verdict...), win rate in the hover."""
    go = _go()
    rows = [r for r in rows if r["trades"]]
    xs = [label(r["key"]) for r in rows]
    fig = go.Figure(go.Bar(x=xs, y=[r["net"] for r in rows], marker_color=[_pnl_col(r["net"]) for r in rows],
                           text=[f"{r['trades']}" for r in rows], textposition="outside",
                           textfont=dict(size=11, color=GREY),
                           hovertext=[f"<b>{label(r['key'])}</b><br>net <b>{rs(r['net'], True)}</b><br>{r['trades']} trades"
                                      f" · win {r['win_pct'] or 0:.0f}%<br>avg {rs(r['avg_net'], True)}"
                                      + (f" · {r['avg_r']:+.2f}R" if r.get("avg_r") is not None else "")
                                      for r in rows], hoverinfo="text"))
    fig.update_xaxes(type="category")
    fig.update_yaxes(tickprefix="₹", tickformat=",.0f")
    return style(fig, height)


def side_by_side_figure(rows: List[dict], height=280, label=lambda k: str(k)):
    """Two groups (CE vs PE, Claude vs rules-only) side by side: net P&L and win rate."""
    from plotly.subplots import make_subplots
    go = _go()
    fig = make_subplots(rows=1, cols=2, subplot_titles=("Net P&L", "Win rate"), horizontal_spacing=0.16)
    xs = [label(r["key"]) for r in rows]
    fig.add_trace(go.Bar(x=xs, y=[r["net"] for r in rows], marker_color=[_pnl_col(r["net"]) for r in rows],
                         hovertext=[f"<b>{x}</b><br>net {rs(r['net'], True)}<br>{r['trades']} trades" for x, r in zip(xs, rows)],
                         hoverinfo="text"), 1, 1)
    fig.add_trace(go.Bar(x=xs, y=[r["win_pct"] or 0 for r in rows], marker_color=ACCENT,
                         hovertext=[f"<b>{x}</b><br>win {r['win_pct'] or 0:.0f}% ({r['wins']}/{r['trades']})"
                                    for x, r in zip(xs, rows)], hoverinfo="text"), 1, 2)
    fig.update_yaxes(tickprefix="₹", tickformat=",.0f", row=1, col=1)
    fig.update_yaxes(ticksuffix="%", range=[0, 100], row=1, col=2)
    for a in fig.layout.annotations:
        a.font = dict(size=12, color=GREY)
    return style(fig, height, top=30)


def session_figure(candles: List[dict], trades: List[dict], tf=1, height=420, or_range=None, volume=False,
                   window=None):
    """A day's futures candles with VWAP, the opening range band and the trades (entry ▲/▼, exit ●).

    volume=True adds volume bars below the candles (a second row sharing the x-axis, green / red by candle direction).
    window=("HH:MM", "HH:MM") shows that part of the day (x and y ranges); all candles stay in the figure, so the
    chart can be panned back to the open. VWAP and the opening range always come from the whole day.
    Session replay calls it with neither (one row, the whole day)."""
    go = _go()
    cs = regroup(candles, max(1, int(tf)))
    if volume:
        from plotly.subplots import make_subplots
        fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.78, 0.22], vertical_spacing=0.03)
        top = dict(row=1, col=1)
    else:
        fig = go.Figure()
        top = {}
    if cs:
        x = [c["t"] for c in cs]
        fig.add_trace(go.Candlestick(x=x, open=[c["o"] for c in cs], high=[c["h"] for c in cs],
                                     low=[c["l"] for c in cs], close=[c["c"] for c in cs], name="futures",
                                     increasing=dict(line=dict(color=GREEN, width=1), fillcolor=GREEN),
                                     decreasing=dict(line=dict(color=RED, width=1), fillcolor=RED), showlegend=False),
                      **top)
        fig.add_trace(go.Scatter(x=x, y=[c.get("vwap") for c in cs], mode="lines", name="VWAP",
                                 line=dict(color=PURPLE, width=1.6), hovertemplate="VWAP %{y:,.1f}<extra></extra>",
                                 showlegend=True), **top)
        if volume:
            fig.add_trace(go.Bar(x=x, y=[c.get("v") or 0 for c in cs], name="volume", showlegend=False,
                                 marker=dict(color=[GREEN if c["c"] >= c["o"] else RED for c in cs], line=dict(width=0)),
                                 opacity=0.8, hovertemplate="%{x} volume %{y:,.0f}<extra></extra>"), row=2, col=1)
        if not or_range:
            first = [c for c in candles if OPEN_MIN <= _mins(c["t"]) < OPEN_MIN + 15]
            or_range = [min(c["l"] for c in first), max(c["h"] for c in first)] if first else None
        if or_range and None not in or_range:
            # shapes: named and kept out of the legend (an unnamed legend item shows as "undefined")
            fig.add_hrect(y0=or_range[0], y1=or_range[1], fillcolor="rgba(59,130,246,0.08)", line_width=0,
                          name="opening range", showlegend=False, **top)
            fig.add_hline(y=or_range[1], line=dict(color="rgba(147,197,253,0.5)", width=1, dash="dot"),
                          name="opening range high", showlegend=False, **top)
            fig.add_hline(y=or_range[0], line=dict(color="rgba(147,197,253,0.5)", width=1, dash="dot"),
                          name="opening range low", showlegend=False, **top)
    ent = [t for t in trades if t.get("fut_entry") is not None and t.get("opened")]
    ext_all = [t for t in trades if t.get("fut_exit") is not None and t.get("closed")]
    manual = [t for t in ext_all if str(t.get("exit_reason") or "").startswith("Manual exit")]
    ext = [t for t in ext_all if t not in manual]
    if ent:
        fig.add_trace(go.Scatter(
            x=[bucket(t["opened"], tf) for t in ent], y=[t["fut_entry"] for t in ent], mode="markers", name="entry",
            showlegend=True,
            marker=dict(symbol=["triangle-up" if t.get("side") == "CE" else "triangle-down" for t in ent], size=15,
                        color=[_pnl_col(t.get("net")) for t in ent], line=dict(width=1.5, color="#fff")),
            hovertext=[f"<b>{t.get('option')}</b> ENTRY {str(t['opened'])[:5]}<br>premium {t.get('entry')} · "
                       f"{int(t.get('lots') or 0)} lots · {rs(t.get('capital_used'))}" for t in ent], hoverinfo="text"),
            **top)
    if ext:
        fig.add_trace(go.Scatter(
            x=[bucket(t["closed"], tf) for t in ext], y=[t["fut_exit"] for t in ext], mode="markers", name="exit",
            showlegend=True,
            marker=dict(symbol="circle", size=12, color=[_pnl_col(t.get("net")) for t in ext],
                        line=dict(width=1.5, color="#fff")),
            hovertext=[f"<b>{t.get('option')}</b> EXIT {str(t['closed'])[:5]} ({t.get('exit_reason')})<br>"
                       f"net <b>{rs(t.get('net'), True)}</b>" for t in ext], hoverinfo="text"), **top)
    if manual:                                     # closed by hand ("Exit trade"): yellow ✕, its own legend entry
        fig.add_trace(go.Scatter(
            x=[bucket(t["closed"], tf) for t in manual], y=[t["fut_exit"] for t in manual], mode="markers",
            name="manual exit", showlegend=True,
            marker=dict(symbol="x", size=14, color="#facc15", line=dict(width=1.5, color="#000")),
            hovertext=[f"<b>{t.get('option')}</b> MANUAL EXIT {str(t['closed'])[:5]}"
                       + (f" @ {t['exit_price']:.2f}" if t.get("exit_price") is not None else "")
                       + f"<br>net <b>{rs(t.get('net'), True)}</b>" for t in manual], hoverinfo="text"), **top)
    ext = ext_all
    fig.update_xaxes(type="category", rangeslider_visible=False, nticks=12)
    fig.update_yaxes(tickformat=",.0f", side="right")
    if volume:
        fig.update_yaxes(tickformat=".2s", row=2, col=1)
    if window and cs:
        _apply_window(fig, cs, ent + ext, window, tf, volume)
    return style(fig, height, legend=True)


def _apply_window(fig, cs, marks, window, tf, volume):
    """x range = the candles inside window (category axis: positions), y ranges fitted to what is visible."""
    lo_t, hi_t = str(window[0])[:5], str(window[1])[:5]
    idx = [i for i, c in enumerate(cs) if lo_t <= c["t"] <= hi_t] or [len(cs) - 1]
    i0, i1 = idx[0], idx[-1]
    vis = cs[i0:i1 + 1]
    ys = [c["l"] for c in vis] + [c["h"] for c in vis] + [c["vwap"] for c in vis if c.get("vwap")]
    ys += [m.get("fut_entry") if lo_t <= bucket(m.get("opened") or "", tf) <= hi_t else None for m in marks]
    ys = [y for y in ys if y is not None]
    lo, hi = min(ys), max(ys)
    pad = max(5.0, (hi - lo) * 0.06)
    fig.update_xaxes(range=[i0 - 0.5, i1 + 0.5])
    if volume:
        fig.update_yaxes(range=[lo - pad, hi + pad], row=1, col=1)
        fig.update_yaxes(range=[0, max((c.get("v") or 0) for c in vis) * 1.12 or 1], row=2, col=1)
    else:
        fig.update_yaxes(range=[lo - pad, hi + pad])


def premium_figure(trade: dict, height=220):
    """Mini premium chart of one trade (a journal record): premium per minute, entry, target, the stop's steps."""
    go = _go()
    path = trade.get("premium_path") or []
    fig = go.Figure()
    if path:
        fig.add_trace(go.Scatter(x=[p[0] for p in path], y=[p[1] for p in path], mode="lines", name="premium",
                                 line=dict(color=INK, width=2), hovertemplate="%{x} premium %{y:.2f}<extra></extra>"))
        sl_x, sl_y = [path[0][0]], [trade.get("initial_sl")]
        moves = trade.get("sl_moves")
        for m in (moves if isinstance(moves, list) else []):
            sl_x.append(str(m.get("time"))[:5])
            sl_y.append(m.get("to"))
        sl_x.append(path[-1][0])
        sl_y.append(sl_y[-1])
        fig.add_trace(go.Scatter(x=sl_x, y=sl_y, mode="lines", line=dict(color=RED, width=1.5, shape="hv"),
                                 name="stop", hovertemplate="stop %{y:.2f}<extra></extra>"))
        for y, c, n in ((trade.get("entry"), GREY, "entry"), (trade.get("target"), GREEN, "target")):
            if y is not None:
                fig.add_hline(y=y, line=dict(color=c, width=1, dash="dot"), annotation_text=n,
                              annotation_font=dict(size=10, color=c))
    fig.update_xaxes(type="category", nticks=6)
    return style(fig, height, legend=False, top=10)
