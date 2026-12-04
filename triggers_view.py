"""The "Trade Triggers" tab: an AUTOMATIC PAPER-TRADING TEST.

Every signal is taken at the breakout (fill at the option's ask when the signal candle closes), up to the daily limits
(trades and capital), sized to about Rs 50,000, and exits only at the stop loss, the 1:2 target or the 15:20
square-off. The tab shows the basis strip (with the futures contract), today's results in rupees, open paper trades,
every trigger, shadow trades (skipped by a daily limit, still followed), the since-start statistics from the journal,
key levels and the chart.

TODAY ONLY (India date): past days and the since-start statistics are in the Trade Triggers History tab
(history_view.py). Reads only the published state (s["triggers"], built by trigger_bridge.py in the collector). Taken / Skipped are paper notes in the journal. No orders are ever placed.
"""
import paths as P
import json
import os
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import charts
import collapse as CL
import paper_results as PR
import trigger_bridge as TB
import triggers as T

GREEN, RED, AMBER, GREY, BLUE = "#22c55e", "#ef4444", "#f59e0b", "#9ca3af", "#3b82f6"
inr = T.inr


def _sec(title, note=""):
    """Section heading (style .hx-sec from history_view.CSS, shared by both trigger tabs)."""
    st.markdown(f"<div class='hx-sec'>{title}</div>" + (f"<div class='hx-note'>{note}</div>" if note else ""),
                unsafe_allow_html=True)


def _kpi(label, value, sub=None, colour=None):
    style = f" style='color:{colour}'" if colour else ""
    return (f"<div class='kpi'><div class='lbl'>{label}</div><div class='val'{style}>{value}</div>"
            f"<div class='sub'>{sub if sub else '&nbsp;'}</div></div>")


def _kpis(items, n=None):
    st.markdown(f"<div class='kpis' style='--n:{n or len(items)}'>" + "".join(items) + "</div>",
                unsafe_allow_html=True)


def _rs(x, sign=False):
    return "-" if x is None else "₹" + inr(x, sign=sign)


def _pnl_colour(x):
    return GREEN if (x or 0) > 0 else RED if (x or 0) < 0 else None


def _decisions(path):
    """id -> 'TAKEN' / 'SKIPPED' from the journal (the latest note wins)."""
    out = {}
    if not path or not os.path.exists(path):
        return out
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if '"USER_' not in line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                out[r.get("id")] = r["event"].replace("USER_", "")
    except OSError:
        pass
    return out


def _record(path, sig, decision):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"event": f"USER_{decision}", "id": sig["id"], "strategy": sig["strategy"],
                            "option": sig.get("option"), "opt_entry": sig.get("opt_entry"),
                            "noted_at": datetime.now().isoformat(timespec="seconds"), "paper": True}) + "\n")


def toasts(s):
    """One toast per new signal; several signals on the same candle are listed in one toast."""
    tr = today_only((s or {}).get("triggers")) or {}
    ids = [g["id"] for g in tr.get("signals", [])]
    seen = st.session_state.get("_seen_triggers")
    if seen is None:                                  # first look: don't replay the whole day
        st.session_state["_seen_triggers"] = set(ids)
        return
    # signals found on catch-up (origin REPLAY) and old restored ones never toast
    by_candle = TB.toast_groups(tr.get("signals", []), seen, (s.get("time_ist") or "")[11:16] or None)

    def line(g):
        side = "CE" if g["direction"] == "LONG" else "PE"
        m = f"{g['strategy']}: BUY {g.get('option') or side}"
        if g.get("opt_entry"):
            m += f" @ ₹{g['opt_entry']:,.2f} · SL ₹{g['opt_sl']:,.2f} · Target ₹{g['opt_t1']:,.2f}"
        if g.get("lots"):
            m += f" · {g['lots']} lots ₹{inr(g.get('capital_used'))}"
        if g["status"] == "SKIPPED":
            m += f" (skipped: {g.get('skip_reason') or g.get('exit_reason')}{', shadow' if g.get('shadow') else ''})"
        return m

    for hhmm, gs in by_candle.items():
        if len(gs) == 1:
            g = gs[0]
            icon = "⏭️" if g["status"] == "SKIPPED" else ("🟢" if g["direction"] == "LONG" else "🔴")
            st.toast(line(g), icon=icon)
        else:
            st.toast(f"{hhmm}: {len(gs)} signals\n\n" + "\n\n".join("• " + line(g) for g in gs), icon="🔔")


