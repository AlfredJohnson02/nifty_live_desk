"""The "Trade Triggers" tab: basis strip, active trade card, today's triggers, key levels, chart, Taken/Skipped.

Reads only the published state (s["triggers"], built by trigger_bridge.py in the collector).
Taken / Skipped are paper-trade notes written to the engine's journal. No orders are ever placed.
"""
import json
import os
from datetime import datetime

import pandas as pd
import streamlit as st

GREEN, RED, AMBER, GREY, BLUE = "#22c55e", "#ef4444", "#f59e0b", "#9ca3af", "#3b82f6"


def _sec(title, note=""):
    st.markdown(f"<div class='sec'>{title}<small>{note}</small></div>", unsafe_allow_html=True)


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
    """Pop a toast for every trigger that appeared since this browser tab last looked (any view)."""
    tr = (s or {}).get("triggers") or {}
    ids = [g["id"] for g in tr.get("signals", [])]
    seen = st.session_state.get("_seen_triggers")
    if seen is None:                                  # first look: don't replay the whole day
        st.session_state["_seen_triggers"] = set(ids)
        return
    for g in tr.get("signals", [])[::-1]:
        if g["id"] in seen:
            continue
        seen.add(g["id"])
        side = "CE" if g["direction"] == "LONG" else "PE"
        icon = "⏭️" if g["status"] == "SKIPPED" else ("🟢" if side == "CE" else "🔴")
        msg = f"{g['strategy']}: BUY {g.get('option') or side}"
        if g.get("opt_entry"):
            msg += f" @ ₹{g['opt_entry']:,.2f} · SL ₹{g['opt_sl']:,.2f} · T1 ₹{g['opt_t1']:,.2f}"
        if g["status"] == "SKIPPED":
            msg += f" (skipped: {g.get('exit_reason')})"
        st.toast(msg, icon=icon)


def _big(label, value, colour="#f3f4f6"):
    return (f"<div style='flex:1;min-width:120px'><div class='lbl'>{label}</div>"
            f"<div style='font-size:30px;font-weight:800;color:{colour};line-height:1.15'>{value}</div></div>")


