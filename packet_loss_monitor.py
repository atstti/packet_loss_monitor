#!/usr/bin/env python3
"""
Packet Loss Monitor - パケットロス測定デスクトップアプリ

標準ライブラリのみで動作します（Python 3.9+、Tkinter 同梱版）。

測定方式
  ICMP : OS標準の ping コマンドを1回ずつ実行（Windows / macOS / Linux 対応）
  TCP  : 指定ポートへの接続時間を測定（管理者権限不要、ICMPが遮断された環境向け）

ターゲット指定例
  8.8.8.8            -> ICMP
  example.com        -> ICMP
  example.com:443    -> TCP モード選択時はポート指定が有効
"""

import csv
import os
import platform
import queue
import re
import socket
import subprocess
import threading
import time
from collections import deque
from datetime import datetime

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except ImportError:  # コア部分だけテストできるようにする
    tk = None

IS_WINDOWS = platform.system() == "Windows"
IS_MAC = platform.system() == "Darwin"

HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.\-:_\[\]]*[A-Za-z0-9\]])?$")
RTT_RE = re.compile(r"(?:time|時間)\s*([=<])\s*([\d.,]+)\s*ms", re.IGNORECASE)


# --------------------------------------------------------------------------
# 測定コア
# --------------------------------------------------------------------------
def valid_host(host: str) -> bool:
    """先頭が '-' のホストはコマンドオプションと誤認されるため拒否する。"""
    return bool(host) and len(host) <= 253 and bool(HOST_RE.match(host))


def ping_once(host: str, timeout_ms: int):
    """ICMP ping を1回実行して RTT(ms) を返す。失敗時は None。"""
    if IS_WINDOWS:
        cmd = ["ping", "-n", "1", "-w", str(timeout_ms), host]
    elif IS_MAC:
        cmd = ["ping", "-c", "1", "-W", str(timeout_ms), host]
    else:
        cmd = ["ping", "-c", "1", "-W", str(max(1, round(timeout_ms / 1000))), host]

    kwargs = {}
    if IS_WINDOWS:
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        out = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout_ms / 1000 + 3,
            **kwargs,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return None

    text = out.stdout.decode(errors="ignore")
    m = RTT_RE.search(text)
    if not m:
        # 日本語Windowsなどで文字コードが違う場合の保険
        text = out.stdout.decode("cp932", errors="ignore")
        m = RTT_RE.search(text)
    if not m:
        return None
    # Windows は TTL= を含む行のみ成功。「宛先に到達できません」は time= を含まない
    val = float(m.group(2).replace(",", "."))
    return 0.5 if m.group(1) == "<" and val <= 1 else val


def tcp_once(host: str, port: int, timeout_ms: int):
    """TCP接続の所要時間(ms)。失敗時は None。"""
    start = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout_ms / 1000):
            pass
    except OSError:
        return None
    return (time.perf_counter() - start) * 1000