def _money(x, prefix="₹"):
    return f"{prefix}{x:,.2f}" if x is not None else "-"


# ------------------------------------------------------------------------------------------------ tables
RS_COLS = ("Capital", "Gross P&L", "Charges", "Net P&L", "Net P&L Rs", "Expectancy Rs")


def _fmt_table(df):
    fmt = {}
    for c in df.columns:
        if c in ("Gross P&L", "Net P&L", "Net P&L Rs", "Expectancy Rs"):
            fmt[c] = lambda x: "-" if x is None or pd.isna(x) else "₹" + inr(x, sign=True)
        elif c in ("Capital", "Charges"):
            fmt[c] = lambda x: "-" if x is None or pd.isna(x) else "₹" + inr(x)
        elif c in ("Entry", "Stop", "Target", "Exit price"):
            fmt[c] = "{:,.2f}"
        elif c in ("R", "Avg R"):
            fmt[c] = "{:+.2f}"
        elif c == "Win rate %":
            fmt[c] = "{:.0f}"
        elif c in ("Lots", "Qty"):
            fmt[c] = "{:.0f}"

    def colour(row):
        out = []
        for k in row.index:
            v = row[k]
            if k in ("Net P&L", "Gross P&L", "Net P&L Rs", "R", "Avg R", "Expectancy Rs") and v is not None \
                    and not pd.isna(v):
                out.append(f"color:{GREEN if v > 0 else RED if v < 0 else GREY}")
            elif k == "Side":
                out.append(f"color:{GREEN if v == 'CE' else RED}")
            elif k == "Flag" and v:
                out.append(f"color:{AMBER}")
            else:
                out.append("")
        return out
    return df.style.format(fmt, na_rep="-").apply(colour, axis=1)


def _line(xs, ys, name, height=260, colour=BLUE, ytitle="Net P&L (₹)", bars=False):
    fig = go.Figure()
    if bars:
        fig.add_trace(go.Bar(x=xs, y=ys, name=name, marker_color=[GREEN if (y or 0) >= 0 else RED for y in ys],
                             marker_line_width=0,
                             customdata=[("+" if (y or 0) > 0 else "") + inr(y) for y in ys],
                             hovertemplate="%{x}: ₹%{customdata}<extra></extra>"))
    else:
        fig.add_trace(go.Scatter(x=xs, y=ys, name=name, mode="lines+markers", line=dict(width=2, color=colour),
                                 marker=dict(size=8, color=colour), line_shape="hv" if len(xs) > 1 else "linear",
                                 customdata=[("+" if (y or 0) > 0 else "") + inr(y) for y in ys],
                                 hovertemplate="%{x}: ₹%{customdata}<extra></extra>"))
    fig.add_hline(y=0, line_color=GREY, line_width=1)
    charts.tidy(fig, height, legend=False, top=10)
    fig.update_layout(hovermode="closest")
    fig.update_xaxes(type="category")
    fig.update_yaxes(title_text=ytitle, title_font=dict(size=11, color=GREY))
    return fig


def _chart(fig, key):
    fig.update_layout(uirevision=key)
    try:
        st.plotly_chart(fig, width="stretch", key=key, config={"displaylogo": False})
    except TypeError:
        st.plotly_chart(fig, use_container_width=True, key=key, config={"displaylogo": False})


