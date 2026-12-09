"""Open Interest Analysis for the Option chain tab: support / resistance from OI, PCR, max pain and OI build-up.

analyze_oi() is a pure function over a small DataFrame (one row per strike), so it can be tested on its own and
never touches the strategy's calculations. chain_frame() turns the published state's chain rows into that frame;
oi_butterfly() draws the small Call-vs-Put OI chart.

Rule-based reading of the data for your own decisions, not financial advice.
"""
import math

import pandas as pd
import plotly.graph_objects as go

CALL_COLOUR, PUT_COLOUR = "#4ade80", "#f87171"      # calls green, puts red (whole option chain tab)
COLUMNS = ["strike", "ce_oi", "ce_doi", "ce_vol", "ce_ltp", "ce_chg", "pe_oi", "pe_doi", "pe_vol", "pe_ltp", "pe_chg"]
HEAVY_TOP_N = 3            # per side: the strikes with the biggest positive change in OI ...
HEAVY_MIN_SHARE = 0.10     # ... that also hold at least 10% of that side's total fresh OI


def chain_frame(rows) -> pd.DataFrame:
    """State chain rows ([{"strike", "CE": {...}, "PE": {...}}]) -> DataFrame with COLUMNS (NaN when missing)."""
    recs = []
    for r in rows or []:
        rec = {"strike": r.get("strike")}
        for side in ("CE", "PE"):
            leg = r.get(side) or {}
            p = side.lower()
            rec.update({f"{p}_oi": leg.get("oi"), f"{p}_doi": leg.get("doi"), f"{p}_vol": leg.get("volume"),
                        f"{p}_ltp": leg.get("ltp"), f"{p}_chg": leg.get("chg")})
        recs.append(rec)
    df = pd.DataFrame(recs, columns=COLUMNS)
    return df.apply(pd.to_numeric, errors="coerce")


def _num(x):
    """float, or None for None / NaN / inf / text."""
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def pcr_label(p):
    if p is None:
        return "n/a"
    return "Bullish" if p > 1.2 else "Bearish" if p < 0.8 else "Neutral"


def buildup(price_chg, oi_chg):
    """Option-side build-up from price change vs OI change (None when either is missing or zero)."""
    if price_chg is None or oi_chg is None or price_chg == 0 or oi_chg == 0:
        return None
    if oi_chg > 0:
        return "Long Build-up" if price_chg > 0 else "Short Build-up"
    return "Short Covering" if price_chg > 0 else "Long Unwinding"


def _max_pain(df):
    ks = df["strike"].tolist()
    ce = df["ce_oi"].fillna(0).clip(lower=0).tolist()
    pe = df["pe_oi"].fillna(0).clip(lower=0).tolist()
    if not ks or (sum(ce) + sum(pe)) <= 0:
        return None
    best = None
    for settle in ks:
        pain = sum(max(0.0, settle - k) * c + max(0.0, k - settle) * p for k, c, p in zip(ks, ce, pe))
        if best is None or pain < best[0]:
            best = (pain, settle)
    return int(best[1])


def _top(df, oi_col, doi_col, n=3):
    d = df[df[oi_col].fillna(0) > 0].sort_values(oi_col, ascending=False).head(n)
    return [{"strike": int(r["strike"]), "oi": _num(r[oi_col]), "doi": _num(r[doi_col])} for _, r in d.iterrows()]


def _heavy(df, doi_col):
    """Strikes with heavy fresh writing on one side: top-N positive change in OI, each >= 10% of the side's total."""
    pos = df[df[doi_col].fillna(0) > 0]
    total = pos[doi_col].sum()
    if pos.empty or total <= 0:
        return []
    top = pos.sort_values(doi_col, ascending=False).head(HEAVY_TOP_N)
    return [int(k) for k, v in zip(top["strike"], top[doi_col]) if v >= HEAVY_MIN_SHARE * total]