class Stats:
    """1ターゲット分の統計。スレッドからの更新とUIからの参照を Lock で保護。"""

    def __init__(self, window: int = 100):
        self.lock = threading.Lock()
        self.window = window
        self.reset()

    def reset(self):
        with self.lock:
            self.sent = 0
            self.lost = 0
            self.history = []  # (time, rtt or None)
            self.recent = deque(maxlen=self.window)  # 直近N回の成否
            self.rtt_sum = 0.0
            self.rtt_min = None
            self.rtt_max = None
            self.last_rtt = None
            self.jitter_sum = 0.0
            self.jitter_n = 0
            self._prev_rtt = None
            self.consecutive_lost = 0
            self.max_consecutive_lost = 0

    def set_window(self, window: int):
        with self.lock:
            self.window = window
            self.recent = deque(list(self.recent)[-window:], maxlen=window)

    def add(self, rtt):
        with self.lock:
            self.sent += 1
            self.history.append((time.time(), rtt))
            if len(self.history) > 20000:
                del self.history[:5000]
            self.recent.append(rtt is not None)
            if rtt is None:
                self.lost += 1
                self.consecutive_lost += 1
                self.max_consecutive_lost = max(self.max_consecutive_lost, self.consecutive_lost)
                self.last_rtt = None
            else:
                self.consecutive_lost = 0
                self.rtt_sum += rtt
                self.rtt_min = rtt if self.rtt_min is None else min(self.rtt_min, rtt)
                self.rtt_max = rtt if self.rtt_max is None else max(self.rtt_max, rtt)
                if self._prev_rtt is not None:
                    self.jitter_sum += abs(rtt - self._prev_rtt)
                    self.jitter_n += 1
                self._prev_rtt = rtt
                self.last_rtt = rtt

    def snapshot(self):
        with self.lock:
            ok = self.sent - self.lost
            recent_n = len(self.recent)
            recent_lost = recent_n - sum(self.recent)
            return {
                "sent": self.sent,
                "lost": self.lost,
                "loss": (self.lost / self.sent * 100) if self.sent else 0.0,
                "recent_loss": (recent_lost / recent_n * 100) if recent_n else 0.0,
                "avg": (self.rtt_sum / ok) if ok else None,
                "min": self.rtt_min,
                "max": self.rtt_max,
                "last": self.last_rtt,
                "jitter": (self.jitter_sum / self.jitter_n) if self.jitter_n else None,
                "max_burst": self.max_consecutive_lost,
            }

    def history_copy(self, n=None):
        with self.lock:
            return list(self.history[-n:]) if n else list(self.history)


class Target:
    """測定対象 + 専用ワーカースレッド。"""

    def __init__(self, host, mode="ICMP", port=443):
        self.host = host
        self.mode = mode
        self.port = port
        self.stats = Stats()
        self._stop = threading.Event()
        self._thread = None

    @property
    def label(self):
        return f"{self.host}:{self.port}" if self.mode == "TCP" else self.host

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self, interval_s, timeout_ms, on_result=None):
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, args=(interval_s, timeout_ms, on_result), daemon=True
        )
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _run(self, interval_s, timeout_ms, on_result):
        next_t = time.perf_counter()
        while not self._stop.is_set():
            if self.mode == "TCP":
                rtt = tcp_once(self.host, self.port, timeout_ms)
            else:
                rtt = ping_once(self.host, timeout_ms)
            if self._stop.is_set():
                break
            self.stats.add(rtt)
            if on_result:
                on_result(self, rtt)
            next_t += interval_s
            wait = next_t - time.perf_counter()
            if wait < 0:  # 遅れた場合は基準を引き直す
                next_t = time.perf_counter()
            else:
                self._stop.wait(wait)


def export_csv(path, targets):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["timestamp", "target", "mode", "status", "rtt_ms"])
        rows = []
        for t in targets:
            for ts, rtt in t.stats.history_copy():
                rows.append((ts, t, rtt))
        rows.sort(key=lambda r: r[0])
        for ts, t, rtt in rows:
            w.writerow([
                datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                t.label,
                t.mode,
                "OK" if rtt is not None else "LOSS",
                f"{rtt:.2f}" if rtt is not None else "",
            ])


def parse_target(text, mode, default_port):
    """入力文字列 -> (host, port)。不正なら ValueError。"""
    text = text.strip()
    host, port = text, default_port
    if mode == "TCP" and text.count(":") == 1:
        host, p = text.rsplit(":", 1)
        if not p.isdigit() or not (1 <= int(p) <= 65535):
            raise ValueError("ポート番号が不正です")
        port = int(p)
    if not valid_host(host):
        raise ValueError("ホスト名／IPアドレスが不正です")
    return host, port


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------
COLORS = {
    "bg": "#f6f7f9",
    "panel": "#ffffff",
    "line": "#2563eb",
    "grid": "#e5e7eb",
    "loss": "#dc2626",
    "text": "#111827",
    "sub": "#6b7280",
    "ok": "#16a34a",
    "warn": "#d97706",
}


