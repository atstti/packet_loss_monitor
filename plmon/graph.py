"""グラフ描画用の計算（Tk に依存しない純粋関数）。"""

import math
import time as _time
from collections import namedtuple


def nice_ticks(vmax, n=4):
    """0〜vmax を約 n 分割する見やすい目盛り。 -> (上限, 刻み)"""
    if not vmax or vmax <= 0 or math.isnan(vmax):
        vmax = 1.0
    raw = vmax / n
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        step = m * mag
        if step >= raw:
            break
    top = step * math.ceil(vmax / step - 1e-9)
    return top, step


def format_tick(v, step):
    """刻み幅に合わせた桁数で表示（0.25 刻みなら小数2桁）。"""
    decimals = 0
    while decimals < 3 and abs(step * 10 ** decimals - round(step * 10 ** decimals)) > 1e-9:
        decimals += 1
    return f"{v:.{decimals}f}"


# --------------------------------------------------------------------------
# 表示範囲の切り出しと、ピクセル列単位の集約
# --------------------------------------------------------------------------
Series = namedtuple("Series", "segments losses vmax")
# segments: [[(x, rtt), ...], ...]  x は 0.0(左端)〜1.0(右端)
# losses:   [x, ...]                ロスがあった位置
# vmax:     表示範囲内の最大 RTT（無ければ None）

TIME_STEPS = (5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200)


def select_history(stats, unit, span, now=None):
    """表示範囲の履歴。unit='count' なら直近 span 回、'minutes' なら直近 span 分。"""
    if unit == "minutes":
        now = _time.time() if now is None else now
        return stats.history_since(now - span * 60)
    return stats.history_copy(span)


def x_positions(data, unit, span, now=None):
    """各点の x 位置（0〜1）。回数モードは右詰め、時間モードは実時刻。"""
    if unit == "minutes":
        now = _time.time() if now is None else now
        t0, width = now - span * 60, span * 60.0
        return [(ts - t0) / width for ts, _ in data]
    n = len(data)
    denom = max(span - 1, 1)
    return [(span - n + i) / denom for i in range(n)]


def build_series(data, unit, span, width_px, now=None, gap_s=None):
    """描画用に集約する。

    - 同じピクセル列に入る点は「最大 RTT」と「ロスの有無」にまとめる（点数が多くても描画が軽い）
    - ロスがあった列では線を切る
    - 時間モードで gap_s 秒以上データが無い区間（測定停止中など）も線を切る
    """
    width_px = max(1, int(width_px))
    xs = x_positions(data, unit, span, now)
    segments, losses, seg = [], [], []
    vmax = None
    cur_px, cur_max, cur_loss = None, None, False
    prev_ts = None

    def flush():
        nonlocal seg
        if cur_px is None:
            return
        x = min(1.0, (cur_px + 0.5) / width_px) if width_px > 1 else 1.0
        if cur_max is not None:
            seg.append((x, cur_max))
        if cur_loss:
            losses.append(x)
            if seg:
                segments.append(seg)
            seg = []

    for (ts, rtt), x in zip(data, xs):
        if x < 0 or x > 1.000001:
            continue
        if unit == "minutes" and gap_s and prev_ts is not None and ts - prev_ts > gap_s:
            flush()
            cur_px, cur_max, cur_loss = None, None, False
            if seg:
                segments.append(seg)
            seg = []
        prev_ts = ts
        px = min(width_px - 1, int(x * width_px))
        if px != cur_px:
            flush()
            cur_px, cur_max, cur_loss = px, None, False
        if rtt is None:
            cur_loss = True
        else:
            cur_max = rtt if cur_max is None else max(cur_max, rtt)
            vmax = rtt if vmax is None else max(vmax, rtt)
    flush()
    if seg:
        segments.append(seg)
    return Series(segments, losses, vmax)


def time_ticks(t0, t1, max_ticks=7):
    """時間軸の目盛り位置（ローカル時刻の区切りに揃える）。-> (時刻リスト, 刻み秒)"""
    span = max(1e-9, t1 - t0)
    step = next((s for s in TIME_STEPS if span / s <= max_ticks), TIME_STEPS[-1])
    offset = _time.localtime(t0).tm_gmtoff or 0
    first = (int((t0 + offset) // step) + 1) * step - offset
    ticks, t = [], first
    while t <= t1 + 1e-9:
        ticks.append(t)
        t += step
    return ticks, step


def format_time_tick(ts, step):
    fmt = "%H:%M:%S" if step < 60 else "%H:%M"
    return _time.strftime(fmt, _time.localtime(ts))


def count_ticks(span, n=4):
    """回数モードの目盛り: [(x位置, ラベル), ...]（右端が最新）"""
    out = []
    for i in range(n + 1):
        back = round((span - 1) * (n - i) / n)
        x = 1.0 - back / max(span - 1, 1)
        out.append((x, "最新" if back == 0 else f"{back}回前"))
    return out
