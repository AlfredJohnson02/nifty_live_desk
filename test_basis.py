"""Basis conversion check: call wall 26,000 (spot) with basis +120 -> 26,120 on the futures chart.
Run:  python test_basis.py"""
from triggers import Basis, TriggerConfig


def test_basis_conversion():
    b = Basis(TriggerConfig())
    b.update(spot=25_964.0, fut=26_084.0)          # first update sets the basis directly (+120)
    assert abs(b.value - 120.0) < 1e-9
    assert abs(b.to_fut(26_000) - 26_120.0) < 1e-9
    assert abs(b.to_spot(26_120) - 26_000.0) < 1e-9
    # one odd tick barely moves the smoothed basis
    b.update(spot=25_964.0, fut=26_184.0)
    assert 120 < b.value < 130





def test_nearest_monthly_future_is_picked():
    """feeds.UpstoxFeed._pick_future: nearest NOT-expired monthly Nifty contract (by India date), even when an
    expired contract is still in the instrument list or a later month is listed first."""
    from datetime import date, datetime, timezone, timedelta
    import feeds
    ist = timezone(timedelta(hours=5, minutes=30))
    ms = lambda d: int(datetime(d.year, d.month, d.day, 14, 30, tzinfo=ist).timestamp() * 1000)
    row = lambda sym, d, key: {"segment": "NSE_FO", "instrument_type": "FUT", "name": "NIFTY", "trading_symbol": sym,
                               "underlying_key": "NSE_INDEX|Nifty 50", "expiry": ms(d), "instrument_key": key}
    rows = [row("NIFTY FUT 26 JAN 26", date(2027, 1, 26), "K-JAN"), row("NIFTY FUT 24 NOV 26", date(2026, 11, 24), "K-NOV"),
            row("NIFTY FUT 29 DEC 26", date(2026, 12, 29), "K-DEC"),
            dict(row("BANKNIFTY FUT 29 DEC 26", date(2026, 12, 1), "K-BANK"), name="BANKNIFTY",
                 underlying_key="NSE_INDEX|Nifty Bank")]
    f = object.__new__(feeds.UpstoxFeed)
    assert f._pick_future(rows, date(2026, 11, 25)) == "K-DEC"      # the day after the November expiry
    assert f.fut_symbol == "NIFTY FUT 29 DEC 26" and f.fut_expiry == datetime(2026, 12, 29, 15, 30)
    assert f._pick_future(rows, date(2026, 11, 24)) == "K-NOV"      # expiry day itself: still November
    assert "K-DEC" in f.fut_notes[0] or "NOV" in f.fut_notes[0]


if __name__ == "__main__":
    test_basis_conversion()
    print("OK: basis conversion (26,000 spot + 120 = 26,120 futures)")
    test_nearest_monthly_future_is_picked()
    print("OK: nearest monthly Nifty futures contract picked")