class App:
    def __init__(self, root):
        self.root = root
        root.title("Packet Loss Monitor")
        root.geometry("1000x680")
        root.minsize(820, 560)
        root.configure(bg=COLORS["bg"])

        self.targets = []
        self.q = queue.Queue()
        self.running = False
        self.graph_span = tk.IntVar(value=120)

        self._build_ui()
        self._add_target_obj("8.8.8.8", "ICMP", 443)
        self._add_target_obj("1.1.1.1", "ICMP", 443)
        self._refresh()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(500, self._tick)

    # ---- UI構築 ----
    def _build_ui(self):
        style = ttk.Style()
        style.configure("Treeview", rowheight=26)

        top = ttk.Frame(self.root, padding=10)
        top.pack(fill="x")

        ttk.Label(top, text="ターゲット").grid(row=0, column=0, sticky="w")
        self.host_var = tk.StringVar()
        entry = ttk.Entry(top, textvariable=self.host_var, width=28)
        entry.grid(row=0, column=1, padx=6)
        entry.bind("<Return>", lambda e: self.add_target())

        self.mode_var = tk.StringVar(value="ICMP")
        mode_cb = ttk.Combobox(top, textvariable=self.mode_var, values=["ICMP", "TCP"],
                               width=6, state="readonly")
        mode_cb.grid(row=0, column=2)

        ttk.Label(top, text="ポート").grid(row=0, column=3, padx=(10, 2))
        self.port_var = tk.StringVar(value="443")
        ttk.Entry(top, textvariable=self.port_var, width=6).grid(row=0, column=4)

        ttk.Button(top, text="追加", command=self.add_target).grid(row=0, column=5, padx=8)
        ttk.Button(top, text="選択を削除", command=self.remove_target).grid(row=0, column=6)

        ttk.Label(top, text="間隔(秒)").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.interval_var = tk.StringVar(value="1.0")
        ttk.Spinbox(top, from_=0.2, to=60, increment=0.5, textvariable=self.interval_var,
                    width=7).grid(row=1, column=1, sticky="w", padx=6, pady=(8, 0))

        ttk.Label(top, text="タイムアウト(ms)").grid(row=1, column=2, columnspan=2, sticky="e", pady=(8, 0))
        self.timeout_var = tk.StringVar(value="1000")
        ttk.Spinbox(top, from_=100, to=10000, increment=100, textvariable=self.timeout_var,
                    width=7).grid(row=1, column=4, pady=(8, 0))

        ttk.Label(top, text="直近N回").grid(row=1, column=5, sticky="e", pady=(8, 0))
        self.window_var = tk.StringVar(value="100")
        ttk.Spinbox(top, from_=10, to=5000, increment=10, textvariable=self.window_var,
                    width=7).grid(row=1, column=6, pady=(8, 0))

        ctrl = ttk.Frame(self.root, padding=(10, 0))
        ctrl.pack(fill="x")
        self.start_btn = ttk.Button(ctrl, text="▶ 測定開始", command=self.toggle)
        self.start_btn.pack(side="left")
        ttk.Button(ctrl, text="統計リセット", command=self.reset_stats).pack(side="left", padx=6)
        ttk.Button(ctrl, text="CSV保存", command=self.save_csv).pack(side="left")
        self.status_var = tk.StringVar(value="停止中")
        ttk.Label(ctrl, textvariable=self.status_var, foreground=COLORS["sub"]).pack(side="right")

        cols = ("target", "mode", "state", "sent", "lost", "loss", "recent", "last", "avg", "minmax", "jitter", "burst")
        heads = ("ターゲット", "方式", "状態", "送信", "損失", "損失率", "直近損失率", "最新(ms)",
                 "平均(ms)", "最小/最大", "ジッター", "最大連続")
        widths = (170, 50, 55, 55, 55, 70, 90, 70, 70, 100, 70, 70)
        self.tree = ttk.Treeview(self.root, columns=cols, show="headings", height=6, selectmode="browse")
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, anchor="w" if c == "target" else "center")
        self.tree.tag_configure("bad", foreground=COLORS["loss"])
        self.tree.tag_configure("warn", foreground=COLORS["warn"])
        self.tree.pack(fill="x", padx=10, pady=10)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._draw_graph())

        gbar = ttk.Frame(self.root, padding=(10, 0))
        gbar.pack(fill="x")
        self.graph_title = tk.StringVar(value="（ターゲットを選択するとグラフが表示されます）")
        ttk.Label(gbar, textvariable=self.graph_title).pack(side="left")
        for label, n in (("60", 60), ("120", 120), ("300", 300), ("600", 600)):
            ttk.Radiobutton(gbar, text=f"{label}回", value=n, variable=self.graph_span,
                            command=self._draw_graph).pack(side="right")
        ttk.Label(gbar, text="表示範囲:").pack(side="right", padx=(0, 4))

        self.canvas = tk.Canvas(self.root, bg=COLORS["panel"], highlightthickness=1,
                                highlightbackground=COLORS["grid"])
        self.canvas.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        self.canvas.bind("<Configure>", lambda e: self._draw_graph())

    # ---- ターゲット操作 ----
    def _add_target_obj(self, host, mode, port):
        t = Target(host, mode, port)
        t.stats.set_window(self._int(self.window_var, 100, 10, 5000))
        self.targets.append(t)
        self.tree.insert("", "end", iid=str(id(t)), values=(t.label, t.mode, "-", 0, 0, "-", "-", "-", "-", "-", "-", 0))
        if self.running:
            self._start_target(t)
        return t

    def add_target(self):
        text = self.host_var.get()
        mode = self.mode_var.get()
        try:
            default_port = int(self.port_var.get())
            if not 1 <= default_port <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror("入力エラー", "ポート番号は 1〜65535 で入力してください")
            return
        try:
            host, port = parse_target(text, mode, default_port)
        except ValueError as e:
            messagebox.showerror("入力エラー", str(e))
            return
        if any(t.host == host and t.mode == mode and (mode == "ICMP" or t.port == port) for t in self.targets):
            messagebox.showinfo("重複", "同じターゲットが既に登録されています")
            return
        self._add_target_obj(host, mode, port)
        self.host_var.set("")

    def remove_target(self):
        sel = self.tree.selection()
        if not sel:
            return
        for t in list(self.targets):
            if str(id(t)) == sel[0]:
                t.stop()
                self.targets.remove(t)
        self.tree.delete(sel[0])
        self._draw_graph()

    # ---- 測定制御 ----
    def _int(self, var, default, lo, hi):
        try:
            return max(lo, min(hi, int(float(var.get()))))
        except ValueError:
            return default

    def _start_target(self, t):
        try:
            interval = max(0.2, float(self.interval_var.get()))
        except ValueError:
            interval = 1.0
        timeout = self._int(self.timeout_var, 1000, 100, 10000)
        t.stats.set_window(self._int(self.window_var, 100, 10, 5000))
        t.start(interval, timeout)

    def toggle(self):
        if self.running:
            for t in self.targets:
                t.stop()
            self.running = False
            self.start_btn.config(text="▶ 測定開始")
            self.status_var.set("停止中")
        else:
            if not self.targets:
                messagebox.showinfo("ターゲットなし", "測定対象を追加してください")
                return
            for t in self.targets:
                self._start_target(t)
            self.running = True
            self.start_btn.config(text="■ 停止")
            self.status_var.set("測定中…")

    def reset_stats(self):
        for t in self.targets:
            t.stats.reset()
        self._refresh()
        self._draw_graph()

    def save_csv(self):
        if not any(t.stats.sent for t in self.targets):
            messagebox.showinfo("データなし", "保存できる測定データがありません")
            return
        default = datetime.now().strftime("packet_loss_%Y%m%d_%H%M%S.csv")
        path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile=default,
                                            filetypes=[("CSV", "*.csv")])
        if not path:
            return
        try:
            export_csv(path, self.targets)
            self.status_var.set(f"保存しました: {os.path.basename(path)}")
        except OSError as e:
            messagebox.showerror("保存エラー", str(e))

    # ---- 表示更新 ----
    def _tick(self):
        self._refresh()
        self._draw_graph()
        self.root.after(500, self._tick)

    def _refresh(self):
        for t in self.targets:
            s = t.stats.snapshot()
            f = lambda v: "-" if v is None else f"{v:.1f}"
            if not s["sent"]:
                state = "-"
            elif t.stats.history_copy(1)[0][1] is None:
                state = "LOSS"
            else:
                state = "OK"
            tag = ()
            if s["recent_loss"] >= 5:
                tag = ("bad",)
            elif s["recent_loss"] > 0:
                tag = ("warn",)
            if self.tree.exists(str(id(t))):
                self.tree.item(str(id(t)), tags=tag, values=(
                    t.label, t.mode, state, s["sent"], s["lost"],
                    f"{s['loss']:.1f}%", f"{s['recent_loss']:.1f}%",
                    f(s["last"]), f(s["avg"]),
                    f"{f(s['min'])} / {f(s['max'])}", f(s["jitter"]), s["max_burst"],
                ))

    def _selected_target(self):
        sel = self.tree.selection()
        if not sel:
            return self.targets[0] if self.targets else None
        for t in self.targets:
            if str(id(t)) == sel[0]:
                return t
        return None

    def _draw_graph(self):
        c = self.canvas
        c.delete("all")
        t = self._selected_target()
        w, h = c.winfo_width(), c.winfo_height()
        if w < 100 or h < 80:
            return
        if t is None:
            self.graph_title.set("（ターゲットを追加してください）")
            return
        n = self.graph_span.get()
        data = t.stats.history_copy(n)
        s = t.stats.snapshot()
        self.graph_title.set(f"{t.label}  レイテンシ推移（赤線＝パケットロス） 直近損失率 {s['recent_loss']:.1f}%")

        ml, mr, mt, mb = 50, 15, 12, 24
        pw, ph = w - ml - mr, h - mt - mb
        rtts = [r for _, r in data if r is not None]
        ymax = max(rtts) * 1.15 if rtts else 100
        ymax = max(ymax, 10)

        # グリッド
        for i in range(5):
            y = mt + ph * i / 4
            c.create_line(ml, y, w - mr, y, fill=COLORS["grid"])
            c.create_text(ml - 6, y, text=f"{ymax * (1 - i / 4):.0f}", anchor="e",
                          fill=COLORS["sub"], font=("TkDefaultFont", 8))
        c.create_text(12, mt + ph / 2, text="ms", fill=COLORS["sub"], font=("TkDefaultFont", 8))

        if not data:
            return
        step = pw / max(n - 1, 1)
        x0 = ml + pw - step * (len(data) - 1)  # 右詰めで新しいデータが右端
        pts, seg = [], []
        for i, (_, r) in enumerate(data):
            x = x0 + step * i
            if r is None:
                if len(seg) >= 4:
                    pts.append(seg)
                seg = []
                c.create_line(x, mt, x, mt + ph, fill=COLORS["loss"], width=2)
            else:
                y = mt + ph * (1 - r / ymax)
                seg.extend((x, y))
        if len(seg) >= 4:
            pts.append(seg)
        for sg in pts:
            c.create_line(*sg, fill=COLORS["line"], width=2)
        # 孤立点
        for i, (_, r) in enumerate(data):
            if r is None:
                continue
            prev_ok = i > 0 and data[i - 1][1] is not None
            next_ok = i + 1 < len(data) and data[i + 1][1] is not None
            if not prev_ok and not next_ok:
                x = x0 + step * i
                y = mt + ph * (1 - r / ymax)
                c.create_oval(x - 2, y - 2, x + 2, y + 2, fill=COLORS["line"], outline="")

    def _on_close(self):
        for t in self.targets:
            t.stop()
        self.root.destroy()


def main():
    if tk is None:
        raise SystemExit(
            "Tkinter が見つかりません。\n"
            "  Debian/Ubuntu: sudo apt install python3-tk\n"
            "  macOS(Homebrew): brew install python-tk"
        )
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
