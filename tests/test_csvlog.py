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


# ---- 自動ログ ----
import os
import time
from datetime import datetime

from plmon.csvlog import ALERT_HEADER, SAMPLE_HEADER, DailyCsvLogger


def ts_of(y, m, d, hh=12, mm=0, ss=0):
    return datetime(y, m, d, hh, mm, ss).timestamp()


def read_rows(path):
    raw = open(path, "rb").read()
    assert raw.startswith(b"\xef\xbb\xbf") and raw.count(b"\xef\xbb\xbf") == 1
    return list(csv.reader(raw.decode("utf-8-sig").splitlines()))


def test_daily_rotation(tmp_path):
    lg = DailyCsvLogger(str(tmp_path))
    lg.start()
    lg.log_sample(ts_of(2026, 12, 3, 23, 59, 59), "8.8.8.8", "ICMP", 12.345)
    lg.log_sample(ts_of(2026, 12, 4, 0, 0, 1), "8.8.8.8", "ICMP", None, "timeout")
    lg.log_sample(ts_of(2026, 12, 4, 0, 0, 2), "ex.com:443", "TCP", 3.0)
    lg.stop()
    d3 = read_rows(tmp_path / "packet_loss_2026-12-03.csv")
    d4 = read_rows(tmp_path / "packet_loss_2026-12-04.csv")
    assert d3[0] == SAMPLE_HEADER
    assert d3[1][1:] == ["8.8.8.8", "ICMP", "OK", "12.35", ""]
    assert d3[1][0].startswith("2026-12-03 23:59:59")
    assert [r[1:] for r in d4[1:]] == [["8.8.8.8", "ICMP", "LOSS", "", "timeout"],
                                       ["ex.com:443", "TCP", "OK", "3.00", ""]]
    assert lg.rows_written == 3 and lg.dropped == 0
    assert lg.current_path.endswith("packet_loss_2026-12-04.csv")


def test_append_after_restart_no_duplicate_header(tmp_path):
    for rtt in (1.0, 2.0):
        lg = DailyCsvLogger(str(tmp_path))
        lg.start()
        lg.log_sample(ts_of(2026, 12, 4), "h", "ICMP", rtt)
        lg.stop()
    rows = read_rows(tmp_path / "packet_loss_2026-12-04.csv")
    assert rows[0] == SAMPLE_HEADER and len(rows) == 3


def test_alert_file(tmp_path):
    lg = DailyCsvLogger(str(tmp_path))
    lg.start()
    lg.log_alert(ts_of(2026, 12, 4), "8.8.8.8", "raised", 12.5, 5)
    lg.stop()
    rows = read_rows(tmp_path / "packet_loss_alerts_2026-12-04.csv")
    assert rows[0] == ALERT_HEADER and rows[1][1:] == ["8.8.8.8", "raised", "12.5", "5"]


def test_flush_while_running(tmp_path):
    lg = DailyCsvLogger(str(tmp_path), flush_interval=0.1)
    lg.start()
    lg.log_sample(time.time(), "h", "ICMP", 1.0)
    end = time.time() + 3
    while time.time() < end and (not lg.current_path or os.path.getsize(lg.current_path) < 60):
        time.sleep(0.05)
    assert len(read_rows(lg.current_path)) == 2  # 停止前でもディスクに出ている
    lg.stop()


def test_retention_deletes_only_own_old_files(tmp_path):
    for name in ["packet_loss_2026-11-01.csv", "packet_loss_alerts_2026-11-01.csv",
                 "packet_loss_2026-12-01.csv", "my_notes_2026-11-01.csv", "packet_loss_x.csv"]:
        (tmp_path / name).write_text("x")
    lg = DailyCsvLogger(str(tmp_path), retention_days=7)
    lg.start()
    lg.log_sample(ts_of(2026, 12, 4), "h", "ICMP", 1.0)
    lg.stop()
    left = sorted(os.listdir(tmp_path))
    assert left == ["my_notes_2026-11-01.csv", "packet_loss_2026-12-01.csv",
                    "packet_loss_2026-12-04.csv", "packet_loss_x.csv"]


def test_write_error_is_reported_and_recovers(tmp_path):
    blocker = tmp_path / "logs"
    blocker.write_text("not a directory")  # ディレクトリを作れない状態
    lg = DailyCsvLogger(str(blocker))
    lg.start()
    lg.log_sample(ts_of(2026, 12, 4), "h", "ICMP", 1.0)
    end = time.time() + 3
    while time.time() < end and lg.last_error is None:
        time.sleep(0.02)
    assert lg.last_error and lg.dropped == 1
    blocker.unlink()  # 復旧
    lg.log_sample(ts_of(2026, 12, 4), "h", "ICMP", 2.0)
    lg.stop()
    assert lg.last_error is None
    assert len(read_rows(blocker / "packet_loss_2026-12-04.csv")) == 2


def test_queue_full_drops_instead_of_blocking(tmp_path):
    lg = DailyCsvLogger(str(tmp_path), max_queue=2)  # start しない＝誰も消費しない
    for _ in range(5):
        lg.log_sample(time.time(), "h", "ICMP", 1.0)
    assert lg.dropped == 3
