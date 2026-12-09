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
def _results_today(tr, table, cfg, compact=False):
    """compact (the live tab with the Today dashboard on top): no KPI rows / cumulative line here (the dashboard has
    them), only the limits row, the trades table and the shadow table."""
    rep = tr.get("report_today")
    if not rep:
        return
    if not CL.header("trig_open_results", "Today's trades (paper, signals taken automatically)" if compact
                     else "Today's results (paper, signals taken automatically)",
                     f"{rep['trades']} trades · {rep['open']} open · net {_rs(rep['net'], True)}"):
        return
    if compact:
        _results_compact(tr, table, cfg, rep)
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

    _trades_and_shadow(tr, table, rep)


def _results_compact(tr, table, cfg, rep):
    """The limits / charges numbers the Today dashboard does not show, then the unchanged trades and shadow tables."""
    max_t, max_c = rep.get("max_trades"), rep.get("max_capital")
    other = rep.get("other_skip_reasons") or {}
    other_txt = " · ".join(f"{k} ×{v}" for k, v in sorted(other.items(), key=lambda kv: -kv[1])[:3])
    _kpis([
        _kpi("Trades taken", f"{rep['trades']} / {max_t if max_t is not None else '∞'}", "daily limit"),
        _kpi("Capital used", _rs(rep["capital_used"]), f"of ₹{inr(max_c)}" if max_c else "no capital limit"),
        _kpi("Gross P&L", _rs(rep["gross"], True), None, _pnl_colour(rep["gross"])),
        _kpi("Charges", _rs(rep["charges"]), "estimated"),
        _kpi("Squared-off", rep["squared_off"], f"other exits {rep['other_exits']}" if rep["other_exits"] else None),
        _kpi("Above ₹" + inr(cfg.get("capital_buffer_max") or 60000) + " buffer", rep["flagged"],
             "1-lot trades flagged", AMBER if rep["flagged"] else None),
        _kpi("Skipped by daily limits", rep["skipped_by_limit"],
             f"shadow net {_rs(rep['shadow_net'], True)} ({rep['shadow_closed']} closed)"),
        _kpi("Other skips", rep["other_skips"], other_txt or "e.g. no strike, after 15:00"),
    ])
    if tr.get("day_summary"):
        with st.expander("End-of-day summary", expanded=False):
            st.code(tr["day_summary"], language=None)
    _trades_and_shadow(tr, table, rep)


def _trades_and_shadow(tr, table, rep):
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


def _today_dashboard(s, tr, note=None, data_dir=None):
    """Sections 1-4: the Trade Triggers History dashboard for today (history_dashboard.render_today_dashboard),
    keys tt_live_*. Real-market trades only (the caller passes the live journal's trades when the Simulator runs)."""
    import history_dashboard as HD
    import strategy_view as SV
    import trigger_trades as TT
    st.markdown(SV.CSS, unsafe_allow_html=True)
    tr = tr or {}
    day = tr.get("day") or (s or {}).get("session_date") or str((s or {}).get("time_ist", ""))[:10] or None
    df = TT.live_frame(tr.get("signals") or [], tr.get("open_trades") or [])
    now = str((s or {}).get("time_ist", ""))[11:19] or None
    blocked = block_note(day, data_dir)
    note = " · ".join(x for x in (note, blocked) if x) or None
    HD.render_today_dashboard(df, day, key_prefix="tt_live", now=now, note=note)


def block_note(day, data_dir=None):
    """"🚫 new trades blocked since 13:42" / "new trades were blocked 13:42–14:10" for the Today panel."""
    import trade_block as TBK
    if not day:
        return None
    b = TBK.status(day, data_dir)
    if not b["intervals"]:
        return None
    if b["blocked"]:
        return f"🚫 new trades blocked since {b['since'][:5]}"
    return "new trades were blocked " + ", ".join(f"{x[:5]}–{y[:5]}" for x, y in b["intervals"])