def render(s, table, live_chart, min_score=0):
    tr = s.get("triggers")
    if not tr:
        st.info("The trade-trigger engine starts with the collector. Press ▶ Start (or ⟳ Restart) in the sidebar.")
        return

    # 1. basis strip
    b = tr.get("basis")
    strip = (f"Futures <b>{tr['fut']:,.1f}</b> &nbsp;|&nbsp; Spot <b>{tr['spot']:,.1f}</b> &nbsp;|&nbsp; "
             f"Basis <b>{b:+.0f}</b> (smoothed; now {tr.get('basis_raw') or 0:+.0f})" if b is not None else "Basis: waiting")
    extra = f" &nbsp;·&nbsp; {tr['bars_5m']} closed 5-min candles"
    if tr.get("backfilled"):
        extra += f" (incl. {tr['backfilled']} backfilled 1-min)"
    if not tr.get("prev_day"):
        extra += " &nbsp;·&nbsp; no previous-day levels (S6 off)"
    st.markdown(f"<div class='banner'>{strip}<span class='muted'>{extra}</span></div>", unsafe_allow_html=True)
    if tr.get("basis_warning"):
        st.markdown(f"<div class='banner' style='border-color:{AMBER};color:{AMBER}'>⚠ {tr['basis_warning']}</div>",
                    unsafe_allow_html=True)

    # 2. active trade card
    a = tr.get("active")
    if a:
        up = a["direction"] == "LONG"
        col = GREEN if up else RED
        prem = a.get("premium_now")
        trail = a.get("trail")
        _sec("Active trade", f"{a['strategy']} · {a['status']} · signal {a['created'][11:16]}")
        st.markdown(
            f"<div class='card' style='border-color:{col}'>"
            f"<div style='font-size:22px;font-weight:800;color:{col}'>BUY {a.get('option') or ('CE' if up else 'PE')}"
            f" <span class='muted' style='font-size:14px'>delta {a.get('opt_delta') or 0:+.2f} · score {a['score']}/100"
            f" · status {a['status']}</span></div>"
            f"<div style='display:flex;gap:18px;margin-top:10px;flex-wrap:wrap'>"
            + _big("Entry", f"₹{a['opt_entry']:,.2f}" if a.get("opt_entry") else "-")
            + _big("Stop loss", f"₹{a['opt_sl']:,.2f}" if a.get("opt_sl") else "-", RED)
            + _big("Target 1", f"₹{a['opt_t1']:,.2f}" if a.get("opt_t1") else "-", GREEN)
            + _big("Target 2", f"₹{a['opt_t2']:,.2f}" if a.get("opt_t2") else "-", GREEN)
            + _big("Premium now (est.)", f"₹{prem:,.2f}" if prem else "-", BLUE)
            + _big("Trailing stop (fut)", f"{trail:,.0f}" if trail else "-", AMBER)
            + "</div></div>", unsafe_allow_html=True)
        with st.expander("Full trade card"):
            st.code(a["card"], language=None)

    # 3. today's triggers
    sigs = [g for g in tr.get("signals", []) if (g.get("score") or 0) >= min_score]
    dec = _decisions(tr.get("journal"))
    _sec("Today's triggers", "newest first · green = CE / long · red = PE / short · grey = skipped by a filter")
    if not sigs:
        st.caption("No triggers yet today. Strategies are checked on every closed 5-minute futures candle "
                   "(first entries from 09:20).")
    else:
        df = pd.DataFrame([{
            "Time": g["created"][11:16], "Strategy": g["strategy"], "Side": "CE" if g["direction"] == "LONG" else "PE",
            "Option": g.get("option") or "-", "Entry ₹": g.get("opt_entry"), "Stop ₹": g.get("opt_sl"),
            "T1 ₹": g.get("opt_t1"), "T2 ₹": g.get("opt_t2"), "Score": g["score"], "Status": g["status"],
            "Exit / reason": g.get("exit_reason") or "", "Result pts": g.get("result_points"),
            "Your note": dec.get(g["id"], "")} for g in sigs])

        def colour(row):
            c = GREY if row["Status"] == "SKIPPED" else (GREEN if row["Side"] == "CE" else RED)
            return [f"color:{c}" if k in ("Side", "Option", "Status") else "" for k in row.index]
        sty = df.style.apply(colour, axis=1).format(
            {"Entry ₹": "{:.2f}", "Stop ₹": "{:.2f}", "T1 ₹": "{:.2f}", "T2 ₹": "{:.2f}", "Result pts": "{:+.1f}"},
            na_rep="-")
        table(sty)

        labels = {f"{g['created'][11:16]} · {g['strategy']} · {g.get('option') or ''} · {g['status']}": g for g in sigs}
        c1, c2, c3 = st.columns([5, 1, 1])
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
        st.code(g["card"], language=None)

    # 4 + 5. key levels and chart
    left, right = st.columns([2, 5])
    with left:
        _sec("Key levels", "futures and spot · nearest first")
        lv = tr.get("levels") or []
        if lv:
            ldf = pd.DataFrame(lv)[["level", "futures", "spot", "distance_pts", "kind"]]
            ldf.columns = ["Level", "Futures", "Spot", "Distance (pts)", "Kind"]
            sty = ldf.style.format({"Futures": "{:,.1f}", "Spot": "{:,.1f}", "Distance (pts)": "{:+.1f}"}).apply(
                lambda r: [f"color:{GREEN if r['Distance (pts)'] < 0 else RED}" if k == "Distance (pts)" else ""
                           for k in r.index], axis=1)
            table(sty, height=min(35 * len(ldf) + 38, 640))
        else:
            st.caption("Levels appear once futures and spot prices are in.")
    with right:
        _sec("5-min futures with triggers", "OI walls and max pain converted to futures · ▲ CE · ▼ PE · ○ skipped")
        live_chart()
    st.caption("Rule-based triggers from triggers.py (see STRATEGIES.md). Paper trade first. You place every order "
               "yourself. Not financial advice.")