# ------------------------------------------------------------------------------------------------ today only
NO_TRADES_MSG = "No trades yet today. See Trade Triggers History for past days."
SIM_NOTE = "Simulator running: these tabs show live data only."


def is_simulator(s) -> bool:
    """True when the desk is running the Simulator (the published trigger state belongs to a SIM session)."""
    tr = (s or {}).get("triggers") or {}
    return str(tr.get("session") or "").startswith("SIM") or str((s or {}).get("source") or "").startswith("SIM")


def live_today_from_journal(journal: str, today=None, cfg=None):
    """Today's LIVE paper trades read from the live journal (used while the Simulator feeds the desk). Same shape
    as the published state, without market data (no basis, levels or chart)."""
    import history_store as HS
    import paper_results as PR
    if today is None:
        import feeds
        today = feeds.today_ist()
    today = str(today)
    cfg = cfg or T.TriggerConfig()
    recs = HS.final_states(HS.read_events(journal).get(today, []))
    eng = T.TriggerEngine(cfg, journal_path=None)
    sigs = []
    for r in reversed(recs):                          # newest first, like the published state
        d = dict(r)
        try:
            d["card"] = eng.trade_card(T.Signal.from_json(r))
        except Exception:
            d["card"] = "(trade card unavailable)"
        sigs.append(d)
    opens = [g for g in sigs if g.get("status") in ("ACTIVE", "T1_HIT") and not g.get("shadow")]
    return {"day": today, "signals": sigs, "open_trades": opens, "active": opens[0] if opens else None,
            "journal": journal, "config": TB.config_dict(cfg),
            "report_today": PR.day_report(recs, cfg),
            "summary_today": T.strategy_summary(recs, cfg.disabled_strategies), "from_journal": True}


def today_only(tr, today=None):
    """The published trigger state restricted to the current trading day (India date). None if the state belongs to
    another day (e.g. the desk ran overnight, or it shows the last closed session): yesterday lives in History."""
    if not tr:
        return None
    if today is None:
        import feeds
        today = feeds.today_ist()
    today = str(today)
    if tr.get("day") != today:
        return None
    out = dict(tr)
    same = lambda g: str(g.get("created", ""))[:10] == today
    out["signals"] = [g for g in tr.get("signals") or [] if same(g)]
    out["open_trades"] = [g for g in tr.get("open_trades") or [] if same(g)]
    if out.get("active") and not same(out["active"]):
        out["active"] = None
    return out