EXIT_CSS = """<style>
div[class*="st-key-trig_card_"] {position:relative; gap:0.35rem;}
div[class*="st-key-trig_card_"] div[class*="st-key-exit_"] {position:absolute; top:8px; right:10px; z-index:3;
  width:auto !important;}
div[class*="st-key-trig_card_"] div[class*="st-key-exit_"] button {padding:2px 10px; min-height:0; font-size:12.5px;
  font-weight:700; border-color:#ef4444; color:#fca5a5; background:#1a0b0b;}
div[class*="st-key-trig_card_"] div[class*="st-key-exit_"] button:hover {background:#3a1111; color:#fff;}
</style>"""


def _safe(i):
    return "".join(ch if ch.isalnum() else "_" for ch in str(i))


# ------------------------------------------------------------------------------------------ desk link (exits, block)
WAIT_S = 8.0          # how long a click waits for the desk's answer before reporting "pending"


def _age(sec):
    return f"{sec:.0f}s" if sec < 90 else f"{sec / 60:.0f} min"


def desk_link(data_dir):
    """How the page reaches the engine now: {"mode": "desk" | "old_desk" | "stopped", "desk": heartbeat or None,
    "line": "Desk: connected · last heartbeat 2s ago"}.
      desk      a desk with the command loop is running: exits go to it (desk_commands) and it answers
      old_desk  desk.lock is held but no heartbeat: a desk started before this code, or hung -> nothing is sent
                (it would keep managing the trade in memory); ⟳ Restart fixes it
      stopped   no desk: exits close the paper trade directly in today's journal (fallback)"""
    import desk_commands as DC
    import paths as P
    try:
        ds = DC.desks(data_dir)
    except Exception as e:
        return {"mode": "old_desk", "desk": None, "line": f"Desk: command store unavailable ({e})"}
    if ds:
        d = ds[0]
        i = d["info"]
        extra = " · catching up (exits wait until it is live)" if i.get("replay") else ""
        blk = " · block check on" if i.get("block_check") else " · ⚠ no block check (Simulator?)"
        many = (f" · ⚠ {len(ds)} desks running on the same data (pids {', '.join(str(x['pid']) for x in ds)}): "
                f"close all but one, each manages the same trades") if len(ds) > 1 else ""
        return {"mode": "desk", "desk": d, "many": len(ds) > 1,
                "line": f"Desk: connected · last heartbeat {_age(d['age'])} ago{extra}{blk}{many}"}
    pid = P.lock_holder(data_dir)
    if pid:
        return {"mode": "old_desk", "desk": None,
                "line": f"Desk: not responding (pid {pid} holds the desk lock but sends no heartbeat: it runs code "
                        f"from before the command link, or is stuck). Press ⟳ Restart."}
    return {"mode": "stopped", "desk": None,
            "line": "Desk: stopped · exits close the paper trades directly in today's journal at the last Now price"}


def _res_text(r):
    st_ = r.get("status")
    if st_ == "exited":
        return f"exited @ ₹{r['exit_price']:,.2f} · P&L ₹{inr(r.get('net'), sign=True)}"
    if st_ == "pending":
        return "pending: the desk has not confirmed yet (checked again on every refresh)"
    return f"{st_}: {r.get('msg') or ''}".strip()


def _pending_map():
    return st.session_state.setdefault("trig_pending_cmds", {})      # command id -> {"tid", "option", "batch"}


def _pending_tids():
    return {v["tid"] for v in _pending_map().values()}


def _fallback_exit(a, reason, data_dir):
    """Desk stopped: close in today's journal at the last known Now premium (paper trades only)."""
    import desk_commands as DC
    import paper_exit as PX
    tid = a["id"]
    res = PX.close_from_journal(os.path.join(data_dir, "trade_triggers.jsonl"), tid, a.get("premium_now"), reason)
    res.setdefault("option", a.get("option"))
    try:
        DC.record("exit", tid, "done" if res.get("ok") else "skipped" if res.get("status") == "already closed"
                  else "failed", res, a.get("premium_now"), reason, data_dir=data_dir)
    except Exception:
        pass
    return res


