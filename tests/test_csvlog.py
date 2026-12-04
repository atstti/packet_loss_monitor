import csv

from plmon.core import Target
from plmon.csvlog import export_csv


def test_export_csv_sorted_and_bom(tmp_path):
    a, b = Target("a.example"), Target("b.example", "TCP", 80)
    a.stats.add(10.0, ts=1000.0)
    b.stats.add(None, ts=1000.5)
    a.stats.add(None, ts=1001.0)
    p = tmp_path / "out.csv"
    assert export_csv(p, [a, b]) == 3
    raw = p.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # Excel 用 BOM
    rows = list(csv.reader(raw.decode("utf-8-sig").splitlines()))
    assert rows[0] == ["timestamp", "target", "mode", "status", "rtt_ms"]
    assert [r[1:] for r in rows[1:]] == [
        ["a.example", "ICMP", "OK", "10.00"],
        ["b.example:80", "TCP", "LOSS", ""],
        ["a.example", "ICMP", "LOSS", ""],
    ]