def analyze_oi(chain_df: pd.DataFrame, spot) -> dict:
    """Read the option chain's open interest at this moment.

    chain_df: one row per strike with COLUMNS (missing values allowed: NaN / None).
    Returns a dict with: ok, note, spot, resistance / support (top 3 each: strike, oi, doi), imm_support,
    imm_resistance, range_pts, pcr, pcr_label, pcr_chg, pcr_chg_label, max_pain, buildup (per strike),
    heavy_writing {"CE": [...], "PE": [...]}, bias and summary. Never raises on missing or zero OI.
    """
    spot = _num(spot)
    out = {"ok": False, "note": None, "spot": spot, "resistance": [], "support": [], "imm_support": None,
           "imm_resistance": None, "range_pts": None, "pcr": None, "pcr_label": "n/a", "pcr_chg": None,
           "pcr_chg_label": "n/a", "max_pain": None, "buildup": [], "heavy_writing": {"CE": [], "PE": []},
           "bias": None, "summary": "No open interest data yet."}
    if chain_df is None or len(chain_df) == 0:
        out["note"] = "No option chain data."
        return out
    df = chain_df.reindex(columns=COLUMNS).apply(pd.to_numeric, errors="coerce")
    df = df.dropna(subset=["strike"]).sort_values("strike").reset_index(drop=True)
    ce_tot = float(df["ce_oi"].fillna(0).clip(lower=0).sum())
    pe_tot = float(df["pe_oi"].fillna(0).clip(lower=0).sum())
    if df.empty or (ce_tot <= 0 and pe_tot <= 0):
        out["note"] = "Open interest is missing or zero for every strike (market closed or data not loaded)."
        return out
    out["ok"] = True
    if spot is None:                                  # no spot: use the middle strike so the split still works
        spot = float(df["strike"].iloc[len(df) // 2])
        out["spot"] = spot
        out["note"] = "Spot price missing: the middle strike is used as spot."

    # a) b) key resistance / support
    out["resistance"] = _top(df[df["strike"] >= spot], "ce_oi", "ce_doi")
    out["support"] = _top(df[df["strike"] <= spot], "pe_oi", "pe_doi")

    # c) immediate S/R: the highest put OI below spot and the highest call OI above spot
    out["imm_support"] = out["support"][0]["strike"] if out["support"] else None
    out["imm_resistance"] = out["resistance"][0]["strike"] if out["resistance"] else None
    if out["imm_support"] is not None and out["imm_resistance"] is not None:
        out["range_pts"] = out["imm_resistance"] - out["imm_support"]

    # d) PCR on OI and on change in OI (only when the call side is positive: no divide-by-zero / sign flips)
    if ce_tot > 0:
        out["pcr"] = round(pe_tot / ce_tot, 2)
    out["pcr_label"] = pcr_label(out["pcr"])
    ce_d = float(df["ce_doi"].fillna(0).sum())
    pe_d = float(df["pe_doi"].fillna(0).sum())
    if ce_d > 0 and pe_d >= 0:
        out["pcr_chg"] = round(pe_d / ce_d, 2)
    out["pcr_chg_label"] = pcr_label(out["pcr_chg"])
    out["ce_doi_total"], out["pe_doi_total"] = ce_d, pe_d

    # e) max pain over the strikes given
    out["max_pain"] = _max_pain(df)

    # f) build-up per strike and side, heavy fresh writing
    heavy = {"CE": _heavy(df, "ce_doi"), "PE": _heavy(df, "pe_doi")}
    out["heavy_writing"] = heavy
    for _, r in df.iterrows():
        k = int(r["strike"])
        out["buildup"].append({"strike": k,
                               "CE": buildup(_num(r["ce_chg"]), _num(r["ce_doi"])),
                               "PE": buildup(_num(r["pe_chg"]), _num(r["pe_doi"])),
                               "CE_doi": _num(r["ce_doi"]), "PE_doi": _num(r["pe_doi"]),
                               "CE_heavy": k in heavy["CE"], "PE_heavy": k in heavy["PE"]})

    # g) one-line view
    lab = out["pcr_label"]
    bias = {"Bullish": "Bullish bias", "Bearish": "Bearish bias"}.get(lab, "Range-bound bias")
    if lab == "Neutral" and out["pcr_chg_label"] in ("Bullish", "Bearish"):
        bias = f"Range-bound, {out['pcr_chg_label'].lower()} tilt (fresh OI)"
    out["bias"] = bias
    parts = []
    if out["imm_support"] is not None:
        parts.append(f"Support {out['imm_support']:,}")
    if out["imm_resistance"] is not None:
        parts.append(f"Resistance {out['imm_resistance']:,}")
    sr = " / ".join(parts) if parts else "No clear OI support/resistance"
    pcr_txt = f"PCR {out['pcr']:.2f} ({lab})" if out["pcr"] is not None else "PCR n/a"
    mp_txt = f"Max Pain {out['max_pain']:,}" if out["max_pain"] is not None else "Max Pain n/a"
    out["summary"] = f"{sr}, {pcr_txt}, {mp_txt}. {bias}."
    return out


def oi_butterfly(chain_df: pd.DataFrame, res: dict, height=240):
    """Small mirrored bar chart by strike: Call OI up (green), Put OI down (red); spot / support / resistance lines."""
    fig = go.Figure()
    if chain_df is None or len(chain_df) == 0:
        return fig
    df = chain_df.sort_values("strike")
    ce = df["ce_oi"].fillna(0)
    pe = df["pe_oi"].fillna(0)
    fig.add_trace(go.Bar(x=df["strike"], y=ce, name="Call OI", marker_color=CALL_COLOUR,
                         hovertemplate="%{x:,.0f} Call OI %{y:,.0f}<extra></extra>"))
    fig.add_trace(go.Bar(x=df["strike"], y=-pe, name="Put OI", marker_color=PUT_COLOUR, customdata=pe,
                         hovertemplate="%{x:,.0f} Put OI %{customdata:,.0f}<extra></extra>"))
    lines = [("Spot", res.get("spot"), "#93c5fd", "dash"),
             ("Support", res.get("imm_support"), PUT_COLOUR, "dot"),
             ("Resistance", res.get("imm_resistance"), CALL_COLOUR, "dot")]
    for name, x, colr, dash in lines:
        if x is not None:
            fig.add_vline(x=x, line_color=colr, line_dash=dash, line_width=1.6,
                          annotation_text=f"{name} {x:,.0f}", annotation_position="top",
                          annotation_font=dict(size=11, color=colr))
    fig.update_layout(barmode="relative", bargap=0.15, height=height, template="plotly_dark",
                      paper_bgcolor="#000000", plot_bgcolor="#000000", hovermode="x unified",
                      margin=dict(l=10, r=10, t=28, b=10),
                      font=dict(family="Inter, Segoe UI, Arial, sans-serif", size=12, color="#e5e7eb"),
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, font=dict(size=11),
                                  bgcolor="rgba(0,0,0,0)"))
    fig.update_xaxes(gridcolor="#1a1a1a", linecolor="#2a2a2a", tickfont=dict(size=11, color="#9ca3af"))
    fig.update_yaxes(gridcolor="#1a1a1a", linecolor="#2a2a2a", zeroline=True, zerolinecolor="#2a2a2a",
                     tickfont=dict(size=11, color="#9ca3af"), title_text="Calls ↑  Puts ↓",
                     title_font=dict(size=10, color="#9ca3af"))
    return fig