def send_exits(rows, reason, data_dir, wait_s=None):
    """THE page-side exit for one card or Exit all. Returns {trade id: result} for EVERY row (exited / already
    closed / no price / failed / pending). Never double-sends: a trade with an exit still pending is reported
    "pending"; the desk claims each command once."""
    import uuid
    import desk_commands as DC
    link = desk_link(data_dir)
    out, cids = {}, {}
    batch = uuid.uuid4().hex[:8]
    held = set((link["desk"] or {}).get("info", {}).get("open") or []) if link["mode"] == "desk" else set()
    replay = link["mode"] == "desk" and link["desk"]["info"].get("replay")
    busy = _pending_tids()
    for a in rows:
        tid, opt = a["id"], a.get("option") or a["id"]
        if tid in busy:
            out[tid] = {"ok": False, "status": "pending", "id": tid, "option": opt}
        elif link["mode"] == "old_desk":
            out[tid] = {"ok": False, "status": "failed", "id": tid, "option": opt,
                        "msg": "desk not responding (press ⟳ Restart): left open"}
        elif link["mode"] == "stopped":
            if a.get("premium_now") is None:
                out[tid] = {"ok": False, "status": "no price", "id": tid, "option": opt,
                            "msg": "no last price for this strike: left open"}
            else:
                out[tid] = _fallback_exit(a, reason, data_dir)
        elif tid not in held and not replay:
            out[tid] = {"ok": False, "status": "already closed", "id": tid, "option": opt,
                        "msg": "the desk no longer has it open: nothing done"}
        else:
            cids[tid] = DC.submit("exit", tid, a.get("premium_now"), reason, batch, data_dir)
    if cids:
        rows_ = DC.wait(cids.values(), WAIT_S if wait_s is None else wait_s, data_dir)
        opts = {a["id"]: a.get("option") or a["id"] for a in rows}
        for tid, cid in cids.items():
            r = rows_.get(cid) or {}
            if r.get("status") in DC.FINAL:
                out[tid] = dict(r.get("result") or {}, option=(r.get("result") or {}).get("option") or opts[tid])
            else:
                out[tid] = {"ok": False, "status": "pending", "id": tid, "option": opts[tid]}
                _pending_map()[cid] = {"tid": tid, "option": opts[tid], "batch": batch}
    return out, batch


def _report(results, title, batch):
    """Kept under the kill switches: one line per trade of the click (all N)."""
    st.session_state["trig_kill_report"] = {"title": title, "batch": batch, "results": results}


def _summary(results):
    ok = [r for r in results.values() if r.get("ok")]
    net = sum(r.get("net") or 0 for r in ok)
    pend = sum(1 for r in results.values() if r.get("status") == "pending")
    msg = f"Exited {len(ok)} position{'' if len(ok) == 1 else 's'} · total P&L ₹{inr(net, sign=True)}"
    return msg + (f" · {pend} pending" if pend else ""), ok, pend


def _poll_pending(data_dir):
    """Commands that were still pending when their click returned: their answers arrive here (any later run)."""
    import desk_commands as DC
    pm = _pending_map()
    if not pm:
        return
    try:
        rows = DC.get(pm.keys(), data_dir)
    except Exception:
        return
    rep_ = st.session_state.get("trig_kill_report")
    for cid, meta in list(pm.items()):
        r = rows.get(cid)
        if r is None or r.get("status") not in DC.FINAL:
            continue
        del pm[cid]
        res = dict(r.get("result") or {}, option=(r.get("result") or {}).get("option") or meta["option"])
        if rep_ and rep_.get("batch") == meta["batch"]:
            rep_["results"][meta["tid"]] = res
            if not any(x.get("status") == "pending" for x in rep_["results"].values()):
                st.toast(_summary(rep_["results"])[0], icon="✅")
        elif res.get("ok"):
            st.toast(f"Exited {res['option']} @ ₹{res['exit_price']:,.2f} · P&L ₹{inr(res.get('net'), sign=True)}",
                     icon="✅")
        else:
            st.toast(f"{res['option']}: {_res_text(res)}", icon="⚠️")