# ------------------------------------------------------------------------------------------------ sections
def _results_today(tr, table, cfg):
    rep = tr.get("report_today")
    if not rep:
        return
    if not CL.header("trig_open_results", "Today's results (paper, signals taken automatically)",
                     f"{rep['trades']} trades · {rep['open']} open · net {_rs(rep['net'], True)}"):
        return
    CL.note(f"fill at the ask when the signal candle closes · exit at stop loss, target 1:{cfg.get('rr_t1', 2):g} or "
            f"square-off {cfg.get('square_off', '15:20')} · ≈ = option prices from 1-min candles · charges estimated")
    max_t, max_c = rep.get("max_trades"), rep.get("max_capital")
    wr = rep.get("win_rate")
    _kpis([
        _kpi("Trades taken", f"{rep['trades']} / {max_t if max_t is not None else '∞'}",
             f"{rep['open']} open · {rep['closed']} closed"),
        _kpi("Capital used", _rs(rep["capital_used"]), f"of ₹{inr(max_c)}" if max_c else "no capital limit"),
        _kpi("Wins (target)", rep["wins"], f"losses (stop) {rep['losses']}"),
        _kpi("Squared-off", rep["squared_off"], f"other exits {rep['other_exits']}" if rep["other_exits"] else None),
        _kpi("Win rate", f"{wr:.0f}%" if wr is not None else "-", "wins / closed trades"),
        _kpi("Gross P&L", _rs(rep["gross"], True), None, _pnl_colour(rep["gross"])),
        _kpi("Charges", _rs(rep["charges"]), "estimated"),
        _kpi("NET P&L", _rs(rep["net"], True),
             f"{rep['net_return']:+.2%} on capital deployed" if rep.get("net_return") is not None else None,
             _pnl_colour(rep["net"])),
    ])
    other = rep.get("other_skip_reasons") or {}
    other_txt = " · ".join(f"{k} ×{v}" for k, v in sorted(other.items(), key=lambda kv: -kv[1])[:3])
    _kpis([
        _kpi("Peak capital in use", _rs(rep["peak_capital"]), "at one moment"),
        _kpi("Open capital now", _rs(rep["open_capital"]), f"{rep['open']} open trades"),
        _kpi("Above ₹" + inr(cfg.get("capital_buffer_max") or 60000) + " buffer", rep["flagged"],
             "1-lot trades flagged", AMBER if rep["flagged"] else None),
        _kpi("Skipped by daily limits", rep["skipped_by_limit"],
             f"shadow net {_rs(rep['shadow_net'], True)} ({rep['shadow_closed']} closed)"),
        _kpi("Other skips", rep["other_skips"], other_txt or "e.g. no strike, after 15:00"),
    ], n=5)
    if tr.get("day_summary"):
        with st.expander("End-of-day summary", expanded=False):
            st.code(tr["day_summary"], language=None)

    st.markdown("**Cumulative net P&L today** (by exit time)")
    cv = rep.get("curve") or []
    if cv:
        _chart(_line([c["time"] for c in cv], [c["net"] for c in cv], "Net P&L"), "trig_curve_today")
    else:
        st.caption("The line starts with the first exit.")

    st.markdown("**Trades**")
    rows = rep.get("trades_table") or []
    if rows:
        df = pd.DataFrame(rows).drop(columns=["Date", "Skip reason"], errors="ignore")
        table(_fmt_table(df))
        st.download_button("⬇ Download today's trades (CSV)", PR.to_csv(rows),
                           file_name=f"paper_trades_{tr.get('day') or 'today'}.csv", mime="text/csv",
                           key="dl_today")
    else:
        st.caption("No trades yet today. Every signal from 09:20 to 15:00 is taken automatically, up to the daily "
                   "limits.")
    sh = rep.get("shadow_table") or []
    st.markdown(f"**Skipped by limits (shadow)**: {len(sh)} · net {_rs(rep['shadow_net'], True)} "
                "(what they would have made; NOT in the day's P&L)")
    if sh:
        table(_fmt_table(pd.DataFrame(sh).drop(columns=["Date"], errors="ignore")))


