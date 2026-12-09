"""Open Interest Analysis (oi_analysis.analyze_oi) on small hand-made chains."""
import math
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import oi_analysis as OIA  # noqa: E402


def sample():
    #            strike  ce_oi  ce_doi ce_vol ce_ltp ce_chg  pe_oi  pe_doi pe_vol pe_ltp pe_chg
    rows = [(23900, 1.0e5, 1e4, 5e3, 260, 20, 9.0e5, 3.0e5, 8e4, 12, -6),
            (24000, 3.0e5, -2e4, 2e4, 180, 15, 1.5e6, 5.0e5, 2e5, 25, -10),
            (24100, 6.0e5, 5e4, 9e4, 110, -5, 8.0e5, 1.0e5, 1e5, 52, 4),
            (24150, 8.0e5, 1e5, 1e5, 80, -8, 6.0e5, -5e4, 9e4, 70, -3),
            (24200, 1.2e6, 4e5, 3e5, 50, -12, 3.0e5, 2e4, None, 95, 8),
            (24300, 1.6e6, 6e5, 2e5, 25, -10, 1.0e5, -1e4, 1e4, 160, 15),
            (24400, 9.0e5, 2e5, 8e4, 12, -6, 5.0e4, 0, 5e3, 240, 20)]
    return pd.DataFrame(rows, columns=OIA.COLUMNS)


def test_levels_pcr_and_summary():
    r = OIA.analyze_oi(sample(), 24130)
    assert r["ok"]
    assert [x["strike"] for x in r["resistance"]] == [24300, 24200, 24400]     # top Call OI at/above spot
    assert [x["strike"] for x in r["support"]] == [24000, 23900, 24100]        # top Put OI at/below spot
    assert r["resistance"][0]["oi"] == 1.6e6 and r["resistance"][0]["doi"] == 6e5
    assert (r["imm_support"], r["imm_resistance"], r["range_pts"]) == (24000, 24300, 300)
    ce, pe = sample()["ce_oi"].sum(), sample()["pe_oi"].sum()
    assert r["pcr"] == round(pe / ce, 2) and r["pcr_label"] == OIA.pcr_label(pe / ce)
    assert r["pcr_chg"] is not None and r["pcr_chg_label"] in ("Bullish", "Neutral", "Bearish")
    assert r["max_pain"] in sample()["strike"].tolist()
    assert "Support 24,000 / Resistance 24,300" in r["summary"] and "Max Pain" in r["summary"]


def test_buildup_and_heavy_writing():
    r = OIA.analyze_oi(sample(), 24130)
    by = {x["strike"]: x for x in r["buildup"]}
    assert by[24300]["CE"] == "Short Build-up"       # price down, OI up
    assert by[23900]["CE"] == "Long Build-up"        # price up, OI up
    assert by[24000]["CE"] == "Short Covering"       # price up, OI down
    assert by[24150]["PE"] == "Long Unwinding"       # price down, OI down
    assert by[24400]["PE"] is None                   # no OI change
    assert r["heavy_writing"]["CE"][0] == 24300 and 24000 in r["heavy_writing"]["PE"]
    assert by[24300]["CE_heavy"]


def test_pcr_labels():
    assert OIA.pcr_label(1.3) == "Bullish" and OIA.pcr_label(1.0) == "Neutral" and OIA.pcr_label(0.7) == "Bearish"
    assert OIA.pcr_label(None) == "n/a"


def test_missing_and_zero_oi_never_crash():
    assert OIA.analyze_oi(pd.DataFrame(columns=OIA.COLUMNS), 24100)["ok"] is False
    assert OIA.analyze_oi(None, 24100)["ok"] is False
    zero = sample().assign(ce_oi=0, pe_oi=0, ce_doi=0, pe_doi=0)
    r = OIA.analyze_oi(zero, 24100)
    assert r["ok"] is False and r["note"]
    nan = sample().assign(ce_oi=math.nan, ce_doi=math.nan, ce_chg=None, pe_vol=None)
    r = OIA.analyze_oi(nan, 24100)                   # calls missing: no PCR, no resistance, still a result
    assert r["ok"] and r["pcr"] is None and r["pcr_label"] == "n/a" and r["resistance"] == []
    assert r["support"] and "PCR n/a" in r["summary"]
    r = OIA.analyze_oi(sample(), None)               # spot missing: middle strike used
    assert r["ok"] and r["spot"] == 24150


def test_chain_frame_from_state_rows():
    rows = [{"strike": 24000, "CE": {"oi": 10, "doi": 2, "volume": None, "ltp": 5.0, "chg": 1.0}},
            {"strike": 24050, "PE": {"oi": 20, "doi": -1, "volume": 7, "ltp": 4.0, "chg": None}}]
    df = OIA.chain_frame(rows)
    assert list(df.columns) == OIA.COLUMNS and len(df) == 2
    assert math.isnan(df.loc[0, "ce_vol"]) and math.isnan(df.loc[0, "pe_oi"]) and df.loc[1, "pe_vol"] == 7
    r = OIA.analyze_oi(df, 24025)
    assert r["ok"] and r["imm_support"] is None and r["imm_resistance"] is None   # no OI on the right sides


def test_butterfly_figure_builds():
    df = sample()
    fig = OIA.oi_butterfly(df, OIA.analyze_oi(df, 24130))
    assert len(fig.data) == 2 and fig.data[0].marker.color == OIA.CALL_COLOUR