def _exit_ask(ask_key):
    st.session_state[ask_key] = True


def _exit_cancel(ask_key):
    st.session_state.pop(ask_key, None)


def _exit_confirm(ask_key, a, data_dir):
    """Card Confirm: the shared exit for this one trade, reason "Manual exit"; waits for the desk's answer."""
    import paper_exit as PX
    st.session_state.pop(ask_key, None)
    res, _ = send_exits([a], PX.MANUAL, data_dir)
    r = res[a["id"]]
    if r.get("ok"):
        st.toast(f"Exited {r['option']} @ ₹{r['exit_price']:,.2f} · P&L ₹{inr(r.get('net'), sign=True)}", icon="✅")
    elif r.get("status") == "pending":
        st.toast(f"{r['option']}: exit sent, the desk has not confirmed yet: checking again on the next refresh.",
                 icon="⏳")
    else:
        st.toast(f"{r['option']}: {_res_text(r)}", icon="⚠️")


def _exit_controls(a, sid, data_dir, can_exit, why_not):
    """The card's "Exit trade" button (top right) and, after a click, Confirm exit @ ₹x? / Cancel below the card."""
    tid = a["id"]
    ask_key = f"exit_ask_{sid}"
    prem = a.get("premium_now")
    if tid in _pending_tids():
        st.button("Exiting…", key=f"exit_{sid}", disabled=True)
        st.caption("Exit sent: waiting for the desk's confirmation (checked on every refresh).")
        return
    st.button("Exit trade", key=f"exit_{sid}", disabled=not can_exit, on_click=_exit_ask, args=(ask_key,),
              help=why_not or "Close this paper trade now at the Now premium (asks to confirm).")
    if not st.session_state.get(ask_key) or not can_exit:
        return
    if prem is None:
        st.error("No live price for this strike right now: the trade can't be closed. Try again in a moment.")
        st.button("OK", key=f"exit_no_{sid}", on_click=_exit_cancel, args=(ask_key,))
        return
    c1, c2, c3 = st.columns([3, 1.2, 1], vertical_alignment="center")
    with c1:
        st.markdown(f"**Confirm exit @ ₹{prem:,.2f}?**" + (" (≈ estimated price)" if a.get("premium_est") else ""))
    with c2:
        st.button("Confirm", key=f"exit_ok_{sid}", type="primary", on_click=_exit_confirm,
                  args=(ask_key, a, data_dir))
    with c3:
        st.button("Cancel", key=f"exit_no_{sid}", on_click=_exit_cancel, args=(ask_key,))


KILL_CSS = """<style>
div[class*="st-key-ks_exit_all"] button, div[class*="st-key-ks_both"] button {background:#7f1d1d; border-color:#ef4444;
  color:#fff; font-weight:800;}
div[class*="st-key-ks_exit_all"] button:hover, div[class*="st-key-ks_both"] button:hover {background:#991b1b;
  color:#fff;}
div[class*="st-key-ks_block"] button {background:#431407; border-color:#f97316; color:#fdba74; font-weight:800;}
div[class*="st-key-ks_block"] button:hover {background:#7c2d12; color:#fff;}
div[class*="st-key-ks_unblock"] button {background:#0b1220; border-color:#f97316; color:#fdba74; font-weight:700;}
</style>"""


def _ks_set(key, val):
    if val:
        st.session_state[key] = True
    else:
        st.session_state.pop(key, None)


def _ks_exit_all(rows, data_dir, reason):
    """Exit all: the shared exit for every open trade shown (all N listed in the report), one summary toast."""
    res, batch = send_exits(rows, reason, data_dir)
    msg, ok, pend = _summary(res)
    _report(res, msg, batch)
    st.toast(msg, icon="✅" if ok and len(ok) == len(res) else "⏳" if pend else "⚠️")