def _open_trades(tr, cfg):
    opens = tr.get("open_trades")
    if opens is None:                                 # state from an older bridge
        opens = [tr["active"]] if tr.get("active") else []
    if not CL.header("trig_open_open", f"Open paper trades ({len(opens)})",
                     f"capital {_rs(sum(a.get('capital_used') or 0 for a in opens))}" if opens else "none open"):
        return
    CL.note("newest first · premium = live bid of the strike (≈ estimated)")
    if not opens:
        st.caption("No open paper trades.")
        return
    ncol = 3
    for i in range(0, len(opens), ncol):
        cols = st.columns(ncol)
        for c, a in zip(cols, opens[i:i + ncol]):
            up = a["direction"] == "LONG"
            colr = GREEN if up else RED
            prem, entry = a.get("premium_now"), a.get("fill_entry") or a.get("opt_entry")
            pnl = a.get("pnl_now")
            pcol = GREEN if (pnl or 0) >= 0 else RED
            approx = "≈" if a.get("premium_est") else ""
            badge = (f" <span class='chip' style='color:{AMBER};border-color:{AMBER}'>found on catch-up</span>"
                     if a.get("origin") == "REPLAY" else "")
            flag = (f"<br><span style='color:{AMBER}'>⚠ {a['size_flag']}</span>" if a.get("size_flag") else "")
            t2 = (f" · T2 <b style='color:{GREEN}'>{_money(a.get('opt_t2'))}</b>" if cfg.get("use_t2") else "")
            c.markdown(
                f"<div class='card' style='border-color:{colr};padding:10px 12px'>"
                f"<div style='font-weight:800;color:{colr};font-size:16px'>{'CE' if up else 'PE'} · "
                f"{a.get('option') or '-'}</div>"
                f"<div class='muted' style='font-size:12.5px'>{a['strategy']} · {a['created'][11:16]} · "
                f"score {a['score']} · <b>{a['status']}</b>{badge}</div>"
                f"<div style='display:flex;gap:14px;margin-top:6px'>"
                f"<div><div class='muted' style='font-size:11px'>ENTRY</div><div style='font-size:20px;font-weight:700'>"
                f"{_money(entry)}</div></div>"
                f"<div><div class='muted' style='font-size:11px'>STOP LOSS</div><div style='font-size:20px;"
                f"font-weight:700;color:{RED}'>{_money(a.get('opt_sl_now') or a.get('opt_sl'))}</div></div>"
                f"<div><div class='muted' style='font-size:11px'>TARGET 1:{cfg.get('rr_t1', 2):g}</div>"
                f"<div style='font-size:20px;font-weight:700;color:{GREEN}'>{_money(a.get('opt_t1'))}</div></div></div>"
                f"<div style='font-size:13.5px;margin-top:6px;line-height:1.55'>"
                f"Now <b style='color:{BLUE}'>{approx}{_money(prem)}</b>"
                + (f" <span style='color:{pcol}'>(₹{inr(pnl, sign=True)})</span>" if pnl is not None else "")
                + t2
                + f"<br>{a.get('lots') or '-'} lots × {a.get('lot_size') or cfg.get('lot_size')} = qty "
                  f"{a.get('qty') or '-'} · capital <b>{_rs(a.get('capital_used'))}</b>{flag}"
                f"<br><span class='muted'>fut {a.get('fut_entry', 0):,.0f} | spot {a.get('spot_entry', 0):,.0f} · "
                f"stop {a.get('fut_stop', 0):,.0f} | {a.get('spot_stop', 0):,.0f} · target "
                f"{a.get('fut_t1', 0):,.0f} | {a.get('spot_t1', 0):,.0f} · live {a.get('live_pts', 0):+.0f} pts"
                f"</span></div></div>", unsafe_allow_html=True)


