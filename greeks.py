"""Black-Scholes prices, Greeks and implied volatility for Nifty options (European, index)."""
import math

SQRT2 = math.sqrt(2.0)
MIN_T = 1.0 / (365 * 24 * 60)   # one minute, so expiry-day maths never divides by zero


def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / SQRT2))


def _npdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def bs_price(spot, strike, t, vol, r, q, kind):
    t = max(t, MIN_T)
    vol = max(vol, 1e-4)
    d1 = (math.log(spot / strike) + (r - q + 0.5 * vol * vol) * t) / (vol * math.sqrt(t))
    d2 = d1 - vol * math.sqrt(t)
    if kind == "CE":
        return spot * math.exp(-q * t) * _ncdf(d1) - strike * math.exp(-r * t) * _ncdf(d2)
    return strike * math.exp(-r * t) * _ncdf(-d2) - spot * math.exp(-q * t) * _ncdf(-d1)


def greeks(spot, strike, t, vol, r, q, kind):
    """Delta, Gamma, Theta (per calendar day), Vega (per 1 vol point)."""
    t = max(t, MIN_T)
    vol = max(vol, 1e-4)
    st = math.sqrt(t)
    d1 = (math.log(spot / strike) + (r - q + 0.5 * vol * vol) * t) / (vol * st)
    d2 = d1 - vol * st
    eq, er = math.exp(-q * t), math.exp(-r * t)
    gamma = eq * _npdf(d1) / (spot * vol * st)
    vega = spot * eq * _npdf(d1) * st / 100.0
    common = -spot * eq * _npdf(d1) * vol / (2 * st)
    if kind == "CE":
        delta = eq * _ncdf(d1)
        theta = common - r * strike * er * _ncdf(d2) + q * spot * eq * _ncdf(d1)
    else:
        delta = eq * (_ncdf(d1) - 1.0)
        theta = common + r * strike * er * _ncdf(-d2) - q * spot * eq * _ncdf(-d1)
    return {"delta": delta, "gamma": gamma, "theta": theta / 365.0, "vega": vega}


def implied_vol(price, spot, strike, t, r, q, kind, lo=0.01, hi=3.0):
    """Bisection IV solver. Returns None when the price is below intrinsic value."""
    intrinsic = max(0.0, spot - strike) if kind == "CE" else max(0.0, strike - spot)
    if price is None or price <= intrinsic + 0.05:
        return None
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if bs_price(spot, strike, t, mid, r, q, kind) > price:
            hi = mid
        else:
            lo = mid
    return 0.5 * (lo + hi)


def full_greeks(price, spot, strike, t, r, q, kind):
    iv = implied_vol(price, spot, strike, t, r, q, kind)
    if iv is None:
        return {"iv": None, "delta": (1.0 if kind == "CE" else -1.0) if
                (spot > strike if kind == "CE" else spot < strike) else 0.0,
                "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    g = greeks(spot, strike, t, iv, r, q, kind)
    g["iv"] = iv
    return g