def _ks_block(on, day, data_dir):
    """Saves the block flag (trade_block.json, read by the engines before every entry) and asks the running desk to
    confirm its engines check it (desk_commands "block" / "unblock")."""
    import desk_commands as DC
    import trade_block as TBK
    TBK.set_blocked(on, day, data_dir=data_dir, by="Trade Triggers tab")
    link = desk_link(data_dir)
    kind = "block" if on else "unblock"
    if link["mode"] != "desk":
        note = ("saved; the desk is stopped: it applies from the next start" if link["mode"] == "stopped"
                else "saved, but the desk is not responding: press ⟳ Restart so its engines read it")
        st.session_state["trig_block_ack"] = {"ok": link["mode"] == "stopped", "msg": f"{kind.title()} {note}."}
        return
    cid = DC.submit(kind, None, None, None, None, data_dir)
    r = DC.wait([cid], 3.0, data_dir).get(cid) or {}
    res = r.get("result") or {}
    if r.get("status") == "done":
        st.session_state["trig_block_ack"] = {"ok": True, "msg": f"{kind.title()} confirmed by the desk: new trades "
                                              + ("blocked" if res.get("blocked_now") else "allowed") + "."}
    else:
        st.session_state["trig_block_ack"] = {"ok": False, "msg": f"{kind.title()} saved; the desk has not confirmed "
                                              f"({r.get('status') or 'no answer'}: {res.get('msg') or 'pending'})."}


def _ks_confirm_exit(rows, data_dir, day, block):
    import paper_exit as PX
    st.session_state.pop("ks_ask_exit", None)
    st.session_state.pop("ks_ask_both", None)
    if block:
        _ks_block(True, day, data_dir)
    if rows:
        _ks_exit_all(rows, data_dir, PX.KILL)


def _ks_confirm_unblock(day, data_dir):
    st.session_state.pop("ks_ask_unblock", None)
    _ks_block(False, day, data_dir)