def _triggers_table(tr, table, cfg, min_score):
    sigs = [g for g in tr.get("signals", []) if (g.get("score") or 0) >= min_score]
    n_taken = sum(1 for g in sigs if g.get("status") != "SKIPPED")
    if not CL.header("trig_open_table", f"Today's triggers ({len(sigs)})",
                     f"{n_taken} taken · {len(sigs) - n_taken} skipped"):
        return
    origin_pick = st.radio("Origin", ["All", "LIVE", "REPLAY"], horizontal=True, key="trig_origin",
                           help="LIVE = found while the desk was running; REPLAY = found on catch-up after a "
                                "(re)start, for minutes the desk did not see live")
    if origin_pick != "All":
        sigs = [g for g in sigs if g.get("origin", "LIVE") == origin_pick]
    dec = _decisions(tr.get("journal"))
    CL.note("newest first · green = CE · red = PE · grey = skipped (shadow = skipped by a daily limit, still "
            "followed) · ≈ = option prices from 1-min candles")
    if not sigs:
        st.caption("No triggers yet today. Strategies are checked on every closed 5-minute futures candle "
                   "(first entries from 09:20).")
        return
    use_t2 = cfg.get("use_t2")
    df = pd.DataFrame([{
        "Time": g["created"][11:16], "Origin": g.get("origin", "LIVE") + (" ≈" if g.get("est_prices") else ""),
        "Strategy": g["strategy"], "Side": "CE" if g["direction"] == "LONG" else "PE",
        "Option": g.get("option") or "-", "Entry": g.get("opt_entry"), "Stop": g.get("opt_sl"),
        "Target": g.get("opt_t1"), **({"T2": g.get("opt_t2")} if use_t2 else {}),
        "Lots": g.get("lots"), "Qty": g.get("qty"), "Capital": g.get("capital_used"),
        "Score": g["score"], "Status": g["status"] + (" (shadow)" if g.get("shadow") else ""),
        "Skip reason": g.get("skip_reason") or "",
        "Exit": g.get("exit_reason") if g.get("exit_time") else "",
        "Net P&L": g.get("net_pnl"), "R": g.get("r_multiple"),
        "Flag": g.get("size_flag") or "",
        "Confluence": ", ".join(x.split()[0] for x in g.get("confluence") or []),
        "Your note": dec.get(g["id"], "")} for g in sigs])

    def colour(row):
        st_ = str(row["Status"])
        c = GREY if st_.startswith("SKIPPED") else (GREEN if row["Side"] == "CE" else RED)
        out = []
        for k in row.index:
            if k in ("Side", "Option", "Status"):
                out.append(f"color:{c}")
            elif k == "Origin" and str(row[k]).startswith("REPLAY"):
                out.append(f"color:{AMBER}")
            elif k == "Flag" and row[k]:
                out.append(f"color:{AMBER}")
            elif k in ("Net P&L", "R") and row[k] is not None and not pd.isna(row[k]):
                out.append(f"color:{GREEN if row[k] > 0 else RED if row[k] < 0 else GREY}")
            else:
                out.append("")
        return out
    fmt = {"Entry": "{:.2f}", "Stop": "{:.2f}", "Target": "{:.2f}", "T2": "{:.2f}", "Lots": "{:.0f}",
           "Qty": "{:.0f}", "R": "{:+.2f}",
           "Capital": lambda x: "-" if x is None or pd.isna(x) else "₹" + inr(x),
           "Net P&L": lambda x: "-" if x is None or pd.isna(x) else "₹" + inr(x, sign=True)}
    table(df.style.apply(colour, axis=1).format({k: v for k, v in fmt.items() if k in df.columns}, na_rep="-"))

    labels = {f"{g['created'][11:16]} · {g['strategy']} · {g.get('option') or ''} · {g['status']}"
              + (" (shadow)" if g.get("shadow") else ""): g for g in sigs}
    c1, c2, c3, c4 = st.columns([5, 1, 1, 1])
    with c1:
        pick = st.selectbox("Trade card for", list(labels), key="trig_pick")
    g = labels[pick]
    with c2:
        st.write("")
        if st.button("✅ Taken", key="trig_taken", help="Paper-trade note in the journal. No order is placed."):
            _record(tr["journal"], g, "TAKEN")
            st.rerun()
    with c3:
        st.write("")
        if st.button("⏭️ Skipped", key="trig_skipped", help="Paper-trade note in the journal."):
            _record(tr["journal"], g, "SKIPPED")
            st.rerun()
    with c4:
        st.write("")
        show = st.toggle("Show card", value=True, key="trig_show_card")
    if show:
        st.code(g["card"], language=None)


def _scoreboard_today(tr, table):
    rep = tr.get("report_today") or {}
    per = rep.get("per_strategy") or []
    rows_t = tr.get("summary_today") or []
    if not CL.header("trig_open_strategy", "Per strategy today",
                     f"{len(per)} strategies with closed trades · net {_rs(rep.get('net'), True)}" if per
                     else "no closed trades yet"):
        return
    st.markdown("**Closed trades by strategy**")
    if per:
        table(_fmt_table(pd.DataFrame(per)))
    else:
        st.caption("No closed trades yet today.")
    st.markdown("**Strategy scoreboard** (every signal today · disabled strategies are listed · past days: "
                "Trade Triggers History)")
    if rows_t:
        table(_fmt_table(pd.DataFrame(rows_t)))


