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


# ---- 表示範囲と集約 ----
from plmon.core import Stats
from plmon.graph import build_series, count_ticks, select_history, time_ticks, x_positions


def make_stats(points):
    s = Stats()
    for ts, rtt in points:
        s.add(rtt, ts=ts)
    return s


def test_select_history_count_and_minutes():
    s = make_stats([(1000 + i * 10, 1.0) for i in range(100)])  # 10秒間隔
    assert len(select_history(s, "count", 30)) == 30
    now = 1000 + 99 * 10
    got = select_history(s, "minutes", 5, now=now)  # 直近300秒
    assert got[0][0] >= now - 300 and len(got) == 31


def test_x_positions_count_right_aligned():
    data = [(0, 1)] * 3
    assert x_positions(data, "count", 5) == [0.5, 0.75, 1.0]


def test_x_positions_minutes():
    xs = x_positions([(940.0, 1), (970.0, 1), (1000.0, 1)], "minutes", 1, now=1000.0)
    assert xs == pytest.approx([0.0, 0.5, 1.0])


def test_build_series_breaks_on_loss():
    data = [(i, r) for i, r in enumerate([1, 2, None, 3, 4])]
    s = build_series(data, "count", 5, width_px=100)
    assert [len(seg) for seg in s.segments] == [2, 2]
    assert len(s.losses) == 1 and s.vmax == 4


def test_build_series_aggregates_per_pixel():
    # 6000点を 100px に詰め込む -> 最大100点、各列は最大値
    data = [(i, float(i % 50)) for i in range(6000)]
    s = build_series(data, "count", 6000, width_px=100)
    pts = [p for seg in s.segments for p in seg]
    assert len(pts) <= 100
    assert all(r == 49.0 for _, r in pts)  # スパイクを平均で消さない


def test_build_series_loss_inside_bucket_is_kept():
    data = [(i, None if i == 37 else 1.0) for i in range(1000)]
    s = build_series(data, "count", 1000, width_px=50)
    assert len(s.losses) == 1


def test_build_series_gap_breaks_line_without_loss():
    now = 1000.0
    data = [(700.0 + i, 1.0) for i in range(10)] + [(900.0 + i, 1.0) for i in range(10)]
    s = build_series(data, "minutes", 5, width_px=300, now=now, gap_s=5)
    assert len(s.segments) == 2 and s.losses == []


def test_build_series_empty():
    s = build_series([], "count", 60, 100)
    assert s.segments == [] and s.losses == [] and s.vmax is None


def test_time_ticks_aligned_and_in_range():
    import time
    t1 = time.mktime((2026, 12, 4, 12, 7, 30, 0, 0, -1))
    t0 = t1 - 15 * 60
    ticks, step = time_ticks(t0, t1)
    assert step == 300  # 15分 -> 5分刻み
    assert [time.localtime(t).tm_min for t in ticks] == [55, 0, 5]
    assert all(t0 < t <= t1 for t in ticks)
    assert all(time.localtime(t).tm_sec == 0 for t in ticks)


def test_count_ticks():
    ticks = count_ticks(120)
    assert ticks[0] == (0.0, "119回前") and ticks[-1] == (1.0, "最新")