def kill_switches(tr, data_dir, can_exit, why_not):
    """Between Open paper trades and Today's trades: Exit all current positions · Block further trades today ·
    Exit all + Block today. Keys ks_*."""
    import trade_block as TBK
    day = tr.get("day")
    opens = tr.get("open_trades") or []
    pend = _pending_tids()
    rows = [a for a in opens if a.get("id") not in pend]
    est = sum(a.get("pnl_now") or 0 for a in rows if a.get("premium_now") is not None)
    blk = TBK.status(day, data_dir) if day else {"blocked": False}
    st.markdown(KILL_CSS, unsafe_allow_html=True)
    link = desk_link(data_dir)
    colr = RED if link.get("many") else {"desk": GREEN, "stopped": AMBER}.get(link["mode"], RED)
    st.markdown(f"<div style='font-size:12.5px;color:{colr}'>● {link['line']}</div>", unsafe_allow_html=True)
    c1, c2, c3 = st.columns(3)
    with c1:
        st.button(f"⛔ Exit all current positions ({len(rows)})", key="ks_exit_all", width="stretch",
                  disabled=not (can_exit and rows), on_click=_ks_set, args=("ks_ask_exit", True))
        st.caption("Closes every open paper trade at its Now premium · exit reason \"Manual exit – kill switch\"."
                   if can_exit or not why_not else why_not)
        if st.session_state.get("ks_ask_exit") and can_exit and rows:
            st.markdown(f"**Exit all {len(rows)} position{'' if len(rows) == 1 else 's'}? "
                        f"Est. P&L ₹{inr(est, sign=True)}** (before charges)")
            a, b = st.columns(2)
            a.button("Confirm", key="ks_exit_ok", type="primary", on_click=_ks_confirm_exit,
                     args=(rows, data_dir, day, False))
            b.button("Cancel", key="ks_exit_no", on_click=_ks_set, args=("ks_ask_exit", False))
    with c2:
        if blk["blocked"]:
            st.button(f"🚫 Trades blocked since {blk['since'][:5]} · Unblock…", key="ks_unblock", width="stretch",
                      on_click=_ks_set, args=("ks_ask_unblock", True))
            st.caption("No engine opens new trades today; open trades keep their stop / target.")
            if st.session_state.get("ks_ask_unblock"):
                st.markdown("**Allow new trades again for today?**")
                a, b = st.columns(2)
                a.button("Unblock", key="ks_unblock_ok", type="primary", on_click=_ks_confirm_unblock, args=(day, data_dir))
                b.button("Cancel", key="ks_unblock_no", on_click=_ks_set, args=("ks_ask_unblock", False))
        else:
            st.button("🚫 Block further trades today", key="ks_block", width="stretch", disabled=not day,
                      on_click=_ks_block, args=(True, day, data_dir))
            st.caption("Stops every engine opening new trades for the rest of today; signals show as "
                       "\"Blocked – not taken\". Open trades keep running.")
    with c3:
        st.button("⛔🚫 Exit all + Block today", key="ks_both", width="stretch", disabled=not day,
                  on_click=_ks_set, args=("ks_ask_both", True))
        st.caption("Both in one confirmed click.")
        if st.session_state.get("ks_ask_both") and day:
            st.markdown(f"**Block new trades and exit all {len(rows)} position{'' if len(rows) == 1 else 's'}? "
                        f"Est. P&L ₹{inr(est, sign=True)}**" + ("" if can_exit else " (exits unavailable: "
                                                                 "the block only)"))
            a, b = st.columns(2)
            a.button("Confirm", key="ks_both_ok", type="primary", on_click=_ks_confirm_exit,
                     args=(rows if can_exit else [], data_dir, day, True))
            b.button("Cancel", key="ks_both_no", on_click=_ks_set, args=("ks_ask_both", False))
    ack = st.session_state.get("trig_block_ack")
    if ack:
        (st.success if ack["ok"] else st.warning)(ack["msg"])
    rep_ = st.session_state.get("trig_kill_report")
    if rep_:
        res = rep_["results"]
        msg, ok, pend_n = _summary(res)
        bad = len(res) - len(ok) - pend_n
        lines = "".join(f"\n- {r.get('option') or tid}: {_res_text(r)}" for tid, r in res.items())
        box = st.success if len(ok) == len(res) else st.info if not bad else st.error
        box(f"**{msg}** ({len(res)} trade{'' if len(res) == 1 else 's'} at confirm){lines}")
        st.button("Clear", key="ks_report_clear", on_click=_ks_set, args=("trig_kill_report", False))


def block_banner(day, data_dir=None):
    """The page-top banner while new trades are blocked for the session date."""
    import trade_block as TBK
    if not day:
        return
    b = TBK.status(day, data_dir)
    if b["blocked"]:
        st.markdown(f"<div class='banner' style='border-color:#f97316;color:#fdba74;background:#1c0a02;font-weight:700'>"
                    f"🚫 New trades blocked for today (since {b['since'][:5]})</div>", unsafe_allow_html=True)


def _exit_allowed(tr, status):
    """(can exit, why not): today's real-market (LIVE) paper trades. A running desk closes them at the live bid; a
    stopped desk -> closed directly in the journal at the last Now price (send_exits decides)."""
    import feeds
    if tr.get("session") not in (None, "LIVE"):
        return False, "Not the live session (Simulator trades are not exited here)."
    day = tr.get("day")
    if day and str(day)[:10] != str(feeds.today_ist()):
        return False, "These are an earlier session's trades: nothing to exit."
    return True, None


