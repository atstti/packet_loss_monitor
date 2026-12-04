"""CSV 出力。"""

import csv
from datetime import datetime

CSV_HEADER = ["timestamp", "target", "mode", "status", "rtt_ms"]


def format_ts(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def export_csv(path, targets):
    """メモリ上の履歴をまとめて保存する（Excel で文字化けしないよう BOM 付き UTF-8）。"""
    rows = []
    for t in targets:
        for ts, rtt in t.stats.history_copy():
            rows.append((ts, t.label, t.mode, rtt))
    rows.sort(key=lambda r: r[0])
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEADER)
        for ts, label, mode, rtt in rows:
            w.writerow([format_ts(ts), label, mode,
                        "OK" if rtt is not None else "LOSS",
                        f"{rtt:.2f}" if rtt is not None else ""])
    return len(rows)
