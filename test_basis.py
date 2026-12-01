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


if __name__ == "__main__":
    test_basis_conversion()
    print("OK: basis conversion (26,000 spot + 120 = 26,120 futures)")
