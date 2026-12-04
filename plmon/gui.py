"""Tkinter GUI。測定は plmon.core のワーカースレッドが行い、UI は 500ms ごとに統計を読むだけ。"""

import os
import queue
import subprocess
import threading
from datetime import datetime

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import alerts, core
from .csvlog import DailyCsvLogger, default_log_dir, export_csv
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
    "alert_bg": "#fee2e2",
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
        self._ui_queue = queue.Queue()  # ワーカースレッド -> UI スレッドへの依頼
        self.alerts = alerts.AlertMonitor()
        self.logger = None  # DailyCsvLogger（自動ログ有効時）
        self.history_win = None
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

        # 自動ログ
        logf = ttk.Frame(self.root, padding=(10, 0, 10, 8))
        logf.pack(fill="x")
        ttk.Label(logf, text="自動ログ").pack(side="left", padx=(0, 8))
        self.log_enabled_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(logf, text="日付ごとにCSV保存", variable=self.log_enabled_var,
                        command=self._apply_logging).pack(side="left")
        self.log_dir_var = tk.StringVar(value=default_log_dir())
        ttk.Entry(logf, textvariable=self.log_dir_var, width=36,
                  state="readonly").pack(side="left", padx=6)
        ttk.Button(logf, text="参照…", command=self.choose_log_dir).pack(side="left")
        ttk.Button(logf, text="フォルダを開く", command=self.open_log_dir).pack(side="left", padx=4)
        ttk.Label(logf, text="保持日数").pack(side="left", padx=(8, 2))
        self.retention_var = tk.StringVar(value="0")
        ttk.Spinbox(logf, from_=0, to=3650, increment=1, textvariable=self.retention_var,
                    width=5).pack(side="left")
        ttk.Label(logf, text="(0=無期限)", foreground=COLORS["sub"]).pack(side="left", padx=2)
        self.retention_var.trace_add("write", lambda *a: self._apply_retention())

        ctrl = ttk.Frame(self.root, padding=(10, 0))
        ctrl.pack(fill="x")
        self.start_btn = ttk.Button(ctrl, text="▶ 測定開始", command=self.toggle)
        self.start_btn.pack(side="left")
        ttk.Button(ctrl, text="統計リセット", command=self.reset_stats).pack(side="left", padx=6)
        ttk.Button(ctrl, text="CSV保存", command=self.save_csv).pack(side="left")

        # ステータスバー（ウィンドウ最下部）
        sbar = ttk.Frame(self.root, padding=(10, 2))
        sbar.pack(side="bottom", fill="x")
        self.status_var = tk.StringVar(value="停止中")
        ttk.Label(sbar, textvariable=self.status_var, foreground=COLORS["sub"]).pack(side="left")
        self.log_status_var = tk.StringVar()
        self.log_status_label = ttk.Label(sbar, textvariable=self.log_status_var,
                                          foreground=COLORS["sub"])
        self.log_status_label.pack(side="right")

        ttk.Separator(ctrl, orient="vertical").pack(side="left", fill="y", padx=10)
        ttk.Label(ctrl, text="アラート: 直近損失率").pack(side="left")
        self.threshold_var = tk.StringVar(value="5")
        ttk.Spinbox(ctrl, from_=0.1, to=100, increment=1, textvariable=self.threshold_var,
                    width=5).pack(side="left", padx=2)
        ttk.Label(ctrl, text="% 以上").pack(side="left")
        self.notify_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(ctrl, text="デスクトップ通知", variable=self.notify_var).pack(side="left", padx=(8, 0))
        self.sound_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(ctrl, text="音", variable=self.sound_var).pack(side="left", padx=(4, 0))
        self.history_btn = ttk.Button(ctrl, text="アラート履歴", command=self.show_alert_history)
        self.history_btn.pack(side="left", padx=6)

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
        self.tree.tag_configure("alert", foreground=COLORS["loss"], background=COLORS["alert_bg"])

        # アラート中だけ表示するバナー
        self.banner = tk.Frame(self.root, bg=COLORS["alert_bg"], highlightthickness=1,
                               highlightbackground=COLORS["loss"])
        self.banner_var = tk.StringVar()
        tk.Label(self.banner, textvariable=self.banner_var, bg=COLORS["alert_bg"],
                 fg=COLORS["loss"], anchor="w", justify="left",
                 font=("TkDefaultFont", 10, "bold")).pack(side="left", fill="x", expand=True,
                                                          padx=8, pady=4)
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
        self.canvas.pack(fill="both", expand=True, padx=10, pady=(4, 4))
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

    def _threshold(self):
        return self._num(self.threshold_var, 5.0, 0.1, 100.0)

    def _retention(self):
        return self._num(self.retention_var, 0, 0, 3650, int)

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
            t.start(self._on_result)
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
            self.alerts.forget(t.id)
        self.tree.delete(sel[0])
        self._update_banner()
        self._draw_graph()

    # ---- 測定制御 ----
    def toggle(self):
        if self.running:
            for t in self.targets:
                t.stop()
            self.running = False
            self.alerts.clear()
            self._update_banner()
            self.start_btn.config(text="▶ 測定開始")
            self.status_var.set("停止中")
        else:
            if not self.targets:
                messagebox.showinfo("ターゲットなし", "測定対象を追加してください")
                return
            for t in self.targets:
                t.start(self._on_result)
            self.running = True
            self.start_btn.config(text="■ 停止")
            self.status_var.set("測定中…")

    def reset_stats(self):
        for t in self.targets:
            t.stats.reset()
        self.alerts.clear()
        self._update_banner()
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
            self._ui_queue.put(lambda: self._save_done(msg, err))

        threading.Thread(target=work, daemon=True).start()

    def _save_done(self, msg, err):
        self.status_var.set(msg)
        if err:
            messagebox.showerror("保存エラー", err)

    # ---- 自動ログ ----
    def _on_result(self, target, ts, res):
        """ワーカースレッドから呼ばれる。キューに積むだけ。"""
        lg = self.logger
        if lg is not None:
            lg.log_sample(ts, target.label, target.mode, res.rtt, res.error)

    def _apply_logging(self):
        old = self.logger
        if self.log_enabled_var.get():
            if old is not None and old.directory == self.log_dir_var.get():
                return
            lg = DailyCsvLogger(self.log_dir_var.get(), retention_days=self._retention())
            lg.start()
            self.logger = lg
        else:
            self.logger = None
        if old is not None:  # 残りの書き出しを待つので UI スレッドでは join しない
            threading.Thread(target=old.stop, daemon=True).start()
        self._update_log_status()

    def _apply_retention(self):
        if self.logger is not None:
            self.logger.retention_days = self._retention()

    def choose_log_dir(self):
        path = filedialog.askdirectory(initialdir=self.log_dir_var.get(), mustexist=False,
                                       title="ログの保存先フォルダ")
        if path:
            self.log_dir_var.set(os.path.normpath(path))
            if self.log_enabled_var.get():
                self._apply_logging()

    def open_log_dir(self):
        path = self.log_dir_var.get()
        try:
            os.makedirs(path, exist_ok=True)
            if core.IS_WINDOWS:
                os.startfile(path)  # noqa: S606 (フォルダを開くだけ)
            else:
                subprocess.Popen(["open" if core.IS_MAC else "xdg-open", path],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            messagebox.showerror("フォルダを開けません", str(e))

    def _update_log_status(self):
        lg = self.logger
        if lg is None:
            self.log_status_var.set("自動ログ: オフ")
            self.log_status_label.config(foreground=COLORS["sub"])
        elif lg.last_error:
            self.log_status_var.set(f"ログ書き込みエラー: {lg.last_error}")
            self.log_status_label.config(foreground=COLORS["loss"])
        else:
            name = os.path.basename(lg.current_path) if lg.current_path else "（待機中）"
            extra = f"  欠落 {lg.dropped}件" if lg.dropped else ""
            self.log_status_var.set(f"自動ログ: {name}  {lg.rows_written}行{extra}")
            self.log_status_label.config(foreground=COLORS["warn"] if lg.dropped else COLORS["sub"])

    # ---- 表示更新 ----
    def _tick(self):
        self._drain_ui_queue()
        snaps = self._refresh()
        self._check_alerts(snaps)
        self._update_log_status()
        self._draw_graph()
        self.root.after(TICK_MS, self._tick)

    def _drain_ui_queue(self):
        while True:
            try:
                func = self._ui_queue.get_nowait()
            except queue.Empty:
                return
            func()

    # ---- アラート ----
    def _check_alerts(self, snaps):
        self.alerts.threshold = self._threshold()
        self.alerts.min_samples = min(10, self._window())
        if not self.running:
            return
        for t in self.targets:
            ev = self.alerts.evaluate(t.id, t.label, snaps[t.id])
            if ev:
                self._on_alert_event(ev)
        self._update_banner(snaps)

    def _on_alert_event(self, ev):
        title, msg = alerts.describe(ev)
        if self.logger is not None:
            self.logger.log_alert(ev.ts, ev.label, ev.kind, ev.loss, ev.threshold)
        self.status_var.set(f"{datetime.fromtimestamp(ev.ts):%H:%M:%S} {title}")
        if ev.kind == alerts.RAISED and self.sound_var.get():
            self.root.bell()
        if self.notify_var.get():
            def done(ok):
                if not ok:
                    self._ui_queue.put(lambda: self.status_var.set(
                        "デスクトップ通知を送れませんでした（画面上のアラートは有効です）"))
            alerts.send_notification(title, msg, on_done=done)
        self._refresh_history_window()

    def _update_banner(self, snaps=None):
        active = [t for t in self.targets if t.id in self.alerts.active]
        self.history_btn.config(text=f"アラート履歴 ({len(self.alerts.history)})")
        if not active:
            self.banner.pack_forget()
            return
        parts = []
        for t in active:
            loss = snaps[t.id]["recent_loss"] if snaps else self.alerts.active[t.id].loss
            since = datetime.fromtimestamp(self.alerts.active[t.id].ts).strftime("%H:%M:%S")
            parts.append(f"{t.label} {loss:.1f}%（{since}〜）")
        self.banner_var.set(f"⚠ パケットロス警告（しきい値 {self._threshold():g}%）:  " + "  /  ".join(parts))
        if not self.banner.winfo_ismapped():
            self.banner.pack(fill="x", padx=10, pady=(8, 0), before=self.tree)

    def show_alert_history(self):
        if self.history_win and self.history_win.winfo_exists():
            self.history_win.lift()
            return
        win = tk.Toplevel(self.root)
        win.title("アラート履歴")
        win.geometry("620x320")
        cols = ("time", "kind", "target", "loss", "threshold")
        tv = ttk.Treeview(win, columns=cols, show="headings")
        for c, h, w in zip(cols, ("時刻", "種別", "ターゲット", "直近損失率", "しきい値"),
                           (150, 60, 200, 90, 80)):
            tv.heading(c, text=h)
            tv.column(c, width=w, anchor="w" if c == "target" else "center")
        tv.tag_configure(alerts.RAISED, foreground=COLORS["loss"])
        tv.tag_configure(alerts.CLEARED, foreground=COLORS["ok"])
        sb = ttk.Scrollbar(win, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        sb.pack(side="left", fill="y", pady=8, padx=(0, 8))
        self.history_win, self.history_tree = win, tv
        self._refresh_history_window()

    def _refresh_history_window(self):
        if not (self.history_win and self.history_win.winfo_exists()):
            return
        tv = self.history_tree
        tv.delete(*tv.get_children())
        for ev in reversed(self.alerts.history):  # 新しい順
            tv.insert("", "end", tags=(ev.kind,), values=(
                datetime.fromtimestamp(ev.ts).strftime("%Y-%m-%d %H:%M:%S"),
                "発生" if ev.kind == alerts.RAISED else "復旧",
                ev.label, f"{ev.loss:.1f}%", f"{ev.threshold:g}%"))

    def _refresh(self):
        f = lambda v: "-" if v is None else f"{v:.1f}"
        snaps = {}
        threshold = self._threshold()
        for t in self.targets:
            s = snaps[t.id] = t.stats.snapshot()
            state = {None: "-", True: "OK", False: "LOSS"}[s["last_ok"]]
            tag = ()
            if t.id in self.alerts.active:
                tag = ("alert",)
            elif s["recent_loss"] >= threshold:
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
        return snaps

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

        ml, mr, mt, mb = 56, 15, 20, 24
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
        c.create_text(ml - 6, 3, text="ms", anchor="ne", fill=COLORS["sub"], font=("TkDefaultFont", 8))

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
        if self.logger is not None:
            self.logger.stop(timeout=2.0)  # 終了時だけは書き出しを待つ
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
