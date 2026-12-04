"""Tkinter GUI。測定は plmon.core のワーカースレッドが行い、UI は 500ms ごとに統計を読むだけ。"""

import os
import threading
from datetime import datetime

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import core
from .csvlog import export_csv
from .graph import format_tick, nice_ticks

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
TICK_MS = 500


class App:
    def __init__(self, root):
        self.root = root
        root.title("Packet Loss Monitor")
        root.geometry("1000x680")
        root.minsize(820, 560)
        root.configure(bg=COLORS["bg"])

        self.targets = []
        self.running = False
        self._after_ids = {}
        self.graph_span = tk.IntVar(value=120)

        self._build_ui()
        self._add_target_obj("8.8.8.8", "ICMP", 443)
        self._add_target_obj("1.1.1.1", "ICMP", 443)
        self._refresh()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(TICK_MS, self._tick)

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
        ttk.Combobox(top, textvariable=self.mode_var, values=core.MODES,
                     width=6, state="readonly").grid(row=0, column=2)

        ttk.Label(top, text="ポート").grid(row=0, column=3, padx=(10, 2))
        self.port_var = tk.StringVar(value="443")
        ttk.Entry(top, textvariable=self.port_var, width=6).grid(row=0, column=4)

        ttk.Button(top, text="追加", command=self.add_target).grid(row=0, column=5, padx=8)
        ttk.Button(top, text="選択を削除", command=self.remove_target).grid(row=0, column=6)

        ttk.Label(top, text="間隔(秒)").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.interval_var = tk.StringVar(value="1.0")
        ttk.Spinbox(top, from_=0.2, to=60, increment=0.1, textvariable=self.interval_var,
                    width=7).grid(row=1, column=1, sticky="w", padx=6, pady=(8, 0))

        ttk.Label(top, text="タイムアウト(ms)").grid(row=1, column=2, columnspan=2, sticky="e", pady=(8, 0))
        self.timeout_var = tk.StringVar(value="1000")
        ttk.Spinbox(top, from_=100, to=10000, increment=100, textvariable=self.timeout_var,
                    width=7).grid(row=1, column=4, pady=(8, 0))

        ttk.Label(top, text="直近N回").grid(row=1, column=5, sticky="e", pady=(8, 0))
        self.window_var = tk.StringVar(value="100")
        ttk.Spinbox(top, from_=10, to=5000, increment=10, textvariable=self.window_var,
                    width=7).grid(row=1, column=6, pady=(8, 0))
        # 測定中の設定変更を反映
        for var in (self.interval_var, self.timeout_var):
            var.trace_add("write", lambda *a: self._debounce("probe", self._apply_probe_settings))
        self.window_var.trace_add("write", lambda *a: self._apply_window())

        ctrl = ttk.Frame(self.root, padding=(10, 0))
        ctrl.pack(fill="x")
        self.start_btn = ttk.Button(ctrl, text="▶ 測定開始", command=self.toggle)
        self.start_btn.pack(side="left")
        ttk.Button(ctrl, text="統計リセット", command=self.reset_stats).pack(side="left", padx=6)
        ttk.Button(ctrl, text="CSV保存", command=self.save_csv).pack(side="left")
        self.status_var = tk.StringVar(value="停止中")
        ttk.Label(ctrl, textvariable=self.status_var, foreground=COLORS["sub"]).pack(side="right")

        cols = ("target", "mode", "state", "sent", "lost", "loss", "recent", "last", "avg",
                "minmax", "jitter", "burst")
        heads = ("ターゲット", "方式", "状態", "送信", "損失", "損失率", "直近損失率", "最新(ms)",
                 "平均(ms)", "最小/最大", "ジッター", "最大連続")
        widths = (170, 50, 55, 55, 55, 70, 90, 70, 70, 100, 70, 70)
        self.tree = ttk.Treeview(self.root, columns=cols, show="headings", height=6,
                                 selectmode="browse")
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
        for n in (600, 300, 120, 60):  # side=right で並べるので逆順に pack → 画面上は昇順
            ttk.Radiobutton(gbar, text=f"{n}回", value=n, variable=self.graph_span,
                            command=self._draw_graph).pack(side="right")
        ttk.Label(gbar, text="表示範囲:").pack(side="right", padx=(0, 4))

        self.canvas = tk.Canvas(self.root, bg=COLORS["panel"], highlightthickness=1,
                                highlightbackground=COLORS["grid"])
        self.canvas.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        self.canvas.bind("<Configure>", lambda e: self._draw_graph())

    # ---- 入力値 ----
    @staticmethod
    def _num(var, default, lo, hi, cast=float):
        try:
            v = float(var.get())
            if v != v or v in (float("inf"), float("-inf")):
                return default
            return cast(max(lo, min(hi, v)))
        except (ValueError, TypeError, tk.TclError):
            return default

    def _interval(self):
        return self._num(self.interval_var, 1.0, core.MIN_INTERVAL, core.MAX_INTERVAL)

    def _timeout(self):
        return self._num(self.timeout_var, 1000, core.MIN_TIMEOUT, core.MAX_TIMEOUT, int)

    def _window(self):
        return self._num(self.window_var, 100, 10, 5000, int)

    def _debounce(self, key, func, ms=600):
        """入力途中の値で何度も再始動しないよう、入力が止まってから反映する。"""
        if key in self._after_ids:
            self.root.after_cancel(self._after_ids[key])
        self._after_ids[key] = self.root.after(ms, func)

    def _apply_probe_settings(self):
        for t in self.targets:
            if (t.interval, t.timeout_ms) != (self._interval(), self._timeout()):
                t.update_settings(self._interval(), self._timeout())

    def _apply_window(self):
        for t in self.targets:
            t.stats.set_window(self._window())

    # ---- ターゲット操作 ----
    def _add_target_obj(self, host, mode, port):
        t = core.Target(host, mode, port, self._interval(), self._timeout(), self._window())
        self.targets.append(t)
        self.tree.insert("", "end", iid=t.id,
                         values=(t.label, t.mode, "-", 0, 0, "-", "-", "-", "-", "-", "-", 0))
        if self.running:
            t.start()
        return t

    def add_target(self):
        try:
            mode = self.mode_var.get()
            port = core.parse_port(self.port_var.get())
            host, port = core.parse_target(self.host_var.get(), mode, port)
        except ValueError as e:
            messagebox.showerror("入力エラー", str(e))
            return
        if any(t.same_endpoint(host, mode, port) for t in self.targets):
            messagebox.showinfo("重複", "同じターゲットが既に登録されています")
            return
        self._add_target_obj(host, mode, port)
        self.host_var.set("")

    def _target_by_id(self, tid):
        return next((t for t in self.targets if t.id == tid), None)

    def remove_target(self):
        sel = self.tree.selection()
        if not sel:
            return
        t = self._target_by_id(sel[0])
        if t:
            t.stop()
            self.targets.remove(t)
        self.tree.delete(sel[0])
        self._draw_graph()

    # ---- 測定制御 ----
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
                t.start()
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
        targets = list(self.targets)
        self.status_var.set("保存中…")

        def work():  # 大量データの書き出しで UI を止めない
            try:
                n = export_csv(path, targets)
                msg, err = f"保存しました: {os.path.basename(path)}（{n}件）", None
            except OSError as e:
                msg, err = "保存に失敗しました", str(e)
            self.root.after(0, lambda: self._save_done(msg, err))

        threading.Thread(target=work, daemon=True).start()

    def _save_done(self, msg, err):
        self.status_var.set(msg)
        if err:
            messagebox.showerror("保存エラー", err)

    # ---- 表示更新 ----
    def _tick(self):
        self._refresh()
        self._draw_graph()
        self.root.after(TICK_MS, self._tick)

    def _refresh(self):
        f = lambda v: "-" if v is None else f"{v:.1f}"
        for t in self.targets:
            s = t.stats.snapshot()
            state = {None: "-", True: "OK", False: "LOSS"}[s["last_ok"]]
            tag = ()
            if s["recent_loss"] >= 5:
                tag = ("bad",)
            elif s["recent_loss"] > 0:
                tag = ("warn",)
            if self.tree.exists(t.id):
                self.tree.item(t.id, tags=tag, values=(
                    t.label, t.mode, state, s["sent"], s["lost"],
                    f"{s['loss']:.1f}%", f"{s['recent_loss']:.1f}%",
                    f(s["last"]), f(s["avg"]),
                    f"{f(s['min'])} / {f(s['max'])}", f(s["jitter"]), s["max_burst"],
                ))

    def _selected_target(self):
        sel = self.tree.selection()
        if not sel:
            return self.targets[0] if self.targets else None
        return self._target_by_id(sel[0])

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
        self.graph_title.set(
            f"{t.label}  レイテンシ推移（赤線＝パケットロス） 直近損失率 {s['recent_loss']:.1f}%")

        ml, mr, mt, mb = 56, 15, 12, 24
        pw, ph = w - ml - mr, h - mt - mb
        rtts = [r for _, r in data if r is not None]
        ymax, ystep = nice_ticks(max(rtts) * 1.1 if rtts else 10)

        # グリッド（見やすい刻みで）
        nlines = int(round(ymax / ystep))
        for i in range(nlines + 1):
            v = ystep * i
            y = mt + ph * (1 - v / ymax)
            c.create_line(ml, y, w - mr, y, fill=COLORS["grid"])
            c.create_text(ml - 6, y, text=format_tick(v, ystep), anchor="e",
                          fill=COLORS["sub"], font=("TkDefaultFont", 8))
        c.create_text(12, mt + ph / 2, text="ms", fill=COLORS["sub"], font=("TkDefaultFont", 8))

        if not data:
            return
        step = pw / max(n - 1, 1)
        x0 = ml + pw - step * (len(data) - 1)  # 右詰めで新しいデータが右端
        segs, seg = [], []
        for i, (_, r) in enumerate(data):
            x = x0 + step * i
            if r is None:
                if seg:
                    segs.append(seg)
                seg = []
                c.create_line(x, mt, x, mt + ph, fill=COLORS["loss"], width=2)
            else:
                seg.append((x, mt + ph * (1 - r / ymax)))
        if seg:
            segs.append(seg)
        for sg in segs:
            if len(sg) >= 2:
                c.create_line(*[v for p in sg for v in p], fill=COLORS["line"], width=2)
            else:  # 前後がロスの孤立点
                x, y = sg[0]
                c.create_oval(x - 2, y - 2, x + 2, y + 2, fill=COLORS["line"], outline="")

    def _on_close(self):
        for t in self.targets:
            t.stop()
        self.root.destroy()


def enable_windows_dpi_awareness():
    """高DPIの Windows で文字がぼやけないようにする。"""
    if core.IS_WINDOWS:
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def main():
    enable_windows_dpi_awareness()
    root = tk.Tk()
    App(root)
    root.mainloop()
