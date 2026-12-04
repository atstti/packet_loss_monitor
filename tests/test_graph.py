import pytest

from plmon.graph import format_tick, nice_ticks


@pytest.mark.parametrize("vmax", [0.01, 0.07, 0.3, 1, 4.4, 9.9, 10, 87, 999, 12345])
def test_nice_ticks_cover_and_are_round(vmax):
    top, step = nice_ticks(vmax)
    assert top >= vmax
    assert 2 <= round(top / step) <= 5
    assert abs(top / step - round(top / step)) < 1e-6


def test_nice_ticks_degenerate():
    assert nice_ticks(0)[0] > 0
    assert nice_ticks(float("nan"))[0] > 0


def test_format_tick():
    assert format_tick(5, 5) == "5"
    assert format_tick(0.25, 0.25) == "0.25"
    assert format_tick(0.2, 0.1) == "0.2"