def _shadow_today(tr, table):
    """Signals skipped only by a daily limit, still followed to their exit (kept out of the P&L)."""
    sh = [g for g in tr.get("signals") or [] if g.get("shadow")]
    net = sum(g.get("net_pnl") or 0 for g in sh if g.get("net_pnl") is not None)
    if not CL.header("trig_open_shadow", f"Skipped by limits (shadow) ({len(sh)})",
                     f"shadow net {_rs(net, True)}" if sh else "none"):
        return
    if not sh:
        st.caption("No signal was skipped by the daily limits today.")
        return
    df = pd.DataFrame([{"Time": g["created"][11:16], "Strategy": g["strategy"],
                        "Side": "CE" if g["direction"] == "LONG" else "PE", "Option": g.get("option") or "-",
                        "Skip reason": g.get("skip_reason") or "", "Lots": g.get("lots"),
                        "Capital": g.get("capital_used"), "Exit": g.get("exit_reason") or "open",
                        "Net P&L (shadow)": g.get("net_pnl")} for g in sh])
    table(df.style.format({"Lots": "{:.0f}",
                           "Capital": lambda x: "-" if x is None or pd.isna(x) else "₹" + inr(x),
                           "Net P&L (shadow)": lambda x: "-" if x is None or pd.isna(x) else "₹" + inr(x, sign=True)},
                          na_rep="-"))


TRIG_BLOCKS = ["trig_open_results", "trig_open_open", "trig_open_table", "trig_open_strategy", "trig_open_levels",
               "trig_open_chart", "trig_open_shadow"]


def _tab_controls():
    _, ctl = st.columns([7.4, 2.4])
    with ctl:
        CL.controls(TRIG_BLOCKS, "trig_all", whole_tab=True)


