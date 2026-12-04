"""グラフ描画用の計算（Tk に依存しない純粋関数）。"""

import math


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
