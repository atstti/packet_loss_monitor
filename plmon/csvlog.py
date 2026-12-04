"""CSV 出力（手動保存・日付ローテーションの自動ログ）。"""

import csv
import os
import queue
import re
import threading
from datetime import date, datetime, timedelta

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


# --------------------------------------------------------------------------
# 長時間測定向けの自動ログ（日付ごとにファイルを分ける）
# --------------------------------------------------------------------------
SAMPLE_HEADER = ["timestamp", "target", "mode", "status", "rtt_ms", "detail"]
ALERT_HEADER = ["timestamp", "target", "event", "recent_loss_pct", "threshold_pct"]
_KINDS = {"samples": ("", SAMPLE_HEADER), "alerts": ("_alerts", ALERT_HEADER)}


def default_log_dir():
    home = os.path.expanduser("~")
    docs = os.path.join(home, "Documents")
    base = docs if os.path.isdir(docs) else home
    return os.path.join(base, "PacketLossMonitor", "logs")


class DailyCsvLogger:
    """測定結果を日付別 CSV に追記する。書き込みは専用スレッドで行う。

    測定スレッド・UI スレッドは log() でキューに入れるだけ（ブロックしない）。
    """

    def __init__(self, directory, prefix="packet_loss", retention_days=0,
                 flush_interval=2.0, max_queue=200000):
        self.directory = directory
        self.prefix = prefix
        self.retention_days = int(retention_days or 0)
        self.flush_interval = flush_interval
        self._q = queue.Queue(maxsize=max_queue)
        self._thread = None
        self._files = {}  # kind -> (date, file, writer)
        self.rows_written = 0
        self.dropped = 0
        self.last_error = None
        self.current_path = None
        self._file_re = re.compile(
            re.escape(prefix) + r"(?:_alerts)?_(\d{4}-\d{2}-\d{2})\.csv$")

    # ---- 公開API ----
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="csv-logger", daemon=True)
        self._thread.start()

    def stop(self, timeout=3.0):
        """残りを書き出して終了。"""
        if self._thread and self._thread.is_alive():
            self._put(None)
            self._thread.join(timeout)

    def log_sample(self, ts, label, mode, rtt, detail=None):
        self._put(("samples", ts, [
            format_ts(ts), label, mode, "OK" if rtt is not None else "LOSS",
            f"{rtt:.2f}" if rtt is not None else "", detail or ""]))

    def log_alert(self, ts, label, event, loss, threshold):
        self._put(("alerts", ts, [format_ts(ts), label, event, f"{loss:.1f}", f"{threshold:g}"]))

    def path_for(self, kind, day):
        suffix = _KINDS[kind][0]
        return os.path.join(self.directory, f"{self.prefix}{suffix}_{day.isoformat()}.csv")

    # ---- 内部 ----
    def _put(self, item):
        try:
            self._q.put_nowait(item)
        except queue.Full:
            self.dropped += 1

    def _run(self):
        pending = False
        while True:
            try:
                item = self._q.get(timeout=self.flush_interval)
            except queue.Empty:
                if pending:
                    self._flush()
                    pending = False
                continue
            if item is None:
                self._drain()
                self._close_all()
                return
            self._write(item)
            pending = True

    def _drain(self):
        while True:
            try:
                item = self._q.get_nowait()
            except queue.Empty:
                return
            if item is not None:
                self._write(item)

    def _write(self, item):
        kind, ts, row = item
        day = datetime.fromtimestamp(ts).date()
        try:
            f, w = self._file_for(kind, day)
            w.writerow(row)
            self.rows_written += 1
            self.last_error = None
        except OSError as e:
            self.last_error = str(e)
            self.dropped += 1
            self._close(kind)  # 次回また開き直す（ドライブ復帰などに追従）

    def _file_for(self, kind, day):
        cur = self._files.get(kind)
        if cur and cur[0] == day:
            return cur[1], cur[2]
        self._close(kind)
        os.makedirs(self.directory, exist_ok=True)
        path = self.path_for(kind, day)
        is_new = not os.path.exists(path) or os.path.getsize(path) == 0
        f = open(path, "a", newline="", encoding="utf-8")
        w = csv.writer(f)
        if is_new:
            f.write("﻿")  # Excel 用 BOM は新規ファイルの先頭にだけ
            w.writerow(_KINDS[kind][1])
        self._files[kind] = (day, f, w)
        if kind == "samples":
            self.current_path = path
            self._cleanup(day)
        return f, w

    def _cleanup(self, today):
        if self.retention_days <= 0:
            return
        limit = today - timedelta(days=self.retention_days)
        try:
            names = os.listdir(self.directory)
        except OSError:
            return
        for name in names:
            m = self._file_re.fullmatch(name)
            if not m:
                continue
            try:
                d = date.fromisoformat(m.group(1))
            except ValueError:
                continue
            if d < limit:
                try:
                    os.remove(os.path.join(self.directory, name))
                except OSError:
                    pass

    def _flush(self):
        for _, f, _ in self._files.values():
            try:
                f.flush()
            except OSError as e:
                self.last_error = str(e)

    def _close(self, kind):
        cur = self._files.pop(kind, None)
        if cur:
            try:
                cur[1].close()
            except OSError:
                pass

    def _close_all(self):
        for kind in list(self._files):
            self._close(kind)