def render(s, table, live_chart, min_score=0, trigger_cfg=None, data_dir=P.DATA_DIR):
    if is_simulator(s):                               # LIVE only: today's live trades from the live journal
        st.markdown(f"<div class='hx-simnote'>🧪 {SIM_NOTE}</div>", unsafe_allow_html=True)
        tr = live_today_from_journal(os.path.join(data_dir, "trade_triggers.jsonl"), cfg=trigger_cfg)
        if not tr["signals"]:
            st.info(NO_TRADES_MSG)
            return
        cfg = tr["config"]
        _tab_controls()
        _results_today(tr, table, cfg)
        _open_trades(tr, cfg)
        _triggers_table(tr, table, cfg, min_score)
        _scoreboard_today(tr, table)
        _shadow_today(tr, table)
        st.caption("Live market data (basis, key levels, chart) appears when the desk runs on Upstox.")
        return
    raw = s.get("triggers")
    if not raw:
        st.info("The trade-trigger engine starts with the collector. Press ▶ Start (or ⟳ Restart) in the sidebar.")
        return
    tr = today_only(raw)
    if tr is None:                                    # another day's data (overnight / closed session / holiday)
        st.info(NO_TRADES_MSG)
        return
    cfg = tr.get("config") or {}

    # 1. basis strip with the futures contract
    b = tr.get("basis")
    strip = (f"Futures <b>{tr['fut']:,.1f}</b> &nbsp;|&nbsp; Spot <b>{tr['spot']:,.1f}</b> &nbsp;|&nbsp; "
             f"Basis <b>{b:+.0f}</b> (smoothed; now {tr.get('basis_raw') or 0:+.0f})" if b is not None else "Basis: waiting")
    k = tr.get("contract") or {}
    if k.get("name"):
        strip += f" &nbsp;|&nbsp; Contract <b>{k['name']}</b>" + (f", expiry {k['expiry']}" if k.get("expiry") else "")
    extra = f" &nbsp;·&nbsp; {tr['bars_5m']} closed 5-min candles"
    if tr.get("backfilled"):
        extra += f" (incl. {tr['backfilled']} backfilled 1-min)"
    if not tr.get("prev_day"):
        extra += " &nbsp;·&nbsp; no previous-day levels (S6 off)"
    st.markdown(f"<div class='banner'>{strip}<span class='muted'>{extra}</span></div>", unsafe_allow_html=True)
    if tr.get("basis_warning") and not st.session_state.get("ignore_basis_warning"):
        w1, w2 = st.columns([8, 1])
        with w1:
            st.markdown(f"<div class='banner' style='border-color:{AMBER};color:{AMBER}'>⚠ {tr['basis_warning']}"
                        + (f" (feeding: {k.get('name')}, expiry {k.get('expiry')})" if k.get("name") else "")
                        + "</div>", unsafe_allow_html=True)
        with w2:
            if st.button("Ignore", key="ignore_basis_btn", help="Hide this basis warning for this browser session"):
                st.session_state["ignore_basis_warning"] = True
                st.rerun()

    dis = ", ".join(cfg.get("disabled") or []) or "none"
    st.markdown(
        f"<div class='banner' style='border-color:{BLUE};color:{BLUE}'>🧪 <b>AUTOMATIC PAPER-TRADING TEST</b>: every "
        f"signal is taken at the breakout, ~₹{inr(cfg.get('capital_target') or 50000)} a trade (up to "
        f"₹{inr(cfg.get('capital_buffer_max') or 60000)}, min 1 lot of {cfg.get('lot_size', 65)}), max "
        f"{cfg.get('max_trades') if cfg.get('max_trades') is not None else '∞'} trades and "
        f"₹{inr(cfg.get('max_capital')) if cfg.get('max_capital') else '∞'} a day · exits: stop loss or target "
        f"1:{cfg.get('rr_t1', 2):g}, square-off {cfg.get('square_off', '15:20')} · entries "
        f"{'09:20'}-{cfg.get('last_entry', '15:00')} · disabled: {dis}"
        + (f" · slippage {cfg['slippage_points']:g} pts" if cfg.get("slippage_points") else "")
        + "</div>", unsafe_allow_html=True)

    _tab_controls()
    if not tr.get("signals"):
        st.info(NO_TRADES_MSG)
    else:
        _results_today(tr, table, cfg)
        _open_trades(tr, cfg)
        _triggers_table(tr, table, cfg, min_score)
        _scoreboard_today(tr, table)
        _shadow_today(tr, table)

    # key levels and chart
    left, right = st.columns([2, 5])
    with left:
        lv = tr.get("levels") or []
        if not CL.header("trig_open_levels", f"Key levels ({len(lv)})", "futures and spot · nearest first"):
            lv = None
        if lv is None:
            pass
        elif lv:
            ldf = pd.DataFrame(lv)[["level", "futures", "spot", "distance_pts", "kind"]]
            ldf.columns = ["Level", "Futures", "Spot", "Distance (pts)", "Kind"]
            sty = ldf.style.format({"Futures": "{:,.1f}", "Spot": "{:,.1f}", "Distance (pts)": "{:+.1f}"}).apply(
                lambda r: [f"color:{GREEN if r['Distance (pts)'] < 0 else RED}" if k == "Distance (pts)" else ""
                           for k in r.index], axis=1)
            table(sty, height=min(35 * len(ldf) + 38, 640))
        else:
            st.caption("Levels appear once futures and spot prices are in.")
    with right:
        if CL.header("trig_open_chart", "Chart: 5-min futures with triggers", "▲ CE · ▼ PE · ○ skipped"):
            CL.note("OI walls and max pain converted to futures")
            live_chart()
    st.caption("Automatic paper trades from triggers.py (see STRATEGIES.md). No orders are placed. Charges are "
               "estimates: verify current rates on your broker's charges page. Not financial advice.")