def _open_trades(tr, cfg, data_dir=None, can_exit=False, why_not=None):
    opens = tr.get("open_trades")
    if opens is None:                                 # state from an older bridge
        opens = [tr["active"]] if tr.get("active") else []
    if not CL.header("trig_open_open", f"Open paper trades ({len(opens)})",
                     f"capital {_rs(sum(a.get('capital_used') or 0 for a in opens))}" if opens else "none open"):
        return
    CL.note("newest first · premium = live bid of the strike (≈ estimated)")
    _poll_pending(data_dir)
    if not opens:
        st.caption("No open paper trades.")
        return
    st.markdown(EXIT_CSS, unsafe_allow_html=True)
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
            sid = _safe(a.get("id"))
            box = c.container(key=f"trig_card_{sid}")
            box.markdown(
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
            with box:
                _exit_controls(a, sid, data_dir, can_exit, why_not)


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


def render(s, table, live_chart=None, min_score=0, trigger_cfg=None, data_dir=P.DATA_DIR, status=None, chart_h=440,
           every=5):
    """The live Trade Triggers tab, top to bottom: Today dashboard (results panel, cumulative P&L, P&L by trigger,
    strategy dashboard), the trades (open, closed table, triggers + trade cards, per strategy, shadow), key levels,
    and the Overview's live chart. live_chart: unused (the old 5-min trigger chart), kept for callers."""
    if is_simulator(s):                               # LIVE only: today's live trades from the live journal
        st.markdown(f"<div class='hx-simnote'>🧪 {SIM_NOTE}</div>", unsafe_allow_html=True)
        tr = live_today_from_journal(os.path.join(data_dir, "trade_triggers.jsonl"), cfg=trigger_cfg)
        _today_dashboard(None, tr, "live journal (the Simulator's trades are not shown)", data_dir)
        if not tr["signals"]:
            st.info(NO_TRADES_MSG)
            return
        cfg = tr["config"]
        _tab_controls()
        _open_trades(tr, cfg, data_dir, False, "The Simulator is running: no desk manages these live trades.")
        _results_today(tr, table, cfg, compact=True)
        _triggers_table(tr, table, cfg, min_score)
        _scoreboard_today(tr, table)
        _shadow_today(tr, table)
        st.caption("Live market data (basis, key levels, chart) appears when the desk runs on Upstox.")
        return
    raw = s.get("triggers")
    if not raw:
        st.info("The trade-trigger engine starts with the collector. Press ▶ Start (or ⟳ Restart) in the sidebar.")
        return
    import feeds
    sday = s.get("session_date") or str(s.get("time_ist", ""))[:10]
    tr = today_only(raw, sday or None)                # the session date of the live state
    if tr is None:                                    # the engine has nothing for this session yet
        _today_dashboard(s, {"day": sday}, None, data_dir)
        st.info(NO_TRADES_MSG)
        return
    cfg = tr.get("config") or {}
    closed_note = None if sday == str(feeds.today_ist()) else "Market closed – last session"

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
    _today_dashboard(s, tr, closed_note, data_dir)                 # 1-4: Today panel, cumulative P&L, by trigger, by strategy
    if not tr.get("signals"):
        st.info(NO_TRADES_MSG)
        kill_switches(tr, data_dir, *_exit_allowed(tr, status))     # blocking is possible before the first trade
    else:                                                # 5: trades (unchanged sections)
        _open_trades(tr, cfg, data_dir, *_exit_allowed(tr, status))
        kill_switches(tr, data_dir, *_exit_allowed(tr, status))
        _results_today(tr, table, cfg, compact=True)
        _triggers_table(tr, table, cfg, min_score)
        _scoreboard_today(tr, table)
        _shadow_today(tr, table)

    # key levels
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
    # 6: the Overview's simple live chart, with this tab's entries / exits (keys tt_live_chart_*)
    if CL.header("trig_open_chart", "Live chart", "Nifty futures · VWAP · opening range · ▲▼ entries · ● exits "
                 "(green win, red loss) · volume"):
        import candle_chart
        candle_chart.render_live_chart(s, "tt_live_chart", status=status, height=chart_h, every=every,
                                       who="triggers")
    st.caption("Automatic paper trades from triggers.py (see STRATEGIES.md). No orders are placed. Charges are "
               "estimates: verify current rates on your broker's charges page. Not financial advice.")
