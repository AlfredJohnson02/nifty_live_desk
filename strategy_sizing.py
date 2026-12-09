"""Position sizing and rupee P&L for Engine A's paper trades (the "Trades & Claude" tab).

Settings (config.StrategyConfig): capital_per_trade (Rs 50,000), capital_buffer_pct (10 -> band Rs 45,000-55,000),
allow_one_lot_over_cap (False). Lot size from config (65).

    cost_per_lot = entry x lot_size
    lots         = floor(upper / cost_per_lot)            upper = target x (1 + buffer%)
    lots == 0    -> skip ("1 lot costs more than the upper limit"), unless allow_one_lot_over_cap (1 lot, flagged)
    capital < lower = target x (1 - buffer%)  -> flagged "below band" (still taken)

P&L: gross = (exit - entry) x qty; charges = triggers.estimate_charges(); net = gross - charges;
R = (exit - entry) / initial risk per unit; return_on_capital = net / capital_used.
Display only: sizing never changes when or what Engine A trades, only whether a too-expensive trade is taken.
"""
import math
from typing import Optional

from triggers import TriggerConfig, estimate_charges

FLAG_BELOW = "below band"
FLAG_OVER = "1 lot over cap"
_CHARGES_CFG = TriggerConfig()          # brokerage / STT / exchange rates shared with the Trade Triggers engine


def band(cfg):
    """(lower, upper) rupees per trade."""
    t, b = float(cfg.capital_per_trade), float(cfg.capital_buffer_pct) / 100.0
    return round(t * (1 - b), 2), round(t * (1 + b), 2)


def size(entry: float, cfg) -> dict:
    """{"lots", "qty", "capital_used", "cost_per_lot", "flag", "skip_reason"}; lots == 0 means skip."""
    lot = int(cfg.lot_size)
    lower, upper = band(cfg)
    cost = round(float(entry) * lot, 2)
    out = {"lots": 0, "qty": 0, "capital_used": 0.0, "cost_per_lot": cost, "flag": None, "skip_reason": None,
           "band": [lower, upper]}
    if cost <= 0:
        out["skip_reason"] = "no valid premium"
        return out
    lots = int(math.floor(upper / cost + 1e-9))
    if lots == 0:
        if not cfg.allow_one_lot_over_cap:
            out["skip_reason"] = (f"1 lot costs Rs {cost:,.0f} (premium {entry:.2f} x {lot}), above the "
                                  f"Rs {upper:,.0f} limit per trade")
            return out
        lots, out["flag"] = 1, FLAG_OVER
    capital = round(lots * cost, 2)
    if out["flag"] is None and capital < lower:
        out["flag"] = FLAG_BELOW
    out.update(lots=lots, qty=lots * lot, capital_used=capital)
    return out


def pnl(entry: float, exit_px: Optional[float], qty: int, capital_used: float, risk: Optional[float]) -> dict:
    """Rupee result of a (paper) trade at exit_px. Unknown exit -> all None."""
    if exit_px is None or not qty:
        return {"gross": None, "charges": None, "net": None, "r_multiple": None, "return_on_capital": None}
    gross = round((float(exit_px) - float(entry)) * qty, 2)
    charges = estimate_charges(float(entry), float(exit_px), int(qty), _CHARGES_CFG)["total"]
    net = round(gross - charges, 2)
    r = round((float(exit_px) - float(entry)) / risk, 2) if risk and risk > 0 else None
    roc = round(net / capital_used, 4) if capital_used else None
    return {"gross": gross, "charges": round(charges, 2), "net": net, "r_multiple": r, "return_on_capital": roc}
